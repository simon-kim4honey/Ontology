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


def build_ontology(core: CorePackage) -> Graph:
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
    return g


def build_shapes(core: CorePackage) -> Graph:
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
    return g
