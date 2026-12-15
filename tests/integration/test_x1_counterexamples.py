"""X1 인수: 반례 시나리오 실행기(T3).

- 방산 데모 반례 8종: 주입 오류 5종은 기대한 코드로 막히고(탐지율 100%), 정상 유지 3종은 승인 정답과 같다
- 같은 라인 중복 로트(LOT-101 사례)는 섞여 연결되지 않고 키 중복으로 멈춘다
- 기대와 다르면 '놓침'으로 보고하고 명령은 1을 돌려준다(기대 결과를 고쳐 맞추지 않음)
- 시나리오는 선언(JSON)만 허용하고 형식이 틀리면 거부, 외부 호출 없음
"""
import json
import socket

import pytest

from foundry import cli
from foundry.domain.packages import load_core, load_industry
from foundry.validation import counterexamples as cx


@pytest.fixture(scope="module")
def core():
    return load_core()


@pytest.fixture(scope="module")
def pkg():
    return load_industry("defense-demo")


@pytest.fixture(scope="module")
def report(core, pkg):
    return cx.run_counterexamples(core, pkg, "base")


def test_all_scenarios_behave_as_expected(report):
    s = report["summary"]
    assert (s["errors_total"], s["errors_detected"], s["detection_rate"]) == (6, 6, 1.0)  # L1 시나리오 1종 추가
    assert (s["controls_total"], s["controls_held"], s["control_rate"]) == (5, 5, 1.0)  # L1 시나리오 2종 추가
    assert s["missed"] == []
    by = {r["id"]: r for r in report["results"]}
    assert by["line_duplicate_lot"]["outcome"] == "detected" and "PK_DUPLICATE" in by["line_duplicate_lot"]["detail"]
    assert by["cross_site_same_lot"]["outcome"] == "held"  # 다른 공장 같은 로트 번호: K2 설비가 섞이지 않음
    assert report["author"].startswith("approved:")  # 사용자 승인 2026-12-15


def test_same_input_same_report(core, pkg, report):
    assert cx.run_counterexamples(core, pkg, "base") == report


def test_wrong_expectation_is_reported_as_missed(tmp_path, core, pkg, monkeypatch):
    harmless = {"op": "append_row", "table": "lots", "row": {"PLANT_CD": "K1", "LOT_NO": "L0099", "ITEM_CD": "P-100",
                "PROD_END_DT": "2026-03-03T10:00:00+09:00", "INSP_REQ_YN": "Y", "SURFACE_CD": "ZN"}}
    bad = {"schema_version": "1", "dataset": "defense-demo/base", "author": "test", "scenarios": [
        {"id": "not_an_error", "kind": "error", "title_ko": "새 로트(오류 아님)", "mutations": [harmless],
         "expect": {"blocked": "PK_DUPLICATE"}, "basis": "시험"},
        {"id": "wrong_case", "kind": "control", "title_ko": "K1 질문을 K2 정답과 비교", "mutations": [],
         "expect": {"expected_case": "x1_wrong"}, "basis": "시험"},
    ]}
    # 시험 전용 '틀린 정답': K1 로트 질문에 K2 로트의 설비 행을 기대(저장소 정답 파일은 그대로)
    real = json.loads((pkg.root / "expected/base/Q5_K2_L0001.json").read_text(encoding="utf-8"))
    wrong = tmp_path / "x1_wrong.json"
    wrong.write_text(json.dumps(dict(real, case_id="x1_wrong", inputs={"site_id": "K1", "lot_id": "L0001"})),
                     encoding="utf-8")
    monkeypatch.setattr(cx, "load_scenarios", lambda p, s: bad)
    monkeypatch.setattr(type(pkg), "expectation_files", lambda self, s: [wrong])
    r = cx.run_counterexamples(core, pkg, "base")
    assert r["summary"]["missed"] == ["not_an_error", "wrong_case"] and r["summary"]["detection_rate"] == 0.0
    assert r["summary"]["control_rate"] == 0.0


@pytest.mark.parametrize("scenario,msg", [
    ({"id": "a", "kind": "error", "title_ko": "x", "mutations": [{"op": "run_sql", "table": "lots"}],
      "expect": {"blocked": "X"}, "basis": "x"}, "알 수 없는 주입"),
    ({"id": "a", "kind": "maybe", "title_ko": "x", "mutations": [], "expect": {"blocked": "X"}, "basis": "x"}, "형식"),
    ({"id": "a", "kind": "error", "title_ko": "x", "mutations": [], "expect": {"blocked": "X", "expected_case": "Y"},
      "basis": "x"}, "expect"),
])
def test_bad_scenarios_are_refused(tmp_path, pkg, monkeypatch, scenario, msg):
    p = tmp_path / "base.json"
    p.write_text(json.dumps({"schema_version": "1", "dataset": "d", "author": "x", "note": "", "scenarios": [scenario]}),
                 encoding="utf-8")
    monkeypatch.setattr(cx, "scenario_path", lambda pk, s: p)
    with pytest.raises(cx.ScenarioError, match=msg):
        cx.load_scenarios(pkg, "base")


def test_set_value_without_match_is_refused():
    with pytest.raises(cx.ScenarioError, match="조건에 맞는 행 없음"):
        cx._apply({"lots": b"A,B\n1,2\n"}, [{"op": "set_value", "table": "lots", "where": {"A": "9"}, "set": {"B": "3"}}])


def test_cli_prints_summary_offline(capsys, monkeypatch):
    def no_network(*a, **k):
        raise AssertionError("외부 호출 금지")
    monkeypatch.setattr(socket.socket, "connect", no_network)
    assert cli.main(["counterexamples", "defense-demo"]) == 0
    out = json.loads(capsys.readouterr().out)
    assert out["summary"]["detection_rate"] == 1.0
