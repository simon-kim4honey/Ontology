"""질의 층 검증: 사람이 작성한 고정 기대값과 실행 결과를 식별자 기준으로 비교한다(기대값을 생성하지 않음)."""
from __future__ import annotations

import json
from pathlib import Path

from foundry.domain.model import Issue
from foundry.domain.packages import CorePackage
from foundry.domain.paths import REPO_ROOT
from foundry.domain.schemas import schema_errors
from foundry.questions.runner import QuestionRunner


class ExpectationError(ValueError):
    pass


def load_expectations(core: CorePackage, dataset: str | list[str],
                      files: list[Path] | tuple = ()) -> list[dict]:
    """dataset: 하나 또는 여러 회귀 데이터셋 이름. files: 업종 패키지에 둔 독립 정답 파일(사람 작성)."""
    datasets = {dataset} if isinstance(dataset, str) else set(dataset)
    paths = [REPO_ROOT / rel for qid in sorted(core.questions) for rel in core.questions[qid]["expected_results"]]
    out, seen = [], set()
    for path in paths + [Path(f) for f in files]:
        exp = json.loads(path.read_text(encoding="utf-8"))
        errs = schema_errors(exp, "expected-result.schema.json")
        if errs or exp["question_id"] not in core.questions:
            raise ExpectationError(f"{path.name}: {errs or '알 수 없는 질문'}")
        if exp["dataset"] in datasets and (exp["dataset"], exp["case_id"]) not in seen:
            seen.add((exp["dataset"], exp["case_id"]))
            out.append(exp)
    return sorted(out, key=lambda e: (e["question_id"], e["case_id"]))


def compare(core: CorePackage, exp: dict, actual: dict) -> str | None:
    contract = core.questions[exp["question_id"]]
    cols = [c["name"] for c in contract["returns"]["columns"]]
    if actual["status"] != exp["expected"]["status"]:
        return f"status {actual['status']} != {exp['expected']['status']}"
    want = [tuple(r[c] for c in cols) for r in exp["expected"]["rows"]]
    got = [tuple(r[c] for c in cols) for r in actual["rows"]]
    if contract["ordering"]["ordered"]:
        ok = want == got
    else:  # 빈 값(None)이 섞여도 정렬할 수 있게
        key = lambda row: tuple((v is None, v or "") for v in row)  # noqa: E731
        ok = sorted(want, key=key) == sorted(got, key=key)
    return None if ok else f"rows {got} != {want}"


def run_regression(core: CorePackage, runner: QuestionRunner, dataset: str | list[str],
                   files: list[Path] | tuple = ()) -> tuple[list[Issue], list[dict]]:
    issues, results = [], []
    expectations = load_expectations(core, dataset, files)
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


def replay_metrics(results: list[dict]) -> dict | None:
    """X2(T2): 독립 정답 대조 결과를 정확도만이 아니라 자동 확정률·보류율과 함께 본다.
    어려운 건을 모두 보류하면 확정한 건의 정확도는 높아 보여도 자동화 효과는 낮기 때문이다."""
    if not results:
        return None
    total = len(results)
    answered = [r for r in results if r["actual"]["status"] == "answered"]
    held = [r for r in results if r["actual"]["status"] == "undetermined"]
    ratio = lambda n, d: round(n / d, 4) if d else None  # noqa: E731
    return {
        "cases": total,
        "accuracy": ratio(sum(r["passed"] for r in results), total),
        "auto_confirm_rate": ratio(len(answered), total),
        "hold_rate": ratio(len(held), total),
        "confirmed_accuracy": ratio(sum(r["passed"] for r in answered), len(answered)),
        "wrong_confirmations": sorted(r["case_id"] for r in answered if not r["passed"]),
        "wrong_holds": sorted(r["case_id"] for r in held if not r["passed"]),
        "note": "독립 검수 사건 = 승인된 독립 정답 사례. 잘못된 자동 확정은 0건이 목표",
    }
