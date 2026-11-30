"""A small, fail-soft Hermes tool for TypeSafe Jev decisions.

Only the verified OpenRouter Decisions transport is implemented here. The
request uses one ``noul`` question for every public decision kind; callers
normalize that float into Yes/No, an ordered option interval, or a numeric
score. Jev is advisory: every transport, response, configuration, and budget
failure is returned to the caller as a fallback marker.
"""

from __future__ import annotations

import json
import logging
import math
import os
import socket
import threading
import time
import urllib.error
import urllib.request
from datetime import datetime, timezone
from pathlib import PurePosixPath
from typing import Any, Callable, Mapping, Sequence

logger = logging.getLogger(__name__)

DECISIONS_URL = "https://openrouter.ai/api/alpha/decisions"
MODEL = "~typesafe/jev-latest"
TIMEOUT_SECONDS = 2.0
DEFAULT_DAILY_INPUT_TOKEN_BUDGET = 10_000
# The token cap alone is not a hard ceiling: `usage` is OPTIONAL in the verified
# response contract, and a response without it contributes 0 tokens, so a
# degraded upstream that stopped reporting usage would leave the cap unable to
# fire. A second, independent cap on calls per day still bounds spend in that
# case, because every call costs money even when nothing is reported back.
DEFAULT_DAILY_CALL_BUDGET = 100
_BUDGET_STATE_KEY = "budget"
# Public, non-credential identifiers. The secrets gate flags any >=20-char
# literal above 3.5 bits/char, and long snake_case identifiers clear that bar
# by accident. Each is allowlisted inline with a task reference, which is the
# escape hatch the gate documents for a false positive (see secrets.py).
DAILY_BUDGET_ENV = "JEV_DECIDE_DAILY_INPUT_TOKEN_BUDGET"  # g0:allow:secrets t_0c9f247c
DAILY_CALL_BUDGET_ENV = "JEV_DECIDE_DAILY_CALL_BUDGET"  # g0:allow:secrets t_0c9f247c
SOURCE_JEV = "jev"
SOURCE_FILE_CENSUS = "deterministic-file-extension-census"  # g0:allow:secrets t_0c9f247c
SOURCE_CHECKLIST_ESCALATION = "deterministic-checklist-escalation"  # g0:allow:secrets t_0c9f247c
_BACKEND_SUFFIXES = frozenset({".py", ".pyi", ".cs", ".go", ".rs", ".java", ".kt", ".rb", ".php"})
_FRONTEND_SUFFIXES = frozenset({".ts", ".tsx", ".js", ".jsx", ".vue", ".svelte", ".css", ".scss"})
_DOC_SUFFIXES = frozenset({".md", ".mdx", ".rst", ".txt"})


class TransportError(RuntimeError):
    """A remote decision transport failed safely."""


class TransportTimeout(TransportError):
    """The remote decision transport exceeded its hard timeout."""


class DecisionResponseError(ValueError):
    """The response did not contain the one expected normalized noul answer."""


def _json_result(value: Mapping[str, Any]) -> str:
    return json.dumps(value, ensure_ascii=False, separators=(",", ":"))


def _fallback(reason: str) -> dict[str, Any]:
    logger.warning("jev-decide fallback: %s", reason)
    return {"fallback": True, "reason": reason}


def _utc_date(now: float) -> str:
    return datetime.fromtimestamp(now, tz=timezone.utc).date().isoformat()


def _normalise_options(kind: str, raw: Any) -> list[str] | None:
    if raw is None:
        if kind == "choice":
            # `options` is not in the schema's required list, so a `choice`
            # call without it is legal input the model may actually send. It
            # has to come back as a ValueError so the handler returns a
            # fallback marker and the caller keeps its deterministic path.
            raise ValueError("choice requires at least two options")
        return None
    if not isinstance(raw, Sequence) or isinstance(raw, (str, bytes, bytearray)):
        raise ValueError("options must be an array of non-empty strings")
    options = [str(option).strip() for option in raw]
    if any(not option for option in options):
        raise ValueError("options must contain only non-empty strings")
    if len(options) != len(set(options)):
        raise ValueError("options must be unique")
    if kind == "choice" and len(options) < 2:
        raise ValueError("choice requires at least two options")
    if kind != "choice" and options:
        raise ValueError("options are only valid for choice decisions")
    return options


