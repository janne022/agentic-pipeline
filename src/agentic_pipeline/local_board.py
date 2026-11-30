"""Experimental local board for controller feature cards.

Start explicitly with ``python -m agentic_pipeline.local_board --db PATH``.
The board only creates features and edits card metadata; lifecycle authority
remains with the controller and current CI/review fields are not verified here.
"""
from __future__ import annotations

import argparse
from contextlib import closing
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
import json
import os
from pathlib import Path
import re
import secrets
import shutil
import sqlite3
import sys
import tempfile
from urllib.parse import parse_qs, unquote, urlsplit

from .controller import Controller, ControllerError
from .traceability import TraceError, build_ledger

PAGE = Path(__file__).with_name("local_board.html")
MAX_BODY = 65536


def _validate_create(data: dict) -> None:
    """Reject create inputs a token-holding local client could use to point at arbitrary paths."""
    if not re.fullmatch(r"[A-Za-z0-9_.-]+/[A-Za-z0-9_.-]+", data["repository"]):
        raise ControllerError("invalid_repository", "$.repository", "owner/name", data["repository"])
    raw = data["worktree_path"]
    if ("\x00" in raw or not os.path.isabs(raw)
            or ".." in raw.replace(chr(92), "/").split("/")):
        raise ControllerError("invalid_worktree_path", "$.worktree_path",
                              "absolute path without '..' segments", raw)
    if not os.path.isdir(raw):
        raise ControllerError("invalid_worktree_path", "$.worktree_path", "existing directory", raw)


#: The only lifecycle requests a human may make from the board. Approve, merge,
#: release and cancel are deliberately absent: they stay with trusted roles.
BOARD_ACTIONS = ("checkpoint", "block", "request-verification")
_ACTION_PATH = re.compile(r"/api/cards/([^/]+)/actions/([^/]+)")
_ACTION_KEYS = {"milestone_id", "expected_revision", "idempotency_key"}


def _request_transition(controller: Controller, feature_id: str, action: str, data: dict) -> dict:
    """Ask the controller for one permitted transition; it stays the authority on whether it happens.

    The lease and head are read from the controller here, so the browser never holds lease ids."""
    keys = _ACTION_KEYS | ({"reason"} if action == "block" else set())
    if set(data) != keys:
        raise ValueError
    milestone_id, revision, key = data["milestone_id"], data["expected_revision"], data["idempotency_key"]
    if not all(isinstance(v, str) and v.strip() for v in (milestone_id, key)):
        raise ValueError
    if type(revision) is not int or (action == "block" and (
            not isinstance(data["reason"], str) or not data["reason"].strip())):
        raise ValueError
    state = controller.get_feature(feature_id)
    leases = [lease for lease in state["active_leases"] if lease["milestone_id"] == milestone_id]
    if len(leases) != 1:
        raise ControllerError("no_active_lease", "$.milestone_id", "milestone with one active run", milestone_id)
    lease_id, head = leases[0]["lease_id"], state["head_sha"]
    if action == "checkpoint":
        return controller.record_checkpoint(
            feature_id, milestone_id, lease_id=lease_id, head_sha=head, changed_paths=[], tests_run=[],
            open_criteria=["checkpoint requested from board"], owned_resources=[], next_command=[],
            expected_revision=revision, idempotency_key=key, actor_role="human-board")
    if action == "block":
        reason = data["reason"].strip()
        return controller.handle_native_compatibility_request(
            feature_id, milestone_id, native_action="kanban_block", lease_id=lease_id, head_sha=head,
            reason=reason, external_prerequisite=reason, expected_revision=revision, idempotency_key=key,
            actor_role="human-board")["state"]
    return controller.request_milestone_verification(
        feature_id, milestone_id, lease_id=lease_id, head_sha=head, summary="Verification requested from board",
        expected_revision=revision, idempotency_key=key, actor_role="human-board")


_ERROR_STATUS = {
    "stale_revision": 409,
    "idempotency_payload_conflict": 409,
    "feature_already_exists": 409,
}
_DEFAULT_ERROR_STATUS = 400


def board_error_reply(exc: ControllerError, *, read: bool) -> tuple[int, dict]:
    """Map a controller error to the board's single (status, body) table.

    Reads hide the cause behind 404 so card ids cannot be probed; writes expose the code."""
    if read:
        return 404, {"error": "not_found"}
    return _ERROR_STATUS.get(exc.code, _DEFAULT_ERROR_STATUS), {"error": exc.code, "message": exc.required_action}


def _traceability_summary(controller, feature_id):
    """Read-only ledger counts per status (verified/missing/stale/unsupported), or None if unreadable."""
    try:
        return build_ledger(controller.db_path, feature_id)["summary"]
    except (TraceError, KeyError, TypeError, ValueError, AttributeError):
        return None


