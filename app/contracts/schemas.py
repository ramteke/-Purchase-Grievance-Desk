"""Handwritten JSON Schemas used by both providers and custom validation.

The domain intentionally does not use Pydantic models. FastAPI is only used for
HTTP routing and JSON response handling.
"""

from __future__ import annotations


REQUEST_SCHEMA: dict = {
    "type": "object",
    "properties": {
        "request_type": {
            "type": ["string", "null"],
            "enum": ["replacement", "refund", None],
        },
        "invoice_id": {"type": ["string", "null"]},
        "product_description": {"type": ["string", "null"]},
        "product_id": {"type": ["string", "null"]},
        "reported_problem": {"type": ["string", "null"]},
        "quantity": {"type": ["integer", "null"], "minimum": 1},
        "delivery_requirement": {
            "type": "object",
            "properties": {
                "original_text": {"type": ["string", "null"]},
                "latest_delivery_at": {"type": ["string", "null"], "format": "date-time"},
            },
            "required": ["original_text", "latest_delivery_at"],
            "additionalProperties": False,
        },
        "delivery_address": {"type": ["string", "null"]},
    },
    "required": [
        "request_type",
        "invoice_id",
        "product_description",
        "product_id",
        "reported_problem",
        "quantity",
        "delivery_requirement",
        "delivery_address",
    ],
    "additionalProperties": False,
}


EXTRACTION_SCHEMA: dict = {
    "name": "purchase_grievance_request",
    "type": "object",
    "properties": REQUEST_SCHEMA["properties"],
    "required": REQUEST_SCHEMA["required"],
    "additionalProperties": False,
}


TOOL_PARAMETER_SCHEMAS: dict[str, dict] = {
    "get_purchase": {
        "type": "object",
        "properties": {"invoice_id": {"type": "string", "description": "Invoice identifier such as INV-4821."}},
        "required": ["invoice_id"],
        "additionalProperties": False,
    },
    "get_product_details": {
        "type": "object",
        "properties": {"product_id": {"type": "string", "description": "Verified product identifier."}},
        "required": ["product_id"],
        "additionalProperties": False,
    },
    "get_previous_resolutions": {
        "type": "object",
        "properties": {
            "invoice_id": {"type": "string"},
            "sale_item_id": {"type": "string"},
        },
        "required": ["invoice_id", "sale_item_id"],
        "additionalProperties": False,
    },
    "check_eligibility": {
        "type": "object",
        "properties": {
            "invoice_id": {"type": "string"},
            "sale_item_id": {"type": "string"},
            "request_type": {"type": "string", "enum": ["replacement", "refund"]},
            "quantity": {"type": "integer", "minimum": 1},
        },
        "required": ["invoice_id", "sale_item_id", "request_type", "quantity"],
        "additionalProperties": False,
    },
    "find_fulfilment_options": {
        "type": "object",
        "properties": {
            "product_id": {"type": "string"},
            "quantity": {"type": "integer", "minimum": 1},
            "delivery_address": {"type": "string"},
        },
        "required": ["product_id", "quantity", "delivery_address"],
        "additionalProperties": False,
    },
}


AGENT_RESPONSE_SCHEMA: dict = {
    "name": "grievance_agent_response",
    "type": "object",
    "properties": {
        "case_id": {"type": "string"},
        "status": {
            "type": "string",
            "enum": ["NEEDS_INFORMATION", "COMPLETED", "ESCALATED", "FAILED"],
        },
        "message": {"type": "string"},
        "clarification": {
            "type": ["object", "null"],
            "properties": {
                "question": {"type": "string"},
                "missing_fields": {"type": "array", "items": {"type": "string"}},
            },
            "required": ["question", "missing_fields"],
            "additionalProperties": False,
        },
        "findings": {
            "type": "object",
            "properties": {
                "eligibility": {"type": ["object", "null"]},
                "refund_assessment": {"type": ["object", "null"]},
                "fulfilment_options": {"type": ["object", "null"]},
                "delivery_feasibility": {"type": ["object", "null"]},
            },
            "required": [
                "eligibility",
                "refund_assessment",
                "fulfilment_options",
                "delivery_feasibility",
            ],
            "additionalProperties": False,
        },
        "unresolved_issues": {"type": "array", "items": {"type": "string"}},
        "evidence_references": {"type": "array", "items": {"type": "string"}},
    },
    "required": [
        "case_id",
        "status",
        "message",
        "clarification",
        "findings",
        "unresolved_issues",
        "evidence_references",
    ],
    "additionalProperties": False,
}


def empty_request() -> dict:
    return {
        "request_type": None,
        "invoice_id": None,
        "product_description": None,
        "product_id": None,
        "reported_problem": None,
        "quantity": None,
        "delivery_requirement": {"original_text": None, "latest_delivery_at": None},
        "delivery_address": None,
    }
