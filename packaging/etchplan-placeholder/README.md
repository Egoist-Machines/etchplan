# _etchplan_

Compile repeated agent workflows into guarded execution plans.

_etchplan_ ingests an agent's execution traces, mines the repeated workflows, and compiles them
into guarded, deterministic routines that run behind a fallback to the original agent, so
recurring agent work runs at a fraction of the token/latency cost, with an audit trail.

This PyPI entry currently reserves the name. The project is in active development at
[github.com/Egoist-Machines/etchplan](https://github.com/Egoist-Machines/etchplan); a full
release will follow. Licensed under Apache-2.0.
