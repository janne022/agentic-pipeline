"""init — `apipe init`: detect markers, PROPOSE a manifest, vendor the gates.

Never invents commands without markers. The manifest is proposed for a human
to commit (`.apipe/pipeline.yaml.proposed`); this module never writes the
real `.apipe/pipeline.yaml`. Vendored gates land in `.apipe/pipeline/` as
flat modules — self-contained: CI runs them with only pyyaml installed, no
cross-repo imports.
"""

from __future__ import annotations

import hashlib
import re
import sys
import unicodedata
from pathlib import Path, PurePath
from typing import Callable

from .agent_render import atomic_write
from .conventions_schema import Conventions  # noqa: F401  (vendored layout)
from .folder_links import leading_outside
from .init_skips import vendored_dirs, walk
from .manifest import DEFAULT_GATE_WHEEL_URL, GateSource, ManifestError, load_validate

# Frontend-ux PR checklist lines — VERBATIM from t_055d26be comment 3, section D.
FRONTEND_UX_CHECKLIST = [
    "- [ ] journeys added/updated under `.apipe/journeys/` — every feature has failure + empty scenarios",
    "- [ ] every async action verified in idle / waiting / failed states (R1)",
    "- [ ] failed submit preserves typed input (R2)",
    "- [ ] destructive actions name the object in a confirm, or undo within 5 s (R3)",
    "- [ ] one primary action per view (R5)",
    "- [ ] axe: 0 critical, 0 serious (V3)",
    "- [ ] contrast: 0 failures, or waived with reason (V2)",
    "- [ ] vision findings, if any, each carry a DOM confirmation",
]

VENDORED_MODULES = (
    "manifest.py",
    "conventions_schema.py",
    "g0.py",
    "secrets.py",
    "dbguard.py",
    "prchecklist.py",
    "supplychain.py",
    "decisions.py",
    "decisionscheck.py",
    "docclaims.py",
    "agentdocs.py",
    "contractorphans.py",
    "archgate.py",
    "runner.py",
    "gitdiff.py",
    "gate_entry.py",
)

RUN_GATE_TEMPLATE = '''#!/usr/bin/env python3
"""Vendored gate entry: run the generic gates and exit with the ladder code.

Usage: python .apipe/pipeline/run_gate.py [gate ...]
Self-contained: needs only pyyaml. No cross-repo imports.

The logic lives in the sibling `gate_entry.py`, the same module `apipe gate`
runs, so a vendored target and a target that pins a released wheel give the
same exit code and the same report. APIPE_DIFF_SOURCE (set by the generated
workflow) names the diff; there is no HEAD~1 fallback.
"""

import sys
from pathlib import Path

HERE = Path(__file__).resolve().parent
ROOT = HERE.parent.parent  # .apipe/pipeline -> repo root

sys.path.insert(0, str(HERE))

import gate_entry  # noqa: E402


if __name__ == "__main__":
    sys.exit(gate_entry.main(ROOT, sys.argv[1:]))
'''


def _read_declared_conventions(repo_root: Path) -> "Conventions | None":
    """The manifest's declared conventions, or None (no manifest / no block).

    Never raises: a broken manifest is `apipe check`'s exit-2 concern, not
    `init`'s — a proposal is still more useful than a crash. But a manifest
    that parses and declares a manager IS honoured, that is D-V3.
    """
    path = repo_root / ".apipe" / "pipeline.yaml"
    if not path.exists():
        return None
    try:
        manifest = load_validate(path)
    except ManifestError:
        return None
    return manifest.conventions


# unit gate command per declared JS manager (D-V2 vocabulary).
_JS_UNIT_CMD = {
    "pnpm": "pnpm test",
    "npm": "npm test",
    "yarn": "yarn test",
    "bun": "bun test",
}

# The marker whose presence confirms the declared manager is really in use.
_JS_LOCK_FOR = {
    "pnpm": "pnpm-lock.yaml",
    "npm": "package-lock.json",
    "yarn": "yarn.lock",
    "bun": "bun.lockb",
}


