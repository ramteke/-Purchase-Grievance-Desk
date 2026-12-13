"""OpenAI Responses API provider shared by API-key and ChatGPT-plan auth."""

from __future__ import annotations

import json
import urllib.error
import urllib.request
from typing import Any, Callable

from .providers import ModelAction
from .extraction import extraction_prompt
from ..contracts.schemas import AGENT_RESPONSE_SCHEMA, EXTRACTION_SCHEMA, TOOL_PARAMETER_SCHEMAS


class ResponsesProvider:
    """Uses Responses structured output and returns actions in runtime format."""

    def __init__(self, credential: Callable[[], str], model: str, timeout: float = 180.0):
        self.credential = credential
        self.model = model
        self.timeout = timeout

    def extract_request(self, message: str, current: dict, conversation: list[dict]) -> dict:
        del conversation
        output = self._response(
            instructions="Extract only facts stated by the salesperson. Never infer missing facts.",
            input_text=extraction_prompt(message, current),
            schema=EXTRACTION_SCHEMA,
        )
        return self._json_output(output, "Request extraction")

    def next_action(self, context: dict) -> ModelAction:
        state = {
            "case_id": context["case_id"],
            "request": context["request"],
            "selected_item": context.get("selected_item"),
            "observations": context["observations"],
            "conversation": context["conversation"],
            "previous_outcome": context.get("previous_outcome"),
            "validation_feedback": context.get("validation_feedback", []),
        }
        tools = [
            {
                "type": "function",
                "name": name,
                "description": description,
                "parameters": TOOL_PARAMETER_SCHEMAS[name],
                "strict": True,
            }
            for name, description in context["tool_descriptions"].items()
        ]
        output = self._response(
            instructions=context["instructions"],
            input_text=json.dumps(state, ensure_ascii=False),
            schema=AGENT_RESPONSE_SCHEMA,
            tools=tools,
            strict_schema=False,
        )
        calls = [item for item in output.get("output", []) if item.get("type") == "function_call"]
        if calls:
            if len(calls) != 1:
                raise RuntimeError("Parallel or multiple tool calls are disabled")
            call = calls[0]
            try:
                arguments = json.loads(call.get("arguments", "{}"))
            except json.JSONDecodeError as exc:
                raise RuntimeError("OpenAI returned invalid tool arguments") from exc
            return ModelAction(
                "tool",
                {"name": call.get("name"), "arguments": arguments},
                call_id=call.get("call_id"),
            )
        return ModelAction("response", self._json_output(output, "Agent response"))

    def _response(
        self,
        instructions: str,
        input_text: str,
        schema: dict,
        tools: list[dict] | None = None,
        strict_schema: bool = True,
    ) -> dict:
        payload: dict[str, Any] = {
            "model": self._resolve_model(),
            "instructions": instructions,
            "input": [{"role": "user", "content": input_text}],
            "text": {
                "format": {
                    "type": "json_schema",
                    "name": schema["name"],
                    "schema": {key: value for key, value in schema.items() if key != "name"},
                    "strict": strict_schema,
                }
            },
            "store": False,
            "stream": True,
        }
        if tools:
            payload["tools"] = tools
            payload["parallel_tool_calls"] = False
        request = urllib.request.Request(
            "https://api.openai.com/v1/responses",
            data=json.dumps(payload).encode("utf-8"),
            headers={
                "Authorization": f"Bearer {self.credential()}",
                "Content-Type": "application/json",
                "Accept": "text/event-stream",
            },
            method="POST",
        )
        try:
            with urllib.request.urlopen(request, timeout=self.timeout) as response:
                completed = None
                for raw_line in response:
                    line = raw_line.decode("utf-8", errors="replace").strip()
                    if not line.startswith("data:"):
                        continue
                    event_data = line[5:].strip()
                    if not event_data or event_data == "[DONE]":
                        continue
                    try:
                        event = json.loads(event_data)
                    except json.JSONDecodeError:
                        continue
                    if event.get("type") == "response.failed":
                        error = event.get("response", {}).get("error") or {}
                        raise RuntimeError(f"OpenAI response failed: {error.get('message', error.get('code', 'unknown error'))}")
                    if event.get("type") == "response.completed":
                        completed = event.get("response")
                if not isinstance(completed, dict):
                    raise RuntimeError("OpenAI response stream ended before completion")
                return completed
        except urllib.error.HTTPError as exc:
            detail = exc.read().decode("utf-8", errors="replace")
            raise RuntimeError(f"OpenAI returned HTTP {exc.code}: {detail}") from exc
        except (urllib.error.URLError, TimeoutError, OSError) as exc:
            raise RuntimeError(f"Could not reach OpenAI Responses API: {exc}") from exc

    @staticmethod
    def _json_output(response: dict, label: str) -> dict:
        text = response.get("output_text")
        if not isinstance(text, str):
            chunks = []
            for item in response.get("output", []):
                if item.get("type") == "message":
                    chunks.extend(
                        part.get("text", "")
                        for part in item.get("content", [])
                        if part.get("type") == "output_text"
                    )
            text = "".join(chunks)
        if not text:
            raise RuntimeError(f"{label} did not contain structured JSON")
        try:
            value = json.loads(text)
        except json.JSONDecodeError as exc:
            raise RuntimeError(f"{label} returned invalid JSON: {exc}") from exc
        if not isinstance(value, dict):
            raise RuntimeError(f"{label} must return a JSON object")
        return value

    def _resolve_model(self) -> str:
        return self.model


class OpenAIAPIProvider(ResponsesProvider):
    mode = "openai"

    def __init__(self, api_key: str, model: str, timeout: float = 180.0):
        if not api_key:
            raise ValueError("OPENAI_API_KEY is required when GRIEVANCE_PROVIDER=openai")
        if not model:
            raise ValueError("OPENAI_MODEL is required when GRIEVANCE_PROVIDER=openai")
        super().__init__(lambda: api_key, model, timeout)


class ChatGPTPlanProvider(ResponsesProvider):
    mode = "chatgpt"

    def __init__(self, auth: Any, model: str, timeout: float = 180.0):
        self.auth = auth
        super().__init__(auth.get_access_token, model, timeout)

    def _resolve_model(self) -> str:
        if self.model:
            return self.model
        models = self.auth.list_models()
        if not models or not models[0].get("slug"):
            raise RuntimeError("No ChatGPT-plan models are available to this account")
        self.model = models[0]["slug"]
        return self.model
