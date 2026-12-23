---
doc_id: container-containment-probe
kind: feature
title: "Disposable container termination probe"
status: current
covers:
  - scripts/probe_container_containment.py
file_hashes:
  - 0c48944de42c scripts/probe_container_containment.py
fingerprint: sha256:99e4538d8b7d05fc5f6c90d6be3de7510dc07d77b80e6491d5264b1c78e161dd
---

# Disposable container termination probe

Issue #168 needs a protected supervisor and worktree boundary before the
portable pipeline can safely hand work between agents. This experiment checks
only whether a locally available Linux container can be stopped after it has
created a detached child and a grandchild. It is not an adapter conformance
test or a claim that any harness is supported.

Run `python scripts/probe_container_containment.py --run [--image IMAGE]`
only where Docker is available and the chosen local image (default
`caddy:2-alpine`) is already present. Without `--run` it exits with a usage error
and starts nothing. The
probe verifies that the detached shell leads a new session distinct from its
wrapper, waits up to five seconds for the killed container to stop, and
preserves the original error if cleanup also fails. The script rejects an image with declared volumes, pins its inspected local image ID,
pulls no image, mounts no host files, disables networking, uses a
read-only root filesystem and drops Linux capabilities. It creates one
disposable container and removes that exact container on exit. It requires
Docker daemon access, which itself is a privileged control channel and must
never be exposed to an untrusted worker.

## Sample observation (2026-11-05, default image; not a guarantee)

- Docker server 29.9.2, API 1.56; local image `caddy:2-alpine`, Linux
  amd64, image ID `sha256:eb4d35b7452d1ab6171fbdbe8d9275b2301dad6dad92115d91e19fb9b24d510f`.
- The container process listing showed the shell, a detached shell and its
  `sleep` child. Its inspected settings reported no network, a read-only root
  filesystem and a 32-process limit. The standard Docker socket was absent.
- After `docker kill`, Docker reported the container as stopped with exit code
  137. The script then removed the disposable container.

This does not verify process or filesystem isolation against hostile code,
daemon compromise, untrusted IPC, unmounted paths, host services or credential
leakage. It does not demonstrate that workers cannot launch activity outside
the container or prove the state of every descendant after daemon failures.
No Codex, OpenCode or Claude delegation occurred. Before claiming support,
run each actual harness inside a protected boundary, prevent access to the
daemon and supervisor state, test restart and failure behavior, and bind
independently checked receipts to the intended worktree and lifecycle.

Windows Job Objects alone have documented exceptions to automatic child
association, including processes created through `Win32_Process.Create`:
[Microsoft Job Objects](https://learn.microsoft.com/en-us/windows/win32/procthread/job-objects).
On Linux, cgroup-v2 process containment depends on the delegation and migration
permissions configured by the supervisor:
[Linux cgroup v2 documentation](https://www.kernel.org/doc/html/latest/admin-guide/cgroup-v2.html).
