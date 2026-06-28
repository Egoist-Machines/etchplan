# SPDX-License-Identifier: Apache-2.0
"""Parameter-flow analysis and invariant learning over aligned pattern occurrences.

Given a mined step sequence and its aligned occurrences across supporting
traces, this module derives:

- argument bindings: where each step argument comes from (constant, the user
  message, an ambient run input, or an earlier step's output field), verified
  across every supporting trace rather than guessed from one example;
- slot bindings: the data-flow source for each slot token (``{{order_id_1}}``)
  appearing inside composite argument strings;
- learned guards: per-step output invariants that separate traces which
  completed the pattern from traces which diverged after reaching the step
  (boolean values, numeric bounds, categorical safe sets).

Limitation: with little value diversity in the supporting traces, per-trace
equality cannot distinguish real data flow from coincidence (e.g. every order
costing the same amount). Bindings are observational claims about the mined
traces, and the compiled plan's guards plus fallback bear the residual risk.
"""

from __future__ import annotations

import json
import re
from typing import Any

from etchplan_core.schemas.trace import Event, Trace

SLOT_TOKEN_RE = re.compile(r"\{\{([a-z][a-z0-9_]*?)_(\d+)\}\}")

Occurrence = tuple[Trace, list[Event], list[int]]


def normalize_slots(value: Any) -> Any:
    """Replace per-trace slot tokens with slot-name placeholders for comparison."""
    if isinstance(value, str):
        return SLOT_TOKEN_RE.sub(lambda match: f"<{match.group(1)}>", value)
    return value


def slot_names(value: Any) -> list[str]:
    """Return slot names referenced by a string value, in order of appearance."""
    if not isinstance(value, str):
        return []
    return [match.group(1) for match in SLOT_TOKEN_RE.finditer(value)]


def scalar_paths(payload: Any, prefix: str = "") -> dict[str, Any]:
    """Flatten nested dictionaries into dotted-path -> scalar mappings (lists skipped)."""
    paths: dict[str, Any] = {}
    if not isinstance(payload, dict):
        return paths
    for key, value in payload.items():
        path = f"{prefix}.{key}" if prefix else key
        if isinstance(value, dict):
            paths.update(scalar_paths(value, path))
        elif not isinstance(value, list):
            paths[path] = value
    return paths


def analyze_flows(occurrences: list[Occurrence]) -> dict[str, Any]:
    """Derive arg bindings and slot bindings for each step of an aligned pattern.

    Returns ``{"step_bindings": {position: {arg: binding}}, "slot_bindings":
    {slot_name: binding}, "unbound_args": [...], "flow_evidence": {position:
    {arg: distinct_source_value_count}}}`` where bindings are strings:
    ``const:<json>``, ``input:message``, ``extract:<slot>``, ``ambient:<slot>``,
    or ``flow:<step_index>:<output_path>`` (step index is 0-based within the
    pattern; the path never embeds the step name because names contain dots).

    ``flow_evidence`` records, for each scalar ``flow:`` binding, how many DISTINCT
    source values it took across the supporting occurrences. A count of 1 means the
    flow's value never varied, observationally indistinguishable from a ``const:``
    (the residual-coincidence case noted above); a count > 1 is a genuine data flow.
    Keys are stringified so the dict survives JSON/SQLite round-trips unchanged.
    """
    if not occurrences:
        return {"step_bindings": {}, "slot_bindings": {}, "unbound_args": [], "flow_evidence": {}}
    _, exemplar_events, exemplar_indices = occurrences[0]
    step_bindings: dict[int, dict[str, str]] = {}
    slot_bindings: dict[str, str] = {}
    flow_evidence: dict[str, dict[str, int]] = {}
    unbound: list[str] = []
    for step, exemplar_index in enumerate(exemplar_indices):
        exemplar_args = exemplar_events[exemplar_index].input.redacted
        bindings: dict[str, str] = {}
        for key, exemplar_value in exemplar_args.items():
            binding, distinct = _bind_argument(step, key, exemplar_value, occurrences, slot_bindings)
            if binding is None:
                unbound.append(f"step{step + 1}.{key}")
            else:
                bindings[key] = binding
                if distinct is not None:
                    flow_evidence.setdefault(str(step), {})[key] = distinct
        step_bindings[step] = bindings
    return {"step_bindings": step_bindings, "slot_bindings": slot_bindings, "unbound_args": unbound, "flow_evidence": flow_evidence}


def _distinct_count(values: list[Any]) -> int:
    """Number of distinct (slot-normalized) values across occurrences."""
    return len({json.dumps(normalize_slots(value), sort_keys=True, default=str) for value in values})


