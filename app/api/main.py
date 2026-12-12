"""FastAPI application and dashboard API using local Ollama inference."""

from pathlib import Path
from typing import Any

from fastapi import FastAPI, HTTPException, Request
from fastapi.responses import FileResponse, JSONResponse
from fastapi.staticfiles import StaticFiles

from ..core.clock import FixedClock, parse_datetime
from ..core.config import Settings
from ..agent.runtime import GrievanceRuntime, make_provider
from ..integrations.rest_client import BackendClient
from ..storage.store import CaseStore
from ..contracts.validation import ValidationError
from .. import test_harness

settings = Settings.from_env()
app_clock = FixedClock(parse_datetime(settings.demo_now))
store = CaseStore(settings.database_path, app_clock)
provider = make_provider(settings)
runtime = GrievanceRuntime(store, provider, BackendClient(settings.backend_base_url, settings.rest_timeout_seconds), settings)
app = FastAPI(title="Purchase Grievance System", docs_url="/api/docs")
STATIC_DIR = Path(__file__).parent.parent / "static"
app.mount("/static", StaticFiles(directory=STATIC_DIR), name="static")


async def read_json_object(request: Request) -> dict:
    try:
        data = await request.json()
    except Exception as exc:
        raise HTTPException(status_code=400, detail="Request body must be valid JSON") from exc
    if not isinstance(data, dict):
        raise HTTPException(status_code=400, detail="Request body must be a JSON object")
    return data


@app.get("/")
def dashboard() -> FileResponse:
    return FileResponse(STATIC_DIR / "index.html")


@app.get("/health")
@app.get("/api/health")
def health() -> dict:
    return {"status": "ok", "service": "purchase-grievance-app", "provider": settings.provider}


@app.get("/api/config")
def config() -> dict:
    return {
        "provider": settings.provider,
        "model": settings.ollama_model if settings.provider == "ollama" else None,
        "test_harness": settings.provider == "test-harness",
        "example_count": len(test_harness.EXAMPLES) if settings.provider == "test-harness" else 0,
        "demo_timezone": "Asia/Kolkata",
    }


@app.get("/api/scenarios")
def scenarios() -> dict:
    return {"scenarios": test_harness.list_examples()}


@app.post("/api/cases")
async def create_case(request: Request) -> Any:
    body = await read_json_object(request)
    if settings.provider == "test-harness":
        example_id = body.get("example_id")
        if not isinstance(example_id, str):
            raise HTTPException(status_code=422, detail="Choose a preloaded example complaint in fast test-harness mode")
        try:
            return test_harness.create_case(store, example_id)
        except KeyError as exc:
            raise HTTPException(status_code=404, detail="Test example not found") from exc
    try:
        return runtime.create_case(body.get("complaint"))
    except ValidationError as exc:
        raise HTTPException(status_code=422, detail=exc.issues) from exc
    except RuntimeError as exc:
        raise HTTPException(status_code=503, detail=str(exc)) from exc


@app.post("/api/cases/{case_id}/messages")
async def send_message(case_id: str, request: Request) -> Any:
    body = await read_json_object(request)
    if settings.provider == "test-harness":
        try:
            message = body.get("message")
            if not isinstance(message, str) or not message.strip():
                raise ValidationError("message is required")
            return test_harness.respond_to_case(store, case_id, message.strip())
        except KeyError as exc:
            raise HTTPException(status_code=404, detail="Case not found") from exc
        except ValueError as exc:
            raise HTTPException(status_code=409, detail=str(exc)) from exc
    try:
        return runtime.message(case_id, body.get("message"))
    except KeyError as exc:
        raise HTTPException(status_code=404, detail="Case not found") from exc
    except ValidationError as exc:
        raise HTTPException(status_code=422, detail=exc.issues) from exc
    except RuntimeError as exc:
        raise HTTPException(status_code=409, detail=str(exc)) from exc


@app.get("/api/cases")
def list_cases() -> dict:
    return {"cases": store.list_cases()}


@app.get("/api/cases/{case_id}")
def get_case(case_id: str) -> dict:
    if store.get_case(case_id) is None:
        raise HTTPException(status_code=404, detail="Case not found")
    return runtime._public_case(case_id)


@app.get("/api/cases/{case_id}/trace")
def get_trace(case_id: str) -> dict:
    if store.get_case(case_id) is None:
        raise HTTPException(status_code=404, detail="Case not found")
    return {"case_id": case_id, "events": store.trace(case_id), "observations": store.observations(case_id)}


@app.exception_handler(Exception)
async def unhandled_exception_handler(request: Request, exc: Exception) -> JSONResponse:
    return JSONResponse(status_code=500, content={"detail": "Internal application error"})
