"""Explicit application validation and request-merging rules."""

from __future__ import annotations

import copy
import hashlib
import json
import re
from typing import Any

from ..core.clock import parse_datetime
from .schemas import AGENT_RESPONSE_SCHEMA, REQUEST_SCHEMA, TOOL_PARAMETER_SCHEMAS, empty_request


class ValidationError(ValueError):
    def __init__(self, message: str, issues: list[str] | None = None):
        super().__init__(message)
        self.issues = issues or [message]


def _is_string(value: Any) -> bool:
    return isinstance(value, str) and bool(value.strip())


def _is_int(value: Any) -> bool:
    return isinstance(value, int) and not isinstance(value, bool)


def _check_object(value: Any, label: str, allowed: set[str], required: set[str]) -> list[str]:
    issues: list[str] = []
    if not isinstance(value, dict):
        return [f"{label} must be an object"]
    unknown = set(value) - allowed
    if unknown:
        issues.append(f"{label} has unsupported properties: {sorted(unknown)}")
    missing = required - set(value)
    if missing:
        issues.append(f"{label} is missing required properties: {sorted(missing)}")
    return issues


def validate_request(value: Any, *, allow_partial: bool = False) -> dict:
    if not isinstance(value, dict):
        raise ValidationError("request must be an object")
    expected = set(REQUEST_SCHEMA["properties"])
    required = set() if allow_partial else set(REQUEST_SCHEMA["required"])
    issues = _check_object(value, "request", expected, required)
    if issues:
        raise ValidationError("invalid request", issues)

    request_type = value.get("request_type")
    if request_type is not None and request_type not in {"replacement", "refund"}:
        issues.append("request_type must be replacement, refund, or null")
    for field in ("invoice_id", "product_description", "product_id", "reported_problem", "delivery_address"):
        field_value = value.get(field)
        if field_value is not None and not _is_string(field_value):
            issues.append(f"{field} must be a non-empty string or null")
    invoice_id = value.get("invoice_id")
    if invoice_id is not None and not re.fullmatch(r"INV-[A-Za-z0-9-]+", invoice_id):
        issues.append("invoice_id must look like INV-4821")
    quantity = value.get("quantity")
    if quantity is not None and (not _is_int(quantity) or quantity < 1):
        issues.append("quantity must be a positive integer or null")

    delivery = value.get("delivery_requirement")
    if delivery is None and not allow_partial:
        issues.append("delivery_requirement must be an object")
    elif delivery is not None:
        delivery_issues = _check_object(
            delivery,
            "delivery_requirement",
            {"original_text", "latest_delivery_at"},
            set() if allow_partial else {"original_text", "latest_delivery_at"},
        )
        issues.extend(delivery_issues)
        if isinstance(delivery, dict):
            original_text = delivery.get("original_text")
            latest = delivery.get("latest_delivery_at")
            if original_text is not None and not _is_string(original_text):
                issues.append("delivery_requirement.original_text must be a non-empty string or null")
            if latest is not None:
                if not _is_string(latest) or parse_datetime(latest) is None:
                    issues.append("delivery_requirement.latest_delivery_at must be an ISO timestamp or null")
    if issues:
        raise ValidationError("invalid request", issues)
    return copy.deepcopy(value)


def validate_extraction(value: Any) -> dict:
    """Extraction is a complete contract; missing facts are represented by null."""
    return validate_request(value, allow_partial=False)


def validate_tool_arguments(tool_name: str, arguments: Any) -> dict:
    if tool_name not in TOOL_PARAMETER_SCHEMAS:
        raise ValidationError(f"unknown tool: {tool_name}")
    if not isinstance(arguments, dict):
        raise ValidationError("tool arguments must be an object")
    schema = TOOL_PARAMETER_SCHEMAS[tool_name]
    issues = _check_object(arguments, f"{tool_name} arguments", set(schema["properties"]), set(schema["required"]))
    for name, value in arguments.items():
        if name in {"invoice_id", "sale_item_id", "product_id", "delivery_address"}:
            if not _is_string(value):
                issues.append(f"{tool_name}.{name} must be a non-empty string")
        elif name == "request_type":
            if value not in {"replacement", "refund"}:
                issues.append(f"{tool_name}.request_type must be replacement or refund")
        elif name == "quantity":
            if not _is_int(value) or value < 1:
                issues.append(f"{tool_name}.quantity must be a positive integer")
    if issues:
        raise ValidationError("invalid tool arguments", issues)
    return copy.deepcopy(arguments)


