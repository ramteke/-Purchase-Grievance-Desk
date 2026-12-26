"""SQLite persistence for cases, model continuation items, observations and trace."""

from __future__ import annotations

import json
import hashlib
import os
import re
import sqlite3
import threading
import uuid
from contextlib import contextmanager
from datetime import datetime, timedelta, timezone
from typing import Any, Iterator

from ..core.clock import SystemClock, format_datetime


class IdempotencyConflict(RuntimeError):
    pass


class OperationInProgress(RuntimeError):
    pass


class ConcurrentCaseUpdate(RuntimeError):
    pass


_TRACE_PRIVATE_KEY = re.compile(
    r"complaint|conversation|invoice.?id|customer.?id|address|email|phone|token|authorization|password|secret|"
    r"price|amount|refund|deduction|unit_price|claimed|prompt|user_input",
    re.IGNORECASE,
)


def _sanitize_trace_text(value: str) -> str:
    value = re.sub(r"\bINV-[A-Z0-9-]+\b", "[redacted invoice]", value, flags=re.IGNORECASE)
    value = re.sub(r"\b[A-Z0-9._%+-]+@[A-Z0-9.-]+\.[A-Z]{2,}\b", "[redacted email]", value, flags=re.IGNORECASE)
    value = re.sub(r"\bBearer\s+\S+", "Bearer [redacted]", value, flags=re.IGNORECASE)
    value = re.sub(r"\bsk-[A-Za-z0-9_-]{12,}\b", "[redacted token]", value)
    return value


def _sanitize_trace_value(value: Any, key: str = "") -> Any:
    if _TRACE_PRIVATE_KEY.search(key):
        return "[redacted]"
    if isinstance(value, dict):
        return {str(child_key): _sanitize_trace_value(child, str(child_key)) for child_key, child in value.items()}
    if isinstance(value, list):
        return [_sanitize_trace_value(child, key) for child in value]
    if isinstance(value, str):
        return _sanitize_trace_text(value)
    return value


