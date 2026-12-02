import json
from pathlib import Path

import pytest

ROOT = Path(__file__).resolve().parents[1]
CORE = ROOT / "packages" / "manufacturing-core"
APPAREL = ROOT / "packages" / "apparel-demo"
SCHEMAS = ROOT / "schemas"
EXPECTED = ROOT / "tests" / "fixtures" / "apparel_t0" / "expected"


def load_json(path: Path):
    with path.open(encoding="utf-8") as f:
        return json.load(f)


@pytest.fixture(scope="session")
def constraints():
    return load_json(CORE / "constraints.json")


@pytest.fixture(scope="session")
def terms():
    return load_json(CORE / "terms.json")


@pytest.fixture(scope="session")
def apparel_manifest():
    return load_json(APPAREL / "manifest.json")
