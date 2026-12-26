"""Fast, scripted grievance examples for UI and workflow testing."""

from __future__ import annotations

import copy
import uuid
from typing import Any

from .contracts.schemas import empty_request
from .storage.store import CaseStore


# Scenario templates are kept separate from the five prompts exposed in the menu.
_OUTCOME_CATALOG = (
    {
        "key": "eligible-replacement",
        "label": "Replacement recommendation",
        "invoice": "INV-4821",
        "product": "Acme QuietPro headphones",
        "request_type": "replacement",
        "quantity": 1,
        "problem": "does not work",
        "deadline": True,
        "initial": "The {product} on invoice {invoice} does not work. I want a replacement, quantity 1, delivered to 12 MG Road by 2025-06-13 at 17:00 IST.",
        "response": "A canned test result recommends a replacement for the {product} on {invoice}. No purchase or delivery service was contacted.",
    },
    {
        "key": "refund-assessment",
        "label": "Refund assessment",
        "invoice": "INV-REFUND",
        "product": "Acme Refundable headphones",
        "request_type": "refund",
        "quantity": 1,
        "problem": "arrived damaged",
        "deadline": False,
        "initial": "The {product} on invoice {invoice} arrived damaged. Please assess a refund for one unit.",
        "response": "A canned test result shows a refund assessment for the {product} on {invoice}. No refund was issued.",
    },
    {
        "key": "outside-policy-window",
        "label": "Outside policy window",
        "invoice": "INV-OLD",
        "product": "Acme QuietPro headphones",
        "request_type": "refund",
        "quantity": 1,
        "problem": "is faulty",
        "deadline": False,
        "initial": "The {product} on invoice {invoice} is faulty. Please assess a refund for one unit.",
        "response": "A canned test result marks the {product} request on {invoice} as outside the policy window. No refund was issued.",
    },
    {
        "key": "manual-inspection",
        "label": "Manual inspection",
        "invoice": "INV-INSPECT",
        "product": "Acme FieldCheck headphones",
        "request_type": "replacement",
        "quantity": 1,
        "problem": "has an intermittent fault",
        "deadline": True,
        "initial": "The {product} on invoice {invoice} has an intermittent fault. Please assess a replacement, quantity 1, and deliver it to 12 MG Road by 2025-06-13 at 17:00 IST.",
        "response": "A canned test result routes the {product} on {invoice} to manual inspection before a remedy can be recommended.",
    },
    {
        "key": "no-stock",
        "label": "Replacement out of stock",
        "invoice": "INV-NOSTOCK",
        "product": "Acme Backorder headphones",
        "request_type": "replacement",
        "quantity": 1,
        "problem": "is defective",
        "deadline": True,
        "initial": "The {product} on invoice {invoice} is defective. Please recommend a replacement, quantity 1, delivered to 12 MG Road by 2025-06-13 at 17:00 IST.",
        "response": "A canned test result finds no replacement stock for the {product} on {invoice}. No stock was reserved.",
    },
    {
        "key": "late-delivery",
        "label": "Delivery misses deadline",
        "invoice": "INV-LATE",
        "product": "Acme SlowShip headphones",
        "request_type": "replacement",
        "quantity": 1,
        "problem": "is damaged",
        "deadline": True,
        "initial": "The {product} on invoice {invoice} is damaged. Please recommend a replacement delivered to 12 MG Road by 2025-06-13 at 17:00.",
        "response": "A canned test result finds the estimated {product} replacement delivery later than the requested deadline on {invoice}.",
    },
    {
        "key": "previous-resolution",
        "label": "Prior resolution found",
        "invoice": "INV-PARTIAL",
        "product": "Acme QuietPro headphones",
        "request_type": "replacement",
        "quantity": 1,
        "problem": "still has the same fault",
        "deadline": True,
        "initial": "The {product} on invoice {invoice} still has the same fault after an earlier replacement. Please assess another replacement delivered to 12 MG Road by 2025-06-13 at 17:00.",
        "response": "A canned test result flags a prior resolution for the {product} on {invoice}; staff review is recommended.",
    },
    {
        "key": "missing-invoice",
        "label": "Missing invoice number",
        "invoice": None,
        "product": "headphones",
        "request_type": "replacement",
        "quantity": 1,
        "problem": "does not turn on",
        "deadline": False,
        "initial": "The {product} does not turn on. The customer would like a replacement.",
        "response": "A canned test result needs an invoice number before a purchase can be checked.",
        "clarification": {"question": "What is the invoice number?", "missing_fields": ["invoice_id"]},
        "follow_up": "INV-4821",
        "follow_up_response": "Canned reply received. The {product} case is ready for purchase verification; this harness did not contact a purchase service.",
    },
    {
        "key": "vague-deadline",
        "label": "Vague delivery deadline",
        "invoice": "INV-4821",
        "product": "Acme QuietPro headphones",
        "request_type": "replacement",
        "quantity": 1,
        "problem": "is broken",
        "deadline": False,
        "initial": "The {product} on invoice {invoice} is broken. Please replace one unit and deliver it to 12 MG Road before Friday.",
        "response": "A canned test result needs the exact date and local cutoff time meant by ‘before Friday’.",
        "clarification": {"question": "What exact date and cutoff time does ‘before Friday’ mean?", "missing_fields": ["delivery_requirement.latest_delivery_at"]},
        "follow_up": "By 2025-06-13 at 17:00",
        "follow_up_response": "Canned reply received. The requested deadline is recorded as 2025-06-13 at 17:00; no delivery service was contacted.",
    },
    {
        "key": "multiple-items",
        "label": "Multiple matching invoice items",
        "invoice": "INV-MULTI",
        "product": "headphones",
        "request_type": "replacement",
        "quantity": 1,
        "problem": "is faulty",
        "deadline": True,
        "initial": "Invoice {invoice} includes two {product} models and one is faulty. Please recommend a replacement delivered to 12 MG Road by 2025-06-13 at 17:00.",
        "response": "A canned test result found multiple matching items and needs the exact line item before continuing.",
        "clarification": {"question": "Which invoice line item should I investigate?", "missing_fields": ["sale_item_id"]},
        "follow_up": "SI-MULTI-QUIETPRO",
        "follow_up_response": "Canned reply received. A line item was selected for the {product} example; no invoice lookup was performed.",
    },
    {
        "key": "replacement-no-deadline",
        "label": "Replacement without delivery deadline",
        "invoice": "INV-4821",
        "product": "Acme QuietPro headphones",
        "request_type": "replacement",
        "quantity": 1,
        "problem": "the left earcup cuts out",
        "deadline": False,
        "initial": "The left earcup on the {product} from {invoice} keeps cutting out. Please check whether one replacement is appropriate.",
        "response": "A canned test result records a replacement assessment for the {product} on {invoice}; no delivery deadline was requested.",
    },
    {
        "key": "refund-intermittent-fault",
        "label": "Refund for intermittent fault",
        "invoice": "INV-REFUND",
        "product": "Acme Refundable headphones",
        "request_type": "refund",
        "quantity": 1,
        "problem": "the sound cuts in and out",
        "deadline": False,
        "initial": "The sound cuts in and out on the {product} from {invoice}. Please assess a refund for the one item.",
        "response": "A canned test result records a refund assessment for the reported intermittent fault; no refund was issued.",
    },
    {
        "key": "quantity-exceeds-purchase",
        "label": "Requested quantity exceeds purchase",
        "invoice": "INV-PARTIAL",
        "product": "Acme QuietPro headphones",
        "request_type": "replacement",
        "quantity": 3,
        "problem": "all three units are faulty",
        "deadline": False,
        "initial": "Three {product} units on {invoice} are faulty. Please assess replacements for all three units.",
        "response": "A canned test result flags that the requested quantity must be checked against the purchased and previously resolved quantities.",
    },
    {
        "key": "selected-multi-item",
        "label": "Identify a specific item on a multi-item invoice",
        "invoice": "INV-MULTI",
        "product": "Acme QuietPro headphones",
        "request_type": "replacement",
        "quantity": 1,
        "problem": "the QuietPro will not charge",
        "deadline": False,
        "initial": "On {invoice}, the Acme QuietPro headphones will not charge. Please assess a replacement for that model only.",
        "response": "A canned test result records the requested QuietPro line item for review; no purchase lookup was performed.",
    },
    {
        "key": "missing-quantity",
        "label": "Missing replacement quantity",
        "invoice": "INV-4821",
        "product": "Acme QuietPro headphones",
        "request_type": "replacement",
        "quantity": None,
        "problem": "the headphones will not power on",
        "deadline": False,
        "initial": "The {product} on {invoice} will not power on. The customer wants a replacement.",
        "response": "A canned test result needs the requested replacement quantity before assessment.",
        "clarification": {"question": "How many units should be considered for replacement?", "missing_fields": ["quantity"]},
    },
    {
        "key": "missing-remedy",
        "label": "Clarify refund or replacement",
        "invoice": "INV-4821",
        "product": "Acme QuietPro headphones",
        "request_type": None,
        "quantity": 1,
        "problem": "the headband is cracked",
        "deadline": False,
        "initial": "The headband on the {product} from {invoice} is cracked. The customer wants help with one unit.",
        "response": "A canned test result needs the customer's preferred remedy before assessment.",
        "clarification": {"question": "Would the customer prefer a refund assessment or a replacement?", "missing_fields": ["request_type"]},
    },
    {
        "key": "missing-address",
        "label": "Missing replacement delivery address",
        "invoice": "INV-4821",
        "product": "Acme QuietPro headphones",
        "request_type": "replacement",
        "quantity": 1,
        "problem": "the headphones arrived damaged",
        "deadline": True,
        "address": None,
        "initial": "The {product} on {invoice} arrived damaged. Please assess one replacement and deliver it by 2025-06-13 at 17:00.",
        "response": "A canned test result needs a delivery address before fulfilment can be assessed.",
        "clarification": {"question": "What address should the replacement be delivered to?", "missing_fields": ["delivery_address"]},
    },
    {
        "key": "invalid-invoice",
        "label": "Invoice number needs correction",
        "invoice": "INV-NOT-FOUND",
        "product": "Acme QuietPro headphones",
        "request_type": "replacement",
        "quantity": 1,
        "problem": "the headphones are defective",
        "deadline": False,
        "initial": "The {product} on invoice {invoice} is defective. Please assess a replacement for one unit.",
        "response": "A canned test result could not match the invoice to demo purchase records; verify the invoice number before continuing.",
        "clarification": {"question": "Could you confirm the invoice number? I could not find that invoice in the demo records.", "missing_fields": ["invoice_id"]},
        "follow_up": "INV-4821",
        "follow_up_response": "Canned reply received. The corrected invoice was recorded; no purchase lookup was performed.",
    },
    {
        "key": "partial-resolution-refund",
        "label": "Refund request after a prior replacement",
        "invoice": "INV-PARTIAL",
        "product": "Acme QuietPro headphones",
        "request_type": "refund",
        "quantity": 1,
        "problem": "the issue remains after a prior replacement",
        "deadline": False,
        "initial": "The {product} on {invoice} still has the same fault after a prior replacement. Please assess a refund for one unit.",
        "response": "A canned test result flags the previous resolution for staff review before recommending a refund.",
    },
    {
        "key": "deadline-before-date",
        "label": "Clarify an ambiguous delivery deadline",
        "invoice": "INV-LATE",
        "product": "Acme SlowShip headphones",
        "request_type": "replacement",
        "quantity": 1,
        "problem": "the casing is damaged",
        "deadline": False,
        "initial": "The {product} on {invoice} has a damaged casing. Please replace one unit and deliver it before the holiday.",
        "response": "A canned test result needs the exact date and cutoff time meant by 'before the holiday'.",
        "clarification": {"question": "What exact date and cutoff time does 'before the holiday' mean?", "missing_fields": ["delivery_requirement.latest_delivery_at"]},
        "follow_up": "By 2025-06-13 at 17:00",
        "follow_up_response": "Canned reply received. The requested deadline was recorded; no delivery service was contacted.",
    },
)

