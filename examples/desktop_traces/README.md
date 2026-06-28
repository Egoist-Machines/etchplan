# Desktop computer-use corpus (macOS AppleScript, preview)

A corpus of recurring macOS computer-use workflows compiled to guarded AppleScript. This is the
desktop analog of the live-API corpora in [`examples/real_traces`](../real_traces/README.md): the same
compile-from-repeated-work thesis, applied to the desktop substrate
([`etchplan_actions.desktop_ir`](../../packages/etchplan-actions/etchplan_actions/desktop_ir.py)).

## Semantic actions, not pixels

A compiled desktop routine is a small list of semantic actions (open an app, select a menu, click an
accessibility element by name, type), not screen coordinates. Each action lowers to AppleScript, preferring
an app's scripting dictionary, then the Accessibility API (`System Events`); `pixel_click` is an explicit,
unsafe last resort. Because the actions bind to app, menu, and element *names* instead of pixels, the
routine is deterministic and replayable, the same reason structured browser actions compile but raw
vision-to-click does not.

Example: `notes_create("Groceries", "milk, eggs, bread")` compiles to

```applescript
tell application "Notes" to activate
tell application "System Events" to tell process "Notes"
    click menu bar item "File" of menu bar 1
    click menu item "New Note" of menu 1 of menu bar item "File" of menu bar 1
end tell
tell application "System Events" to keystroke "Groceries"
tell application "System Events" to keystroke "
"
tell application "System Events" to keystroke "milk, eggs, bread"
```

## What's in the corpus

`corpus.json` holds four recurring GUI workflows over varied real inputs, plus one read-only system
workflow:

| workflow | what it does | instances | status |
|---|---|---|---|
| `notes_create` | open Notes, File > New Note, type title + body | 6 | compiled + guard-validated |
| `textedit_save` | open TextEdit, type, File > Save, name it | 6 | compiled + guard-validated |
| `reminders_add` | open Reminders, File > New Reminder, type | 6 | compiled + guard-validated |
| `finder_new_folder` | open Finder, File > New Folder, name it | 6 | compiled + guard-validated |
| `system_readonly` | read system version via `osascript` | 1 | **executed live** (reads machine info only) |

Every compiled script is screened by the `osascript` safety allowlist
([`osascript_safety.py`](../../packages/etchplan-validator/etchplan_validator/osascript_safety.py)): it
blocks `do shell script`, nested `osascript`, and network tools outright, and gates destructive verbs
(delete, quit, shutdown) behind explicit approval. A script that fails the screen is never executed.

## Captured sessions

