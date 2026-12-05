"""Conventional backend simulator, served independently on localhost:8001."""

from __future__ import annotations

import os
import threading
from datetime import datetime
from typing import Any

from fastapi import FastAPI, Request
from fastapi.responses import JSONResponse

from ..core.clock import FixedClock, SystemClock, parse_datetime
from .fixtures import DEMO_NOW, PRODUCTS, PURCHASES, purchase_copy, product_copy, resolutions_copy


POLICY = {
    "eligibility_window_days": 30,
    "replacement_supported": True,
    "refund_supported_for_nonreplaceable_products": True,
    "require_paid_purchase": True,
    "inspection_is_manual_review": True,
    "refund_deduction_paise": 0,
}


class FailureController:
    """Failure injection is confined to the simulator process/configuration."""

    def __init__(self) -> None:
        self._lock = threading.Lock()
        self.remaining: dict[str, int] = {}

    def set(self, invoice_id: str, failures: int) -> None:
        with self._lock:
            self.remaining[invoice_id] = failures

    def consume(self, invoice_id: str) -> bool:
        with self._lock:
            if invoice_id not in self.remaining:
                if invoice_id == "INV-SVC-TRANSIENT":
                    self.remaining[invoice_id] = 1
                elif invoice_id == "INV-SVC-PERSISTENT":
                    self.remaining[invoice_id] = 10_000
                else:
                    self.remaining[invoice_id] = 0
            if self.remaining[invoice_id] > 0:
                self.remaining[invoice_id] -= 1
                return True
            return False


failure_controller = FailureController()
backend_clock = FixedClock(parse_datetime(os.getenv("DEMO_NOW", DEMO_NOW))) if os.getenv("DEMO_NOW", DEMO_NOW) else SystemClock()
backend_app = FastAPI(title="Purchase Grievance Conventional Backend Simulator", docs_url=None, redoc_url=None)


def _error(status: int, code: str, message: str) -> JSONResponse:
    return JSONResponse(status_code=status, content={"error": {"code": code, "message": message}})


@backend_app.get("/health")
def health() -> dict:
    return {"status": "ok", "service": "conventional-backend-simulator", "policy": POLICY}


@backend_app.get("/demo/scenarios")
def scenarios() -> dict:
    from .fixtures import DEMO_SCENARIOS

    return {"scenarios": DEMO_SCENARIOS}


@backend_app.post("/demo/failures")
async def configure_failures(request: Request) -> Any:
    body = await request.json()
    invoice_id = body.get("invoice_id")
    failures = body.get("failures")
    if not isinstance(invoice_id, str) or not isinstance(failures, int) or failures < 0:
        return _error(400, "INVALID_FAILURE_CONFIGURATION", "invoice_id and non-negative integer failures are required")
    failure_controller.set(invoice_id, failures)
    return {"invoice_id": invoice_id, "failures_remaining": failures}


@backend_app.get("/purchases")
async def get_purchase(request: Request) -> Any:
    invoice_id = request.query_params.get("invoice_id", "")
    if not invoice_id:
        return _error(400, "MISSING_INVOICE", "invoice_id is required")
    if failure_controller.consume(invoice_id):
        return _error(503, "TEMPORARY_SERVICE_FAILURE", "Purchase service temporarily unavailable")
    purchase = purchase_copy(invoice_id)
    if purchase is None:
        return _error(404, "PURCHASE_NOT_FOUND", f"No purchase found for invoice {invoice_id}")
    return {"purchase": purchase}


@backend_app.get("/products")
async def get_product(request: Request) -> Any:
    product_id = request.query_params.get("product_id", "")
    product = product_copy(product_id)
    if product is None:
        return _error(404, "PRODUCT_NOT_FOUND", "Product not found")
    return {"product": product}


@backend_app.get("/resolutions")
async def get_resolutions(request: Request) -> Any:
    invoice_id = request.query_params.get("invoice_id", "")
    sale_item_id = request.query_params.get("sale_item_id", "")
    if not invoice_id or not sale_item_id:
        return _error(400, "MISSING_ARGUMENT", "invoice_id and sale_item_id are required")
    purchase = purchase_copy(invoice_id)
    if purchase is None:
        return _error(404, "PURCHASE_NOT_FOUND", "Purchase not found")
    if not any(item["sale_item_id"] == sale_item_id for item in purchase["items"]):
        return _error(404, "SALE_ITEM_NOT_FOUND", "Sale item not found on invoice")
    return {"resolutions": resolutions_copy(invoice_id, sale_item_id)}


async def _json_request(request: Request, required: set[str]) -> dict | JSONResponse:
    try:
        body = await request.json()
    except Exception:
        return _error(400, "INVALID_JSON", "Request body must contain JSON")
    if not isinstance(body, dict) or required - set(body):
        return _error(400, "INVALID_ARGUMENT", f"Required properties: {sorted(required)}")
    return body


def _purchase_item(invoice_id: str, sale_item_id: str) -> tuple[dict | None, dict | None]:
    purchase = purchase_copy(invoice_id)
    if purchase is None:
        return None, None
    item = next((item for item in purchase["items"] if item["sale_item_id"] == sale_item_id), None)
    return purchase, item


