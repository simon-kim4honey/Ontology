"""패션 합성 데이터(사용자 제공 트리플 5만 건) → 원천 표(CSV) 변환과 보강.

사용: python packages/fashion-demo/tools/build_samples.py
입력: source/fashion_ax_ontology_triples_50k.csv.gz (사용자 생성기 결과, 시드 20261203)
출력: samples/base/*.csv, samples/base/coverage.json

원칙
- 원천 트리플의 값만 옮긴다. 공통 질문에 필요한데 원천에 없는 값은 아래 '보강 규칙'으로만 만든다
  (사용자 결정 2026-12-03: 생성기에 값 추가). 보강 값은 개체 ID의 해시로 정해져 항상 같다.
- train/valid/test 구분, confidence는 AI 학습용 메타데이터라 쓰지 않는다.
- 종류(rdf:type)가 없는 개체(SKU 15개)는 옮기지 않고 보고한다.

보강 규칙(합성, 데모 전용)
- 모든 로트를 공통 lots 표로 옮긴다(C3, 사용자 승인 2026-12-03: 생산 완료 시각은 선택).
  완료 로트(lotStatus=DONE)만 생산 완료 시각 = 착수일 + (1~4일) 18:00 KST. 진행 중·보류 로트는 비운다.
  검사 필요 정책 = true 85% / false 10% / unknown 5%.
- 보강 규칙은 데모 전용으로 사용자 승인(2026-12-03). 실제 고객 데이터에는 쓰지 않는다.
- 공정 시작 시각 = 로트 착수일 09:00 KST + (0~479분).
- 검사 유형 = 완료 로트는 FINAL, 진행 중·보류 로트는 INLINE(공정 중 검사). 검사 시각 = 검사일 15:00 KST.
- 원단 롤(자재 로트) = 원단마다 R1·R2. 로트마다 그 스타일 주원단의 롤 하나를 투입(C1).
"""
from __future__ import annotations

import csv
import gzip
import hashlib
import io
import json
from collections import defaultdict
from datetime import date, timedelta
from pathlib import Path

PKG = Path(__file__).resolve().parents[1]
SOURCE = PKG / "source" / "fashion_ax_ontology_triples_50k.csv.gz"
OUT = PKG / "samples" / "base"
KST = "+09:00"


def h(*parts: str) -> int:
    return int(hashlib.sha256("|".join(parts).encode("utf-8")).hexdigest()[:8], 16)


def load_entities(path: Path = SOURCE):
    """subject_id → {predicate: [값...]}, 클래스, 한국어 우선 레이블."""
    ent = defaultdict(lambda: defaultdict(list))
    cls, labels = {}, defaultdict(dict)
    with gzip.open(path, "rt", encoding="utf-8-sig") as f:
        for row in csv.DictReader(f):
            s, p = row["subject_id"], row["predicate"]
            cls[s] = row["subject_class"]
            if p == "rdfs:label":
                labels[s][row["language"] or "_"] = row["object_value"]
                continue
            ent[s][p].append(row["object_id"] if row["object_kind"] in ("object", "class") else row["object_value"])
    typed = {s for s, props in ent.items() if props.get("rdf:type")}
    label = {s: (v.get("ko") or v.get("_") or next(iter(v.values()))) for s, v in labels.items()}
    return ent, cls, typed, label


