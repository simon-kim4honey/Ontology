"""실제 모델 제공자 어댑터(T4): Claude(Anthropic SDK)와 Cloudflare Workers AI.

- 설정 하나로 제공자를 고른다(ProviderConfig). 기본은 오프라인 픽스처이며 외부 호출을 하지 않는다.
- 요청에는 build_request가 만든 헤더·통계·근거 ID만 담긴다(원본 행 값 없음).
- 응답은 신뢰하지 않는 데이터다. 여기서 JSON을 꺼내기만 하고, 엄격 검증·재시도(최대 1회)·수동 검토 전환은
  providers.base.request_candidates가 한다. 시간 초과·거절·형식 오류는 예외로 올려 보류로 처리된다.
- 요청별 제한 시간·토큰 한도를 두고, 호출마다 사용량(토큰·지연·요청 ID)만 last_usage에 남긴다.
  키와 프롬프트·응답 원문은 기록하지 않는다.
- 다른 모델로의 자동 재실행(서버 측 fallbacks)은 쓰지 않는다: 명세 §6 "다른 모델로 고객 데이터를 자동
  전송하지 않는다". 거절은 보류로 끝난다.
"""
from __future__ import annotations

import json
import os
import time
import urllib.error
import urllib.request
from dataclasses import dataclass, field
from pathlib import Path

from foundry.mapping.candidates import json_schema

PROMPT_VERSION = "propose-v1"

SYSTEM_PROMPT = """당신은 제조 데이터 매핑 후보를 제안하는 도우미다. 결과는 사람이 검토·승인하기 전까지 아무 효력이 없다.

입력은 JSON 요청이다: 공통 입력 계약(contract), 공통 어휘(vocabulary), 이미 승인된 매핑(approved_mapping),
원천 자산(assets: 헤더, 행 수, 빈 값이 아닌 개수, 고유값 개수, 최대 길이, 근거 ID). 원본 값은 주어지지 않는다.

할 일:
1. approved_mapping에 없는 원천 헤더만 본다.
2. 그 헤더가 공통 계약 필드에 해당하면 column_mapping(target.field) 후보를, 공통 어휘에 없는 의미라면
   프로젝트 확장 후보(add_property + add_shape + target.extension_property column_mapping)를 낸다.
3. 근거가 없으면 basis를 "hypothesis"로 두고 evidence_ids는 비운다. 확인이 필요하면 blocking_question에 한 문장으로 묻는다.

규칙:
- evidence_ids와 input.asset_id는 요청에 있는 값만 쓴다. 새 ID를 만들지 않는다.
- 공통 어휘 이름을 재정의하거나 이름이 비슷하다는 이유로 합치지 않는다.
- 이름은 클래스 PascalCase, 속성 camelCase 영문 식별자만 쓴다. IRI, 코드, 질의문, 명령을 쓰지 않는다.
- reason과 blocking_question은 한국어 한두 문장으로 쓴다.
- 후보가 없으면 candidates를 빈 배열로 둔다.
- 출력은 응답 스키마를 따르는 JSON 하나뿐이다."""


@dataclass
class ProviderConfig:
    """운영자가 정하는 제공자 설정. 파일(JSON)이나 기본값에서 만든다."""

    provider: str = "offline"            # offline | claude | cloudflare
    model: str | None = None
    timeout_s: float = 120.0
    max_tokens: int = 16000
    effort: str = "medium"               # Claude 전용
    base_url: str | None = None
    api_key_env: str | None = None
    account_id_env: str = "CLOUDFLARE_ACCOUNT_ID"
    allow_customer_data: bool = False    # 고객 프로젝트에 외부 제공자 사용 허용(기본 금지)
    extra: dict = field(default_factory=dict)

    @classmethod
    def load(cls, path: Path | None) -> "ProviderConfig":
        if path is None:
            return cls()
        data = json.loads(Path(path).read_text(encoding="utf-8"))
        unknown = set(data) - set(cls.__dataclass_fields__)
        if unknown:
            raise ValueError(f"알 수 없는 제공자 설정 {sorted(unknown)}")
        return cls(**data)


class ProviderCallError(RuntimeError):
    """제공자 호출 실패(시간 초과·거절·형식 오류·HTTP 오류). 원문은 담지 않는다."""


API_ERROR_MESSAGE_MAX = 300


