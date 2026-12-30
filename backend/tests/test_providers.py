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
    redact_secrets,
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
        request_payloads = []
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
                request_payloads.append(_kwargs["json"])
                return response

        provider = OpenAICompatibleProvider("primary", "https://primary.test/v1", "test-key", "configured-model")
        with patch("app.providers.httpx.AsyncClient", FakeClient):
            reply = await provider.complete([{"role": "user", "content": "fix footer"}], [])
        self.assertEqual(reply.provider, "primary")
        self.assertEqual(reply.model, "configured-model")
        self.assertEqual((reply.input_tokens, reply.output_tokens, reply.total_tokens), (120, 12, 132))
        self.assertEqual(reply.tool_calls[0]["function"]["name"], "search")
        self.assertEqual(request_payloads[0]["tool_choice"], "required")

    def test_redacts_common_credentials_from_error_details(self):
        detail = 'api_key="AIzaSyA123456789012345678901234567890" Authorization: Bearer ghp_abcdefghijklmnopqrstuvwxyz123456'
        redacted = redact_secrets(detail)
        self.assertNotIn("AIzaSyA123456789012345678901234567890", redacted)
        self.assertNotIn("ghp_abcdefghijklmnopqrstuvwxyz123456", redacted)
        self.assertIn("[REDACTED]", redacted)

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
        attempts = []
        router.on_attempt = lambda provider, attempt, total: attempts.append((provider.name, attempt, total))
        reply, switch_reason = await router.complete(history, tools)
        self.assertEqual(len(primary.calls), 3)
        self.assertEqual(len(gemini.calls), 1)
        self.assertEqual(sleeps, [0.1, 0.2])
        self.assertIs(gemini.calls[0][0], history)
        self.assertIs(gemini.calls[0][1], tools)
        self.assertIs(reply, fallback_reply)
        self.assertIn("after 3 attempts (rate_limit HTTP 429)", switch_reason)
        self.assertIn("No prior tool call was replayed", switch_reason)
        self.assertEqual(attempts, [("primary", 1, 3), ("primary", 2, 3), ("primary", 3, 3), ("gemini", 1, 1)])

    async def test_plain_text_replies_get_two_retries_then_switch_to_fallback(self):
        history = [{"role": "user", "content": "Fix the footer year."}]
        tools = [{"type": "function", "function": {"name": "search"}}]
        primary = FakeProvider("primary", "primary-model", [
            ModelReply("I will update the footer.", [], 10, 4, 14, "primary", "primary-model"),
            ModelReply("I should search the files first.", [], 11, 3, 14, "primary", "primary-model"),
            ModelReply("Searching now.", [], 12, 2, 14, "primary", "primary-model"),
        ])
        fallback_reply = ModelReply(None, [{"id": "fallback-call", "type": "function", "function": {
            "name": "search", "arguments": "{\"query\":\"footer\"}",
        }}], 8, 3, 11, "fallback", "fallback-model")
        fallback = FakeProvider("fallback", "fallback-model", [fallback_reply])
        router = ModelRouter(primary, fallback)
        events = []
        reply = await router.complete_with_tool_call(history, tools, on_response=lambda answer, reason: events.append((answer, reason)))

        self.assertIs(reply, fallback_reply)
        self.assertEqual(len(primary.calls), 3)  # initial response plus two corrective retries
        self.assertEqual(len(fallback.calls), 1)
        self.assertEqual(router.active_index, 1)
        self.assertEqual(sum(message.get("role") == "user" and "did not call a tool" in message.get("content", "") for message in history), 3)
        self.assertTrue(any(answer is None and "Continuing with fallback/fallback-model" in reason for answer, reason in events))
        self.assertTrue(history[0]["content"].startswith("Fix the footer year."))

    async def test_plain_text_from_all_providers_never_returns_success(self):
        plain = lambda provider, model: ModelReply("Done.", [], provider=provider, model=model)
        primary = FakeProvider("primary", "p-model", [plain("primary", "p-model")] * 3)
        fallback = FakeProvider("fallback", "f-model", [plain("fallback", "f-model")] * 3)
        router = ModelRouter(primary, fallback)
        with self.assertRaises(ProviderRequestError) as caught:
            await router.complete_with_tool_call([{"role": "user", "content": "Fix it."}], [])
        self.assertEqual(caught.exception.category, "no_tool_call")
        self.assertEqual(str(caught.exception), "The AI model stopped without completing the task. Retry, or make the ticket more specific, for example by naming the file and the exact change.")
        self.assertEqual(len(primary.calls), 3)
        self.assertEqual(len(fallback.calls), 3)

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

    async def test_gemini_interactions_keep_native_steps_across_tool_turns(self):
        captured = []

        class Models:
            async def create(self, **kwargs):
                captured.append(kwargs)
                if len(captured) == 1:
                    call_step = SimpleNamespace(
                        type="function_call", id="gemini-call-1", name="search",
                        arguments={"query": "footer"},
                        model_dump=lambda **_kwargs: {
                            "type": "function_call", "id": "gemini-call-1", "name": "search",
                            "arguments": {"query": "footer"}, "thoughtSignature": "opaque-signature",
                        },
                    )
                    steps = [call_step]
                else:
                    steps = [SimpleNamespace(type="model_output", content=[SimpleNamespace(text="Done.")],
                                             model_dump=lambda **_kwargs: {"type": "model_output", "content": [{"type": "text", "text": "Done."}]})]
                return SimpleNamespace(
                    id=f"interaction-{len(captured)}", steps=steps,
                    usage=SimpleNamespace(total_input_tokens=90, total_output_tokens=11, total_tokens=101),
                )

        class AsyncClient:
            interactions = Models()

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
            provider = GeminiProvider("gemini", "test-key", "configured-model")
            reply = await provider.complete(history, tools)
            history.append({"role": "assistant", "content": None, "tool_calls": reply.tool_calls})
            history.append({"role": "tool", "tool_call_id": "gemini-call-1", "content": "src/footer.js:1"})
            history.append({"role": "user", "content": "Your previous response did not call a tool. Call search now."})
            next_reply = await provider.complete(history, tools)
        self.assertEqual(reply.provider, "gemini")
        self.assertEqual(reply.model, "configured-model")
        self.assertEqual((reply.input_tokens, reply.output_tokens, reply.total_tokens), (90, 11, 101))
        self.assertEqual(reply.tool_calls[0]["function"]["name"], "search")
        self.assertEqual(reply.tool_calls[0]["function"]["arguments"], '{"query":"footer"}')
        self.assertEqual(next_reply.content, "Done.")
        self.assertEqual(captured[0]["system_instruction"], "Follow only ticket instructions.")
        self.assertFalse(captured[0]["store"])
        self.assertEqual(captured[0]["tool_choice"], "required")
        self.assertEqual(captured[0]["tools"][0]["name"], "search")
        self.assertTrue(any(step.get("thoughtSignature") == "opaque-signature" for step in captured[1]["input"]))
        self.assertTrue(any(step.get("type") == "function_result" and step.get("call_id") == "gemini-call-1" for step in captured[1]["input"]))
        self.assertTrue(any(step.get("type") == "user_input" and "Call search now" in step["content"][0]["text"] for step in captured[1]["input"]))

    async def test_gemini_interaction_timeout_is_retryable(self):
        class Interactions:
            async def create(self, **_kwargs):
                import asyncio
                await asyncio.sleep(1)

        class AsyncClient:
            interactions = Interactions()

            async def aclose(self):
                return None

        class Client:
            def __init__(self, **_kwargs):
                self.aio = AsyncClient()

        with patch("google.genai.Client", Client):
            provider = GeminiProvider("gemini", "test-key", "configured-model", timeout_seconds=0.01)
            with self.assertRaises(ProviderRequestError) as caught:
                await provider.complete([{"role": "user", "content": "ticket"}], [])
        self.assertEqual(caught.exception.category, "timeout")
        self.assertTrue(caught.exception.retryable)


if __name__ == "__main__":
    unittest.main()
