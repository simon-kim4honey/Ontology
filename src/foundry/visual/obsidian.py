"""V1: 릴리스 → 옵시디언 볼트(마크다운 노트 + JSON Canvas 추적 경로).

원칙
- 읽기 전용 변환이다. 해시 검증을 거친 릴리스 묶음(사실 그래프 + 근거)만 읽고, 새 사실을 만들지 않는다.
- 노트의 [[링크]]는 사실 그래프의 개체 간 관계(객체 속성 트리플)와 정확히 같다. 색인 노트(README)의 링크는
  탐색용이며 관계가 아니다(색인 노트에는 iri 머리말이 없다).
- 사실 한 줄마다 근거 ID를 붙이고, 노트 머리말에 그 개체의 근거 ID를 모두 적는다.
- 같은 릴리스는 같은 파일이 나온다(시각·난수 없음, 정렬 고정, zip 시각 고정).
- 원천 값은 마크다운·위키 링크·HTML로 해석되지 않게 이스케이프한다(값으로 가짜 링크를 만들 수 없다).
- 외부 호출이 없다.
"""
from __future__ import annotations

import hashlib
import io
import json
import zipfile
from collections import defaultdict
from urllib.parse import unquote

from rdflib import RDF, Graph, Literal, URIRef

from foundry.compiler.emit import vocab
from foundry.domain.packages import CorePackage

LOT_CLASS = "ProductionLot"
FOCUS_CLASSES = ("ProductionLot", "SerializedUnit")  # 공통 코어 클래스. 추적 경로 그림의 출발점(D2: 일련번호 단위)
MAX_TRACE_NODES = 60
MAX_TRACE_DEPTH = 4
FORBIDDEN_NAME_CHARS = set('*"\\/<>:|?#^[]')
MD_SPECIAL = set("\\`*_[]<>#|$%=~^&!{}")
MODE_TEXT = {"demo": "합성 데이터(데모)", "customer": "실제 데이터(고객)"}


def _h(s: str, n: int = 8) -> str:
    return hashlib.sha256(s.encode("utf-8")).hexdigest()[:n]


def md_text(value: str) -> str:
    """원천 값을 글자 그대로 보이게 한다: 줄바꿈 제거 + 마크다운·위키 링크·HTML 특수 문자 이스케이프."""
    out = []
    for ch in str(value):
        if ch in "\r\n\t" or ord(ch) < 32:
            out.append(" ")
        elif ch in MD_SPECIAL:
            out.append("\\" + ch)
        else:
            out.append(ch)
    return "".join(out)


def _safe_name(text: str) -> str:
    s = "".join("_" if ch in FORBIDDEN_NAME_CHARS or ord(ch) < 32 else ch for ch in text)
    return s.strip().strip(".").strip()[:80] or "_"


def _local(iri: str) -> str:
    return iri.rsplit("#", 1)[-1].rsplit("/", 1)[-1]


