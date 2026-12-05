"""Deterministic demo data and selectable scenarios for the simulator/dashboard."""

from __future__ import annotations

import copy


DEMO_NOW = "2025-06-09T09:00:00+05:30"


PRODUCTS: dict[str, dict] = {
    "HP-100": {
        "product_id": "HP-100",
        "name": "Acme QuietPro Headphones",
        "category": "headphones",
        "description": "Noise-isolating over-ear headphones",
        "unit_price_paise": 799900,
        "replacement_supported": True,
        "inspection_required": False,
        "fulfilment": {
            "stock_locations": [
                {"location_id": "BLR-1", "available_quantity": 5, "estimated_delivery_at": "2025-06-11T12:00:00+05:30"},
                {"location_id": "DEL-1", "available_quantity": 2, "estimated_delivery_at": "2025-06-12T17:00:00+05:30"},
            ]
        },
    },
    "HP-200": {
        "product_id": "HP-200",
        "name": "Acme StudioMax Headphones",
        "category": "headphones",
        "description": "Studio monitoring headphones",
        "unit_price_paise": 1299900,
        "replacement_supported": True,
        "inspection_required": False,
        "fulfilment": {
            "stock_locations": [
                {"location_id": "BLR-1", "available_quantity": 1, "estimated_delivery_at": "2025-06-12T12:00:00+05:30"}
            ]
        },
    },
    "HP-INSPECT": {
        "product_id": "HP-INSPECT",
        "name": "Acme FieldCheck Headphones",
        "category": "headphones",
        "description": "Headphones requiring a physical inspection before a remedy",
        "unit_price_paise": 599900,
        "replacement_supported": True,
        "inspection_required": True,
        "fulfilment": {
            "stock_locations": [
                {"location_id": "BLR-1", "available_quantity": 3, "estimated_delivery_at": "2025-06-11T12:00:00+05:30"}
            ]
        },
    },
    "HP-NOSTOCK": {
        "product_id": "HP-NOSTOCK",
        "name": "Acme Backorder Headphones",
        "category": "headphones",
        "description": "Headphones with no replacement stock",
        "unit_price_paise": 699900,
        "replacement_supported": True,
        "inspection_required": False,
        "fulfilment": {"stock_locations": []},
    },
    "HP-LATE": {
        "product_id": "HP-LATE",
        "name": "Acme SlowShip Headphones",
        "category": "headphones",
        "description": "Headphones whose replacement arrives after the requested deadline",
        "unit_price_paise": 899900,
        "replacement_supported": True,
        "inspection_required": False,
        "fulfilment": {
            "stock_locations": [
                {"location_id": "BLR-1", "available_quantity": 4, "estimated_delivery_at": "2025-06-16T12:00:00+05:30"}
            ]
        },
    },
    "HP-REFUND": {
        "product_id": "HP-REFUND",
        "name": "Acme Refundable Headphones",
        "category": "headphones",
        "description": "Headphones eligible for a supported refund assessment",
        "unit_price_paise": 499900,
        "replacement_supported": False,
        "inspection_required": False,
        "fulfilment": {"stock_locations": []},
    },
}


def _purchase(invoice_id: str, sale_item_id: str, product_id: str, description: str, quantity: int = 1, delivered_at: str = "2025-06-07T15:00:00+05:30") -> dict:
    product = PRODUCTS[product_id]
    return {
        "invoice_id": invoice_id,
        "customer_id": f"CUS-{invoice_id[4:]}" if invoice_id.startswith("INV-") else "CUS-DEMO",
        "payment": {"status": "PAID", "method": "card", "currency": "INR"},
        "order_status": "DELIVERED",
        "items": [
            {
                "sale_item_id": sale_item_id,
                "product_id": product_id,
                "product_description": description,
                "quantity_purchased": quantity,
                "unit_price_paise": product["unit_price_paise"],
                "purchased_at": "2025-06-05T10:00:00+05:30",
                "delivered_at": delivered_at,
            }
        ],
    }


PURCHASES: dict[str, dict] = {
    "INV-4821": _purchase("INV-4821", "SI-4821-1", "HP-100", "Acme QuietPro headphones"),
    "INV-MULTI": {
        "invoice_id": "INV-MULTI",
        "customer_id": "CUS-MULTI",
        "payment": {"status": "PAID", "method": "card", "currency": "INR"},
        "order_status": "DELIVERED",
        "items": [
            {
                "sale_item_id": "SI-MULTI-QUIETPRO",
                "product_id": "HP-100",
                "product_description": "Acme QuietPro headphones",
                "quantity_purchased": 1,
                "unit_price_paise": PRODUCTS["HP-100"]["unit_price_paise"],
                "purchased_at": "2025-06-05T10:00:00+05:30",
                "delivered_at": "2025-06-07T15:00:00+05:30",
            },
            {
                "sale_item_id": "SI-MULTI-STUDIOMAX",
                "product_id": "HP-200",
                "product_description": "Acme StudioMax headphones",
                "quantity_purchased": 1,
                "unit_price_paise": PRODUCTS["HP-200"]["unit_price_paise"],
                "purchased_at": "2025-06-05T10:00:00+05:30",
                "delivered_at": "2025-06-07T15:00:00+05:30",
            },
        ],
    },
    "INV-OLD": _purchase("INV-OLD", "SI-OLD-1", "HP-100", "Acme QuietPro headphones", delivered_at="2025-04-01T15:00:00+05:30"),
    "INV-PARTIAL": _purchase("INV-PARTIAL", "SI-PARTIAL-1", "HP-100", "Acme QuietPro headphones", quantity=2),
    "INV-INSPECT": _purchase("INV-INSPECT", "SI-INSPECT-1", "HP-INSPECT", "Acme FieldCheck headphones"),
    "INV-NOSTOCK": _purchase("INV-NOSTOCK", "SI-NOSTOCK-1", "HP-NOSTOCK", "Acme Backorder headphones"),
    "INV-LATE": _purchase("INV-LATE", "SI-LATE-1", "HP-LATE", "Acme SlowShip headphones"),
    "INV-REFUND": _purchase("INV-REFUND", "SI-REFUND-1", "HP-REFUND", "Acme Refundable headphones"),
    "INV-SVC-TRANSIENT": _purchase("INV-SVC-TRANSIENT", "SI-SVC-T-1", "HP-100", "Acme QuietPro headphones"),
    "INV-SVC-PERSISTENT": _purchase("INV-SVC-PERSISTENT", "SI-SVC-P-1", "HP-100", "Acme QuietPro headphones"),
    "INV-UNSUPPORTED": _purchase("INV-UNSUPPORTED", "SI-UNSUPPORTED-1", "HP-100", "Acme QuietPro headphones"),
}


