# SPDX-License-Identifier: Apache-2.0
"""AST allowlist for compiled code routines (the trace-guided / paper-faithful path).

When a hot workflow is distilled from a successful agent trajectory into a reusable
*code routine* (rather than a typed ExecutionPlan), the routine is the agent's own
Python, expressive enough for the loops/comprehensions/sorting real tasks need, which
the typed IR cannot cleanly represent. The safety story for that substrate is this
compile-time guard: a routine is parsed and statically checked to call ONLY environment
APIs (``apis.<app>.<api>(...)``) plus safe control flow and a small set of pure-stdlib
modules, never imports outside an allowlist, never ``exec``/``eval``/``open``/dynamic
attribute escapes/dunder access. A routine that fails this check is never executed
(the caller falls back to the original agent), exactly like a rejected plan.

Pure stdlib (``ast`` only) so the identical check runs both here (tested) and embedded
in the appworld-venv replay script, which cannot import aec.
"""

from __future__ import annotations

import ast

# Modules a distilled routine may import: pure, effect-free helpers only. Anything
# touching the OS, filesystem, network, processes, or the import system is excluded.
SAFE_IMPORTS = frozenset({"json", "re", "math", "itertools", "collections", "functools", "statistics", "heapq", "datetime"})

# Builtins that enable code execution, dynamic attribute escapes, or environment
# access, forbidden as call targets. (Direct attribute calls like apis.x.y are fine.)
FORBIDDEN_CALLS = frozenset({
    "exec", "eval", "compile", "__import__", "open", "input", "breakpoint",
    "getattr", "setattr", "delattr", "globals", "locals", "vars", "memoryview",
})
# `compile` is dangerous only as the BUILTIN (a bare name), it compiles arbitrary Python. As an
# ATTRIBUTE it is the safe stdlib `re.compile` (which compiles a regex, not code), so allow
# `<obj>.compile(...)`. The builtin compile is unreachable as an attribute without a forbidden module
# or dunder escape (both caught separately). This unblocks routines that legitimately use re.compile.
FORBIDDEN_ATTR_CALLS = FORBIDDEN_CALLS - {"compile"}

# Attribute-method names that intercept network I/O, inject persistent scripts, or bind host functions, # forbidden as call targets on ANY receiver (matters for the WebArena `page.*` substrate, which otherwise
# permits any method on `page`). None of these is ever needed to navigate or extract from the DOM.
# DELIBERATELY NOT here: in-page JS (`page.evaluate` / `eval_on_selector_all` / `wait_for_function`).
# Distilled extraction routines genuinely rely on it to read structured data from the page, so blocking it
# breaks generalization (measured: it rejected the working reddit routine). That leaves in-page JS as a
# residual surface, same-origin navigation is enforced separately by the WebArena `_SafePage` runtime
# wrapper, and fully containing in-page JS would require a JS-level sandbox (future work).
UNSAFE_METHODS = frozenset({
    "add_init_script", "add_script_tag", "expose_function", "expose_binding", "route", "unroute",
})

# Module-ish names that must never be referenced even if somehow in scope.
FORBIDDEN_NAMES = frozenset({"os", "sys", "subprocess", "socket", "shutil", "requests", "urllib", "pathlib", "builtins", "importlib", "ctypes", "pickle", "marshal"})


def validate_routine_source(source: str, max_chars: int = 20000) -> list[str]:
    """Return a list of safety violations for a routine; empty list = safe to execute.

    Enforces: parses as Python; within a size bound; imports restricted to
    ``SAFE_IMPORTS``; no ``FORBIDDEN_CALLS``; no dunder attribute/name access (the
    classic ``__globals__`` / ``__class__`` sandbox escape); no references to
    OS/network/process modules. Errs toward rejection, anything it cannot prove
    benign is reported, and the caller routes to fallback.
    """
    violations: list[str] = []
    if not source or not source.strip():
        return ["empty_routine"]
    if len(source) > max_chars:
        violations.append(f"routine_too_long: {len(source)} > {max_chars}")
    try:
        tree = ast.parse(source)
    except SyntaxError as exc:
        return [f"syntax_error: {str(exc)[:160]}"]
    for node in ast.walk(tree):
        if isinstance(node, (ast.Import, ast.ImportFrom)):
            mods = [alias.name.split(".")[0] for alias in node.names] if isinstance(node, ast.Import) else [(node.module or "").split(".")[0]]
            for mod in mods:
                if mod not in SAFE_IMPORTS:
                    violations.append(f"forbidden_import: {mod}")
        elif isinstance(node, ast.Call):
            func = node.func
            if isinstance(func, ast.Name) and func.id in FORBIDDEN_CALLS:
                violations.append(f"forbidden_call: {func.id}")
            if isinstance(func, ast.Attribute) and (func.attr in FORBIDDEN_ATTR_CALLS or func.attr in UNSAFE_METHODS):
                violations.append(f"forbidden_call: {func.attr}")
        elif isinstance(node, ast.Attribute):
            if node.attr.startswith("__") and node.attr.endswith("__"):
                violations.append(f"dunder_attribute: {node.attr}")
        elif isinstance(node, ast.Name):
            if node.id in FORBIDDEN_NAMES:
                violations.append(f"forbidden_name: {node.id}")
        elif isinstance(node, (ast.AsyncFunctionDef, ast.Await, ast.AsyncFor, ast.AsyncWith)):
            violations.append(f"forbidden_construct: {type(node).__name__}")
    # de-duplicate while preserving order
    seen: set[str] = set()
    return [v for v in violations if not (v in seen or seen.add(v))]
