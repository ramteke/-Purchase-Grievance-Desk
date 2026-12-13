# Purchase Grievance System

## What is a Purchase Grievance System?

A purchase grievance system helps a customer report a problem with something they bought—such as a faulty, damaged, missing, or incorrect item—and helps support staff investigate it. It gathers the relevant purchase and product details, checks prior resolutions and applicable policy, and assesses possible next steps such as a refund or replacement. In this project, the system uses an AI agent to coordinate that investigation, while application rules and local business-service data verify the facts. The result is a recommendation for review, not an automatically executed transaction.

A local, agentic decision-support demo for investigating purchase complaints. It supports Ollama, OpenAI API-key, and ChatGPT-plan inference, plus a small REST backend for authoritative demo facts and a dashboard/API for case management. It recommends what should happen; it does **not** issue refunds, reserve stock, or place orders.

This README is a guided tour: first run the system, then follow one complaint through the model, tools, REST services, validation, and persistence.

## 1. What you are running

Think of the application as four parts working together:

| Part | In plain language |
| --- | --- |
| Dashboard and Grievance API | Where a person submits a complaint and reads the investigation. |
| One AI agent | Reads the complaint, decides what information to check next, and makes a recommendation. |
| Five tools | Let the agent ask the application to look up purchases, policy, prior resolutions, eligibility, and delivery options. |
| Local demo backend | Supplies the seeded purchase and policy facts those tools look up. |

Ollama runs the AI model on this computer. The app also makes a structured model call to extract details from each complaint; that is a step performed for the same agent workflow, not another agent. The app checks the agent’s work against the backend results and saves the case locally.

```mermaid
sequenceDiagram
    actor User
    participant UI as Dashboard UI
    participant API as Grievance API
    participant Agent as Single Agent (runtime)
    participant Ollama as Ollama model
    participant Tools as Registered tools
    participant Backend as Local REST backend

    User->>UI: Enter complaint
    UI->>API: Submit case
    API->>Agent: Start investigation
    Agent->>Ollama: Extract request details
    Ollama-->>Agent: Structured complaint facts

    loop Agent loop (resumes after each tool result or user reply)
        Agent->>Ollama: Send request, conversation, and verified findings
        Ollama-->>Agent: Choose a tool or return a response
        alt Ollama chose a tool
            Agent->>Agent: Validate tool name, arguments, and prerequisites
            Agent->>Tools: Execute selected tool
            Tools->>Backend: Call conventional REST endpoint
            Backend-->>Tools: Return purchase, policy, or fulfilment facts
            Tools-->>Agent: Record result as an observation
        else Agent needs more information
            Agent-->>API: Return clarification question
            API-->>UI: Show question
            User->>UI: Provide answer
            UI->>API: Send reply for the same case
            API->>Agent: Resume investigation with updated conversation
        else Agent returns an outcome
            Agent->>Agent: Check outcome against verified observations
            Agent-->>API: Return validated recommendation
            API-->>UI: Show recommendation
        end
    end
```

The backend is a local demo with sample purchase and policy data; it is not connected to a retailer. The model suggests what to check, the tools fetch the sample facts, and the app verifies the final recommendation against those facts. Case details and a step-by-step activity trace are saved locally. No refund or replacement is actually processed.

## 2. Prerequisites and start-up (Windows PowerShell)

Install Python 3.11 or newer. For live agent runs, install Ollama, download the configured model, and leave Ollama running. The default model is `qwen3:1.7b`.

```powershell
ollama pull qwen3:1.7b
ollama list
Invoke-RestMethod http://localhost:11434/api/tags
```

The Ollama desktop app commonly starts the local server automatically. Only run `ollama serve` if it is not already running; an “address already in use” error on port 11434 means another Ollama server already owns the port.

From the project folder, create and activate a virtual environment and install dependencies. Run each command on its own line:

```powershell
python -m venv .venv
.\.venv\Scripts\Activate.ps1
python -m pip install -r requirements.txt
```

If PowerShell blocks activation, allow it for just the current terminal with `Set-ExecutionPolicy -Scope Process -ExecutionPolicy Bypass`, then activate again. To leave the environment later, run `deactivate`.

Start the local business-data REST simulator in PowerShell terminal 1:

```powershell
python -m app.run_backend
```

In terminal 2, activate the environment if needed and start the dashboard and grievance API:

```powershell
.\.venv\Scripts\Activate.ps1
python -m app.run_app
```

Open <http://127.0.0.1:8000>. The app and simulator bind to localhost. Keep Ollama, the backend, and the dashboard process running while testing. Stop either Python server with `Ctrl+C` in its own terminal.

## 3. Follow a complaint through the system

Try this seeded example in the dashboard:

> The headphones on invoice INV-4821 do not work. I want a replacement, quantity 1, delivered to 12 MG Road before 2025-06-13 at 17:00.

Here is the short version of what happens:

