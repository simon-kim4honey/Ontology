"""T0: Q1~Q4 질의 계약·고정 .rq·독립 기대값 파일의 존재와 형식 검사.

질의를 실행하지 않는다(T1 범위). 기대값은 사람이 명세에서 옮긴 고정 파일이며 코드로 만들지 않는다.
"""
import re

import pytest
from jsonschema import Draft202012Validator

from tests.conftest import CORE, EXPECTED, ROOT, SCHEMAS, load_json

QUESTIONS = ["Q1", "Q2", "Q3", "Q4"]
EXPECTED_CASES = {
    "Q1": {"Q1_A_001", "Q1_B_001"},
    "Q2": {"Q2_A_001"},
    "Q3": {"Q3_A_001", "Q3_B_001"},
    "Q4": {"Q4_as_of_upper_bound", "Q4_as_of_beyond_coverage"},
}


@pytest.fixture(scope="module")
def question_validator():
    return Draft202012Validator(load_json(SCHEMAS / "question-contract.schema.json"))


@pytest.fixture(scope="module")
def expected_validator():
    return Draft202012Validator(load_json(SCHEMAS / "expected-result.schema.json"))


@pytest.mark.parametrize("qid", QUESTIONS)
def test_question_contract_valid(qid, question_validator):
    contract = load_json(CORE / "questions" / f"{qid}.json")
    assert not list(question_validator.iter_errors(contract))
    assert contract["id"] == qid


@pytest.mark.parametrize("qid", QUESTIONS)
def test_query_file_is_fixed_select_template(qid, terms):
    contract = load_json(CORE / "questions" / f"{qid}.json")
    text = (CORE / "questions" / contract["query_file"]).read_text(encoding="utf-8")
    body = "\n".join(l for l in text.splitlines() if not l.lstrip().startswith("#"))
    assert re.search(r"\bSELECT\b", body)
    for forbidden in ("SERVICE", "INSERT", "DELETE", "LOAD", "CLEAR", "DROP", "CREATE", "FROM NAMED", "FROM <"):
        assert forbidden not in body.upper(), (qid, forbidden)
    assert f"PREFIX {terms['prefix']}: <{terms['namespace']}>" in body
    for var in [i["sparql_var"] for i in contract["inputs"]]:
        assert f"?{var}" in body, (qid, var)
    for col in contract["returns"]["columns"]:
        assert f"?{col['name']}" in body, (qid, col["name"])


@pytest.mark.parametrize("qid", QUESTIONS)
def test_query_uses_only_declared_vocabulary(qid, terms):
    declared = {c["name"] for c in terms["classes"]}
    declared |= {p["name"] for p in terms["object_properties"] + terms["datatype_properties"]}
    text = (CORE / "questions" / f"{qid}.rq").read_text(encoding="utf-8")
    used = set(re.findall(rf"\b{terms['prefix']}:([A-Za-z0-9_]+)", text))
    assert used <= declared, used - declared


@pytest.mark.parametrize("qid", QUESTIONS)
def test_expected_files_exist_and_valid(qid, expected_validator):
    contract = load_json(CORE / "questions" / f"{qid}.json")
    cases = set()
    for rel in contract["expected_results"]:
        path = ROOT / rel
        assert path.is_file(), rel
        exp = load_json(path)
        assert not list(expected_validator.iter_errors(exp)), rel
        assert exp["question_id"] == qid
        input_names = {i["name"] for i in contract["inputs"]}
        assert set(exp["inputs"]) == input_names, rel
        columns = {c["name"] for c in contract["returns"]["columns"]}
        for row in exp["expected"]["rows"]:
            assert set(row) == columns, (rel, row)
        cases.add(exp["case_id"])
    assert cases == EXPECTED_CASES[qid]


def test_every_expected_file_is_referenced_by_a_contract():
    referenced = set()
    for qid in QUESTIONS:
        referenced |= {(ROOT / r).resolve() for r in load_json(CORE / "questions" / f"{qid}.json")["expected_results"]}
    on_disk = {p.resolve() for p in EXPECTED.glob("*.json")}
    assert on_disk == referenced
