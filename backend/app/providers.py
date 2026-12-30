"""LLM providers and safe failover for the website-fix agent.

Providers only produce normalized model replies. Tool execution remains in
agent.py, so a failed provider request cannot replay a tool call.
"""

import asyncio
import json
import re
import uuid
from dataclasses import dataclass
from typing import Any, Protocol

import httpx

NO_TOOL_CALL_MESSAGE = (
    "The AI model stopped without completing the task. Retry, or make the ticket more specific, "
    "for example by naming the file and the exact change."
)
TOOL_RETRY_INSTRUCTION = (
    "Your previous response did not call a tool. Continue this task by calling one permitted tool: "
    "search, read_file, edit_file, run_build, run_tests, ask_question, or finish. "
    "If you cannot continue safely, call ask_question. Do not answer in plain text."
)


def redact_secrets(text: str) -> str:
    """Remove common credential forms before persisting provider or runner errors."""
    redacted = re.sub(
        r"(?i)(\b(?:api[_ -]?key|authorization|bearer|token|private[_ -]?key)\b['\"]?\s*[:=]\s*)(?:bearer\s+)?['\"]?[^\s,;}\"']+",
        r"\1[REDACTED]", text,
    )
    redacted = re.sub(r"-----BEGIN [A-Z ]*PRIVATE KEY-----.*?-----END [A-Z ]*PRIVATE KEY-----", "[REDACTED PRIVATE KEY]", redacted, flags=re.S)
    redacted = re.sub(r"\b(?:sk-[A-Za-z0-9_-]{12,}|AIza[A-Za-z0-9_-]{20,}|gh[pousr]_[A-Za-z0-9_]{20,}|eyJ[A-Za-z0-9_-]{12,}\.[A-Za-z0-9_-]{8,}\.[A-Za-z0-9_-]{8,})\b", "[REDACTED]", redacted)
    return redacted


@dataclass
class ModelReply:
    content: str | None
    tool_calls: list[dict[str, Any]]
    input_tokens: int = 0
    output_tokens: int = 0
    total_tokens: int = 0
    provider: str = ""
    model: str = ""
    # Keep Gemini's original Content object in memory so a later tool turn can
    # send its opaque thought signatures back without rebuilding the parts.
    native_content: Any = None


class ProviderRequestError(RuntimeError):
    def __init__(self, provider: str, model: str, category: str, message: str,
                 retryable: bool = False, status_code: int | None = None):
        super().__init__(message)
        self.provider = provider
        self.model = model
        self.category = category
        self.retryable = retryable
        self.status_code = status_code


class ModelProvider(Protocol):
    name: str
    model: str

    async def complete(self, messages: list[dict[str, Any]], tools: list[dict[str, Any]]) -> ModelReply: ...


def openai_compatible_history(messages: list[dict[str, Any]]) -> list[dict[str, Any]]:
    """Drop Gemini-only in-memory fields before sending OpenAI-compatible JSON."""
    clean: list[dict[str, Any]] = []
    for message in messages:
        item = {key: value for key, value in message.items() if key != "gemini_native_content"}
        if item.get("tool_calls"):
            item["tool_calls"] = [
                {key: value for key, value in call.items() if key != "thought_signature"}
                for call in item["tool_calls"]
            ]
        clean.append(item)
    return clean


def _error_from_status(provider: str, model: str, status: int) -> ProviderRequestError:
    if status in {401, 403}:
        return ProviderRequestError(provider, model, "authentication",
                                    f"{provider}/{model} authentication failed (HTTP {status}). Check its API key and access.", status_code=status)
    if status in {400, 404, 422}:
        return ProviderRequestError(provider, model, "invalid_request",
                                    f"{provider}/{model} rejected the request (HTTP {status}). Check the configured model and tool request.", status_code=status)
    if status == 408:
        return ProviderRequestError(provider, model, "timeout",
                                    f"{provider}/{model} timed out (HTTP 408).", retryable=True, status_code=status)
    if status == 429:
        return ProviderRequestError(provider, model, "rate_limit",
                                    f"{provider}/{model} rate limit reached (HTTP 429).", retryable=True, status_code=status)
    if 500 <= status <= 599:
        return ProviderRequestError(provider, model, "server_error",
                                    f"{provider}/{model} returned a server error (HTTP {status}).", retryable=True, status_code=status)
    return ProviderRequestError(provider, model, "request_error",
                                f"{provider}/{model} request failed (HTTP {status}).", status_code=status)


