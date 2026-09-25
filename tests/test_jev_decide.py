"""Behavior and failure-path tests for the self-contained jev-decide plugin."""

from __future__ import annotations

import http.server
import importlib.util
import json
import logging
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
