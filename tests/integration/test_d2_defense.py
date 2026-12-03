"""D2 인수(실행): 방산 데모·일련번호 질문·보안 등급.

- 방산 데모 Q1~Q7·DF1~DF4가 독립 정답(초안)과 일치한다
- 일련번호 표가 없는 업종(봉제)에서는 DF 질문이 '관측 없음'이 아니라 판단 보류다
- 방산 프로젝트도 외부 AI 후보 요청과 읽기 전용 MCP를 쓸 수 있다(보안 등급은 두지 않음)
- 일련번호·장착 변형은 입력 층에서 차단된다
- 고객 프로젝트의 옵시디언 내보내기는 승인자만
"""
import pytest

from foundry.domain.model import Project, SourceInput
from foundry.domain.packages import load_core, load_industry
from foundry.mcp_server import ReadOnlyTools
from foundry.pipeline import run_pipeline
from foundry.releases.service import DEV_ACTOR, Forbidden, FoundryService, Invalid
from foundry.web.server import App

DF = {"DF1", "DF2", "DF3", "DF4"}


@pytest.fixture(scope="module")
def core():
    return load_core()


@pytest.fixture(scope="module")
def pkg():
    return load_industry("defense-demo")


def sources(pkg, sample="base", edit=None, origin="synthetic"):
    ns = pkg.sample_key_namespace(sample)
    out = []
    for table, path in sorted(pkg.sample_paths(sample).items()):
        data = path.read_bytes()
        if edit and table in edit:
            data = edit[table](data)
        out.append(SourceInput(table, data, origin, ns))
    return out


def run(core, pkg, edit=None):
    return run_pipeline(Project("d2", "demo"), sources(pkg, edit=edit), pkg.mapping, core,
                        coverage=pkg.coverage("base"), regression_dataset=["defense-demo/base"],
                        expectation_files=pkg.expectation_files("base"))


def test_defense_demo_matches_independent_answers_including_df(core, pkg):
    r = run(core, pkg)
    assert r.status == "validated", [i.to_dict() for i in r.issues]
    by_q = {}
    for q in r.question_results:
        by_q.setdefault(q["question_id"], []).append(q["passed"])
    assert DF <= set(by_q) and all(all(v) for v in by_q.values()), by_q
    assert sum(len(by_q[q]) for q in DF) == 12
    assert "security_level" not in pkg.manifest


def test_df_questions_are_held_when_serial_tables_are_missing(tmp_path, core):
    svc = FoundryService(tmp_path, core)
    pkg = load_industry("apparel-demo")
    sample = pkg.manifest["default_sample"]
    p = svc.create_project("봉제", "demo")["id"]
    ids = [svc.add_source(p, t, pkg.sample_key_namespace(sample), path.read_bytes(), "synthetic")["id"]
           for t, path in sorted(pkg.sample_paths(sample).items())]
    rel = svc.compile(p, ids, pkg.mapping, [], coverage=pkg.coverage(sample))["release_id"]
    svc.activate(p, rel, None, DEV_ACTOR, "시험")
    for qid, params in (("DF1", {"product_id": "P01", "serial_no": "S1"}),
                        ("DF2", {"material_id": "M-FAB", "material_lot_id": "R-1001"}),
                        ("DF3", {"product_id": "P01", "serial_no": "S1"}),
                        ("DF4", {"as_of": "2026-01-02T00:00:00Z"})):
        out = svc.run_question(p, qid, params)
        assert out["status"] == "undetermined" and out["rows"] == [], qid
        assert out["warnings"][0]["code"] == "tables_not_provided" and "units" in out["warnings"][0]["message"]


def _replace(old: str, new: str):
    return lambda data: data.replace(old.encode(), new.encode())


def _append(line: str):
    return lambda data: data + line.encode() + b"\n"


@pytest.mark.parametrize("edit,code", [
    ({"units": _append("P-100,SN-0001,K1,L0002")}, "PK_DUPLICATE"),              # 같은 품목에 같은 일련번호
    ({"units": _append("P-100,SN-0100,K1,L0999")}, "ORPHAN_FK"),                 # 없는 로트에서 나온 단위
    ({"assemblies": _append("P-200,SN-9002,P-100,SN-0001")}, "PK_DUPLICATE"),    # 한 부품을 두 곳에 장착
    ({"assemblies": _append("P-200,SN-9999,P-100,SN-0003")}, "ORPHAN_FK"),       # 없는 상위 장비
    ({"units": _replace("P-200,SN-9002,K2,L0002", "P-999,SN-9002,K2,L0002")}, "ORPHAN_FK"),  # 없는 품목
])
def test_serial_variants_are_blocked_at_input_layer(core, pkg, edit, code):
    r = run(core, pkg, edit)
    assert r.status == "blocked" and r.compiled.facts is None
    assert code in {i.code for i in r.layer_issues("input")}, [i.to_dict() for i in r.issues]


