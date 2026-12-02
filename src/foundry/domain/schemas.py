"""저장소 JSON 스키마 검증 도우미."""
from __future__ import annotations

import json
from functools import lru_cache

from jsonschema import Draft202012Validator

from foundry.domain.paths import SCHEMA_DIR


@lru_cache(maxsize=None)
def validator(name: str) -> Draft202012Validator:
    schema = json.loads((SCHEMA_DIR / name).read_text(encoding="utf-8"))
    Draft202012Validator.check_schema(schema)
    return Draft202012Validator(schema)


def schema_errors(instance: object, name: str) -> list[str]:
    errors = sorted(validator(name).iter_errors(instance), key=lambda e: list(map(str, e.path)))
    return [f"{'/'.join(map(str, e.path)) or '<root>'}: {e.message}" for e in errors]
