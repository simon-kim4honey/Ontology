"""P1a 인수: 활성 릴리스 → Protégé용 OWL 묶음(어휘·셰이프·catalog).

- 모든 파일이 rdflib로 읽힌다
- 어휘 파일들의 합 = 릴리스 ontology.ttl, shapes.ttl = 릴리스 셰이프(온톨로지 머리 정보만 더함, 트리플 손실·추가 없음)
- 업종 어휘는 공통 어휘를 owl:imports, skos:exactMatch(원래 스키마) 유지, 공통 IRI는 그대로 core.ttl에
- 모든 owl:imports IRI가 catalog-v001.xml에서 묶음 안 파일로 이어진다(인터넷 없이 열림)
- 데모만 클래스당 최대 5개 표본 개체(표본은 사실 그래프의 부분집합), 고객 프로젝트는 사실 없음 + 승인자만
- 같은 릴리스는 같은 zip, 외부 호출 없음
"""
import io
import socket
import xml.etree.ElementTree as ET
import zipfile
from collections import Counter

import pytest
from rdflib import OWL, RDF, SKOS, Graph, Literal, URIRef

from foundry.domain.packages import load_core, load_industry
from foundry.releases.service import Conflict, Forbidden, FoundryService
from foundry.visual.protege_export import SAMPLES_PER_CLASS, build_protege
from foundry.web.server import App

ACTOR = "local-dev"
CATALOG_NS = "{urn:oasis:names:tc:entity:xmlns:xml:catalog}"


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
    return FoundryService(tmp_path_factory.mktemp("p1a"), load_core(), approvers={ACTOR, "boss"})


def _files(data: bytes) -> dict[str, bytes]:
    z = zipfile.ZipFile(io.BytesIO(data))
    return {n.split("/", 1)[1]: z.read(n) for n in z.namelist()}


def _graph(raw: bytes) -> Graph:
    return Graph().parse(data=raw.decode("utf-8"), format="turtle")


def _body(g: Graph) -> set:
    """온톨로지 머리 정보(owl:Ontology 선언·owl:imports)를 뺀 트리플."""
    heads = set(g.subjects(RDF.type, OWL.Ontology))
    return {t for t in g if not (t[0] in heads and t[1] in (RDF.type, OWL.imports))}


@pytest.mark.parametrize("industry", ["fashion-demo", "defense-demo"])
def test_bundle_reproduces_release_vocabulary_and_shapes(svc, industry):
    p, rel = _release(svc, industry)
    svc.activate(p, rel, None, ACTOR, "P1a")
    view = svc._active_view(p)[2]
    files = _files(svc.protege_export(p)[1])
    graphs = {n: _graph(b) for n, b in files.items() if n.endswith(".ttl")}  # 모두 읽혀야 한다
    vocab = [n for n in graphs if n not in ("shapes.ttl", "samples.ttl", "release.ttl")]
    union = set().union(*(_body(graphs[n]) for n in vocab))
    release_onto = view["graphs"]["ontology.ttl"]
    assert union == _body(release_onto)
    assert set(release_onto) <= set().union(*(set(graphs[n]) for n in vocab))  # 릴리스의 머리 정보도 그대로 있다
    assert sum(len(_body(graphs[n])) for n in vocab) == len(union)  # 파일끼리 겹치지 않음
    assert _body(graphs["shapes.ttl"]) == set(view["graphs"]["shapes.ttl"])
    core = svc.core
    lot = URIRef(core.namespace + "ProductionLot")
    assert (lot, RDF.type, OWL.Class) in graphs["core.ttl"]  # 공통 IRI 그대로
    if industry == "fashion-demo":
        fash = graphs["fash.ttl"]
        onto = URIRef(core.namespaces["fash"].rstrip("#"))
        assert (onto, OWL.imports, URIRef(core.namespace.rstrip("#"))) in fash
        assert any(str(o).startswith("https://example.com/fashion-ax/ontology#") for o in fash.objects(None, SKOS.exactMatch))
        assert not any(str(s).startswith(core.namespaces["fash"]) for s in graphs["core.ttl"].subjects())


