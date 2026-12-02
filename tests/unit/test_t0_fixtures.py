"""T0: 봉제 가상 CSV가 입력 계약(헤더·복합키·열 타입·참조)을 만족하는지 검사."""
import csv
from datetime import datetime

import pytest

from tests.conftest import APPAREL


def read_csv(path):
    raw = path.read_bytes()
    text = raw.decode("utf-8-sig")  # UTF-8 또는 UTF-8 BOM
    rows = list(csv.reader(text.splitlines()))
    return rows[0], rows[1:]


@pytest.fixture(scope="module")
def tables(apparel_manifest, constraints):
    paths = apparel_manifest["samples"]["t0"]["tables"]
    assert set(paths) == {t["name"] for t in constraints["tables"] if not t.get("optional")}
    return {name: read_csv(APPAREL / rel) for name, rel in paths.items()}


def contract(constraints, name):
    return next(t for t in constraints["tables"] if t["name"] == name)


def records(tables, name):
    header, rows = tables[name]
    return [dict(zip(header, r)) for r in rows]


def test_demo_package_is_synthetic(apparel_manifest):
    assert apparel_manifest["project_mode"] == "demo"
    assert apparel_manifest["origin"] == "synthetic"


def test_headers_match_contract_without_duplicates(tables, constraints):
    for name, (header, rows) in tables.items():
        assert len(header) == len(set(header)), name
        assert header == [f["name"] for f in contract(constraints, name)["fields"]], name
        assert rows, name
        for r in rows:
            assert len(r) == len(header), (name, r)


def test_required_fields_non_empty(tables, constraints):
    for name in tables:
        required = [f["name"] for f in contract(constraints, name)["fields"] if f["required"]]
        for i, rec in enumerate(records(tables, name), start=1):
            for f in required:
                assert rec[f] != "", (name, i, f)


def test_composite_primary_keys_unique(tables, constraints):
    for name in tables:
        pk = contract(constraints, name)["primary_key"]
        keys = [tuple(rec[k] for k in pk) for rec in records(tables, name)]
        assert len(keys) == len(set(keys)), name


def test_foreign_keys_resolve(tables, constraints):
    for name in tables:
        for fk in contract(constraints, name)["foreign_keys"]:
            targets = {tuple(r[k] for k in fk["ref_fields"]) for r in records(tables, fk["ref_table"])}
            for rec in records(tables, name):
                assert tuple(rec[k] for k in fk["fields"]) in targets, (name, rec)


def test_column_types(tables, constraints):
    for name in tables:
        fields = contract(constraints, name)["fields"]
        for rec in records(tables, name):
            for f in fields:
                value = rec[f["name"]]
                if f["type"] == "datetime_offset":
                    parsed = datetime.fromisoformat(value)
                    assert parsed.tzinfo is not None, (name, f["name"], value)
                elif f["type"] == "enum":
                    assert value in f["enum_values"], (name, f["name"], value)
                elif f["type"] == "code":
                    assert value == value.strip() and value, (name, f["name"], value)


def test_leading_zeros_preserved_and_lot_numbers_overlap_across_sites(tables):
    lots = records(tables, "lots")
    assert {(r["site_id"], r["lot_id"]) for r in lots} >= {("A", "001"), ("B", "001")}
    assert all(r["lot_id"].startswith("0") for r in lots)


def test_coverage_file_matches_spec(apparel_manifest):
    import json
    cov = json.loads((APPAREL / apparel_manifest["samples"]["t0"]["coverage"]).read_text(encoding="utf-8"))
    assert cov["origin"] == "synthetic"
    assert cov["coverage_confirmed_from"] == "2026-01-01T00:00:00Z"
    assert cov["coverage_confirmed_until"] == "2026-01-02T00:00:00Z"
    assert cov["sites"] == ["A", "B"]
    assert cov["inspection_kinds"] == ["FINAL"]
