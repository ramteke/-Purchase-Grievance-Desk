# Purchase Grievance System

## Introduction

**Purchase Grievance System** is an AI-assisted customer-care desk for investigating purchase complaints and preparing an evidence-backed recommendation. It checks payment and line-item facts, product rules, prior resolutions and remedy eligibility. If a replacement is eligible, it can also check stock and delivery estimates. Missing or ambiguous facts can be clarified in the same persisted case.

The architecture separates **request interpretation, evidence gathering, business assessment and recommendation validation**. One agent coordinates five allowlisted tools through a conventional REST service. Successful backend responses are schema-checked before becoming observations, and completion validation compares findings against those observations. Model-assisted mode uses Ollama, OpenAI API-key or ChatGPT-plan inference; deterministic mode uses a conservative local parser and planner with no LLM call.

Built with **Python, FastAPI, SQLite and a browser dashboard**, this portfolio project demonstrates constrained tool orchestration, case continuation, bounded retries, idempotent requests, concurrent-worker protection, persistent traces and an MCP stdio interface. The backend is a seeded demo, not a retailer integration. The app recommends; it does not issue refunds, reserve stock, place orders or promise delivery.

## User flow

1. **Describe the complaint.** Enter a purchase issue or choose a seeded example.
2. **Confirm request facts.** The selected provider extracts invoice, product, remedy, quantity, problem and delivery details. If facts are missing or the invoice has multiple items, the desk asks a focused question and keeps the same case.
3. **Gather verified evidence.** The agent checks purchase/payment, selected product, prior resolutions and eligibility in order. For eligible replacements, it can ask for fulfilment estimates.
4. **Validate the recommendation.** The app requires successful evidence for the current invoice/item/request and checks the final findings against backend facts.
5. **Review the result and history.** The page shows eligibility, refund assessment or fulfilment estimates, unresolved issues and a chronological execution trace. Cases can be reopened and explicitly resumed.

A refund assessment is not a refund transaction. Delivery estimates are not stock reservations or guarantees.

## Technology stack and components

| Component | Technology | Responsibility |
|---|---|---|
| Dashboard | HTML, CSS, JavaScript | Complaint entry, clarification, case history, findings, provider status and trace. |
| Grievance API | FastAPI and Uvicorn | Validates requests and serves cases, messages, traces and sign-in endpoints. |
| Single-agent runtime | Python | Extracts facts, chooses one next action, enforces prerequisites/limits and resumes cases. |
| Model providers | Ollama, OpenAI API-key, ChatGPT-plan or deterministic | Extract facts and select lookups, or run conservative no-model parsing/planning. |
| Tool registry | Five typed Python REST adapters | Validates inputs/prerequisites, classifies backend results and rejects malformed successful payloads. |
| Conventional backend | Separate FastAPI simulator, port 8001 | Seeded purchases, product facts, previous resolutions, eligibility and fulfilment options. |
| Persistence | SQLite, WAL and ordered migrations | Cases, observations, operation envelopes, idempotency, case leases and trace events. |
| ChatGPT credential storage | Windows DPAPI | Protects renewable OAuth tokens for the current Windows user. |
| MCP adapter | Official Python MCP SDK | Exposes high-level case operations over local stdio, using the same runtime. |

### MCP operation tools

These are the **internal agent tools**. The MCP server exposes high-level case operations rather than each internal tool individually.

| Tool | Purpose | Important boundary |
|---|---|---|
| `get_purchase` | Verify payment and purchased lines for an invoice. | Invoice must match the current case. |
| `get_product_details` | Read rules for the selected verified product. | Product ID must come from the selected sale item. |
| `get_previous_resolutions` | Check earlier returns/replacements. | Scoped to the exact invoice and item. |
| `check_eligibility` | Assess `ELIGIBLE`, `INELIGIBLE` or `MANUAL_REVIEW`; include refund estimate if applicable. | Assessment only; no transaction. |
| `find_fulfilment_options` | Read stock and delivery estimates. | For eligible replacements; no stock is reserved. |

The runtime offers only the next permitted lookup. Failed lookups are recorded and cannot support a successful recommendation.

## Architecture overview

```mermaid
flowchart LR
    UI[Dashboard] --> API[Grievance API]
    API --> Agent[Single-agent runtime]
    Agent -->|Model-assisted only| Model[Ollama, OpenAI or ChatGPT]
    Agent --> Tools[Validated tool registry]
    Tools --> Backend[Conventional REST simulator]
    Agent --> Validator[Evidence-backed completion validator]
    Validator --> Store[(SQLite case state and trace)]
    MCP[Local MCP stdio adapter] --> Agent
    API --> UI
```

