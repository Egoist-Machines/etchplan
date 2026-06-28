# SPDX-License-Identifier: Apache-2.0
"""Tests for ingesting HuggingFace agent-trajectory datasets into normalized traces."""

from __future__ import annotations

import json

from etchplan_ingest.hf_agent_traces import _cmd_token, convert_sharegpt_rows, convert_swe_agent_rows, extract_action


def test_extract_action_reads_last_fenced_command() -> None:
    """The tool token is the first word of the agent turn's last fenced block (path-stripped)."""
    assert extract_action("Let's look.\n```\nopen sqlfluff/core.py\n```") == "open"
    assert extract_action("Run tests.\n```bash\n/usr/bin/python -m pytest\n```") == "python"
    assert extract_action("just discussion, no command") is None
    assert extract_action("") is None


def test_convert_swe_agent_row_to_trace() -> None:
    """A SWE-agent row becomes one trace whose events are the agent's command sequence."""
    row = {
        "instance_id": "sqlfluff__sqlfluff-1",
        "exit_status": "submitted (exit_cost)",
        "trajectory": [
            {"role": "system", "text": "SETTING: autonomous programmer..."},
            {"role": "user", "text": "Fix the bug in core.py"},
            {"role": "ai", "text": "First, open the file.\n```\nopen src/core.py\n```"},
            {"role": "user", "text": "<file contents>"},
            {"role": "ai", "text": "Now edit it.\n```\nedit 10:12\nfixed\nend_of_edit\n```"},
            {"role": "ai", "text": "Run the tests.\n```\npython -m pytest\n```"},
            {"role": "ai", "text": "Submit.\n```\nsubmit\n```"},
        ],
    }
    traces = convert_swe_agent_rows([row])
    assert len(traces) == 1
    trace = traces[0]
    assert trace.app_id == "swe_agent" and trace.workflow_hint == "swe_agent_swebench"
    assert trace.trace_id == "hf_swe_sqlfluff__sqlfluff-1_0"  # instance_id + row index suffix
    assert [event.name for event in trace.events] == ["open", "edit", "python", "submit"]
    assert trace.outcome.label == "submitted_unverified"  # exit_status is not a solve oracle
    by_name = {event.name: event for event in trace.events}
    assert by_name["edit"].tool.mutability.value == "reversible_write"
    assert by_name["python"].tool.mutability.value == "external_side_effect"


def test_action_less_rows_are_skipped() -> None:
    """A trajectory with no fenced commands yields no trace."""
    row = {"instance_id": "x", "exit_status": "error", "trajectory": [{"role": "ai", "text": "I give up."}]}
    assert convert_swe_agent_rows([row]) == []


def test_repeated_instance_id_yields_distinct_trace_ids() -> None:
    """Public datasets reuse instance_id across rollouts, so trace ids must stay row-unique (no collision)."""
    row = {
        "instance_id": "dup__instance-1",
        "exit_status": "submitted",
        "trajectory": [{"role": "ai", "text": "Open it.\n```\nopen src/core.py\n```"}],
    }
    traces = convert_swe_agent_rows([dict(row), dict(row), dict(row)])
    assert len(traces) == 3
    ids = [trace.trace_id for trace in traces]
    assert ids == ["hf_swe_dup__instance-1_0", "hf_swe_dup__instance-1_1", "hf_swe_dup__instance-1_2"]
    assert len(set(ids)) == 3  # the bug: instance_id-only ids collapsed three rollouts to one id


def test_cmd_token_unwraps_bash_wrapper() -> None:
    """The meaningful tool token is extracted from a bash -lc wrapper."""
    assert _cmd_token("bash -lc 'cat foo.py'") == "cat"
    assert _cmd_token("python3 test.py") == "python3"
    assert _cmd_token("/usr/bin/git commit -m x") == "git"


def test_convert_sharegpt_terminal_bench_row() -> None:
    """ShareGPT/terminal-bench rows (JSON commands per assistant turn) become one trace."""
    row = {
        "run_id": "r1",
        "conversations": [
            {"role": "user", "content": "do the task"},
            {"role": "assistant", "content": json.dumps({"analysis": "x", "commands": [{"keystrokes": "bash -lc 'cat foo.py'"}, {"keystrokes": "python3 test.py"}], "task_complete": False})},
            {"role": "assistant", "content": json.dumps({"commands": [{"keystrokes": "git commit -m x"}], "task_complete": True})},
        ],
    }
    traces = convert_sharegpt_rows([row])
    assert len(traces) == 1
    trace = traces[0]
    assert [event.name for event in trace.events] == ["cat", "python3", "git"]
    assert trace.outcome.label == "task_complete_unverified"
    by_name = {event.name: event for event in trace.events}
    assert by_name["cat"].tool.mutability.value == "read_only"
    assert by_name["python3"].tool.mutability.value == "external_side_effect"
