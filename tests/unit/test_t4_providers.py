"""T4 오프라인 계약 테스트: 실제 모델 어댑터의 실패·시간 초과·거절·스키마 위반은 보류로 끝난다.

네트워크·API 키·모델 SDK 없이 실행된다(HTTP 전송을 가짜로 바꾼다). Claude SDK가 필요한 검사는
test_t4_claude_adapter.py에, 실제 호출 계약 테스트는 tests/live/에 있다(기본으로 건너뜀).
"""
import json
import subprocess
import sys

import pytest

from foundry.domain.model import SourceInput
from foundry.domain.packages import load_core, load_industry
from foundry.ingest.csv_input import parse_csv
from foundry.providers.base import build_request, request_candidates
from foundry.providers.models import (CloudflareProvider, ProviderCallError, ProviderConfig, first_json_object,
                                      make_provider)
from foundry.releases.service import Forbidden, FoundryService
from tests.conftest import ROOT


@pytest.fixture(scope="module")
def core():
    return load_core()


@pytest.fixture(scope="module")
def request_and_evidence(core):
    pkg = load_industry("defense-demo")
    assets = [parse_csv(SourceInput(t, p.read_bytes(), "synthetic", "ns"), 10_000_000)[0]
              for t, p in sorted(pkg.sample_paths("base").items())]
    return build_request(core, "demo", assets, pkg.mapping)


def good_batch(request) -> dict:
    lots = next(a for a in request["assets"] if a["logical_table"] == "lots")
    col = next(c for c in lots["columns"] if c["header"] == "SURFACE_CD")
    return {"schema_version": "1", "candidates": [{
        "schema_version": "1", "kind": "add_property", "name": "surfaceTreatment", "label_ko": "표면 처리",
        "domain": ["ProductionLot"], "range": None, "datatype": "xsd:string",
        "evidence_ids": [col["evidence_id"]], "basis": "source_observed", "reason": "열 통계", "blocking_question": None}]}


def cloudflare(outputs):
    calls = []

    def transport(path, body, timeout):
        calls.append((path, body, timeout))
        o = outputs.pop(0)
        if isinstance(o, Exception):
            raise o
        return o

    return CloudflareProvider(ProviderConfig(provider="cloudflare", timeout_s=7), transport=transport), calls


def cf_ok(text):
    return {"success": True, "result": {"response": text, "usage": {"prompt_tokens": 900, "completion_tokens": 80}}}


def test_cloudflare_parses_fenced_json_and_records_usage(request_and_evidence):
    request, _ = request_and_evidence
    prov, calls = cloudflare([cf_ok("```json\n" + json.dumps(good_batch(request)) + "\n```")])
    out = request_candidates(prov, request)
    assert out.batch is not None and out.usage[0]["input_tokens"] == 900
    path, body, timeout = calls[0]
    assert path == "ai/run/@cf/meta/llama-3.3-70b-instruct-fp8-fast" and timeout == 7
    assert body["messages"][0]["role"] == "system" and "응답 JSON 스키마" in body["messages"][0]["content"]


@pytest.mark.parametrize("outputs", [
    [cf_ok("설명만 있고 JSON 없음")] * 2,
    [cf_ok('{"schema_version": "1", "candidates": [{"kind": "run_sparql"}]}')] * 2,   # 스키마 위반
    [{"success": False, "errors": [{"code": 10000}]}] * 2,
    [ProviderCallError("http_403")] * 2,
])
def test_cloudflare_failures_are_held(request_and_evidence, outputs):
    request, _ = request_and_evidence
    prov, calls = cloudflare(list(outputs))
    out = request_candidates(prov, request)
    assert out.needs_manual_review and len(calls) == 2


def test_first_json_object():
    assert first_json_object('앞말 {"a": {"b": 1}} 뒷말') == {"a": {"b": 1}}
    with pytest.raises(ProviderCallError):
        first_json_object("{broken")


