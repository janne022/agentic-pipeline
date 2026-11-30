"""Deterministic fake ``codex app-server`` replaying only recorded message shapes.

Shapes come from scripts/probe_codex_app_server.py and docs/portable-harness-delegation.md.
A status string the probes never recorded (an in-progress turn) is spelled
``"inProgress"`` here only as a placeholder: the adapter must not rely on it.
"""
from __future__ import annotations

from typing import Any, Mapping

from agentic_pipeline.codex_adapter import CodexAdapterError

THREAD = "thr_conformance1"
TURN = "turn_conformance1"


class FakeAppServer:
    def __init__(self) -> None:
        self.log: list[tuple[str, dict[str, Any]]] = []
        self.rejected: list[tuple[Any, str]] = []
        self.events: list[dict[str, Any]] = []
        self.is_alive = True
        self.threads_started = 0
        self.turn_status = "inProgress"
        self.items: list[dict[str, Any]] = []
        self.rows_override: Any = None
        self.fail_methods: set[str] = set()
        self.thread_ephemeral = False

    def methods(self) -> list[str]:
        return [method for method, _ in self.log]

    def request(self, method: str, params: Mapping[str, Any]) -> Any:
        self.log.append((method, dict(params)))
        if method in self.fail_methods:
            raise CodexAdapterError("native_error", f"{method} returned an error reply")
        if method == "initialize":
            return {}
        if method == "thread/start":
            self.threads_started += 1
            return {"thread": {"id": THREAD, "ephemeral": self.thread_ephemeral}}
        if method == "turn/start":
            return {"turn": {"id": TURN}}
        if method == "turn/interrupt":
            self.turn_status = "interrupted"
            return {}
        if method == "thread/turns/list":
            if self.rows_override is not None:
                return self.rows_override
            return {"data": [{"status": self.turn_status, "items": list(self.items)}], "nextCursor": None}
        raise AssertionError(f"unexpected request {method}")

    def notify(self, method: str, params: Mapping[str, Any]) -> None:
        self.log.append((method, dict(params)))

    def drain(self) -> list[dict[str, Any]]:
        events, self.events = self.events, []
        return events

    def reject(self, request_id: Any, message: str) -> None:
        self.rejected.append((request_id, message))

    def alive(self) -> bool:
        return self.is_alive

    def close(self) -> None:
        self.is_alive = False

    # --- scripting helpers ---

    def complete(self, text: str = "done") -> None:
        self.turn_status = "completed"
        self.items = [
            {"type": "commandExecution", "id": "cmd1", "status": "completed"},
            {"type": "agentMessage", "text": text},
        ]
        self.events.append({"method": "turn/completed", "params": {
            "threadId": THREAD, "turn": {"id": TURN, "status": "completed"}}})

    def interrupt(self) -> None:
        self.turn_status = "interrupted"
        self.items = []