def _question_instructions(kind: str, question: str, options: list[str] | None) -> str:
    question = question.strip()
    if not question:
        raise ValueError("question must be a non-empty string")
    if kind == "yesno":
        return f"{question} Return 1 for yes and 0 for no."
    if kind == "choice":
        names = ", ".join(_require_options(options))
        return (
            f"{question} Map the support for the ordered options {names} onto 0..1; "
            "pick the strongest option by splitting the range into equal intervals."
        )
    return (
        f"{question} Return the support for the score on a 0..1 scale, where 0 is "
        "the lowest score and 1 is the highest score."
    )


def _require_options(options: list[str] | None) -> list[str]:
    """Guard for the two choice paths that cannot build an option mapping.

    An ``assert`` would be the obvious choice, but asserts vanish under
    ``python -O`` and the bare ``None`` case raises ``AssertionError``, which
    the handler's ``except ValueError`` does not catch: the call would escape
    into the tool dispatcher as a hard error and the caller would never see a
    fallback marker. A plain ValueError is caught on every path.
    """
    if not options:
        raise ValueError("choice requires at least two options")
    return options


def _extract_noul(response: Any) -> float:
    if not isinstance(response, Mapping):
        raise DecisionResponseError("response root is not an object")
    answers = response.get("answers")
    if not isinstance(answers, Mapping):
        raise DecisionResponseError("response has no answers object")
    answer = answers.get("decision")
    if not isinstance(answer, Mapping) or answer.get("type") != "noul":
        raise DecisionResponseError("response has no noul answer for decision")
    value = answer.get("noul")
    if isinstance(value, bool) or not isinstance(value, (int, float)):
        raise DecisionResponseError("noul answer is not numeric")
    number = float(value)
    if not math.isfinite(number) or not 0.0 <= number <= 1.0:
        raise DecisionResponseError("noul answer is outside 0..1")
    return number


def _finite_number(value: Any, label: str) -> float:
    """Return a finite, non-negative float or raise DecisionResponseError.

    A guard of ``isinstance(value, (int, float)) and value >= 0`` is not
    enough: ``NaN`` fails every comparison and ``1e400`` parses to ``inf``, and
    both are strictly valid JSON. The non-finite pair then survives a later
    ``int()``/``float()`` as a plain OverflowError/ValueError, which escapes
    the accounting path and turns a decision into a hard tool error. An int too
    large even to convert (``1`` followed by 400 zeros) raises the same way, so
    the conversion is guarded too.
    """
    if isinstance(value, bool) or not isinstance(value, (int, float)):
        raise DecisionResponseError(f"{label} is not a number")
    try:
        number = float(value)
    except (OverflowError, ValueError) as exc:
        raise DecisionResponseError(f"{label} is not a finite number") from exc
    if not math.isfinite(number):
        raise DecisionResponseError(f"{label} is not a finite number")
    if number < 0:
        raise DecisionResponseError(f"{label} is not a non-negative number")
    return number


def _usage(response: Any) -> dict[str, int | float]:
    raw = response.get("usage", {}) if isinstance(response, Mapping) else {}
    if not isinstance(raw, Mapping):
        raise DecisionResponseError("usage is not an object")
    result: dict[str, int | float] = {}
    for key in ("input_tokens", "output_tokens"):
        result[key] = int(_finite_number(raw.get(key, 0), f"usage.{key}"))
    result["cost"] = _finite_number(raw.get("cost", 0.0), "usage.cost")
    return result


def normalize_response(
    kind: str,
    options: list[str] | None,
    response: Mapping[str, Any],
) -> dict[str, Any]:
    """Map the verified noul answer to the public decision shape."""
    raw_noul = _extract_noul(response)
    if kind == "yesno":
        decision: bool | str | float = raw_noul >= 0.5
    elif kind == "choice":
        choices = _require_options(options)
        decision = choices[min(len(choices) - 1, int(raw_noul * len(choices)))]
    elif kind == "score":
        decision = raw_noul
    else:
        raise ValueError(f"unsupported decision kind: {kind}")
    return {
        "decision": decision,
        "confidence": raw_noul,
        "raw_noul": raw_noul,
        "usage": _usage(response),
    }