_CURATED_OUTCOME_KEYS = (
    "eligible-replacement",
    "refund-assessment",
    "outside-policy-window",
    "manual-inspection",
    "no-stock",
)
_OUTCOMES = tuple(
    outcome for outcome in _OUTCOME_CATALOG if outcome["key"] in _CURATED_OUTCOME_KEYS
)


def _build_examples() -> list[dict[str, Any]]:
    examples: list[dict[str, Any]] = []
    for outcome in _OUTCOMES:
        number = len(examples) + 1
        invoice = outcome["invoice"]
        product = outcome["product"]
        formatted = {"product": product, "invoice": invoice, "number": number}
        complaint = outcome["initial"].format(**formatted)
        request = empty_request()
        request.update({
            "request_type": outcome["request_type"],
            "invoice_id": invoice,
            "product_description": product,
            "reported_problem": outcome["problem"],
            "quantity": outcome["quantity"],
        })
        if outcome.get("deadline"):
            deadline_text = outcome.get("deadline_text", "by 2025-06-13 at 17:00 IST")
            request["delivery_requirement"] = {
                "original_text": deadline_text,
                "latest_delivery_at": "2025-06-13T17:00:00+05:30",
            }
            request["delivery_address"] = outcome.get("address", "12 MG Road")
        response = "FAST TEST HARNESS — " + outcome["response"].format(**formatted)
        follow_up_response = outcome.get("follow_up_response")
        if follow_up_response:
            follow_up_response = "FAST TEST HARNESS — " + follow_up_response.format(**formatted)
        examples.append({
            "id": f"example-{number:03d}",
            "name": f"{number:03d} · {outcome['label']} · {product.title()}",
            "complaint": complaint,
            "request": request,
            "response": response,
            "clarification": copy.deepcopy(outcome.get("clarification")),
            "follow_up": outcome.get("follow_up", "").format(**formatted) if outcome.get("follow_up") else None,
            "follow_up_response": follow_up_response,
        })
    return examples


