"""`apipe run` waits for CI through GitHub events, limited by time (#795, #783).

The belt, its clock and its sleep are real code over fakes (``test_belt_run.Rig``). The last group starts a real
child process that stands in for ``gh event listen``; nothing reaches the network.
"""
from __future__ import annotations

import contextlib
import os
import signal
import subprocess
import sys
import textwrap
import time
from pathlib import Path

import listen_guard
import pytest

from agentic_pipeline import belt, ci_events, gh_run
from belt_fakes import HEAD_2, FakeCI
from test_belt_run import Rig
from test_gh_timeouts import _running

PR_URL = "https://github.com/owner/repo/pull/7"
EVENT_TYPES = ",".join(f"com.github.pull_request.{kind}.v1" for kind in (
    "check_suite.status.changed", "state.changed", "head.changed"))


# ------------------------------------------------------------------ a fake listener on the fake clock


class FakeListen:
    """``listen(repo, pr, seconds)``: output arrives at ``events`` (fake-clock times); it may end at ``ends``."""

    def __init__(self, rig: Rig, events=(), *, attaches=True, ends=None, size_per_event=100, raises=None,
                 attach_at=0.0):
        self.rig, self.events, self.attaches, self.ends = rig, list(events), attaches, ends
        self.attach_at = attach_at
        self.size_per_event, self.raises = size_per_event, raises
        self.starts: list[tuple[str, int, float]] = []
        self.open = 0

    @contextlib.contextmanager
    def __call__(self, repo, pr, seconds):
        self.starts.append((repo, pr, seconds))
        if self.raises:
            raise self.raises
        self.open += 1
        try:
            yield self
        finally:
            self.open -= 1

    def ended(self):
        return 1 if self.ends is not None and self.rig.time.now >= self.ends else None

    def size(self):
        arrived = sum(1 for t in self.events if t <= self.rig.time.now)
        attached = self.attaches and self.rig.time.now >= self.attach_at
        return (80 if attached else 0) + arrived * self.size_per_event

    def last_line(self):
        return "unknown command \"event\" for \"gh\""


class TimedCI(FakeCI):
    """CI that passes from ``passes_at`` on; records when it was read and may take ``takes`` seconds."""

    def __init__(self, rig: Rig, passes_at=None, takes=0.0, head_at=None):
        super().__init__(["pending"])
        self.rig, self.passes_at, self.takes, self.head_at = rig, passes_at, takes, head_at
        self.reads: list[float] = []

    def observe(self, repo, pr_number):
        now = self.rig.time.now
        self.reads.append(now)
        self.states = ["passed" if self.passes_at is not None and now >= self.passes_at else "pending"]
        if self.head_at is not None:
            self.head_of = lambda: HEAD_2 if now >= self.head_at else "f" * 40
        self.rig.time.now += self.takes
        return super().observe(repo, pr_number)


def _rig(tmp_path, *, events=(), ci=None, listen=None, **listen_kw):
    rig = Rig(tmp_path)
    rig.ci = TimedCI(rig, **(ci or {}))
    rig.listen = FakeListen(rig, events, **listen_kw) if listen is None else listen
    return rig


def _run(rig, limit=3600.0, **kw):
    return rig.run(listen=rig.listen, ci_wait_seconds=limit, **kw)


def _gaps(times):
    return [b - a for a, b in zip(times, times[1:], strict=False)]


def test_an_event_wakes_the_wait(tmp_path):
    rig = _rig(tmp_path, events=[100], ci={"passes_at": 90})
    assert _run(rig).outcome == "merge_decision"
    assert len(rig.ci.reads) == 2 and 100 <= rig.ci.reads[1] <= 102
    assert rig.listen.starts == [("owner/repo", 7, 3600.0)] and rig.listen.open == 0


def test_without_an_event_the_reads_are_the_fallback_interval_apart(tmp_path):
    rig = _rig(tmp_path)
    res = _run(rig, limit=900)
    assert res.outcome == "waiting" and res.waiting_on.startswith("CI for PR #7 is still pending")
    assert ci_events.EVENT_FALLBACK_SECONDS == 300
    assert _gaps(rig.ci.reads)[:2] == [300, 300] and len(rig.ci.reads) == 4
    assert rig.listen.open == 0


