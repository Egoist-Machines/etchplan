# SPDX-License-Identifier: Apache-2.0
"""Generate a desktop computer-use corpus: recurring macOS workflows compiled to guarded AppleScript.

The desktop substrate (``etchplan_actions.desktop_ir``) compiles a list of *semantic* desktop actions
(open app, select menu, click an accessibility element, type) into AppleScript, screened by the
``osascript`` safety allowlist. This script builds several recurring computer-use workflows over varied
inputs, compiles each to AppleScript, and validates each with the guard, the same shape as the live-API
corpora under ``examples/real_traces`` but for the desktop.

GUI workflows are compiled and validated only, never executed: live desktop execution is gated by design
(it would control the user's machine). One read-only ``system`` workflow IS executed via ``osascript``,
because it only reads machine info (no app control, no Accessibility), to show the path runs for real.

Usage: python generate.py <out_dir>
"""

from __future__ import annotations

import json
import sys
from pathlib import Path

from etchplan_actions.desktop_ir import DesktopAction, actions_from_events, compile_to_applescript, execute_applescript
from etchplan_actions.desktop_registry import desktop_registry
from etchplan_compiler.desktop_plan import compile_desktop_routine_to_plan
from etchplan_compiler.serializer import write_plan_json
from etchplan_ingest.desktop_capture import convert_desktop_capture_events
from etchplan_miner.sequence_mining import mine_patterns
from etchplan_runtime.executor import PlanExecutor


def notes_create(title: str, body: str) -> list[DesktopAction]:
    """Create a note in Notes: open, File > New Note, type the title then the body."""
    return [
        DesktopAction("open_app", app="Notes"),
        DesktopAction("select_menu", app="Notes", args={"path": ["File", "New Note"]}),
        DesktopAction("keystroke", args={"keys": title}),
        DesktopAction("keystroke", args={"keys": "\n"}),
        DesktopAction("keystroke", args={"keys": body}),
    ]


def textedit_save(text: str, filename: str) -> list[DesktopAction]:
    """Write and save a TextEdit document: open, type, File > Save, name it, confirm."""
    return [
        DesktopAction("open_app", app="TextEdit"),
        DesktopAction("keystroke", args={"keys": text}),
        DesktopAction("select_menu", app="TextEdit", args={"path": ["File", "Save…"]}),
        DesktopAction("set_text_ax", app="TextEdit", args={"name": "Save As:", "value": filename}),
        DesktopAction("keystroke", args={"keys": "\n"}),
    ]


def reminders_add(text: str) -> list[DesktopAction]:
    """Add a reminder: open Reminders, File > New Reminder, type the text, confirm."""
    return [
        DesktopAction("open_app", app="Reminders"),
        DesktopAction("select_menu", app="Reminders", args={"path": ["File", "New Reminder"]}),
        DesktopAction("keystroke", args={"keys": text}),
        DesktopAction("keystroke", args={"keys": "\n"}),
    ]


def finder_new_folder(name: str) -> list[DesktopAction]:
    """Make a new Finder folder and name it: open, File > New Folder, type the name, confirm."""
    return [
        DesktopAction("open_app", app="Finder"),
        DesktopAction("select_menu", app="Finder", args={"path": ["File", "New Folder"]}),
        DesktopAction("click_ax", app="Finder", args={"role": "text field", "name": "untitled folder"}),
        DesktopAction("keystroke", args={"keys": name}),
        DesktopAction("keystroke", args={"keys": "\n"}),
    ]