class _ExternalProvider:
    """외부 제공자 흉내. 엄격 JSON 후보 대신 실패를 돌려 보류(수동 검토)로 가는지만 본다."""
    name, model, prompt_version, external = "fake-external", "m", "p", True

    def __init__(self):
        self.calls = 0

    def propose(self, request):
        self.calls += 1
        raise RuntimeError("시험용 실패")


def test_defense_projects_can_use_external_ai_and_mcp(tmp_path, core, pkg):
    """보안 등급은 두지 않는다(사용자 결정). 방산 데모도 외부 AI 후보 요청과 읽기 전용 MCP를 쓸 수 있다."""
    svc = FoundryService(tmp_path, core)
    p = svc.create_project("방산", "demo")
    assert set(p) == {"id", "name", "mode", "active_release_id"}
    ids = [svc.add_source(p["id"], t, pkg.sample_key_namespace("base"), path.read_bytes(), "synthetic")["id"]
           for t, path in sorted(pkg.sample_paths("base").items())]
    ext = _ExternalProvider()
    out = svc.propose(p["id"], ids, ext)
    assert ext.calls >= 1 and out["needs_manual_review"] is True  # 호출은 되고, 실패하면 보류
    rel = svc.compile(p["id"], ids, pkg.mapping, [], coverage=pkg.coverage("base"))["release_id"]
    svc.activate(p["id"], rel, None, DEV_ACTOR, "시험")
    tools = ReadOnlyTools(svc)
    assert tools.get_release(p["id"], rel)["active"] is True
    df3 = tools.run_question(p["id"], "DF3", {"product_id": "P-200", "serial_no": "SN-9001"})
    assert df3["status"] == "answered" and len(df3["rows"]) == 2


def test_http_lists_df_questions_and_rejects_removed_security_field(tmp_path, core):
    app = App(FoundryService(tmp_path, core))
    with pytest.raises(Invalid):  # 보안 등급 필드는 없앴으므로 받지 않는다(엄격 본문)
        app.dispatch("POST", "/projects", {}, {"name": "x", "mode": "demo", "security_level": "no_external"})
    _, pkgs = app.dispatch("GET", "/packages", {}, None)
    assert all("security_level" not in i for i in pkgs["industries"])
    assert {"DF1", "DF2", "DF3", "DF4"} <= {q["id"] for q in pkgs["core"]["questions"]}


def test_customer_export_requires_approver(tmp_path, core, pkg):
    svc = FoundryService(tmp_path, core, approvers={"boss"}, reviewers={"boss"})
    p = svc.create_project("고객", "customer")["id"]
    ids = [svc.add_source(p, t, pkg.sample_key_namespace("base"), path.read_bytes(), "observed")["id"]
           for t, path in sorted(pkg.sample_paths("base").items())]
    rel = svc.compile(p, ids, pkg.mapping, [])["release_id"]
    svc.activate(p, rel, None, "boss", "시험")
    with pytest.raises(Forbidden):
        svc.obsidian_export(p, "someone")
    name, data = svc.obsidian_export(p, "boss")
    assert name.endswith(".zip") and data[:2] == b"PK"


@pytest.mark.parametrize("edit,code", [
    # 업무 규칙 ①(사용자 승인 2026-12-03): 장비 품목 = 그 장비를 만든 로트의 품목
    ({"units": _replace("P-100,SN-0003,K1,L0002", "P-100,SN-0003,K2,L0002")}, "REF_VALUE_MISMATCH"),  # K2/L0002는 P-200 로트
    # 업무 규칙 ②: 자기 자신에 장착
    ({"units": _append("P-200,SN-9003,K2,L0002"), "assemblies": _append("P-200,SN-9003,P-200,SN-9003")}, "LINK_CYCLE"),
    # 업무 규칙 ②: A→B→A 순환(SN-9001을 자기 하위 부품 SN-0001에 장착)
    ({"assemblies": _append("P-100,SN-0001,P-200,SN-9001")}, "LINK_CYCLE"),
])
def test_business_rules_block_mismatch_and_cycles(core, pkg, edit, code):
    r = run(core, pkg, edit)
    assert r.status == "blocked" and r.compiled.facts is None
    assert code in {i.code for i in r.layer_issues("input")}, [i.to_dict() for i in r.issues]