def test_a_missed_event_only_delays_the_result_until_the_timeout(tmp_path):
    rig = _rig(tmp_path, ci={"passes_at": 50})
    assert _run(rig).outcome == "merge_decision"
    assert len(rig.ci.reads) == 2 and _gaps(rig.ci.reads) == [300]


def test_an_event_during_a_read_is_not_lost(tmp_path):
    rig = _rig(tmp_path, events=[30], ci={"passes_at": 40, "takes": 60})  # arrives while the first read runs
    assert _run(rig).outcome == "merge_decision"
    assert _gaps(rig.ci.reads)[0] <= 60 + ci_events.EVENT_GAP_SECONDS


def test_a_burst_of_repeated_events_leads_to_at_most_one_read_per_short_interval(tmp_path):
    rig = _rig(tmp_path, events=[10 + i / 4 for i in range(240)])  # 4 per second for a minute
    _run(rig, limit=120)
    assert min(_gaps(rig.ci.reads)[:-1]) >= ci_events.EVENT_GAP_SECONDS
    assert len(rig.ci.reads) <= 120 / ci_events.EVENT_GAP_SECONDS + 1


def test_an_event_is_only_a_wake_up_and_a_changed_head_is_read_from_github(tmp_path):
    rig = _rig(tmp_path, events=[50, 100], ci={"passes_at": 0, "head_at": 100})
    assert _run(rig).outcome == "merge_decision"
    assert len(rig.ci.reads) == 3 and rig.ci.reads[1] >= 50 and rig.ci.reads[2] >= 100


def test_garbage_output_beyond_the_limit_ends_the_listener(tmp_path, capsys):
    rig = _rig(tmp_path, events=[20], size_per_event=ci_events.OUTPUT_LIMIT_BYTES)
    res = _run(rig, limit=120)
    assert res.outcome == "waiting" and rig.listen.open == 0
    assert set(_gaps(rig.ci.reads)[1:-1]) == {30}  # the last read is at the time limit
    assert capsys.readouterr().err.count("CI events") == 1


@pytest.mark.parametrize("listen_kw", [
    {"ends": 0},                                             # early exit: gh without the subcommand, not enabled
    {"attaches": False},                                     # never starts
    {"raises": FileNotFoundError("gh")},                     # cannot be started
    {"raises": ValueError("not an owner/name repository")},
], ids=["early_exit", "never_starts", "no_gh", "bad_repository"])
def test_a_listener_that_does_not_work_is_said_once_and_the_belt_polls(tmp_path, capsys, listen_kw):
    rig = _rig(tmp_path, **listen_kw)
    res = _run(rig, limit=300)
    assert res.outcome == "waiting" and rig.listen.open == 0
    assert set(_gaps(rig.ci.reads)[:-1]) == {belt.POLL_SECONDS}
    err = capsys.readouterr().err
    assert err.count("CI events") == 1 and f"every {belt.POLL_SECONDS} s" in err
    assert len(rig.listen.starts) == 1


def test_a_listener_that_ends_mid_wait_leads_to_a_read_and_is_not_restarted(tmp_path, capsys):
    rig = _rig(tmp_path, ends=100, ci={"passes_at": 200})
    assert _run(rig).outcome == "merge_decision"
    assert 100 <= rig.ci.reads[1] <= 102 and set(_gaps(rig.ci.reads[1:])) == {30}
    assert len(rig.listen.starts) == 1 and rig.listen.open == 0
    assert capsys.readouterr().err.count("CI events") == 1


def test_a_failed_listener_is_not_started_again_by_a_later_wait(tmp_path, capsys):
    rig = _rig(tmp_path, ends=0)
    b = rig.belt(listen=rig.listen, ci_wait_seconds=60)
    assert b.run("feat").outcome == "waiting" and b.run("feat").outcome == "waiting"
    assert len(rig.listen.starts) == 1 and capsys.readouterr().err.count("CI events") == 1


