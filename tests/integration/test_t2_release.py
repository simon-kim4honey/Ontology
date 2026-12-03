"""T2 인수: 미승인·무근거 후보 배포 불가, 근거 있는 확장의 Turtle 반영, 결과 차이 표시,
실패 후 활성 버전 보존과 복구."""
import copy
import csv
import hashlib
import io
import json
from pathlib import Path

import pytest
from rdflib import RDF, Graph, Literal, Namespace, URIRef
from rdflib.namespace import OWL, SH, XSD

import foundry.releases.service as service_mod
from foundry.compiler.emit import build_ontology
from foundry.domain.model import Project, SourceInput
from foundry.domain.packages import load_core, load_industry
from foundry.mapping.extension import assemble
from foundry.pipeline import run_pipeline
from foundry.providers.offline import OfflineFixtureProvider
from foundry.releases.bundle import BundleIntegrityError, load_bundle
from foundry.releases.service import Conflict, Forbidden, FoundryService, Invalid, NotFound

ACTOR = "local-dev"


@pytest.fixture(scope="module")
def core():
    return load_core()


@pytest.fixture(scope="module")
def pkg():
    return load_industry("apparel-demo")


class Ctx:
    def __init__(self, root: Path, core, pkg):
        self.core, self.pkg = core, pkg
        self.svc = FoundryService(root, core)
        self.p = self.svc.create_project("봉제 데모", "demo")["id"]
        self.t0 = self.sources("t0")
        r = self.compile(self.t0, [])
        assert r["status"] == "validated", r["issues"]
        self.rel1 = r["release_id"]
        self.svc.activate(self.p, self.rel1, None, ACTOR, "첫 활성화")

    def sources(self, sample: str, replace: dict[str, bytes] | None = None) -> list[str]:
        out = []
        for table, path in sorted(self.pkg.sample_paths(sample).items()):
            data = (replace or {}).get(table, path.read_bytes())
            out.append(self.svc.add_source(self.p, table, self.pkg.sample_key_namespace(sample), data,
                                           "synthetic")["id"])
        return out

    def compile(self, sources, revisions, mapping=None, regression=True):
        return self.svc.compile(self.p, sources, mapping or self.pkg.mapping, revisions,
                                coverage=self.pkg.coverage("t0"),
                                regression_dataset="apparel-demo/t0" if regression else None)

    def propose(self):
        prov = OfflineFixtureProvider(self.pkg.root / self.pkg.manifest["proposal_fixture"])
        return self.svc.propose(self.p, self.sources("t2"), prov)

    def active(self):
        return self.svc.get_project(self.p)["active_release_id"]

    def release_dir(self, rid) -> Path:
        return (self.svc.root / self.svc._release(self.p, rid)["manifest_ref"]).parent


@pytest.fixture
def ctx(tmp_path, core, pkg):
    return Ctx(tmp_path, core, pkg)


def approve_extension(ctx) -> tuple[list[str], list[tuple[str, int]]]:
    pr = ctx.propose()
    ids = pr["proposal_ids"]
    kinds = {ctx.svc.get_proposal(ctx.p, i)["kind"]: i for i in ids}
    revs = []
    for kind in ("add_property", "add_shape", "column_mapping"):
        ctx.svc.decide(ctx.p, kinds[kind], 1, "approve", ACTOR, "데모 검토")
        revs.append((kinds[kind], 1))
    return ids, revs


# --- 검토 상태와 배포 차단 ---------------------------------------------------------

def test_proposals_enter_review_with_states(ctx):
    pr = ctx.propose()
    assert pr["status"] == "validated" and len(pr["proposal_ids"]) == 4
    props = [ctx.svc.get_proposal(ctx.p, i) for i in pr["proposal_ids"]]
    states = {p["kind"]: (p["state"], p["basis"]) for p in props}
    assert states == {"add_property": ("proposed", "source_observed"), "add_shape": ("proposed", "source_observed"),
                      "column_mapping": ("proposed", "source_observed"), "add_class": ("needs_answer", "hypothesis")}
    meta = ctx.svc.get_run(ctx.p, pr["run_id"])["meta"]
    assert meta["provider"] == "offline-fixture" and meta["attempts"] == 1


