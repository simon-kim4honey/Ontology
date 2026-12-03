"""C1: 공통 코어 v0.2(설비·자재) 계약·샘플·독립 정답 검사.

기준은 '공통 코어 확장안 v0.2' 문서(사용자 승인 2026-12-02)이며 아래 표는 그 문서에서 옮긴 값이다.
구현 코드에서 생성하지 않는다. Q5~Q7 실행은 C2 범위라 여기서는 질의를 실행하지 않는다.
"""
import copy
import csv
import json
import re
import shutil

import pytest
from jsonschema import Draft202012Validator
from rdflib.plugins.sparql import prepareQuery

from foundry.domain.model import Project, SourceInput
from foundry.domain.packages import PackageError, load_core, load_industry
from foundry.pipeline import run_pipeline
from tests.conftest import APPAREL, CORE, ROOT, SCHEMAS, load_json
from tests.unit.test_t0_contracts import SPEC_CLASSES, SPEC_RELATIONS, SPEC_TABLES
from tests.unit.test_d2_core_v03 import V03_CLASSES, V03_RELATIONS, V03_TABLES

V02_TABLES = {
    "equipment": (["site_id", "equipment_id", "label"], ["site_id", "equipment_id"]),
    "step_equipment": (["site_id", "lot_id", "step_id", "equipment_id"],
                       ["site_id", "lot_id", "step_id", "equipment_id"]),
    "materials": (["material_id", "label"], ["material_id"]),
    "material_lots": (["material_id", "material_lot_id"], ["material_id", "material_lot_id"]),
    "consumptions": (["site_id", "lot_id", "consumption_id", "material_id", "material_lot_id"],
                     ["site_id", "lot_id", "consumption_id"]),
}
V02_FKS = {
    "equipment": [("sites", ["site_id"])],
    "step_equipment": [("steps", ["site_id", "lot_id", "step_id"]), ("equipment", ["site_id", "equipment_id"])],
    "materials": [],
    "material_lots": [("materials", ["material_id"])],
    "consumptions": [("lots", ["site_id", "lot_id"]), ("material_lots", ["material_id", "material_lot_id"])],
}
V02_CLASSES = {"Equipment", "Material", "MaterialLot", "MaterialConsumption"}
V02_RELATIONS = {
    "installedAt": ({"Equipment"}, "Site"),
    "usesEquipment": ({"ProcessRun"}, "Equipment"),
    "ofMaterial": ({"MaterialLot"}, "Material"),
    "consumesMaterialLot": ({"MaterialConsumption"}, "MaterialLot"),
}
V02_IDENTIFIERS = {"equipmentId": "Equipment", "materialId": "Material", "materialLotId": "MaterialLot",
                   "consumptionId": "MaterialConsumption"}
V02_QUESTIONS = ["Q5", "Q6", "Q7"]
V02_CASES = {"Q5": {"Q5_A_001", "Q5_A_002"}, "Q6": {"Q6_A_001", "Q6_B_001"}, "Q7": {"Q7_R1001", "Q7_unknown"}}
EXPECTED_V02 = ROOT / "tests" / "fixtures" / "apparel_v02" / "expected"


# --- 입력 계약 -----------------------------------------------------------------

def test_tables_are_v01_required_plus_v02_optional(constraints):
    tables = {t["name"]: t for t in constraints["tables"]}
    assert set(tables) == set(SPEC_TABLES) | set(V02_TABLES) | set(V03_TABLES)  # v0.3 추가분은 test_d2_core_v03
    for name, (fields, pk) in V02_TABLES.items():
        t = tables[name]
        assert t.get("optional") is True, name
        assert [f["name"] for f in t["fields"]] == fields, name
        assert t["primary_key"] == pk, name
        assert all(f["required"] for f in t["fields"]), name
        assert [(fk["ref_table"], fk["fields"]) for fk in t["foreign_keys"]] == V02_FKS[name], name
    assert not any(tables[n].get("optional") for n in SPEC_TABLES)


