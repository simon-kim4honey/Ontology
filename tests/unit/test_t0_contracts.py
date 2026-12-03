"""T0: 스키마·어휘·입력 계약이 명세(docs/IMPLEMENTATION.md §2)와 일치하는지 검사."""
import pytest
from jsonschema import Draft202012Validator

from tests.conftest import CORE, SCHEMAS, load_json

SCHEMA_FILES = [
    "input-contract.schema.json",
    "vocabulary.schema.json",
    "question-contract.schema.json",
    "expected-result.schema.json",
]


@pytest.mark.parametrize("name", SCHEMA_FILES)
def test_schemas_are_valid_json_schema(name):
    Draft202012Validator.check_schema(load_json(SCHEMAS / name))


def validate(instance, schema_name):
    validator = Draft202012Validator(load_json(SCHEMAS / schema_name))
    errors = sorted(validator.iter_errors(instance), key=lambda e: list(e.path))
    assert not errors, [f"{list(e.path)}: {e.message}" for e in errors]


def test_constraints_match_schema(constraints):
    validate(constraints, "input-contract.schema.json")


def test_terms_match_schema(terms):
    validate(terms, "vocabulary.schema.json")


def test_schema_rejects_unknown_fields(constraints):
    validator = Draft202012Validator(load_json(SCHEMAS / "input-contract.schema.json"))
    tampered = dict(constraints, unexpected=True)
    assert list(validator.iter_errors(tampered))


# 명세 §2 표를 그대로 옮긴 값. 구현 코드에서 생성하지 않는다.
SPEC_TABLES = {
    "products": (["product_id", "label"], ["product_id"]),
    "sites": (["site_id", "label"], ["site_id"]),
    "lots": (["site_id", "lot_id", "product_id", "produced_at", "inspection_required"], ["site_id", "lot_id"]),
    "steps": (["site_id", "lot_id", "step_id", "step_code", "started_at"], ["site_id", "lot_id", "step_id"]),
    "inspections": (["site_id", "lot_id", "inspection_id", "kind", "inspected_at"], ["site_id", "lot_id", "inspection_id"]),
    "defects": (["site_id", "lot_id", "inspection_id", "observation_id", "defect_code"],
                ["site_id", "lot_id", "inspection_id", "observation_id"]),
}


def test_tables_fields_and_composite_keys_match_spec(constraints):
    tables = {t["name"]: t for t in constraints["tables"]}
    # v0.1 표는 정확히 필수 표 집합이다. v0.2 선택 표는 tests/unit/test_c1_core_v02.py가 전체 일치를 검사한다.
    assert {n for n, t in tables.items() if not t.get("optional")} == set(SPEC_TABLES)
    for name, (fields, pk) in SPEC_TABLES.items():
        assert [f["name"] for f in tables[name]["fields"]] == fields, name
        assert tables[name]["primary_key"] == pk, name


def test_keys_and_codes_are_strings_and_timestamps_require_offset(constraints):
    for table in constraints["tables"]:
        types = {f["name"]: f["type"] for f in table["fields"]}
        for key in table["primary_key"]:
            assert types[key] == "code", (table["name"], key)
        for fname, ftype in types.items():
            if fname.endswith("_at"):
                assert ftype == "datetime_offset", (table["name"], fname)
    lots = next(t for t in constraints["tables"] if t["name"] == "lots")
    policy = next(f for f in lots["fields"] if f["name"] == "inspection_required")
    assert policy["enum_values"] == ["true", "false", "unknown"]


def test_foreign_keys_reference_declared_primary_keys(constraints):
    tables = {t["name"]: t for t in constraints["tables"]}
    for table in constraints["tables"]:
        field_names = {f["name"] for f in table["fields"]}
        for fk in table["foreign_keys"]:
            assert set(fk["fields"]) <= field_names
            assert fk["ref_fields"] == tables[fk["ref_table"]]["primary_key"]


def test_limits_match_initial_values(constraints):
    assert constraints["limits"] == {"max_file_bytes": 10 * 1024 * 1024, "max_rows_per_run": 50000}


SPEC_CLASSES = {"Product", "Site", "ProductionLot", "ProcessRun", "Inspection", "DefectObservation"}
SPEC_RELATIONS = {
    "producesProduct": ({"ProductionLot"}, "Product"),
    "atSite": ({"ProductionLot"}, "Site"),
    "forLot": ({"ProcessRun", "Inspection"}, "ProductionLot"),
    "observedIn": ({"DefectObservation"}, "Inspection"),
}
SPEC_TYPED = {"label", "stepCode", "startedAt", "kind", "inspectedAt", "defectCode", "inspectionRequired", "producedAt"}


def test_vocabulary_declares_spec_classes_and_relations(terms):
    # v0.1 정의가 그대로 보존되는지 검사한다. v0.2 추가분을 포함한 전체 일치는 test_c1_core_v02.py가 검사한다.
    assert SPEC_CLASSES <= {c["name"] for c in terms["classes"]}
    rels = {p["name"]: (set(p["domain"]), p["range"]) for p in terms["object_properties"]}
    for name, (domain, rng) in SPEC_RELATIONS.items():
        assert rels[name][1] == rng and domain <= rels[name][0], name
    declared = {p["name"] for p in terms["datatype_properties"] if p.get("review_status") == "spec_declared"}
    assert declared == SPEC_TYPED


def test_vocabulary_iris_carry_no_release_number(terms):
    import re
    assert not re.search(r"/v?\d+(\.\d+)+[/#]", terms["namespace"])


def test_property_domains_reference_declared_classes(terms):
    classes = {c["name"] for c in terms["classes"]}
    for p in terms["object_properties"] + terms["datatype_properties"]:
        assert set(p["domain"]) <= classes, p["name"]
    for p in terms["object_properties"]:
        assert p["range"] in classes


def test_core_manifest_lists_existing_files():
    manifest = load_json(CORE / "manifest.json")
    files = manifest["files"]
    for rel in [files["terms"], files["constraints"], *files["questions"]]:
        assert (CORE / rel).is_file(), rel