def test_unapproved_candidates_cannot_be_compiled_or_deployed(ctx):
    pr = ctx.propose()
    revs = [(i, 1) for i in pr["proposal_ids"][:3]]
    r = ctx.compile(ctx.sources("t2"), revs)
    assert r["status"] == "blocked" and r["release_id"] is None
    assert {i["code"] for i in r["issues"]} == {"PROPOSAL_NOT_APPROVED"}
    assert all(i["layer"] == "approval" for i in r["issues"])
    assert ctx.svc.get_run(ctx.p, r["run_id"])["status"] == "blocked"
    assert ctx.active() == ctx.rel1
    missing = ctx.compile(ctx.sources("t2"), [("prop-999", 1)])
    assert {i["code"] for i in missing["issues"]} == {"PROPOSAL_NOT_FOUND"}


def test_candidates_without_valid_evidence_cannot_be_approved(ctx):
    pr = ctx.propose()
    base = ctx.svc.get_proposal(ctx.p, pr["proposal_ids"][0])["payload"]
    forged = dict(base, name="lineSpeed", evidence_ids=["ev-made-up-by-model"])
    got = ctx.svc.submit_candidate(ctx.p, pr["run_id"], forged, ACTOR)
    assert got["state"] == "rejected" and got["decisions"][0]["action"] == "intake_reject"
    with pytest.raises(Conflict):
        ctx.svc.decide(ctx.p, got["id"], 1, "approve", ACTOR)
    bare = ctx.svc.submit_candidate(ctx.p, pr["run_id"], dict(base, name="lineSpeed", evidence_ids=[]), ACTOR)
    assert bare["state"] == "proposed"
    with pytest.raises(Invalid, match="근거"):
        ctx.svc.decide(ctx.p, bare["id"], 1, "approve", ACTOR)
    with pytest.raises(Invalid):
        ctx.svc.submit_candidate(ctx.p, pr["run_id"], dict(base, unexpected=True), ACTOR)
    r = ctx.compile(ctx.sources("t2"), [(got["id"], 1), (bare["id"], 1)])
    assert r["status"] == "blocked" and r["release_id"] is None


def test_review_permissions_and_revision_conflicts(ctx):
    pr = ctx.propose()
    pid = pr["proposal_ids"][0]
    with pytest.raises(Forbidden):
        ctx.svc.decide(ctx.p, pid, 1, "approve", "someone-else")
    with pytest.raises(Conflict):
        ctx.svc.decide(ctx.p, pid, 2, "approve", ACTOR)
    hypo = pr["proposal_ids"][3]
    with pytest.raises(Invalid, match="확인 질문"):
        ctx.svc.decide(ctx.p, hypo, 1, "approve", ACTOR)
    ctx.svc.decide(ctx.p, pid, 1, "reject", ACTOR, "의미 불명확")
    assert ctx.svc.get_proposal(ctx.p, pid)["state"] == "rejected"


