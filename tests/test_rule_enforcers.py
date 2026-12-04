"""docs/rule-enforcers.md keeps every rule of AGENTS.md mapped to what enforces it (#475).

The checking functions take their inputs as arguments, so the failing cases run on
small fixtures; the last tests run them on the real files. No network.

What counts as a rule (the coverage rule, also stated in the document):

* every list item of AGENTS.md (a line starting ``- `` or ``1. ``, with its wrapped
  continuation lines; a nested item is its own unit), and
* every sentence of AGENTS.md that holds an imperative marker (``MARKER_RE``),
  whether it is in a list item or in a paragraph.

Headings and code fences are skipped. A unit is covered when a quote of the table,
or of the "Not rules" table, sits inside it (white space normalised).
"""

from __future__ import annotations

import ast
import re
from dataclasses import dataclass
from pathlib import Path

import pytest
import yaml

ROOT = Path(__file__).resolve().parents[1]
DOC = ROOT / "docs" / "rule-enforcers.md"
RULES_FILE = ROOT / "AGENTS.md"
QUOTE_SEP = "<br>"

# Imperative markers: a sentence holding one is a rule unit.
MARKER_RE = re.compile(
    r"\b(never|must|do not|don't|may not|cannot|not allowed|needs?|run|use|write|edit|read|"
    r"keep|base|open|stop|no|neither|only|follows|stays?|before|states|not optional)\b"
    r"|is not finished|is blocked|blocks\b",
    re.IGNORECASE,
)
# Enforcer forms. `github:` names cannot be checked offline; the closed list is GITHUB_SETTINGS.
FORM_RE = re.compile(
    r"^(?P<kind>gate|test|hook|ci|github|code|none):(?P<ref>\S+)$"
)
GITHUB_SETTINGS = frozenset({"main-ruleset-required-unit", "main-ruleset-pull-request"})
EVIDENCE_RE = re.compile(r"none found|#\d+|https://github\.com/\S+|\b[0-9a-f]{7,40}\b")


@dataclass(frozen=True)
class Known:
    """What an enforcer may point at, read from the repository by `load_known`."""

    root: Path
    gates: frozenset[str]
    jobs: frozenset[str]
    hook_rules: frozenset[str]
    github: frozenset[str] = GITHUB_SETTINGS


def norm(text: str) -> str:
    return " ".join(text.split())


# --- the table parser ---------------------------------------------------------------


def parse_table(text: str, first_header: str) -> list[list[str]]:
    """Rows (cells, stripped) of the Markdown table whose header starts with first_header."""
    rows: list[list[str]] = []
    inside = False
    for line in text.splitlines():
        stripped = line.strip()
        if not stripped.startswith("|"):
            if inside:
                break
            continue
        cells = [c.strip() for c in stripped.strip("|").split("|")]
        if not inside:
            inside = cells[0].lower() == first_header.lower()
            continue
        if all(set(c) <= set("-: ") for c in cells):
            continue
        rows.append(cells)
    return rows


def quotes_of(cell: str) -> list[str]:
    return [norm(q) for q in cell.split(QUOTE_SEP) if norm(q)]


# --- the coverage rule --------------------------------------------------------------


def rule_units(text: str) -> list[str]:
    """List items and imperative sentences of the rules file, white space normalised."""
    blocks: list[tuple[bool, str]] = []  # (is_list_item, text)
    current: list[str] = []
    is_item = False
    fenced = False

    def flush() -> None:
        nonlocal current, is_item
        if current:
            blocks.append((is_item, norm(" ".join(current))))
        current, is_item = [], False

    for line in text.splitlines():
        if line.lstrip().startswith("```"):
            flush()
            fenced = not fenced
            continue
        if fenced or line.startswith("#"):
            flush()
            continue
        if not line.strip():
            flush()
        elif re.match(r"\s*(?:-|\d+\.)\s", line):
            flush()
            current, is_item = [line], True
        elif current and not line.startswith(" ") and is_item:
            flush()  # an unindented line ends a list item
            current = [line]
        else:
            current.append(line)
    flush()

    units: list[str] = []
    for item, block in blocks:
        if item:
            units.append(block)
        for sentence in re.split(r"(?<=[.])\s+", block):
            if MARKER_RE.search(sentence) and sentence not in units:
                units.append(sentence)
    return units


def uncovered(units: list[str], quotes: list[str]) -> list[str]:
    return [u for u in units if not any(q in u for q in quotes)]


# --- the enforcer checks ------------------------------------------------------------


def _defines(path: Path, name: str) -> bool:
    tree = ast.parse(path.read_text(encoding="utf-8"))
    return any(
        isinstance(n, (ast.FunctionDef, ast.AsyncFunctionDef, ast.ClassDef)) and n.name == name
        for n in ast.walk(tree)
    )


