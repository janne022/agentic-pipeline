"""Stand-in for the ``claude`` executable (#666): emits stream-json, and commits like a worker would.

The test copies this file to ``<bin>/claude`` behind a shebang. It reads ``STUB_CONFIG`` (a JSON file)::

    {"dir": <scratch dir>, "calls": [<call>, ...]}

Worker calls take the ``calls`` entry of their index (the last entry repeats). A call is
``{"mode": "commit"|"nocommit"|"hang"|"descendant", "files": {name: text}}``; with ``"push": true`` the commit
also moves the remote-tracking ref. Before a ``hang``, ``"files"`` are written (uncommitted; with ``"commit": true``
committed, and with ``push`` pushed), ``"dirty"`` files are written after that and ``"result": true`` prints the terminal result. With ``"wait": true`` a
call writes ``worker.pid`` and goes on only once ``<dir>/go`` exists (#826). Each call's prompt is kept as
``prompt-<n>``. ``"error": true`` ends a call with an error result, ``"limit": true`` with a usage limit. A reviewer call
(``--restricted`` in the arguments) takes the ``reviews`` entry of its index (the last entry repeats; without
``reviews`` it approves) as the verdict on the head named in its prompt.
"""
import json
import os
import re
import subprocess
import sys
import time
from pathlib import Path

cfg = json.loads(Path(os.environ["STUB_CONFIG"]).read_text(encoding="utf-8"))
scratch = Path(cfg["dir"])
argv = sys.argv[1:]
flag = next((i for i, a in enumerate(argv) if a in ("--session-id", "--resume")), None)
sid = argv[flag + 1] if flag is not None else "00000000-0000-0000-0000-000000000000"


def emit(event: dict) -> None:
    print(json.dumps(event), flush=True)


def finish(text: str, *, error: bool = False) -> None:
    emit({"type": "assistant", "message": {"content": [{"type": "text", "text": text}]}})
    emit({"type": "result", "subtype": "success", "is_error": error, "session_id": sid, "result": text})


def git(*args: str) -> str:
    return subprocess.run(["git", *args], check=True, capture_output=True, text=True).stdout.strip()


emit({"type": "system", "subtype": "init", "session_id": sid})
if "--restricted" in argv:  # only the read-only reviewer; a repair prompt quotes "qa-judge" too
    head = re.search(r"exact head ([0-9a-f]{40})", argv[-1]).group(1)
    (scratch / "qa-session.json").write_text(json.dumps(
        {"sid": os.getsid(0), "parent_sid": os.getsid(os.getppid()), "pid": os.getpid(), "pgid": os.getpgid(0)}))
    qa = scratch / "qa-calls"
    n = int(qa.read_text()) if qa.exists() else 0
    qa.write_text(str(n + 1))
    reviews = cfg.get("reviews") or ["APPROVE"]
    finish(f"Reviewed.\nVERDICT: {reviews[min(n, len(reviews) - 1)]}\nHEAD: {head}")
    sys.exit(0)

counter = scratch / "worker-calls"
n = int(counter.read_text()) if counter.exists() else 0
counter.write_text(str(n + 1))
(scratch / f"prompt-{n}").write_text(argv[-1], encoding="utf-8")
call = cfg["calls"][min(n, len(cfg["calls"]) - 1)]
mode = call.get("mode", "commit")


def announce() -> None:
    (scratch / "worker.pid.tmp").write_text(str(os.getpid()))
    os.replace(scratch / "worker.pid.tmp", scratch / "worker.pid")


def work(commit: bool) -> None:
    for name, text in call.get("files", {}).items():
        Path(name).write_text(text, encoding="utf-8")
    if not commit:
        return
    git("add", "-A")
    git("commit", "-q", "--allow-empty", "-m", f"worker call {n}")
    if call.get("push"):  # what a successful push does here: git moves the remote-tracking ref
        git("update-ref", f"refs/remotes/origin/{git('rev-parse', '--abbrev-ref', 'HEAD')}", "HEAD")


if mode == "hang":
    work(bool(call.get("commit")))
    for name, text in call.get("dirty", {}).items():
        Path(name).write_text(text, encoding="utf-8")
    if call.get("result"):
        finish("worker done")
    announce()
    time.sleep(600)
    sys.exit(0)
if call.get("wait"):
    announce()
    while not (scratch / "go").exists():
        time.sleep(0.05)
if mode in ("commit", "descendant"):
    work(True)
if call.get("limit"):  # a usage limit ends the run
    emit({"type": "result", "subtype": "success", "is_error": True, "api_error_status": 429, "session_id": sid,
          "result": "limit reached"})
    sys.exit(1)
if call.get("error"):  # the worker ends by itself with an error
    finish("worker failed", error=True)
    sys.exit(1)
if mode == "descendant":
    # A daemon that leaves the worker's session and clears its environment: nothing ties it to the lease.
    pid_file = scratch / "descendant.pid"
    subprocess.Popen(
        ["sh", "-c", f"setsid env -i sleep 600 </dev/null >/dev/null 2>&1 & echo $! > {pid_file}"],
        stdin=subprocess.DEVNULL, stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL).wait()
finish("worker done")