def _timeout_reason(timeout: float) -> str:
    return f"decision transport exceeded {timeout:.1f}s"


def _response_socket(response: Any) -> Any:
    """Best-effort reach for the socket behind an urlopen response.

    urllib returns an ``HTTPResponse`` whose buffered reader wraps a
    ``SocketIO``; the socket is what ``settimeout`` must be applied to. If the
    chain ever changes shape we return ``None`` and the caller still bounds
    every read with the initial urlopen timeout.
    """
    buffered = getattr(response, "fp", None)
    raw = getattr(buffered, "raw", None)
    sock = getattr(raw, "_sock", None)
    if sock is None:
        sock = getattr(raw, "_fp", None)
    return sock


def _read_body(response: Any, deadline: float, timeout: float) -> bytes:
    """Read the whole body under a real wall-clock deadline.

    ``urlopen(timeout=...)`` is a per-socket-operation timeout: a server that
    sends one byte just under that gap resets the clock on every read, so the
    call can stay alive indefinitely. Two things make the bound real here:
    ``read1`` performs a single raw read per call (``read`` loops until EOF),
    and the socket timeout is re-armed to the *remaining* budget before each
    one, so the sum of all reads can never exceed the deadline.

    A known Content-Length lets us stop at the exact end of the body, which
    matters because http.client closes the socket once the body is complete:
    a further ``settimeout`` on it would fail with EBADF.
    """
    sock = _response_socket(response)
    read1 = getattr(response, "read1", None) or response.read
    expected = getattr(response, "length", None)
    if not isinstance(expected, int) or expected < 0:
        expected = None
    chunks = bytearray()
    while expected is None or len(chunks) < expected:
        remaining = deadline - time.monotonic()
        if remaining <= 0:
            raise TransportTimeout(_timeout_reason(timeout))
        if sock is not None:
            try:
                sock.settimeout(remaining)
            except OSError:
                # The socket went away; the read below cannot block on it.
                sock = None
        try:
            chunk = read1(64)
        except (socket.timeout, TimeoutError) as exc:
            raise TransportTimeout(_timeout_reason(timeout)) from exc
        if not chunk:
            return bytes(chunks)
        chunks.extend(chunk)
    return bytes(chunks)


def _openrouter_transport(
    payload: Mapping[str, Any],
    headers: Mapping[str, str],
    timeout: float,
) -> Mapping[str, Any]:
    body = json.dumps(payload, ensure_ascii=False, separators=(",", ":")).encode("utf-8")
    request = urllib.request.Request(
        DECISIONS_URL,
        data=body,
        headers={
            **headers,
            "HTTP-Referer": "https://github.com/janne022/agentic-pipeline",
            "X-Title": "agentic-pipeline jev-decide",
        },
        method="POST",
    )
    outcome: dict[str, Any] = {}
    finished = threading.Event()

    def worker() -> None:
        try:
            outcome["value"] = _urlopen_once(request, timeout)
        except BaseException as exc:  # noqa: BLE001 - handed to the caller below
            outcome["error"] = exc
        finally:
            finished.set()

    # The advertised 2s bound must be a real wall-clock deadline over EVERY
    # phase, and the header phase runs inside urlopen where a caller has no
    # handle to bound: `urlopen(timeout=)` is per-socket-operation, so a server
    # that trickles the status line and headers resets the clock on every byte
    # and the call never returns. The only stdlib bound that covers it is to
    # stop waiting at the deadline, which needs the work off this thread.
    # The thread is a daemon, so a wedged socket can never hold up interpreter
    # shutdown; its socket is also left to time out on its own.
    thread = threading.Thread(target=worker, name="jev-transport", daemon=True)
    thread.start()
    if not finished.wait(timeout):
        raise TransportTimeout(_timeout_reason(timeout))
    error = outcome.get("error")
    if error is not None:
        raise error
    return outcome["value"]


