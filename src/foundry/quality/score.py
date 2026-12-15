"""M1: 검증을 통과한 릴리스의 RDF 품질 점수(100점 만점).

두 층으로 본다.
- 필수 조건: 입력 차단·셰이프 위반 0건, 모든 사실의 근거 연결, 고정 질문 정답 일치, 재현성. 지금의 검증 층이
  그대로 맡으며 하나라도 어기면 릴리스가 생기지 않는다(점수 없음).
- 품질 점수: 필수 조건을 통과한 뒤 '얼마나 빠짐없이 담았나'를 항목별 비율 × 배점으로 계산한다.
  분모가 0인 항목은 '해당 없음'으로 빼고 나머지 배점으로 100점을 다시 맞춘다.

계산은 릴리스의 원천 표·매핑·근거·질문 계약만 쓰며 외부 호출이 없다. 같은 릴리스면 같은 점수다.
기준선 미달은 지금은 경고만 한다(core quality.json의 on_below = warn).
"""
from __future__ import annotations

import hashlib
import json
from collections import defaultdict

from foundry.compiler.emit import vocab
from foundry.domain.packages import QUALITY_ITEMS, CorePackage
from foundry.mapping.apply import is_extension_column, qualifier_headers, source_headers

LABELS = {"columns": "원천 열 반영률", "rows": "원천 행 반영률", "questions": "질문 대상 범위",
          "values": "값 채움률", "vocabulary": "공통 어휘 사용률"}
MAX_FINDINGS = 30


def config_sha256(config: dict) -> str:
    return hashlib.sha256(json.dumps(config, sort_keys=True, ensure_ascii=False).encode("utf-8")).hexdigest()