`corpus.json` also has a `captured` section that runs the full loop end to end: record -> import ->
mine -> compile -> replay. [`capture_sample.jsonl`](capture_sample.jsonl) holds six recorded GUI
sessions in the exact raw shape `etch desktop capture` writes (each click carries the accessibility
role, name, and menu path of the element under the cursor, never pixels). The converter
([`desktop_capture.py`](../../packages/etchplan-ingest/etchplan_ingest/desktop_capture.py)) lowers them
into `desktop_action` traces, the miner recognizes the two recurring workflows (`notes_create`,
`finder_new_folder`) across the varied content, and one is compiled into
[`captured_notes_create.plan.json`](captured_notes_create.plan.json), a normal ExecutionPlan that replays
behind the safety screen and the approval gate. All of it is reproducible without a Mac (the recordings
are authored in the recorder's format); only the live recorder needs one.

## Run it (and live computer-use testing)

The `etch desktop` command exposes the path:

```bash
etch desktop run actions.json              # compile + safety-validate (no execution)
etch desktop run actions.json --execute    # run it live via osascript (controls this Mac)
etch desktop check                         # validate a built-in read-only probe
etch desktop check --execute               # run the read-only probe live (lists running processes)
```

`actions.json` is a list of `{"op": ..., "app": ..., "args": {...}}`. `--execute` runs the compiled
AppleScript through `osascript`, which controls the machine, so it is opt-in and gated; approval-gated
verbs (delete, quit, shutdown) still need `--approve-mutations`.

Live control needs macOS permission. The app running `etch` (your terminal, IDE, or agent) must hold
Accessibility/Automation permission: System Settings > Privacy & Security > Accessibility (and Automation).
`etch desktop check --execute` is the safe way to confirm it: it issues one read-only query that mutates
nothing and returns the running-process list on success, or a permission error telling you to grant access.
That is the "make the call" step. Once it succeeds, a live GUI routine can be run with
`etch desktop run actions.json --execute`.

## Capture and replay (the full loop)

Record real GUI sessions, mine the recurring ones, and replay a compiled routine behind the trust loop:

```bash
etch desktop capture --seconds 30                     # record a live macOS session (needs the desktop extra)
etch import desktop-capture ~/.etchplan/desktop_capture.jsonl --db .etchplan.sqlite
etch mine patterns --db .etchplan.sqlite --min-support 2   # find the recurring desktop workflows
etch desktop compile-plan actions.json --name notes_create --out notes.plan.json
etch run notes.plan.json --input <(echo '{}') \
  --registry etchplan_actions.desktop_registry:desktop_registry            # validate-only (no control)
etch plans approve notes.plan.json --min-matches 5 --max-mismatch-rate 0.1 # promote when evidence clears
etch run notes.plan.json --input <(echo '{}') --require-approval \
  --registry etchplan_actions.desktop_registry:desktop_registry_live       # live, approved, gated
```

The live recorder (`etch desktop capture`) needs PyObjC and Accessibility permission: `uv pip install
'etchplan[desktop]'`, then grant access (confirm with `etch desktop check --execute`). Everything after
the capture step is pure Python and runs anywhere. `compile-plan` wraps the routine as an ordinary
ExecutionPlan (one `desktop.execute` node behind a `mutation_gate`), so live replay rides the same
trust surface as plan execution: shadow, `etch plans approve`, canary, drift kill-switch, and the
append-only audit. `desktop_registry` validates only; `desktop_registry_live` is the explicit opt-in
that actually controls the Mac, still behind the safety screen and the approval gate.

This is the macOS desktop substrate. The same loop covers agent computer-use, which is the cleaner
source: an agent issues semantic actions, so capture is a hook on its tool calls instead of an event
tap (`etch import agent-computer-use --adapter <claude-in-chrome|computer-tool>`), with zero pixel
fallback for semantic browser calls. Browser routines replay through `etch browser compile-plan` and the
Playwright-backed `browser_registry` (locating elements by role/name, not coordinates). See
[docs/cli.md](../../docs/cli.md) and [docs/architecture.md](../../docs/architecture.md).

## Execution is gated by design

The 24 GUI workflows are compiled and validated only, never executed here: live desktop execution
would control your machine, so it is opt-in (`execute_applescript(..., dry_run=False)`, behind the
approval gate). The single `system_readonly` workflow is executed because it only reads machine info (no
app control, no Accessibility), which is why it can demonstrate that the path runs `osascript` for real.

## Regenerate

```bash
uv run python examples/desktop_traces/generate.py examples/desktop_traces
```

This writes `corpus.json`, `sample_notes_create.applescript`, `capture_sample.jsonl` (the recorded
sessions), and `captured_notes_create.plan.json` (the compiled trust-loop plan). The compiled AppleScript
is deterministic from the action list; `system_readonly`'s output reflects the machine it runs on.

## Scope

This is a preview of the macOS computer-use segment, not a v1 surface. The full loop now exists
and is exercised: a desktop *capture* adapter records real GUI sessions into `desktop_action` traces
(binding clicks to accessibility-element names, not pixels), those traces mine and compile like any other
capture, and a compiled routine replays through the same trust loop as plan execution (shadow, approve,
canary, drift, audit, mutation gate). The `captured` corpus runs that loop on recorded sessions without a
Mac.

What still carries preview caveats: the live recorder needs a Mac with PyObjC and Accessibility
permission, so it is not exercised in CI (the authored recordings stand in); shadow-mode A/B is weaker
for irreversible GUI actions than for pure functions, so the trust value here leans on approve + canary +
audit + the osascript screen, not output comparison; and the authored GUI corpus above
(`gui_workflows`) is still compiled and validated only, never executed.
