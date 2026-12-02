"""T1 인수: 핵심 변형이 사전에 정한 층에서 차단된다.

층 지정은 구현과 독립적으로 이 표에서 정한다(docs/IMPLEMENTATION.md §5).
"""
import pytest

from foundry.domain.packages import load_core, load_industry
from foundry.pipeline import run_pipeline
from foundry.synth.generator import VARIANTS, generate

EXPECTED_LAYER = {
    "missing_pk": "input",
    "duplicate_pk": "input",
    "invalid_time": "input",
    "orphan_fk": "input",
    "demo_in_customer_mode": "input",
    "unknown_vocabulary": "approval",
    "relation_reversed": "shacl",
    "site_cross": "query",          # 구조상 유효 → 질의 기대값으로 잡는다
    "inspection_kind_typo": "query",  # 구조상 유효 → 질의 기대값으로 잡는다
    "evidence_removed": "provenance",
    # 코어 v0.2(C2) 변형 — 층은 공통 코어 확장안 v0.2 문서에서 정함
    "unknown_material_lot": "input",
    "foreign_site_equipment": "input",
    "consumption_swapped": "query",  # 구조상 유효 → Q6·Q7 기대값으로 잡는다
}
EARLY = {"input", "approval"}


@pytest.fixture(scope="module")
def core():
    return load_core()


@pytest.fixture(scope="module")
def pkg():
    return load_industry("apparel-demo")


def test_every_variant_has_a_predetermined_layer():
    assert set(EXPECTED_LAYER) == set(VARIANTS)


@pytest.mark.parametrize("seed", [0, 1, 7])
@pytest.mark.parametrize("variant", sorted(EXPECTED_LAYER))
def test_variant_blocked_at_expected_layer(core, pkg, variant, seed):
    sc = generate(pkg, core, f"variant:{variant}", seed=seed)
    result = run_pipeline(sc.project, sc.sources(), sc.mapping, core, coverage=sc.coverage,
                          regression_dataset=sc.regression_dataset, tamper=sc.tamper)
    layer = EXPECTED_LAYER[variant]
    assert result.status == "blocked"
    assert result.layer_issues(layer), (variant, [i.to_dict() for i in result.issues])
    if layer in EARLY:
        assert result.compiled.facts is None  # 차단 시 그래프를 만들지 않는다
    else:
        assert not any(i.layer in EARLY for i in result.issues)


def test_normal_scenario_passes_all_layers(core, pkg):
    sc = generate(pkg, core, "normal")
    result = run_pipeline(sc.project, sc.sources(), sc.mapping, core, coverage=sc.coverage,
                          regression_dataset=sc.regression_dataset)
    assert result.status == "validated", [i.to_dict() for i in result.issues]
    assert all(v["ran"] and v["ok"] for v in result.validation["layers"].values())
