# SPDX-License-Identifier: Apache-2.0
"""Common schema primitives shared across Etchplan models."""

from __future__ import annotations

from datetime import UTC, datetime
from enum import StrEnum
from typing import Any

from pydantic import BaseModel, ConfigDict, Field


class EtchplanModel(BaseModel):
    """Base model that forbids unknown fields so fixture drift is caught early."""

    model_config = ConfigDict(extra="forbid", validate_assignment=True)


class EventKind(StrEnum):
    """Supported canonical event kinds across agent, API, browser, and benchmark traces."""

    SESSION_START = "session_start"
    SESSION_END = "session_end"
    USER_MESSAGE = "user_message"
    AGENT_MESSAGE = "agent_message"
    SYSTEM_MESSAGE = "system_message"
    LLM_CALL_START = "llm_call_start"
    LLM_CALL_END = "llm_call_end"
    TOOL_CALL = "tool_call"
    TOOL_RESULT = "tool_result"
    RETRIEVAL_CALL = "retrieval_call"
    RETRIEVAL_RESULT = "retrieval_result"
    BROWSER_OBSERVATION = "browser_observation"
    BROWSER_ACTION = "browser_action"
    DESKTOP_OBSERVATION = "desktop_observation"
    DESKTOP_ACTION = "desktop_action"
    TERMINAL_COMMAND = "terminal_command"
    TERMINAL_OUTPUT = "terminal_output"
    FILE_READ = "file_read"
    FILE_WRITE = "file_write"
    FILE_DIFF = "file_diff"
    DB_QUERY = "db_query"
    DB_MUTATION = "db_mutation"
    API_REQUEST = "api_request"
    API_RESPONSE = "api_response"
    HUMAN_APPROVAL_REQUEST = "human_approval_request"
    HUMAN_APPROVAL_RESULT = "human_approval_result"
    POLICY_CHECK = "policy_check"
    VALIDATION_CHECK = "validation_check"
    FALLBACK_INVOCATION = "fallback_invocation"
    ERROR = "error"


class Status(StrEnum):
    """Common status labels used by traces, events, and validation reports."""

    SUCCESS = "success"
    FAILURE = "failure"
    ERROR = "error"
    FALLBACK = "fallback"
    SKIPPED = "skipped"


class Mutability(StrEnum):
    """Risk-oriented mutability classes used to guard state-changing tool calls."""

    READ_ONLY = "read_only"
    IDEMPOTENT_WRITE = "idempotent_write"
    REVERSIBLE_WRITE = "reversible_write"
    EXTERNAL_SIDE_EFFECT = "external_side_effect"
    IRREVERSIBLE_OR_HIGH_RISK = "irreversible_or_high_risk"


class Cost(BaseModel):
    """Cost and latency counters that can be aggregated during mining and validation."""

    usd: float = 0.0
    latency_ms: int = 0
    input_tokens: int = 0
    output_tokens: int = 0
    tool_calls: int = 0
    llm_calls: int = 0


class RedactedPayload(BaseModel):
    """Payload wrapper that preserves redacted data and optional raw artifact references."""

    redacted: dict[str, Any] = Field(default_factory=dict)
    raw_ref: str | None = None
    schema_hash: str | None = None


def utc_now() -> datetime:
    """Return a timezone-aware timestamp for newly created local records."""
    return datetime.now(UTC)