def check_enforcer(enforcer: str, known: Known) -> str | None:
    """None when the enforcer is well formed and exists, else the reason it is not."""
    m = FORM_RE.match(enforcer)
    if not m:
        return f"unknown enforcer form {enforcer!r}"
    kind, ref = m["kind"], m["ref"]
    if kind == "none":
        return None if re.fullmatch(r"#[1-9]\d*", ref) else f"{enforcer!r}: none needs an issue, none:#<n>"
    if kind == "gate":
        return None if ref in known.gates else f"{enforcer!r}: no such gate"
    if kind == "ci":
        return None if ref in known.jobs else f"{enforcer!r}: no such job in the workflow"
    if kind == "hook":
        return None if ref in known.hook_rules else f"{enforcer!r}: no such guard rule id"
    if kind == "github":
        return None if ref in known.github else f"{enforcer!r}: not a listed github setting"
    path, sep, name = ref.partition("::")
    if not sep or not name:
        return f"{enforcer!r}: needs <path>::<name>"
    file = known.root / path
    if not file.is_file():
        return f"{enforcer!r}: no such file"
    if kind == "test" and not name.startswith("test"):
        return f"{enforcer!r}: not a test function"
    return None if _defines(file, name) else f"{enforcer!r}: {name} not defined in {path}"


def check_table(rows: list[list[str]], rules_text: str, known: Known) -> list[str]:
    """Problems of the rule table: columns Rule | Enforcers | Covers | Evidence."""
    problems: list[str] = []
    flat = norm(rules_text)
    last = -1
    for n, row in enumerate(rows, 1):
        if len(row) != 4:
            problems.append(f"row {n}: {len(row)} cells, want 4")
            continue
        rule, enforcers, covers, evidence = row
        quotes = quotes_of(rule)
        if not quotes:
            problems.append(f"row {n}: no quote")
        for q in quotes:
            if flat.count(q) != 1:
                problems.append(f"row {n}: quote found {flat.count(q)} times, want 1: {q[:50]!r}")
        if quotes and flat.count(quotes[0]) == 1:
            pos = flat.index(quotes[0])
            if pos < last:
                problems.append(f"row {n}: out of the order of the file: {quotes[0][:50]!r}")
            last = max(last, pos)
        forms = quotes_of(enforcers)
        if not forms:
            problems.append(f"row {n}: empty enforcer cell")
        for form in forms:
            why = check_enforcer(form, known)
            if why:
                problems.append(f"row {n}: {why}")
        if len(forms) > 1 and any(f.startswith("none:") for f in forms):
            problems.append(f"row {n}: none: cannot be mixed with another enforcer")
        if not norm(covers):
            problems.append(f"row {n}: empty Covers cell")
        if not EVIDENCE_RE.search(evidence):
            problems.append(f"row {n}: evidence is neither 'none found' nor a reference")
    return problems


def check_exclusions(rows: list[list[str]], rules_text: str) -> list[str]:
    flat = norm(rules_text)
    problems = []
    for n, row in enumerate(rows, 1):
        if len(row) != 2 or not norm(row[1]):
            problems.append(f"exclusion {n}: needs a text and a reason")
            continue
        for q in quotes_of(row[0]):
            if flat.count(q) != 1:
                problems.append(f"exclusion {n}: quote found {flat.count(q)} times, want 1: {q[:50]!r}")
    return problems


def check_all(doc: str, rules_text: str, known: Known) -> list[str]:
    rows = parse_table(doc, "Rule")
    exclusions = parse_table(doc, "Not a rule")
    problems = check_table(rows, rules_text, known) + check_exclusions(exclusions, rules_text)
    quotes = [q for r in rows + exclusions if r for q in quotes_of(r[0])]
    problems += [f"no row for: {u[:90]!r}" for u in uncovered(rule_units(rules_text), quotes)]
    return problems


def load_known(root: Path) -> Known:
    from agentic_pipeline import guard_plugin, manifest

    cfg = yaml.safe_load((root / ".apipe" / "pipeline.yaml").read_text(encoding="utf-8"))
    flow = yaml.safe_load((root / ".github" / "workflows" / "pipeline.yml").read_text(encoding="utf-8"))
    gates = {g.replace("_", "-") for g in cfg["gates"]} | set(manifest.CANONICAL_GENERIC)
    return Known(root, frozenset(gates), frozenset(flow["jobs"]), frozenset(guard_plugin.RULE_IDS))


# --- fixtures -----------------------------------------------------------------------

RULES = "# T\n\n1. **A.** Never push `main`. Run the gate.\n2. Plain item.\n\nUse the tool.\n"
GOOD_ROW = ["Never push `main`.", "hook:G-A", "all", "none found"]


@pytest.fixture
def known(tmp_path):
    (tmp_path / "tests").mkdir()
    (tmp_path / "tests" / "test_x.py").write_text(
        "def test_one():\n    pass\n\nclass C:\n    def test_two(self):\n        pass\n\ndef helper():\n    pass\n",
        encoding="utf-8",
    )
    return Known(tmp_path, frozenset({"secrets"}), frozenset({"unit"}), frozenset({"G-A"}))


