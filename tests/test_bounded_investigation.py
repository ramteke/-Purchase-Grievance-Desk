from __future__ import annotations

import copy

import pytest

from app.agent.runtime import GrievanceRuntime
from app.agent.providers import ModelAction
from app.core.clock import parse_datetime
from app.core.config import Settings
from app.integrations.rest_client import ServiceResult
from app.integrations.tools import ToolRegistry
from app.simulator import backend as simulator
from app.simulator.fixtures import PRODUCTS, PURCHASES, product_copy, purchase_copy, resolutions_copy
from app.storage.store import CaseStore
from app.test_harness import EXAMPLES, create_case


def test_exactly_five_preloaded_examples_use_seeded_complete_requests(tmp_path):
    assert len(EXAMPLES) == 5
    assert {example["request"]["invoice_id"] for example in EXAMPLES} <= set(PURCHASES)
    for example in EXAMPLES:
        request = example["request"]
        assert request["request_type"] in {"replacement", "refund"}
        assert request["product_description"]
        assert request["quantity"] >= 1
        assert request["reported_problem"]
        if request["delivery_requirement"]["latest_delivery_at"]:
            assert request["delivery_address"]

    store = CaseStore(str(tmp_path / "preloaded.db"))
    results = [create_case(store, example["id"]) for example in EXAMPLES]
    assert len(results) == 5
    assert all(case["status"] == "COMPLETED" for case in results)


def _observation(tool_name: str, arguments: dict, *, succeeded: bool = True, result: dict | None = None) -> dict:
    kinds = {
        "get_purchase": "purchase",
        "get_product_details": "product",
        "get_previous_resolutions": "previous_resolutions",
        "check_eligibility": "eligibility",
        "find_fulfilment_options": "fulfilment",
    }
    return {
        "tool_name": tool_name,
        "kind": kinds[tool_name],
        "arguments": arguments,
        "succeeded": succeeded,
        "result": result or {},
    }


def test_runtime_offers_one_next_tool_then_finalizes_without_repeats():
    runtime = object.__new__(GrievanceRuntime)
    example = EXAMPLES[0]
    request = example["request"]
    selected = PURCHASES[request["invoice_id"]]["items"][0]
    case = {"request": request, "selected_item": selected}
    observations: list[dict] = []

    assert runtime._allowed_tools(case, observations) == {"get_purchase"}
    observations.append(_observation("get_purchase", {"invoice_id": request["invoice_id"]}))
    assert runtime._allowed_tools(case, observations) == {"get_product_details"}
    observations.append(_observation("get_product_details", {"product_id": selected["product_id"]}))
    assert runtime._allowed_tools(case, observations) == {"get_previous_resolutions"}

    resolution_args = {"invoice_id": request["invoice_id"], "sale_item_id": selected["sale_item_id"]}
    observations.append(_observation("get_previous_resolutions", resolution_args, result={"resolutions": []}))
    assert runtime._allowed_tools(case, observations) == {"check_eligibility"}

    eligibility_args = {
        **resolution_args,
        "request_type": request["request_type"],
        "quantity": request["quantity"],
    }
    observations.append(_observation(
        "check_eligibility",
        eligibility_args,
        result={"eligibility": {"status": "ELIGIBLE"}},
    ))
    assert runtime._allowed_tools(case, observations) == {"find_fulfilment_options"}

    fulfillment_args = {
        "product_id": selected["product_id"],
        "quantity": request["quantity"],
        "delivery_address": request["delivery_address"],
    }
    observations.append(_observation("find_fulfilment_options", fulfillment_args))
    assert runtime._allowed_tools(case, observations) == set()


def test_failed_invoice_lookup_is_not_offered_again():
    runtime = object.__new__(GrievanceRuntime)
    example = EXAMPLES[0]
    case = {"request": example["request"], "selected_item": None}
    failed_lookup = _observation(
        "get_purchase",
        {"invoice_id": example["request"]["invoice_id"]},
        succeeded=False,
        result={"error": {"code": "PURCHASE_NOT_FOUND"}},
    )
    assert runtime._allowed_tools(case, [failed_lookup]) == set()


def test_live_case_preflight_fails_before_creating_case_when_backend_is_down(tmp_path):
    class OfflineBackend:
        base_url = "http://127.0.0.1:8001"

        def health(self):
            return ServiceResult(False, 0, {"error": {"code": "SERVICE_UNAVAILABLE"}}, transient=True)

    store = CaseStore(str(tmp_path / "preflight.db"))
    runtime = GrievanceRuntime(store, provider=None, backend=OfflineBackend(), settings=Settings())

    with pytest.raises(RuntimeError, match="Business-data simulator is unavailable"):
        runtime.create_case("Replace one headphone on invoice INV-4821.")

    assert store.list_cases() == []


