"""Custom single-agent execution loop and persisted same-case resumption."""

from __future__ import annotations

import threading
import time
import uuid
from typing import Any

from .evidence import authoritative_display, authoritative_message, validate_completion
from .instructions import AGENT_INSTRUCTIONS
from .providers import OllamaProvider
from .openai_provider import ChatGPTPlanProvider, OpenAIAPIProvider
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
        health = self.tools.client.health()
        if not health.ok or health.data.get("status") != "ok":
            raise RuntimeError(
                f"Business-data simulator is unavailable at {self.tools.client.base_url}. "
                "Start the simulator before creating a live investigation."
            )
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
        validation_feedback: list[dict] = []
        try:
            case = self.store.get_case(case_id)
            if case is None:
                raise KeyError(case_id)
            previous_outcome = case.get("final")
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
                allowed_tools = self._allowed_tools(case, observations)
                context = {
                    "case_id": case_id,
                    "request": case["request"],
                    "selected_item": case["selected_item"],
                    "observations": observations,
                    "conversation": case["conversation"],
                    "previous_outcome": previous_outcome,
                    "instructions": AGENT_INSTRUCTIONS,
                    "tool_descriptions": {name: TOOL_DESCRIPTIONS[name] for name in allowed_tools},
                    "validation_feedback": validation_feedback,
                }
                counters["model_turns"] = counters.get("model_turns", 0) + 1
                self.store.update_case(case_id, counters=counters)
                turn_started = time.monotonic()
                try:
                    action = self.provider.next_action(context)
                except Exception as exc:
                    self.store.add_trace(case_id, "model_error", "model", "Model response failed", {"error": str(exc)}, int((time.monotonic() - turn_started) * 1000))
                    return self._terminal(case_id, "FAILED", f"Model processing failed: {exc}", [str(exc)])
                self.store.add_trace(case_id, "model_action", "model", f"Model selected {action.kind}", {
                    "kind": action.kind, "value": action.value, "allowed_tools": sorted(allowed_tools),
                }, int((time.monotonic() - turn_started) * 1000))
                if action.kind == "select_item":
                    self.store.update_case(case_id, selected_item=action.value)
                    self.store.add_trace(case_id, "item_selected", "application", "Selected a verified invoice line item", {"sale_item_id": action.value.get("sale_item_id")})
                    continue
                if action.kind == "tool":
                    result = self._execute_tool(case_id, action, case, validation_feedback, allowed_tools)
                    if result is None:
                        return self._terminal(case_id, "ESCALATED", "The investigative tool could not be completed safely.", ["Tool execution stopped without a result"])
                    if "terminal" in result:
                        terminal = result["terminal"]
                        return self._terminal(case_id, terminal["status"], terminal["message"], terminal["issues"])
                    continue
                if action.kind == "response":
                    try:
                        reply = validate_agent_response(action.value, case_id)
                        if reply["status"] == "COMPLETED":
                            blocker = self._completion_blocker(case, observations)
                            if blocker:
                                raise ValidationError(blocker)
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
                        validation_feedback.append({"response_validation_issues": exc.issues})
                        continue
                return self._terminal(case_id, "FAILED", "The model returned an unsupported action.", [f"Unknown action kind: {action.kind}"])
            return self._terminal(case_id, "ESCALATED", "The model-turn limit was reached.", ["Model-turn limit reached"])
        finally:
            lock.release()

    @staticmethod
    def _has_observation(observations: list[dict], tool_name: str, arguments: dict, succeeded: bool) -> bool:
        return any(
            item["tool_name"] == tool_name
            and item["arguments"] == arguments
            and item["succeeded"] is succeeded
            for item in observations
        )

    def _allowed_tools(self, case: dict, observations: list[dict]) -> set[str]:
        """Return only the next evidence-gathering step; an empty set means finalize/clarify."""
        request = case["request"]
        invoice_id = request.get("invoice_id")
        if not invoice_id:
            return set()

        purchase_args = {"invoice_id": invoice_id}
        if not self._has_observation(observations, "get_purchase", purchase_args, True):
            if self._has_observation(observations, "get_purchase", purchase_args, False):
                return set()
            return {"get_purchase"}

        selected = case.get("selected_item")
        if not selected:
            return set()

        product_args = {"product_id": selected.get("product_id")}
        if not self._has_observation(observations, "get_product_details", product_args, True):
            if self._has_observation(observations, "get_product_details", product_args, False):
                return set()
            return {"get_product_details"}

        resolution_args = {"invoice_id": invoice_id, "sale_item_id": selected.get("sale_item_id")}
        if not self._has_observation(observations, "get_previous_resolutions", resolution_args, True):
            if self._has_observation(observations, "get_previous_resolutions", resolution_args, False):
                return set()
            return {"get_previous_resolutions"}

        request_type, quantity = request.get("request_type"), request.get("quantity")
        if request_type not in {"replacement", "refund"} or not isinstance(quantity, int):
            return set()
        eligibility_args = {
            "invoice_id": invoice_id,
            "sale_item_id": selected.get("sale_item_id"),
            "request_type": request_type,
            "quantity": quantity,
        }
        if not self._has_observation(observations, "check_eligibility", eligibility_args, True):
            if self._has_observation(observations, "check_eligibility", eligibility_args, False):
                return set()
            return {"check_eligibility"}

        eligibility = next(
            (
                item["result"].get("eligibility")
                for item in reversed(observations)
                if item["tool_name"] == "check_eligibility"
                and item["arguments"] == eligibility_args
                and item["succeeded"]
            ),
            None,
        )
        if request_type == "replacement" and eligibility and eligibility.get("status") == "ELIGIBLE":
            address = request.get("delivery_address")
            if address:
                fulfillment_args = {
                    "product_id": selected.get("product_id"),
                    "quantity": quantity,
                    "delivery_address": address,
                }
                if not self._has_observation(observations, "find_fulfilment_options", fulfillment_args, True):
                    if self._has_observation(observations, "find_fulfilment_options", fulfillment_args, False):
                        return set()
                    return {"find_fulfilment_options"}
        return set()

    def _completion_blocker(self, case: dict, observations: list[dict]) -> str | None:
        """Require the finite, case-relevant evidence path before accepting completion."""
        request = case["request"]
        invoice_id = request.get("invoice_id")
        if not invoice_id:
            return "A case cannot be completed before its invoice number is confirmed"
        if not self._has_observation(observations, "get_purchase", {"invoice_id": invoice_id}, True):
            return "A case cannot be completed without a successful purchase lookup for the current invoice"
        selected = case.get("selected_item")
        if not selected:
            return "A case cannot be completed until one verified invoice item is selected"
        if not self._has_observation(observations, "get_product_details", {"product_id": selected.get("product_id")}, True):
            return "A case cannot be completed without verified product details"
        resolution_args = {"invoice_id": invoice_id, "sale_item_id": selected.get("sale_item_id")}
        if not self._has_observation(observations, "get_previous_resolutions", resolution_args, True):
            return "A case cannot be completed without checking prior resolutions for the selected item"
        request_type, quantity = request.get("request_type"), request.get("quantity")
        if request_type not in {"replacement", "refund"} or not isinstance(quantity, int):
            return "A case cannot be completed until the requested remedy and quantity are known"
        eligibility_args = {
            "invoice_id": invoice_id,
            "sale_item_id": selected.get("sale_item_id"),
            "request_type": request_type,
            "quantity": quantity,
        }
        if not self._has_observation(observations, "check_eligibility", eligibility_args, True):
            return "A case cannot be completed without a successful eligibility assessment"
        eligibility = next(
            (
                item["result"].get("eligibility")
                for item in reversed(observations)
                if item["tool_name"] == "check_eligibility"
                and item["arguments"] == eligibility_args
                and item["succeeded"]
            ),
            None,
        )
        if request_type == "replacement" and eligibility and eligibility.get("status") == "ELIGIBLE":
            address = request.get("delivery_address")
            if request.get("delivery_requirement", {}).get("latest_delivery_at") and not address:
                return "A case cannot assess a requested delivery deadline without a delivery address"
            if address:
                fulfillment_args = {
                    "product_id": selected.get("product_id"),
                    "quantity": quantity,
                    "delivery_address": address,
                }
                if not self._has_observation(observations, "find_fulfilment_options", fulfillment_args, True):
                    return "A case cannot be completed without the requested replacement fulfilment assessment"
        return None

    def _reject_tool_call(
        self,
        case_id: str,
        name: Any,
        arguments: Any,
        call_id: str,
        allowed_tools: set[str],
        issues: list[str],
        validation_feedback: list[dict],
    ) -> dict:
        counters = self.store.get_case(case_id)["counters"]
        counters["invalid_tool_calls"] = counters.get("invalid_tool_calls", 0) + 1
        self.store.update_case(case_id, counters=counters)
        details = {
            "tool_name": name,
            "call_id": call_id,
            "arguments": arguments,
            "allowed_tools": sorted(allowed_tools),
            "issues": issues,
        }
        self.store.add_trace(case_id, "validation_failure", "application", "Tool call rejected before execution", details)
        validation_feedback.append({"tool_name": name, "arguments": arguments, "issues": issues})
        if counters["invalid_tool_calls"] > self.settings.max_retries:
            return {"terminal": {
                "status": "ESCALATED",
                "message": "The agent repeatedly requested an invalid or out-of-sequence tool. No further lookup was attempted.",
                "issues": issues,
            }}
        return {}

    def _execute_tool(
        self,
        case_id: str,
        action: Any,
        case: dict,
        validation_feedback: list[dict],
        allowed_tools: set[str],
    ) -> dict | None:
        call = action.value
        if not isinstance(call, dict):
            call = {}
        name = call.get("name")
        arguments_value = call.get("arguments")
        call_id = action.call_id or "call-" + uuid.uuid4().hex[:12]
        if not isinstance(name, str) or name not in allowed_tools:
            issue = f"{name or 'requested tool'} is not allowed at the current investigation step"
            return self._reject_tool_call(case_id, name, arguments_value, call_id, allowed_tools, [issue], validation_feedback)
        try:
            if name not in self.tools.names:
                raise ValidationError(f"unknown tool: {name}")
            arguments = validate_tool_arguments(name, arguments_value)
            observations = self.store.observations(case_id)
            validate_tool_prerequisites(name, arguments, case["request"], case["selected_item"], observations)
        except ValidationError as exc:
            return self._reject_tool_call(case_id, name, arguments_value, call_id, allowed_tools, exc.issues, validation_feedback)
        fingerprint = operation_fingerprint(name, arguments)
        count = self.store.operation_count(case_id, fingerprint)
        counters = self.store.get_case(case_id)["counters"]
        if counters.get("tool_calls", 0) >= self.settings.max_tool_calls:
            message = f"Investigation stopped after reaching the overall tool-call budget ({self.settings.max_tool_calls})."
            self.store.add_trace(case_id, "limit_exhausted", "application", message, {"tool_name": name, "arguments": arguments, "fingerprint": fingerprint})
            return {"terminal": {"status": "ESCALATED", "message": message, "issues": ["Overall tool-call budget reached"]}}
        if count >= self.settings.max_repeated_operations:
            message = f"Investigation stopped because {name} was repeated for the same arguments."
            self.store.add_trace(case_id, "duplicate_tool_suppressed", "application", message, {"tool_name": name, "arguments": arguments, "fingerprint": fingerprint})
            return {"terminal": {"status": "ESCALATED", "message": message, "issues": ["Repeated operation suppressed"]}}
        counters["tool_calls"] = counters.get("tool_calls", 0) + 1
        operations = counters.setdefault("operations", {})
        operations[fingerprint] = operations.get(fingerprint, 0) + 1
        self.store.update_case(case_id, counters=counters)
        started = time.monotonic()
        result = None
        handler_error = None
        for attempt in range(self.settings.max_retries + 1):
            try:
                result = self.tools.invoke(name, arguments, case["request"], case["selected_item"], self.store.observations(case_id))
            except Exception as exc:
                result = None
                handler_error = str(exc)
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
        self.store.add_trace(case_id, "tool_call", "application", f"Executed {name} through local business-data REST service", {"call_id": call_id, "arguments": arguments}, int((time.monotonic() - started) * 1000))
        if name == "get_purchase" and ok:
            self._maybe_select_unambiguous(case_id)
        if result is not None and result.transient:
            message = f"The business-data simulator became unavailable during {name}. No further lookups were attempted."
            return {"observation_id": observation_id, "terminal": {
                "status": "FAILED", "message": message, "issues": [data.get("error", {}).get("message", "Backend unavailable")],
            }}
        if handler_error:
            message = f"The local tool handler failed during {name}. No further lookups were attempted."
            return {"observation_id": observation_id, "terminal": {
                "status": "FAILED", "message": message, "issues": [handler_error],
            }}
        return {"observation_id": observation_id}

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
        final = {"case_id": case_id, "status": status, "message": message, "clarification": None,
                 "findings": {"eligibility": None, "refund_assessment": None, "fulfilment_options": None, "delivery_feasibility": None},
                 "unresolved_issues": issues, "evidence_references": []}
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


def make_provider(settings: Any, chatgpt_auth: Any = None) -> Any:
    if settings.provider == "test-harness":
        return None
    if settings.provider == "openai":
        return OpenAIAPIProvider(settings.openai_api_key, settings.openai_model, settings.ollama_timeout_seconds)
    if settings.provider == "chatgpt":
        if chatgpt_auth is None:
            raise ValueError("ChatGPT sign-in is not configured")
        return ChatGPTPlanProvider(chatgpt_auth, settings.chatgpt_model, settings.ollama_timeout_seconds)
    return OllamaProvider(settings.ollama_base_url, settings.ollama_model, settings.ollama_timeout_seconds)
