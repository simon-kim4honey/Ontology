"""X2 인수: 사건 재현 지표(T2).

- 독립 정답 대조 결과에 정확도·자동 확정률·보류율·확정 중 정확도·잘못된 자동 확정을 함께 낸다
- 일부러 정답 하나를 틀리게 바꾸면(시험 안에서만) 정확도가 계산대로 내려가고 잘못된 확정 1건으로 잡히며,
  검증이 막힌 실행에서도 지표가 나온다
- validation.json·리포트·컴파일 결과에 실린다
"""
import json

import pytest

from foundry.domain.model import Project, SourceInput
from foundry.domain.packages import load_core, load_industry
from foundry.pipeline import run_pipeline, write_run
from foundry.releases.service import FoundryService
from foundry.validation.regression import replay_metrics


@pytest.fixture(scope="module")
def core():
    return load_core()


def _run(core, files=None):
    pkg = load_industry("defense-demo")
    src = [SourceInput(t, p.read_bytes(), "synthetic", pkg.sample_key_namespace("base"))
           for t, p in sorted(pkg.sample_paths("base").items())]
    return run_pipeline(Project("x2", "demo"), src, pkg.mapping, core, coverage=pkg.coverage("base"),
                        regression_dataset=["defense-demo/base"],
                        expectation_files=files if files is not None else pkg.expectation_files("base"))


def test_metrics_on_approved_answers(core):
    r = _run(core)
    rp = r.validation["replay"]
    held = sum(q["actual"]["status"] == "undetermined" for q in r.question_results)
    assert rp["cases"] == len(r.question_results) == 27 and rp["accuracy"] == 1.0
    assert rp["hold_rate"] == round(held / 27, 4) and rp["auto_confirm_rate"] == round((27 - held) / 27, 4)
    assert rp["confirmed_accuracy"] == 1.0 and rp["wrong_confirmations"] == [] and rp["wrong_holds"] == []


def test_wrong_answer_lowers_accuracy_and_is_a_wrong_confirmation(tmp_path, core):
    pkg = load_industry("defense-demo")
    files = []
    for f in pkg.expectation_files("base"):
        if f.name == "Q5_K1_L0001.json":  # 시험 안에서만 정답 하나를 틀리게(저장소 파일은 그대로)
            d = json.loads(f.read_text(encoding="utf-8"))
            d["expected"]["rows"][0]["equipment_id"] = "XX-99"
            f = tmp_path / f.name
            f.write_text(json.dumps(d, ensure_ascii=False), encoding="utf-8")
        files.append(f)
    r = _run(core, files)
    rp = r.validation["replay"]
    assert r.status == "blocked"  # 정답과 다르면 여전히 배포 불가
    assert rp["accuracy"] == round(26 / 27, 4) and rp["wrong_confirmations"] == ["Q5_K1_L0001"]
    assert rp["confirmed_accuracy"] < 1.0


def test_metrics_edge_cases():
    assert replay_metrics([]) is None
    held_wrong = [{"case_id": "a", "passed": False, "actual": {"status": "undetermined"}},
                  {"case_id": "b", "passed": True, "actual": {"status": "undetermined"}}]
    rp = replay_metrics(held_wrong)
    assert rp["auto_confirm_rate"] == 0.0 and rp["hold_rate"] == 1.0 and rp["confirmed_accuracy"] is None
    assert rp["wrong_holds"] == ["a"] and rp["accuracy"] == 0.5


def test_metrics_in_bundle_report_and_service(tmp_path, core):
    r = _run(core)
    run_dir = write_run(r, tmp_path / "out", core, None)
    assert json.loads((run_dir / "validation.json").read_text(encoding="utf-8"))["replay"] == r.validation["replay"]
    assert "## 사건 재현 지표" in (run_dir / "report.md").read_text(encoding="utf-8")
    svc = FoundryService(tmp_path / "store", core)
    pkg = load_industry("defense-demo")
    p = svc.create_project("x2", "demo")["id"]
    ids = [svc.add_source(p, t, pkg.sample_key_namespace("base"), path.read_bytes(), "synthetic")["id"]
           for t, path in sorted(pkg.sample_paths("base").items())]
    out = svc.compile(p, ids, pkg.mapping, [], regression_dataset=["defense-demo/base"],
                      expectation_files=pkg.expectation_files("base"), coverage=pkg.coverage("base"))
    assert out["replay"]["cases"] == 27
    no_reg = svc.compile(p, ids, pkg.mapping, [])
    assert no_reg["replay"] is None  # 회귀를 돌리지 않으면 지표 없음