def _urlopen_once(request: Any, timeout: float) -> Mapping[str, Any]:
    """One request/response round trip, with the body read under a deadline."""
    deadline = time.monotonic() + timeout
    try:
        with urllib.request.urlopen(request, timeout=timeout) as response:
            raw_body = _read_body(response, deadline, timeout)
    except urllib.error.HTTPError as exc:
        try:
            detail = exc.read().decode("utf-8", errors="replace")[:200]
        except OSError:
            detail = ""
        suffix = f": {detail}" if detail else ""
        raise TransportError(f"Jev request failed (HTTP {exc.code}){suffix}") from exc
    except (urllib.error.URLError, TimeoutError) as exc:
        reason = getattr(exc, "reason", exc)
        if isinstance(reason, TimeoutError) or isinstance(exc, TimeoutError):
            raise TransportTimeout(_timeout_reason(timeout)) from exc
        raise TransportError(f"decision endpoint is unreachable: {reason}") from exc
    except (OSError, UnicodeError, json.JSONDecodeError) as exc:
        raise TransportError(f"invalid decision transport response: {exc}") from exc
    try:
        decoded = json.loads(raw_body.decode("utf-8"))
    except (UnicodeError, json.JSONDecodeError) as exc:
        raise TransportError(f"invalid decision transport response: {exc}") from exc
    if not isinstance(decoded, Mapping):
        raise TransportError("invalid decision transport response: root is not an object")
    return decoded


def _budget(state: Any, now: float) -> dict[str, int | str]:
    if state is None:
        return {"date": _utc_date(now), "input_tokens": 0, "calls": 0}
    try:
        raw = state.get(_BUDGET_STATE_KEY, {})
    except Exception:
        return {"date": _utc_date(now), "input_tokens": 0, "calls": 0}
    if not isinstance(raw, Mapping):
        return {"date": _utc_date(now), "input_tokens": 0, "calls": 0}
    today = _utc_date(now)
    if raw.get("date") != today:
        return {"date": today, "input_tokens": 0, "calls": 0}
    try:
        tokens = int(raw.get("input_tokens", 0))
        calls = int(raw.get("calls", 0))
    except (TypeError, ValueError, OverflowError):
        tokens = 0
        calls = 0
    return {
        "date": today,
        "input_tokens": max(0, tokens),
        "calls": max(0, calls),
    }


def _daily_token_budget() -> int:
    return _positive_env_int(DAILY_BUDGET_ENV, DEFAULT_DAILY_INPUT_TOKEN_BUDGET)


def _daily_call_budget() -> int:
    return _positive_env_int(DAILY_CALL_BUDGET_ENV, DEFAULT_DAILY_CALL_BUDGET)


def _positive_env_int(name: str, default: int) -> int:
    raw = os.environ.get(name, "")
    try:
        value = int(raw)
    except ValueError:
        return default
    return value if value > 0 else default


def _budget_fallback(budget: Mapping[str, Any]) -> str | None:
    """Return the reason the R-O5 daily budget is spent, or None to proceed."""
    used_tokens = int(budget["input_tokens"])
    token_budget = _daily_token_budget()
    if used_tokens >= token_budget:
        return f"daily input-token budget exhausted ({used_tokens}/{token_budget})"
    used_calls = int(budget["calls"])
    call_budget = _daily_call_budget()
    if used_calls >= call_budget:
        return f"daily decision-call budget exhausted ({used_calls}/{call_budget})"
    return None


def _reported_usage(response: Any) -> dict[str, int | float] | None:
    """Best-effort `usage` read for a response we are about to reject.

    Never raises: the call it serves is already on its way to a fallback, and
    a second exception from the accounting path would escape into the tool
    dispatcher and cost the caller its fallback marker. Returns None when the
    upstream reported nothing usable, which still costs one call.

    The catch is deliberately ``Exception`` and not ``DecisionResponseError``:
    that class subclasses ValueError, not the other way round, so a plain
    ValueError/OverflowError from a non-finite or over-large number would
    otherwise sail past it. Catching Exception makes "never raises" a property
    of this function rather than a property of the types it happens to see
    today. A usage block whose own ``get`` raises is the same shape.

    An expected rejection is not news — the fallback reason already carries it
    — so only a genuinely unexpected failure is logged with a traceback.
    """
    try:
        return _usage(response)
    except DecisionResponseError as exc:
        logger.debug("jev-decide usage rejected as unusable: %s", exc)
        return None
    except Exception:
        logger.warning("jev-decide usage not readable; recording the call only", exc_info=True)
        return None


