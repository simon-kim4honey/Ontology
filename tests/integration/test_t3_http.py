"""T3 인수: HTTP 경계·로컬 화면·두 번째 업종 데모(D2부터 방산 데모).

- 두 업종 각각 업로드→컴파일→활성화→Q1~Q7 회귀·질의·근거 조회가 HTTP로 동작
- 프로젝트 격리(다른 프로젝트 자원은 404)와 버전 충돌(409)
- 오류 바디(code, message, details, request_id), 422·413·403·405
- 업종별 하드코딩 0건(src/에 업종 패키지 ID나 샘플 값이 없음)
- 화면 시연(tests/e2e/ui_flow.js)은 Node·Playwright가 있을 때만 실행
"""
import csv
import io
import json
import re
import shutil
import subprocess
import threading
import urllib.error
import urllib.request
from pathlib import Path

import pytest

from foundry.domain.packages import load_core, load_index, load_industry
from foundry.web.server import make_server
from tests.conftest import ROOT

ERROR_KEYS = {"code", "message", "details", "request_id"}


class Client:
    def __init__(self, base: str):
        self.base = base

    def call(self, method, path, body=None, raw=None, headers=None, client=True):
        h = {"X-Foundry-Client": "ui"} if client else {}
        data = None
        if raw is not None:
            data, h["Content-Type"] = raw, "text/csv"
        elif body is not None:
            data, h["Content-Type"] = json.dumps(body).encode(), "application/json"
        h.update(headers or {})
        req = urllib.request.Request(self.base + path, data=data, headers=h, method=method)
        try:
            with urllib.request.urlopen(req) as res:
                payload = res.read()
                ctype = res.headers.get("Content-Type", "")
                return res.status, json.loads(payload) if "json" in ctype else payload, dict(res.headers)
        except urllib.error.HTTPError as e:
            payload = e.read()
            return e.code, json.loads(payload), dict(e.headers)

    def ok(self, method, path, body=None, raw=None, status=(200, 201)):
        code, out, _ = self.call(method, path, body, raw)
        assert code in status, (code, out)
        return out


@pytest.fixture(scope="module")
def server(tmp_path_factory):
    core = load_core()
    srv = make_server(tmp_path_factory.mktemp("store"), core, port=0)
    threading.Thread(target=srv.serve_forever, daemon=True).start()
    yield srv, Client(f"http://127.0.0.1:{srv.server_address[1]}")
    srv.shutdown()
    srv.server_close()


def versions(c: Client, industry: str) -> dict:
    pk = c.ok("GET", "/packages")
    ind = next(i for i in pk["industries"] if i["id"] == industry)
    return {pk["core"]["id"]: pk["core"]["version"], industry: ind["version"]}


def setup_project(c: Client, industry: str, sample: str | None = None, mode="demo") -> tuple[str, list[str]]:
    pkg = load_industry(industry)
    sample = sample or pkg.manifest["default_sample"]
    p = c.ok("POST", "/projects", {"name": f"{industry} 시험", "mode": mode})["id"]
    ids = []
    for t in sorted(pkg.manifest["samples"][sample]["tables"]):
        csv_bytes = c.ok("GET", f"/packages/{industry}/samples/{sample}/tables/{t}")
        ns = pkg.sample_key_namespace(sample)
        ids.append(c.ok("POST", f"/projects/{p}/sources?logical_table={t}&key_namespace={ns}&origin=synthetic",
                        raw=csv_bytes)["id"])
    return p, ids


def compile_run(c, p, industry, ids, sample=None, revisions=()):
    body = {"intent": "compile", "source_ids": ids, "industry_package": industry,
            "package_versions": versions(c, industry), "proposal_revisions": [dict(r) for r in revisions]}
    body["sample"] = sample or load_industry(industry).manifest["default_sample"]
    return c.ok("POST", f"/projects/{p}/runs", body)


# --- 두 업종 관통 ------------------------------------------------------------------

