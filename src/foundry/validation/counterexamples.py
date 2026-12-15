"""X1: 반례 시나리오 실행기(T3). 정상 샘플에 연결이 틀어지기 쉬운 조건을 주입하고 기대 결과와 비교한다.

- 시나리오는 코드가 아니라 JSON 선언이다(add_column·append_row·set_value). 원천 CSV 바이트만 바꾼다.
- 기대 결과는 두 가지: {"blocked": 코드}(그 코드로 막혀야 함) 또는 {"expected_case": 독립 정답 ID}
  (검증을 통과하고 그 질문이 승인된 정답과 같아야 함). 새 정답을 만들지 않는다.
- kind=error는 '주입 오류'(탐지율), kind=control은 '정상 유지'(정상 유지율)로 따로 센다.
- 외부 호출 없음. 같은 입력이면 같은 결과.
"""
from __future__ import annotations

import csv
import io
import json
from pathlib import Path

from foundry.domain.model import Project, SourceInput
from foundry.domain.packages import CorePackage, IndustryPackage
from foundry.pipeline import run_pipeline
from foundry.questions.runner import QuestionRunner
from foundry.validation.regression import compare

OPS = {"add_column": {"table", "header", "value"}, "append_row": {"table", "row"},
       "set_value": {"table", "where", "set"}}
SCENARIO_KEYS = {"id", "kind", "title_ko", "mutations", "expect", "basis"}
OPTIONAL_KEYS = {"review", "mapping_patch"}  # review: draft면 기대 결과가 사용자 검토 대기


class ScenarioError(ValueError):
    pass


def scenario_path(pkg: IndustryPackage, sample: str) -> Path:
    return pkg.root / "counterexamples" / f"{sample}.json"


def load_scenarios(pkg: IndustryPackage, sample: str) -> dict:
    doc = json.loads(scenario_path(pkg, sample).read_text(encoding="utf-8"))
    if doc.get("schema_version") != "1" or not isinstance(doc.get("scenarios"), list):
        raise ScenarioError("schema_version '1'과 scenarios 목록이 필요해요")
    seen = set()
    for s in doc["scenarios"]:
        if not SCENARIO_KEYS <= set(s) <= SCENARIO_KEYS | OPTIONAL_KEYS or s["kind"] not in ("error", "control") \
                or s["id"] in seen or s.get("review", "approved") not in ("approved", "draft"):
            raise ScenarioError(f"시나리오 형식 오류: {s.get('id')}")
        seen.add(s["id"])
        for m in s["mutations"]:
            if m.get("op") not in OPS or set(m) - {"op"} != OPS[m["op"]]:
                raise ScenarioError(f"{s['id']}: 알 수 없는 주입 {m}")
        e = s["expect"]
        if not (set(e) == {"blocked"} or set(e) in ({"expected_case"}, {"expected_case", "inputs"})
                or set(e) == {"question", "inputs", "status", "rows"}):
            raise ScenarioError(f"{s['id']}: expect는 blocked, expected_case(+inputs) 또는 question·inputs·status·rows")
        if "mapping_patch" in s:
            mp = s["mapping_patch"]
            if not isinstance(mp, dict) or set(mp) != {"qualify"} or not isinstance(mp["qualify"], list) \
                    or not all(isinstance(q, dict) and set(q) == {"table", "field", "header", "separator"}
                               for q in mp["qualify"]):
                raise ScenarioError(f"{s['id']}: mapping_patch는 qualify 목록(table·field·header·separator)만")
    return doc


def _apply(tables: dict[str, bytes], mutations: list[dict]) -> dict[str, bytes]:
    out = dict(tables)
    for m in mutations:
        t = m["table"]
        if t not in out:
            raise ScenarioError(f"샘플에 없는 표 {t}")
        text = out[t].decode("utf-8-sig")
        reader = csv.DictReader(io.StringIO(text))
        headers, rows = list(reader.fieldnames or []), list(reader)
        if m["op"] == "add_column":
            if m["header"] in headers:
                raise ScenarioError(f"{t}: 이미 있는 열 {m['header']}")
            headers.append(m["header"])
            for r in rows:
                r[m["header"]] = m["value"]
        elif m["op"] == "append_row":
            unknown = set(m["row"]) - set(headers)
            if unknown:
                raise ScenarioError(f"{t}: 없는 열 {sorted(unknown)}")
            rows.append({h: m["row"].get(h, "") for h in headers})
        else:
            hits = [r for r in rows if all(r.get(k) == v for k, v in m["where"].items())]
            if not hits:
                raise ScenarioError(f"{t}: 조건에 맞는 행 없음 {m['where']}")
            for r in hits:
                r.update(m["set"])
        buf = io.StringIO()
        w = csv.DictWriter(buf, fieldnames=headers, lineterminator="\n")
        w.writeheader()
        w.writerows(rows)
        out[t] = buf.getvalue().encode("utf-8")
    return out


