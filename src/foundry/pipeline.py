"""오프라인 관통 경로: 스냅샷 → 컴파일 → SHACL → 출처 → 질의 회귀 → 산출물."""
from __future__ import annotations

import hashlib
import json
from dataclasses import dataclass
from pathlib import Path

from foundry import __version__
from foundry.compiler.compile import CompileOutput, compile_snapshot
from foundry.domain.model import LAYERS, Issue, Project, SourceInput
from foundry.domain.packages import CorePackage
from foundry.quality.score import score_release
from foundry.questions.runner import QuestionRunner
from foundry.releases.bundle import dumps, write_bundle
from foundry.validation.provenance import check_provenance
from foundry.validation.regression import replay_metrics, run_regression
from foundry.validation.shacl import shacl_validate

DEFAULT_DATA_BASE = "https://example.org/ontology-foundry/data/"


@dataclass
class RunResult:
    run_id: str
    status: str  # validated | blocked | failed
    compiled: CompileOutput
    issues: list[Issue]
    validation: dict
    question_results: list[dict]
    input_hash: str
    quality: dict | None = None  # M1: 검증 통과 릴리스만

    def layer_issues(self, layer: str) -> list[Issue]:
        return [i for i in self.issues if i.layer == layer]


def _input_hash(project: Project, sources: list[SourceInput], mapping: dict, core: CorePackage,
                extra_packages: list[dict], data_base: str, extension: dict | None = None) -> str:
    payload = {
        "project": [project.project_id, project.mode], "data_base": data_base, "compiler": __version__,
        "sources": sorted([s.logical_table, s.key_namespace, s.origin, hashlib.sha256(s.data).hexdigest()]
                          for s in sources),
        "mapping": hashlib.sha256(dumps(mapping)).hexdigest(),
        "core": [core.package_id, core.version, core.content_sha256],
        "packages": extra_packages,
    }
    if extension is not None:  # T1 입력 해시는 그대로 유지
        payload["extension"] = hashlib.sha256(dumps(extension)).hexdigest()
    return hashlib.sha256(json.dumps(payload, sort_keys=True).encode("utf-8")).hexdigest()


def run_pipeline(project: Project, sources: list[SourceInput], mapping: dict, core: CorePackage, *,
                 coverage: dict | None = None, regression_dataset: str | list[str] | None = None,
                 data_base: str = DEFAULT_DATA_BASE, extra_packages: list[dict] | None = None,
                 tamper=None, extension: dict | None = None, approval_issues: list[Issue] | None = None,
                 expectation_files: list | None = None) -> RunResult:
    """tamper: 테스트 전용 훅(컴파일 결과 변조). 제품 경로에서는 None.
    extension/approval_issues: T2 후보 조립 결과(foundry.mapping.extension.assemble)."""
    extra_packages = extra_packages or []
    input_hash = _input_hash(project, sources, mapping, core, extra_packages, data_base, extension)
    run_id = "run-" + input_hash[:16]
    out = compile_snapshot(project, sources, mapping, core, data_base, extension, approval_issues or [])
    issues = list(out.issues)
    ran = {"input", "approval"}
    q_results: list[dict] = []
    if not out.blocked:
        if tamper is not None:
            tamper(out)
        issues += shacl_validate(out.facts, out.shapes)
        issues += check_provenance(out.facts, out.evidence, out.assets, mapping)
        ran |= {"shacl", "provenance"}
        if regression_dataset:
            runner = QuestionRunner(core, out.facts, out.evidence, run_id, coverage,
                                    tables={a.logical_table for a in out.assets})
            q_issues, q_results = run_regression(core, runner, regression_dataset, expectation_files or ())
            issues += q_issues
            ran.add("query")
    issues = sorted(set(issues), key=Issue.sort_key)
    status = "validated" if not issues else "blocked"
    validation = {
        "schema_version": "1", "run_id": run_id, "status": status,
        "layers": {layer: ({"ran": True, "ok": not any(i.layer == layer for i in issues),
                            "issues": [i.to_dict() for i in issues if i.layer == layer]}
                           if layer in ran else {"ran": False}) for layer in LAYERS},
        "coverage_report": out.coverage_report,
        "replay": replay_metrics(q_results),  # X2: 정확도·자동 확정률·보류율(막힌 실행에서도 계산)
        "questions": [{k: r[k] for k in ("case_id", "question_id", "inputs", "passed", "actual") if k in r}
                      | ({"problem": r["problem"]} if "problem" in r else {}) for r in q_results],
    }
    quality = (score_release(core, out.assets, out.mapping, out.evidence)
               if status == "validated" and core.quality else None)
    return RunResult(run_id, status, out, issues, validation, q_results, input_hash, quality)


