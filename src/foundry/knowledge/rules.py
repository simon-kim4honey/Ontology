"""R2a: 문서 근거 규칙 초안 → 실행 가능한 검사 미리보기('컴파일러').

- 초안은 엄격 JSON(schemas/rule-draft.schema.json)만 받는다. 코드·SPARQL·Turtle을 받지 않는다.
- 인용 확인: 인용한 절이 실제로 있어야 하고, 그 절에 대상 표의 이름(한글·영문)이 나와야 한다.
  아니면 '근거 불충분'으로 거부한다(모델이 지어낸 인용을 믿지 않음).
- 컴파일: 승인될 경우 어떤 검사가 생기는지 보여 준다. 이미 공통 계약·설정에 같은 검사가 있으면 '이미 있음'.
  확인 질문이 남은 초안(예: 라인 열을 모름)은 '확인 필요'. 어휘에 없는 대상은 '쓸 수 없음'.
- 저장·승인·적용은 하지 않는다(R2b). 검수 항목 자동 생성률 = 검사로 바뀐(또는 이미 있음) 초안 ÷ 인용이 확인된 초안.
"""
from __future__ import annotations

from foundry.domain.packages import CorePackage
from foundry.domain.schemas import schema_errors
from foundry.knowledge.retrieval import Passage, table_labels

LABEL = {"compiles": "검사로 바뀜", "already_enforced": "이미 있는 검사", "needs_answer": "확인 필요",
         "unsupported": "쓸 수 없음", "rejected": "근거 불충분"}


def _fk_closure(core: CorePackage, table: str, field: str) -> list[tuple[str, str]]:
    """(표, 필드)를 가리키는 외래 키를 따라 같은 키를 쓰는 표·필드를 모은다(라인 한정자를 함께 붙일 곳)."""
    out, todo = [(table, field)], [(table, field)]
    while todo:
        t, f = todo.pop()
        for other in core.constraints["tables"]:
            for fk in other["foreign_keys"]:
                if fk["ref_table"] == t and f in fk["ref_fields"]:
                    cf = fk["fields"][fk["ref_fields"].index(f)]
                    if (other["name"], cf) not in out:
                        out.append((other["name"], cf))
                        todo.append((other["name"], cf))
    return sorted(out)


def _field(core, table, field):
    t = core.table(table)
    return next((x for x in t["fields"] if x["name"] == field), None) if t else None


def compile_draft(core: CorePackage, draft: dict, headers: dict[str, list[str]]) -> dict:
    """headers: 이 데이터의 표별 원천 열(라인 열이 실제로 있는지 볼 때)."""
    k, tg = draft["kind"], draft["target"]
    if core.table(tg["table"]) is None or ("field" in tg and _field(core, tg["table"], tg["field"]) is None):
        return {"status": "unsupported", "detail": f"입력 계약에 없는 대상 {tg['table']}.{tg.get('field', '')}"}
    if k == "key_scope":
        places = _fk_closure(core, tg["table"], tg["field"])
        header = tg.get("scope_header")
        patch = [{"table": t, "field": f, "header": header or f"<{tg.get('scope_label', '범위')} 열>",
                  "separator": tg.get("separator", "/")} for t, f in places]
        checks = [f"{tg['table']} 키 유일성을 '{tg.get('scope_label', '범위')} + {tg['field']}'로 검사(키 중복 차단)",
                  f"같은 키를 가리키는 표 {len(places) - 1}개도 같은 앞붙임을 써야 함(QUALIFIER_FK_MISMATCH)",
                  "범위 값이 비면 키 빈 값으로 차단", "범위 값에 구분자가 있으면 차단(QUALIFIER_AMBIGUOUS)"]
        if not header:
            return {"status": "needs_answer", "artifact": {"mapping_qualifiers": patch}, "checks": checks,
                    "detail": draft["blocking_question"] or "범위 열을 알려 주세요"}
        missing = sorted(t for t, _ in places if t in headers and header not in headers[t])
        detail = f"이 데이터의 {', '.join(missing)} 표에 {header} 열이 없어 지금 적용하면 막혀요" if missing else ""
        return {"status": "compiles", "artifact": {"mapping_qualifiers": patch}, "checks": checks, "detail": detail}
    rules = core.table(tg["table"]).get("consistency", [])
    if k == "same_as_ref":
        rule = {"kind": "same_as_ref", "field": tg["field"], "via_fields": tg["via_fields"],
                "ref_table": tg["ref_table"], "ref_field": tg["ref_field"]}
        code = "REF_VALUE_MISMATCH"
    elif k == "acyclic":
        rule = {"kind": "acyclic", "from_fields": tg["from_fields"], "to_fields": tg["to_fields"]}
        code = "LINK_CYCLE"
    if k in ("same_as_ref", "acyclic"):
        if rule in rules:
            return {"status": "already_enforced", "artifact": {"consistency": {tg["table"]: rule}},
                    "checks": [f"{code}: 입력 계약에 같은 규칙이 이미 있어요"], "detail": ""}
        return {"status": "compiles", "artifact": {"consistency": {tg["table"]: rule}},
                "checks": [f"{code}: 어기면 입력 단계에서 차단"], "detail": ""}
    if k == "cardinality":
        f = _field(core, tg["table"], tg["field"])
        fk = any(tg["field"] in x["fields"] for x in core.table(tg["table"])["foreign_keys"])
        if f["required"] and tg.get("min", 0) <= 1 and tg.get("max") == 1 and fk:
            return {"status": "already_enforced", "artifact": {},
                    "checks": ["MISSING_VALUE·ORPHAN_FK: 필수 참조 필드라 이미 정확히 하나만 가리켜요"], "detail": ""}
        b = core.binding(tg["table"]) or {}
        prop = next((o["property"] for o in b.get("object_fields", []) if tg["field"] in o["fields"]), None) or \
            next((d["property"] for d in b.get("datatype_fields", []) if d["field"] == tg["field"]), None)
        if prop is None:
            return {"status": "unsupported", "detail": "이 필드는 사실 그래프 속성에 묶여 있지 않아요"}
        return {"status": "compiles", "artifact": {"shape": {"class": b.get("class"), "property": prop,
                                                             "min": tg.get("min", 0), "max": tg.get("max")}},
                "checks": [f"SHACL: {b.get('class')}.{prop} 개수 {tg.get('min', 0)}~{tg.get('max') or '여러'}개"],
                "detail": ""}
    # empty_ok
    if f := _field(core, tg["table"], tg["field"]):
        if f["required"]:
            return {"status": "unsupported", "detail": "필수 필드는 비어 있어도 정상으로 둘 수 없어요"}
    entry = {"table": tg["table"], "field": tg["field"]}
    if any({"table": e["table"], "field": e["field"]} == entry for e in core.quality.get("empty_ok", [])):
        return {"status": "already_enforced", "artifact": {"quality_empty_ok": entry},
                "checks": ["품질 점수 설정에 이미 '비어 있어도 정상'으로 있어요"], "detail": ""}
    return {"status": "compiles", "artifact": {"quality_empty_ok": entry},
            "checks": ["품질 점수 값 채움률에서 빼고 결과에 기록"], "detail": ""}