@pytest.mark.parametrize("industry", load_index()["industries"])
def test_industry_flow_over_http_passes_all_questions(server, industry):
    srv, c = server
    p, ids = setup_project(c, industry)
    run = compile_run(c, p, industry, ids)
    assert run["status"] == "validated" and run["release_id"], run["issues"]
    rel_dir = (srv.app.svc.root / srv.app.svc._release(p, run["release_id"])["manifest_ref"]).parent
    questions = json.loads((rel_dir / "validation.json").read_text(encoding="utf-8"))["questions"]
    files = load_industry(industry).expectation_files(load_industry(industry).manifest["default_sample"])
    want = {json.loads(f.read_text(encoding="utf-8"))["question_id"] for f in files} or {f"Q{i}" for i in range(1, 8)}
    assert {q["question_id"] for q in questions} == want
    assert all(q["passed"] for q in questions), [q for q in questions if not q["passed"]]
    assert c.ok("GET", f"/projects/{p}/runs/{run['run_id']}")["release_id"] == run["release_id"]
    active = c.ok("POST", f"/projects/{p}/releases/{run['release_id']}/activate",
                  {"expected_active_id": None, "reason": "기준"})
    assert active["active_release_id"] == run["release_id"]
    exp = json.loads(next(f for f in _expectations(industry) if json.loads(f.read_text())["question_id"] == "Q3")
                     .read_text(encoding="utf-8"))
    ans = c.ok("POST", f"/projects/{p}/questions/Q3/run", {"params": exp["inputs"]})
    assert ans["release_id"] == run["release_id"] and ans["status"] == exp["expected"]["status"]
    if ans["evidence_refs"]:
        ev = c.ok("GET", f"/projects/{p}/releases/{run['release_id']}/evidence/{ans['evidence_refs'][0]}")
        assert ev["source_values"] and len(ev["content_sha256"]) == 64


def _expectations(industry):
    pkg = load_industry(industry)
    sample = pkg.manifest["default_sample"]
    own = pkg.expectation_files(sample)
    if own:
        return own
    core = load_core()
    datasets = set(pkg.regression_datasets(sample))
    return [ROOT / r for q in core.questions.values() for r in q["expected_results"]
            if json.loads((ROOT / r).read_text(encoding="utf-8"))["dataset"] in datasets]


def test_review_flow_over_http(server):
    _, c = server
    industry = "defense-demo"
    p, ids = setup_project(c, industry)
    base = compile_run(c, p, industry, ids)
    c.ok("POST", f"/projects/{p}/releases/{base['release_id']}/activate", {"expected_active_id": None, "reason": "기준"})
    prop = c.ok("POST", f"/projects/{p}/runs", {"intent": "propose", "source_ids": ids, "industry_package": industry,
                                                "package_versions": versions(c, industry)})
    assert prop["status"] == "validated" and len(prop["proposal_ids"]) == 4
    props = c.ok("GET", f"/projects/{p}/proposals?run_id={prop['run_id']}")
    approve = [x for x in props if x["basis"] == "source_observed"]
    for x in approve:
        c.ok("POST", f"/projects/{p}/proposals/{x['id']}/decisions", {"expected_revision": 1, "action": "approve"})
    hypo = next(x for x in props if x["basis"] == "hypothesis")
    code, err, _ = c.call("POST", f"/projects/{p}/proposals/{hypo['id']}/decisions",
                          {"expected_revision": 1, "action": "approve"})
    assert code == 422 and set(err) == ERROR_KEYS
    ext = compile_run(c, p, industry, ids, revisions=[{"id": x["id"], "revision": 1} for x in approve])
    assert ext["status"] == "validated", ext["issues"]
    rel = c.ok("GET", f"/projects/{p}/releases/{ext['release_id']}")
    assert rel["impact"]["against"] == base["release_id"] and rel["impact"]["graphs"]["facts.ttl"]["added"] == 4
    assert [r["id"] for r in c.ok("GET", f"/projects/{p}/releases")] == [base["release_id"], ext["release_id"]]


# --- 격리·충돌 ----------------------------------------------------------------------

def test_projects_are_isolated(server):
    _, c = server
    p1, ids = setup_project(c, "apparel-demo")
    run = compile_run(c, p1, "apparel-demo", ids)
    rel = run["release_id"]
    c.ok("POST", f"/projects/{p1}/releases/{rel}/activate", {"expected_active_id": None, "reason": "기준"})
    ans = c.ok("POST", f"/projects/{p1}/questions/Q1/run", {"params": {"site_id": "A", "lot_id": "001"}})
    p2 = c.ok("POST", "/projects", {"name": "다른 프로젝트", "mode": "demo"})["id"]
    for method, path, body in [
        ("GET", f"/projects/{p2}/runs/{run['run_id']}", None),
        ("GET", f"/projects/{p2}/releases/{rel}", None),
        ("GET", f"/projects/{p2}/releases/{rel}/evidence/{ans['evidence_refs'][0]}", None),
        ("POST", f"/projects/{p2}/releases/{rel}/activate", {"expected_active_id": None, "reason": "x"}),
        ("POST", f"/projects/{p2}/runs", {"intent": "compile", "source_ids": ids, "industry_package": "apparel-demo",
                                          "package_versions": versions(c, "apparel-demo")}),
        ("GET", "/projects/p999", None),
    ]:
        code, err, _ = c.call(method, path, body)
        assert code == 404 and set(err) == ERROR_KEYS, (path, code, err)
    assert c.ok("GET", f"/projects/{p2}/sources") == []
    code, err, _ = c.call("POST", f"/projects/{p2}/questions/Q1/run", {"params": {"site_id": "A", "lot_id": "001"}})
    assert code == 409  # 다른 프로젝트에는 활성 릴리스가 없다(p1 것을 읽지 않음)


