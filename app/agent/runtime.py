"""Custom single-agent execution loop and persisted same-case resumption."""

from __future__ import annotations

import json
import threading
import time
import uuid
from typing import Any

from .evidence import authoritative_display, authoritative_message, validate_completion
from .instructions import AGENT_INSTRUCTIONS
from .providers import MockProvider, OpenAIProvider
from ..integrations.rest_client import BackendClient
from ..storage.store import CaseStore
from ..integrations.tools import TOOL_DESCRIPTIONS, ToolRegistry
from ..contracts.validation import (
    ValidationError,
    merge_request,
    operation_fingerprint,
    validate_agent_response,
    validate_tool_arguments,
    validate_tool_prerequisites,
)


class GrievanceRuntime:
    def __init__(self, store: CaseStore, provider: Any, backend: BackendClient, settings: Any):
        self.store = store
        self.provider = provider
        self.tools = ToolRegistry(backend)
        self.settings = settings
        self._locks: dict[str, threading.Lock] = {}
        self._locks_guard = threading.Lock()

    def _case_lock(self, case_id: str) -> threading.Lock:
        with self._locks_guard:
            return self._locks.setdefault(case_id, threading.Lock())

    def create_case(self, complaint: str) -> dict:
        if not isinstance(complaint, str) or not complaint.strip():
            raise ValidationError("complaint is required")
        case_id = "PG-" + uuid.uuid4().hex[:12].upper()
        case = self.store.create_case(case_id, complaint.strip(), self._blank_request())
        return self._run(case_id, complaint.strip(), initial=True)

    @staticmethod
    def _blank_request() -> dict:
        from ..contracts.schemas import empty_request
        return empty_request()

    def message(self, case_id: str, message: str) -> dict:
        if not isinstance(message, str) or not message.strip():
            raise ValidationError("message is required")
        if self.store.get_case(case_id) is None:
            raise KeyError(case_id)
        return self._run(case_id, message.strip(), initial=False)

    def _run(self, case_id: str, message: str, initial: bool) -> dict:
        lock = self._case_lock(case_id)
        if not lock.acquire(blocking=False):
            raise RuntimeError("This case is already being processed")
        started = time.monotonic()
        try:
            case = self.store.get_case(case_id)
            if case is None:
                raise KeyError(case_id)
            cumulative_elapsed_before_run = float(case["counters"].get("elapsed_seconds", 0))
            if not initial:
                self.store.append_conversation(case_id, "user", message)
            try:
                extraction_started = time.monotonic()
                extracted = self.provider.extract_request(message, case["request"], case["conversation"])
                merged, changed = merge_request(case["request"], extracted)
                if changed:
                    self._invalidate_changed(case_id, changed)
                # A user answer may select one of multiple verified line items without inventing a product ID.
                case = self.store.get_case(case_id)
                selected = self._resolve_selection(message, merged, case)
                self.store.update_case(case_id, request=merged, selected_item=selected, status="IN_PROGRESS", pending_question=None, final=None, findings=None)
                self.store.add_trace(case_id, "extraction", "model", "Structured request extracted and validated", {
                    "request": merged, "changed_fields": sorted(changed),
                }, int((time.monotonic() - extraction_started) * 1000))
            except Exception as exc:
                return self._terminal(case_id, "FAILED", f"Request extraction failed: {exc}", [str(exc)])

            for _ in range(self.settings.max_model_turns):
                case = self.store.get_case(case_id)
                counters = case["counters"]
                elapsed = time.monotonic() - started
                counters["elapsed_seconds"] = cumulative_elapsed_before_run + elapsed
                # Cumulative wall-time is per run; model/tool counts persist across all clarifications.
                self.store.update_case(case_id, counters=counters)
                if counters.get("model_turns", 0) >= self.settings.max_model_turns or counters["elapsed_seconds"] > self.settings.max_elapsed_seconds:
                    return self._terminal(case_id, "ESCALATED", "Investigation limits were reached. A staff member should continue the review.", ["Execution limit reached"])
                observations = self.store.observations(case_id)
                context = {
                    "case_id": case_id,
                    "request": case["request"],
                    "selected_item": case["selected_item"],
                    "observations": observations,
                    "conversation": case["conversation"],
                    "history": case["history"],
                    "instructions": AGENT_INSTRUCTIONS,
                    "tool_descriptions": TOOL_DESCRIPTIONS,
                }
                counters["model_turns"] = counters.get("model_turns", 0) + 1
                self.store.update_case(case_id, counters=counters)
                turn_started = time.monotonic()
                try:
                    action = self.provider.next_action(context)
                except Exception as exc:
                    self.store.add_trace(case_id, "model_error", "model", "Model response failed", {"error": str(exc)}, int((time.monotonic() - turn_started) * 1000))
                    return self._terminal(case_id, "FAILED", f"Model processing failed: {exc}", [str(exc)])
                self.store.add_trace(case_id, "model_action", "model", f"Model selected {action.kind}", {"kind": action.kind, "value": action.value}, int((time.monotonic() - turn_started) * 1000))
                if action.kind == "select_item":
                    self.store.update_case(case_id, selected_item=action.value)
                    self.store.add_trace(case_id, "item_selected", "application", "Selected a verified invoice line item", {"sale_item_id": action.value.get("sale_item_id")})
                    continue
                if action.kind == "tool":
                    result = self._execute_tool(case_id, action, case)
                    if result is None:
                        return self._terminal(case_id, "ESCALATED", "The investigative tool limit was reached.", ["Tool call or repeated operation limit reached"])
                    continue
                if action.kind == "response":
                    try:
                        reply = validate_agent_response(action.value, case_id)
                        if reply["status"] == "COMPLETED":
                            reply = validate_completion(reply, case, observations)
                        if reply["status"] == "NEEDS_INFORMATION":
                            self.store.update_case(case_id, status="NEEDS_INFORMATION", pending_question=reply["clarification"], findings=reply["findings"], final=reply)
                            self.store.add_trace(case_id, "clarification", "application", "Clarification requested", reply["clarification"])
                            return self._public_case(case_id)
                        display_findings = authoritative_display(reply, observations) if reply["status"] == "COMPLETED" else reply["findings"]
                        reply["findings"] = display_findings
                        if reply["status"] == "COMPLETED":
                            reply["message"] = authoritative_message(display_findings)
                        self.store.update_case(case_id, status=reply["status"], pending_question=None, findings=display_findings, final=reply)
                        self.store.add_trace(case_id, "final_outcome", "application", reply["message"], {"status": reply["status"], "findings": display_findings})
                        return self._public_case(case_id)
                    except ValidationError as exc:
                        self.store.add_trace(case_id, "validation_failure", "application", "Agent completion failed validation", {"issues": exc.issues})
                        counters = self.store.get_case(case_id)["counters"]
                        counters["retries"] = counters.get("retries", 0) + 1
                        self.store.update_case(case_id, counters=counters)
                        if counters["retries"] > self.settings.max_retries:
                            return self._terminal(case_id, "ESCALATED", "The model repeatedly produced an unsupported completion; this case needs staff review.", exc.issues)
                        if hasattr(self.provider, "feedback"):
                            self.provider.feedback(exc.issues)
                        continue
                return self._terminal(case_id, "FAILED", "The model returned an unsupported action.", [f"Unknown action kind: {action.kind}"])
            return self._terminal(case_id, "ESCALATED", "The model-turn limit was reached.", ["Model-turn limit reached"])
        finally:
            lock.release()

    def _execute_tool(self, case_id: str, action: Any, case: dict) -> dict | None:
        call = action.value
        name = call.get("name")
        call_id = action.call_id or "call-" + uuid.uuid4().hex[:12]
        try:
            if name not in self.tools.names:
                raise ValidationError(f"unknown tool: {name}")
            arguments = validate_tool_arguments(name, call.get("arguments"))
            observations = self.store.observations(case_id)
            validate_tool_prerequisites(name, arguments, case["request"], case["selected_item"], observations)
        except ValidationError as exc:
            self.store.add_trace(case_id, "validation_failure", "application", "Tool call rejected before execution", {"tool_name": name, "call_id": call_id, "issues": exc.issues})
            # Feed bounded errors back into live model continuation as a tool output.
            self._append_tool_continuation(case_id, name, call_id, {"ok": False, "error": exc.issues})
            counters = self.store.get_case(case_id)["counters"]
            counters["retries"] = counters.get("retries", 0) + 1
            self.store.update_case(case_id, counters=counters)
            return {} if counters["retries"] <= self.settings.max_retries else None
        fingerprint = operation_fingerprint(name, arguments)
        count = self.store.operation_count(case_id, fingerprint)
        counters = case["counters"]
        if counters.get("tool_calls", 0) >= self.settings.max_tool_calls or count >= self.settings.max_repeated_operations:
            self.store.add_trace(case_id, "limit_exhausted", "application", "Tool execution limit reached", {"tool_name": name, "fingerprint": fingerprint})
            return None
        counters["tool_calls"] = counters.get("tool_calls", 0) + 1
        operations = counters.setdefault("operations", {})
        operations[fingerprint] = operations.get(fingerprint, 0) + 1
        self.store.update_case(case_id, counters=counters)
        started = time.monotonic()
        result = None
        for attempt in range(self.settings.max_retries + 1):
            try:
                result = self.tools.invoke(name, arguments, case["request"], case["selected_item"], self.store.observations(case_id))
            except Exception as exc:
                result = None
                data = {"error": {"code": "TOOL_HANDLER_ERROR", "message": str(exc)}}
                break
            if not result.transient or attempt >= self.settings.max_retries:
                data = result.data
                break
            counters = self.store.get_case(case_id)["counters"]
            counters["retries"] = counters.get("retries", 0) + 1
            self.store.update_case(case_id, counters=counters)
        else:
            data = {"error": {"code": "RETRY_LIMIT", "message": "Transient service retries exhausted"}}
        ok = bool(result and result.ok)
        observation_id = "obs-" + uuid.uuid4().hex[:12]
        kind = {"get_purchase": "purchase", "get_product_details": "product", "get_previous_resolutions": "previous_resolutions", "check_eligibility": "eligibility", "find_fulfilment_options": "fulfilment"}.get(name, "unknown")
        self.store.add_observation(case_id, observation_id, kind, name, arguments, data, ok)
        self.store.add_operation(case_id, fingerprint, name, call_id, {"observation_id": observation_id, "ok": ok, "result": data})
        self.store.add_trace(case_id, "tool_call", "application", f"Executed {name} through simulator REST", {"call_id": call_id, "arguments": arguments}, int((time.monotonic() - started) * 1000))
        self._append_tool_continuation(case_id, name, call_id, {"observation_id": observation_id, "succeeded": ok, "result": data})
        if name == "get_purchase" and ok:
            self._maybe_select_unambiguous(case_id)
        return {"observation_id": observation_id}

    def _append_tool_continuation(self, case_id: str, name: str, call_id: str, result: dict) -> None:
        if getattr(self.provider, "mode", "mock") == "openai":
            case = self.store.get_case(case_id)
            history = list(case["history"])
            output_items = getattr(self.provider, "last_output_items", [])
            history.extend(output_items)
            history.append({"type": "function_call_output", "call_id": call_id, "output": json.dumps(result, ensure_ascii=False)})
            self.store.update_case(case_id, history=history)

    def _maybe_select_unambiguous(self, case_id: str) -> None:
        case = self.store.get_case(case_id)
        observation = next((o for o in reversed(self.store.observations(case_id)) if o["kind"] == "purchase" and o["succeeded"]), None)
        if not observation:
            return
        items = observation["result"].get("purchase", {}).get("items", [])
        description = case["request"].get("product_description") or ""
        words = {w.lower() for w in description.split() if len(w) > 2}
        matched = [item for item in items if words.intersection(item["product_description"].lower().split())]
        if len(matched) == 1:
            self.store.update_case(case_id, selected_item=matched[0])

    def _resolve_selection(self, message: str, request: dict, case: dict) -> dict | None:
        observations = self.store.observations(case["case_id"])
        purchase_obs = next((o for o in reversed(observations) if o["kind"] == "purchase" and o["succeeded"]), None)
        if not purchase_obs:
            return case.get("selected_item")
        items = purchase_obs["result"].get("purchase", {}).get("items", [])
        lower = message.lower()
        by_id = [item for item in items if item["sale_item_id"].lower() in lower]
        if len(by_id) == 1:
            return by_id[0]
        by_name = [item for item in items if item["product_description"].lower() in lower]
        if len(by_name) == 1:
            return by_name[0]
        generic = {"acme", "headphone", "headphones", "product", "model"}
        name_matches = []
        for item in items:
            distinctive = {word.lower().strip(".,") for word in item["product_description"].split()} - generic
            if distinctive and any(word in lower for word in distinctive):
                name_matches.append(item)
        if len(name_matches) == 1:
            return name_matches[0]
        # Existing verified selection remains unless the salesperson changed invoice/product.
        if case.get("selected_item") and case["selected_item"].get("sale_item_id") in {i["sale_item_id"] for i in items}:
            if "invoice_id" not in request:
                return case["selected_item"]
        return None

    def _invalidate_changed(self, case_id: str, changed: set[str]) -> None:
        if not changed:
            return
        kinds = {"eligibility", "fulfilment"}
        if "invoice_id" in changed:
            kinds.update({"purchase", "product", "previous_resolutions"})
        if "product_description" in changed:
            kinds.update({"product", "previous_resolutions"})
        if "request_type" in changed or "quantity" in changed:
            kinds.add("eligibility")
        if "delivery_address" in changed or "delivery_requirement" in changed or "quantity" in changed:
            kinds.add("fulfilment")
        if "product_id" in changed:
            kinds.update({"product", "eligibility", "fulfilment"})
        self.store.invalidate_observations(case_id, kinds, "Request facts changed; dependent evidence was invalidated")
        self.store.update_case(case_id, selected_item=None if "invoice_id" in changed or "product_description" in changed else self.store.get_case(case_id)["selected_item"])

    def _terminal(self, case_id: str, status: str, message: str, issues: list[str]) -> dict:
        from .providers import MockProvider
        final = {"case_id": case_id, "status": status, "message": message, "clarification": None,
                 "findings": MockProvider._empty_findings(), "unresolved_issues": issues, "evidence_references": []}
        self.store.update_case(case_id, status=status, final=final, pending_question=None)
        self.store.add_trace(case_id, "final_outcome", "application", message, {"status": status, "unresolved_issues": issues})
        return self._public_case(case_id)

    def _public_case(self, case_id: str) -> dict:
        case = self.store.get_case(case_id)
        if case is None:
            raise KeyError(case_id)
        return {"case_id": case_id, "status": case["status"], "request": case["request"],
                "selected_item": case["selected_item"], "conversation": case["conversation"],
                "pending_question": case["pending_question"], "findings": case["findings"],
                "final": case["final"], "counters": case["counters"]}


def make_provider(settings: Any) -> Any:
    if settings.provider == "openai":
        return OpenAIProvider(settings.openai_api_key, settings.openai_model)
    return MockProvider()