def detect_markers(repo_root: Path) -> dict[str, str]:
    """Detect tool markers -> gate commands. Never invents without a marker.

    Gates withheld for an unsafe path are not here; `detect_gates` also returns
    why (#552).
    """
    return detect_gates(repo_root)[0]


def detect_gates(repo_root: Path) -> tuple[dict[str, str], dict[str, str]]:
    """`(gates, refused)`: the proposed gate commands, and for every gate that
    was withheld the reason, as one line with the path in escaped form (#552).

    The JS package manager is the DECLARED one when the manifest declares it
    (D-V3): a repo that declares pnpm must never be proposed an `npm test`
    gate, lockfile present or not — a proposed manifest is something a human
    copies, and the first draft is what people keep. `auto` and an absent
    declaration fall back to artifact detection exactly as before.
    """
    repo_root = Path(repo_root)
    gates: dict[str, str] = {}

    pyproject = repo_root / "pyproject.toml"
    if pyproject.exists() and "pytest" in _read_text(pyproject):
        gates["unit"] = "pytest -q"
    elif (repo_root / "package.json").exists():
        pkg = _read_json(repo_root / "package.json")
        pkg = pkg if isinstance(pkg, dict) else {}
        scripts = pkg.get("scripts")
        scripts = scripts if isinstance(scripts, dict) else {}
        if "test" in scripts:
            gates["unit"] = _js_unit_gate(repo_root)
        manager = _js_manager(repo_root, pkg)
        for script in ("typecheck", "lint", "build"):
            if script in scripts:
                gates[script] = (
                    f"npm run {script}" if manager == "npm" else f"{manager} {script}"
                )

    typecheck = _mypy_command(repo_root)
    if typecheck is None and "typecheck" in gates:
        typecheck = gates["typecheck"]
    if typecheck is None and (repo_root / "tsconfig.json").exists():
        typecheck = "tsc --noEmit"
    if typecheck:
        gates["typecheck"] = typecheck

    dotnet, dotnet_refused = _dotnet_commands(repo_root)
    for name, cmd in dotnet.items():
        gates.setdefault(name, cmd)
    refused = {n: why for n, why in dotnet_refused.items() if n not in gates}

    return gates, refused


def _dotnet_commands(repo_root: Path) -> tuple[dict[str, str], dict[str, str]]:
    """`dotnet build` / `dotnet test` for a .NET repo, from a real marker.

    Returns `(commands, refused)`; `refused` maps a gate to why it has no
    command. The subject is the root solution (`*.sln`/`*.slnx`) when there is
    one, the MILTON layout, otherwise the shallowest `*.csproj`. No solution
    and no csproj means no command: this function never invents one. The
    subject is chosen first and only then checked for safety: an unsafe choice
    gives no gate, never a silent switch to another candidate (#552).
    """
    solutions = sorted(repo_root.glob("*.sln")) + sorted(repo_root.glob("*.slnx"))
    projects = sorted(
        here / name
        for here, _rel, names in walk(repo_root, vendored_dirs(repo_root))
        for name in names
        if name.endswith(".csproj") and not (here / name).is_symlink()
    )
    test_projects = [p for p in projects if _is_test_project(p)]
    if solutions:
        subject_path = PurePath(solutions[0].name)
        test_path = subject_path
    elif projects:
        shallowest = min(projects, key=lambda p: (len(p.parts), str(p)))
        subject_path = shallowest.relative_to(repo_root)
        # `dotnet test <non-test project>` runs no tests. With exactly one
        # test project that is the target. With several there is no single
        # right one; keep the shallowest project, as `build` does.
        if len(test_projects) == 1:
            test_path = test_projects[0].relative_to(repo_root)
        else:
            test_path = subject_path
    else:
        return {}, {}
    commands: dict[str, str] = {}
    refused: dict[str, str] = {}
    for gate, verb, path in (
        ("build", "build", subject_path),
        ("unit", "test", test_path),
    ):
        if gate == "unit" and not test_projects:
            continue
        try:
            commands[gate] = f"dotnet {verb} {_dotnet_arg(path)}"
        except UnsafePath as exc:
            refused[gate] = f"dotnet {gate} gate not proposed: {exc}"
    return commands, refused


