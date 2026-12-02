"""질의 층 검증: 사람이 작성한 고정 기대값과 실행 결과를 식별자 기준으로 비교한다(기대값을 생성하지 않음)."""
from __future__ import annotations

import json

from foundry.domain.model import Issue
from foundry.domain.packages import CorePackage
from foundry.domain.paths import REPO_ROOT
from foundry.questions.runner import QuestionRunner


def load_expectations(core: CorePackage, dataset: str | list[str]) -> list[dict]:
    """dataset: 하나 또는 여러 회귀 데이터셋 이름(샘플이 여러 데이터셋의 원천을 그대로 포함할 때)."""
    datasets = {dataset} if isinstance(dataset, str) else set(dataset)
    out = []
    for qid in sorted(core.questions):
        for rel in core.questions[qid]["expected_results"]:
            exp = json.loads((REPO_ROOT / rel).read_text(encoding="utf-8"))
            if exp["dataset"] in datasets:
                out.append(exp)
    return out


def compare(core: CorePackage, exp: dict, actual: dict) -> str | None:
    contract = core.questions[exp["question_id"]]
    cols = [c["name"] for c in contract["returns"]["columns"]]
    if actual["status"] != exp["expected"]["status"]:
        return f"status {actual['status']} != {exp['expected']['status']}"
    want = [tuple(r[c] for c in cols) for r in exp["expected"]["rows"]]
    got = [tuple(r[c] for c in cols) for r in actual["rows"]]
    if contract["ordering"]["ordered"]:
        ok = want == got
    else:
        ok = sorted(want) == sorted(got)
    return None if ok else f"rows {got} != {want}"


def run_regression(core: CorePackage, runner: QuestionRunner,
                   dataset: str | list[str]) -> tuple[list[Issue], list[dict]]:
    issues, results = [], []
    expectations = load_expectations(core, dataset)
    if not expectations:
        issues.append(Issue("query", "NO_EXPECTATIONS", f"데이터셋 {dataset} 기대값 없음"))
    for exp in expectations:
        actual = runner.run(exp["question_id"], exp["inputs"])
        problem = compare(core, exp, actual)
        results.append({"case_id": exp["case_id"], "question_id": exp["question_id"], "inputs": exp["inputs"],
                        "passed": problem is None, "actual": actual, **({"problem": problem} if problem else {})})
        if problem:
            issues.append(Issue("query", "EXPECTATION_MISMATCH", f"{exp['case_id']}: {problem}"))
    return issues, results
