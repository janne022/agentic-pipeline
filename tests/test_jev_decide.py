"""Behavior and failure-path tests for the self-contained jev-decide plugin."""

from __future__ import annotations

import http.server
import importlib.util
import json
import logging
import socket
import sys
import threading
import time
import types
from pathlib import Path

import pytest
import yaml

PLUGIN_DIR = Path(__file__).resolve().parents[1] / "plugins" / "jev-decide"


def _load_plugin():
    module_name = "hermes_plugins.jev_decide_under_test"
    package_name = "hermes_plugins"
    if package_name not in sys.modules:
        package = types.ModuleType(package_name)
        package.__path__ = []
        sys.modules[package_name] = package
    spec = importlib.util.spec_from_file_location(
        module_name,
        PLUGIN_DIR / "__init__.py",
        submodule_search_locations=[str(PLUGIN_DIR)],
    )
    module = importlib.util.module_from_spec(spec)
    module.__package__ = module_name
    module.__path__ = [str(PLUGIN_DIR)]
    sys.modules[module_name] = module
    spec.loader.exec_module(module)
    return module


class FakeState:
    def __init__(self, values=None):
        self.values = dict(values or {})

    def get(self, key, default=None):
        return self.values.get(key, default)

    def set(self, key, value):
        self.values[key] = value


class UnwritableState(FakeState):
    """A PluginState facade whose atomic write fails, as a corrupt state file does."""

    def set(self, key, value):
        raise RuntimeError("Cannot parse plugin state /tmp/state.json: Expecting value")


class FakeContext:
    def __init__(self, state=None):
        self.state = state or FakeState()
        self.tools = []
        self.state_facade = self.state

    def register_tool(self, **kwargs):
        self.tools.append(kwargs)

    def register_hook(self, *_args, **_kwargs):
        raise AssertionError("jev-decide must not register hooks")


def test_manifest_and_tool_registration_are_exact():
    plugin = _load_plugin()
    manifest = yaml.safe_load((PLUGIN_DIR / "plugin.yaml").read_text(encoding="utf-8"))
    ctx = FakeContext()
    plugin.register(ctx)

    assert manifest["name"] == "jev-decide"
    assert manifest["kind"] == "backend"
    assert manifest["provides_tools"] == ["jev_decide"]
    assert manifest["requires_env"] == ["OPENROUTER_API_KEY"]
    assert len(ctx.tools) == 1
    registered = ctx.tools[0]
    assert registered["name"] == "jev_decide"
    assert registered["toolset"] == "jev-decide"
    assert registered["requires_env"] == ["OPENROUTER_API_KEY"]
    schema = registered["schema"]
    assert schema["parameters"]["required"] == ["kind", "question"]
    assert set(schema["parameters"]["properties"]["kind"]["enum"]) == {
        "choice",
        "yesno",
        "score",
    }


def test_registered_handler_uses_plugin_state_for_budget(monkeypatch):
    plugin = _load_plugin()
    monkeypatch.setenv("OPENROUTER_API_KEY", "test-key")
    ctx = FakeContext()
    plugin.register(ctx)

    def transport(*_args, **_kwargs):
        return {
            "answers": {"decision": {"type": "noul", "noul": 0.7}},
            "usage": {"input_tokens": 12, "output_tokens": 1, "cost": 0.0},
        }

    result = json.loads(
        ctx.tools[0]["handler"](
            {"kind": "yesno", "question": "Is this ready?"},
            _transport=transport,
            _now=lambda: 100.0,
        )
    )

    assert result["decision"] is True
    assert ctx.state.get("budget") == {
        "date": "1970-01-01",
        "input_tokens": 12,
        "calls": 1,
    }


def test_verified_request_uses_only_noul_and_documented_alias(monkeypatch):
    plugin = _load_plugin()
    monkeypatch.setenv("OPENROUTER_API_KEY", "test-key")
    state = FakeState()
    ctx = FakeContext(state)
    plugin.register(ctx)
    captured = {}

    def transport(payload, headers, timeout):
        captured.update(payload=payload, headers=headers, timeout=timeout)
        return {
            "model": "typesafe/jev-1.13",
            "answers": {"decision": {"type": "noul", "noul": 0.8}},
            "usage": {"input_tokens": 42, "output_tokens": 3, "cost": 0.00001},
        }

    result = ctx.tools[0]["handler"](
        {
            "kind": "yesno",
            "question": "Is this ready?",
            "state": "tests are green",
        },
        _transport=transport,
        _state=state,
        _now=lambda: 100.0,
    )

    result = json.loads(result)
    assert result["decision"] is True
    assert result["confidence"] == pytest.approx(0.8)
    assert result["raw_noul"] == pytest.approx(0.8)
    assert result["usage"] == {"input_tokens": 42, "output_tokens": 3, "cost": 0.00001}
    assert captured["payload"]["model"] == "~typesafe/jev-latest"
    assert captured["payload"]["state"] == "tests are green"
    assert captured["payload"]["questions"] == {
        "decision": {
            "type": "noul",
            "instructions": "Is this ready? Return 1 for yes and 0 for no.",
        }
    }
    assert captured["timeout"] == pytest.approx(2.0)
    assert captured["headers"]["Authorization"] == "Bearer test-key"
    assert captured["headers"]["Content-Type"] == "application/json"
    assert "OpenROUTER_API_KEY" not in captured["headers"]


