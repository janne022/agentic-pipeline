"""Refactor parity: agentdocs helpers match the code they were moved from."""

import tempfile
from pathlib import Path

from agentic_pipeline import agentdocs, conventions, init, install_claude


def _touch(root: Path, rel: str) -> None:
    p = root / rel
    p.parent.mkdir(parents=True, exist_ok=True)
    p.write_text("x", encoding="utf-8")


def test_service_dirs_parity(tmp_path):
    for rel in (
        "pyproject.toml",  # root marker: the repo itself
        "web/package.json",
        "web/api/pyproject.toml",  # nested: same service
        "svc/go.mod",
        "app/App.csproj",
        "node_modules/express/package.json",  # dependency
        "web/node_modules/x/package.json",
    ):
        _touch(tmp_path, rel)
    want = ["app", "svc", "web"]
    assert agentdocs.service_dirs(tmp_path) == want
    assert conventions._service_dirs(tmp_path) == want
    assert agentdocs.service_dirs(tmp_path, frozenset({"svc"})) == ["app", "web"]
    assert conventions.DEPENDENCY_DIR_NAMES is agentdocs.DEPENDENCY_DIR_NAMES


def test_apply_managed_block_matches_apply_block():
    block = install_claude.rules_block()
    b, e = install_claude.BLOCK_BEGIN, install_claude.BLOCK_END
    stale = f"head\n{b}\nold\n{e}\ntail\n"
    cases = [
        (None, False), ("", False), ("a\n", False), ("a", False),
        (block, False), (f"x\n{block}", True), (stale, False), (stale, True),
        (f"{b}\nno end\n", False), (f"only end\n{e}\n", True),
    ]
    for text, force in cases:
        new, problems = agentdocs.apply_managed_block(text, b, e, block, force)
        old_new, old_problems = install_claude.apply_block(text, force)
        assert new == old_new
        assert bool(problems) == bool(old_problems)
    assert install_claude.apply_block(f"{b}\n", False)[1] == [
        "AGENTS.md: unbalanced apipe markers; fix by hand"]
    assert install_claude.apply_block(stale, False)[1] == [
        "AGENTS.md: managed rules block differs"]
    new, _ = install_claude.apply_block(stale, True)
    assert new == f"head\n{block}tail\n"


def test_agentdocs_is_vendored_and_self_contained():
    assert "agentdocs.py" in init.VENDORED_MODULES
    src = Path(agentdocs.__file__).read_text(encoding="utf-8")
    assert init._flat(src) == src  # no package-relative imports to rewrite
    with tempfile.TemporaryDirectory() as tmp:
        init.vendor_pipeline(Path(tmp))
        out = (Path(tmp) / ".apipe" / "pipeline" / "agentdocs.py").read_text(encoding="utf-8")
    assert out == src
