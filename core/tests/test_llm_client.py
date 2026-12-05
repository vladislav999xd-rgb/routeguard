import json
from io import BytesIO
from unittest.mock import patch
from urllib.error import HTTPError, URLError

from django.test import SimpleTestCase, override_settings

from core.llm_client import CLOUDRU_BASE_URL, CLOUDRU_MODEL, CLOUDRU_OBSERVED_MODEL, LLMClient, LLMConfig, LLMError


class LLMClientTests(SimpleTestCase):
    def config(self, **kwargs):
        return LLMConfig(enabled=True, base_url="https://provider.test/v1", api_key="secret", model="test", **kwargs)

    def response(self, **kwargs):
        data = {"choices": [{"message": {"content": '{"goal":"call"}'}, "finish_reason": "stop"}],
                "usage": {"prompt_tokens": 30, "completion_tokens": 12}}
        data.update(kwargs)
        response = BytesIO(json.dumps(data).encode())
        response.status = 200
        return response

    @patch("core.llm_client.build_opener")
    def test_usage_and_json_and_auth(self, opener):
        opener.return_value.open.return_value = self.response()
        result = LLMClient(self.config()).complete_json("Only JSON", {"synthetic": True})
        request = opener.return_value.open.call_args.args[0]
        self.assertEqual(request.full_url, "https://provider.test/v1/chat/completions")
        self.assertEqual(request.get_header("Authorization"), "Bearer secret")
        self.assertEqual(result.payload, {"goal": "call"})
        self.assertEqual(result.input_tokens, 30)
        self.assertEqual(result.output_tokens, 12)

    @patch("core.llm_client.build_opener")
    def test_health_never_contacts_provider(self, opener):
        self.assertTrue(LLMClient(self.config()).health()["configured"])
        opener.assert_not_called()

    @patch("core.llm_client.build_opener")
    def test_usage_keeps_extra_billed_tokens_without_double_counting_reasoning(self, opener):
        opener.return_value.open.return_value = self.response(usage={"prompt_tokens":30, "completion_tokens":12,
            "total_tokens":47, "completion_tokens_details":{"reasoning_tokens":8},
            "prompt_tokens_details":{"cached_tokens":10}})
        result = LLMClient(self.config()).complete_json("Only JSON", {})
        self.assertEqual(result.additional_tokens, 5)
        self.assertEqual(result.completion_tokens, 12)
        self.assertEqual(result.usage_details["completion_tokens_details"]["reasoning_tokens"], 8)

    def test_disabled_default(self):
        self.assertEqual(LLMClient(LLMConfig()).health()["status"], "disabled")

    def test_key_omitted_from_config_representation(self):
        self.assertNotIn("secret", repr(self.config()))

    def test_endpoint_rules(self):
        for endpoint in ("http://remote.test/v1", "https://user:pass@remote.test", "https://remote.test?key=secret"):
            with self.subTest(endpoint=endpoint), self.assertRaises(LLMError):
                LLMConfig(enabled=True, base_url=endpoint, api_key="x", model="m").validate()
        LLMConfig(enabled=True, base_url="http://127.0.0.1:8000/v1", model="m", allow_local_http=True).validate()

    @patch("core.llm_client.build_opener")
    def test_input_limit_prevents_network(self, opener):
        with self.assertRaisesRegex(LLMError, "input_too_large"):
            LLMClient(self.config(max_input_chars=10)).complete_json("system", {"long": "a" * 20})
        opener.assert_not_called()

    @patch("core.llm_client.build_opener")
    def test_missing_usage_rejected(self, opener):
        opener.return_value.open.return_value = self.response(usage={})
        with self.assertRaisesRegex(LLMError, "invalid_response"):
            LLMClient(self.config()).complete_json("system", {})

    @patch("core.llm_client.build_opener")
    def test_error_does_not_expose_provider_body_or_key(self, opener):
        opener.return_value.open.side_effect = HTTPError("https://secret.test", 401, "API key secret", {}, None)
        with self.assertRaisesRegex(LLMError, "^authentication_failed$"):
            LLMClient(self.config()).complete_json("system", {})

    @patch("core.llm_client.build_opener")
    def test_timeout_not_retried(self, opener):
        opener.return_value.open.side_effect = URLError("private address")
        with self.assertRaisesRegex(LLMError, "^connection_failed$"):
            LLMClient(self.config(retries=2)).generate_json("system", {}, max_attempts=3)
        self.assertEqual(opener.return_value.open.call_count, 1)

    @patch("core.llm_client.build_opener")
    def test_retries_bounded_and_opt_in(self, opener):
        opener.return_value.open.side_effect = [HTTPError("url", 503, "unavailable", {}, None), self.response()]
        result = LLMClient(self.config(retries=2)).generate_json("system", {}, max_attempts=2)
        self.assertEqual(result.attempts, 2)

    @patch("core.llm_client.build_opener")
    def test_response_cap(self, opener):
        opener.return_value.open.return_value = BytesIO(b"x" * 128001)
        with self.assertRaisesRegex(LLMError, "response_too_large"):
            LLMClient(self.config()).complete_json("system", {})

    def cloudru_config(self, **kwargs):
        return LLMConfig(enabled=True, provider="cloudru", base_url=CLOUDRU_BASE_URL,
                         api_key="synthetic-test-key", model=CLOUDRU_MODEL, **kwargs)

    @patch("core.llm_client.build_opener")
    def test_cloudru_request_is_json_only_and_zero_price_without_fallback(self, opener):
        opener.return_value.open.return_value = self.response(model=CLOUDRU_MODEL)
        result = LLMClient(self.cloudru_config(timeout=60)).complete_json("Return JSON", {"synthetic": True})
        request = opener.return_value.open.call_args.args[0]
        body = json.loads(request.data)
        self.assertEqual(request.full_url, CLOUDRU_BASE_URL + "/chat/completions")
        self.assertEqual(request.get_header("Authorization"), "Bearer synthetic-test-key")
        self.assertEqual(body["model"], CLOUDRU_MODEL)
        self.assertEqual(body["response_format"], {"type": "json_object"})
        self.assertEqual(body["provider"], {"allow_fallbacks": False,
            "max_price": {"prompt": 0, "completion": 0}})
        self.assertNotIn("models", body)
        self.assertNotIn("fallbacks", body)
        self.assertEqual(opener.return_value.open.call_args.kwargs["timeout"], 60)
        self.assertEqual((result.prompt_tokens, result.completion_tokens), (30, 12))

    @patch("core.llm_client.build_opener")
    def test_cloudru_accepts_valid_response_with_different_or_missing_model(self, opener):
        for model in (None, "paid/other-model"):
            with self.subTest(model=model):
                opener.return_value.open.return_value = self.response(model=model)
                result = LLMClient(self.cloudru_config()).complete_json("JSON", {})
                self.assertEqual(result.model, CLOUDRU_MODEL)
                self.assertEqual(result.returned_model, model or "")

    @patch("core.llm_client.build_opener")
    def test_cloudru_mismatch_retains_only_safe_diagnostic_fields(self, opener):
        opener.return_value.open.return_value = self.response(model="provider/alternate-id", id="chatcmpl-test-1",
            usage={"prompt_tokens": 200, "completion_tokens": 24, "total_tokens": 224,
                   "private_note": "must-not-store"}, extra_private="must-not-store")
        result = LLMClient(self.cloudru_config()).complete_json("JSON", {"private": "must-not-store"})
        diagnostic = result.diagnostic
        self.assertEqual(diagnostic["requested_model"], CLOUDRU_MODEL)
        self.assertEqual(diagnostic["returned_model"], "provider/alternate-id")
        self.assertEqual(diagnostic["http_status"], 200)
        self.assertEqual(diagnostic["finish_reason"], "stop")
        self.assertEqual(diagnostic["usage"], {"prompt_tokens": 200, "completion_tokens": 24, "total_tokens": 224})
        self.assertEqual(diagnostic["request_id"], "chatcmpl-test-1")
        self.assertTrue(diagnostic["json_valid"])
        self.assertGreaterEqual(diagnostic["duration_ms"], 0)
        self.assertEqual(set(diagnostic), {"requested_model", "returned_model", "http_status", "finish_reason",
                                           "usage", "request_id", "duration_ms", "json_valid"})
        self.assertNotIn("must-not-store", json.dumps(diagnostic))
        self.assertNotIn("synthetic-test-key", json.dumps(diagnostic))

    @patch("core.llm_client.build_opener")
    def test_cloudru_missing_model_and_invalid_json_are_distinguished(self, opener):
        opener.return_value.open.return_value = self.response(id="chatcmpl-test-2",
            choices=[{"message": {"content": "not JSON"}, "finish_reason": "stop"}])
        with self.assertRaises(LLMError) as caught:
            LLMClient(self.cloudru_config()).complete_json("JSON", {})
        self.assertEqual(caught.exception.code, "invalid_response")
        self.assertIsNone(caught.exception.diagnostic["returned_model"])
        self.assertFalse(caught.exception.diagnostic["json_valid"])

    @patch("core.llm_client.build_opener")
    def test_cloudru_success_has_safe_diagnostic_without_content(self, opener):
        opener.return_value.open.return_value = self.response(model=CLOUDRU_MODEL, id="chatcmpl-test-3")
        result = LLMClient(self.cloudru_config()).complete_json("JSON", {})
        self.assertEqual(result.diagnostic["returned_model"], CLOUDRU_MODEL)
        self.assertTrue(result.diagnostic["json_valid"])
        self.assertNotIn("goal", json.dumps(result.diagnostic))

    @patch("core.llm_client.build_opener")
    def test_cloudru_diagnostic_redacts_echoed_key(self, opener):
        opener.return_value.open.return_value = self.response(model="synthetic-test-key", id="synthetic-test-key")
        result = LLMClient(self.cloudru_config()).complete_json("JSON", {})
        self.assertIsNone(result.diagnostic["returned_model"])
        self.assertIsNone(result.diagnostic["request_id"])
        self.assertNotIn("synthetic-test-key", json.dumps(result.diagnostic))

    @patch("core.llm_client.build_opener")
    def test_observed_alias_is_informational_in_normal_mode(self, opener):
        opener.return_value.open.return_value = self.response(model=CLOUDRU_OBSERVED_MODEL)
        result = LLMClient(self.cloudru_config()).complete_json("JSON", {})
        self.assertEqual(result.model, CLOUDRU_MODEL)
        self.assertEqual(result.returned_model, CLOUDRU_OBSERVED_MODEL)
        self.assertEqual(result.diagnostic["returned_model"], CLOUDRU_OBSERVED_MODEL)
        opener.return_value.open.assert_called_once()

    @patch("core.llm_client.build_opener")
    def test_cloudru_accounts_for_reported_completion_above_requested_token_cap(self, opener):
        opener.return_value.open.return_value = self.response(model=CLOUDRU_OBSERVED_MODEL,
            usage={"prompt_tokens": 414, "completion_tokens": 2187, "total_tokens": 2601})
        result = LLMClient(self.cloudru_config(max_output_tokens=1500)).complete_json("JSON", {})
        self.assertEqual((result.prompt_tokens, result.completion_tokens), (414, 2187))
        self.assertEqual(result.usage_details["total_tokens"], 2601)

    @patch("core.llm_client.build_opener")
    def test_cloudru_request_model_must_be_on_server_allowlist(self, opener):
        config = self.cloudru_config(allowed_models=(CLOUDRU_MODEL, "Qwen/allowed"))
        opener.return_value.open.return_value = self.response(model="internal-qwen-id")
        result = LLMClient(config).generate_json("JSON", {}, model="Qwen/allowed")
        self.assertEqual((result.model, result.returned_model), ("Qwen/allowed", "internal-qwen-id"))
        with self.assertRaisesRegex(LLMError, "^model_not_allowed$"):
            LLMClient(config).generate_json("JSON", {}, model="not/allowed")
        opener.return_value.open.assert_called_once()

    def test_cloudru_rejects_fallback_configuration(self):
        with self.assertRaisesRegex(LLMError, "^invalid_configuration$"):
            self.cloudru_config(fallback_enabled=True, fallback_model="paid-model").validate()

    @patch("core.llm_client.build_opener")
    def test_cloudru_rejects_missing_usage_or_non_json_content(self, opener):
        opener.return_value.open.return_value = self.response(model=CLOUDRU_MODEL, usage={})
        with self.assertRaisesRegex(LLMError, "^invalid_response$"):
            LLMClient(self.cloudru_config()).complete_json("JSON", {})
        opener.return_value.open.return_value = self.response(model=CLOUDRU_MODEL,
            choices=[{"message": {"content": "plain text"}, "finish_reason": "stop"}])
        with self.assertRaisesRegex(LLMError, "^invalid_response$"):
            LLMClient(self.cloudru_config()).complete_json("JSON", {})

    def test_cloudru_config_cannot_select_another_endpoint_or_fallback(self):
        for changes in ({"base_url": "https://elsewhere.test/v1"},
                        {"fallback_enabled": True, "fallback_model": "paid/other-model"}):
            with self.subTest(changes=changes):
                values = {"enabled": True, "provider": "cloudru", "base_url": CLOUDRU_BASE_URL,
                    "api_key": "synthetic-test-key", "model": CLOUDRU_MODEL, **changes}
                with self.assertRaisesRegex(LLMError, "^invalid_configuration$"):
                    LLMConfig(**values).validate()

    @patch("core.llm_client.build_opener")
    def test_cloudru_request_errors_are_safe_and_not_retried(self, opener):
        for status, expected in ((400, "request_rejected"), (401, "authentication_failed"),
                                 (402, "payment_required"),
                                 (429, "rate_limited"), (503, "provider_unavailable")):
            with self.subTest(status=status):
                opener.return_value.open.side_effect = HTTPError(CLOUDRU_BASE_URL, status,
                    "synthetic private provider message", {}, None)
                with self.assertRaisesRegex(LLMError, f"^{expected}$"):
                    LLMClient(self.cloudru_config(retries=0)).complete_json("JSON", {})
        self.assertEqual(opener.return_value.open.call_count, 5)

    @override_settings(AI_ENABLED=True, AI_BASE_URL="https://test/v1", AI_API_KEY="secret", AI_MODEL="one", AI_TIMEOUT=999, AI_RETRIES=99)
    def test_server_config_bounded(self):
        config = LLMConfig.from_settings()
        self.assertEqual(config.timeout, 60)
        self.assertEqual(config.retries, 2)