## Sequence diagram: purchase grievance investigation

**Complaint → verify purchase and policy → assess eligibility → recommend or clarify.** Deterministic and model-assisted modes share the business checks.

```mermaid
sequenceDiagram
    actor Customer
    participant Desk as Grievance desk
    participant Services as Purchase and policy services
    participant Validator as Recommendation validator
    Customer->>Desk: Describe the purchase issue
    Desk->>Services: Verify purchase, product, prior resolution and eligibility
    Services-->>Desk: Return facts, assessment and estimates
    alt Evidence is sufficient
        Desk->>Validator: Check findings against successful observations
        Validator-->>Desk: Accept supported recommendation
        Desk-->>Customer: Show assessment with no transaction executed
    else Facts missing or a lookup failed
        Desk-->>Customer: Ask for clarification or explain the blocker
    end
```

## Run locally

Requirements: Windows, Python 3.11+, Node.js/npm for ChatGPT sign-in, and Ollama for the default model. Install dependencies and download the default model:

```powershell
python -m venv .venv
.\.venv\Scripts\Activate.ps1
python -m pip install -r requirements.txt
ollama pull qwen3:1.7b
```

Start the simulator in terminal 1 and the dashboard/API in terminal 2:

```powershell
python -m app.run_backend
```

```powershell
python -m app.run_app
```

