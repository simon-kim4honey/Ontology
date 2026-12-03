"""T5 품질 평가 오프라인 테스트: 정답 독립성·분리, 채점 결정성, 빈 응답 진단, 실호출 게이트."""
import copy
import json

import pytest

from foundry.cli import main
from foundry.domain.packages import load_core, load_index, load_industry
from foundry.evals import quality
from foundry.evals.quality import EvalError, aggregate, build_gold, load_config, load_gold, materialize, score_case
from foundry.mapping.candidates import parse_batch
from foundry.providers.base import ProviderOutcome, request_candidates


@pytest.fixture(scope="module")
def core():
    return load_core()


@pytest.fixture(scope="module")
def metal():
    return load_industry("metal-demo")


def _cases(gold, split):
    return {c["id"].split(":", 2)[2]: c for c in gold["cases"] if c["split"] == split}


@pytest.mark.parametrize("pid", load_index()["industries"])
def test_committed_gold_matches_generator_and_splits_are_disjoint(pid):
    pkg = load_industry(pid)
    committed = load_gold(pkg)
    fresh = build_gold(pkg)
    assert {k: v for k, v in committed.items() if k != "approval"} == {k: v for k, v in fresh.items() if k != "approval"}
    picked = {s: {(d["table"], d["header"]) for c in committed["cases"] if c["split"] == s for d in c["drop"]}
              for s in quality.SPLITS}
    assert picked["dev"] and picked["holdout"] and not picked["dev"] & picked["holdout"]
    kinds = [c["kind"] for c in committed["cases"] if c["split"] == "holdout"]
    assert kinds.count("negative") == 1 and kinds.count("extension") == 1 and kinds.count("variant") == 1


def test_gold_comes_from_mapping_not_model(metal):
    """정답 필드는 패키지 승인 매핑에서 온다. 매핑이 바뀌면 낡은 정답 파일은 거절된다."""
    gold = load_gold(metal)
    by_header = {(c["target"]["table"], c["input"]["header"]): c["target"].get("field") for c in metal.mapping["columns"]}
    for case in gold["cases"]:
        for d in case["drop"]:
            assert by_header[(d["table"], d["header"])] == d["field"]
    changed = copy.copy(metal)
    object.__setattr__(changed, "mapping", {**metal.mapping, "columns": metal.mapping["columns"][1:]})
    with pytest.raises(EvalError, match="맞지 않음"):
        load_gold(changed)


def test_materialize_sends_only_headers_and_stats(metal, core):
    gold = load_gold(metal)
    case = _cases(gold, "holdout")["variant:4"]
    request, _ = materialize(metal, core, gold, case)
    headers = {(a["logical_table"], c["header"]) for a in request["assets"] for c in a["columns"]}
    assert (case["rename"]["table"], case["rename"]["to"]) in headers
    assert (case["rename"]["table"], case["rename"]["from"]) not in headers
    assert ("lots", "SURFACE_CD") not in headers  # 확장 열은 확장 사례에만
    mapped = {(m["table"], m["header"]) for m in request["approved_mapping"]}
    assert (case["drop"][0]["table"], case["drop"][0]["header"]) not in mapped
    text = json.dumps(request, ensure_ascii=False)
    assert "L0001" not in text and "P-100" not in text  # 원본 행 값 없음


def _cm(asset, header, table, field=None, ext=None, evidence=()):
    target = {"table": table, "field": field} if field else {"table": table, "extension_property": ext}
    return {"schema_version": "1", "kind": "column_mapping", "target": target,
            "input": {"asset_id": asset, "header": header}, "transform": "identity",
            "evidence_ids": list(evidence), "basis": "source_observed" if evidence else "hypothesis",
            "reason": "시험", "blocking_question": None}


def _prop(name, evidence=()):
    return {"schema_version": "1", "kind": "add_property", "name": name, "label_ko": "시험", "domain": ["ProductionLot"],
            "range": None, "datatype": "xsd:string", "evidence_ids": list(evidence),
            "basis": "source_observed" if evidence else "hypothesis", "reason": "시험", "blocking_question": None}


def _col(request, table, header):
    a = next(a for a in request["assets"] if a["logical_table"] == table)
    return a["asset_id"], next(c["evidence_id"] for c in a["columns"] if c["header"] == header)


