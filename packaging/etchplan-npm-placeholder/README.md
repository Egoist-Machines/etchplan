# etchplan

Compile repeated agent workflows into guarded execution plans.

This npm entry currently reserves the name. _etchplan_ ingests an agent's execution traces,
mines the repeated workflows, and compiles them into guarded, deterministic routines that run
behind a fallback to the original agent.

The project is in active development at
[github.com/Egoist-Machines/etchplan](https://github.com/Egoist-Machines/etchplan); a full release
(including the opencode capture plugin) will follow. Licensed under Apache-2.0.
