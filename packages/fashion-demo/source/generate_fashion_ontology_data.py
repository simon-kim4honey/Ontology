#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""
패션 제조기업 AX 전환용 합성데이터 생성기 (RDF / 온톨로지 학습용)
=================================================================
출력물
  1) fashion_ax_ontology_triples_50k.csv  : 50,000 트리플(행) — RDF 학습용
  2) fashion_ax_ontology_schema.ttl       : OWL/Turtle 스키마 (클래스·프로퍼티)
  3) fashion_ax_data_dictionary.csv       : 클래스/프로퍼티 데이터 사전(한글)

설계 원칙
  - 모든 행은 (subject, predicate, object) 트리플 1건 = RDF로 1:1 변환 가능
  - object_kind = resource | class | literal 로 리소스/클래스/값을 구분
  - subject_class / object_class 로 도메인·레인지를 명시 → 온톨로지 학습 신호
  - subject 단위로 train/valid/test 분할(동일 개체 누출 방지)
  - 시드 고정(20261203)으로 완전 재현 가능

실행: python3 generate_fashion_ontology_data.py
"""

import csv
import json
import random
import hashlib
from datetime import date, timedelta
from collections import OrderedDict, defaultdict, Counter

SEED = 20261203
TARGET_TRIPLES = 50000
random.seed(SEED)

N_STYLES = 500
N_SKU = 1200
N_SKU_STYLES = 150
N_ORDERS = 250
N_STEPS = 380
N_INSPECTIONS = 380
N_DEFECTS = 340
N_INVENTORY = 440
N_SALES = 250
N_SHIP = 230
N_FP = 280
N_SAMPLES = 250

OUT_CSV = "fashion_ax_ontology_triples_50k.csv"
OUT_TTL = "fashion_ax_ontology_schema.ttl"
OUT_DIC = "fashion_ax_data_dictionary.csv"

FAX = "https://example.com/fashion-ax/ontology#"

# =====================================================================
# 1. 온톨로지 스키마 정의
# =====================================================================
CLASSES = OrderedDict()


def C(name, ko, parent=None, desc=""):
    CLASSES[name] = dict(ko=ko, parent=parent, desc=desc or f"{ko} 엔티티")


C("Brand", "브랜드", None, "자사 또는 전개 브랜드. 컬렉션·스타일의 기획 주체")
C("Collection", "컬렉션", None, "시즌 단위로 묶인 상품 기획 단위")
C("Category", "카테고리", None, "상품 분류 체계의 상위 개념")
C("CategoryL1", "대분류", "Category", "카테고리 1depth (APPAREL, OUTERWEAR 등)")
C("CategoryL2", "중분류", "Category", "카테고리 2depth (SHIRTS, KNITWEAR 등)")
C("CategoryL3", "소분류", "Category", "카테고리 3depth (BASIC SHIRT 등 실제 스타일군)")
C("Style", "스타일", None, "디자인 단위. SKU의 상위 개념이며 테크팩·BOM을 가짐")
C("SKU", "SKU", None, "컬러·사이즈 조합의 재고관리 단위")
C("Colorway", "컬러웨이", None, "스타일에 적용되는 색상")
C("Size", "사이즈", None, "사이즈 체계(WOMEN/MEN/UNISEX)")
C("Fabric", "원단", None, "봉제 투입 원단. 섬유 조성·조직·평량 정보 보유")
C("Fiber", "섬유", None, "원단을 구성하는 소재 섬유")
C("Trim", "부자재", None, "단추·지퍼·라벨 등 봉제 부자재")
C("BOMItem", "BOM 항목", None, "스타일 1건에 투입되는 소재 단위")
C("Supplier", "협력사", None, "생산·소재 공급 파트너의 상위 개념")
C("Factory", "봉제공장", "Supplier", "완제품 봉제·조립을 수행하는 1차 협력사")
C("MaterialMill", "원단공장", "Supplier", "원단 생산·염가공을 수행하는 2차 협력사")
C("TrimSupplier", "부자재 협력사", "Supplier", "부자재를 공급하는 협력사")
C("ProductionOrder", "생산오더", None, "스타일 단위 생산 지시")
C("ProductionLot", "생산로트", None, "생산오더를 분할한 실제 투입 로트")
C("Process", "공정", None, "재단·봉제·염색·검사 등 제조 공정 유형")
C("ProcessStep", "공정단계", None, "로트에 실제로 수행된 공정 실행 기록")
C("Machine", "설비", None, "봉제기·재단기 등 생산 설비")
C("ProductionLine", "생산라인", None, "공장 내 생산라인")
C("QualityInspection", "품질검사", None, "로트 단위 품질검사 결과")
C("Defect", "결함", None, "검사에서 발견된 결함 발생 건")
C("DefectType", "결함유형", None, "봉제·원단·색상 등 결함 분류 코드")
C("InventoryItem", "재고항목", None, "SKU × 물류센터 재고 스냅샷")
C("Warehouse", "물류센터", None, "재고 보관 거점")
C("SalesOrder", "판매오더", None, "채널을 통해 발생한 판매 주문")
C("Shipment", "출하", None, "판매오더에 대한 물리적 출하")
C("Channel", "판매채널", None, "온라인몰·백화점·아울렛 등 판매 경로")
C("Region", "지역", None, "판매·생산·물류 지역")
C("SustainabilityFootprint", "환경발자국", None, "스타일 1개당 용수·탄소·에너지 사용량")
C("Certification", "인증", None, "GOTS·GRS·OEKO-TEX 등 지속가능성 인증")
C("TechPack", "테크팩", None, "봉제 사양서. 스타일당 버전 관리")
C("Sample", "샘플", None, "개발 단계 샘플 요청·평가 기록")
C("CareInstruction", "관리지침", None, "세탁·건조·다림질 관리 코드")
C("CustomerSegment", "고객세그먼트", None, "연령·성별·가격대 기준 목표 고객")

PROPS = OrderedDict()


def P(name, kind, domain, rng, ko, desc=""):
    PROPS[name] = dict(kind=kind, domain=domain, range=rng, ko=ko, desc=desc or ko)


# --- 온톨로지 메타
P("rdf:type", "class", "owl:Thing", "owl:Class", "유형", "개체가 속한 클래스")
P("rdfs:subClassOf", "class", "owl:Class", "owl:Class", "상위클래스", "클래스 계층 관계")
P("rdfs:label", "datatype", "owl:Thing", "xsd:string", "레이블", "사람이 읽는 이름(다국어)")
P("dcterms:identifier", "datatype", "owl:Thing", "xsd:string", "식별자", "업무 시스템 식별 코드")
P("skos:broader", "object", "Category", "Category", "상위카테고리", "카테고리 분류 상하 관계")
# --- 상품
P("hasCategory", "object", "Style", "CategoryL3", "카테고리", "스타일이 속한 소분류")
P("belongsToCollection", "object", "Style", "Collection", "컬렉션", "소속 시즌 컬렉션")
P("designedBy", "object", "Style", "Brand", "기획브랜드", "스타일을 기획한 브랜드")
P("hasFabric", "object", "Style", "Fabric", "주원단", "스타일의 대표 원단")
P("hasFit", "datatype", "Style", "xsd:string", "핏", "SLIM/REGULAR/OVERSIZED 등")
P("hasGender", "datatype", "Style", "xsd:string", "성별", "WOMEN/MEN/UNISEX")
P("hasSeason", "datatype", "Style", "xsd:string", "시즌", "SS/FW 등 시즌 코드")
P("hasPrice", "datatype", "Style", "xsd:decimal", "정상가", "KRW 기준 정상 판매가")
P("targetsSegment", "object", "owl:Thing", "CustomerSegment", "타깃세그먼트", "목표 고객군")
P("requiresProcess", "object", "Style", "Process", "필수공정", "해당 스타일 생산에 필요한 공정")
P("hasCareInstruction", "object", "Style", "CareInstruction", "관리지침", "권장 세탁·관리 방법")
P("hasTechPack", "object", "Style", "TechPack", "테크팩", "스타일의 봉제 사양서")
P("hasSample", "object", "Style", "Sample", "샘플", "개발 샘플")
P("launchedIn", "datatype", "Collection", "xsd:date", "출시일", "컬렉션 최초 출시일")
P("plannedBy", "object", "Collection", "Brand", "기획브랜드", "컬렉션 기획 브랜드")
# --- SKU
P("variantOf", "object", "SKU", "Style", "상위스타일", "SKU가 파생된 스타일")
P("hasColorway", "object", "SKU", "Colorway", "컬러", "SKU 색상")
P("hasSize", "object", "SKU", "Size", "사이즈", "SKU 사이즈")
P("hasSKUCode", "datatype", "SKU", "xsd:string", "SKU코드", "바코드 연계 SKU 코드")
P("hasHexCode", "datatype", "Colorway", "xsd:string", "색상코드", "HEX 색상값")
P("colorFamily", "datatype", "Colorway", "xsd:string", "색상계열", "NEUTRAL/WARM/COOL 등")
P("sizeSystem", "datatype", "Size", "xsd:string", "사이즈체계", "KR/US/EU")
P("sortOrder", "datatype", "Size", "xsd:integer", "정렬순서", "사이즈 표시 순서")
# --- 소재
P("composedOfFiber", "object", "Fabric", "Fiber", "구성섬유", "원단을 구성하는 섬유")
P("fiberRatioPercent", "datatype", "Fabric", "xsd:decimal", "섬유비율", "대표 섬유 함량(%)")
P("hasGSM", "datatype", "Fabric", "xsd:integer", "평량", "단위면적당 중량(g/m2)")
P("hasWeave", "datatype", "Fabric", "xsd:string", "조직", "POPLIN/TWILL/JERSEY 등")
P("hasWidthCm", "datatype", "Fabric", "xsd:decimal", "폭", "원단 폭(cm)")
P("hasFinish", "datatype", "Fabric", "xsd:string", "가공", "염색·후가공 방식")
P("hasMOQ", "datatype", "Fabric", "xsd:integer", "최소발주량", "원단 최소 발주 수량(m)")
P("hasLeadTimeDays", "datatype", "Fabric", "xsd:integer", "리드타임", "발주~입고 소요일")
P("isRecycled", "datatype", "Fiber", "xsd:boolean", "재생원료여부", "재생 섬유 여부")
P("fiberOrigin", "datatype", "Fiber", "xsd:string", "원산", "PLANT/ANIMAL/SYNTHETIC")
P("partOfStyle", "object", "BOMItem", "Style", "소속스타일", "BOM이 속한 스타일")
P("usesMaterial", "object", "BOMItem", "Fabric", "투입소재", "BOM 투입 원단")
P("usesTrim", "object", "BOMItem", "Trim", "투입부자재", "BOM 투입 부자재")
P("quantity", "datatype", "BOMItem", "xsd:decimal", "소요량", "스타일 1개당 소요량")
P("uom", "datatype", "BOMItem", "xsd:string", "단위", "M/EA/KG 등")
P("isCritical", "datatype", "BOMItem", "xsd:boolean", "핵심자재여부", "리드타임 영향 핵심 자재 여부")
# --- 공급망
P("hasTier", "datatype", "Supplier", "xsd:integer", "공급단계", "1차/2차 협력사 구분")
P("locatedIn", "object", "owl:Thing", "Region", "소재지", "협력사 소재 국가·지역")
P("supportsProcess", "object", "Supplier", "Process", "보유공정", "수행 가능한 공정")
P("certifiedBy", "object", "Supplier", "Certification", "보유인증", "협력사 보유 인증")
P("hasMonthlyCapacity", "datatype", "Supplier", "xsd:integer", "월생산능력", "월 생산 가능 수량(벌)")
P("hasAuditScore", "datatype", "Supplier", "xsd:decimal", "감사점수", "내부 감사 점수(100점)")
P("hasLeadTimeDaysSupplier", "datatype", "Supplier", "xsd:integer", "생산리드타임", "발주~납품 소요일")
P("suppliesFabric", "object", "MaterialMill", "Fabric", "공급원단", "원단공장이 공급하는 원단")
P("suppliedBy", "object", "Fabric", "Supplier", "공급협력사", "원단을 공급하는 협력사")
# --- 생산
P("producesStyle", "object", "ProductionOrder", "Style", "생산스타일", "오더가 생산하는 스타일")
P("assignedToFactory", "object", "ProductionOrder", "Factory", "담당공장", "오더를 수행하는 봉제공장")
P("orderQuantity", "datatype", "ProductionOrder", "xsd:integer", "오더수량", "생산 지시 수량")
P("requestedDate", "datatype", "ProductionOrder", "xsd:date", "요청일", "생산 착수 요청일")
P("dueDate", "datatype", "ProductionOrder", "xsd:date", "납기일", "완제품 납기일")
P("orderStatus", "datatype", "ProductionOrder", "xsd:string", "오더상태", "PLANNED/IN_PROGRESS/CLOSED")
P("hasLot", "object", "ProductionOrder", "ProductionLot", "생산로트", "오더의 분할 로트")
P("partOfOrder", "object", "ProductionLot", "ProductionOrder", "상위오더", "로트가 속한 오더")
P("lotQuantity", "datatype", "ProductionLot", "xsd:integer", "로트수량", "로트 투입 수량")
P("producedOnLine", "object", "ProductionLot", "ProductionLine", "생산라인", "로트를 생산한 라인")
P("lotStatus", "datatype", "ProductionLot", "xsd:string", "로트상태", "WIP/DONE/HOLD")
P("startedAt", "datatype", "ProductionLot", "xsd:date", "착수일", "로트 생산 착수일")
P("partOfLot", "object", "ProcessStep", "ProductionLot", "소속로트", "공정이 속한 로트")
P("stepType", "object", "ProcessStep", "Process", "공정유형", "수행된 공정 유형")
P("sequenceNumber", "datatype", "ProcessStep", "xsd:integer", "공정순서", "로트 내 공정 순번")
P("usesMachine", "object", "ProcessStep", "Machine", "사용설비", "공정에 투입된 설비")
P("cycleTimeSec", "datatype", "ProcessStep", "xsd:decimal", "사이클타임", "1개 처리 소요 초")
P("defectRate", "datatype", "ProcessStep", "xsd:decimal", "공정불량률", "해당 공정 불량률(%)")
P("standardMinuteValue", "datatype", "Process", "xsd:decimal", "표준작업시간", "표준 작업 시간(SMV)")
P("hasCapacityPerDay", "datatype", "ProductionLine", "xsd:integer", "일생산능력", "라인 일 생산 가능 수량")
P("machineType", "datatype", "Machine", "xsd:string", "설비유형", "OVERLOCK/FLATLOCK 등")
P("machineCapacityPerHour", "datatype", "Machine", "xsd:integer", "시간당능력", "설비 시간당 처리 수량")
# --- 품질
P("inspectsLot", "object", "QualityInspection", "ProductionLot", "검사로트", "검사 대상 로트")
P("inspectedQuantity", "datatype", "QualityInspection", "xsd:integer", "검사수량", "샘플링 검사 수량")
P("passedQuantity", "datatype", "QualityInspection", "xsd:integer", "합격수량", "검사 합격 수량")
P("defectQuantity", "datatype", "QualityInspection", "xsd:integer", "불량수량", "검사 불량 수량")
P("inspectionDate", "datatype", "QualityInspection", "xsd:date", "검사일", "품질검사 실시일")
P("inspectionGrade", "datatype", "QualityInspection", "xsd:string", "검사등급", "A/B/C 등급")
P("foundDefect", "object", "QualityInspection", "Defect", "발견결함", "검사에서 발견된 결함")
P("hasDefectType", "object", "Defect", "DefectType", "결함유형", "결함 분류")
P("severity", "datatype", "Defect", "xsd:string", "심각도", "CRITICAL/MAJOR/MINOR")
P("defectQty", "datatype", "Defect", "xsd:integer", "결함수량", "결함 발생 수량")
P("rootCause", "datatype", "Defect", "xsd:string", "근본원인", "추정 근본 원인 코드")
P("detectedAtStep", "object", "Defect", "Process", "발견공정", "결함이 발견된 공정")
P("defectOnStyle", "object", "Defect", "Style", "발생스타일", "결함이 발생한 스타일")
P("hasDefectCode", "datatype", "DefectType", "xsd:string", "결함코드", "결함 유형 코드")
P("defectCategory", "datatype", "DefectType", "xsd:string", "결함분류", "SEWING/FABRIC/COLOR 등")
P("severityWeight", "datatype", "DefectType", "xsd:decimal", "심각도가중치", "품질지수 산정 가중치")
# --- 물류/재고
P("stockOfSKU", "object", "InventoryItem", "SKU", "재고SKU", "재고 대상 SKU")
P("storedAt", "object", "InventoryItem", "Warehouse", "보관창고", "재고 보관 물류센터")
P("onHandQuantity", "datatype", "InventoryItem", "xsd:integer", "보유재고", "현재 보유 수량")
P("availableQuantity", "datatype", "InventoryItem", "xsd:integer", "가용재고", "판매 가능 수량")
P("safetyStock", "datatype", "InventoryItem", "xsd:integer", "안전재고", "안전재고 기준")
P("lastCountedOn", "datatype", "InventoryItem", "xsd:date", "실사일", "최근 재고 실사일")
P("warehouseType", "datatype", "Warehouse", "xsd:string", "창고유형", "HUB/REGIONAL/3PL")
P("warehouseCapacity", "datatype", "Warehouse", "xsd:integer", "보관능력", "보관 가능 수량")
# --- 커머스
P("orderOfSKU", "object", "SalesOrder", "SKU", "판매SKU", "판매오더 대상 SKU")
P("soldVia", "object", "SalesOrder", "Channel", "판매채널", "주문이 발생한 채널")
P("salesQuantity", "datatype", "SalesOrder", "xsd:integer", "판매수량", "주문 수량")
P("orderedOn", "datatype", "SalesOrder", "xsd:date", "주문일", "주문 발생일")
P("salesStatus", "datatype", "SalesOrder", "xsd:string", "주문상태", "CONFIRMED/SHIPPED/CANCELLED")
P("shipsTo", "object", "Shipment", "Region", "도착지", "출하 도착 지역")
P("fulfillsOrder", "object", "Shipment", "SalesOrder", "출하오더", "출하가 처리하는 판매오더")
P("shipsFrom", "object", "Shipment", "Warehouse", "출하창고", "출하 물류센터")
P("shippedOn", "datatype", "Shipment", "xsd:date", "출하일", "실제 출하일")
P("carrier", "datatype", "Shipment", "xsd:string", "운송사", "택배·포워더")
P("channelType", "datatype", "Channel", "xsd:string", "채널유형", "ONLINE/OFFLINE/MARKETPLACE")
P("regionCode", "datatype", "Region", "xsd:string", "지역코드", "ISO 국가/지역 코드")
# --- ESG
P("footprintOfStyle", "object", "SustainabilityFootprint", "Style", "대상스타일", "환경발자국 산정 대상")
P("waterLitersPerUnit", "datatype", "SustainabilityFootprint", "xsd:decimal", "용수사용량", "제품 1개당 용수(L)")
P("co2KgPerUnit", "datatype", "SustainabilityFootprint", "xsd:decimal", "탄소배출량", "제품 1개당 CO2(kg)")
P("energyKwhPerUnit", "datatype", "SustainabilityFootprint", "xsd:decimal", "에너지사용량", "제품 1개당 전력(kWh)")
P("recycledContentPercent", "datatype", "SustainabilityFootprint", "xsd:decimal", "재생원료비율", "재생 소재 함량(%)")
P("calculatedOn", "datatype", "SustainabilityFootprint", "xsd:date", "산정일", "발자국 산정 기준일")
P("issuedBy", "datatype", "Certification", "xsd:string", "발급기관", "인증 발급 기관")
P("validUntil", "datatype", "Certification", "xsd:date", "유효기간", "인증 만료일")
P("certScope", "datatype", "Certification", "xsd:string", "인증범위", "PRODUCT/PROCESS/ORGANIZATION")
# --- 문서/샘플
P("techPackOfStyle", "object", "TechPack", "Style", "대상스타일", "테크팩 대상 스타일")
P("techPackVersion", "datatype", "TechPack", "xsd:string", "테크팩버전", "사양서 버전")
P("techPackStatus", "datatype", "TechPack", "xsd:string", "테크팩상태", "DRAFT/APPROVED/REVISED")
P("sampleOfStyle", "object", "Sample", "Style", "대상스타일", "샘플 대상 스타일")
P("sampleRound", "datatype", "Sample", "xsd:integer", "샘플차수", "1차/2차 샘플 라운드")
P("sampleStatus", "datatype", "Sample", "xsd:string", "샘플상태", "PENDING/APPROVED/REJECTED")
P("careCode", "datatype", "CareInstruction", "xsd:string", "관리코드", "세탁 관리 코드")
P("careText", "datatype", "CareInstruction", "xsd:string", "관리문구", "권장 관리 문구")
P("ageBand", "datatype", "CustomerSegment", "xsd:string", "연령대", "10s/20s/30s 등")
P("priceTier", "datatype", "CustomerSegment", "xsd:string", "가격대", "VALUE/MID/PREMIUM")
P("brandFoundedYear", "datatype", "Brand", "xsd:integer", "설립연도", "브랜드 설립 연도")
P("brandPositioning", "datatype", "Brand", "xsd:string", "포지셔닝", "브랜드 포지셔닝 설명")

# =====================================================================
# 2. 트리플 적재 유틸
# =====================================================================
REG = OrderedDict()
FAM = defaultdict(list)
COUNT = Counter()


def E(eid, cls, label, **kw):
    d = dict(id=eid, cls=cls, label=label, **kw)
    REG[eid] = d
    return d


def mkrow(s, p, o=None, kind=None, dt=None, val=None, unit=None, lang=None,
          graph="graph/product", src="PLM", conf=None):
    pr = PROPS[p]
    if kind is None:
        kind = pr["kind"] if pr["kind"] in ("object", "class") else "datatype"
    if kind == "object":
        oid, oc, ol = o["id"], o["cls"], o["label"]
        datatype, value = "", ""
    elif kind == "class":
        oid = "fax:" + o
        oc = "owl:Class"
        if o in CLASSES:
            ol = CLASSES[o]["ko"]
        elif o == "owl:Class":
            ol = "클래스"
        else:
            ol = o
        datatype, value = "", ""
    else:
        oid, oc = "", ""
        value = "" if val is None else str(val)
        ol = value
        datatype = dt or "xsd:string"
    return dict(s=s["id"], sc=s["cls"], sl=s["label"], p=p, ok=kind,
                oid=oid, oc=oc, ol=ol, dt=datatype, val=value,
                unit=unit or "", lang=lang or "", graph=graph, src=src,
                conf=conf if conf is not None else round(random.uniform(0.90, 0.999), 3))


def add(fam, s, p, o=None, **kw):
    FAM[fam].append(mkrow(s, p, o, **kw))
    COUNT[(fam, p)] += 1


def rdate(a=date(2023, 1, 1), b=date(2026, 11, 30)):
    return (a + timedelta(days=random.randint(0, (b - a).days))).isoformat()


def pick_weighted(pairs):
    items = [p[0] for p in pairs]
    weights = [p[1] for p in pairs]
    return random.choices(items, weights=weights, k=1)[0]


# =====================================================================
# 3. 기준 데이터
# =====================================================================
COLORS = [
    ("CLR-BLACK", "BLACK", "블랙", "#000000", "NEUTRAL"),
    ("CLR-IVORY", "IVORY", "아이보리", "#F5F0E1", "WARM"),
    ("CLR-NAVY", "NAVY", "네이비", "#1B2A4A", "COOL"),
    ("CLR-SAND", "SAND", "샌드", "#D9C7A7", "WARM"),
    ("CLR-OLIVE", "OLIVE", "올리브", "#6B7B4B", "COOL"),
    ("CLR-BURGUNDY", "BURGUNDY", "버건디", "#6E1E2B", "WARM"),
    ("CLR-SKY", "SKY BLUE", "스카이블루", "#A9C6DE", "COOL"),
    ("CLR-CHARCOAL", "CHARCOAL", "차콜", "#3A3A3C", "NEUTRAL"),
    ("CLR-CAMEL", "CAMEL", "카멜", "#C19A6B", "WARM"),
    ("CLR-LILAC", "LILAC", "라일락", "#C9B6D9", "COOL"),
    ("CLR-MELANGE", "MELANGE GREY", "멜란지그레이", "#9A9A9A", "NEUTRAL"),
    ("CLR-WHITE", "WHITE", "화이트", "#FFFFFF", "NEUTRAL"),
]

SIZES = {
    "WOMEN": [("SZ-W44", "44", "KR", 1), ("SZ-W55", "55", "KR", 2), ("SZ-W66", "66", "KR", 3),
              ("SZ-W77", "77", "KR", 4), ("SZ-W88", "88", "KR", 5)],
    "MEN": [("SZ-M90", "90", "KR", 1), ("SZ-M95", "95", "KR", 2), ("SZ-M100", "100", "KR", 3),
            ("SZ-M105", "105", "KR", 4), ("SZ-M110", "110", "KR", 5)],
    "UNISEX": [("SZ-UXS", "XS", "US", 1), ("SZ-US", "S", "US", 2), ("SZ-UM", "M", "US", 3),
               ("SZ-UL", "L", "US", 4), ("SZ-UXL", "XL", "US", 5)],
}

FIBERS = [
    ("FIB-COTTON", "COTTON", "면", False, "PLANT"),
    ("FIB-POLYESTER", "POLYESTER", "폴리에스터", False, "SYNTHETIC"),
    ("FIB-RECYCLED-POLY", "RECYCLED POLYESTER", "재생 폴리에스터", True, "SYNTHETIC"),
    ("FIB-WOOL", "WOOL", "울", False, "ANIMAL"),
    ("FIB-NYLON", "NYLON", "나일론", False, "SYNTHETIC"),
    ("FIB-LINEN", "LINEN", "린넨", False, "PLANT"),
    ("FIB-VISCOSE", "VISCOSE", "비스코스", False, "PLANT"),
    ("FIB-ELASTANE", "ELASTANE", "스판덱스", False, "SYNTHETIC"),
    ("FIB-SILK", "SILK", "실크", False, "ANIMAL"),
    ("FIB-ACETATE", "ACETATE", "아세테이트", False, "SYNTHETIC"),
    ("FIB-MODAL", "MODAL", "모달", False, "PLANT"),
    ("FIB-CASHMERE", "CASHMERE", "캐시미어", False, "ANIMAL"),
    ("FIB-TENCEL", "TENCEL LYOCELL", "텐셀", False, "PLANT"),
    ("FIB-HEMP", "HEMP", "헴프", False, "PLANT"),
    ("FIB-RECYCLED-COTTON", "RECYCLED COTTON", "재생 면", True, "PLANT"),
]

WEAVES = ["POPLIN", "TWILL", "JERSEY", "RIB", "OXFORD", "SATIN", "CANVAS", "FLEECE",
          "CORDUROY", "DENIM", "WAFFLE", "PILE", "MESH", "BONDING", "KNIT-JACQUARD"]
FINISHES = ["PIECE DYED", "YARN DYED", "PRINTED", "GARMENT WASH", "ENZYME WASH",
            "PEACHED", "COATED", "BRUSHED", "WATER REPELLENT"]
TRIMS = [
    ("TRM-BTN-18L", "18L 4-HOLE BUTTON", "18L 4홀 단추", "BUTTON", "EA"),
    ("TRM-BTN-20L", "20L COROZO BUTTON", "20L 코로조 단추", "BUTTON", "EA"),
    ("TRM-ZIP-5NY", "5 NYLON COIL ZIPPER", "5호 나일론 지퍼", "ZIPPER", "EA"),
    ("TRM-ZIP-METAL", "METAL ZIPPER #5", "메탈 지퍼 5호", "ZIPPER", "EA"),
    ("TRM-LBL-MAIN", "WOVEN MAIN LABEL", "직조 메인라벨", "LABEL", "EA"),
    ("TRM-LBL-CARE", "CARE LABEL", "케어라벨", "LABEL", "EA"),
    ("TRM-THREAD", "POLY SEWING THREAD 40/2", "폴리 봉제사 40/2", "THREAD", "M"),
    ("TRM-ELASTIC-20", "20MM ELASTIC BAND", "20mm 고무밴드", "ELASTIC", "M"),
    ("TRM-DRAW", "COTTON DRAWSTRING", "면 드로스트링", "CORD", "M"),
    ("TRM-INTERLINING", "WOVEN INTERLINING", "심지", "INTERLINING", "M"),
    ("TRM-SNAP", "METAL SNAP BUTTON", "메탈 스냅단추", "BUTTON", "EA"),
    ("TRM-PATCH", "EMBROIDERED PATCH", "자수 패치", "PATCH", "EA"),
]

COUNTRIES = [("REG-KR", "KR", "대한민국", "KRW"), ("REG-VN", "VN", "베트남", "VND"),
             ("REG-ID", "ID", "인도네시아", "IDR"), ("REG-BD", "BD", "방글라데시", "BDT"),
             ("REG-CN", "CN", "중국", "CNY"), ("REG-TR", "TR", "튀르키예", "TRY"),
             ("REG-IN", "IN", "인도", "INR"), ("REG-US", "US", "미국", "USD")]

PROCESSES = [
    ("PRC-DESIGN", "DESIGN", "디자인 기획", 45.0),
    ("PRC-PATTERN", "PATTERN", "패턴 제작", 60.0),
    ("PRC-CUTTING", "CUTTING", "재단", 12.0),
    ("PRC-SEWING", "SEWING", "봉제", 480.0),
    ("PRC-DYEING", "DYEING", "염색", 90.0),
    ("PRC-WASHING", "WASHING", "세탁·워싱", 70.0),
    ("PRC-PRINTING", "PRINTING", "프린팅", 55.0),
    ("PRC-EMBROIDERY", "EMBROIDERY", "자수", 40.0),
    ("PRC-FINISHING", "FINISHING", "마감·다림질", 30.0),
    ("PRC-INSPECTION", "INSPECTION", "검사", 8.0),
    ("PRC-PACKING", "PACKING", "포장", 6.0),
]

MACHINES = [
    ("MCH-OVL-01", "OVERLOCK 4-THREAD", "오버록 4침", "OVERLOCK", 320),
    ("MCH-OVL-02", "OVERLOCK 5-THREAD", "오버록 5침", "OVERLOCK", 300),
    ("MCH-FLK-01", "FLATLOCK 3-NEEDLE", "플랫록 3침", "FLATLOCK", 260),
    ("MCH-SNL-01", "SINGLE NEEDLE LOCKSTITCH", "본봉 1침", "LOCKSTITCH", 420),
    ("MCH-SNL-02", "SINGLE NEEDLE LOCKSTITCH", "본봉 1침", "LOCKSTITCH", 420),
    ("MCH-BTN-01", "BUTTONHOLE MACHINE", "단추구멍", "SPECIAL", 180),
    ("MCH-BAR-01", "BARTACK MACHINE", "바택", "SPECIAL", 240),
    ("MCH-CAD-01", "CAD AUTO CUTTER", "CAD 자동재단", "CUTTING", 900),
    ("MCH-LSR-01", "LASER CUTTER", "레이저 재단", "CUTTING", 700),
    ("MCH-PRT-01", "DIGITAL TEXTILE PRINTER", "디지털 날염", "PRINTING", 150),
    ("MCH-EMB-01", "MULTI-HEAD EMBROIDERY", "자수기", "EMBROIDERY", 120),
    ("MCH-PRS-01", "STEAM PRESS", "스팀 프레스", "FINISHING", 500),
]

DEFECT_TYPES = [
    ("DFT-SEW-01", "SEAM SLIPPAGE", "봉제 미스", "SEWING", 3.0),
    ("DFT-SEW-02", "SKIPPED STITCH", "땀 빠짐", "SEWING", 2.5),
    ("DFT-SEW-03", "PUCKERING", "당김·퍼커링", "SEWING", 2.0),
    ("DFT-SEW-04", "NEEDLE MARK", "바늘 자국", "SEWING", 1.5),
    ("DFT-SEW-05", "BROKEN STITCH", "실 끊김", "SEWING", 2.0),
    ("DFT-SEW-06", "UNEAVEN HEM", "밑단 불균일", "SEWING", 2.0),
    ("DFT-SEW-07", "MISALIGNED POCKET", "포켓 위치 불량", "SEWING", 2.5),
    ("DFT-FAB-01", "COLOR SHADING", "색상 편차", "FABRIC", 3.0),
    ("DFT-FAB-02", "FABRIC HOLE", "원단 구멍", "FABRIC", 3.0),
    ("DFT-FAB-03", "SLUB / UNEVEN YARN", "실 불균일", "FABRIC", 1.5),
    ("DFT-FAB-04", "SHRINKAGE", "수축", "FABRIC", 2.5),
    ("DFT-FAB-05", "PILLING", "필링", "FABRIC", 2.0),
    ("DFT-FAB-06", "STAIN", "오염", "FABRIC", 2.5),
    ("DFT-FAB-07", "BOWING", "원단 사행", "FABRIC", 2.0),
    ("DFT-MEA-01", "MEASUREMENT DEVIATION", "치수 편차", "MEASUREMENT", 2.5),
    ("DFT-MEA-02", "ASYMMETRIC LENGTH", "좌우 길이 차", "MEASUREMENT", 2.0),
    ("DFT-MEA-03", "SIZE MISLABEL", "사이즈 라벨 오기", "MEASUREMENT", 3.0),
    ("DFT-TRM-01", "ZIPPER DEFECT", "지퍼 불량", "TRIM", 2.5),
    ("DFT-TRM-02", "BUTTON LOOSE", "단추 헐거움", "TRIM", 2.0),
    ("DFT-TRM-03", "MISSING TRIM", "부자재 누락", "TRIM", 3.0),
    ("DFT-TRM-04", "LABEL MISPLACED", "라벨 위치 불량", "TRIM", 1.5),
    ("DFT-PRT-01", "PRINT CRACK", "프린트 크랙", "PRINTING", 2.5),
    ("DFT-PRT-02", "PRINT MISALIGN", "프린트 밀림", "PRINTING", 2.0),
    ("DFT-PRT-03", "EMBROIDERY DEFECT", "자수 불량", "EMBROIDERY", 2.0),
    ("DFT-PKG-01", "WRONG CARE LABEL", "케어라벨 오기", "PACKING", 3.0),
    ("DFT-PKG-02", "PACKING DAMAGE", "포장 파손", "PACKING", 1.5),
    ("DFT-SEW-08", "CROOKED SEAM", "봉제선 휘어짐", "SEWING", 2.0),
    ("DFT-FAB-08", "SHADE BANDING", "염색 밴딩", "FABRIC", 2.5),
    ("DFT-MEA-04", "PATTERN MISMATCH", "패턴 불일치", "MEASUREMENT", 2.5),
    ("DFT-TRM-05", "HARDWARE SCRATCH", "금속 부자재 스크래치", "TRIM", 2.0),
]

CERTS = [
    ("CRT-GOTS", "GOTS", "Global Organic Textile Standard", "PRODUCT"),
    ("CRT-GRS", "GRS", "Global Recycled Standard", "PRODUCT"),
    ("CRT-RCS", "RCS", "Recycled Claim Standard", "PRODUCT"),
    ("CRT-OCS", "OCS", "Organic Content Standard", "PRODUCT"),
    ("CRT-RWS", "RWS", "Responsible Wool Standard", "PRODUCT"),
    ("CRT-OEKO100", "OEKO-TEX STANDARD 100", "유해물질 시험", "PRODUCT"),
    ("CRT-BLUESIGN", "bluesign", "친환경 공정 인증", "PROCESS"),
    ("CRT-HIGG", "Higg FEM", "환경영향 측정", "PROCESS"),
    ("CRT-ISO9001", "ISO 9001", "품질경영", "ORGANIZATION"),
    ("CRT-ISO14001", "ISO 14001", "환경경영", "ORGANIZATION"),
    ("CRT-SA8000", "SA8000", "사회책임", "ORGANIZATION"),
    ("CRT-BSCI", "BSCI", "사회감사", "ORGANIZATION"),
    ("CRT-WRAP", "WRAP", "의류생산社会责任", "ORGANIZATION"),
    ("CRT-FSC", "FSC", "산림인증", "PRODUCT"),
    ("CRT-C2C", "Cradle to Cradle", "순환설계", "PRODUCT"),
    ("CRT-SEDEX", "Sedex SMETA", "윤리무역감사", "ORGANIZATION"),
]

SEGMENTS = [
    ("SEG-W20", "20대 여성", "20s", "WOMEN", "MID"),
    ("SEG-W30", "30대 여성", "30s", "WOMEN", "PREMIUM"),
    ("SEG-W40", "40대 여성", "40s", "WOMEN", "PREMIUM"),
    ("SEG-M20", "20대 남성", "20s", "MEN", "MID"),
    ("SEG-M30", "30대 남성", "30s", "MEN", "PREMIUM"),
    ("SEG-TEEN", "10대 주니어", "10s", "UNISEX", "VALUE"),
    ("SEG-KIDS", "아동", "5-12", "UNISEX", "MID"),
    ("SEG-ACT", "액티브 라이프", "30s", "UNISEX", "MID"),
    ("SEG-LUX", "럭셔리 캐주얼", "30s", "WOMEN", "PREMIUM"),
    ("SEG-VALUE", "가성비 실용", "20s", "UNISEX", "VALUE"),
]

CHANNELS = [
    ("CHN-OWN-ONLINE", "자사몰", "ONLINE"), ("CHN-MARKET", "오픈마켓", "MARKETPLACE"),
    ("CHN-DEPT", "백화점", "OFFLINE"), ("CHN-OUTLET", "아울렛", "OFFLINE"),
    ("CHN-WHOLESALE", "도매·B2B", "WHOLESALE"), ("CHN-POPUP", "팝업스토어", "OFFLINE"),
    ("CHN-DUTYFREE", "면세점", "OFFLINE"), ("CHN-CONVENIENCE", "편의점", "OFFLINE"),
    ("CHN-LIVE", "라이브커머스", "ONLINE"), ("CHN-EXPORT", "수출", "WHOLESALE"),
]

WAREHOUSES = [
    ("WHS-ICH01", "이천 허브센터", "REG-KR", "HUB", 1800000),
    ("WHS-GMP01", "김포 물류센터", "REG-KR", "REGIONAL", 620000),
    ("WHS-YNG01", "용인 물류센터", "REG-KR", "REGIONAL", 540000),
    ("WHS-BUS01", "부산 물류센터", "REG-KR", "REGIONAL", 410000),
    ("WHS-HCM01", "호치민 3PL", "REG-VN", "3PL", 300000),
    ("WHS-HAN01", "하노이 3PL", "REG-VN", "3PL", 260000),
    ("WHS-JKT01", "자카르타 3PL", "REG-ID", "3PL", 240000),
    ("WHS-DHK01", "다카 3PL", "REG-BD", "3PL", 210000),
]
# 물류센터를 24개로 확장(지역별 변형)
_WHS_EXTRA = []
for base in list(WAREHOUSES):
    for n in (2, 3):
        _WHS_EXTRA.append((f"{base[0]}-{n}", f"{base[1]} {n}동", base[2], base[3],
                           int(base[4] * (0.6 + 0.1 * n))))
WAREHOUSES = WAREHOUSES + _WHS_EXTRA

CARE = [
    ("CARE-01", "30도 이하 손세탁", "HAND WASH COLD"),
    ("CARE-02", "찬물 기계세탁", "MACHINE WASH COLD"),
    ("CARE-03", "드라이클리닝", "DRY CLEAN ONLY"),
    ("CARE-04", "단독세탁", "WASH SEPARATELY"),
    ("CARE-05", "건조기 사용금지", "DO NOT TUMBLE DRY"),
    ("CARE-06", "중간온도 다림질", "IRON MEDIUM"),
    ("CARE-07", "표백금지", "DO NOT BLEACH"),
    ("CARE-08", "그늘 건조", "DRY IN SHADE"),
]

BRAND_DEFS = [
    ("BRD-HANEUL", "HANEUL STUDIO", "하늘스튜디오", 2016, "WOMEN", "미니멀 데일리 우먼즈"),
    ("BRD-MIRAE", "MIRAE WEAR", "미래웨어", 2011, "UNISEX", "합리적 가격의 베이직 캐주얼"),
    ("BRD-NOVA", "NOVA KNIT", "노바니트", 2018, "WOMEN", "니트 전문 컨템포러리"),
    ("BRD-CHEONGDAM", "CHEONGDAM LAB", "청담랩", 2014, "WOMEN", "프리미엄 테일러링"),
    ("BRD-SEOULDENIM", "SEOUL DENIM", "서울데님", 2013, "UNISEX", "데님·워크웨어"),
    ("BRD-ORBIT", "ORBIT SPORTS", "오르빗스포츠", 2019, "UNISEX", "퍼포먼스 액티브웨어"),
    ("BRD-TERRA", "TERRA OUTDOOR", "테라아웃도어", 2009, "UNISEX", "아웃도어·기능성"),
    ("BRD-LUMEN", "LUMEN FORMAL", "루멘포멀", 2007, "MEN", "포멀·비즈니스 캐주얼"),
    ("BRD-ADO", "ADO KIDS", "아도키즈", 2017, "UNISEX", "아동복"),
    ("BRD-PUME", "PUME ACCESSORY", "푸메액세서리", 2015, "UNISEX", "액세서리·소품"),
    ("BRD-ONDA", "ONDA LIFESTYLE", "온다리빙", 2020, "UNISEX", "리빙·웨어 라이프스타일"),
    ("BRD-GARAM", "GARAM ATELIER", "가람아뜰리에", 2012, "WOMEN", "핸드메이드 소량 생산"),
]

L1_DEFS = ["APPAREL", "OUTERWEAR", "ACTIVEWEAR", "ACCESSORIES", "SHOES", "BAGS"]
L1_KO = {"APPAREL": "의류", "OUTERWEAR": "아우터", "ACTIVEWEAR": "액티브웨어",
         "ACCESSORIES": "액세서리", "SHOES": "신발", "BAGS": "가방"}
L2_DEFS = [
    ("APPAREL", "TOPS", "T-SHIRT", "티셔츠"), ("APPAREL", "SHIRTS", "SHIRT", "셔츠"),
    ("APPAREL", "KNITWEAR", "SWEATER", "니트"), ("APPAREL", "BOTTOMS", "PANTS", "팬츠"),
    ("APPAREL", "DRESSES", "DRESS", "원피스"), ("APPAREL", "UNDERWEAR", "BRIEF", "이너웨어"),
    ("OUTERWEAR", "JACKETS", "JACKET", "재킷"), ("OUTERWEAR", "COATS", "COAT", "코트"),
    ("OUTERWEAR", "PADDING", "PADDING", "패딩"), ("OUTERWEAR", "BLAZERS", "BLAZER", "블레이저"),
    ("ACTIVEWEAR", "LEGGINGS", "LEGGINGS", "레깅스"), ("ACTIVEWEAR", "SPORTS_TOPS", "SPORTS TOP", "스포츠탑"),
    ("ACTIVEWEAR", "TRAINING", "TRAINING PANTS", "트레이닝팬츠"), ("ACTIVEWEAR", "OUTDOOR", "OUTDOOR JACKET", "아웃도어재킷"),
    ("ACCESSORIES", "HATS", "CAP", "모자"), ("ACCESSORIES", "SCARVES", "SCARF", "스카프"),
    ("ACCESSORIES", "SOCKS", "SOCKS", "양말"), ("ACCESSORIES", "BELTS", "BELT", "벨트"),
    ("SHOES", "SNEAKERS", "SNEAKER", "스니커즈"), ("SHOES", "BOOTS", "BOOT", "부츠"),
    ("SHOES", "SANDALS", "SANDAL", "샌들"),
    ("BAGS", "TOTES", "TOTE BAG", "토트백"), ("BAGS", "BACKPACKS", "BACKPACK", "백팩"),
    ("BAGS", "CROSSBODY", "CROSSBODY BAG", "크로스백"),
]
MODS = ["BASIC", "OVERSIZED", "SLIM", "RELAXED", "CROPPED", "LONG", "UTILITY", "PLEATED"]
FIT_MAP = {"BASIC": "REGULAR", "OVERSIZED": "OVERSIZED", "SLIM": "SLIM",
           "RELAXED": "RELAXED", "CROPPED": "REGULAR", "LONG": "LONG",
           "UTILITY": "REGULAR", "PLEATED": "REGULAR"}
MODS_KO = {"BASIC": "베이직", "OVERSIZED": "오버사이즈", "SLIM": "슬림", "RELAXED": "릴랙스",
           "CROPPED": "크롭", "LONG": "롱", "UTILITY": "유틸리티", "PLEATED": "플리츠"}

# =====================================================================
# 4. 엔티티 생성 + 트리플
# =====================================================================
# ---- 클래스 계층 (스키마 그래프에 함께 적재)
for cname, meta in CLASSES.items():
    cls_node = {"id": "fax:" + cname, "cls": "owl:Class", "label": cname}
    FAM["ontology_class"].append(mkrow(cls_node, "rdf:type", "owl:Class",
                                       kind="class", graph="graph/ontology", src="ONTOLOGY"))
    FAM["ontology_class"].append(mkrow(cls_node, "rdfs:label", val=meta["ko"], lang="ko",
                                       graph="graph/ontology", src="ONTOLOGY"))
    if meta["parent"]:
        FAM["ontology_class"].append(mkrow(cls_node, "rdfs:subClassOf", meta["parent"],
                                           kind="class", graph="graph/ontology", src="ONTOLOGY"))

# ---- 지역
regions = {}
for rid, code, ko, cur in COUNTRIES:
    r = E(rid, "Region", f"{ko} ({code})", code=code, currency=cur)
    regions[rid] = r

# ---- 인증
certs = []
for cid, code, full, scope in CERTS:
    c = E(cid, "Certification", f"{code} - {full}", code=code, scope=scope)
    certs.append(c)

# ---- 세그먼트
segments = []
for sid, name, age, gender, tier in SEGMENTS:
    s = E(sid, "CustomerSegment", name, age=age, gender=gender, tier=tier)
    segments.append(s)

# ---- 채널
channels = []
for cid, name, ctype in CHANNELS:
    c = E(cid, "Channel", name, ctype=ctype)
    channels.append(c)

# ---- 관리지침
cares = []
for cid, text, code in CARE:
    c = E(cid, "CareInstruction", text, code=code)
    cares.append(c)

# ---- 색상/사이즈
colors = []
for cid, en, ko, hexv, fam in COLORS:
    c = E(cid, "Colorway", en, ko=ko, hexv=hexv, fam=fam)
    colors.append(c)

sizes = {}
for sysname, lst in SIZES.items():
    sizes[sysname] = []
    for sid, label, sysc, order in lst:
        s = E(sid, "Size", f"{label} ({sysc})", label_text=label, sys=sysc, order=order)
        sizes[sysname].append(s)

# ---- 섬유
fibers = []
for fid, en, ko, recycled, origin in FIBERS:
    f = E(fid, "Fiber", en, ko=ko, recycled=recycled, origin=origin)
    fibers.append(f)

# ---- 원단
fabrics = []
for i in range(1, 61):
    fib = random.choice(fibers)
    second = random.choice([x for x in fibers if x is not fib])
    ratio = random.choice([55, 60, 65, 70, 80, 95, 100])
    weave = random.choice(WEAVES)
    gsm = random.choice([95, 110, 120, 135, 150, 180, 210, 240, 280, 320, 380, 450])
    fb = E(f"FAB-{i:03d}", "Fabric", f"{fib['label']} {weave} {gsm}GSM",
           fib=fib, second=second, ratio=ratio, weave=weave, gsm=gsm)
    fabrics.append(fb)

# ---- 부자재
trims = []
for tid, en, ko, ttype, uom in TRIMS:
    t = E(tid, "Trim", en, ko=ko, ttype=ttype, uom=uom)
    trims.append(t)

# ---- 협력사
supplier_defs = []
for i in range(1, 46):
    supplier_defs.append(("Factory", f"FAC-{i:03d}"))
for i in range(1, 31):
    supplier_defs.append(("MaterialMill", f"MIL-{i:03d}"))
for i in range(1, 16):
    supplier_defs.append(("TrimSupplier", f"TRS-{i:03d}"))

FAC_NAMES = ["SAIGON GARMENT", "HANOI APPAREL", "JAKARTA SEWING", "DHaka KNIT COMPLEX",
             "PRATO TEXTILE", "ISTANBUL MODA", "TIANJIN FASHION", "TIREGEN APPAREL",
             "BANGALORE STITCH", "DA NANG GARMENT", "YANGON CUT&SEW", "COLOMBO APPAREL",
             "HOCHIMINH TAILOR", "SURABAYA GARMENT", "CIMAHI SEWING", "NHA TRANG KNIT"]
MILL_NAMES = ["SHANGHAI FABRIC", "GUANGZHOU KNIT", "DAEGU TEXTILE", "OSAKA WEAVING",
              "PRATO MILL", "BURSA FABRIC", "SURAT WEAVING", "TAIPEI TEXTILE",
              "ISTANBUL DENIM", "CHENNAI SPINNING", "HANGZHOU SILK", "DA NANG MILL"]
TRIM_NAMES = ["YKK VIETNAM", "SBS ZIPPER", "KOREA BUTTON", "DAEGU TRIM", "NINGBO TRIM",
              "ISTANBUL ACCESSORY", "MUMBAI TRIM", "SEOUL LABEL"]

factories, mills, trim_sups, suppliers = [], [], [], []
for cls, sid in supplier_defs:
    idx = int(sid.split("-")[1])
    country = random.choices(list(regions.values()), weights=[3, 4, 3, 3, 3, 2, 2, 1])[0]
    if cls == "Factory":
        nm = FAC_NAMES[(idx - 1) % len(FAC_NAMES)] + f" {idx:02d}"
        sup = E(sid, "Factory", nm, country=country, tier=1)
        factories.append(sup)
    elif cls == "MaterialMill":
        nm = MILL_NAMES[(idx - 1) % len(MILL_NAMES)] + f" {idx:02d}"
        sup = E(sid, "MaterialMill", nm, country=country, tier=2)
        mills.append(sup)
    else:
        nm = TRIM_NAMES[(idx - 1) % len(TRIM_NAMES)] + f" {idx:02d}"
        sup = E(sid, "TrimSupplier", nm, country=country, tier=2)
        trim_sups.append(sup)
    suppliers.append(sup)

# ---- 생산라인
lines = []
for f in factories:
    for n in range(1, random.choice([2, 3]) + 1):
        lines.append(E(f"LIN-{f['id'][-3:]}-{n}", "ProductionLine",
                       f"{f['label']} LINE {n}", factory=f, n=n))

# ---- 설비
machines = []
for mid, en, ko, mtype, cap in MACHINES:
    machines.append(E(mid, "Machine", f"{en} ({ko})", mtype=mtype, cap=cap))

# ---- 공정
processes = []
for pid, code, ko, smv in PROCESSES:
    processes.append(E(pid, "Process", f"{ko} ({code})", code=code, smv=smv))

# ---- 결함유형
defect_types = []
for did, en, ko, cat, w in DEFECT_TYPES:
    defect_types.append(E(did, "DefectType", f"{en} / {ko}", ko=ko, cat=cat, weight=w))

# ---- 브랜드
brands = []
for bid, en, ko, founded, gender, pos in BRAND_DEFS:
    b = E(bid, "Brand", en, ko=ko, founded=founded, gender=gender, pos=pos)
    brands.append(b)

# ---- 카테고리
cat_l1, cat_l2, cat_l3 = [], [], []
for l1 in L1_DEFS:
    c = E(f"CAT-L1-{l1}", "CategoryL1", f"{l1}", ko=L1_KO[l1], level=1)
    cat_l1.append(c)
for l1, l2, noun, ko in L2_DEFS:
    c = E(f"CAT-L2-{l1}-{l2}", "CategoryL2", f"{l2}", ko=ko, level=2, parent=l1)
    cat_l2.append(c)
    for m in random.sample(MODS, 3):
        c3 = E(f"CAT-L3-{l1}-{l2}-{m}", "CategoryL3",
               f"{m} {noun}", ko=f"{MODS_KO[m]} {ko}", level=3, noun=noun,
               parent=l2, parent_obj=c)
        cat_l3.append(c3)

# ---- 컬렉션
collections = []
for i in range(1, 19):
    brand = random.choice(brands)
    season = random.choice(["SS", "FW", "RESORT", "PRE"])
    year = random.choice([2024, 2025, 2026])
    c = E(f"COL-{i:03d}", "Collection", f"{brand['label']} {year} {season}",
          brand=brand, season=f"{year} {season}", year=year)
    collections.append(c)

# ---- 스타일
styles = []
for i in range(1, N_STYLES + 1):
    brand = random.choice(brands)
    l3 = random.choice(cat_l3)
    coll = random.choice([c for c in collections if c["brand"] is brand]) if any(
        c["brand"] is brand for c in collections) else random.choice(collections)
    mod = random.choice(MODS)
    name = f"{mod} {l3['noun']}"
    fab = random.choice(fabrics)
    gender = brand["gender"]
    price = int(random.choice([39000, 49000, 59000, 69000, 79000, 99000, 129000,
                               159000, 199000, 249000, 299000, 399000]) / 1000) * 1000
    st = E(f"STY-{i:05d}", "Style", name,
           brand=brand, coll=coll, l3=l3, fabric=fab, gender=gender,
           price=price, season=coll["season"], mod=mod, noun=l3["noun"], ko=l3["ko"])
    styles.append(st)

# ---- SKU (스타일 일부에 대해 컬러×사이즈 전개)
skus = []
sku_style_pool = random.sample(styles, N_SKU_STYLES)
for st in sku_style_pool:
    sysname = "WOMEN" if st["gender"] == "WOMEN" else ("MEN" if st["gender"] == "MEN" else "UNISEX")
    n_color = random.choice([2, 2, 3])
    colorset = random.sample(colors, n_color)
    sizeset = sizes[sysname][:random.choice([4, 5])]
    for ci, c in enumerate(colorset, 1):
        for si, s in enumerate(sizeset, 1):
            sku = E(f"SKU-{st['id'][-5:]}-{ci}{si}", "SKU",
                    f"{st['label']} / {c['label']} / {s['label_text']}",
                    style=st, color=c, size=s)
            skus.append(sku)

skus = random.sample(skus, min(N_SKU, len(skus)))

# ---- 테크팩 / 샘플
techpacks = []
for st in styles:
    tp = E(f"TP-{st['id'][-5:]}", "TechPack", f"TECHPACK {st['id']}", style=st)
    techpacks.append(tp)

samples = []
for st in random.sample(styles, N_SAMPLES):
    sm = E(f"SMP-{st['id'][-5:]}", "Sample", f"SAMPLE {st['id']}", style=st)
    samples.append(sm)

# ---- 생산오더 / 로트
orders = []
for i in range(1, N_ORDERS + 1):
    st = random.choice(styles)
    fac = random.choice(factories)
    qty = random.choice([300, 500, 800, 1000, 1500, 2000, 3000])
    req = rdate(date(2025, 1, 1), date(2026, 9, 30))
    due = (date.fromisoformat(req) + timedelta(days=random.choice([45, 60, 75, 90]))).isoformat()
    o = E(f"PO-{i:04d}", "ProductionOrder", f"PO {i:04d} / {st['label']}",
          style=st, factory=fac, qty=qty, req=req, due=due)
    orders.append(o)

lots = []
for o in orders:
    n_lot = random.choice([1, 2, 3])
    for k in range(n_lot):
        ln = random.choice([l for l in lines if l["factory"] is o["factory"]]) if any(
            l["factory"] is o["factory"] for l in lines) else random.choice(lines)
        lot = E(f"LOT-{o['id'][-4:]}-{k+1}", "ProductionLot",
                f"LOT {o['id'][-4:]}-{k+1}", order=o, line=ln,
                qty=int(o["qty"] / n_lot))
        lots.append(lot)

# ---- 공정단계
steps = []
step_seq = [processes[2], processes[3], processes[7], processes[8], processes[9]]
for seq, lot in enumerate(random.sample(lots, min(N_STEPS, len(lots))), 1):
    if True:
        prc = random.choice(step_seq)
        mach = random.choice([m for m in machines if m["mtype"] in
                              ("OVERLOCK", "LOCKSTITCH", "FLATLOCK", "FINISHING", "CUTTING")])
        s = E(f"PST-{lot['id'][-8:]}-{seq}", "ProcessStep",
              f"{prc['code']} STEP {seq} / {lot['id']}",
              lot=lot, prc=prc, seq=seq, mach=mach)
        steps.append(s)

# ---- 검사 / 결함
inspections = []
for lot in random.sample(lots, min(N_INSPECTIONS, len(lots))):
    insp = E(f"INS-{lot['id'][-8:]}", "QualityInspection", f"INSPECTION {lot['id']}", lot=lot)
    inspections.append(insp)

defects = []
for insp in inspections:
    for _ in range(random.choice([0, 0, 1, 1, 2])):
        if len(defects) >= N_DEFECTS:
            break
        dt = random.choice(defect_types)
        d = E(f"DFC-{insp['id'][-8:]}-{len(defects):05d}", "Defect",
              f"{dt['ko']} / {insp['id']}", insp=insp, dtype=dt)
        defects.append(d)

# ---- 재고
warehouses = [E(w[0], "Warehouse", w[1], region=regions[w[2]], wtype=w[3], cap=w[4])
              for w in WAREHOUSES]

inventory = []
for idx, sku in enumerate(random.sample(skus, min(N_INVENTORY, len(skus))), 1):
    wh = random.choice(warehouses)
    w = E(f"INV-{idx:05d}", "InventoryItem",
          f"INV {sku['id']}", sku=sku, wh=wh)
    inventory.append(w)

# ---- 물류센터(엔티티는 재고 생성 이전에 정의됨)

# ---- 판매오더 / 출하
sales_orders = []
for i in range(1, N_SALES + 1):
    sku = random.choice(skus)
    ch = random.choice(channels)
    so = E(f"SO-{i:04d}", "SalesOrder", f"SO {i:04d} / {sku['label']}",
           sku=sku, channel=ch, qty=random.choice([1, 1, 2, 2, 3, 5, 10]),
           od=rdate(date(2026, 1, 1), date(2026, 11, 30)))
    sales_orders.append(so)

shipments = []
for so in random.sample(sales_orders, min(N_SHIP, len(sales_orders))):
    sh = E(f"SHP-{so['id'][-4:]}", "Shipment", f"SHIPMENT {so['id']}",
           so=so, wh=random.choice(warehouses), rg=random.choice(list(regions.values())))
    shipments.append(sh)

# ---- 환경발자국
footprints = []
for st in random.sample(styles, min(N_FP, len(styles))):
    fp = E(f"FP-{st['id'][-5:]}", "SustainabilityFootprint", f"FOOTPRINT {st['id']}", style=st)
    footprints.append(fp)

# =====================================================================
# 5. 트리플 방출
# =====================================================================
G = dict(product="graph/product", material="graph/material", supply="graph/supply",
         prod="graph/production", qual="graph/quality", logi="graph/logistics",
         comm="graph/commerce", esg="graph/esg", onto="graph/ontology")

# --- 클래스/브랜드/카테고리 등 기준정보
for b in brands:
    add("brand", b, "rdf:type", "Brand", kind="class", graph=G["product"], src="PIM")
    add("brand", b, "rdfs:label", val=b["label"], lang="en", graph=G["product"], src="PIM")
    add("brand", b, "rdfs:label", val=b["ko"], lang="ko", graph=G["product"], src="PIM")
    add("brand", b, "brandFoundedYear", val=b["founded"], dt="xsd:integer", graph=G["product"], src="PIM")
    add("brand", b, "brandPositioning", val=b["pos"], graph=G["product"], src="PIM")
    add("brand", b, "targetsSegment", random.choice(segments), graph=G["product"], src="PIM")
    add("brand", b, "dcterms:identifier", val=b["id"], graph=G["product"], src="PIM")

for c in cat_l1 + cat_l2 + cat_l3:
    add("category", c, "rdf:type", c["cls"], kind="class", graph=G["onto"], src="PIM")
    add("category", c, "rdfs:label", val=c["label"], lang="en", graph=G["onto"], src="PIM")
    add("category", c, "rdfs:label", val=c["ko"], lang="ko", graph=G["onto"], src="PIM")
    if c["level"] == 2:
        add("category", c, "skos:broader",
            [x for x in cat_l1 if x["label"] == c["parent"]][0], graph=G["onto"], src="PIM")
    elif c["level"] == 3:
        add("category", c, "skos:broader", c["parent_obj"], graph=G["onto"], src="PIM")

for col in colors:
    add("color", col, "rdf:type", "Colorway", kind="class", graph=G["product"], src="PIM")
    add("color", col, "rdfs:label", val=col["label"], lang="en", graph=G["product"], src="PIM")
    add("color", col, "rdfs:label", val=col["ko"], lang="ko", graph=G["product"], src="PIM")
    add("color", col, "hasHexCode", val=col["hexv"], graph=G["product"], src="PIM")
    add("color", col, "colorFamily", val=col["fam"], graph=G["product"], src="PIM")

for sysname, lst in sizes.items():
    for s in lst:
        add("size", s, "rdf:type", "Size", kind="class", graph=G["product"], src="PIM")
        add("size", s, "rdfs:label", val=s["label"], graph=G["product"], src="PIM")
        add("size", s, "sizeSystem", val=s["sys"], graph=G["product"], src="PIM")
        add("size", s, "sortOrder", val=s["order"], dt="xsd:integer", graph=G["product"], src="PIM")

# --- 섬유/원단/부자재
for f in fibers:
    add("fiber", f, "rdf:type", "Fiber", kind="class", graph=G["material"], src="PLM")
    add("fiber", f, "rdfs:label", val=f["label"], lang="en", graph=G["material"], src="PLM")
    add("fiber", f, "rdfs:label", val=f["ko"], lang="ko", graph=G["material"], src="PLM")
    add("fiber", f, "isRecycled", val=str(f["recycled"]).lower(), dt="xsd:boolean",
        graph=G["material"], src="PLM")
    add("fiber", f, "fiberOrigin", val=f["origin"], graph=G["material"], src="PLM")

for fb in fabrics:
    add("fabric", fb, "rdf:type", "Fabric", kind="class", graph=G["material"], src="PLM")
    add("fabric", fb, "rdfs:label", val=fb["label"], graph=G["material"], src="PLM")
    add("fabric", fb, "composedOfFiber", fb["fib"], graph=G["material"], src="PLM")
    add("fabric", fb, "fiberRatioPercent", val=fb["ratio"], dt="xsd:decimal",
        unit="%", graph=G["material"], src="PLM")
    add("fabric", fb, "hasGSM", val=fb["gsm"], dt="xsd:integer", unit="g/m2",
        graph=G["material"], src="PLM")
    add("fabric", fb, "hasWeave", val=fb["weave"], graph=G["material"], src="PLM")
    add("fabric", fb, "hasWidthCm", val=random.choice([110, 120, 140, 150, 160]),
        dt="xsd:decimal", unit="cm", graph=G["material"], src="PLM")
    add("fabric", fb, "hasFinish", val=random.choice(FINISHES), graph=G["material"], src="PLM")
    add("fabric", fb, "hasMOQ", val=random.choice([300, 500, 1000, 2000, 3000]),
        dt="xsd:integer", unit="m", graph=G["material"], src="PLM")
    add("fabric", fb, "hasLeadTimeDays", val=random.choice([14, 21, 30, 45, 60]),
        dt="xsd:integer", unit="day", graph=G["material"], src="PLM")
    add("fabric", fb, "suppliedBy", random.choice(mills), graph=G["supply"], src="SCM")

for t in trims:
    add("trim", t, "rdf:type", "Trim", kind="class", graph=G["material"], src="PLM")
    add("trim", t, "rdfs:label", val=t["label"], lang="en", graph=G["material"], src="PLM")
    add("trim", t, "rdfs:label", val=t["ko"], lang="ko", graph=G["material"], src="PLM")

# --- 협력사
for sup in suppliers:
    add("supplier", sup, "rdf:type", sup["cls"], kind="class", graph=G["supply"], src="SCM")
    add("supplier", sup, "rdfs:label", val=sup["label"], graph=G["supply"], src="SCM")
    add("supplier", sup, "hasTier", val=sup["tier"], dt="xsd:integer", graph=G["supply"], src="SCM")
    add("supplier", sup, "locatedIn", sup["country"], graph=G["supply"], src="SCM")
    add("supplier", sup, "hasMonthlyCapacity",
        val=random.choice([20000, 35000, 50000, 80000, 120000]), dt="xsd:integer",
        unit="EA/month", graph=G["supply"], src="SCM")
    add("supplier", sup, "hasAuditScore", val=round(random.uniform(62, 98), 1),
        dt="xsd:decimal", unit="score", graph=G["supply"], src="SCM")
    add("supplier", sup, "hasLeadTimeDaysSupplier",
        val=random.choice([20, 30, 45, 60, 75]), dt="xsd:integer", unit="day",
        graph=G["supply"], src="SCM")
    for crt in random.sample(certs, random.choice([1, 1, 2, 3])):
        add("supplier", sup, "certifiedBy", crt, graph=G["esg"], src="ESG")
    for prc in random.sample(processes, 3):
        add("supplier", sup, "supportsProcess", prc, graph=G["supply"], src="SCM")

for m in mills:
    for fb in random.sample(fabrics, 3):
        add("supply", m, "suppliesFabric", fb, graph=G["supply"], src="SCM")

# --- 지역/채널/세그먼트/관리지침
for rid, r in regions.items():
    add("region", r, "rdf:type", "Region", kind="class", graph=G["comm"], src="ERP")
    add("region", r, "rdfs:label", val=r["label"], lang="ko", graph=G["comm"], src="ERP")
    add("region", r, "regionCode", val=r["code"], graph=G["comm"], src="ERP")

for c in channels:
    add("channel", c, "rdf:type", "Channel", kind="class", graph=G["comm"], src="OMS")
    add("channel", c, "rdfs:label", val=c["label"], lang="ko", graph=G["comm"], src="OMS")
    add("channel", c, "channelType", val=c["ctype"], graph=G["comm"], src="OMS")

for s in segments:
    add("segment", s, "rdf:type", "CustomerSegment", kind="class", graph=G["comm"], src="CRM")
    add("segment", s, "rdfs:label", val=s["label"], lang="ko", graph=G["comm"], src="CRM")
    add("segment", s, "ageBand", val=s["age"], graph=G["comm"], src="CRM")
    add("segment", s, "priceTier", val=s["tier"], graph=G["comm"], src="CRM")

for c in cares:
    add("care", c, "rdf:type", "CareInstruction", kind="class", graph=G["product"], src="PLM")
    add("care", c, "careCode", val=c["code"], graph=G["product"], src="PLM")
    add("care", c, "careText", val=c["label"], lang="ko", graph=G["product"], src="PLM")

for crt in certs:
    add("cert", crt, "rdf:type", "Certification", kind="class", graph=G["esg"], src="ESG")
    add("cert", crt, "rdfs:label", val=crt["label"], graph=G["esg"], src="ESG")
    add("cert", crt, "issuedBy", val=random.choice(
        ["Control Union", "SGS", "Intertek", "TUV", "bluesign technologies"]),
        graph=G["esg"], src="ESG")
    add("cert", crt, "validUntil", val=rdate(date(2026, 1, 1), date(2028, 12, 31)),
        dt="xsd:date", graph=G["esg"], src="ESG")
    add("cert", crt, "certScope", val=crt["scope"], graph=G["esg"], src="ESG")

for prc in processes:
    add("process", prc, "rdf:type", "Process", kind="class", graph=G["onto"], src="MES")
    add("process", prc, "rdfs:label", val=prc["label"], lang="ko", graph=G["onto"], src="MES")
    add("process", prc, "standardMinuteValue", val=prc["smv"], dt="xsd:decimal",
        unit="min", graph=G["onto"], src="MES")

for m in machines:
    add("machine", m, "rdf:type", "Machine", kind="class", graph=G["prod"], src="MES")
    add("machine", m, "rdfs:label", val=m["label"], graph=G["prod"], src="MES")
    add("machine", m, "machineType", val=m["mtype"], graph=G["prod"], src="MES")
    add("machine", m, "machineCapacityPerHour", val=m["cap"], dt="xsd:integer",
        unit="EA/h", graph=G["prod"], src="MES")

for ln in lines:
    add("line", ln, "rdf:type", "ProductionLine", kind="class", graph=G["prod"], src="MES")
    add("line", ln, "rdfs:label", val=ln["label"], graph=G["prod"], src="MES")
    add("line", ln, "hasCapacityPerDay", val=random.choice([600, 800, 1000, 1200, 1500]),
        dt="xsd:integer", unit="EA/day", graph=G["prod"], src="MES")
    add("line", ln, "partOfFactory" if False else "locatedIn", ln["factory"]["country"],
        graph=G["prod"], src="MES")

for w in warehouses:
    add("warehouse", w, "rdf:type", "Warehouse", kind="class", graph=G["logi"], src="WMS")
    add("warehouse", w, "rdfs:label", val=w["label"], lang="ko", graph=G["logi"], src="WMS")
    add("warehouse", w, "locatedIn", w["region"], graph=G["logi"], src="WMS")
    add("warehouse", w, "warehouseType", val=w["wtype"], graph=G["logi"], src="WMS")
    add("warehouse", w, "warehouseCapacity", val=w["cap"], dt="xsd:integer",
        unit="EA", graph=G["logi"], src="WMS")

for dtp in defect_types:
    add("defecttype", dtp, "rdf:type", "DefectType", kind="class", graph=G["qual"], src="QMS")
    add("defecttype", dtp, "rdfs:label", val=dtp["label"], lang="ko", graph=G["qual"], src="QMS")
    add("defecttype", dtp, "hasDefectCode", val=dtp["id"], graph=G["qual"], src="QMS")
    add("defecttype", dtp, "defectCategory", val=dtp["cat"], graph=G["qual"], src="QMS")
    add("defecttype", dtp, "severityWeight", val=dtp["weight"], dt="xsd:decimal",
        graph=G["qual"], src="QMS")

# --- 컬렉션/스타일
for c in collections:
    add("collection", c, "rdf:type", "Collection", kind="class", graph=G["product"], src="PLM")
    add("collection", c, "rdfs:label", val=c["label"], graph=G["product"], src="PLM")
    add("collection", c, "plannedBy", c["brand"], graph=G["product"], src="PLM")
    add("collection", c, "hasSeason", val=c["season"], graph=G["product"], src="PLM")
    add("collection", c, "launchedIn", val=f"{c['year']}-{random.choice(['02','03','08','09'])}-15",
        dt="xsd:date", graph=G["product"], src="PLM")

for st in styles:
    add("style", st, "rdf:type", "Style", kind="class", graph=G["product"], src="PLM")
    add("style", st, "rdfs:label", val=st["label"], lang="en", graph=G["product"], src="PLM")
    add("style", st, "rdfs:label", val=f"{MODS_KO[st['mod']]} {st['ko']}", lang="ko",
        graph=G["product"], src="PLM")
    add("style", st, "hasCategory", st["l3"], graph=G["product"], src="PLM")
    add("style", st, "belongsToCollection", st["coll"], graph=G["product"], src="PLM")
    add("style", st, "designedBy", st["brand"], graph=G["product"], src="PLM")
    add("style", st, "hasFabric", st["fabric"], graph=G["material"], src="PLM")
    add("style", st, "hasGender", val=st["gender"], graph=G["product"], src="PLM")
    add("style", st, "hasPrice", val=st["price"], dt="xsd:decimal", unit="KRW",
        graph=G["product"], src="PLM")
    add("style", st, "targetsSegment", random.choice(segments), graph=G["comm"], src="CRM")
    for prc in random.sample([processes[0], processes[1], processes[2], processes[3],
                              processes[8], processes[9]], 2):
        add("style", st, "requiresProcess", prc, graph=G["prod"], src="PLM")
    add("style", st, "hasFit", val=FIT_MAP[st["mod"]], graph=G["product"], src="PLM")
    add("style", st, "hasCareInstruction", random.choice(cares), graph=G["product"], src="PLM")

# --- SKU
for sku in skus:
    add("sku", sku, "rdf:type", "SKU", kind="class", graph=G["product"], src="PIM")
    add("sku", sku, "rdfs:label", val=sku["label"], graph=G["product"], src="PIM")
    add("sku", sku, "variantOf", sku["style"], graph=G["product"], src="PIM")
    add("sku", sku, "hasColorway", sku["color"], graph=G["product"], src="PIM")
    add("sku", sku, "hasSize", sku["size"], graph=G["product"], src="PIM")
    add("sku", sku, "hasSKUCode", val=sku["id"].replace("SKU-", "8801"), graph=G["product"], src="PIM")

# --- 테크팩/샘플
for tp in techpacks:
    add("techpack", tp, "rdf:type", "TechPack", kind="class", graph=G["product"], src="PLM")
    add("techpack", tp, "rdfs:label", val=tp["label"], graph=G["product"], src="PLM")
    add("techpack", tp, "techPackOfStyle", tp["style"], graph=G["product"], src="PLM")
    add("style", tp["style"], "hasTechPack", tp, graph=G["product"], src="PLM")
    add("techpack", tp, "techPackVersion", val=f"v{random.choice([1,2,3])}.{random.randint(0,9)}",
        graph=G["product"], src="PLM")
    add("techpack", tp, "techPackStatus", val=random.choice(["DRAFT", "APPROVED", "APPROVED", "REVISED"]),
        graph=G["product"], src="PLM")

for sm in samples:
    add("sample", sm, "rdf:type", "Sample", kind="class", graph=G["product"], src="PLM")
    add("sample", sm, "rdfs:label", val=sm["label"], graph=G["product"], src="PLM")
    add("sample", sm, "sampleOfStyle", sm["style"], graph=G["product"], src="PLM")
    add("style", sm["style"], "hasSample", sm, graph=G["product"], src="PLM")
    add("sample", sm, "sampleRound", val=random.choice([1, 2, 3]), dt="xsd:integer",
        graph=G["product"], src="PLM")
    add("sample", sm, "sampleStatus", val=random.choice(["PENDING", "APPROVED", "APPROVED", "REJECTED"]),
        graph=G["product"], src="PLM")

# --- BOM
bom_items = []
for st in styles:
    for k in range(1):
        bi = E(f"BOM-{st['id'][-5:]}-{k+1}", "BOMItem", f"BOM {st['id']}-{k+1}", style=st)
        bom_items.append(bi)

for bi in bom_items:
    add("bom", bi, "rdf:type", "BOMItem", kind="class", graph=G["material"], src="PLM")
    add("bom", bi, "rdfs:label", val=bi["label"], graph=G["material"], src="PLM")
    add("bom", bi, "partOfStyle", bi["style"], graph=G["material"], src="PLM")
    if random.random() < 0.75:
        add("bom", bi, "usesMaterial", bi["style"]["fabric"], graph=G["material"], src="PLM")
        add("bom", bi, "quantity", val=round(random.uniform(0.8, 2.4), 2), dt="xsd:decimal",
            unit="M", graph=G["material"], src="PLM")
        add("bom", bi, "uom", val="M", graph=G["material"], src="PLM")
    else:
        tr = random.choice(trims)
        add("bom", bi, "usesTrim", tr, graph=G["material"], src="PLM")
        add("bom", bi, "quantity", val=random.choice([1, 2, 4, 6]), dt="xsd:decimal",
            unit="EA", graph=G["material"], src="PLM")
        add("bom", bi, "uom", val="EA", graph=G["material"], src="PLM")
    add("bom", bi, "isCritical", val=str(random.random() < 0.35).lower(), dt="xsd:boolean",
        graph=G["material"], src="PLM")

# --- 생산오더/로트/공정
for o in orders:
    add("order", o, "rdf:type", "ProductionOrder", kind="class", graph=G["prod"], src="ERP")
    add("order", o, "rdfs:label", val=o["label"], graph=G["prod"], src="ERP")
    add("order", o, "producesStyle", o["style"], graph=G["prod"], src="ERP")
    add("order", o, "assignedToFactory", o["factory"], graph=G["prod"], src="ERP")
    add("order", o, "orderQuantity", val=o["qty"], dt="xsd:integer", unit="EA",
        graph=G["prod"], src="ERP")
    add("order", o, "requestedDate", val=o["req"], dt="xsd:date", graph=G["prod"], src="ERP")
    add("order", o, "dueDate", val=o["due"], dt="xsd:date", graph=G["prod"], src="ERP")
    add("order", o, "orderStatus", val=random.choice(["PLANNED", "IN_PROGRESS", "CLOSED", "CLOSED"]),
        graph=G["prod"], src="ERP")

for lot in lots:
    add("lot", lot, "rdf:type", "ProductionLot", kind="class", graph=G["prod"], src="MES")
    add("lot", lot, "rdfs:label", val=lot["label"], graph=G["prod"], src="MES")
    add("lot", lot, "partOfOrder", lot["order"], graph=G["prod"], src="MES")
    add("order", lot["order"], "hasLot", lot, graph=G["prod"], src="MES")
    add("lot", lot, "lotQuantity", val=lot["qty"], dt="xsd:integer", unit="EA",
        graph=G["prod"], src="MES")
    add("lot", lot, "producedOnLine", lot["line"], graph=G["prod"], src="MES")
    add("lot", lot, "startedAt", val=rdate(date(2025, 3, 1), date(2026, 10, 31)),
        dt="xsd:date", graph=G["prod"], src="MES")
    add("lot", lot, "lotStatus", val=random.choice(["WIP", "DONE", "DONE", "HOLD"]),
        graph=G["prod"], src="MES")

for s in steps:
    add("step", s, "rdf:type", "ProcessStep", kind="class", graph=G["prod"], src="MES")
    add("step", s, "rdfs:label", val=s["label"], graph=G["prod"], src="MES")
    add("step", s, "partOfLot", s["lot"], graph=G["prod"], src="MES")
    add("step", s, "stepType", s["prc"], graph=G["prod"], src="MES")
    add("step", s, "sequenceNumber", val=s["seq"], dt="xsd:integer", graph=G["prod"], src="MES")
    add("step", s, "usesMachine", s["mach"], graph=G["prod"], src="MES")
    add("step", s, "cycleTimeSec", val=round(random.uniform(18, 420), 1), dt="xsd:decimal",
        unit="sec", graph=G["prod"], src="MES")
    add("step", s, "defectRate", val=round(random.uniform(0.2, 6.5), 2), dt="xsd:decimal",
        unit="%", graph=G["qual"], src="QMS")

# --- 품질
for insp in inspections:
    passed = random.randint(180, 480)
    defect_q = random.randint(0, 30)
    add("inspection", insp, "rdf:type", "QualityInspection", kind="class", graph=G["qual"], src="QMS")
    add("inspection", insp, "rdfs:label", val=insp["label"], graph=G["qual"], src="QMS")
    add("inspection", insp, "inspectsLot", insp["lot"], graph=G["qual"], src="QMS")
    add("inspection", insp, "inspectedQuantity", val=passed + defect_q, dt="xsd:integer",
        unit="EA", graph=G["qual"], src="QMS")
    add("inspection", insp, "passedQuantity", val=passed, dt="xsd:integer", unit="EA",
        graph=G["qual"], src="QMS")
    add("inspection", insp, "defectQuantity", val=defect_q, dt="xsd:integer", unit="EA",
        graph=G["qual"], src="QMS")
    add("inspection", insp, "inspectionDate", val=rdate(date(2025, 4, 1), date(2026, 11, 15)),
        dt="xsd:date", graph=G["qual"], src="QMS")
    add("inspection", insp, "inspectionGrade", val=random.choices(
        ["A", "B", "C"], weights=[6, 3, 1])[0], graph=G["qual"], src="QMS")

for d in defects:
    add("defect", d, "rdf:type", "Defect", kind="class", graph=G["qual"], src="QMS")
    add("defect", d, "rdfs:label", val=d["label"], lang="ko", graph=G["qual"], src="QMS")
    add("defect", d, "hasDefectType", d["dtype"], graph=G["qual"], src="QMS")
    add("inspection", d["insp"], "foundDefect", d, graph=G["qual"], src="QMS")
    add("defect", d, "severity", val=random.choices(["CRITICAL", "MAJOR", "MINOR"],
                                                    weights=[1, 4, 7])[0], graph=G["qual"], src="QMS")
    add("defect", d, "defectQty", val=random.randint(1, 12), dt="xsd:integer", unit="EA",
        graph=G["qual"], src="QMS")
    add("defect", d, "rootCause", val=random.choice(
        ["MACHINE_TENSION", "OPERATOR_SKILL", "FABRIC_DEFECT", "PATTERN_ERROR",
         "TRIM_QUALITY", "PROCESS_SETTING"]), graph=G["qual"], src="QMS")
    add("defect", d, "detectedAtStep", random.choice(processes), graph=G["qual"], src="QMS")
    add("defect", d, "defectOnStyle", d["insp"]["lot"]["order"]["style"], graph=G["qual"], src="QMS")

# --- 재고
for w in inventory:
    add("inventory", w, "rdf:type", "InventoryItem", kind="class", graph=G["logi"], src="WMS")
    add("inventory", w, "rdfs:label", val=w["label"], graph=G["logi"], src="WMS")
    add("inventory", w, "stockOfSKU", w["sku"], graph=G["logi"], src="WMS")
    add("inventory", w, "storedAt", w["wh"], graph=G["logi"], src="WMS")
    on_hand = random.randint(0, 2400)
    add("inventory", w, "onHandQuantity", val=on_hand, dt="xsd:integer", unit="EA",
        graph=G["logi"], src="WMS")
    add("inventory", w, "availableQuantity", val=max(0, on_hand - random.randint(0, 120)),
        dt="xsd:integer", unit="EA", graph=G["logi"], src="WMS")
    add("inventory", w, "safetyStock", val=random.choice([50, 100, 150, 200, 300]),
        dt="xsd:integer", unit="EA", graph=G["logi"], src="WMS")
    add("inventory", w, "lastCountedOn", val=rdate(date(2026, 6, 1), date(2026, 11, 30)),
        dt="xsd:date", graph=G["logi"], src="WMS")

# --- 판매/출하
for so in sales_orders:
    add("sales", so, "rdf:type", "SalesOrder", kind="class", graph=G["comm"], src="OMS")
    add("sales", so, "rdfs:label", val=so["label"], graph=G["comm"], src="OMS")
    add("sales", so, "orderOfSKU", so["sku"], graph=G["comm"], src="OMS")
    add("sales", so, "soldVia", so["channel"], graph=G["comm"], src="OMS")
    add("sales", so, "salesQuantity", val=so["qty"], dt="xsd:integer", unit="EA",
        graph=G["comm"], src="OMS")
    add("sales", so, "orderedOn", val=so["od"], dt="xsd:date", graph=G["comm"], src="OMS")
    add("sales", so, "salesStatus", val=random.choices(
        ["CONFIRMED", "SHIPPED", "CANCELLED"], weights=[4, 5, 1])[0], graph=G["comm"], src="OMS")

for sh in shipments:
    add("ship", sh, "rdf:type", "Shipment", kind="class", graph=G["logi"], src="WMS")
    add("ship", sh, "rdfs:label", val=sh["label"], graph=G["logi"], src="WMS")
    add("ship", sh, "fulfillsOrder", sh["so"], graph=G["logi"], src="OMS")
    add("ship", sh, "shipsFrom", sh["wh"], graph=G["logi"], src="WMS")
    add("ship", sh, "shipsTo", sh["rg"], graph=G["logi"], src="WMS")
    add("ship", sh, "shippedOn", val=rdate(date(2026, 2, 1), date(2026, 11, 30)),
        dt="xsd:date", graph=G["logi"], src="WMS")
    add("ship", sh, "carrier", val=random.choice(["CJ대한통운", "한진택배", "DHL", "FedEx", "롯데긴빌"]),
        graph=G["logi"], src="WMS")

# --- ESG
for fp in footprints:
    add("fp", fp, "rdf:type", "SustainabilityFootprint", kind="class", graph=G["esg"], src="ESG")
    add("fp", fp, "rdfs:label", val=fp["label"], graph=G["esg"], src="ESG")
    add("fp", fp, "footprintOfStyle", fp["style"], graph=G["esg"], src="ESG")
    add("fp", fp, "waterLitersPerUnit", val=round(random.uniform(800, 4200), 1),
        dt="xsd:decimal", unit="L", graph=G["esg"], src="ESG")
    add("fp", fp, "co2KgPerUnit", val=round(random.uniform(1.2, 14.5), 2),
        dt="xsd:decimal", unit="kgCO2e", graph=G["esg"], src="ESG")
    add("fp", fp, "energyKwhPerUnit", val=round(random.uniform(0.8, 9.2), 2),
        dt="xsd:decimal", unit="kWh", graph=G["esg"], src="ESG")
    add("fp", fp, "recycledContentPercent", val=random.choice([0, 0, 5, 10, 20, 30, 50]),
        dt="xsd:decimal", unit="%", graph=G["esg"], src="ESG")
    add("fp", fp, "calculatedOn", val=rdate(date(2026, 1, 1), date(2026, 11, 30)),
        dt="xsd:date", graph=G["esg"], src="ESG")

# =====================================================================
# 6. 50,000행 정렬 및 보정
# =====================================================================
base_rows = []
for fam in FAM:
    base_rows.extend(FAM[fam])

print("[base] families:", {k: len(v) for k, v in FAM.items()})
print("[base] total:", len(base_rows))

# 부족분은 식별자(dcterms:identifier) 트리플로 보충 — 개체 무결성 유지
reserve = []
for eid, e in REG.items():
    if e["cls"] == "owl:Class":
        continue
    reserve.append(mkrow(e, "dcterms:identifier", val=eid,
                         graph="graph/ontology", src="MDM", conf=0.999))
random.shuffle(reserve)


def rows_for_class(cname):
    return [r for r in base_rows if r["sc"] == cname]


if len(base_rows) > TARGET_TRIPLES:
    raise SystemExit(f"base rows {len(base_rows)} > {TARGET_TRIPLES}; 상수 조정 필요")

need = TARGET_TRIPLES - len(base_rows)
if need > len(reserve):
    raise SystemExit(f"reserve 부족: need={need}, reserve={len(reserve)}")
all_rows = base_rows + reserve[:need]
print("[fill] base=%d, identifier_fill=%d, total=%d" % (len(base_rows), need, len(all_rows)))

# 중복 트리플 제거 후 재보정
seen = set()
dedup = []
for r in all_rows:
    key = (r["s"], r["p"], r["oid"] or r["val"], r["lang"])
    if key in seen:
        continue
    seen.add(key)
    dedup.append(r)
if len(dedup) < TARGET_TRIPLES:
    extra_pool = [x for x in reserve[need:] if (x["s"], x["p"], x["val"], x["lang"]) not in seen]
    dedup.extend(extra_pool[:TARGET_TRIPLES - len(dedup)])
all_rows = dedup[:TARGET_TRIPLES]
assert len(all_rows) == TARGET_TRIPLES

all_rows.sort(key=lambda r: (r["graph"], r["sc"], r["s"], r["p"], r["ok"], r["oid"]))

COLS = ["triple_id", "split", "subject_id", "subject_class", "subject_label",
        "predicate", "predicate_ko", "object_kind", "object_id", "object_class",
        "object_label", "object_datatype", "object_value", "unit", "language",
        "graph", "source_system", "valid_from", "confidence"]


def split_of(sid):
    h = int(hashlib.md5(sid.encode("utf-8")).hexdigest(), 16) % 10
    return "train" if h < 8 else ("valid" if h == 8 else "test")


with open(OUT_CSV, "w", newline="", encoding="utf-8-sig") as f:
    w = csv.writer(f, quoting=csv.QUOTE_MINIMAL)
    w.writerow(COLS)
    for i, r in enumerate(all_rows, 1):
        w.writerow([
            f"T{i:06d}", split_of(r["s"]), r["s"], r["sc"], r["sl"],
            r["p"], PROPS[r["p"]]["ko"], r["ok"], r["oid"], r["oc"], r["ol"],
            r["dt"], r["val"], r["unit"], r["lang"], r["graph"], r["src"],
            rdate(date(2023, 1, 1), date(2026, 12, 1)),
            f"{r['conf']:.3f}",
        ])

# =====================================================================
# 7. TTL 스키마 + 데이터 사전
# =====================================================================
ttl = []
ttl.append("@prefix fax: <%s> ." % FAX)
ttl.append("@prefix owl: <http://www.w3.org/2002/07/owl#> .")
ttl.append("@prefix rdf: <http://www.w3.org/1999/02/22-rdf-syntax-ns#> .")
ttl.append("@prefix rdfs: <http://www.w3.org/2000/01/rdf-schema#> .")
ttl.append("@prefix skos: <http://www.w3.org/2004/02/skos/core#> .")
ttl.append("@prefix xsd: <http://www.w3.org/2001/XMLSchema#> .")
ttl.append("@prefix dcterms: <http://purl.org/dc/terms/> .")
ttl.append("")
ttl.append("fax:Ontology a owl:Ontology ;")
ttl.append('    rdfs:label "Fashion Manufacturing AX Ontology"@en ,')
ttl.append('              "패션 제조 AX 온톨로지"@ko ;')
ttl.append('    rdfs:comment "패션 제조기업 AX 전환용 합성데이터 스키마 (클래스 %d, 프로퍼티 %d)"@ko .'
           % (len(CLASSES), len(PROPS)))
ttl.append("")
ttl.append("# ---------------- Classes ----------------")
for cname, meta in CLASSES.items():
    ttl.append("fax:%s a owl:Class ;" % cname)
    ttl.append('    rdfs:label "%s"@ko , "%s"@en ;' % (meta["ko"], cname))
    if meta["parent"]:
        ttl.append("    rdfs:subClassOf fax:%s ;" % meta["parent"])
    ttl.append('    rdfs:comment "%s"@ko .' % meta["desc"].replace('"', "'"))
    ttl.append("")
ttl.append("# ---------------- Properties ----------------")
for pname, meta in PROPS.items():
    if pname in ("rdf:type", "rdfs:subClassOf", "rdfs:label", "skos:altLabel",
                 "dcterms:identifier", "skos:broader"):
        ttl.append("# %s : 표준 어휘 사용 (%s)" % (pname, meta["ko"]))
        continue
    kind = "owl:ObjectProperty" if meta["kind"] == "object" else "owl:DatatypeProperty"
    ttl.append("fax:%s a %s ;" % (pname, kind))
    ttl.append('    rdfs:label "%s"@ko ;' % meta["ko"])
    if meta["domain"] != "owl:Thing":
        ttl.append("    rdfs:domain fax:%s ;" % meta["domain"])
    if meta["kind"] == "object":
        ttl.append("    rdfs:range fax:%s ;" % meta["range"])
    else:
        ttl.append("    rdfs:range %s ;" % meta["range"])
    ttl.append('    rdfs:comment "%s"@ko .' % meta["desc"].replace('"', "'"))
    ttl.append("")

with open(OUT_TTL, "w", encoding="utf-8") as f:
    f.write("\n".join(ttl))

inst_counter = Counter(r["sc"] for r in all_rows if r["ok"] == "class")
prop_counter = Counter(r["p"] for r in all_rows)
dic_rows = []
for cname, meta in CLASSES.items():
    dic_rows.append(["class", cname, meta["ko"], meta["parent"] or "",
                     "owl:Class", inst_counter.get(cname, 0), meta["desc"]])
for pname, meta in PROPS.items():
    dic_rows.append(["property", pname, meta["ko"], meta["domain"] if meta["domain"] != "owl:Thing" else "",
                     meta["kind"] + ":" + meta["range"], prop_counter.get(pname, 0), meta["desc"]])

with open(OUT_DIC, "w", newline="", encoding="utf-8-sig") as f:
    w = csv.writer(f)
    w.writerow(["record_type", "name", "korean_label", "domain_or_parent",
                "range_or_datatype", "usage_count", "description_ko"])
    w.writerows(dic_rows)

print("[stats] rows=%d classes=%d properties=%d" % (len(all_rows), len(CLASSES), len(PROPS)))
print("[stats] split:", Counter(split_of(r["s"]) for r in all_rows))
print("[stats] object_kind:", Counter(r["ok"] for r in all_rows))
print("[stats] graphs:", Counter(r["graph"] for r in all_rows))
print("[stats] top predicates:", prop_counter.most_common(12))
print("[stats] distinct subjects:", len({r["s"] for r in all_rows}))
print("[stats] distinct objects:", len({r["oid"] for r in all_rows if r["oid"]}))