class CaseStore:
    def __init__(self, path: str, clock: Any | None = None, case_retention_days: int = 0, trace_retention_days: int = 0):
        self.path = path
        self.clock = clock or SystemClock()
        self.case_retention_days = case_retention_days
        self.trace_retention_days = trace_retention_days
        self._lock = threading.RLock()
        parent = os.path.dirname(os.path.abspath(path))
        os.makedirs(parent, exist_ok=True)
        self._initialize()

    @contextmanager
    def connect(self) -> Iterator[sqlite3.Connection]:
        conn = sqlite3.connect(self.path, timeout=15, isolation_level="IMMEDIATE")
        conn.row_factory = sqlite3.Row
        conn.execute("PRAGMA busy_timeout=15000")
        conn.execute("PRAGMA foreign_keys=ON")
        try:
            yield conn
            conn.commit()
        except Exception:
            conn.rollback()
            raise
        finally:
            conn.close()

    def _initialize(self) -> None:
        with self.connect() as conn:
            conn.executescript(
                """
                PRAGMA journal_mode=WAL;
                CREATE TABLE IF NOT EXISTS cases (
                    case_id TEXT PRIMARY KEY,
                    status TEXT NOT NULL,
                    request_json TEXT NOT NULL,
                    selected_item_json TEXT,
                    conversation_json TEXT NOT NULL,
                    history_json TEXT NOT NULL,
                    pending_question_json TEXT,
                    counters_json TEXT NOT NULL,
                    findings_json TEXT,
                    final_json TEXT,
                    created_at TEXT NOT NULL,
                    updated_at TEXT NOT NULL,
                    version INTEGER NOT NULL DEFAULT 0,
                    record_created_at TEXT NOT NULL DEFAULT ''
                );
                CREATE TABLE IF NOT EXISTS observations (
                    observation_id TEXT PRIMARY KEY,
                    case_id TEXT NOT NULL REFERENCES cases(case_id),
                    kind TEXT NOT NULL,
                    tool_name TEXT NOT NULL,
                    arguments_json TEXT NOT NULL,
                    result_json TEXT NOT NULL,
                    succeeded INTEGER NOT NULL,
                    created_at TEXT NOT NULL,
                    operation_id TEXT,
                    outcome TEXT NOT NULL DEFAULT 'SUCCESS',
                    source TEXT NOT NULL DEFAULT 'local-backend',
                    observed_at TEXT,
                    attempts INTEGER NOT NULL DEFAULT 1
                );
                CREATE TABLE IF NOT EXISTS trace_events (
                    sequence INTEGER PRIMARY KEY AUTOINCREMENT,
                    case_id TEXT NOT NULL REFERENCES cases(case_id),
                    event_type TEXT NOT NULL,
                    source TEXT NOT NULL,
                    summary TEXT NOT NULL,
                    details_json TEXT NOT NULL,
                    duration_ms INTEGER,
                    created_at TEXT NOT NULL,
                    retention_created_at TEXT NOT NULL DEFAULT ''
                );
                CREATE TABLE IF NOT EXISTS operations (
                    sequence INTEGER PRIMARY KEY AUTOINCREMENT,
                    case_id TEXT NOT NULL REFERENCES cases(case_id),
                    fingerprint TEXT NOT NULL,
                    tool_name TEXT NOT NULL,
                    call_id TEXT NOT NULL,
                    result_json TEXT NOT NULL,
                    created_at TEXT NOT NULL,
                    invalidated INTEGER NOT NULL DEFAULT 0
                );
                CREATE TABLE IF NOT EXISTS schema_migrations (
                    migration_id TEXT PRIMARY KEY,
                    applied_at TEXT NOT NULL
                );
                CREATE INDEX IF NOT EXISTS observations_case_idx ON observations(case_id, created_at);
                CREATE INDEX IF NOT EXISTS trace_case_idx ON trace_events(case_id, sequence);
                """
            )
            self._apply_migrations(conn)
        if self.case_retention_days or self.trace_retention_days:
            self.purge_expired_records()

    @staticmethod
    def _apply_migrations(conn: sqlite3.Connection) -> None:
        conn.execute("BEGIN IMMEDIATE")
        migrations = ["001_initial_schema", "002_operations_and_retention"]
        applied = {row[0] for row in conn.execute("SELECT migration_id FROM schema_migrations")}
        if not applied:
            conn.execute("INSERT INTO schema_migrations(migration_id,applied_at) VALUES(?,?)", (migrations[0], datetime.now(timezone.utc).isoformat()))
            applied.add(migrations[0])
        if migrations[1] in applied:
            return
        case_columns = {row["name"] for row in conn.execute("PRAGMA table_info(cases)")}
        if "record_created_at" not in case_columns:
            conn.execute("ALTER TABLE cases ADD COLUMN record_created_at TEXT NOT NULL DEFAULT ''")
        conn.execute("UPDATE cases SET record_created_at=? WHERE record_created_at=''", (datetime.now(timezone.utc).isoformat(),))
        trace_columns = {row["name"] for row in conn.execute("PRAGMA table_info(trace_events)")}
        if "retention_created_at" not in trace_columns:
            conn.execute("ALTER TABLE trace_events ADD COLUMN retention_created_at TEXT NOT NULL DEFAULT ''")
        conn.execute("UPDATE trace_events SET retention_created_at=? WHERE retention_created_at=''", (datetime.now(timezone.utc).isoformat(),))
        observation_columns = {row["name"] for row in conn.execute("PRAGMA table_info(observations)")}
        definitions = {
            "operation_id": "TEXT",
            "outcome": "TEXT NOT NULL DEFAULT 'SUCCESS'",
            "source": "TEXT NOT NULL DEFAULT 'local-backend'",
            "observed_at": "TEXT",
            "attempts": "INTEGER NOT NULL DEFAULT 1",
        }
        for name, definition in definitions.items():
            if name not in observation_columns:
                conn.execute(f"ALTER TABLE observations ADD COLUMN {name} {definition}")
        operation_columns = {row["name"] for row in conn.execute("PRAGMA table_info(operations)")}
        if "invalidated" not in operation_columns:
            conn.execute("ALTER TABLE operations ADD COLUMN invalidated INTEGER NOT NULL DEFAULT 0")
        conn.execute("""CREATE TABLE IF NOT EXISTS case_locks (
            case_id TEXT PRIMARY KEY,
            owner_token TEXT NOT NULL,
            expires_at TEXT NOT NULL
        )""")
        conn.execute("""CREATE TABLE IF NOT EXISTS idempotency_requests (
            idempotency_key TEXT PRIMARY KEY,
            operation_scope TEXT NOT NULL,
            request_fingerprint TEXT NOT NULL,
            case_id TEXT,
            status TEXT NOT NULL,
            response_json TEXT,
            lease_expires_at TEXT NOT NULL,
            created_at TEXT NOT NULL,
            updated_at TEXT NOT NULL
        )""")
        conn.execute("INSERT INTO schema_migrations(migration_id,applied_at) VALUES(?,?)", (migrations[1], datetime.now(timezone.utc).isoformat()))

    def purge_expired_records(self) -> dict[str, int]:
        now = datetime.now(timezone.utc)
        deleted_cases = deleted_traces = 0
        with self._lock, self.connect() as conn:
            if self.case_retention_days > 0:
                cutoff = (now - timedelta(days=self.case_retention_days)).isoformat()
                case_ids = [row[0] for row in conn.execute("SELECT case_id FROM cases WHERE record_created_at < ?", (cutoff,))]
                for case_id in case_ids:
                    conn.execute("DELETE FROM trace_events WHERE case_id=?", (case_id,))
                    conn.execute("DELETE FROM observations WHERE case_id=?", (case_id,))
                    conn.execute("DELETE FROM operations WHERE case_id=?", (case_id,))
                    conn.execute("DELETE FROM case_locks WHERE case_id=?", (case_id,))
                    conn.execute("DELETE FROM idempotency_requests WHERE case_id=?", (case_id,))
                    conn.execute("DELETE FROM cases WHERE case_id=?", (case_id,))
                deleted_cases = len(case_ids)
            if self.trace_retention_days > 0:
                cutoff = (now - timedelta(days=self.trace_retention_days)).isoformat()
                cursor = conn.execute("DELETE FROM trace_events WHERE retention_created_at < ?", (cutoff,))
                deleted_traces = cursor.rowcount
        return {"cases": deleted_cases, "trace_events": deleted_traces}

    def now(self) -> str:
        return format_datetime(self.clock.now())

    @staticmethod
    def _dump(value: Any) -> str:
        return json.dumps(value, ensure_ascii=False, separators=(",", ":"))

    @staticmethod
    def _load(value: str | None, default: Any = None) -> Any:
        return json.loads(value) if value else default

    def create_case(self, case_id: str, complaint: str, request: dict, idempotency_key: str | None = None) -> dict:
        now = self.now()
        record_created_at = datetime.now(timezone.utc).isoformat()
        with self._lock, self.connect() as conn:
            conn.execute(
                "INSERT INTO cases(case_id,status,request_json,selected_item_json,conversation_json,history_json,pending_question_json,counters_json,created_at,updated_at,record_created_at) VALUES(?,?,?,?,?,?,?,?,?,?,?)",
                (case_id, "IN_PROGRESS", self._dump(request), None, self._dump([{"role": "user", "content": complaint}]), "[]", None,
                 self._dump({"model_turns": 0, "agent_turns": 0, "tool_calls": 0, "retries": 0, "elapsed_seconds": 0, "operations": {}}), now, now, record_created_at),
            )
            if idempotency_key:
                cursor = conn.execute("UPDATE idempotency_requests SET case_id=?,updated_at=? WHERE idempotency_key=? AND status='IN_PROGRESS'",
                                      (case_id, datetime.now(timezone.utc).isoformat(), idempotency_key))
                if cursor.rowcount != 1:
                    raise IdempotencyConflict("Case creation lost its idempotency reservation.")
            self._add_trace(conn, case_id, "case_created", "application", "A grievance case was created", {"complaint": complaint})
        return self.get_case(case_id)

    def get_case(self, case_id: str) -> dict | None:
        with self.connect() as conn:
            row = conn.execute("SELECT * FROM cases WHERE case_id=?", (case_id,)).fetchone()
            if row is None:
                return None
            case = dict(row)
            for column, key, default in [
                ("request_json", "request", {}), ("selected_item_json", "selected_item", None),
                ("conversation_json", "conversation", []), ("history_json", "history", []),
                ("pending_question_json", "pending_question", None), ("counters_json", "counters", {}),
                ("findings_json", "findings", None), ("final_json", "final", None),
            ]:
                case[key] = self._load(case.pop(column), default)
            return case

    def list_cases(self) -> list[dict]:
        with self.connect() as conn:
            rows = conn.execute("SELECT case_id,status,request_json,created_at,updated_at FROM cases ORDER BY updated_at DESC").fetchall()
            return [{"case_id": r["case_id"], "status": r["status"], "request": self._load(r["request_json"], {}),
                     "created_at": r["created_at"], "updated_at": r["updated_at"]} for r in rows]

    def update_case(self, case_id: str, **fields: Any) -> None:
        columns = {
            "status": "status", "request": "request_json", "selected_item": "selected_item_json",
            "conversation": "conversation_json", "history": "history_json", "pending_question": "pending_question_json",
            "counters": "counters_json", "findings": "findings_json", "final": "final_json",
        }
        assignments: list[str] = []
        values: list[Any] = []
        for key, value in fields.items():
            if key not in columns:
                raise ValueError(f"unknown case field: {key}")
            assignments.append(f"{columns[key]}=?")
            values.append(self._dump(value) if key != "status" else value)
        assignments.extend(["updated_at=?", "version=version+1"])
        values.extend([self.now(), case_id])
        with self._lock, self.connect() as conn:
            conn.execute("BEGIN IMMEDIATE")
            current = conn.execute("SELECT status,version FROM cases WHERE case_id=?", (case_id,)).fetchone()
            if current is None:
                raise KeyError(case_id)
            old_status = current["status"]
            new_status = fields.get("status", old_status)
            transitions = {
                "IN_PROGRESS": {"IN_PROGRESS", "NEEDS_INFORMATION", "COMPLETED", "ESCALATED", "FAILED"},
                "NEEDS_INFORMATION": {"IN_PROGRESS", "NEEDS_INFORMATION", "ESCALATED", "FAILED"},
                "COMPLETED": {"IN_PROGRESS", "COMPLETED"},
                "ESCALATED": {"IN_PROGRESS", "ESCALATED"},
                "FAILED": {"IN_PROGRESS", "FAILED"},
            }
            if new_status not in transitions.get(old_status, set()):
                raise ValueError(f"Case cannot transition from {old_status} to {new_status}.")
            cursor = conn.execute(f"UPDATE cases SET {', '.join(assignments)} WHERE case_id=?", values)
            if cursor.rowcount != 1:
                raise KeyError(case_id)
            if new_status != old_status:
                self._add_trace(conn, case_id, "case_state_transition", "application",
                                f"Case state changed from {old_status} to {new_status}",
                                {"from": old_status, "to": new_status})

    def acquire_case_lock(self, case_id: str, owner_token: str, lease_seconds: float) -> bool:
        now = datetime.now(timezone.utc)
        expires = (now + timedelta(seconds=max(30.0, lease_seconds))).isoformat()
        with self._lock, self.connect() as conn:
            conn.execute("BEGIN IMMEDIATE")
            existing = conn.execute("SELECT owner_token,expires_at FROM case_locks WHERE case_id=?", (case_id,)).fetchone()
            if existing and existing["expires_at"] > now.isoformat() and existing["owner_token"] != owner_token:
                return False
            conn.execute("""INSERT INTO case_locks(case_id,owner_token,expires_at) VALUES(?,?,?)
                ON CONFLICT(case_id) DO UPDATE SET owner_token=excluded.owner_token,expires_at=excluded.expires_at""",
                (case_id, owner_token, expires))
            return True

    def release_case_lock(self, case_id: str, owner_token: str) -> None:
        with self._lock, self.connect() as conn:
            conn.execute("DELETE FROM case_locks WHERE case_id=? AND owner_token=?", (case_id, owner_token))

    def begin_idempotent_request(self, idempotency_key: str, operation_scope: str, payload: dict, lease_seconds: float = 600) -> dict | None:
        fingerprint = hashlib.sha256(self._dump({"scope": operation_scope, "payload": payload}).encode("utf-8")).hexdigest()
        now = datetime.now(timezone.utc)
        lease_expires = (now + timedelta(seconds=max(30.0, lease_seconds))).isoformat()
        with self._lock, self.connect() as conn:
            conn.execute("BEGIN IMMEDIATE")
            existing = conn.execute("SELECT * FROM idempotency_requests WHERE idempotency_key=?", (idempotency_key,)).fetchone()
            if existing:
                if existing["operation_scope"] != operation_scope or existing["request_fingerprint"] != fingerprint:
                    raise IdempotencyConflict("Idempotency key was already used for a different request.")
                if existing["status"] == "COMPLETED" and existing["response_json"]:
                    return self._load(existing["response_json"])
                if existing["status"] in {"COMPLETED", "FAILED"} and existing["case_id"]:
                    return {"_case_id_replay": existing["case_id"]}
                if existing["status"] == "IN_PROGRESS":
                    if existing["lease_expires_at"] > now.isoformat():
                        raise OperationInProgress("This request is already being processed.")
                    if existing["case_id"]:
                        case = self.get_case(existing["case_id"])
                        if case is not None:
                            return {"_case_id_replay": existing["case_id"]}
                conn.execute("""UPDATE idempotency_requests SET status='IN_PROGRESS',response_json=NULL,
                    lease_expires_at=?,updated_at=? WHERE idempotency_key=?""",
                    (lease_expires, now.isoformat(), idempotency_key))
                return None
            conn.execute("""INSERT INTO idempotency_requests(idempotency_key,operation_scope,request_fingerprint,
                status,lease_expires_at,created_at,updated_at) VALUES(?,?,?,'IN_PROGRESS',?,?,?)""",
                (idempotency_key, operation_scope, fingerprint, lease_expires, now.isoformat(), now.isoformat()))
            return None

    def bind_idempotent_request_case(self, idempotency_key: str, case_id: str) -> None:
        with self._lock, self.connect() as conn:
            conn.execute("UPDATE idempotency_requests SET case_id=?,updated_at=? WHERE idempotency_key=? AND status='IN_PROGRESS'",
                         (case_id, datetime.now(timezone.utc).isoformat(), idempotency_key))

    def complete_idempotent_request(self, idempotency_key: str, response: dict) -> None:
        with self._lock, self.connect() as conn:
            conn.execute("UPDATE idempotency_requests SET status='COMPLETED',response_json=?,updated_at=? WHERE idempotency_key=?",
                         (self._dump(response), datetime.now(timezone.utc).isoformat(), idempotency_key))

    def fail_idempotent_request(self, idempotency_key: str) -> None:
        with self._lock, self.connect() as conn:
            conn.execute("UPDATE idempotency_requests SET status='FAILED',updated_at=? WHERE idempotency_key=?",
                         (datetime.now(timezone.utc).isoformat(), idempotency_key))

    def append_conversation(self, case_id: str, role: str, content: str) -> None:
        case = self.get_case(case_id)
        if case is None:
            raise KeyError(case_id)
        case["conversation"].append({"role": role, "content": content})
        self.update_case(case_id, conversation=case["conversation"])

    def append_idempotent_message(self, case_id: str, content: str, idempotency_key: str) -> None:
        """Commit the accepted customer message and its replay binding in one SQLite transaction."""
        with self._lock, self.connect() as conn:
            conn.execute("BEGIN IMMEDIATE")
            row = conn.execute("SELECT conversation_json FROM cases WHERE case_id=?", (case_id,)).fetchone()
            if row is None:
                raise KeyError(case_id)
            conversation = self._load(row["conversation_json"], [])
            conversation.append({"role": "user", "content": content})
            conn.execute("UPDATE cases SET conversation_json=?,updated_at=?,version=version+1 WHERE case_id=?",
                         (self._dump(conversation), self.now(), case_id))
            cursor = conn.execute("UPDATE idempotency_requests SET case_id=?,updated_at=? WHERE idempotency_key=? AND status='IN_PROGRESS'",
                                  (case_id, datetime.now(timezone.utc).isoformat(), idempotency_key))
            if cursor.rowcount != 1:
                raise IdempotencyConflict("Clarification lost its idempotency reservation.")
            self._add_trace(conn, case_id, "clarification_received", "application", "A customer clarification was accepted", {"message": content})

    def append_history(self, case_id: str, items: list[dict]) -> None:
        case = self.get_case(case_id)
        if case is None:
            raise KeyError(case_id)
        self.update_case(case_id, history=case["history"] + items)

    def add_observation(self, case_id: str, observation_id: str, kind: str, tool_name: str, arguments: dict,
                        result: dict, succeeded: bool, operation: dict | None = None) -> None:
        metadata = operation or {}
        with self._lock, self.connect() as conn:
            conn.execute(
                """INSERT INTO observations(observation_id,case_id,kind,tool_name,arguments_json,result_json,succeeded,
                created_at,operation_id,outcome,source,observed_at,attempts) VALUES(?,?,?,?,?,?,?,?,?,?,?,?,?)""",
                (observation_id, case_id, kind, tool_name, self._dump(arguments), self._dump(result), int(succeeded), self.now(),
                 metadata.get("operation_id"), metadata.get("outcome", "SUCCESS" if succeeded else "BUSINESS_REJECTION"),
                 metadata.get("source", "local-backend"), metadata.get("observed_at"), int(metadata.get("attempts", 1))),
            )
            self._add_trace(conn, case_id, "tool_result", "backend", f"{tool_name} returned {'success' if succeeded else 'failure'}", {
                "observation_id": observation_id, "tool_name": tool_name, "arguments": arguments,
                "result": result, "succeeded": succeeded, **metadata,
            }, duration_ms=metadata.get("duration_ms"))

    def observations(self, case_id: str) -> list[dict]:
        with self.connect() as conn:
            rows = conn.execute("SELECT * FROM observations WHERE case_id=? ORDER BY created_at, observation_id", (case_id,)).fetchall()
            return [{"observation_id": r["observation_id"], "kind": r["kind"], "tool_name": r["tool_name"],
                     "arguments": self._load(r["arguments_json"], {}), "result": self._load(r["result_json"], {}),
                     "succeeded": bool(r["succeeded"]), "created_at": r["created_at"],
                     "operation_id": r["operation_id"], "outcome": r["outcome"], "source": r["source"],
                     "observed_at": r["observed_at"], "attempts": r["attempts"]} for r in rows]

    def invalidate_observations(self, case_id: str, kinds: set[str], reason: str) -> int:
        with self._lock, self.connect() as conn:
            rows = conn.execute("SELECT observation_id,kind FROM observations WHERE case_id=?", (case_id,)).fetchall()
            ids = [r["observation_id"] for r in rows if r["kind"] in kinds]
            if ids:
                conn.executemany("DELETE FROM observations WHERE observation_id=?", [(item,) for item in ids])
                operation_rows = conn.execute("SELECT sequence,result_json FROM operations WHERE case_id=?", (case_id,)).fetchall()
                operation_ids = []
                for operation in operation_rows:
                    result = self._load(operation["result_json"], {})
                    if result.get("observation_id") in ids:
                        operation_ids.append(operation["sequence"])
                if operation_ids:
                    conn.executemany("UPDATE operations SET invalidated=1 WHERE sequence=?", [(item,) for item in operation_ids])
            else:
                operation_ids = []
            self._add_trace(conn, case_id, "evidence_invalidated", "application", reason,
                            {"kinds": sorted(kinds), "observation_ids": ids, "operation_sequences": operation_ids})
            return len(ids)

    def invalidate_retryable_observations(self, case_id: str) -> int:
        """Remove only failed transient/invalid observations before an explicit resume."""
        with self._lock, self.connect() as conn:
            rows = conn.execute("""SELECT observation_id,tool_name,operation_id,outcome FROM observations
                WHERE case_id=?""", (case_id,)).fetchall()
            retryable = [row for row in rows if row["outcome"] in {"TEMPORARY_FAILURE", "INVALID_RESPONSE"}]
            for row in retryable:
                conn.execute("DELETE FROM observations WHERE observation_id=?", (row["observation_id"],))
                if row["operation_id"]:
                    conn.execute("UPDATE operations SET invalidated=1 WHERE case_id=? AND call_id=?", (case_id, row["operation_id"]))
            if retryable:
                self._add_trace(conn, case_id, "retryable_evidence_invalidated", "application",
                                "An explicit resume cleared failed read observations for a new bounded attempt",
                                {"observation_ids": [row["observation_id"] for row in retryable],
                                 "tools": sorted({row["tool_name"] for row in retryable})})
            return len(retryable)

    def add_operation(self, case_id: str, fingerprint: str, tool_name: str, call_id: str, result: dict) -> None:
        with self._lock, self.connect() as conn:
            conn.execute("INSERT INTO operations(case_id,fingerprint,tool_name,call_id,result_json,created_at) VALUES(?,?,?,?,?,?)",
                         (case_id, fingerprint, tool_name, call_id, self._dump(result), self.now()))

    def operation_count(self, case_id: str, fingerprint: str) -> int:
        with self.connect() as conn:
            return int(conn.execute("SELECT COUNT(*) FROM operations WHERE case_id=? AND fingerprint=? AND invalidated=0",
                                    (case_id, fingerprint)).fetchone()[0])

    def add_trace(self, case_id: str, event_type: str, source: str, summary: str, details: dict | None = None, duration_ms: int | None = None) -> None:
        with self._lock, self.connect() as conn:
            self._add_trace(conn, case_id, event_type, source, summary, details or {}, duration_ms)

    def _add_trace(self, conn: sqlite3.Connection, case_id: str, event_type: str, source: str, summary: str, details: dict, duration_ms: int | None = None) -> None:
        conn.execute("""INSERT INTO trace_events(case_id,event_type,source,summary,details_json,duration_ms,created_at,retention_created_at)
            VALUES(?,?,?,?,?,?,?,?)""",
            (case_id, event_type, source, _sanitize_trace_text(summary), self._dump(_sanitize_trace_value(details)),
             duration_ms, self.now(), datetime.now(timezone.utc).isoformat()))

    def trace(self, case_id: str) -> list[dict]:
        with self.connect() as conn:
            rows = conn.execute("SELECT * FROM trace_events WHERE case_id=? ORDER BY sequence", (case_id,)).fetchall()
            return [{"sequence": r["sequence"], "event_type": r["event_type"], "source": r["source"], "summary": r["summary"],
                     "details": self._load(r["details_json"], {}), "duration_ms": r["duration_ms"], "created_at": r["created_at"]} for r in rows]
