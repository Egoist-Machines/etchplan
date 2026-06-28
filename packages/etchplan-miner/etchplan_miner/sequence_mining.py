# SPDX-License-Identifier: Apache-2.0
"""Frequent subsequence mining with gap tolerance, flow analysis, and invariant learning.

Candidates are contiguous fingerprint windows drawn from every offset of every
trace (not just prefixes); support counts traces that contain the window as a
subsequence with a bounded gap, so optional intervening steps do not break a
match. Patterns that survive the support threshold are pruned to maximal ones,
then annotated with argument bindings, slot bindings, and learned guards via
etchplan_miner.flows so the compiler can synthesize executable plans from them.
"""

from __future__ import annotations

from collections import defaultdict

from etchplan_core.ids import stable_id
from etchplan_core.schemas.common import EventKind, Status
from etchplan_core.schemas.pattern import Pattern, PatternStep
from etchplan_core.schemas.trace import Event, Trace

from etchplan_miner.fingerprints import fingerprint_trace
from etchplan_miner.flows import Occurrence, analyze_flows, learn_guards

MAX_CANDIDATES_PER_GROUP = 20000


def mine_patterns(traces: list[Trace], min_support: int = 2, max_length: int = 12, max_gap: int = 2) -> list[Pattern]:
    """Mine frequent gap-tolerant subsequences from traces and rank by opportunity."""
    prepared = [fingerprint_trace(trace) for trace in traces]
    groups: dict[str, list[Trace]] = defaultdict(list)
    for trace in prepared:
        groups[trace.workflow_hint].append(trace)
    patterns: list[Pattern] = []
    for group in groups.values():
        patterns.extend(_mine_group(group, min_support=min_support, max_length=max_length, max_gap=max_gap))
    return sorted(patterns, key=lambda pattern: (pattern.opportunity_score, pattern.support, len(pattern.steps)), reverse=True)


def _mine_group(traces: list[Trace], min_support: int, max_length: int, max_gap: int) -> list[Pattern]:
    """Mine one workflow-hint group of traces."""
    sequences = [(trace, relevant_events(trace)) for trace in traces]
    fingerprints = [[event.compiler.fingerprint or "" for event in events] for _, events in sequences]
    # Inverted index (fingerprint -> trace indexes) prunes candidates cheaply
    # before the per-trace alignment pass, which matters at benchmark scale.
    fingerprint_traces: dict[str, set[int]] = defaultdict(set)
    for index, trace_fps in enumerate(fingerprints):
        for fingerprint in trace_fps:
            fingerprint_traces[fingerprint].add(index)
    candidates = _candidate_windows(fingerprints, max_length)
    survivors: list[tuple[tuple[str, ...], list[Occurrence], list[Occurrence]]] = []
    for candidate in candidates:
        containing = set.intersection(*(fingerprint_traces[fp] for fp in set(candidate)))
        if len(containing) < min_support:
            continue
        prefix_candidates = fingerprint_traces[candidate[0]] & fingerprint_traces[candidate[1]]
        full: list[Occurrence] = []
        partial: list[Occurrence] = []
        for index in sorted(containing | prefix_candidates):
            trace, events = sequences[index]
            matched = align_subsequence(candidate, fingerprints[index], max_gap)
            if len(matched) == len(candidate):
                full.append((trace, events, matched))
            elif len(matched) >= 2:
                partial.append((trace, events, matched))
        if len(full) >= min_support:
            survivors.append((candidate, full, partial))
    survivors = _prune_non_maximal(survivors)
    return [build_pattern(candidate, full, partial) for candidate, full, partial in survivors]


def _candidate_windows(fingerprints: list[list[str]], max_length: int) -> list[tuple[str, ...]]:
    """Collect distinct contiguous windows of length >= 2 from every trace offset."""
    candidates: set[tuple[str, ...]] = set()
    for sequence in fingerprints:
        for start in range(len(sequence)):
            for length in range(2, min(max_length, len(sequence) - start) + 1):
                candidates.add(tuple(sequence[start : start + length]))
        if len(candidates) > MAX_CANDIDATES_PER_GROUP:
            # Degenerate diversity: fall back to prefix windows only to bound work.
            candidates = {
                tuple(seq[:length])
                for seq in fingerprints
                for length in range(2, min(max_length, len(seq)) + 1)
            }
            break
    return sorted(candidates)


def align_subsequence(pattern: tuple[str, ...], sequence: list[str], max_gap: int) -> list[int]:
    """Greedy leftmost embedding of pattern into sequence with bounded inter-step gaps.

    Returns matched indices for the longest embeddable prefix of the pattern.
    The first step may start anywhere; subsequent steps must appear within
    ``max_gap`` skipped events of the previous match.
    """
    indices: list[int] = []
    position = 0
    for fingerprint in pattern:
        end = len(sequence) if not indices else min(len(sequence), position + max_gap + 1)
        found = next((i for i in range(position, end) if sequence[i] == fingerprint), None)
        if found is None:
            break
        indices.append(found)
        position = found + 1
    return indices


