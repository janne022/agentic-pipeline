"""Deterministic fake headless ``claude`` replaying the documented stream-json event shapes.

The shapes (``system``/``init``, ``assistant`` with ``tool_use``, final ``result``) follow the
Claude Code headless documentation and are unverified against a live run. No process starts.
"""
from __future__ import annotations

from pathlib import Path
from typing import Any, Sequence


class FakeClaudeTransport:
    def __init__(self) -> None:
        self.argv: list[str] = []
        self.cwd: Path | None = None
        self.env: dict[str, str] | None = None
        self.queue: list[dict[str, Any]] = []
        self.code: int | None = None
        self.group_terminated = 0

    @property
    def session_id(self) -> str:
        for flag in ("--session-id", "--resume"):
            if flag in self.argv:
                return self.argv[self.argv.index(flag) + 1]
        raise AssertionError("no session flag in argv")

    def launch(self, argv: Sequence[str], cwd: Path, env: dict[str, str] | None = None) -> None:
        self.argv, self.cwd = list(argv), cwd
        self.env = None if env is None else dict(env)

    def drain(self, limit: int) -> list[dict[str, Any]]:
        out, self.queue = self.queue[:limit], self.queue[limit:]
        return out

    def returncode(self) -> int | None:
        return self.code

    def terminate_group(self) -> bool:
        self.group_terminated += 1
        if self.code is None:
            self.code = -15
        return True

    # --- scripting helpers ---

    def init(self) -> None:
        self.queue.append({"type": "system", "subtype": "init", "session_id": self.session_id})

    def complete(self, text: str = "done", *, edited: str | None = None) -> None:
        self.init()
        if edited:
            self.queue.append({"type": "assistant", "message": {"content": [
                {"type": "tool_use", "id": "toolu_1", "name": "Edit", "input": {"file_path": edited}}]}})
        self.queue.append({"type": "assistant", "message": {"content": [{"type": "text", "text": text}]}})
        self.queue.append({"type": "result", "subtype": "success", "is_error": False,
                           "session_id": self.session_id, "result": text, "permission_denials": []})
        self.code = 0

    def fail(self, subtype: str = "error_during_execution") -> None:
        self.init()
        self.queue.append({"type": "result", "subtype": subtype, "is_error": True,
                           "session_id": self.session_id, "result": "", "permission_denials": []})
        self.code = 1

    def interrupt(self) -> None:
        self.code = -15


class FakeClaude:
    """Factory handed to ``ClaudeAdapter``; keeps every transport it created."""

    def __init__(self) -> None:
        self.transports: list[FakeClaudeTransport] = []

    def __call__(self) -> FakeClaudeTransport:
        transport = FakeClaudeTransport()
        self.transports.append(transport)
        return transport

    @property
    def launches(self) -> int:
        return len([t for t in self.transports if t.argv])

    @property
    def last(self) -> FakeClaudeTransport:
        return self.transports[-1]

    def complete(self, text: str = "done") -> None:
        self.last.complete(text)

    def interrupt(self) -> None:
        self.last.interrupt()
