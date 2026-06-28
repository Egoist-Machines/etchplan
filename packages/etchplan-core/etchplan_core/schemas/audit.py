# SPDX-License-Identifier: Apache-2.0
"""Audit schemas for sandbox and future production plan executions."""

from __future__ import annotations

from typing import Any

from pydantic import Field

from etchplan_core.schemas.common import EtchplanModel, utc_now


class AuditRecord(EtchplanModel):
    """Immutable audit entry for guarded decisions, fallbacks, and mutating tool calls."""

    audit_id: str
    plan_id: str
    trace_id: str | None = None
    node_id: str
    action: str
    idempotency_key: str | None = None
    status: str
    created_at: str = Field(default_factory=lambda: utc_now().isoformat())
    input: dict[str, Any] = Field(default_factory=dict)
    output: dict[str, Any] = Field(default_factory=dict)
    reason: str | None = None
