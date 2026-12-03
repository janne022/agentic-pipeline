"""init_facts - `apipe init --json`: what can be detected, and what is still open (#417).

Read-only: walks the repo, writes no file, prints one JSON document. The
detection itself is reused (`init.detect_gates`, the `conventions` report's
lockfile and Aspire scans, `repo_graph.extract.language_for`); this module only
walks the tree once, reads the package manifests and decides, per key of
`Conventions.to_dict()`, whether a value is declared, detected or default.

A declared value (not `auto`) always wins. A value is detected only from a
file, and only when the evidence agrees: two UI libraries make the key
undecided and both stay visible under `facts.packages`.
"""

from __future__ import annotations

import json
import re
import tomllib
from pathlib import Path

from .conventions import _aspire_artifact, _scan_js, _scan_python
from .conventions_schema import Conventions, schema_allowed, schema_default
from .init import detect_gates
from .init_skips import skipped, walk
from .manifest import Manifest, ManifestError, load_validate

SCHEMA_VERSION = 1

_STACK_FILES = {"package.json": "node", "pyproject.toml": "python"}

_UI_FRAMEWORKS = frozenset({
    "react", "vue", "svelte", "@angular/core", "solid-js", "preact", "next", "nuxt",
})
_NODE_SERVERS = frozenset({"express", "fastify", "koa", "@nestjs/core", "hono"})
_PY_SERVERS = frozenset({"fastapi", "flask", "django", "starlette", "aiohttp"})

_UI_LIBRARIES = {
    "@heroui/react": "heroui", "@nextui-org/react": "heroui", "@mui/material": "mui",
    "radix-ui": "radix",
}
_STYLING = {
    "tailwindcss": "tailwind", "styled-components": "styled-components",
    "@vanilla-extract/css": "vanilla-extract",
}
_TESTS = frozenset({
    "jest", "vitest", "mocha", "ava", "pytest", "nose2", "xunit", "nunit",
    "mstest.testframework", "microsoft.net.test.sdk",
})
_BDD = {"@cucumber/cucumber": "cucumber-js", "pytest-bdd": "pytest-bdd"}
_E2E = {
    "@playwright/test": "playwright", "playwright": "playwright",
    "pytest-playwright": "playwright", "cypress": "cypress",
}
_CATEGORY_SETTING = {
    "ui": "ui_library", "styling": "ui_styling", "bdd": "bdd_runner", "e2e": "e2e_runner",
}

_PY_NAME = re.compile(r"[A-Za-z0-9][A-Za-z0-9_.\-]*")
_PACKAGE_REF = re.compile(r'<PackageReference\s[^>]*?Include\s*=\s*"([^"]+)"', re.I)
_WEB_SDK = re.compile(r'Sdk\s*=\s*"Microsoft\.NET\.Sdk\.Web"', re.I)


def _library(category: str, name: str) -> str | None:
    """The setting value a package stands for, or None."""
    if category == "ui":
        if name.startswith("@radix-ui/"):
            return "radix"
        return _UI_LIBRARIES.get(name)
    if category == "styling":
        return _STYLING.get(name)
    if category == "bdd":
        return "reqnroll" if name.startswith("reqnroll") else _BDD.get(name)
    if category == "e2e":
        return _E2E.get(name)
    return None


def _categories(name: str) -> list[str]:
    cats = [c for c in ("ui", "styling", "bdd", "e2e") if _library(c, name)]
    if name in _TESTS:
        cats.append("test")
    return cats


def _reason(exc: Exception) -> str:
    if isinstance(exc, UnicodeDecodeError):
        return "not valid UTF-8"
    if isinstance(exc, json.JSONDecodeError):
        return "invalid JSON"
    if isinstance(exc, tomllib.TOMLDecodeError):
        return "invalid TOML"
    return "unreadable: " + type(exc).__name__


def _py_names(entries: object) -> list[str]:
    out: list[str] = []
    for item in entries if isinstance(entries, list) else []:
        match = _PY_NAME.match(item.strip()) if isinstance(item, str) else None
        if match:
            out.append(match.group(0).lower().replace("_", "-"))
    return out