def test_version_conflicts(server):
    _, c = server
    p, ids = setup_project(c, "apparel-demo")
    r1 = compile_run(c, p, "apparel-demo", ids)["release_id"]
    c.ok("POST", f"/projects/{p}/releases/{r1}/activate", {"expected_active_id": None, "reason": "기준"})
    r2 = compile_run(c, p, "apparel-demo", ids)["release_id"]
    code, err, _ = c.call("POST", f"/projects/{p}/releases/{r2}/activate", {"expected_active_id": None, "reason": "낡음"})
    assert code == 409 and err["details"] == {"active_release_id": r1}
    code, err, _ = c.call("POST", f"/projects/{p}/releases/{r2}/rollback", {"expected_active_id": r1, "reason": "x"})
    assert code == 409  # 활성화된 적 없는 릴리스로 복구 불가
    c.ok("POST", f"/projects/{p}/releases/{r2}/activate", {"expected_active_id": r1, "reason": "교체"})
    c.ok("POST", f"/projects/{p}/releases/{r1}/rollback", {"expected_active_id": r2, "reason": "복구"})
    assert c.ok("GET", f"/projects/{p}")["active_release_id"] == r1
    stale = dict(versions(c, "apparel-demo"), **{"manufacturing-core": "0.1.0-dev"})
    code, err, _ = c.call("POST", f"/projects/{p}/runs", {"intent": "compile", "source_ids": ids,
                                                          "industry_package": "apparel-demo", "package_versions": stale})
    assert code == 409 and "server" in err["details"]
    prop = c.ok("POST", f"/projects/{p}/runs", {"intent": "propose", "source_ids": ids,
                                                "industry_package": "apparel-demo",
                                                "package_versions": versions(c, "apparel-demo")})
    assert prop["status"] == "failed" and prop["needs_manual_review"]  # v02에는 sewing_line 근거 없음 → 보류
    p_t2, t2_ids = setup_project(c, "apparel-demo", "t2")
    prop = c.ok("POST", f"/projects/{p_t2}/runs", {"intent": "propose", "source_ids": t2_ids,
                                                   "industry_package": "apparel-demo",
                                                   "package_versions": versions(c, "apparel-demo")})
    pid = prop["proposal_ids"][0]
    code, _, _ = c.call("POST", f"/projects/{p_t2}/proposals/{pid}/decisions", {"expected_revision": 2, "action": "approve"})
    assert code == 409


# --- 입력 검증·보안 -------------------------------------------------------------------

def test_invalid_inputs_and_error_body(server):
    _, c = server
    p = c.ok("POST", "/projects", {"name": "검증", "mode": "customer"})["id"]
    data = (load_industry("apparel-demo").sample_paths("t0")["sites"]).read_bytes()
    cases = [
        ("POST", "/projects", {"name": "x", "mode": "staging"}, None),
        ("POST", "/projects", {"name": "x", "mode": "demo", "owner": "me"}, None),
        ("POST", "/projects", {"name": 3, "mode": "demo"}, None),
        ("POST", f"/projects/{p}/sources?logical_table=sites&key_namespace=ns&origin=synthetic", None, data),
        ("POST", f"/projects/{p}/sources?logical_table=nope&key_namespace=ns&origin=observed", None, data),
        ("POST", f"/projects/{p}/sources?logical_table=sites&origin=observed", None, data),
        ("POST", f"/projects/{p}/runs", {"intent": "deploy", "source_ids": ["s1"], "industry_package": "apparel-demo",
                                         "package_versions": versions(c, "apparel-demo")}, None),
        ("POST", f"/projects/{p}/runs", {"intent": "compile", "source_ids": ["s1"], "industry_package": "apparel-demo",
                                         "package_versions": versions(c, "apparel-demo"), "sample": "t0"}, None),
    ]
    for method, path, body, raw in cases:
        code, err, headers = c.call(method, path, body, raw)
        assert code == 422 and set(err) == ERROR_KEYS and err["request_id"] == headers["X-Request-Id"], (path, err)
    code, err, _ = c.call("POST", "/projects", raw=b"{not json", headers={"Content-Type": "application/json"})
    assert code == 422
    code, _, _ = c.call("GET", "/packages/nope/samples/x/tables/y")
    assert code == 404


