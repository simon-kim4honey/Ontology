"""P1a: 활성 릴리스 → Protégé(데스크톱)용 OWL 파일 묶음. 읽기 전용이며 Protégé에서 고친 내용은 자동 반영되지 않는다.

묶음 구성(모두 Turtle)
- release.ttl          : 여는 파일. 아래 온톨로지를 owl:imports로 모두 가져온다
- core.ttl             : 공통 어휘(공통 IRI 그대로)
- <업종 접두어>.ttl     : 업종 어휘 계층(공통 어휘를 가져옴, 원래 스키마와 skos:exactMatch)
- extension.ttl        : 프로젝트 확장 어휘(있을 때만, 공통 어휘를 가져옴)
- shapes.ttl           : 검증 규칙(SHACL)
- samples.ttl          : 데모 프로젝트에서만 클래스당 표본 개체(고객 사실은 넣지 않음)
- catalog-v001.xml     : 가져오기 IRI → 묶음 안 파일(인터넷 없이 열림)
- README.md

원칙: 릴리스 그래프의 트리플만 나눠 담고(온톨로지 머리 정보 owl:Ontology·owl:imports만 더함), 같은 릴리스면 같은 zip.
"""
from __future__ import annotations

from collections import defaultdict
from xml.sax.saxutils import quoteattr

from rdflib import OWL, RDF, Graph, URIRef

from foundry.domain.packages import CorePackage
from foundry.releases.bundle import canonical_nt
from foundry.visual.obsidian import vault_zip

SAMPLES_PER_CLASS = 5
MODE_TEXT = {"demo": "합성 데이터(데모)", "customer": "실제 데이터(고객)"}


def _onto_iri(namespace: str) -> URIRef:
    return URIRef(namespace.rstrip("#/"))


def _turtle(g: Graph) -> bytes:
    """정렬된 N-Triples를 다시 읽어 Turtle로 쓴다(같은 그래프면 같은 바이트가 되도록 입력 순서를 고정)."""
    fixed = Graph()
    for prefix, ns in sorted(g.namespaces()):
        fixed.bind(prefix, ns)
    fixed.parse(data=canonical_nt(g).decode("utf-8"), format="nt")
    return fixed.serialize(format="turtle").encode("utf-8")