class OpenAICompatibleProvider:
    def __init__(self, name: str, base_url: str, api_key: str, model: str):
        self.name, self.base_url, self.api_key, self.model = name, base_url.rstrip("/"), api_key, model

    async def complete(self, messages: list[dict[str, Any]], tools: list[dict[str, Any]]) -> ModelReply:
        if not self.api_key:
            raise ProviderRequestError(self.name, self.model, "configuration",
                                       f"{self.name} is selected, but LLM_API_KEY is missing.")
        if not self.model:
            raise ProviderRequestError(self.name, self.model, "configuration",
                                       "LLM_MODEL is empty. Set the primary model in the API environment.")
        try:
            async with httpx.AsyncClient(timeout=httpx.Timeout(50.0, connect=10.0)) as client:
                response = await asyncio.wait_for(client.post(
                    f"{self.base_url}/chat/completions",
                    headers={"Authorization": f"Bearer {self.api_key}"},
                    json={"model": self.model, "messages": openai_compatible_history(messages), "tools": tools, "tool_choice": "required"},
                ), timeout=60)
                response.raise_for_status()
        except httpx.TimeoutException as error:
            raise ProviderRequestError(self.name, self.model, "timeout",
                                       f"{self.name}/{self.model} timed out.", retryable=True) from error
        except asyncio.TimeoutError as error:
            raise ProviderRequestError(self.name, self.model, "timeout",
                                       f"{self.name}/{self.model} timed out.", retryable=True) from error
        except httpx.HTTPStatusError as error:
            mapped = _error_from_status(self.name, self.model, error.response.status_code)
            try:
                body = error.response.json()
                provider_error = body.get("error", body) if isinstance(body, dict) else {}
                detail = provider_error.get("message", "") if isinstance(provider_error, dict) else ""
                failed_generation = provider_error.get("failed_generation") if isinstance(provider_error, dict) else None
                if isinstance(failed_generation, dict):
                    reason = failed_generation.get("reason")
                    if reason:
                        detail = f"{detail} ({reason})" if detail else str(reason)
                elif isinstance(failed_generation, str) and failed_generation:
                    detail = f"{detail} ({failed_generation})" if detail else failed_generation
            except (ValueError, TypeError):
                detail = ""
            if detail:
                mapped = ProviderRequestError(
                    mapped.provider, mapped.model, mapped.category,
                    f"{mapped} Provider said: {str(detail)[:500]}",
                    retryable=mapped.retryable, status_code=mapped.status_code,
                )
            raise mapped from error
        except httpx.RequestError as error:
            raise ProviderRequestError(self.name, self.model, "network",
                                       f"Could not reach {self.name}/{self.model}.", retryable=True) from error
        payload = response.json()
        try:
            message = payload["choices"][0]["message"]
        except (KeyError, IndexError, TypeError) as error:
            raise ProviderRequestError(self.name, self.model, "invalid_response",
                                       f"{self.name}/{self.model} returned an invalid response.") from error
        usage = payload.get("usage") or {}
        input_tokens = int(usage.get("prompt_tokens", 0) or 0)
        output_tokens = int(usage.get("completion_tokens", 0) or 0)
        calls = message.get("tool_calls") or []
        return ModelReply(message.get("content"), calls, input_tokens, output_tokens,
                          int(usage.get("total_tokens", input_tokens + output_tokens) or 0), self.name, self.model)


def openai_tools_to_gemini(tools: list[dict[str, Any]], types_module) -> list[Any]:
    declarations = []
    for item in tools:
        function = item.get("function", {})
        declaration = {
            "name": function["name"],
            "description": function.get("description", ""),
        }
        parameters = function.get("parameters") or {}
        # Gemini represents a no-argument tool by omitting its parameters.
        # Sending an empty object schema (as OpenAI-compatible APIs accept)
        # can make generateContent reject the entire function declaration.
        if parameters.get("properties"):
            declaration["parameters_json_schema"] = parameters
        declarations.append(types_module.FunctionDeclaration(**declaration))
    return [types_module.Tool(function_declarations=declarations)]


