"""로컬 HTTP 경계(docs/IMPLEMENTATION.md §4). 표준 라이브러리만 쓰며 루프백에서만 연다.

- 개발 설정의 단일 사용자: 행위자 ID는 서버가 주입한다(요청 본문으로 바꿀 수 없음).
- 브라우저 교차 출처 요청 방어: 변경 요청은 `X-Foundry-Client` 헤더를 요구하고(교차 출처면 사전 요청에서 막힘),
  Host 헤더가 루프백이 아니면 거부한다(DNS 재바인딩). CORS 헤더는 내지 않는다.
- 오류 바디: code, message, details, request_id. 다른 프로젝트 자원 404, 잘못된 입력 422, 충돌 409, 크기 413.
- 업로드 문자열과 파일명은 데이터로만 다루며 경로는 서버 생성 ID로만 정한다.
- 업종 이름을 코드에 쓰지 않는다: 패키지 목록은 packages/index.json에서 읽는다.
"""
from __future__ import annotations

import base64
import binascii
import hmac
import json
import re
import threading
import uuid
from http import HTTPStatus
from dataclasses import dataclass
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from urllib.parse import parse_qs, urlsplit

from foundry.domain.packages import CorePackage, PackageError, load_index, load_industry
from foundry.providers.models import ProviderCallError, ProviderConfig, make_provider
from foundry.questions.runner import QuestionInputError
from foundry.releases.bundle import BundleIntegrityError
from foundry.releases.service import DEV_ACTOR, FoundryService, Invalid, NotFound, ServiceError, TooLarge
from foundry.validation.regression import ExpectationError

STATIC = Path(__file__).parent / "static"
LOOPBACK = {"127.0.0.1", "::1", "localhost"}
CLIENT_HEADER = "X-Foundry-Client"
MAX_JSON_BYTES = 1_000_000
MIN_PASSWORD_LENGTH = 4  # 사용자 결정(시연용 4자리). 짧은 비밀번호는 아래 실패 제한으로 무차별 대입을 늦춘다
AUTH_FAIL_LIMIT, AUTH_WINDOW_S, AUTH_LOCK_S = 10, 60.0, 300.0


class AuthThrottle:
    """전체 인스턴스 기준 비밀번호 실패 제한. 1분에 10번 틀리면 5분 동안 모든 로그인 시도를 막는다.
    접속 IP는 프록시 헤더로 속일 수 있어 IP별이 아니라 전체 기준으로 센다(시연용 서버라 잠시 막혀도 감수)."""

    def __init__(self, clock=None):
        import time
        self.clock = clock or time.monotonic
        self.failures: list[float] = []
        self.locked_until = 0.0
        self.lock = threading.Lock()

    def locked(self) -> bool:
        with self.lock:
            return self.clock() < self.locked_until

    def fail(self) -> None:
        with self.lock:
            now = self.clock()
            self.failures = [t for t in self.failures if now - t < AUTH_WINDOW_S] + [now]
            if len(self.failures) >= AUTH_FAIL_LIMIT:
                self.locked_until, self.failures = now + AUTH_LOCK_S, []


@dataclass(frozen=True)
class PublicConfig:
    """외부 공개 데모 설정. 비밀번호(HTTP Basic, HTTPS 뒤에서만)와 허용 Host를 반드시 지정한다.
    공개 인스턴스는 합성 데모 프로젝트만 만들 수 있다(고객 데이터 금지)."""
    password: str
    allowed_hosts: frozenset[str]

    def __post_init__(self):
        if len(self.password) < MIN_PASSWORD_LENGTH:
            raise ValueError(f"공개 데모 비밀번호는 {MIN_PASSWORD_LENGTH}자 이상이어야 함")
        if not self.allowed_hosts or any(not h or "*" in h for h in self.allowed_hosts):
            raise ValueError("공개 데모에는 허용할 Host 이름을 정확히 지정해야 함")

    def accepts(self, header: str | None) -> bool:
        if not header or not header.startswith("Basic "):
            return False
        try:
            _, _, given = base64.b64decode(header[6:], validate=True).decode("utf-8").partition(":")
        except (binascii.Error, UnicodeDecodeError, ValueError):
            return False
        return hmac.compare_digest(given.encode("utf-8"), self.password.encode("utf-8"))
