"""R2a: 지식 문서 근거 검색(그래프 안내 검색). 외부 호출·임베딩 없이 결정론적으로 동작한다.

- 문서는 '## 절' 단위로 나눈다. 절 ID = '<파일>#s<번호>'(제목의 앞 번호), 줄 범위와 문서 해시를 남긴다.
- 어휘 그래프: 입력 계약의 표마다 이름(영문)과 한글 이름(클래스·연결 속성의 label_ko)을 두고,
  외래 키로 이어진 표를 이웃으로 본다. 질문에 나온 표(직접)와 그 이웃(한 걸음)을 함께 찾는다.
- 점수 = 2 × 직접 표 이름 등장 수 + 1 × 이웃 표 이름 등장 수 + 1 × 질문 낱말 등장 수. 같으면 문서·절 순서.
"""
from __future__ import annotations

import hashlib
import re
from dataclasses import dataclass
from pathlib import Path

from foundry.domain.packages import CorePackage

_HEAD = re.compile(r"^##\s+(\d+)\.?\s*(.*)$")
_WORD = re.compile(r"[0-9A-Za-z가-힣]{2,}")


@dataclass(frozen=True)
class Passage:
    id: str
    doc: str
    title: str
    text: str
    lines: tuple[int, int]
    doc_sha256: str


def load_passages(folder: Path) -> list[Passage]:
    out = []
    for path in sorted(folder.glob("*.md")):
        raw = path.read_bytes()
        sha = hashlib.sha256(raw).hexdigest()
        lines = raw.decode("utf-8").splitlines()
        cur, start, body = None, 0, []

        def flush(end):
            if cur is not None:
                out.append(Passage(f"{path.name}#s{cur[0]}", path.name, cur[1], "\n".join(body).strip(),
                                   (start, end), sha))

        for i, line in enumerate(lines, start=1):
            m = _HEAD.match(line)
            if m:
                flush(i - 1)
                cur, start, body = (m.group(1), m.group(2).strip()), i, []
            elif cur is not None:
                body.append(line)
        flush(len(lines))
    return out


def table_labels(core: CorePackage, aliases: dict[str, list[str]] | None = None) -> dict[str, list[str]]:
    """표 → 찾을 이름들(한글 이름 우선, 패키지 용어 사전 별칭, 표 이름). 클래스로 묶인 표는 클래스 label_ko,
    연결 표는 속성 label_ko. 별칭은 업종 패키지의 문서 용어이며 공통 어휘를 바꾸지 않는다."""
    cls = {c["name"]: c.get("label_ko") for c in core.terms["classes"]}
    props = {p["name"]: p.get("label_ko") for p in core.terms["object_properties"]}
    out = {}
    for t in core.constraints["tables"]:
        names = []
        b = core.binding(t["name"])
        if b and b.get("class") and cls.get(b["class"]):
            names.append(cls[b["class"]])
        link = next((x for x in core.bindings.get("links", []) if x["table"] == t["name"]), None)
        if link and props.get(link["property"]):
            names.append(props[link["property"]])
        names += (aliases or {}).get(t["name"], [])
        names.append(t["name"])
        out[t["name"]] = list(dict.fromkeys(n for n in names if n))
    return out


def neighbors(core: CorePackage) -> dict[str, set[str]]:
    nb: dict[str, set[str]] = {t["name"]: set() for t in core.constraints["tables"]}
    for t in core.constraints["tables"]:
        for fk in t["foreign_keys"]:
            nb[t["name"]].add(fk["ref_table"])
            nb.setdefault(fk["ref_table"], set()).add(t["name"])
    for link in core.bindings.get("links", []):
        nb.setdefault(link["table"], set()).update({link["subject_table"], link["object_table"]})
    return nb


def _count(text: str, term: str) -> int:
    return text.count(term) if term else 0


def search(core: CorePackage, passages: list[Passage], query: str, tables: list[str] | None = None,
           limit: int = 5, aliases: dict[str, list[str]] | None = None, package_id: str | None = None) -> dict:
    """package_id: 다른 업종 패키지의 표는 넓혀 찾지 않는다(공통 표 + 이 패키지 표만)."""
    labels = table_labels(core, aliases)
    mine = lambda t: core.owner.get(t) in (None, package_id)  # noqa: E731
    labels = {t: n for t, n in labels.items() if mine(t)}
    nb = {t: {x for x in v if mine(x)} for t, v in neighbors(core).items() if mine(t)}
    direct = set(tables or []) | {t for t, names in labels.items() if any(n in query for n in names if len(n) >= 2)}
    near = set().union(*(nb.get(t, set()) for t in direct)) - direct if direct else set()
    words = [w for w in dict.fromkeys(_WORD.findall(query)) if not any(w in n or n in w for t in direct for n in labels[t])]
    hits = []
    for order, p in enumerate(passages):
        text = f"{p.title}\n{p.text}"
        d = {t: sum(_count(text, n) for n in labels[t] if len(n) >= 2) for t in sorted(direct)}
        n = {t: sum(_count(text, x) for x in labels[t] if len(x) >= 2) for t in sorted(near)}
        w = {x: _count(text, x) for x in words}
        score = 2 * sum(d.values()) + sum(n.values()) + sum(w.values())
        if score:
            hits.append({"id": p.id, "doc": p.doc, "title": p.title, "text": p.text, "lines": list(p.lines),
                         "doc_sha256": p.doc_sha256, "score": score,
                         "matched": {"tables": [t for t, c in d.items() if c], "neighbors": [t for t, c in n.items() if c],
                                     "words": [x for x, c in w.items() if c]}, "_order": order})
    hits.sort(key=lambda h: (-h["score"], h["_order"]))
    for h in hits:
        h.pop("_order")
    return {"query": query, "tables": sorted(direct), "expanded": sorted(near), "results": hits[:limit]}
