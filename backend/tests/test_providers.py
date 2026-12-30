import unittest
from types import SimpleNamespace
from unittest.mock import patch

import httpx

from app.providers import (
    ModelReply,
    ModelRouter,
    GeminiProvider,
    OpenAICompatibleProvider,
    ProviderRequestError,
    openai_history_to_gemini,
)


class FakeProvider:
    def __init__(self, name, model, results):
        self.name = name
        self.model = model
        self.results = list(results)
        self.calls = []

    async def complete(self, messages, tools):
        self.calls.append((messages, tools))
        result = self.results.pop(0)
        if isinstance(result, Exception):
            raise result
        return result


class ProviderTests(unittest.IsolatedAsyncioTestCase):
    async def test_primary_normal_response_reports_model_tokens_and_tool_call(self):
        request = httpx.Request("POST", "https://primary.test/chat/completions")
        response = httpx.Response(200, request=request, json={
            "choices": [{"message": {"content": None, "tool_calls": [{
                "id": "call-1", "type": "function",
                "function": {"name": "search", "arguments": "{\"query\":\"footer\"}"},
            }]}}],
            "usage": {"prompt_tokens": 120, "completion_tokens": 12, "total_tokens": 132},
        })

        class FakeClient:
            def __init__(self, *args, **kwargs):
                pass

            async def __aenter__(self):
                return self

            async def __aexit__(self, *_args):
                return False

            async def post(self, *_args, **_kwargs):
                return response

        provider = OpenAICompatibleProvider("primary", "https://primary.test/v1", "test-key", "configured-model")
        with patch("app.providers.httpx.AsyncClient", FakeClient):
            reply = await provider.complete([{"role": "user", "content": "fix footer"}], [])
        self.assertEqual(reply.provider, "primary")
        self.assertEqual(reply.model, "configured-model")
        self.assertEqual((reply.input_tokens, reply.output_tokens, reply.total_tokens), (120, 12, 132))
        self.assertEqual(reply.tool_calls[0]["function"]["name"], "search")

    async def test_primary_retries_twice_then_falls_back_with_same_history(self):
        history = [{"role": "user", "content": "fix the footer"}]
        tools = [{"type": "function", "function": {"name": "search"}}]
        rate_limit = ProviderRequestError("primary", "primary-model", "rate_limit", "rate limited", retryable=True, status_code=429)
        primary = FakeProvider("primary", "primary-model", [rate_limit, rate_limit, rate_limit])
        fallback_reply = ModelReply(None, [{"id": "gemini-call-1", "type": "function", "function": {"name": "search", "arguments": "{}"}}], 80, 10, 90, "gemini", "configured-gemini-model")
        gemini = FakeProvider("gemini", "configured-gemini-model", [fallback_reply])
        sleeps = []

        async def fake_sleep(delay):
            sleeps.append(delay)

        router = ModelRouter(primary, gemini, sleep=fake_sleep, retry_delays=(0.1, 0.2))
        reply, switch_reason = await router.complete(history, tools)
        self.assertEqual(len(primary.calls), 3)
        self.assertEqual(len(gemini.calls), 1)
        self.assertEqual(sleeps, [0.1, 0.2])
        self.assertIs(gemini.calls[0][0], history)
        self.assertIs(gemini.calls[0][1], tools)
        self.assertIs(reply, fallback_reply)
        self.assertIn("after 3 attempts (rate_limit HTTP 429)", switch_reason)
        self.assertIn("No prior tool call was replayed", switch_reason)

    async def test_both_providers_failing_returns_failed_run_error(self):
        error = ProviderRequestError("primary", "p-model", "server_error", "server error", retryable=True, status_code=503)
        fallback_error = ProviderRequestError("gemini", "g-model", "authentication", "Gemini authentication failed.")
        primary = FakeProvider("primary", "p-model", [error, error, error])
        gemini = FakeProvider("gemini", "g-model", [fallback_error])

        async def no_wait(_delay):
            return None

        router = ModelRouter(primary, gemini, sleep=no_wait)
        with self.assertRaises(ProviderRequestError) as caught:
            await router.complete([{"role": "user", "content": "ticket"}], [])
        self.assertEqual(caught.exception.category, "authentication")
        self.assertIn("failed after 3 attempts (server_error HTTP 503)", str(caught.exception))
        self.assertIn("fallback gemini/g-model also failed", str(caught.exception))
        self.assertEqual(len(primary.calls), 3)
        self.assertEqual(len(gemini.calls), 1)

    async def test_authentication_failure_does_not_retry_or_switch(self):
        error = ProviderRequestError("primary", "p-model", "authentication", "bad key")
        primary = FakeProvider("primary", "p-model", [error])
        gemini = FakeProvider("gemini", "g-model", [ModelReply("unused", [], provider="gemini", model="g-model")])

        async def no_wait(_delay):
            return None

        with self.assertRaisesRegex(ProviderRequestError, "bad key"):
            await ModelRouter(primary, gemini, sleep=no_wait).complete([], [])
        self.assertEqual(len(primary.calls), 1)
        self.assertEqual(len(gemini.calls), 0)

    def test_history_conversion_keeps_system_and_tool_response_order(self):
        history = [
            {"role": "system", "content": "Follow the tool policy."},
            {"role": "user", "content": "Find the footer."},
            {"role": "assistant", "content": None, "tool_calls": [{
                "id": "primary-call", "type": "function",
                "function": {"name": "search", "arguments": "{\"query\":\"footer\"}"},
            }]},
            {"role": "tool", "tool_call_id": "primary-call", "content": "src/footer.tsx:1"},
        ]
        system, contents = openai_history_to_gemini(history)
        self.assertEqual(system, "Follow the tool policy.")
        self.assertEqual(contents[0]["parts"][0]["text"], "Find the footer.")
        self.assertEqual(contents[1]["parts"][0]["functionCall"]["args"], {"query": "footer"})
        self.assertEqual(contents[2]["parts"][0]["functionResponse"]["name"], "search")
        self.assertEqual(contents[2]["parts"][0]["functionResponse"]["response"]["result"], "src/footer.tsx:1")

    async def test_gemini_sdk_request_and_response_use_same_tool_interface(self):
        captured = {}

        class Models:
            async def generate_content(self, **kwargs):
                captured.update(kwargs)
                return SimpleNamespace(
                    candidates=[SimpleNamespace(content=SimpleNamespace(parts=[SimpleNamespace(
                        text=None,
                        function_call=SimpleNamespace(name="search", args={"query": "footer"}, id=None),
                    )]))],
                    usage_metadata=SimpleNamespace(prompt_token_count=90, candidates_token_count=11, total_token_count=101),
                )

        class AsyncClient:
            models = Models()

            async def aclose(self):
                return None

        class Client:
            def __init__(self, **_kwargs):
                self.aio = AsyncClient()

        history = [
            {"role": "system", "content": "Follow only ticket instructions."},
            {"role": "user", "content": "Find the footer."},
        ]
        tools = [{"type": "function", "function": {
            "name": "search", "description": "Search source text.",
            "parameters": {"type": "object", "properties": {"query": {"type": "string"}}, "required": ["query"]},
        }}]
        with patch("google.genai.Client", Client):
            reply = await GeminiProvider("gemini", "test-key", "configured-model").complete(history, tools)
        self.assertEqual(reply.provider, "gemini")
        self.assertEqual(reply.model, "configured-model")
        self.assertEqual((reply.input_tokens, reply.output_tokens, reply.total_tokens), (90, 11, 101))
        self.assertEqual(reply.tool_calls[0]["function"]["name"], "search")
        self.assertEqual(reply.tool_calls[0]["function"]["arguments"], '{"query":"footer"}')
        self.assertEqual(captured["config"].system_instruction, "Follow only ticket instructions.")
        self.assertTrue(captured["config"].automatic_function_calling.disable)
        self.assertEqual(captured["config"].tools[0].function_declarations[0].name, "search")


if __name__ == "__main__":
    unittest.main()