def test_the_listener_is_closed_before_a_ci_fix_worker_runs(tmp_path, monkeypatch):
    rig = _rig(tmp_path)
    rig.ci.observe = lambda repo, pr: {"state": "failed", "head": HEAD_2, "required_failures": []}
    seen = []
    monkeypatch.setattr(belt.Belt, "_ci_failed", lambda self, *a: seen.append(rig.listen.open) or belt.RunResult(
        "waiting", waiting_on="fix"))
    assert _run(rig).waiting_on == "fix"
    assert seen == [0]


def test_the_listener_is_closed_when_a_read_raises(tmp_path):
    rig = _rig(tmp_path)

    def observe(repo, pr):
        raise KeyboardInterrupt

    rig.ci.observe = observe
    with pytest.raises(KeyboardInterrupt):
        _run(rig)
    assert rig.listen.open == 0 and len(rig.listen.starts) == 1


def test_a_read_that_failed_is_repeated_after_the_poll_interval(tmp_path):
    """Three broken reads still stop the belt in about a minute, not after three fallback intervals."""
    rig = _rig(tmp_path)
    reads = []

    def observe(repo, pr):
        reads.append(rig.time.now)
        return {"state": "auth_error", "diagnostic": "HTTP 401"}

    rig.ci.observe = observe
    res = _run(rig)
    assert res.outcome == "stopped" or res.decision, res.render()
    assert "3 consecutive failed reads" in "\n".join(res.render())
    assert _gaps(reads) == [30, 30]


@pytest.mark.parametrize("events", [[5], [3 + 4 * i for i in range(30)]], ids=["one", "many"])
def test_an_event_does_not_shorten_the_pause_after_a_failed_read(tmp_path, events):
    rig = _rig(tmp_path, events=events)
    reads = []

    def observe(repo, pr):
        reads.append(rig.time.now)
        return {"state": "auth_error", "diagnostic": "HTTP 401"}

    rig.ci.observe = observe
    res = _run(rig)
    assert "3 consecutive failed reads" in "\n".join(res.render())
    assert _gaps(reads) == [belt.POLL_SECONDS, belt.POLL_SECONDS]


def test_an_event_after_a_failed_read_is_covered_by_the_read_at_the_end_of_the_pause(tmp_path):
    rig = _rig(tmp_path, events=[5])
    reads = []

    def observe(repo, pr):
        reads.append(rig.time.now)
        return {"state": "auth_error" if len(reads) == 1 else "pending", "diagnostic": "not yet"}

    rig.ci.observe = observe
    assert _run(rig, limit=600).outcome == "waiting"
    assert _gaps(reads)[:2] == [belt.POLL_SECONDS, ci_events.EVENT_FALLBACK_SECONDS]


@pytest.mark.parametrize("listen_kw, first", [
    ({"attach_at": 12}, 12 + ci_events.TICK_SECONDS),  # one tick for the rest of the message
    ({"attaches": False}, ci_events.ATTACH_SECONDS),
], ids=["attached", "not_attached"])
def test_the_first_read_comes_after_the_attach_message_or_its_limit(tmp_path, listen_kw, first):
    rig = _rig(tmp_path, **listen_kw)
    _run(rig, limit=120)
    assert rig.ci.reads[0] == first


def test_the_guard_refuses_a_real_listener(tmp_path, monkeypatch):
    monkeypatch.setenv("PATH", str(tmp_path))  # no gh to find, should the guard not work
    with pytest.raises(RuntimeError, match="real gh event listen"):
        with ci_events.start_gh("owner/repo", 7, 1):
            pass
    (line,) = listen_guard.drain()
    assert PR_URL in line


def test_slow_reads_end_at_the_ci_time_limit(tmp_path):
    rig = _rig(tmp_path, ci={"takes": 60})
    start = rig.time.now
    res = rig.run(ci_wait_seconds=600)
    assert res.outcome == "waiting"
    assert rig.time.now - start <= 600 + 60 and len(rig.ci.reads) <= 600 / 90 + 2


def test_slow_reads_end_at_the_worker_time_limit(tmp_path):
    rig = Rig(tmp_path)
    reads = []

    def observe(run):
        reads.append(rig.time.now)
        rig.time.now += 60
        return {"state": "running"}

    rig.implementer.observe = observe
    assert rig.run(worker_wait_seconds=600).outcome == "waiting"
    assert rig.time.now <= 600 + 60 and len(reads) <= 600 / 90 + 2