def test_quantity_and_unit_are_out_of_v02_scope(constraints):
    fields = {f["name"] for t in constraints["tables"] for f in t["fields"]}
    assert not any(re.search(r"qty|quantity|unit", f) for f in fields)


# --- 어휘 ----------------------------------------------------------------------

def test_vocabulary_equals_v01_plus_v02(terms):
    assert {c["name"] for c in terms["classes"]} == SPEC_CLASSES | V02_CLASSES | V03_CLASSES
    rels = {p["name"]: (set(p["domain"]), p["range"]) for p in terms["object_properties"] if p["name"] not in V03_RELATIONS}
    want = dict(SPEC_RELATIONS, **V02_RELATIONS)
    want["forLot"] = (SPEC_RELATIONS["forLot"][0] | {"MaterialConsumption"}, "ProductionLot")
    assert rels == want


def test_v02_identifiers_pending_review_and_cardinalities(terms):
    dps = {p["name"]: p for p in terms["datatype_properties"]}
    for name, cls in V02_IDENTIFIERS.items():
        assert dps[name]["domain"] == [cls] and dps[name]["review_status"] == "pending_review", name
    assert {"Equipment", "Material"} <= set(dps["label"]["domain"])
    ops = {p["name"]: p for p in terms["object_properties"]}
    assert ops["usesEquipment"]["cardinality"] == {"min": 0, "max": None}  # 설비 기록이 없어도 구조 위반 아님
    for name in ("installedAt", "ofMaterial", "consumesMaterialLot"):
        assert ops[name]["cardinality"] == {"min": 1, "max": 1}, name


def test_existing_iris_unchanged(terms):
    assert terms["namespace"] == "https://example.org/ontology-foundry/mfg#"
    assert "atSite" in {p["name"] for p in terms["object_properties"]}
    at_site = next(p for p in terms["object_properties"] if p["name"] == "atSite")
    assert at_site["domain"] == ["ProductionLot"]  # 설비→공장은 별도 속성 installedAt


# --- 결합 규칙 -------------------------------------------------------------------

def test_bindings_cover_v02_tables_and_link():
    core = load_core()
    for table, cls in (("equipment", "Equipment"), ("materials", "Material"), ("material_lots", "MaterialLot"),
                       ("consumptions", "MaterialConsumption")):
        assert core.binding(table)["class"] == cls
    assert core.binding("step_equipment") is None
    [link] = [lk for lk in core.bindings["links"] if lk["table"] != "assemblies"]  # v0.3 장착 연결은 test_d2_core_v03
    assert (link["table"], link["property"], link["subject_table"], link["object_table"]) == \
           ("step_equipment", "usesEquipment", "steps", "equipment")


@pytest.mark.parametrize("mutate", [
    lambda b: b["links"][0].update(property="atSite"),            # 도메인 불일치
    lambda b: b["links"][0].update(object_fields=["site_id"]),     # 키 길이 불일치
    lambda b: b["links"][0].update(subject_fields=["site_id", "lot_id", "nope"]),
    lambda b: b["links"][0].update(table="equipment"),             # 클래스 결합 표를 연결 표로 겸용 금지
])
def test_invalid_link_binding_rejected_by_loader(tmp_path, mutate):
    root = tmp_path / "manufacturing-core"
    shutil.copytree(CORE, root)
    b = load_json(root / "bindings.json")
    mutate(b)
    (root / "bindings.json").write_text(json.dumps(b, ensure_ascii=False), encoding="utf-8")
    with pytest.raises(PackageError):
        load_core(root)


# --- 봉제 v0.2 샘플 ---------------------------------------------------------------

def _read(rel):
    rows = list(csv.reader((APPAREL / rel).read_text(encoding="utf-8-sig").splitlines()))
    return rows[0], [dict(zip(rows[0], r)) for r in rows[1:]]


@pytest.fixture(scope="module")
def v02_tables(apparel_manifest):
    return {n: _read(rel) for n, rel in apparel_manifest["samples"]["v02"]["tables"].items()}