def test_hypothesis_is_approved_only_as_new_revision_with_review_evidence(ctx):
    pr = ctx.propose()
    hypo = pr["proposal_ids"][3]
    body = ctx.svc.get_proposal(ctx.p, hypo)["payload"]
    ans = ctx.svc.answer(ctx.p, hypo, 1, ACTOR, "예, 원단 롤 번호를 재단 일지에 기록합니다")
    still_hypo = dict(body, blocking_question=None)
    rev2 = ctx.svc.revise(ctx.p, hypo, 1, still_hypo, ACTOR)
    with pytest.raises(Invalid, match="가설"):
        ctx.svc.decide(ctx.p, hypo, 2, "approve", ACTOR)
    confirmed = dict(body, basis="reviewer_confirmed", evidence_ids=[ans["evidence_id"]], blocking_question=None)
    rev3 = ctx.svc.revise(ctx.p, hypo, rev2["revision"], confirmed, ACTOR)
    assert rev3["revision"] == 3 and rev3["state"] == "proposed"
    ctx.svc.decide(ctx.p, hypo, 3, "approve", ACTOR, evidence_ids=[ans["evidence_id"]])
    stale = ctx.compile(ctx.t0, [(hypo, 2)])
    assert {i["code"] for i in stale["issues"]} == {"PROPOSAL_STALE_REVISION"}
    r = ctx.compile(ctx.t0, [(hypo, 3)])
    assert r["status"] == "validated", r["issues"]
    onto = Graph().parse(ctx.release_dir(r["release_id"]) / "ontology.ttl")
    fabric = [s for s in onto.subjects(RDF.type, OWL.Class) if str(s).endswith("#FabricRoll")]
    assert len(fabric) == 1 and "/ext/demo/" in str(fabric[0])
    facts = Graph().parse(ctx.release_dir(r["release_id"]) / "facts.ttl")
    assert not any(o == fabric[0] for o in facts.objects())  # 선언만, 고객 사실은 없음


# --- 확장 컴파일 ---------------------------------------------------------------

def test_t2_sample_core_fields_equal_t0(pkg):
    """t2 샘플을 t0 독립 기대값으로 회귀하는 근거: 공통 필드 값이 같고 열 하나만 더해졌다."""
    def rows(sample):
        return list(csv.DictReader(io.StringIO(pkg.sample_paths(sample)["lots"].read_text(encoding="utf-8"))))
    t0, t2 = rows("t0"), rows("t2")
    assert [{k: r[k] for k in t0[0]} for r in t2] == t0
    assert set(t2[0]) - set(t0[0]) == {"sewing_line"}
    assert {t: p for t, p in pkg.sample_paths("t2").items() if t != "lots"} == \
           {t: p for t, p in pkg.sample_paths("t0").items() if t != "lots"}


def test_evidenced_extension_is_reflected_in_turtle(ctx, core):
    _, revs = approve_extension(ctx)
    r = ctx.compile(ctx.sources("t2"), revs)
    assert r["status"] == "validated", r["issues"]
    d = ctx.release_dir(r["release_id"])
    onto, shapes, facts = (Graph().parse(d / n) for n in ("ontology.ttl", "shapes.ttl", "facts.ttl"))
    ext_ns = Namespace(f"{core.namespace.rstrip('#')}/ext/demo/{ctx.p}#")
    line = ext_ns.sewingLine
    assert (line, RDF.type, OWL.DatatypeProperty) in onto
    # 공통 어휘 선언은 그대로이고, 확장은 공통 IRI에 트리플을 더하지 않는다
    base = build_ontology(core)
    assert all(t in onto for t in base)
    added = [t for t in onto if t not in base]
    assert added and all(not str(t[0]).startswith(core.namespace) for t in added)
    ps = next(shapes.subjects(SH.path, line))
    assert shapes.value(ps, SH.maxCount) == Literal(1) and shapes.value(ps, SH.datatype) == XSD.string
    values = sorted(str(o) for o in facts.objects(None, line))
    assert values == ["L1", "L2", "L3"]
    manifest = json.loads((d / "manifest.json").read_text(encoding="utf-8"))
    assert manifest["parent_release_id"] == ctx.rel1
    assert [s["provider"] for s in manifest["proposal_stage"]] == ["offline-fixture"]
    assert sorted(p["id"] for p in manifest["extension"]["proposals"] + manifest["mapping_proposals"]) == \
           sorted(p for p, _ in revs)
    assert manifest["mapping"]["version"] == "4"  # 기반 매핑 v3(코어 v0.3) 다음 파생 버전
    validation = json.loads((d / "validation.json").read_text(encoding="utf-8"))
    assert all(v["ran"] and v["ok"] for v in validation["layers"].values())  # 공통 질문 회귀도 통과
    # 확장 사실도 원천 레코드·매핑 버전으로 추적된다
    ev = [e for e in load_bundle(d)["evidence"] if e["predicate"] == str(line)]
    assert len(ev) == 3
    looked = ctx.svc.get_evidence(ctx.p, r["release_id"], ev[0]["id"])
    assert looked["source_values"] == {"sewing_line": looked["object"].strip('"')}
    assert looked["mapping"] == {"id": "apparel-demo", "version": "4"}  # 파생 매핑 v4(기반 v3)


