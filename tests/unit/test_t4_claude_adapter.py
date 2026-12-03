"""T4 오프라인 계약 테스트(Claude 어댑터). anthropic SDK가 없으면 이 파일만 건너뛴다.

SDK 클라이언트를 가짜로 바꿔 네트워크·키 없이 실패·시간 초과·거절·스키마 위반이 보류로 끝나는지 본다.
"""
import json
import types

import pytest

from foundry.providers.base import request_candidates
from foundry.providers.models import ClaudeProvider, ProviderCallError, ProviderConfig
from tests.unit.test_t4_providers import core, good_batch, request_and_evidence  # noqa: F401

anthropic = pytest.importorskip("anthropic")
httpx2 = pytest.importorskip("httpx2")

REQ = httpx2.Request("POST", "https://api.anthropic.com/v1/messages")


class FakeMessages:
    def __init__(self, behaviours):
        self.behaviours = list(behaviours)
        self.calls = []

    def create(self, **kwargs):
        self.calls.append(kwargs)
        b = self.behaviours.pop(0)
        if isinstance(b, Exception):
            raise b
        return b


def response(text=None, stop_reason="end_turn"):
    usage = types.SimpleNamespace(input_tokens=1200, output_tokens=300, cache_read_input_tokens=0)
    content = [] if text is None else [types.SimpleNamespace(type="text", text=text)]
    return types.SimpleNamespace(content=content, stop_reason=stop_reason, usage=usage, _request_id="req_test")


def claude(behaviours):
    fake = types.SimpleNamespace(messages=FakeMessages(behaviours))
    return ClaudeProvider(ProviderConfig(provider="claude"), client=fake), fake.messages


def test_claude_success_records_usage_without_raw_text(request_and_evidence):
    request, _ = request_and_evidence
    prov, msgs = claude([response("```json\n" + json.dumps(good_batch(request)) + "\n```")])
    out = request_candidates(prov, request)
    assert out.batch is not None and out.attempts == 1
    call = msgs.calls[0]
    assert call["model"] == "claude-opus-5-5"
    assert "output_format" not in call  # 구조화 출력 문법 크기 제한(400) 회피: 검증은 로컬에서
    assert "응답 JSON 스키마" in call["system"][0]["text"]
    assert call["output_config"] == {"effort": "medium"} and "fallbacks" not in call  # 다른 모델 자동 전송 없음
    assert call["system"][0]["cache_control"] == {"type": "ephemeral"}
    [u] = out.usage
    assert u["input_tokens"] == 1200 and u["request_id"] == "req_test" and "latency_ms" in u
    assert not set(u) & {"prompt", "response", "text", "content"}


@pytest.mark.parametrize("failures,code", [
    ([anthropic.APITimeoutError(request=REQ)] * 2, "timeout"),
    ([anthropic.APIStatusError("overloaded", response=httpx2.Response(529, request=REQ), body=None)] * 2, "http_529"),
    ([anthropic.APIConnectionError(request=REQ)] * 2, "connection"),
    ([response(None, "refusal")] * 2, "refusal"),
    ([response(None, "max_tokens")] * 2, "max_tokens"),
    ([response(None)] * 2, "no_text"),
    ([response("JSON 없음")] * 2, "json_not_found"),
    ([response('{"schema_version": "1", "candidates": [{"kind": "bogus"}]}')] * 2, "schema_error"),
])
def test_claude_failures_retry_once_then_hold(request_and_evidence, failures, code):
    request, _ = request_and_evidence
    prov, msgs = claude(failures)
    out = request_candidates(prov, request)
    assert out.needs_manual_review and out.attempts == 2 and len(msgs.calls) == 2
    assert all(code in e for e in out.errors), out.errors
    assert len(out.usage) == 2


def test_claude_http_error_records_error_type_and_message(request_and_evidence):
    request, _ = request_and_evidence
    body = {"type": "error", "error": {"type": "invalid_request_error", "message": "x" * 1000}}
    err = anthropic.BadRequestError("bad", response=httpx2.Response(400, request=REQ), body=body)
    prov, _ = claude([err, err])
    out = request_candidates(prov, request)
    assert out.needs_manual_review and all("http_400" in e for e in out.errors)
    for u in out.usage:
        assert u["error_type"] == "invalid_request_error"
        assert u["error_message"] == "x" * 300  # 길이 제한
        assert not set(u) & {"prompt", "response", "text", "content", "api_key"}


def test_claude_http_error_without_body_records_nones(request_and_evidence):
    request, _ = request_and_evidence
    err = anthropic.APIStatusError("overloaded", response=httpx2.Response(529, request=REQ), body=None)
    prov, _ = claude([err, err])
    out = request_candidates(prov, request)
    assert all(u["error_type"] is None and u["error_message"] is None for u in out.usage)


def test_claude_recovers_on_retry(request_and_evidence):
    request, _ = request_and_evidence
    prov, _ = claude([anthropic.APITimeoutError(request=REQ), response(json.dumps(good_batch(request)))])
    out = request_candidates(prov, request)
    assert out.batch is not None and out.attempts == 2 and "timeout" in out.errors[0]


def test_claude_does_not_inherit_session_base_url(monkeypatch):
    monkeypatch.setenv("ANTHROPIC_BASE_URL", "http://127.0.0.1:1/not-for-product")
    monkeypatch.setenv("ANTHROPIC_API_KEY", "sk-test-dummy")
    prov = ClaudeProvider(ProviderConfig(provider="claude", timeout_s=30))
    assert str(prov.client.base_url).startswith("https://api.anthropic.com") and prov.client.max_retries == 0
    monkeypatch.delenv("ANTHROPIC_API_KEY")
    with pytest.raises(ProviderCallError, match="api_key_missing"):
        ClaudeProvider(ProviderConfig(provider="claude"))
