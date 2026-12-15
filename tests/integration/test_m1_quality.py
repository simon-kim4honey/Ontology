"""M1 인수: RDF 품질 점수표.

- 같은 릴리스면 같은 점수, 외부 호출 없이 릴리스 파일만으로 계산(묶음에 quality.json, 해시 검증)
- 총점 = 적용 항목의 (비율 × 배점)을 적용 배점 합으로 100점 환산
- 매핑에서 열 하나를 빼면 열 반영률·총점이 계산대로 내려간다
- 사유를 적은 제외 열은 분모에서 빠지고 기록된다. 매핑한 열을 제외하거나 사유가 없으면 차단
- 기준선 미달은 경고만(릴리스는 만들어짐), 설정은 warn만 허용
- 업종 질문은 그 업종 표를 올린 프로젝트에서만 질문 범위의 분모에 들어간다
- 릴리스 비교에 점수 변화와 기준 변경 여부
"""
import copy
import json
import socket

import pytest

from foundry.domain.model import Project, SourceInput
from foundry.domain.packages import _quality_errors, load_core, load_industry
from foundry.pipeline import run_pipeline
from foundry.quality.score import score_release
from foundry.releases.bundle import load_bundle
from foundry.releases.service import DEV_ACTOR, FoundryService


@pytest.fixture(scope="module")
def core():
    return load_core()


def _sources(pkg):
    s = pkg.manifest["default_sample"]
    ns = pkg.sample_key_namespace(s)
    return [SourceInput(t, p.read_bytes(), "synthetic", ns) for t, p in sorted(pkg.sample_paths(s).items())]


def _run(core, industry, mapping=None):
    pkg = load_industry(industry)
    return run_pipeline(Project("m1", "demo"), _sources(pkg), mapping or pkg.mapping, core)


def _recomputed(q):
    items = [i for i in q["items"] if i["applicable"]]
    return round(sum(i["weight"] * i["numerator"] / i["denominator"] for i in items) * 100
                 / sum(i["weight"] for i in items), 1)


@pytest.mark.parametrize("industry", ["apparel-demo", "defense-demo", "fashion-demo"])
def test_score_is_deterministic_and_matches_formula(core, industry):
    a, b = _run(core, industry), _run(core, industry)
    assert a.status == "validated" and a.quality == b.quality
    q = a.quality
    assert 0 <= q["score"] <= 100 and q["score"] == _recomputed(q)
    assert q["threshold"] == 90 and q["on_below"] == "warn" and q["meets_threshold"] == (q["score"] >= 90)
    assert q["findings_total"] >= len(q["findings"])


def test_question_scope_counts_only_relevant_industry_questions(core):
    by = {i: {x["id"]: x for x in _run(core, i).quality["items"]}["questions"]
          for i in ("apparel-demo", "defense-demo", "fashion-demo")}
    assert by["apparel-demo"]["denominator"] == 7    # 공통 Q1~Q7. 일련번호 표가 없어 DF, 패션 표가 없어 F 제외
    assert by["defense-demo"]["denominator"] == 11   # units를 올렸으므로 DF1~DF4 포함
    assert by["fashion-demo"]["denominator"] == 16   # Q1~Q7 + F1~F9


def test_empty_ok_fields_leave_value_fill_and_are_recorded(core):
    """미완료 로트의 빈 완료 시각은 정상(선언)이라 값 채움률에서 빠진다. 선언을 지우면 다시 감점된다."""
    r = _run(core, "fashion-demo")
    q = r.quality
    assert {"table": "lots", "field": "produced_at"}.items() <= q["empty_ok"][0].items()
    assert not any("producedAt" in f["message"] for f in q["findings"])
    import dataclasses
    strict = dataclasses.replace(core, quality={k: v for k, v in core.quality.items() if k != "empty_ok"})
    q2 = score_release(strict, r.compiled.assets, r.compiled.mapping, r.compiled.evidence)
    val = lambda x: {i["id"]: i for i in x["items"]}["values"]  # noqa: E731
    assert val(q2)["denominator"] > val(q)["denominator"] and q2["score"] < q["score"]
    assert any("producedAt" in f["message"] for f in q2["findings"])


def test_dropping_a_mapped_column_lowers_column_ratio_and_score(core):
    base = _run(core, "defense-demo")
    pkg = load_industry("defense-demo")
    mapping = copy.deepcopy(pkg.mapping)
    mapping["columns"] = [c for c in mapping["columns"]
                          if not (c["target"]["table"] == "lots" and c["target"].get("field") == "produced_at")]
    cut = _run(core, "defense-demo", mapping)
    assert cut.status == "validated"
    col = lambda r: {x["id"]: x for x in r.quality["items"]}["columns"]  # noqa: E731
    assert col(cut)["numerator"] == col(base)["numerator"] - 1 and col(cut)["denominator"] == col(base)["denominator"]
    assert cut.quality["score"] < base.quality["score"] and cut.quality["score"] == _recomputed(cut.quality)
    assert any("매핑 없음" in f["message"] for f in cut.quality["findings"])