def _pyproject_names(data: dict) -> list[str]:
    project = data.get("project") if isinstance(data.get("project"), dict) else {}
    names = _py_names(project.get("dependencies"))
    optional = project.get("optional-dependencies")
    for group in (optional.values() if isinstance(optional, dict) else ()):
        names += _py_names(group)
    groups = data.get("dependency-groups")
    for group in (groups.values() if isinstance(groups, dict) else ()):
        names += _py_names(group)
    poetry = (data.get("tool") or {}).get("poetry") if isinstance(data.get("tool"), dict) else None
    if isinstance(poetry, dict):
        tables = [poetry.get("dependencies"), poetry.get("dev-dependencies")]
        for group in (poetry.get("group") or {}).values() if isinstance(poetry.get("group"), dict) else ():
            tables.append(group.get("dependencies") if isinstance(group, dict) else None)
        for table in tables:
            if isinstance(table, dict):
                names += [str(k).lower().replace("_", "-") for k in table]
    return names


class _Scan:
    """Everything one walk of the repo collects."""

    def __init__(self) -> None:
        self.services: set[tuple[str, str]] = set()
        self.unreadable: dict[str, str] = {}
        self.deps: set[tuple[str, str, str]] = set()  # (ecosystem, name, file)
        self.shadcn: set[str] = set()
        self.languages: set[str] = set()

    def read_json(self, path: Path, rel: str) -> dict | None:
        try:  # utf-8-sig: a BOM is common on Windows-edited files and harmless
            data = json.loads(path.read_text(encoding="utf-8-sig"))
        except (OSError, ValueError) as exc:
            self.unreadable[rel] = _reason(exc)
            return None
        if not isinstance(data, dict):
            self.unreadable[rel] = "not a JSON object"
            return None
        return data

    def read_toml(self, path: Path, rel: str) -> dict | None:
        try:
            return tomllib.loads(path.read_text(encoding="utf-8-sig"))
        except (OSError, ValueError) as exc:
            self.unreadable[rel] = _reason(exc)
            return None

    def read_text(self, path: Path, rel: str) -> str | None:
        try:
            return path.read_text(encoding="utf-8-sig")
        except (OSError, ValueError) as exc:
            self.unreadable[rel] = _reason(exc)
            return None


def _scan_file(scan: _Scan, root: Path, rel_dir: str, name: str) -> None:
    rel = name if rel_dir == "." else f"{rel_dir}/{name}"
    path = root / rel
    if path.is_symlink():
        return
    if name == "package.json":
        scan.services.add((rel_dir, "node"))
        data = scan.read_json(path, rel)
        for section in ("dependencies", "devDependencies", "peerDependencies",
                        "optionalDependencies"):
            table = (data or {}).get(section)
            for dep in table if isinstance(table, dict) else ():
                scan.deps.add(("node", str(dep).lower(), rel))
    elif name == "pyproject.toml":
        scan.services.add((rel_dir, "python"))
        data = scan.read_toml(path, rel)
        for dep in _pyproject_names(data or {}):
            scan.deps.add(("python", dep, rel))
    elif name.endswith(".csproj"):
        scan.services.add((rel_dir, "dotnet"))
        text = scan.read_text(path, rel)
        if text is not None:
            for dep in _PACKAGE_REF.findall(text):
                scan.deps.add(("dotnet", dep.lower(), rel))
            if _WEB_SDK.search(text):
                scan.deps.add(("dotnet", "microsoft.net.sdk.web", rel))
    elif name == "components.json":
        text = scan.read_text(path, rel)
        if text is not None and "shadcn" in text:
            scan.shadcn.add(rel)


def _walk(root: Path, vendored: set[str]) -> _Scan:
    from .repo_graph.extract import PARSER_LANGUAGES, language_for

    scan = _Scan()
    for _here, rel_dir, filenames in walk(root, vendored):
        for name in sorted(filenames):
            _scan_file(scan, root, rel_dir, name)
            lang = language_for(name)
            if lang in PARSER_LANGUAGES:
                scan.languages.add(lang)
    return scan