1. **You describe the problem.** For example, say an item on an invoice is broken and ask for a replacement.
2. **The model identifies the details.** It extracts the invoice, item, requested remedy, quantity, and any delivery requirements. If something important is missing, the agent can ask you a question.
3. **The agent investigates.** It chooses which of its five tools to use. The app runs the chosen tool against the local demo backend and gives the result back to the agent.
4. **The agent decides what to check next.** It may use another tool, ask you for clarification, or prepare its recommendation based on what it has learned.
5. **The app checks and saves the result.** It verifies that conclusions are supported by the backend facts, then saves the case and investigation trace locally.

That choose-a-tool, receive-a-result, choose-again cycle is what makes the live Ollama path agentic. The optional fast test harness skips the model and tools, so it is only for checking the dashboard—not the investigation.

## 4. Tool registration: five investigative tools

Tool schemas and model-facing parameter definitions live in `app/contracts/schemas.py`. Human-readable tool descriptions are in `TOOL_DESCRIPTIONS`, and the callable name-to-handler mapping is registered in `ToolRegistry` in `app/integrations/tools.py`. `OllamaProvider.next_action` converts those schema/description pairs into Ollama function-tool definitions. When the model returns a function call, the runtime resolves the name through `ToolRegistry`, validates the arguments and prerequisites, and invokes the handler.

| Registered tool | What it investigates | Simulator endpoint |
| --- | --- | --- |
| `get_purchase` | Payment state and purchased line items for the requested invoice | `GET /purchases?invoice_id=...` |
| `get_product_details` | Product policy/details for the product on the verified selected line item | `GET /products?product_id=...` |
| `get_previous_resolutions` | Prior returns/replacements for the invoice and selected line item | `GET /resolutions?invoice_id=...&sale_item_id=...` |
| `check_eligibility` | Demo policy assessment: eligible, ineligible, or manual review; may return a refund assessment | `POST /eligibility/check` |
| `find_fulfilment_options` | Stock quantities and estimated delivery times for replacement | `POST /fulfilment/options` |

Prerequisites are enforced in application code. For example, a sale-item ID must come from a successful purchase lookup; eligibility requires the relevant verified item and request facts; and fulfilment requires a verified product and replacement request. Repeated operations, tool calls, retries, model turns, and cumulative elapsed time are bounded by runtime settings. Tool outputs are recorded even when unsuccessful so the trace can explain what happened, but failed outputs cannot support successful completion claims.

## 5. Conventional REST endpoints

There are two local HTTP services. The **Grievance API** is the app’s user-facing API on port 8000. The **Conventional Backend Simulator** is the seeded business-data service on port 8001, used by the tools. These are separate from Ollama, which listens on port 11434.

### Grievance API (`http://127.0.0.1:8000`)

| Method and path | Purpose |
| --- | --- |
| `GET /` | Dashboard |
| `GET /health` or `GET /api/health` | App health and provider mode |
| `GET /api/config` | Active provider/model configuration |
| `GET /api/scenarios` | List the 5 curated example complaints |
| `POST /api/cases` | Start a live investigation with `{"complaint":"..."}`; in test-harness mode, select an `example_id` instead |
| `POST /api/cases/{case_id}/messages` | Send a reply/clarification as `{"message":"..."}` |
| `GET /api/cases` | List persisted cases |
| `GET /api/cases/{case_id}` | Read one case |
| `GET /api/cases/{case_id}/trace` | Read trace events and tool observations |
| `GET /api/docs` | Interactive OpenAPI docs for this API |

For example, in PowerShell with the app running:

```powershell
$case = Invoke-RestMethod -Method Post `
  -Uri http://127.0.0.1:8000/api/cases `
  -ContentType 'application/json' `
  -Body (@{ complaint = 'The headphones on invoice INV-4821 do not work. I want a replacement, quantity 1, delivered to 12 MG Road before 2025-06-13 at 17:00.' } | ConvertTo-Json)
$case
Invoke-RestMethod "http://127.0.0.1:8000/api/cases/$($case.case_id)/trace"
```

### Conventional Backend Simulator (`http://127.0.0.1:8001`)

| Method and path | Purpose |
| --- | --- |
| `GET /health` | Simulator health and configured demo policy |
| `GET /demo/scenarios` | Seeded simulator scenario descriptions |
| `POST /demo/failures` | Configure simulated transient failures for a test invoice |
| `GET /purchases?invoice_id=...` | Purchase/payment and line-item facts |
| `GET /products?product_id=...` | Product policy and fulfilment facts |
| `GET /resolutions?invoice_id=...&sale_item_id=...` | Prior resolution facts |
| `POST /eligibility/check` | Evaluate demo eligibility and refund assessment |
| `POST /fulfilment/options` | Return stock/delivery estimates without reserving stock |

The simulator uses seeded in-process fixtures and a demo clock/policy. It is designed to exercise the agent-to-tool-to-REST pattern, not to represent a production retailer’s systems.

## 6. Configuration and the fast harness

The default provider is live local Ollama. Configuration is read when the app starts, so stop and restart the app after changing environment variables. Select `ollama`, `openai`, or `chatgpt` with `GRIEVANCE_PROVIDER`; the `test-harness` remains available for scripted UI checks.

For the OpenAI API-key provider, set `GRIEVANCE_PROVIDER=openai`, `OPENAI_API_KEY`, and `OPENAI_MODEL`. API usage is billed separately from ChatGPT subscriptions.

