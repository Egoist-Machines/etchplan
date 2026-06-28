# SPDX-License-Identifier: Apache-2.0
"""Default redaction rules for secrets and common customer-support PII."""

from __future__ import annotations

import re
from typing import Any

SECRET_KEYS = {"api_key", "token", "authorization", "password", "secret"}
PII_KEYS = {"email", "phone", "customer_name", "address"}
EMAIL_RE = re.compile(r"[\w.+-]+@[\w.-]+\.[A-Za-z]{2,}")
# Dot excluded from the separator class so a dotted-quad IP (e.g. 8.8.8.8 / 208.67.222.222) is left for
# the slotter to recognize as an ``ip_address`` identifier, not mistaken for a phone number and redacted.
PHONE_RE = re.compile(r"\+?\d[\d ()-]{7,}\d")


def redact_value(value: Any) -> Any:
    """Redact strings, mappings, and arrays while preserving non-sensitive structure."""
    if isinstance(value, dict):
        return {key: redact_field(key, nested) for key, nested in value.items()}
    if isinstance(value, list):
        return [redact_value(item) for item in value]
    if isinstance(value, str):
        redacted = EMAIL_RE.sub("[REDACTED_EMAIL]", value)
        return PHONE_RE.sub("[REDACTED_PHONE]", redacted)
    return value


def redact_field(key: str, value: Any) -> Any:
    """Redact a field by key name before recursively redacting nested content."""
    lowered = key.lower()
    if lowered in SECRET_KEYS:
        return "[REDACTED_SECRET]"
    if lowered in PII_KEYS:
        return "[REDACTED_PII]"
    return redact_value(value)


def redact_payload(payload: dict[str, Any]) -> dict[str, Any]:
    """Return a redacted copy of a JSON object without mutating the original payload."""
    return {key: redact_field(key, value) for key, value in payload.items()}