def validate_tool_result(tool_name: str, value: Any) -> dict:
    """Validate successful business-service results before recording evidence."""
    if not isinstance(value, dict):
        raise ValidationError(f"{tool_name} result must be an object")

    def object_at(parent: dict, key: str) -> dict:
        child = parent.get(key)
        if not isinstance(child, dict):
            raise ValidationError(f"{tool_name} result field {key} must be an object")
        return child

    if tool_name == "get_purchase":
        purchase = object_at(value, "purchase")
        if not _is_string(purchase.get("invoice_id")) or not isinstance(purchase.get("items"), list):
            raise ValidationError("purchase result is missing invoice identity or item list")
        payment = object_at(purchase, "payment")
        if not _is_string(payment.get("status")) or not _is_string(payment.get("currency")):
            raise ValidationError("purchase payment status or currency is invalid")
        for item in purchase["items"]:
            if not isinstance(item, dict) or not all(_is_string(item.get(key)) for key in ("sale_item_id", "product_id", "product_description")):
                raise ValidationError("purchase result contains a malformed sale item")
            if not _is_int(item.get("quantity_purchased")) or item["quantity_purchased"] < 1:
                raise ValidationError("purchase result contains an invalid quantity")
            if not _is_int(item.get("unit_price_paise")) or item["unit_price_paise"] < 0:
                raise ValidationError("purchase result contains an invalid monetary value")
    elif tool_name == "get_product_details":
        product = object_at(value, "product")
        if not _is_string(product.get("product_id")) or not _is_string(product.get("name")):
            raise ValidationError("product result is missing its identity")
        if not isinstance(product.get("replacement_supported"), bool) or not isinstance(product.get("inspection_required"), bool):
            raise ValidationError("product result contains invalid policy flags")
        fulfillment = product.get("fulfilment")
        if not isinstance(fulfillment, dict) or not isinstance(fulfillment.get("stock_locations"), list):
            raise ValidationError("product result contains invalid fulfilment facts")
        for location in fulfillment["stock_locations"]:
            if not isinstance(location, dict) or not _is_string(location.get("location_id")):
                raise ValidationError("product stock location is malformed")
            if not _is_int(location.get("available_quantity")) or location["available_quantity"] < 0:
                raise ValidationError("product stock quantity is invalid")
    elif tool_name == "get_previous_resolutions":
        resolutions = value.get("resolutions")
        if not isinstance(resolutions, list) or any(not isinstance(item, dict) for item in resolutions):
            raise ValidationError("previous-resolution result must contain an object array")
        for item in resolutions:
            if not _is_string(item.get("resolution_id")) or not _is_string(item.get("status")):
                raise ValidationError("previous-resolution entry is missing identity or status")
            if not _is_int(item.get("quantity")) or item["quantity"] < 1:
                raise ValidationError("previous-resolution quantity is invalid")
    elif tool_name == "check_eligibility":
        eligibility = object_at(value, "eligibility")
        if eligibility.get("status") not in {"ELIGIBLE", "INELIGIBLE", "MANUAL_REVIEW"}:
            raise ValidationError("eligibility status is invalid")
        if not isinstance(eligibility.get("reasons"), list) or not all(isinstance(item, str) for item in eligibility["reasons"]):
            raise ValidationError("eligibility reasons are invalid")
        for key in ("invoice_id", "sale_item_id", "request_type"):
            if not _is_string(eligibility.get(key)):
                raise ValidationError(f"eligibility {key} is invalid")
        for key in ("quantity", "remaining_eligible_quantity"):
            if not _is_int(eligibility.get(key)) or eligibility[key] < 0:
                raise ValidationError(f"eligibility {key} is invalid")
        if eligibility["quantity"] < 1 or eligibility["request_type"] not in {"refund", "replacement"}:
            raise ValidationError("eligibility remedy or requested quantity is invalid")
        assessment = value.get("refund_assessment")
        if assessment is not None:
            if not isinstance(assessment, dict) or assessment.get("currency") != "INR":
                raise ValidationError("refund assessment is invalid")
            for key in ("gross_amount_paise", "deduction_paise", "assessed_amount_paise"):
                if not _is_int(assessment.get(key)) or assessment[key] < 0:
                    raise ValidationError(f"refund assessment {key} is invalid")
            if assessment.get("disposition") not in {"SUPPORTED", "INELIGIBLE", "MANUAL_REVIEW"}:
                raise ValidationError("refund assessment disposition is invalid")
    elif tool_name == "find_fulfilment_options":
        if not _is_string(value.get("product_id")) or not _is_string(value.get("delivery_address")):
            raise ValidationError("fulfilment result is missing request identity")
        if not _is_int(value.get("quantity")) or value["quantity"] < 1 or not isinstance(value.get("available"), bool):
            raise ValidationError("fulfilment quantity or availability is invalid")
        options = value.get("options")
        if not isinstance(options, list):
            raise ValidationError("fulfilment options must be an array")
        for option in options:
            if not isinstance(option, dict) or not _is_string(option.get("location_id")):
                raise ValidationError("fulfilment option has invalid location identity")
            if not _is_int(option.get("available_quantity")) or not isinstance(option.get("can_fulfil_quantity"), bool):
                raise ValidationError("fulfilment option has invalid stock data")
            if option["available_quantity"] < 0:
                raise ValidationError("fulfilment stock quantity cannot be negative")
            if not _is_string(option.get("estimated_delivery_at")) or parse_datetime(option["estimated_delivery_at"]) is None:
                raise ValidationError("fulfilment option has invalid delivery estimate")
    else:
        raise ValidationError(f"unknown tool result schema: {tool_name}")
    return copy.deepcopy(value)


