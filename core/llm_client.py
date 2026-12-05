"""Bounded OpenAI-compatible transport. Callers must reserve budget before calling.

No patient identifiers belong here. Configuration is read only from trusted server
settings/environment; never construct this configuration from an HTTP request.
"""
from __future__ import annotations

import json
import os
import re
import time
from dataclasses import dataclass, field
from typing import Any, Mapping
from urllib.error import HTTPError, URLError
from urllib.parse import urlsplit
from urllib.request import HTTPRedirectHandler, Request, build_opener

from django.conf import settings


CLOUDRU_BASE_URL = "https://foundation-models.api.cloud.ru/v1"
CLOUDRU_MODEL = "GigaChat/GigaChat-4-708B-A41"
CLOUDRU_OBSERVED_MODEL = "GigaChat-4-708B-A41B:4.0.17.11"


class LLMError(Exception):
    """Safe error code, deliberately excluding provider bodies and credentials."""

    def __init__(self, code: str, diagnostic: dict[str, Any] | None = None):
        self.code = code
        self.diagnostic = diagnostic or {}
        super().__init__(code)


_SAFE_ID = re.compile(r"[A-Za-z0-9._:/-]{1,160}\Z")


def _safe_id(value: Any, secret: str = "") -> str | None:
    return value if isinstance(value, str) and _SAFE_ID.fullmatch(value) and (not secret or secret not in value) else None


def _safe_usage(value: Any) -> dict[str, Any]:
    if not isinstance(value, dict):
        return {}
    result = {key: value[key] for key in ("prompt_tokens", "completion_tokens", "total_tokens", "additional_tokens")
              if type(value.get(key)) is int and value[key] >= 0}
    for group in ("prompt_tokens_details", "completion_tokens_details"):
        details = value.get(group)
        if isinstance(details, dict):
            kept = {key: details[key] for key in ("cached_tokens", "reasoning_tokens")
                    if type(details.get(key)) is int and details[key] >= 0}
            if kept:
                result[group] = kept
    return result


def _diagnostic(requested_model: str, *, returned_model: Any = None, status: Any = None,
                finish_reason: Any = None, usage: Any = None, request_id: Any = None,
                duration_ms: int = 0, json_valid: bool | None = None, api_key: str = "") -> dict[str, Any]:
    return {"requested_model": _safe_id(requested_model), "returned_model": _safe_id(returned_model, api_key),
            "http_status": status if type(status) is int and 100 <= status <= 599 else None,
            "finish_reason": _safe_id(finish_reason), "usage": _safe_usage(usage),
            "request_id": _safe_id(request_id, api_key), "duration_ms": max(0, duration_ms),
            "json_valid": json_valid}


def _setting(name: str, default: Any = "") -> Any:
    return getattr(settings, name, os.environ.get(name, default))


def _boolean(value: Any) -> bool:
    return value is True or str(value).lower() in {"1", "true", "yes"}


@dataclass(frozen=True)
class LLMConfig:
    enabled: bool = False
    provider: str = "openai-compatible"
    base_url: str = ""
    api_key: str = field(default="", repr=False)
    model: str = ""
    fallback_model: str = ""
    fallback_enabled: bool = False
    experimental_alias_enabled: bool = False
    timeout: float = 15
    retries: int = 0
    max_input_chars: int = 12000
    max_output_tokens: int = 1200
    max_response_bytes: int = 128000
    allow_local_http: bool = False
    folder_id: str = ""

    @classmethod
    def from_settings(cls) -> "LLMConfig":
        try:
            return cls(
                enabled=_boolean(_setting("AI_ENABLED", False)),
                provider=str(_setting("AI_PROVIDER", "openai-compatible")),
                base_url=str(_setting("AI_BASE_URL")),
                api_key=str(_setting("AI_API_KEY")),
                model=str(_setting("AI_MODEL")),
                fallback_model=str(_setting("AI_FALLBACK_MODEL")),
                fallback_enabled=_boolean(_setting("AI_FALLBACK_ENABLED", False)),
                experimental_alias_enabled=_boolean(_setting("AI_CLOUDRU_EXPERIMENTAL_ALIAS_ENABLED", False)),
                timeout=max(1, min(60, float(_setting("AI_TIMEOUT", 15)))),
                retries=max(0, min(2, int(_setting("AI_RETRIES", 0)))),
                max_input_chars=max(100, min(50000, int(_setting("AI_MAX_INPUT_CHARS", 12000)))),
                max_output_tokens=max(1, min(4096, int(_setting("AI_MAX_OUTPUT_TOKENS", 1200)))),
                allow_local_http=_boolean(_setting("AI_ALLOW_LOCAL_HTTP", False)),
                folder_id=str(_setting("AI_FOLDER_ID")),
            )
        except (ValueError, TypeError):
            raise LLMError("invalid_configuration") from None

    def validate(self) -> None:
        if not self.enabled:
            raise LLMError("disabled")
        if not self.base_url or not self.model:
            raise LLMError("not_configured")
        if any("\r" in value or "\n" in value for value in (self.api_key, self.folder_id, self.base_url)):
            raise LLMError("invalid_configuration")
        parsed = urlsplit(self.base_url)
        if (not parsed.hostname or parsed.username or parsed.password or parsed.query
                or parsed.fragment or parsed.scheme not in {"https", "http"}):
            raise LLMError("invalid_endpoint")
        if parsed.scheme == "http" and not (self.allow_local_http and parsed.hostname in {"localhost", "127.0.0.1", "::1"}):
            raise LLMError("https_required")
        if not self.api_key and not (self.allow_local_http and parsed.hostname in {"localhost", "127.0.0.1", "::1"}):
            raise LLMError("missing_key")
        if not 1 <= self.timeout <= 60 or not 0 <= self.retries <= 2:
            raise LLMError("invalid_configuration")
        if self.provider == "cloudru" and (self.base_url.rstrip("/") != CLOUDRU_BASE_URL
                or self.model != CLOUDRU_MODEL or self.fallback_enabled or self.fallback_model or self.folder_id):
            raise LLMError("invalid_configuration")
        if self.experimental_alias_enabled and (self.provider != "cloudru" or self.retries != 0):
            raise LLMError("invalid_configuration")


