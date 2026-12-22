"""pr-checklist: a ready PR with unticked acceptance items fails (#469)."""

import json
import os
import shutil
import subprocess
import sys
import time
from pathlib import Path

import pytest
import yaml

from agentic_pipeline.citemplate import generate_workflow
from agentic_pipeline.manifest import load_validate
from agentic_pipeline.prchecklist import check_pr_body

REPO = Path(__file__).resolve().parents[1]


def body(acceptance: str) -> str:
    return f"## Requirements\n- r\n\n## Acceptance\n{acceptance}\n"


def failing(text: str) -> str:
    result = check_pr_body(text)
    assert [v.rule for v in result.violations] == ["unticked-acceptance"]
    return result.violations[0].evidence


class TestUnticked:
    def test_ready_fails_and_names_the_item(self):
        evidence = failing(body("- [x] done\n- [ ] the pytest run is green"))
        assert "the pytest run is green" in evidence
        assert "done" not in evidence.split(": ", 1)[1]

    def test_draft_passes_with_a_note(self):
        result = check_pr_body(body("- [ ] the pytest run is green"), draft=True)
        assert not result.violations
        assert any("the pytest run is green" in n and "draft" in n for n in result.notes)

    def test_all_ticked_passes(self):
        result = check_pr_body(body("- [x] one\n* [X] two\n1. [x] three"))
        assert not result.violations and not result.notes

    @pytest.mark.parametrize("item", [
        "- [ ] open", "* [ ] open", "+ [ ] open", "1. [ ] open", "12) [ ] open",
        "   - [ ] open", "      - [ ] open", "\t- [ ] open", "> - [ ] open",
    ])
    def test_every_list_form(self, item):
        assert "open" in failing(body(item))

    def test_an_empty_box_counts(self):
        failing(body("- [ ]"))

    def test_crlf_body(self):
        failing(body("- [ ] open").replace("\n", "\r\n"))

    def test_long_items_and_long_lists_are_shortened(self):
        items = "\n".join(f"- [ ] item{i} " + "x" * 300 for i in range(25))
        evidence = failing(body(items))
        assert evidence.startswith("25 unticked")
        assert "item0" in evidence and "item24" not in evidence
        assert "more" in evidence
        assert len(evidence) < 1500 and "\n" not in evidence

    @pytest.mark.parametrize("heading", ["### Acceptance", "## acceptance criteria"])
    def test_other_heading_forms(self, heading):
        failing(f"## Requirements\n- r\n\n{heading}\n- [ ] open\n")

    def test_a_subheading_stays_in_the_section(self):
        failing(body("### Tests\n- [ ] open"))

    def test_a_second_acceptance_section_counts(self):
        failing(body("- [x] a") + "\n## Notes\n\n## Acceptance (graph)\n- [ ] open\n")

    def test_missing_requirements_is_still_reported(self):
        result = check_pr_body("## Acceptance\n- [ ] open\n")
        assert {v.rule for v in result.violations} == {"missing-heading", "unticked-acceptance"}

    def test_draft_still_needs_the_headings(self):
        assert len(check_pr_body("text", draft=True).violations) == 2


class TestDoesNotCount:
    @pytest.mark.parametrize("acceptance", [
        "plain prose, no boxes",
        "- a plain list",
        "- [x] a\n\n```\n- [ ] in a fence\n```",
        "- [x] a\n\n~~~~md\n```\n- [ ] in a fence\n~~~~",
        "- [x] a\n  ```\n  - [ ] in an indented fence\n  ```",
        "- ```\n  - [ ] fence opened on the list line\n  ```",
        "<!-- - [ ] in a comment -->",
        "<!--\n- [ ] in a comment\n-->",
        "- [x] a <!-- an inline comment -->",
        "- [x] [ ] not at the start, - [ ] nor mid-line",
        "- [ ]no space is not a task item",
        "```\n## Other\n```\n- [x] a",
    ])
    def test_passes(self, acceptance):
        assert not check_pr_body(body(acceptance)).violations

    def test_other_sections(self):
        text = ("## Requirements\n- [ ] r\n\n## Acceptance\n- [x] a\n\n"
                "## Frontend UX\n- [ ] ux\n\n# Top\n- [ ] top\n")
        assert not check_pr_body(text).violations

    def test_the_pull_request_template_has_no_open_item(self):
        template = (REPO / ".github" / "pull_request_template.md").read_text(encoding="utf-8")
        assert not check_pr_body(template).violations


