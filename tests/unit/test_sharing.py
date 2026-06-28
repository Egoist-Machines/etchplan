"""Tests for redact-before-share (etch redact): secrets/PII never leave; ids get slotted."""

from __future__ import annotations

import json

from etchplan_ingest.sharing import redact_file, redact_for_share


def test_redact_for_share_redacts_secrets_pii_and_slots_ids() -> None:
    """A payload's secrets/PII are redacted and concrete identifiers become stable slots."""
    payload = {
        "api_key": "sk-supersecret",
        "email": "alice@example.com",
        "note": "contact bob@corp.io or +1 415 555 1234",
        "order_id": "ord_9animal",
        "nested": {"token": "abc123", "customer_id": "cust_42"},
    }
    out = redact_for_share(payload)
    blob = json.dumps(out)
    # No raw secret/PII values survive.
    assert "sk-supersecret" not in blob and "abc123" not in blob
    assert "alice@example.com" not in blob and "bob@corp.io" not in blob and "555 1234" not in blob
    assert out["api_key"] == "[REDACTED_SECRET]" and out["nested"]["token"] == "[REDACTED_SECRET]"
    assert out["email"] == "[REDACTED_PII]"
    assert "[REDACTED_EMAIL]" in out["note"] and "[REDACTED_PHONE]" in out["note"]
    # Identifiers are slotted (concrete ids replaced by stable tokens).
    assert out["order_id"].startswith("{{order_id_") and "ord_9animal" not in blob
    assert out["nested"]["customer_id"].startswith("{{customer_id_") and "cust_42" not in blob


def test_redact_for_share_stable_slots_within_shared_slotter() -> None:
    """The same identifier maps to the same slot token across records via a shared Slotter."""
    from etchplan_ingest.slotter import Slotter

    slotter = Slotter()
    a = redact_for_share({"id": "ord_777"}, slotter)
    b = redact_for_share({"again": "ord_777"}, slotter)
    assert a["id"] == b["again"]  # same concrete id -> same token


def test_redact_file_jsonl_roundtrip(tmp_path) -> None:
    """A .jsonl capture file is redacted line-by-line with no secrets in the output."""
    src = tmp_path / "hook_events.jsonl"
    src.write_text(
        json.dumps({"tool_input": {"password": "hunter2"}, "order_id": "ord_1"}) + "\n"
        + json.dumps({"tool_input": {"q": "email me at x@y.com"}, "order_id": "ord_1"}) + "\n",
        encoding="utf-8",
    )
    out = tmp_path / "out.jsonl"
    stats = redact_file(src, out)
    assert stats["records"] == 2 and stats["format"] == "jsonl"
    text = out.read_text(encoding="utf-8")
    assert "hunter2" not in text and "x@y.com" not in text and "ord_1" not in text
    # Both lines reference the same slotted order id.
    lines = [json.loads(line) for line in text.splitlines()]
    assert lines[0]["order_id"] == lines[1]["order_id"]


def test_redact_file_json_document(tmp_path) -> None:
    """A single JSON document (e.g. a plan) is redacted and stays valid JSON."""
    src = tmp_path / "plan.json"
    src.write_text(json.dumps({"secret": "s3cr3t", "steps": [{"customer_id": "cust_9"}]}), encoding="utf-8")
    out = tmp_path / "plan.redacted.json"
    stats = redact_file(src, out)
    assert stats["format"] == "json" and stats["records"] == 1
    doc = json.loads(out.read_text(encoding="utf-8"))
    assert doc["secret"] == "[REDACTED_SECRET]" and doc["steps"][0]["customer_id"].startswith("{{customer_id_")
