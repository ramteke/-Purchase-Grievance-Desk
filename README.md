# Purchase Grievance System

An **Agentic AI–powered intelligence and decision-support layer** for the retail purchase grievance management ecosystem. Moving beyond rigid, predefined decision trees, the system leverages contextual reasoning to interpret natural-language grievances, dynamically formulate investigative strategies, and orchestrate evidence gathering through established REST services. It continuously adapts its reasoning trajectory based on emerging evidence, proactively seeks clarification where ambiguity exists, and delivers transparent, auditable, and evidence-grounded recommendations.

The architecture seamlessly integrates agentic intelligence with conventional enterprise services, maintaining a clear separation between reasoning and transactional authority. Existing backend services remain the authoritative sources for purchase records, business policies, eligibility criteria, and fulfilment estimates, while the AI agent serves as an adaptive investigation and decision-support orchestrator.

By design, the system operates within a **governed, non-transactional execution boundary**, explicitly preventing autonomous financial or operational commitments, including refund execution, inventory reservation, and replacement order placement. This ensures enterprise-grade accountability, traceability, and operational control without compromising the flexibility of agentic reasoning.

## Run on Windows

```powershell
py -3 -m venv .venv
.\.venv\Scripts\Activate.ps1
python -m pip install -r requirements.txt
Copy-Item .env.example .env
python -m app.run_backend
```

In a second PowerShell terminal, activate the same environment and run:

```powershell
. ./.venv/Scripts/Activate.ps1
python -m app.run_app
```

Open <http://127.0.0.1:8000>. The backend simulator listens on <http://127.0.0.1:8001>. Python 3.11 or newer is required.

## Run on Bash

```bash
python3.11 -m venv .venv
source .venv/bin/activate
python -m pip install -r requirements.txt
cp .env.example .env
python -m app.run_backend
```

In a second terminal:

```bash
source .venv/bin/activate
python -m app.run_app
```

## Components

- `app/api/main.py`: FastAPI dashboard API and static dashboard hosting.
- `app/agent/`: request extraction, developer instructions, model providers, execution runtime, and evidence checks.
- `app/contracts/`: handwritten JSON schemas and explicit Python validation.
- `app/core/`: environment configuration and injectable clocks.
- `app/integrations/`: exactly five registered tools and the `urllib.request` client to port 8001.
- `app/simulator/`: conventional backend simulator, fixtures, policy, and isolated failure injection.
- `app/storage/`: SQLite case, continuation, observation, counters, findings, and trace persistence.
- `app/static/`: plain HTML, CSS, and JavaScript dashboard.

## Providers

`GRIEVANCE_PROVIDER=mock` is the default, deterministic, and offline. The dashboard labels this mode. It substitutes model decisions but uses the same extraction/runtime validation, REST wrappers, simulator, persistence, and completion evidence checks.

For live calls, set `GRIEVANCE_PROVIDER=openai`, `OPENAI_API_KEY`, and `OPENAI_MODEL`. No model ID is assumed. Live mode uses the official OpenAI Python SDK Responses API: request extraction is a structured-output call; the resolution agent uses native function calling with parallel calls disabled. Missing configuration or a live API failure is surfaced; the app does not fall back to mock mode. Live API connectivity was not verified as it requires a user-provided key and configured model.