class TestFallbackPaths:
    def test_missing_key_returns_fallback_without_transport(self, monkeypatch, caplog):
        plugin = _load_plugin()
        monkeypatch.delenv("OPENROUTER_API_KEY", raising=False)
        ctx = FakeContext()
        plugin.register(ctx)

        def forbidden(*_args, **_kwargs):
            raise AssertionError("transport must not be called without a key")

        with caplog.at_level(logging.WARNING):
            result = ctx.tools[0]["handler"](
                {"kind": "yesno", "question": "Is this ready?"},
                _transport=forbidden,
                _state=FakeState(),
            )

        assert json.loads(result) == {"fallback": True, "reason": "missing OPENROUTER_API_KEY"}
        assert any("missing OPENROUTER_API_KEY" in record.message for record in caplog.records)

    def test_http_error_returns_fallback(self, monkeypatch):
        plugin = _load_plugin()
        monkeypatch.setenv("OPENROUTER_API_KEY", "test-key")
        ctx = FakeContext()
        plugin.register(ctx)

        def transport(*_args, **_kwargs):
            raise plugin.TransportError("Jev request failed (HTTP 503)")

        result = ctx.tools[0]["handler"](
            {"kind": "yesno", "question": "Is this ready?"},
            _transport=transport,
            _state=FakeState(),
        )
        result = json.loads(result)
        assert result["fallback"] is True
        assert "HTTP 503" in result["reason"]

    def test_timeout_returns_fallback_at_two_seconds(self, monkeypatch):
        plugin = _load_plugin()
        monkeypatch.setenv("OPENROUTER_API_KEY", "test-key")
        ctx = FakeContext()
        plugin.register(ctx)

        def transport(_payload, _headers, timeout):
            raise plugin.TransportTimeout(f"decision transport exceeded {timeout:.1f}s")

        result = ctx.tools[0]["handler"](
            {"kind": "yesno", "question": "Is this ready?"},
            _transport=transport,
            _state=FakeState(),
        )
        result = json.loads(result)
        assert result == {
            "fallback": True,
            "reason": "decision transport exceeded 2.0s",
        }

    def test_unreachable_endpoint_returns_fallback_and_caller_uses_deterministic_route(
        self, monkeypatch
    ):
        plugin = _load_plugin()
        monkeypatch.setenv("OPENROUTER_API_KEY", "test-key")
        ctx = FakeContext()
        plugin.register(ctx)

        def unreachable(*_args, **_kwargs):
            raise plugin.TransportError("decision endpoint is unreachable")

        jev_result = json.loads(
            ctx.tools[0]["handler"](
                {
                    "kind": "choice",
                    "question": "Which worker owns this?",
                    "options": ["backend-worker", "frontend-worker"],
                    "state": "Touched src/api.py and tests/test_api.py",
                },
                _transport=unreachable,
                _state=FakeState(),
            )
        )
        route = plugin.route_with_fallback(
            jev_result,
            touched_paths=["src/api.py", "tests/test_api.py"],
        )

        assert jev_result["fallback"] is True
        assert "unreachable" in jev_result["reason"]
        assert route == {
            "decision": "backend-worker",
            "source": plugin.SOURCE_FILE_CENSUS,
            "jev": jev_result,
        }

    def test_choice_without_options_returns_fallback_and_caller_routes(
        self, monkeypatch
    ):
        """A schema-legal `choice` call with no `options` must NOT raise.

        The published schema requires only `["kind", "question"]`, so
        `{"kind": "choice", "question": "..."}` is a legal call and the model
        may send it. It has to come back as a fallback marker, or the caller's
        deterministic route never runs and C-A has no path for that call.
        """
        plugin = _load_plugin()
        monkeypatch.setenv("OPENROUTER_API_KEY", "test-key")
        ctx = FakeContext()
        plugin.register(ctx)

        def forbidden(*_args, **_kwargs):
            raise AssertionError("transport must not be called without options")

        jev_result = json.loads(
            ctx.tools[0]["handler"](
                {"kind": "choice", "question": "Which worker owns this?"},
                _transport=forbidden,
                _state=FakeState(),
            )
        )
        route = plugin.route_with_fallback(
            jev_result,
            touched_paths=["src/api.py", "tests/test_api.py"],
        )

        assert jev_result["fallback"] is True
        assert "at least two options" in jev_result["reason"]
        assert route == {
            "decision": "backend-worker",
            "source": plugin.SOURCE_FILE_CENSUS,
            "jev": jev_result,
        }

    def test_normalize_response_rejects_choice_without_options(self, monkeypatch):
        """`normalize_response` must raise ValueError, never an assert."""
        plugin = _load_plugin()
        with pytest.raises(ValueError, match="options"):
            plugin.normalize_response(
                "choice",
                None,
                {"answers": {"decision": {"type": "noul", "noul": 0.5}}},
            )

    def test_timing_out_calls_still_advance_the_call_budget(self, monkeypatch):
        """A billed-but-failed attempt must still count against the daily cap.

        `_record_budget` only ran on the success path, so a call that timed
        out, errored, or came back unusable advanced neither counter: the R-O5
        cap could never fire, and unbounded retries against a sick endpoint
        were exactly the scenario the cap exists for. The call is counted when
        the transport is ATTEMPTED, so the spend ceiling holds even when no
        response ever arrives to report usage from.
        """
        plugin = _load_plugin()
        monkeypatch.setenv("OPENROUTER_API_KEY", "test-key")
        monkeypatch.setenv(plugin.DAILY_CALL_BUDGET_ENV, "2")
        state = FakeState()
        ctx = FakeContext(state)
        plugin.register(ctx)

        def timing_out(*_args, **_kwargs):
            raise plugin.TransportTimeout("decision transport exceeded 2.0s")

        results = [
            json.loads(
                ctx.tools[0]["handler"](
                    {"kind": "yesno", "question": "Is this ready?"},
                    _transport=timing_out,
                    _state=state,
                    _now=lambda: 100.0,
                )
            )
            for _ in range(3)
        ]

        assert all(r["fallback"] is True for r in results)
        # The third attempt is refused by the cap, not by a third round trip.
        assert results[2]["reason"] == "daily decision-call budget exhausted (2/2)"
        assert state.values["budget"]["calls"] == 2

    def test_billed_but_invalid_response_still_advances_the_call_budget(
        self, monkeypatch
    ):
        """A response that is billed but unusable must count, too.

        The upstream can charge for a request whose answer the wrapper then
        rejects. The `usage` block is there to be read even when the answer is
        not, so the attempt is recorded with its real token cost rather than
        silently dropped.
        """
        plugin = _load_plugin()
        monkeypatch.setenv("OPENROUTER_API_KEY", "test-key")
        state = FakeState()
        ctx = FakeContext(state)
        plugin.register(ctx)

        def billed_but_invalid(*_args, **_kwargs):
            return {
                "answers": {"decision": {"type": "noul", "noul": "not-a-number"}},
                "usage": {"input_tokens": 40, "output_tokens": 2, "cost": 0.000001},
            }

        result = json.loads(
            ctx.tools[0]["handler"](
                {"kind": "yesno", "question": "Is this ready?"},
                _transport=billed_but_invalid,
                _state=state,
                _now=lambda: 100.0,
            )
        )

        assert result["fallback"] is True
        assert "invalid decision response" in result["reason"]
        assert state.values["budget"]["calls"] == 1
        assert state.values["budget"]["input_tokens"] == 40

    def test_daily_budget_cap_returns_fallback_before_transport(self, monkeypatch):
        plugin = _load_plugin()
        monkeypatch.setenv("OPENROUTER_API_KEY", "test-key")
        monkeypatch.setenv(plugin.DAILY_BUDGET_ENV, "1000")
        state = FakeState(
            {"budget": {"date": "1970-01-01", "input_tokens": 1000, "calls": 3}}
        )
        ctx = FakeContext(state)
        plugin.register(ctx)

        def forbidden(*_args, **_kwargs):
            raise AssertionError("transport must not run after the daily cap")

        result = ctx.tools[0]["handler"](
            {"kind": "yesno", "question": "Is this ready?"},
            _transport=forbidden,
            _state=state,
            _now=lambda: 100.0,
        )
        assert json.loads(result) == {
            "fallback": True,
            "reason": "daily input-token budget exhausted (1000/1000)",
        }

    def test_budget_usage_is_logged_and_accumulated(self, monkeypatch, caplog):
        plugin = _load_plugin()
        monkeypatch.setenv("OPENROUTER_API_KEY", "test-key")
        state = FakeState(
            {"budget": {"date": "1970-01-01", "input_tokens": 900, "calls": 2}}
        )
        ctx = FakeContext(state)
        plugin.register(ctx)

        def transport(*_args, **_kwargs):
            return {
                "answers": {"decision": {"type": "noul", "noul": 0.1}},
                "usage": {"input_tokens": 50, "output_tokens": 4, "cost": 0.0000021},
            }

        with caplog.at_level(logging.INFO):
            result = ctx.tools[0]["handler"](
                {"kind": "yesno", "question": "Is this ready?"},
                _transport=transport,
                _state=state,
                _now=lambda: 100.0,
            )

        result = json.loads(result)
        assert result["decision"] is False
        assert state.get("budget") == {
            "date": "1970-01-01",
            "input_tokens": 950,
            "calls": 3,
        }
        assert any(
            "input_tokens=50" in record.message and "model=jev-decide" in record.message
            for record in caplog.records
        )

    def test_budget_cap_still_fires_when_the_response_carries_no_usage(self, monkeypatch):
        """A degraded upstream that omits `usage` must not disable the cap.

        `_usage` defaults every absent field to 0, so a response with no
        usage block would add nothing to the daily total and the R-O5 cap
        could never fire — an unbounded-cost hole in exactly the degraded
        scenario the cap exists for. The cap therefore also counts CALLS, so
        a usage-less upstream still runs out of budget.
        """
        plugin = _load_plugin()
        monkeypatch.setenv("OPENROUTER_API_KEY", "test-key")
        monkeypatch.setenv(plugin.DAILY_BUDGET_ENV, "1000")
        monkeypatch.setenv(plugin.DAILY_CALL_BUDGET_ENV, "3")
        state = FakeState({"budget": {"date": "1970-01-01", "input_tokens": 0, "calls": 0}})
        ctx = FakeContext(state)
        plugin.register(ctx)

        def usage_less(*_args, **_kwargs):
            return {"answers": {"decision": {"type": "noul", "noul": 0.9}}}

        results = [
            json.loads(
                ctx.tools[0]["handler"](
                    {"kind": "yesno", "question": "Is this ready?"},
                    _transport=usage_less,
                    _state=state,
                    _now=lambda: 100.0,
                )
            )
            for _ in range(4)
        ]

        assert [r.get("fallback") is True for r in results] == [False, False, False, True]
        assert [r.get("decision") for r in results[:3]] == [True, True, True]
        assert results[3]["reason"].startswith("daily decision-call budget exhausted")
        # A usage-less call must still advance the recorded call count.
        assert state.values["budget"]["calls"] == 3

    def test_unwritable_state_still_returns_the_decision(self, monkeypatch, caplog):
        """A failed budget write must never turn a good decision into a hard error."""
        plugin = _load_plugin()
        monkeypatch.setenv("OPENROUTER_API_KEY", "test-key")
        state = UnwritableState()
        ctx = FakeContext(state)
        plugin.register(ctx)

        def transport(*_args, **_kwargs):
            return {
                "answers": {"decision": {"type": "noul", "noul": 0.9}},
                "usage": {"input_tokens": 12, "output_tokens": 1, "cost": 0.0},
            }

        with caplog.at_level(logging.WARNING):
            raw = ctx.tools[0]["handler"](
                {"kind": "yesno", "question": "Is this ready?"},
                _transport=transport,
                _state=state,
                _now=lambda: 100.0,
            )

        result = json.loads(raw)
        assert result["decision"] is True
        assert "fallback" not in result
        assert any(
            "budget" in record.message and record.levelno == logging.WARNING
            for record in caplog.records
        )

    def test_unwritable_state_escalates_through_the_checklist_caller(self, monkeypatch):
        """The C-B caller must still reach qa-judge when the state write fails."""
        plugin = _load_plugin()
        monkeypatch.setenv("OPENROUTER_API_KEY", "test-key")
        state = UnwritableState()
        ctx = FakeContext(state)
        plugin.register(ctx)

        def transport(*_args, **_kwargs):
            return {
                "answers": {"decision": {"type": "noul", "noul": 0.9}},
                "usage": {"input_tokens": 12, "output_tokens": 1, "cost": 0.0},
            }

        checklist = plugin.checklist_with_fallback(
            json.loads(
                ctx.tools[0]["handler"](
                    {"kind": "yesno", "question": "Is the checklist done?"},
                    _transport=transport,
                    _state=state,
                    _now=lambda: 100.0,
                )
            )
        )

        assert checklist["decision"] is True
        assert checklist["source"] == plugin.SOURCE_JEV