class FixtureBackend:
    """In-process fake of the seeded REST service; tests never make network calls."""

    base_url = "fixture://local-backend"

    def health(self):
        return ServiceResult(True, 200, {"status": "ok"})

    def request(self, method, path, params=None, body=None):
        params, body = params or {}, body or {}
        if method == "GET" and path == "/purchases":
            value = purchase_copy(params["invoice_id"])
            return ServiceResult(value is not None, 200 if value else 404, {"purchase": value} if value else {"error": {"code": "PURCHASE_NOT_FOUND"}})
        if method == "GET" and path == "/products":
            value = product_copy(params["product_id"])
            return ServiceResult(value is not None, 200 if value else 404, {"product": value} if value else {"error": {"code": "PRODUCT_NOT_FOUND"}})
        if method == "GET" and path == "/resolutions":
            return ServiceResult(True, 200, {"resolutions": resolutions_copy(params["invoice_id"], params["sale_item_id"])})
        if method == "POST" and path == "/eligibility/check":
            return self._eligibility(body)
        if method == "POST" and path == "/fulfilment/options":
            return self._fulfilment(body)
        return ServiceResult(False, 404, {"error": {"code": "NOT_FOUND"}})

    @staticmethod
    def _eligibility(args):
        invoice_id, sale_item_id = args["invoice_id"], args["sale_item_id"]
        purchase, item = simulator._purchase_item(invoice_id, sale_item_id)
        if purchase is None or item is None:
            return ServiceResult(False, 404, {"error": {"code": "PURCHASE_OR_ITEM_NOT_FOUND"}})
        remaining, previous = simulator._remaining_quantity(invoice_id, sale_item_id)
        delivered = parse_datetime(item["delivered_at"])
        age_days = (simulator.backend_clock.now() - delivered).total_seconds() / 86400 if delivered else 10**6
        product = product_copy(item["product_id"])
        status, reasons = "ELIGIBLE", []
        if purchase["payment"]["status"] != "PAID":
            status, reasons = "INELIGIBLE", ["Purchase is not paid"]
        elif age_days > simulator.POLICY["eligibility_window_days"]:
            status, reasons = "INELIGIBLE", [f"Request is outside the {simulator.POLICY['eligibility_window_days']}-day policy window"]
        elif args["quantity"] > remaining:
            status, reasons = "INELIGIBLE", [f"Only {remaining} eligible unit(s) remain after previous resolutions"]
        elif args["request_type"] == "replacement" and not product["replacement_supported"]:
            status, reasons = "INELIGIBLE", ["Replacement is not supported for this product"]
        if status == "ELIGIBLE" and product["inspection_required"]:
            status, reasons = "MANUAL_REVIEW", ["Physical inspection is required before confirming eligibility"]
        if not reasons:
            reasons = [f"{args['request_type'].title()} request meets the configured demo policy"]
        eligibility = {
            "status": status,
            "reasons": reasons,
            "invoice_id": invoice_id,
            "sale_item_id": sale_item_id,
            "request_type": args["request_type"],
            "quantity": args["quantity"],
            "remaining_eligible_quantity": remaining,
            "policy_window_days": simulator.POLICY["eligibility_window_days"],
            "previous_resolutions": previous,
        }
        assessment = None
        if args["request_type"] == "refund":
            unit = item["unit_price_paise"]
            deduction = simulator.POLICY["refund_deduction_paise"] * args["quantity"]
            assessment = {
                "currency": "INR",
                "gross_amount_paise": unit * args["quantity"],
                "deduction_paise": deduction,
                "assessed_amount_paise": max(0, unit * args["quantity"] - deduction),
                "basis": "Paid unit price multiplied by requested quantity, less configured policy deductions",
                "disposition": "SUPPORTED" if status == "ELIGIBLE" else status,
            }
        return ServiceResult(True, 200, {"eligibility": eligibility, "refund_assessment": assessment})

    @staticmethod
    def _fulfilment(args):
        product = PRODUCTS[args["product_id"]]
        options = [
            {
                **location,
                "can_fulfil_quantity": location["available_quantity"] >= args["quantity"],
                "delivery_address": args["delivery_address"],
            }
            for location in product["fulfilment"]["stock_locations"]
        ]
        return ServiceResult(True, 200, {
            "product_id": args["product_id"],
            "quantity": args["quantity"],
            "delivery_address": args["delivery_address"],
            "options": options,
            "available": any(item["can_fulfil_quantity"] for item in options),
            "note": "Options are estimates only; this simulator does not reserve stock or commit an order.",
        })