PREVIOUS_RESOLUTIONS: dict[tuple[str, str], list[dict]] = {
    ("INV-PARTIAL", "SI-PARTIAL-1"): [
        {
            "resolution_id": "RES-PARTIAL-1",
            "type": "replacement",
            "quantity": 1,
            "status": "COMPLETED",
            "created_at": "2025-06-08T11:00:00+05:30",
        }
    ],
}


DEMO_SCENARIOS: list[dict] = [
    {
        "id": "eligible-replacement",
        "name": "Eligible replacement before deadline",
        "complaint": "The headphones on invoice INV-4821 do not work. I want a replacement, quantity 1, delivered to 12 MG Road before 2025-06-13 at 17:00.",
    },
    {
        "id": "multiple-items",
        "name": "Multiple headphone models",
        "complaint": "The headphones on invoice INV-MULTI do not work. Please replace 1 and deliver to 12 MG Road by 2025-06-13 at 17:00.",
    },
    {
        "id": "missing-invoice",
        "name": "Missing invoice number",
        "complaint": "The headphones do not work. The customer wants a replacement.",
    },
    {
        "id": "purchase-correction",
        "name": "Purchase not found, then corrected invoice",
        "complaint": "The headphones on invoice INV-NOT-FOUND do not work. Replace 1 and deliver to 12 MG Road by 2025-06-13 at 17:00.",
    },
    {
        "id": "ambiguous-deadline",
        "name": "Ambiguous deadline",
        "complaint": "The headphones on invoice INV-4821 do not work. Replace 1 and deliver to 12 MG Road before Friday.",
    },
    {
        "id": "partial-return",
        "name": "Previous partial return",
        "complaint": "Replace 2 headphones on invoice INV-PARTIAL and deliver them to 12 MG Road by 2025-06-13 at 17:00.",
    },
    {
        "id": "outside-window",
        "name": "Outside policy window",
        "complaint": "Refund 1 broken headphone on invoice INV-OLD.",
    },
    {
        "id": "manual-inspection",
        "name": "Manual inspection required",
        "complaint": "Replace 1 broken headphone on invoice INV-INSPECT and deliver to 12 MG Road by 2025-06-13 at 17:00.",
    },
    {
        "id": "no-stock",
        "name": "No replacement stock",
        "complaint": "Replace 1 broken headphone on invoice INV-NOSTOCK and deliver to 12 MG Road by 2025-06-13 at 17:00.",
    },
    {
        "id": "late-delivery",
        "name": "Delivery later than requested",
        "complaint": "Replace 1 broken headphone on invoice INV-LATE and deliver to 12 MG Road by 2025-06-13 at 17:00.",
    },
    {
        "id": "refund",
        "name": "Supported refund recommendation",
        "complaint": "Refund 1 broken headphone on invoice INV-REFUND.",
    },
    {
        "id": "temporary-failure",
        "name": "Temporary backend failure",
        "complaint": "Replace 1 broken headphone on invoice INV-SVC-TRANSIENT and deliver to 12 MG Road by 2025-06-13 at 17:00.",
    },
    {
        "id": "persistent-failure",
        "name": "Persistent backend failure",
        "complaint": "Replace 1 broken headphone on invoice INV-SVC-PERSISTENT and deliver to 12 MG Road by 2025-06-13 at 17:00.",
    },
    {
        "id": "unsupported-completion",
        "name": "Unsupported completion rejected by evidence validation",
        "complaint": "Replace 1 broken headphone on invoice INV-UNSUPPORTED and deliver to 12 MG Road by 2025-06-13 at 17:00.",
    },
]


def purchase_copy(invoice_id: str) -> dict | None:
    purchase = PURCHASES.get(invoice_id)
    return copy.deepcopy(purchase) if purchase is not None else None


def product_copy(product_id: str) -> dict | None:
    product = PRODUCTS.get(product_id)
    return copy.deepcopy(product) if product is not None else None


def resolutions_copy(invoice_id: str, sale_item_id: str) -> list[dict]:
    return copy.deepcopy(PREVIOUS_RESOLUTIONS.get((invoice_id, sale_item_id), []))