def api_error_summary(e: Exception) -> dict:
    """HTTP 오류 응답의 오류 유형·메시지·요청 ID만 남긴다(원인 진단용).

    API 오류 본문({"error": {"type", "message"}})만 읽는다. 프롬프트·응답 원문과 키는 담지 않으며,
    메시지는 길이를 제한한다. 이 값은 진단 기록일 뿐 제품 동작으로 해석하지 않는다.
    """
    body = getattr(e, "body", None)
    err = body.get("error") if isinstance(body, dict) else None
    err = err if isinstance(err, dict) else {}
    message = err.get("message")
    return {
        "error_type": err.get("type") if isinstance(err.get("type"), str) else None,
        "error_message": message[:API_ERROR_MESSAGE_MAX] if isinstance(message, str) else None,
        "request_id": getattr(e, "request_id", None),
    }


def schema_system_prompt() -> str:
    """시스템 지시 + 후보 JSON 스키마(두 제공자 공통). 스키마는 안내용이며 검증은 로컬에서 한다."""
    return SYSTEM_PROMPT + "\n\n응답 JSON 스키마:\n" + json.dumps(json_schema(), ensure_ascii=False)


def user_content(request: dict) -> str:
    return "요청:\n" + json.dumps(request, ensure_ascii=False, sort_keys=True)


def first_json_object(text: str) -> object:
    """모델 텍스트에서 첫 JSON 객체를 꺼낸다(코드 펜스 허용). 실패하면 ProviderCallError."""
    start = text.find("{")
    if start < 0:
        raise ProviderCallError("json_not_found")
    try:
        obj, _ = json.JSONDecoder().raw_decode(text[start:])
    except ValueError:
        raise ProviderCallError("json_invalid") from None
    return obj


class ClaudeProvider:
    """Anthropic Messages API. 응답 텍스트에서 JSON을 꺼낸다.

    API 구조화 출력(output_format)은 쓰지 않는다: 후보 스키마를 문법으로 컴파일하면 크기 제한을 넘어
    요청 단계에서 400(invalid_request_error, "compiled grammar is too large")으로 거부된다(T4 실호출 3차).
    엄격성은 로컬 parse_batch 검증과 재시도 1회·수동 검토 보류로 유지한다.
    """

    name = "claude"
    external = True
    prompt_version = PROMPT_VERSION

    def __init__(self, config: ProviderConfig, client=None):
        import anthropic  # 선택 의존성: 오프라인 경로에서는 불러오지 않는다

        self.config = config
        self.model = config.model or "claude-opus-5-5"
        self._anthropic = anthropic
        if client is None:
            key = os.environ.get(config.api_key_env or "ANTHROPIC_API_KEY")
            if not key:
                raise ProviderCallError("api_key_missing")
            # Claude Code 세션의 ANTHROPIC_BASE_URL 등을 물려받지 않도록 주소를 명시한다.
            client = anthropic.Anthropic(api_key=key, base_url=config.base_url or "https://api.anthropic.com",
                                         timeout=config.timeout_s, max_retries=0)
        self.client = client
        self.last_usage: dict | None = None

    def propose(self, request: dict) -> object:
        started = time.monotonic()
        self.last_usage = {"provider": self.name, "model": self.model}
        try:
            response = self.client.messages.create(
                model=self.model,
                max_tokens=self.config.max_tokens,
                system=[{"type": "text", "text": schema_system_prompt(), "cache_control": {"type": "ephemeral"}}],
                messages=[{"role": "user", "content": user_content(request)}],
                output_config={"effort": self.config.effort},
                timeout=self.config.timeout_s,
            )
        except self._anthropic.APITimeoutError:
            raise ProviderCallError("timeout") from None
        except self._anthropic.APIStatusError as e:
            self.last_usage.update(api_error_summary(e))
            raise ProviderCallError(f"http_{e.status_code}") from None
        except self._anthropic.APIConnectionError:
            raise ProviderCallError("connection") from None
        except Exception as e:  # noqa: BLE001 - SDK 내부 오류 등
            raise ProviderCallError(f"sdk_{type(e).__name__}") from None
        finally:
            self.last_usage["latency_ms"] = int((time.monotonic() - started) * 1000)
        usage = getattr(response, "usage", None)
        self.last_usage.update({
            "request_id": getattr(response, "_request_id", None),
            "stop_reason": response.stop_reason,
            "input_tokens": getattr(usage, "input_tokens", None),
            "output_tokens": getattr(usage, "output_tokens", None),
            "cache_read_input_tokens": getattr(usage, "cache_read_input_tokens", None),
        })
        if response.stop_reason == "refusal":
            raise ProviderCallError("refusal")
        if response.stop_reason == "max_tokens":
            raise ProviderCallError("max_tokens")
        text = "".join(getattr(b, "text", "") for b in (response.content or []) if getattr(b, "type", None) == "text")
        if not text:
            raise ProviderCallError("no_text")
        return first_json_object(text)  # 엄격 검증은 request_candidates(parse_batch)가 한다


