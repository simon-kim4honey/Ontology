"""후보 제공자 경계(docs/IMPLEMENTATION.md §6). 모델 SDK와 분리한다.

요청에는 허용된 헤더·통계·비식별 근거만 담는다. 원본 행 값은 보내지 않는다.
제공자의 응답은 신뢰하지 않는 JSON 데이터이며 `parse_batch`로 엄격 검증한 뒤에만 후보가 된다.
"""
from __future__ import annotations

import hashlib
from dataclasses import dataclass
from typing import Protocol

from foundry.domain.packages import CorePackage
from foundry.ingest.csv_input import ParsedTable
from foundry.mapping.candidates import SCHEMA_VERSION, CandidateBatch, CandidateError, parse_batch

REQUEST_SCHEMA_VERSION = "1"
MAX_ATTEMPTS = 2  # 실패·스키마 오류 시 최대 한 번 재시도


class ProposalProvider(Protocol):
    name: str
    model: str
    prompt_version: str

    def propose(self, request: dict) -> object:
        """원시 JSON 후보 묶음을 돌려준다. 예외 또는 스키마 위반은 재시도 후 수동 검토로 넘어간다."""


def header_evidence_id(asset_id: str, header: str) -> str:
    return "ev-h-" + hashlib.sha256(f"{asset_id}\0{header}".encode("utf-8")).hexdigest()[:16]


def build_request(core: CorePackage, mode: str, assets: list[ParsedTable]) -> tuple[dict, list[dict]]:
    """(요청, 제공된 근거 목록). 근거는 열 단위(헤더·통계) 근거이며 레코드 값을 담지 않는다."""
    evidence: list[dict] = []
    req_assets = []
    for a in sorted(assets, key=lambda x: (x.logical_table, x.asset_id)):
        cols = []
        for h in a.headers:
            values = [r[h] for r in a.records]
            non_empty = [v for v in values if v != ""]
            eid = header_evidence_id(a.asset_id, h)
            evidence.append({"id": eid, "asset_id": a.asset_id, "content_sha256": a.sha256,
                             "locator": {"columns": [h]}, "basis": "source_observed"})
            cols.append({"header": h, "evidence_id": eid, "non_empty": len(non_empty),
                         "distinct": len(set(non_empty)), "max_length": max((len(v) for v in non_empty), default=0)})
        req_assets.append({"asset_id": a.asset_id, "logical_table": a.logical_table,
                           "key_namespace": a.key_namespace, "rows": len(a.records), "columns": cols})
    request = {
        "schema_version": REQUEST_SCHEMA_VERSION,
        "response_schema_version": SCHEMA_VERSION,
        "project_mode": mode,
        "contract": {t["name"]: [f["name"] for f in t["fields"]] for t in core.constraints["tables"]},
        "vocabulary": {
            "classes": sorted(c["name"] for c in core.terms["classes"]),
            "properties": sorted(p["name"] for p in core.terms["object_properties"] + core.terms["datatype_properties"]),
        },
        "assets": req_assets,
    }
    return request, evidence


@dataclass
class ProviderOutcome:
    batch: CandidateBatch | None
    attempts: int
    errors: list[str]

    @property
    def needs_manual_review(self) -> bool:
        return self.batch is None


def request_candidates(provider: ProposalProvider, request: dict) -> ProviderOutcome:
    errors: list[str] = []
    for attempt in range(1, MAX_ATTEMPTS + 1):
        try:
            raw = provider.propose(request)
        except Exception as e:  # noqa: BLE001 - 제공자 실패는 보류로 전환
            errors.append(f"attempt {attempt}: provider_error {type(e).__name__}")
            continue
        try:
            return ProviderOutcome(parse_batch(raw), attempt, errors)
        except CandidateError as e:
            errors.append(f"attempt {attempt}: schema_error {e.errors[:5]}")
    return ProviderOutcome(None, MAX_ATTEMPTS, errors)