def test_without_a_listener_the_polling_rate_is_as_before(tmp_path, capsys):
    rig = _rig(tmp_path)
    assert rig.run(ci_wait_seconds=300).outcome == "waiting"
    assert rig.ci.reads == [30.0 * i for i in range(11)]
    assert "CI events" not in capsys.readouterr().err


# ------------------------------------------------------------------ the real child process

#: Stands in for ``gh event listen``: says what it was asked, starts a child of its own and stays.
FAKE_LISTEN = """
import json, os, subprocess, sys, time
here = os.path.dirname(os.path.abspath(__file__))
with open(os.path.join(here, "argv.json"), "w", encoding="utf-8") as out:
    json.dump(sys.argv[1:], out)
child = subprocess.Popen([sys.executable, "-c", "import time; time.sleep(600)"])
with open(os.path.join(here, "pids.tmp"), "w", encoding="utf-8") as out:
    out.write(f"{os.getpid()} {child.pid}")
os.replace(os.path.join(here, "pids.tmp"), os.path.join(here, "pids"))
print("Listening for events.", file=sys.stderr, flush=True)
time.sleep(600)
"""

#: Replaces ``gh`` by a script in this process (and in the driver of the signal test).
REDIRECT = """
import subprocess, sys
_real = subprocess.Popen
class _Popen(_real):
    def __init__(self, args, *rest, **kwargs):
        if isinstance(args, list) and args[:1] == ["gh"]:
            args = [sys.executable, SCRIPT, *args[1:]]
        super().__init__(args, *rest, **kwargs)
"""


@pytest.fixture
def fake_gh(tmp_path, monkeypatch):
    script = tmp_path / "fake_listen.py"
    script.write_text(FAKE_LISTEN, encoding="utf-8")
    space = {"SCRIPT": str(script)}
    exec(REDIRECT, space)  # noqa: S102
    monkeypatch.setattr(subprocess, "Popen", space["_Popen"])
    return script


def _pids(script: Path) -> list[int]:
    path = script.with_name("pids")
    deadline = time.monotonic() + 30
    while not path.exists() and time.monotonic() < deadline:
        time.sleep(0.05)
    return [int(p) for p in path.read_text(encoding="utf-8").split()]


def _gone(pids: list[int]) -> None:
    deadline = time.monotonic() + 15
    while (left := [p for p in pids if _running(p)]) and time.monotonic() < deadline:
        time.sleep(0.05)
    assert left == []


def _events() -> ci_events.CiEvents:
    return ci_events.CiEvents(ci_events.start_gh, clock=time.monotonic, sleep=lambda s: time.sleep(min(s, 0.05)),
                              poll_seconds=30)


def test_the_listener_asks_for_this_pull_request_and_ends_by_itself(fake_gh):
    import json

    with _events().waiting("owner/repo", 7, 600):
        pids = _pids(fake_gh)
    argv = json.loads(fake_gh.with_name("argv.json").read_text(encoding="utf-8"))
    assert argv == ["event", "listen", "--resource", PR_URL, "--event", EVENT_TYPES, "--follow",
                    "--timeout", f"{600 + gh_run.GH_TIMEOUT_SECONDS}s"]
    _gone(pids)


@pytest.mark.parametrize("way", ["return", RuntimeError, KeyboardInterrupt])
def test_no_listener_process_is_left(fake_gh, way):
    def wait():
        with _events().waiting("owner/repo", 7, 600):
            assert all(_running(p) for p in _pids(fake_gh))
            if way != "return":
                raise way()

    if way == "return":
        wait()
    else:
        with pytest.raises(way):
            wait()
    _gone(_pids(fake_gh))


def test_no_listener_process_is_left_after_the_belts_time_limit(fake_gh, tmp_path):
    rig = _rig(tmp_path / "rig", listen=ci_events.start_gh)
    started = time.monotonic()
    res = rig.run(listen=ci_events.start_gh, ci_wait_seconds=2, clock=time.monotonic, sleep=time.sleep)
    assert res.outcome == "waiting" and time.monotonic() - started < 30
    _gone(_pids(fake_gh))


