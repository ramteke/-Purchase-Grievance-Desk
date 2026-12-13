"""Local Ollama provider for request extraction and grievance resolution."""

from __future__ import annotations

import json
import urllib.error
import urllib.request
from dataclasses import dataclass
from typing import Any

from .extraction import extraction_prompt
from ..contracts.schemas import AGENT_RESPONSE_SCHEMA, EXTRACTION_SCHEMA, TOOL_PARAMETER_SCHEMAS


@dataclass
class ModelAction:
    kind: str
    value: Any
    call_id: str | None = None


class OllamaProvider:
    """Calls Ollama's local chat API; there is no remote-provider fallback."""

    mode = "ollama"

    def __init__(self, base_url: str, model: str, timeout: float = 180.0):
        self.base_url = base_url.rstrip("/")
        self.model = model
        self.timeout = timeout

    def extract_request(self, message: str, current: dict, conversation: list[dict]) -> dict:
        del conversation  # The current request and new message are included explicitly in the extraction prompt.
        result = self._chat(
            messages=[
                {"role": "system", "content": "Extract only facts stated by the salesperson. Never infer missing facts."},
                {"role": "user", "content": extraction_prompt(message, current)},
            ],
            response_format={key: value for key, value in EXTRACTION_SCHEMA.items() if key != "name"},
        )
        return self._json_content(result, "Request extraction")

    def next_action(self, context: dict) -> ModelAction:
        tools = [
            {
                "type": "function",
                "function": {
                    "name": name,
                    "description": description,
                    "parameters": TOOL_PARAMETER_SCHEMAS[name],
                },
            }
            for name, description in context["tool_descriptions"].items()
        ]
        state = {
            "case_id": context["case_id"],
            "request": context["request"],
            "selected_item": context.get("selected_item"),
            "observations": context["observations"],
            "conversation": context["conversation"],
            "previous_outcome": context.get("previous_outcome"),
            "validation_feedback": context.get("validation_feedback", []),
        }
        result = self._chat(
            messages=[
                {"role": "system", "content": context["instructions"]},
                {"role": "user", "content": json.dumps(state, ensure_ascii=False)},
            ],
            tools=tools,
            response_format={key: value for key, value in AGENT_RESPONSE_SCHEMA.items() if key != "name"},
        )
        message = result.get("message")
        if not isinstance(message, dict):
            raise RuntimeError("Ollama response did not contain a message")
        calls = message.get("tool_calls") or []
        if calls:
            if len(calls) != 1:
                raise RuntimeError("Parallel or multiple tool calls are disabled")
            call = calls[0].get("function", {})
            name = call.get("name")
            arguments = call.get("arguments")
            if isinstance(arguments, str):
                arguments = json.loads(arguments)
            return ModelAction("tool", {"name": name, "arguments": arguments})
        content = message.get("content")
        if not content:
            raise RuntimeError("Ollama response contained neither a tool call nor structured output")
        return ModelAction("response", self._json_content({"message": {"content": content}}, "Agent response"))

    def _chat(self, messages: list[dict], response_format: dict, tools: list[dict] | None = None) -> dict:
        payload: dict[str, Any] = {
            "model": self.model,
            "messages": messages,
            "stream": False,
            "format": response_format,
            "options": {"temperature": 0},
        }
        if tools:
            payload["tools"] = tools
        request = urllib.request.Request(
            f"{self.base_url}/api/chat",
            data=json.dumps(payload).encode("utf-8"),
            headers={"Content-Type": "application/json", "Accept": "application/json"},
            method="POST",
        )
        try:
            with urllib.request.urlopen(request, timeout=self.timeout) as response:
                data = json.loads(response.read().decode("utf-8"))
        except urllib.error.HTTPError as exc:
            detail = exc.read().decode("utf-8", errors="replace")
            raise RuntimeError(f"Ollama returned HTTP {exc.code}: {detail}") from exc
        except (urllib.error.URLError, TimeoutError, OSError) as exc:
            raise RuntimeError(f"Could not reach local Ollama at {self.base_url}: {exc}") from exc
        except (ValueError, UnicodeDecodeError) as exc:
            raise RuntimeError("Ollama returned invalid JSON") from exc
        if not isinstance(data, dict):
            raise RuntimeError("Ollama returned an invalid response")
        return data

    @staticmethod
    def _json_content(result: dict, label: str) -> dict:
        message = result.get("message")
        content = message.get("content") if isinstance(message, dict) else None
        if not isinstance(content, str) or not content.strip():
            raise RuntimeError(f"{label} did not contain structured JSON")
        try:
            value = json.loads(content)
        except json.JSONDecodeError as exc:
            raise RuntimeError(f"{label} returned invalid JSON: {exc}") from exc
        if not isinstance(value, dict):
            raise RuntimeError(f"{label} must return a JSON object")
        return value