class UnsafePath(ValueError):
    """A path that no quoting makes safe in both bash and cmd."""


# The one rule for which paths may become a gate command. Inside double quotes
# bash still expands `$`, a backtick, `\` and `!`; cmd still expands `%` (and
# `"` cannot be escaped for both). A control character or text that is not
# UTF-8 cannot be shown, stored in YAML or JSON, or passed on faithfully.
_UNSAFE_CHARS = {
    "$": "a `$`", "`": "a backtick", '"': "a double quote", "%": "a `%`",
    "!": "a `!`", "\\": "a backslash in a name",
}
_NEEDS_QUOTES = re.compile(r"""[\s"'&|<>()^;$`*?!#~{}\[\]%=,]""")


def escape_path(text: str) -> str:
    """`text` as printable ASCII only (backslash escapes), for messages."""
    out = []
    for ch in text:
        code = ord(ch)
        if ch == "\\":
            out.append("\\\\")
        elif 0x20 <= code <= 0x7E:
            out.append(ch)
        elif code <= 0xFF:
            out.append(f"\\x{code:02x}")
        elif code <= 0xFFFF:
            out.append(f"\\u{code:04x}")
        else:
            out.append(f"\\U{code:08x}")
    return "".join(out)


def _unsafe_reason(text: str) -> str | None:
    """Why `text` cannot be one quoted argument in both shells, or None."""
    try:
        text.encode("utf-8")
    except UnicodeEncodeError:
        return "text that is not valid UTF-8"
    for ch in text:
        if ch in _UNSAFE_CHARS:
            return _UNSAFE_CHARS[ch]
        if unicodedata.category(ch) in ("Cc", "Zl", "Zp"):
            return "a control character"
        if unicodedata.category(ch) == "Cf":
            return "an invisible format character"  # U+202E, U+2066, U+200B, U+FEFF ...
    return None


def _dotnet_arg(rel: PurePath) -> str:
    """A relative path as one command argument: `/` separators on every
    platform, double-quoted when a shell would split or interpret it (double
    quotes work in both bash and cmd). A leading `-` gets `./` so it is never
    an option. Raises `UnsafePath` (its text is the reason, path escaped) for
    what `_unsafe_reason` refuses."""
    text = rel.as_posix()
    why = _unsafe_reason(text)
    if why is not None:
        raise UnsafePath(f'path "{escape_path(text)}" contains {why}')
    if text.startswith("-"):
        text = "./" + text
    if not _NEEDS_QUOTES.search(text):
        return text
    return '"' + text + '"'


def _flat_line(text: str) -> str:
    """`text` (already escaped, so ASCII) on one line: a comment must not end early."""
    return " ".join(text.split())


def _yaml_dq(text: str) -> str:
    """`text` as the body of a double-quoted YAML scalar (no outer quotes)."""
    out = []
    for ch in text:
        if ch == "\\":
            out.append("\\\\")
        elif ch == '"':
            out.append('\\"')
        elif ch == "\n":
            out.append("\\n")
        elif ch == "\t":
            out.append("\\t")
        elif ord(ch) < 0x20 or ord(ch) == 0x7F or 0x80 <= ord(ch) < 0xA0 or ch in "  ﻿":
            out.append(f"\\u{ord(ch):04x}")
        else:
            out.append(ch)
    return "".join(out)


def _is_test_project(csproj: Path) -> bool:
    """`.Tests`/`.Test` in the name, or the project says so about itself."""
    if set(re.split(r"[.\-_]", csproj.stem.lower())) & {"test", "tests"}:
        return True
    try:
        text = csproj.read_text(encoding="utf-8")
    except (OSError, ValueError):  # ValueError: not UTF-8
        return False
    return ("Microsoft.NET.Test.Sdk" in text
            or re.search(r"<IsTestProject>\s*true\s*</IsTestProject>", text,
                         re.IGNORECASE) is not None)