class _HeaderTrickleServer:
    """A raw-socket server that trickles the STATUS LINE and HEADERS.

    ``http.client`` parses the status line and every header inside
    ``urlopen``, before the caller ever sees the response object, so a
    per-socket-operation timeout on ``urlopen`` resets on every header byte
    and the call never returns. Only a bound on the whole ``urlopen`` + read
    covers this phase. Written on a raw socket because ``http.server`` writes
    each header in one flush and cannot reproduce the phase at all.

    ``drip_lines`` sets how many header lines arrive one per ``gap`` seconds.
    Sixteen lines at 0.4s need ~6.4s to finish the header block, so an
    unbounded caller visibly overruns the 2s budget while a bounded one gives
    up at 2.0s and never sees the body.
    """

    DRIP_HEADER = b"X-Trickle-Phase: drip-%02d\r\n"

    def __init__(self, gap: float = 0.4, body: bytes = b"", drip_lines: int = 16):
        self.gap = gap
        self.body = body
        self.drip_lines = drip_lines
        # Request-body bytes consumed, published by _handle. Always the full
        # declared Content-Length; see
        # test_server_consumes_the_whole_request_before_responding.
        self.request_bytes_read = 0
        self._listener = socket.socket(socket.AF_INET, socket.SOCK_STREAM)
        self._listener.setsockopt(socket.SOL_SOCKET, socket.SO_REUSEADDR, 1)
        self._listener.bind(("127.0.0.1", 0))
        self._listener.listen(4)
        self._listener.settimeout(0.5)
        self._thread = threading.Thread(target=self._serve, daemon=True)
        self._thread.start()

    @property
    def endpoint(self) -> str:
        host, port = self._listener.getsockname()[:2]
        return f"http://{host}:{port}/decisions"

    def _read_request(self, conn: socket.socket) -> int:
        """Consume the whole request; return how many bytes past the head.

        Closing a socket that still holds unread data makes the kernel abort
        the connection with RST, which discards whatever the server already
        sent: a client that had the response in its own receive buffer is
        failed with ECONNRESET instead. Reading the request in full is what
        keeps a correct response from being thrown away, and it is also plain
        HTTP hygiene — the request body is part of the message.
        """
        head = b""
        while b"\r\n\r\n" not in head:
            chunk = conn.recv(65536)
            if not chunk:
                return 0
            head += chunk
        _request_line, _, body = head.partition(b"\r\n\r\n")
        declared = 0
        for line in head.split(b"\r\n")[1:]:
            if line.lower().startswith(b"content-length:"):
                declared = int(line.split(b":", 1)[1])
        while len(body) < declared:
            chunk = conn.recv(65536)
            if not chunk:
                break
            body += chunk
        return len(body)

    def _serve(self) -> None:
        while True:
            try:
                conn, _addr = self._listener.accept()
            except OSError:
                return
            threading.Thread(target=self._handle, args=(conn,), daemon=True).start()

    def _handle(self, conn: socket.socket) -> None:
        try:
            conn.settimeout(30)
            self.request_bytes_read = self._read_request(conn)
            conn.sendall(b"HTTP/1.1 200 OK\r\n")
            conn.sendall(b"Content-Type: application/json\r\n")
            conn.sendall(b"Content-Length: %d\r\n" % len(self.body))
            for index in range(self.drip_lines):
                conn.sendall(self.DRIP_HEADER % index)
                time.sleep(self.gap)
            conn.sendall(b"\r\n")  # end of the header block
            if self.body:
                conn.sendall(self.body)
        except OSError:
            pass
        finally:
            try:
                conn.close()
            except OSError:
                pass

    def close(self) -> None:
        try:
            self._listener.close()
        except OSError:
            pass