def test_a_gh_without_the_subcommand_leads_to_polling(fake_gh, capsys):
    fake_gh.write_text('import sys\nsys.exit(\'unknown command "event" for "gh"\')\n', encoding="utf-8")
    slept = []
    events = ci_events.CiEvents(ci_events.start_gh, clock=time.monotonic,
                                sleep=lambda s: slept.append(s) or time.sleep(min(s, 0.2)), poll_seconds=30)
    with events.waiting("owner/repo", 7, 600) as wait:
        wait.pause(600)
    assert slept[-1] == 30
    err = capsys.readouterr().err
    assert 'unknown command "event"' in err and "every 30 s" in err


@pytest.mark.skipif(os.name != "posix", reason="SIGTERM and SIGHUP end a process on POSIX only")
@pytest.mark.parametrize("signame, during_gh", [("SIGTERM", False), ("SIGHUP", False), ("SIGTERM", True)])
def test_a_signal_that_ends_the_belt_ends_the_listener(tmp_path, signame, during_gh):
    script = tmp_path / "fake_listen.py"
    script.write_text(FAKE_LISTEN, encoding="utf-8")
    driver = tmp_path / "driver.py"
    driver.write_text(textwrap.dedent(f"""
        SCRIPT = {str(script)!r}
        {textwrap.indent(REDIRECT, " " * 8).strip()}
        subprocess.Popen = _Popen
        import time
        from agentic_pipeline import ci_events, gh_run
        events = ci_events.CiEvents(ci_events.start_gh, clock=time.monotonic, sleep=time.sleep, poll_seconds=30)
        with events.waiting("owner/repo", 7, 600):
            if {during_gh}:
                gh_run.run([sys.executable, "-c", "print(1)"])  # a nested gh call keeps the listener covered
            print("waiting", flush=True)
            time.sleep(600)
    """), encoding="utf-8")
    process = subprocess.Popen([sys.executable, str(driver)], stdout=subprocess.PIPE, text=True)
    try:
        assert process.stdout.readline() == "waiting\n"
        pids = _pids(script)
        signum = getattr(signal, signame)
        process.send_signal(signum)
        assert process.wait(timeout=30) == -signum
        _gone(pids)
    finally:
        process.kill()
        process.wait()


@pytest.mark.skipif(os.name != "posix", reason="SIGTERM and SIGHUP end a process on POSIX only")
def test_a_signal_during_a_gh_call_inside_the_wait_ends_both(tmp_path):
    script = tmp_path / "fake_listen.py"
    script.write_text(FAKE_LISTEN, encoding="utf-8")
    other = tmp_path / "read.py"
    other.write_text("import os, sys, time\nprint(os.getpid(), file=open(sys.argv[1], 'w'), flush=True)\n"
                     "time.sleep(600)\n", encoding="utf-8")
    pidfile = tmp_path / "readpid"
    driver = tmp_path / "driver.py"
    driver.write_text(textwrap.dedent(f"""
        SCRIPT = {str(script)!r}
        {textwrap.indent(REDIRECT, " " * 8).strip()}
        subprocess.Popen = _Popen
        import time
        from agentic_pipeline import ci_events, gh_run
        events = ci_events.CiEvents(ci_events.start_gh, clock=time.monotonic, sleep=time.sleep, poll_seconds=30)
        with events.waiting("owner/repo", 7, 600):
            gh_run.run([sys.executable, {str(other)!r}, {str(pidfile)!r}])
    """), encoding="utf-8")
    process = subprocess.Popen([sys.executable, str(driver)])
    try:
        deadline = time.monotonic() + 30
        while not (pidfile.exists() and pidfile.read_text().strip()) and time.monotonic() < deadline:
            time.sleep(0.05)
        pids = [*_pids(script), int(pidfile.read_text())]
        process.send_signal(signal.SIGTERM)
        assert process.wait(timeout=30) == -signal.SIGTERM
        _gone(pids)
    finally:
        process.kill()
        process.wait()
