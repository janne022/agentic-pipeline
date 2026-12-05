"""`apipe decisions` CLI: the five subcommands, the round trip, the index drift check.

Every assertion goes through the CLI (`main([...])` and its exit code). No test
reads a source file's text: the contract is the command's observable behaviour.
"""

from __future__ import annotations

import hashlib
import json
import re

import pytest

from agentic_pipeline.cli import main


@pytest.fixture
def repo(tmp_path):
    r = tmp_path / "repo"
    r.mkdir()
    return r


def set_record(repo, key, **kwargs):
    args = [
        "decisions", "set", key,
        "--status", kwargs.pop("status", "accepted"),
        "--scope", kwargs.pop("scope", "src/*"),
        "--decided-by", kwargs.pop("decided_by", "janne"),
        "--decision", kwargs.pop("decision", "Use vertical slices."),
        "--why", kwargs.pop("why", "Keeps a use-case in one file."),
        "--rejected-because", kwargs.pop("rejected_because", "Horizontal layers scatter it."),
        "--revisit-when", kwargs.pop("revisit_when", "team grows past 5"),
        "--repo", str(repo),
    ]
    if "enforced_by" not in kwargs and "accepted" in args:
        kwargs["enforced_by"] = "none:#1"
    for flag, value in kwargs.items():
        args += [f"--{flag.replace('_', '-')}", value]
    return main(args)


def get_json(key, repo, capsys):
    capsys.readouterr()  # drop any output from an earlier `set`
    code = main(["decisions", "get", key, "--json", "--repo", str(repo)])
    return code, json.loads(capsys.readouterr().out)


def combined(capsys):
    captured = capsys.readouterr()
    return captured.out + captured.err


# --- D1.4: the five subcommands --------------------------------------------


class TestSurface:
    def test_help_lists_all_five_subcommands(self, capsys):
        with pytest.raises(SystemExit) as exc:
            main(["decisions", "--help"])
        assert exc.value.code == 0
        out = capsys.readouterr().out
        for name in ("list", "get", "set", "index", "check"):
            assert re.search(rf"^\s+{name}\b", out, re.M), name

    def test_each_subcommand_runs(self, repo, capsys):
        assert set_record(repo, "architecture-style") == 0
        assert main(["decisions", "list", "--repo", str(repo)]) == 0
        assert "architecture-style" in capsys.readouterr().out
        assert main(["decisions", "get", "architecture-style", "--repo", str(repo)]) == 0
        capsys.readouterr()
        assert main(["decisions", "index", "--write", "--repo", str(repo)]) == 0
        capsys.readouterr()
        assert main(["decisions", "check", "--repo", str(repo)]) == 0


# --- D1.3: the record format and its round trip -----------------------------


class TestRecordFormat:
    def test_record_lives_next_to_the_feature_it_governs(self, repo):
        set_record(repo, "typescript-migration", scope="services/web")
        assert (repo / "services/web/docs/decisions/typescript-migration.md").is_file()
        # and NOT in a central store
        assert not (repo / ".apipe/decisions").exists()

    def test_repo_wide_record_lives_at_the_repo_root(self, repo):
        set_record(repo, "architecture-style", scope="*")
        assert (repo / "docs/decisions/architecture-style.md").is_file()

    def test_get_round_trips_the_decision_text_byte_identically(self, repo, capsys):
        text = "Keep one directory per use-case. Do not introduce src/handlers/."
        set_record(repo, "architecture-style", decision=text)
        code, payload = get_json("architecture-style", repo, capsys)
        assert code == 0
        assert payload["decision"] == text
        assert payload["key"] == "architecture-style"
        assert payload["status"] == "accepted"
        assert payload["scope"] == "src/*"

    def test_get_prints_the_decision_body_not_just_frontmatter(self, repo, capsys):
        set_record(
            repo,
            "architecture-style",
            decision="Migrate the web service to TypeScript in three slices.",
        )
        code = main(["decisions", "get", "architecture-style", "--repo", str(repo)])
        out = capsys.readouterr().out
        assert code == 0
        assert "Migrate the web service to TypeScript in three slices." in out

    def test_evidence_and_sections_survive_the_round_trip(self, repo, capsys):
        set_record(
            repo,
            "typescript-migration",
            evidence="apipe advise --signal typescript --json (2026-09-25)",
            why="The user accepted the typecheck gate.",
            rejected_because="No types published for left-pad.",
            revisit_when="Never",
        )
        _, payload = get_json("typescript-migration", repo, capsys)
        assert payload["evidence"] == [
            "apipe advise --signal typescript --json (2026-09-25)"
        ]
        assert payload["why"] == "The user accepted the typecheck gate."
        assert payload["rejected_because"] == "No types published for left-pad."
        assert payload["revisit_when"] == "Never"

    def test_governs_is_true_only_for_accepted_records(self, repo, capsys):
        set_record(repo, "architecture-style", status="accepted")
        set_record(repo, "typescript-migration", status="proposed", scope="services/web")
        _, accepted = get_json("architecture-style", repo, capsys)
        _, proposed = get_json("typescript-migration", repo, capsys)
        assert accepted["governs"] is True
        assert proposed["governs"] is False