# Recurring GUI workflows, each templated over varied real inputs (compiled + validated, never executed).
GUI_DOMAINS = {
    "notes_create": [notes_create(t, b) for t, b in [
        ("Groceries", "milk, eggs, bread"), ("Standup", "shipped the parser; next: the binder"),
        ("Books", "read Dune; finish SICP"), ("Ideas", "compile recurring agent work"),
        ("Trip", "passport, chargers, tickets"), ("Quotes", "make it work, then make it fast"),
    ]],
    "textedit_save": [textedit_save(text, fn) for text, fn in [
        ("Dear team, the release is out.", "release.txt"), ("TODO: fix the flaky test.", "todo.txt"),
        ("Meeting notes for Q3.", "q3-notes.txt"), ("Draft of the README intro.", "readme-draft.txt"),
        ("Shopping list for the week.", "shopping.txt"), ("Recipe: pour-over coffee.", "coffee.txt"),
    ]],
    "reminders_add": [reminders_add(text) for text in [
        "Call the dentist", "Renew the domain", "Review the PR", "Water the plants",
        "Submit the invoice", "Back up the laptop",
    ]],
    "finder_new_folder": [finder_new_folder(name) for name in [
        "Invoices", "Screenshots", "2026-Q3", "Receipts", "Drafts", "Archive",
    ]],
}

# A read-only workflow that IS executed (only reads machine info; no app control, no Accessibility).
SYSTEM_READONLY = [
    DesktopAction("run_applescript", args={"source": "return system version of (system info)"}),
    DesktopAction("run_applescript", args={"source": 'return system attribute "sysv"'}),
]


# A small set of RAW capture recordings: the accessibility-bound observation stream that
# `etch desktop capture` writes for a live macOS session. Authored here (so the example runs without a
# Mac), but in the exact shape the recorder emits: each click carries the AX role/name/menu path of the
# element under the cursor, never pixels, which is what makes the mined routine replayable. The capture
# converter turns these into desktop_action traces that mine, compile, and replay like any other.
def _recording(session_id: str, steps: list[tuple[str, dict]]) -> list[dict]:
    """Stamp a list of (kind, fields) observations with a session id and monotonic timestamps."""
    return [{"session_id": session_id, "etchplan_ts": f"2026-06-20T10:{index:02d}:00+00:00", "kind": kind, **fields} for index, (kind, fields) in enumerate(steps)]


def record_notes_create(session_id: str, title: str, body: str) -> list[dict]:
    """A recorded 'create a note' session: focus Notes, File > New Note via the menu, type title + body."""
    return _recording(session_id, [
        ("app_activate", {"app": "Notes"}),
        ("click", {"app": "Notes", "ax_role": "AXMenuItem", "ax_name": "New Note", "menu_path": ["File", "New Note"], "x": 64.0, "y": 12.0}),
        ("type", {"app": "Notes", "text": title}),
        ("key", {"app": "Notes", "key": "Return"}),
        ("type", {"app": "Notes", "text": body}),
    ])


def record_finder_new_folder(session_id: str, name: str) -> list[dict]:
    """A recorded 'new folder' session: focus Finder, File > New Folder, click the field, type, confirm."""
    return _recording(session_id, [
        ("app_activate", {"app": "Finder"}),
        ("click", {"app": "Finder", "ax_role": "AXMenuItem", "ax_name": "New Folder", "menu_path": ["File", "New Folder"], "x": 80.0, "y": 12.0}),
        ("click", {"app": "Finder", "ax_role": "AXTextField", "ax_name": "untitled folder", "x": 420.0, "y": 300.0}),
        ("type", {"app": "Finder", "text": name}),
        ("key", {"app": "Finder", "key": "Return"}),
    ])


# Recorded sessions over varied real inputs: enough repeats per workflow for mining to recognize them.
RECORDED_SESSIONS: list[list[dict]] = [
    *[record_notes_create(f"notes_{i}", title, body) for i, (title, body) in enumerate([
        ("Groceries", "milk, eggs, bread"), ("Standup", "shipped the parser; next: the binder"), ("Books", "read Dune; finish SICP"),
    ])],
    *[record_finder_new_folder(f"finder_{i}", name) for i, name in enumerate(["Invoices", "Screenshots", "2026-Q3"])],
]