class TestHeaderPhaseDeadline:
    """The 2s bound must cover the header phase inside urlopen, not just reads."""

    def test_header_trickle_server_is_cut_off_at_the_deadline(self, monkeypatch):
        plugin = _load_plugin()
        monkeypatch.setenv("OPENROUTER_API_KEY", "test-key")
        body = json.dumps(
            {"answers": {"decision": {"type": "noul", "noul": 0.9}}}
        ).encode()
        server = _HeaderTrickleServer(gap=0.4, body=body)
        monkeypatch.setattr(plugin, "DECISIONS_URL", server.endpoint)
        ctx = FakeContext()
        plugin.register(ctx)

        started = time.monotonic()
        try:
            result = json.loads(
                ctx.tools[0]["handler"](
                    {"kind": "yesno", "question": "Is this ready?"},
                    _state=FakeState(),
                )
            )
        finally:
            elapsed = time.monotonic() - started
            server.close()

        assert result.get("fallback") is True, "a header-trickling server must not decide"
        assert "2.0s" in result["reason"]
        assert elapsed < 4.0, f"header trickle ran for {elapsed:.2f}s, not a 2s bound"

    def test_server_consumes_the_whole_request_before_responding(self):
        """The harness must not leave request bytes unread when it closes.

        ``_HeaderTrickleServer`` used to take a single ``recv`` of the request
        head and close. A POST body bigger than that one buffer stays unread in
        the server's receive queue, and a socket closed with unread data is
        aborted with RST, which throws away a response the server had already
        sent in full. That was a ~10% flake in
        ``test_complete_header_response_still_normalizes`` with an idle box,
        and the product was never at fault.

        The assertion is on the server's own read rather than on the client's
        outcome on purpose. Whether the client's pending read fails is a race
        it usually wins — the kernel delivers the response into its receive
        buffer first — so asserting on it makes a ~5% test that has to be run
        many times to trust. The cause is the unread tail, and that is
        deterministic: a body well past the 64 KiB buffer can never be consumed
        by one ``recv``.
        """
        oversized = b"x" * (300 * 1024)
        response_body = b'{"answers": {}}'
        server = _HeaderTrickleServer(gap=0.0, body=response_body, drip_lines=1)
        request = (
            b"POST /decisions HTTP/1.1\r\n"
            b"Host: jev-decide.test\r\n"
            b"Content-Type: application/json\r\n"
            b"Content-Length: %d\r\n\r\n" % len(oversized)
        ) + oversized
        client = socket.create_connection(server._listener.getsockname()[:2], timeout=10)
        try:
            client.sendall(request)
            # Read the response to completion, so the exchange is finished
            # before the assertion rather than raced against it. Whether that
            # read raises is deliberately not asserted here.
            received = bytearray()
            try:
                while len(received.split(b"\r\n\r\n", 1)[-1]) < len(response_body):
                    chunk = client.recv(65536)
                    if not chunk:
                        break
                    received.extend(chunk)
            except OSError:
                pass
        finally:
            client.close()
            server.close()

        assert server.request_bytes_read == len(oversized), (
            "the harness responded without consuming the request, so close() "
            "RSTs the client and discards the response it had already sent "
            f"(read {server.request_bytes_read} of {len(oversized)} body bytes)"
        )

    def test_complete_header_response_still_normalizes(self, monkeypatch):
        """The deadline must not fail a healthy response that finishes in time."""
        plugin = _load_plugin()
        monkeypatch.setenv("OPENROUTER_API_KEY", "test-key")
        body = json.dumps(
            {
                "answers": {"decision": {"type": "noul", "noul": 0.6}},
                "usage": {"input_tokens": 7, "output_tokens": 1, "cost": 0.0},
            }
        ).encode()
        server = _HeaderTrickleServer(gap=0.005, body=body, drip_lines=4)
        monkeypatch.setattr(plugin, "DECISIONS_URL", server.endpoint)
        ctx = FakeContext()
        plugin.register(ctx)

        try:
            result = json.loads(
                ctx.tools[0]["handler"](
                    {"kind": "yesno", "question": "Is this ready?"},
                    _state=FakeState(),
                )
            )
        finally:
            server.close()

        assert result["decision"] is True
        assert result["usage"]["input_tokens"] == 7


