"""T1 단위 검사: IRI, 시각 정규화, CSV 읽기, 매핑, 질의 입력, 생성기 재현성."""
import json

import pytest
from rdflib import BNode

from foundry.compiler.emit import build_ontology, build_shapes
from foundry.compiler.iri import entity_iri
from foundry.domain.model import Project, SourceInput
from foundry.domain.packages import load_core, load_industry
from foundry.ingest.csv_input import parse_csv, read_record
from foundry.mapping.apply import check_mapping, normalize_datetime
from foundry.pipeline import run_pipeline
from foundry.questions.runner import QuestionInputError, QuestionRunner
from foundry.synth.generator import generate

BASE = "https://example.org/ontology-foundry/data/"


@pytest.fixture(scope="module")
def core():
    return load_core()


@pytest.fixture(scope="module")
def pkg():
    return load_industry("apparel-demo")


def test_iri_components_are_encoded_and_separated():
    a = entity_iri(BASE, "demo", "p", "ns", "lots", ["A", "001"])
    b = entity_iri(BASE, "demo", "p", "ns", "lots", ["B", "001"])
    assert a != b and str(a).endswith("/lots/A/001")
    assert entity_iri(BASE, "demo", "p", "ns", "lots", ["A", "001"]) == a
    tricky = str(entity_iri(BASE, "demo", "p", "ns", "lots", ["A/B", ".."]))
    assert tricky.endswith("/lots/A%2FB/%2E%2E")
    assert entity_iri(BASE, "customer", "p", "ns", "lots", ["A", "001"]) != a
    assert entity_iri(BASE, "demo", "p", "other-ns", "lots", ["A", "001"]) != a
    assert "%ED%95%9C" in str(entity_iri(BASE, "demo", "p", "ns", "sites", ["한"]))
    with pytest.raises(ValueError):
        entity_iri(BASE, "demo", "p", "ns", "lots", ["A", ""])


@pytest.mark.parametrize("raw,want", [
    ("2026-01-01T09:30:00Z", "2026-01-01T09:30:00Z"),
    ("2026-01-01T18:30:00+09:00", "2026-01-01T09:30:00Z"),
    ("2026-01-01T09:30:00.250+00:00", "2026-01-01T09:30:00.250000Z"),
    ("2026-01-01T09:30:00", None),
    ("2026-01-01", None),
    ("2026-01-01 09:30:00Z", None),
    ("not a time", None),
])
def test_datetime_requires_offset_and_normalizes_to_utc(raw, want):
    assert normalize_datetime(raw) == want


def test_csv_bom_quoted_newline_and_leading_zeros():
    data = '﻿site_id,label\n"007","Factory\nSeven"\nB,Factory B\n'.encode("utf-8")
    t, issues = parse_csv(SourceInput("sites", data, "synthetic", "ns"), 10_000)
    assert not issues
    assert t.headers == ["site_id", "label"]
    assert t.records[0] == {"site_id": "007", "label": "Factory\nSeven"}
    assert read_record(data, 2) == {"site_id": "B", "label": "Factory B"}


def test_csv_duplicate_header_and_size_limit():
    _, issues = parse_csv(SourceInput("sites", b"site_id,site_id\nA,B\n", "synthetic", "ns"), 10_000)
    assert [i.code for i in issues] == ["DUPLICATE_HEADER"]
    _, issues = parse_csv(SourceInput("sites", b"x" * 11, "synthetic", "ns"), 10)
    assert [i.code for i in issues] == ["FILE_TOO_LARGE"]


def test_unapproved_or_mismatched_mapping_is_rejected(core, pkg):
    m = json.loads(json.dumps(pkg.mapping))
    m["approval"]["state"] = "proposed"
    assert [i.code for i in check_mapping(m, core)] == ["MAPPING_NOT_APPROVED"]
    m = json.loads(json.dumps(pkg.mapping))
    # C3 이후 produced_at은 선택이라 필수 열 예시로 product_id를 쓴다
    m["columns"] = [c for c in m["columns"] if c["target"] != {"table": "lots", "field": "product_id"}]
    assert "MISSING_REQUIRED_MAPPING" in [i.code for i in check_mapping(m, core)]
    m = json.loads(json.dumps(pkg.mapping))
    m["columns"][0]["extra"] = 1
    assert [i.code for i in check_mapping(m, core)] == ["MAPPING_SCHEMA"]