def _package_entries(scan: _Scan, category: str) -> list[dict[str, str]]:
    entries = {
        (name, rel)
        for _eco, name, rel in scan.deps
        if category in _categories(name)
    }
    if category == "ui":
        entries |= {("shadcn", rel) for rel in scan.shadcn}
    return [{"name": n, "file": f} for n, f in sorted(entries)]


def _library_values(category: str, entries: list[dict[str, str]]) -> set[str]:
    values = {"shadcn" if e["name"] == "shadcn" else _library(category, e["name"])
              for e in entries}
    values.discard(None)
    if "shadcn" in values:  # shadcn/ui is built on radix: not a second library
        values.discard("radix")
    return values  # type: ignore[return-value]


def _manager_values(scan_dirs: list[str], root: Path) -> tuple[list[dict], dict[str, set[str]]]:
    """Package managers per ecosystem, from the conventions report's scans."""
    entries: list[dict[str, str]] = []
    values: dict[str, set[str]] = {"js_package_manager": set(), "python_env": set()}
    strong: set[str] = set()
    weak: set[str] = set()
    for rel_dir in scan_dirs:
        base = root if rel_dir == "." else root / rel_dir
        prefix = "" if rel_dir == "." else rel_dir + "/"
        for artifact, manager in _scan_js(base).items():
            entries.append({"ecosystem": "js", "manager": manager, "file": prefix + artifact})
            values["js_package_manager"].add(manager)
        for artifact, manager in _scan_python(base).items():
            file = prefix + artifact.split("[")[0]
            entries.append({"ecosystem": "python", "manager": manager, "file": file})
            if manager not in schema_allowed("python_env") or manager == "auto":
                continue
            (strong if artifact in ("uv.lock", "poetry.lock") else weak).add(manager)
    values["python_env"] = strong or weak
    return entries, values


def _settings(
    conv: Conventions, evidence: dict[str, set[str]]
) -> tuple[dict[str, dict], dict[str, dict]]:
    settings: dict[str, dict] = {}
    undecided: dict[str, dict] = {}
    for key in conv.to_dict():
        default = schema_default(key)
        declared = conv.is_declared(key) and getattr(conv, key) != "auto"
        found = evidence.get(key, set())
        if declared:
            entry = {"value": getattr(conv, key), "source": "declared"}
        elif len(found) == 1 or (key == "graph_languages" and found):
            value = sorted(found) if key == "graph_languages" else next(iter(found))
            entry = {"value": value, "source": "detected"}
        else:
            entry = {"value": default, "source": "default"}
            undecided[key] = {"default": default, "allowed": schema_allowed(key)}
        settings[key] = entry
    return settings, undecided


def _repo_kind(ui: set[str], server: set[str]) -> set[str]:
    if ui and server:
        return {"fullstack"}
    if ui:
        return {"frontend"}
    if server:
        return {"backend"}
    return set()


