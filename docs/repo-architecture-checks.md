---
doc_id: repo-architecture-checks
kind: feature
title: "Architecture contracts"
status: current
covers:
  - tests/test_architecture.py
file_hashes:
  - 5dbaa493523e tests/test_architecture.py
fingerprint: sha256:b9abcc3d09efefd81d2a84b9b27ea4ab46d727906ca57b766d0fa1f61d0fb625
---

# Architecture contracts

`[tool.apipe.architecture]` in `pyproject.toml` lists the contracts of this
repository; `tests/test_architecture.py` checks them with `ast` in the `unit`
job. Each contract has a `reason`, each exception an `issue` and a `why`; an
exception the code no longer needs fails as stale.

## What the `banned-call` checker sees

- Calls with import aliases resolved (`import subprocess as sp`, `from subprocess import run as r`).
- Assignment aliases at any scope (`sp = subprocess`, `run = subprocess.run`), also chained.
- `getattr(<module>, "<literal>")`.
- `from <module> import *` where the contract bans a call of `<module>`: a violation.
- `kw:shell=True`, and `kw:shell=<dynamic>` for a `subprocess.*` call with `**x` or a
  `shell=` that is not a literal `True` or `False` (contract `no-shell-true`).
- `importlib.import_module` and `__import__` anywhere in the package (contract `no-dynamic-imports`).
- A `process_supervisor` runner (`run_group_with_timeout`, `run_isolated`, `spawn`) called with a
  literal `["git", ...]` argv (contract `controller-git-through-one-module`, #627).

## Checked limits (not seen)

- A name rebound conditionally, through a call, a container or an attribute of another object.
- `getattr` with a non-literal name; code run through `eval`/`exec`.
- A runner argv built in a variable (`argv = ["git"]; run_isolated(argv)`): only a literal
  list/tuple, or `["git"] + x`, is seen. Runners are matched by function name, not by object type.
- A non-literal `shell=` or a `**x` on a call that is not `subprocess.*` (a literal `shell=True` is
  seen on any call; a wrapper such as `runner._run_program` is covered by its own `subprocess.run` call).
- Anything outside `src/agentic_pipeline`, and target repositories (see the archgate work).
- Import contracts see static imports and function-scope imports, not dynamic ones; hence the
  `no-dynamic-imports` contract with a named allowlist.

## See also

- [Architecture contracts](architecture-contracts.md): the `architecture` gate for target repositories.
