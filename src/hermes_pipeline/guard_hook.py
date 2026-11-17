"""Claude Code PreToolUse hook entry point for target repositories.

``python -m hermes_pipeline.guard_hook`` runs the hook adapter and the
pipeline-guard plugin of the hermes-pipeline checkout this package comes from,
so a repository installed with ``hpipe install claude`` carries no copy of the
guard that can drift: rules, push gates and the ``PIPELINE_GUARD_DISABLE``
bypass are exactly those of ``.claude/hooks/pipeline_guard.py``.

The push gates still run the *pushed* repository's ``.hermes/pipeline/run_gate.py``
(written by ``hpipe init``); a repository without one has no gates to run.

Limit: the guard sources live next to the package (a source checkout or an
editable install), not inside a built wheel. ``missing_parts`` reports what is
absent, and the hook fails closed (exit 2) when it cannot load them.
"""

from __future__ import annotations

import importlib.util
import sys
from pathlib import Path
from typing import Any

HOOK_RELATIVE = Path(".claude") / "hooks" / "pipeline_guard.py"
PLUGIN_RELATIVE = Path("plugins") / "pipeline-guard" / "__init__.py"


FAIL_CLOSED_TAIL = (
    '; s=$?; [ "$s" = 0 ] || [ "$s" = 2 ] || '
    '{ echo "pipeline-guard: guard could not start (exit $s); blocking" >&2; exit 2; }; '
    'exit "$s"'
)


def fail_closed_command(core: str) -> str:
    """Wrap a shell command so any status other than 0 or 2 becomes exit 2.

    Claude Code blocks a tool call only on exit 2; ``uv`` missing (127), a bad
    project path or a crash in the guard exit with other codes, which it treats
    as a non-blocking error. 0 (allow) and 2 (the guard's own block) pass
    through unchanged. The command runs under POSIX sh (Git Bash on Windows).
    """
    return core + FAIL_CLOSED_TAIL


def pipeline_root() -> Path:
    """The hermes-pipeline checkout this package is installed from."""
    return Path(__file__).resolve().parents[2]


def missing_parts(root: Path) -> list[str]:
    """Files the guard needs under ``root`` that are not there."""
    return [str(rel) for rel in (HOOK_RELATIVE, PLUGIN_RELATIVE)
            if not (Path(root) / rel).is_file()]


def _load_hook(root: Path) -> Any:
    path = root / HOOK_RELATIVE
    spec = importlib.util.spec_from_file_location("hpipe_claude_hook", path)
    if spec is None or spec.loader is None:
        raise ImportError(f"cannot load {path}")
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


def main() -> int:
    root = pipeline_root()
    absent = missing_parts(root)
    if absent:
        print("pipeline-guard internal error (fail-closed): hermes-pipeline "
              f"checkout {root} lacks {', '.join(absent)}", file=sys.stderr)
        return 2
    try:
        hook = _load_hook(root)
    except Exception as exc:  # fail closed, like the adapter
        print(f"pipeline-guard internal error (fail-closed): {exc!r}", file=sys.stderr)
        return 2
    return int(hook.main())


if __name__ == "__main__":
    sys.exit(main())