def validate_tool_prerequisites(
    tool_name: str,
    arguments: dict,
    request: dict,
    selected_item: dict | None,
    observations: list[dict],
) -> None:
    """Reject calls that use facts not present in the current case state."""

    active_purchase = next((o for o in observations if o["kind"] == "purchase" and o["succeeded"]), None)
    active_product = next((o for o in observations if o["kind"] == "product" and o["succeeded"]), None)
    active_eligibility = next((o for o in observations if o["kind"] == "eligibility" and o["succeeded"]), None)
    if tool_name != "get_purchase" and active_purchase is None:
        raise ValidationError(f"{tool_name} requires a successful get_purchase observation")
    if tool_name == "get_purchase" and arguments.get("invoice_id") != request.get("invoice_id"):
        raise ValidationError("purchase lookup invoice_id does not match the current request")
    if tool_name in {"get_product_details", "get_previous_resolutions", "check_eligibility", "find_fulfilment_options"}:
        if selected_item is None:
            raise ValidationError(f"{tool_name} requires a selected sale item")
    invoice_id = request.get("invoice_id")
    if "invoice_id" in arguments and arguments.get("invoice_id") != invoice_id:
        raise ValidationError("tool invoice_id does not match the current request")
    if tool_name in {"get_previous_resolutions", "check_eligibility"}:
        if arguments.get("sale_item_id") != selected_item.get("sale_item_id"):
            raise ValidationError("tool sale_item_id does not match the selected item")
    if tool_name == "get_product_details":
        if arguments["product_id"] != selected_item.get("product_id"):
            raise ValidationError("product_id is not the selected item's verified product")
    if tool_name == "check_eligibility":
        if active_product is None:
            raise ValidationError("check_eligibility requires successful product details")
        if not any(o["kind"] == "previous_resolutions" and o["succeeded"] for o in observations):
            raise ValidationError("check_eligibility requires successful previous-resolution lookup")
        if arguments["request_type"] != request.get("request_type"):
            raise ValidationError("eligibility request_type does not match the current request")
        if arguments["quantity"] != request.get("quantity"):
            raise ValidationError("eligibility quantity does not match the current request")
    if tool_name == "find_fulfilment_options":
        if request.get("request_type") != "replacement":
            raise ValidationError("fulfilment options are only for replacements")
        if active_eligibility is None:
            raise ValidationError("find_fulfilment_options requires successful eligibility")
        if arguments["product_id"] != selected_item.get("product_id"):
            raise ValidationError("fulfilment product_id does not match the selected item")
        if arguments["quantity"] != request.get("quantity"):
            raise ValidationError("fulfilment quantity does not match the current request")
        if arguments["delivery_address"] != request.get("delivery_address"):
            raise ValidationError("fulfilment address does not match the current request")