def check_citations(core: CorePackage, draft: dict, passages: dict[str, Passage],
                    aliases: dict[str, list[str]] | None = None) -> list[str]:
    problems = []
    if not draft["citations"]:
        return ["인용 없음"]
    labels = table_labels(core, aliases).get(draft["target"]["table"], [draft["target"]["table"]])
    for cid in draft["citations"]:
        p = passages.get(cid)
        if p is None:
            problems.append(f"없는 절 인용 {cid}")
        elif not any(n in f"{p.title}\n{p.text}" for n in labels):
            problems.append(f"{cid}에 대상({labels[0]})이 나오지 않아요")
    return problems


def build_drafts(core: CorePackage, raw: list[object], passages: list[Passage],
                 headers: dict[str, list[str]], aliases: dict[str, list[str]] | None = None) -> dict:
    index = {p.id: p for p in passages}
    items = []
    for n, d in enumerate(raw, start=1):
        errs = schema_errors(d, "rule-draft.schema.json") if isinstance(d, dict) else ["JSON 객체가 아님"]
        if errs:
            items.append({"n": n, "status": "rejected", "label": LABEL["rejected"], "problems": errs[:3]})
            continue
        problems = check_citations(core, d, index, aliases)
        if problems:
            items.append({"n": n, "kind": d["kind"], "target": d["target"], "status": "rejected",
                          "label": LABEL["rejected"], "problems": problems, "reason": d["reason"]})
            continue
        c = compile_draft(core, d, headers)
        items.append({"n": n, "kind": d["kind"], "target": d["target"], "reason": d["reason"],
                      "blocking_question": d["blocking_question"],
                      "citations": [{"id": i, "doc": index[i].doc, "title": index[i].title, "text": index[i].text,
                                     "lines": list(index[i].lines), "doc_sha256": index[i].doc_sha256}
                                    for i in d["citations"]],
                      "label": LABEL[c["status"]], **c})
    cited = [i for i in items if i["status"] != "rejected"]
    auto = [i for i in cited if i["status"] in ("compiles", "already_enforced")]
    counts = {k: sum(i["status"] == k for i in items) for k in LABEL}
    return {"items": items, "counts": counts,
            "auto_generation_rate": round(len(auto) / len(cited), 4) if cited else None,
            "note": "초안 미리보기예요. 저장·승인·적용은 하지 않아요. 검수 항목 자동 생성률 = 검사로 바뀐(또는 이미 있는) "
                    "초안 ÷ 인용이 확인된 초안"}
