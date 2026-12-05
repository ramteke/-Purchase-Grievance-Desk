"""Natural-language request extraction; this is a model call, not an agent."""

from __future__ import annotations

import json
import re
from typing import Any

from ..contracts.schemas import EXTRACTION_SCHEMA, empty_request
from ..contracts.validation import ValidationError, validate_extraction


def mock_extract(text: str, current: dict | None = None) -> dict:
    result = empty_request()
    if current:
        result.update(current)
        result["delivery_requirement"] = dict(current.get("delivery_requirement") or {})
    normalized = text.lower()

    match = re.search(r"\b(INV-[A-Z0-9-]+)\b", text, re.IGNORECASE)
    if match:
        result["invoice_id"] = match.group(1).upper()
    if any(word in normalized for word in ("replace", "replacement", "exchange")):
        result["request_type"] = "replacement"
    elif any(word in normalized for word in ("refund", "money back", "reimburse")):
        result["request_type"] = "refund"
    if "headphone" in normalized or "earbud" in normalized:
        result["product_description"] = "headphones"
    elif "speaker" in normalized:
        result["product_description"] = "speaker"
    elif "phone" in normalized:
        result["product_description"] = "phone"
    if re.search(r"\b(?:do not work|doesn't work|does not work|not working|broken|faulty|won't turn on)\b", normalized):
        result["reported_problem"] = "does not work"
    elif "damaged" in normalized:
        result["reported_problem"] = "damaged"
    quantity_match = re.search(r"\b(?:quantity\s*)?(\d+)\s+(?:x\s*)?(?:(?:broken|faulty|damaged|affected)\s+)?(?:headphones?|items?|units?)\b", normalized)
    if not quantity_match:
        quantity_match = re.search(r"\bquantity\s*(?:of\s*)?(\d+)\b", normalized)
    if not quantity_match and current and current.get("quantity") is None and re.fullmatch(r"\s*\d+\s*", text):
        quantity_match = re.match(r"\s*(\d+)\s*", text)
    if quantity_match:
        result["quantity"] = int(quantity_match.group(1))
    result["delivery_requirement"] = result.get("delivery_requirement") or {"original_text": None, "latest_delivery_at": None}
    deadline = re.search(
        r"(?:(?:before|by|no later than)\s+)?(?:(?:Monday|Tuesday|Wednesday|Thursday|Friday|Saturday|Sunday)\s+)?(\d{4}-\d{2}-\d{2})(?:\s+(?:at\s*)?(\d{1,2}(?::\d{2})?)(?:\s*(AM|PM))?)?",
        text,
        re.IGNORECASE,
    )
    if deadline:
        date, time, ampm = deadline.groups()
        if time:
            if ":" not in time:
                time += ":00"
            if ampm:
                hour, minute = [int(v) for v in time.split(":")]
                hour = hour % 12 + (12 if ampm.upper() == "PM" else 0)
                time = f"{hour:02d}:{minute:02d}"
            else:
                time = f"{int(time.split(':')[0]):02d}:{time.split(':')[1]}"
            result["delivery_requirement"] = {
                "original_text": deadline.group(0).strip(),
                "latest_delivery_at": f"{date}T{time}:00+05:30",
            }
    else:
        vague = re.search(r"(?:before|by|no later than)\s+(Friday|Monday|Tuesday|Wednesday|Thursday|Saturday|Sunday|tomorrow|today)", text, re.IGNORECASE)
        if vague:
            result["delivery_requirement"] = {"original_text": vague.group(0), "latest_delivery_at": None}
    address = re.search(r"(?:deliver(?:ed)?\s+to|address(?:\s+is)?)\s+([^,.]+(?:Road|Street|St|Avenue|Ave|Nagar|Layout|Drive|Rd)?)", text, re.IGNORECASE)
    if address:
        candidate = address.group(1).strip()
        candidate = re.sub(r"\s+(?:by|before|on)\s+.*$", "", candidate, flags=re.IGNORECASE).strip()
        if len(candidate) > 4:
            result["delivery_address"] = candidate
    elif current and current.get("delivery_address") is None and re.search(r"\b(?:road|street|st|avenue|ave|nagar|layout|drive|rd)\b", normalized):
        result["delivery_address"] = text.strip().rstrip(".,")
    return validate_extraction(result)


class Extractor:
    def __init__(self, provider: Any):
        self.provider = provider

    def extract(self, message: str, current_request: dict, conversation: list[dict]) -> dict:
        if hasattr(self.provider, "extract_request"):
            return validate_extraction(self.provider.extract_request(message, current_request, conversation))
        return mock_extract(message, current_request)


def openai_extraction_prompt(message: str, current_request: dict) -> str:
    return """Extract only facts stated by the salesperson in the new message. Preserve established facts unless corrected.
Do not infer product IDs, quantity, delivery address, or exact deadline. Keep vague deadline text as original_text and latest_delivery_at null.
Return every schema property; use null for unknown facts. The invoice ID must be an invoice number, not an order/product ID.

Current request JSON:\n""" + json.dumps(current_request, ensure_ascii=False) + "\nNew salesperson message:\n" + message