def supplement(ent, cls):
    """보강 값. 독립 정답 스크립트도 이 함수만 공유한다(원천 데이터의 일부로 본다)."""
    lots = sorted(s for s in ent if cls[s] == "ProductionLot")
    done = lots  # C3(사용자 승인 2026-12-03): 모든 로트를 옮긴다. 완료 시각은 완료 로트에만 있다
    out = {"produced_at": {}, "inspection_required": {}, "step_started_at": {}, "inspected_at": {},
           "rolls": {}, "consumption": {}}
    for lot in done:
        start = date.fromisoformat(ent[lot]["startedAt"][0])
        if ent[lot]["lotStatus"][0] != "DONE":  # 진행 중·보류 로트: 완료 시각 없음(지어내지 않는다)
            r = h(lot, "policy") % 100
            out["inspection_required"][lot] = "true" if r < 85 else ("false" if r < 95 else "unknown")
            continue
        out["produced_at"][lot] = f"{start + timedelta(days=1 + h(lot, 'p') % 4)}T18:00:00{KST}"
        r = h(lot, "policy") % 100
        out["inspection_required"][lot] = "true" if r < 85 else ("false" if r < 95 else "unknown")
    for step in sorted(s for s in ent if cls[s] == "ProcessStep"):
        lot = ent[step]["partOfLot"][0]
        minutes = h(step, "t") % 480
        out["step_started_at"][step] = f"{ent[lot]['startedAt'][0]}T{9 + minutes // 60:02d}:{minutes % 60:02d}:00{KST}"
    for ins in sorted(s for s in ent if cls[s] == "QualityInspection"):
        out["inspected_at"][ins] = f"{ent[ins]['inspectionDate'][0]}T15:00:00{KST}"
    for fab in sorted(s for s in ent if cls[s] == "Fabric"):
        out["rolls"][fab] = [f"{fab}-R1", f"{fab}-R2"]
    for lot in done:
        style = ent[ent[lot]["partOfOrder"][0]]["producesStyle"][0]
        fab = ent[style]["hasFabric"][0]
        out["consumption"][lot] = (fab, out["rolls"][fab][h(lot, "roll") % 2])
    return done, out


def write(name: str, header: list[str], rows: list[list]) -> None:
    buf = io.StringIO()
    w = csv.writer(buf, lineterminator="\n")
    w.writerow(header)
    for r in sorted(rows, key=lambda x: [str(v) for v in x]):
        w.writerow(["" if v is None else v for v in r])
    (OUT / f"{name}.csv").write_text(buf.getvalue(), encoding="utf-8")