@dataclass(frozen=True)
class LLMResult:
    payload: dict[str, Any]
    model: str
    prompt_tokens: int
    completion_tokens: int
    duration_ms: int
    attempts: int
    additional_tokens: int = 0
    usage_details: dict[str, Any] = field(default_factory=dict)
    diagnostic: dict[str, Any] = field(default_factory=dict)
    returned_model: str = ""

    @property
    def input_tokens(self) -> int:
        return self.prompt_tokens

    @property
    def output_tokens(self) -> int:
        return self.completion_tokens


class _NoRedirect(HTTPRedirectHandler):
    def redirect_request(self, req, fp, code, msg, headers, newurl):
        return None


class LLMClient:
    def __init__(self, config: LLMConfig | None = None):
        self.config = config or LLMConfig.from_settings()

    @classmethod
    def from_settings(cls) -> "LLMClient":
        return cls(LLMConfig.from_settings())

    def configuration_status(self) -> dict[str, Any]:
        return self.health()

    def complete_json(self, system: str, payload: Mapping[str, Any], *, model: str | None = None) -> LLMResult:
        return self.generate_json(system, payload, model=model)

    def health(self) -> dict[str, Any]:
        """Configuration readiness only: never generates tokens or makes a request."""
        try:
            self.config.validate()
        except LLMError as error:
            return {"configured": False, "status": error.code, "network_checked": False}
        return {"configured": True, "status": "ready_unverified", "network_checked": False}

    def generate_json(self, system: str, context: Mapping[str, Any], *, model: str | None = None,
                      max_attempts: int = 1, allow_experimental_alias: bool = False) -> LLMResult:
        """max_attempts must be covered by caller's token reservation.

        Default is one attempt: ambiguous failures may have consumed tokens. This
        transport does not automatically invoke a fallback model.
        """
        cfg = self.config
        cfg.validate()
        if allow_experimental_alias and not (cfg.provider == "cloudru" and cfg.experimental_alias_enabled):
            raise LLMError("experimental_mode_disabled")
        selected_model = model or cfg.model
        if selected_model not in {cfg.model, cfg.fallback_model if cfg.fallback_enabled else cfg.model}:
            raise LLMError("model_not_allowed")
        content = json.dumps(context, ensure_ascii=False, allow_nan=False)
        if len(system) + len(content) > cfg.max_input_chars:
            raise LLMError("input_too_large")
        request_body = {
            "model": selected_model,
            "messages": [{"role": "system", "content": system}, {"role": "user", "content": content}],
            "temperature": 0,
            "max_tokens": cfg.max_output_tokens,
            "response_format": {"type": "json_object"},
        }
        if cfg.provider == "cloudru":
            # Server-side multiproviding must not move this request to a paid route.
            request_body["provider"] = {"allow_fallbacks": False,
                "max_price": {"prompt": 0, "completion": 0}}
        body = json.dumps(request_body, ensure_ascii=False).encode("utf-8")
        headers = {"Content-Type": "application/json", "Accept": "application/json"}
        if cfg.api_key:
            headers["Authorization"] = ("Api-Key " if cfg.provider == "yandex" else "Bearer ") + cfg.api_key
        if cfg.folder_id:
            headers["x-folder-id"] = cfg.folder_id
            if cfg.provider == "yandex":
                headers["OpenAI-Project"] = cfg.folder_id
        request = Request(cfg.base_url.rstrip("/") + "/chat/completions", data=body, headers=headers, method="POST")
        started = time.monotonic()
        attempts = min(max(1, max_attempts), cfg.retries + 1)
        for attempt in range(1, attempts + 1):
            try:
                with build_opener(_NoRedirect()).open(request, timeout=cfg.timeout) as response:
                    http_status = getattr(response, "status", None)
                    raw = response.read(cfg.max_response_bytes + 1)
                if len(raw) > cfg.max_response_bytes:
                    raise LLMError("response_too_large")
                data = json.loads(raw)
                if not isinstance(data, dict):
                    raise LLMError("invalid_response")
                choice = data.get("choices", [None])[0] if isinstance(data.get("choices"), list) and data["choices"] else None
                finish_reason = choice.get("finish_reason") if isinstance(choice, dict) else None
                content_value = choice.get("message", {}).get("content") if isinstance(choice, dict) and isinstance(choice.get("message"), dict) else None
                def unique_fields(pairs):
                    result = {}
                    for key, value in pairs:
                        if key in result:
                            raise ValueError("Duplicate response key")
                        result[key] = value
                    return result
                try:
                    payload = json.loads(content_value, object_pairs_hook=unique_fields)
                    json_valid = isinstance(payload, dict)
                except (ValueError, TypeError):
                    payload, json_valid = None, False
                diagnostic = _diagnostic(selected_model, returned_model=data.get("model"),
                    status=http_status, finish_reason=finish_reason, usage=data.get("usage"),
                    request_id=data.get("id"), duration_ms=int((time.monotonic() - started) * 1000),
                    json_valid=json_valid, api_key=cfg.api_key)
                alias_accepted = (allow_experimental_alias and cfg.experimental_alias_enabled
                    and selected_model == CLOUDRU_MODEL and data.get("model") == CLOUDRU_OBSERVED_MODEL)
                if cfg.provider == "cloudru" and data.get("model") != selected_model and not alias_accepted:
                    raise LLMError("unexpected_model", diagnostic)
                if finish_reason not in {None, "stop"}:
                    raise LLMError("incomplete_response", diagnostic)
                if not json_valid:
                    raise LLMError("invalid_response", diagnostic)
                usage = data.get("usage")
                if not isinstance(usage, dict):
                    raise LLMError("invalid_response", diagnostic)
                prompt, completion = usage["prompt_tokens"], usage["completion_tokens"]
                if (not isinstance(payload, dict) or type(prompt) is not int or type(completion) is not int
                        or prompt < 0 or completion < 0 or completion > cfg.max_output_tokens):
                    raise LLMError("invalid_response", diagnostic)
                total = usage.get("total_tokens", prompt + completion)
                extra = usage.get("additional_tokens", 0)
                if type(total) is not int or total < prompt + completion or type(extra) is not int or extra < 0:
                    raise LLMError("invalid_usage", diagnostic)
                details = {"total_tokens": total}
                # Reasoning/cache token details are subsets of the provider totals; never add twice.
                for key in ("prompt_tokens_details", "completion_tokens_details"):
                    values = usage.get(key, {})
                    if not isinstance(values, dict):
                            raise LLMError("invalid_usage", diagnostic)
                    details[key] = {k: v for k, v in values.items() if isinstance(k, str) and type(v) is int and v >= 0}
                return LLMResult(payload, selected_model, prompt, completion,
                                 int((time.monotonic() - started) * 1000), attempt,
                                 max(extra, total - prompt - completion), details, diagnostic,
                                 returned_model=_safe_id(data.get("model"), cfg.api_key) or "")
            except HTTPError as error:
                code = ("authentication_failed" if error.code in {401, 403} else
                        "payment_required" if error.code == 402 else
                        "request_rejected" if error.code in {400, 404, 422} else
                        "rate_limited" if error.code == 429 else "provider_unavailable")
                if error.code not in {429, 502, 503} or attempt == attempts:
                    raise LLMError(code, _diagnostic(selected_model, status=error.code,
                        duration_ms=int((time.monotonic() - started) * 1000), api_key=cfg.api_key)) from None
            except (URLError, TimeoutError, OSError):
                # Timeouts are not retried: the provider may already have billed.
                raise LLMError("connection_failed") from None
            except (ValueError, KeyError, IndexError, TypeError, UnicodeError):
                raise LLMError("invalid_response") from None
        raise LLMError("provider_unavailable")