def test_extension_shape_is_enforced_by_shacl(ctx, core):
    _, revs = approve_extension(ctx)
    approved = [(p, r, ctx.svc.get_proposal(ctx.p, p)["payload"]) for p, r in revs]
    project = Project(ctx.p, "demo")
    mapping, ext, issues = assemble(core, project, ctx.pkg.mapping, approved, "2")
    assert not issues
    srcs = [SourceInput(t, p.read_bytes(), "synthetic", "ns") for t, p in ctx.pkg.sample_paths("t2").items()]

    def tamper(out):
        lot = next(s for s in out.facts.subjects(URIRef(ext["namespace"] + "sewingLine"), None))
        extra = (lot, URIRef(ext["namespace"] + "sewingLine"), Literal("L9"))
        out.facts.add(extra)
        src = next(e for e in out.evidence if e["subject"] == str(lot))
        out.evidence.append(dict(src, id="ev-extra", predicate=str(extra[1]), object=extra[2].n3()))
    r = run_pipeline(project, srcs, mapping, core, extension=ext, tamper=tamper)
    assert r.status == "blocked"
    assert {i.code for i in r.layer_issues("shacl")} == {"MaxCountConstraintComponent"}
    assert not r.layer_issues("provenance")
    unapproved_value = copy.deepcopy(mapping)
    unapproved_value["columns"].append({"target": {"table": "lots", "extension_property": "notApproved"},
                                        "input": {"header": "sewing_line"}, "transform": "identity"})
    r = run_pipeline(project, srcs, unapproved_value, core, extension=ext)
    assert "UNDEFINED_TARGET" in {i.code for i in r.layer_issues("approval")} and r.compiled.facts is None


# --- 질의 결과 차이 -------------------------------------------------------------

def _q4_change(impact_list):
    return [c for c in impact_list if c["question_id"] == "Q4" and c["inputs"] == {"as_of": "2026-01-02T00:00:00Z"}]


def test_impact_separates_same_input_mapping_change(ctx):
    m = copy.deepcopy(ctx.pkg.mapping)
    m["version"] = "7"
    m["enum_tables"]["policy"] = {"true": "true", "false": "false", "unknown": "true"}  # 미확정을 필수로 보는 매핑
    for c in m["columns"]:
        if c["target"] == {"table": "lots", "field": "inspection_required"}:
            c["transform"], c["enum_table"] = "enum_lookup", "policy"
    r = ctx.compile(ctx.t0, [], mapping=m, regression=False)
    assert r["status"] == "validated", r["issues"]
    imp = ctx.svc.get_release(ctx.p, r["release_id"])["impact"]
    assert imp["against"] == ctx.rel1 and imp["input_changed"] is False and imp["mapping_changed"] is True
    for changes in (imp["vs_previous"], imp["mapping_impact"]["changes"]):
        [q4] = _q4_change(changes)
        assert q4["removed_rows"] == [{"site_id": "A", "lot_id": "002", "judgement": "held_policy_unknown"}]
        assert q4["added_rows"] == [{"site_id": "A", "lot_id": "002", "judgement": "uninspected"}]


