"""D2 인수(계약): 공통 코어 v0.3 — 일련번호 단위·장착 선택 표, 관계 한글 이름, 일련번호 질문 DF1~DF4.

v0.3은 v0.2에 더하기만 한다. 기존 표·클래스·관계·IRI는 바꾸지 않는다(test_c1_core_v02.py가 v0.2 부분을 검사).
"""
import json

import jsonschema

from foundry.domain.packages import load_core
from tests.conftest import ROOT

CORE = ROOT / "packages" / "manufacturing-core"
V03_TABLES = {
    "units": (["product_id", "serial_no", "site_id", "lot_id"], ["product_id", "serial_no"]),
    "assemblies": (["parent_product_id", "parent_serial_no", "child_product_id", "child_serial_no"],
                   ["child_product_id", "child_serial_no"]),
}
V03_FKS = {
    "units": [("products", ["product_id"]), ("lots", ["site_id", "lot_id"])],
    "assemblies": [("units", ["child_product_id", "child_serial_no"]), ("units", ["parent_product_id", "parent_serial_no"])],
}
V03_CLASSES = {"SerializedUnit"}
V03_RELATIONS = {"unitOfProduct": ({"SerializedUnit"}, "Product"), "ofLot": ({"SerializedUnit"}, "ProductionLot"),
                 "installedIn": ({"SerializedUnit"}, "SerializedUnit")}
V03_DATATYPES = {"serialNo"}
V03_QUESTIONS = ["DF1", "DF2", "DF3", "DF4"]


def _json(name):
    return json.loads((CORE / name).read_text(encoding="utf-8"))


def test_core_is_v03_and_tables_are_optional_additions():
    core = load_core()
    assert core.version == "0.3.0-dev"
    tables = {t["name"]: t for t in _json("constraints.json")["tables"]}
    for name, (fields, pk) in V03_TABLES.items():
        t = tables[name]
        assert t["optional"] is True and [f["name"] for f in t["fields"]] == fields and t["primary_key"] == pk
        assert [(fk["ref_table"], fk["fields"]) for fk in t["foreign_keys"]] == V03_FKS[name]
    assert core.binding("units")["class"] == "SerializedUnit" and core.binding("assemblies") is None
    link = next(lk for lk in core.bindings["links"] if lk["table"] == "assemblies")
    assert (link["property"], link["subject_table"], link["object_table"]) == ("installedIn", "units", "units")


def test_vocabulary_adds_serial_unit_and_keeps_iris():
    terms = _json("terms.json")
    assert terms["namespace"] == "https://example.org/ontology-foundry/mfg#"
    assert V03_CLASSES <= {c["name"] for c in terms["classes"]}
    rels = {p["name"]: p for p in terms["object_properties"]}
    for name, (domain, rng) in V03_RELATIONS.items():
        assert set(rels[name]["domain"]) == domain and rels[name]["range"] == rng
    assert rels["installedIn"]["cardinality"] == {"min": 0, "max": 1}
    assert rels["ofLot"]["cardinality"] == rels["unitOfProduct"]["cardinality"] == {"min": 1, "max": 1}
    dps = {p["name"]: p for p in terms["datatype_properties"]}
    assert dps["serialNo"]["domain"] == ["SerializedUnit"] and dps["serialNo"]["review_status"] == "pending_review"


def test_every_core_relation_has_korean_label():
    terms = _json("terms.json")
    labels = {p["name"]: p.get("label_ko") for p in terms["object_properties"]}
    assert all(labels.values()), labels
    assert len(set(labels.values())) == len(labels)  # 이름이 겹치면 그림에서 구분이 안 된다
    schema = json.loads((ROOT / "schemas" / "vocabulary.schema.json").read_text(encoding="utf-8"))
    jsonschema.validate(terms, schema)


def test_serial_questions_are_registered_with_contracts():
    core = load_core()
    schema = json.loads((ROOT / "schemas" / "question-contract.schema.json").read_text(encoding="utf-8"))
    for qid in V03_QUESTIONS:
        q = core.questions[qid]
        jsonschema.validate(q, schema)
        assert "units" in q["requires_tables"], qid  # 일련번호 표가 없으면 '관측 없음'이 아니라 보류
        for path in q["expected_results"]:
            exp = json.loads((ROOT / path).read_text(encoding="utf-8"))
            assert exp["question_id"] == qid and exp["author"].startswith("approved:")  # 2026-12-03 사용자 승인
    assert core.questions["DF1"]["preconditions"] == ["unit_exists"] == core.questions["DF3"]["preconditions"]
    assert "unit_exists" in core.precondition_texts