def _is_parameter_shaped(values: list[Any]) -> bool:
    """True when a varying, source-less argument looks like a caller-supplied PARAMETER, not free text.

    A single-token value, a number, or a short string with no internal whitespace (an id, code, name,
    slug, path, coordinate), is something the caller can supply, so the routine should take it as an
    ``ambient`` input rather than refuse. Multi-token / long / multi-line strings (shell commands, code
    edits, prose) are free-text churn that genuinely can't be parameterized, so they stay unbound.
    """
    for value in values:
        if isinstance(value, bool) or isinstance(value, (int, float)):
            continue
        if isinstance(value, str) and value and len(value) <= 64 and not any(char.isspace() for char in value):
            continue
        return False
    return True


def _flow_diversity(values: list[Any]) -> int:
    """A flow's value diversity across occurrences, used to tell a genuine flow from an observed constant.

    A SLOTTED value is a parameterized identifier, redaction stabilizes its token, but it varies per
    instance by construction, so it counts as varying (>= 2) regardless of token stability. Otherwise
    the count is the distinct concrete values seen; 1 means the flow's value never varied (a non-slot
    constant the binder bound as a flow only because it happened to equal a prior output)."""
    if any(isinstance(value, str) and slot_names(value) for value in values):
        return max(2, _distinct_count(values))
    return _distinct_count(values)


def _bind_argument(
    step: int,
    key: str,
    exemplar_value: Any,
    occurrences: list[Occurrence],
    slot_bindings: dict[str, str],
) -> tuple[str | None, int | None]:
    """Bind one argument key, verifying the candidate source across all occurrences.

    Returns ``(binding, flow_distinctness)`` where ``flow_distinctness`` is the count of distinct
    source values across occurrences when the binding is a scalar data flow, else None. A scalar
    flow whose value is constant across every occurrence (distinctness 1) cannot be distinguished
    from a constant by equality alone, see this module's docstring.
    """
    values = []
    for _trace, events, indices in occurrences:
        payload = events[indices[step]].input.redacted
        if key not in payload:
            return None, None
        values.append(payload[key])
    normalized = [normalize_slots(value) for value in values]
    if not all(value == normalized[0] for value in normalized):
        flow = _flow_source_for_scalar(step, values, occurrences)
        if flow is not None:
            return flow, _flow_diversity(values)
        # No prior-output source: a single-token caller value is a parameter (ambient), free text isn't.
        if _is_parameter_shaped(values):
            return f"ambient:{key}", None
        return None, None
    names = slot_names(values[0]) if isinstance(values[0], str) else []
    if not names:
        flow = _flow_source_for_scalar(step, values, occurrences)
        if flow is not None:
            return flow, _flow_diversity(values)
        return f"const:{json.dumps(values[0])}", None
    # Prefer verified whole-value data flow (e.g. a note equal to an earlier
    # draft message) before decomposing the string into slot tokens.
    flow = _flow_source_for_scalar(step, values, occurrences)
    if flow is not None:
        return flow, _flow_diversity(values)
    message_binding = _whole_message_binding(step, values, occurrences)
    if message_binding is not None:
        return message_binding, None
    resolved = True
    for name in names:
        source = _slot_source(name, step, occurrences)
        if source is None:
            resolved = False
            continue
        slot_bindings.setdefault(name, source)
    if not resolved:
        return None, None
    if isinstance(values[0], str) and SLOT_TOKEN_RE.fullmatch(values[0].strip()):
        return slot_bindings[names[0]], None
    return "template", None


def _whole_message_binding(step: int, values: list[Any], occurrences: list[Occurrence]) -> str | None:
    """Detect an argument that is exactly the user's message text in every trace."""
    for value, (_trace, events, indices) in zip(values, occurrences, strict=False):
        message = _user_message_payload(events, indices[step])
        if message is None or value not in message.values():
            return None
    return "input:message"


def _user_message_payload(events: list[Event], before_index: int) -> dict[str, Any] | None:
    """Return the input payload of the user message preceding an event index."""
    for event in events[:before_index + 1]:
        if event.kind.value == "user_message":
            return event.input.redacted
    return None


def _slot_source(name: str, step: int, occurrences: list[Occurrence]) -> str | None:
    """Locate where a slot token is produced, verified across all occurrences."""
    sources = []
    for _trace, events, indices in occurrences:
        sources.append(_slot_source_in_trace(name, events, indices, step))
    if any(source is None for source in sources):
        return None
    if all(source == sources[0] for source in sources):
        return sources[0]
    return None


