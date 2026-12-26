"""Conservative local parser and planner for no-model investigations."""

from __future__ import annotations

import re
from typing import Any

from ..contracts.schemas import empty_request
from ..contracts.validation import validate_extraction
from ..core.clock import parse_datetime
from .evidence import authoritative_message
from .providers import ModelAction


_QUANTITY_WORDS = {"one": 1, "two": 2, "three": 3, "four": 4, "five": 5}


class DeterministicProvider:
    mode = "deterministic"

    def extract_request(self, message: str, current: dict, conversation: list[dict]) -> dict:
        value = empty_request()
        invoice = re.search(r"\bINV-[A-Z0-9-]+\b", message, re.IGNORECASE)
        if invoice:
            value["invoice_id"] = invoice.group(0).upper()
        lowered = message.lower()
        if re.search(r"\b(refund|money back)\b", lowered):
            value["request_type"] = "refund"
        elif re.search(r"\b(replacement|replace|exchange)\b", lowered):
            value["request_type"] = "replacement"
        quantity_match = re.search(r"\b(?:quantity|qty|for)\s*(?:of\s*)?(\d+|one|two|three|four|five)(?:\s+(?:unit|units|item|items|pair|pairs))?\b", lowered)
        if not quantity_match:
            quantity_match = re.search(r"\b(?:replace|refund|exchange)\s+(\d+|one|two|three|four|five)\b", lowered)
        if quantity_match:
            raw_quantity = quantity_match.group(1)
            value["quantity"] = int(raw_quantity) if raw_quantity.isdigit() else _QUANTITY_WORDS[raw_quantity]
        product_term = next((term for term in ("headphones", "headphone", "speaker", "phone", "laptop", "watch") if term in lowered), None)
        if product_term:
            value["product_description"] = product_term
        if re.search(r"\b(broken|fault|faulty|damaged|defective|does not work|doesn't work|don't work|do not work|not working|stopped working|missing|incorrect|malfunction)\b", lowered):
            value["reported_problem"] = message.strip()
        delivery_text = None
        deadline = None
        delivery_phrase = re.search(r"\b(?:before|by|no later than)\s+(.+?)(?:[.!?]|$)", message, re.IGNORECASE)
        current_requirement = (current.get("delivery_requirement") or {}) if isinstance(current, dict) else {}
        if delivery_phrase:
            delivery_text = delivery_phrase.group(0).strip()
            timestamp = re.search(r"(\d{4}-\d{2}-\d{2})\s+at\s+(\d{1,2}:\d{2})(?:\s*([+-]\d{2}:\d{2}|Z))?", delivery_phrase.group(1), re.IGNORECASE)
            if timestamp:
                date_text, time_text, offset = timestamp.groups()
                hour_minute = time_text if len(time_text.split(":")[0]) == 2 else "0" + time_text
                candidate = f"{date_text}T{hour_minute}:00{offset or '+05:30'}"
                if parse_datetime(candidate):
                    deadline = candidate
        elif current_requirement.get("original_text"):
            clarification_timestamp = re.search(r"\b(\d{4}-\d{2}-\d{2})\s+at\s+(\d{1,2}:\d{2})(?:\s*([+-]\d{2}:\d{2}|Z))?", message, re.IGNORECASE)
            if clarification_timestamp:
                date_text, time_text, offset = clarification_timestamp.groups()
                hour_minute = time_text if len(time_text.split(":")[0]) == 2 else "0" + time_text
                candidate = f"{date_text}T{hour_minute}:00{offset or '+05:30'}"
                if parse_datetime(candidate):
                    delivery_text = current_requirement["original_text"]
                    deadline = candidate
        address_match = re.search(r"\bdeliver(?:ed)?(?:\s+(?:it|them|the replacement|the item))?\s+to\s+(.+?)(?=\s+(?:before|by|no later than)\b|[,.!?]|$)", message, re.IGNORECASE)
        if address_match:
            value["delivery_address"] = address_match.group(1).strip()
        elif (current.get("request_type") == "replacement" and current_requirement.get("latest_delivery_at")
              and not current.get("delivery_address") and message.strip()):
            value["delivery_address"] = message.strip()
        if delivery_text:
            value["delivery_requirement"] = {"original_text": delivery_text, "latest_delivery_at": deadline}
        return validate_extraction(value)

    def next_action(self, context: dict) -> ModelAction:
        allowed = context.get("tool_descriptions", {})
        request = context.get("request") or {}
        selected = context.get("selected_item") or {}
        observations = context.get("observations") or []
        priority = ("get_purchase", "get_product_details", "get_previous_resolutions", "check_eligibility", "find_fulfilment_options")
        name = next((tool for tool in priority if tool in allowed), None)
        if name:
            if name == "get_purchase":
                arguments = {"invoice_id": request["invoice_id"]}
            elif name == "get_product_details":
                arguments = {"product_id": selected["product_id"]}
            elif name == "get_previous_resolutions":
                arguments = {"invoice_id": request["invoice_id"], "sale_item_id": selected["sale_item_id"]}
            elif name == "check_eligibility":
                arguments = {"invoice_id": request["invoice_id"], "sale_item_id": selected["sale_item_id"],
                             "request_type": request["request_type"], "quantity": request["quantity"]}
            else:
                arguments = {"product_id": selected["product_id"], "quantity": request["quantity"],
                             "delivery_address": request["delivery_address"]}
            return ModelAction("tool", {"name": name, "arguments": arguments},
                               call_id=f"det-{context['case_id']}-{len(observations) + 1}")

        failed = next((item for item in reversed(observations) if not item["succeeded"]), None)
        if failed:
            return ModelAction("response", self._blocked(context["case_id"],
                f"The {failed['tool_name']} lookup failed; no resolution recommendation was made."))

        missing = [label for key, label in (("invoice_id", "invoice number"), ("request_type", "requested remedy"),
                    ("quantity", "quantity"), ("reported_problem", "problem description")) if not request.get(key)]
        purchase = next((item for item in reversed(observations) if item["kind"] == "purchase" and item["succeeded"]), None)
        if request.get("invoice_id") and purchase and not selected:
            missing.append("which purchased item is affected")
        requirement = request.get("delivery_requirement") or {}
        if requirement.get("original_text") and not requirement.get("latest_delivery_at"):
            missing.append("delivery deadline as YYYY-MM-DD at HH:MM")
        if requirement.get("latest_delivery_at") and request.get("request_type") == "replacement" and not request.get("delivery_address"):
            missing.append("delivery address")
        if missing:
            question = "Please provide " + ", ".join(missing) + "."
            return ModelAction("response", {"case_id": context["case_id"], "status": "NEEDS_INFORMATION", "message": question,
                "clarification": {"question": question, "missing_fields": missing},
                "findings": {"eligibility": None, "refund_assessment": None, "fulfilment_options": None, "delivery_feasibility": None},
                "unresolved_issues": missing, "evidence_references": []})

        eligibility_observation = next((item for item in reversed(observations)
                                        if item["kind"] == "eligibility" and item["succeeded"]), None)
        if eligibility_observation is None:
            return ModelAction("response", self._blocked(context["case_id"], "No verified eligibility assessment is available."))
        result = eligibility_observation["result"]
        findings = {"eligibility": result.get("eligibility"), "refund_assessment": result.get("refund_assessment"),
                    "fulfilment_options": None, "delivery_feasibility": None}
        fulfilment = next((item for item in reversed(observations) if item["kind"] == "fulfilment" and item["succeeded"]), None)
        if fulfilment:
            findings["fulfilment_options"] = fulfilment["result"]
            deadline = (request.get("delivery_requirement") or {}).get("latest_delivery_at")
            if deadline:
                deadline_dt = parse_datetime(deadline)
                options = fulfilment["result"].get("options", [])
                feasible = [item for item in options if item.get("can_fulfil_quantity") and
                            parse_datetime(item.get("estimated_delivery_at")) and parse_datetime(item["estimated_delivery_at"]) <= deadline_dt]
                findings["delivery_feasibility"] = {"deadline": deadline, "feasible": bool(feasible),
                                                    "matching_option_ids": [item["location_id"] for item in feasible]}
        refs = [item["observation_id"] for item in observations if item["succeeded"]]
        return ModelAction("response", {"case_id": context["case_id"], "status": "COMPLETED",
            "message": authoritative_message(findings), "clarification": None, "findings": findings,
            "unresolved_issues": [], "evidence_references": refs})

    @staticmethod
    def _blocked(case_id: str, message: str) -> dict:
        return {"case_id": case_id, "status": "ESCALATED", "message": message, "clarification": None,
                "findings": {"eligibility": None, "refund_assessment": None, "fulfilment_options": None, "delivery_feasibility": None},
                "unresolved_issues": [message], "evidence_references": []}