def board_feature(state, controller):
    """Return only controller fields needed by the board, never lease IDs."""
    feature = {key: state[key] for key in (
        "feature_id", "repository", "feature_state", "ci_state", "qa_state", "revision"
    )}
    feature["card"] = {key: state["card"][key] for key in ("title", "description")}
    feature["feature_dependencies"] = state["feature_dependencies"]
    feature["next_safe_action"] = state["next_safe_action"]
    feature["worktree_hold"] = state["worktree_hold"]
    feature["verification_unavailable_reason"] = state["verification_unavailable_reason"]
    direction = controller.get_product_direction(state["feature_id"])
    feature["product_direction"] = {key: direction[key] for key in (
        "required", "state", "current_artifact_hash", "approved_artifact_hash", "approver", "approved_at",
        "approved_for_feature"
    )}
    feature["dependency_editable"] = state["feature_state"] == "DRAFT" and state["counters"]["worker_attempts"] == 0
    feature["dependency_add_blocked"] = controller.dependency_add_blocked(state["feature_id"])
    feature["traceability"] = _traceability_summary(controller, state["feature_id"])
    feature["milestones"] = {
        key: {field: milestone[field] for field in ("id", "ordinal", "state", "depends_on")}
        for key, milestone in state["milestones"].items()
    }
    feature["active_leases"] = [
        {field: lease[field] for field in ("milestone_id", "worker_id", "run_id")}
        for lease in state["active_leases"]
    ]
    return feature


HISTORY_DEFAULT_LIMIT = 200
HISTORY_MAX_LIMIT = 1000
_INVALID = object()


def _query_int(query: dict, name: str, *, default):
    """One non-negative ASCII integer query value; ``_INVALID`` (or None for limit's default path) if malformed."""
    values = query.get(name)
    if values is None:
        return default
    if len(values) != 1 or not re.fullmatch(r"[0-9]{1,18}", values[0]):
        return _INVALID if name != "limit" else None
    return int(values[0])


def board_event(event):
    """Return the read-only history fields; lease ids, idempotency keys and details stay private."""
    return {key: event[key] for key in (
        "seq", "event_type", "occurred_at", "actor_role", "milestone_id", "run_id", "new_revision"
    )}


def is_controller_database(path: Path) -> bool:
    """Inspect existing schema without initializing or altering another database."""
    try:
        with tempfile.TemporaryDirectory(prefix="apipe-board-check-") as temp:
            snapshot = Path(temp) / "board.db"
            shutil.copyfile(path, snapshot)
            wal = path.with_name(path.name + "-wal")
            if wal.is_file():
                shutil.copyfile(wal, snapshot.with_name(snapshot.name + "-wal"))
            with closing(sqlite3.connect(snapshot.resolve().as_uri() + "?mode=ro", uri=True)) as conn:
                features = {row[1] for row in conn.execute("PRAGMA table_info(features)")}
                journal = {row[1] for row in conn.execute("PRAGMA table_info(journal_events)")}
                return {"feature_id", "repository", "canonical_worktree", "feature_state", "revision"} <= features and {
                    "event_id", "feature_id", "event_type", "expected_revision", "new_revision", "result_snapshot_json"
                } <= journal
    except (OSError, sqlite3.Error):
        return False


def init_controller_database(path: Path) -> Controller:
    """Reserve a new database path atomically; never overwrite an existing file."""
    fd = os.open(path, os.O_CREAT | os.O_EXCL | os.O_WRONLY, 0o600)
    os.close(fd)
    return Controller(path)


class BoardServer(ThreadingHTTPServer):
    daemon_threads = True

    def __init__(self, controller: Controller, port: int = 0):
        super().__init__(("127.0.0.1", port), BoardHandler)
        self.controller = controller
        self.token = secrets.token_urlsafe(32)