class VaultModel:
    """사실 그래프에서 노트·링크·추적 경로에 필요한 구조를 한 번 만든다."""

    def __init__(self, core: CorePackage, facts: Graph, evidence: list[dict], data_base: str,
                 extension: dict | None = None):
        self.core, self.facts, self.data_base = core, facts, data_base
        ns = vocab(core)
        self.lot_class = str(ns[LOT_CLASS])
        self.focus_classes = {str(ns[c]) for c in FOCUS_CLASSES}
        self.class_labels = {str(ns[c["name"]]): c["label_ko"] for c in core.terms["classes"]}
        # D2: 공통 관계는 코어의 한글 이름(label_ko)으로 보여 준다. IRI·속성 이름은 그대로다
        self.pred_labels: dict[str, str] = {str(ns[p["name"]]): p["label_ko"] for p in core.terms["object_properties"]
                                            if p.get("label_ko")}
        if extension:
            ens = extension["namespace"]
            self.class_labels.update({ens + c["name"]: c["label_ko"] for c in extension.get("classes", [])})
            for p in extension.get("object_properties", []) + extension.get("datatype_properties", []):
                self.pred_labels[ens + p["name"]] = f"{p['label_ko']}({p['name']})"
        self.ev = defaultdict(list)
        for e in evidence:
            self.ev[(e["subject"], e["predicate"], e["object"])].append(e["id"])
        for ids in self.ev.values():
            ids.sort()
        # 개체 = rdf:type이 있는 주어. 클래스가 여럿이면 정렬 첫 번째를 폴더로 쓴다
        self.types: dict[str, list[str]] = defaultdict(list)
        for s, o in facts.subject_objects(RDF.type):
            self.types[str(s)].append(str(o))
        for t in self.types.values():
            t.sort()
        self.title = {iri: self._title(iri) for iri in self.types}
        self.name = self._names()
        self.path = {iri: f"{_safe_name(self.class_label(iri))}/{self.name[iri]}.md" for iri in self.types}
        self.out_edges: dict[str, list[tuple[str, str]]] = defaultdict(list)
        self.in_edges: dict[str, list[tuple[str, str]]] = defaultdict(list)
        for s, p, o in facts:
            if p != RDF.type and isinstance(o, URIRef):
                self.out_edges[str(s)].append((str(p), str(o)))
                self.in_edges[str(o)].append((str(p), str(s)))
        for d in (self.out_edges, self.in_edges):
            for v in d.values():
                v.sort()

    # --- 이름 -------------------------------------------------------------------
    def class_label(self, iri: str) -> str:
        c = self.types[iri][0]
        return self.class_labels.get(c, _local(c))

    def pred_label(self, p: str) -> str:
        return self.pred_labels.get(p, _local(p))

    def key(self, iri: str) -> list[str]:
        """안정 IRI(기본/모드/프로젝트/키공간/표/키...)에서 키 구성요소를 꺼낸다."""
        if iri.startswith(self.data_base):
            parts = iri[len(self.data_base):].split("/")
            if len(parts) > 4:
                return [unquote(x) for x in parts[4:]]
        return [_h(iri)]

    def _title(self, iri: str) -> str:
        return f"{self.class_label(iri)} {' · '.join(self.key(iri))}"

    def _names(self) -> dict[str, str]:
        """노트 이름은 볼트 전체에서 유일해야 [[이름]] 링크가 한 노트를 가리킨다(대소문자 무시 파일 시스템 포함)."""
        base = {iri: _safe_name(t) for iri, t in self.title.items()}
        groups = defaultdict(list)
        for iri, n in base.items():
            groups[n.casefold()].append(iri)
        out = {}
        for iris in groups.values():
            for iri in iris:
                out[iri] = base[iri] if len(iris) == 1 else f"{base[iri]} ~{_h(iri)}"
        return out

    def link(self, iri: str) -> str:
        return f"[[{self.name[iri]}]]" if iri in self.name else md_text(iri)

    def evidence_ids(self, iri: str) -> list[str]:
        out = set()
        for p, o in self.facts.predicate_objects(URIRef(iri)):
            out.update(self.ev.get((iri, str(p), o.n3()), []))
        return sorted(out)

    # --- 추적 경로 ---------------------------------------------------------------
    def focus_entities(self) -> list[str]:
        return sorted((iri for iri, t in self.types.items() if self.focus_classes & set(t)),
                      key=lambda i: (self.types[i][0] != self.lot_class, self.name[i]))

    def trace(self, focus: str) -> dict:
        """출발 개체(생산 로트 또는 일련번호 단위)에서 관계를 따라간 추적 경로.

        - 출발점과 '이 개체를 가리키는' 쪽(공정 실행·검사·투입·불량 같은 기록)으로 들어간 노드는 양방향으로 넓힌다.
        - '이 개체가 가리키는' 쪽(품목·공장·설비·자재 로트 같은 참조 대상)으로 간 노드는 가리키는 방향으로만 넓힌다.
          참조 대상을 거꾸로 넓히면 같은 공장의 다른 로트 같은 형제 기록이 섞이기 때문이다.
        - 생산 로트는 기록의 중심이라 어디서 닿든 양방향으로 넓히되, 그림에는 로트를 하나만 둔다(다른 로트는 빼기).
        - 출발 클래스와 같은 개체가 출발점이 아닌 노드를 가리키면 따라가지 않는다(같은 로트의 다른 일련번호 같은 형제).
        - 깊이·노드 수 상한을 넘으면 잘린 수를 알려 준다.
        """
        if focus not in self.types or not self.focus_classes & set(self.types[focus]):
            raise KeyError(focus)
        focus_class = self.types[focus][0]
        lots = 1 if self.lot_class in self.types[focus] else 0
        depth, mode = {focus: 0}, {focus: "both"}
        frontier, order = [focus], [focus]
        skipped: set[str] = set()
        while frontier:
            nxt = []
            for n in frontier:
                if depth[n] >= MAX_TRACE_DEPTH:
                    continue
                steps = [(o, "ref") for _, o in self.out_edges.get(n, [])]
                if mode[n] == "both":
                    steps += [(s, "both") for _, s in self.in_edges.get(n, [])
                              if n == focus or s not in self.types or focus_class not in self.types[s]]
                for m, how in steps:
                    if m in depth or m not in self.types:
                        continue
                    is_lot = self.lot_class in self.types[m]
                    if is_lot and lots:
                        continue
                    if len(order) >= MAX_TRACE_NODES:
                        skipped.add(m)
                        continue
                    if is_lot:
                        lots, how = 1, "both"
                    depth[m], mode[m] = depth[n] + 1, how
                    order.append(m)
                    nxt.append(m)
            frontier = sorted(nxt, key=lambda i: self.name[i])
        cols = defaultdict(list)
        for n in order:
            cols[depth[n]].append(n)
        nodes = []
        for d, members in sorted(cols.items()):
            members.sort(key=lambda i: (self.class_label(i), self.name[i]))
            top = -(len(members) - 1) * 55
            for i, n in enumerate(members):
                nodes.append({"id": "n-" + _h(n, 12), "iri": n, "title": self.title[n], "class_label": self.class_label(n),
                              "note": self.path[n], "depth": d, "x": d * 420, "y": top + i * 110,
                              "evidence_ids": self.evidence_ids(n)})
        included = set(order)
        edges = []
        for s in sorted(included):
            for p, o in self.out_edges.get(s, []):
                if o in included:
                    ids = self.ev.get((s, p, URIRef(o).n3()), [])
                    edges.append({"id": "e-" + _h(f"{s} {p} {o}", 12), "from": "n-" + _h(s, 12),
                                  "to": "n-" + _h(o, 12), "label": self.pred_label(p), "predicate": p,
                                  "evidence_ids": ids})
        edges.sort(key=lambda e: e["id"])
        return {"focus": focus, "title": self.title[focus], "nodes": nodes, "edges": edges,
                "omitted": len(skipped)}


