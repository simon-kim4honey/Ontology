"""Q8(T4): 업무 영향 기반 질문 선별. 결정이 필요한 AI 후보마다 '승인하면 고정 질문의 답이 어떻게 달라지는지'를
가정 컴파일로 계산해, 결과가 바뀌는 후보만 현장 질문으로 올리고 나머지는 이유와 함께 분류한다.

원칙
- 읽기 전용 가정 계산이다. 후보 상태·릴리스를 바꾸지 않고, 아무것도 자동 승인하지 않는다.
- 비교 기준: 대기 후보를 모두 승인했다고 가정한 상태(ALL)에서 그 후보 하나만 뺐을 때(ALL−p)와의 차이.
  ALL−p가 막히면 다른 후보가 그 후보를 필요로 하는 것(함께 승인). ALL 자체가 막히면 하나씩 더해 본다.
- 질문 입력은 두 그래프의 로트·확인 범위 경계에서 도출(영향 분석과 같은 규칙), 기대값을 만들지 않는다.
"""
from __future__ import annotations

from foundry.domain.model import Project, SourceInput
from foundry.domain.packages import CorePackage
from foundry.mapping.extension import assemble
from foundry.pipeline import run_pipeline
from foundry.releases.impact import _answers, _diff_answers, question_cases

PRIORITY = {"ask": 0, "together": 1, "blocked": 2, "batch": 3, "hold": 4}
LABEL = {"ask": "현장 확인 필요", "together": "함께 승인해야 함", "blocked": "이대로는 쓸 수 없음",
         "batch": "답 변화 없음(일괄 검토 가능)", "hold": "보류 유지(질문 불필요)"}


def _sim(core, project, sources, base_mapping, items, coverage, data_base):
    mapping, ext, issues = assemble(core, project, base_mapping, items, base_mapping["version"])
    r = run_pipeline(project, sources, mapping, core, coverage=coverage, data_base=data_base, extension=ext,
                     approval_issues=issues)
    return r


def _describe(p: dict) -> str:
    x = p["payload"]
    if p["kind"] == "column_mapping":
        t = x["target"]
        return f"{x['input']['header']} 열 → {t['table']}.{t.get('field') or t.get('extension_property')}"
    if p["kind"] in ("add_property", "add_class"):
        return f"새 {'속성' if p['kind'] == 'add_property' else '개념'} {x['label_ko']}({x['name']})"
    return f"{x['target_class']}의 {x['property']} 규칙({x['min_count']}~{x['max_count'] if x['max_count'] is not None else '여러'}개)"


def _question_text(p: dict, changes: list[dict]) -> str:
    first = changes[0]
    inputs = ", ".join(f"{k}={v}" for k, v in first["inputs"].items()) or "입력 없음"
    gist = []
    if first["status_before"] != first["status_after"]:
        gist.append(f"상태 {first['status_before']}→{first['status_after']}")
    if first["added_rows"]:
        gist.append(f"생기는 행 {len(first['added_rows'])}개")
    if first["removed_rows"]:
        gist.append(f"사라지는 행 {len(first['removed_rows'])}개")
    more = f" 외 {len(changes) - 1}건의 답도 달라져요." if len(changes) > 1 else ""
    ask = f" 확인 질문: {p['payload']['blocking_question']}" if p["payload"].get("blocking_question") else ""
    return (f"'{_describe(p)}'을(를) 승인하면 {first['question_id']}({inputs})의 답이 달라져요"
            f"({', '.join(gist)}).{more} 현장에서 이 해석이 맞는지 확인해 주세요.{ask}")


def build_queue(core: CorePackage, project: Project, sources: list[SourceInput], base_mapping: dict,
                approved: list[tuple[str, int, dict]], pending: list[dict], coverage: dict | None,
                data_base: str) -> dict:
    """pending: {id, revision, kind, basis, state, payload}. approved: (id, revision, payload)."""
    items = lambda ps: approved + [(p["id"], p["revision"], p["payload"]) for p in ps]  # noqa: E731
    base = _sim(core, project, sources, base_mapping, approved, coverage, data_base)
    every = _sim(core, project, sources, base_mapping, items(pending), coverage, data_base)
    runs = {}
    for p in pending:
        if every.status == "validated":
            runs[p["id"]] = ("leave_one_out", _sim(core, project, sources, base_mapping,
                                                   items([q for q in pending if q["id"] != p["id"]]), coverage,
                                                   data_base), every)
        else:
            runs[p["id"]] = ("add_one", base, _sim(core, project, sources, base_mapping, items([p]), coverage,
                                                   data_base))
    graphs = [r.compiled.facts for r in [base, every] + [x for _, a, b in runs.values() for x in (a, b)]
              if r.status == "validated"]
    cases = question_cases(core, graphs, [coverage]) if graphs else []
    tables = {s.logical_table for s in sources}
    cache: dict[int, list[dict]] = {}

    def answers(r):
        if id(r) not in cache:
            cache[id(r)] = _answers(core, r.compiled.facts, coverage, cases, tables)
        return cache[id(r)]

    out = []
    for p in pending:
        how, without, with_ = runs[p["id"]]
        entry = {"proposal_id": p["id"], "revision": p["revision"], "kind": p["kind"], "basis": p["basis"],
                 "state": p["state"], "summary": _describe(p), "method": how, "changes": [], "facts_delta": None}
        if with_.status != "validated":
            entry["category"] = "blocked"
            entry["reason"] = "이 후보를 넣으면 검증이 막혀요: " + ", ".join(sorted({i.code for i in with_.issues}))
        elif without.status != "validated":
            entry["category"] = "together"
            needs = sorted({i.code for i in without.issues})
            entry["reason"] = "다른 대기 후보가 이 후보를 필요로 해요. 빼면 검증이 막혀요: " + ", ".join(needs)
        else:
            changes = [d for d in _diff_answers(core, cases, answers(without), answers(with_)) if d["changed"]]
            entry["changes"] = changes
            entry["facts_delta"] = len(with_.compiled.facts) - len(without.compiled.facts)
            if changes:
                entry["category"] = "ask"
                entry["reason"] = _question_text(p, changes)
            elif p["basis"] == "hypothesis" or p["state"] == "needs_answer":
                entry["category"] = "hold"
                entry["reason"] = ("근거 없는 가설이고 고정 질문의 답도 바꾸지 않아요. 지금은 현장에 묻지 않고 보류해요"
                                   + (f"(확인 질문은 남겨 둠: {p['payload']['blocking_question']})"
                                      if p["payload"].get("blocking_question") else "") + ".")
            else:
                entry["category"] = "batch"
                entry["reason"] = (f"고정 질문의 답은 그대로이고 사실만 {entry['facts_delta']:+d}개 달라져요. "
                                   "근거를 보고 한꺼번에 검토할 수 있어요(승인은 사람이 해요).")
        entry["label"] = LABEL[entry["category"]]
        out.append(entry)
    out.sort(key=lambda e: (PRIORITY[e["category"]], -len(e["changes"]), e["proposal_id"]))
    counts = {k: sum(e["category"] == k for e in out) for k in PRIORITY}
    return {"items": out, "counts": counts, "cases": len(cases),
            "baseline": {"approved": len(approved), "status": base.status,
                         "all_pending_status": every.status},
            "note": "가정 계산이에요. 후보 상태와 배포된 버전은 바뀌지 않아요."}