STATIC_TYPES = {".html": "text/html; charset=utf-8", ".js": "text/javascript; charset=utf-8",
                ".css": "text/css; charset=utf-8", ".json": "application/json; charset=utf-8",
                ".woff2": "font/woff2"}
ID = r"([A-Za-z0-9][A-Za-z0-9._-]{0,127})"


def _question_order(qid: str) -> tuple:
    """Q1..Q7, DF1.., F1.. 순서(문자열 정렬이면 F가 Q보다 앞선다)."""
    prefix = qid.rstrip("0123456789")
    return ({"Q": 0, "DF": 1}.get(prefix, 2), prefix, int(qid[len(prefix):] or 0))


class App:
    """HTTP와 무관한 라우팅·검증. 테스트는 이 객체를 서버 없이도 쓸 수 있다."""

    def __init__(self, service: FoundryService, actor: str = DEV_ACTOR, provider: ProviderConfig | None = None,
                 demo_only: bool = False):
        self.svc, self.core, self.actor, self.demo_only = service, service.core, actor, demo_only
        self.provider = provider or ProviderConfig()  # 기본: 오프라인 픽스처(외부 호출 없음)
        self.lock = threading.Lock()  # 서비스(SQLite 연결)는 단일 스레드로 다룬다
        index = load_index()
        self.industries = {pid: load_industry(pid) for pid in index["industries"]}
        self.routes = [
            ("GET", r"/packages", self.packages),
            ("GET", rf"/packages/{ID}/samples/{ID}/tables/{ID}", self.sample_table),
            ("GET", rf"/packages/{ID}/knowledge/search", self.knowledge_search),
            ("GET", rf"/packages/{ID}/rule-drafts", self.rule_drafts),
            ("GET", r"/projects", lambda m, q, b: self.svc.list_projects()),
            ("POST", r"/projects", self.create_project),
            ("GET", rf"/projects/{ID}", lambda m, q, b: self.svc.get_project(m[0])),
            ("GET", rf"/projects/{ID}/sources", lambda m, q, b: self.svc.list_sources(m[0])),
            ("POST", rf"/projects/{ID}/runs", self.create_run),
            ("GET", rf"/projects/{ID}/runs/{ID}", lambda m, q, b: self.svc.get_run(m[0], m[1])),
            ("GET", rf"/projects/{ID}/proposals", self.list_proposals),
            ("GET", rf"/projects/{ID}/proposals/{ID}", lambda m, q, b: self.svc.get_proposal(m[0], m[1])),
            ("POST", rf"/projects/{ID}/proposals/{ID}/decisions", self.decide),
            ("POST", rf"/projects/{ID}/review-queue", self.review_queue),
            ("GET", rf"/projects/{ID}/releases", lambda m, q, b: self.svc.list_releases(m[0])),
            ("GET", rf"/projects/{ID}/releases/{ID}", self.get_release),
            ("POST", rf"/projects/{ID}/releases/{ID}/activate", self.activate),
            ("POST", rf"/projects/{ID}/releases/{ID}/rollback", self.rollback),
            ("POST", rf"/projects/{ID}/questions/{ID}/run", self.run_question),
            ("GET", rf"/projects/{ID}/releases/{ID}/evidence/{ID}",
             lambda m, q, b: self.svc.get_evidence(m[0], m[1], m[2])),
            ("GET", rf"/projects/{ID}/trace", self.trace),
            ("GET", rf"/projects/{ID}/export/obsidian", self.obsidian_export),
            ("GET", rf"/projects/{ID}/export/neo4j", self.neo4j_export),
            ("GET", rf"/projects/{ID}/export/protege", self.protege_export),
            ("GET", rf"/projects/{ID}/releases/{ID}/rdf", self.release_rdf),
            ("GET", rf"/projects/{ID}/releases/{ID}/provenance", self.provenance_export),
            ("GET", rf"/projects/{ID}/releases/{ID}/provenance/summary", self.provenance_summary),
            ("GET", rf"/projects/{ID}/graph", self.graph),
            ("GET", rf"/projects/{ID}/graph/neighborhood", self.graph_neighborhood),
            ("GET", rf"/projects/{ID}/graph/search", self.graph_search),
            ("GET", rf"/projects/{ID}/graph/node", self.graph_node),
        ]

    # --- 공통 검증 ---------------------------------------------------------------
    @staticmethod
    def fields(body: object, required: dict, optional: dict | None = None) -> dict:
        """엄격한 JSON 본문: 미지 필드 거부, 타입 확인."""
        optional = optional or {}
        if not isinstance(body, dict):
            raise Invalid("JSON 객체 본문 필요")
        unknown = set(body) - set(required) - set(optional)
        if unknown:
            raise Invalid("알 수 없는 필드", {"fields": sorted(unknown)})
        for name, typ in {**required, **optional}.items():
            if name not in body:
                if name in required:
                    raise Invalid(f"{name} 필요")
                continue
            if not isinstance(body[name], typ) or (typ is int and isinstance(body[name], bool)):
                raise Invalid(f"{name} 타입 오류")
        return body

    def industry(self, package_id: str):
        pkg = self.industries.get(package_id)
        if pkg is None:
            raise NotFound(f"업종 패키지 없음 {package_id}")
        return pkg

    # --- 패키지 -------------------------------------------------------------------
    def packages(self, m, q, b) -> dict:
        questions = [{**{k: c[k] for k in ("id", "question_ko", "inputs", "returns", "empty_result")},
                      "requires_tables": c.get("requires_tables", [])}
                     for _, c in sorted(self.core.questions.items(), key=lambda kv: _question_order(kv[0]))]
        inds = []
        for pid, pkg in self.industries.items():
            samples = [{"name": name, "key_namespace": s["key_namespace"], "tables": sorted(s["tables"]),
                        "note": s.get("note", ""), "has_coverage": bool(s.get("coverage"))}
                       for name, s in pkg.manifest["samples"].items()]
            inds.append({"id": pid, "version": pkg.manifest["version"], "project_mode": pkg.manifest["project_mode"],
                         "origin": pkg.manifest["origin"], "disclaimer": pkg.manifest.get("disclaimer", ""),
                         "default_sample": pkg.manifest.get("default_sample"), "samples": samples,
                         "knowledge": bool(pkg.manifest.get("knowledge")),
                         "mapping": {"id": pkg.mapping["mapping_id"], "version": pkg.mapping["version"],
                                     "columns": pkg.mapping["columns"], "enum_tables": pkg.mapping["enum_tables"]}})
        return {"core": {"id": self.core.package_id, "version": self.core.version, "questions": questions,
                         "tables": [t["name"] for t in self.core.constraints["tables"]]},
                "industries": inds}

    def sample_table(self, m, q, b) -> tuple[str, bytes]:
        pkg = self.industry(m[0])
        paths = pkg.sample_paths(m[1]) if m[1] in pkg.manifest["samples"] else {}
        if m[2] not in paths:
            raise NotFound("샘플 표 없음")
        return "text/csv; charset=utf-8", paths[m[2]].read_bytes()

    # --- 프로젝트·원천 ----------------------------------------------------------------
    def create_project(self, m, q, b):
        body = self.fields(b, {"name": str, "mode": str})
        if self.demo_only and body["mode"] != "demo":
            raise _Forbidden("공개 데모에서는 합성 데이터(데모) 프로젝트만 만들 수 있음")
        return HTTPStatus.CREATED, self.svc.create_project(body["name"], body["mode"])

    def upload_source(self, project_id: str, query: dict, data: bytes):
        def one(name: str) -> str:
            values = query.get(name, [])
            if len(values) != 1 or not values[0]:
                raise Invalid(f"쿼리 매개변수 {name} 필요")
            return values[0]
        unknown = set(query) - {"logical_table", "key_namespace", "origin"}
        if unknown:
            raise Invalid("알 수 없는 쿼리 매개변수", {"params": sorted(unknown)})
        return HTTPStatus.CREATED, self.svc.add_source(project_id, one("logical_table"), one("key_namespace"), data,
                                                       one("origin"))

    # --- 실행 ---------------------------------------------------------------------
    def create_run(self, m, q, b):
        body = self.fields(b, {"intent": str, "source_ids": list, "industry_package": str, "package_versions": dict},
                           {"proposal_revisions": list, "coverage": dict, "sample": str})
        pkg = self.industry(body["industry_package"])
        want = {self.core.package_id: self.core.version, pkg.package_id: pkg.manifest["version"]}
        if body["package_versions"] != want:  # 스냅샷에 고정할 패키지 버전이 서버와 다르면 충돌
            raise _Conflict("패키지 버전 불일치", {"server": want})
        if not all(isinstance(s, str) for s in body["source_ids"]) or not body["source_ids"]:
            raise Invalid("source_ids는 문자열 목록")
        if body["intent"] == "propose":
            if set(body) - {"intent", "source_ids", "industry_package", "package_versions"}:
                raise Invalid("propose에는 후보 리비전·확인 범위를 지정하지 않음")
            fixture = pkg.manifest.get("proposal_fixture")
            if self.provider.provider == "offline" and not fixture:
                raise Invalid("이 패키지에는 오프라인 후보 픽스처가 없음")
            try:
                provider = make_provider(self.provider, pkg.root / fixture if fixture else None)
            except ProviderCallError as e:
                raise _Unavailable("후보 제공자를 쓸 수 없음", {"reason": str(e)}) from None
            return HTTPStatus.CREATED, self.svc.propose(m[0], body["source_ids"], provider,
                                                        base_mapping=pkg.mapping)
        if body["intent"] != "compile":
            raise Invalid("intent는 propose 또는 compile")
        revisions = []
        for r in body.get("proposal_revisions", []):
            r = self.fields(r, {"id": str, "revision": int})
            revisions.append((r["id"], r["revision"]))
        coverage, datasets, files = body.get("coverage"), None, None
        if "sample" in body:  # 데모 전용: 패키지 샘플의 확인 범위·회귀 정답을 쓴다
            if self.svc.get_project(m[0])["mode"] != "demo" or body["sample"] not in pkg.manifest["samples"]:
                raise Invalid("sample은 데모 프로젝트에서 패키지 샘플 이름으로만 쓸 수 있음")
            if coverage is not None:
                raise Invalid("sample과 coverage를 함께 지정할 수 없음")
            coverage = pkg.coverage(body["sample"])
            datasets, files = pkg.regression_datasets(body["sample"]), pkg.expectation_files(body["sample"])
        extra = [{"id": pkg.package_id, "version": pkg.manifest["version"], "content_sha256": pkg.content_sha256}]
        return HTTPStatus.CREATED, self.svc.compile(m[0], body["source_ids"], pkg.mapping, revisions,
                                                    coverage=coverage, regression_dataset=datasets,
                                                    extra_packages=extra, expectation_files=files)

    # --- R2a 지식 문서 근거 검색·규칙 초안(읽기 전용) -----------------------------------------
    def knowledge_search(self, m, q, b):
        from foundry.knowledge.service import KnowledgeUnavailable, knowledge_search
        text = self.one_param(q, "q")
        if len(text) > 300:
            raise Invalid("질문은 300자 이하")
        try:
            return knowledge_search(self.core, self.industry(m[0]), text)
        except KnowledgeUnavailable as e:
            raise Invalid(str(e)) from None

    def rule_drafts(self, m, q, b):
        from foundry.knowledge.service import KnowledgeUnavailable, rule_drafts
        unknown = set(q) - {"sample"}
        if unknown:
            raise Invalid("알 수 없는 쿼리 매개변수", {"params": sorted(unknown)})
        pkg = self.industry(m[0])
        sample = q.get("sample", [None])[0]
        if sample is not None and sample not in pkg.manifest["samples"]:
            raise Invalid("없는 샘플")
        try:
            return rule_drafts(self.core, pkg, sample)
        except KnowledgeUnavailable as e:
            raise Invalid(str(e)) from None

    # --- 검토 ---------------------------------------------------------------------
    def review_queue(self, m, q, b):
        """Q8: 후보별 업무 영향(가정 계산). 상태를 바꾸지 않는다."""
        body = self.fields(b, {"source_ids": list, "industry_package": str}, {"sample": str})
        if not all(isinstance(s, str) for s in body["source_ids"]) or not body["source_ids"]:
            raise Invalid("source_ids는 문자열 목록")
        pkg = self.industry(body["industry_package"])
        coverage = None
        if "sample" in body:
            if self.svc.get_project(m[0])["mode"] != "demo" or body["sample"] not in pkg.manifest["samples"]:
                raise Invalid("sample은 데모 프로젝트에서 패키지 샘플 이름으로만 쓸 수 있음")
            coverage = pkg.coverage(body["sample"])
        return self.svc.review_queue(m[0], body["source_ids"], pkg.mapping, coverage)

    def list_proposals(self, m, q, b):
        unknown = set(q) - {"run_id"}
        if unknown:
            raise Invalid("알 수 없는 쿼리 매개변수", {"params": sorted(unknown)})
        return self.svc.list_proposals(m[0], q.get("run_id", [None])[0])

    def decide(self, m, q, b):
        body = self.fields(b, {"expected_revision": int, "action": str}, {"note": str, "evidence_ids": list})
        return HTTPStatus.CREATED, self.svc.decide(m[0], m[1], body["expected_revision"], body["action"], self.actor,
                                                   body.get("note", ""), body.get("evidence_ids"))

    # --- 릴리스 --------------------------------------------------------------------
    def get_release(self, m, q, b):
        unknown = set(q) - {"against"}
        if unknown:
            raise Invalid("알 수 없는 쿼리 매개변수", {"params": sorted(unknown)})
        return self.svc.get_release(m[0], m[1], q.get("against", [None])[0])

    def _pointer(self, b) -> dict:
        body = self.fields(b, {"expected_active_id": (str, type(None)), "reason": str})
        return body

    def activate(self, m, q, b):
        body = self._pointer(b)
        return self.svc.activate(m[0], m[1], body["expected_active_id"], self.actor, body["reason"])

    def rollback(self, m, q, b):
        body = self._pointer(b)
        return self.svc.rollback(m[0], m[1], body["expected_active_id"], self.actor, body["reason"])

    def run_question(self, m, q, b):
        body = self.fields(b, {"params": dict})
        return self.svc.run_question(m[0], m[1], body["params"])

    # --- 관계 그림·옵시디언 내보내기(V1, 활성 릴리스만 읽음) -------------------------
    def trace(self, m, q, b):
        unknown = set(q) - {"focus"}
        if unknown:
            raise Invalid("알 수 없는 쿼리 매개변수", {"params": sorted(unknown)})
        return self.svc.trace(m[0], q.get("focus", [None])[0])

    def obsidian_export(self, m, q, b):
        if q:
            raise Invalid("알 수 없는 쿼리 매개변수", {"params": sorted(q)})
        _, data = self.svc.obsidian_export(m[0], self.actor)
        return HTTPStatus.OK, ("application/zip", data)

    def neo4j_export(self, m, q, b):
        if q:
            raise Invalid("알 수 없는 쿼리 매개변수", {"params": sorted(q)})
        _, data = self.svc.neo4j_export(m[0], self.actor)
        return HTTPStatus.OK, ("application/zip", data)

    # --- U2 그래프 탭·RDF 받기 ---------------------------------------------------------------
    @staticmethod
    def one_param(q: dict, name: str) -> str:
        unknown = set(q) - {name}
        if unknown:
            raise Invalid("알 수 없는 쿼리 매개변수", {"params": sorted(unknown)})
        values = q.get(name, [])
        if len(values) != 1 or not values[0] or len(values[0]) > 2000:
            raise Invalid(f"쿼리 매개변수 {name} 하나가 필요해요")
        return values[0]

    def graph(self, m, q, b):
        if q:
            raise Invalid("알 수 없는 쿼리 매개변수", {"params": sorted(q)})
        return self.svc.graph_summary(m[0])

    def graph_neighborhood(self, m, q, b):
        return self.svc.graph_neighborhood(m[0], self.one_param(q, "focus"))

    def graph_search(self, m, q, b):
        return self.svc.graph_search(m[0], self.one_param(q, "q"))

    def graph_node(self, m, q, b):
        return self.svc.graph_node(m[0], self.one_param(q, "iri"))

    def provenance_export(self, m, q, b):
        if q:
            raise Invalid("알 수 없는 쿼리 매개변수", {"params": sorted(q)})
        _, data = self.svc.provenance_export(m[0], m[1], self.actor)
        return HTTPStatus.OK, ("application/zip", data)

    def provenance_summary(self, m, q, b):
        if q:
            raise Invalid("알 수 없는 쿼리 매개변수", {"params": sorted(q)})
        return self.svc.provenance_summary(m[0], m[1])

    def release_rdf(self, m, q, b):
        if q:
            raise Invalid("알 수 없는 쿼리 매개변수", {"params": sorted(q)})
        _, data = self.svc.release_rdf(m[0], m[1], self.actor)
        return HTTPStatus.OK, ("application/zip", data)

    def protege_export(self, m, q, b):
        if q:
            raise Invalid("알 수 없는 쿼리 매개변수", {"params": sorted(q)})
        _, data = self.svc.protege_export(m[0], self.actor)
        return HTTPStatus.OK, ("application/zip", data)

    # --- 분기 ---------------------------------------------------------------------
    def dispatch(self, method: str, path: str, query: dict, body: object):
        for meth, pattern, fn in self.routes:
            mt = re.fullmatch(pattern, path)
            if mt:
                if meth != method:
                    continue
                with self.lock:
                    out = fn(mt.groups(), query, body)
                return out if isinstance(out, tuple) and isinstance(out[0], HTTPStatus) else (HTTPStatus.OK, out)
        if any(re.fullmatch(p, path) for _, p, _ in self.routes):
            raise _MethodNotAllowed("허용되지 않은 메서드")
        raise NotFound("경로 없음")


