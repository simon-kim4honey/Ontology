"""응용 서비스: 프로젝트·원천·후보 검토·컴파일·릴리스 활성 포인터(docs/IMPLEMENTATION.md §3–4).

HTTP·모델 SDK와 무관하다(T3에서 HTTP 경계가 이 서비스를 호출한다). 저장은 SQLite + 파일.
- 원본/산출물은 같은 파일 시스템에서 임시 파일 작성 후 원자적으로 이동하고, 그 뒤 DB 트랜잭션으로 참조를 기록한다.
- 활성 포인터는 기대 활성 ID를 지정한 비교-교환으로만 바뀐다(불일치는 409). 중도 실패 시 포인터를 건드리지 않는다.
- 복구는 같은 프로젝트의 과거 승인(활성화된 적 있는) 릴리스의 해시를 재검증한 뒤 포인터만 되돌린다.
- 미승인·무근거·가설 후보는 컴파일 입력이 될 수 없다(approval 층 차단 → 릴리스 없음).
"""
from __future__ import annotations

import hashlib
import json
import os
import sqlite3
import tempfile
from datetime import datetime, timezone
from pathlib import Path

from rdflib import RDF

from foundry.domain.model import ALLOWED_ORIGIN, Issue, Project, SourceInput
from foundry.domain.packages import CorePackage
from foundry.ingest.csv_input import parse_csv
from foundry.mapping.candidates import CandidateError, parse_candidate, to_payload
from foundry.mapping.extension import assemble
from foundry.pipeline import DEFAULT_DATA_BASE, run_pipeline, write_run
from foundry.providers.base import ProposalProvider, build_request, request_candidates
from foundry.questions.runner import QuestionRunner
from foundry.releases import impact, provenance, review_queue
from foundry.releases.bundle import BundleIntegrityError, dumps, get_evidence, load_bundle
from foundry.visual import graph_view, neo4j_export, obsidian, protege_export

DEV_ACTOR = "local-dev"  # 루프백 단일 사용자 개발 설정에서 서버가 주입하는 로컬 사용자 ID

SCHEMA = """
PRAGMA foreign_keys = ON;
CREATE TABLE IF NOT EXISTS seq (name TEXT PRIMARY KEY, value INTEGER NOT NULL);
CREATE TABLE IF NOT EXISTS project (
  id TEXT PRIMARY KEY, name TEXT NOT NULL, mode TEXT NOT NULL CHECK (mode IN ('demo', 'customer')),
  active_release_id TEXT REFERENCES release(id), created_at TEXT NOT NULL);
CREATE TABLE IF NOT EXISTS source_asset (
  id TEXT PRIMARY KEY, project_id TEXT NOT NULL REFERENCES project(id), sha256 TEXT NOT NULL,
  origin TEXT NOT NULL CHECK (origin IN ('synthetic', 'observed')), logical_table TEXT NOT NULL,
  key_namespace TEXT NOT NULL, path TEXT NOT NULL,
  UNIQUE (project_id, logical_table, key_namespace, sha256));
CREATE TABLE IF NOT EXISTS run (
  id TEXT PRIMARY KEY, project_id TEXT NOT NULL REFERENCES project(id),
  intent TEXT NOT NULL CHECK (intent IN ('propose', 'compile')), input_hash TEXT,
  status TEXT NOT NULL CHECK (status IN ('created', 'compiling', 'validated', 'blocked', 'failed')),
  report_ref TEXT, meta TEXT NOT NULL);
CREATE TABLE IF NOT EXISTS evidence_ref (
  project_id TEXT NOT NULL REFERENCES project(id), id TEXT NOT NULL, run_id TEXT REFERENCES run(id),
  asset_id TEXT, content_sha256 TEXT, locator TEXT NOT NULL,
  basis TEXT NOT NULL CHECK (basis IN ('source_observed', 'reviewer_confirmed')),
  PRIMARY KEY (project_id, id));
CREATE TABLE IF NOT EXISTS proposal (
  id TEXT NOT NULL, project_id TEXT NOT NULL REFERENCES project(id), run_id TEXT NOT NULL REFERENCES run(id),
  revision INTEGER NOT NULL CHECK (revision >= 1), kind TEXT NOT NULL, basis TEXT NOT NULL,
  state TEXT NOT NULL CHECK (state IN ('proposed', 'needs_answer', 'approved', 'rejected')),
  payload TEXT NOT NULL, PRIMARY KEY (id, revision));
CREATE TABLE IF NOT EXISTS decision (
  id TEXT PRIMARY KEY, project_id TEXT NOT NULL REFERENCES project(id), actor TEXT NOT NULL,
  proposal_id TEXT NOT NULL, revision INTEGER NOT NULL,
  action TEXT NOT NULL CHECK (action IN ('approve', 'reject', 'answer', 'intake_reject')),
  note TEXT, evidence TEXT NOT NULL, at TEXT NOT NULL,
  FOREIGN KEY (proposal_id, revision) REFERENCES proposal(id, revision));
CREATE TABLE IF NOT EXISTS mapping_version (
  project_id TEXT NOT NULL REFERENCES project(id), mapping_id TEXT NOT NULL, version TEXT NOT NULL,
  sha256 TEXT NOT NULL, PRIMARY KEY (project_id, mapping_id, version), UNIQUE (project_id, mapping_id, sha256));
CREATE TABLE IF NOT EXISTS release (
  id TEXT PRIMARY KEY, project_id TEXT NOT NULL REFERENCES project(id), run_id TEXT NOT NULL REFERENCES run(id),
  parent_id TEXT REFERENCES release(id), manifest_ref TEXT NOT NULL, validation_ref TEXT NOT NULL,
  approval_state TEXT NOT NULL CHECK (approval_state IN ('pending', 'approved')));
CREATE TABLE IF NOT EXISTS release_event (
  id INTEGER PRIMARY KEY AUTOINCREMENT, project_id TEXT NOT NULL REFERENCES project(id), actor TEXT NOT NULL,
  from_id TEXT, to_id TEXT NOT NULL, action TEXT NOT NULL CHECK (action IN ('activate', 'rollback')),
  reason TEXT NOT NULL, at TEXT NOT NULL);
"""