class FixtureProvider:
    def __init__(self, *, repeat_after_completion=False):
        self.repeat_after_completion = repeat_after_completion
        self.repeated = False

    def extract_request(self, message, current, conversation):
        example = next(example for example in EXAMPLES if example["complaint"] == message)
        return copy.deepcopy(example["request"])

    def next_action(self, context):
        allowed = context["tool_descriptions"]
        if allowed:
            name = next(iter(allowed))
            request, selected = context["request"], context.get("selected_item") or {}
            if name == "get_purchase":
                args = {"invoice_id": request["invoice_id"]}
            elif name == "get_product_details":
                args = {"product_id": selected["product_id"]}
            elif name == "get_previous_resolutions":
                args = {"invoice_id": request["invoice_id"], "sale_item_id": selected["sale_item_id"]}
            elif name == "check_eligibility":
                args = {
                    "invoice_id": request["invoice_id"],
                    "sale_item_id": selected["sale_item_id"],
                    "request_type": request["request_type"],
                    "quantity": request["quantity"],
                }
            else:
                args = {
                    "product_id": selected["product_id"],
                    "quantity": request["quantity"],
                    "delivery_address": request["delivery_address"],
                }
            return ModelAction("tool", {"name": name, "arguments": args})
        if self.repeat_after_completion and not self.repeated:
            self.repeated = True
            return ModelAction("tool", {
                "name": "get_purchase",
                "arguments": {"invoice_id": context["request"]["invoice_id"]},
            })

        observations = context["observations"]
        eligibility = next(item for item in observations if item["kind"] == "eligibility" and item["succeeded"])
        fulfilment = next((item for item in observations if item["kind"] == "fulfilment" and item["succeeded"]), None)
        request = context["request"]
        feasibility = None
        if fulfilment and request["delivery_requirement"]["latest_delivery_at"]:
            deadline = parse_datetime(request["delivery_requirement"]["latest_delivery_at"])
            matching = [
                item["location_id"] for item in fulfilment["result"]["options"]
                if item["can_fulfil_quantity"] and parse_datetime(item["estimated_delivery_at"]) <= deadline
            ]
            feasibility = {
                "deadline": request["delivery_requirement"]["latest_delivery_at"],
                "feasible": bool(matching),
                "matching_option_ids": matching,
            }
        return ModelAction("response", {
            "case_id": context["case_id"],
            "status": "COMPLETED",
            "message": "Fixture provider completed the evidence-backed case.",
            "clarification": None,
            "findings": {
                "eligibility": eligibility["result"]["eligibility"],
                "refund_assessment": eligibility["result"].get("refund_assessment"),
                "fulfilment_options": fulfilment["result"] if fulfilment else None,
                "delivery_feasibility": feasibility,
            },
            "unresolved_issues": [],
            "evidence_references": [item["observation_id"] for item in observations if item["succeeded"]],
        })


def test_all_five_live_workflows_finish_without_external_model_calls(tmp_path):
    store = CaseStore(str(tmp_path / "live-fixtures.db"))
    provider = FixtureProvider()
    runtime = GrievanceRuntime(store, provider, FixtureBackend(), Settings())

    results = [runtime.create_case(example["complaint"]) for example in EXAMPLES]

    assert len(results) == 5
    assert all(result["status"] == "COMPLETED" for result in results), [result["final"] for result in results]
    for result in results:
        tool_names = [item["tool_name"] for item in store.observations(result["case_id"])]
        assert len(tool_names) == len(set(tool_names))


def test_repeat_after_all_evidence_is_rejected_without_repeating_backend_lookup(tmp_path):
    example = EXAMPLES[0]
    store = CaseStore(str(tmp_path / "duplicate.db"))
    provider = FixtureProvider(repeat_after_completion=True)
    runtime = GrievanceRuntime(store, provider, FixtureBackend(), Settings())

    result = runtime.create_case(example["complaint"])

    assert result["status"] == "COMPLETED", result["final"]
    purchases = [item for item in store.observations(result["case_id"]) if item["tool_name"] == "get_purchase"]
    assert len(purchases) == 1
    assert result["counters"]["invalid_tool_calls"] == 1
