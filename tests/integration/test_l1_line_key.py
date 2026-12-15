"""L1 인수: 라인 + 로트 번호 키(매핑 키 한정자). 공통 어휘·공통 IRI 규칙은 바꾸지 않는다.

- 같은 공장 1라인·3라인이 같은 로트 번호를 써도, 승인된 매핑이 로트 번호 앞에 라인 값을 붙이면 따로 연결된다
- 근거 위치에 라인 열과 로트 열이 함께 남는다(원천 값 확인 가능), 품질 점수의 열 반영률에도 라인 열이 반영된다
- 잘못된 설정은 섞이기 전에 막힌다: 가리키는 표와 한정자 불일치, 시각·열거 필드, 빈 라인 값, 구분자가 든 값, 라인 열 없음
- 패키지 매핑(한정자 없음)의 결과는 그대로다
"""
import json

import pytest
from rdflib import RDF, URIRef

from foundry.compiler.emit import vocab
from foundry.domain.model import Project, SourceInput
from foundry.domain.packages import load_core, load_industry
from foundry.pipeline import run_pipeline
from foundry.validation import counterexamples as cx

LOT_TABLES = ["lots", "steps", "step_equipment", "inspections", "defects", "consumptions", "units"]


@pytest.fixture(scope="module")
def core():
    return load_core()


@pytest.fixture(scope="module")
def pkg():
    return load_industry("defense-demo")


@pytest.fixture(scope="module")
def scenario(pkg):
    doc = cx.load_scenarios(pkg, "base")
    return next(s for s in doc["scenarios"] if s["id"] == "line_qualified_isolation")


def _run(core, pkg, mutations, qualify=None, mapping=None):
    base = {t: p.read_bytes() for t, p in sorted(pkg.sample_paths("base").items())}
    tables = cx._apply(base, mutations)
    m = mapping or cx._patched_mapping(pkg.mapping, {"qualify": qualify} if qualify else None)
    src = [SourceInput(t, d, "synthetic", pkg.sample_key_namespace("base")) for t, d in sorted(tables.items())]
    return run_pipeline(Project("l1", "demo"), src, m, core, coverage=pkg.coverage("base"))


def test_line_qualified_lots_are_separate_entities_with_evidence(core, pkg, scenario):
    r = _run(core, pkg, scenario["mutations"], scenario["mapping_patch"]["qualify"])
    assert r.status == "validated", [i.to_dict() for i in r.issues]
    ns = vocab(core)
    lots = {str(o) for s, o in r.compiled.facts.subject_objects(ns.lotId)}
    assert {"1/L0001", "3/L0001"} <= lots and "L0001" not in lots
    lot_iris = [str(s) for s in r.compiled.facts.subjects(RDF.type, ns.ProductionLot) if "L0001" in str(s)]
    assert len(set(lot_iris)) == 3  # K1 1라인, K1 3라인, K2(1라인)
    ev = [e for e in r.compiled.evidence if e["predicate"] == str(ns.lotId) and "3%2FL0001" in e["subject"]]
    assert ev and ev[0]["locator"]["columns"] == ["LINE_NO", "LOT_NO"]
    q = r.quality
    assert not [f for f in q["findings"] if f.get("column") == "LINE_NO"]  # 라인 열은 반영된 열


def test_package_mapping_has_no_qualifier_and_base_is_unchanged(core, pkg):
    assert not any("qualifier" in c for c in pkg.mapping["columns"])
    r = _run(core, pkg, [])
    ns = vocab(core)
    assert r.status == "validated" and "L0001" in {str(o) for o in r.compiled.facts.objects(None, ns.lotId)}


def _with(pkg, field_patch):
    m = json.loads(json.dumps(pkg.mapping))
    for c in m["columns"]:
        if (c["target"]["table"], c["target"].get("field")) in field_patch:
            c["qualifier"] = field_patch[(c["target"]["table"], c["target"]["field"])]
    return m


ALL_LOT = {(t, "lot_id"): {"header": "LINE_NO", "separator": "/"} for t in LOT_TABLES}


@pytest.mark.parametrize("patch,code", [
    ({**ALL_LOT, ("lots", "produced_at"): {"header": "LINE_NO", "separator": "/"}}, "QUALIFIER_NOT_ALLOWED"),
    ({**ALL_LOT, ("defects", "lot_id"): {"header": "LINE_NO", "separator": "-"}}, "QUALIFIER_FK_MISMATCH"),
    ({k: v for k, v in ALL_LOT.items() if k[0] != "units"}, "QUALIFIER_FK_MISMATCH"),
])
def test_bad_qualifier_settings_are_blocked(core, pkg, scenario, patch, code):
    r = _run(core, pkg, scenario["mutations"], mapping=_with(pkg, patch))
    assert r.status == "blocked" and code in {i.code for i in r.issues}


@pytest.mark.parametrize("edit,code", [
    ({"op": "set_value", "table": "lots", "where": {"LOT_NO": "L0002"}, "set": {"LINE_NO": ""}}, "PK_MISSING"),
    ({"op": "set_value", "table": "lots", "where": {"LOT_NO": "L0002"}, "set": {"LINE_NO": "1/2"}}, "QUALIFIER_AMBIGUOUS"),
])
def test_bad_line_values_are_blocked(core, pkg, scenario, edit, code):
    r = _run(core, pkg, scenario["mutations"] + [edit], scenario["mapping_patch"]["qualify"])
    assert r.status == "blocked" and code in {i.code for i in r.issues}


def test_missing_line_column_is_blocked(core, pkg):
    r = _run(core, pkg, [], [{"table": t, "field": "lot_id", "header": "LINE_NO", "separator": "/"} for t in LOT_TABLES])
    assert r.status == "blocked" and "MISSING_SOURCE_COLUMN" in {i.code for i in r.issues}


def test_scenarios_include_line_key_cases(pkg, core):
    rep = cx.run_counterexamples(core, pkg, "base")
    by = {x["id"]: x for x in rep["results"]}
    for sid in ("line_qualified_isolation", "line_qualified_other_line", "line_key_missing_in_child"):
        assert by[sid]["review"] == "approved" and by[sid]["outcome"] in ("held", "detected")
    assert rep["summary"]["missed"] == []