def collect_facts(repo_root: Path) -> dict:
    """The `apipe init --json` document for `repo_root`. Writes nothing."""
    root = Path(repo_root)
    manifest = Manifest()
    unreadable: dict[str, str] = {}
    try:
        manifest = load_validate(root / ".apipe" / "pipeline.yaml")
    except (ManifestError, OSError, ValueError) as exc:
        detail = "; ".join(exc.errors) if isinstance(exc, ManifestError) else _reason(exc)
        unreadable[".apipe/pipeline.yaml"] = "invalid manifest: " + detail

    vendored = {v.strip("/") for v in manifest.vendored}
    scan = _walk(root, vendored)
    unreadable.update(scan.unreadable)

    services = sorted(scan.services)
    scan_dirs = sorted({d for d, _ in services} | {"."})
    managers, manager_values = _manager_values(scan_dirs, root)
    packages = {c: _package_entries(scan, c) for c in ("ui", "styling", "test", "bdd", "e2e")}

    ui_fw = {n for eco, n, _ in scan.deps if eco == "node" and n in _UI_FRAMEWORKS}
    servers = {
        n for eco, n, _ in scan.deps
        if (eco == "node" and n in _NODE_SERVERS) or (eco == "python" and n in _PY_SERVERS)
        or n == "microsoft.net.sdk.web"
    }
    frameworks = {
        "ui": [{"name": n, "file": f} for _e, n, f in sorted(scan.deps) if n in ui_fw],
        "server": [{"name": n, "file": f} for _e, n, f in sorted(scan.deps) if n in servers],
    }

    evidence: dict[str, set[str]] = {
        **manager_values,
        "repo_kind": _repo_kind(ui_fw, servers),
        "graph_languages": set(scan.languages),
    }
    for category, key in _CATEGORY_SETTING.items():
        evidence[key] = _library_values(category, packages[category])
    if _aspire_artifact(root, lambda rel: not skipped(rel, root, vendored)) is not None:
        evidence["multi_project_orchestrator"] = {"aspire"}

    try:
        gates, refused = detect_gates(root)
    except (OSError, ValueError) as exc:
        gates, refused = {}, {}
        unreadable["."] = "gate detection failed: " + _reason(exc)

    settings, undecided = _settings(manifest.conventions, evidence)
    return {
        "schema_version": SCHEMA_VERSION,
        "facts": {
            "stacks": sorted({s for _, s in services}),
            "services": [{"dir": d, "stack": s} for d, s in services],
            "package_managers": sorted(
                managers, key=lambda e: (e["ecosystem"], e["manager"], e["file"])
            ),
            "packages": packages,
            "frameworks": frameworks,
            "graph_languages": sorted(scan.languages),
            "unreadable": [{"path": p, "reason": r} for p, r in sorted(unreadable.items())],
        },
        "gates": dict(sorted(gates.items())),
        "gates_refused": dict(sorted(refused.items())),
        "settings": settings,
        "undecided": undecided,
    }


_ESCAPE_LOOKALIKE = re.compile(r"\\x[0-9a-fA-F]{2}")


def _escape_surrogates(text):
    """`text` with each lone surrogate U+DC80..U+DCFF written `\\xNN`; no doubling."""
    if not isinstance(text, str):
        return text
    return "".join(
        f"\\x{ord(ch) - 0xDC00:02x}" if "\udc80" <= ch <= "\udcff" else ch for ch in text
    )


def _json_safe(value):
    """`value` with every string (and key) free of lone surrogate escapes (#556).

    A file name that is not valid UTF-8 reaches us with each undecodable byte
    as a lone surrogate U+DC80..U+DCFF, which JSON cannot carry as UTF-8. Such
    a byte is written `\\xNN`. To keep two different names different, a string
    gets its backslashes doubled when it holds such a byte, or already holds
    text that looks like the escape (a directory really named `a\\xff`); every
    other string is unchanged. One function over the whole document, so a new
    field is covered without a change here.
    """
    if isinstance(value, dict):
        out_d = {}
        for k, v in value.items():
            if k == "gates_refused" and isinstance(v, dict):
                # Exempt: these reasons come from `escape_path`, which already
                # writes printable ASCII with `\xNN` and doubled backslashes, so
                # they are injective and equal the printed text. Doubling again
                # would change them. A stray surrogate is still escaped, never kept.
                v = {_json_safe(g): _escape_surrogates(r) for g, r in v.items()}
            else:
                v = _json_safe(v)
            out_d[_json_safe(k)] = v
        return out_d
    if isinstance(value, (list, tuple)):
        return [_json_safe(v) for v in value]
    if not isinstance(value, str):
        return value
    bytes_ = any("\udc80" <= ch <= "\udcff" for ch in value)
    if not bytes_ and not _ESCAPE_LOOKALIKE.search(value):
        return value
    out = []
    for ch in value:
        if "\udc80" <= ch <= "\udcff":
            out.append(f"\\x{ord(ch) - 0xDC00:02x}")
        elif ch == "\\":
            out.append("\\\\")
        else:
            out.append(ch)
    return "".join(out)


def render_json(repo_root: Path) -> str:
    return json.dumps(_json_safe(collect_facts(repo_root)), indent=2, sort_keys=True) + "\n"