class TestRealTransportDeadline:
    """The 2s bound must be wall-clock, not per-socket-operation."""

    @staticmethod
    def _trickling_server(gap: float, body: bytes):
        class Trickle(http.server.BaseHTTPRequestHandler):
            protocol_version = "HTTP/1.1"

            def do_POST(self):
                self.rfile.read(int(self.headers.get("Content-Length", "0")))
                self.send_response(200)
                self.send_header("Content-Type", "application/json")
                self.send_header("Content-Length", str(len(body)))
                self.end_headers()
                for index in range(0, len(body), 8):
                    try:
                        self.wfile.write(body[index : index + 8])
                        self.wfile.flush()
                    except (BrokenPipeError, ConnectionResetError):
                        return
                    time.sleep(gap)

            def log_message(self, format, *args):
                pass

        server = http.server.ThreadingHTTPServer(("127.0.0.1", 0), Trickle)
        server.daemon_threads = True
        threading.Thread(target=server.serve_forever, daemon=True).start()
        return server

    def test_slow_but_alive_server_is_cut_off_at_the_deadline(self, monkeypatch):
        plugin = _load_plugin()
        monkeypatch.setenv("OPENROUTER_API_KEY", "test-key")
        body = json.dumps(
            {"answers": {"decision": {"type": "noul", "noul": 0.9}}},
        ).encode()
        server = self._trickling_server(gap=0.4, body=body)
        host, port = server.server_address[:2]
        endpoint = f"http://{host}:{port}/decisions"
        monkeypatch.setattr(plugin, "DECISIONS_URL", endpoint)
        ctx = FakeContext()
        plugin.register(ctx)

        started = time.monotonic()
        try:
            result = json.loads(
                ctx.tools[0]["handler"](
                    {"kind": "yesno", "question": "Is this ready?"},
                    _state=FakeState(),
                )
            )
        finally:
            elapsed = time.monotonic() - started
            server.shutdown()
            server.server_close()

        assert result["fallback"] is True
        assert "2.0s" in result["reason"]
        assert elapsed < 4.0, f"trickling server ran for {elapsed:.2f}s, not a 2s bound"

    def test_complete_but_trickling_response_still_normalizes(self, monkeypatch):
        """A response that finishes inside the budget is a decision, not a fallback."""
        plugin = _load_plugin()
        monkeypatch.setenv("OPENROUTER_API_KEY", "test-key")
        body = json.dumps(
            {
                "answers": {"decision": {"type": "noul", "noul": 0.75}},
                "usage": {"input_tokens": 9, "output_tokens": 1, "cost": 0.0},
            }
        ).encode()
        server = self._trickling_server(gap=0.05, body=body)
        host, port = server.server_address[:2]
        monkeypatch.setattr(plugin, "DECISIONS_URL", f"http://{host}:{port}/decisions")
        ctx = FakeContext()
        plugin.register(ctx)

        try:
            result = json.loads(
                ctx.tools[0]["handler"](
                    {"kind": "yesno", "question": "Is this ready?"},
                    _state=FakeState(),
                )
            )
        finally:
            server.shutdown()
            server.server_close()

        assert result["decision"] is True
        assert result["usage"]["input_tokens"] == 9

    def test_http_error_from_a_real_socket_still_falls_back(self, monkeypatch):
        plugin = _load_plugin()
        monkeypatch.setenv("OPENROUTER_API_KEY", "test-key")
        server = http.server.ThreadingHTTPServer(
            ("127.0.0.1", 0), _StatusHandlerFactory(503)
        )
        server.daemon_threads = True
        threading.Thread(target=server.serve_forever, daemon=True).start()
        host, port = server.server_address[:2]
        monkeypatch.setattr(plugin, "DECISIONS_URL", f"http://{host}:{port}/decisions")
        ctx = FakeContext()
        plugin.register(ctx)

        try:
            result = json.loads(
                ctx.tools[0]["handler"](
                    {"kind": "yesno", "question": "Is this ready?"},
                    _state=FakeState(),
                )
            )
        finally:
            server.shutdown()
            server.server_close()

        assert result["fallback"] is True
        assert "HTTP 503" in result["reason"]