def _prune_non_maximal(
    survivors: list[tuple[tuple[str, ...], list[Occurrence], list[Occurrence]]],
) -> list[tuple[tuple[str, ...], list[Occurrence], list[Occurrence]]]:
    """Drop patterns subsumed by a longer pattern with the same supporting traces."""
    survivors = sorted(survivors, key=lambda item: len(item[0]), reverse=True)
    kept: list[tuple[tuple[str, ...], list[Occurrence], list[Occurrence]]] = []
    kept_keys: list[tuple[tuple[str, ...], frozenset[str]]] = []
    for candidate, full, partial in survivors:
        support_ids = frozenset(trace.trace_id for trace, _, _ in full)
        subsumed = any(
            support_ids == kept_ids and _is_subsequence(candidate, kept_candidate)
            for kept_candidate, kept_ids in kept_keys
        )
        if not subsumed:
            kept.append((candidate, full, partial))
            kept_keys.append((candidate, support_ids))
    return kept


def _is_subsequence(short: tuple[str, ...], long: tuple[str, ...]) -> bool:
    """Return True when ``short`` embeds into ``long`` preserving order."""
    iterator = iter(long)
    return all(any(item == other for other in iterator) for item in short)


def relevant_events(trace: Trace) -> list[Event]:
    """Return workflow-defining events while excluding session wrappers."""
    excluded = {EventKind.SESSION_START, EventKind.SESSION_END}
    return [event for event in trace.events if event.kind not in excluded]


def build_pattern(prefix: tuple[str, ...], full: list[Occurrence], partial: list[Occurrence]) -> Pattern:
    """Build a Pattern with support, metrics, bindings, learned guards, and branch hints."""
    traces = [trace for trace, _, _ in full]
    _, exemplar_events, exemplar_indices = full[0]
    events = [exemplar_events[index] for index in exemplar_indices]
    total = float(len(traces))
    success = sum(1 for trace in traces if trace.status == Status.SUCCESS and trace.outcome.score >= 0.9)
    avg_cost = sum(trace.cost.usd for trace in traces) / total
    avg_latency = sum(trace.cost.latency_ms for trace in traces) / total
    avg_tool_calls = sum(trace.cost.tool_calls for trace in traces) / total
    avg_llm_calls = sum(trace.cost.llm_calls for trace in traces) / total
    flows = analyze_flows(full)
    steps = [
        PatternStep(
            position=index,
            fingerprint=fingerprint,
            event_kind=event.kind.value,
            name=event.name,
            canonical_action=event.compiler.canonical_action or event.name,
            is_mutating=event.compiler.is_mutating,
            mutability=event.tool.mutability.value if event.tool is not None else None,
            mode=event.metadata.get("mode"),
            idempotency_supported=event.tool.idempotency_supported if event.tool is not None else False,
            args_template=dict(event.input.redacted),
            arg_bindings=flows["step_bindings"].get(index - 1, {}),
        )
        for index, (fingerprint, event) in enumerate(zip(prefix, events, strict=False), start=1)
    ]
    mutating_steps = [step.name for step in steps if step.is_mutating]
    opportunity = (avg_cost * 100.0) + (avg_latency / 1000.0) + avg_llm_calls + avg_tool_calls + len(mutating_steps)
    return Pattern(
        pattern_id=stable_id("pattern", {"prefix": prefix, "workflow": traces[0].workflow_hint}),
        workflow_hint=traces[0].workflow_hint,
        steps=steps,
        support=len(traces),
        trace_ids=[trace.trace_id for trace in traces],
        success_rate=success / total,
        avg_cost_usd=round(avg_cost, 6),
        avg_latency_ms=round(avg_latency, 2),
        avg_tool_calls=round(avg_tool_calls, 2),
        avg_llm_calls=round(avg_llm_calls, 2),
        mutating_steps=mutating_steps,
        branch_hints=infer_branch_hints(traces, partial, steps),
        opportunity_score=round(opportunity, 4),
        metadata={
            "sequence_length": len(prefix),
            "slot_bindings": flows["slot_bindings"],
            "unbound_args": flows["unbound_args"],
            "flow_evidence": flows["flow_evidence"],
            "learned_guards": learn_guards(full, partial),
            "diverging_trace_count": len(partial),
        },
    )


def infer_branch_hints(traces: list[Trace], partial: list[Occurrence], steps: list[PatternStep]) -> list[str]:
    """Infer branch hints from outcomes plus where diverging traces stop matching."""
    hints: set[str] = set()
    for trace in traces:
        if trace.outcome.human_escalated:
            hints.add("human_escalation")
        if trace.status == Status.FALLBACK:
            hints.add("fallback_seen")
        if any(event.name == "policy_ineligible" for event in trace.events):
            hints.add("policy_ineligible")
    for _, _, matched in partial:
        if len(matched) < len(steps):
            hints.add(f"diverges_before:{steps[len(matched)].name}")
    return sorted(hints)