def test_upload_size_limit_returns_413(tmp_path):
    core = load_core()
    core.constraints["limits"]["max_file_bytes"] = 64  # 이 서버 인스턴스 전용 코어 사본에서만 낮춘다
    srv = make_server(tmp_path, core, port=0)
    threading.Thread(target=srv.serve_forever, daemon=True).start()
    try:
        c = Client(f"http://127.0.0.1:{srv.server_address[1]}")
        p = c.ok("POST", "/projects", {"name": "크기", "mode": "demo"})["id"]
        code, err, _ = c.call("POST", f"/projects/{p}/sources?logical_table=sites&key_namespace=ns&origin=synthetic",
                              raw=b"site_id,label\n" + b"A,Factory\n" * 20)
        assert code == 413 and err["code"] == "too_large"
        assert c.ok("GET", f"/projects/{p}/sources") == []
    finally:
        srv.shutdown()
        srv.server_close()


def test_browser_protections(server):
    _, c = server
    code, err, _ = c.call("POST", "/projects", {"name": "x", "mode": "demo"}, client=False)
    assert code == 403 and err["code"] == "forbidden"
    code, err, _ = c.call("GET", "/projects", headers={"Host": "attacker.example"})
    assert code == 403
    code, err, _ = c.call("PUT", "/projects")
    assert code == 405
    code, html, headers = c.call("GET", "/")
    assert code == 200 and b"<title>" in html and "default-src 'self'" in headers["Content-Security-Policy"]
    assert "Access-Control-Allow-Origin" not in headers
    escape_js = "/static/../../../../tests/e2e/ui_flow.js"  # 정적 폴더 밖의 실제 .js 파일
    for path in ("/static/../server.py", "/static/%2e%2e/server.py", "/static/nope.js", escape_js):
        code, _, _ = c.call("GET", path)
        assert code == 404, path
    with pytest.raises(ValueError):
        make_server(Path("/tmp/none"), load_core(), host="0.0.0.0", port=0)


def test_ui_renders_data_as_text_only():
    js = (ROOT / "src" / "foundry" / "web" / "static" / "app.js").read_text(encoding="utf-8")
    for forbidden in ("innerHTML", "outerHTML", "insertAdjacentHTML", "document.write", "eval(", "new Function"):
        assert forbidden not in js, forbidden
    html = (ROOT / "src" / "foundry" / "web" / "static" / "index.html").read_text(encoding="utf-8")
    assert "http://" not in html and "https://" not in html  # 외부 CDN 없음


# --- 업종별 하드코딩 0건 ------------------------------------------------------------------

def _industry_markers() -> set[str]:
    core_text = "".join(p.read_text(encoding="utf-8") for p in (ROOT / "packages" / "manufacturing-core").rglob("*")
                        if p.is_file())
    markers = set()
    for pid in load_index()["industries"]:
        pkg = load_industry(pid)
        markers.add(pid)
        for sample in pkg.manifest["samples"]:
            for path in pkg.sample_paths(sample).values():
                for row in csv.reader(io.StringIO(path.read_text(encoding="utf-8-sig"))):
                    for v in row:
                        v = v.strip()
                        if len(v) >= 4 and not v[:4].isdigit() and v not in core_text and not v.islower() \
                                and not re.fullmatch(r"-?[0-9.]+", v):  # 숫자 값은 업종 표시가 아니다
                            markers.add(v)
    return markers


def test_no_industry_specific_values_in_source_code():
    markers = _industry_markers()
    assert {"apparel-demo", "defense-demo", "M-FAB", "HEAT_NO", "Jacket"} <= markers
    hits = []
    vendor = {"graphology.umd.min.js", "sigma.min.js", "graphology-library.min.js"}  # U2: 저장소에 넣은 외부 라이브러리(우리 코드 아님)
    for path in (ROOT / "src").rglob("*"):
        if path.suffix in {".py", ".js", ".html", ".css"} and path.name not in vendor:
            text = path.read_text(encoding="utf-8")
            hits += [(path.relative_to(ROOT).as_posix(), m) for m in markers if m in text
                     and re.search(rf"(?<![A-Za-z0-9_]){re.escape(m)}(?![A-Za-z0-9_])", text)]  # 낱말 단위로 찾는다
    assert not hits, hits