def build() -> dict:
    ent, cls, typed, label = load_entities()
    done, sup = supplement(ent, cls)
    of = lambda c: sorted(s for s in ent if cls[s] == c and s in typed)
    one = lambda s, p: (ent[s].get(p) or [None])[0]
    order_of = {lot: one(lot, "partOfOrder") for lot in done}
    site_of = {lot: one(order_of[lot], "assignedToFactory") for lot in done}
    style_of = {lot: one(order_of[lot], "producesStyle") for lot in done}
    done_set = set(done)
    OUT.mkdir(parents=True, exist_ok=True)

    # --- 공통 표 -------------------------------------------------------------
    write("products", ["product_id", "label"], [[s, label[s]] for s in of("Style")])
    write("sites", ["site_id", "label"], [[s, label[s]] for s in of("Factory")])
    write("lots", ["site_id", "lot_id", "product_id", "produced_at", "inspection_required"],
          [[site_of[lot], lot, style_of[lot], sup["produced_at"].get(lot), sup["inspection_required"][lot]]
           for lot in done])
    steps = [s for s in of("ProcessStep") if one(s, "partOfLot") in done_set]
    write("steps", ["site_id", "lot_id", "step_id", "step_code", "started_at"],
          [[site_of[one(s, "partOfLot")], one(s, "partOfLot"), s, one(s, "stepType"), sup["step_started_at"][s]]
           for s in steps])
    insps = [i for i in of("QualityInspection") if one(i, "inspectsLot") in done_set]
    write("inspections", ["site_id", "lot_id", "inspection_id", "kind", "inspected_at"],
          [[site_of[one(i, "inspectsLot")], one(i, "inspectsLot"), i,
            "FINAL" if one(one(i, "inspectsLot"), "lotStatus") == "DONE" else "INLINE", sup["inspected_at"][i]]
           for i in insps])
    defect_rows = [(i, d) for i in insps for d in ent[i].get("foundDefect", []) if d in typed]
    write("defects", ["site_id", "lot_id", "inspection_id", "observation_id", "defect_code"],
          [[site_of[one(i, "inspectsLot")], one(i, "inspectsLot"), i, d, one(d, "hasDefectType")]
           for i, d in defect_rows])
    write("materials", ["material_id", "label"], [[s, label[s]] for s in of("Fabric") + of("Trim")])
    write("material_lots", ["material_id", "material_lot_id"],
          [[fab, roll] for fab, rolls in sup["rolls"].items() for roll in rolls])
    write("consumptions", ["site_id", "lot_id", "consumption_id", "material_id", "material_lot_id"],
          [[site_of[lot], lot, "C1", *sup["consumption"][lot]] for lot in done])

    # --- 패션 업종 표 --------------------------------------------------------
    write("brands", ["brand_id", "label"], [[s, label[s]] for s in of("Brand")])
    write("collections", ["collection_id", "label", "season", "launched_on", "brand_id"],
          [[s, label[s], one(s, "hasSeason"), one(s, "launchedIn"), one(s, "plannedBy")] for s in of("Collection")])
    cats = [(s, 1) for s in of("CategoryL1")] + [(s, 2) for s in of("CategoryL2")] + [(s, 3) for s in of("CategoryL3")]
    write("categories", ["category_id", "label", "level", "parent_id"],
          [[s, label[s], lvl, one(s, "skos:broader")] for s, lvl in cats])
    write("style_details", ["product_id", "fit", "gender", "price_krw", "category_id", "collection_id", "brand_id",
                            "main_fabric_id"],
          [[s, one(s, "hasFit"), one(s, "hasGender"), one(s, "hasPrice"), one(s, "hasCategory"),
            one(s, "belongsToCollection"), one(s, "designedBy"), one(s, "hasFabric")] for s in of("Style")])
    write("colorways", ["colorway_id", "label", "hex_code", "color_family"],
          [[s, label[s], one(s, "hasHexCode"), one(s, "colorFamily")] for s in of("Colorway")])
    write("sizes", ["size_id", "label", "size_system", "sort_order"],
          [[s, label[s], one(s, "sizeSystem"), one(s, "sortOrder")] for s in of("Size")])
    write("skus", ["sku_id", "product_id", "colorway_id", "size_id", "sku_code"],
          [[s, one(s, "variantOf"), one(s, "hasColorway"), one(s, "hasSize"), one(s, "hasSKUCode")] for s in of("SKU")])
    kinds = {"Factory": "FACTORY", "MaterialMill": "MILL", "TrimSupplier": "TRIM"}
    suppliers = [(s, k) for c, k in kinds.items() for s in of(c)]
    write("suppliers", ["supplier_id", "label", "supplier_kind", "tier", "audit_score", "region_id"],
          [[s, label[s], k, one(s, "hasTier"), one(s, "hasAuditScore"), one(s, "locatedIn")] for s, k in suppliers])
    write("certifications", ["cert_id", "label", "issued_by", "valid_until", "scope"],
          [[s, label[s], one(s, "issuedBy"), one(s, "validUntil"), one(s, "certScope")] for s in of("Certification")])
    write("supplier_certifications", ["supplier_id", "cert_id"],
          [[s, c] for s, _ in suppliers for c in sorted(set(ent[s].get("certifiedBy", [])))])
    write("fabric_details", ["material_id", "weave", "gsm", "finish", "lead_time_days", "supplier_id"],
          [[s, one(s, "hasWeave"), one(s, "hasGSM"), one(s, "hasFinish"), one(s, "hasLeadTimeDays"),
            one(s, "suppliedBy")] for s in of("Fabric")])
    write("production_orders", ["order_id", "product_id", "site_id", "quantity", "requested_on", "due_on", "status"],
          [[s, one(s, "producesStyle"), one(s, "assignedToFactory"), one(s, "orderQuantity"), one(s, "requestedDate"),
            one(s, "dueDate"), one(s, "orderStatus")] for s in of("ProductionOrder")])
    write("lot_details", ["site_id", "lot_id", "order_id", "quantity", "started_on", "status"],
          [[site_of[lot], lot, order_of[lot], one(lot, "lotQuantity"), one(lot, "startedAt"), one(lot, "lotStatus")]
           for lot in done])
    write("defect_types", ["defect_type_id", "label", "category", "severity_weight"],
          [[s, label[s], one(s, "defectCategory"), one(s, "severityWeight")] for s in of("DefectType")])
    write("defect_details", ["site_id", "lot_id", "inspection_id", "observation_id", "severity", "quantity",
                             "root_cause", "defect_type_id", "detected_process"],
          [[site_of[one(i, "inspectsLot")], one(i, "inspectsLot"), i, d, one(d, "severity"), one(d, "defectQty"),
            one(d, "rootCause"), one(d, "hasDefectType"), one(d, "detectedAtStep")] for i, d in defect_rows])
    write("warehouses", ["warehouse_id", "label", "warehouse_type", "region_id"],
          [[s, label[s], one(s, "warehouseType"), one(s, "locatedIn")] for s in of("Warehouse")])
    sku_set = set(of("SKU"))
    inv = [s for s in of("InventoryItem") if one(s, "stockOfSKU") in sku_set]
    write("inventory", ["inventory_id", "sku_id", "warehouse_id", "on_hand", "available", "safety_stock",
                        "counted_on"],
          [[s, one(s, "stockOfSKU"), one(s, "storedAt"), one(s, "onHandQuantity"), one(s, "availableQuantity"),
            one(s, "safetyStock"), one(s, "lastCountedOn")] for s in inv])
    write("machines", ["machine_id", "label", "machine_type", "capacity_per_hour"],
          [[s, label[s], one(s, "machineType"), one(s, "machineCapacityPerHour")] for s in of("Machine")])
    write("step_machines", ["site_id", "lot_id", "step_id", "machine_id"],
          [[site_of[one(s, "partOfLot")], one(s, "partOfLot"), s, one(s, "usesMachine")] for s in steps])
    write("bom_items", ["bom_id", "product_id", "material_id", "quantity", "uom", "is_critical"],
          [[s, one(s, "partOfStyle"), one(s, "usesMaterial") or one(s, "usesTrim"), one(s, "quantity"), one(s, "uom"),
            one(s, "isCritical")] for s in of("BOMItem")])
    write("footprints", ["footprint_id", "product_id", "co2_kg", "water_l", "energy_kwh", "recycled_pct",
                         "calculated_on"],
          [[s, one(s, "footprintOfStyle"), one(s, "co2KgPerUnit"), one(s, "waterLitersPerUnit"),
            one(s, "energyKwhPerUnit"), one(s, "recycledContentPercent"), one(s, "calculatedOn")]
           for s in of("SustainabilityFootprint")])

    produced = sorted(sup["produced_at"].values())
    coverage = {"schema_version": "1", "origin": "synthetic",
                "note": "데모 전용 합성 정책. 완료 로트의 생산 완료 시각 전체 범위와 모든 봉제공장, FINAL 검사를 확인 범위로 둔다.",
                "coverage_confirmed_from": "2023-01-01T00:00:00Z", "coverage_confirmed_until": "2027-12-31T23:59:59Z",
                "sites": sorted(set(site_of.values())), "inspection_kinds": ["FINAL"]}
    (OUT / "coverage.json").write_text(json.dumps(coverage, ensure_ascii=False, indent=2) + "\n", encoding="utf-8")
    report = {"untyped_subjects": sorted(set(ent) - typed), "lots": len(done),
              "done_lots": len(sup["produced_at"]), "lots_not_completed": len(done) - len(sup["produced_at"]),
              "produced_range": [produced[0], produced[-1]]}
    (PKG / "source" / "conversion_report.json").write_text(json.dumps(report, ensure_ascii=False, indent=2) + "\n",
                                                           encoding="utf-8")
    return report


if __name__ == "__main__":
    print(json.dumps(build(), ensure_ascii=False)[:500])