def build_protege(core: CorePackage, ontology: Graph, shapes: Graph, facts: Graph, release: str, mode: str,
                  extension: dict | None, project_id: str) -> dict[str, bytes]:
    core_onto = _onto_iri(core.namespace)
    spaces: list[tuple[str, str, URIRef]] = [("core", core.namespace, core_onto)]  # (파일 이름, 네임스페이스, 온톨로지 IRI)
    for prefix, ns in sorted(core.namespaces.items()):
        if ns != core.namespace:
            spaces.append((prefix, ns, _onto_iri(ns)))
    if extension:
        spaces.append(("extension", extension["namespace"], _onto_iri(extension["namespace"])))

    by_length = sorted(spaces, key=lambda x: -len(x[1]))

    def space_of(s) -> str:
        """가장 긴 네임스페이스가 맞는 쪽(업종 네임스페이스가 공통 네임스페이스를 포함하는 경우 대비). 없으면 공통."""
        text = str(s)
        return next((name for name, ns, onto in by_length if text.startswith(ns) or text == str(onto)), "core")

    parts: dict[str, Graph] = defaultdict(Graph)
    for t in ontology:
        parts[space_of(t[0])].add(t)
    files: dict[str, bytes] = {}
    imports = []
    for name, ns, onto in spaces:
        g = parts[name]
        for prefix, pns in ontology.namespaces():
            g.bind(prefix, pns)
        g.add((onto, RDF.type, OWL.Ontology))
        if name != "core":
            g.add((onto, OWL.imports, core_onto))
        files[f"{name}.ttl"] = _turtle(g)
        imports.append((str(onto), f"{name}.ttl"))
    shapes_g = Graph()
    for prefix, pns in shapes.namespaces():
        shapes_g.bind(prefix, pns)
    for t in shapes:
        shapes_g.add(t)
    shapes_onto = URIRef(core.namespace.rstrip("#/") + "/shapes")
    shapes_g.add((shapes_onto, RDF.type, OWL.Ontology))
    files["shapes.ttl"] = _turtle(shapes_g)
    imports.append((str(shapes_onto), "shapes.ttl"))
    sample_count = 0
    if mode == "demo":  # 고객 사실은 넣지 않는다
        by_class = defaultdict(list)
        for s, o in facts.subject_objects(RDF.type):
            by_class[str(o)].append(str(s))
        chosen = sorted(s for members in by_class.values() for s in sorted(members)[:SAMPLES_PER_CLASS])
        sg = Graph()
        for prefix, pns in facts.namespaces():
            sg.bind(prefix, pns)
        for s in chosen:
            for p, o in facts.predicate_objects(URIRef(s)):
                sg.add((URIRef(s), p, o))
        samples_onto = URIRef(f"{core.namespace.rstrip('#/')}/samples/{project_id}/{release}")
        sg.add((samples_onto, RDF.type, OWL.Ontology))
        files["samples.ttl"] = _turtle(sg)
        imports.append((str(samples_onto), "samples.ttl"))
        sample_count = len(chosen)
    release_onto = URIRef(f"{core.namespace.rstrip('#/')}/release/{project_id}/{release}")
    top = Graph()
    top.add((release_onto, RDF.type, OWL.Ontology))
    for iri, _ in imports:
        top.add((release_onto, OWL.imports, URIRef(iri)))
    files["release.ttl"] = _turtle(top)
    catalog = ['<?xml version="1.0" encoding="UTF-8" standalone="no"?>',
               '<catalog prefer="public" xmlns="urn:oasis:names:tc:entity:xmlns:xml:catalog">']
    catalog += [f"    <uri name={quoteattr(iri)} uri={quoteattr(path)}/>"
                for iri, path in sorted(imports + [(str(release_onto), "release.ttl")])]
    catalog.append("</catalog>")
    files["catalog-v001.xml"] = ("\n".join(catalog) + "\n").encode("utf-8")
    vocab_files = ", ".join(f"`{n}.ttl`" for n, _, _ in spaces)
    files["README.md"] = (
        f"# Protégé용 어휘 묶음 · 릴리스 {release}\n\n"
        f"{MODE_TEXT.get(mode, mode)}. 파운드리의 검증된 릴리스에서 어휘·검증 규칙을 꺼낸 읽기 전용 사본이에요. "
        "Protégé에서 고친 내용은 자동으로 반영되지 않아요(나중에 P1b에서 '승인 대기 후보'로 올릴 수 있어요).\n\n"
        "## 여는 방법\n\n"
        "1. 압축을 풀어요(파일을 한 폴더에 그대로 두세요).\n"
        "2. Protégé 데스크톱에서 File → Open으로 `release.ttl`을 열어요.\n"
        "3. `catalog-v001.xml` 덕분에 인터넷 없이 나머지 파일을 모두 가져와요.\n\n"
        "## 들어 있는 것\n\n"
        f"- 어휘: {vocab_files}\n- 검증 규칙(SHACL): `shapes.ttl` — 보려면 SHACL 플러그인이 필요해요\n"
        + (f"- 표본 개체: `samples.ttl`(클래스당 최대 {SAMPLES_PER_CLASS}개, 총 {sample_count}개)\n"
           if mode == "demo" else "- 고객 프로젝트라 사실(개체)은 넣지 않았어요\n")
        + "\n추론기(Reasoner → HermiT 또는 ELK)로 어휘에 모순이 없는지 확인할 수 있어요. "
          "추론 결과는 파운드리 사실로 들어가지 않아요.\n").encode("utf-8")
    return files


def export_zip(core: CorePackage, view: dict, release: str, mode: str, project_id: str, root: str) -> bytes:
    g = view["graphs"]
    return vault_zip(build_protege(core, g["ontology.ttl"], g["shapes.ttl"], g["facts.ttl"], release, mode,
                                   view.get("extension"), project_id), root)
