"""T1 인수: 데모 산출물 생성, 4개 질문 정답 일치, 근거 조회, 재실행 그래프 동등."""
import json
import subprocess
import sys
from pathlib import Path

import pytest
from rdflib import Graph
from rdflib.compare import isomorphic

from foundry.domain.packages import load_core, load_industry
from foundry.pipeline import run_pipeline, write_run
from foundry.questions.runner import QuestionRunner
from foundry.releases.bundle import BundleIntegrityError, get_evidence, load_bundle
from foundry.synth.generator import generate
from tests.conftest import ROOT

ARTIFACTS = {"ontology.ttl", "shapes.ttl", "facts.ttl", "evidence.jsonl", "validation.json", "manifest.json",
             "report.md", "coverage.json", "quality.json"}  # M1: 품질 점수(검증 통과 릴리스에만)


@pytest.fixture(scope="module")
def core():
    return load_core()


@pytest.fixture(scope="module")
def pkg():
    return load_industry("apparel-demo")


def run_demo(out: Path, *extra: str) -> tuple[int, dict]:
    proc = subprocess.run([sys.executable, "-m", "foundry", "demo", "--out", str(out), *extra],
                          cwd=ROOT, capture_output=True, text=True,
                          env={"PYTHONPATH": str(ROOT / "src"), "PATH": "/usr/bin:/bin"})
    assert proc.stderr == "" or "Warning" in proc.stderr, proc.stderr
    return proc.returncode, json.loads(proc.stdout)


@pytest.fixture(scope="module")
def demo_run(tmp_path_factory):
    out = tmp_path_factory.mktemp("demo")
    code, summary = run_demo(out)
    return code, summary, Path(summary["run_dir"])


def test_demo_command_produces_validated_bundle(demo_run):
    code, summary, run_dir = demo_run
    assert code == 0 and summary["status"] == "validated"
    assert {p.name for p in run_dir.iterdir() if p.is_file()} == ARTIFACTS
    assert all(v == "ok" for v in summary["layers"].values())


def test_all_four_questions_match_independent_expectations(demo_run):
    _, _, run_dir = demo_run
    validation = json.loads((run_dir / "validation.json").read_text(encoding="utf-8"))
    results = {q["case_id"]: q for q in validation["questions"]}
    assert set(results) == {"Q1_A_001", "Q1_B_001", "Q2_A_001", "Q3_A_001", "Q3_B_001",
                            "Q4_as_of_upper_bound", "Q4_as_of_beyond_coverage",
                            # 코어 v0.2(C2): 기본 데모 샘플이 v02가 되어 Q5~Q7 독립 정답도 회귀한다
                            "Q5_A_001", "Q5_A_002", "Q6_A_001", "Q6_B_001", "Q7_R1001", "Q7_unknown"}
    assert {q["question_id"] for q in results.values()} == {"Q1", "Q2", "Q3", "Q4", "Q5", "Q6", "Q7"}
    assert all(q["passed"] for q in results.values()), [q for q in results.values() if not q["passed"]]


def test_unknown_policy_is_omitted_and_reported(demo_run):
    _, _, run_dir = demo_run
    cov = json.loads((run_dir / "validation.json").read_text(encoding="utf-8"))["coverage_report"]
    assert [(o["property"], o["value"]) for o in cov["omitted_values"]] == [("inspectionRequired", "unknown")]
    assert cov["omitted_values"][0]["subject"].endswith("/lots/A/002")
    facts = Graph().parse(run_dir / "facts.ttl")
    assert not any(str(s).endswith("/lots/A/002") and str(p).endswith("inspectionRequired") for s, p, _ in facts)


def test_evidence_lookup_from_question_answer(demo_run, core):
    _, _, run_dir = demo_run
    bundle = load_bundle(run_dir)
    coverage = json.loads((run_dir / "coverage.json").read_text(encoding="utf-8"))
    runner = QuestionRunner(core, bundle["graphs"]["facts.ttl"], bundle["evidence"], bundle["manifest"]["run_id"],
                            coverage)
    answer = runner.run("Q3", {"site_id": "A", "lot_id": "001"})
    assert answer["status"] == "answered" and answer["evidence_refs"]
    looked = [get_evidence(run_dir, e) for e in answer["evidence_refs"]]
    defect = [e for e in looked if e["predicate"].endswith("defectCode")]
    assert len(defect) == 1
    assert defect[0]["source_values"] == {"defect_code": "SEAM"}
    assert defect[0]["locator"]["record_index"] == 1
    assert defect[0]["mapping"] == {"id": "apparel-demo", "version": "3"}  # D1: 코어 v0.3, 봉제 매핑 v3 재승인
    with pytest.raises(KeyError):
        get_evidence(run_dir, "ev-does-not-exist")


