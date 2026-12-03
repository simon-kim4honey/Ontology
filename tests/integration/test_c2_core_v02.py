"""C2 인수: 코어 v0.2(설비·자재) 실행.

- 기본 데모에서 Q1~Q7 독립 정답 일치(test_t1_demo.py가 사례 전체를 확인)
- 선택 표가 없는 입력에서도 Q1~Q4는 통과하고 Q5~Q7은 판단 보류
- 연결 표(step_equipment)가 usesEquipment 사실과 근거를 만든다
- 설비 기록이 없는 공정은 행으로 내고 경고, 모르는 자재 로트는 보류
- 새 변형은 test_t1_variants.py의 층 표에서 확인
"""
import json

import pytest

from foundry.domain.model import Project, SourceInput
from foundry.domain.packages import load_core, load_industry
from foundry.pipeline import run_pipeline, write_run
from foundry.questions.runner import QuestionRunner
from foundry.releases.bundle import get_evidence
from foundry.releases.service import FoundryService
from foundry.synth.generator import generate

ACTOR = "local-dev"
V02_TABLES = {"equipment", "step_equipment", "materials", "material_lots", "consumptions"}


@pytest.fixture(scope="module")
def core():
    return load_core()


@pytest.fixture(scope="module")
def pkg():
    return load_industry("apparel-demo")


def sources(pkg, sample, replace=None, drop=()):
    ns = pkg.sample_key_namespace(sample)
    return [SourceInput(t, (replace or {}).get(t, p.read_bytes()), "synthetic", ns)
            for t, p in sorted(pkg.sample_paths(sample).items()) if t not in drop]


def test_core_version_and_mapping_v2(core, pkg):
    # D1 결정: 코어 0.3.0-dev(선택 표 units·assemblies 추가), 봉제 매핑 v3 재승인(열 매핑 변경 없음)
    assert core.version == "0.3.0-dev"
    assert pkg.mapping["version"] == "3" and pkg.mapping["package_versions"] == {"manufacturing-core": "0.3.0-dev"}
    assert {q for q in core.questions if not q.startswith("F")} == {"Q1", "Q2", "Q3", "Q4", "Q5", "Q6", "Q7", "DF1", "DF2", "DF3", "DF4"}  # D2: DF 추가, D3: 업종 질문 F는 업종 어휘 계층
    mapped = {c["target"]["table"] for c in pkg.mapping["columns"]}
    assert V02_TABLES <= mapped


def test_v01_input_answers_q1_to_q4_and_holds_q5_to_q7(core, pkg):
    r = run_pipeline(Project("p", "demo"), sources(pkg, "t0"), pkg.mapping, core, coverage=pkg.coverage("t0"),
                     regression_dataset="apparel-demo/t0")
    assert r.status == "validated", [i.to_dict() for i in r.issues]
    assert all(q["passed"] for q in r.question_results) and len(r.question_results) == 7
    runner = QuestionRunner(core, r.compiled.facts, r.compiled.evidence, r.run_id, pkg.coverage("t0"),
                            tables={a.logical_table for a in r.compiled.assets})
    for qid, params in (("Q5", {"site_id": "A", "lot_id": "001"}), ("Q6", {"site_id": "A", "lot_id": "001"}),
                        ("Q7", {"material_id": "M-FAB", "material_lot_id": "R-1001"})):
        ans = runner.run(qid, params)
        assert ans["status"] == "undetermined" and ans["rows"] == [], qid
        assert ans["warnings"][0]["code"] == "tables_not_provided", qid
    assert runner.run("Q1", {"site_id": "A", "lot_id": "001"})["status"] == "answered"


def test_link_table_creates_uses_equipment_with_evidence(core, pkg, tmp_path):
    sc = generate(pkg, core, "normal")
    r = run_pipeline(sc.project, sc.sources(), sc.mapping, core, coverage=sc.coverage,
                     regression_dataset=sc.regression_dataset)
    assert r.status == "validated", [i.to_dict() for i in r.issues]
    uses = [e for e in r.compiled.evidence if e["predicate"].endswith("#usesEquipment")]
    assert len(uses) == 2 and {e["logical_table"] for e in uses} == {"step_equipment"}
    assert all("/steps/" in e["subject"] and "/equipment/" in e["object"] for e in uses)
    run_dir = write_run(r, tmp_path, core, sc.coverage)
    looked = get_evidence(run_dir, uses[0]["id"])
    assert set(looked["source_values"]) == {"site_id", "lot_id", "step_id", "equipment_id"}
    runner = QuestionRunner(core, r.compiled.facts, r.compiled.evidence, r.run_id, sc.coverage,
                            tables={a.logical_table for a in r.compiled.assets})
    q7 = runner.run("Q7", {"material_id": "M-FAB", "material_lot_id": "R-1001"})
    consumption_ev = [get_evidence(run_dir, e) for e in q7["evidence_refs"]]
    assert {e["logical_table"] for e in consumption_ev} >= {"consumptions", "material_lots", "lots"}