def _record_budget(
    state: Any,
    now: float,
    usage: Mapping[str, Any] | None = None,
) -> None:
    """Log the call and advance the R-O5 daily counters.

    Called for EVERY transport attempt, not only for a usable answer. A call
    that times out or errors is still billed upstream, and a response whose
    answer is rejected still carries a real `usage` block; if those attempts
    advanced neither counter the daily cap could never fire, which leaves
    unbounded retries against a sick endpoint as the one case it must stop.
    ``usage=None`` means "attempted, nothing reported", which still costs one
    call.
    """
    if usage is None:
        logger.info(
            "jev-decide usage model=jev-decide input_tokens=0 output_tokens=0 cost=0 "
            "(no usable usage reported)"
        )
    else:
        logger.info(
            "jev-decide usage model=jev-decide input_tokens=%s output_tokens=%s cost=%s",
            usage["input_tokens"],
            usage["output_tokens"],
            usage["cost"],
        )
    if state is None:
        return
    budget = _budget(state, now)
    reported = usage or {}
    budget["input_tokens"] = int(budget["input_tokens"]) + int(reported.get("input_tokens", 0))
    budget["calls"] = int(budget["calls"]) + 1
    try:
        state.set(_BUDGET_STATE_KEY, budget)
    except Exception:
        # A corrupt or unwritable state file must not turn a good decision into
        # a hard tool error: the caller would lose its fallback marker and the
        # deterministic path. Lose the accounting, keep the decision.
        logger.warning(
            "jev-decide budget not recorded; continuing without usage accounting",
            exc_info=True,
        )


def _handle(
    args: Mapping[str, Any],
    *,
    _transport: Callable[..., Mapping[str, Any]] = _openrouter_transport,
    _state: Any = None,
    _now: Callable[[], float] = time.time,
) -> str:
    kind = str(args.get("kind", ""))
    if kind not in {"choice", "yesno", "score"}:
        return _json_result(_fallback("kind must be choice, yesno, or score"))
    raw_question = args.get("question")
    if not isinstance(raw_question, str):
        return _json_result(_fallback("question must be a string"))
    try:
        options = _normalise_options(kind, args.get("options"))
        instructions = _question_instructions(kind, raw_question, options)
    except ValueError as exc:
        return _json_result(_fallback(str(exc)))

    now = _now()
    spent = _budget_fallback(_budget(_state, now))
    if spent is not None:
        return _json_result(_fallback(spent))

    key = os.environ.get("OPENROUTER_API_KEY", "").strip()
    if not key:
        return _json_result(_fallback("missing OPENROUTER_API_KEY"))

    state = args.get("state", "")
    if not isinstance(state, (str, int, float, bool, Mapping, list, tuple)) or state is None:
        return _json_result(_fallback("state must be a string or JSON value"))
    payload = {
        "model": MODEL,
        "state": state,
        "questions": {"decision": {"type": "noul", "instructions": instructions}},
    }
    # The budget is charged for the ATTEMPT, so a timeout, an HTTP error or a
    # rejected answer still advances the R-O5 counters. Reading `usage` off a
    # response we are about to reject is deliberate: the upstream billed for
    # those tokens, and dropping them would understate the day's spend.
    response: Mapping[str, Any] | None = None
    try:
        response = _transport(
            payload,
            {
                "Authorization": f"Bearer {key}",
                "Content-Type": "application/json",
            },
            TIMEOUT_SECONDS,
        )
        normalized = normalize_response(kind, options, response)
    except TransportTimeout as exc:
        _record_budget(_state, now)
        return _json_result(_fallback(str(exc)))
    except TransportError as exc:
        _record_budget(_state, now)
        return _json_result(_fallback(str(exc)))
    except (DecisionResponseError, ValueError) as exc:
        _record_budget(_state, now, _reported_usage(response))
        return _json_result(_fallback(f"invalid decision response: {exc}"))
    except Exception:
        _record_budget(_state, now, _reported_usage(response))
        logger.exception("jev-decide unexpected transport failure")
        return _json_result(_fallback("unexpected decision transport failure"))

    _record_budget(_state, now, normalized["usage"])
    return _json_result(normalized)


