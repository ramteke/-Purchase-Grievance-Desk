"""Exactly five registered investigative tool wrappers."""

from __future__ import annotations

from dataclasses import dataclass
from typing import Any, Callable

from .rest_client import BackendClient
from ..contracts.schemas import TOOL_PARAMETER_SCHEMAS
from ..contracts.validation import ValidationError, validate_tool_arguments, validate_tool_prerequisites


TOOL_DESCRIPTIONS = {
    "get_purchase": "Look up a purchase using its invoice ID. Returns authoritative payment state and purchased line items; invoice ID must come from the current request.",
    "get_product_details": "Retrieve authoritative product policy details for the product ID from the selected verified sale item.",
    "get_previous_resolutions": "Find prior returns or replacements for the exact invoice and selected sale item. Use before eligibility assessment.",
    "check_eligibility": "Ask the backend policy service whether the requested quantity and resolution are ELIGIBLE, INELIGIBLE, or MANUAL_REVIEW. This is an assessment only and executes no transaction.",
    "find_fulfilment_options": "Find stock locations and estimated delivery timestamps for a verified replacement request. This does not reserve stock or commit an order.",
}


@dataclass
class ToolResult:
    ok: bool
    data: dict
    transient: bool = False
    status_code: int = 200


class ToolRegistry:
    def __init__(self, client: BackendClient):
        self.client = client
        self._handlers: dict[str, Callable[[dict], ToolResult]] = {
            "get_purchase": self._get_purchase,
            "get_product_details": self._get_product_details,
            "get_previous_resolutions": self._get_previous_resolutions,
            "check_eligibility": self._check_eligibility,
            "find_fulfilment_options": self._find_fulfilment_options,
        }

    @property
    def names(self) -> set[str]:
        return set(self._handlers)

    def invoke(self, name: str, arguments: Any, request: dict, selected_item: dict | None, observations: list[dict]) -> ToolResult:
        if name not in self._handlers:
            raise ValidationError(f"unknown tool: {name}")
        args = validate_tool_arguments(name, arguments)
        validate_tool_prerequisites(name, args, request, selected_item, observations)
        return self._handlers[name](args)

    def _get_purchase(self, args: dict) -> ToolResult:
        r = self.client.request("GET", "/purchases", params={"invoice_id": args["invoice_id"]})
        return ToolResult(r.ok, r.data, r.transient, r.status_code)

    def _get_product_details(self, args: dict) -> ToolResult:
        r = self.client.request("GET", "/products", params={"product_id": args["product_id"]})
        return ToolResult(r.ok, r.data, r.transient, r.status_code)

    def _get_previous_resolutions(self, args: dict) -> ToolResult:
        r = self.client.request("GET", "/resolutions", params={"invoice_id": args["invoice_id"], "sale_item_id": args["sale_item_id"]})
        return ToolResult(r.ok, r.data, r.transient, r.status_code)

    def _check_eligibility(self, args: dict) -> ToolResult:
        r = self.client.request("POST", "/eligibility/check", body=args)
        return ToolResult(r.ok, r.data, r.transient, r.status_code)

    def _find_fulfilment_options(self, args: dict) -> ToolResult:
        r = self.client.request("POST", "/fulfilment/options", body=args)
        return ToolResult(r.ok, r.data, r.transient, r.status_code)
