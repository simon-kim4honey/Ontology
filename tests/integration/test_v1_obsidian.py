"""V1 인수: 활성 릴리스 → 옵시디언 볼트(노트 + Canvas)와 화면 관계 그림.

- 내보낸 노트의 [[링크]]가 사실 그래프의 개체 간 관계와 정확히 같다
- 노트마다 근거 ID가 있고, 사실 한 줄마다 실제 근거 번호가 붙는다
- 같은 릴리스는 같은 파일(바이트 동일)
- 외부 호출이 없다
"""
import hashlib
import io
import json
import re
import socket
import zipfile

import pytest
from rdflib import RDF, Graph, Literal, URIRef

from foundry.cli import main as cli_main
from foundry.compiler.emit import vocab
from foundry.domain.packages import load_core, load_industry
from foundry.pipeline import DEFAULT_DATA_BASE
from foundry.releases.impact import load_view
from foundry.releases.service import Conflict, FoundryService, Invalid, NotFound
from foundry.visual import obsidian
from foundry.web.server import App

ACTOR = "local-dev"
LINK = re.compile(r"(?<!\\)\[\[([^\]|]+)(?:\|[^\]]*)?\]\]")


def _release(svc, industry, sample="base", activate=True):
    pkg = load_industry(industry)
    sample = sample if sample in pkg.manifest.get("samples", {}) else pkg.manifest["default_sample"]
    p = svc.create_project(industry, "demo")["id"]
    ns = pkg.sample_key_namespace(sample)
    ids = [svc.add_source(p, t, ns, path.read_bytes(), "synthetic")["id"]
           for t, path in sorted(pkg.sample_paths(sample).items())]
    rel = svc.compile(p, ids, pkg.mapping, [], coverage=pkg.coverage(sample))["release_id"]
    if activate:
        svc.activate(p, rel, None, ACTOR, "V1 시험")
    return p, rel


@pytest.fixture(scope="module")
def svc(tmp_path_factory):
    return FoundryService(tmp_path_factory.mktemp("v1"), load_core())


@pytest.fixture(scope="module", params=["defense-demo", "apparel-demo"])
def released(request, svc):
    p, rel = _release(svc, request.param)
    row = svc._release(p, rel)
    view = load_view(svc._release_dir(row))
    model = obsidian.model_from_view(svc.core, view, svc.data_base)
    return svc, p, rel, view, model, obsidian.build_vault(model, rel, "demo")


def _front(text: str) -> dict:
    head = text.split("---\n")[1]
    return {k: json.loads(v) for k, v in (ln.split(": ", 1) for ln in head.strip().splitlines())}


def _entity_notes(files):
    out = {}
    for path, data in files.items():
        if path.endswith(".md") and data.startswith(b"---\n"):
            out[path] = data.decode("utf-8")
    return out


def test_note_links_equal_fact_graph_relations(released):
    _, _, _, view, m, files = released
    facts = view["graphs"]["facts.ttl"]
    notes = _entity_notes(files)
    name_to_iri = {path.rsplit("/", 1)[1][:-3]: _front(text)["iri"] for path, text in notes.items()}
    assert len(name_to_iri) == len(notes) == len(set(facts.subjects(RDF.type)))  # 개체마다 노트 하나, 이름 유일
    from_notes = set()
    for text in notes.values():
        iri = _front(text)["iri"]
        for line in text.split("## 관계", 1)[1].splitlines():
            for target in LINK.findall(line):
                pred = line[2:].split(" → ", 1)[0].replace("\\", "")
                from_notes.add((iri, pred, name_to_iri[target]))
    from_graph = {(str(s), m.pred_label(str(p)), str(o)) for s, p, o in facts
                  if p != RDF.type and isinstance(o, URIRef)}
    assert from_graph and from_notes == from_graph


def test_every_note_and_fact_line_carries_real_evidence(released):
    _, _, _, view, _, files = released
    known = {e["id"]: e for e in view["evidence"]}
    for text in _entity_notes(files).values():
        front = _front(text)
        assert front["evidence_ids"], front["iri"]
        assert all(known[i]["subject"] == front["iri"] for i in front["evidence_ids"])
        assert "근거 없음" not in text
        fact_lines = [ln for ln in text.splitlines()
                      if (ln.startswith("| ") and not ln.startswith("| 속성") and not ln.startswith("| ---"))
                      or ln.startswith("- ") and " → " in ln]
        for ln in fact_lines:
            ids = re.findall(r"ev-[0-9a-f]{20}", ln)
            assert ids and all(i in front["evidence_ids"] for i in ids), ln
        cited = set(re.findall(r"ev-[0-9a-f]{20}", text.split("---\n", 2)[2]))
        assert cited == set(front["evidence_ids"])
        assert front["data"] == "demo" and "합성 데이터" in text


def test_same_release_gives_same_bytes(released):
    svc, p, rel, view, _, files = released
    again = obsidian.build_vault(obsidian.model_from_view(svc.core, load_view(view["dir"]), svc.data_base), rel, "demo")
    assert again == files
    name1, zip1 = svc.obsidian_export(p)
    name2, zip2 = svc.obsidian_export(p)
    assert name1 == name2 == f"{p}-{rel}.zip" and zip1 == zip2
    with zipfile.ZipFile(io.BytesIO(zip1)) as z:
        assert {i.filename.split("/", 1)[1] for i in z.infolist()} == set(files)
        assert all(i.date_time == (1980, 1, 1, 0, 0, 0) for i in z.infolist())
        assert z.read(f"{p}-{rel}/README.md") == files["README.md"]