def _StatusHandlerFactory(code: int):
    class StatusHandler(http.server.BaseHTTPRequestHandler):
        protocol_version = "HTTP/1.1"

        def do_POST(self):
            self.rfile.read(int(self.headers.get("Content-Length", "0")))
            payload = b'{"error":"upstream unavailable"}'
            self.send_response(code)
            self.send_header("Content-Type", "application/json")
            self.send_header("Content-Length", str(len(payload)))
            self.end_headers()
            self.wfile.write(payload)

        def log_message(self, format, *args):
            pass

    return StatusHandler


def _BodyHandlerFactory(body: bytes):
    """A real socket that serves one fixed body, byte for byte.

    The body has to be raw bytes rather than a dict: ``NaN`` and ``1e400`` are
    what ``json.dumps`` refuses to emit, and both are strictly valid JSON that
    any conforming parser reads back as a non-finite float.
    """

    class BodyHandler(http.server.BaseHTTPRequestHandler):
        protocol_version = "HTTP/1.1"

        def do_POST(self):
            self.rfile.read(int(self.headers.get("Content-Length", "0")))
            self.send_response(200)
            self.send_header("Content-Type", "application/json")
            self.send_header("Content-Length", str(len(body)))
            self.end_headers()
            self.wfile.write(body)

        def log_message(self, format, *args):
            pass

    return BodyHandler