# --- D1.4 get: exit 3 on an unknown key ------------------------------------


class TestGetUnknownKey:
    def test_unknown_key_exits_3_naming_the_key(self, repo, capsys):
        set_record(repo, "architecture-style")
        capsys.readouterr()
        code = main(["decisions", "get", "no-such-key", "--repo", str(repo)])
        out = combined(capsys)
        assert code == 3
        assert "no-such-key" in out

    def test_known_key_exits_0(self, repo):
        set_record(repo, "architecture-style")
        assert main(["decisions", "get", "architecture-style", "--repo", str(repo)]) == 0


# --- D1.4 list --------------------------------------------------------------


class TestList:
    def test_list_json_reports_key_status_scope_and_path(self, repo, capsys):
        set_record(repo, "architecture-style", scope="src/*")
        set_record(repo, "typescript-migration", scope="services/web", status="proposed")
        capsys.readouterr()
        main(["decisions", "list", "--json", "--repo", str(repo)])
        payload = json.loads(capsys.readouterr().out)
        by_key = {d["key"]: d for d in payload}
        assert set(by_key) == {"architecture-style", "typescript-migration"}
        assert by_key["architecture-style"]["status"] == "accepted"
        assert by_key["typescript-migration"]["status"] == "proposed"
        assert by_key["typescript-migration"]["path"] == (
            "services/web/docs/decisions/typescript-migration.md"
        )

    def test_list_filters_by_status(self, repo, capsys):
        set_record(repo, "a-decision", status="proposed")
        set_record(repo, "b-decision", status="accepted")
        capsys.readouterr()
        main(["decisions", "list", "--status", "accepted", "--json", "--repo", str(repo)])
        payload = json.loads(capsys.readouterr().out)
        assert [d["key"] for d in payload] == ["b-decision"]

    def test_list_filters_by_governing_scope(self, repo, capsys):
        set_record(repo, "web-decision", scope="services/web")
        set_record(repo, "core-decision", scope="src/core")
        capsys.readouterr()
        main(["decisions", "list", "--scope", "services/web", "--json", "--repo", str(repo)])
        payload = json.loads(capsys.readouterr().out)
        assert [d["key"] for d in payload] == ["web-decision"]

    def test_list_on_a_repo_without_records_is_empty_not_an_error(self, repo, capsys):
        assert main(["decisions", "list", "--json", "--repo", str(repo)]) == 0
        assert json.loads(capsys.readouterr().out) == []


# --- D1.2: the index is derived, never edited -------------------------------


