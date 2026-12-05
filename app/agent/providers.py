"""Mock and official OpenAI Responses API provider implementations."""

from __future__ import annotations

import json
import re
import uuid
from dataclasses import dataclass
from typing import Any

from .extraction import mock_extract, openai_extraction_prompt
from ..contracts.schemas import AGENT_RESPONSE_SCHEMA, EXTRACTION_SCHEMA, TOOL_PARAMETER_SCHEMAS


@dataclass
class ModelAction:
    kind: str
    value: Any
    call_id: str | None = None


class MockProvider:
    """Deterministic model substitute; it still uses the production runtime and tools."""

    mode = "mock"

    def extract_request(self, message: str, current: dict, conversation: list[dict]) -> dict:
        return mock_extract(message, current)

    def next_action(self, context: dict) -> ModelAction:
        case_id = context["case_id"]
        request = context["request"]
        observations = context["observations"]
        if request.get("invoice_id") == "INV-UNSUPPORTED" and not observations:
            # Deliberate mock-only fault injection: exercise evidence rejection and bounded escalation.
            unsupported = self._response(
                case_id,
                "COMPLETED",
                "The replacement is eligible and will arrive before the deadline.",
                findings={
                    "eligibility": {"status": "ELIGIBLE", "invoice_id": request.get("invoice_id")},
                    "refund_assessment": None,
                    "fulfilment_options": None,
                    "delivery_feasibility": None,
                },
            )
            return ModelAction("response", unsupported)
        purchase_obs = self._latest(observations, "purchase")
        selected = context.get("selected_item")
        if not request.get("invoice_id"):
            return self._clarify(case_id, "What is the invoice number? I need it to verify the purchase.", ["invoice_id"])
        if request.get("request_type") is None:
            return self._clarify(case_id, "Would the customer prefer a replacement or a refund assessment?", ["request_type"])
        if request.get("product_description") is None and selected is None:
            return self._clarify(case_id, "Which product or item on this invoice is the complaint about?", ["product_description"])
        if purchase_obs is None:
            return self._tool("get_purchase", {"invoice_id": request["invoice_id"]})
        if not purchase_obs["succeeded"]:
            return self._response(case_id, "FAILED", "I could not verify the purchase because the purchase service did not return a successful result.", findings=self._empty_findings(), issues=[purchase_obs["result"].get("error", {}).get("message", "Purchase lookup failed")], refs=[purchase_obs["observation_id"]])
        items = purchase_obs["result"].get("purchase", {}).get("items", [])
        matching = self._matching_items(items, request.get("product_description"))
        if selected is None:
            if len(matching) == 0:
                return self._response(case_id, "COMPLETED", "The invoice was found, but no purchased item matches the reported product. No recommendation can be made.", issues=["No purchased line item matched the product description"], refs=[purchase_obs["observation_id"]])
            if len(matching) > 1:
                labels = "; ".join(f"{item['product_description']} ({item['sale_item_id']})" for item in matching)
                return self._clarify(case_id, f"This invoice contains multiple matching items: {labels}. Which item should I investigate? Reply with its sale item ID or product name.", ["sale_item_id"])
            selected = matching[0]
            return ModelAction("select_item", selected)
        product_obs = self._latest(observations, "product")
        if product_obs is None:
            return self._tool("get_product_details", {"product_id": selected["product_id"]})
        if not product_obs["succeeded"]:
            return self._response(case_id, "FAILED", "The product service failed, so I cannot complete the investigation.", issues=["Product details unavailable"], refs=[product_obs["observation_id"]])
        previous_obs = self._latest(observations, "previous_resolutions")
        if previous_obs is None:
            return self._tool("get_previous_resolutions", {"invoice_id": request["invoice_id"], "sale_item_id": selected["sale_item_id"]})
        if request.get("quantity") is None:
            return self._clarify(case_id, "How many units are affected? The purchase quantity does not establish how many are affected.", ["quantity"])
        if request.get("request_type") == "replacement" and request.get("delivery_address") is None:
            return self._clarify(case_id, "What delivery address should I use to check replacement delivery estimates?", ["delivery_address"])
        if request.get("request_type") == "replacement":
            requirement = request.get("delivery_requirement") or {}
            if requirement.get("original_text") and not requirement.get("latest_delivery_at"):
                return self._clarify(case_id, f"What exact date and cutoff time does ‘{requirement['original_text']}’ mean? Please include a date and local time.", ["delivery_requirement.latest_delivery_at"])
        eligibility_obs = self._latest(observations, "eligibility")
        if eligibility_obs is None:
            return self._tool("check_eligibility", {
                "invoice_id": request["invoice_id"], "sale_item_id": selected["sale_item_id"],
                "request_type": request["request_type"], "quantity": request["quantity"],
            })
        if not eligibility_obs["succeeded"]:
            return self._response(case_id, "FAILED", "Eligibility could not be checked because the service did not return a result.", issues=["Eligibility service unavailable"], refs=[eligibility_obs["observation_id"]])
        eligibility = eligibility_obs["result"].get("eligibility", {})
        if eligibility.get("status") == "MANUAL_REVIEW":
            return self._complete(context, eligibility_obs, None)
        if eligibility.get("status") == "INELIGIBLE":
            return self._complete(context, eligibility_obs, None)
        if request["request_type"] == "refund":
            return self._complete(context, eligibility_obs, None)
        fulfilment_obs = self._latest(observations, "fulfilment")
        if fulfilment_obs is None:
            return self._tool("find_fulfilment_options", {
                "product_id": selected["product_id"], "quantity": request["quantity"], "delivery_address": request["delivery_address"],
            })
        if not fulfilment_obs["succeeded"]:
            return self._response(case_id, "FAILED", "Replacement delivery options could not be checked because the service failed.", issues=["Fulfilment service unavailable"], refs=[fulfilment_obs["observation_id"]])
        return self._complete(context, eligibility_obs, fulfilment_obs)

    @staticmethod
    def _latest(observations: list[dict], kind: str) -> dict | None:
        return next((item for item in reversed(observations) if item["kind"] == kind), None)

    @staticmethod
    def _matching_items(items: list[dict], description: str | None) -> list[dict]:
        if not description:
            return items
        words = {w for w in re.findall(r"[a-z0-9]+", description.lower()) if len(w) > 2}
        matches = [item for item in items if words.intersection(re.findall(r"[a-z0-9]+", item["product_description"].lower()))]
        return matches or items

    def _tool(self, name: str, arguments: dict) -> ModelAction:
        return ModelAction("tool", {"name": name, "arguments": arguments}, f"mock-{name}-{uuid.uuid4().hex[:12]}")

    def _clarify(self, case_id: str, question: str, fields: list[str]) -> ModelAction:
        return ModelAction("response", self._response(case_id, "NEEDS_INFORMATION", question, clarification={"question": question, "missing_fields": fields}))

    @staticmethod
    def _empty_findings() -> dict:
        return {"eligibility": None, "refund_assessment": None, "fulfilment_options": None, "delivery_feasibility": None}

    def _response(self, case_id: str, status: str, message: str, clarification: dict | None = None,
                  findings: dict | None = None, issues: list[str] | None = None, refs: list[str] | None = None) -> dict:
        return {"case_id": case_id, "status": status, "message": message, "clarification": clarification,
                "findings": findings or self._empty_findings(), "unresolved_issues": issues or [], "evidence_references": refs or []}

    def _complete(self, context: dict, eligibility_obs: dict, fulfilment_obs: dict | None) -> ModelAction:
        refs = [eligibility_obs["observation_id"]]
        findings = self._empty_findings()
        findings["eligibility"] = eligibility_obs["result"]["eligibility"]
        findings["refund_assessment"] = eligibility_obs["result"].get("refund_assessment")
        issues: list[str] = []
        message = "Investigation completed."
        if fulfilment_obs:
            refs.append(fulfilment_obs["observation_id"])
            findings["fulfilment_options"] = fulfilment_obs["result"]
            requirement = context["request"]["delivery_requirement"]
            deadline = requirement.get("latest_delivery_at")
            options = fulfilment_obs["result"].get("options", [])
            qualifying = [o for o in options if o["can_fulfil_quantity"]]
            if deadline:
                from ..core.clock import parse_datetime
                deadline_dt = parse_datetime(deadline)
                feasible = [o for o in qualifying if parse_datetime(o["estimated_delivery_at"]) <= deadline_dt]
                findings["delivery_feasibility"] = {"deadline": deadline, "feasible": bool(feasible), "matching_option_ids": [o["location_id"] for o in feasible]}
                message = "A replacement option is estimated to meet the requested deadline; this is a recommendation only." if feasible else "Replacement eligibility is supported, but available delivery estimates are later than the requested deadline."
            else:
                findings["delivery_feasibility"] = {"deadline": None, "feasible": None, "reason": "No exact deadline was supplied"}
                issues.append("No confirmed delivery deadline was provided")
            if not qualifying:
                message = "Replacement eligibility is supported, but no location currently has enough stock to fulfil the requested quantity."
                issues.append("No fulfilment option has sufficient stock")
        elif findings["eligibility"]["status"] == "INELIGIBLE":
            message = "Investigation completed: the requested resolution is not eligible under the configured demo policy."
        elif findings["eligibility"]["status"] == "MANUAL_REVIEW":
            message = "Investigation completed: a manual inspection is required before a resolution can be recommended."
            issues.append("Manual inspection required")
        elif findings["refund_assessment"]:
            message = "Investigation completed with a supported refund assessment. No refund was executed."
        response = self._response(context["case_id"], "COMPLETED", message, findings=findings, issues=issues, refs=refs)
        return ModelAction("response", response)