def _path_census(touched_paths: Sequence[str] | None) -> dict[str, int]:
    census = {"backend": 0, "frontend": 0, "docs": 0, "other": 0}
    for raw_path in touched_paths or ():
        path = str(raw_path).replace("\\", "/")
        suffix = PurePosixPath(path).suffix.lower()
        if suffix in _BACKEND_SUFFIXES:
            census["backend"] += 1
        elif suffix in _FRONTEND_SUFFIXES:
            census["frontend"] += 1
        elif suffix in _DOC_SUFFIXES:
            census["docs"] += 1
        else:
            census["other"] += 1
    return census


def route_with_fallback(
    jev_result: Mapping[str, Any],
    *,
    touched_paths: Sequence[str] | None = None,
) -> dict[str, Any]:
    """C-A caller policy: use a Jev choice, or deterministic file routing."""
    if not jev_result.get("fallback") and isinstance(jev_result.get("decision"), str):
        return {
            "decision": jev_result["decision"],
            "source": SOURCE_JEV,
            "jev": dict(jev_result),
        }
    census = _path_census(touched_paths)
    decision = "planner-followup"
    if census["backend"] > census["frontend"]:
        decision = "backend-worker"
    elif census["frontend"] > census["backend"]:
        decision = "frontend-worker"
    return {
        "decision": decision,
        "source": SOURCE_FILE_CENSUS,
        "jev": dict(jev_result),
    }


def checklist_with_fallback(jev_result: Mapping[str, Any]) -> dict[str, Any]:
    """C-B caller policy: a failed Jev pre-screen always escalates to review."""
    if not jev_result.get("fallback") and isinstance(jev_result.get("decision"), (bool, int, float)):
        return {
            "decision": jev_result["decision"],
            "source": SOURCE_JEV,
            "jev": dict(jev_result),
        }
    return {
        "decision": "qa-judge",
        "source": SOURCE_CHECKLIST_ESCALATION,
        "jev": dict(jev_result),
    }


_SCHEMA = {
    "name": "jev_decide",
    "description": (
        "Ask Jev one narrow decision question. Advisory only: use a deterministic "
        "caller fallback when the result has fallback=true."
    ),
    "parameters": {
        "type": "object",
        "properties": {
            "kind": {
                "type": "string",
                "enum": ["choice", "yesno", "score"],
                "description": "Decision normalization kind.",
            },
            "question": {"type": "string", "description": "One narrow decision question."},
            "options": {
                "type": "array",
                "items": {"type": "string"},
                "description": "Ordered options for choice decisions.",
            },
            "state": {
                "type": ["string", "object", "array", "number", "boolean"],
                "description": "Tiny context for this decision.",
            },
        },
        "required": ["kind", "question"],
        "additionalProperties": False,
    },
}


def register(ctx) -> None:
    def handler(
        args: Mapping[str, Any],
        _transport: Callable[..., Mapping[str, Any]] = _openrouter_transport,
        _state: Any = None,
        _now: Callable[[], float] = time.time,
    ) -> str:
        return _handle(
            args,
            _transport=_transport,
            _state=ctx.state if _state is None else _state,
            _now=_now,
        )

    ctx.register_tool(
        name="jev_decide",
        toolset="jev-decide",
        schema=_SCHEMA,
        requires_env=["OPENROUTER_API_KEY"],
        handler=handler,
    )


__all__ = [
    "DECISIONS_URL",
    "MODEL",
    "TIMEOUT_SECONDS",
    "DecisionResponseError",
    "TransportError",
    "TransportTimeout",
    # The gate's >=20-char high-entropy rule flags the identifier itself.
    "checklist_with_fallback",  # g0:allow:secrets t_0c9f247c
    "normalize_response",
    "route_with_fallback",
]