def test_catalog_resolves_every_import_offline(svc):
    p, rel = _release(svc, "fashion-demo")
    svc.activate(p, rel, None, ACTOR, "P1a")
    files = _files(svc.protege_export(p)[1])
    entries = {u.get("name"): u.get("uri") for u in ET.fromstring(files["catalog-v001.xml"]).iter(f"{CATALOG_NS}uri")}
    assert entries and all(path in files for path in entries.values())
    declared = {}
    for name, raw in files.items():
        if name.endswith(".ttl"):
            g = _graph(raw)
            declared.update({str(o): name for o in g.subjects(RDF.type, OWL.Ontology)})
            for iri in g.objects(None, OWL.imports):
                assert str(iri) in entries, iri
    assert all(declared[iri] == path for iri, path in entries.items())  # catalog 파일이 그 온톨로지를 선언
    top = _graph(files["release.ttl"])
    top_iri = {str(s) for s in top.subjects(RDF.type, OWL.Ontology)}
    assert {str(o) for o in top.objects(None, OWL.imports)} == set(entries) - top_iri  # 여는 파일이 나머지를 모두 가져옴
    assert "release.ttl" in files["README.md"].decode("utf-8")


def test_demo_samples_are_subset_of_facts_and_capped(svc):
    p, rel = _release(svc, "fashion-demo")
    svc.activate(p, rel, None, ACTOR, "P1a")
    facts = svc._active_view(p)[2]["graphs"]["facts.ttl"]
    samples = _body(_graph(_files(svc.protege_export(p)[1])["samples.ttl"]))
    assert samples and samples <= set(facts)
    per_class = Counter(o for s, pr, o in samples if pr == RDF.type)
    assert max(per_class.values()) <= SAMPLES_PER_CLASS
    assert set(per_class) == set(facts.objects(None, RDF.type))  # 모든 클래스에 표본


def test_extension_terms_go_to_their_own_file():
    core = load_core()
    ext_ns = core.namespace.rstrip("#") + "/ext/demo/x#"
    onto = Graph()
    prop = URIRef(ext_ns + "lineSpeed")
    onto.add((URIRef(core.namespace + "ProductionLot"), RDF.type, OWL.Class))
    onto.add((prop, RDF.type, OWL.DatatypeProperty))
    files = build_protege(core, onto, Graph(), Graph(), "rel-1", "customer", {"namespace": ext_ns}, "x")
    ext = _graph(files["extension.ttl"])
    assert (prop, RDF.type, OWL.DatatypeProperty) in ext
    assert (URIRef(ext_ns.rstrip("#")), OWL.imports, URIRef(core.namespace.rstrip("#"))) in ext
    assert prop not in set(_graph(files["core.ttl"]).subjects())
    assert "samples.ttl" not in files


def test_same_release_same_zip(svc):
    p, rel = _release(svc, "defense-demo")
    svc.activate(p, rel, None, ACTOR, "P1a")
    assert svc.protege_export(p)[1] == svc.protege_export(p)[1]


def test_customer_has_no_facts_requires_approver_and_no_network(svc, monkeypatch):
    p, _ = _release(svc, "defense-demo")
    with pytest.raises(Conflict):
        svc.protege_export(p)
    cp, crel = _release(svc, "defense-demo", mode="customer")
    svc.activate(cp, crel, None, "boss", "P1a")
    with pytest.raises(Forbidden):
        svc.protege_export(cp, "someone")

    def no_network(*a, **k):
        raise AssertionError("외부 호출 금지")
    monkeypatch.setattr(socket.socket, "connect", no_network)
    status, (ctype, data) = App(svc).dispatch("GET", f"/projects/{cp}/export/protege", {}, None)
    assert int(status) == 200 and ctype == "application/zip"
    files = _files(data)
    assert "samples.ttl" not in files
    facts = svc._active_view(cp)[2]["graphs"]["facts.ttl"]
    data_subjects = set(facts.subjects())
    for name, raw in files.items():
        if name.endswith(".ttl"):
            g = _graph(raw)
            assert not (set(g.subjects()) & data_subjects), name  # 고객 개체가 하나도 없다
            assert not any(isinstance(o, Literal) and (s, None, None) in facts for s, _, o in g)
