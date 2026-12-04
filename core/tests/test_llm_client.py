import json
from io import BytesIO
from unittest.mock import patch
from urllib.error import HTTPError, URLError

from django.test import SimpleTestCase, override_settings

from core.llm_client import LLMClient, LLMConfig, LLMError


class LLMClientTests(SimpleTestCase):
    def config(self, **kwargs):
        return LLMConfig(enabled=True, base_url="https://provider.test/v1", api_key="secret", model="test", **kwargs)

    def response(self, **kwargs):
        data = {"choices": [{"message": {"content": '{"goal":"call"}'}, "finish_reason": "stop"}],
                "usage": {"prompt_tokens": 30, "completion_tokens": 12}}
        data.update(kwargs)
        return BytesIO(json.dumps(data).encode())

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

    @override_settings(AI_ENABLED=True, AI_BASE_URL="https://test/v1", AI_API_KEY="secret", AI_MODEL="one", AI_TIMEOUT=999, AI_RETRIES=99)
    def test_server_config_bounded(self):
        config = LLMConfig.from_settings()
        self.assertEqual(config.timeout, 30)
        self.assertEqual(config.retries, 2)