def test_v02_sample_keeps_t0_tables_and_adds_new(apparel_manifest, v02_tables):
    t0 = apparel_manifest["samples"]["t0"]["tables"]
    v02 = apparel_manifest["samples"]["v02"]["tables"]
    assert {n: v02[n] for n in t0} == t0  # 기존 6개 표 파일은 그대로 재사용
    assert set(v02) - set(t0) == set(V02_TABLES)
    assert apparel_manifest["samples"]["v02"]["key_namespace"] == apparel_manifest["samples"]["t0"]["key_namespace"]


def test_v02_sample_headers_keys_and_references(constraints, v02_tables):
    contract = {t["name"]: t for t in constraints["tables"]}
    for name, (header, recs) in v02_tables.items():
        t = contract[name]
        assert header == [f["name"] for f in t["fields"]], name
        keys = [tuple(r[k] for k in t["primary_key"]) for r in recs]
        assert len(keys) == len(set(keys)), name
        for r in recs:
            for f in t["fields"]:
                if f["type"] == "code":
                    assert r[f["name"]] and r[f["name"]] == r[f["name"]].strip(), (name, r)
        for fk in t["foreign_keys"]:
            targets = {tuple(x[k] for k in fk["ref_fields"]) for x in v02_tables[fk["ref_table"]][1]}
            for r in recs:
                assert tuple(r[k] for k in fk["fields"]) in targets, (name, r)


def test_v02_sample_rows_match_approved_proposal(v02_tables):
    rows = {n: [tuple(r.values()) for r in recs] for n, (_, recs) in v02_tables.items() if n in V02_TABLES}
    assert rows == {
        "equipment": [("A", "A-CUT-01", "재단기 1호"), ("A", "A-SEW-01", "미싱 1호")],
        "step_equipment": [("A", "001", "S1", "A-CUT-01"), ("A", "001", "S2", "A-SEW-01")],
        "materials": [("M-FAB", "겉원단"), ("M-THR", "봉제사")],
        "material_lots": [("M-FAB", "R-1001"), ("M-THR", "T-55")],
        "consumptions": [("A", "001", "C1", "M-FAB", "R-1001"), ("A", "001", "C2", "M-THR", "T-55"),
                         ("A", "002", "C1", "M-FAB", "R-1001")],
    }


# --- 질의 계약 ------------------------------------------------------------------

@pytest.fixture(scope="module")
def question_validator():
    return Draft202012Validator(load_json(SCHEMAS / "question-contract.schema.json"))


@pytest.mark.parametrize("qid", V02_QUESTIONS)
def test_v02_question_contract_and_fixed_template(qid, question_validator, terms):
    contract = load_json(CORE / "questions" / f"{qid}.json")
    assert not list(question_validator.iter_errors(contract)), qid
    assert contract["id"] == qid
    text = (CORE / "questions" / contract["query_file"]).read_text(encoding="utf-8")
    body = "\n".join(ln for ln in text.splitlines() if not ln.lstrip().startswith("#"))
    assert re.search(r"\bSELECT\b", body)
    for forbidden in ("SERVICE", "INSERT", "DELETE", "LOAD", "CLEAR", "DROP", "CREATE", "FROM NAMED", "FROM <"):
        assert forbidden not in body.upper(), (qid, forbidden)
    assert f"PREFIX {terms['prefix']}: <{terms['namespace']}>" in body
    for var in [i["sparql_var"] for i in contract["inputs"]] + [c["name"] for c in contract["returns"]["columns"]]:
        assert f"?{var}" in body, (qid, var)
    for var in contract["evidence_vars"]:
        assert re.search(rf"SELECT[^\n]*\?{var}\b", body), (qid, var)
    declared = {c["name"] for c in terms["classes"]} | \
               {p["name"] for p in terms["object_properties"] + terms["datatype_properties"]}
    assert set(re.findall(rf"\b{terms['prefix']}:([A-Za-z0-9_]+)", body)) <= declared
    prepareQuery(text)  # 문법 오류가 없어야 한다