def _remaining_quantity(invoice_id: str, sale_item_id: str) -> tuple[int, list[dict]]:
    purchase, item = _purchase_item(invoice_id, sale_item_id)
    if purchase is None or item is None:
        return 0, []
    resolutions = resolutions_copy(invoice_id, sale_item_id)
    used = sum(r["quantity"] for r in resolutions if r["status"] in {"COMPLETED", "APPROVED"})
    return max(0, item["quantity_purchased"] - used), resolutions


@backend_app.post("/eligibility/check")
async def check_eligibility(request: Request) -> Any:
    body = await _json_request(request, {"invoice_id", "sale_item_id", "request_type", "quantity"})
    if isinstance(body, JSONResponse):
        return body
    invoice_id, sale_item_id = body["invoice_id"], body["sale_item_id"]
    if failure_controller.consume(invoice_id):
        return _error(503, "TEMPORARY_SERVICE_FAILURE", "Eligibility service temporarily unavailable")
    purchase, item = _purchase_item(invoice_id, sale_item_id)
    if purchase is None or item is None:
        return _error(404, "PURCHASE_OR_ITEM_NOT_FOUND", "Purchase or sale item not found")
    request_type, quantity = body["request_type"], body["quantity"]
    reasons: list[str] = []
    remaining, prior = _remaining_quantity(invoice_id, sale_item_id)
    delivered = parse_datetime(item["delivered_at"])
    age_days = (backend_clock.now() - delivered).total_seconds() / 86400 if delivered else 10**6
    product = product_copy(item["product_id"])
    status = "ELIGIBLE"
    if POLICY["require_paid_purchase"] and purchase["payment"]["status"] != "PAID":
        status = "INELIGIBLE"
        reasons.append("Purchase is not paid")
    elif age_days > POLICY["eligibility_window_days"]:
        status = "INELIGIBLE"
        reasons.append(f"Request is outside the {POLICY['eligibility_window_days']}-day policy window")
    elif quantity > remaining:
        status = "INELIGIBLE"
        reasons.append(f"Only {remaining} eligible unit(s) remain after previous resolutions")
    elif request_type == "replacement" and (not product or not product["replacement_supported"]):
        status = "INELIGIBLE"
        reasons.append("Replacement is not supported for this product")
    elif request_type == "refund" and not POLICY["refund_supported_for_nonreplaceable_products"] and product["replacement_supported"]:
        status = "INELIGIBLE"
        reasons.append("Refund is not supported for this product")
    if status == "ELIGIBLE" and product and product["inspection_required"]:
        status = "MANUAL_REVIEW"
        reasons.append("Physical inspection is required before confirming eligibility")
    if not reasons:
        reasons.append(f"{request_type.title()} request meets the configured demo policy")
    unit = item["unit_price_paise"]
    assessment = None
    if request_type == "refund":
        amount = max(0, unit * quantity - POLICY["refund_deduction_paise"] * quantity)
        assessment = {
            "currency": "INR",
            "gross_amount_paise": unit * quantity,
            "deduction_paise": POLICY["refund_deduction_paise"] * quantity,
            "assessed_amount_paise": amount,
            "basis": "Paid unit price multiplied by requested quantity, less configured policy deductions",
            "disposition": "SUPPORTED" if status == "ELIGIBLE" else status,
        }
    return {
        "eligibility": {
            "status": status,
            "reasons": reasons,
            "invoice_id": invoice_id,
            "sale_item_id": sale_item_id,
            "request_type": request_type,
            "quantity": quantity,
            "remaining_eligible_quantity": remaining,
            "policy_window_days": POLICY["eligibility_window_days"],
            "previous_resolutions": prior,
        },
        "refund_assessment": assessment,
    }


@backend_app.post("/fulfilment/options")
async def fulfilment_options(request: Request) -> Any:
    body = await _json_request(request, {"product_id", "quantity", "delivery_address"})
    if isinstance(body, JSONResponse):
        return body
    product_id = body["product_id"]
    product = product_copy(product_id)
    if product is None:
        return _error(404, "PRODUCT_NOT_FOUND", "Product not found")
    if not isinstance(body["quantity"], int) or body["quantity"] < 1:
        return _error(400, "INVALID_QUANTITY", "quantity must be a positive integer")
    options = []
    for location in product["fulfilment"]["stock_locations"]:
        options.append({
            "location_id": location["location_id"],
            "available_quantity": location["available_quantity"],
            "estimated_delivery_at": location["estimated_delivery_at"],
            "can_fulfil_quantity": location["available_quantity"] >= body["quantity"],
            "delivery_address": body["delivery_address"],
        })
    return {
        "product_id": product_id,
        "quantity": body["quantity"],
        "delivery_address": body["delivery_address"],
        "options": options,
        "available": any(o["can_fulfil_quantity"] for o in options),
        "note": "Options are estimates only; this simulator does not reserve stock or commit an order.",
    }