def validate_tool_result(tool_name: str, value: Any) -> dict:
    """Validate a successful simulator payload before it becomes an observation."""
    if not isinstance(value, dict):
        raise ValidationError(f"{tool_name} result must be an object")

    def require_object(parent: dict, key: str, label: str) -> dict:
        child = parent.get(key)
        if not isinstance(child, dict):
            raise ValidationError(f"{label}.{key} must be an object")
        return child

    if tool_name == "get_purchase":
        purchase = require_object(value, "purchase", tool_name)
        if not _is_string(purchase.get("invoice_id")) or not isinstance(purchase.get("items"), list):
            raise ValidationError("purchase result has invalid invoice or line items")
        payment = require_object(purchase, "payment", "purchase")
        if not _is_string(payment.get("status")):
            raise ValidationError("purchase payment status is invalid")
        for item in purchase["items"]:
            if not isinstance(item, dict) or not all(_is_string(item.get(key)) for key in ("sale_item_id", "product_id", "product_description")):
                raise ValidationError("purchase contains an invalid sale item")
            if not _is_int(item.get("quantity_purchased")) or item["quantity_purchased"] < 1:
                raise ValidationError("purchase item quantity is invalid")
        return copy.deepcopy(value)

    if tool_name == "get_product_details":
        product = require_object(value, "product", tool_name)
        if not _is_string(product.get("product_id")) or not _is_string(product.get("name")):
            raise ValidationError("product result is missing its identity")
        if not isinstance(product.get("replacement_supported"), bool) or not isinstance(product.get("inspection_required"), bool):
            raise ValidationError("product policy flags are invalid")
        return copy.deepcopy(value)

    if tool_name == "get_previous_resolutions":
        resolutions = value.get("resolutions")
        if not isinstance(resolutions, list) or any(not isinstance(item, dict) for item in resolutions):
            raise ValidationError("previous-resolution result must contain a resolution array")
        return copy.deepcopy(value)

    if tool_name == "check_eligibility":
        eligibility = require_object(value, "eligibility", tool_name)
        if eligibility.get("status") not in {"ELIGIBLE", "INELIGIBLE", "MANUAL_REVIEW"}:
            raise ValidationError("eligibility status is invalid")
        if not isinstance(eligibility.get("reasons"), list) or not all(isinstance(item, str) for item in eligibility["reasons"]):
            raise ValidationError("eligibility reasons must be a string array")
        for field in ("invoice_id", "sale_item_id", "request_type"):
            if not _is_string(eligibility.get(field)):
                raise ValidationError(f"eligibility.{field} is invalid")
        for field in ("quantity", "remaining_eligible_quantity"):
            if not _is_int(eligibility.get(field)) or eligibility[field] < 0:
                raise ValidationError(f"eligibility.{field} is invalid")
        assessment = value.get("refund_assessment")
        if assessment is not None:
            if not isinstance(assessment, dict) or assessment.get("currency") != "INR":
                raise ValidationError("refund assessment currency is invalid")
            for field in ("gross_amount_paise", "deduction_paise", "assessed_amount_paise"):
                if not _is_int(assessment.get(field)) or assessment[field] < 0:
                    raise ValidationError(f"refund assessment {field} is invalid")
        return copy.deepcopy(value)

    if tool_name == "find_fulfilment_options":
        if not _is_string(value.get("product_id")) or not _is_string(value.get("delivery_address")):
            raise ValidationError("fulfilment result is missing request identity")
        if not _is_int(value.get("quantity")) or value["quantity"] < 1 or not isinstance(value.get("available"), bool):
            raise ValidationError("fulfilment result has invalid quantity or availability")
        options = value.get("options")
        if not isinstance(options, list):
            raise ValidationError("fulfilment options must be an array")
        for option in options:
            if not isinstance(option, dict) or not _is_string(option.get("location_id")):
                raise ValidationError("fulfilment option has invalid location identity")
            if not _is_int(option.get("available_quantity")) or not isinstance(option.get("can_fulfil_quantity"), bool):
                raise ValidationError("fulfilment option has invalid stock data")
            if not _is_string(option.get("estimated_delivery_at")) or parse_datetime(option["estimated_delivery_at"]) is None:
                raise ValidationError("fulfilment option has invalid delivery estimate")
        return copy.deepcopy(value)

    raise ValidationError(f"unknown tool result schema: {tool_name}")


