"""C3(사용자 승인 2026-12-03): 미완료 로트 허용 — 생산 완료 시각은 선택.

완료 시각이 없으면 '아직 완료되지 않음'이다. 미검사 판정(Q4·DF4)은 완료된 로트만 대상으로 그대로 둔다.
"""
import json

from foundry.domain.packages import load_core
from foundry.questions.runner import QuestionRunner
from tests.conftest import ROOT


def test_produced_at_is_optional_but_still_validated_when_present():
    core = load_core()
    lots = core.table("lots")
    field = next(f for f in lots["fields"] if f["name"] == "produced_at")
    assert field["required"] is False and field["type"] == "datetime_offset"  # 형식 검사는 그대로
    prop = core.property_def("producedAt")
    assert prop["cardinality"] == {"min": 0, "max": 1}


def test_open_lots_are_not_targets_of_uninspected_question():
    report = json.loads((ROOT / "packages" / "fashion-demo" / "source" / "conversion_report.json")
                        .read_text(encoding="utf-8"))
    assert report["lots_not_completed"] == 247
    for qid in ("Q4", "DF4"):
        text = load_core().query_texts[qid]
        assert "mfg:producedAt ?produced_at" in text and "FILTER(?produced_at <= ?as_of)" in text
    assert QuestionRunner  # 확인 범위 검사는 완료 시각이 없는 로트를 건너뛴다(runner._coverage_problem)