def _js_manager(repo_root: Path, pkg: dict) -> str:
    """pnpm/yarn/npm: the `packageManager` field, else the lockfile, else npm."""
    declared = pkg.get("packageManager")
    if isinstance(declared, str) and declared.split("@")[0] in ("pnpm", "yarn", "npm"):
        return declared.split("@")[0]
    for lockfile, manager in (
        ("pnpm-lock.yaml", "pnpm"),
        ("yarn.lock", "yarn"),
        ("package-lock.json", "npm"),
    ):
        if (repo_root / lockfile).exists():
            return manager
    return "npm"


def _js_unit_gate(repo_root: Path) -> str:
    """The unit gate for a package.json repo, honouring the declared manager.

    Returns the command; when the declared manager's lockfile is absent, the
    caller should surface that in init output (`_js_gate_note`).
    """
    conv = _read_declared_conventions(repo_root)
    declared = conv.js_package_manager if conv is not None else None
    if declared == "auto":
        return _artifact_js_unit(repo_root)
    if declared is not None and conv is not None and conv.is_declared("js_package_manager"):
        return _JS_UNIT_CMD[declared]
    # Undeclared (no manifest / no block / key absent): artifacts decide, as
    # on the pre-conventions behaviour. The D-V2 default is a proposal `init`
    # may state, never a fact about the repo — it must not override the
    # repo's own lockfile.
    return _artifact_js_unit(repo_root)


def _artifact_js_unit(repo_root: Path) -> str:
    lock = "pnpm-lock.yaml" if (repo_root / "pnpm-lock.yaml").exists() else None
    return "pnpm test" if lock else "npm test"


def _js_gate_note(repo_root: Path) -> str | None:
    """Visible assumption for the proposed unit gate (D-V3): when the declared
    manager's artifacts are absent, say so instead of silently substituting."""
    conv = _read_declared_conventions(repo_root)
    declared = conv.js_package_manager if conv is not None else None
    if declared in (None, "auto"):
        return None
    if conv is None or not conv.is_declared("js_package_manager"):
        # Undeclared key: the gate falls back to artifacts, so the note must
        # not claim an assumption the gate is not making.
        return None
    lock = _JS_LOCK_FOR[declared]
    if (repo_root / lock).exists():
        return None
    return f"proposed unit gate assumes {declared}; no {lock} found"


def _read_json(path: Path):
    import json

    try:
        return json.loads(path.read_text(encoding="utf-8-sig"))
    except (OSError, ValueError):
        return None


def _read_text(path: Path) -> str:
    """The file's text, or "" when it cannot be read (directory, not UTF-8)."""
    try:
        return path.read_text(encoding="utf-8")
    except (OSError, ValueError):
        return ""


def _mypy_command(repo_root: Path) -> str | None:
    """mypy configured? Then `mypy <pkgs>` for discovered packages."""
    configured = False
    pyproject = repo_root / "pyproject.toml"
    if pyproject.exists() and "[tool.mypy]" in _read_text(pyproject):
        configured = True
    for name in ("mypy.ini", "setup.cfg"):
        p = repo_root / name
        if p.exists() and "mypy" in _read_text(p):
            configured = True
    if not configured:
        return None
    pkgs = _python_packages(repo_root)
    if not pkgs:
        return None  # no package dirs found -> never invent a target
    return "mypy " + " ".join(pkgs)


def _python_packages(repo_root: Path) -> list[str]:
    pkgs: list[str] = []
    src = repo_root / "src"
    base = src if src.is_dir() else repo_root
    for child in sorted(base.iterdir()):
        if child.is_dir() and (child / "__init__.py").exists():
            pkgs.append(str(child.relative_to(repo_root)))
    return pkgs


_CONTRACT_FILES = tuple(
    f"{d}{n}.{e}"
    for d in ("", "openapi/", "api/", "docs/")
    for n in ("openapi", "swagger", "asyncapi")
    for e in ("yaml", "yml", "json")
)
_DECISION_REGISTERS = ("docs/decisions.md", "docs/DECISIONS.md", "DECISIONS.md")


