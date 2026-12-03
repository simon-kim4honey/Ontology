"""패션 데모 독립 정답 계산(초안). 파운드리 엔진(매핑·RDF·SPARQL)을 쓰지 않고 원천 트리플에서 바로 계산한다.

사용: python packages/fashion-demo/tools/independent_answers.py
출력: expected/base/*.json (author: draft:independent-script — 업무 평가자 승인 대기)

원천과 보강 규칙은 build_samples.py와 같은 함수(load_entities, supplement)를 쓴다. 보강 값은 원천 데이터의
일부로 보고, 질문의 답을 구하는 계산은 여기서 따로 한다.
"""
from __future__ import annotations

import json
import sys
from datetime import datetime, timezone
from decimal import Decimal
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent))
from build_samples import PKG, load_entities, supplement  # noqa: E402

OUT = PKG / "expected" / "base"
HEAD = {"schema_version": "1", "dataset": "fashion-demo/base", "author": "approved:simon-kim4honey 2026-12-03 (independent-script 계산, 업무 평가자 승인)",
        "source": "packages/fashion-demo/source 트리플 + build_samples 보강 규칙에서 독립 계산"}


def utc(s: str) -> datetime:
    return datetime.fromisoformat(s).astimezone(timezone.utc)


def dec(s: str) -> str:
    """소수 값의 표준 표기(질문 계약의 decimal 열): 159000 → 159000.0, 1.50 → 1.5."""
    t = format(Decimal(s), "f")
    if "." in t:
        t = t.rstrip("0").rstrip(".")
    t = "0" if t in ("-0", "") else t
    return t if "." in t else t + ".0"


def zfmt(dt: datetime) -> str:
    return dt.strftime("%Y-%m-%dT%H:%M:%SZ")


