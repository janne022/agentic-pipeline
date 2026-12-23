"""No test starts a real ``gh event listen`` (#795): it would reach GitHub with this machine's token.

An audit hook refuses the process when it is created, and remembers it, so that code which swallows the
refusal still fails the test. A test that redirects ``Popen`` to a stand-in script is not affected. It sees
this process only: a test that runs the belt in a child process sets ``ci_events.start_gh`` to None there
(``belt_supervised_driver``).
"""
from __future__ import annotations

import sys

seen: list[str] = []


def _hook(event: str, args: tuple) -> None:
    if event != "subprocess.Popen":
        return
    argv = args[1]  # a command line string on Windows, the list elsewhere
    line = argv if isinstance(argv, str) else " ".join(map(str, argv))
    if line.startswith("gh event listen "):
        seen.append(line)
        raise RuntimeError(f"a test started a real gh event listen: {line}")


def install() -> None:
    sys.addaudithook(_hook)


def drain() -> list[str]:
    found = list(seen)
    seen.clear()
    return found
