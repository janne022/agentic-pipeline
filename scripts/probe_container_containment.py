import json
import re
import subprocess
import time


def run(*args):
    return subprocess.run(["docker", *args], check=True, text=True, capture_output=True).stdout.strip()


container_id = None
try:
    image = json.loads(run("image", "inspect", "caddy:2-alpine"))[0]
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
    for _ in range(20):
        processes = run("top", container_id, "-eo", "pid,ppid,args")
        rows = [line.split(None, 2) for line in processes.splitlines()[1:]]
        detached = [row for row in rows if len(row) == 3 and row[2] == "sh -c while :; do sleep 1; done"]
        if detached and any(len(row) == 3 and row[1] == detached[0][0] and row[2] == "sleep 1" for row in rows):
            break
        time.sleep(0.1)
    else:
        raise RuntimeError("detached child and descendant not observed")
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
    status = run("inspect", "--format", "{{.State.Running}} {{.State.ExitCode}}", container_id)
    print("After kill (running, exit code):", status)
    if not status.startswith("false "):
        raise RuntimeError("container remains running")
finally:
    if container_id and re.fullmatch(r"[0-9a-f]{64}", container_id):
        run("rm", "--force", "--volumes", container_id)
