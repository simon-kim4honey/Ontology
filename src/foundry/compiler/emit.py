"""승인된 내부 모델 → OWL/RDFS 선언, SHACL Core 셰이프. 빈 노드를 쓰지 않아 정규 해시가 안정적이다."""
from __future__ import annotations

from rdflib import RDF, RDFS, XSD, Graph, Literal, Namespace, URIRef
from rdflib.namespace import OWL, SH

from foundry.domain.packages import CorePackage

XSD_MAP = {"xsd:string": XSD.string, "xsd:boolean": XSD.boolean, "xsd:dateTime": XSD.dateTime}


def vocab(core: CorePackage) -> Namespace:
    return Namespace(core.namespace)


def shapes_namespace(core: CorePackage) -> Namespace:
    return Namespace(core.namespace.rstrip("#/") + "/shapes#")


def ext_vocab(ext: dict) -> Namespace:
    return Namespace(ext["namespace"])


def ext_shapes_namespace(ext: dict) -> Namespace:
    return Namespace(ext["namespace"].rstrip("#/") + "/shapes#")


def class_resolver(core: CorePackage, ext: dict | None):
    """이름 → IRI. 확장 이름은 공통 이름과 겹칠 수 없으므로(check_extension) 모호하지 않다."""
    ns = vocab(core)
    ext_classes = {c["name"] for c in ext["classes"]} if ext else set()
    ens = ext_vocab(ext) if ext else None
    return lambda name: ens[name] if name in ext_classes else ns[name]


def build_ontology(core: CorePackage, ext: dict | None = None) -> Graph:
    ns = vocab(core)
    g = Graph()
    g.bind(core.terms["prefix"], ns)
    onto = URIRef(core.namespace.rstrip("#/"))
    g.add((onto, RDF.type, OWL.Ontology))
    g.add((onto, OWL.versionInfo, Literal(core.version)))
    for c in core.terms["classes"]:
        g.add((ns[c["name"]], RDF.type, OWL.Class))
        g.add((ns[c["name"]], RDFS.label, Literal(c["label_ko"], lang="ko")))
        if "subclass_of" in c:
            g.add((ns[c["name"]], RDFS.subClassOf, ns[c["subclass_of"]]))
    for p in core.terms["object_properties"]:
        g.add((ns[p["name"]], RDF.type, OWL.ObjectProperty))
        g.add((ns[p["name"]], RDFS.range, ns[p["range"]]))
        if len(p["domain"]) == 1:  # 복수 도메인은 rdfs:domain 교집합 의미가 되므로 SHACL로만 표현
            g.add((ns[p["name"]], RDFS.domain, ns[p["domain"][0]]))
    for p in core.terms["datatype_properties"]:
        g.add((ns[p["name"]], RDF.type, OWL.DatatypeProperty))
        g.add((ns[p["name"]], RDFS.range, XSD_MAP[p["datatype"]]))
        if len(p["domain"]) == 1:
            g.add((ns[p["name"]], RDFS.domain, ns[p["domain"][0]]))
    if ext:
        _extension_declarations(g, core, ext)
    return g


def _extension_declarations(g: Graph, core: CorePackage, ext: dict) -> None:
    """확장은 별도 온톨로지 노드·네임스페이스에 선언하고 공통 IRI에는 트리플을 추가하지 않는다."""
    ens, cls = ext_vocab(ext), class_resolver(core, ext)
    g.bind(ext["prefix"], ens)
    onto = URIRef(ext["namespace"].rstrip("#/"))
    g.add((onto, RDF.type, OWL.Ontology))
    for c in ext["classes"]:
        g.add((ens[c["name"]], RDF.type, OWL.Class))
        g.add((ens[c["name"]], RDFS.label, Literal(c["label_ko"], lang="ko")))
        g.add((ens[c["name"]], RDFS.isDefinedBy, onto))
        if "subclass_of" in c:
            g.add((ens[c["name"]], RDFS.subClassOf, cls(c["subclass_of"])))
    for p in ext["object_properties"] + ext["datatype_properties"]:
        node = ens[p["name"]]
        is_obj = "range" in p
        g.add((node, RDF.type, OWL.ObjectProperty if is_obj else OWL.DatatypeProperty))
        g.add((node, RDFS.label, Literal(p["label_ko"], lang="ko")))
        g.add((node, RDFS.isDefinedBy, onto))
        g.add((node, RDFS.range, cls(p["range"]) if is_obj else XSD_MAP[p["datatype"]]))
        if len(p["domain"]) == 1:
            g.add((node, RDFS.domain, cls(p["domain"][0])))