def openai_history_to_gemini(messages: list[dict[str, Any]]) -> tuple[str, list[dict[str, Any]]]:
    """Translate the canonical OpenAI-style history without executing tools."""
    system_parts: list[str] = []
    contents: list[dict[str, Any]] = []
    call_names: dict[str, str] = {}
    index = 0
    while index < len(messages):
        message = messages[index]
        role = message.get("role")
        if role == "system":
            if message.get("content"):
                system_parts.append(str(message["content"]))
            index += 1
            continue
        if role == "tool":
            parts = []
            while index < len(messages) and messages[index].get("role") == "tool":
                result = messages[index]
                function_name = result.get("name") or call_names.get(result.get("tool_call_id"), "unknown_tool")
                parts.append({"functionResponse": {"name": function_name, "response": {"result": str(result.get("content", ""))}}})
                index += 1
            contents.append({"role": "user", "parts": parts})
            continue
        parts = []
        content = message.get("content")
        native_content = message.get("gemini_native_content")
        if native_content is not None:
            # Gemini 3 tool calls carry opaque thought signatures. Reusing the
            # SDK Content object preserves those fields byte for byte.
            contents.append(native_content)
            index += 1
            continue
        if content:
            parts.append({"text": str(content)})
        if role == "assistant":
            for call in message.get("tool_calls") or []:
                function = call.get("function", {})
                name = str(function.get("name", "unknown_tool"))
                call_names[str(call.get("id", ""))] = name
                try:
                    args = json.loads(function.get("arguments") or "{}")
                except (TypeError, json.JSONDecodeError):
                    args = {}
                function_part = {"functionCall": {"name": name, "args": args}}
                # Gemini 3 requires the opaque signature from the original
                # functionCall part to be returned unchanged with its result.
                if call.get("thought_signature"):
                    function_part["thoughtSignature"] = call["thought_signature"]
                parts.append(function_part)
            contents.append({"role": "model", "parts": parts or [{"text": ""}]})
        elif role == "user":
            contents.append({"role": "user", "parts": parts or [{"text": ""}]})
        index += 1
    return "\n\n".join(system_parts), contents