def test_canvas_traces_point_to_notes_and_stay_on_one_lot(released):
    _, _, _, _, m, files = released
    canvases = {p: json.loads(d) for p, d in files.items() if p.endswith(".canvas")}
    assert len(canvases) == len(m.focus_entities()) > 0
    lot_class = str(vocab(m.core)["ProductionLot"])
    for cv in canvases.values():
        ids = {n["id"] for n in cv["nodes"]}
        files_in = [n["file"] for n in cv["nodes"] if n["type"] == "file"]
        assert all(f in files for f in files_in)
        assert all(e["fromNode"] in ids and e["toNode"] in ids and e["label"] for e in cv["edges"])
        lot_folder = m.path[m.focus_entities()[0]].split("/")[0] + "/"
        lots = [n for n in cv["nodes"] if n["type"] == "file" and n["file"].startswith(lot_folder)]
        assert len(lots) == 1  # 다른 로트는 섞지 않는다
        assert len([n for n in cv["nodes"] if n.get("color") == "4"]) == 1  # 출발점 하나만 강조
        assert all(set(n) >= {"id", "type", "x", "y", "width", "height"} for n in cv["nodes"])
    tr = m.trace(m.focus_entities()[0])
    assert [n for n in tr["nodes"] if lot_class in m.types[n["iri"]]] == tr["nodes"][:1]
    classes = {n["class_label"] for n in tr["nodes"]}
    assert len(classes) >= 4  # 로트에서 공정·검사·자재 쪽 기록까지 이어진다
    assert tr["omitted"] == 0


def test_source_values_cannot_forge_links_or_html():
    core = load_core()
    ns = vocab(core)
    base = DEFAULT_DATA_BASE
    prod = URIRef(base + "demo/x/k/products/P1")
    evil = "[[생산 로트 A]] <img src=x> | **굵게** $x$ %%숨김%%\n# 제목"
    g = Graph()
    triples = [(prod, RDF.type, ns.Product), (prod, ns.productId, Literal("P1")), (prod, ns.label, Literal(evil))]
    for t in triples:
        g.add(t)
    ev = [{"id": f"ev-{i:020d}", "subject": str(s), "predicate": str(p), "object": o.n3()}
          for i, (s, p, o) in enumerate(triples)]
    files = obsidian.build_vault(obsidian.VaultModel(core, g, ev, base), "rel-t", "demo")
    note = files["품목/품목 P1.md"].decode("utf-8")
    body = note.split("## 값", 1)[1]
    assert not LINK.findall(body) and not re.search(r"(?<!\\)<img", body) and "\n# 제목" not in body
    assert r"\[\[생산 로트 A\]\]" in body and r"\<img src\=x\>" in body and r"\|" in body


def test_export_requires_active_release_and_makes_no_network_calls(svc, monkeypatch):
    p, rel = _release(svc, "defense-demo", activate=False)
    with pytest.raises(Conflict):
        svc.obsidian_export(p)
    with pytest.raises(Conflict):
        svc.trace(p, None)
    svc.activate(p, rel, None, ACTOR, "V1 시험")

    def no_network(*a, **k):
        raise AssertionError("외부 호출 금지")
    monkeypatch.setattr(socket.socket, "connect", no_network)
    monkeypatch.setattr(socket, "create_connection", no_network)
    app = App(svc)
    status, (ctype, data) = app.dispatch("GET", f"/projects/{p}/export/obsidian", {}, None)
    assert int(status) == 200 and ctype == "application/zip" and data == svc.obsidian_export(p)[1]
    _, listing = app.dispatch("GET", f"/projects/{p}/trace", {}, None)
    assert listing["release_id"] == rel and listing["focus"]
    focus = listing["focus"][0]["iri"]
    _, tr = app.dispatch("GET", f"/projects/{p}/trace", {"focus": [focus]}, None)
    assert tr["focus"] == focus and tr["nodes"][0]["depth"] == 0
    with pytest.raises(NotFound):
        app.dispatch("GET", f"/projects/{p}/trace", {"focus": ["https://example.org/없음"]}, None)
    with pytest.raises(Invalid):
        app.dispatch("GET", f"/projects/{p}/export/obsidian", {"x": ["1"]}, None)


def test_cli_writes_vault_and_refuses_non_empty_folder(tmp_path, capsys):
    assert cli_main(["demo", "--out", str(tmp_path / "out")]) == 0
    run_dir = next((tmp_path / "out").glob("*/runs/*"))
    capsys.readouterr()
    vault = tmp_path / "vault"
    assert cli_main(["obsidian", str(run_dir), "--out", str(vault)]) == 0
    assert (vault / "README.md").exists() and list(vault.glob("추적 경로/*.canvas"))
    digest = {p.relative_to(vault).as_posix(): hashlib.sha256(p.read_bytes()).hexdigest()
              for p in vault.rglob("*") if p.is_file()}
    assert cli_main(["obsidian", str(run_dir), "--out", str(vault)]) == 2  # 덮어쓰지 않는다
    assert digest == {p.relative_to(vault).as_posix(): hashlib.sha256(p.read_bytes()).hexdigest()
                      for p in vault.rglob("*") if p.is_file()}