def test_request_has_approved_mapping_but_no_row_values(request_and_evidence):
    request, _ = request_and_evidence
    text = json.dumps(request, ensure_ascii=False)
    assert {"table": "lots", "target": "lot_id", "header": "LOT_NO"} in request["approved_mapping"]
    for value in ("L0001", "H24001", "BURR", "2026-03-02T10:00:00+09:00", "브래킷"):
        assert value not in text, value


def test_service_blocks_external_provider_for_customer_projects(core, tmp_path):
    svc = FoundryService(tmp_path, core)
    p = svc.create_project("고객", "customer")["id"]
    data = load_industry("defense-demo").sample_paths("base")["lots"].read_bytes()
    sid = svc.add_source(p, "lots", "erp", data, "observed")["id"]
    prov, calls = cloudflare([cf_ok("JSON 없음")] * 2)
    with pytest.raises(Forbidden):
        svc.propose(p, [sid], prov)
    assert calls == []  # 호출 자체가 일어나지 않았다
    prov.config.allow_customer_data = True  # 운영자가 명시적으로 허용한 경우에만
    out = svc.propose(p, [sid], prov)
    assert out["status"] == "failed" and out["needs_manual_review"] and len(calls) == 2
    meta = svc.get_run(p, out["run_id"])["meta"]
    assert meta["provider"] == "cloudflare" and meta["prompt_version"] == "propose-v1" and len(meta["usage"]) == 2
    assert "L0001" not in json.dumps(meta, ensure_ascii=False)


def test_model_invented_evidence_is_rejected_at_intake(core, tmp_path):
    svc = FoundryService(tmp_path, core)
    p = svc.create_project("데모", "demo")["id"]
    pkg = load_industry("defense-demo")
    sid = svc.add_source(p, "lots", "ns", pkg.sample_paths("base")["lots"].read_bytes(), "synthetic")["id"]
    batch = {"schema_version": "1", "candidates": [{
        "schema_version": "1", "kind": "add_class", "name": "Coil", "label_ko": "코일", "subclass_of": None,
        "evidence_ids": ["ev-h-made-up"], "basis": "source_observed", "reason": "모델 추정", "blocking_question": None}]}
    prov, _ = cloudflare([cf_ok(json.dumps(batch))])
    out = svc.propose(p, [sid], prov, base_mapping=pkg.mapping)
    [pid] = out["proposal_ids"]
    assert svc.get_proposal(p, pid)["state"] == "rejected"


def test_config_selects_provider_and_offline_is_default(tmp_path, monkeypatch):
    fixture = ROOT / "packages" / "defense-demo" / "proposals" / "offline-fixture.json"
    assert make_provider(ProviderConfig(), fixture).name == "offline-fixture"
    cfg = tmp_path / "p.json"
    cfg.write_text(json.dumps({"provider": "cloudflare", "model": "@cf/x"}), encoding="utf-8")
    assert ProviderConfig.load(cfg).provider == "cloudflare"
    cfg.write_text(json.dumps({"provider": "claude", "api_key": "sk-in-file"}), encoding="utf-8")
    with pytest.raises(ValueError):  # 키를 설정 파일에 두지 않는다(환경 변수 이름만)
        ProviderConfig.load(cfg)
    with pytest.raises(ValueError):
        make_provider(ProviderConfig(provider="other"), fixture)
    for name in ("providers.example.json", "providers.cloudflare.example.json"):
        assert ProviderConfig.load(ROOT / "config" / name).allow_customer_data is False


def test_offline_paths_do_not_import_model_sdk_or_mcp():
    code = ("import sys; import foundry.cli, foundry.web.server, foundry.releases.service, foundry.pipeline; "
            "bad = [m for m in ('anthropic', 'mcp') if m in sys.modules]; print(bad); sys.exit(1 if bad else 0)")
    proc = subprocess.run([sys.executable, "-c", code], cwd=ROOT, capture_output=True, text=True,
                          env={"PYTHONPATH": str(ROOT / "src"), "PATH": "/usr/bin:/bin"})
    assert proc.returncode == 0, proc.stdout + proc.stderr
