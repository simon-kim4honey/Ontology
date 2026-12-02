"""안정 IRI 규칙: 기본 IRI/모드/프로젝트/키공간/표/복합키 구성요소(각각 퍼센트 인코딩)."""
from __future__ import annotations

from urllib.parse import quote

from rdflib import URIRef


def segment(value: str) -> str:
    enc = quote(value, safe="")
    if enc in (".", ".."):
        enc = enc.replace(".", "%2E")
    return enc


def entity_iri(base: str, mode: str, project_id: str, key_namespace: str, table: str, key: list[str]) -> URIRef:
    if not base.endswith("/"):
        raise ValueError("data base IRI must end with '/'")
    parts = [mode, project_id, key_namespace, table, *key]
    if any(p == "" for p in parts):
        raise ValueError("empty IRI component")
    return URIRef(base + "/".join(segment(p) for p in parts))