class TestHidingIsNotABypass:
    """Text that does not hide an item on GitHub must not hide it here."""

    @pytest.mark.parametrize("acceptance", [
        "- [x] handles `<!--`\n- [ ] open\n- [x] and `-->`",
        "- [x] handles <!-- in text\n- [ ] open",
        "- [x] a <!-- note\n- [ ] open\n-->",
        "```\nunclosed fence\n- [ ] open",
        "<!-- unclosed comment\n- [ ] open",
        "```\n# a comment, not a heading\n```\n- [ ] open",
        "<!--\n## Other\n-->\n- [ ] open",
        "<!-- a --> text\n- [ ] open",
        "```inline``` code\n- [ ] open\n```\n```",
    ])
    def test_fails(self, acceptance):
        assert "open" in failing(body(acceptance))


@pytest.mark.parametrize("draft,code", [(False, 1), (None, 1), ("true", 1), (True, 0)])
def test_vendored_runner_reads_the_draft_state_from_the_event(tmp_path, draft, code):
    """Only an explicit `draft: true` is a draft; anything else is ready."""
    repo = tmp_path / "repo"
    dest = repo / ".apipe" / "pipeline"
    shutil.copytree(REPO / ".apipe" / "pipeline", dest,
                    ignore=shutil.ignore_patterns("__pycache__", "*.pyc"))
    for args in (("init", "-q"), ("add", "."),
                 ("-c", "user.name=T", "-c", "user.email=t@example.invalid", "commit", "-qm", "i")):
        subprocess.run(["git", *args], cwd=repo, check=True)
    pull_request = {"body": body("- [ ] open")}
    if draft is not None:
        pull_request["draft"] = draft
    event = tmp_path / "event.json"
    event.write_text(json.dumps({"pull_request": pull_request}), encoding="utf-8")
    env = os.environ | {"GITHUB_EVENT_NAME": "pull_request", "GITHUB_EVENT_PATH": str(event),
                        "APIPE_DIFF_SOURCE": "HEAD"}
    result = subprocess.run([sys.executable, str(dest / "run_gate.py"), "pr-checklist"],
                            cwd=repo, env=env, text=True, capture_output=True)
    assert result.returncode == code, result.stdout + result.stderr
    assert "open" in result.stdout


def test_generated_workflow_reruns_on_edit_and_ready_for_review(tmp_path):
    generated = yaml.safe_load(generate_workflow(load_validate(tmp_path / ".apipe" / "pipeline.yaml")))
    committed = yaml.safe_load((REPO / ".github" / "workflows" / "pipeline.yml").read_text(encoding="utf-8"))
    for workflow in (generated, committed):
        triggers = workflow.get("on") or workflow.get(True)
        assert {"edited", "ready_for_review"} <= set(triggers["pull_request"]["types"])


# #764: (what GitHub shows as an open item, the look-alike that GitHub shows as code)
_FORMS = {
    "fence in indented code": (
        "    ```\n\n- [ ] open\n\n```",
        "```\n    ```\n- [ ] code\n```"),
    "comment in indented code": (
        "    <!--\n- [ ] open\n-->",
        "<!--\n    - [ ] code\n-->"),
    "fence in a quote": (
        "> ```\n\n- [ ] open\n\n```",
        "> ```\n> - [ ] code\n> ```"),
    "comment in a quote": (
        "> <!--\n\n- [ ] open\n-->",
        "> <!--\n> - [ ] code\n> -->"),
    "fence in a list item": (
        "- ```\n- [ ] open\n```",
        "- ```\n  - [ ] code\n  ```"),
    "comment in a list item": (
        "- a\n\n  <!--\n- [ ] open\n-->",
        "- a\n\n  <!--\n  - [ ] code\n  -->"),
    "fence in a nested list item": (
        "- a\n  - b\n    ```\n- [ ] open\n```",
        "- a\n  - b\n    ```\n    - [ ] code\n    ```"),
    "fence in an item with a lazy line": (
        "- a\nlazy\n  ```\n- [ ] open\n  ```",
        "- a\nlazy\n  ```\n  - [ ] code\n  ```"),
    "fence after an empty item": (
        "-\n\n     ```\n  - [ ] open\n     ```",
        "-\n  ```\n  - [ ] code\n  ```"),
    "fence after a number that starts no list": (
        "text\n2. a\n\n      ```\n   - [ ] open\n      ```",
        "text\n\n2. a\n\n   ```\n   - [ ] code\n   ```"),
    "heading in pre": (
        "<pre>\n# x\n</pre>\n- [ ] open",
        "<pre>\n# x\n</pre>\n\n```\n- [ ] code\n```"),
    "heading in a pre with a blank line": (
        "<pre>\n\n## x\n</pre>\n- [ ] open",
        "<pre>x</pre>\n```\n- [ ] code\n```"),
    "fence in pre": (
        "<pre>\n```\n</pre>\n\n- [ ] open\n\n```",
        "<pre>\n</pre>\n```\n- [ ] code\n```"),
    "fence in an html block": (
        "<div>\n```\n\n- [ ] open\n\n```",
        "<div>\n\n```\n- [ ] code\n```"),
    "form feed before a fence marker": (
        "x\x0c```\n\n- [ ] open\n```",
        "x\n```\n- [ ] code\n```"),
    "comment after a lone dash": (
        "-\n   <!--\n- [ ] open\n  -->",
        "-\n   <!--\n  - [ ] code\n  -->"),
    "nested bullet": ("- - [ ] open", "```\n- - [ ] code\n```"),
    "bullet in a numbered item": ("1. - [ ] open", "```\n1. - [ ] code\n```"),
    "quote in an item": ("- > - [ ] open", "```\n- > - [ ] code\n```"),
    "box after its marker": ("-\n  [ ] open", "```\n-\n  [ ] code\n```"),
    "box after its marker in a quote": ("> 1.\n>    [ ] open", "> ```\n> 1.\n>    [ ] code\n> ```"),
}