def write_run(result: RunResult, out_root: Path, core: CorePackage, coverage: dict | None,
              extra_packages: list[dict] | None = None, *, parent_release_id: str | None = None,
              proposal_stage: list[dict] | None = None, release_files: bool = False) -> Path:
    """release_files: 릴리스 저장소 경로에서 영향 분석 재현용 mapping.json·extension.json을 함께 남긴다."""
    out = result.compiled
    files = {"validation.json": dumps(result.validation), "report.md": render_report(result).encode("utf-8")}
    if release_files:
        files["mapping.json"] = dumps(out.mapping)
        if out.extension is not None:
            files["extension.json"] = dumps(out.extension)
    graphs = {}
    if result.status == "validated":  # 검증 실패 그래프는 산출물로 노출하지 않는다
        graphs = {"ontology.ttl": out.ontology, "shapes.ttl": out.shapes, "facts.ttl": out.facts}
        files["evidence.jsonl"] = "".join(json.dumps(e, ensure_ascii=False, sort_keys=True) + "\n"
                                          for e in out.evidence).encode("utf-8")
        if coverage is not None:
            files["coverage.json"] = dumps(coverage)
        if result.quality is not None:
            files["quality.json"] = dumps(result.quality)

    def manifest(artifacts: dict) -> dict:
        return {
            "schema_version": "1", "run_id": result.run_id, "status": result.status,
            "project": {"id": out.project.project_id, "mode": out.project.mode},
            "parent_release_id": parent_release_id, "compiler_version": __version__,
            "input_hash": result.input_hash,
            "packages": [{"id": core.package_id, "version": core.version, "content_sha256": core.content_sha256},
                         *(extra_packages or [])],
            "mapping": {"id": out.mapping["mapping_id"], "version": out.mapping["version"],
                        "sha256": hashlib.sha256(dumps(out.mapping)).hexdigest()},
            "query_contract": {"version": core.version, "sha256": core.questions_sha256},
            "sources": [{"asset_id": a.asset_id, "logical_table": a.logical_table, "key_namespace": a.key_namespace,
                         "origin": a.origin, "sha256": a.sha256, "records": len(a.records)}
                        for a in sorted(out.assets, key=lambda a: a.asset_id)],
            "artifacts": artifacts,
            "proposal_stage": proposal_stage,
            **({"extension": {"namespace": out.extension["namespace"],
                              "sha256": hashlib.sha256(dumps(out.extension)).hexdigest(),
                              "proposals": out.extension["proposals"]}} if out.extension else {}),
            **({"mapping_proposals": out.mapping.get("proposals", []),
                "mapping_derived_from": out.mapping.get("derived_from")} if "derived_from" in out.mapping else {}),
        }

    return write_bundle(out_root, out.project.project_id, result.run_id, files, graphs,
                        {a.asset_id: a.data for a in out.assets}, manifest)


def render_report(result: RunResult) -> str:
    out = result.compiled
    lines = [f"# 실행 리포트 {result.run_id}", "", f"- 상태: **{result.status}**",
             f"- 프로젝트: {out.project.project_id} ({out.project.mode})",
             f"- 매핑: {out.mapping.get('mapping_id')} v{out.mapping.get('version')}", "", "## 원천", ""]
    for a in sorted(out.assets, key=lambda a: a.asset_id):
        lines.append(f"- `{a.asset_id}` {a.logical_table}@{a.key_namespace} {len(a.records)}행 sha256={a.sha256[:16]}…")
    lines += ["", "## 검증 층", ""]
    for layer, info in result.validation["layers"].items():
        state = "미실행" if not info["ran"] else ("통과" if info["ok"] else f"실패 {len(info['issues'])}건")
        lines.append(f"- {layer}: {state}")
        for i in info.get("issues", [])[:20]:
            loc = " ".join(f"{k}={i[k]}" for k in ("asset_id", "record_index", "column") if k in i)
            lines.append(f"  - `{i['code']}` {i['message']} {loc}".rstrip())
    if out.facts is not None:
        lines += ["", "## 산출", "", f"- 사실 트리플 {len(out.facts)}개, 근거 {len(out.evidence)}건"]
    if out.extension:
        e = out.extension
        lines.append(f"- 확장 `{e['namespace']}`: 클래스 {len(e['classes'])}, "
                     f"속성 {len(e['object_properties']) + len(e['datatype_properties'])}, 셰이프 {len(e['shapes'])} "
                     "(후보 " + ", ".join(f"{p['id']}@{p['revision']}" for p in e["proposals"]) + ")")
    omitted = out.coverage_report["omitted_values"]
    if omitted:
        lines += ["", "## 커버리지(생략된 값)", ""]
        lines += [f"- {o['subject']} {o['property']}={o['value']} (원천 {o['asset_id']}#{o['record_index']})"
                  for o in omitted]
    q = result.quality
    if q is not None:
        mark = "기준 이상" if q["meets_threshold"] else "기준 미달(경고)"
        lines += ["", "## 품질 점수", "", f"- **{q['score']}점** / 기준 {q['threshold']}점 · {mark}"]
        lines += [f"- {i['label']}: " + (f"{i['numerator']}/{i['denominator']} ({i['points']}점)" if i["applicable"]
                                         else "해당 없음") for i in q["items"]]
        lines += [f"  - {f['message']}" for f in q["findings"][:10]]
    rp = result.validation.get("replay")
    if rp:
        pct = lambda v: "—" if v is None else f"{v * 100:.1f}%"  # noqa: E731
        lines += ["", "## 사건 재현 지표", "",
                  f"- 독립 검수 사건 {rp['cases']}건 · 정확도 {pct(rp['accuracy'])} · 자동 확정 {pct(rp['auto_confirm_rate'])}"
                  f" · 보류 {pct(rp['hold_rate'])} · 확정 중 정확도 {pct(rp['confirmed_accuracy'])}",
                  f"- 잘못된 자동 확정 {len(rp['wrong_confirmations'])}건" +
                  (f": {', '.join(rp['wrong_confirmations'])}" if rp["wrong_confirmations"] else "")]
    if result.question_results:
        lines += ["", "## 질문 회귀", ""]
        for r in result.question_results:
            mark = "통과" if r["passed"] else f"실패: {r['problem']}"
            lines.append(f"- {r['case_id']} {r['inputs']} → {r['actual']['status']} {mark}")
    return "\n".join(lines) + "\n"
