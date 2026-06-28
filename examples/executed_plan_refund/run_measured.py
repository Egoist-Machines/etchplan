"""Measure the executed compiled refund plan over an NL corpus.

Usage:
  uv run python examples/executed_plan_refund/run_measured.py            # deterministic stub backend
  uv run --with openai python examples/executed_plan_refund/run_measured.py --real --model gpt-5.5-2026-04-23

The plan is mined+compiled from the toy traces with llm_extraction=True, so the
LLM is invoked only at the model.extract node (one call per task). With --real,
the OpenAI key is read from the environment (or a local .env).
"""

from __future__ import annotations

import argparse
import json
import os
from pathlib import Path

from etchplan_actions.executed_plan_corpus import run_executed_plan_corpus
from etchplan_compiler.planner import compile_pattern
from etchplan_ingest.jsonl_importer import read_jsonl
from etchplan_miner.sequence_mining import mine_patterns
from etchplan_runtime.model_backend import OpenAIModelBackend, StubModelBackend

ROOT = Path(__file__).resolve().parents[2]


def _load_openai_key() -> None:
    """Populate OPENAI_API_KEY from a local .env if not already set."""
    if os.getenv("OPENAI_API_KEY"):
        return
    env = ROOT / ".env"
    if env.exists():
        for line in env.read_text(encoding="utf-8").splitlines():
            if line.startswith("OPENAI_API_KEY="):
                os.environ["OPENAI_API_KEY"] = line.split("=", 1)[1].strip().strip('"').strip("'")


def main() -> None:
    """Compile the executed plan, run it over the corpus, and print a measured report."""
    parser = argparse.ArgumentParser()
    parser.add_argument("--real", action="store_true", help="Use a real OpenAI extraction backend")
    parser.add_argument("--model", default="gpt-5.5-2026-04-23")
    parser.add_argument("--out", default=str(ROOT / "examples/benchmark_reports/executed_plan_refund_corpus.json"))
    args = parser.parse_args()

    corpus = json.loads((Path(__file__).parent / "corpus.json").read_text(encoding="utf-8"))
    traces = read_jsonl(ROOT / "examples/toy_refund_agent/traces.jsonl")
    plan = compile_pattern(mine_patterns(traces, min_support=5)[0], llm_extraction=True)

    if args.real:
        _load_openai_key()
        backend = OpenAIModelBackend(model=args.model)
        backend_label = f"openai:{args.model}"
    else:
        backend = StubModelBackend()
        backend_label = "stub:regex"

    report = run_executed_plan_corpus(corpus["cases"], plan, model_backend=backend)
    report["backend"] = backend_label
    report["plan_id"] = plan.metadata.plan_id
    Path(args.out).write_text(json.dumps(report, indent=2, sort_keys=True), encoding="utf-8")
    print(json.dumps({k: v for k, v in report.items() if k != "results"}, indent=2, sort_keys=True))
    print(f"\nwrote {args.out}")


if __name__ == "__main__":
    main()