class GeminiProvider:
    def __init__(self, name: str, api_key: str, model: str, timeout_seconds: float = 60):
        self.name, self.api_key, self.model = name, api_key, model
        self.timeout_seconds = timeout_seconds
        self.interaction_history: list[dict[str, Any]] | None = None
        self.history_cursor = 0
        self.call_names: dict[str, str] = {}
        self.system_instruction: str | None = None

    @staticmethod
    def _interaction_tools(tools: list[dict[str, Any]]) -> list[dict[str, Any]]:
        declarations = []
        for item in tools:
            function = item.get("function", {})
            declaration: dict[str, Any] = {
                "type": "function",
                "name": function["name"],
                "description": function.get("description", ""),
            }
            parameters = function.get("parameters") or {}
            if parameters.get("properties"):
                declaration["parameters"] = parameters
            declarations.append(declaration)
        return declarations

    @staticmethod
    def _initial_interaction_input(messages: list[dict[str, Any]]) -> tuple[str, list[dict[str, Any]]]:
        system = "\n\n".join(str(m.get("content", "")) for m in messages if m.get("role") == "system" and m.get("content"))
        transcript: list[str] = []
        for message in messages:
            role = message.get("role")
            if role == "system":
                continue
            if role == "tool":
                transcript.append(f"Tool result ({message.get('name') or 'tool'}):\n{message.get('content', '')}")
            elif role == "assistant":
                if message.get("content"):
                    transcript.append(f"Previous assistant message:\n{message['content']}")
                for call in message.get("tool_calls") or []:
                    function = call.get("function", {})
                    transcript.append(f"Previous tool call: {function.get('name', 'tool')} {function.get('arguments', '{}')}")
            elif role == "user":
                transcript.append(f"User request:\n{message.get('content', '')}")
        text = "\n\n".join(transcript)
        return system, [{"type": "user_input", "content": [{"type": "text", "text": text}]}]

    async def complete(self, messages: list[dict[str, Any]], tools: list[dict[str, Any]]) -> ModelReply:
        if not self.api_key:
            raise ProviderRequestError(self.name, self.model, "configuration",
                                       "Gemini fallback is enabled, but GEMINI_API_KEY is missing.")
        if not self.model:
            raise ProviderRequestError(self.name, self.model, "configuration",
                                       "GEMINI_MODEL is empty. Set the Gemini model in the API environment.")
        from google import genai
        if self.interaction_history is None:
            system_instruction, interaction_input = self._initial_interaction_input(messages)
            self.system_instruction = system_instruction or None
            self.interaction_history = interaction_input.copy()
        else:
            system_instruction = self.system_instruction
            interaction_input = []
            for message in messages[self.history_cursor:]:
                if message.get("role") == "tool":
                    call_id = str(message.get("tool_call_id", ""))
                    interaction_input.append({
                        "type": "function_result",
                        "call_id": call_id,
                        "name": self.call_names.get(call_id, message.get("name", "unknown_tool")),
                        "result": [{"type": "text", "text": str(message.get("content", ""))}],
                    })
                elif message.get("role") == "user":
                    interaction_input.append({
                        "type": "user_input",
                        "content": [{"type": "text", "text": str(message.get("content", ""))}],
                    })
            self.interaction_history.extend(interaction_input)
        client = genai.Client(api_key=self.api_key)
        try:
            response = await asyncio.wait_for(
                client.aio.interactions.create(
                    model=self.model,
                    input=self.interaction_history,
                    store=False,
                    system_instruction=system_instruction,
                    tools=self._interaction_tools(tools),
                    tool_choice="required",
                ),
                timeout=self.timeout_seconds,
            )
        except Exception as error:
            code = getattr(error, "code", None) or getattr(error, "status_code", None)
            try:
                status = int(code) if code is not None else None
            except (TypeError, ValueError):
                status = None
            if status is not None:
                detail = str(getattr(error, "message", "") or "").strip()
                mapped = _error_from_status(self.name, self.model, status)
                if detail:
                    mapped = ProviderRequestError(
                        mapped.provider, mapped.model, mapped.category,
                        f"{mapped} Gemini said: {detail[:500]}",
                        retryable=mapped.retryable, status_code=mapped.status_code,
                    )
                raise mapped from error
            if isinstance(error, (TimeoutError, asyncio.TimeoutError, httpx.TimeoutException)):
                raise ProviderRequestError(self.name, self.model, "timeout",
                                           f"{self.name}/{self.model} timed out.", retryable=True) from error
            raise ProviderRequestError(self.name, self.model, "provider_error",
                                       f"{self.name}/{self.model} request failed ({type(error).__name__}).") from error
        finally:
            aclose = getattr(client.aio, "aclose", None)
            if aclose:
                await aclose()

        text_parts: list[str] = []
        calls: list[dict[str, Any]] = []
        response_steps = list(getattr(response, "steps", None) or [])
        for step in response_steps:
            step_type = getattr(step, "type", None)
            if step_type == "function_call":
                call_id = str(getattr(step, "id", None) or f"gemini-{uuid.uuid4().hex}")
                name = str(getattr(step, "name", "unknown_tool"))
                arguments = getattr(step, "arguments", {}) or {}
                calls.append({"id": call_id, "type": "function", "function": {
                    "name": name,
                    "arguments": json.dumps(arguments, separators=(",", ":")),
                }})
                self.call_names[call_id] = name
            elif step_type == "model_output":
                for part in getattr(step, "content", None) or []:
                    text = getattr(part, "text", None)
                    if text:
                        text_parts.append(text)
            model_dump = getattr(step, "model_dump", None)
            if model_dump:
                self.interaction_history.append(model_dump(mode="json", by_alias=True, exclude_none=True))
        self.history_cursor = len(messages)
        usage = getattr(response, "usage", None)
        input_tokens = int(getattr(usage, "total_input_tokens", 0) or 0) if usage else 0
        output_tokens = int(getattr(usage, "total_output_tokens", 0) or 0) if usage else 0
        total_tokens = int(getattr(usage, "total_tokens", input_tokens + output_tokens) or 0) if usage else input_tokens + output_tokens
        return ModelReply("\n".join(text_parts) or None, calls, input_tokens, output_tokens,
                          total_tokens, self.name, self.model)


