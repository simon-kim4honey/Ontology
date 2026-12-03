"""OfflineFixtureProvider: 저장소의 고정 후보 파일을 돌려주는 기본 제공자. 네트워크·키 없음.

픽스처의 `${asset:<table>}`·`${evidence:<table>:<header>}` 자리표시자는 요청에 실제로 실린
자산 ID·근거 ID로만 치환한다(요청에 없으면 그대로 남아 검증에서 거절된다).
"""
from __future__ import annotations

import json
import re
from pathlib import Path

_PLACEHOLDER = re.compile(r"^\$\{(asset|evidence):([^}]*)\}$")


class OfflineFixtureProvider:
    name = "offline-fixture"
    external = False

    def __init__(self, fixture_path: Path):
        self.fixture = json.loads(Path(fixture_path).read_text(encoding="utf-8"))
        self.model = self.fixture.get("model", "none")
        self.prompt_version = self.fixture.get("prompt_version", "fixture")

    def propose(self, request: dict) -> object:
        assets = {a["logical_table"]: a for a in request["assets"]}

        def resolve(value):
            if isinstance(value, dict):
                return {k: resolve(v) for k, v in value.items()}
            if isinstance(value, list):
                return [resolve(v) for v in value]
            if isinstance(value, str):
                m = _PLACEHOLDER.match(value)
                if m:
                    kind, arg = m.groups()
                    if kind == "asset" and arg in assets:
                        return assets[arg]["asset_id"]
                    if kind == "evidence":
                        table, _, header = arg.partition(":")
                        for c in assets.get(table, {}).get("columns", []):
                            if c["header"] == header:
                                return c["evidence_id"]
            return value

        return resolve(self.fixture["response"])
