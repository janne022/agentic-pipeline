"""Run several verification commands in order as ONE supervised command (#646).

``Controller.run_independent_milestone_verification`` takes one argv and moves the
milestone to VERIFIED on a single pass, so a multi-layer strategy is handed to it as
``[python, -m, agentic_pipeline.verify_sequence, <json list of argvs>]``. The controller
supervises this process (process group, scrubbed env, timeout); every child inherits
that group, cwd and env, so no check runs outside the supervision.

The first failing check stops the run. The exit code names it: ``FAIL_BASE + index``,
so the caller maps it back to the layer and its case ids; a check that collected no test (exit 5)
is ``EMPTY_BASE + index``. Usage errors exit 2.
"""
from __future__ import annotations

import json
import subprocess
import sys

FAIL_BASE = 100
EMPTY_BASE = 200  # a check that exited 5 (no tests collected) is EMPTY_BASE + index
MAX_CHECKS = 100


def run_all(argvs: list[list[str]]) -> int:
    if (not isinstance(argvs, list) or not argvs or len(argvs) > MAX_CHECKS
            or any(not isinstance(a, list) or not a or any(type(x) is not str or not x for x in a) for a in argvs)):
        return 2
    for index, argv in enumerate(argvs):
        try:
            code = subprocess.run(argv, check=False).returncode
        except OSError:
            code = 127
        if code == 5:  # pytest collected no test (#667): the caller tells an empty invariant layer from a failure
            return EMPTY_BASE + index
        if code != 0:
            return FAIL_BASE + index
    return 0


def main(argv: list[str] | None = None) -> int:
    args = sys.argv[1:] if argv is None else argv
    if len(args) != 1:
        return 2
    try:
        argvs = json.loads(args[0])
    except ValueError:
        return 2
    return run_all(argvs)


if __name__ == "__main__":
    sys.exit(main())
