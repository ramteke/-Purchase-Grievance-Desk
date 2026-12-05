"""Environment-backed runtime configuration without a settings dependency."""

from __future__ import annotations

import os
from dataclasses import dataclass
from pathlib import Path


def load_dotenv_file(path: str = ".env") -> None:
    """Load simple KEY=VALUE pairs without adding a dotenv dependency."""
    env_path = Path(path)
    if not env_path.is_file():
        return
    for raw_line in env_path.read_text(encoding="utf-8").splitlines():
        line = raw_line.strip()
        if not line or line.startswith("#") or "=" not in line:
            continue
        key, value = line.split("=", 1)
        key, value = key.strip(), value.strip().strip("\"'")
        if key and key not in os.environ:
            os.environ[key] = value


@dataclass(frozen=True)
class Settings:
    provider: str = "mock"
    openai_api_key: str | None = None
    openai_model: str | None = None
    database_path: str = "./runtime/grievance.db"
    backend_base_url: str = "http://127.0.0.1:8001"
    rest_timeout_seconds: float = 3.0
    max_model_turns: int = 18
    max_tool_calls: int = 24
    max_retries: int = 2
    max_repeated_operations: int = 2
    max_elapsed_seconds: float = 20.0
    demo_now: str = "2025-06-09T09:00:00+05:30"

    @classmethod
    def from_env(cls) -> "Settings":
        load_dotenv_file()
        provider = os.getenv("GRIEVANCE_PROVIDER", "mock").strip().lower()
        if provider not in {"mock", "openai"}:
            raise ValueError("GRIEVANCE_PROVIDER must be mock or openai")
        settings = cls(
            provider=provider,
            openai_api_key=os.getenv("OPENAI_API_KEY") or None,
            openai_model=os.getenv("OPENAI_MODEL") or None,
            database_path=os.getenv("APP_DATABASE_PATH", "./runtime/grievance.db"),
            backend_base_url=os.getenv("BACKEND_BASE_URL", "http://127.0.0.1:8001").rstrip("/"),
            rest_timeout_seconds=float(os.getenv("REST_TIMEOUT_SECONDS", "3")),
            max_model_turns=int(os.getenv("MAX_MODEL_TURNS", "18")),
            max_tool_calls=int(os.getenv("MAX_TOOL_CALLS", "24")),
            max_retries=int(os.getenv("MAX_RETRIES", "2")),
            max_repeated_operations=int(os.getenv("MAX_REPEATED_OPERATIONS", "2")),
            max_elapsed_seconds=float(os.getenv("MAX_ELAPSED_SECONDS", "20")),
            demo_now=os.getenv("DEMO_NOW", "2025-06-09T09:00:00+05:30"),
        )
        if provider == "openai":
            if not settings.openai_api_key:
                raise ValueError("OPENAI_API_KEY is required when GRIEVANCE_PROVIDER=openai")
            if not settings.openai_model:
                raise ValueError("OPENAI_MODEL is required when GRIEVANCE_PROVIDER=openai")
        return settings
