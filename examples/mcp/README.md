# Bind MCP tools to a guarded routine

This is the reference shape for the workflows _etchplan_ compiles well: structured tool calls with
data-flow-bindable arguments, not free-text coding churn (see the [results doc](../../docs/results.md)
for why that distinction matters). A loyalty-credit workflow over two MCP tools:

1. `crm.lookup_customer(email)` → `{customer_id, tier, eligible, found}`
2. guards: the customer exists *and* is eligible, otherwise route to your agent
3. policy gate: an auto-approve ceiling per tier, a credit above it is *not* issued by the routine; it
   routes to your agent (a human/escalation path)
4. `billing.issue_credit(customer_id, amount_usd, idempotency_key)`, a live mutation whose
   `customer_id` is joined from step 1's output, carrying an idempotency key

## Run it

```bash
# eligible gold customer, $25 <= $50 ceiling -> issues a credit deterministically ($0 model calls)
uv run etch run examples/mcp/plan.json --input examples/mcp/input.json \
    --registry examples.mcp.mcp_tools:build_registry --fallback examples.mcp.mcp_tools:my_agent

# $120 > $50 gold ceiling -> the policy gate blocks the mutation and routes to your agent
printf '{"email":"emma@example.com","amount_usd":120}' > /tmp/over.json
uv run etch run examples/mcp/plan.json --input /tmp/over.json \
    --registry examples.mcp.mcp_tools:build_registry --fallback examples.mcp.mcp_tools:my_agent
```

The success run returns `structured.customer_id: "cus_emma"`, which the input never contained; it appears
only because it flowed from the lookup into the credit call. Unknown customer, ineligible tier, and
over-ceiling amount all route to `--fallback` with a specific reason, in the audit trail, *before* any write.

## Wiring real MCP

The whole integration is one function:

```python
registry = registry_from_mcp(session, {"crm.lookup_customer": "crm.lookup_customer",
                                        "billing.issue_credit": "billing.issue_credit"})
```

It maps each plan tool name to an MCP tool and wraps `session.call_tool(name, arguments)` as a registry
callable, returning the tool's `structuredContent`. The example drives a self-contained `FakeMcpSession` so
it runs with nothing installed. For a real server, pass an `mcp.ClientSession`; since that `call_tool` is
async, supply a thin sync shim that drives your event loop (see `registry_from_mcp`'s docstring):

```python
import anyio
class SyncMcp:
    def __init__(self, session): self._s = session
    def call_tool(self, name, arguments):
        return anyio.from_thread.run(self._s.call_tool, name, arguments)
```

Everything else, guards, the policy gate, idempotency, fallback, audit, and the shadow → approve → serve
trust loop (see the [top-level README](../../README.md#quickstart)), comes from the runtime
unchanged. `python -m examples.mcp.mcp_tools` regenerates `plan.json`/`input.json`.
