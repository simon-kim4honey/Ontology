"""도메인 공통 자료형. 모델 SDK·HTTP와 무관하다."""
from __future__ import annotations

from dataclasses import asdict, dataclass
from typing import Literal

LAYERS = ("input", "approval", "shacl", "provenance", "query")
ProjectMode = Literal["demo", "customer"]
Origin = Literal["synthetic", "observed"]
ALLOWED_ORIGIN: dict[str, str] = {"demo": "synthetic", "customer": "observed"}


@dataclass(frozen=True)
class Issue:
    """검증 층별 문제. 원천 위치(asset_id, record_index, column)를 가능한 한 남긴다."""

    layer: str
    code: str
    message: str
    table: str | None = None
    asset_id: str | None = None
    record_index: int | None = None
    column: str | None = None

    def __post_init__(self) -> None:
        if self.layer not in LAYERS:
            raise ValueError(f"unknown layer {self.layer}")

    def to_dict(self) -> dict:
        return {k: v for k, v in asdict(self).items() if v is not None}

    def sort_key(self) -> tuple:
        return (LAYERS.index(self.layer), self.code, self.table or "", self.asset_id or "",
                self.record_index or 0, self.column or "", self.message)


@dataclass(frozen=True)
class Project:
    project_id: str
    mode: ProjectMode

    def __post_init__(self) -> None:
        if self.mode not in ALLOWED_ORIGIN:
            raise ValueError(f"unknown project mode {self.mode}")


@dataclass(frozen=True)
class SourceInput:
    logical_table: str
    data: bytes
    origin: Origin
    key_namespace: str