class TestNonFiniteUsageIsFailSoft:
    """A non-finite `usage` value must be a fallback, never a hard tool error.

    ``1e400`` and ``NaN`` are valid JSON, and a conforming parser reads them as
    ``inf`` and ``nan``. Guarding the fields with ``value < 0`` alone lets both
    through (every comparison against NaN is false), and the later ``int()``
    then raises a plain ValueError/OverflowError — which the accounting path's
    ``except DecisionResponseError`` does not catch, because that class
    *subclasses* ValueError rather than the reverse. The caller loses its
    fallback marker and gets a TOOL_ERROR instead, so C-B never escalates.
    """

    ANSWER = '"answers": {"decision": {"type": "noul", "noul": 0.7}}'
    HUGE_INT = "1" + "0" * 400  # a 401-digit integer literal: valid JSON, an int

    @staticmethod
    def _serve(plugin, ctx, body, monkeypatch, state=None):
        server = http.server.ThreadingHTTPServer(
            ("127.0.0.1", 0), _BodyHandlerFactory(body)
        )
        server.daemon_threads = True
        threading.Thread(target=server.serve_forever, daemon=True).start()
        host, port = server.server_address[:2]
        monkeypatch.setattr(plugin, "DECISIONS_URL", f"http://{host}:{port}/decisions")
        try:
            return json.loads(
                ctx.tools[0]["handler"](
                    {"kind": "yesno", "question": "Is this ready?"},
                    _state=FakeState() if state is None else state,
                )
            )
        finally:
            server.shutdown()
            server.server_close()

    @pytest.mark.parametrize(
        "usage_body",
        [
            '"usage": {"input_tokens": 1e400}',
            '"usage": {"output_tokens": 1e400}',
            '"usage": {"cost": 1e400}',
            '"usage": {"input_tokens": NaN}',
            '"usage": {"output_tokens": NaN}',
            '"usage": {"cost": NaN}',
            f'"usage": {{"input_tokens": {HUGE_INT}}}',
        ],
    )
    def test_non_finite_usage_over_a_real_socket_falls_back(
        self, monkeypatch, usage_body
    ):
        plugin = _load_plugin()
        monkeypatch.setenv("OPENROUTER_API_KEY", "test-key")
        ctx = FakeContext()
        plugin.register(ctx)
        body = ("{" + self.ANSWER + ", " + usage_body + "}").encode()

        result = self._serve(plugin, ctx, body, monkeypatch)

        assert result["fallback"] is True
        assert "invalid decision response" in result["reason"]

    def test_non_finite_usage_still_charges_the_call_it_was_billed_for(
        self, monkeypatch
    ):
        """A rejected response still cost money, so the cap must still move."""
        plugin = _load_plugin()
        monkeypatch.setenv("OPENROUTER_API_KEY", "test-key")
        state = FakeState()
        ctx = FakeContext(state)
        plugin.register(ctx)
        body = (
            "{" + self.ANSWER + ', "usage": {"input_tokens": 1e400}}'
        ).encode()

        result = self._serve(plugin, ctx, body, monkeypatch, state=state)

        assert result["fallback"] is True
        assert state.get("budget") == {
            "date": plugin._utc_date(time.time()),
            "input_tokens": 0,
            "calls": 1,
        }

    def test_accounting_never_raises_however_hostile_the_usage_block(
        self, monkeypatch
    ):
        """`usage` accounting is best-effort; nothing in it may escape.

        A usage block whose own ``get`` explodes is the same degraded-upstream
        shape as a non-finite value. The accounting read serves a call that is
        already on its way to a fallback, so a second exception from it would
        escape into the dispatcher and cost the caller that marker. The
        contract has to be structural, not dependent on catching one type.
        """
        plugin = _load_plugin()
        monkeypatch.setenv("OPENROUTER_API_KEY", "test-key")
        state = FakeState()
        ctx = FakeContext(state)
        plugin.register(ctx)

        class HostileUsage(dict):
            def get(self, *_args, **_kwargs):
                raise RuntimeError("upstream accounting backend is unavailable")

        result = json.loads(
            ctx.tools[0]["handler"](
                {"kind": "yesno", "question": "Is this ready?"},
                _transport=lambda *_args, **_kwargs: {
                    "answers": {"decision": {"type": "noul", "noul": "not-a-number"}},
                    "usage": HostileUsage(),
                },
                _state=state,
                _now=lambda: 100.0,
            )
        )

        assert result["fallback"] is True
        assert state.get("budget")["calls"] == 1


