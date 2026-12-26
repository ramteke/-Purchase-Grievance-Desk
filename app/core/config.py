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
    provider: str = "ollama"
    ollama_base_url: str = "http://localhost:11434"
    ollama_model: str = "qwen3:1.7b"
    ollama_timeout_seconds: float = 180.0
    openai_api_key: str = ""
    openai_model: str = ""
    chatgpt_model: str = ""
    chatgpt_credentials_path: str = "./runtime/chatgpt-auth.json"
    app_port: int = 8000
    database_path: str = "./runtime/grievance.db"
    backend_base_url: str = "http://127.0.0.1:8001"
    rest_timeout_seconds: float = 3.0
    max_model_turns: int = 18
    max_tool_calls: int = 24
    max_retries: int = 2
    max_repeated_operations: int = 2
    max_elapsed_seconds: float = 300.0
    demo_now: str = "2025-06-09T09:00:00+05:30"
    case_retention_days: int = 0
    trace_retention_days: int = 0

    @classmethod
    def from_env(cls) -> "Settings":
        load_dotenv_file()
        provider = os.getenv("GRIEVANCE_PROVIDER", "ollama").strip().lower()
        if provider not in {"ollama", "openai", "chatgpt", "deterministic", "test-harness"}:
            raise ValueError("GRIEVANCE_PROVIDER must be ollama, openai, chatgpt, deterministic, or test-harness")
        settings = cls(
            provider=provider,
            ollama_base_url=os.getenv("OLLAMA_BASE_URL", "http://localhost:11434").rstrip("/"),
            ollama_model=os.getenv("OLLAMA_MODEL", "qwen3:1.7b").strip(),
            ollama_timeout_seconds=float(os.getenv("OLLAMA_TIMEOUT_SECONDS", "180")),
            openai_api_key=os.getenv("OPENAI_API_KEY", "").strip(),
            openai_model=os.getenv("OPENAI_MODEL", "").strip(),
            chatgpt_model=os.getenv("CHATGPT_MODEL", "").strip(),
            chatgpt_credentials_path=os.getenv("CHATGPT_CREDENTIALS_PATH", "./runtime/chatgpt-auth.json"),
            app_port=int(os.getenv("APP_PORT", "8000")),
            database_path=os.getenv("APP_DATABASE_PATH", "./runtime/grievance.db"),
            backend_base_url=os.getenv("BACKEND_BASE_URL", "http://127.0.0.1:8001").rstrip("/"),
            rest_timeout_seconds=float(os.getenv("REST_TIMEOUT_SECONDS", "3")),
            max_model_turns=int(os.getenv("MAX_MODEL_TURNS", "18")),
            max_tool_calls=int(os.getenv("MAX_TOOL_CALLS", "24")),
            max_retries=int(os.getenv("MAX_RETRIES", "2")),
            max_repeated_operations=int(os.getenv("MAX_REPEATED_OPERATIONS", "2")),
            max_elapsed_seconds=float(os.getenv("MAX_ELAPSED_SECONDS", "300")),
            demo_now=os.getenv("DEMO_NOW", "2025-06-09T09:00:00+05:30"),
            case_retention_days=int(os.getenv("CASE_RETENTION_DAYS", "0")),
            trace_retention_days=int(os.getenv("TRACE_RETENTION_DAYS", "0")),
        )
        if not 0 <= settings.case_retention_days <= 36500 or not 0 <= settings.trace_retention_days <= 36500:
            raise ValueError("CASE_RETENTION_DAYS and TRACE_RETENTION_DAYS must be between 0 and 36500")
        if not 0.1 <= settings.ollama_timeout_seconds <= 600 or not 0.1 <= settings.rest_timeout_seconds <= 60:
            raise ValueError("OLLAMA_TIMEOUT_SECONDS or REST_TIMEOUT_SECONDS is outside its supported range")
        if settings.max_model_turns < 1 or settings.max_tool_calls < 1 or settings.max_retries < 0 or settings.max_repeated_operations < 1 or settings.max_elapsed_seconds <= 0:
            raise ValueError("Investigation limits must be positive, with retries non-negative")
        return settings
