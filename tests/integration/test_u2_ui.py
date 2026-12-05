"""U2 인수: 화면 단순화(데이터·그래프 두 탭 + 더보기)의 서버 쪽 계약.

- 그래프 노드 = 종류가 있는 개체, 연결 = 개체 사이 관계 사실(활성 릴리스 사실 그래프와 같은 수)
- 큰 그래프는 요약 + 출발점, 주변 펼치기는 사실 그래프의 부분이고 상한을 지킨다
- 노드 상세의 값·연결·근거 번호가 사실 그래프·근거 조회와 같다
- 'RDF 받기'는 릴리스 Turtle 3개를 바이트 그대로(해시 확인), 고객 프로젝트는 승인자만
- 컴파일 결과에 사실·개체 수, 활성 릴리스가 없으면 그래프는 충돌(409)
- 그래프 라이브러리는 저장소 파일(라이선스 포함)로만 읽고 외부 주소가 없다. 더보기 메뉴가 기존 기능을 모두 연다
"""
import io
import zipfile
from html.parser import HTMLParser

import pytest
from rdflib import RDF, Literal, URIRef

from foundry.domain.packages import load_core, load_industry
from foundry.releases.service import Conflict, Forbidden, FoundryService, NotFound
from foundry.visual import graph_view
from foundry.web.server import App
from tests.conftest import ROOT

STATIC = ROOT / "src" / "foundry" / "web" / "static"
ACTOR = "local-dev"


@pytest.fixture(scope="module")
def svc(tmp_path_factory):
    return FoundryService(tmp_path_factory.mktemp("u2"), load_core(), approvers={ACTOR, "boss"})


def _release(svc, industry, mode="demo", activate=True):
    pkg = load_industry(industry)
    s = pkg.manifest["default_sample"]
    p = svc.create_project(industry, mode)["id"]
    origin = "synthetic" if mode == "demo" else "observed"
    ids = [svc.add_source(p, t, pkg.sample_key_namespace(s), path.read_bytes(), origin)["id"]
           for t, path in sorted(pkg.sample_paths(s).items())]
    out = svc.compile(p, ids, pkg.mapping, [], coverage=pkg.coverage(s))
    if activate:
        svc.activate(p, out["release_id"], None, ACTOR if mode == "demo" else "boss", "U2")
    return p, out


def _facts(svc, p):
    return svc._active_view(p)[2]["graphs"]["facts.ttl"]


@pytest.mark.parametrize("industry", ["defense-demo", "apparel-demo"])
def test_full_graph_matches_fact_graph(svc, industry):
    p, out = _release(svc, industry)
    facts = _facts(svc, p)
    entities = set(map(str, facts.subjects(RDF.type)))
    rels = {(str(s), str(pr), str(o)) for s, pr, o in facts
            if pr != RDF.type and isinstance(o, URIRef) and str(o) in entities and str(s) in entities}
    g = svc.graph_summary(p)
    assert g["full"] and g["nodes_total"] == len(entities) == len(g["nodes"])
    assert {n["id"] for n in g["nodes"]} == entities
    assert {(e["source"], e["predicate"], e["target"]) for e in g["edges"]} == rels and g["edges_total"] == len(rels)
    assert sum(c["count"] for c in g["classes"]) == len(entities)
    assert out["stats"] == {"facts": len(facts), "entities": len(entities)}


def test_large_graph_gives_summary_and_bounded_neighborhood(svc):
    p, _ = _release(svc, "fashion-demo")
    g = svc.graph_summary(p)
    assert not g["full"] and "nodes" not in g and g["nodes_total"] > graph_view.FULL_LIMIT
    assert g["suggestions"] and all(s["id"] for s in g["suggestions"])
    focus = g["suggestions"][0]["id"]
    nb = svc.graph_neighborhood(p, focus)
    ids = {n["id"] for n in nb["nodes"]}
    assert focus in ids and len(ids) <= graph_view.NEIGHBOR_LIMIT and max(n["hop"] for n in nb["nodes"]) <= 2
    facts = _facts(svc, p)
    for e in nb["edges"]:  # 펼친 연결은 모두 실제 사실
        assert (URIRef(e["source"]), URIRef(e["predicate"]), URIRef(e["target"])) in facts
        assert e["source"] in ids and e["target"] in ids
    hits = svc.graph_search(p, "LOT-0017-1")["results"]
    assert hits and hits[0]["label"].endswith("LOT-0017-1")
    with pytest.raises(NotFound):
        svc.graph_neighborhood(p, "https://example.org/none")