def test_rerun_is_graph_equivalent_and_never_overwrites(tmp_path):
    _, first = run_demo(tmp_path)
    _, second = run_demo(tmp_path)
    a, b = Path(first["run_dir"]), Path(second["run_dir"])
    assert a != b and a.exists() and b.exists()
    ma = json.loads((a / "manifest.json").read_text(encoding="utf-8"))
    mb = json.loads((b / "manifest.json").read_text(encoding="utf-8"))
    assert ma == mb
    for name in ("ontology.ttl", "shapes.ttl", "facts.ttl"):
        assert isomorphic(Graph().parse(a / name), Graph().parse(b / name)), name
    assert (a / "evidence.jsonl").read_bytes() == (b / "evidence.jsonl").read_bytes()


def test_manifest_records_versions_and_hashes(demo_run, core):
    _, _, run_dir = demo_run
    m = json.loads((run_dir / "manifest.json").read_text(encoding="utf-8"))
    assert m["parent_release_id"] is None
    assert m["project"] == {"id": "apparel-demo", "mode": "demo"}
    assert {p["id"] for p in m["packages"]} == {"manufacturing-core", "apparel-demo"}
    assert m["query_contract"]["sha256"] == core.questions_sha256
    assert {s["logical_table"] for s in m["sources"]} == {"products", "sites", "lots", "steps", "inspections", "defects",
                                                          "equipment", "step_equipment", "materials",
                                                          "material_lots", "consumptions"}  # v0.2 선택 표 포함
    assert all(s["origin"] == "synthetic" for s in m["sources"])
    for name in ("ontology.ttl", "shapes.ttl", "facts.ttl"):
        assert len(m["artifacts"][name]["graph_sha256"]) == 64


def test_tampered_bundle_is_rejected(tmp_path):
    _, summary = run_demo(tmp_path)
    run_dir = Path(summary["run_dir"])
    facts = run_dir / "facts.ttl"
    facts.write_text(facts.read_text(encoding="utf-8").replace('"SEAM"', '"STAIN"'), encoding="utf-8")
    with pytest.raises(BundleIntegrityError):
        load_bundle(run_dir)
    src = next((run_dir / "sources").glob("defects-*.csv"))
    src.write_bytes(src.read_bytes().replace(b"SEAM", b"STAIN"))
    ev = [json.loads(ln) for ln in (run_dir / "evidence.jsonl").read_text(encoding="utf-8").splitlines()]
    target = next(e for e in ev if e["predicate"].endswith("defectCode"))
    with pytest.raises(BundleIntegrityError):
        get_evidence(run_dir, target["id"])


def test_blocked_run_exposes_no_graph(tmp_path, core, pkg):
    sc = generate(pkg, core, "variant:orphan_fk", seed=0)
    result = run_pipeline(sc.project, sc.sources(), sc.mapping, core, coverage=sc.coverage,
                          regression_dataset=sc.regression_dataset)
    run_dir = write_run(result, tmp_path, core, sc.coverage)
    assert result.status == "blocked"
    names = {p.name for p in run_dir.iterdir() if p.is_file()}
    assert names == {"validation.json", "report.md", "manifest.json"}
    report = (run_dir / "report.md").read_text(encoding="utf-8")
    assert "ORPHAN_FK" in report and "record_index=1" in report


def test_cli_question_and_evidence_commands(demo_run):
    _, _, run_dir = demo_run
    env = {"PYTHONPATH": str(ROOT / "src"), "PATH": "/usr/bin:/bin"}
    q = subprocess.run([sys.executable, "-m", "foundry", "question", str(run_dir), "Q2", "site_id=A", "lot_id=001"],
                       cwd=ROOT, capture_output=True, text=True, env=env)
    assert q.returncode == 0, q.stderr
    ans = json.loads(q.stdout)
    assert [r["step_id"] for r in ans["rows"]] == ["S1", "S2"]
    e = subprocess.run([sys.executable, "-m", "foundry", "evidence", str(run_dir), ans["evidence_refs"][0]],
                       cwd=ROOT, capture_output=True, text=True, env=env)
    assert e.returncode == 0, e.stderr
    assert json.loads(e.stdout)["id"] == ans["evidence_refs"][0]
