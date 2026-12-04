"""N1a: 활성 릴리스 → Neo4j 적재 파일(CSV + Cypher). 한 방향 사본이며 Neo4j에서 고친 내용은 사실로 돌아오지 않는다.

원칙
- 사실 그래프의 개체·값·관계만 옮긴다(새 사실 없음). 노드·관계마다 근거 번호·릴리스·데이터 종류를 붙인다.
- 원천 값은 CSV 칸에만 들어가고 Cypher 스크립트에는 들어가지 않는다(값으로 스크립트를 바꿀 수 없음).
  스크립트에 들어가는 레이블·관계 타입·속성 이름은 어휘 스키마의 식별자 규칙(영문·숫자)을 다시 확인한다.
- 같은 릴리스면 같은 zip(정렬·시각 고정). 외부 호출 없음.
"""
from __future__ import annotations

import csv
import io
import re
from collections import defaultdict

from rdflib import RDF, XSD, Graph, Literal, URIRef

from foundry.domain.packages import CorePackage
from foundry.visual.obsidian import vault_zip

IDENT = re.compile(r"[A-Za-z][A-Za-z0-9]*")
CONVERT = {XSD.integer: "toInteger", XSD.decimal: "toFloat", XSD.boolean: "toBoolean", XSD.date: "date",
           XSD.dateTime: "datetime"}
MODE_TEXT = {"demo": "합성 데이터(데모)", "customer": "실제 데이터(고객)"}


def _local(iri: str) -> str:
    name = iri.rsplit("#", 1)[-1].rsplit("/", 1)[-1]
    if not IDENT.fullmatch(name):
        raise ValueError(f"Neo4j 식별자로 쓸 수 없는 이름: {name!r}")
    return name


def rel_type(prop_iri: str) -> str:
    """forLot → FOR_LOT"""
    return re.sub(r"(?<=[a-z0-9])(?=[A-Z])", "_", _local(prop_iri)).upper()


def _csv(header: list[str], rows: list[list[str]]) -> bytes:
    buf = io.StringIO()
    w = csv.writer(buf, lineterminator="\n", quoting=csv.QUOTE_MINIMAL)
    w.writerow(header)
    w.writerows(sorted(rows))
    return buf.getvalue().encode("utf-8")


def build_export(core: CorePackage, facts: Graph, evidence: list[dict], release: str, mode: str) -> dict[str, bytes]:
    ev = defaultdict(set)
    for e in evidence:
        ev[(e["subject"], e["predicate"], e["object"])].add(e["id"])
    types: dict[str, list[str]] = defaultdict(list)
    for s, o in facts.subject_objects(RDF.type):
        types[str(s)].append(_local(str(o)))
    nodes = {s: sorted(t) for s, t in types.items()}
    # 노드 값·근거
    values: dict[str, dict[str, str]] = defaultdict(dict)
    dtypes: dict[str, URIRef | None] = {}
    node_ev: dict[str, set] = defaultdict(set)
    rels: dict[str, list[list[str]]] = defaultdict(list)
    for s, p, o in facts:
        s_, key = str(s), (str(s), str(p), o.n3())
        if s_ not in nodes:
            continue
        node_ev[s_] |= ev.get(key, set())
        if p == RDF.type:
            continue
        if isinstance(o, Literal):
            name = _local(str(p))
            if name in values[s_] and values[s_][name] != str(o):
                raise ValueError(f"{s_} {name}: 값이 여럿(Neo4j 단일 속성으로 옮길 수 없음)")
            values[s_][name] = str(o).lower() if o.datatype == XSD.boolean else str(o)
            dtypes[name] = o.datatype
        elif str(o) in nodes:
            rels[rel_type(str(p))].append([s_, str(o), ";".join(sorted(ev.get(key, set()))), release])
    files: dict[str, bytes] = {}
    by_label = defaultdict(list)
    for s, labels in nodes.items():
        by_label[labels[0]].append(s)
    load = ["// Neo4j 적재 스크립트(N1a). 파일을 Neo4j import 폴더에 두고 constraints.cypher 다음에 실행한다.",
            "// 값은 CSV에서 읽는다. 이 스크립트에는 원천 값이 들어 있지 않다.", ""]
    for label, members in sorted(by_label.items()):
        props = sorted({k for s in members for k in values[s]})
        header = ["iri", "labels", *props, "evidence_ids", "release_id", "data"]
        rows = [[s, ";".join(nodes[s]), *[values[s].get(k, "") for k in props], ";".join(sorted(node_ev[s])),
                 release, mode] for s in members]
        fname = f"nodes_{label}.csv"
        files[fname] = _csv(header, rows)
        sets = [f"n.{k} = CASE row.{k} WHEN '' THEN null ELSE {CONVERT.get(dtypes.get(k), '')}(row.{k}) END"
                for k in props]
        extra = sorted({lb for s in members for lb in nodes[s]} - {label})
        load += [f"LOAD CSV WITH HEADERS FROM 'file:///{fname}' AS row",
                 "MERGE (n:Entity {iri: row.iri})", f"SET n:{label}" + "".join(f", n:{x}" for x in extra),
                 "SET " + ",\n    ".join([*sets, "n.evidence_ids = split(row.evidence_ids, ';')",
                                          "n.release_id = row.release_id", "n.data = row.data"]) + ";", ""]
    for rtype, rows in sorted(rels.items()):
        fname = f"rels_{rtype}.csv"
        files[fname] = _csv(["start_iri", "end_iri", "evidence_ids", "release_id"], rows)
        load += [f"LOAD CSV WITH HEADERS FROM 'file:///{fname}' AS row",
                 "MATCH (a:Entity {iri: row.start_iri}), (b:Entity {iri: row.end_iri})",
                 f"MERGE (a)-[r:{rtype}]->(b)",
                 "SET r.evidence_ids = split(row.evidence_ids, ';'), r.release_id = row.release_id;", ""]
    files["load.cypher"] = ("\n".join(load) + "\n").encode("utf-8")
    files["constraints.cypher"] = (
        "// 개체 IRI는 유일하다. 적재 전에 한 번 실행한다.\n"
        "CREATE CONSTRAINT entity_iri IF NOT EXISTS FOR (n:Entity) REQUIRE n.iri IS UNIQUE;\n").encode()
    counts = {"nodes": len(nodes), "relationships": sum(len(v) for v in rels.values()),
              "labels": len(by_label), "relationship_types": len(rels)}
    files["README.md"] = (
        f"# Neo4j 적재 파일 · 릴리스 {release}\n\n"
        f"{MODE_TEXT.get(mode, mode)}. 파운드리의 검증된 릴리스를 옮긴 한 방향 사본이에요. "
        "Neo4j에서 고친 내용은 파운드리 사실로 돌아오지 않아요.\n\n"
        f"- 노드 {counts['nodes']}개(레이블 {counts['labels']}종), 관계 {counts['relationships']}개"
        f"(타입 {counts['relationship_types']}종)\n"
        "- 노드·관계마다 `evidence_ids`(근거 번호)가 있어요. 파운드리 근거 조회로 원천 행을 확인할 수 있어요.\n\n"
        "## 올리는 방법\n\n"
        "1. CSV 파일을 Neo4j의 import 폴더에 복사해요.\n"
        "2. `constraints.cypher`를 실행해요.\n"
        "3. `load.cypher`를 실행해요(같은 릴리스를 다시 실행해도 MERGE라 중복되지 않아요).\n").encode()
    return files


def export_zip(core: CorePackage, facts: Graph, evidence: list[dict], release: str, mode: str, root: str) -> bytes:
    return vault_zip(build_export(core, facts, evidence, release, mode), root)
