"""E1 인수: 증빙 자동화 체인(T5, PROV-O)과 필수 증빙 완비율.

- 릴리스 하나의 증빙이 PROV-O로 이어진다: 원천(해시)·매핑·패키지·승인 후보 → 컴파일 → 릴리스(산출물 해시) →
  배포 결정(누가·언제·왜), 후보는 제안 실행(제공자·모델·프롬프트 버전)과 사람의 승인 결정(누가·언제)으로
- 필수 증빙 완비율 = 필수 증빙이 모두 남은 승인 건 ÷ 전체 승인 건. 빠지면 항목 이름으로 보고(숨기지 않음)
- 묶음 파일이 변조되면 '묶음 해시 확인'이 빠진 것으로 잡힌다
- 같은 기록이면 같은 파일, 외부 호출 없음, 고객 프로젝트는 승인자만
"""
import io
import json
import socket
import zipfile

import pytest
from rdflib import RDF, Graph, Literal, URIRef

from foundry.domain.packages import load_core, load_industry
from foundry.providers.offline import OfflineFixtureProvider
from foundry.releases.provenance import PROV
from foundry.releases.service import DEV_ACTOR, Forbidden, FoundryService
from foundry.web.server import App


@pytest.fixture()
def setup(tmp_path):
    svc = FoundryService(tmp_path, load_core(), approvers={DEV_ACTOR, "boss"})
    pkg = load_industry("defense-demo")
    p = svc.create_project("e1", "demo")["id"]
    ids = [svc.add_source(p, t, pkg.sample_key_namespace("base"), x.read_bytes(), "synthetic")["id"]
           for t, x in sorted(pkg.sample_paths("base").items())]
    r1 = svc.compile(p, ids, pkg.mapping, [])["release_id"]
    svc.activate(p, r1, None, DEV_ACTOR, "기준 배포")
    pr = svc.propose(p, ids, OfflineFixtureProvider(pkg.root / pkg.manifest["proposal_fixture"]), base_mapping=pkg.mapping)
    kinds = {svc.get_proposal(p, i)["kind"]: i for i in pr["proposal_ids"]}
    revs = []
    for k in ("add_property", "add_shape", "column_mapping"):
        svc.decide(p, kinds[k], 1, "approve", DEV_ACTOR, "데모 검토")
        revs.append((kinds[k], 1))
    r2 = svc.compile(p, ids, pkg.mapping, revs)["release_id"]
    svc.activate(p, r2, r1, DEV_ACTOR, "확장 배포")
    return svc, p, r1, r2, revs


def _graph(svc, p, rel):
    name, data = svc.provenance_export(p, rel)
    z = zipfile.ZipFile(io.BytesIO(data))
    root = name[:-4]
    return Graph().parse(data=z.read(f"{root}/provenance.ttl").decode("utf-8"), format="turtle"), \
        json.loads(z.read(f"{root}/completeness.json")), data


def _one(g, s, p):
    vals = list(g.objects(s, p))
    assert len(vals) == 1, (s, p, vals)
    return vals[0]


def test_chain_links_sources_proposals_compile_release_and_deployment(setup):
    svc, p, r1, r2, revs = setup
    g, summary, _ = _graph(svc, p, r2)
    rel = next(s for s in g.subjects(RDF.type, PROV.Collection) if str(s).endswith(f"/release/{r2}"))
    run = _one(g, rel, PROV.wasGeneratedBy)
    assert (run, RDF.type, PROV.Activity) in g
    assert _one(g, rel, PROV.wasDerivedFrom) == URIRef(str(rel).replace(r2, r1))
    used = set(g.objects(run, PROV.used))
    man = svc.get_release(p, r2)["manifest"]
    assert sum(1 for u in used if "/source/" in str(u)) == len(man["sources"])
    assert sum(1 for u in used if "/proposal/" in str(u)) == 3
    for pid, rev in revs:  # 후보: 제안 실행(소프트웨어 에이전트) + 사람의 승인 결정
        cand = URIRef(str(rel).replace(f"release/{r2}", f"proposal/{pid}/{rev}"))
        prop_run = _one(g, cand, PROV.wasGeneratedBy)
        agent = _one(g, prop_run, PROV.wasAssociatedWith)
        assert (agent, RDF.type, PROV.SoftwareAgent) in g
        decision = next(a for a in g.subjects(PROV.used, cand) if a != run)
        assert str(_one(g, decision, PROV.wasAssociatedWith)).endswith(f"/person/{DEV_ACTOR}")
        assert _one(g, decision, PROV.endedAtTime)
    deploy = [a for a in g.subjects(PROV.used, rel) if "/release-event/" in str(a)]
    assert len(deploy) == 1 and (deploy[0], URIRef("http://www.w3.org/2000/01/rdf-schema#comment"),
                                 Literal("확장 배포")) in g
    assert summary == svc.provenance_summary(p, r2)
    assert (summary["approvals_total"], summary["complete"], summary["rate"]) == (4, 4, 1.0)


def test_missing_decision_and_tampered_bundle_are_reported(setup):
    svc, p, r1, r2, revs = setup
    svc.db.execute("DELETE FROM decision WHERE proposal_id=? AND action='approve'", (revs[0][0],))  # 기록 유실 흉내
    s = svc.provenance_summary(p, r2)
    by = {i["id"]: i["missing"] for i in s["items"]}
    assert by[f"{revs[0][0]}@1"] == ["승인 결정 기록"] and s["complete"] == 3 and s["rate"] == 0.75
    run_dir = svc._release_dir(svc._release(p, r1))
    (run_dir / "facts.ttl").write_text("# 변조\n", encoding="utf-8")
    s1 = svc.provenance_summary(p, r1)
    assert "묶음 해시 확인" in s1["items"][0]["missing"] and s1["rate"] == 0.0


def test_same_records_same_file_offline_and_customer_needs_approver(setup, monkeypatch, tmp_path):
    svc, p, r1, r2, revs = setup

    def no_network(*a, **k):
        raise AssertionError("외부 호출 금지")
    monkeypatch.setattr(socket.socket, "connect", no_network)
    assert _graph(svc, p, r2)[2] == _graph(svc, p, r2)[2]
    pkg = load_industry("defense-demo")
    cp = svc.create_project("고객", "customer")["id"]
    ids = [svc.add_source(cp, t, pkg.sample_key_namespace("base"), x.read_bytes(), "observed")["id"]
           for t, x in sorted(pkg.sample_paths("base").items())]
    rel = svc.compile(cp, ids, pkg.mapping, [])["release_id"]
    with pytest.raises(Forbidden):
        svc.provenance_export(cp, rel, "someone")
    assert svc.provenance_export(cp, rel, "boss")[1][:2] == b"PK"
    s = svc.provenance_summary(cp, rel)
    assert s["approvals_total"] == 0 and s["rate"] is None  # 아직 배포 결정이 없는 버전


def test_http_routes(setup):
    svc, p, r1, r2, revs = setup
    app = App(svc)
    _, s = app.dispatch("GET", f"/projects/{p}/releases/{r2}/provenance/summary", {}, None)
    assert s["rate"] == 1.0
    status, (ctype, data) = app.dispatch("GET", f"/projects/{p}/releases/{r2}/provenance", {}, None)
    assert int(status) == 200 and ctype == "application/zip" and data[:2] == b"PK"