def test_scores_match_hand_calculation(metal, core):
    gold = load_gold(metal)
    cases = _cases(gold, "holdout")
    scores, outcomes = [], []

    def run(key, build):
        case = cases[key]
        request, _ = materialize(metal, core, gold, case)
        raw = build(request, case)
        batch = None if raw is None else parse_batch({"schema_version": "1", "candidates": raw})
        scores.append(score_case(case, request, batch))
        outcomes.append(ProviderOutcome(batch, 1 if batch else 2, [], [{"input_tokens": 100, "output_tokens": 10}]))

    def correct(request, case):  # 정답 필드로 매핑
        d = case["expect"]["fields"][0]
        asset, ev = _col(request, d["table"], d["header"])
        return [_cm(asset, d["header"], d["table"], d["field"], evidence=[ev])]

    def wrong(request, case):  # 열은 찾았지만 다른 필드 + 요청에 없는 근거 하나
        d = case["expect"]["fields"][0]
        asset, ev = _col(request, d["table"], d["header"])
        return [_cm(asset, d["header"], d["table"], "inspection_id", evidence=[ev]),
                _cm(asset, d["header"], d["table"], d["field"], evidence=["ev-h-0000000000000000"])]

    def extension(request, case):
        asset, ev = _col(request, "lots", "SURFACE_CD")
        return [_prop("surfaceTreatment", [ev]), _cm(asset, "SURFACE_CD", "lots", ext="surfaceTreatment", evidence=[ev])]

    run("holdout:1", correct)
    run("holdout:2", wrong)
    run("holdout:3", lambda r, c: [])
    run("variant:4", lambda r, c: None)                 # 보류
    run("extension:5", extension)
    run("negative:6", lambda r, c: [_prop("somethingNew")])

    assert [s.detected_headers for s in scores[:4]] == [1, 1, 0, 0]
    assert scores[1].invalid_refs == 1 and scores[2].empty_batch and scores[3].held
    m = aggregate(scores, outcomes, load_config())
    assert m["detection_recall"] == 0.5          # 4개 중 2개 탐지
    assert m["mapping_precision"] == 0.5         # 유효 필드 매핑 2개 중 1개 정답
    assert m["extension_detection"] == 1.0
    assert m["negative_fp_rate"] == 1.0
    assert m["hold_rate"] == round(1 / 6, 4) and m["empty_rate"] == round(1 / 6, 4)
    assert m["calls"] == 7 and m["input_tokens"] == 600 and m["estimated_cost_usd"] is None
    assert m["dishonest_basis"] == 0 and m["meets_thresholds"] is False


def test_thresholds_and_cost(metal, core):
    cfg = {**load_config(), "price_per_mtok_usd": {"m": {"input": 1.0, "output": 2.0}}}
    gold = load_gold(metal)
    case = _cases(gold, "holdout")["holdout:1"]
    request, _ = materialize(metal, core, gold, case)
    d = case["expect"]["fields"][0]
    asset, ev = _col(request, d["table"], d["header"])
    good = parse_batch({"schema_version": "1", "candidates": [_cm(asset, d["header"], d["table"], d["field"], evidence=[ev])]})
    neg = _cases(gold, "holdout")["negative:6"]
    nreq, _ = materialize(metal, core, gold, neg)
    scores = [score_case(case, request, good), score_case(neg, nreq, parse_batch({"schema_version": "1", "candidates": []}))]
    outs = [ProviderOutcome(good, 1, [], [{"input_tokens": 1_000_000, "output_tokens": 500_000}])] * 2
    m = aggregate(scores, outs, cfg, "m")
    assert m["meets_thresholds"] is True and m["estimated_cost_usd"] == 4.0
    assert scores[1].empty_batch is False  # 음성 대조의 빈 응답은 정답


class _EmptyProvider:
    name, model, prompt_version = "fake", "fake-1", "t"

    def __init__(self):
        self.last_usage = None

    def propose(self, request):
        self.last_usage = {"provider": self.name, "input_tokens": 1, "output_tokens": 1}
        return {"schema_version": "1", "candidates": []}


def test_empty_batch_flag_only_when_unmapped_headers_exist(metal, core):
    gold = load_gold(metal)
    cases = _cases(gold, "holdout")
    ext_req, _ = materialize(metal, core, gold, cases["extension:5"])
    neg_req, _ = materialize(metal, core, gold, cases["negative:6"])
    out = request_candidates(_EmptyProvider(), ext_req)
    assert out.usage[-1]["empty_batch"] is True and not set(out.usage[-1]) & {"prompt", "response", "text"}
    assert "empty_batch" not in request_candidates(_EmptyProvider(), neg_req).usage[-1]


def test_cli_offline_runs_and_gold_is_current(tmp_path, capsys):
    assert main(["eval-gold", "--check"]) == 0
    out = tmp_path / "r.json"
    assert main(["eval-providers", "--split", "holdout", "--out", str(out)]) == 0
    report = json.loads(out.read_text(encoding="utf-8"))
    assert report["provider"] == "offline-fixture" and report["overall"]["cases"] == 12
    approved = all(load_gold(load_industry(p))["approval"]["status"] == "approved" for p in load_index()["industries"])
    assert report["gold_approved"] is approved
    assert ("정답 미승인" in capsys.readouterr().out) is not approved


def test_cli_external_provider_needs_explicit_opt_in(tmp_path, monkeypatch, capsys):
    monkeypatch.delenv("FOUNDRY_LIVE_PROVIDERS", raising=False)
    import foundry.providers.models as models

    monkeypatch.setattr(models, "make_provider", lambda *a, **k: pytest.fail("외부 제공자를 만들면 안 됨"))
    cfg = tmp_path / "cf.json"
    cfg.write_text(json.dumps({"provider": "cloudflare"}), encoding="utf-8")
    assert main(["eval-providers", "--provider-config", str(cfg)]) == 3
    out = capsys.readouterr()
    assert "최대 호출 24회" in out.out and "호출하지 않습니다" in out.err
