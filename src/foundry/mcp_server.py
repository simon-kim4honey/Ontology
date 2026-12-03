"""읽기 전용 제품 MCP 서버(docs/IMPLEMENTATION.md §6, T4).

도구는 셋뿐이다: get_release, run_question, get_evidence. 모두 HTTP와 같은 응용 서비스(FoundryService)를
쓰고, 활성 릴리스만 읽는다. 임의 SQL/SPARQL, 원본 파일 전체, 승인·활성화·복구는 노출하지 않는다.
클로드 코드 개발 세션에 설치하는 MCP 서버와 혼용하지 않는다(이 서버는 제품 데이터 읽기 전용).

mcp 패키지는 선택 의존성이다. MCP를 끄면(이 모듈을 불러오지 않으면) 나머지는 그대로 동작한다.
"""
from __future__ import annotations

import functools
import threading
from pathlib import Path

from foundry.domain.packages import CorePackage
from foundry.questions.runner import QuestionInputError
from foundry.releases.bundle import BundleIntegrityError
from foundry.releases.service import Conflict, Forbidden, FoundryService, NotFound, ServiceError

TOOL_NAMES = ("get_release", "run_question", "get_evidence")


class ReadOnlyTools:
    """MCP와 무관한 읽기 전용 도구 구현(테스트·다른 전송에서도 같은 접근 조건을 쓴다)."""

    def __init__(self, service: FoundryService):
        self.svc = service
        self.lock = threading.Lock()

    def _guard(self, project_id: str) -> dict:
        proj = self.svc.get_project(project_id)
        if proj["security_level"] == "no_external":  # MCP 클라이언트는 외부 모델일 수 있으므로 내주지 않는다
            raise Forbidden("외부 AI 금지 등급 프로젝트는 MCP로 읽을 수 없음")
        return proj

    def _active(self, project_id: str, release_id: str) -> None:
        active = self._guard(project_id)["active_release_id"]
        if active is None:
            raise Conflict("활성 릴리스 없음")
        if release_id != active:
            raise NotFound("활성 릴리스만 읽을 수 있음")

    def get_release(self, project_id: str, release_id: str) -> dict:
        with self.lock:
            self._active(project_id, release_id)
            rel = self.svc.get_release(project_id, release_id)
        m = rel["manifest"]
        return {"id": rel["id"], "active": rel["active"], "validation_status": rel["validation_status"],
                "parent_id": rel["parent_id"], "mapping": m["mapping"], "packages": m["packages"],
                "sources": [{k: s[k] for k in ("logical_table", "key_namespace", "sha256", "records")}
                            for s in m["sources"]],
                "extension": m.get("extension"), "query_contract": m["query_contract"]}

    def run_question(self, project_id: str, question_id: str, params: dict) -> dict:
        with self.lock:
            self._guard(project_id)
            return self.svc.run_question(project_id, question_id, params)

    def get_evidence(self, project_id: str, release_id: str, evidence_id: str) -> dict:
        with self.lock:
            self._active(project_id, release_id)
            return self.svc.get_evidence(project_id, release_id, evidence_id)


def _safe(fn):
    """서비스 오류를 코드·메시지만 담은 도구 오류로 바꾼다(내부 경로·스택 노출 없음)."""
    from mcp.server.mcpserver.exceptions import ToolError

    @functools.wraps(fn)
    def wrapper(*args, **kwargs):
        try:
            return fn(*args, **kwargs)
        except ServiceError as e:
            raise ToolError(f"{e.code}: {e.message}") from None
        except (QuestionInputError, BundleIntegrityError) as e:
            raise ToolError(f"invalid: {e}") from None
    return wrapper


def build_mcp(service: FoundryService):
    import mcp.types as types
    from mcp.server.mcpserver import MCPServer

    tools = ReadOnlyTools(service)
    server = MCPServer("ontology-foundry", instructions=(
        "온톨로지 파운드리 활성 릴리스 읽기 전용 도구. 질문은 고정 계약(Q1~Q7)만 실행하고, "
        "보류(undetermined)는 정답이 아니라 판단 보류다. 결과의 근거 ID로 원천 위치를 확인할 수 있다."))
    ro = types.ToolAnnotations(readOnlyHint=True, destructiveHint=False, idempotentHint=True, openWorldHint=False)

    @server.tool(annotations=ro)
    @_safe
    def get_release(project_id: str, release_id: str) -> dict:
        """활성 릴리스의 검증 상태·매핑·패키지·원천 해시를 돌려준다. 활성 릴리스가 아니면 거부한다."""
        return tools.get_release(project_id, release_id)

    @server.tool(annotations=ro)
    @_safe
    def run_question(project_id: str, question_id: str, params: dict[str, str]) -> dict:
        """활성 릴리스에서 고정 질문(Q1~Q7)을 타입 검증된 입력으로 실행한다. 임의 질의는 받지 않는다."""
        return tools.run_question(project_id, question_id, params)

    @server.tool(annotations=ro)
    @_safe
    def get_evidence(project_id: str, release_id: str, evidence_id: str) -> dict:
        """활성 릴리스의 근거 하나: 원천 위치(레코드·열), 원본 해시, 해당 열 값, 매핑 버전."""
        return tools.get_evidence(project_id, release_id, evidence_id)

    return server


def run_stdio(root: Path, core: CorePackage) -> None:
    build_mcp(FoundryService(root, core)).run("stdio")
