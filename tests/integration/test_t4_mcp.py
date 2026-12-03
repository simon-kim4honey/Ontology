"""T4: 읽기 전용 제품 MCP. 도구 3개만, 활성 릴리스만 읽고, 쓰기·임의 질의는 없다.

mcp 패키지가 없으면(=MCP를 끄면) 이 파일만 건너뛰고 나머지 테스트는 그대로 통과한다.
"""
import asyncio
import json

import pytest

pytest.importorskip("mcp")

from mcp.server.mcpserver.exceptions import ToolError  # noqa: E402

from foundry.domain.packages import load_core, load_industry  # noqa: E402
from foundry.mcp_server import TOOL_NAMES, build_mcp  # noqa: E402
from foundry.releases.service import FoundryService  # noqa: E402

ACTOR = "local-dev"


@pytest.fixture()
def setup(tmp_path):
    core = load_core()
    pkg = load_industry("defense-demo")
    svc = FoundryService(tmp_path, core)
    p = svc.create_project("방산", "demo")["id"]
    ns = pkg.sample_key_namespace("base")
    ids = [svc.add_source(p, t, ns, path.read_bytes(), "synthetic")["id"]
           for t, path in sorted(pkg.sample_paths("base").items())]
    r1 = svc.compile(p, ids, pkg.mapping, [], coverage=pkg.coverage("base"))["release_id"]
    r2 = svc.compile(p, ids, pkg.mapping, [], coverage=pkg.coverage("base"))["release_id"]
    svc.activate(p, r1, None, ACTOR, "기준")
    return svc, p, r1, r2


def call(server, name, args):
    res = asyncio.run(server.call_tool(name, args))
    assert not res.is_error, res.content
    return json.loads(res.content[0].text)


def test_exactly_three_read_only_tools(setup):
    svc, *_ = setup
    tools = asyncio.run(build_mcp(svc).list_tools())
    assert sorted(t.name for t in tools) == sorted(TOOL_NAMES)
    for t in tools:
        a = t.annotations
        assert a.read_only_hint is True and a.destructive_hint is False and a.open_world_hint is False
        props = set(t.input_schema["properties"])
        assert not props & {"sql", "sparql", "query", "path", "file"}, t.name


def test_tools_read_active_release_through_service(setup):
    svc, p, r1, _ = setup
    server = build_mcp(svc)
    rel = call(server, "get_release", {"project_id": p, "release_id": r1})
    assert rel["active"] is True and rel["validation_status"] == "validated" and len(rel["sources"]) == 13  # 방산: 일련번호·장착 표 포함
    ans = call(server, "run_question", {"project_id": p, "question_id": "Q7",
                                        "params": {"material_id": "M-COIL", "material_lot_id": "H24001"}})
    assert ans["release_id"] == r1 and {(r["site_id"], r["lot_id"]) for r in ans["rows"]} == {("K1", "L0001"),
                                                                                              ("K2", "L0001")}
    ev = call(server, "get_evidence", {"project_id": p, "release_id": r1, "evidence_id": ans["evidence_refs"][0]})
    assert ev["source_values"] and len(ev["content_sha256"]) == 64


def test_non_active_release_other_project_and_bad_input_are_refused(setup):
    svc, p, r1, r2 = setup
    server = build_mcp(svc)
    other = svc.create_project("다른", "demo")["id"]
    ans = call(server, "run_question", {"project_id": p, "question_id": "Q1", "params": {"site_id": "K1", "lot_id": "L0001"}})
    for name, args in [
        ("get_release", {"project_id": p, "release_id": r2}),                    # 대기 릴리스
        ("get_evidence", {"project_id": p, "release_id": r2, "evidence_id": ans["evidence_refs"][0]}),
        ("get_release", {"project_id": other, "release_id": r1}),                # 다른 프로젝트
        ("run_question", {"project_id": other, "question_id": "Q1", "params": {"site_id": "K1", "lot_id": "L0001"}}),
        ("run_question", {"project_id": p, "question_id": "Q9", "params": {}}),   # 계약에 없는 질문
        ("run_question", {"project_id": p, "question_id": "Q4", "params": {"as_of": "not-a-time"}}),
    ]:
        with pytest.raises(ToolError):
            asyncio.run(server.call_tool(name, args))
    assert svc.get_project(p)["active_release_id"] == r1  # 읽기만 했으므로 그대로