def _has_contract_file(repo_root: Path) -> bool:
    """A machine-readable contract (OpenAPI/Swagger/AsyncAPI) at a usual path."""
    return any((repo_root / p).is_file() for p in _CONTRACT_FILES)


def _decision_register(repo_root: Path) -> str | None:
    """The decision register doc_claims would check citations against, if any."""
    for p in _DECISION_REGISTERS:
        if (repo_root / p).is_file():
            return p
    return None


#: Ends the proposal's `sha256` line; the release version follows.
_CHECKSUM_MARKER = ("# g0:allow:secrets public wheel checksum, "
                    "see SHA256SUMS of agentic-pipeline v")


def propose_manifest_yaml(repo_root: Path, gate_source: "GateSource | None" = None) -> str:
    """Schema-valid proposed manifest text (written as *.proposed for a human).

    A release `gate_source` adds the pin; vendored (the default) adds nothing.
    """
    gates, refused = detect_gates(repo_root)
    lines = [
        "version: 1",
        "",
        "# PROPOSED by apipe init — review, edit, then commit as .apipe/pipeline.yaml",
    ]
    # One line each, ASCII only (the path is escaped), so a comment cannot
    # break the YAML.
    lines += [f"# {_flat_line(why)}" for _gate, why in sorted(refused.items())]
    if gate_source is not None and gate_source.mode == "release":
        lines += [
            "gate_source:",
            "  mode: release",
            f'  version: "{_yaml_dq(gate_source.version)}"',
            # The marker is for the secrets gate, and covers this line only (#876).
            f'  sha256: "{_yaml_dq(gate_source.sha256)}"  {_CHECKSUM_MARKER}'
            f"{_yaml_dq(gate_source.version)}",
        ]
        if gate_source.url != DEFAULT_GATE_WHEEL_URL.format(version=gate_source.version):
            lines.append(f'  url: "{_yaml_dq(gate_source.url)}"')
    orphans = _has_contract_file(repo_root)
    if gates or orphans:
        lines.append("gates:")
        for name in ("lint", "typecheck", "unit", "build", "contract_drift", "e2e"):
            if name in gates:
                lines.append(f'  {name}: {{ cmd: "{_yaml_dq(gates[name])}" }}')
        if orphans:
            lines.append("  # proposed: a contract file exists; fails when a diff touches one nothing consumes")
            lines.append("  contract_orphans: {}")
    else:
        lines.append("gates: {}")
    register = _decision_register(repo_root)
    if register:
        lines.append("# proposed: a decision register exists; checks citations in docs against it")
        lines.append("doc_claims:")
        lines.append(f'  citation_registers: ["{_yaml_dq(register)}"]')
    return "\n".join(lines) + "\n"


def proposal_summary(repo_root: Path) -> str:
    """One line per detected gate, e.g. `unit: pytest -q` — the human-readable emit."""
    gates, refused = detect_gates(repo_root)
    if not gates and not refused:
        return "no gate commands detected (no markers found)"
    order = ("lint", "typecheck", "unit", "build", "contract_drift", "e2e")
    lines = [f"{name}: {gates[name]}" for name in order if name in gates]
    lines += [refused[name] for name in order if name in refused]
    note = _js_gate_note(repo_root)
    if note:
        lines.append(note)
    return "\n".join(lines)


def _flat(text: str) -> str:
    """Rewrite package-relative imports to sibling flat imports.

    The relative import may sit at any indentation (a lazy import inside a
    function), so the rewrite keeps the line's leading whitespace.
    """
    text = re.sub(
        r"^([ \t]*)from \.(\w+) import", r"\1from \2 import", text, flags=re.M
    )
    text = re.sub(r"^from \. import (\w+(?:, \w+)*)$", r"import \1", text, flags=re.M)

    def _collapse(m: re.Match[str]) -> str:
        # `import (...)` is not valid Python: the parenthesized form (a block
        # the formatter wrapped) must become one flat `import a, b, c` line.
        names = [n.strip().rstrip(",") for n in m.group(1).split(",")]
        return "import " + ", ".join(n for n in names if n)

    text = re.sub(
        r"^from \. import \((.*?)\)", _collapse, text,
        flags=re.MULTILINE | re.DOTALL,
    )
    return text