def score_release(core: CorePackage, assets: list, mapping: dict, evidence: list[dict]) -> dict:
    """assets: ParsedTable 목록(헤더·레코드), mapping: 이번 릴리스의 승인 매핑, evidence: 사실별 근거."""
    config = core.quality
    ns = vocab(core)
    tables = {a.logical_table for a in assets}
    by_asset_cols: dict[str, set[str]] = defaultdict(set)
    by_asset_rows: dict[str, set[int]] = defaultdict(set)
    by_asset_pred_rows: dict[tuple[str, str], set[int]] = defaultdict(set)
    for e in evidence:
        loc = e["locator"]
        by_asset_cols[e["asset_id"]].update(loc["columns"])
        by_asset_rows[e["asset_id"]].add(loc["record_index"])
        by_asset_pred_rows[(e["asset_id"], e["predicate"])].add(loc["record_index"])
    mapped = {(c["target"]["table"], c["input"]["header"]) for c in mapping["columns"]} | qualifier_headers(mapping)
    excluded = {(x["table"], x["header"]): x["reason"] for x in mapping.get("excluded_columns", [])}
    findings: list[dict] = []
    counts: dict[str, tuple[int, int]] = {}

    # 1 원천 열 반영률: 근거에 한 번이라도 나온 열 ÷ (전체 열 − 사유를 적은 제외 열)
    #   개체 주소(IRI)를 만드는 키 열도 반영으로 센다. 속성만 더하는 표(describes)는 종류 사실이 없어
    #   근거 열 목록에 키 열이 빠지기 때문이다(그 표에서 사실이 하나라도 나왔을 때만).
    for a in assets:
        b = core.binding(a.logical_table)
        if b is not None and by_asset_rows[a.asset_id]:
            headers = source_headers(mapping, a.logical_table)
            by_asset_cols[a.asset_id].update(headers[f] for f in b["iri_key"] if f in headers)
    num = den = 0
    for a in sorted(assets, key=lambda x: x.asset_id):
        for h in a.headers:
            if (a.logical_table, h) in excluded:
                continue
            den += 1
            if h in by_asset_cols[a.asset_id]:
                num += 1
            else:
                why = "매핑 없음" if (a.logical_table, h) not in mapped else "값이 있는 행 없음"
                findings.append({"item": "columns", "message": f"{a.logical_table} 표의 {h} 열이 반영되지 않았어요({why})",
                                 "table": a.logical_table, "column": h})
    counts["columns"] = (num, den)

    # 2 원천 행 반영률: 사실이 하나라도 나온 행 ÷ 올린 행
    num = den = 0
    for a in sorted(assets, key=lambda x: x.asset_id):
        got = len(by_asset_rows[a.asset_id] & set(range(1, len(a.records) + 1)))
        num, den = num + got, den + len(a.records)
        if got < len(a.records):
            findings.append({"item": "rows", "message": f"{a.logical_table} 표 {len(a.records) - got}개 행에서 사실이 나오지 않았어요",
                             "table": a.logical_table})
    counts["rows"] = (num, den)

    # 3 질문 대상 범위: 필요한 표가 모두 있는 질문 ÷ 이 프로젝트에 해당하는 질문
    #   공통 질문은 늘 해당, 업종 질문은 그 업종 표를 하나라도 올렸을 때만 해당,
    #   조건부 질문(설정 conditional_questions, 예: 일련번호 DF)은 지정 표 중 하나를 올렸을 때만 해당
    used_pkgs = {core.owner[t] for t in tables if t in core.owner}
    conditional = config.get("conditional_questions", {})
    num = den = 0
    for qid in sorted(core.questions):
        pkg = core.owner.get(qid)
        if pkg is not None and pkg not in used_pkgs:
            continue
        if qid in conditional and not set(conditional[qid]) & tables:
            continue
        den += 1
        missing = sorted(set(core.questions[qid].get("requires_tables", [])) - tables)
        if missing:
            findings.append({"item": "questions", "message": f"{qid} 질문에 필요한 표가 없어요: {', '.join(missing)}",
                             "question_id": qid})
        else:
            num += 1
    counts["questions"] = (num, den)

    # 4 값 채움률: 선택 필드(계약 required=false)가 묶인 속성마다, 값 사실이 있는 행 ÷ 전체 행
    #   '비어 있어도 정상'으로 선언한 필드(설정 empty_ok, 사유 필수)는 빼고 결과에 기록한다
    empty_ok = {(e["table"], e["field"]) for e in config.get("empty_ok", [])}
    num = den = 0
    for a in sorted(assets, key=lambda x: x.asset_id):
        b, contract = core.binding(a.logical_table), core.table(a.logical_table)
        if b is None or contract is None or not a.records:
            continue
        optional = {f["name"] for f in contract["fields"] if not f["required"]}
        props = [(d["property"], [d["field"]]) for d in b["datatype_fields"]] + \
                [(o["property"], o["fields"]) for o in b["object_fields"]]
        for prop, fields in props:
            if not set(fields) & optional or any((a.logical_table, f) in empty_ok for f in fields):
                continue
            got = len(by_asset_pred_rows[(a.asset_id, str(ns[prop]))])
            num, den = num + got, den + len(a.records)
            if got * 2 < len(a.records):  # 절반도 안 채워진 속성만 알린다
                findings.append({"item": "values", "message": f"{a.logical_table} 표의 {prop} 값이 {got}/{len(a.records)}행에만 있어요",
                                 "table": a.logical_table, "property": prop})
    counts["values"] = (num, den)

    # 5 공통 어휘 사용률: 공통·업종 어휘로 연결한 열 ÷ 연결한 전체 열(고객 확장 어휘 비중이 클수록 낮음)
    cols = [c for c in mapping["columns"] if c["target"]["table"] in tables]
    ext = [c for c in cols if is_extension_column(c)]
    counts["vocabulary"] = (len(cols) - len(ext), len(cols))
    if ext:
        findings.append({"item": "vocabulary", "message": f"고객 확장 어휘로 연결한 열 {len(ext)}개: "
                         + ", ".join(sorted(f"{c['target']['table']}.{c['input']['header']}" for c in ext))})

    weights = config["weights"]
    applicable = {k: v for k, v in counts.items() if v[1] > 0}
    total_w = sum(weights[k] for k in applicable)
    items = []
    score = 0.0
    for k in QUALITY_ITEMS:
        n, d = counts[k]
        ratio = n / d if d else None
        points = weights[k] * ratio * 100 / total_w if ratio is not None and total_w else None
        score += points or 0.0
        items.append({"id": k, "label": LABELS[k], "weight": weights[k], "numerator": n, "denominator": d,
                      "ratio": None if ratio is None else round(ratio, 4),
                      "points": None if points is None else round(points, 2), "applicable": d > 0})
    score = round(score, 1)
    order = {k: i for i, k in enumerate(QUALITY_ITEMS)}
    findings.sort(key=lambda f: (order[f["item"]], f["message"]))
    return {
        "schema_version": "1",
        "score": score,
        "threshold": config["threshold"],
        "on_below": config["on_below"],
        "meets_threshold": score >= config["threshold"],
        "config_sha256": config_sha256(config),
        "gates": {"passed": True, "note": "입력 차단·셰이프 위반 0건, 근거 연결, 고정 질문 정답 일치를 통과한 릴리스"},
        "items": items,
        "empty_ok": [e for e in config.get("empty_ok", []) if e["table"] in tables],
        "excluded_columns": [{"table": t, "header": h, "reason": r} for (t, h), r in sorted(excluded.items())
                             if t in tables],
        "findings": findings[:MAX_FINDINGS],
        "findings_total": len(findings),
    }
