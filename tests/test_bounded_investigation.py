from __future__ import annotations

import copy
import asyncio
import json
import os
import sqlite3

import pytest

from app.agent.chatgpt_auth import ChatGPTAuth
from app.agent.deterministic_provider import DeterministicProvider
from app.agent.runtime import GrievanceRuntime
from app.agent.providers import ModelAction
from app.core.clock import parse_datetime
from app.core.config import Settings
from app.contracts.validation import operation_fingerprint
from app.integrations.rest_client import ServiceResult
from app.integrations.tools import ToolRegistry
from app.simulator import backend as simulator
from app.simulator.fixtures import PRODUCTS, PURCHASES, product_copy, purchase_copy, resolutions_copy
from app.storage.store import CaseStore, IdempotencyConflict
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
    assert all(result["status"] == "COMPLETED" for result in results), [
        (example["id"], result["status"], result["final"]["message"], result["final"]["unresolved_issues"])
        for example, result in zip(EXAMPLES, results)
    ]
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


def test_deterministic_provider_runs_live_tool_path_without_model_calls(tmp_path):
    store = CaseStore(str(tmp_path / "deterministic.db"))
    runtime = GrievanceRuntime(store, DeterministicProvider(), FixtureBackend(), Settings(provider="deterministic"))
    results = [runtime.create_case(example["complaint"]) for example in EXAMPLES]
    assert all(result["status"] == "COMPLETED" for result in results), [
        (example["id"], result["status"], result["final"]["message"], result["final"]["unresolved_issues"])
        for example, result in zip(EXAMPLES, results)
    ]
    for result in results:
        assert result["counters"]["model_turns"] == 0
        assert result["counters"]["agent_turns"] > 0
        assert {event["source"] for event in store.trace(result["case_id"])} >= {"deterministic_parser", "deterministic_planner"}
        assert {item["tool_name"] for item in store.observations(result["case_id"])} >= {
            "get_purchase", "get_product_details", "get_previous_resolutions", "check_eligibility",
        }


def test_deterministic_mode_accepts_structured_request_facts_without_parser_guessing(tmp_path):
    store = CaseStore(str(tmp_path / "structured-deterministic.db"))
    runtime = GrievanceRuntime(store, DeterministicProvider(), FixtureBackend(), Settings(provider="deterministic"))
    request = {
        "invoice_id": "INV-4821", "request_type": "replacement", "product_description": "headphones",
        "product_id": None, "reported_problem": "The headphones do not work.", "quantity": 1,
        "delivery_requirement": {"original_text": "by 2025-06-13 at 17:00 IST", "latest_delivery_at": "2025-06-13T17:00:00+05:30"},
        "delivery_address": "12 MG Road",
    }
    result = runtime.create_case("Structured request supplied by a support form.", structured_request=request)
    assert result["status"] == "COMPLETED", result["final"]
    assert result["counters"]["model_turns"] == 0


def test_deterministic_clarification_continues_the_same_case(tmp_path):
    store = CaseStore(str(tmp_path / "deterministic-clarification.db"))
    runtime = GrievanceRuntime(store, DeterministicProvider(), FixtureBackend(), Settings(provider="deterministic"))
    first = runtime.create_case("The headphones are broken. I want a replacement, quantity 1.")
    assert first["status"] == "NEEDS_INFORMATION"
    assert "invoice number" in first["pending_question"]["question"].lower()
    completed = runtime.message(first["case_id"], "The invoice is INV-4821.", "deterministic-reply-key-001")
    assert completed["case_id"] == first["case_id"]
    assert completed["status"] == "COMPLETED", completed["final"]
    assert len(store.list_cases()) == 1