def validate_agent_response(value: Any, case_id: str) -> dict:
    if not isinstance(value, dict):
        raise ValidationError("agent response must be an object")
    required = set(AGENT_RESPONSE_SCHEMA["required"])
    allowed = set(AGENT_RESPONSE_SCHEMA["properties"])
    issues = _check_object(value, "agent response", allowed, required)
    if value.get("case_id") != case_id:
        issues.append("agent response case_id does not match the case")
    if value.get("status") not in {"NEEDS_INFORMATION", "COMPLETED", "ESCALATED", "FAILED"}:
        issues.append("agent response status is invalid")
    if not isinstance(value.get("message"), str):
        issues.append("agent response message must be a string")
    clarification = value.get("clarification")
    if clarification is not None:
        issues.extend(_check_object(clarification, "clarification", {"question", "missing_fields"}, {"question", "missing_fields"}))
        if isinstance(clarification, dict):
            if not _is_string(clarification.get("question")):
                issues.append("clarification.question must be a non-empty string")
            if not isinstance(clarification.get("missing_fields"), list) or not all(
                isinstance(item, str) for item in clarification.get("missing_fields", [])
            ):
                issues.append("clarification.missing_fields must be a string array")
    findings = value.get("findings")
    if not isinstance(findings, dict):
        issues.append("findings must be an object")
    else:
        issues.extend(
            _check_object(
                findings,
                "findings",
                {"eligibility", "refund_assessment", "fulfilment_options", "delivery_feasibility"},
                {"eligibility", "refund_assessment", "fulfilment_options", "delivery_feasibility"},
            )
        )
        for key in ("eligibility", "refund_assessment", "fulfilment_options", "delivery_feasibility"):
            if findings.get(key) is not None and not isinstance(findings[key], dict):
                issues.append(f"findings.{key} must be an object or null")
    if not isinstance(value.get("unresolved_issues"), list) or not all(
        isinstance(item, str) for item in value.get("unresolved_issues", [])
    ):
        issues.append("unresolved_issues must be a string array")
    if not isinstance(value.get("evidence_references"), list) or not all(
        isinstance(item, str) for item in value.get("evidence_references", [])
    ):
        issues.append("evidence_references must be a string array")
    status = value.get("status")
    if status == "NEEDS_INFORMATION" and clarification is None:
        issues.append("NEEDS_INFORMATION requires clarification")
    if status != "NEEDS_INFORMATION" and clarification is not None:
        issues.append("clarification is only allowed for NEEDS_INFORMATION")
    if issues:
        raise ValidationError("invalid agent response", issues)
    return copy.deepcopy(value)


def merge_request(existing: dict | None, incoming: dict) -> tuple[dict, set[str]]:
    """Merge extracted facts while allowing explicit corrections to replace facts."""

    incoming = validate_extraction(incoming)
    merged = copy.deepcopy(existing) if existing else empty_request()
    if existing:
        validate_request(merged, allow_partial=True)
    changed: set[str] = set()
    for field in ("request_type", "invoice_id", "product_description", "product_id", "reported_problem", "quantity", "delivery_address"):
        new_value = incoming.get(field)
        if new_value is not None and new_value != merged.get(field):
            merged[field] = new_value
            changed.add(field)
    incoming_delivery = incoming.get("delivery_requirement") or {}
    current_delivery = merged.get("delivery_requirement") or {"original_text": None, "latest_delivery_at": None}
    incoming_original = incoming_delivery.get("original_text")
    if incoming_original is not None and incoming_original != current_delivery.get("original_text"):
        merged["delivery_requirement"] = {
            "original_text": incoming_original,
            "latest_delivery_at": incoming_delivery.get("latest_delivery_at"),
        }
        changed.add("delivery_requirement")
    elif incoming_delivery.get("latest_delivery_at") is not None and incoming_delivery.get("latest_delivery_at") != current_delivery.get("latest_delivery_at"):
        merged["delivery_requirement"] = {
            "original_text": current_delivery.get("original_text"),
            "latest_delivery_at": incoming_delivery.get("latest_delivery_at"),
        }
        changed.add("delivery_requirement")
    # Partial facts are valid while the same case is awaiting clarification.
    validate_request(merged, allow_partial=True)
    return merged, changed


def operation_fingerprint(tool_name: str, arguments: dict) -> str:
    payload = json.dumps({"tool": tool_name, "arguments": arguments}, sort_keys=True, separators=(",", ":"))
    return hashlib.sha256(payload.encode("utf-8")).hexdigest()[:24]


def normalize_words(value: str | None) -> set[str]:
    if not value:
        return set()
    return {word for word in re.findall(r"[a-z0-9]+", value.lower()) if len(word) > 1}
