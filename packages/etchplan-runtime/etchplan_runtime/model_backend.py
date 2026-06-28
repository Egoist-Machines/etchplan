# SPDX-License-Identifier: Apache-2.0
"""Model backends for partial-LLM plan nodes (extraction / classification / generation).

Compiled plans invoke an LLM only at "partial" nodes, schema-constrained
extraction of task parameters from a natural-language instruction, closed-enum
classification, or bounded generation, while the rest of the plan executes
deterministically. This mirrors the partial-node approach in arXiv:2605.21470
and is what lets one compiled workflow handle NL task variation.

``StubModelBackend`` is deterministic (tests / local sandbox). ``OpenAIModelBackend``
is the real, schema-constrained implementation used in Modal jobs.
"""

from __future__ import annotations

import re
from typing import Any, Protocol

SLOT_PATTERNS = {
    "customer_id": re.compile(r"\bcust_[A-Za-z0-9_-]+\b"),
    "order_id": re.compile(r"\bord_[A-Za-z0-9_-]+\b"),
    "refund_id": re.compile(r"\brf_[A-Za-z0-9_-]+\b"),
    "task_id": re.compile(r"\b(?:task|wa|app|tau)_[A-Za-z0-9_-]+\b"),
}


def _normalize_generated_node(node: dict[str, Any]) -> dict[str, Any]:
    """Coerce a generated node into the PlanNode shape (defensive guard normalization).

    LLMs commonly emit guards as bare expression strings; coerce each into the
    canonical ``{"assert": <expr>, "on_fail": "fallback_original_agent"}`` dict so
    a format quirk does not masquerade as a planning failure. Real validation
    (catalog, schema, invariants) still runs afterward.
    """
    if not isinstance(node, dict):
        return node
    guards = node.get("guards")
    if isinstance(guards, list):
        coerced = []
        for guard in guards:
            if isinstance(guard, str):
                coerced.append({"assert": guard, "on_fail": "fallback_original_agent"})
            elif isinstance(guard, dict):
                guard.setdefault("on_fail", "fallback_original_agent")
                coerced.append(guard)
        node["guards"] = coerced
    # Recurse into control.foreach bodies so loop-body guard quirks are normalized too.
    body = node.get("body")
    if isinstance(body, list):
        node["body"] = [_normalize_generated_node(sub) for sub in body]
    return node


class ModelBackend(Protocol):
    """Backend used by the VM for model.extract / model.classifier / model.generate nodes."""

    def extract(self, text: str, schema: dict[str, Any]) -> dict[str, Any]:
        """Extract the schema's fields from text; return them plus confidence and reason."""

    def classify(self, text: str, labels: list[str]) -> dict[str, Any]:
        """Classify text into one of labels; return label, confidence, reason."""

    def generate(self, prompt: str) -> dict[str, Any]:
        """Produce bounded text output for a prompt."""

    def generate_plan(self, instruction: str, catalog: Any) -> dict[str, Any] | None:
        """Generate an ExecutionPlan-shaped dict for one task over a tool catalog, or None."""


class StubModelBackend:
    """Deterministic backend: regex extraction + keyword classification, no network.

    Confidence on extraction is the fraction of requested fields found, so a
    missing parameter yields low confidence and the plan's confidence guard
    routes to fallback, exercising the partial-node failure path in tests.
    """

    def extract(self, text: str, schema: dict[str, Any]) -> dict[str, Any]:
        """Regex-extract requested fields; confidence = fraction found."""
        fields = list(schema.get("fields", []))
        result: dict[str, Any] = {}
        found = 0
        for field in fields:
            pattern = SLOT_PATTERNS.get(field)
            match = pattern.search(text or "") if pattern else None
            value = match.group(0) if match else None
            result[field] = value
            if value is not None:
                found += 1
        result["confidence"] = round(found / len(fields), 4) if fields else 1.0
        result["reason"] = "regex_extraction" if found == len(fields) else "missing_fields"
        return result

    def classify(self, text: str, labels: list[str]) -> dict[str, Any]:
        """Return the first label whose token appears in text, else low confidence."""
        lowered = (text or "").lower()
        for label in labels:
            if label.split("_")[0] in lowered:
                return {"label": label, "confidence": 0.93, "reason": f"matched {label}"}
        return {"label": labels[0] if labels else "unknown", "confidence": 0.4, "reason": "no token match"}

    def generate(self, prompt: str) -> dict[str, Any]:
        """Echo the prompt as bounded text (deterministic stand-in)."""
        return {"text": (prompt or "")[:240]}

    def generate_plan(self, instruction: str, catalog: Any) -> dict[str, Any] | None:
        """The deterministic stub does not synthesize plans; callers pass a domain generator."""
        del instruction, catalog
        return None


