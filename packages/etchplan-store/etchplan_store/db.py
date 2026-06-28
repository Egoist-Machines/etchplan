# SPDX-License-Identifier: Apache-2.0
"""SQLite connection and migration helpers for the MVP repository layer."""

from __future__ import annotations

import sqlite3
from pathlib import Path


def connect(db_path: Path) -> sqlite3.Connection:
    """Open a SQLite connection and ensure required tables exist."""
    db_path.parent.mkdir(parents=True, exist_ok=True)
    connection = sqlite3.connect(db_path)
    connection.row_factory = sqlite3.Row
    migrate(connection)
    return connection


def migrate(connection: sqlite3.Connection) -> None:
    """Create the minimal schema used by local MVP commands."""
    connection.executescript(
        """
        create table if not exists traces (
            trace_id text primary key,
            workflow_hint text not null,
            status text not null,
            started_at text not null,
            ended_at text not null,
            payload_json text not null
        );
        create table if not exists events (
            event_id text primary key,
            trace_id text not null,
            event_index integer not null,
            kind text not null,
            name text not null,
            fingerprint text,
            payload_json text not null,
            foreign key(trace_id) references traces(trace_id)
        );
        create table if not exists patterns (
            pattern_id text primary key,
            payload_json text not null
        );
        create table if not exists plans (
            plan_id text primary key,
            payload_json text not null
        );
        create table if not exists validation_runs (
            validation_id text primary key,
            plan_id text not null,
            payload_json text not null
        );
        create table if not exists idempotency (
            key text primary key,
            action text not null,
            request_hash text not null,
            response_json text not null
        );
        create table if not exists audit_records (
            audit_id text primary key,
            plan_id text not null,
            payload_json text not null
        );
        create table if not exists plan_stats (
            plan_id text primary key,
            invocations integer not null default 0,
            successes integer not null default 0,
            fallbacks integer not null default 0,
            recoveries integer not null default 0,
            last_used_at text
        );
        create table if not exists shadow_stats (
            plan_id text not null,
            verdict text not null,
            count integer not null default 0,
            last_seen_at text,
            primary key (plan_id, verdict)
        );
        create table if not exists run_savings (
            run_id text primary key,
            plan_id text not null,
            harness text,
            session_id text,
            served text not null,             -- routine (realized) | shadow (measured, not realized)
            baseline_cost_usd real,           -- null when no baseline is known
            compiled_cost_usd real not null,
            cost_saved_usd real not null,
            baseline_wall_ms real,
            compiled_wall_ms real not null,
            wall_ms_saved real not null,
            basis text not null,              -- how the figure was derived (see etchplan_runtime.savings)
            provenance text not null,         -- honesty label for the money figure
            created_at text not null
        );
        """
    )
    connection.commit()