def test_explicit_resume_retries_failed_read_after_backend_recovers(tmp_path):
    class ToggleBackend(FixtureBackend):
        failing = True

        def request(self, method, path, params=None, body=None):
            if self.failing and path == "/purchases":
                return ServiceResult(False, 503, {"error": {"code": "SERVICE_UNAVAILABLE", "message": "temporary"}}, transient=True)
            return super().request(method, path, params, body)

    backend = ToggleBackend()
    store = CaseStore(str(tmp_path / "resume.db"))
    runtime = GrievanceRuntime(store, DeterministicProvider(), backend,
                               Settings(provider="deterministic", max_retries=0))
    failed = runtime.create_case(EXAMPLES[0]["complaint"])
    assert failed["status"] == "FAILED"
    assert any(item["outcome"] == "TEMPORARY_FAILURE" for item in store.observations(failed["case_id"]))

    backend.failing = False
    resumed = runtime.resume_case(failed["case_id"], "resume-case-key-0001")
    assert resumed["status"] == "COMPLETED", resumed["final"]
    assert len([item for item in store.observations(failed["case_id"])
                if item["tool_name"] == "get_purchase" and item["succeeded"]]) == 1
    assert any(item["event_type"] == "retryable_evidence_invalidated" for item in store.trace(failed["case_id"]))


def test_explicit_resume_retries_only_cleared_transient_evidence(tmp_path):
    class ToggleBackend(FixtureBackend):
        failing = True

        def request(self, method, path, params=None, body=None):
            if self.failing and path == "/purchases":
                return ServiceResult(False, 503, {"error": {"code": "SERVICE_UNAVAILABLE", "message": "temporary"}}, transient=True)
            return super().request(method, path, params, body)

    backend = ToggleBackend()
    store = CaseStore(str(tmp_path / "resume.db"))
    runtime = GrievanceRuntime(store, DeterministicProvider(), backend, Settings(provider="deterministic", max_retries=0))
    failed = runtime.create_case(EXAMPLES[0]["complaint"])
    assert failed["status"] == "FAILED"
    assert any(not item["succeeded"] and item["outcome"] == "TEMPORARY_FAILURE" for item in store.observations(failed["case_id"]))

    backend.failing = False
    resumed = runtime.resume_case(failed["case_id"], "resume-case-key-0001")
    assert resumed["status"] == "COMPLETED", resumed["final"]
    assert len([item for item in store.observations(failed["case_id"]) if item["tool_name"] == "get_purchase" and item["succeeded"]]) == 1
    assert any(item["event_type"] == "retryable_evidence_invalidated" for item in store.trace(failed["case_id"]))


def test_case_and_clarification_idempotency(tmp_path):
    store = CaseStore(str(tmp_path / "idempotency.db"))
    runtime = GrievanceRuntime(store, FixtureProvider(), FixtureBackend(), Settings())
    complaint = EXAMPLES[0]["complaint"]
    first = runtime.create_case(complaint, "create-case-key-001")
    replay = runtime.create_case(complaint, "create-case-key-001")
    assert replay["case_id"] == first["case_id"]
    assert len(store.list_cases()) == 1
    with pytest.raises(IdempotencyConflict):
        runtime.create_case(complaint + " Different request.", "create-case-key-001")
    reply = runtime.message(first["case_id"], complaint, "case-message-key-001")
    replayed_reply = runtime.message(first["case_id"], complaint, "case-message-key-001")
    assert reply["case_id"] == replayed_reply["case_id"]
    assert len(store.get_case(first["case_id"])["conversation"]) == 2


def test_persisted_case_lock_and_state_transition_history(tmp_path):
    store = CaseStore(str(tmp_path / "lock.db"))
    store.create_case("PG-LOCK-1", "Synthetic complaint", {})
    assert store.acquire_case_lock("PG-LOCK-1", "worker-1", 30)
    assert not store.acquire_case_lock("PG-LOCK-1", "worker-2", 30)
    store.release_case_lock("PG-LOCK-1", "worker-1")
    store.update_case("PG-LOCK-1", status="NEEDS_INFORMATION")
    assert any(event["event_type"] == "case_state_transition" for event in store.trace("PG-LOCK-1"))
    with pytest.raises(ValueError, match="cannot transition"):
        store.update_case("PG-LOCK-1", status="COMPLETED")