def test_excluded_column_with_reason_leaves_denominator_and_is_recorded(core):
    base = _run(core, "defense-demo")
    unreflected = [f for f in base.quality["findings"] if f["item"] == "columns"]
    assert unreflected, "방산 데모에 매핑 안 된 열이 있어야 이 시험이 의미가 있음"
    f = unreflected[0]
    mapping = copy.deepcopy(load_industry("defense-demo").mapping)
    mapping["excluded_columns"] = [{"table": f["table"], "header": f["column"], "reason": "표면 처리 코드는 이번 범위 밖"}]
    ex = _run(core, "defense-demo", mapping)
    col = {x["id"]: x for x in ex.quality["items"]}["columns"]
    base_col = {x["id"]: x for x in base.quality["items"]}["columns"]
    assert col["denominator"] == base_col["denominator"] - 1 and col["numerator"] == base_col["numerator"]
    assert ex.quality["excluded_columns"] == mapping["excluded_columns"]


@pytest.mark.parametrize("excluded,code", [
    ([{"table": "lots", "header": "<mapped>", "reason": "시험"}], "EXCLUDED_COLUMN_MAPPED"),
    ([{"table": "lots", "header": "X", "reason": ""}], "MAPPING_SCHEMA"),
    ([{"table": "lots", "header": "X", "reason": "같은 열"}, {"table": "lots", "header": "X", "reason": "같은 열"}],
     "DUPLICATE_EXCLUDED_COLUMN"),
])
def test_bad_exclusions_are_blocked(core, excluded, code):
    mapping = copy.deepcopy(load_industry("defense-demo").mapping)
    mapped = next(c["input"]["header"] for c in mapping["columns"] if c["target"]["table"] == "lots")
    mapping["excluded_columns"] = [dict(x, header=mapped if x["header"] == "<mapped>" else x["header"]) for x in excluded]
    r = _run(core, "defense-demo", mapping)
    assert r.status == "blocked" and r.quality is None
    assert code in {i.code for i in r.issues}


def test_extension_columns_lower_vocabulary_ratio(core):
    r = _run(core, "defense-demo")
    pkg = load_industry("defense-demo")
    mapping = copy.deepcopy(pkg.mapping)
    mapping["columns"].append({"input": {"header": "SURFACE_CD"}, "target": {"table": "lots", "extension_property": "x"},
                               "transform": "trim"})
    q = score_release(core, r.compiled.assets, mapping, r.compiled.evidence)
    voc = {x["id"]: x for x in q["items"]}["vocabulary"]
    assert voc["numerator"] == voc["denominator"] - 1
    assert any(f["item"] == "vocabulary" for f in q["findings"])


def test_config_only_allows_warn_and_full_weights():
    good = load_core().quality
    assert _quality_errors(good) == []
    assert _quality_errors({**good, "on_below": "block"})  # 차단 전환은 별도 승인
    assert _quality_errors({**good, "weights": {"columns": 30}})
    assert _quality_errors({**good, "threshold": 120})
    assert _quality_errors({**good, "empty_ok": [{"table": "lots", "field": "produced_at", "reason": ""}]})
    assert _quality_errors({**good, "conditional_questions": {"DF1": []}})


def test_below_threshold_warns_but_release_is_created_and_bundled(tmp_path, core, monkeypatch):
    def no_network(*a, **k):
        raise AssertionError("외부 호출 금지")
    monkeypatch.setattr(socket.socket, "connect", no_network)
    import dataclasses
    strict = dataclasses.replace(core, quality={**core.quality, "threshold": 99})  # 시험용 높은 기준선
    svc = FoundryService(tmp_path, strict)
    pkg = load_industry("fashion-demo")
    s = pkg.manifest["default_sample"]
    p = svc.create_project("패션", "demo")["id"]
    ids = [svc.add_source(p, t, pkg.sample_key_namespace(s), path.read_bytes(), "synthetic")["id"]
           for t, path in sorted(pkg.sample_paths(s).items())]
    out = svc.compile(p, ids, pkg.mapping, [], coverage=pkg.coverage(s))
    assert out["status"] == "validated" and out["release_id"] and out["quality"]["meets_threshold"] is False
    rel = svc.get_release(p, out["release_id"])
    assert rel["quality"] == out["quality"]
    run_dir = svc._release_dir(svc._release(p, out["release_id"]))
    load_bundle(run_dir)  # 해시 검증 통과
    assert json.loads((run_dir / "quality.json").read_text(encoding="utf-8")) == out["quality"]
    assert "quality.json" in json.loads((run_dir / "manifest.json").read_text(encoding="utf-8"))["artifacts"]
    assert "## 품질 점수" in (run_dir / "report.md").read_text(encoding="utf-8")


def test_release_compare_shows_score_change(tmp_path, core):
    svc = FoundryService(tmp_path, core)
    pkg = load_industry("defense-demo")
    p = svc.create_project("방산", "demo")["id"]
    ids = [svc.add_source(p, t, pkg.sample_key_namespace("base"), path.read_bytes(), "synthetic")["id"]
           for t, path in sorted(pkg.sample_paths("base").items())]
    r1 = svc.compile(p, ids, pkg.mapping, [])["release_id"]
    svc.activate(p, r1, None, DEV_ACTOR, "M1")
    mapping = copy.deepcopy(pkg.mapping)
    mapping["version"] = str(int(mapping["version"]) + 1)
    mapping["columns"] = [c for c in mapping["columns"]
                          if not (c["target"]["table"] == "lots" and c["target"].get("field") == "produced_at")]
    r2 = svc.compile(p, ids, mapping, [])
    diff = svc.get_release(p, r2["release_id"])["impact"]["quality"]
    assert diff["previous"] > diff["score"] == r2["quality"]["score"] and diff["config_changed"] is False
    assert diff["delta"] == round(diff["score"] - diff["previous"], 1)