def canonical_turtle(g) -> bytes:
    """같은 그래프면 같은 바이트(정렬된 N-Triples를 다시 읽어 Turtle로)."""
    from rdflib import Graph as _G
    from foundry.releases.bundle import canonical_nt
    fixed = _G()
    for prefix, ns in sorted(g.namespaces()):
        fixed.bind(prefix, ns)
    fixed.parse(data=canonical_nt(g).decode("utf-8"), format="nt")
    return fixed.serialize(format="turtle").encode("utf-8")


class ServiceError(Exception):
    status = 400
    code = "error"

    def __init__(self, message: str, details: dict | None = None):
        super().__init__(message)
        self.message, self.details = message, details or {}


class NotFound(ServiceError):
    status, code = 404, "not_found"


class Invalid(ServiceError):
    status, code = 422, "invalid"


class Conflict(ServiceError):
    status, code = 409, "conflict"


class Forbidden(ServiceError):
    status, code = 403, "forbidden"


class TooLarge(ServiceError):
    status, code = 413, "too_large"


def _now() -> str:
    return datetime.now(timezone.utc).strftime("%Y-%m-%dT%H:%M:%S.%fZ")


def _atomic_write(path: Path, data: bytes) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    fd, tmp = tempfile.mkstemp(dir=path.parent, prefix=".tmp-")
    try:
        with os.fdopen(fd, "wb") as f:
            f.write(data)
            f.flush()
            os.fsync(f.fileno())
        os.replace(tmp, path)
    except BaseException:
        Path(tmp).unlink(missing_ok=True)
        raise


