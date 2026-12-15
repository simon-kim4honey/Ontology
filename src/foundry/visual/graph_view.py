"""U2: 화면 그래프 탭용 자료(활성 릴리스의 사실 그래프). 읽기 전용, 새 사실을 만들지 않는다.

- 노드 = 종류(rdf:type)가 있는 개체, 연결 = 두 개체 사이의 관계 사실(Neo4j 내보내기·옵시디언 링크와 같은 기준)
- 작은 그래프는 전체를, 큰 그래프는 종류별 요약 + 고른 노드 주변 2단계만 보낸다
- 노드 상세 = 값·연결·근거 번호(근거 원문은 기존 근거 조회 API로 본다)
"""
from __future__ import annotations

from collections import Counter, deque

from rdflib import RDF, Literal, URIRef

from foundry.visual.obsidian import VaultModel, _local

FULL_LIMIT = 600        # 이 수 이하의 노드면 전체 그래프를 한 번에 보낸다
NEIGHBOR_LIMIT = 300    # 주변 펼치기 상한(넘으면 가까운 것부터 자르고 뺀 수를 알린다)
SEARCH_LIMIT = 20


def _edges(m: VaultModel) -> list[tuple[str, str, str]]:
    return sorted((s, p, o) for s, outs in m.out_edges.items() if s in m.types
                  for p, o in outs if o in m.types)


def _node(m: VaultModel, iri: str, degree: Counter) -> dict:
    return {"id": iri, "label": m.title[iri], "class": m.types[iri][0], "class_label": m.class_label(iri),
            "degree": degree[iri]}


def _edge(m: VaultModel, s: str, p: str, o: str) -> dict:
    return {"source": s, "target": o, "predicate": p, "label": m.pred_label(p)}


def _degree(edges) -> Counter:
    c = Counter()
    for s, _, o in edges:
        c[s] += 1
        c[o] += 1
    return c


def summary(m: VaultModel) -> dict:
    edges = _edges(m)
    degree = _degree(edges)
    classes = Counter(t[0] for t in m.types.values())
    out = {"nodes_total": len(m.types), "edges_total": len(edges),
           "classes": [{"class": c, "label": m.class_labels.get(c, _local(c)), "count": n}
                       for c, n in sorted(classes.items(), key=lambda x: (-x[1], x[0]))],
           "full": len(m.types) <= FULL_LIMIT}
    if out["full"]:
        out["nodes"] = [_node(m, i, degree) for i in sorted(m.types)]
        out["edges"] = [_edge(m, *e) for e in edges]
    else:  # 큰 그래프: 출발점 후보(생산 로트·일련번호 단위 먼저)
        out["suggestions"] = [{"id": i, "label": m.title[i], "class_label": m.class_label(i)}
                              for i in m.focus_entities()[:12]]
    return out


def neighborhood(m: VaultModel, focus: str, depth: int = 2) -> dict:
    if focus not in m.types:
        raise KeyError(focus)
    seen = {focus: 0}
    queue = deque([focus])
    omitted = 0
    while queue:
        cur = queue.popleft()
        if seen[cur] >= depth:
            continue
        nxt = sorted({o for _, o in m.out_edges.get(cur, []) if o in m.types} |
                     {s for _, s in m.in_edges.get(cur, []) if s in m.types})
        for n in nxt:
            if n in seen:
                continue
            if len(seen) >= NEIGHBOR_LIMIT:
                omitted += 1
                continue
            seen[n] = seen[cur] + 1
            queue.append(n)
    edges = [e for e in _edges(m) if e[0] in seen and e[2] in seen]
    degree = _degree(_edges(m))
    return {"focus": focus, "depth": depth, "omitted": omitted,
            "nodes": [_node(m, i, degree) | {"hop": seen[i]} for i in sorted(seen)],
            "edges": [_edge(m, *e) for e in edges]}


def search(m: VaultModel, text: str) -> list[dict]:
    q = text.strip().casefold()
    if not q:
        return []
    hits = [i for i in m.types if q in m.title[i].casefold() or q in i.casefold()]
    hits.sort(key=lambda i: (not m.title[i].casefold().endswith(q), len(m.title[i]), m.title[i]))
    return [{"id": i, "label": m.title[i], "class_label": m.class_label(i)} for i in hits[:SEARCH_LIMIT]]


def _value_label(m: VaultModel, p: str) -> str:
    """값 속성 이름: 어휘의 한글 이름(label_ko)이 있으면 그것, 없으면 속성 이름."""
    if p in m.pred_labels:
        return m.pred_labels[p]
    pdef = m.core.property_def(_local(p))
    return (pdef or {}).get("label_ko") or _local(p)


def node_detail(m: VaultModel, iri: str) -> dict:
    if iri not in m.types:
        raise KeyError(iri)
    subj = URIRef(iri)
    values, links = [], []
    for p, o in sorted(m.facts.predicate_objects(subj), key=lambda po: (str(po[0]), po[1].n3())):
        ids = m.ev.get((iri, str(p), o.n3()), [])
        if p == RDF.type:
            continue
        if isinstance(o, Literal):
            values.append({"predicate": str(p), "label": _value_label(m, str(p)), "value": str(o), "evidence_ids": ids})
        elif str(o) in m.types:
            links.append({"direction": "out", "predicate": str(p), "label": m.pred_label(str(p)), "node": str(o),
                          "node_label": m.title[str(o)], "evidence_ids": ids})
    for p, s in m.in_edges.get(iri, []):
        if s in m.types:
            links.append({"direction": "in", "predicate": p, "label": m.pred_label(p), "node": s,
                          "node_label": m.title[s], "evidence_ids": m.ev.get((s, p, subj.n3()), [])})
    return {"id": iri, "label": m.title[iri], "classes": [m.class_labels.get(c, _local(c)) for c in m.types[iri]],
            "values": values, "links": links, "evidence_ids": m.evidence_ids(iri)}