def test_evidence_correction_deactivates_but_preserves_operation_history(tmp_path):
    store = CaseStore(str(tmp_path / "invalidated-operation.db"))
    store.create_case("PG-INVALIDATE-1", "Synthetic complaint", {})
    arguments = {"invoice_id": "INV-4821"}
    fingerprint = operation_fingerprint("get_purchase", arguments)
    store.add_observation("PG-INVALIDATE-1", "obs-1", "purchase", "get_purchase", arguments,
                          {"purchase": {}}, True,
                          {"operation_id": "call-1", "outcome": "SUCCESS", "source": "fixture",
                           "observed_at": store.now(), "attempts": 1})
    store.add_operation("PG-INVALIDATE-1", fingerprint, "get_purchase", "call-1",
                        {"observation_id": "obs-1", "ok": True})
    assert store.operation_count("PG-INVALIDATE-1", fingerprint) == 1
    assert store.invalidate_observations("PG-INVALIDATE-1", {"purchase"}, "invoice changed") == 1
    assert store.operation_count("PG-INVALIDATE-1", fingerprint) == 0
    with store.connect() as connection:
        operation = connection.execute("SELECT invalidated FROM operations WHERE call_id='call-1'").fetchone()
    assert operation["invalidated"] == 1


def test_invalid_successful_service_payload_is_not_accepted_as_tool_evidence():
    class MalformedBackend:
        base_url = "http://127.0.0.1:8001"

        def request(self, method, path, params=None, body=None):
            return ServiceResult(True, 200, {"purchase": {"invoice_id": "INV-4821", "items": []}})

    result = ToolRegistry(MalformedBackend()).invoke("get_purchase", {"invoice_id": "INV-4821"},
        {"invoice_id": "INV-4821"}, None, [], operation_id="tool-call-1")
    assert not result.ok
    assert result.outcome == "INVALID_RESPONSE"
    assert result.error_code == "INVALID_TOOL_RESULT"
    assert result.operation_id == "tool-call-1"


def test_trace_redaction_and_record_retention_are_configurable(tmp_path):
    path = str(tmp_path / "retention.db")
    store = CaseStore(path)
    store.create_case("PG-TRACE-1", "Complaint includes INV-4821 at 12 MG Road", {})
    store.add_trace("PG-TRACE-1", "sample", "test", "Checked invoice INV-4821", {
        "invoice_id": "INV-4821", "customer_id": "CUS-123", "delivery_address": "12 MG Road",
        "access_token": "secret-token", "assessed_amount_paise": 12345, "safe": "preserved",
    })
    event = store.trace("PG-TRACE-1")[-1]
    assert event["summary"] == "Checked invoice [redacted invoice]"
    assert event["details"]["invoice_id"] == "[redacted]"
    assert event["details"]["delivery_address"] == "[redacted]"
    assert event["details"]["assessed_amount_paise"] == "[redacted]"
    assert event["details"]["safe"] == "preserved"
    with store.connect() as conn:
        conn.execute("UPDATE cases SET record_created_at='2000-01-01T00:00:00+00:00' WHERE case_id='PG-TRACE-1'")
        conn.execute("UPDATE trace_events SET retention_created_at='2000-01-01T00:00:00+00:00' WHERE case_id='PG-TRACE-1'")
    trace_store = CaseStore(path, trace_retention_days=1)
    assert trace_store.trace("PG-TRACE-1") == []
    assert trace_store.get_case("PG-TRACE-1") is not None
    case_store = CaseStore(path, case_retention_days=1)
    assert case_store.get_case("PG-TRACE-1") is None