def test_q5_equipment_columns_are_optional_and_q7_requires_material_lot():
    q5 = load_json(CORE / "questions" / "Q5.json")
    nullable = {c["name"] for c in q5["returns"]["columns"] if c.get("nullable")}
    assert nullable == {"equipment_id", "equipment_label"}
    assert "OPTIONAL" in (CORE / "questions" / "Q5.rq").read_text(encoding="utf-8")
    assert load_json(CORE / "questions" / "Q7.json")["preconditions"] == ["material_lot_exists"]
    ask = (CORE / "questions" / "_material_lot_exists.rq").read_text(encoding="utf-8")
    assert re.search(r"^ASK\b", ask, re.M) and "?in_material_id" in ask and "?in_material_lot_id" in ask
    prepareQuery(ask)


def test_q1_to_q4_contracts_reference_only_t0_expectations():
    for qid in ("Q1", "Q2", "Q3", "Q4"):
        for rel in load_json(CORE / "questions" / f"{qid}.json")["expected_results"]:
            assert rel.startswith("tests/fixtures/apparel_t0/expected/")


# --- 독립 정답 ------------------------------------------------------------------

@pytest.mark.parametrize("qid", V02_QUESTIONS)
def test_v02_expected_files_valid(qid):
    validator = Draft202012Validator(load_json(SCHEMAS / "expected-result.schema.json"))
    contract = load_json(CORE / "questions" / f"{qid}.json")
    cases = set()
    for rel in contract["expected_results"]:
        exp = load_json(ROOT / rel)
        assert not list(validator.iter_errors(exp)), rel
        assert exp["question_id"] == qid and exp["dataset"] == "apparel-demo/v02"
        assert exp["author"].startswith("human:")
        assert set(exp["inputs"]) == {i["name"] for i in contract["inputs"]}
        cols = {c["name"] for c in contract["returns"]["columns"]}
        for row in exp["expected"]["rows"]:
            assert set(row) == cols, (rel, row)
        cases.add(exp["case_id"])
    assert cases == V02_CASES[qid]


def test_every_v02_expected_file_is_referenced():
    referenced = {(ROOT / r).resolve() for q in V02_QUESTIONS
                  for r in load_json(CORE / "questions" / f"{q}.json")["expected_results"]}
    assert {p.resolve() for p in EXPECTED_V02.glob("*.json")} == referenced


# --- 기존 동작 보존 -----------------------------------------------------------------

@pytest.fixture(scope="module")
def core():
    return load_core()


def _sources(pkg, sample, drop=()):
    ns = pkg.sample_key_namespace(sample)
    return [SourceInput(t, p.read_bytes(), "synthetic", ns)
            for t, p in sorted(pkg.sample_paths(sample).items()) if t not in drop]


def test_v01_input_still_compiles_without_optional_tables(core):
    pkg = load_industry("apparel-demo")
    r = run_pipeline(Project("p", "demo"), _sources(pkg, "t0"), pkg.mapping, core,
                     coverage=pkg.coverage("t0"), regression_dataset="apparel-demo/t0")
    assert r.status == "validated", [i.to_dict() for i in r.issues]
    missing_required = run_pipeline(Project("p", "demo"), _sources(pkg, "t0", drop=("steps",)), pkg.mapping, core)
    assert {i.code for i in missing_required.issues} >= {"MISSING_TABLE"}


def test_new_tables_without_approved_mapping_are_blocked_not_crashed(core):
    pkg = load_industry("apparel-demo")
    m = copy.deepcopy(pkg.mapping)  # 새 표 열이 없는 매핑(v0.1 범위)으로 v0.2 입력을 넣는 경우
    m["columns"] = [c for c in m["columns"] if c["target"]["table"] not in V02_TABLES]
    r = run_pipeline(Project("p", "demo"), _sources(pkg, "v02"), m, core)
    assert r.status == "blocked" and r.compiled.facts is None
    unmapped = {i.table for i in r.issues if i.code == "UNMAPPED_TABLE"}
    assert unmapped == set(V02_TABLES) and all(i.layer == "approval" for i in r.issues)
