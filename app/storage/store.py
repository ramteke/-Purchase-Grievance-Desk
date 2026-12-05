"""SQLite persistence for cases, model continuation items, observations and trace."""

from __future__ import annotations

import json
import os
import sqlite3
import threading
from contextlib import contextmanager
from datetime import datetime
from typing import Any, Iterator

from ..core.clock import SystemClock, format_datetime


class CaseStore:
    def __init__(self, path: str, clock: Any | None = None):
        self.path = path
        self.clock = clock or SystemClock()
        self._lock = threading.RLock()
        parent = os.path.dirname(os.path.abspath(path))
        os.makedirs(parent, exist_ok=True)
        self._initialize()

    @contextmanager
    def connect(self) -> Iterator[sqlite3.Connection]:
        conn = sqlite3.connect(self.path, timeout=15, isolation_level="IMMEDIATE")
        conn.row_factory = sqlite3.Row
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
                    version INTEGER NOT NULL DEFAULT 0
                );
                CREATE TABLE IF NOT EXISTS observations (
                    observation_id TEXT PRIMARY KEY,
                    case_id TEXT NOT NULL REFERENCES cases(case_id),
                    kind TEXT NOT NULL,
                    tool_name TEXT NOT NULL,
                    arguments_json TEXT NOT NULL,
                    result_json TEXT NOT NULL,
                    succeeded INTEGER NOT NULL,
                    created_at TEXT NOT NULL
                );
                CREATE TABLE IF NOT EXISTS trace_events (
                    sequence INTEGER PRIMARY KEY AUTOINCREMENT,
                    case_id TEXT NOT NULL REFERENCES cases(case_id),
                    event_type TEXT NOT NULL,
                    source TEXT NOT NULL,
                    summary TEXT NOT NULL,
                    details_json TEXT NOT NULL,
                    duration_ms INTEGER,
                    created_at TEXT NOT NULL
                );
                CREATE TABLE IF NOT EXISTS operations (
                    sequence INTEGER PRIMARY KEY AUTOINCREMENT,
                    case_id TEXT NOT NULL REFERENCES cases(case_id),
                    fingerprint TEXT NOT NULL,
                    tool_name TEXT NOT NULL,
                    call_id TEXT NOT NULL,
                    result_json TEXT NOT NULL,
                    created_at TEXT NOT NULL
                );
                CREATE INDEX IF NOT EXISTS observations_case_idx ON observations(case_id, created_at);
                CREATE INDEX IF NOT EXISTS trace_case_idx ON trace_events(case_id, sequence);
                """
            )

    def now(self) -> str:
        return format_datetime(self.clock.now())

    @staticmethod
    def _dump(value: Any) -> str:
        return json.dumps(value, ensure_ascii=False, separators=(",", ":"))

    @staticmethod
    def _load(value: str | None, default: Any = None) -> Any:
        return json.loads(value) if value else default

    def create_case(self, case_id: str, complaint: str, request: dict) -> dict:
        now = self.now()
        with self._lock, self.connect() as conn:
            conn.execute(
                "INSERT INTO cases(case_id,status,request_json,selected_item_json,conversation_json,history_json,pending_question_json,counters_json,created_at,updated_at) VALUES(?,?,?,?,?,?,?,?,?,?)",
                (case_id, "IN_PROGRESS", self._dump(request), None, self._dump([{"role": "user", "content": complaint}]), "[]", None,
                 self._dump({"model_turns": 0, "tool_calls": 0, "retries": 0, "elapsed_seconds": 0, "operations": {}}), now, now),
            )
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
            cursor = conn.execute(f"UPDATE cases SET {', '.join(assignments)} WHERE case_id=?", values)
            if cursor.rowcount != 1:
                raise KeyError(case_id)

    def append_conversation(self, case_id: str, role: str, content: str) -> None:
        case = self.get_case(case_id)
        if case is None:
            raise KeyError(case_id)
        case["conversation"].append({"role": role, "content": content})
        self.update_case(case_id, conversation=case["conversation"])

    def append_history(self, case_id: str, items: list[dict]) -> None:
        case = self.get_case(case_id)
        if case is None:
            raise KeyError(case_id)
        self.update_case(case_id, history=case["history"] + items)

    def add_observation(self, case_id: str, observation_id: str, kind: str, tool_name: str, arguments: dict, result: dict, succeeded: bool) -> None:
        with self._lock, self.connect() as conn:
            conn.execute(
                "INSERT INTO observations(observation_id,case_id,kind,tool_name,arguments_json,result_json,succeeded,created_at) VALUES(?,?,?,?,?,?,?,?)",
                (observation_id, case_id, kind, tool_name, self._dump(arguments), self._dump(result), int(succeeded), self.now()),
            )
            self._add_trace(conn, case_id, "tool_result", "backend", f"{tool_name} returned {'success' if succeeded else 'failure'}", {
                "observation_id": observation_id, "tool_name": tool_name, "arguments": arguments, "result": result, "succeeded": succeeded,
            })

    def observations(self, case_id: str) -> list[dict]:
        with self.connect() as conn:
            rows = conn.execute("SELECT * FROM observations WHERE case_id=? ORDER BY created_at, observation_id", (case_id,)).fetchall()
            return [{"observation_id": r["observation_id"], "kind": r["kind"], "tool_name": r["tool_name"],
                     "arguments": self._load(r["arguments_json"], {}), "result": self._load(r["result_json"], {}),
                     "succeeded": bool(r["succeeded"]), "created_at": r["created_at"]} for r in rows]

    def invalidate_observations(self, case_id: str, kinds: set[str], reason: str) -> int:
        with self._lock, self.connect() as conn:
            rows = conn.execute("SELECT observation_id,kind FROM observations WHERE case_id=?", (case_id,)).fetchall()
            ids = [r["observation_id"] for r in rows if r["kind"] in kinds]
            if ids:
                conn.executemany("DELETE FROM observations WHERE observation_id=?", [(item,) for item in ids])
                conn.executemany("DELETE FROM operations WHERE case_id=? AND fingerprint IN (SELECT fingerprint FROM operations WHERE case_id=?)", [(case_id, case_id)])
            self._add_trace(conn, case_id, "evidence_invalidated", "application", reason, {"kinds": sorted(kinds), "observation_ids": ids})
            return len(ids)

    def add_operation(self, case_id: str, fingerprint: str, tool_name: str, call_id: str, result: dict) -> None:
        with self._lock, self.connect() as conn:
            conn.execute("INSERT INTO operations(case_id,fingerprint,tool_name,call_id,result_json,created_at) VALUES(?,?,?,?,?,?)",
                         (case_id, fingerprint, tool_name, call_id, self._dump(result), self.now()))

    def operation_count(self, case_id: str, fingerprint: str) -> int:
        with self.connect() as conn:
            return int(conn.execute("SELECT COUNT(*) FROM operations WHERE case_id=? AND fingerprint=?", (case_id, fingerprint)).fetchone()[0])

    def add_trace(self, case_id: str, event_type: str, source: str, summary: str, details: dict | None = None, duration_ms: int | None = None) -> None:
        with self._lock, self.connect() as conn:
            self._add_trace(conn, case_id, event_type, source, summary, details or {}, duration_ms)

    def _add_trace(self, conn: sqlite3.Connection, case_id: str, event_type: str, source: str, summary: str, details: dict, duration_ms: int | None = None) -> None:
        conn.execute("INSERT INTO trace_events(case_id,event_type,source,summary,details_json,duration_ms,created_at) VALUES(?,?,?,?,?,?,?)",
                     (case_id, event_type, source, summary, self._dump(details), duration_ms, self.now()))

    def trace(self, case_id: str) -> list[dict]:
        with self.connect() as conn:
            rows = conn.execute("SELECT * FROM trace_events WHERE case_id=? ORDER BY sequence", (case_id,)).fetchall()
            return [{"sequence": r["sequence"], "event_type": r["event_type"], "source": r["source"], "summary": r["summary"],
                     "details": self._load(r["details_json"], {}), "duration_ms": r["duration_ms"], "created_at": r["created_at"]} for r in rows]