def _slot_source_in_trace(name: str, events: list[Event], indices: list[int], step: int) -> str | None:
    """Find the source of a slot token within one trace occurrence."""
    target_index = indices[step]
    token_re = re.compile(r"\{\{" + re.escape(name) + r"_\d+\}\}")

    def contains_token(payload: Any) -> bool:
        return bool(token_re.search(json.dumps(payload, sort_keys=True, default=str)))

    message = _user_message_payload(events, target_index)
    if message is not None and contains_token(message):
        return f"extract:{name}"
    for prior_step in range(step - 1, -1, -1):
        prior_event = events[indices[prior_step]]
        paths = scalar_paths(prior_event.output.redacted)
        for path, value in sorted(paths.items()):
            # The path value must BE the token, not merely contain it, so that
            # substituting the binding into a composite string is value-preserving.
            if isinstance(value, str) and token_re.fullmatch(value.strip()):
                return f"flow:{prior_step}:{path}"
    return f"ambient:{name}"


def _flow_source_for_scalar(step: int, values: list[Any], occurrences: list[Occurrence]) -> str | None:
    """Find an earlier step output field equal to this argument in every trace."""
    if any(isinstance(value, (dict, list)) for value in values):
        return None
    _, exemplar_events, exemplar_indices = occurrences[0]
    for prior_step in range(step - 1, -1, -1):
        exemplar_paths = scalar_paths(exemplar_events[exemplar_indices[prior_step]].output.redacted)
        for path in sorted(exemplar_paths):
            matched = True
            for value, (_trace, events, indices) in zip(values, occurrences, strict=False):
                prior_output = scalar_paths(events[indices[prior_step]].output.redacted)
                if prior_output.get(path) != value:
                    matched = False
                    break
            if matched:
                return f"flow:{prior_step}:{path}"
    return None


def learn_guards(
    occurrences: list[Occurrence],
    divergences: list[Occurrence],
) -> list[dict[str, Any]]:
    """Learn per-step output invariants separating completed from diverged traces.

    ``divergences`` holds partial occurrences: traces whose alignment matched a
    prefix of the pattern but not all steps. A guard is only learned when a
    field value observed on the completed side is never contradicted there and
    at least one diverging trace shows a value outside the completed range,     i.e. the field demonstrably discriminates in the mined data.
    """
    if not occurrences:
        return []
    guards: list[dict[str, Any]] = []
    _, exemplar_events, exemplar_indices = occurrences[0]
    for step, exemplar_index in enumerate(exemplar_indices):
        exemplar_output = scalar_paths(exemplar_events[exemplar_index].output.redacted)
        reason_field = "reason" if "reason" in exemplar_output else None
        for path in sorted(exemplar_output):
            proceed = _values_at(occurrences, step, path)
            diverge = _values_at([d for d in divergences if len(d[2]) > step], step, path)
            guard = _learn_field_guard(step, exemplar_events[exemplar_index].name, path, proceed, diverge, reason_field)
            if guard is not None:
                guards.append(guard)
    return guards


def _values_at(occurrences: list[Occurrence], step: int, path: str) -> list[Any]:
    """Collect normalized values of one output field across occurrences at a step."""
    values = []
    for _trace, events, indices in occurrences:
        if len(indices) <= step:
            continue
        paths = scalar_paths(events[indices[step]].output.redacted)
        if path in paths:
            values.append(normalize_slots(paths[path]))
    return values


def _learn_field_guard(
    step: int,
    step_name: str,
    path: str,
    proceed: list[Any],
    diverge: list[Any],
    reason_field: str | None,
) -> dict[str, Any] | None:
    """Learn one guard for a field from proceed/diverge value sets, if it discriminates."""
    if not proceed or not diverge:
        return None
    base = {"step_position": step + 1, "step_name": step_name, "field": path}
    if reason_field is not None and path != reason_field:
        base["reason_field"] = reason_field
    proceed_set = {json.dumps(value, sort_keys=True) for value in proceed}
    if all(isinstance(value, bool) for value in proceed):
        if len(proceed_set) == 1 and any(isinstance(v, bool) and v != proceed[0] for v in diverge):
            return {**base, "kind": "bool", "expected": proceed[0]}
        return None
    if all(isinstance(value, (int, float)) and not isinstance(value, bool) for value in proceed):
        numeric_diverge = [v for v in diverge if isinstance(v, (int, float)) and not isinstance(v, bool)]
        below = [v for v in numeric_diverge if v < min(proceed)]
        above = [v for v in numeric_diverge if v > max(proceed)]
        if below:
            return {**base, "kind": "min_threshold", "threshold": round((max(below) + min(proceed)) / 2, 4)}
        if above:
            return {**base, "kind": "max_threshold", "threshold": round((min(above) + max(proceed)) / 2, 4)}
        return None
    if all(isinstance(value, str) for value in proceed):
        safe = sorted({str(value) for value in proceed})
        if any(isinstance(v, str) and v not in safe for v in diverge):
            return {**base, "kind": "categorical", "safe_values": safe}
    return None