For ChatGPT-plan sign-in, set `GRIEVANCE_PROVIDER=chatgpt`. Start the dashboard on `127.0.0.1` at the configured `APP_PORT`, click **Continue with ChatGPT**, and approve the requested plan usage in the browser. The app stores renewable credentials in `CHATGPT_CREDENTIALS_PATH` (default `./runtime/chatgpt-auth.json`, which is ignored by Git). Set `CHATGPT_MODEL` to a model slug available to the signed-in account; leave it empty to use the first account-visible model. `GET /api/auth/chatgpt/models` lists available slugs after sign-in. No API key is used for this provider.

Install the added authentication dependency after updating the environment:

```powershell
python -m pip install -r requirements.txt
```

Common settings:

| Variable | Default | Meaning |
| --- | --- | --- |
| `GRIEVANCE_PROVIDER` | `ollama` | `ollama`, `openai`, or `chatgpt` for model orchestration; `test-harness` for scripted UI checks |
| `OLLAMA_BASE_URL` | `http://localhost:11434` | Local Ollama server |
| `OLLAMA_MODEL` | `qwen3:1.7b` | Model used for extraction and agent actions |
| `OLLAMA_TIMEOUT_SECONDS` | `180` | Per-model-call timeout |
| `OPENAI_API_KEY` / `OPENAI_MODEL` | unset | API key and model for the separately billed OpenAI API provider |
| `CHATGPT_MODEL` | first available model | Optional model slug for ChatGPT-plan sign-in |
| `CHATGPT_CREDENTIALS_PATH` | `./runtime/chatgpt-auth.json` | Local renewable ChatGPT sign-in credentials; keep outside version control |
| `BACKEND_BASE_URL` | `http://127.0.0.1:8001` | Conventional simulator base URL |
| `APP_DATABASE_PATH` | `./runtime/grievance.db` | SQLite database path |
| `MAX_MODEL_TURNS` | `18` | Model actions allowed per case |
| `MAX_TOOL_CALLS` | `24` | Tool calls allowed per case |
| `MAX_REPEATED_OPERATIONS` | `2` | Last-resort duplicate-operation guard; successful investigations advance through distinct runtime-approved steps |
| `MAX_ELAPSED_SECONDS` | `300` | Cumulative processing time allowed per case (the checked-in `.env.example` uses a shorter 20-second value) |
| `DEMO_NOW` | `2025-06-09T09:00:00+05:30` | Fixed demo time used by policy checks |

The **Example complaint** menu has 5 complete prompts backed by seeded demo invoices: an eligible replacement, refund assessment, outside-policy request, manual-inspection case, and no-stock replacement. In a live provider mode, they go through real extraction, staged model actions, registered tools, and the local simulator. The app checks simulator health before starting a live case, stops after transient backend failure, and never retries a completed or failed lookup through another search path. To test only dashboard mechanics without waiting for inference, the explicit `test-harness` provider returns scripted responses and skips both the model and backend. That mode is not an agent test and does not verify business facts.

To start the fast harness in the dashboard terminal, stop the running app with `Ctrl+C` and use:

```powershell
$env:GRIEVANCE_PROVIDER = 'test-harness'
python -m app.run_app
```

Return to the real local agent by restarting with:

```powershell
$env:GRIEVANCE_PROVIDER = 'ollama'
python -m app.run_app
```

Environment variables set in a PowerShell terminal override values loaded from `.env`. The harness is opt-in; there is no automatic fallback from an Ollama error to a canned answer.

## 7. Where to read the implementation

- `app/agent/openai_provider.py` — shared Responses API provider for OpenAI API-key and ChatGPT-plan inference.
- `app/agent/chatgpt_auth.py` — ChatGPT sign-in, token refresh, model listing, and local credential storage.
- `app/agent/runtime.py` — the single agent loop, case resumption, tool execution, retries/limits, and persistence coordination.
- `app/agent/instructions.py` — instructions for the resolution agent.
- `app/agent/evidence.py` and `app/contracts/validation.py` — evidence-backed completion and runtime validation.
- `app/contracts/schemas.py` — extraction, response, and tool argument schemas.
- `app/integrations/tools.py` and `app/integrations/rest_client.py` — tool registration, handlers, and local HTTP client.
- `app/api/main.py` — dashboard-facing Grievance API.
- `app/simulator/backend.py` and `app/simulator/fixtures.py` — conventional REST simulator and seeded facts.
- `app/storage/store.py` — SQLite cases, observations, counters, and trace.
- `app/test_harness.py` — explicitly scripted fast UI/workflow test examples.

## Safety boundary

The model may investigate, ask for missing details, and recommend. Application validation decides whether the response can be accepted, based on verified observations. The simulator only returns demo facts and estimates. This application performs no refund, stock reservation, replacement order, or delivery commitment. In the default Ollama configuration, inference runs locally. If configured, the OpenAI API-key and ChatGPT-plan providers send model requests to OpenAI; the ChatGPT-plan provider also performs browser-based sign-in and stores renewable credentials at the configured local credentials path.
