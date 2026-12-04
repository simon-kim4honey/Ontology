"""N1a 인수: 활성 릴리스 → Neo4j 적재 파일(CSV + Cypher).

- 노드 수 = 개체 수, 관계 수 = 개체 간 관계 사실 수, 값 = 값 사실(두 업종 이상)
- 모든 노드·관계에 실제 근거 번호와 릴리스 번호
- 같은 릴리스는 같은 zip
- 원천 값은 CSV에만, Cypher 스크립트에는 없다(값으로 스크립트를 바꿀 수 없음)
- 외부 호출 없음, 고객 프로젝트는 승인자만
"""
import csv
import io
import socket
import zipfile

import pytest
from rdflib import RDF, Graph, Literal, URIRef

from foundry.domain.packages import load_core, load_industry
from foundry.releases.service import Conflict, Forbidden, FoundryService
from foundry.visual.neo4j_export import build_export, rel_type
from foundry.web.server import App

ACTOR = "local-dev"


def _release(svc, industry, mode="demo"):
    pkg = load_industry(industry)
    sample = pkg.manifest["default_sample"]
    p = svc.create_project(industry, mode)["id"]
    origin = "synthetic" if mode == "demo" else "observed"
    ids = [svc.add_source(p, t, pkg.sample_key_namespace(sample), path.read_bytes(), origin)["id"]
           for t, path in sorted(pkg.sample_paths(sample).items())]
    rel = svc.compile(p, ids, pkg.mapping, [], coverage=pkg.coverage(sample))["release_id"]
    return p, rel


@pytest.fixture(scope="module")
def svc(tmp_path_factory):
    return FoundryService(tmp_path_factory.mktemp("n1a"), load_core(), approvers={ACTOR, "boss"})


def _rows(files, name):
    return list(csv.DictReader(io.StringIO(files[name].decode("utf-8"))))


@pytest.mark.parametrize("industry", ["defense-demo", "fashion-demo"])
def test_counts_and_evidence_match_fact_graph(svc, industry):
    p, rel = _release(svc, industry)
    svc.activate(p, rel, None, ACTOR, "N1a")
    view = svc._active_view(p)[2]
    facts, evidence = view["graphs"]["facts.ttl"], view["evidence"]
    files = build_export(svc.core, facts, evidence, rel, "demo")
    known = {e["id"] for e in evidence}
    nodes = [r for n in files if n.startswith("nodes_") for r in _rows(files, n)]
    rels = [r for n in files if n.startswith("rels_") for r in _rows(files, n)]
    subjects = set(map(str, facts.subjects(RDF.type)))
    assert {r["iri"] for r in nodes} == subjects and len(nodes) == len(subjects)
    obj_facts = {(str(s), rel_type(str(p)), str(o)) for s, p, o in facts
                 if p != RDF.type and isinstance(o, URIRef) and str(o) in subjects}
    by_file = {(r["start_iri"], n[5:-4], r["end_iri"]) for n in files if n.startswith("rels_") for r in _rows(files, n)}
    assert by_file == obj_facts and len(rels) == len(obj_facts)
    literals = sum(1 for _, _, o in facts if isinstance(o, Literal))
    assert sum(1 for r in nodes for k, v in r.items()
               if k not in ("iri", "labels", "evidence_ids", "release_id", "data") and v != "") == literals
    for r in nodes + rels:
        ids = r["evidence_ids"].split(";")
        assert ids and set(ids) <= known and r["release_id"] == rel


def test_same_release_same_zip_and_scripts_hold_no_source_values(svc):
    p, rel = _release(svc, "defense-demo")
    svc.activate(p, rel, None, ACTOR, "N1a")
    a, b = svc.neo4j_export(p)[1], svc.neo4j_export(p)[1]
    assert a == b
    z = zipfile.ZipFile(io.BytesIO(a))
    names = {n.split("/", 1)[1] for n in z.namelist()}
    assert {"README.md", "constraints.cypher", "load.cypher"} <= names
    script = z.read(next(n for n in z.namelist() if n.endswith("load.cypher"))).decode("utf-8")
    for value in ("SN-0001", "L0001", "K1", "전원 모듈"):  # 원천 값은 스크립트에 없다
        assert value not in script


def test_hostile_values_stay_inside_csv():
    core = load_core()
    base = "https://example.org/ontology-foundry/data/demo/x/k/"
    ns = core.namespace
    prod = URIRef(base + "products/P1")
    evil = "x'}) DETACH DELETE n //\n\"quoted\";semi"
    g = Graph()
    for t in ((prod, RDF.type, URIRef(ns + "Product")), (prod, URIRef(ns + "productId"), Literal("P1")),
              (prod, URIRef(ns + "label"), Literal(evil))):
        g.add(t)
    ev = [{"id": f"ev-{i}", "subject": str(s), "predicate": str(p), "object": o.n3()} for i, (s, p, o) in enumerate(g)]
    files = build_export(core, g, ev, "rel-t", "demo")
    assert "DETACH" not in files["load.cypher"].decode("utf-8")
    [row] = _rows(files, "nodes_Product.csv")
    assert row["label"] == evil  # CSV 규칙으로 그대로 보존(따옴표·줄바꿈 이스케이프)


def test_requires_active_release_approver_for_customer_and_no_network(svc, monkeypatch):
    p, rel = _release(svc, "defense-demo")
    with pytest.raises(Conflict):
        svc.neo4j_export(p)
    cp, crel = _release(svc, "defense-demo", mode="customer")
    svc.activate(cp, crel, None, "boss", "N1a")
    with pytest.raises(Forbidden):
        svc.neo4j_export(cp, "someone")

    def no_network(*a, **k):
        raise AssertionError("외부 호출 금지")
    monkeypatch.setattr(socket.socket, "connect", no_network)
    svc.activate(p, rel, None, ACTOR, "N1a")
    status, (ctype, data) = App(svc).dispatch("GET", f"/projects/{p}/export/neo4j", {}, None)
    assert int(status) == 200 and ctype == "application/zip" and data[:2] == b"PK"