def vendored_files() -> dict[str, bytes]:
    """Name -> content (LF line ends) of every file of the vendored ladder."""
    here = Path(__file__).resolve().parent
    files: dict[str, bytes] = {}
    for name in VENDORED_MODULES:
        raw = (here / name).read_bytes().replace(b"\r\n", b"\n").decode("utf-8")
        files[name] = _flat(raw).replace("\r\n", "\n").encode("utf-8")
    files["run_gate.py"] = RUN_GATE_TEMPLATE.replace("\r\n", "\n").encode("utf-8")
    return files


def vendored_stale(target_root: Path) -> list[str]:
    """Names of the ladder files that are missing or differ in `<target>/.apipe/pipeline/`."""
    out_dir = Path(target_root) / ".apipe" / "pipeline"
    return [name for name, data in vendored_files().items()
            if not (out_dir / name).is_file() or (out_dir / name).read_bytes() != data]


def vendor_pipeline(target_root: Path) -> list[Path]:
    """Vendor gates + runner into `<target>/.apipe/pipeline/` as flat modules.

    Only the `vendored_stale` files are written, so a current one may be read-only.
    Returns the paths of all ladder files.
    """
    out_dir = Path(target_root) / ".apipe" / "pipeline"
    out_dir.mkdir(parents=True, exist_ok=True)
    files = vendored_files()
    for name in vendored_stale(target_root):
        atomic_write(out_dir / name, files[name])
    return [out_dir / name for name in files]


ARTIFACTS_GITIGNORE_ENTRY = ".apipe/artifacts/"
PYCACHE_GITIGNORE_ENTRY = ".apipe/pipeline/__pycache__/"
ARTIFACTS_GITIGNORE_COMMENT = (
    "# Local pipeline artifacts (written by .apipe/pipeline/ — never committed)"
)


def ensure_artifacts_gitignored(repo_root: Path) -> Path:
    """Append `ARTIFACTS_GITIGNORE_ENTRY` and `PYCACHE_GITIGNORE_ENTRY` to the
    target repo's `.gitignore`.

    The pycache entry covers bytecode a vendored gate run might still leave
    in `.apipe/pipeline/__pycache__/` (generated CI runs with `python -B`).

    The vendored ladder writes `.apipe/artifacts/last-check.json` on every run
    (`runner.py` `_write_artifact`, `run_gate.py` `_write_empty_artifact`) and
    no generated workflow uploads it, so an un-ignored copy never reaches CI —
    it only dirties a local worktree, where a worker's `git add -A` commits a
    gate artifact. `.apipe/pipeline/` stays tracked; only the artifact
    directory is ignored.

    Creates `.gitignore` when the repo has none and never duplicates the entry,
    so re-running `apipe init` is how an already-adopted repo picks the entry
    up — the same vendoring path, no separate reconcile command. Returns the
    `.gitignore` path.
    """
    path = Path(repo_root) / ".gitignore"
    data = gitignore_update(repo_root)
    if data is not None:
        atomic_write(path, data)
    return path


def gitignore_update(repo_root: Path) -> bytes | None:
    """What `ensure_artifacts_gitignored` would write; None when nothing is missing."""
    path = Path(repo_root) / ".gitignore"
    # Bytes in, bytes appended: what the target has stays as it is, whatever
    # its line ends or encoding.
    data = path.read_bytes() if path.exists() else b""
    text = data.decode("utf-8-sig", errors="replace")
    ignored = {line.strip().strip("/") for line in text.splitlines()}
    missing = [
        e
        for e in (ARTIFACTS_GITIGNORE_ENTRY, PYCACHE_GITIGNORE_ENTRY)
        if e.strip("/") not in ignored
    ]
    if not missing:
        return None
    eol = b"\r\n" if b"\r\n" in data else b"\n"
    if data and not data.endswith(b"\n"):
        data += eol
    added = [ARTIFACTS_GITIGNORE_COMMENT, *missing]
    return data + b"".join(line.encode("utf-8") + eol for line in added)