# --- 노트 ------------------------------------------------------------------------
def _front_matter(fields: dict) -> str:
    lines = ["---"] + [f"{k}: {json.dumps(v, ensure_ascii=False)}" for k, v in fields.items()] + ["---", ""]
    return "\n".join(lines)


def entity_note(m: VaultModel, iri: str, release: str, mode: str) -> str:
    subj = URIRef(iri)
    values, relations = [], []
    for p, o in sorted(m.facts.predicate_objects(subj), key=lambda po: (str(po[0]), po[1].n3())):
        ids = m.ev.get((iri, str(p), o.n3()), [])
        ev = ", ".join(ids) if ids else "근거 없음"
        if p == RDF.type:
            values.append(f"| 종류 | {md_text(m.class_labels.get(str(o), _local(str(o))))} | {ev} |")
        elif isinstance(o, Literal):
            values.append(f"| {md_text(m.pred_label(str(p)))} | {md_text(str(o))} | {ev} |")
        else:
            relations.append(f"- {md_text(m.pred_label(str(p)))} → {m.link(str(o))} · 근거 {ev}")
    head = _front_matter({"iri": iri, "class": [_local(t) for t in m.types[iri]], "release": release,
                          "data": mode, "evidence_ids": m.evidence_ids(iri)})
    body = [f"# {md_text(m.title[iri])}", "", f"> {MODE_TEXT.get(mode, md_text(mode))} · 릴리스 {md_text(release)}", "",
            "## 값", "", "| 속성 | 값 | 근거 |", "| --- | --- | --- |", *values, ""]
    body += ["## 관계", ""] + (relations or ["- 이 개체가 가리키는 관계가 없어요."]) + [""]
    body += ["이 개체를 가리키는 기록은 옵시디언의 백링크 패널에서 볼 수 있어요.", ""]
    return head + "\n".join(body)