def build_captured_section(out_dir: Path) -> dict[str, object]:
    """Run the full capture loop on the recorded sessions: convert, mine, compile, replay (validate-only).

    Writes the raw-capture JSONL the recorder would produce, then demonstrates the loop the roadmap
    calls for: capture -> import (normalized desktop_action traces) -> mine (recurring desktop
    workflows) -> compile (a routine into a trust-loop ExecutionPlan) -> replay behind the safety screen
    and approval gate. Validate-only: nothing controls the machine here.
    """
    capture_path = out_dir / "capture_sample.jsonl"
    capture_path.write_text("\n".join(json.dumps(event) for session in RECORDED_SESSIONS for event in session) + "\n", encoding="utf-8")

    traces = convert_desktop_capture_events(capture_path)
    patterns = mine_patterns(traces, min_support=2)
    mined = [{"workflow_hint": p.workflow_hint, "support": p.support, "steps": [s.canonical_action for s in p.steps]} for p in patterns]

    # Reconstruct a replayable routine from a captured trace, compile it onto the plan trust loop.
    notes_trace = next(trace for trace in traces if "notes" in trace.workflow_hint)
    routine = actions_from_events(notes_trace.events)
    plan = compile_desktop_routine_to_plan(routine, name="notes_create")
    write_plan_json(plan, out_dir / "captured_notes_create.plan.json")
    run = PlanExecutor(plan, registry=desktop_registry()).run({})  # validate-only registry: no live control

    print(f"captured           {len(traces)} sessions -> {len(patterns)} mined workflows; plan {plan.metadata.plan_id} replay status={run['status']}")
    return {
        "recorded_sessions": len(RECORDED_SESSIONS),
        "traces": len(traces),
        "mined_workflows": mined,
        "compiled_plan": {
            "plan_id": plan.metadata.plan_id,
            "nodes": [node.id for node in plan.nodes],
            "approval_status": plan.metadata.approval_status,
            "replay_status_validate_only": run["status"],
            "replay_structured": run.get("structured"),
        },
    }


def main(argv: list[str]) -> int:
    out_dir = Path(argv[1] if len(argv) > 1 else "examples/desktop_traces")
    out_dir.mkdir(parents=True, exist_ok=True)
    corpus: dict[str, object] = {"gui_workflows": {}, "system_readonly": {}, "captured": {}}

    for domain, instances in GUI_DOMAINS.items():
        rows = []
        for actions in instances:
            script = compile_to_applescript(actions)
            result = execute_applescript(script)  # dry_run default: validate, do NOT execute
            rows.append({"ops": [a.op for a in actions], "applescript": script, "status": result["status"], "violations": result["violations"]})
        corpus["gui_workflows"][domain] = rows
        validated = sum(1 for r in rows if r["status"] == "validated")
        print(f"{domain:18} {validated}/{len(rows)} instances compiled to guard-validated AppleScript")

    # The one workflow safe to actually run: read-only system queries.
    sys_script = compile_to_applescript(SYSTEM_READONLY)
    executed = execute_applescript(sys_script, dry_run=False)
    corpus["system_readonly"] = {"applescript": sys_script, "result": executed}
    print(f"system_readonly    executed live via osascript: status={executed['status']}, output={executed.get('stdout')!r}")

    # The full capture loop: record (authored here) -> import -> mine -> compile -> replay (validate-only).
    corpus["captured"] = build_captured_section(out_dir)

    (out_dir / "corpus.json").write_text(json.dumps(corpus, indent=2), encoding="utf-8")
    sample = corpus["gui_workflows"]["notes_create"][0]["applescript"]
    (out_dir / "sample_notes_create.applescript").write_text(sample + "\n", encoding="utf-8")
    print(f"wrote {out_dir/'corpus.json'} and {out_dir/'sample_notes_create.applescript'}")
    return 0


if __name__ == "__main__":
    raise SystemExit(main(sys.argv))