class TestNormalizationAndCallerFallbacks:
    def test_choice_maps_ordered_noul_intervals_to_named_options(self, monkeypatch):
        plugin = _load_plugin()
        monkeypatch.setenv("OPENROUTER_API_KEY", "test-key")
        state = FakeState()
        ctx = FakeContext(state)
        plugin.register(ctx)
        options = ["backend-worker", "frontend-worker", "qa-judge"]

        def response(noul):
            return {
                "answers": {"decision": {"type": "noul", "noul": noul}},
                "usage": {"input_tokens": 10, "output_tokens": 1, "cost": 0.0},
            }

        assert plugin.normalize_response("choice", options, response(0.1))["decision"] == "backend-worker"
        assert plugin.normalize_response("choice", options, response(0.5))["decision"] == "frontend-worker"
        assert plugin.normalize_response("choice", options, response(0.9))["decision"] == "qa-judge"

    def test_yesno_uses_half_threshold(self, monkeypatch):
        plugin = _load_plugin()
        monkeypatch.setenv("OPENROUTER_API_KEY", "test-key")
        state = FakeState()
        ctx = FakeContext(state)
        plugin.register(ctx)

        def response(noul):
            return {
                "answers": {"decision": {"type": "noul", "noul": noul}},
                "usage": {"input_tokens": 10, "output_tokens": 1, "cost": 0.0},
            }

        assert plugin.normalize_response("yesno", None, response(0.499))["decision"] is False
        assert plugin.normalize_response("yesno", None, response(0.5))["decision"] is True

    def test_score_maps_probability_to_zero_to_one_numeric_scale(self, monkeypatch):
        plugin = _load_plugin()
        monkeypatch.setenv("OPENROUTER_API_KEY", "test-key")
        state = FakeState()
        ctx = FakeContext(state)
        plugin.register(ctx)

        def response(noul):
            return {
                "answers": {"decision": {"type": "noul", "noul": noul}},
                "usage": {"input_tokens": 10, "output_tokens": 1, "cost": 0.0},
            }

        assert plugin.normalize_response("score", None, response(0.25))["decision"] == pytest.approx(0.25)

    def test_invalid_responses_fail_soft(self, monkeypatch):
        plugin = _load_plugin()
        monkeypatch.setenv("OPENROUTER_API_KEY", "test-key")
        state = FakeState()
        ctx = FakeContext(state)
        plugin.register(ctx)

        invalid = [
            {},
            {"answers": {}},
            {"answers": {"decision": {"type": "noul", "noul": "high"}}},
            {"answers": {"decision": {"type": "noul", "noul": 1.5}}},
        ]
        for response in invalid:
            result = ctx.tools[0]["handler"](
                {"kind": "yesno", "question": "Is this ready?"},
                _transport=lambda *_args, _response=response, **_kwargs: _response,
                _state=state,
                _now=lambda: 100.0,
            )
            result = json.loads(result)
            assert result["fallback"] is True
            assert "invalid decision response" in result["reason"]

    def test_checklist_fallback_always_escalates_to_qa_judge(self):
        plugin = _load_plugin()
        fallback = {"fallback": True, "reason": "unreachable"}
        assert plugin.checklist_with_fallback(fallback) == {
            "decision": "qa-judge",
            "source": plugin.SOURCE_CHECKLIST_ESCALATION,
            "jev": fallback,
        }

    def test_extension_census_uses_mixed_signal_for_dominant_frontend(self):
        plugin = _load_plugin()
        result = plugin.route_with_fallback(
            {"fallback": True, "reason": "down"},
            touched_paths=[
                "web/src/App.tsx",
                "web/src/main.tsx",
                "src/api.py",
            ],
        )
        assert result["decision"] == "frontend-worker"


def test_tool_result_is_json_for_hermes_dispatch(monkeypatch):
    plugin = _load_plugin()
    monkeypatch.setenv("OPENROUTER_API_KEY", "test-key")
    ctx = FakeContext()
    plugin.register(ctx)

    def transport(*_args, **_kwargs):
        return {
            "answers": {"decision": {"type": "noul", "noul": 0.7}},
            "usage": {"input_tokens": 8, "output_tokens": 1, "cost": 0.0},
        }

    raw = ctx.tools[0]["handler"](
        {"kind": "yesno", "question": "Is this ready?"},
        _transport=transport,
        _state=FakeState(),
        _now=lambda: 100.0,
    )
    assert isinstance(raw, str)
    assert json.loads(raw)["decision"] is True