def doc_of(rows: list[list[str]], exclusions: list[list[str]] = ()) -> str:
    def table(head, body):
        out = ["| " + " | ".join(head) + " |", "|" + "---|" * len(head)]
        return out + ["| " + " | ".join(r) + " |" for r in body]

    return "\n".join(
        table(["Rule", "Enforcers", "Covers", "Evidence"], rows) + [""]
        + table(["Not a rule", "Reason"], exclusions)
    )


FULL = [
    GOOD_ROW,
    ["Run the gate.", "gate:secrets<br>ci:unit<br>test:tests/test_x.py::test_two", "part", "#1"],
    ["Plain item.", "none:#475", "none", "none found"],
    ["Use the tool.", "code:tests/test_x.py::helper", "x", "none found"],
]


def test_fixture_doc_is_clean(known):
    assert check_all(doc_of(FULL), RULES, known) == []


# --- one failing fixture per case of the acceptance ----------------------------------


@pytest.mark.parametrize(
    "enforcer",
    [
        "gate:nope",
        "ci:nope",
        "hook:G-Q",
        "test:tests/test_x.py::test_missing",
        "test:tests/test_nofile.py::test_one",
        "test:tests/test_x.py::helper",
        "code:tests/test_x.py::missing",
        "github:unknown-setting",
    ],
)
def test_missing_enforcer_target_fails(known, enforcer):
    rows = [GOOD_ROW[:1] + [enforcer, "all", "none found"]] + FULL[1:]
    problems = check_all(doc_of(rows), RULES, known)
    assert any(enforcer in p for p in problems), problems


def test_quote_gone_from_rules_fails(known):
    rows = [["Never push `master`.", "hook:G-A", "all", "none found"]] + FULL[1:]
    assert any("found 0 times" in p for p in check_all(doc_of(rows), RULES, known))


def test_quote_not_unique_fails(known):
    rules = RULES + "\nNever push `main`.\n"
    assert any("found 2 times" in p for p in check_all(doc_of(FULL), rules, known))


def test_new_rule_without_row_fails(known):
    rules = RULES + "\n3. A new list item.\n\nYou must not do the new thing.\n"
    problems = check_all(doc_of(FULL), rules, known)
    assert any("A new list item" in p for p in problems)
    assert any("must not do the new thing" in p for p in problems)


def test_exclusion_with_reason_covers_a_unit(known):
    rules = RULES + "\nYou must not do the new thing.\n"
    exclusions = [["You must not do the new thing.", "a statement of fact"]]
    assert check_all(doc_of(FULL, exclusions), rules, known) == []
    assert check_all(doc_of(FULL, [["You must not do the new thing.", ""]]), rules, known)


def test_empty_enforcer_fails(known):
    rows = [GOOD_ROW[:1] + ["", "all", "none found"]] + FULL[1:]
    assert any("empty enforcer" in p for p in check_all(doc_of(rows), RULES, known))


@pytest.mark.parametrize("enforcer", ["magic:thing", "gate", "hook:", "none", "none:469", "none:#abc"])
def test_unknown_enforcer_form_fails(known, enforcer):
    rows = [GOOD_ROW[:1] + [enforcer, "all", "none found"]] + FULL[1:]
    assert check_all(doc_of(rows), RULES, known) != []


def test_none_cannot_be_mixed_and_needs_evidence_form(known):
    mixed = [GOOD_ROW[:1] + ["none:#475<br>gate:secrets", "all", "none found"]] + FULL[1:]
    assert any("cannot be mixed" in p for p in check_all(doc_of(mixed), RULES, known))
    guess = [GOOD_ROW[:1] + ["hook:G-A", "all", "it fired a lot"]] + FULL[1:]
    assert any("evidence" in p for p in check_all(doc_of(guess), RULES, known))


def test_rows_out_of_order_fail(known):
    assert any("order" in p for p in check_all(doc_of(FULL[2:3] + FULL[:2] + FULL[3:]), RULES, known))


def test_several_quotes_may_share_a_row(known):
    rows = [["Never push `main`.<br>Plain item.", "hook:G-A", "all", "none found"]] + [FULL[1], FULL[3]]
    assert check_all(doc_of(rows), RULES, known) == []


def test_units_skip_headings_and_fences_and_split_sentences():
    text = "# Run heading\n\n```\nrun this\n```\n\n- item one\n  wraps. Never two.\n- item two\n"
    assert rule_units(text) == ["- item one wraps. Never two.", "Never two.", "- item two"]


# --- the real files -----------------------------------------------------------------


def test_real_table_is_true():
    doc = DOC.read_text(encoding="utf-8")
    rules = RULES_FILE.read_text(encoding="utf-8")
    problems = check_all(doc, rules, load_known(ROOT))
    assert problems == [], "\n".join(problems)


def test_real_table_is_not_trivially_empty():
    doc = DOC.read_text(encoding="utf-8")
    assert len(parse_table(doc, "Rule")) >= 20