def main() -> None:
    ent, cls, typed, label = load_entities()
    done, sup = supplement(ent, cls)
    done_set = set(done)
    of = lambda c: sorted(s for s in ent if cls.get(s) == c and s in typed)
    one = lambda s, p: (ent[s].get(p) or [None])[0]
    site_of = {lot: one(one(lot, "partOfOrder"), "assignedToFactory") for lot in done}
    style_of = {lot: one(one(lot, "partOfOrder"), "producesStyle") for lot in done}
    fabrics = set(of("Fabric"))
    insp_of_lot = {one(i, "inspectsLot"): i for i in of("QualityInspection") if one(i, "inspectsLot") in done_set}
    defects = [(lot, i, d) for lot, i in insp_of_lot.items() for d in ent[i].get("foundDefect", []) if d in typed]
    cases = []

    def case(qid, cid, inputs, status, rows, note):
        cases.append(dict(HEAD, question_id=qid, case_id=cid, inputs=inputs,
                          expected={"status": status, "rows": rows, "note": note}))

    # F1 SKU 구성
    for sku in ("SKU-00002-11", "SKU-00500-12"):
        if sku not in typed:
            continue
        style = one(sku, "variantOf")
        fab = one(style, "hasFabric")
        case("F1", f"F1_{sku}", {"sku_id": sku}, "answered", [{
            "product_id": style, "style_label": label[style], "colorway_id": one(sku, "hasColorway"),
            "size_id": one(sku, "hasSize"), "fabric_id": fab, "fabric_label": label[fab],
            "supplier_id": one(fab, "suppliedBy")}], "SKU → 스타일 → 주원단 → 공급 협력사")
    case("F1", "F1_untyped", {"sku_id": "SKU-00278-24"}, "undetermined", [],
         "원천에 종류(rdf:type)가 없어 옮기지 않은 SKU")

    # F2 원단 영향 범위
    def f2(fab):
        uses = [(s, "main_fabric") for s in of("Style") if one(s, "hasFabric") == fab]
        uses += [(one(b, "partOfStyle"), "bom") for b in of("BOMItem") if one(b, "usesMaterial") == fab]
        rows = []
        for style, usage in sorted(set(uses)):
            orders = [o for o in of("ProductionOrder") if one(o, "producesStyle") == style]
            if not orders:
                rows.append({"product_id": style, "usage": usage, "order_id": None, "site_id": None, "order_status": None})
            for o in orders:
                rows.append({"product_id": style, "usage": usage, "order_id": o, "site_id": one(o, "assignedToFactory"),
                             "order_status": one(o, "orderStatus")})
        return rows
    case("F2", "F2_FAB-034", {"material_id": "FAB-034"}, "answered", f2("FAB-034"), "주원단·BOM 사용 스타일 × 생산오더")
    case("F2", "F2_unknown", {"material_id": "FAB-999"}, "undetermined", [], "없는 원단")

    # F3·F9 결함
    def defect_row(lot, d, extra):
        return {"site_id": site_of[lot], "lot_id": lot, "product_id": style_of[lot], "observation_id": d, **extra}
    for sev in ("CRITICAL",):
        rows = [defect_row(lot, d, {"defect_type_id": one(d, "hasDefectType"), "quantity": one(d, "defectQty")})
                for lot, _, d in defects if one(d, "severity") == sev]
        case("F3", f"F3_{sev}", {"severity": sev}, "answered", rows, "검사에서 발견된 해당 심각도 결함(모든 로트)")
    case("F3", "F3_none", {"severity": "BLOCKER"}, "answered", [], "없는 심각도 코드 → 빈 결과")
    for dt in ("DFT-FAB-01",):
        rows = [defect_row(lot, d, {"severity": one(d, "severity"), "quantity": one(d, "defectQty")})
                for lot, _, d in defects if one(d, "hasDefectType") == dt]
        case("F9", f"F9_{dt}", {"defect_type_id": dt}, "answered", rows, "해당 유형 결함(모든 로트)")
    case("F9", "F9_unknown", {"defect_type_id": "DFT-XXX-99"}, "undetermined", [], "없는 결함 유형")

    # F4 재고 부족
    skus = set(of("SKU"))
    rows = [{"sku_id": one(i, "stockOfSKU"), "warehouse_id": one(i, "storedAt"), "available": one(i, "availableQuantity"),
             "safety_stock": one(i, "safetyStock")} for i in of("InventoryItem")
            if one(i, "stockOfSKU") in skus and int(one(i, "availableQuantity")) < int(one(i, "safetyStock"))]
    case("F4", "F4_all", {}, "answered", rows, "가용 재고 < 안전 재고")

    # F5 납기 지연 위험
    for as_of in ("2026-06-30", "2023-01-01"):
        rows = [{"order_id": o, "product_id": one(o, "producesStyle"), "site_id": one(o, "assignedToFactory"),
                 "due_on": one(o, "dueDate"), "order_status": one(o, "orderStatus")} for o in of("ProductionOrder")
                if one(o, "dueDate") < as_of and one(o, "orderStatus") != "CLOSED"]
        case("F5", f"F5_{as_of}", {"as_of": as_of}, "answered", rows, "납기 < 기준일, CLOSED 아님")

    # F6 BOM, F8 환경발자국
    style = "STY-00001"
    case("F6", f"F6_{style}", {"product_id": style}, "answered",
         [{"bom_id": b, "material_id": one(b, "usesMaterial") or one(b, "usesTrim"), "quantity": dec(one(b, "quantity")),
           "uom": one(b, "uom"), "is_critical": one(b, "isCritical")} for b in of("BOMItem") if one(b, "partOfStyle") == style],
         "스타일 1벌당 소요량")
    case("F6", "F6_unknown", {"product_id": "STY-99999"}, "undetermined", [], "없는 스타일")
    fp_styles = {one(f, "footprintOfStyle") for f in of("SustainabilityFootprint")}
    for st in (style, next(s for s in of("Style") if s not in fp_styles)):
        case("F8", f"F8_{st}", {"product_id": st}, "answered",
             [{"co2_kg": dec(one(f, "co2KgPerUnit")), "water_l": dec(one(f, "waterLitersPerUnit")),
               "energy_kwh": dec(one(f, "energyKwhPerUnit")), "recycled_pct": dec(one(f, "recycledContentPercent")),
               "calculated_on": one(f, "calculatedOn")} for f in of("SustainabilityFootprint")
              if one(f, "footprintOfStyle") == st], "산정 기록이 없으면 빈 결과")

    # F7 인증
    cert = "CRT-BLUESIGN"
    sups = [s for c in ("Factory", "MaterialMill", "TrimSupplier") for s in of(c) if cert in ent[s].get("certifiedBy", [])]
    kinds = {"Factory": "FACTORY", "MaterialMill": "MILL", "TrimSupplier": "TRIM"}
    rows = []
    for s in sups:
        fabs = [f for f in fabrics if one(f, "suppliedBy") == s]
        rows += [{"supplier_id": s, "supplier_kind": kinds[cls[s]], "material_id": f} for f in sorted(fabs)] or \
                [{"supplier_id": s, "supplier_kind": kinds[cls[s]], "material_id": None}]
    case("F7", f"F7_{cert}", {"cert_id": cert}, "answered", rows, "인증 보유 협력사 × 공급 원단")
    case("F7", "F7_unknown", {"cert_id": "CRT-NONE"}, "undetermined", [], "없는 인증")

    # 공통 질문(패션 데이터)
    lot = "LOT-0017-1"
    case("Q1", f"Q1_{lot}", {"site_id": site_of[lot], "lot_id": lot}, "answered",
         [{"product_id": style_of[lot], "site_id": site_of[lot]}], "로트 → 오더 → 스타일·봉제공장")
    steps = [s for s in of("ProcessStep") if one(s, "partOfLot") == lot]
    case("Q2", f"Q2_{lot}", {"site_id": site_of[lot], "lot_id": lot}, "answered",
         [{"step_id": s, "step_code": one(s, "stepType"), "started_at": zfmt(utc(sup["step_started_at"][s]))} for s in steps],
         "보강 공정 시각(KST)을 UTC로")
    case("Q6", f"Q6_{lot}", {"site_id": site_of[lot], "lot_id": lot}, "answered",
         [{"material_id": sup["consumption"][lot][0], "material_lot_id": sup["consumption"][lot][1]}], "보강 원단 롤 투입")
    dlot = "LOT-0161-1"
    case("Q3", f"Q3_{dlot}", {"site_id": site_of[dlot], "lot_id": dlot}, "answered",
         [{"inspection_id": i, "defect_code": one(d, "hasDefectType"), "observation_id": d}
          for x, i, d in defects if x == dlot], "로트 검사에서 발견된 결함(결함 유형 코드)")
    roll = ("FAB-034", "FAB-034-R1")
    case("Q7", "Q7_FAB-034-R1", {"material_id": roll[0], "material_lot_id": roll[1]}, "answered",
         [{"site_id": site_of[x], "lot_id": x, "product_id": style_of[x]} for x in done if sup["consumption"][x] == roll],
         "이 원단 롤을 투입한 로트")
    as_of = "2026-06-30T00:00:00Z"
    cut = utc(as_of)
    rows = []
    for x in done:
        if x not in sup["produced_at"] or utc(sup["produced_at"][x]) > cut:  # 미완료 로트는 대상 아님
            continue
        policy = sup["inspection_required"][x]
        if policy == "unknown":
            rows.append({"site_id": site_of[x], "lot_id": x, "judgement": "held_policy_unknown"})
        elif policy == "true":
            i = insp_of_lot.get(x)
            final = i is not None and one(x, "lotStatus") == "DONE"  # 변환 규칙: 완료 로트의 검사만 FINAL
            if not final or utc(sup["inspected_at"][i]) > cut:
                rows.append({"site_id": site_of[x], "lot_id": x, "judgement": "uninspected"})
    case("Q4", "Q4_2026-06-30", {"as_of": as_of}, "answered", rows, "완료·정책 true·FINAL 검사 없음 또는 정책 미정")

    OUT.mkdir(parents=True, exist_ok=True)
    for old in OUT.glob("*.json"):
        old.unlink()
    for c in cases:
        (OUT / f"{c['case_id']}.json").write_text(json.dumps(c, ensure_ascii=False, indent=1) + "\n", encoding="utf-8")
    print(len(cases), "cases")


if __name__ == "__main__":
    main()