def test_impact_separates_data_change_and_reports_incomparable_mapping(ctx):
    inspections = ctx.pkg.sample_paths("t0")["inspections"].read_bytes() + b"B,001,I2,FINAL,2026-01-01T12:00:00Z\n"
    r = ctx.compile(ctx.sources("t0", {"inspections": inspections}), [], regression=False)
    assert r["status"] == "validated", r["issues"]
    imp = ctx.svc.get_release(ctx.p, r["release_id"])["impact"]
    assert imp["input_changed"] is True and imp["mapping_changed"] is False
    [q4] = _q4_change(imp["vs_previous"])
    assert q4["removed_rows"] == [{"site_id": "B", "lot_id": "001", "judgement": "uninspected"}]
    assert imp["mapping_impact"] == {"comparable": True, "changes": []}  # 같은 매핑 → 매핑 영향 없음
    assert imp["graphs"]["facts.ttl"]["added"] > 0 and imp["graphs"]["ontology.ttl"] == {"added": 0, "removed": 0}

    _, revs = approve_extension(ctx)
    ext_rel = ctx.compile(ctx.sources("t2"), revs)["release_id"]
    ctx.svc.activate(ctx.p, ext_rel, ctx.rel1, ACTOR, "확장 활성화")
    back = ctx.svc.get_release(ctx.p, r["release_id"])["impact"]  # 확장 매핑은 sewing_line 없는 원천에 적용 불가
    assert back["mapping_impact"]["comparable"] is False
    assert "MISSING_SOURCE_COLUMN" in back["mapping_impact"]["issues"]
    assert back["extension_changed"] is True and back["graphs"]["ontology.ttl"]["removed"] > 0


# --- 활성 포인터 ---------------------------------------------------------------

def _hashes(d: Path) -> dict:
    return {p.relative_to(d).as_posix(): hashlib.sha256(p.read_bytes()).hexdigest()
            for p in sorted(d.rglob("*")) if p.is_file()}


def test_failures_preserve_active_release(ctx, monkeypatch, tmp_path):
    _, revs = approve_extension(ctx)
    rel2 = ctx.compile(ctx.sources("t2"), revs)["release_id"]
    with pytest.raises(Conflict) as e:
        ctx.svc.activate(ctx.p, rel2, None, ACTOR, "기대 활성 버전이 낡음")
    assert e.value.details == {"active_release_id": ctx.rel1}
    with pytest.raises(Forbidden):
        ctx.svc.activate(ctx.p, rel2, ctx.rel1, "reviewer-only", "권한 없음")
    with pytest.raises(Conflict):
        ctx.svc.rollback(ctx.p, rel2, ctx.rel1, ACTOR, "활성화된 적 없는 버전")

    def boom(*a, **k):
        raise RuntimeError("이벤트 기록 중 실패")
    monkeypatch.setattr(ctx.svc, "_record_event", boom)
    with pytest.raises(RuntimeError):
        ctx.svc.activate(ctx.p, rel2, ctx.rel1, ACTOR, "중도 실패")
    monkeypatch.undo()
    assert ctx.active() == ctx.rel1 and ctx.svc._release(ctx.p, rel2)["approval_state"] == "pending"
    assert ctx.svc.release_events(ctx.p)[-1]["to_id"] == ctx.rel1

    def broken_write(*a, **k):
        raise OSError("디스크 오류")
    monkeypatch.setattr(service_mod, "write_run", broken_write)
    failed = ctx.compile(ctx.sources("t2"), revs)
    monkeypatch.undo()
    assert failed["status"] == "failed" and failed["release_id"] is None
    assert ctx.svc.get_run(ctx.p, failed["run_id"])["status"] == "failed"
    assert not list((ctx.svc.root / "bundles").rglob(".tmp-*"))
    assert ctx.active() == ctx.rel1

    facts = ctx.release_dir(rel2) / "facts.ttl"
    facts.write_text(facts.read_text(encoding="utf-8").replace('"L1"', '"L9"'), encoding="utf-8")
    with pytest.raises(BundleIntegrityError):
        ctx.svc.activate(ctx.p, rel2, ctx.rel1, ACTOR, "변조된 산출물")
    assert ctx.active() == ctx.rel1
    assert ctx.svc.run_question(ctx.p, "Q1", {"site_id": "A", "lot_id": "001"})["release_id"] == ctx.rel1