class OpenAIModelBackend:
    """Schema-constrained OpenAI backend for real runs (used inside Modal jobs).

    Sends only the provided text (callers pass redacted inputs). Omits
    temperature for gpt-5 family models, which reject non-default temperature.
    """

    def __init__(self, model: str = "gpt-5.5-2026-04-23", client: Any | None = None) -> None:
        """Bind a model id and optional preconstructed OpenAI client."""
        self.model = model
        if client is None:
            from openai import OpenAI

            client = OpenAI()
        self.client = client
        # Accumulated token usage across all calls, for measured cost reporting.
        self.usage = {"prompt_tokens": 0, "completion_tokens": 0, "cached_tokens": 0, "calls": 0}

    def _track(self, usage: Any) -> None:
        """Accumulate token usage from one completion response."""
        if usage is None:
            return
        details = getattr(usage, "prompt_tokens_details", None)
        self.usage["prompt_tokens"] += int(getattr(usage, "prompt_tokens", 0) or 0)
        self.usage["completion_tokens"] += int(getattr(usage, "completion_tokens", 0) or 0)
        self.usage["cached_tokens"] += int(getattr(details, "cached_tokens", 0) or 0) if details is not None else 0
        self.usage["calls"] += 1

    def _create(self, system: str, user: str, response_schema: dict[str, Any]) -> dict[str, Any]:
        """Run one schema-constrained chat completion and parse the JSON object."""
        import json

        kwargs: dict[str, Any] = {} if self.model.startswith("gpt-5") else {"temperature": 0}
        response = self.client.chat.completions.create(
            model=self.model,
            messages=[{"role": "system", "content": system}, {"role": "user", "content": user}],
            response_format={"type": "json_schema", "json_schema": {"name": "etchplan_partial_node", "schema": response_schema, "strict": True}},
            timeout=120,
            **kwargs,
        )
        self._track(response.usage)
        return json.loads(response.choices[0].message.content or "{}")

    def extract(self, text: str, schema: dict[str, Any]) -> dict[str, Any]:
        """Extract requested fields via a strict JSON schema with confidence + reason."""
        fields = list(schema.get("fields", []))
        properties = {field: {"type": ["string", "null"]} for field in fields}
        properties["confidence"] = {"type": "number"}
        properties["reason"] = {"type": "string"}
        response_schema = {"type": "object", "properties": properties, "required": [*fields, "confidence", "reason"], "additionalProperties": False}
        system = "Extract only the requested fields from the user's request. Use null for any field not present. Report confidence in [0,1] and a short reason."
        return self._create(system, text or "", response_schema)

    def classify(self, text: str, labels: list[str]) -> dict[str, Any]:
        """Closed-enum classification with confidence + reason."""
        response_schema = {
            "type": "object",
            "properties": {"label": {"type": "string", "enum": labels}, "confidence": {"type": "number"}, "reason": {"type": "string"}},
            "required": ["label", "confidence", "reason"],
            "additionalProperties": False,
        }
        system = "Classify the user's request into exactly one of the allowed labels. Report confidence in [0,1] and a short reason."
        return self._create(system, text or "", response_schema)

    def generate(self, prompt: str) -> dict[str, Any]:
        """Bounded free-text generation."""
        kwargs: dict[str, Any] = {} if self.model.startswith("gpt-5") else {"temperature": 0}
        response = self.client.chat.completions.create(
            model=self.model,
            messages=[{"role": "user", "content": prompt}],
            timeout=120,
            **kwargs,
        )
        self._track(response.usage)
        return {"text": response.choices[0].message.content or ""}

    def generate_plan(self, instruction: str, catalog: Any, guidance: str = "") -> dict[str, Any] | None:
        """Generate an ExecutionPlan-shaped dict for one task, restricted to catalog tools.

        Emits a node list + outputs the caller wraps and validates (compile_per_task rejects
        anything off-catalog or invariant-violating, so a bad generation never executes).
        ``guidance`` carries domain/API-contract instructions (e.g. an environment's exact
        auth recipe), the paper's "tools carry their contract", without putting env
        specifics in this generic backend.
        """
        import json

        tools = json.dumps(catalog.describe() if hasattr(catalog, "describe") else [], sort_keys=True)
        system = (
            "Emit a JSON object {\"nodes\": [...], \"outputs\": {...}} for a deterministic plan that "
            "completes the user's task using ONLY the provided tools.\n"
            "Node shape: {id, type, tool?, function?, args, output:{\"var\": name}, guards:[]}.\n"
            "Allowed node types: tool.call (use a catalog tool name in 'tool'); model.extract "
            "(args {text, schema:{fields:[...]}}); model.generate (args {prompt}); template.render; "
            "policy.check (args {predicates:[\"<expr>\", ...]}); control.foreach (iterate a collection: "
            "input {collection:\"{{ vars.<list_var> }}\", item_var:\"it\", max_iterations:N}, body:[...nodes...], "
            "output:{var:\"results\"}, the current item is {{ vars.it }}; each body output var is collected per "
            "item into 'results').\n"
            "Do NOT use deterministic.function nodes, no helper functions exist.\n"
            "CRITICAL, runtime data adaptation: you do NOT know the internal structure of any tool's output. "
            "NEVER index nested fields of a raw tool output (e.g. {{ vars.accounts.spotify.username }} is FORBIDDEN). "
            "To read or decide ANY value from prior results, emit a model.extract node whose args.text is the WHOLE "
            "upstream var ({{ vars.<that_var> }}) and args.schema.fields lists exactly the values you need; it reads "
            "the actual data at runtime and returns those fields. Reference ONLY an extract's named output fields "
            "downstream (e.g. {{ vars.creds.username }} where 'creds' is a model.extract output). Use model.extract "
            "for every data-dependent value (credentials, ids, selections). Compute the final answer in ONE "
            "model.generate node reading the gathered {{ vars.* }}.\n"
            "COLLECTIONS / AGGREGATION: tasks like 'the most/least/total X across all my Y' or 'do Z to all my W' "
            "need the WHOLE collection, not one record. (a) If a single list/search tool returns every item with the "
            "field you need, call it (request a large page size, or page until empty), then compute the answer in ONE "
            "model.generate that reads the entire list var. (b) If you must make a PER-ITEM tool call (fetch each "
            "item's detail, or MUTATE each item), use a control.foreach over the collection var; inside the body read "
            "a field of the current item by model.extract over the WHOLE {{ vars.<item_var> }} (never guess nested "
            "keys), then act. After the loop, reduce over {{ vars.<foreach_output> }} in a model.generate. A mutating "
            "tool inside a foreach body still needs its idempotency_key arg, with the mutation_gate placed BEFORE the "
            "foreach node.\n"
            "Each guard MUST be an object: {\"assert\": \"<dotted.path> <op> <literal>\", "
            "\"on_fail\": \"fallback_original_agent\"}, never a bare string. Ops: == != >= <= > < in.\n"
            "AUTHENTICATION: to use an app, first read credentials (e.g. supervisor.show_account_passwords), then "
            "model.extract the username+password for that app from the WHOLE credentials var, then call that app's "
            "login with those extracted fields. login returns an access_token; model.extract the access_token from "
            "the WHOLE login-output var and pass access_token={{ vars.<extract>.access_token }} on EVERY subsequent "
            "call to that app, calls without it are rejected (401).\n"
            "Any live mutating tool must be preceded by a policy.check node with id 'mutation_gate' and "
            "must include an 'idempotency_key' arg. Use {{ inputs.* }} / {{ vars.* }} templating."
        )
        if guidance:
            system += "\n\nDOMAIN GUIDANCE (follow exactly):\n" + guidance
        import json as _json

        kwargs: dict[str, Any] = {} if self.model.startswith("gpt-5") else {"temperature": 0}
        # Plain JSON mode (not strict schema): the plan structure is too nested/variable
        # for strict json_schema; compile_per_task validates the result structurally instead.
        response = self.client.chat.completions.create(
            model=self.model,
            messages=[{"role": "system", "content": system}, {"role": "user", "content": f"Tools: {tools}\n\nTask: {instruction}"}],
            response_format={"type": "json_object"},
            timeout=120,
            **kwargs,
        )
        self._track(response.usage)
        parsed = _json.loads(response.choices[0].message.content or "{}")
        nodes = parsed.get("nodes")
        if not nodes:
            return None
        nodes = [_normalize_generated_node(node) for node in nodes]
        return {
            "apiVersion": "etchplan/v1alpha1",
            "kind": "ExecutionPlan",
            "metadata": {"plan_id": "plan_jit", "plan_version_id": "jit", "name": "per_task_jit", "description": "per-task generated plan", "source_patterns": [], "created_at": "1970-01-01T00:00:00Z"},
            "selector": {"workflow": "per_task_jit"},
            "budget": {},
            "inputs": {"schema": {"type": "object"}},
            "nodes": nodes,
            "outputs": parsed.get("outputs", {}),
            "fallbacks": {"fallback_original_agent": {"type": "agent.invoke", "agent": "original_agent"}},
            "runtime_policies": {},
        }