class TestIndex:
    def test_index_write_twice_is_byte_identical(self, repo):
        set_record(repo, "architecture-style")
        set_record(repo, "typescript-migration", scope="services/web")
        index = repo / ".apipe" / "decisions.json"
        assert main(["decisions", "index", "--write", "--repo", str(repo)]) == 0
        first = hashlib.md5(index.read_bytes()).hexdigest()
        assert main(["decisions", "index", "--write", "--repo", str(repo)]) == 0
        second = hashlib.md5(index.read_bytes()).hexdigest()
        assert first == second
        assert main(["decisions", "check", "--repo", str(repo)]) == 0

    def test_index_carries_the_pinned_fields(self, repo):
        set_record(repo, "architecture-style", scope="src/*")
        main(["decisions", "index", "--write", "--repo", str(repo)])
        payload = json.loads((repo / ".apipe" / "decisions.json").read_text())
        entry = payload["decisions"]["architecture-style"]
        assert set(entry) == {"path", "status", "scope", "decided_at", "supersedes", "enforced_by"}
        assert entry["scope"] == "src/*"
        assert re.fullmatch(r"\d{4}-\d{2}-\d{2}", entry["decided_at"])

    def test_mutation_without_reindexing_fails_check_then_passes(self, repo, capsys):
        """Acceptance: hand-edit a record, `check` fails on drift, re-index passes."""
        set_record(repo, "architecture-style", scope="*")
        main(["decisions", "index", "--write", "--repo", str(repo)])
        capsys.readouterr()

        record = repo / "docs/decisions/architecture-style.md"
        record.write_text(
            record.read_text().replace('scope: "*"', "scope: services/web")
        )

        code = main(["decisions", "check", "--repo", str(repo)])
        out = combined(capsys)
        assert code == 1
        assert "drift" in out.lower()

        assert main(["decisions", "index", "--write", "--repo", str(repo)]) == 0
        capsys.readouterr()
        assert main(["decisions", "check", "--repo", str(repo)]) == 0

    def test_set_does_not_silently_update_a_committed_index(self, repo, capsys):
        set_record(repo, "architecture-style")
        main(["decisions", "index", "--write", "--repo", str(repo)])
        capsys.readouterr()
        set_record(repo, "second-decision", status="proposed", scope="*")
        capsys.readouterr()
        # the index is derived: a new record reads as drift until re-indexed
        assert main(["decisions", "check", "--repo", str(repo)]) == 1
        capsys.readouterr()
        assert main(["decisions", "index", "--write", "--repo", str(repo)]) == 0
        capsys.readouterr()
        assert main(["decisions", "check", "--repo", str(repo)]) == 0

    def test_check_passes_on_a_repo_with_zero_records(self, repo):
        assert main(["decisions", "check", "--repo", str(repo)]) == 0
        assert not (repo / ".apipe" / "decisions.json").exists()


# --- D1.3 rule 2: a superseded record is never deleted or edited ------------


class TestSupersede:
    def test_superseded_record_is_never_edited_or_deleted(self, repo):
        set_record(repo, "typescript-migration", status="accepted", scope="*")
        old = repo / "docs/decisions/typescript-migration.md"
        before = old.read_bytes()

        set_record(repo, "typescript-migration-v2", status="accepted", scope="*",
                   supersedes="typescript-migration")
        assert old.is_file()
        assert old.read_bytes() == before

    def test_old_key_still_resolves_after_being_superseded(self, repo, capsys):
        set_record(repo, "typescript-migration", status="accepted", scope="*")
        set_record(repo, "typescript-migration-v2", status="accepted", scope="*",
                   supersedes="typescript-migration")
        code, payload = get_json("typescript-migration", repo, capsys)
        assert code == 0
        assert payload["status"] == "superseded"
        assert payload["superseded_by"] == "typescript-migration-v2"

    def test_check_accepts_a_superseded_record(self, repo):
        set_record(repo, "typescript-migration", status="accepted", scope="*")
        set_record(repo, "typescript-migration-v2", status="accepted", scope="*",
                   supersedes="typescript-migration")
        main(["decisions", "index", "--write", "--repo", str(repo)])
        assert main(["decisions", "check", "--repo", str(repo)]) == 0

    def test_set_refuses_to_overwrite_an_existing_record(self, repo, capsys):
        set_record(repo, "architecture-style")
        capsys.readouterr()
        code = set_record(repo, "architecture-style", decision="Something else.")
        out = combined(capsys)
        assert code == 1
        assert "architecture-style" in out
        assert "Use vertical slices." in (
            repo / "src/docs/decisions/architecture-style.md"
        ).read_text()

    def test_supersedes_must_name_an_existing_record(self, repo, capsys):
        code = set_record(repo, "new-decision", supersedes="never-existed")
        out = combined(capsys)
        assert code == 1
        assert "never-existed" in out

    def test_a_proposed_successor_retires_nothing(self, repo, capsys):
        set_record(repo, "typescript-migration", status="accepted", scope="*")
        set_record(repo, "typescript-migration-v2", status="proposed", scope="*",
                   supersedes="typescript-migration")
        _, payload = get_json("typescript-migration", repo, capsys)
        assert payload["status"] == "accepted"

    def test_a_rejected_successor_also_retires_nothing(self, repo, capsys):
        set_record(repo, "typescript-migration", status="accepted", scope="*")
        set_record(repo, "typescript-migration-v2", status="rejected", scope="*",
                   supersedes="typescript-migration")
        _, payload = get_json("typescript-migration", repo, capsys)
        assert payload["status"] == "accepted"


# --- D1.3: frontmatter validation -------------------------------------------