# --- 방산 데모 패키지(금속 데모에서 이어받음) ----------------------------------------------------------------

def test_defense_package_uses_mapping_features_and_human_draft_expectations():
    pkg = load_industry("defense-demo")
    transforms = {c["transform"] for c in pkg.mapping["columns"]}
    assert {"identity", "trim", "parse_iso_datetime", "enum_lookup"} <= transforms
    assert all(c["input"]["header"] != c["target"].get("field") for c in pkg.mapping["columns"])
    files = pkg.expectation_files("base")
    cases = {json.loads(f.read_text(encoding="utf-8"))["case_id"] for f in files}
    qids = {json.loads(f.read_text(encoding="utf-8"))["question_id"] for f in files}
    assert qids == {f"Q{i}" for i in range(1, 8)} | {f"DF{i}" for i in range(1, 5)}
    assert len(cases) == len(files) == 27
    for f in files:
        exp = json.loads(f.read_text(encoding="utf-8"))
        assert exp["dataset"] == "defense-demo/base" and exp["author"].startswith("approved:")  # 2026-12-03 사용자 승인


@pytest.mark.skipif(shutil.which("node") is None, reason="Node 없음")
def test_ui_demo_flow_in_browser(server):
    """U2 화면(데이터·그래프 + 더보기)으로 RDF 만들기→받기→배포→후보 승인→버전 비교→질의·출처→그래프를
    실제 브라우저로 시연(두 업종)."""
    probe = subprocess.run(["node", "-e", "require('playwright')"], capture_output=True)
    if probe.returncode != 0:
        pytest.skip("Node용 Playwright 없음")
    _, c = server
    for industry, ext, qid, params, find in (("defense-demo", "-", "Q5", {"site_id": "K1", "lot_id": "L0001"}, "L0001"),
                                             ("apparel-demo", "t2", "Q7", {"material_id": "M-FAB",
                                                                           "material_lot_id": "R-1001"}, "001")):
        proc = subprocess.run(["node", str(ROOT / "tests" / "e2e" / "ui_flow.js"), c.base + "/", industry, ext, qid,
                               json.dumps(params), find], capture_output=True, text=True, timeout=240)
        out = json.loads(proc.stdout.strip().splitlines()[-1])
        assert "failure" not in out and not out["errors"], out
        assert out["sources"] >= 11 and out["base"] == out["extension"] == "validated"
        assert out["hypothesis_state"] == "needs_answer" and out["answer_status"] == "answered"
        assert "원천 값" in out["evidence"] and "바뀐 점" in out["impact"]
        # U2 데이터 탭: 업종 고르기→데모로 RDF 만들기→RDF 받기 3클릭, 품질 점수·사실 수, 확인 카드
        assert out["clicks_to_rdf"] <= 3 and out["rdf_name"].endswith("-rdf.zip") and out["rdf_size"] > 1000
        assert 0 < out["quality"] <= 100 and out["stats"].startswith("사실 ")
        assert out["replay"].startswith("독립 정답") and "자동 확정" in out["replay"]  # X2
        assert out["check"].startswith("확인이 필요해요")
        assert "현장 확인" in out["queue"] and "보류 유지" in out["queue"]  # Q8 후보 선별
        if industry == "defense-demo":  # R2a: 지식 문서가 있는 업종
            assert out["rule_drafts"].startswith("규칙 초안 7건") and "자동 생성률 80%" in out["rule_drafts"]
        else:
            assert "rule_drafts" not in out
        assert out["provenance"].startswith("필수 증빙 완비율") and "빠진 것 없음" in out["provenance"]  # E1
        # U2 그래프 탭: 수는 서버 사실 그래프와 같고(아래 API 시험에서 사실 그래프와 대조), 노드 패널·근거
        g = c.call("GET", f"/projects/{out['graph_hit'].split('/demo/')[1].split('/')[0]}/graph")[1]
        assert (out["graph_nodes"], out["graph_edges"]) == (g["nodes_total"], g["edges_total"])
        assert out["graph_canvas"] >= 1 and "값" in out["node_panel"] and "원천 값" in out["node_evidence"]
        assert not [k for k in out if k.startswith("overflow_")]  # 휴대폰 폭에서 가로 넘침 없음
        assert out["download_name"].endswith("-obsidian.zip") and len(out["download_sha256"]) == 64