EXAMPLES = _build_examples()
_EXAMPLES_BY_ID = {example["id"]: example for example in EXAMPLES}


def list_examples() -> list[dict[str, str]]:
    return [{key: example[key] for key in ("id", "name", "complaint")} for example in EXAMPLES]


def create_case(store: CaseStore, example_id: str) -> dict:
    example = _EXAMPLES_BY_ID.get(example_id)
    if example is None:
        raise KeyError(example_id)
    case_id = "PG-" + uuid.uuid4().hex[:12].upper()
    store.create_case(case_id, example["complaint"], copy.deepcopy(example["request"]))
    clarification = copy.deepcopy(example["clarification"])
    status = "NEEDS_INFORMATION" if clarification else "COMPLETED"
    final = {
        "case_id": case_id,
        "status": status,
        "message": example["response"],
        "clarification": clarification,
        "findings": {"eligibility": None, "refund_assessment": None, "fulfilment_options": None, "delivery_feasibility": None},
        "unresolved_issues": [],
        "evidence_references": [],
    }
    store.update_case(case_id, status=status, final=final, findings=final["findings"], pending_question=clarification)
    store.add_trace(case_id, "test_harness_response", "test_harness", "Returned a canned example response; no model or business-data service was called", {"example_id": example_id})
    return _public_case(store, case_id)