Responses continuation retains returned output items and associates every function result with its `call_id`. See the official OpenAI documentation for [function calling](https://developers.openai.com/api/docs/guides/function-calling), [structured outputs](https://developers.openai.com/api/docs/guides/structured-outputs), and [migrating to Responses](https://developers.openai.com/api/docs/guides/migrate-to-responses).

## Demo policy and data

The simulator policy is intentionally configurable in `app/simulator/backend.py`: paid purchase required, a 30-day window, replacement support by product, manual inspection where required, and refund calculation in integer paise. The demo clock defaults to 2025-06-09 09:00 Asia/Kolkata (`DEMO_NOW`) so fixture outcomes stay reproducible. Change it in the environment for another simulation instant.

Choose the dashboard’s demo scenarios for eligible and ambiguous replacements, missing/corrected invoice, multiple matching items, vague deadline, prior partial replacement, outside-window request, manual review, unavailable/late stock, refund assessment, or transient/persistent service failure. Failure injection is contained in the simulator; `POST /demo/failures` accepts `{"invoice_id":"INV-4821","failures":1}` on port 8001.

## API

- `POST /api/cases` with `{"complaint":"..."}`
- `POST /api/cases/{case_id}/messages` with `{"message":"..."}`
- `GET /api/cases`
- `GET /api/cases/{case_id}`
- `GET /api/cases/{case_id}/trace`
- `GET /health` on both services; `/api/docs` shows the application routes.

Case records survive application restarts in `runtime/grievance.db`. The dashboard renders user and backend text as text content, not HTML. Trace entries show operational summaries and inputs/results, not hidden model reasoning.

## Sample conversation

Complaint: “The headphones on invoice INV-4821 don't work. The customer wants a replacement delivered before Friday.”

The application requests an exact date and cutoff time (and an address if absent). Reply with, for example, “Friday 13 June 2025 at 5 PM, deliver to 12 MG Road.” The investigation then checks purchase, product, previous resolutions, policy eligibility, and stock/delivery estimates through the simulator. Its final status is a recommendation, never a transaction confirmation.

## Try these demo scenarios

In mock mode, use the built-in scenarios below rather than inventing invoice numbers. You can select them in the dashboard, or copy a complaint into the entry box. The simulator only contains these seeded invoices and products.

1. **Eligible replacement:** `The headphones on invoice INV-4821 do not work. I want a replacement, quantity 1, delivered to 12 MG Road before 2025-06-13 at 17:00.`
2. **Multiple headphone models:** `The headphones on invoice INV-MULTI do not work. Please replace 1 and deliver to 12 MG Road by 2025-06-13 at 17:00.` If asked which item, reply `SI-MULTI-QUIETPRO` or `SI-MULTI-STUDIOMAX`.
3. **Missing invoice:** `The headphones do not work. The customer wants a replacement.` Reply with `INV-4821` when asked.
4. **Wrong invoice, then correction:** `The headphones on invoice INV-NOT-FOUND do not work. Replace 1 and deliver to 12 MG Road by 2025-06-13 at 17:00.` Correct it with `INV-4821`.
5. **Ambiguous deadline:** `The headphones on invoice INV-4821 do not work. Replace 1 and deliver to 12 MG Road before Friday.` Clarify with an exact date/time, such as `by 2025-06-13 at 17:00`.
6. **Prior partial replacement:** `Replace 2 headphones on invoice INV-PARTIAL and deliver them to 12 MG Road by 2025-06-13 at 17:00.`
7. **Outside policy window:** `Refund 1 broken headphone on invoice INV-OLD.`
8. **Manual inspection:** `Replace 1 broken headphone on invoice INV-INSPECT and deliver to 12 MG Road by 2025-06-13 at 17:00.`
9. **No stock:** `Replace 1 broken headphone on invoice INV-NOSTOCK and deliver to 12 MG Road by 2025-06-13 at 17:00.`
10. **Delivery too late:** `Replace 1 broken headphone on invoice INV-LATE and deliver to 12 MG Road by 2025-06-13 at 17:00.`
11. **Refund assessment:** `Refund 1 broken headphone on invoice INV-REFUND.`
12. **Temporary service failure and recovery:** `Replace 1 broken headphone on invoice INV-SVC-TRANSIENT and deliver to 12 MG Road by 2025-06-13 at 17:00.`
13. **Persistent service failure:** `Replace 1 broken headphone on invoice INV-SVC-PERSISTENT and deliver to 12 MG Road by 2025-06-13 at 17:00.`
14. **Unsupported completion rejected:** `Replace 1 broken headphone on invoice INV-UNSUPPORTED and deliver to 12 MG Road by 2025-06-13 at 17:00.` This deliberately demonstrates evidence validation rejecting an unsupported model claim.
"# -Purchase-Grievance-Desk" 