def build_shapes(core: CorePackage, ext: dict | None = None) -> Graph:
    ns, shn = vocab(core), shapes_namespace(core)
    g = Graph()
    g.bind("sh", SH)
    g.bind(core.terms["prefix"], ns)
    g.bind("shape", shn)
    props = core.terms["object_properties"] + core.terms["datatype_properties"]
    for c in core.terms["classes"]:
        cname = c["name"]
        node = shn[f"{cname}Shape"]
        g.add((node, RDF.type, SH.NodeShape))
        g.add((node, SH.targetClass, ns[cname]))
        for p in props:
            if cname not in p["domain"]:
                continue
            ps = shn[f"{cname}-{p['name']}"]
            g.add((node, SH.property, ps))
            g.add((ps, RDF.type, SH.PropertyShape))
            g.add((ps, SH.path, ns[p["name"]]))
            card = p["cardinality"]
            if card["min"] > 0:
                g.add((ps, SH.minCount, Literal(card["min"])))
            if card["max"] is not None:
                g.add((ps, SH.maxCount, Literal(card["max"])))
            if "range" in p:
                g.add((ps, SH["class"], ns[p["range"]]))
                g.add((ps, SH.nodeKind, SH.IRI))
            else:
                g.add((ps, SH.datatype, XSD_MAP[p["datatype"]]))
    if ext:
        _extension_shapes(g, core, ext)
    return g


def _extension_shapes(g: Graph, core: CorePackage, ext: dict) -> None:
    """확장 속성마다 적용 클래스별 타입 제약을 만들고, 승인된 add_shape의 카디널리티를 더한다.
    공통 셰이프 노드는 수정하지 않고 확장 셰이프 네임스페이스에 별도 NodeShape를 둔다."""
    ens, esn, cls = ext_vocab(ext), ext_shapes_namespace(ext), class_resolver(core, ext)
    g.bind(f"{ext['prefix']}shape", esn)
    g.bind(ext["prefix"], ens)
    shapes = {(s["target_class"], s["property"]): s for s in ext["shapes"]}
    for c in ext["classes"]:
        g.add((esn[f"{c['name']}Shape"], RDF.type, SH.NodeShape))
        g.add((esn[f"{c['name']}Shape"], SH.targetClass, ens[c["name"]]))
    for p in ext["object_properties"] + ext["datatype_properties"]:
        for cname in p["domain"]:
            node = esn[f"{cname}Shape"]
            g.add((node, RDF.type, SH.NodeShape))
            g.add((node, SH.targetClass, cls(cname)))
            ps = esn[f"{cname}-{p['name']}"]
            g.add((node, SH.property, ps))
            g.add((ps, RDF.type, SH.PropertyShape))
            g.add((ps, SH.path, ens[p["name"]]))
            if "range" in p:
                g.add((ps, SH["class"], cls(p["range"])))
                g.add((ps, SH.nodeKind, SH.IRI))
            else:
                g.add((ps, SH.datatype, XSD_MAP[p["datatype"]]))
            s = shapes.get((cname, p["name"]))
            if s is not None:
                if s["min"] > 0:
                    g.add((ps, SH.minCount, Literal(s["min"])))
                if s["max"] is not None:
                    g.add((ps, SH.maxCount, Literal(s["max"])))