class BoardHandler(BaseHTTPRequestHandler):
    server: BoardServer

    def log_message(self, format, *args):
        return

    def _host_ok(self):
        return self.headers.get("Host") == f"127.0.0.1:{self.server.server_port}"

    def _send(self, code, body, content_type="application/json; charset=utf-8"):
        raw = body if isinstance(body, bytes) else json.dumps(body).encode("utf-8")
        self.send_response(code)
        self.send_header("Content-Type", content_type)
        self.send_header("Content-Length", str(len(raw)))
        self.send_header("Cache-Control", "no-store")
        self.send_header("X-Content-Type-Options", "nosniff")  # g0:allow:secrets #133 public HTTP header
        self.send_header("Content-Security-Policy", "default-src 'self'; script-src 'self' 'unsafe-inline'; style-src 'self' 'unsafe-inline'; connect-src 'self'; frame-ancestors 'none'; base-uri 'none'")  # g0:allow:secrets #133 public HTTP policy
        self.end_headers()
        self.wfile.write(raw)

    def do_GET(self):
        if not self._host_ok():
            return self._send(403, {"error": "invalid_host"})
        path = urlsplit(self.path).path
        if path == "/":
            page = PAGE.read_text(encoding="utf-8").replace("__BOARD_TOKEN__", self.server.token)
            return self._send(200, page.encode("utf-8"), "text/html; charset=utf-8")
        if path == "/api/cards":
            return self._send(200, {"cards": self.server.controller.list_feature_cards()})
        if path.startswith("/api/cards/") and path.endswith("/history"):
            feature = unquote(path.removeprefix("/api/cards/").removesuffix("/history"))
            query = parse_qs(urlsplit(self.path).query, keep_blank_values=True)
            limit = _query_int(query, "limit", default=HISTORY_DEFAULT_LIMIT)
            before_seq = _query_int(query, "before_seq", default=None)
            if limit is None or not 1 <= limit <= HISTORY_MAX_LIMIT:
                return self._send(400, {"error": "invalid_limit"})
            if before_seq is _INVALID:
                return self._send(400, {"error": "invalid_before_seq"})
            try:
                self.server.controller.get_feature(feature)
                # One extra row tells whether older events remain.
                events = self.server.controller.list_events(feature, limit=limit + 1, before_seq=before_seq)
            except ControllerError as exc:
                return self._send(*board_error_reply(exc, read=True))
            older = len(events) > limit
            events = events[-limit:]
            return self._send(200, {"events": [board_event(e) for e in events],
                                    "next_before_seq": events[0]["seq"] if older else None})
        if path.startswith("/api/cards/"):
            feature = unquote(path.removeprefix("/api/cards/"))
            try:
                state = self.server.controller.get_feature(feature)
                events = self.server.controller.list_events(feature)
            except ControllerError as exc:
                return self._send(*board_error_reply(exc, read=True))
            return self._send(200, {"feature": board_feature(state, self.server.controller), "events": [
                {"event_type": e["event_type"], "occurred_at": e["occurred_at"]} for e in events
            ]})
        self._send(404, {"error": "not_found"})

    def do_POST(self):
        origin = f"http://127.0.0.1:{self.server.server_port}"
        token = self.headers.get("X-Board-Token", "")
        if (not self._host_ok() or self.headers.get("Origin") != origin
                or not token.isascii() or not secrets.compare_digest(token, self.server.token)):
            return self._send(403, {"error": "forbidden"})
        if self.headers.get_content_type() != "application/json":
            return self._send(415, {"error": "json_required"})
        try:
            size = int(self.headers.get("Content-Length", ""))
            if size <= 0 or size > MAX_BODY:
                raise ValueError
            data = json.loads(self.rfile.read(size))
            if not isinstance(data, dict):
                raise ValueError
            path = urlsplit(self.path).path
            if path.endswith("/history"):
                return self._send(405, {"error": "read_only"})
            action_match = _ACTION_PATH.fullmatch(path)
            if action_match:
                feature_id, action = unquote(action_match[1]), action_match[2]
                if action not in BOARD_ACTIONS:
                    return self._send(404, {"error": "not_found"})
                state = _request_transition(self.server.controller, feature_id, action, data)
            elif path == "/api/cards":
                if set(data) != {"feature_id", "repository", "worktree_path", "branch", "base_sha", "idempotency_key"}:
                    raise ValueError
                if not all(isinstance(v, str) and v.strip() for v in data.values()):
                    raise ValueError
                _validate_create(data)
                state = self.server.controller.create_feature(**data)
            elif path.startswith("/api/cards/") and path.endswith("/dependencies"):
                if set(data) != {"dependencies", "expected_revision", "idempotency_key"}:
                    raise ValueError
                feature_id = unquote(path.removeprefix("/api/cards/").removesuffix("/dependencies"))
                state = self.server.controller.set_feature_dependencies(feature_id, **data)
            elif path.startswith("/api/cards/"):
                if set(data) != {"title", "description", "expected_revision", "idempotency_key"}:
                    raise ValueError
                state = self.server.controller.update_feature_card(unquote(path.removeprefix("/api/cards/")), **data)
            else:
                return self._send(404, {"error": "not_found"})
            self._send(200, {"feature": board_feature(state, self.server.controller)})
        except ControllerError as exc:
            self._send(*board_error_reply(exc, read=False))
        except (ValueError, TypeError, UnicodeDecodeError, json.JSONDecodeError):
            self._send(400, {"error": "invalid_request"})


def main(argv: list[str] | None = None):
    parser = argparse.ArgumentParser(description=__doc__)
    group = parser.add_mutually_exclusive_group(required=True)
    group.add_argument("--db", type=Path, help="existing initialized controller database path")
    group.add_argument("--init-db", type=Path, help="create a new controller database; never overwrite")
    parser.add_argument("--port", type=int, default=8765)
    args = parser.parse_args(argv)
    if args.init_db:
        try:
            controller = init_controller_database(args.init_db)
        except OSError as exc:
            parser.error(f"cannot create new database: {exc}")
    else:
        if not args.db.is_file() or not is_controller_database(args.db):
            parser.error("--db must name an existing initialized controller database")
        controller = Controller(args.db)
    server = BoardServer(controller, args.port)
    print(f"Board: http://127.0.0.1:{server.server_port}/", flush=True)
    try:
        server.serve_forever()
    except KeyboardInterrupt:
        pass
    finally:
        server.server_close()
    return 0


if __name__ == "__main__":
    sys.exit(main())