def _patched_mapping(mapping: dict, patch: dict | None) -> dict:
    """L1: 시나리오가 선언한 키 한정자를 매핑 사본에 붙인다(저장소 매핑은 그대로). 대상 열이 없으면 거부."""
    if not patch:
        return mapping
    m = json.loads(json.dumps(mapping))
    for q in patch["qualify"]:
        cols = [c for c in m["columns"] if c["target"].get("field") == q["field"] and c["target"]["table"] == q["table"]]
        if len(cols) != 1:
            raise ScenarioError(f"매핑에 {q['table']}.{q['field']} 열이 없어요")
        cols[0]["qualifier"] = {"header": q["header"], "separator": q["separator"]}
    return m


def run_counterexamples(core: CorePackage, pkg: IndustryPackage, sample: str) -> dict:
    doc = load_scenarios(pkg, sample)
    ns = pkg.sample_key_namespace(sample)
    base = {t: p.read_bytes() for t, p in sorted(pkg.sample_paths(sample).items())}
    cases = {}
    for f in pkg.expectation_files(sample):
        e = json.loads(f.read_text(encoding="utf-8"))
        cases[e["case_id"]] = e
    coverage = pkg.coverage(sample)
    results = []
    for s in doc["scenarios"]:
        tables = _apply(base, s["mutations"])
        sources = [SourceInput(t, data, "synthetic", ns) for t, data in sorted(tables.items())]
        r = run_pipeline(Project("x1", "demo"), sources, _patched_mapping(pkg.mapping, s.get("mapping_patch")), core,
                         coverage=coverage)
        codes = sorted({i.code for i in r.issues})
        e = s["expect"]
        if "blocked" in e:
            ok = r.status == "blocked" and e["blocked"] in codes
            detail = f"막힘: {', '.join(codes)}" if r.status == "blocked" else "막히지 않고 검증을 통과함"
        else:
            if "question" in e:  # 시나리오 구성상 정해지는 기대(review로 승인 여부 표시)
                case = {"question_id": e["question"], "inputs": e["inputs"],
                        "expected": {"status": e["status"], "rows": e["rows"]}}
            else:
                case = cases.get(e["expected_case"])
                if case is None:
                    raise ScenarioError(f"{s['id']}: 독립 정답 {e['expected_case']} 없음")
                if "inputs" in e:  # 같은 정답을 다른 키 표현(예: 라인 한정 로트 번호)으로 묻는다
                    case = dict(case, inputs=e["inputs"])
            if r.status != "validated":
                ok, detail = False, f"검증이 막힘: {', '.join(codes)}"
            else:
                runner = QuestionRunner(core, r.compiled.facts, r.compiled.evidence, r.run_id, coverage,
                                        tables={a.logical_table for a in r.compiled.assets})
                actual = runner.run(case["question_id"], case["inputs"])
                problem = compare(core, case, actual)
                ok = problem is None
                detail = f"{case['question_id']} {actual['status']} · 승인 정답과 " + ("같음" if ok else f"다름({problem})")
        results.append({"id": s["id"], "kind": s["kind"], "title_ko": s["title_ko"], "basis": s["basis"],
                        "review": s.get("review", "approved"),
                        "expect": e, "outcome": "detected" if ok and s["kind"] == "error" else
                        "held" if ok else "missed", "detail": detail})
    err = [x for x in results if x["kind"] == "error"]
    ctl = [x for x in results if x["kind"] == "control"]
    rate = lambda xs, k: round(sum(x["outcome"] == k for x in xs) / len(xs), 4) if xs else None  # noqa: E731
    return {"schema_version": "1", "dataset": doc["dataset"], "author": doc["author"], "results": results,
            "summary": {"errors_total": len(err), "errors_detected": sum(x["outcome"] == "detected" for x in err),
                        "detection_rate": rate(err, "detected"), "controls_total": len(ctl),
                        "controls_held": sum(x["outcome"] == "held" for x in ctl), "control_rate": rate(ctl, "held"),
                        "missed": [x["id"] for x in results if x["outcome"] == "missed"]}}