# Every PR template this tool has published or written since (SHA-256, LF line
# ends), v0.1.0 from before the rename included. A file with one of these was not
# changed by the target and may be replaced. When the template changes, ADD the
# new hash; never remove one.
PR_TEMPLATE_SHA256 = (
    "35decce7f40ce8a1f12e1f9a157b85f15a6853ba7c9c06e4a9d1630611a226fb",  # g0:allow:secrets #766 v0.1.0
    "8df4f6b2acaf4633cf103da01c884d28cbd45ae8e2438f37af4255059ef8c2ac",  # g0:allow:secrets #786 before #469
    "84a3ac886c5317c299099ae5c410c12a238f8725264d2c6886861bb771f1f688",  # g0:allow:secrets #786 since #469
)

# Last line of a proposal: the hash of everything above it. The text depends on
# the target, so no list of hashes can tell an untouched proposal from an edited
# one; the file has to carry its own.
_SEAL = b"# apipe-sha256: "


def _seal(body: bytes) -> bytes:
    return body + _SEAL + hashlib.sha256(body).hexdigest().encode("ascii") + b"\n"


def _seal_holds(data: bytes) -> bool:
    body, mark, _ = data.rpartition(_SEAL)
    return bool(mark) and _seal(body) == data


def _replace_unchanged(path: Path, new: bytes, is_station: Callable[[bytes], bool],
                       force: bool, dry_run: bool = False) -> bool:
    """Write `new` to `path` unless the target changed the file; False when it
    was kept. `new` and what `is_station` receives have LF line ends, so a CRLF
    checkout is not an edit. `dry_run` answers the same without writing."""
    if path.is_file():
        old = path.read_bytes().replace(b"\r\n", b"\n")
        if old == new:
            return True
        if not force and not is_station(old):
            return False
    if not dry_run:
        atomic_write(path, new)
    return True


def _write_proposal(path: Path, text: str, force: bool, dry_run: bool = False) -> bool:
    body = text.encode("utf-8")
    # A proposal from before the seal is also from before the checksum marker (#876).
    unmarked = re.sub(rb"  " + re.escape(_CHECKSUM_MARKER.encode()) + rb"[^\n]*", b"", body)
    return _replace_unchanged(
        path, _seal(body), lambda old: old in (body, unmarked) or _seal_holds(old),
        force, dry_run)


def write_manifest_proposal(repo_root: Path, gate_source: "GateSource | None" = None, *,
                            force: bool = False, dry_run: bool = False) -> tuple[Path, bool]:
    """(path, written) of `.apipe/pipeline.yaml.proposed`, for `apipe init` and
    `apipe install claude`: a file the target changed is kept unless `force`."""
    path = Path(repo_root) / ".apipe" / "pipeline.yaml.proposed"
    text = propose_manifest_yaml(repo_root, gate_source)
    if not dry_run:
        path.parent.mkdir(parents=True, exist_ok=True)
    return path, _write_proposal(path, text, force, dry_run)


def proposal_would_write(repo_root: Path, *, force: bool = False) -> bool:
    """Whether `write_manifest_proposal` would change the file."""
    path, written = write_manifest_proposal(repo_root, force=force, dry_run=True)
    if not written:
        return False
    new = _seal(propose_manifest_yaml(repo_root).encode("utf-8"))
    return not path.is_file() or path.read_bytes().replace(b"\r\n", b"\n") != new


def kept_note(repo_root: Path, path: Path, command: str = "apipe init") -> str:
    """The line for a file that was kept; `command` is what the user just ran."""
    return (f"kept {path.relative_to(repo_root).as_posix()}: it is not a version apipe "
            f"wrote; to renew only this file, delete it and run `{command}` "
            f"(`{command} --force` also replaces other changed files)")