class ModelRouter:
    def __init__(self, primary: ModelProvider, fallback: ModelProvider | list[ModelProvider] | None = None,
                 sleep=asyncio.sleep, retry_delays: tuple[float, ...] = (0.5, 1.0)):
        self.primary = primary
        self.fallbacks = fallback if isinstance(fallback, list) else ([fallback] if fallback else [])
        self.sleep = sleep
        self.retry_delays = retry_delays
        self.providers = [primary, *self.fallbacks]
        self.active_index = 0
        self.on_attempt = None

    def advance_provider(self, reason: str) -> str | None:
        """Move to the next configured provider without replaying a tool call."""
        if self.active_index + 1 >= len(self.providers):
            return None
        previous = self.providers[self.active_index]
        self.active_index += 1
        current = self.providers[self.active_index]
        return (f"Provider fallback: {previous.name}/{previous.model} {reason}. "
                f"Continuing with {current.name}/{current.model} and the existing run history.")

    async def complete_with_tool_call(self, messages: list[dict[str, Any]], tools: list[dict[str, Any]],
                                      on_response=None, max_plain_retries: int = 2) -> ModelReply:
        """Keep asking for a tool after plain text, then fail over providers."""
        plain_replies: dict[int, int] = {}
        while True:
            reply, switch_reason = await self.complete(messages, tools)
            if on_response:
                on_response(reply, switch_reason)
            if reply.tool_calls:
                return reply

            assistant_message = {"role": "assistant", "content": reply.content, "tool_calls": []}
            if reply.native_content is not None:
                assistant_message["gemini_native_content"] = reply.native_content
            messages.append(assistant_message)
            messages.append({"role": "user", "content": TOOL_RETRY_INSTRUCTION})
            provider_index = self.active_index
            plain_replies[provider_index] = plain_replies.get(provider_index, 0) + 1
            retries_used = plain_replies[provider_index] - 1
            if retries_used < max_plain_retries:
                continue

            reason = self.advance_provider("repeatedly returned plain text without calling a tool")
            if reason:
                if on_response:
                    on_response(None, reason)
                continue
            raise ProviderRequestError(
                self.providers[provider_index].name,
                self.providers[provider_index].model,
                "no_tool_call",
                NO_TOOL_CALL_MESSAGE,
            )

    async def complete(self, messages: list[dict[str, Any]], tools: list[dict[str, Any]]) -> tuple[ModelReply, str | None]:
        failures: list[tuple[ModelProvider, ProviderRequestError, int]] = []
        first_index = self.active_index
        for provider_index in range(first_index, len(self.providers)):
            provider = self.providers[provider_index]
            attempts = len(self.retry_delays) + 1 if provider_index == 0 else 1
            provider_failures: list[ProviderRequestError] = []
            for attempt in range(attempts):
                if self.on_attempt:
                    self.on_attempt(provider, attempt + 1, attempts)
                try:
                    reply = await provider.complete(messages, tools)
                    reason = None
                    if failures:
                        reasons = "; ".join(
                            f"{failed.name}/{failed.model} failed after {count} attempts ({error.category}{f' HTTP {error.status_code}' if error.status_code else ''}); {error}"
                            for failed, error, count in failures
                        )
                        reason = f"Provider fallback: {reasons}. Continuing with {provider.name}/{provider.model} and the existing run history. No prior tool call was replayed."
                    self.active_index = provider_index
                    return reply, reason
                except ProviderRequestError as error:
                    provider_failures.append(error)
                    if provider_index == 0 and error.category in {"authentication", "configuration"}:
                        raise
                    if provider_index != 0 or not error.retryable or attempt + 1 == attempts:
                        break
                    await self.sleep(self.retry_delays[attempt])
            final_error = provider_failures[-1]
            failures.append((provider, final_error, len(provider_failures)))

        if not failures:
            raise ProviderRequestError(self.primary.name, self.primary.model, "configuration", "No model providers are configured.")
        last = failures[-1][1]
        first_provider, first_error, first_count = failures[0]
        first_status = f" HTTP {first_error.status_code}" if first_error.status_code else ""
        detail = f"Primary {first_provider.name}/{first_provider.model} failed after {first_count} attempts ({first_error.category}{first_status}); {first_error}"
        for provider, error, count in failures[1:]:
            status = f" HTTP {error.status_code}" if error.status_code else ""
            detail += f"; fallback {provider.name}/{provider.model} also failed ({error.category}{status}) after {count} attempt(s): {error}"
        raise ProviderRequestError(last.provider, last.model, last.category, detail, status_code=last.status_code)