def test_node_detail_matches_facts_and_evidence(svc):
    p, _ = _release(svc, "defense-demo")
    facts = _facts(svc, p)
    lot = svc.graph_search(p, "L0001")["results"][0]["id"]
    d = svc.graph_node(p, lot)
    lits = {(str(pr), str(o)) for pr, o in facts.predicate_objects(URIRef(lot)) if isinstance(o, Literal)}
    assert {(v["predicate"], v["value"]) for v in d["values"]} == lits
    assert all(v["label"] for v in d["values"])
    for link in d["links"]:
        s, o = (lot, link["node"]) if link["direction"] == "out" else (link["node"], lot)
        assert (URIRef(s), URIRef(link["predicate"]), URIRef(o)) in facts
    rel = d["release_id"]
    for v in d["values"]:
        for eid in v["evidence_ids"]:
            e = svc.get_evidence(p, rel, eid)
            assert e["subject"] == lot and e["predicate"] == v["predicate"]
    assert d["evidence_ids"] and all(svc.get_evidence(p, rel, e)["subject"] == lot for e in d["evidence_ids"])


def test_rdf_download_is_release_turtle_bytes(svc):
    p, out = _release(svc, "defense-demo", activate=False)  # 배포 전에도 받을 수 있다(검증 통과 버전)
    name, data = svc.release_rdf(p, out["release_id"])
    z = zipfile.ZipFile(io.BytesIO(data))
    files = {n.split("/", 1)[1]: z.read(n) for n in z.namelist()}
    run_dir = svc._release_dir(svc._release(p, out["release_id"]))
    for n in ("ontology.ttl", "shapes.ttl", "facts.ttl"):
        assert files[n] == (run_dir / n).read_bytes()
    assert "README.md" in files and name.endswith("-rdf.zip")
    assert svc.release_rdf(p, out["release_id"])[1] == data  # 같은 버전은 같은 파일


def test_customer_rdf_requires_approver_and_graph_needs_active_release(svc):
    cp, out = _release(svc, "defense-demo", mode="customer", activate=False)
    with pytest.raises(Forbidden):
        svc.release_rdf(cp, out["release_id"], "someone")
    assert svc.release_rdf(cp, out["release_id"], "boss")[1][:2] == b"PK"
    with pytest.raises(Conflict):
        svc.graph_summary(cp)


def test_http_routes_and_strict_params(svc):
    p, out = _release(svc, "apparel-demo")
    app = App(svc)
    _, g = app.dispatch("GET", f"/projects/{p}/graph", {}, None)
    assert g["full"] and g["nodes_total"] == len(g["nodes"])
    focus = g["nodes"][0]["id"]
    _, nb = app.dispatch("GET", f"/projects/{p}/graph/neighborhood", {"focus": [focus]}, None)
    assert nb["focus"] == focus
    _, d = app.dispatch("GET", f"/projects/{p}/graph/node", {"iri": [focus]}, None)
    assert d["id"] == focus
    _, s = app.dispatch("GET", f"/projects/{p}/graph/search", {"q": ["001"]}, None)
    assert s["results"]
    status, (ctype, data) = app.dispatch("GET", f"/projects/{p}/releases/{out['release_id']}/rdf", {}, None)
    assert int(status) == 200 and ctype == "application/zip" and data[:2] == b"PK"
    from foundry.releases.service import Invalid
    for path, q in ((f"/projects/{p}/graph", {"x": ["1"]}), (f"/projects/{p}/graph/node", {}),
                    (f"/projects/{p}/graph/search", {"q": ["a", "b"]})):
        with pytest.raises(Invalid):
            app.dispatch("GET", path, q, None)


class _Page(HTMLParser):
    def __init__(self):
        super().__init__()
        self.scripts, self.tabs, self.menu, self.ids = [], [], [], set()

    def handle_starttag(self, tag, attrs):
        a = dict(attrs)
        if "id" in a:
            self.ids.add(a["id"])
        if tag == "script":
            self.scripts.append(a.get("src"))
        if tag == "button" and a.get("role") == "tab":
            self.tabs.append(a["data-tab"])
        if tag == "button" and a.get("role") == "menuitem":
            self.menu.append(a["data-tab"])


def test_page_has_two_tabs_menu_and_offline_libraries():
    page = _Page()
    page.feed((STATIC / "index.html").read_text(encoding="utf-8"))
    assert page.tabs == ["data", "graph"]
    assert set(page.menu) == {"review", "releases", "query", "export", "project"}
    assert {f"tab-{t}" for t in page.tabs + page.menu} <= page.ids
    assert {"export-obsidian", "export-neo4j", "export-protege", "quick-demo", "graph-canvas", "node-panel"} <= page.ids
    assert all(s.startswith("/static/") for s in page.scripts)
    lic = (STATIC / "VENDOR-LICENSES.txt").read_text(encoding="utf-8")
    for lib in ("graphology.umd.min.js", "sigma.min.js", "graphology-library.min.js"):
        assert f"/static/{lib}" in page.scripts and (STATIC / lib).stat().st_size > 50_000
    assert lic.count("MIT") >= 3 and "sigma" in lic and "graphology" in lic