def _pr_template_text() -> str:
    lines = [
        "## Requirements",
        "",
        "<!-- what must be true for this work to be accepted -->",
        "",
        "## Acceptance",
        "",
        "<!-- evidence that each requirement holds: commands run, outputs, links.",
        "     A ready (non-draft) PR with an unticked `- [ ]` item here fails pr-checklist:",
        "     tick what you verified, move what cannot be ticked out of this section. -->",
        "",
        "## Decisions",
        "",
        "<!-- Keys from accepted decision records that govern the changed paths,",
        "     one per line: a backticked key and what it decided. The decision-citation",
        "     gate fails a change under an accepted scope that cites no key.",
        "     Find them with `apipe decisions list` / `apipe decisions get <key>`.",
        "     Leave as `none` when this change is governed by no record. -->",
        "none",
        "",
        "## Frontend UX (when the change touches user-facing UI)",
        "",
        *FRONTEND_UX_CHECKLIST,
        "",
    ]
    return "\n".join(lines)


def _pr_template_path(repo_root: Path) -> Path:
    return Path(repo_root) / ".github" / "pull_request_template.md"


def write_pr_template(repo_root: Path) -> Path:
    """Write the current template, over whatever is there."""
    out = _pr_template_path(repo_root)
    atomic_write(out, _pr_template_text().encode("utf-8"))
    return out


def init_repo(repo_root: Path, gate_source: "GateSource | None" = None,
              *, force: bool = False) -> int:
    """Set up `repo_root`. Vendored gate code is always refreshed; a proposal or
    the PR template is kept when the target changed it, unless `force`. A folder to
    write in that leads outside `repo_root` returns 2 with nothing written."""
    repo_root = Path(repo_root).resolve()
    release = gate_source is not None and gate_source.mode == "release"
    written = [".apipe/pipeline.yaml.proposed", ".github/pull_request_template.md"]
    if not release:
        written.append(".apipe/pipeline/_")
    if found := leading_outside(repo_root, written):
        print(f"apipe init: {repo_root / found[0]} is {found[1]}; nothing was written. Make it "
              "usable (or remove or replace it) and run `apipe init` again.", file=sys.stderr)
        return 2
    proposed_path, proposal_written = write_manifest_proposal(
        repo_root, gate_source, force=force)

    vendored = [] if release else vendor_pipeline(repo_root)
    template = _pr_template_path(repo_root)
    template.parent.mkdir(parents=True, exist_ok=True)
    template_written = _replace_unchanged(
        template, _pr_template_text().encode("utf-8"),
        lambda old: hashlib.sha256(old).hexdigest() in PR_TEMPLATE_SHA256, force)
    gitignore = ensure_artifacts_gitignored(repo_root)

    labels_proposed, labels_written = None, True
    if not (repo_root / ".apipe" / "labels.yaml").exists():
        from .labels import PROPOSED_PATH, propose_labels

        labels_proposed = repo_root / PROPOSED_PATH
        labels_written = _write_proposal(labels_proposed, propose_labels(repo_root), force)

    print(proposal_summary(repo_root))
    if labels_proposed is not None:
        print(f"proposed labels: {labels_proposed}" if labels_written
              else kept_note(repo_root, labels_proposed))
        print("review and tailor it, commit as .apipe/labels.yaml, "
              "then run `apipe labels sync --apply`")
    print(f"proposed manifest: {proposed_path}" if proposal_written
          else kept_note(repo_root, proposed_path))
    print("review it, then commit as .apipe/pipeline.yaml")
    if release:
        rel = proposed_path.relative_to(repo_root).as_posix()
        pin = ("sha256 pinned" if proposal_written or gate_source.sha256 in _read_text(proposed_path)
               else f"the sha256 was not recorded in {rel}, which was kept")
        print(f"gate_source: release {gate_source.version} ({pin}); "
              "skipped vendoring: gate code comes from the pinned wheel, not this tree")
    else:
        print(f"vendored {len(vendored)} files into .apipe/pipeline/")
    print(f"PR template: {template}" if template_written
          else kept_note(repo_root, template))
    print(
        f"gitignore: {ARTIFACTS_GITIGNORE_ENTRY} and {PYCACHE_GITIGNORE_ENTRY} "
        f"ignored in {gitignore}"
    )
    return 0

