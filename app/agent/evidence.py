"""Evidence verification and authoritative display-finding construction."""

from __future__ import annotations

from typing import Any

from ..core.clock import parse_datetime
from ..contracts.validation import ValidationError


def validate_completion(reply: dict, case: dict, observations: list[dict]) -> dict:
    if reply["status"] != "COMPLETED":
        return reply
    by_id = {item["observation_id"]: item for item in observations}
    refs = reply.get("evidence_references", [])
    if not refs:
        raise ValidationError("completion has no evidence references")
    referenced: list[dict] = []
    for ref in refs:
        observation = by_id.get(ref)
        if observation is None:
            raise ValidationError(f"referenced observation {ref} does not exist")
        if not observation["succeeded"]:
            raise ValidationError(f"referenced observation {ref} did not succeed")
        referenced.append(observation)

    findings = reply["findings"]
    eligibility_obs = next((o for o in referenced if o["kind"] == "eligibility"), None)
    if findings.get("eligibility") is not None:
        if eligibility_obs is None:
            raise ValidationError("eligibility finding is missing its backend evidence")
        authoritative = eligibility_obs["result"].get("eligibility")
        if not authoritative:
            raise ValidationError("eligibility observation has no eligibility payload")
        for key in ("status", "invoice_id", "sale_item_id", "request_type", "quantity", "remaining_eligible_quantity", "reasons"):
            if findings["eligibility"].get(key) != authoritative.get(key):
                raise ValidationError(f"eligibility.{key} does not match backend evidence")
        request = case["request"]
        selected = case.get("selected_item") or {}
        if authoritative.get("invoice_id") != request.get("invoice_id"):
            raise ValidationError("eligibility evidence concerns a different invoice")
        if authoritative.get("sale_item_id") != selected.get("sale_item_id"):
            raise ValidationError("eligibility evidence concerns a different selected item")
        if authoritative.get("quantity") != request.get("quantity") or authoritative.get("request_type") != request.get("request_type"):
            raise ValidationError("eligibility evidence concerns a different quantity or resolution")
        # Replace any other model-generated fields with the authoritative backend object.
        findings["eligibility"] = authoritative
        assessment = eligibility_obs["result"].get("refund_assessment")
        if findings.get("refund_assessment") is not None:
            if assessment is None or findings["refund_assessment"] != assessment:
                raise ValidationError("refund assessment does not match backend evidence")
        findings["refund_assessment"] = assessment

    fulfilment_obs = next((o for o in referenced if o["kind"] == "fulfilment"), None)
    if findings.get("fulfilment_options") is not None:
        if fulfilment_obs is None:
            raise ValidationError("fulfilment options are missing backend evidence")
        result = fulfilment_obs["result"]
        args = fulfilment_obs["arguments"]
        req, selected = case["request"], case.get("selected_item") or {}
        if args.get("product_id") != selected.get("product_id") or args.get("quantity") != req.get("quantity") or args.get("delivery_address") != req.get("delivery_address"):
            raise ValidationError("fulfilment evidence concerns different request facts")
        if findings["fulfilment_options"] != result:
            raise ValidationError("fulfilment options do not match backend evidence")
        findings["fulfilment_options"] = result
        requirement = req.get("delivery_requirement") or {}
        deadline = requirement.get("latest_delivery_at")
        if findings.get("delivery_feasibility") is not None:
            if not deadline:
                raise ValidationError("delivery feasibility claimed without a confirmed deadline")
            deadline_dt = parse_datetime(deadline)
            if deadline_dt is None:
                raise ValidationError("delivery deadline is not a valid timezone-aware date/time")
            options = result.get("options", [])
            feasible = [o for o in options if o.get("can_fulfil_quantity") and parse_datetime(o["estimated_delivery_at"]) <= deadline_dt]
            expected = {"deadline": deadline, "feasible": bool(feasible), "matching_option_ids": [o["location_id"] for o in feasible]}
            if findings["delivery_feasibility"] != expected:
                raise ValidationError("delivery feasibility does not match conventional datetime comparison")
            findings["delivery_feasibility"] = expected
    elif findings.get("delivery_feasibility") is not None:
        raise ValidationError("delivery feasibility requires fulfilment evidence")

    allowed_ids = {o["observation_id"] for o in referenced}
    if set(refs) - allowed_ids:
        raise ValidationError("invalid evidence reference")
    return reply


def authoritative_display(reply: dict, observations: list[dict]) -> dict:
    """Ensure the dashboard receives only validated structured case findings."""
    findings = reply.get("findings") or {}
    # `validate_completion` already compares all positive facts; copy recursively to detach from provider data.
    return {
        "eligibility": dict(findings["eligibility"]) if findings.get("eligibility") else None,
        "refund_assessment": dict(findings["refund_assessment"]) if findings.get("refund_assessment") else None,
        "fulfilment_options": dict(findings["fulfilment_options"]) if findings.get("fulfilment_options") else None,
        "delivery_feasibility": dict(findings["delivery_feasibility"]) if findings.get("delivery_feasibility") else None,
    }


def authoritative_message(findings: dict) -> str:
    eligibility = findings.get("eligibility")
    if not eligibility:
        return "Investigation completed with no verified eligibility finding."
    status = eligibility.get("status")
    if status == "INELIGIBLE":
        return "Investigation completed: the requested resolution is not eligible under the configured demo policy."
    if status == "MANUAL_REVIEW":
        return "Investigation completed: manual inspection is required before a resolution can be recommended."
    if findings.get("refund_assessment"):
        amount = findings["refund_assessment"].get("assessed_amount_paise", 0)
        return f"Investigation completed with a supported refund assessment of INR {amount // 100}.{amount % 100:02d}. No refund was executed."
    fulfilment = findings.get("fulfilment_options")
    feasibility = findings.get("delivery_feasibility")
    if fulfilment:
        enough_stock = any(option.get("can_fulfil_quantity") for option in fulfilment.get("options", []))
        if not enough_stock:
            return "Replacement eligibility is supported, but the backend found no location with enough stock. No stock was reserved."
        if feasibility and feasibility.get("feasible") is False:
            return "Replacement eligibility is supported, but the available delivery estimates miss the requested deadline. No order was placed."
        if feasibility and feasibility.get("feasible") is True:
            return "Replacement eligibility is supported and a delivery estimate meets the requested deadline. This is a recommendation only; no order was placed."
        return "Replacement eligibility is supported and fulfilment options were found. No order was placed."
    return "Investigation completed: the requested resolution is eligible under the configured demo policy."