def test_legacy_case_and_trace_survive_additive_schema_migration(tmp_path):
    path = tmp_path / "legacy.db"
    connection = sqlite3.connect(path)
    connection.executescript("""
        CREATE TABLE cases(case_id TEXT PRIMARY KEY,status TEXT NOT NULL,request_json TEXT NOT NULL,selected_item_json TEXT,
            conversation_json TEXT NOT NULL,history_json TEXT NOT NULL,pending_question_json TEXT,counters_json TEXT NOT NULL,
            findings_json TEXT,final_json TEXT,created_at TEXT NOT NULL,updated_at TEXT NOT NULL,version INTEGER NOT NULL DEFAULT 0);
        CREATE TABLE observations(observation_id TEXT PRIMARY KEY,case_id TEXT NOT NULL,kind TEXT NOT NULL,tool_name TEXT NOT NULL,
            arguments_json TEXT NOT NULL,result_json TEXT NOT NULL,succeeded INTEGER NOT NULL,created_at TEXT NOT NULL);
        CREATE TABLE trace_events(sequence INTEGER PRIMARY KEY AUTOINCREMENT,case_id TEXT NOT NULL,event_type TEXT NOT NULL,
            source TEXT NOT NULL,summary TEXT NOT NULL,details_json TEXT NOT NULL,duration_ms INTEGER,created_at TEXT NOT NULL);
        CREATE TABLE operations(sequence INTEGER PRIMARY KEY AUTOINCREMENT,case_id TEXT NOT NULL,fingerprint TEXT NOT NULL,
            tool_name TEXT NOT NULL,call_id TEXT NOT NULL,result_json TEXT NOT NULL,created_at TEXT NOT NULL);
        INSERT INTO cases(case_id,status,request_json,conversation_json,history_json,counters_json,created_at,updated_at)
            VALUES('PG-LEGACY-1','COMPLETED','{}','[]','[]','{}','2025-06-09T09:00:00+05:30','2025-06-09T09:00:00+05:30');
        INSERT INTO trace_events(case_id,event_type,source,summary,details_json,created_at)
            VALUES('PG-LEGACY-1','final_outcome','application','Previous recommendation','{}','2025-06-09T09:00:00+05:30');
    """)
    connection.close()
    store = CaseStore(str(path))
    assert store.get_case("PG-LEGACY-1")["status"] == "COMPLETED"
    assert store.trace("PG-LEGACY-1")[0]["summary"] == "Previous recommendation"
    with store.connect() as migrated:
        migrations = [row[0] for row in migrated.execute("SELECT migration_id FROM schema_migrations ORDER BY migration_id")]
        columns = {row["name"] for row in migrated.execute("PRAGMA table_info(observations)")}
    assert migrations == ["001_initial_schema", "002_operations_and_retention"]
    assert {"operation_id", "outcome", "observed_at", "attempts"} <= columns


def test_chatgpt_credentials_are_dpapi_protected_and_legacy_migration_fails_closed(tmp_path, monkeypatch):
    if os.name != "nt":
        pytest.skip("ChatGPT credentials use Windows DPAPI")
    import app.agent.chatgpt_auth as auth_module

    credentials = {"access_token": "test-access-secret", "refresh_token": "test-refresh-secret", "expires_at": 9999999999}
    path = tmp_path / "chatgpt-auth.json"
    auth = ChatGPTAuth(str(path), 8000)
    auth._save(credentials)
    assert "test-access-secret" not in path.read_text(encoding="utf-8")
    assert auth._load() == credentials
    legacy = tmp_path / "legacy-auth.json"
    legacy.write_text(json.dumps(credentials), encoding="utf-8")
    monkeypatch.setattr(auth_module, "_protect_credentials", lambda _value: (_ for _ in ()).throw(RuntimeError("DPAPI unavailable")))
    with pytest.raises(RuntimeError, match="Saved ChatGPT credentials cannot be read"):
        ChatGPTAuth(str(legacy), 8000)._load()
    assert json.loads(legacy.read_text(encoding="utf-8")) == credentials


def test_mcp_sdk_tool_discovery_and_in_memory_invocation(tmp_path):
    from mcp import Client
    from app.mcp_server import create_mcp_server

    store = CaseStore(str(tmp_path / "mcp.db"))
    runtime = GrievanceRuntime(store, FixtureProvider(), FixtureBackend(), Settings())
    server = create_mcp_server(runtime, store)

    async def exercise():
        async with Client(server, raise_exceptions=True) as client:
            tools = await client.list_tools()
            result = await client.call_tool("start_purchase_grievance", {
                "complaint": EXAMPLES[0]["complaint"], "idempotency_key": "mcp-case-key-0001",
            })
            replay = await client.call_tool("start_purchase_grievance", {
                "complaint": EXAMPLES[0]["complaint"], "idempotency_key": "mcp-case-key-0001",
            })
            return tools, result, replay

    tools, result, replay = asyncio.run(exercise())
    names = {item.name for item in tools.tools}
    assert {"start_purchase_grievance", "submit_grievance_clarification", "resume_grievance_case",
            "get_grievance_case", "list_grievance_cases"} <= names
    assert not result.is_error
    assert result.structured_content["case_id"] == replay.structured_content["case_id"]
    assert result.structured_content["status"] == "COMPLETED"
    assert result.structured_content["trace"]