VALID = """---
key: architecture-style
status: accepted
decided_by: janne
decided_at: 2026-09-25
scope: src/*
supersedes: none
evidence: []
enforced_by: ["none:#1"]
---

## Decision

Use vertical slices.

## Why

One place to look.

## Rejected because

Horizontal layers scatter a use-case.

## Revisit when

team grows past 5
"""


def write_raw_record(repo, rel_path, body):
    target = repo / rel_path
    target.parent.mkdir(parents=True, exist_ok=True)
    target.write_text(body, encoding="utf-8")
    return target


class TestValidation:
    def test_a_valid_record_is_accepted(self, repo):
        write_raw_record(repo, "docs/decisions/architecture-style.md", VALID)
        main(["decisions", "index", "--write", "--repo", str(repo)])
        assert main(["decisions", "check", "--repo", str(repo)]) == 0

    def test_missing_key_is_rejected(self, repo, capsys):
        body = VALID.replace("key: architecture-style\n", "")
        write_raw_record(repo, "docs/decisions/broken.md", body)
        code = main(["decisions", "check", "--repo", str(repo)])
        out = combined(capsys)
        assert code == 1
        assert "key" in out
        assert "broken.md" in out

    def test_unknown_status_is_rejected(self, repo, capsys):
        body = VALID.replace("status: accepted", "status: maybe")
        write_raw_record(repo, "docs/decisions/broken.md", body)
        code = main(["decisions", "check", "--repo", str(repo)])
        out = combined(capsys)
        assert code == 1
        assert "status" in out
        assert "maybe" in out

    def test_non_iso_decided_at_is_rejected(self, repo, capsys):
        body = VALID.replace("decided_at: 2026-09-25", "decided_at: last tuesday")
        write_raw_record(repo, "docs/decisions/broken.md", body)
        code = main(["decisions", "check", "--repo", str(repo)])
        out = combined(capsys)
        assert code == 1
        assert "decided_at" in out

    def test_key_must_be_kebab_case(self, repo, capsys):
        body = VALID.replace("key: architecture-style", "key: Architecture Style")
        write_raw_record(repo, "docs/decisions/broken.md", body)
        code = main(["decisions", "check", "--repo", str(repo)])
        out = combined(capsys)
        assert code == 1
        assert "key" in out

    def test_missing_decision_section_is_rejected(self, repo, capsys):
        # A record with valid frontmatter but NO `## Decision` section: the
        # body an agent must act on is absent, so the record is malformed.
        body = VALID.split("## Decision")[0] + "\n## Why\n\nOne place to look.\n"
        write_raw_record(repo, "docs/decisions/broken.md", body)
        code = main(["decisions", "check", "--repo", str(repo)])
        out = combined(capsys)
        assert code == 1
        assert "Decision" in out
        assert "broken.md" in out

    def test_an_empty_decision_section_is_rejected(self, repo, capsys):
        body = VALID.replace(
            "## Decision\n\nUse vertical slices.", "## Decision\n"
        )
        write_raw_record(repo, "docs/decisions/broken.md", body)
        code = main(["decisions", "check", "--repo", str(repo)])
        out = combined(capsys)
        assert code == 1
        assert "Decision" in out

    def test_duplicate_keys_across_two_files_is_rejected(self, repo, capsys):
        write_raw_record(repo, "docs/decisions/one.md", VALID)
        write_raw_record(repo, "services/web/docs/decisions/two.md", VALID)
        code = main(["decisions", "check", "--repo", str(repo)])
        out = combined(capsys)
        assert code == 1
        assert "architecture-style" in out

    def test_a_non_record_markdown_file_is_not_a_decision(self, repo, capsys):
        # A doc that carries no decision frontmatter is ignored, not a hard
        # failure — `docs/decisions/` is a convention, not a police state.
        write_raw_record(repo, "docs/decisions/notes.md",
                         "# Notes\n\nJust prose, no frontmatter.\n")
        code = main(["decisions", "check", "--repo", str(repo)])
        assert code == 0
        capsys.readouterr()
        main(["decisions", "list", "--json", "--repo", str(repo)])
        assert json.loads(capsys.readouterr().out) == []


# --- D1.5: the PR template gains a ## Decisions section --------------------


class TestPRTemplate:
    def test_init_writes_a_decisions_section_into_the_pr_template(self, repo):
        assert main(["init", "--repo", str(repo)]) == 0
        text = (repo / ".github" / "pull_request_template.md").read_text()
        assert "## Requirements" in text and "## Acceptance" in text
        assert re.search(r"^## Decisions\s*$", text, re.M)