class FoundryService:
    def __init__(self, root: Path, core: CorePackage, *, reviewers: set[str] | None = None,
                 approvers: set[str] | None = None, data_base: str = DEFAULT_DATA_BASE, clock=_now):
        self.root, self.core, self.data_base, self.clock = Path(root), core, data_base, clock
        self.reviewers = reviewers if reviewers is not None else {DEV_ACTOR}
        self.approvers = approvers if approvers is not None else {DEV_ACTOR}
        self.root.mkdir(parents=True, exist_ok=True)
        self.db = sqlite3.connect(self.root / "foundry.sqlite3", isolation_level=None, check_same_thread=False)
        self.db.row_factory = sqlite3.Row
        self.db.executescript(SCHEMA)
        self._graph_models: dict[tuple[str, str], obsidian.VaultModel] = {}  # U2: (프로젝트, 릴리스) → 모델

    # --- 공통 ----------------------------------------------------------------
    def _tx(self):
        return _Tx(self.db)

    def _next(self, name: str, prefix: str) -> str:
        self.db.execute("INSERT INTO seq(name, value) VALUES (?, 1) ON CONFLICT(name) DO UPDATE SET value = value + 1",
                        (name,))
        n = self.db.execute("SELECT value FROM seq WHERE name = ?", (name,)).fetchone()[0]
        return f"{prefix}{n}"

    def _project(self, project_id: str) -> sqlite3.Row:
        row = self.db.execute("SELECT * FROM project WHERE id = ?", (project_id,)).fetchone()
        if row is None:
            raise NotFound(f"프로젝트 없음 {project_id}")
        return row

    def _require(self, actor: str, allowed: set[str], what: str) -> None:
        if actor not in allowed:
            raise Forbidden(f"{actor}에게 {what} 권한 없음")

    # --- 프로젝트·원천 --------------------------------------------------------
    def create_project(self, name: str, mode: str) -> dict:
        if mode not in ALLOWED_ORIGIN:
            raise Invalid(f"mode는 demo 또는 customer (받은 값 {mode!r})")
        if not name or len(name) > 200:
            raise Invalid("name 필요(200자 이하)")
        with self._tx():
            pid = self._next("project", "p")
            self.db.execute("INSERT INTO project(id, name, mode, active_release_id, created_at) VALUES (?,?,?,?,?)",
                            (pid, name, mode, None, self.clock()))
        return self.get_project(pid)

    def list_projects(self) -> list[dict]:
        return [self.get_project(r["id"]) for r in self.db.execute("SELECT id FROM project ORDER BY created_at, id")]

    def list_sources(self, project_id: str) -> list[dict]:
        self._project(project_id)
        return [{"id": r["id"], "logical_table": r["logical_table"], "key_namespace": r["key_namespace"],
                 "origin": r["origin"], "sha256": r["sha256"]}
                for r in self.db.execute("SELECT * FROM source_asset WHERE project_id=? ORDER BY rowid", (project_id,))]

    def list_proposals(self, project_id: str, run_id: str | None = None) -> list[dict]:
        self._project(project_id)
        sql = "SELECT DISTINCT id FROM proposal WHERE project_id=?" + (" AND run_id=?" if run_id else "")
        ids = [r["id"] for r in self.db.execute(sql, (project_id, run_id) if run_id else (project_id,))]
        return [self.get_proposal(project_id, i) for i in sorted(ids, key=lambda x: int(x.split("-")[-1]))]

    def list_releases(self, project_id: str) -> list[dict]:
        proj = self._project(project_id)
        out = []
        for r in self.db.execute("SELECT * FROM release WHERE project_id=? ORDER BY rowid", (project_id,)):
            out.append({"id": r["id"], "run_id": r["run_id"], "parent_id": r["parent_id"],
                        "approval_state": r["approval_state"], "active": r["id"] == proj["active_release_id"]})
        return out

    def get_project(self, project_id: str) -> dict:
        r = self._project(project_id)
        return {"id": r["id"], "name": r["name"], "mode": r["mode"], "active_release_id": r["active_release_id"]}

    def add_source(self, project_id: str, logical_table: str, key_namespace: str, data: bytes, origin: str) -> dict:
        proj = self._project(project_id)
        if self.core.table(logical_table) is None:
            raise Invalid(f"논리 입력 아님 {logical_table}")
        if origin != ALLOWED_ORIGIN[proj["mode"]]:
            raise Invalid(f"{proj['mode']} 프로젝트에는 {ALLOWED_ORIGIN[proj['mode']]} 입력만 허용")
        if not key_namespace or len(key_namespace) > 128:
            raise Invalid("key_namespace 필요")
        limit = self.core.constraints["limits"]["max_file_bytes"]
        if len(data) > limit:
            raise TooLarge(f"{len(data)} bytes > {limit}")
        sha = hashlib.sha256(data).hexdigest()
        row = self.db.execute("SELECT id FROM source_asset WHERE project_id=? AND logical_table=? AND key_namespace=? "
                              "AND sha256=?", (project_id, logical_table, key_namespace, sha)).fetchone()
        if row:
            return {"id": row["id"], "sha256": sha}
        with self._tx():
            sid = self._next("source", "s")
            rel = f"projects/{project_id}/sources/{sid}.csv"  # 경로는 서버 생성 ID로만 결정
            _atomic_write(self.root / rel, data)
            self.db.execute("INSERT INTO source_asset VALUES (?,?,?,?,?,?,?)",
                            (sid, project_id, sha, origin, logical_table, key_namespace, rel))
        return {"id": sid, "sha256": sha}

    def _sources(self, project_id: str, source_ids: list[str]) -> list[SourceInput]:
        out = []
        for sid in source_ids:
            r = self.db.execute("SELECT * FROM source_asset WHERE id=? AND project_id=?", (sid, project_id)).fetchone()
            if r is None:
                raise NotFound(f"원천 없음 {sid}")
            data = (self.root / r["path"]).read_bytes()
            if hashlib.sha256(data).hexdigest() != r["sha256"]:
                raise BundleIntegrityError(f"원천 {sid} 해시 불일치")
            out.append(SourceInput(r["logical_table"], data, r["origin"], r["key_namespace"]))
        return out

    # --- 후보 제안·검토 ---------------------------------------------------------
    def propose(self, project_id: str, source_ids: list[str], provider: ProposalProvider,
                base_mapping: dict | None = None) -> dict:
        proj = self._project(project_id)
        config = getattr(provider, "config", None)
        if proj["mode"] == "customer" and getattr(provider, "external", False) and \
                not getattr(config, "allow_customer_data", False):
            # 운영자가 허용하지 않은 외부 모델로 고객 데이터(헤더·통계 포함)를 보내지 않는다
            raise Forbidden("고객 프로젝트에는 운영자가 허용한 외부 제공자만 쓸 수 있음",
                            {"provider": provider.name})
        sources = self._sources(project_id, source_ids)
        assets = []
        for s in sources:
            parsed, _ = parse_csv(s, self.core.constraints["limits"]["max_file_bytes"])
            if parsed:
                assets.append(parsed)
        request, evidence = build_request(self.core, proj["mode"], assets, base_mapping)
        meta = {"source_ids": source_ids, "provider": provider.name, "model": provider.model,
                "prompt_version": provider.prompt_version, "request_schema_version": request["schema_version"],
                "response_schema_version": request["response_schema_version"]}
        with self._tx():
            run_id = self._next("run", "run-p")
            self.db.execute("INSERT INTO run(id, project_id, intent, input_hash, status, report_ref, meta) "
                            "VALUES (?,?,?,?,?,?,?)", (run_id, project_id, "propose",
                                                      hashlib.sha256(dumps(request)).hexdigest(), "created", None,
                                                      json.dumps(meta, ensure_ascii=False)))
            for e in evidence:
                self.db.execute("INSERT OR IGNORE INTO evidence_ref VALUES (?,?,?,?,?,?,?)",
                                (project_id, e["id"], run_id, e["asset_id"], e["content_sha256"],
                                 json.dumps(e["locator"], ensure_ascii=False), e["basis"]))
        outcome = request_candidates(provider, request)
        meta["attempts"], meta["provider_errors"] = outcome.attempts, outcome.errors
        meta["usage"] = outcome.usage  # 토큰·지연·요청 ID만(원문·키 없음)
        if outcome.needs_manual_review:  # 재시도 후에도 실패 → 후보 없이 수동 검토로
            self._set_run(run_id, "failed", meta=meta)
            return {"run_id": run_id, "status": "failed", "needs_manual_review": True, "proposal_ids": [],
                    "errors": outcome.errors}
        ids = [self._intake(project_id, run_id, to_payload(c))["id"] for c in outcome.batch.candidates]
        self._set_run(run_id, "validated", meta=meta)
        return {"run_id": run_id, "status": "validated", "needs_manual_review": False, "proposal_ids": ids,
                "errors": []}

    def submit_candidate(self, project_id: str, run_id: str, candidate: object, actor: str) -> dict:
        """수동 입력 후보. 모델 후보와 같은 검증을 받는다."""
        self._project(project_id)
        self._require(actor, self.reviewers, "후보 입력")
        run = self.db.execute("SELECT * FROM run WHERE id=? AND project_id=? AND intent='propose'",
                              (run_id, project_id)).fetchone()
        if run is None:
            raise NotFound(f"제안 실행 없음 {run_id}")
        try:
            payload = to_payload(parse_candidate(candidate))
        except CandidateError as e:
            raise Invalid("후보 스키마 위반", {"errors": e.errors}) from None
        return self._intake(project_id, run_id, payload)

    def _intake_problems(self, project_id: str, run_id: str | None, payload: dict) -> list[str]:
        """근거 ID는 제공·등록된 목록과 대조한다(모델이 만든 ID는 신뢰하지 않음)."""
        problems = []
        evs = [self._evidence(project_id, e) for e in payload["evidence_ids"]]
        for eid, ev in zip(payload["evidence_ids"], evs):
            if ev is None:
                problems.append(f"알 수 없는 근거 {eid}")
            elif ev["basis"] == "source_observed" and run_id is not None and ev["run_id"] != run_id:
                problems.append(f"근거 {eid}는 이 제안 실행의 원천이 아님")
        if payload["kind"] == "column_mapping":
            asset = payload["input"]["asset_id"]
            ok = any(ev is not None and ev["asset_id"] == asset and payload["input"]["header"] in
                     json.loads(ev["locator"]).get("columns", []) for ev in evs)
            if not ok:
                problems.append("column_mapping 근거가 입력 자산·헤더를 가리키지 않음")
            table = self.db.execute("SELECT 1 FROM evidence_ref WHERE project_id=? AND run_id=? AND asset_id=?",
                                    (project_id, run_id, asset)).fetchone()
            if table is None:
                problems.append(f"제안 실행에 없는 자산 {asset}")
            elif asset.rsplit("-", 1)[0] != payload["target"]["table"]:
                problems.append("자산의 논리 표와 대상 표가 다름")
        return problems

    def _evidence(self, project_id: str, eid: str) -> sqlite3.Row | None:
        return self.db.execute("SELECT * FROM evidence_ref WHERE project_id=? AND id=?", (project_id, eid)).fetchone()

    def _intake(self, project_id: str, run_id: str, payload: dict) -> dict:
        problems = self._intake_problems(project_id, run_id, payload)
        state = "needs_answer" if payload["blocking_question"] else "proposed"
        with self._tx():
            pid = self._next("proposal", "prop-")
            self._insert_proposal(pid, project_id, run_id, 1, payload, "rejected" if problems else state)
            if problems:  # 거절도 감사 기록으로 남긴다
                self._insert_decision(project_id, "system", pid, 1, "intake_reject", "; ".join(problems), [])
        return self.get_proposal(project_id, pid)

    def _insert_proposal(self, pid, project_id, run_id, rev, payload, state) -> None:
        self.db.execute("INSERT INTO proposal VALUES (?,?,?,?,?,?,?,?)",
                        (pid, project_id, run_id, rev, payload["kind"], payload["basis"], state,
                         json.dumps(payload, ensure_ascii=False, sort_keys=True)))

    def _insert_decision(self, project_id, actor, pid, rev, action, note, evidence) -> str:
        did = self._next("decision", "dec-")
        self.db.execute("INSERT INTO decision VALUES (?,?,?,?,?,?,?,?,?)",
                        (did, project_id, actor, pid, rev, action, note, json.dumps(evidence), self.clock()))
        return did

    def _latest(self, project_id: str, proposal_id: str) -> sqlite3.Row:
        row = self.db.execute("SELECT * FROM proposal WHERE id=? AND project_id=? ORDER BY revision DESC LIMIT 1",
                              (proposal_id, project_id)).fetchone()
        if row is None:
            raise NotFound(f"후보 없음 {proposal_id}")
        return row

    def get_proposal(self, project_id: str, proposal_id: str) -> dict:
        r = self._latest(project_id, proposal_id)
        decisions = [dict(d) | {"evidence": json.loads(d["evidence"])} for d in self.db.execute(
            "SELECT * FROM decision WHERE proposal_id=? ORDER BY at, id", (proposal_id,))]
        return {"id": r["id"], "run_id": r["run_id"], "revision": r["revision"], "kind": r["kind"],
                "basis": r["basis"], "state": r["state"], "payload": json.loads(r["payload"]),
                "decisions": decisions}

    def answer(self, project_id: str, proposal_id: str, expected_revision: int, actor: str, answer: str) -> dict:
        """확인 질문 답변 → 실제 검토 이벤트 ID를 근거(reviewer_confirmed)로 등록한다. 상태는 바꾸지 않는다."""
        self._require(actor, self.reviewers, "검토")
        if not answer or len(answer) > 2000:
            raise Invalid("answer 필요(2000자 이하)")
        with self._tx():
            cur = self._latest(project_id, proposal_id)
            if cur["revision"] != expected_revision:
                raise Conflict("리비전 불일치", {"current_revision": cur["revision"]})
            did = self._insert_decision(project_id, actor, proposal_id, cur["revision"], "answer", answer, [])
            eid = f"ev-r-{did}"
            self.db.execute("INSERT INTO evidence_ref VALUES (?,?,?,?,?,?,?)",
                            (project_id, eid, None, None, None, json.dumps({"review_event_id": did}),
                             "reviewer_confirmed"))
        return {"decision_id": did, "evidence_id": eid}

    def revise(self, project_id: str, proposal_id: str, expected_revision: int, candidate: object, actor: str) -> dict:
        """본문 수정·근거 추가는 새 리비전으로. 가설의 승인 전환도 이 경로로만 한다."""
        self._require(actor, self.reviewers, "후보 수정")
        try:
            payload = to_payload(parse_candidate(candidate))
        except CandidateError as e:
            raise Invalid("후보 스키마 위반", {"errors": e.errors}) from None
        with self._tx():
            cur = self._latest(project_id, proposal_id)
            if cur["revision"] != expected_revision:
                raise Conflict("리비전 불일치", {"current_revision": cur["revision"]})
            if payload["kind"] != cur["kind"]:
                raise Invalid("후보 kind는 리비전 사이에 바꿀 수 없음")
            problems = self._intake_problems(project_id, cur["run_id"], payload)
            if problems:
                raise Invalid("후보 근거 검증 실패", {"errors": problems})
            state = "needs_answer" if payload["blocking_question"] else "proposed"
            self._insert_proposal(proposal_id, project_id, cur["run_id"], cur["revision"] + 1, payload, state)
        return self.get_proposal(project_id, proposal_id)

    def decide(self, project_id: str, proposal_id: str, expected_revision: int, action: str, actor: str,
               note: str = "", evidence_ids: list[str] | None = None) -> dict:
        self._require(actor, self.reviewers, "검토")
        if action not in ("approve", "reject"):
            raise Invalid("action은 approve 또는 reject")
        evidence_ids = evidence_ids or []
        for e in evidence_ids:
            if self._evidence(project_id, e) is None:
                raise Invalid(f"알 수 없는 근거 {e}")
        with self._tx():
            cur = self._latest(project_id, proposal_id)
            if cur["revision"] != expected_revision:
                raise Conflict("리비전 불일치", {"current_revision": cur["revision"]})
            if cur["state"] in ("approved", "rejected"):
                raise Conflict(f"이미 {cur['state']} 상태")
            if action == "approve":
                problem = self._approval_problem(project_id, cur)
                if problem:
                    raise Invalid(problem)
            new_state = "approved" if action == "approve" else "rejected"
            self.db.execute("UPDATE proposal SET state=? WHERE id=? AND revision=?",
                            (new_state, proposal_id, cur["revision"]))
            did = self._insert_decision(project_id, actor, proposal_id, cur["revision"], action, note, evidence_ids)
        return {"id": did, "proposal_id": proposal_id, "revision": cur["revision"], "action": action,
                "state": new_state}

    def _approval_problem(self, project_id: str, row: sqlite3.Row) -> str | None:
        payload = json.loads(row["payload"])
        if row["state"] == "needs_answer" or payload["blocking_question"]:
            return "확인 질문이 남은 후보는 승인할 수 없음(답변 후 새 리비전)"
        if row["basis"] == "hypothesis":
            return "가설 후보는 승인할 수 없음(근거 등록·본문 수정 후 새 리비전)"
        evs = [self._evidence(project_id, e) for e in payload["evidence_ids"]]
        if not evs or any(e is None for e in evs):
            return "근거 없는 후보는 승인할 수 없음"
        if not any(e["basis"] == row["basis"] for e in evs):
            return f"{row['basis']} 후보에 같은 수준의 근거가 없음"
        if self._intake_problems(project_id, row["run_id"], payload):
            return "후보 근거 검증 실패"
        return None

    # --- 컴파일·릴리스 ---------------------------------------------------------
    def _mapping_version(self, project_id: str, base: dict, approved: list) -> str:
        if not approved:
            return base["version"]
        key = hashlib.sha256(json.dumps([base["mapping_id"], base["version"], sorted(
            [p, r] for p, r, _ in approved)]).encode()).hexdigest()
        row = self.db.execute("SELECT version FROM mapping_version WHERE project_id=? AND mapping_id=? AND sha256=?",
                              (project_id, base["mapping_id"], key)).fetchone()
        if row:
            return row["version"]
        top = self.db.execute("SELECT MAX(CAST(version AS INTEGER)) FROM mapping_version WHERE project_id=? "
                              "AND mapping_id=?", (project_id, base["mapping_id"])).fetchone()[0]
        version = str(max(int(base["version"]), top or 0) + 1)
        self.db.execute("INSERT INTO mapping_version VALUES (?,?,?,?)", (project_id, base["mapping_id"], version, key))
        return version

    def compile(self, project_id: str, source_ids: list[str], base_mapping: dict,
                proposal_revisions: list[tuple[str, int]], *, coverage: dict | None = None,
                regression_dataset: str | list[str] | None = None, extra_packages: list[dict] | None = None,
                expectation_files: list | None = None) -> dict:
        """intent=compile: 원천 ID·승인 후보 리비전으로 스냅샷을 고정해 검증한다. validated면 대기 릴리스를 만든다."""
        proj = self._project(project_id)
        project = Project(project_id, proj["mode"])
        sources = self._sources(project_id, source_ids)
        approval_issues: list[Issue] = []
        approved: list[tuple[str, int, dict]] = []
        stages: dict[str, dict] = {}
        for pid, rev in proposal_revisions:
            row = self.db.execute("SELECT * FROM proposal WHERE id=? AND project_id=? AND revision=?",
                                  (pid, project_id, rev)).fetchone()
            latest = self.db.execute("SELECT MAX(revision) FROM proposal WHERE id=? AND project_id=?",
                                     (pid, project_id)).fetchone()[0]
            ref = f"{pid}@{rev}"
            if row is None:
                approval_issues.append(Issue("approval", "PROPOSAL_NOT_FOUND", ref))
            elif rev != latest:
                approval_issues.append(Issue("approval", "PROPOSAL_STALE_REVISION", f"{ref} (최신 {latest})"))
            elif row["state"] != "approved":
                approval_issues.append(Issue("approval", "PROPOSAL_NOT_APPROVED", f"{ref} 상태 {row['state']}"))
            elif self._approval_problem(project_id, row):  # 방어적 재확인(무근거·가설)
                approval_issues.append(Issue("approval", "PROPOSAL_UNSUPPORTED",
                                             f"{ref}: {self._approval_problem(project_id, row)}"))
            else:
                approved.append((pid, rev, json.loads(row["payload"])))
                run_meta = json.loads(self.db.execute("SELECT meta FROM run WHERE id=?",
                                                      (row["run_id"],)).fetchone()["meta"])
                stages[row["run_id"]] = {"run_id": row["run_id"], **{k: run_meta[k] for k in (
                    "provider", "model", "prompt_version", "response_schema_version")}}
        with self._tx():
            version = self._mapping_version(project_id, base_mapping, approved)
        mapping, extension, ext_issues = assemble(self.core, project, base_mapping, approved, version)
        approval_issues += ext_issues
        meta = {"source_ids": source_ids, "proposals": [list(p) for p in proposal_revisions],
                "base_mapping": {"id": base_mapping.get("mapping_id"), "version": base_mapping.get("version")}}
        with self._tx():
            run_id = self._next("run", "run-c")
            self.db.execute("INSERT INTO run(id, project_id, intent, input_hash, status, report_ref, meta) "
                            "VALUES (?,?,?,?,?,?,?)", (run_id, project_id, "compile", None, "created", None,
                                                      json.dumps(meta, ensure_ascii=False)))
        self._set_run(run_id, "compiling")
        parent = proj["active_release_id"]
        try:
            result = run_pipeline(project, sources, mapping, self.core, coverage=coverage,
                                  regression_dataset=regression_dataset, data_base=self.data_base,
                                  extra_packages=extra_packages, extension=extension,
                                  approval_issues=approval_issues, expectation_files=expectation_files)
            run_dir = write_run(result, self.root / "bundles", self.core, coverage, extra_packages,
                                parent_release_id=parent, proposal_stage=sorted(stages.values(),
                                                                                key=lambda s: s["run_id"]) or None,
                                release_files=True)
        except Exception as e:  # noqa: BLE001 - 중도 실패: 릴리스·포인터 변경 없음
            self._set_run(run_id, "failed", meta=meta | {"error": type(e).__name__})
            return {"run_id": run_id, "status": "failed", "release_id": None, "issues": [],
                    "error": type(e).__name__}
        rel_dir = run_dir.relative_to(self.root).as_posix()
        release_id = None
        with self._tx():
            self.db.execute("UPDATE run SET status=?, input_hash=?, report_ref=? WHERE id=?",
                            (result.status, result.input_hash, f"{rel_dir}/report.md", run_id))
            if result.status == "validated":
                release_id = self._next("release", "rel-")
                self.db.execute("INSERT INTO release VALUES (?,?,?,?,?,?,?)",
                                (release_id, project_id, run_id, parent, f"{rel_dir}/manifest.json",
                                 f"{rel_dir}/validation.json", "pending"))
        stats = None
        if result.status == "validated":  # U2: 결과 카드용 사실·개체 수
            facts = result.compiled.facts
            stats = {"facts": len(facts), "entities": len(set(facts.subjects(RDF.type)))}
        return {"run_id": run_id, "status": result.status, "release_id": release_id,
                "issues": [i.to_dict() for i in result.issues], "quality": result.quality, "stats": stats,
                "replay": result.validation.get("replay")}

    def review_queue(self, project_id: str, source_ids: list[str], base_mapping: dict,
                     coverage: dict | None = None) -> dict:
        """Q8(T4): 결정이 필요한 후보를 '고정 질문의 답이 바뀌는가'로 나누고 우선순위를 매긴다. 읽기 전용 가정 계산."""
        proj = self._project(project_id)
        project = Project(project_id, proj["mode"])
        sources = self._sources(project_id, source_ids)
        props = self.list_proposals(project_id)
        approved = [(p["id"], p["revision"], p["payload"]) for p in props if p["state"] == "approved"]
        pending = [p for p in props if p["state"] in ("proposed", "needs_answer")]
        out = review_queue.build_queue(self.core, project, sources, base_mapping, approved, pending, coverage,
                                       self.data_base)
        return {"project_id": project_id, **out}

    def _set_run(self, run_id: str, status: str, meta: dict | None = None) -> None:
        with self._tx():
            if meta is None:
                self.db.execute("UPDATE run SET status=? WHERE id=?", (status, run_id))
            else:
                self.db.execute("UPDATE run SET status=?, meta=? WHERE id=?",
                                (status, json.dumps(meta, ensure_ascii=False), run_id))

    def get_run(self, project_id: str, run_id: str) -> dict:
        r = self.db.execute("SELECT * FROM run WHERE id=? AND project_id=?", (run_id, project_id)).fetchone()
        if r is None:
            raise NotFound(f"실행 없음 {run_id}")
        rel = self.db.execute("SELECT id FROM release WHERE run_id=?", (run_id,)).fetchone()
        props = [p["id"] for p in self.db.execute("SELECT DISTINCT id FROM proposal WHERE run_id=? ORDER BY id",
                                                  (run_id,))]
        return {"id": r["id"], "intent": r["intent"], "status": r["status"], "input_hash": r["input_hash"],
                "report_ref": r["report_ref"], "meta": json.loads(r["meta"]), "proposal_ids": props,
                "release_id": rel["id"] if rel else None}

    def _release(self, project_id: str, release_id: str) -> sqlite3.Row:
        r = self.db.execute("SELECT * FROM release WHERE id=? AND project_id=?", (release_id, project_id)).fetchone()
        if r is None:
            raise NotFound(f"릴리스 없음 {release_id}")
        return r

    def _release_dir(self, row: sqlite3.Row) -> Path:
        return (self.root / row["manifest_ref"]).parent

    def get_release(self, project_id: str, release_id: str, against: str | None = None) -> dict:
        """검증 상태·매니페스트·변경 영향(기본: 현재 활성 릴리스 대비)."""
        proj = self._project(project_id)
        row = self._release(project_id, release_id)
        new = impact.load_view(self._release_dir(row))
        against = against if against is not None else proj["active_release_id"]
        old = None
        if against is not None and against != release_id:
            old = impact.load_view(self._release_dir(self._release(project_id, against)))
        validation = json.loads((self.root / row["validation_ref"]).read_text(encoding="utf-8"))
        return {"id": row["id"], "parent_id": row["parent_id"], "approval_state": row["approval_state"],
                "active": proj["active_release_id"] == release_id, "validation_status": validation["status"],
                "manifest": new["manifest"], "quality": new.get("quality"),
                "impact": impact.compare(self.core, new, old, self.data_base, against if old else None)}

    def activate(self, project_id: str, release_id: str, expected_active_id: str | None, actor: str,
                 reason: str) -> dict:
        self._require(actor, self.approvers, "활성화")
        return self._move_pointer(project_id, release_id, expected_active_id, actor, reason, "activate")

    def rollback(self, project_id: str, release_id: str, expected_active_id: str | None, actor: str,
                 reason: str) -> dict:
        self._require(actor, self.approvers, "복구")
        row = self._release(project_id, release_id)
        if row["approval_state"] != "approved":
            raise Conflict("활성화된 적 없는 릴리스로는 복구할 수 없음")
        return self._move_pointer(project_id, release_id, expected_active_id, actor, reason, "rollback")

    def _move_pointer(self, project_id, release_id, expected_active_id, actor, reason, action) -> dict:
        if not reason:
            raise Invalid("reason 필요")
        self._project(project_id)
        row = self._release(project_id, release_id)
        validation = json.loads((self.root / row["validation_ref"]).read_text(encoding="utf-8"))
        if validation["status"] != "validated":
            raise Conflict("검증되지 않은 릴리스")
        bundle = load_bundle(self._release_dir(row))  # 해시 재검증(실패 시 BundleIntegrityError, 포인터 불변)
        if bundle["manifest"]["status"] != "validated":
            raise Conflict("검증되지 않은 릴리스")
        with self._tx():
            cur = self.db.execute("UPDATE project SET active_release_id=? WHERE id=? AND active_release_id IS ?",
                                  (release_id, project_id, expected_active_id))
            if cur.rowcount != 1:
                actual = self._project(project_id)["active_release_id"]
                raise Conflict("활성 버전 불일치", {"active_release_id": actual})
            self.db.execute("UPDATE release SET approval_state='approved' WHERE id=?", (release_id,))
            self._record_event(project_id, actor, expected_active_id, release_id, action, reason)
        return self.get_project(project_id)

    def _record_event(self, project_id, actor, from_id, to_id, action, reason) -> None:
        self.db.execute("INSERT INTO release_event(project_id, actor, from_id, to_id, action, reason, at) "
                        "VALUES (?,?,?,?,?,?,?)", (project_id, actor, from_id, to_id, action, reason, self.clock()))

    # --- E1 증빙 체인(PROV-O) -----------------------------------------------------------------
    def _provenance(self, project_id: str, release_id: str) -> tuple:
        proj = self._project(project_id)
        row = self._release(project_id, release_id)
        run_dir = self._release_dir(row)
        try:
            bundle = load_bundle(run_dir)
            integrity_ok = True
        except BundleIntegrityError:
            bundle, integrity_ok = {"manifest": json.loads((run_dir / "manifest.json").read_text(encoding="utf-8"))}, False
        man = bundle["manifest"]
        validation = json.loads((self.root / row["validation_ref"]).read_text(encoding="utf-8"))
        qpath = run_dir / "quality.json"
        refs = (man.get("extension") or {}).get("proposals", []) + (man.get("mapping_proposals") or [])
        proposals = []
        for ref in sorted({(r["id"], r["revision"]) for r in refs}):
            p = self.db.execute("SELECT * FROM proposal WHERE id=? AND project_id=? AND revision=?",
                                (ref[0], project_id, ref[1])).fetchone()
            payload = json.loads(p["payload"]) if p else {"evidence_ids": []}
            decisions = [dict(d) for d in self.db.execute(
                "SELECT id, actor, action, at, note FROM decision WHERE proposal_id=? AND revision=? AND project_id=? "
                "ORDER BY at, id", (ref[0], ref[1], project_id))]
            run = self.db.execute("SELECT meta FROM run WHERE id=?", (p["run_id"],)).fetchone() if p else None
            meta = json.loads(run["meta"]) if run else {}
            proposals.append({"id": ref[0], "revision": ref[1], "kind": p["kind"] if p else "unknown",
                              "basis": p["basis"] if p else "unknown", "run_id": p["run_id"] if p else "unknown",
                              "evidence_ids": payload["evidence_ids"],
                              "evidence_ok": all(self._evidence(project_id, e) is not None for e in payload["evidence_ids"]),
                              "decisions": decisions,
                              "propose_meta": {k: meta.get(k) for k in ("provider", "model", "prompt_version")}})
        events = [dict(r) for r in self.db.execute(
            "SELECT * FROM release_event WHERE project_id=? AND to_id=? ORDER BY id", (project_id, release_id))]
        ctx = {"project": {"id": proj["id"], "mode": proj["mode"]},
               "release": {k: row[k] for k in ("id", "run_id", "parent_id", "approval_state")},
               "manifest": man, "validation": validation, "integrity_ok": integrity_ok, "events": events,
               "quality": json.loads(qpath.read_text(encoding="utf-8")) if qpath.exists() else None,
               "proposals": proposals}
        return proj, row, provenance.build(ctx, self.data_base)

    def provenance_summary(self, project_id: str, release_id: str) -> dict:
        """E1: 필수 증빙 완비율(빠진 항목을 이름으로)."""
        _, _, (_, summary) = self._provenance(project_id, release_id)
        return summary

    def provenance_export(self, project_id: str, release_id: str, actor: str = DEV_ACTOR) -> tuple[str, bytes]:
        """E1: 릴리스의 증빙 체인을 PROV-O(Turtle)·완비율·안내 문서로 묶는다. 고객 프로젝트는 승인자만."""
        if self._project(project_id)["mode"] == "customer":
            self._require(actor, self.approvers, "고객 데이터 내보내기")
        proj, row, (graph, summary) = self._provenance(project_id, release_id)
        root = f"{proj['id']}-{row['id']}-provenance"
        files = {"provenance.ttl": canonical_turtle(graph),
                 "completeness.json": dumps(summary),
                 "README.md": (f"# 증빙 체인 · 릴리스 {row['id']}\n\n"
                               "`provenance.ttl`은 W3C PROV-O로 쓴 증빙이에요. 원천 CSV(해시), 매핑 버전, 승인 후보와 "
                               "승인 결정(누가·언제), 컴파일·검증, 배포·되돌리기(누가·언제·왜)를 서로 연결해요.\n\n"
                               f"필수 증빙 완비율: {summary['complete']}/{summary['approvals_total']}\n\n"
                               "빠진 항목은 `completeness.json`에 이름으로 적혀 있어요.\n").encode("utf-8")}
        return f"{root}.zip", obsidian.vault_zip(files, root)

    def release_events(self, project_id: str) -> list[dict]:
        self._project(project_id)
        return [dict(r) for r in self.db.execute("SELECT * FROM release_event WHERE project_id=? ORDER BY id",
                                                 (project_id,))]

    # --- 활성 릴리스 읽기 ----------------------------------------------------------
    def run_question(self, project_id: str, question_id: str, params: dict) -> dict:
        proj = self._project(project_id)
        if proj["active_release_id"] is None:
            raise Conflict("활성 릴리스 없음")
        row = self._release(project_id, proj["active_release_id"])
        view = impact.load_view(self._release_dir(row))
        runner = QuestionRunner(self.core, view["graphs"]["facts.ttl"], view["evidence"], row["id"], view["coverage"],
                                tables=impact.source_tables(view))
        return runner.run(question_id, params)

    def _active_view(self, project_id: str) -> tuple[sqlite3.Row, sqlite3.Row, dict]:
        proj = self._project(project_id)
        if proj["active_release_id"] is None:
            raise Conflict("활성 릴리스 없음")
        row = self._release(project_id, proj["active_release_id"])
        return proj, row, impact.load_view(self._release_dir(row))

    def obsidian_export(self, project_id: str, actor: str = DEV_ACTOR) -> tuple[str, bytes]:
        """V1: 활성 릴리스 → 옵시디언 볼트 zip(같은 릴리스면 같은 바이트). 읽기 전용, 외부 호출 없음.
        D2: 고객(실제) 프로젝트는 배포 승인자만 내보낼 수 있다."""
        if self._project(project_id)["mode"] == "customer":
            self._require(actor, self.approvers, "고객 데이터 내보내기")
        proj, row, view = self._active_view(project_id)
        m = obsidian.model_from_view(self.core, view, self.data_base)
        root = f"{proj['id']}-{row['id']}"
        return f"{root}.zip", obsidian.vault_zip(obsidian.build_vault(m, row["id"], proj["mode"]), root)

    def neo4j_export(self, project_id: str, actor: str = DEV_ACTOR) -> tuple[str, bytes]:
        """N1a: 활성 릴리스 → Neo4j 적재 파일 zip(CSV + Cypher). 한 방향 사본, 외부 호출 없음. 고객 프로젝트는 승인자만."""
        if self._project(project_id)["mode"] == "customer":
            self._require(actor, self.approvers, "고객 데이터 내보내기")
        proj, row, view = self._active_view(project_id)
        root = f"{proj['id']}-{row['id']}-neo4j"
        return f"{root}.zip", neo4j_export.export_zip(self.core, view["graphs"]["facts.ttl"], view["evidence"],
                                                      row["id"], proj["mode"], root)

    def protege_export(self, project_id: str, actor: str = DEV_ACTOR) -> tuple[str, bytes]:
        """P1a: 활성 릴리스 → Protégé용 OWL 묶음 zip(어휘·셰이프·catalog). 고객 프로젝트는 사실을 넣지 않고 승인자만."""
        if self._project(project_id)["mode"] == "customer":
            self._require(actor, self.approvers, "고객 데이터 내보내기")
        proj, row, view = self._active_view(project_id)
        root = f"{proj['id']}-{row['id']}-protege"
        return f"{root}.zip", protege_export.export_zip(self.core, view, row["id"], proj["mode"], proj["id"], root)

    # --- U2 그래프 탭(활성 릴리스, 읽기 전용) ------------------------------------------------
    def _graph_model(self, project_id: str) -> tuple[str, obsidian.VaultModel]:
        proj = self._project(project_id)
        if proj["active_release_id"] is None:
            raise Conflict("활성 릴리스 없음")
        key = (project_id, proj["active_release_id"])
        if key not in self._graph_models:
            _, row, view = self._active_view(project_id)
            if len(self._graph_models) >= 4:  # 최근 몇 개만 기억한다
                self._graph_models.pop(next(iter(self._graph_models)))
            self._graph_models[key] = obsidian.model_from_view(self.core, view, self.data_base)
        return key[1], self._graph_models[key]

    def graph_summary(self, project_id: str) -> dict:
        rel, m = self._graph_model(project_id)
        return {"release_id": rel, **graph_view.summary(m)}

    def graph_neighborhood(self, project_id: str, focus: str) -> dict:
        rel, m = self._graph_model(project_id)
        try:
            return {"release_id": rel, **graph_view.neighborhood(m, focus)}
        except KeyError:
            raise NotFound("그래프에 없는 노드") from None

    def graph_search(self, project_id: str, text: str) -> dict:
        rel, m = self._graph_model(project_id)
        return {"release_id": rel, "results": graph_view.search(m, text)}

    def graph_node(self, project_id: str, iri: str) -> dict:
        rel, m = self._graph_model(project_id)
        try:
            return {"release_id": rel, **graph_view.node_detail(m, iri)}
        except KeyError:
            raise NotFound("그래프에 없는 노드") from None

    def release_rdf(self, project_id: str, release_id: str, actor: str = DEV_ACTOR) -> tuple[str, bytes]:
        """U2 'RDF 받기': 검증을 통과한 릴리스의 Turtle 3개(어휘·검증 규칙·사실)를 해시 확인 후 그대로 묶는다.
        고객 프로젝트는 승인자만(다른 내보내기와 같다)."""
        proj = self._project(project_id)
        if proj["mode"] == "customer":
            self._require(actor, self.approvers, "고객 데이터 내보내기")
        row = self._release(project_id, release_id)
        run_dir = self._release_dir(row)
        load_bundle(run_dir)  # 해시 검증
        root = f"{proj['id']}-{row['id']}-rdf"
        files = {n: (run_dir / n).read_bytes() for n in ("ontology.ttl", "shapes.ttl", "facts.ttl")}
        files["README.md"] = (
            f"# RDF · 릴리스 {row['id']}\n\n"
            f"{'합성 데이터(데모)' if proj['mode'] == 'demo' else '실제 데이터(고객)'}. 검증을 통과한 버전의 Turtle 파일이에요.\n\n"
            "- `facts.ttl`: 원천 CSV에서 만든 사실(개체·값·관계)\n- `ontology.ttl`: 어휘(클래스·속성)\n"
            "- `shapes.ttl`: 검증 규칙(SHACL)\n\n사실마다의 근거(원천 파일·행)는 파운드리에서 확인할 수 있어요.\n").encode()
        return f"{root}.zip", obsidian.vault_zip(files, root)

    def trace(self, project_id: str, focus: str | None) -> dict:
        """V1 관계 그림: focus가 없으면 출발점(생산 로트) 목록, 있으면 그 로트의 추적 경로."""
        _, row, view = self._active_view(project_id)
        m = obsidian.model_from_view(self.core, view, self.data_base)
        if focus is None:
            return {"release_id": row["id"],
                    "focus": [{"iri": i, "title": m.title[i]} for i in m.focus_entities()]}
        try:
            return {"release_id": row["id"], **m.trace(focus)}
        except KeyError:
            raise NotFound("추적 출발점 없음") from None

    def get_evidence(self, project_id: str, release_id: str, evidence_id: str) -> dict:
        row = self._release(project_id, release_id)
        try:
            return get_evidence(self._release_dir(row), evidence_id)
        except KeyError:
            raise NotFound(f"근거 없음 {evidence_id}") from None


class _Tx:
    """명시적 트랜잭션. 예외 시 롤백하므로 중도 실패가 포인터·기록을 남기지 않는다(재진입 허용)."""

    def __init__(self, db: sqlite3.Connection):
        self.db, self.outer = db, False

    def __enter__(self):
        self.outer = not self.db.in_transaction
        if self.outer:
            self.db.execute("BEGIN IMMEDIATE")
        return self

    def __exit__(self, exc_type, exc, tb):
        if self.outer:
            self.db.execute("COMMIT" if exc_type is None else "ROLLBACK")
        return False


__all__ = ["FoundryService", "ServiceError", "NotFound", "Invalid", "Conflict", "Forbidden", "DEV_ACTOR", "TooLarge",
           "BundleIntegrityError"]