def test_trim_is_explicit_and_enum_lookup_uses_approved_table(core, pkg):
    sc = generate(pkg, core, "normal")
    sc.tables["lots"][0]["inspection_required"] = "Y"
    sc.tables["sites"][0]["site_id"] = " A"
    r = run_pipeline(sc.project, sc.sources(), sc.mapping, core)
    assert {"INVALID_ENUM", "ORPHAN_FK"} <= {i.code for i in r.issues}  # 공백은 자동 제거하지 않는다

    m = sc.mapping
    m["enum_tables"]["yn"] = {"Y": "true", "N": "false", "?": "unknown"}
    for c in m["columns"]:
        if c["target"] == {"table": "lots", "field": "inspection_required"}:
            c["transform"], c["enum_table"] = "enum_lookup", "yn"
        if c["target"] == {"table": "sites", "field": "site_id"}:
            c["transform"] = "trim"
    for row in sc.tables["lots"]:
        row["inspection_required"] = {"true": "Y", "false": "N", "unknown": "?"}.get(row["inspection_required"], "Y")
    r = run_pipeline(sc.project, sc.sources(), m, core)
    assert r.status == "validated", [i.to_dict() for i in r.issues]


def test_customer_mode_accepts_only_observed_and_paths_are_separated(core, pkg):
    sc = generate(pkg, core, "normal")
    observed = [SourceInput(s.logical_table, s.data, "observed", s.key_namespace) for s in sc.sources()]
    cust = run_pipeline(Project("pilot", "customer"), observed, sc.mapping, core)
    assert cust.status == "validated"
    assert all("/customer/pilot/" in str(s) for s in cust.compiled.facts.subjects())
    demo = run_pipeline(Project("pilot", "demo"), observed, sc.mapping, core)
    assert "MODE_ORIGIN_MISMATCH" in {i.code for i in demo.issues}


def test_question_inputs_are_type_checked_and_unknown_lot_is_held(core, pkg):
    sc = generate(pkg, core, "normal")
    r = run_pipeline(sc.project, sc.sources(), sc.mapping, core)
    runner = QuestionRunner(core, r.compiled.facts, r.compiled.evidence, r.run_id, sc.coverage)
    held = runner.run("Q1", {"site_id": "C", "lot_id": "001"})
    assert held["status"] == "undetermined" and held["rows"] == []
    assert runner.run("Q1", {"site_id": "A", "lot_id": "1"})["status"] == "undetermined"  # 선행 0 보존
    for bad in ({"site_id": "A"}, {"site_id": "A", "lot_id": "001", "x": "1"}):
        with pytest.raises(QuestionInputError):
            runner.run("Q1", bad)
    with pytest.raises(QuestionInputError):
        runner.run("Q4", {"as_of": "2026-01-01T12:00:00"})
    no_cov = QuestionRunner(core, r.compiled.facts, r.compiled.evidence, r.run_id, None)
    assert no_cov.run("Q4", {"as_of": "2026-01-01T12:00:00Z"})["status"] == "undetermined"
    narrow = dict(sc.coverage, sites=["A"])
    only_a = QuestionRunner(core, r.compiled.facts, r.compiled.evidence, r.run_id, narrow)
    assert only_a.run("Q4", {"as_of": "2026-01-01T12:00:00Z"})["warnings"][0]["code"] == "site_not_covered"


def test_generator_is_seed_reproducible(core, pkg):
    a = generate(pkg, core, "scale", seed=3, size=50)
    b = generate(pkg, core, "scale", seed=3, size=50)
    c = generate(pkg, core, "scale", seed=4, size=50)
    assert [s.data for s in a.sources()] == [s.data for s in b.sources()]
    assert [s.data for s in a.sources()] != [s.data for s in c.sources()]
    r = run_pipeline(a.project, a.sources(), a.mapping, core)
    assert r.status == "validated", [i.to_dict() for i in r.issues][:5]


def test_declarations_have_no_blank_nodes_or_release_numbers(core):
    for g in (build_ontology(core), build_shapes(core)):
        assert not any(isinstance(x, BNode) for t in g for x in t)
    for c in core.terms["classes"]:
        assert core.namespace + c["name"] == core.namespace + c["name"].strip()
    assert core.version not in core.namespace
