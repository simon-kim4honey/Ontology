"""Q8 인수: 업무 영향 기반 질문 선별(T4).

- 결정이 필요한 후보마다 '승인하면 고정 질문의 답이 바뀌는가'를 가정 계산한다(대기 후보 모두 승인 가정에서 하나 빼 보기)
- 답이 바뀌는 후보만 '현장 확인 필요'로 맨 앞에, 바뀐 질문·입력·행 수를 담은 질문 문장을 만든다
- 다른 후보가 필요로 하는 후보는 '함께 승인', 근거 없는 가설은 '보류 유지', 답이 그대로인 후보는 '일괄 검토'
- 읽기 전용: 후보 상태·릴리스가 바뀌지 않고 아무것도 자동 승인하지 않는다. 같은 입력이면 같은 결과
"""
import json
import socket

import pytest

from foundry.domain.packages import load_core, load_industry
from foundry.providers.offline import OfflineFixtureProvider
from foundry.releases.service import FoundryService, Invalid
from foundry.validation.counterexamples import _apply
from foundry.web.server import App


@pytest.fixture(scope="module")
def core():
    return load_core()


@pytest.fixture(scope="module")
def pkg():
    return load_industry("defense-demo")


def _project(svc, pkg, tables=None):
    p = svc.create_project("q8", "demo")["id"]
    tables = tables or {t: x.read_bytes() for t, x in sorted(pkg.sample_paths("base").items())}
    ids = [svc.add_source(p, t, pkg.sample_key_namespace("base"), d, "synthetic")["id"] for t, d in sorted(tables.items())]
    return p, ids


def test_demo_candidates_are_classified_without_field_questions(tmp_path, core, pkg):
    svc = FoundryService(tmp_path, core)
    p, ids = _project(svc, pkg)
    svc.propose(p, ids, OfflineFixtureProvider(pkg.root / pkg.manifest["proposal_fixture"]), base_mapping=pkg.mapping)
    before = svc.list_proposals(p)
    q = svc.review_queue(p, ids, pkg.mapping, pkg.coverage("base"))
    cat = {e["summary"]: e["category"] for e in q["items"]}
    assert q["counts"] == {"ask": 0, "together": 1, "blocked": 0, "batch": 2, "hold": 1}
    assert cat["새 속성 표면 처리 코드(surfaceTreatment)"] == "together"   # 열 연결 후보가 이 속성을 필요로 함
    assert cat["SURFACE_CD 열 → lots.surfaceTreatment"] == "batch"
    assert cat["새 개념 프레스 금형(PressDie)"] == "hold"                  # 가설, 답 영향 없음 → 묻지 않음
    batch = next(e for e in q["items"] if e["summary"].startswith("SURFACE_CD"))
    assert batch["facts_delta"] == 4 and batch["changes"] == []
    assert [e["category"] for e in q["items"]] == sorted((e["category"] for e in q["items"]),
                                                         key=["ask", "together", "blocked", "batch", "hold"].index)
    assert svc.list_proposals(p) == before and svc.list_releases(p) == []  # 읽기 전용
    assert svc.review_queue(p, ids, pkg.mapping, pkg.coverage("base")) == q  # 같은 입력 같은 결과


def _close_dt_fixture(tmp_path):
    fx = {"schema_version": "1", "model": "none", "prompt_version": "t", "response": {"schema_version": "1", "candidates": [
        {"schema_version": "1", "kind": "column_mapping", "target": {"table": "lots", "field": "produced_at"},
         "input": {"asset_id": "${asset:lots}", "header": "CLOSE_DT"}, "transform": "parse_iso_datetime",
         "enum_table": None, "evidence_ids": ["${evidence:lots:CLOSE_DT}"], "basis": "source_observed",
         "reason": "마감 시각 열(시험)", "blocking_question": None}]}}
    f = tmp_path / "fx.json"
    f.write_text(json.dumps(fx), encoding="utf-8")
    return OfflineFixtureProvider(f)


def test_candidate_that_changes_answers_becomes_a_field_question(tmp_path, core, pkg, monkeypatch):
    def no_network(*a, **k):
        raise AssertionError("외부 호출 금지")
    monkeypatch.setattr(socket.socket, "connect", no_network)
    svc = FoundryService(tmp_path / "s", core)
    base = {t: x.read_bytes() for t, x in sorted(pkg.sample_paths("base").items())}
    # 실제 완료보다 사흘 늦은 '마감 시각' 열: 이걸 완료 시각으로 읽으면 미검사 판정 대상이 달라진다
    tables = _apply(base, [{"op": "add_column", "table": "lots", "header": "CLOSE_DT", "value": "2026-03-05T10:00:00+09:00"}])
    p, ids = _project(svc, pkg, tables)
    svc.propose(p, ids, _close_dt_fixture(tmp_path), base_mapping=pkg.mapping)
    q = svc.review_queue(p, ids, pkg.mapping, pkg.coverage("base"))
    [e] = q["items"]
    assert e["category"] == "ask" and e["method"] == "leave_one_out"
    qids = {c["question_id"] for c in e["changes"]}
    assert {"Q4", "DF4"} <= qids and all(c["removed_rows"] or c["added_rows"] or c["status_before"] != c["status_after"]
                                         for c in e["changes"])
    assert "CLOSE_DT 열 → lots.produced_at" in e["reason"] and "현장에서" in e["reason"]


def test_http_route_is_strict_and_read_only(tmp_path, core, pkg):
    svc = FoundryService(tmp_path, core)
    p, ids = _project(svc, pkg)
    app = App(svc)
    app.dispatch("POST", f"/projects/{p}/runs", {}, {"intent": "propose", "source_ids": ids,
                                                     "industry_package": "defense-demo",
                                                     "package_versions": {core.package_id: core.version,
                                                                          "defense-demo": pkg.manifest["version"]}})
    _, out = app.dispatch("POST", f"/projects/{p}/review-queue", {},
                       {"source_ids": ids, "industry_package": "defense-demo", "sample": "base"})
    assert out["counts"]["hold"] == 1 and len(out["items"]) == 4
    with pytest.raises(Invalid):
        app.dispatch("POST", f"/projects/{p}/review-queue", {}, {"source_ids": ids, "industry_package": "defense-demo",
                                                                  "approve": True})
    assert all(x["state"] in ("proposed", "needs_answer") for x in svc.list_proposals(p))
