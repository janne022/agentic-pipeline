"""docs/rule-enforcers.md keeps every rule of AGENTS.md mapped to what enforces it (#475).

The checking functions take their inputs as arguments, so the failing cases run on
small fixtures; the last tests run them on the real files. No network.

What counts as a rule (the coverage rule, also stated in the document):

* every list item of AGENTS.md (a line starting ``- `` or ``1. ``, with its wrapped
  continuation lines; a nested item is its own unit), and
* every sentence of AGENTS.md that holds an imperative marker (``MARKER_RE``),
  whether it is in a list item or in a paragraph.

Headings and code fences are skipped. A unit is covered when a quote of the table,
of the "Not a rule" table or of the "Guidance" table sits inside it (white space
normalised). A paragraph sentence without a marker is not seen. A quote is listed
once over the three tables.

Under a "Rules" heading (the managed block), its subheadings included, every sentence,
marker or not, must hold a quote of a row whose enforcer is not ``none:``.
"""

from __future__ import annotations

import re
from collections import Counter
from pathlib import Path

import pytest

from agentic_pipeline.enforcers import Known, check_enforcer, load_known
from agentic_pipeline.install_claude import rules_block

ROOT = Path(__file__).resolve().parents[1]
DOC = ROOT / "docs" / "rule-enforcers.md"
RULES_FILE = ROOT / "AGENTS.md"
QUOTE_SEP = "<br>"

# Imperative markers: a sentence holding one is a rule unit.
MARKER_RE = re.compile(
    r"\b(never|must|do not|don't|may not|cannot|not allowed|needs?|run|use|write|edit|read|"
    r"keep|base|open|stop|no|neither|only|follows|stays?|before|states|not optional|"
    r"always|should|ensure|avoid|prefer)\b"
    r"|is not finished|is blocked|blocks\b",
    re.IGNORECASE,
)
EVIDENCE_RE = re.compile(r"none found|#\d+|https://github\.com/\S+|\b[0-9a-f]{7,40}\b")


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


def section(text: str, title: str) -> str:
    """The lines under each heading with exactly this title, subheadings included."""
    lines: list[str] = []
    level = 0  # of the heading that opened the section; 0 when outside
    fenced = False
    for line in text.splitlines():
        if line.lstrip().startswith("```"):
            fenced = not fenced
        elif not fenced and line.startswith("#"):
            depth = len(line) - len(line.lstrip("#"))
            if line.lstrip("#").strip() == title:
                level = depth
            elif depth <= level:
                level = 0
            lines.append("")
            continue
        if level:
            lines.append(line)
    return "\n".join(lines)


def sentences(text: str) -> list[str]:
    """Every sentence of a section, without the list markers."""
    blocks = re.split(r"\n\s*\n|^\s*(?:-|\d+\.)\s+", text, flags=re.MULTILINE)
    return [s for b in blocks for s in re.split(r"(?<=[.])\s+", norm(b)) if s]


# --- the table checks (the enforcer checks live in agentic_pipeline.enforcers) -----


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


def check_guidance(rows: list[list[str]], rules_text: str) -> list[str]:
    """Guidance has a reason, and stands under a "Guidance" heading or says it is guidance."""
    flat = norm(rules_text)
    units = rule_units(rules_text)
    headed = norm(section(rules_text, "Guidance"))
    problems = []
    for n, row in enumerate(rows, 1):
        if len(row) != 2 or not norm(row[1]):
            problems.append(f"guidance {n}: needs a text and a reason")
            continue
        for q in quotes_of(row[0]):
            if flat.count(q) != 1:
                problems.append(f"guidance {n}: quote found {flat.count(q)} times, want 1: {q[:50]!r}")
            elif q not in headed and not any(q in u and "guidance" in u.lower() for u in units):
                problems.append(f"guidance {n}: the rules file does not say it is guidance: {q[:50]!r}")
    return problems


def check_sides(rows: list[list[str]], guidance: list[list[str]], rules_text: str) -> list[str]:
    """A text is a rule or guidance, never both; the "Rules" section holds enforced rules only."""
    rule_quotes = [q for r in rows if r for q in quotes_of(r[0])]
    enforced = [q for r in rows if len(r) == 4 and not r[1].startswith("none:")
                for q in quotes_of(r[0])]
    headed = norm(section(rules_text, "Guidance"))
    problems = [f"both a rule and guidance: {g[:50]!r}"
                for row in guidance if row for g in quotes_of(row[0])
                if any(g in q or q in g for q in rule_quotes)]
    problems += [f"rule under the Guidance heading: {q[:50]!r}" for q in rule_quotes if q in headed]
    problems += [f"no enforcer row for a sentence under Rules: {s[:90]!r}"
                 for s in sentences(section(rules_text, "Rules"))
                 if not any(q in s for q in enforced)]
    return problems


def check_all(doc: str, rules_text: str, known: Known) -> list[str]:
    rows = parse_table(doc, "Rule")
    exclusions = parse_table(doc, "Not a rule")
    guidance = parse_table(doc, "Guidance")
    problems = (check_table(rows, rules_text, known) + check_exclusions(exclusions, rules_text)
                + check_guidance(guidance, rules_text) + check_sides(rows, guidance, rules_text))
    quotes = [q for r in rows + exclusions + guidance if r for q in quotes_of(r[0])]
    problems += [f"quote listed {n} times: {q[:50]!r}" for q, n in Counter(quotes).items() if n > 1]
    problems += [f"no row for: {u[:90]!r}" for u in uncovered(rule_units(rules_text), quotes)]
    return problems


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