class OpenAIProvider:
    mode = "openai"

    def __init__(self, api_key: str, model: str):
        from openai import OpenAI

        self.client = OpenAI(api_key=api_key)
        self.model = model
        self.last_output_items: list[dict] = []

    def extract_request(self, message: str, current: dict, conversation: list[dict]) -> dict:
        response = self.client.responses.create(
            model=self.model,
            input=[{"role": "user", "content": openai_extraction_prompt(message, current)}],
            text={"format": {"type": "json_schema", "name": EXTRACTION_SCHEMA["name"],
                              "schema": {key: value for key, value in EXTRACTION_SCHEMA.items() if key != "name"},
                              "strict": True}},
        )
        if response.status != "completed":
            raise RuntimeError(f"Request extraction incomplete: {response.status}")
        if any(getattr(item, "type", "") == "refusal" for item in response.output):
            raise RuntimeError("Request extraction was refused")
        payload = json.loads(response.output_text)
        return payload

    def next_action(self, context: dict) -> ModelAction:
        tools = []
        descriptions = context["tool_descriptions"]
        for name, schema in TOOL_PARAMETER_SCHEMAS.items():
            tools.append({"type": "function", "name": name, "description": descriptions[name], "parameters": schema, "strict": True})
        input_items = list(context.get("history", []))
        input_items.extend([
            {"role": "developer", "content": context["instructions"]},
            {"role": "user", "content": json.dumps({
                "case_id": context["case_id"], "request": context["request"], "selected_item": context.get("selected_item"),
                "observations": context["observations"], "conversation": context["conversation"],
            }, ensure_ascii=False)},
        ])
        response = self.client.responses.create(
            model=self.model,
            input=input_items,
            tools=tools,
            parallel_tool_calls=False,
            text={"format": {"type": "json_schema", "name": AGENT_RESPONSE_SCHEMA["name"],
                              "schema": {key: value for key, value in AGENT_RESPONSE_SCHEMA.items() if key != "name"},
                              "strict": True}},
        )
        if response.status != "completed":
            raise RuntimeError(f"Agent response incomplete: {response.status}")
        output_items = [item.model_dump(mode="json") for item in response.output]
        self.last_output_items = output_items
        calls = [item for item in output_items if item.get("type") == "function_call"]
        if calls:
            if len(calls) != 1:
                raise RuntimeError("Parallel or multiple function calls are disabled")
            call = calls[0]
            return ModelAction("tool", {"name": call["name"], "arguments": json.loads(call["arguments"])}, call["call_id"])
        text = response.output_text
        if not text:
            raise RuntimeError("Agent response contained neither a function call nor structured output")
        return ModelAction("response", json.loads(text))