def respond_to_case(store: CaseStore, case_id: str, message: str) -> dict:
    case = store.get_case(case_id)
    if case is None:
        raise KeyError(case_id)
    if case["status"] != "NEEDS_INFORMATION":
        raise ValueError("This canned example does not expect a follow-up reply")
    example = next((item for item in EXAMPLES if item["complaint"] == case["conversation"][0]["content"]), None)
    if example is None or not example["follow_up_response"]:
        raise ValueError("This canned example has no scripted follow-up")
    store.append_conversation(case_id, "user", message)
    final = {
        "case_id": case_id,
        "status": "COMPLETED",
        "message": example["follow_up_response"],
        "clarification": None,
        "findings": {"eligibility": None, "refund_assessment": None, "fulfilment_options": None, "delivery_feasibility": None},
        "unresolved_issues": [],
        "evidence_references": [],
    }
    store.update_case(case_id, status="COMPLETED", final=final, findings=final["findings"], pending_question=None)
    store.add_trace(case_id, "test_harness_response", "test_harness", "Returned a scripted canned follow-up; no model or business-data service was called", {"example_id": example["id"], "reply": message})
    return _public_case(store, case_id)


def _public_case(store: CaseStore, case_id: str) -> dict:
    case = store.get_case(case_id)
    return {key: case[key] for key in ("case_id", "status", "request", "selected_item", "conversation", "pending_question", "findings", "final", "counters")}