def test_step_without_equipment_is_listed_with_warning(core, pkg):
    data = pkg.sample_paths("v02")["step_equipment"].read_text(encoding="utf-8")
    without_s2 = "".join(ln for ln in data.splitlines(keepends=True) if ",S2," not in ln).encode("utf-8")
    r = run_pipeline(Project("p", "demo"), sources(pkg, "v02", {"step_equipment": without_s2}), pkg.mapping, core)
    assert r.status == "validated", [i.to_dict() for i in r.issues]
    runner = QuestionRunner(core, r.compiled.facts, r.compiled.evidence, r.run_id, None,
                            tables={a.logical_table for a in r.compiled.assets})
    ans = runner.run("Q5", {"site_id": "A", "lot_id": "001"})
    assert ans["status"] == "answered"
    assert [(x["step_id"], x["equipment_id"]) for x in ans["rows"]] == [("S1", "A-CUT-01"), ("S2", None)]
    assert "equipment_unrecorded" in {w["code"] for w in ans["warnings"]}


def test_scale_scenario_generates_v02_tables_reproducibly(core, pkg):
    a = generate(pkg, core, "scale", seed=5, size=60)
    b = generate(pkg, core, "scale", seed=5, size=60)
    assert [s.data for s in a.sources()] == [s.data for s in b.sources()]
    assert V02_TABLES <= {t for t, rows in a.tables.items() if rows}
    assert len(a.tables["step_equipment"]) < len(a.tables["steps"])  # 설비 기록 없는 공정도 생긴다
    r = run_pipeline(a.project, a.sources(), a.mapping, core)
    assert r.status == "validated", [i.to_dict() for i in r.issues][:5]


def test_impact_shows_material_traceability_change(core, pkg, tmp_path):
    svc = FoundryService(tmp_path, core)
    p = svc.create_project("v02", "demo")["id"]

    def add(replace=None):
        ns = pkg.sample_key_namespace("v02")
        return [svc.add_source(p, t, ns, (replace or {}).get(t, path.read_bytes()), "synthetic")["id"]
                for t, path in sorted(pkg.sample_paths("v02").items())]

    regress = pkg.manifest["samples"]["v02"]["regression_datasets"]
    base = svc.compile(p, add(), pkg.mapping, [], coverage=pkg.coverage("v02"), regression_dataset=regress)
    assert base["status"] == "validated", base["issues"]
    svc.activate(p, base["release_id"], None, ACTOR, "v0.2 기준")
    swapped = pkg.sample_paths("v02")["consumptions"].read_bytes().replace(b"A,002,C1,M-FAB,R-1001",
                                                                          b"A,002,C1,M-THR,T-55")
    new = svc.compile(p, add({"consumptions": swapped}), pkg.mapping, [], coverage=pkg.coverage("v02"))
    imp = svc.get_release(p, new["release_id"])["impact"]
    assert imp["input_changed"] is True
    q7 = [c for c in imp["vs_previous"] if c["question_id"] == "Q7"
          and c["inputs"] == {"material_id": "M-FAB", "material_lot_id": "R-1001"}]
    assert q7 and q7[0]["removed_rows"] == [{"site_id": "A", "lot_id": "002", "product_id": "P01"}]
    assert svc.run_question(p, "Q6", {"site_id": "B", "lot_id": "001"})["warnings"][0]["code"] == "empty_result"


def test_cli_question_reports_tables_not_provided_for_v01_bundle(core, pkg, tmp_path):
    import subprocess
    import sys

    from tests.conftest import ROOT
    r = run_pipeline(Project("p", "demo"), sources(pkg, "t0"), pkg.mapping, core, coverage=pkg.coverage("t0"))
    run_dir = write_run(r, tmp_path, core, pkg.coverage("t0"))
    proc = subprocess.run([sys.executable, "-m", "foundry", "question", str(run_dir), "Q6", "site_id=A", "lot_id=001"],
                          cwd=ROOT, capture_output=True, text=True,
                          env={"PYTHONPATH": str(ROOT / "src"), "PATH": "/usr/bin:/bin"})
    assert proc.returncode == 0, proc.stderr
    assert json.loads(proc.stdout)["warnings"][0]["code"] == "tables_not_provided"
