"""출처 검증: 모든 사실 트리플(rdf:type 포함)이 원천 레코드와 매핑 버전으로 추적되는가."""
from __future__ import annotations

from rdflib import Graph
from rdflib.util import from_n3

from foundry.domain.model import Issue
from foundry.ingest.csv_input import ParsedTable


def check_provenance(facts: Graph, evidence: list[dict], assets: list[ParsedTable], mapping: dict) -> list[Issue]:
    issues: list[Issue] = []
    by_asset = {a.asset_id: a for a in assets}
    covered = set()
    ids = set()
    for e in evidence:
        if e["id"] in ids:
            issues.append(Issue("provenance", "EVIDENCE_ID_DUPLICATE", e["id"]))
        ids.add(e["id"])
        triple = (from_n3(f"<{e['subject']}>"), from_n3(f"<{e['predicate']}>"), from_n3(e["object"]))
        a = by_asset.get(e["asset_id"])
        if a is None or a.sha256 != e["content_sha256"]:
            issues.append(Issue("provenance", "EVIDENCE_ASSET_MISMATCH", e["id"], asset_id=e["asset_id"]))
        elif not 1 <= e["locator"]["record_index"] <= len(a.records):
            issues.append(Issue("provenance", "EVIDENCE_LOCATOR_INVALID", e["id"], asset_id=e["asset_id"],
                                record_index=e["locator"]["record_index"]))
        if e["mapping"] != {"id": mapping["mapping_id"], "version": mapping["version"]}:
            issues.append(Issue("provenance", "EVIDENCE_MAPPING_MISMATCH", e["id"]))
        if triple not in facts:
            issues.append(Issue("provenance", "EVIDENCE_DANGLING", f"{e['id']}: 그래프에 없는 트리플"))
        covered.add(triple)
    for t in facts:
        if t not in covered:
            issues.append(Issue("provenance", "FACT_WITHOUT_EVIDENCE", f"{t[0].n3()} {t[1].n3()} {t[2].n3()}"))
    return sorted(issues, key=Issue.sort_key)