@pytest.mark.parametrize("acceptance", [f[0] for f in _FORMS.values()], ids=_FORMS)
def test_shown_as_open_is_found(acceptance):
    assert "open" in failing(body(acceptance))


@pytest.mark.parametrize("acceptance", [f[1] for f in _FORMS.values()], ids=_FORMS)
def test_shown_as_code_passes(acceptance):
    assert not check_pr_body(body("- [x] done\n\n" + acceptance)).violations


def test_the_message_names_the_line():
    result = check_pr_body(body("- [x] a\n> ```\n- [ ] open\n- - [ ] too"))
    violation = result.violations[0]
    assert violation.line == 7
    assert "open (line 7)" in violation.evidence and "too (line 8)" in violation.evidence


@pytest.mark.parametrize("acceptance", [
    "```\n\n# x\n- [ ] open",  # never closed: nothing after it is hidden or ends the section
    "> ```\n\n- [ ] open\n\n> ```",
    "<!--\n## Other\n- [ ] open",
])
def test_unclear_structure_counts_as_open(acceptance):
    assert "open" in failing(body(acceptance))


# Review of #772: a body is at most 65,536 characters, and none may stall the gate.
_SLOW = {
    "stacked stars": "* " * 32000 + "a",
    "stacked dashes": "- " * 32000 + "a",
    "stacked dashes, then blank lines": "- " * 16000 + "a\n" + "\n" * 33000,
    "nested items, then blank lines": "- " * 100 + "a\n" + "\n" * 65000,
    "unclosed fences": "```x\n" * 13000,
    "unclosed comments": "<!--\n" * 13000,
    "spaces after a heading marker": "## " + " " * 65000 + "x",
}


@pytest.mark.parametrize("text", _SLOW.values(), ids=_SLOW)
def test_a_large_body_is_read_in_time(text):
    start = time.perf_counter()
    check_pr_body(body(text))
    check_pr_body(text)
    assert time.perf_counter() - start < 10  # generous; quadratic reading took far longer


_DEEP = 150  # past the nesting the second reading follows


@pytest.mark.parametrize("acceptance", [
    ">" * _DEEP + " ```\n\n- [ ] open\n\n```",
    "- " * _DEEP + "a\n\n> ```\n\n- [ ] open\n\n```",
    "- " * _DEEP + "a\n\n```\n- [ ] open\n```",  # shown as code, but no longer followed
    "- " * _DEEP + "[ ] open",
])
def test_too_deep_counts_as_open(acceptance):
    assert "open" in failing(body("- [x] done\n" + acceptance))


def test_too_deep_does_not_end_the_section():
    failing(body(">" * _DEEP + " a\n\n## Other\n- [ ] open"))


def test_ordinary_nesting_is_still_followed():
    assert not check_pr_body(body("- " * 30 + "a\n\n```\n- [ ] code\n```")).violations


@pytest.mark.parametrize("acceptance", [
    "- [a]: /u\n  [ ] open",
    "> - [a]: /u\n>   [ ] open",
])
def test_box_after_a_link_definition(acceptance):
    assert "open" in failing(body(acceptance))