def readme(m: VaultModel, release: str, mode: str, canvases: dict[str, str]) -> str:
    by_class = defaultdict(list)
    for iri in m.types:
        by_class[m.class_label(iri)].append(iri)
    lines = [f"# 온톨로지 파운드리 내보내기 · 릴리스 {md_text(release)}", "",
             (f"> {MODE_TEXT.get(mode, md_text(mode))}. 이 볼트는 검증된 릴리스의 사실만 담아요. "
              "노트의 관계 링크는 사실 그래프와 같고, 사실마다 근거 번호가 붙어 있어요."), "",
             "## 개체 수", "", "| 종류 | 수 |", "| --- | --- |"]
    lines += [f"| {md_text(c)} | {len(v)} |" for c, v in sorted(by_class.items())]
    lines += ["", "## 추적 경로 그림", ""]
    lines += [f"- [[{path}|{md_text(title)}]]" for path, title in sorted(canvases.items())] or ["- 없음"]
    for c, iris in sorted(by_class.items()):
        lines += ["", f"## {md_text(c)}", ""] + [f"- {m.link(i)}" for i in sorted(iris, key=lambda i: m.name[i])]
    return "\n".join(lines) + "\n"


def canvas(m: VaultModel, tr: dict) -> dict:
    """JSON Canvas 1.0(https://jsoncanvas.org). 노드는 노트 파일을 가리켜 클릭하면 노트가 열린다."""
    nodes = [{"id": n["id"], "type": "file", "file": n["note"], "x": n["x"], "y": n["y"], "width": 300,
              "height": 80, **({"color": "4"} if n["depth"] == 0 else {})} for n in tr["nodes"]]
    if tr["omitted"]:
        y = max(n["y"] for n in tr["nodes"]) + 140
        nodes.append({"id": "n-omitted", "type": "text", "x": 0, "y": y, "width": 300, "height": 80,
                      "text": f"관계가 많아 {tr['omitted']}개는 그림에서 뺐어요. 노트에서 확인하세요."})
    edges = [{"id": e["id"], "fromNode": e["from"], "toNode": e["to"], "toEnd": "arrow", "label": e["label"]}
             for e in tr["edges"]]
    return {"nodes": nodes, "edges": edges}


def build_vault(m: VaultModel, release: str, mode: str) -> dict[str, bytes]:
    files: dict[str, bytes] = {}
    for iri in sorted(m.types):
        files[m.path[iri]] = entity_note(m, iri, release, mode).encode("utf-8")
    canvases = {}
    for focus in m.focus_entities():
        tr = m.trace(focus)
        path = f"추적 경로/{m.name[focus]}.canvas"
        files[path] = (json.dumps(canvas(m, tr), ensure_ascii=False, indent=2, sort_keys=True) + "\n").encode("utf-8")
        canvases[path] = tr["title"]
    files["README.md"] = readme(m, release, mode, canvases).encode("utf-8")
    if len({p.casefold() for p in files}) != len(files):
        raise ValueError("볼트 파일 경로가 대소문자만 다르게 겹침")
    return files


def vault_zip(files: dict[str, bytes], root: str) -> bytes:
    """같은 입력이면 같은 바이트: 경로 정렬, 시각·권한 고정."""
    buf = io.BytesIO()
    with zipfile.ZipFile(buf, "w", zipfile.ZIP_DEFLATED) as z:
        for path in sorted(files):
            info = zipfile.ZipInfo(f"{root}/{path}", date_time=(1980, 1, 1, 0, 0, 0))
            info.compress_type = zipfile.ZIP_DEFLATED
            info.external_attr = 0o644 << 16
            info.flag_bits |= 0x800  # UTF-8 파일 이름
            z.writestr(info, files[path])
    return buf.getvalue()


def model_from_view(core: CorePackage, view: dict, data_base: str) -> VaultModel:
    return VaultModel(core, view["graphs"]["facts.ttl"], view["evidence"], data_base, view.get("extension"))
