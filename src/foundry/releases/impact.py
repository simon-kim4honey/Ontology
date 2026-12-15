"""릴리스 영향 분석(docs/IMPLEMENTATION.md §5).

두 가지를 구분해 보고한다.
- mapping_impact: 같은 원천 데이터(새 릴리스의 원천)에 이전 매핑·확장과 새 매핑·확장을 각각 적용한 질문 행의 추가·삭제.
- vs_previous: 비교 대상 릴리스(보통 활성 릴리스) 대비 전체 결과 변화. 원천이 다르면 input_changed로 명시한다.
질의 정의 변경은 숨기지 않고 query_contract_changed로 표시한다. 질문 입력은 두 그래프의 로트와 확인 범위
경계에서 계약의 입력 타입에 맞춰 도출한다(기대값을 생성하지 않는다).
"""
from __future__ import annotations

import json
from pathlib import Path

from rdflib import Graph

from foundry.compiler.emit import vocab
from foundry.domain.model import Project, SourceInput
from foundry.domain.packages import CorePackage
from foundry.pipeline import run_pipeline
from foundry.questions.runner import QuestionRunner
from foundry.releases.bundle import canonical_nt, load_bundle


def load_view(run_dir: Path) -> dict:
    """해시 검증을 거친 릴리스 묶음 + 영향 분석 재현용 매핑·확장·원천."""
    b = load_bundle(run_dir)

    def opt(name: str):
        p = run_dir / name
        return json.loads(p.read_text(encoding="utf-8")) if p.exists() else None

    sources = [SourceInput(s["logical_table"], (run_dir / "sources" / f"{s['asset_id']}.csv").read_bytes(),
                           s["origin"], s["key_namespace"]) for s in b["manifest"]["sources"]]
    return {**b, "dir": run_dir, "coverage": opt("coverage.json"), "mapping": opt("mapping.json"),
            "quality": opt("quality.json"),
            "extension": opt("extension.json"), "source_inputs": sources}


def _quality_diff(new: dict | None, old: dict | None) -> dict | None:
    """M1: 품질 점수 변화. 점수 기준(배점·기준선)이 바뀌었으면 숨기지 않고 표시한다."""
    if new is None or old is None:
        return None
    return {"score": new["score"], "previous": old["score"], "delta": round(new["score"] - old["score"], 1),
            "config_changed": new["config_sha256"] != old["config_sha256"]}


def source_tables(view: dict) -> set[str]:
    return {s["logical_table"] for s in view["manifest"]["sources"]}


def _material_lots(core: CorePackage, facts: Graph) -> set[tuple[str, str]]:
    ns = vocab(core)
    out = set()
    for ml, ml_id in facts.subject_objects(ns.materialLotId):
        material_id = facts.value(facts.value(ml, ns.ofMaterial), ns.materialId)
        if material_id is not None:
            out.add((str(material_id), str(ml_id)))
    return out


def _lots(core: CorePackage, facts: Graph) -> set[tuple[str, str]]:
    ns = vocab(core)
    out = set()
    for lot, lot_id in facts.subject_objects(ns.lotId):
        site = facts.value(lot, ns.atSite)
        site_id = facts.value(site, ns.siteId) if site is not None else None
        if site_id is not None:
            out.add((str(site_id), str(lot_id)))
    return out


def question_cases(core: CorePackage, graphs: list[Graph], coverages: list[dict | None]) -> list[tuple[str, dict]]:
    lots = sorted(set().union(*(_lots(core, g) for g in graphs)))
    material_lots = sorted(set().union(*(_material_lots(core, g) for g in graphs)))
    bounds = sorted({c[k] for c in coverages if c for k in ("coverage_confirmed_from", "coverage_confirmed_until")})
    cases = []
    for qid in sorted(core.questions):
        names = sorted(i["name"] for i in core.questions[qid]["inputs"])
        if names == ["lot_id", "site_id"]:
            cases += [(qid, {"site_id": s, "lot_id": lot}) for s, lot in lots]
        elif names == ["material_id", "material_lot_id"]:
            cases += [(qid, {"material_id": m, "material_lot_id": ml}) for m, ml in material_lots]
        elif names == ["as_of"]:
            is_date = core.questions[qid]["inputs"][0]["type"] == "date"  # D3: 날짜 입력은 경계 시각의 날짜 부분
            cases += [(qid, {"as_of": bd[:10] if is_date else bd}) for bd in bounds]
        elif not names:  # 입력 없는 질문(예: 재고 부족 목록)
            cases.append((qid, {}))
    return cases


