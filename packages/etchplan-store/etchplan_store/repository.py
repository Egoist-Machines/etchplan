# SPDX-License-Identifier: Apache-2.0
"""Focused SQLite repository boundary for MVP persistence operations."""

from __future__ import annotations

import json
import sqlite3
from collections import Counter
from datetime import UTC, datetime
from pathlib import Path
from typing import Any

from etchplan_core.ids import stable_id
from etchplan_core.schemas.audit import AuditRecord
from etchplan_core.schemas.pattern import Pattern
from etchplan_core.schemas.plan import ExecutionPlan
from etchplan_core.schemas.trace import Trace
from etchplan_core.schemas.validation import ValidationRun

from etchplan_store.db import connect


class Repository:
    """Provides typed persistence methods while hiding raw SQLite details."""

    def __init__(self, db_path: Path) -> None:
        """Open a repository for the given SQLite database path."""
        self.db_path = db_path
        self.connection = connect(db_path)
        self._savings_seq = 0  # in-process counter so each ledger row gets a unique run_id

    def close(self) -> None:
        """Close the underlying SQLite connection."""
        self.connection.close()

    def upsert_trace(self, trace: Trace) -> None:
        """Persist one trace and all child events atomically."""
        payload = trace.model_dump_json()
        self.connection.execute(
            """
            insert into traces(trace_id, workflow_hint, status, started_at, ended_at, payload_json)
            values (?, ?, ?, ?, ?, ?)
            on conflict(trace_id) do update set
              workflow_hint=excluded.workflow_hint,
              status=excluded.status,
              started_at=excluded.started_at,
              ended_at=excluded.ended_at,
              payload_json=excluded.payload_json
            """,
            (trace.trace_id, trace.workflow_hint, trace.status.value, trace.started_at.isoformat(), trace.ended_at.isoformat(), payload),
        )
        for event in trace.events:
            self.connection.execute(
                """
                insert into events(event_id, trace_id, event_index, kind, name, fingerprint, payload_json)
                values (?, ?, ?, ?, ?, ?, ?)
                on conflict(event_id) do update set
                  trace_id=excluded.trace_id,
                  event_index=excluded.event_index,
                  kind=excluded.kind,
                  name=excluded.name,
                  fingerprint=excluded.fingerprint,
                  payload_json=excluded.payload_json
                """,
                (
                    event.event_id,
                    event.trace_id,
                    event.event_index,
                    event.kind.value,
                    event.name,
                    event.compiler.fingerprint,
                    event.model_dump_json(),
                ),
            )
        self.connection.commit()

    def list_traces(self) -> list[Trace]:
        """Return all persisted traces ordered by start time and trace identifier."""
        rows = self.connection.execute("select payload_json from traces order by started_at, trace_id").fetchall()
        return [Trace.model_validate_json(row["payload_json"]) for row in rows]

    def get_trace(self, trace_id: str) -> Trace:
        """Load one trace by identifier or raise KeyError when it is absent."""
        row = self.connection.execute("select payload_json from traces where trace_id = ?", (trace_id,)).fetchone()
        if row is None:
            raise KeyError(f"trace not found: {trace_id}")
        return Trace.model_validate_json(row["payload_json"])

    def upsert_pattern(self, pattern: Pattern) -> None:
        """Persist one mined pattern record."""
        self.connection.execute(
            "insert into patterns(pattern_id, payload_json) values (?, ?) on conflict(pattern_id) do update set payload_json=excluded.payload_json",
            (pattern.pattern_id, pattern.model_dump_json()),
        )
        self.connection.commit()

    def list_patterns(self) -> list[Pattern]:
        """Return all mined patterns ordered by opportunity and support."""
        rows = self.connection.execute("select payload_json from patterns").fetchall()
        patterns = [Pattern.model_validate_json(row["payload_json"]) for row in rows]
        return sorted(patterns, key=lambda pattern: (pattern.opportunity_score, pattern.support), reverse=True)

    def get_pattern(self, pattern_id: str) -> Pattern:
        """Load one pattern by identifier or raise KeyError when it is absent."""
        row = self.connection.execute("select payload_json from patterns where pattern_id = ?", (pattern_id,)).fetchone()
        if row is None:
            raise KeyError(f"pattern not found: {pattern_id}")
        return Pattern.model_validate_json(row["payload_json"])

    def upsert_plan(self, plan: ExecutionPlan) -> None:
        """Persist one compiled ExecutionPlan."""
        self.connection.execute(
            "insert into plans(plan_id, payload_json) values (?, ?) on conflict(plan_id) do update set payload_json=excluded.payload_json",
            (plan.metadata.plan_id, plan.model_dump_json()),
        )
        self.connection.commit()

    def get_plan(self, plan_id: str) -> ExecutionPlan:
        """Load one compiled plan by id, or raise KeyError when it is absent."""
        row = self.connection.execute("select payload_json from plans where plan_id = ?", (plan_id,)).fetchone()
        if row is None:
            raise KeyError(f"plan not found: {plan_id}")
        return ExecutionPlan.model_validate_json(row["payload_json"])

    def list_plans(self) -> list[ExecutionPlan]:
        """Return all compiled plans (any approval status), ordered by plan id."""
        rows = self.connection.execute("select payload_json from plans order by plan_id").fetchall()
        return [ExecutionPlan.model_validate_json(row["payload_json"]) for row in rows]

    def record_validation(self, run: ValidationRun) -> None:
        """Persist one validation report."""
        self.connection.execute(
            "insert into validation_runs(validation_id, plan_id, payload_json) values (?, ?, ?)",
            (run.validation_id, run.plan_id, run.model_dump_json()),
        )
        self.connection.commit()

    def record_audit(self, record: AuditRecord) -> None:
        """Persist one audit record idempotently.

        Audit ids are deterministic stable_ids, so a repeated identical action
        (e.g. re-running the same plan over the same state) maps to the same
        id; recording it again is a no-op rather than a primary-key crash.
        Run counts live in plan_stats, not here.
        """
        self.connection.execute(
            "insert into audit_records(audit_id, plan_id, payload_json) values (?, ?, ?) on conflict(audit_id) do nothing",
            (record.audit_id, record.plan_id, record.model_dump_json()),
        )
        self.connection.commit()

    def record_plan_run(self, plan_id: str, status: str) -> None:
        """Increment runtime counters for one plan execution outcome."""
        # The interpolated column name comes from this allowlist, never from input.
        column = {"success": "successes", "fallback": "fallbacks", "recovered": "recoveries"}.get(status)
        if column is None:
            raise ValueError(f"unsupported plan run status: {status}")
        self.connection.execute(
            f"""
            insert into plan_stats(plan_id, invocations, successes, fallbacks, recoveries, last_used_at)
            values (?, 1, ?, ?, ?, datetime('now'))
            on conflict(plan_id) do update set
              invocations = invocations + 1,
              {column} = {column} + 1,
              last_used_at = datetime('now')
            """,
            (plan_id, 1 if column == "successes" else 0, 1 if column == "fallbacks" else 0, 1 if column == "recoveries" else 0),
        )
        self.connection.commit()

    def plan_run_stats(self, plan_id: str) -> dict | None:
        """Return runtime counters for one plan, or None when it never ran."""
        row = self.connection.execute("select * from plan_stats where plan_id = ?", (plan_id,)).fetchone()
        return dict(row) if row is not None else None

    def list_plan_stats(self) -> list[dict]:
        """Return runtime counters for every plan that has executed."""
        rows = self.connection.execute("select * from plan_stats order by plan_id").fetchall()
        return [dict(row) for row in rows]

    def record_shadow(self, plan_id: str, verdict: str) -> None:
        """Tally one shadow-mode comparison verdict (match/mismatch/...) for approve-to-trust evidence."""
        self.connection.execute(
            """
            insert into shadow_stats(plan_id, verdict, count, last_seen_at)
            values (?, ?, 1, datetime('now'))
            on conflict(plan_id, verdict) do update set
              count = count + 1, last_seen_at = datetime('now')
            """,
            (plan_id, verdict),
        )
        self.connection.commit()

    def shadow_stats(self, plan_id: str) -> dict[str, int]:
        """Return shadow verdict counts for one plan ({} when it has never shadowed)."""
        rows = self.connection.execute("select verdict, count from shadow_stats where plan_id = ?", (plan_id,)).fetchall()
        return {row["verdict"]: row["count"] for row in rows}

    def shadow_plan_ids(self) -> list[str]:
        """Return plan ids that have shadow evidence (may include plans that never served)."""
        rows = self.connection.execute("select distinct plan_id from shadow_stats order by plan_id").fetchall()
        return [row["plan_id"] for row in rows]

    def record_run_savings(self, saving: Any) -> str:
        """Persist one serve's savings (a ``etchplan_runtime.savings.Saving``) to the ledger.

        Accepts any object exposing the Saving attributes (duck-typed so etchplan_store keeps no
        dependency on etchplan_runtime). Returns the generated run_id. Each call gets a unique run_id
        (timestamp + in-process sequence), so a realized serve is always one new row, this is a
        ledger, not a counter.
        """
        created_at = datetime.now(UTC).isoformat()
        self._savings_seq += 1
        run_id = stable_id(
            "run",
            {"plan": saving.plan_id, "served": saving.served, "ts": created_at, "seq": self._savings_seq, "wall": saving.compiled_wall_ms},
        )
        self.connection.execute(
            """
            insert into run_savings(
                run_id, plan_id, harness, session_id, served,
                baseline_cost_usd, compiled_cost_usd, cost_saved_usd,
                baseline_wall_ms, compiled_wall_ms, wall_ms_saved, basis, provenance, created_at)
            values (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
            on conflict(run_id) do nothing
            """,
            (
                run_id, saving.plan_id, saving.harness, saving.session_id, saving.served,
                saving.baseline_cost_usd, saving.compiled_cost_usd, saving.cost_saved_usd,
                saving.baseline_wall_ms, saving.compiled_wall_ms, saving.wall_ms_saved,
                saving.basis, saving.provenance, created_at,
            ),
        )
        self.connection.commit()
        return run_id

    def savings_totals(self, plan_id: str | None = None) -> dict[str, Any]:
        """Aggregate the savings ledger into report-ready totals.

        Realized routine serves and shadow (measured-but-not-realized) serves are kept separate so
        the report never conflates *potential* with *realized* money. ``cost_saved_usd`` /
        ``wall_ms_saved`` cover realized serves only; ``shadow_wall_ms_saved`` is the measured A/B
        time delta from shadow runs.
        """
        where = "where plan_id = ?" if plan_id else ""
        params = (plan_id,) if plan_id else ()
        rows = [dict(row) for row in self.connection.execute(f"select * from run_savings {where}", params).fetchall()]
        realized = [row for row in rows if row["served"] == "routine"]
        shadow = [row for row in rows if row["served"] == "shadow"]
        advisory = [row for row in rows if row["served"] == "advisory"]
        by_plan: dict[str, dict[str, Any]] = {}
        for row in realized:
            entry = by_plan.setdefault(row["plan_id"], {"plan_id": row["plan_id"], "routine_serves": 0, "cost_saved_usd": 0.0, "wall_ms_saved": 0.0})
            entry["routine_serves"] += 1
            entry["cost_saved_usd"] = round(entry["cost_saved_usd"] + float(row["cost_saved_usd"] or 0.0), 6)
            entry["wall_ms_saved"] = round(entry["wall_ms_saved"] + float(row["wall_ms_saved"] or 0.0), 3)
        return {
            "scope": plan_id or "all",
            "routine_serves": len(realized),
            "shadow_serves": len(shadow),
            "advisory_serves": len(advisory),
            "potential_cost_usd": round(sum(float(row["baseline_cost_usd"] or 0.0) for row in advisory), 6),
            "cost_saved_usd": round(sum(float(row["cost_saved_usd"] or 0.0) for row in realized), 6),
            "wall_ms_saved": round(sum(float(row["wall_ms_saved"] or 0.0) for row in realized), 3),
            "shadow_wall_ms_saved": round(sum(float(row["wall_ms_saved"] or 0.0) for row in shadow), 3),
            "provenance_breakdown": dict(Counter(row["provenance"] for row in realized)),
            "basis_breakdown": dict(Counter(row["basis"] for row in realized)),
            "harness_breakdown": dict(Counter(row["harness"] or "unknown" for row in realized)),
            "by_plan": sorted(by_plan.values(), key=lambda item: item["cost_saved_usd"], reverse=True),
        }

    def plan_drift_disabled(self, plan_id: str, max_fallback_rate: float, min_invocations: int = 10) -> bool:
        """Return True when a plan's measured fallback rate breaches its policy ceiling."""
        stats = self.plan_run_stats(plan_id)
        if stats is None or stats["invocations"] < min_invocations:
            return False
        return stats["fallbacks"] / stats["invocations"] > max_fallback_rate

    def claim_idempotency(self, key: str, action: str, request_hash: str, response: dict) -> tuple[bool, dict]:
        """Claim an idempotency key or return the prior response for exact repeats."""
        row = self.connection.execute("select request_hash, response_json from idempotency where key = ?", (key,)).fetchone()
        if row is not None:
            if row["request_hash"] != request_hash:
                raise ValueError(f"idempotency key {key} reused with different request")
            return False, json.loads(row["response_json"])
        self.connection.execute(
            "insert into idempotency(key, action, request_hash, response_json) values (?, ?, ?, ?)",
            (key, action, request_hash, json.dumps(response, sort_keys=True)),
        )
        self.connection.commit()
        return True, response

    def execute(self, sql: str, params: tuple = ()) -> sqlite3.Cursor:
        """Run a raw read query for tests and narrow diagnostics."""
        return self.connection.execute(sql, params)
