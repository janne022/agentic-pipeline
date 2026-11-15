import argparse
import json
import re
import subprocess
import sys
import time

DEFAULT_IMAGE = "caddy:2-alpine"
KILL_POLL_SECONDS = 5.0
DETACHED_ARGS = "sh -c while :; do sleep 1; done"
WRAPPER_PREFIX = "/bin/sh -c setsid"


def run(*args):
    return subprocess.run(["docker", *args], check=True, text=True, capture_output=True).stdout.strip()


def parse_top(table):
    rows = []
    for line in table.splitlines()[1:]:
        parts = line.split(None, 4)
        if len(parts) == 5 and all(part.isdigit() for part in parts[:4]):
            rows.append({"pid": parts[0], "ppid": parts[1], "sid": parts[2], "pgid": parts[3], "args": parts[4]})
    return rows


def find_detached(rows):
    """Return the detached shell only if it leads a new session distinct from the wrapper's."""
    wrapper = next((r for r in rows if r["args"].startswith(WRAPPER_PREFIX)), None)
    detached = next((r for r in rows if r["args"] == DETACHED_ARGS), None)
    if wrapper is None or detached is None:
        return None
    if detached["sid"] == wrapper["sid"] or detached["pgid"] != detached["sid"]:
        return None
    if not any(r["ppid"] == detached["pid"] and r["args"] == "sleep 1" for r in rows):
        return None
    return detached


def wait_until_stopped(container_id, timeout=KILL_POLL_SECONDS, interval=0.1):
    deadline = time.monotonic() + timeout
    while True:
        status = run("inspect", "--format", "{{.State.Running}} {{.State.ExitCode}}", container_id)
        if status.startswith("false "):
            return status
        if time.monotonic() >= deadline:
            raise RuntimeError("container remains running")
        time.sleep(interval)


def probe(image_ref, state):
    image = json.loads(run("image", "inspect", image_ref))[0]
    if image.get("Config", {}).get("Volumes"):
        raise RuntimeError("probe image must not declare volumes")
    image_id = image["Id"]
    if not re.fullmatch(r"sha256:[0-9a-f]{64}", image_id):
        raise RuntimeError("unexpected image ID")
    print("Image ID:", image_id)
    container_id = run(
        "run", "--detach", "--pull", "never", "--network", "none", "--read-only", "--cap-drop", "ALL",
        "--security-opt", "no-new-privileges", "--pids-limit", "32", "--memory", "128m",
        "--cpus", "0.5", "--tmpfs", "/tmp:rw,nosuid,nodev,noexec,size=8m",
        "--entrypoint", "/bin/sh", image_id, "-c",
        "setsid sh -c 'while :; do sleep 1; done' & wait",
    )
    if not re.fullmatch(r"[0-9a-f]{64}", container_id):
        raise RuntimeError("unexpected container ID")
    state["container_id"] = container_id
    for _ in range(20):
        processes = run("top", container_id, "-eo", "pid,ppid,sid,pgid,args")
        if find_detached(parse_top(processes)):
            break
        time.sleep(0.1)
    else:
        raise RuntimeError("detached child in a new session and its descendant not observed")
    print("Process table:\n" + processes)
    config = run("inspect", "--format", "{{.HostConfig.NetworkMode}} {{.HostConfig.ReadonlyRootfs}} {{.HostConfig.PidsLimit}}", container_id)
    print("Network, read-only root, process limit:", config)
    if config != "none true 32":
        raise RuntimeError("unexpected container configuration")
    socket_absent = run("exec", container_id, "sh", "-c", "test ! -S /var/run/docker.sock && echo yes") == "yes"
    print("Docker socket absent:", socket_absent)
    if not socket_absent:
        raise RuntimeError("unexpected Docker socket")
    run("kill", container_id)
    print("After kill (running, exit code):", wait_until_stopped(container_id))


def cleanup(container_id):
    """Remove the container; return the failure instead of raising so it cannot mask another error."""
    if not (container_id and re.fullmatch(r"[0-9a-f]{64}", container_id)):
        return None
    try:
        run("rm", "--force", "--volumes", container_id)
    except (subprocess.SubprocessError, OSError) as exc:
        return exc
    return None


def main(argv=None):
    parser = argparse.ArgumentParser(description="Probe that a disposable container can be killed with its detached descendants.")
    parser.add_argument("--run", action="store_true", required=True, help="explicit opt-in: creates and removes one container")
    parser.add_argument("--image", default=DEFAULT_IMAGE, help="local image to probe (never pulled)")
    args = parser.parse_args(argv)
    state = {}
    try:
        probe(args.image, state)
    except BaseException:
        failure = cleanup(state.get("container_id"))
        if failure is not None:
            print(f"cleanup also failed (original error preserved): {failure}", file=sys.stderr)
        raise
    failure = cleanup(state.get("container_id"))
    if failure is not None:
        raise RuntimeError("container cleanup failed") from failure
    return 0


if __name__ == "__main__":
    sys.exit(main())
