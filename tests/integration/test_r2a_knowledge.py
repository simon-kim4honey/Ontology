"""R2a 인수: 지식 문서 근거 검색(그래프 안내)과 규칙 초안 → 실행 가능한 검사 미리보기.

- 문서는 절 단위로 나누고 절 ID·줄 범위·문서 해시를 남긴다. 같은 질문이면 같은 결과, 외부 호출 없음
- 질문의 표(직접)와 외래 키 이웃(한 걸음)으로 넓혀 찾는다. 다른 업종 패키지의 표로는 넓히지 않는다
- 규칙 초안은 엄격 JSON만, 인용은 실제 절이어야 하고 그 절에 대상이 나와야 한다(지어낸 인용 거부)
- 컴파일: 같은 검사가 이미 있으면 '이미 있는 검사', 범위 열을 모르면 '확인 필요', 알려 주면 '검사로 바뀜'
  (라인 + 로트 번호 → 같은 키를 쓰는 표 전체에 같은 앞붙임). 저장·승인·적용은 하지 않는다
"""
import copy
import json
import socket

import pytest

from foundry.domain.packages import load_core, load_industry
from foundry.knowledge.retrieval import load_passages, search
from foundry.knowledge.rules import build_drafts, compile_draft
from foundry.knowledge.service import rule_drafts
from foundry.releases.service import FoundryService, Invalid
from foundry.web.server import App


@pytest.fixture(scope="module")
def core():
    return load_core()


@pytest.fixture(scope="module")
def pkg():
    return load_industry("defense-demo")


@pytest.fixture(scope="module")
def passages(pkg):
    return load_passages(pkg.root / "knowledge")


def test_passages_have_ids_lines_and_hashes(passages):
    ids = [p.id for p in passages]
    assert "lot-numbering.md#s2" in ids and len(ids) == len(set(ids)) == 8
    p = next(x for x in passages if x.id == "lot-numbering.md#s2")
    assert "라인 안에서만 고유" in p.text and p.lines[0] < p.lines[1] and len(p.doc_sha256) == 64


def test_graph_guided_search(core, pkg, passages, monkeypatch):
    def no_network(*a, **k):
        raise AssertionError("외부 호출 금지")
    monkeypatch.setattr(socket.socket, "connect", no_network)
    al = pkg.manifest["knowledge"]["aliases"]
    r = search(core, passages, "로트 번호가 라인마다 겹치면 어떻게 식별하나요?", aliases=al, package_id="defense-demo")
    assert r["tables"] == ["lots"] and "inspections" in r["expanded"]
    assert not any(core.owner.get(t) not in (None, "defense-demo") for t in r["expanded"])  # 패션 표로 넓히지 않음
    assert r["results"][0]["id"] == "lot-numbering.md#s2"
    assert search(core, passages, "로트 번호가 라인마다 겹치면 어떻게 식별하나요?", aliases=al,
                  package_id="defense-demo") == r
    assert search(core, passages, "우주선 연료 보급", aliases=al, package_id="defense-demo")["results"] == []


def test_rule_drafts_are_checked_and_compiled(core, pkg):
    out = rule_drafts(core, pkg)
    st = {(i["n"], i["status"]) for i in out["items"]}
    assert st == {(1, "needs_answer"), (2, "already_enforced"), (3, "already_enforced"), (4, "already_enforced"),
                  (5, "already_enforced"), (6, "rejected"), (7, "rejected")}
    by = {i["n"]: i for i in out["items"]}
    assert "없는 절 인용" in by[7]["problems"][0]          # 지어낸 인용
    assert "나오지 않아요" in by[6]["problems"][0]          # 대상이 안 나오는 절 인용(어휘에 없는 출하 판정)
    assert out["auto_generation_rate"] == 0.8               # 인용 확인된 5건 중 4건이 검사(이미 있음)
    key = by[1]
    tables = {q["table"] for q in key["artifact"]["mapping_qualifiers"]}
    assert {"lots", "steps", "inspections", "defects", "step_equipment", "consumptions", "units"} <= tables
    assert key["citations"][0]["id"] == "lot-numbering.md#s2"


def test_key_scope_with_known_column_compiles(core, pkg):
    fx = json.loads((pkg.root / "knowledge/rule-fixture.json").read_text(encoding="utf-8"))
    d = copy.deepcopy(fx["drafts"][0])
    d["target"]["scope_header"] = "LINE_NO"
    c = compile_draft(core, d, {"lots": ["PLANT_CD", "LOT_NO"], "steps": ["PLANT_CD", "LINE_NO", "LOT_NO"]})
    assert c["status"] == "compiles" and all(q["header"] == "LINE_NO" for q in c["artifact"]["mapping_qualifiers"])
    assert "lots" in c["detail"]  # 이 데이터의 lots에는 라인 열이 없어 지금 적용하면 막힌다고 알려 줌


def test_strict_json_only(core, passages):
    bad = [{"schema_version": "1", "kind": "sparql", "target": {"table": "lots"}, "citations": [], "reason": "x",
            "blocking_question": None},
           "DELETE WHERE { ?s ?p ?o }",
           {"schema_version": "1", "kind": "acyclic", "target": {"table": "assemblies", "from_fields": ["a"],
                                                                  "to_fields": ["b"]},
            "citations": ["serial-assembly.md#s2"], "reason": "x", "blocking_question": None, "code": "import os"}]
    out = build_drafts(core, bad, passages, {})
    assert all(i["status"] == "rejected" for i in out["items"]) and out["auto_generation_rate"] is None


def test_http_routes(tmp_path, core):
    app = App(FoundryService(tmp_path, core))
    _, r = app.dispatch("GET", "/packages/defense-demo/knowledge/search", {"q": ["장착 순환"]}, None)
    assert r["results"][0]["id"] == "serial-assembly.md#s2"
    _, d = app.dispatch("GET", "/packages/defense-demo/rule-drafts", {}, None)
    assert d["provider"]["name"] == "offline-fixture" and len(d["items"]) == 7
    with pytest.raises(Invalid):
        app.dispatch("GET", "/packages/apparel-demo/rule-drafts", {}, None)  # 지식 문서 없는 업종
    with pytest.raises(Invalid):
        app.dispatch("GET", "/packages/defense-demo/knowledge/search", {}, None)
    _, pk = app.dispatch("GET", "/packages", {}, None)
    assert {i["id"]: i["knowledge"] for i in pk["industries"]}["defense-demo"] is True
