"""R2a: 업종 패키지의 지식 문서 검색과 규칙 초안 미리보기(읽기 전용, 저장·승인 없음)."""
from __future__ import annotations

import csv
import io
import json

from foundry.domain.packages import CorePackage, IndustryPackage
from foundry.knowledge.retrieval import load_passages, search
from foundry.knowledge.rules import build_drafts


class KnowledgeUnavailable(ValueError):
    pass


def _conf(pkg: IndustryPackage) -> dict:
    conf = pkg.manifest.get("knowledge")
    if not conf:
        raise KnowledgeUnavailable("이 업종 패키지에는 지식 문서가 없어요")
    return conf


def knowledge_search(core: CorePackage, pkg: IndustryPackage, query: str) -> dict:
    conf = _conf(pkg)
    return search(core, load_passages(pkg.root / conf["dir"]), query, aliases=conf.get("aliases"),
                  package_id=pkg.package_id)


def rule_drafts(core: CorePackage, pkg: IndustryPackage, sample: str | None = None) -> dict:
    """오프라인 규칙 초안(고정 응답)을 엄격 JSON으로 검사하고, 인용을 확인하고, 실행 가능한 검사로 미리 컴파일한다.
    sample: 범위 열(예: 라인)이 이 데이터에 실제로 있는지 볼 샘플(기본: 패키지 기본 샘플)."""
    conf = _conf(pkg)
    fixture = json.loads((pkg.root / conf["rule_fixture"]).read_text(encoding="utf-8"))
    sample = sample or pkg.manifest["default_sample"]
    headers = {t: next(csv.reader(io.StringIO(p.read_text(encoding="utf-8-sig"))))
               for t, p in pkg.sample_paths(sample).items()}
    out = build_drafts(core, fixture["drafts"], load_passages(pkg.root / conf["dir"]), headers, conf.get("aliases"))
    return {"package": pkg.package_id, "sample": sample,
            "provider": {"name": "offline-fixture", "model": fixture.get("model"),
                         "prompt_version": fixture.get("prompt_version")}, **out}
