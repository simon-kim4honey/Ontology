from __future__ import annotations

from pathlib import Path


def _find_root() -> Path:
    here = Path(__file__).resolve()
    for parent in here.parents:
        if (parent / "packages" / "manufacturing-core").is_dir() and (parent / "schemas").is_dir():
            return parent
    raise RuntimeError("저장소 루트(packages/, schemas/)를 찾을 수 없습니다")


REPO_ROOT = _find_root()
SCHEMA_DIR = REPO_ROOT / "schemas"
PACKAGES_DIR = REPO_ROOT / "packages"
