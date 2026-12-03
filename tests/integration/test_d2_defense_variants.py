"""T3: 변형 13종이 두 번째 업종(방산, MES 스타일 헤더 — 금속 데모에서 이어받음)에서도 같은 층에서 차단된다.

층 표는 test_t1_variants.py의 것을 그대로 쓴다(업종마다 층을 바꾸지 않는다). 업종별 값은
packages/defense-demo/generator.json variant_params에 있다.
"""
import pytest

from foundry.domain.packages import load_core, load_industry
from foundry.pipeline import run_pipeline
from foundry.synth.generator import VARIANTS, generate
from tests.integration.test_t1_variants import EARLY, EXPECTED_LAYER


@pytest.fixture(scope="module")
def core():
    return load_core()


@pytest.fixture(scope="module")
def pkg():
    return load_industry("defense-demo")


def run(core, sc):
    return run_pipeline(sc.project, sc.sources(), sc.mapping, core, coverage=sc.coverage,
                        regression_dataset=sc.regression_dataset, tamper=sc.tamper,
                        expectation_files=sc.expectation_files)


def test_defense_normal_scenario_passes_all_layers(core, pkg):
    r = run(core, generate(pkg, core, "normal"))
    assert r.status == "validated", [i.to_dict() for i in r.issues]
    assert len(r.question_results) == 27  # Q1~Q7 15건 + DF1~DF4 12건 and all(q["passed"] for q in r.question_results)


@pytest.mark.parametrize("seed", [0, 1, 7])
@pytest.mark.parametrize("variant", sorted(VARIANTS))
def test_defense_variant_blocked_at_expected_layer(core, pkg, variant, seed):
    sc = generate(pkg, core, f"variant:{variant}", seed=seed)
    r = run(core, sc)
    layer = EXPECTED_LAYER[variant]
    assert r.status == "blocked"
    assert r.layer_issues(layer), (variant, [i.to_dict() for i in r.issues])
    if layer in EARLY:
        assert r.compiled.facts is None
    else:
        assert not any(i.layer in EARLY for i in r.issues)


def test_defense_scale_scenario_uses_source_headers(core, pkg):
    sc = generate(pkg, core, "scale", seed=3, size=60)
    assert sc.headers["lots"][:2] == ["PLANT_CD", "LOT_NO"] and "INSP_REQ_YN" in sc.headers["lots"]
    values = {r["INSP_REQ_YN"] for r in sc.tables["lots"]}
    assert values <= {"Y", "N", "?"}  # 열거형 변환을 역으로 적용한 원천 코드
    assert run_pipeline(sc.project, sc.sources(), sc.mapping, core).status == "validated"