def test_activate_then_rollback_restores_previous_release(ctx):
    _, revs = approve_extension(ctx)
    rel2 = ctx.compile(ctx.sources("t2"), revs)["release_id"]
    before = {r: _hashes(ctx.release_dir(r)) for r in (ctx.rel1, rel2)}
    ctx.svc.activate(ctx.p, rel2, ctx.rel1, ACTOR, "확장 배포")
    ans = ctx.svc.run_question(ctx.p, "Q3", {"site_id": "A", "lot_id": "001"})
    assert ans["release_id"] == rel2 and ans["rows"][0]["defect_code"] == "SEAM"
    with pytest.raises(Conflict):
        ctx.svc.rollback(ctx.p, ctx.rel1, ctx.rel1, ACTOR, "낡은 기대값")
    ctx.svc.rollback(ctx.p, ctx.rel1, rel2, ACTOR, "확장 철회")
    assert ctx.active() == ctx.rel1
    assert ctx.svc.run_question(ctx.p, "Q1", {"site_id": "A", "lot_id": "001"})["release_id"] == ctx.rel1
    assert {r: _hashes(ctx.release_dir(r)) for r in (ctx.rel1, rel2)} == before  # 파일은 덮어쓰지 않는다
    events = [(e["action"], e["from_id"], e["to_id"]) for e in ctx.svc.release_events(ctx.p)]
    assert events == [("activate", None, ctx.rel1), ("activate", ctx.rel1, rel2), ("rollback", rel2, ctx.rel1)]
    ctx.svc.rollback(ctx.p, rel2, ctx.rel1, ACTOR, "다시 확장")  # 과거 승인 릴리스로도 복구 가능
    (ctx.release_dir(ctx.rel1) / "evidence.jsonl").write_bytes(b"")
    with pytest.raises(BundleIntegrityError):
        ctx.svc.rollback(ctx.p, ctx.rel1, rel2, ACTOR, "해시 검증 실패")
    assert ctx.active() == rel2


def test_projects_are_isolated_and_modes_enforced(ctx):
    other = ctx.svc.create_project("고객 파일럿", "customer")["id"]
    data = ctx.pkg.sample_paths("t0")["sites"].read_bytes()
    with pytest.raises(Invalid):
        ctx.svc.add_source(other, "sites", "ns", data, "synthetic")
    with pytest.raises(NotFound):
        ctx.svc.get_release(other, ctx.rel1)
    with pytest.raises(NotFound):
        ctx.svc.activate(other, ctx.rel1, None, ACTOR, "다른 프로젝트")
    with pytest.raises(NotFound):
        ctx.svc.compile(other, ctx.t0, ctx.pkg.mapping, [])
    pr = ctx.propose()
    with pytest.raises(NotFound):
        ctx.svc.get_proposal(other, pr["proposal_ids"][0])
    with pytest.raises(Invalid):
        ctx.svc.create_project("x", "staging")


def test_provider_failure_yields_manual_review_without_proposals(ctx):
    class Down:
        name, model, prompt_version = "down", "none", "t"

        def propose(self, request):
            raise TimeoutError("timeout")
    out = ctx.svc.propose(ctx.p, ctx.t0, Down())
    assert out["status"] == "failed" and out["needs_manual_review"] and out["proposal_ids"] == []
    assert ctx.svc.get_run(ctx.p, out["run_id"])["meta"]["attempts"] == 2


def test_review_demo_command(tmp_path):
    import subprocess
    import sys

    from tests.conftest import ROOT
    proc = subprocess.run([sys.executable, "-m", "foundry", "review-demo", "--store", str(tmp_path / "store")],
                          cwd=ROOT, capture_output=True, text=True,
                          env={"PYTHONPATH": str(ROOT / "src"), "PATH": "/usr/bin:/bin"})
    assert proc.returncode == 0, proc.stderr
    out = json.loads(proc.stdout)
    assert out["active_release"] == out["extension_run"]["release_id"] == "rel-2"
    assert {p["kind"]: p["state"] for p in out["proposals"]}["add_class"] == "needs_answer"
    assert "sewingLine" in (Path(out["release_dir"]) / "facts.ttl").read_text(encoding="utf-8")