class CloudflareProvider:
    """Cloudflare Workers AI(/accounts/{id}/ai/run/{model}). 응답 텍스트에서 JSON을 꺼낸다."""

    name = "cloudflare"
    external = True
    prompt_version = PROMPT_VERSION
    API = "https://api.cloudflare.com/client/v4"

    def __init__(self, config: ProviderConfig, transport=None):
        self.config = config
        self.model = config.model or "@cf/meta/llama-3.3-70b-instruct-fp8-fast"
        self.transport = transport or self._http
        self.last_usage: dict | None = None
        self._token = os.environ.get(config.api_key_env or "CLOUDFLARE_API_TOKEN")
        self._account = os.environ.get(config.account_id_env) or config.extra.get("account_id")

    def _http(self, path: str, body: dict, timeout: float) -> dict:
        """path: 계정 아래 경로(ai/run/<model>). 계정 ID는 설정 또는 단일 계정 조회로 정한다."""
        if not self._token:
            raise ProviderCallError("api_key_missing")
        url = f"{self.API}/accounts/{self._account_id()}/{path}"
        req = urllib.request.Request(url, data=json.dumps(body).encode("utf-8"), method="POST", headers={
            "Authorization": f"Bearer {self._token}", "Content-Type": "application/json"})
        try:
            with urllib.request.urlopen(req, timeout=timeout) as res:
                return json.loads(res.read())
        except urllib.error.HTTPError as e:
            raise ProviderCallError(f"http_{e.code}") from None
        except (urllib.error.URLError, TimeoutError):
            raise ProviderCallError("timeout_or_connection") from None

    def _account_id(self) -> str:
        if not self._account:
            accounts = self._get(f"{self.API}/accounts")
            if len(accounts.get("result") or []) != 1:
                raise ProviderCallError("account_ambiguous")  # 계정이 여럿이면 설정으로 지정
            self._account = accounts["result"][0]["id"]
        return self._account

    def _get(self, url: str) -> dict:
        req = urllib.request.Request(url, headers={"Authorization": f"Bearer {self._token}"})
        try:
            with urllib.request.urlopen(req, timeout=self.config.timeout_s) as res:
                return json.loads(res.read())
        except urllib.error.HTTPError as e:
            raise ProviderCallError(f"http_{e.code}") from None
        except (urllib.error.URLError, TimeoutError):
            raise ProviderCallError("timeout_or_connection") from None

    def propose(self, request: dict) -> object:
        started = time.monotonic()
        self.last_usage = {"provider": self.name, "model": self.model}
        try:
            body = {"messages": [
                {"role": "system", "content": schema_system_prompt()},
                {"role": "user", "content": user_content(request)}], "max_tokens": self.config.max_tokens}
            out = self.transport(f"ai/run/{self.model}", body, self.config.timeout_s)
        finally:
            self.last_usage["latency_ms"] = int((time.monotonic() - started) * 1000)
        if not out.get("success", False):
            raise ProviderCallError("provider_unsuccessful")
        result = out.get("result") or {}
        usage = result.get("usage") or {}
        self.last_usage.update({"input_tokens": usage.get("prompt_tokens"),
                                "output_tokens": usage.get("completion_tokens")})
        text = result.get("response")
        if isinstance(text, dict):  # JSON 모드 모델은 객체를 바로 돌려줄 수 있다
            return text
        if not isinstance(text, str):
            raise ProviderCallError("no_text")
        return first_json_object(text)


def make_provider(config: ProviderConfig, fixture_path: Path | None = None):
    """설정 하나로 제공자를 고른다. offline은 업종 패키지의 고정 픽스처를 쓴다."""
    from foundry.providers.offline import OfflineFixtureProvider

    if config.provider == "offline":
        if fixture_path is None:
            raise ProviderCallError("fixture_missing")
        return OfflineFixtureProvider(fixture_path)
    if config.provider == "claude":
        return ClaudeProvider(config)
    if config.provider == "cloudflare":
        return CloudflareProvider(config)
    raise ValueError(f"알 수 없는 제공자 {config.provider}")