Open [http://127.0.0.1:8000](http://127.0.0.1:8000). With ChatGPT-plan mode, click **Continue with ChatGPT** and approve plan usage. The app and simulator bind to loopback by default. Provider sign-in is not employee/customer login; there is no RBAC or tenant isolation.

### Deterministic and test modes

To run the real tool and evidence path without a model, stop the dashboard and restart it with:

```powershell
$env:GRIEVANCE_PROVIDER = 'deterministic'
python -m app.run_app
```

The parser handles explicit invoice, remedy, quantity, product/problem and ISO delivery-deadline facts. When it cannot confidently extract a required fact, it asks for clarification. `test-harness` is separate: it returns scripted UI examples and makes no business-service calls.

## Local MCP endpoint

MCP uses local **stdio**, not an HTTP listener. With the simulator running, configure an MCP client to launch this command from the project root:

```powershell
python -m app.mcp_server
```

Advertised tools: `start_purchase_grievance`, `submit_grievance_clarification`, `resume_grievance_case`, `get_grievance_case` and `list_grievance_cases`. Investigation calls use deterministic execution and the existing runtime. The adapter has no employee authentication. See [MCP notes](./docs/mcp.md).

## Concepts: verified business evidence

### What does “evidence-backed” mean?

The model’s text is not purchase evidence. Successful REST observations are stored with tool, arguments and result. Before completion, application validation checks that cited observations succeeded, match the current invoice/item/request and agree with the model’s eligibility, refund and fulfilment findings.

### Which model makes the grievance decision?

Ollama, OpenAI API-key or ChatGPT-plan mode can extract facts and choose the next allowed lookup. The backend computes eligibility and any refund assessment; the application validates those results and derives the final message. Deterministic mode uses a local parser and fixed lookup planner without an LLM.

### How evidence is gathered

1. Verify payment and retrieve invoice lines.
2. Select one verified item or ask the customer to resolve ambiguity.
3. Retrieve product rules and prior resolutions for that item.
4. Assess eligibility for the exact invoice, remedy and quantity.
5. For an eligible replacement, retrieve stock/delivery estimates when relevant.
6. Validate the recommendation against these successful observations.

### What this implementation does not do

- The seeded simulator is not connected to a retailer, payment ledger, warehouse or courier.
- It does not execute refunds, reserve inventory, place orders or guarantee delivery.
- It does not perform RAG over local policy files; policy assessment is a conventional backend call.
- It does not silently fall back to canned answers after a live-provider failure.
- ChatGPT tokens are protected with Windows DPAPI; ChatGPT sign-in is currently Windows-focused.

## Purchase grievance baseline (v1)

The simulator uses `2025-06-09T09:00:00+05:30` as a fixed demo clock for repeatable policy-window decisions. The five dashboard examples cover eligible replacement, refund assessment, outside-policy request, required inspection and no replacement stock. Additional fixtures exercise partial prior resolution, late estimates and transient service failures.

### Seeded scenarios

| Example | Expected interpretation |
|---|---|
| Eligible replacement before deadline | Eligibility supported and an estimate meets the deadline; no order placed. |
| Supported refund recommendation | Backend returns an INR amount in integer paise; no refund executed. |
| Outside policy window | Ineligible under configured demo policy. |
| Inspection required | Manual review; no automatic approval. |
| No replacement stock | No fulfilment option has enough stock; no reservation made. |

### Deterministic mode

`GRIEVANCE_PROVIDER=deterministic` performs the same prerequisite checks, tool calls and evidence validation without model calls. It asks for facts it cannot extract rather than guessing. API and MCP clients can supply a complete `structured_request` in this mode when they already have verified structured complaint facts. `test-harness` is scripted and is not an agent test.

### Case trace and restart behavior

Cases persist conversations, extracted facts, selected items, observations, operations and chronological trace events. Trace rows show source, status, operation ID, attempts and duration when recorded; sensitive details are redacted. Reopen cases after refresh. If a worker exits, no background replay occurs: the user explicitly selects **Resume investigation** for an `IN_PROGRESS` or `FAILED` case. Resume clears only transient/invalid failed read observations and preserves successful evidence.

## Grievance workflow reliability

- **Runtime response contracts:** validate all successful purchase/product/resolution/eligibility/fulfilment payloads before storing them as evidence. A malformed `200` response cannot complete a case.
- **Normalized operation metadata:** every tool result carries outcome, operation ID, source, timestamp, read-only effect, status code, attempt count, duration and retry policy. `INELIGIBLE`/`MANUAL_REVIEW` is a valid assessment, not an infrastructure failure.
- **Bounded retries:** only transient REST failures retry inside one operation; the model cannot repeat a failed lookup through another search path.
- **Idempotency and concurrency:** case creation, clarification and resume accept `Idempotency-Key`. Identical replays return saved responses; changed payloads conflict. SQLite leases prevent multiple workers processing one case simultaneously.
- **State transitions and migrations:** legal case transitions are enforced and traced. Existing databases receive additive ordered migrations so cases and history survive upgrades.
- **Privacy and retention:** traces mask invoice/customer identifiers, addresses, token-like values and money fields; case conversations and observations remain operational records. `CASE_RETENTION_DAYS=0` and `TRACE_RETENTION_DAYS=0` mean indefinite retention; positive values independently purge them using real record timestamps.
- **No fictional transaction outbox:** no payment or stock mutation exists, so no refund outbox or payment reconciliation is claimed.

Run verification with:

```powershell
python -m pytest -q
```

Tests use fake models, a local fake backend, temporary SQLite databases and the MCP SDK’s in-memory client. They do not require Ollama, OpenAI access or real customer data.

## What is MCP?

The official Python SDK provides a standard interface for clients to discover tools, submit arguments and receive results. MCP is a transport boundary, not a second agent or authorization system.

### Which component does what?

| Component | Responsibility |
|---|---|
| MCP client | Launches the local process and discovers/invokes case tools. |
| MCP adapter | Validates typed requests and delegates to the existing runtime. |
| Runtime | Extracts/merges facts, enforces tool ordering and persists case state. |
| Tool registry | Validates arguments/prerequisites and invokes the REST client. |
| Evidence validator | Rejects findings unsupported by successful observations. |
| Simulator | Supplies seeded business facts and estimates. |

MCP stdio is local process I/O, not employee authentication or tenant isolation.

### Example: an eligible replacement

The MCP client calls `start_purchase_grievance` with the seeded INV-4821 complaint and an idempotency key. The adapter selects deterministic execution: verify the purchase, retrieve product and prior-resolution data, assess eligibility, then check delivery estimates. The client receives the validated recommendation and persisted trace; no replacement is ordered.

## Where the MCP server runs

| Interface | Process/transport | Client |
|---|---|---|
| Dashboard and Grievance API | `python -m app.run_app`, loopback HTTP port 8000. | Local browser. |
| Conventional simulator | `python -m app.run_backend`, loopback HTTP port 8001. | Agent REST adapters. |
| MCP server | `python -m app.mcp_server`, stdio subprocess. | MCP-compatible local host. |

The MCP process shares the application’s SQLite case store; there is no public HTTP MCP endpoint.

### Why use MCP rather than call a function directly?

Direct Python calls remain best inside the application. MCP gives compatible clients a discoverable typed boundary for case operations without duplicating the runtime or decision logic. It does not give the model authority to execute transactions.
