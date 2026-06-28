"""Tests for default redaction and deterministic slotting."""

from __future__ import annotations

from etchplan_ingest.redaction import redact_payload
from etchplan_ingest.slotter import Slotter


def test_redacts_secret_and_pii_values() -> None:
    """Redaction removes obvious secrets, email addresses, and PII-keyed fields."""
    payload = redact_payload({"token": "secret", "message": "Email a@example.com", "phone": "+1 555 123 4567"})
    assert payload["token"] == "[REDACTED_SECRET]"
    assert payload["message"] == "Email [REDACTED_EMAIL]"
    assert payload["phone"] == "[REDACTED_PII]"


def test_slotter_replaces_repeated_identifiers_consistently() -> None:
    """Slotter assigns stable tokens for repeated customer and order identifiers."""
    slotter = Slotter()
    payload, slots = slotter.slot_payload({"customer_id": "cust_123", "message": "Refund ord_9 for cust_123"})
    assert payload["customer_id"] == "{{customer_id_1}}"
    assert "{{order_id_2}}" in payload["message"]
    assert slots["cust_123"] == "{{customer_id_1}}"
