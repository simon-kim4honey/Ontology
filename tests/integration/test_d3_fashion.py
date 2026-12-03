"""D3 인수: 패션 패키지·업종 어휘 계층.

- 패션 데모 Q1~Q7(답할 수 있는 것)·F1~F9 독립 정답 일치(정답은 별도 스크립트로 계산, 사용자 승인 2026-12-03)
- 업종 어휘는 별도 네임스페이스(fash:)에만 있고, 공통 어휘를 재정의하면 거부
- 업종 속성은 공통 개체에 선택으로만 더해져 다른 업종 데이터에 영향이 없다
- 업종별 하드코딩 0건(test_t3_http.py의 표식 검사가 패션 값까지 포함)
"""
import hashlib
import json
import shutil
import subprocess
import sys
import time

import pytest
from rdflib import Literal, URIRef

from foundry.compiler.emit import vocab
from foundry.domain.model import Project, SourceInput
from foundry.domain.packages import (
    PackageError,
    compose_vocabulary,
    load_core,
    load_industry,
)
from foundry.pipeline import run_pipeline
from foundry.questions.runner import QuestionRunner, bind_text
from tests.conftest import ROOT

FASH = "https://example.org/ontology-foundry/fashion#"
MFG = "https://example.org/ontology-foundry/mfg#"
PKG = ROOT / "packages" / "fashion-demo"


@pytest.fixture(scope="module")
def core():
    return load_core()


@pytest.fixture(scope="module")
def run(core):
    pkg = load_industry("fashion-demo")
    ns = pkg.sample_key_namespace("base")
    src = [SourceInput(t, p.read_bytes(), "synthetic", ns) for t, p in sorted(pkg.sample_paths("base").items())]
    r = run_pipeline(Project("d3", "demo"), src, pkg.mapping, core, coverage=pkg.coverage("base"),
                     regression_dataset=["fashion-demo/base"], expectation_files=pkg.expectation_files("base"))
    return pkg, src, r


def test_fashion_demo_matches_independent_answers(run):
    pkg, _, r = run
    assert r.status == "validated", [i.to_dict() for i in r.issues][:5]
    qids = {q["question_id"] for q in r.question_results}
    assert {f"F{i}" for i in range(1, 10)} <= qids and {"Q1", "Q2", "Q3", "Q4", "Q6", "Q7"} <= qids
    assert all(q["passed"] for q in r.question_results), [q for q in r.question_results if not q["passed"]]
    for f in pkg.expectation_files("base"):
        assert json.loads(f.read_text(encoding="utf-8"))["author"].startswith("approved:")  # 사용자 승인 2026-12-03


def test_industry_vocabulary_lives_in_its_own_namespace(core, run):
    _, _, r = run
    ns = vocab(core)
    assert str(ns["Sku"]).startswith(FASH) and str(ns["ProductionLot"]) == MFG + "ProductionLot"
    assert core.namespace == MFG and core.namespaces == {"mfg": MFG, "fash": FASH}
    onto = r.compiled.ontology
    exact = URIRef("http://www.w3.org/2004/02/skos/core#exactMatch")
    assert (ns["Sku"], exact, URIRef("https://example.com/fashion-ax/ontology#SKU")) in onto
    assert not any(str(s).startswith(MFG) for s, _, _ in onto.triples((None, exact, None)))  # 공통 IRI는 그대로
    preds = {str(p) for p in r.compiled.facts.predicates()}
    assert any(p.startswith(FASH) for p in preds) and not any("fashion-ax" in p for p in preds)


def _vocab_copy(tmp_path, edit):
    root = tmp_path / "pkg"
    shutil.copytree(PKG / "vocabulary", root / "vocabulary")
    manifest = json.loads((PKG / "manifest.json").read_text(encoding="utf-8"))
    terms = json.loads((root / "vocabulary" / "terms.json").read_text(encoding="utf-8"))
    edit(terms, manifest)
    (root / "vocabulary" / "terms.json").write_text(json.dumps(terms, ensure_ascii=False), encoding="utf-8")
    return root, manifest


@pytest.mark.parametrize("edit,needle", [
    (lambda t, m: t["classes"].append({"name": "ProductionLot", "label_ko": "로트"}), "재정의"),
    (lambda t, m: t["datatype_properties"].append(dict(t["datatype_properties"][0], name="lotId")), "재정의"),
    (lambda t, m: t.update(namespace=MFG), "네임스페이스"),
    (lambda t, m: next(p for p in t["datatype_properties"] if p["name"] == "fit")["cardinality"].update(min=1),
     "선택"),
])
def test_redefining_core_or_forcing_core_attributes_is_refused(tmp_path, edit, needle):
    base = load_core(industry_vocabularies=False)
    root, manifest = _vocab_copy(tmp_path, edit)
    with pytest.raises(PackageError, match=needle):
        compose_vocabulary(base, root, manifest)


def test_fashion_questions_are_held_for_other_industries(core):
    pkg = load_industry("defense-demo")
    ns = pkg.sample_key_namespace("base")
    src = [SourceInput(t, p.read_bytes(), "synthetic", ns) for t, p in sorted(pkg.sample_paths("base").items())]
    r = run_pipeline(Project("x", "demo"), src, pkg.mapping, core, coverage=pkg.coverage("base"))
    assert r.status == "validated"
    qr = QuestionRunner(core, r.compiled.facts, r.compiled.evidence, "rel", None, tables={s.logical_table for s in src})
    out = qr.run("F4", {})
    assert out["status"] == "undetermined" and out["warnings"][0]["code"] == "tables_not_provided"


def test_question_inputs_cannot_change_the_query_and_large_graph_stays_fast(core, run):
    _, src, r = run
    evil = 'x" } ?a ?b ?c . FILTER(true) #'
    assert bind_text("?in_sku_id", {"in_sku_id": Literal(evil)}) == Literal(evil).n3()
    qr = QuestionRunner(core, r.compiled.facts, r.compiled.evidence, "rel", None, tables={s.logical_table for s in src})
    assert qr.run("F1", {"sku_id": evil})["warnings"][0]["code"] == "unknown_sku"
    for qid, params in (("Q1", {"site_id": "FAC-001", "lot_id": "LOT-0017-1"}),
                        ("Q6", {"site_id": "FAC-001", "lot_id": "LOT-0017-1"}), ("F2", {"material_id": "FAB-034"})):
        t = time.perf_counter()
        assert qr.run(qid, params)["status"] == "answered"
        assert time.perf_counter() - t < 5, qid  # 사실 3만여 건에서 수십 초 걸리던 조인 순서 문제 회귀 방지


def test_conversion_is_deterministic():
    samples = PKG / "samples" / "base"
    before = {p.name: hashlib.sha256(p.read_bytes()).hexdigest() for p in sorted(samples.iterdir())}
    subprocess.run([sys.executable, str(PKG / "tools" / "build_samples.py")], check=True, capture_output=True)
    after = {p.name: hashlib.sha256(p.read_bytes()).hexdigest() for p in sorted(samples.iterdir())}
    assert before == after
    report = json.loads((PKG / "source" / "conversion_report.json").read_text(encoding="utf-8"))
    assert len(report["untyped_subjects"]) == 15 and report["lots"] == 476  # C3: 모든 로트를 옮김
    assert report["done_lots"] == 229 and report["lots_not_completed"] == 247