def doc_of(rows: list[list[str]], exclusions: list[list[str]] = (), guidance: list[list[str]] = ()) -> str:
    def table(head, body):
        out = ["| " + " | ".join(head) + " |", "|" + "---|" * len(head)]
        return out + ["| " + " | ".join(r) + " |" for r in body]

    return "\n".join(
        table(["Rule", "Enforcers", "Covers", "Evidence"], rows) + [""]
        + table(["Not a rule", "Reason"], exclusions) + [""]
        + table(["Guidance", "Why no rule"], guidance)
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


@pytest.mark.parametrize("word", ["always", "should", "ensure", "avoid", "prefer"])
def test_each_marker_word_makes_an_unlisted_sentence_fail(known, word):
    sentence = f"Agents {word.title() if word == 'always' else word} sign the commits."
    problems = check_all(doc_of(FULL), RULES + f"\n{sentence}\n", known)
    assert any("sign the commits" in p for p in problems), problems


def test_guidance_covers_a_unit_only_when_the_rules_file_says_so(known):
    entry = [["sign the commits", "no enforcer"]]
    said = RULES + "\nGuidance, not a rule: you should sign the commits.\n"
    assert check_all(doc_of(FULL, guidance=entry), said, known) == []
    unsaid = RULES + "\nYou should sign the commits.\n"
    assert any("does not say" in p for p in check_all(doc_of(FULL, guidance=entry), unsaid, known))


@pytest.mark.parametrize("entry,problem", [
    (["sign the commits", ""], "reason"),
    (["sign the tags", "no enforcer"], "found 0 times"),
])
def test_guidance_entry_needs_a_reason_and_a_quote_of_the_rules(known, entry, problem):
    rules = RULES + "\nGuidance, not a rule: you should sign the commits.\n"
    assert any(problem in p for p in check_all(doc_of(FULL, guidance=[entry]), rules, known))


SPLIT = (RULES + "\n### Rules\n\n1. **P.** Never push `master`.\n\n"
         "### Guidance\n\n- Sign the tags.\n")
SPLIT_ROWS = FULL + [["Never push `master`.", "hook:G-A", "all", "none found"]]
TAGS = [["Sign the tags.", "no enforcer"]]


def test_guidance_heading_marks_its_text_as_guidance(known):
    assert check_all(doc_of(SPLIT_ROWS, guidance=TAGS), SPLIT, known) == []


@pytest.mark.parametrize("sentence", ["The tags are signed.", "Never sign the tags twice."])
def test_each_sentence_under_rules_needs_an_enforcer_row(known, sentence):
    rules = SPLIT.replace("push `master`.\n", f"push `master`. {sentence}\n")
    problems = check_all(doc_of(SPLIT_ROWS, guidance=TAGS), rules, known)
    assert any("no enforcer row" in p and sentence in p for p in problems), problems


def test_a_sentence_under_rules_with_a_none_row_fails(known):
    rows = FULL + [["Never push `master`.", "none:#475", "nothing", "none found"]]
    problems = check_all(doc_of(rows, guidance=TAGS), SPLIT, known)
    assert any("no enforcer row" in p for p in problems), problems


@pytest.mark.parametrize("quote", ["Sign the tags.", "Sign the", "- Sign the tags."])
def test_a_quote_listed_as_rule_and_as_guidance_fails(known, quote):
    rows = SPLIT_ROWS + [[quote, "hook:G-A", "all", "none found"]]
    problems = check_all(doc_of(rows, guidance=TAGS), SPLIT, known)
    assert any("both a rule and guidance" in p for p in problems), problems


def test_a_rule_row_for_text_under_guidance_fails(known):
    rows = SPLIT_ROWS + [["Sign the tags.", "hook:G-A", "all", "none found"]]
    problems = check_all(doc_of(rows), SPLIT, known)
    assert any("under the Guidance heading" in p for p in problems), problems


def test_a_sentence_under_a_subheading_of_rules_needs_a_row(known):
    rules = SPLIT.replace("### Guidance\n", "#### More\n\nThe tags are signed.\n\n### Guidance\n")
    problems = check_all(doc_of(SPLIT_ROWS, guidance=TAGS), rules, known)
    assert any("no enforcer row" in p and "tags are signed" in p for p in problems), problems


@pytest.mark.parametrize(
    "rows,exclusions,guidance",
    [
        (FULL + [["Plain item.", "none:#475", "none", "none found"]], [], []),
        (FULL, [["Plain item.", "a fact"]], []),
        (FULL[:3], [["Use the tool.", "a fact"], ["Use the tool.", "a command"]], []),
        (FULL[:2] + FULL[3:], [["Plain item.", "a fact"]], [["Plain item.", "guidance"]]),
    ],
    ids=["rule-rule", "rule-exclusion", "exclusion-exclusion", "exclusion-guidance"],
)
def test_a_quote_is_listed_once_over_all_tables(known, rows, exclusions, guidance):
    problems = check_all(doc_of(rows, exclusions, guidance), RULES, known)
    assert any("listed 2 times" in p for p in problems), problems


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


def test_the_table_is_true_for_the_block_of_a_release_target():
    """AGENTS.md of a release target: the same rows cover the other rendering (#876)."""
    rules = RULES_FILE.read_text(encoding="utf-8")
    assert rules.count(rules_block()) == 1 and rules_block(release=True) != rules_block()
    problems = check_all(DOC.read_text(encoding="utf-8"),
                         rules.replace(rules_block(), rules_block(release=True)), load_known(ROOT))
    assert problems == [], "\n".join(problems)


@pytest.mark.parametrize("release", [False, True], ids=["vendored", "release"])
def test_the_managed_block_has_both_parts(release):
    block = rules_block(release)
    assert sentences(section(block, "Rules")) and sentences(section(block, "Guidance"))


def test_real_table_is_not_trivially_empty():
    doc = DOC.read_text(encoding="utf-8")
    assert len(parse_table(doc, "Rule")) >= 15