class _Conflict(ServiceError):
    status, code = 409, "conflict"


class _MethodNotAllowed(ServiceError):
    status, code = 405, "method_not_allowed"


class _Forbidden(ServiceError):
    status, code = 403, "forbidden"


class _Unavailable(ServiceError):
    status, code = 503, "provider_unavailable"


def error_body(e: Exception, request_id: str) -> tuple[int, dict]:
    if isinstance(e, ServiceError):
        return e.status, {"code": e.code, "message": e.message, "details": e.details, "request_id": request_id}
    if isinstance(e, BundleIntegrityError):
        return 409, {"code": "integrity", "message": str(e), "details": {}, "request_id": request_id}
    if isinstance(e, (QuestionInputError, PackageError, ExpectationError)):
        return 422, {"code": "invalid", "message": str(e), "details": {}, "request_id": request_id}
    return 500, {"code": "internal", "message": "서버 내부 오류", "details": {}, "request_id": request_id}


def make_handler(app: App, public: PublicConfig | None = None):
    allowed_hosts = LOOPBACK | (public.allowed_hosts if public else frozenset())
    throttle = AuthThrottle()

    class Handler(BaseHTTPRequestHandler):
        server_version = "foundry-local"
        sys_version = ""

        def log_message(self, fmt, *args):  # 원문·키를 로그에 남기지 않는다
            return

        def _send(self, status: int, payload: bytes, ctype: str, request_id: str,
                  extra: dict[str, str] | None = None) -> None:
            self.send_response(status)
            for k, v in (extra or {}).items():
                self.send_header(k, v)
            if public:
                self.send_header("Strict-Transport-Security", "max-age=31536000")
            self.send_header("Content-Type", ctype)
            self.send_header("Content-Length", str(len(payload)))
            self.send_header("X-Request-Id", request_id)
            self.send_header("X-Content-Type-Options", "nosniff")
            self.send_header("Cache-Control", "no-store")
            if ctype.startswith("text/html"):
                self.send_header("Content-Security-Policy",
                                 "default-src 'self'; script-src 'self'; style-src 'self'; frame-ancestors 'none'")
            self.end_headers()
            self.wfile.write(payload)

        def _json(self, status: int, obj, request_id: str) -> None:
            self._send(status, json.dumps(obj, ensure_ascii=False).encode("utf-8"),
                       "application/json; charset=utf-8", request_id)

        def _handle(self, method: str) -> None:
            request_id = uuid.uuid4().hex
            try:
                host = (self.headers.get("Host") or "").rsplit(":", 1)[0].strip("[]")
                if host not in allowed_hosts:
                    raise _Forbidden("허용되지 않은 Host")
                url = urlsplit(self.path)
                if url.path == "/healthz" and method == "GET":  # 데이터 없는 상태 확인(배포 플랫폼용)
                    self._send(200, b"ok", "text/plain; charset=utf-8", request_id)
                    return
                if public and throttle.locked():
                    self._send(429, "비밀번호를 여러 번 틀려 잠시 막았어요. 5분 뒤 다시 시도해 주세요".encode("utf-8"),
                               "text/plain; charset=utf-8", request_id, {"Retry-After": str(int(AUTH_LOCK_S))})
                    return
                if public and not public.accepts(self.headers.get("Authorization")):
                    if self.headers.get("Authorization"):  # 처음 접속(자격 없음)은 실패로 세지 않는다
                        throttle.fail()
                    self._send(401, "비밀번호가 필요해요".encode("utf-8"), "text/plain; charset=utf-8", request_id,
                               {"WWW-Authenticate": 'Basic realm="ontology-foundry demo", charset="UTF-8"'})
                    return
                query = parse_qs(url.query, keep_blank_values=True)
                if method == "GET" and (url.path == "/" or url.path.startswith("/static/")):
                    name = "index.html" if url.path == "/" else url.path[len("/static/"):]
                    target = (STATIC / name).resolve()
                    if target.parent != STATIC.resolve() or not target.is_file() or target.suffix not in STATIC_TYPES:
                        raise NotFound("정적 파일 없음")
                    self._send(200, target.read_bytes(), STATIC_TYPES[target.suffix], request_id)
                    return
                body: object = None
                if method == "POST":
                    if self.headers.get(CLIENT_HEADER) != "ui":
                        raise _Forbidden(f"{CLIENT_HEADER} 헤더 필요")
                    length = int(self.headers.get("Content-Length") or 0)
                    mt = re.fullmatch(rf"/projects/{ID}/sources", url.path)
                    if mt:  # 원천 업로드: 본문은 CSV 바이트 그대로
                        limit = app.core.constraints["limits"]["max_file_bytes"]
                        if length > limit:
                            raise TooLarge(f"{length} bytes > {limit}")
                        data = self.rfile.read(length)
                        with app.lock:
                            status, out = app.upload_source(mt.group(1), query, data)
                        self._json(status, out, request_id)
                        return
                    if length > MAX_JSON_BYTES:
                        raise TooLarge("JSON 본문이 너무 큼")
                    if not (self.headers.get("Content-Type") or "").startswith("application/json"):
                        raise Invalid("Content-Type: application/json 필요")
                    try:
                        body = json.loads(self.rfile.read(length) or b"null")
                    except (ValueError, UnicodeDecodeError):
                        raise Invalid("JSON 해석 실패") from None
                status, out = app.dispatch(method, url.path, query, body)
                if isinstance(out, tuple):  # (content-type, bytes)
                    self._send(status, out[1], out[0], request_id)
                else:
                    self._json(status, out, request_id)
            except Exception as e:  # noqa: BLE001 - 모든 오류는 정해진 바디로
                status, payload = error_body(e, request_id)
                self._json(status, payload, request_id)

        def do_GET(self):  # noqa: N802
            self._handle("GET")

        def do_POST(self):  # noqa: N802
            self._handle("POST")

        def do_PUT(self):  # noqa: N802
            self._handle("PUT")

        def do_DELETE(self):  # noqa: N802
            self._handle("DELETE")

    return Handler


def make_server(root: Path, core: CorePackage, host: str = "127.0.0.1", port: int = 8765,
                provider: ProviderConfig | None = None, public: PublicConfig | None = None) -> ThreadingHTTPServer:
    if host not in LOOPBACK and public is None:
        raise ValueError("개발 인스턴스는 루프백에서만 연다(외부 공개는 비밀번호·허용 Host가 있는 공개 데모 설정 필요)")
    app = App(FoundryService(root, core), provider=provider, demo_only=public is not None)
    server = ThreadingHTTPServer((host, port), make_handler(app, public))
    server.app = app  # type: ignore[attr-defined]
    return server
