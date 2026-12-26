# MCP stdio adapter

The project uses the official MCP Python SDK. `app.mcp_server` registers five high-level tools and delegates to the existing `GrievanceRuntime`, `CaseStore` and REST tool registry. MCP is not a second investigation implementation.

| MCP tool | Behavior |
|---|---|
| `start_purchase_grievance` | Start or replay a complaint investigation with an idempotency key. |
| `submit_grievance_clarification` | Add a customer correction/reply once and continue the same case. |
| `resume_grievance_case` | Explicitly resume a persisted interrupted or failed case with a new idempotency key. |
| `get_grievance_case` | Read one case’s public state and trace. |
| `list_grievance_cases` | List IDs, statuses and timestamps without complaint text. |

Launch the server from the project root:

```powershell
python -m app.mcp_server
```

Configure a local MCP-compatible host to spawn that command using stdio. The server does not listen on HTTP and has no employee authentication; it inherits the local OS user’s access to the case database and backend. Investigation tools always use deterministic execution, so they do not need a model provider or ChatGPT sign-in. The conventional business-data simulator must still be running for live case operations.