def _answers(core: CorePackage, facts: Graph, coverage: dict | None, cases, tables: set[str]) -> list[dict]:
    runner = QuestionRunner(core, facts, [], None, coverage, tables=tables)
    return [runner.run(qid, params) for qid, params in cases]


def _row_key(core: CorePackage, qid: str, row: dict) -> tuple:
    return tuple(row[c["name"]] for c in core.questions[qid]["returns"]["columns"])


def _diff_answers(core: CorePackage, cases, before: list[dict], after: list[dict]) -> list[dict]:
    out = []
    for (qid, params), b, a in zip(cases, before, after):
        bk = {_row_key(core, qid, r): r for r in b["rows"]}
        ak = {_row_key(core, qid, r): r for r in a["rows"]}
        added = [ak[k] for k in sorted(set(ak) - set(bk), key=str)]
        removed = [bk[k] for k in sorted(set(bk) - set(ak), key=str)]
        out.append({"question_id": qid, "inputs": params, "status_before": b["status"], "status_after": a["status"],
                    "added_rows": added, "removed_rows": removed,
                    "changed": bool(added or removed or a["status"] != b["status"])})
    return out


def _graph_diff(a: Graph | None, b: Graph | None) -> dict:
    la = set(canonical_nt(a).decode().splitlines()) if a is not None else set()
    lb = set(canonical_nt(b).decode().splitlines()) if b is not None else set()
    return {"added": len(lb - la), "removed": len(la - lb)}


def _source_key(manifest: dict) -> list:
    return sorted([s["logical_table"], s["key_namespace"], s["sha256"]] for s in manifest["sources"])


def compare(core: CorePackage, new: dict, old: dict | None, data_base: str, against_id: str | None = None) -> dict:
    new_facts = new["graphs"]["facts.ttl"]
    if old is None:
        return {"against": None, "note": "비교 대상 릴리스 없음(첫 활성화)"}
    old_facts = old["graphs"]["facts.ttl"]
    nm, om = new["manifest"], old["manifest"]
    cases = question_cases(core, [new_facts, old_facts], [new["coverage"], old["coverage"]])
    new_ans = _answers(core, new_facts, new["coverage"], cases, source_tables(new))
    input_changed = _source_key(nm) != _source_key(om)
    result = {
        "against": against_id or om["run_id"],
        "input_changed": input_changed,
        "query_contract_changed": nm["query_contract"] != om["query_contract"],
        "mapping_changed": nm["mapping"]["sha256"] != om["mapping"]["sha256"],
        "extension_changed": (nm.get("extension") or {}).get("sha256") != (om.get("extension") or {}).get("sha256"),
        "graphs": {n: _graph_diff(old["graphs"].get(n), new["graphs"].get(n))
                   for n in ("ontology.ttl", "shapes.ttl", "facts.ttl")},
        "cases": len(cases),
        "quality": _quality_diff(new.get("quality"), old.get("quality")),
        "vs_previous": [d for d in _diff_answers(core, cases, _answers(core, old_facts, old["coverage"], cases, source_tables(old)),
                                                 new_ans) if d["changed"]],
    }
    result["mapping_impact"] = _mapping_impact(core, new, old, cases, new_ans, data_base)
    return result


def _mapping_impact(core, new, old, cases, new_ans, data_base) -> dict:
    """새 릴리스의 원천에 이전 매핑·확장을 다시 적용해 같은 데이터 위에서 매핑 차이만 분리한다."""
    if old["mapping"] is None:
        return {"comparable": False, "reason": "이전 릴리스에 매핑 기록 없음"}
    p = new["manifest"]["project"]
    rerun = run_pipeline(Project(p["id"], p["mode"]), new["source_inputs"], old["mapping"], core,
                         data_base=data_base, extension=old["extension"])
    if rerun.compiled.facts is None or rerun.status != "validated":
        return {"comparable": False, "reason": "이전 매핑을 새 원천에 적용할 수 없음",
                "issues": sorted({i.code for i in rerun.issues})}
    before = _answers(core, rerun.compiled.facts, new["coverage"], cases, source_tables(new))
    return {"comparable": True,
            "changes": [d for d in _diff_answers(core, cases, before, new_ans) if d["changed"]]}
