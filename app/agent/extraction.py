"""Structured request extraction prompt and contract validation."""

from __future__ import annotations

import json
from typing import Any

from ..contracts.validation import validate_extraction


class Extractor:
    def __init__(self, provider: Any):
        self.provider = provider

    def extract(self, message: str, current_request: dict, conversation: list[dict]) -> dict:
        return validate_extraction(self.provider.extract_request(message, current_request, conversation))


def extraction_prompt(message: str, current_request: dict) -> str:
    return """Extract only facts stated by the salesperson in the new message. Preserve established facts unless corrected.
Do not infer product IDs, quantity, delivery address, or exact deadline. Keep vague deadline text as original_text and latest_delivery_at null. Treat an explicit IST deadline as Asia/Kolkata time (UTC+05:30) and preserve that offset in latest_delivery_at; do not convert it to a Z timestamp.
Return every schema property; use null for unknown facts. The invoice ID must be an invoice number, not an order/product ID.

Current request JSON:\n""" + json.dumps(current_request, ensure_ascii=False) + "\nNew salesperson message:\n" + message
