"""Base-ref resolution + diff-source receipt for `hpipe check` (t_2f933f3c).

Every test here asserts on the SCANNED DIFF or the receipt that names it, not
merely on the exit code — an exit code is what the defect made unfalsifiable.

The three base-ref situations from the card's regression fixture:

| base-ref situation      | expected scanned diff        | expected exit |
|-------------------------|------------------------------|---------------|
| `origin/HEAD` set       | full `base...HEAD`           | per gates     |
| `origin/HEAD` unset     | full `base...HEAD` via chain | per gates     |
| not a git repository    | none — hard failure          | 2             |
"""

from __future__ import annotations

import json
import subprocess
from pathlib import Path

import pytest

from hermes_pipeline.cli import main


def _git(repo: Path, *args: str) -> subprocess.CompletedProcess:
    return subprocess.run(
        ["git", *args], cwd=repo, capture_output=True, text=True, check=False
    )


@pytest.fixture
def feature_repo(tmp_path):
    """A repo whose feature branch has 3 commits over a `main` base.

    The g0 violation lands in the FIRST feature commit, so a HEAD~1-based
    scan misses it entirely and a base...HEAD scan catches it. That asymmetry
    is what makes these tests able to detect a reverted fallback.
    """
    repo = tmp_path / "repo"
    repo.mkdir()
    _git(repo, "init", "-q", "-b", "main")
    _git(repo, "config", "user.name", "t")
    _git(repo, "config", "user.email", "t@example.com")
    _git(repo, "remote", "add", "origin", "https://github.com/acme/widgets.git")
    (repo / "a.txt").write_text("base\n")
    _git(repo, "add", "-A")
    _git(repo, "commit", "-q", "-m", "base")
    _git(repo, "update-ref", "refs/remotes/origin/main", "HEAD")

    _git(repo, "checkout", "-q", "-b", "feature")
    (repo / "src").mkdir()
    # The violation this fixture exists to detect, planted in the FIRST feature
    # commit: a HEAD~1 scan never sees it, a base...HEAD scan does. An
    # `empty-body` stub, not a todo-token: that rule carries an allow-pragma
    # (`g0:allow:<token> <ref>`, verified to genuinely suppress), and a
    # fixture whose violation is exempted cannot prove the ladder scanned
    # anything.
    (repo / "src" / "x.py").write_text(
        "def handler():\n    pass\n"
    )
    _git(repo, "add", "-A")
    _git(repo, "commit", "-q", "-m", "c1 violation")
    for i in (2, 3):
        (repo / "a.txt").write_text(f"base\nc{i}\n")
        _git(repo, "commit", "-qam", f"c{i}")
    return repo


def _base_commit(repo: Path, receipt: dict) -> str:
    """The commit the receipt's base actually resolved to.

    The ref NAME is not the property under test: `main` and `origin/main` are
    different names for the same branch in one clone and different branches in
    another. What must be stable is the base commit the gates scanned against.
    """
    return _git(repo, "rev-parse", f"{receipt['base']}^{{commit}}").stdout.strip()


def _receipt(repo: Path) -> dict:
    data = json.loads((repo / ".hermes" / "artifacts" / "last-check.json").read_text())
    assert "diff" in data, f"artifact carries no diff receipt: {sorted(data)}"
    return data["diff"]


class TestBaseResolutionScansFullDiff:
    """AC1: origin/HEAD unset still scans the FULL base...HEAD diff."""

    def test_origin_head_unset_still_scans_full_diff(self, feature_repo, capsys):
        # NOTE: --no-deref. Plain `update-ref -d` on a symbolic ref deletes
        # the target it points at, not the symref itself, so the ref appears
        # to survive — the card's own repro command is wrong here.
        _git(feature_repo, "update-ref", "--no-deref", "-d",
             "refs/remotes/origin/HEAD")
        assert _git(feature_repo, "symbolic-ref", "--short",
                    "refs/remotes/origin/HEAD").returncode != 0

        code = main(["check", "--repo", str(feature_repo)])
        out = capsys.readouterr().out

        assert code == 1, "the g0 violation is in the first feature commit"
        assert "GATE:g0:empty-body" in out
        receipt = _receipt(feature_repo)
        # The full diff names the file added in commit 1. Asserted on the
        # receipt's file list, not the command string: the command names the
        # RANGE it scanned, and a HEAD~1 scan would carry a different range
        # and a different file list.
        assert "src/x.py" in receipt["files"]
        assert receipt["base"]
        assert _base_commit(feature_repo, receipt) == _git(
            feature_repo, "rev-parse", "refs/remotes/origin/main^{commit}"
        ).stdout.strip()
        assert receipt["source"] == "git"
        assert receipt["added_lines"] > 0

    def test_origin_head_unset_scans_the_same_bytes_as_origin_head_set(
        self, feature_repo, capsys
    ):
        """The strongest form of the AC1 claim: the scanned diff is identical
        whether or not origin/HEAD exists. A fallback would shrink it.

        Asserted on the resolved COMMIT, not the ref string: `main` and
        `origin/main` are different refs that can name different commits, so
        the ref the chain happens to print is not the property under test —
        which base commit was scanned is.
        """
        _git(feature_repo, "symbolic-ref", "refs/remotes/origin/HEAD",
             "refs/heads/main")
        main(["check", "--repo", str(feature_repo)])
        capsys.readouterr()
        with_head = _receipt(feature_repo)

        _git(feature_repo, "update-ref", "--no-deref", "-d",
             "refs/remotes/origin/HEAD")
        main(["check", "--repo", str(feature_repo)])
        capsys.readouterr()
        without_head = _receipt(feature_repo)

        def commit(receipt):
            return _git(feature_repo, "rev-parse",
                       f"{receipt['base']}^{{commit}}").stdout.strip()

        assert commit(with_head) == commit(without_head), (
            "the two runs must scan the same base commit")
        assert with_head["files"] == without_head["files"]
        assert with_head["added_lines"] == without_head["added_lines"]
        # and the fallback's range really would have been a different commit
        assert not without_head["command"].endswith("HEAD~1...HEAD")

    def test_origin_head_set_scans_same_full_diff(self, feature_repo, capsys):
        _git(feature_repo, "symbolic-ref", "refs/remotes/origin/HEAD",
             "refs/heads/main")
        code = main(["check", "--repo", str(feature_repo)])
        capsys.readouterr()
        assert code == 1
        receipt = _receipt(feature_repo)
        assert receipt["source"] == "git"
        assert "src/x.py" in receipt["files"]

    def test_explicit_base_flag_wins_over_every_other_source(self, feature_repo):
        _git(feature_repo, "update-ref", "--no-deref", "-d",
             "refs/remotes/origin/HEAD")
        _git(feature_repo, "branch", "release", "main")
        code = main(["check", "--repo", str(feature_repo), "--base", "release"])
        assert code == 1
        receipt = _receipt(feature_repo)
        assert receipt["base"] == "release"
        assert receipt["resolved_via"] == "--base flag"

    def test_manifest_base_used_when_git_offers_nothing(self, feature_repo):
        d = feature_repo / ".hermes"
        d.mkdir()
        (d / "pipeline.yaml").write_text("version: 1\nbase: main\n")
        _git(feature_repo, "update-ref", "--no-deref", "-d",
             "refs/remotes/origin/HEAD")
        _git(feature_repo, "remote", "rm", "origin")
        code = main(["check", "--repo", str(feature_repo)])
        assert code == 1
        receipt = _receipt(feature_repo)
        assert receipt["base"] == "main"
        assert receipt["resolved_via"] == ".hermes/pipeline.yaml base:"

    def test_manifest_base_is_validated(self, feature_repo, capsys):
        """A non-string `base:` is a config error, not a silently ignored key."""
        d = feature_repo / ".hermes"
        d.mkdir()
        (d / "pipeline.yaml").write_text("version: 1\nbase: 42\n")
        code = main(["check", "--repo", str(feature_repo)])
        assert code == 2
        assert "base" in capsys.readouterr().out + capsys.readouterr().err

    def test_manifest_base_that_does_not_exist_falls_through(self, feature_repo):
        """A stale `base:` is skipped, not used — the chain continues."""
        d = feature_repo / ".hermes"
        d.mkdir()
        (d / "pipeline.yaml").write_text("version: 1\nbase: no-such-branch\n")
        code = main(["check", "--repo", str(feature_repo)])
        assert code == 1
        receipt = _receipt(feature_repo)
        assert receipt["resolved_via"] != ".hermes/pipeline.yaml base:"


class TestNoHeadOneFallback:
    """AC2: no resolvable base fails loudly. There is no HEAD~1 fallback."""

    def test_verdict_does_not_depend_on_local_origin_head_state(
        self, feature_repo, capsys, monkeypatch
    ):
        """The same commit gets the same verdict with and without origin/HEAD.

        @qa-judge's Blocker 2, made into a test. The measurement on PR #15:
        with a violation planted two commits back and an unrelated commit on
        top, `HEAD~1...HEAD` saw 6 lines and `origin/main...HEAD` saw 2639 —
        so the same tree, with the same violation, FAILed on one machine and
        PASSed on the next, decided entirely by whether the local clone
        happened to have `refs/remotes/origin/HEAD`.

        The global config is neutralized as well, because that step can answer
        "main" on a dev box and is absent on a CI runner. Without that, this
        test passes on the workstation for the wrong reason and fails on the
        runner for the right one — a test that needs a workstation quirk to
        pass is a test that fails on the wrong box.

        The assertion is on the SCANNED DIFF, not on the exit code: the defect
        reported a passing ladder over six lines, and an exit-code assertion
        is exactly what it satisfied.
        """
        # The violation lives in the FIRST feature commit; two more follow.
        # A fallback to HEAD~1 scans only the last commit and misses it.
        assert len(_git(feature_repo, "log", "--oneline").stdout.splitlines()) == 4

        # The literals below are git ref NAMES, not credentials: to an
        # entropy regex a 22-char ref is indistinguishable from a token, so
        # the rule flags them. The pragma rides on the SAME line as the
        # literal, which is the line the gate reports — a pragma on the line
        # above does not count, and the rule, threshold and scanned diff are
        # all unchanged.
        _git(feature_repo, "symbolic-ref",
             "refs/remotes/origin/HEAD",  # g0:allow:secrets t_cf1786ad - a ref name
             "refs/heads/main")
        monkeypatch.setenv("GIT_CONFIG_GLOBAL", "/dev/null")
        monkeypatch.setenv("GIT_CONFIG_SYSTEM", "/dev/null")
        with_head = main(["check", "--repo", str(feature_repo)])
        with_out = capsys.readouterr().out
        with_receipt = _receipt(feature_repo)

        _git(feature_repo, "update-ref", "--no-deref", "-d",
             "refs/remotes/origin/HEAD")  # g0:allow:secrets t_cf1786ad - a ref name
        assert _git(feature_repo, "symbolic-ref", "--short",
                    "refs/remotes/origin/HEAD").returncode != 0  # g0:allow:secrets t_cf1786ad - a ref name
        without_head = main(["check", "--repo", str(feature_repo)])
        without_out = capsys.readouterr().out
        without_receipt = _receipt(feature_repo)

        for out, receipt, shape in (
            (with_out, with_receipt, "origin/HEAD present"),
            (without_out, without_receipt, "origin/HEAD deleted"),
        ):
            # Both shapes must see the WHOLE diff, verdict included. A
            # fallback that scans only HEAD~1 reports PASS here.
            assert with_head == without_head == 1, (
                f"{shape}: the planted violation must be reported either way")
            assert "GATE:g0:empty-body" in out, (
                f"{shape}: the gate did not scan the first feature commit")
            assert receipt["state"] == "SCANNED", f"{shape}: {receipt['state']!r}"
            assert "src/x.py" in receipt["files"], (
                f"{shape}: a full scan names the file added in commit 1")
            assert receipt["base"], f"{shape}: no base was resolved"
            assert not receipt["command"].endswith("HEAD~1...HEAD"), (
                f"{shape}: fell back to HEAD~1 — the exact Blocker 2 defect")

        # And the two runs scanned the same base COMMIT, not merely a
        # same-shaped receipt: the ref NAME differs between the two chain
        # steps, so the commit is the property that must be stable.
        def base_commit(receipt):
            return _git(feature_repo, "rev-parse",
                        f"{receipt['base']}^{{commit}}").stdout.strip()

        assert base_commit(with_receipt) == base_commit(without_receipt)
        assert with_receipt["files"] == without_receipt["files"]
        assert with_receipt["added_lines"] == without_receipt["added_lines"]
        # The two shapes resolve via different chain steps. Named, so a future
        # change that collapses them is visible here rather than silent.
        assert with_receipt["resolved_via"] == "origin/HEAD"
        assert with_receipt["resolved_via"] != without_receipt["resolved_via"], (
            f"deleting origin/HEAD must change HOW the base resolved "
            f"({without_receipt['resolved_via']!r}) — if it does not, the "
            "fixture is not exercising the path it claims to")

    def test_no_base_at_all_fails_loudly_and_names_what_it_tried(
        self, tmp_path, capsys, monkeypatch
    ):
        repo = tmp_path / "lonely"
        repo.mkdir()
        _git(repo, "init", "-q", "-b", "main")
        _git(repo, "config", "user.name", "t")
        _git(repo, "config", "user.email", "t@example.com")
        (repo / "a.txt").write_text("x\n")
        _git(repo, "add", "-A")
        _git(repo, "commit", "-q", "-m", "only")
        _git(repo, "checkout", "-q", "-b", "feature")
        (repo / "a.txt").write_text("x\ny\n")
        _git(repo, "commit", "-qam", "work")
        _git(repo, "remote", "rm", "origin")
        # `init.defaultBranch` is workstation/global config, so on a dev box
        # the last chain step answers "main" and the run is legitimately
        # correct. The failure path is the CI-runner shape, where no user
        # config exists. Neutralized here so the path is genuinely exercised
        # instead of being unreachably green on a configured workstation.
        monkeypatch.setenv("GIT_CONFIG_GLOBAL", "/dev/null")
        monkeypatch.setenv("GIT_CONFIG_SYSTEM", "/dev/null")

        code = main(["check", "--repo", str(repo)])
        err = capsys.readouterr().err

        assert code == 2, "an unresolvable base must not exit 0"
        assert "could not resolve a base" in err
        for step in ("--base flag", "pipeline.yaml base:", "origin/HEAD",
                     "git remote show origin", "init.defaultBranch"):
            assert step in err, f"resolution trail omits {step!r}"
        # It must not have fallen back to HEAD~1. The message explains the
        # refusal, so the assertion is on what was SCANNED, not on the prose.
        assert "--diff-source HEAD~1" not in err

    def test_failing_resolution_writes_an_error_receipt(self, tmp_path, capsys,
                                                         monkeypatch):
        repo = tmp_path / "lonely2"
        repo.mkdir()
        _git(repo, "init", "-q", "-b", "main")
        _git(repo, "config", "user.name", "t")
        _git(repo, "config", "user.email", "t@example.com")
        (repo / "a.txt").write_text("x\n")
        _git(repo, "add", "-A")
        _git(repo, "commit", "-q", "-m", "only")
        _git(repo, "checkout", "-q", "-b", "feature")
        (repo / "a.txt").write_text("x\ny\n")
        _git(repo, "commit", "-qam", "work")
        monkeypatch.setenv("GIT_CONFIG_GLOBAL", "/dev/null")
        monkeypatch.setenv("GIT_CONFIG_SYSTEM", "/dev/null")

        main(["check", "--repo", str(repo)])
        artifact = json.loads(
            (repo / ".hermes" / "artifacts" / "last-check.json").read_text()
        )
        assert artifact["exit_code"] == 2
        assert artifact["gates"] == [], "no gate may claim a verdict"
        assert artifact["diff"]["state"] == "ERROR"
        assert "could not resolve a base" in artifact["diff"]["error"]

    def test_global_default_branch_alone_resolves_and_is_named(
        self, feature_repo, capsys, monkeypatch
    ):
        """The last chain step is a real answer, not a silent guess: when
        init.defaultBranch is the only thing that resolves, the receipt says so.

        `init.defaultBranch` is set on the REPO, and the workstation's global
        config is neutralized, so this test asks the same question on a dev box
        and on a CI runner. Left to global config it passed here and failed in
        CI (KeyError: 'resolved_via') — the chain ran out, the run became a
        hard failure, and the receipt carried no resolution at all. A test that
        needs a workstation quirk to pass is a test that fails on the right box.
        """
        _git(feature_repo, "update-ref", "--no-deref", "-d",
             "refs/remotes/origin/HEAD")
        _git(feature_repo, "remote", "rm", "origin")
        _git(feature_repo, "config", "init.defaultBranch", "main")
        monkeypatch.setenv("GIT_CONFIG_GLOBAL", "/dev/null")
        monkeypatch.setenv("GIT_CONFIG_SYSTEM", "/dev/null")
        main(["check", "--repo", str(feature_repo)])
        receipt = _receipt(feature_repo)
        assert "init.defaultBranch" in receipt["resolved_via"]
        assert receipt["base"] == "main"

    def test_sideways_remote_branch_is_never_chosen_as_the_base(
        self, feature_repo, capsys, monkeypatch
    ):
        """A remote branch that is NOT an ancestor of HEAD must never become
        the diff base.

        Found by running AC2's own evidence: with origin/HEAD removed and the
        global config neutralized, the last chain step enumerated
        refs/remotes, took the first name ALPHABETICALLY, and resolved to
        `origin/fix/ci-push-trigger` — an unrelated open PR branch. That is a
        sideways merge-base, so `git diff side...HEAD` reports the two
        branches' combined divergence and the gates scan files belonging to
        other people's PRs.

        The card's own principle applies: a base that is silently wrong is
        worse than no base, because the receipt names it and reads as
        verified. Measured on this repo at head a888299: 18 remote branches,
        17 of them sideways, and the only ancestor is the branch's own ref —
        `origin/main` is one of the 17 (rc=1 from `merge-base --is-ancestor`).
        """
        _git(feature_repo, "update-ref", "--no-deref", "-d",
             "refs/remotes/origin/HEAD")
        # A genuinely sideways branch: a commit off main that is NOT in
        # HEAD's history. It touches `other.txt`, which the feature branch
        # never touches, so its presence in the scanned diff is proof that
        # the base was sideways. It sorts BEFORE main, so alphabetical
        # selection picks it.
        head_before = _git(feature_repo, "rev-parse", "HEAD").stdout.strip()
        _git(feature_repo, "checkout", "-q", "-b", "sideways", "main")
        (feature_repo / "other.txt").write_text("someone else's work\n")
        _git(feature_repo, "add", "-A")
        _git(feature_repo, "commit", "-q", "-m", "unrelated work")
        sideways = _git(feature_repo, "rev-parse", "HEAD").stdout.strip()
        _git(feature_repo, "checkout", "-q", "-f", head_before)
        assert _git(
            feature_repo, "merge-base", "--is-ancestor", sideways, "HEAD"
        ).returncode != 0, "fixture must be genuinely sideways"
        _git(feature_repo, "update-ref", "refs/remotes/origin/aaa-other", sideways)
        _git(feature_repo, "update-ref", "refs/remotes/origin/zzz-other",
             "refs/remotes/origin/main")
        monkeypatch.setenv("GIT_CONFIG_GLOBAL", "/dev/null")
        monkeypatch.setenv("GIT_CONFIG_SYSTEM", "/dev/null")

        main(["check", "--repo", str(feature_repo)])
        receipt = _receipt(feature_repo)
        main_commit = _git(
            feature_repo, "rev-parse", "refs/remotes/origin/main^{commit}"
        ).stdout.strip()

        assert _git(
            feature_repo, "merge-base", "--is-ancestor", receipt["base"], "HEAD"
        ).returncode == 0, (
            f"base {receipt['base']!r} is not an ancestor of HEAD — a sideways "
            "base scans the divergence between two branches, not this PR"
        )
        assert _base_commit(feature_repo, receipt) == main_commit, (
            f"expected the main base {main_commit[:8]}, got "
            f"{receipt['base']!r}"
        )
        assert "other.txt" not in receipt["files"], (
            "a sideways branch's file reached the scanned diff, so the base "
            f"was wrong: {receipt['base']!r} -> {receipt['files']}"
        )

    def test_branchs_own_remote_ref_is_never_chosen_as_the_base(
        self, tmp_path, capsys, monkeypatch
    ):
        """The branch's OWN remote-tracking ref must never become the base.

        This is the real topology, and it is the one a `--single-branch` clone
        produces. Measured on the real single-branch clone of this repo
        (GIT_CONFIG_GLOBAL=/dev/null, head a888299): the ONLY ref under
        refs/remotes is the branch's own, it IS a genuine ancestor of HEAD
        (`git merge-base --is-ancestor` -> rc=0), and
        `git rev-list --count origin/<branch>...HEAD` is **0** — nearer than any
        base can be. It therefore won the last chain step every time, and
        `git diff <self>...HEAD` is empty by construction, so a 13-file /
        1714-line diff scanned as `0 file(s)` and the ladder reported exit 0
        with no gate having run.

        Here a real base IS available alongside the self-ref, so the
        resolution has a correct answer to find — and finding the self-ref
        instead would silently scan nothing.
        """
        repo = tmp_path / "single_branch_clone"
        repo.mkdir()
        _git(repo, "init", "-q", "-b", "main")
        _git(repo, "config", "user.name", "t")
        _git(repo, "config", "user.email", "t@example.com")
        _git(repo, "remote", "add", "origin", "https://github.com/acme/w.git")
        (repo / "a.txt").write_text("base\n")
        _git(repo, "add", "-A")
        _git(repo, "commit", "-q", "-m", "base")
        main_commit = _git(repo, "rev-parse", "HEAD").stdout.strip()
        _git(repo, "update-ref", "refs/remotes/origin/main", main_commit)
        _git(repo, "checkout", "-q", "-b", "feature")
        src = repo / "src"
        src.mkdir()
        # The violation lands in the FIRST feature commit, so a HEAD~1-style
        # scan cannot see it: a gate reporting PASS here scanned nothing.
        (src / "x.py").write_text("def handler():\n    pass\n")
        _git(repo, "add", "-A")
        _git(repo, "commit", "-q", "-m", "c1 violation")

        # A `--single-branch` clone has no origin/HEAD, and the branch's OWN
        # remote-tracking ref sits at distance 0 beside the real base.
        _git(repo, "update-ref", "refs/remotes/origin/feature", "HEAD")
        # A genuinely sideways ref, so the ancestry guard has something to
        # reject: a commit off main that is NOT in the feature's history.
        _git(repo, "checkout", "-q", "-b", "elsewhere", "main")
        (repo / "other.txt").write_text("someone else's work\n")
        _git(repo, "add", "-A")
        _git(repo, "commit", "-q", "-m", "unrelated work")
        sideways = _git(repo, "rev-parse", "HEAD").stdout.strip()
        _git(repo, "update-ref", "refs/remotes/origin/aaa-sideways", sideways)
        head_before = _git(repo, "rev-parse", "feature").stdout.strip()
        _git(repo, "checkout", "-q", "-f", head_before)

        # The fixture must actually reproduce the defect's preconditions:
        # the self-ref is a real ancestor, and it is nearer than the base.
        assert _git(repo, "symbolic-ref", "refs/remotes/origin/HEAD").returncode != 0
        assert _git(repo, "rev-list", "--count",
                    "origin/feature...HEAD").stdout.strip() == "0"
        assert _git(repo, "merge-base", "--is-ancestor",
                    "origin/feature", "HEAD").returncode == 0
        assert _git(repo, "merge-base", "--is-ancestor",
                    sideways, "HEAD").returncode != 0, "must be genuinely sideways"
        assert _git(repo, "rev-list", "--count",
                    "origin/main...HEAD").stdout.strip() == "1", (
            "the real base must be the nearest eligible candidate, so the only "
            "thing that can beat it is the distance-0 self-ref"
        )

        monkeypatch.setenv("GIT_CONFIG_GLOBAL", "/dev/null")
        monkeypatch.setenv("GIT_CONFIG_SYSTEM", "/dev/null")

        code = main(["check", "--repo", str(repo)])
        out = capsys.readouterr().out
        receipt = _receipt(repo)

        # A base at distance 0 means the base IS the tip: `git diff base...HEAD`
        # is empty by construction, so every gate would scan nothing.
        assert receipt["base"] != "origin/feature", (
            "the branch's own remote ref became the base — the diff is then "
            "empty by construction, so the ladder scans nothing and reports "
            "exit 0. A merge-base of HEAD with HEAD is the tell that the base "
            f"is the tip: {receipt}"
        )
        assert _git(repo, "rev-list", "--count",
                    f"{receipt['base']}...HEAD").stdout.strip() != "0", (
            "the resolved base is at distance 0 from HEAD, so no diff exists "
            f"against it: {receipt['base']!r}"
        )
        # And the run must have been a real scan, not a silent EMPTY.
        assert receipt["state"] == "SCANNED"
        assert "src/x.py" in receipt["files"]
        assert "other.txt" not in receipt["files"]
        assert "GATE:g0:empty-body" in out
        assert code == 1, "the g0 violation is in the diff and must be reported"

    def test_only_own_ref_present_fails_loudly_instead_of_scanning_nothing(
        self, tmp_path, capsys, monkeypatch
    ):
        """The strict single-branch clone: the self-ref is the ONLY ref.

        This is the exact shape @planner reproduced — `git clone
        --single-branch -b <branch>` leaves precisely one ref under
        refs/remotes, and it is the branch's own. Once that ref is excluded,
        there is genuinely no base in the repository, so the only correct
        outcomes are a hard failure or a real diff. Reporting EMPTY and exiting
        0 is the defect: it is the answer that reads as verified and scanned
        nothing.

        Pinned separately from the test above because the two shapes demand
        opposite verdicts, and a fixture that only models one of them cannot
        tell them apart.
        """
        repo = tmp_path / "only_self_ref"
        repo.mkdir()
        _git(repo, "init", "-q", "-b", "main")
        _git(repo, "config", "user.name", "t")
        _git(repo, "config", "user.email", "t@example.com")
        (repo / "a.txt").write_text("base\n")
        _git(repo, "add", "-A")
        _git(repo, "commit", "-q", "-m", "base")
        _git(repo, "checkout", "-q", "-b", "feature")
        src = repo / "src"
        src.mkdir()
        (src / "x.py").write_text("def handler():\n    pass\n")
        _git(repo, "add", "-A")
        _git(repo, "commit", "-q", "-m", "c1 violation")
        _git(repo, "update-ref", "refs/remotes/origin/feature", "HEAD")

        # Exactly one ref under refs/remotes, and it is the branch's own.
        assert _git(repo, "for-each-ref", "--format=%(refname:short)",
                    "refs/remotes").stdout.split() == ["origin/feature"]

        monkeypatch.setenv("GIT_CONFIG_GLOBAL", "/dev/null")
        monkeypatch.setenv("GIT_CONFIG_SYSTEM", "/dev/null")

        code = main(["check", "--repo", str(repo)])
        out = capsys.readouterr().out
        receipt = _receipt(repo)

        assert code == 2, (
            "with no base resolvable the ladder must fail loudly, not exit 0 "
            f"having scanned nothing (state={receipt['state']!r}, "
            f"base={receipt['base']!r})"
        )
        assert receipt["state"] == "ERROR"
        assert receipt["base"] != "origin/feature"
        # No gate may have claimed a verdict from an unscanned diff.
        assert "PASS" not in out
        assert "GATE:" not in out

    def test_distance_zero_is_not_a_base(self, tmp_path):
        """Distance 0 is rejected by the step itself, not only by a caller.

        A merge-base of HEAD with HEAD is the tell that the base IS the tip.
        Such a ref is a real ancestor and would win any distance ranking, so
        the rejection has to live in `_nearest_ancestor` — otherwise it is one
        omitted argument away from regressing silently, which is how this
        defect shipped.
        """
        from hermes_pipeline import diffsource

        repo = tmp_path / "selfonly"
        repo.mkdir()
        _git(repo, "init", "-q", "-b", "main")
        _git(repo, "config", "user.name", "t")
        _git(repo, "config", "user.email", "t@example.com")
        (repo / "a.txt").write_text("x\n")
        _git(repo, "add", "-A")
        _git(repo, "commit", "-q", "-m", "base")
        _git(repo, "update-ref", "refs/remotes/origin/feature", "HEAD")

        # The self-ref is the only candidate and it is at distance 0, so the
        # step must decline rather than hand back a base that scans nothing.
        assert diffsource._nearest_ancestor(repo) is None
        assert diffsource._nearest_ancestor(
            repo, exclude={"origin/feature"}) is None

        # A genuine ancestor with a real diff behind it is still accepted. The
        # self-ref is deleted so that `origin/main` is the only candidate —
        # otherwise `origin/feature` legitimately becomes the *nearest*
        # ancestor once this commit lands, and asserting `origin/main` would be
        # asserting that the function ignores a closer real base.
        _git(repo, "update-ref", "-d", "refs/remotes/origin/feature")
        _git(repo, "update-ref", "refs/remotes/origin/main", "HEAD")
        _git(repo, "checkout", "-q", "-b", "work")
        (repo / "b.txt").write_text("y\n")
        _git(repo, "add", "-A")
        _git(repo, "commit", "-q", "-m", "work")
        resolved = diffsource._nearest_ancestor(repo)
        assert resolved == "origin/main", (
            "a genuine ancestor at distance > 0 is still the right answer, "
            f"got {resolved!r}"
        )
        assert _git(repo, "rev-list", "--count",
                    f"{resolved}...HEAD").stdout.strip() == "1"

    def test_pushed_work_behind_unpushed_commits_is_still_scanned(
        self, tmp_path, capsys, monkeypatch
    ):
        """The self-ref at distance > 0: the call-site exclude is load-bearing.

        Every other fixture in this file plants the branch's own
        remote-tracking ref AT HEAD, where the step's distance-0 guard already
        refuses it. That is why a mutation run over 24 generated topologies
        measured the call-site `exclude` as "decisive in 0 of them": none of
        those topologies could separate the two guards. This one can.

        The topology is a developer with unpushed local commits.
        `origin/feature` records the last PUSHED state, so it sits at distance
        > 0 — a genuine ancestor, and one the distance-0 guard never inspects.
        Measured by `uv run python tools/probe_unpushed_cli.py`, which runs
        this exact topology end to end through the CLI and prints both
        variants: `origin/feature` distance 1, `origin/main` distance 2, both
        `merge-base --is-ancestor` rc=0, and the base resolves to
        `origin/main` with the exclude and `origin/feature` without it.
        Nothing here quotes a figure the probe does not print, so a change to
        either side shows up as a failing number rather than a stale comment.

        So the two guards cover different failures and neither is redundant:

        * the **distance-0 rejection** is what saves a `--single-branch`
          clone, where the self-ref is the only ancestor ref present;
        * the **call-site exclude** is what stops a real base from losing to
          the branch's own last-pushed ref, silently under-scanning the
          already-pushed part of the diff.

        The assertion is the scanned diff, not the ref name: a committed,
        pushed g0 violation must be reported. With the exclude removed the
        base becomes `origin/feature`, the pushed file drops out of the scan
        entirely, and the real violation turns into `PASS` with exit 0 — the
        receipt still naming a base and still reading as verified.
        """
        repo = tmp_path / "unpushed"
        repo.mkdir()
        _git(repo, "init", "-q", "-b", "main")
        _git(repo, "config", "user.name", "t")
        _git(repo, "config", "user.email", "t@example.com")
        (repo / "a.txt").write_text("base\n")
        _git(repo, "add", "-A")
        _git(repo, "commit", "-q", "-m", "base")
        main_commit = _git(repo, "rev-parse", "HEAD").stdout.strip()
        _git(repo, "update-ref", "refs/remotes/origin/main", main_commit)

        _git(repo, "checkout", "-q", "-b", "feature")
        src = repo / "src"
        src.mkdir()
        # The violation lands in a commit that gets PUSHED, so it is inside
        # the region only a real base can see.
        (src / "handler.py").write_text("def handler():\n    pass\n")
        (repo / "pushed.txt").write_text("committed and pushed\n")
        _git(repo, "add", "-A")
        _git(repo, "commit", "-q", "-m", "pushed: violation")

        # The self-ref now records the last PUSHED state...
        _git(repo, "update-ref", "refs/remotes/origin/feature", "HEAD")
        # ...and this commit is never pushed. That gap is the whole topology.
        (src / "local_only.py").write_text("VALUE = 1\n")
        _git(repo, "add", "-A")
        _git(repo, "commit", "-q", "-m", "local, not pushed")

        # The fixture must actually express the topology, or the assertions
        # below would pass for the wrong reason.
        assert _git(repo, "rev-list", "--count",
                    "origin/feature...HEAD").stdout.strip() == "1", (
            "the self-ref must be at distance > 0 — at distance 0 the step's "
            "own guard rejects it and the call-site exclude is untestable here"
        )
        assert _git(repo, "merge-base", "--is-ancestor",
                    "origin/feature", "HEAD").returncode == 0
        assert _git(repo, "merge-base", "--is-ancestor",
                    "origin/main", "HEAD").returncode == 0
        assert _git(repo, "rev-list", "--count",
                    "origin/main...HEAD").stdout.strip() == "2"
        assert _git(repo, "symbolic-ref", "refs/remotes/origin/HEAD").returncode != 0

        monkeypatch.setenv("GIT_CONFIG_GLOBAL", "/dev/null")
        monkeypatch.setenv("GIT_CONFIG_SYSTEM", "/dev/null")

        code = main(["check", "--repo", str(repo)])
        out = capsys.readouterr().out
        receipt = _receipt(repo)

        # The self-ref is a genuine ancestor here, so only the call-site
        # exclude stands between it and the base.
        assert receipt["base"] != "origin/feature", (
            "the branch's own remote ref became the base — it is a genuine "
            "ancestor at distance 1, so the distance-0 guard cannot reject it "
            "and only the call-site exclude can. The already-pushed part of "
            f"the diff is then never scanned: {receipt}"
        )
        assert _base_commit(repo, receipt) == main_commit
        # The pushed file is the one a `origin/feature` base would drop.
        assert "pushed.txt" in receipt["files"], (
            "a committed, pushed file fell outside the scanned diff — the base "
            f"is too near: {receipt['base']!r} -> {receipt['files']}"
        )
        assert "src/handler.py" in receipt["files"]
        assert receipt["state"] == "SCANNED"
        # A real violation inside the diff must be reported, not passed over.
        assert "GATE:g0:empty-body" in out
        assert "PASS: g0-laziness" not in out
        assert code == 1

    def test_distance_zero_guard_covers_the_single_branch_clone(
        self, tmp_path, monkeypatch
    ):
        """The distance-0 guard is the load-bearing one where the self-ref is
        the only ancestor ref — the `--single-branch` clone shape.

        This is the other half of the pairing, asserted separately because the
        two guards cover different topologies and a fixture that models only
        one of them cannot tell which one is doing the work. Here the exclude
        is deliberately NOT passed: the self-ref is refused on distance alone,
        so the rejection has to live in the step, one omitted argument away
        from regressing silently.
        """
        from hermes_pipeline import diffsource

        repo = tmp_path / "single_branch"
        repo.mkdir()
        _git(repo, "init", "-q", "-b", "main")
        _git(repo, "config", "user.name", "t")
        _git(repo, "config", "user.email", "t@example.com")
        (repo / "a.txt").write_text("base\n")
        _git(repo, "add", "-A")
        _git(repo, "commit", "-q", "-m", "base")
        _git(repo, "checkout", "-q", "-b", "feature")
        (repo / "src").mkdir()
        (repo / "src" / "x.py").write_text("def handler():\n    pass\n")
        _git(repo, "add", "-A")
        _git(repo, "commit", "-q", "-m", "c1 violation")
        # The `--single-branch` shape: one ref under refs/remotes, and it is
        # the branch's own, sitting at distance 0.
        _git(repo, "update-ref", "refs/remotes/origin/feature", "HEAD")
        assert _git(repo, "for-each-ref", "--format=%(refname:short)",
                    "refs/remotes").stdout.split() == ["origin/feature"]
        assert _git(repo, "rev-list", "--count",
                    "origin/feature...HEAD").stdout.strip() == "0"

        monkeypatch.setenv("GIT_CONFIG_GLOBAL", "/dev/null")
        monkeypatch.setenv("GIT_CONFIG_SYSTEM", "/dev/null")

        assert diffsource._nearest_ancestor(repo) is None, (
            "the step no longer refuses the self-ref on distance alone, so the "
            "distance-0 guard is gone and only the call-site exclude remains — "
            "in a --single-branch clone there is no other candidate to lose to"
        )

    def test_each_guard_covers_a_topology_the_other_does_not(self, tmp_path):
        """Neither guard is redundant; each is decisive in a case the other
        cannot reach.

        Two fixtures, two answers, and the point of the pair is that they
        DISAGREE. If both guards were redundant, both fixtures would resolve
        the same way with and without the exclude; the measurement below is
        the one that separates them.

        * distance 0 (single-branch clone): the step's own guard refuses the
          self-ref, so the exclude changes nothing.
        * distance 1 (unpushed commits): the self-ref is a genuine ancestor
          the step's own guard never inspects, so ONLY the exclude refuses it.
        """
        from hermes_pipeline import diffsource

        # --- Case 1: distance 0. Both paths decline. ---
        at_tip = tmp_path / "at_tip"
        at_tip.mkdir()
        _git(at_tip, "init", "-q", "-b", "main")
        _git(at_tip, "config", "user.name", "t")
        _git(at_tip, "config", "user.email", "t@example.com")
        (at_tip / "a.txt").write_text("base\n")
        _git(at_tip, "add", "-A")
        _git(at_tip, "commit", "-q", "-m", "base")
        _git(at_tip, "update-ref", "refs/remotes/origin/feature", "HEAD")
        assert diffsource._nearest_ancestor(at_tip) is None
        assert diffsource._nearest_ancestor(
            at_tip, exclude=diffsource._self_refs(at_tip)) is None

        # --- Case 2: distance 1, with a real base present. The answers
        # diverge, and the divergence is the claim. ---
        behind = tmp_path / "behind"
        behind.mkdir()
        _git(behind, "init", "-q", "-b", "main")
        _git(behind, "config", "user.name", "t")
        _git(behind, "config", "user.email", "t@example.com")
        (behind / "a.txt").write_text("base\n")
        _git(behind, "add", "-A")
        _git(behind, "commit", "-q", "-m", "base")
        _git(behind, "update-ref", "refs/remotes/origin/main", "HEAD")
        _git(behind, "checkout", "-q", "-b", "feature")
        (behind / "pushed.txt").write_text("pushed\n")
        _git(behind, "add", "-A")
        _git(behind, "commit", "-q", "-m", "pushed")
        _git(behind, "update-ref", "refs/remotes/origin/feature", "HEAD")
        (behind / "local.txt").write_text("local\n")
        _git(behind, "add", "-A")
        _git(behind, "commit", "-q", "-m", "local, not pushed")

        with_exclude = diffsource._nearest_ancestor(
            behind, exclude=diffsource._self_refs(behind))
        without_exclude = diffsource._nearest_ancestor(behind)

        assert with_exclude == "origin/main", (
            "with the self-ref excluded the nearest real ancestor must win; "
            f"got {with_exclude!r}"
        )
        assert without_exclude == "origin/feature", (
            "expected the self-ref to win WITHOUT the exclude — if this fails, "
            "the fixture no longer separates the two guards and the test above "
            f"is asserting nothing. Got {without_exclude!r}"
        )
        # And the consequence: the without-exclude base is strictly nearer, so
        # the diff it produces is a strict subset of the one we want scanned.
        behind_only = _git(
            behind, "diff", "--name-only", "origin/feature...HEAD").stdout.split()
        main_only = _git(
            behind, "diff", "--name-only", "origin/main...HEAD").stdout.split()
        assert set(behind_only) < set(main_only), (
            "the self-ref base must yield a strict subset of the real base's "
            f"diff, or nothing is being silently dropped: {behind_only} vs {main_only}"
        )

    def test_head_one_never_appears_as_a_scanned_source(self, feature_repo, capsys):
        _git(feature_repo, "update-ref", "--no-deref", "-d",
             "refs/remotes/origin/HEAD")
        main(["check", "--repo", str(feature_repo)])
        receipt = _receipt(feature_repo)
        assert "HEAD~1" not in receipt["command"]


class TestSingleCommitBranch:
    """AC3: a single-commit branch scans the correct diff and says which base."""

    def test_single_commit_branch_reports_resolved_base(self, tmp_path, capsys):
        repo = tmp_path / "solo"
        repo.mkdir()
        _git(repo, "init", "-q", "-b", "main")
        _git(repo, "config", "user.name", "t")
        _git(repo, "config", "user.email", "t@example.com")
        _git(repo, "remote", "add", "origin", "https://github.com/acme/widgets.git")
        (repo / "a.txt").write_text("base\n")
        _git(repo, "add", "-A")
        _git(repo, "commit", "-q", "-m", "base")
        _git(repo, "update-ref", "refs/remotes/origin/main", "HEAD")
        _git(repo, "symbolic-ref", "refs/remotes/origin/HEAD", "refs/heads/main")
        _git(repo, "checkout", "-q", "-b", "solo")
        (repo / "src").mkdir()
        (repo / "src" / "y.py").write_text("def handler():\n    pass\n")
        _git(repo, "add", "-A")
        _git(repo, "commit", "-q", "-m", "the only commit")

        code = main(["check", "--repo", str(repo)])
        out = capsys.readouterr().out

        assert code == 1
        assert "GATE:g0:empty-body" in out
        receipt = _receipt(repo)
        assert _base_commit(repo, receipt) == _git(
            repo, "rev-parse", "refs/remotes/origin/main^{commit}"
        ).stdout.strip()
        assert receipt["resolved_via"] == "origin/HEAD"
        assert receipt["added_lines"] > 0


class TestEmptyDiffIsADistinctState:
    """AC4: zero-content diff is EMPTY, never PASS."""

    def test_head_at_base_reports_empty_not_pass(self, tmp_path, capsys):
        repo = tmp_path / "atbase"
        repo.mkdir()
        _git(repo, "init", "-q", "-b", "main")
        _git(repo, "config", "user.name", "t")
        _git(repo, "config", "user.email", "t@example.com")
        _git(repo, "remote", "add", "origin", "https://github.com/acme/widgets.git")
        (repo / "a.txt").write_text("base\n")
        _git(repo, "add", "-A")
        _git(repo, "commit", "-q", "-m", "base")
        _git(repo, "update-ref", "refs/remotes/origin/main", "HEAD")
        _git(repo, "symbolic-ref", "refs/remotes/origin/HEAD", "refs/heads/main")

        code = main(["check", "--repo", str(repo)])
        out = capsys.readouterr().out

        assert "EMPTY" in out
        assert "no changes against" in out
        receipt = _receipt(repo)
        assert receipt["state"] == "EMPTY"
        assert receipt["state_reason"] == f"no changes against {receipt['base']}"
        assert "PASS: g0-laziness" not in out
        # EMPTY is a real, benign fact — not a violation.
        assert code == 0

    def test_empty_diff_still_records_the_receipt(self, tmp_path, capsys):
        repo = tmp_path / "atbase2"
        repo.mkdir()
        _git(repo, "init", "-q", "-b", "main")
        _git(repo, "config", "user.name", "t")
        _git(repo, "config", "user.email", "t@example.com")
        _git(repo, "remote", "add", "origin", "https://github.com/acme/widgets.git")
        (repo / "a.txt").write_text("base\n")
        _git(repo, "add", "-A")
        _git(repo, "commit", "-q", "-m", "base")
        _git(repo, "update-ref", "refs/remotes/origin/main", "HEAD")
        _git(repo, "symbolic-ref", "refs/remotes/origin/HEAD", "refs/heads/main")

        main(["check", "--repo", str(repo)])
        receipt = _receipt(repo)
        assert receipt["source"] == "git"
        assert receipt["command"].startswith("git diff")
        assert receipt["added_lines"] == 0

    def test_delete_only_diff_is_scanned_not_called_empty(self, tmp_path, capsys):
        """A diff that only DELETES lines is real work, not an empty scan.

        The g0 `comment-out` and test-deletion rules read REMOVED lines, so a
        diff with added_lines == 0 can still contain a violation. Defining
        EMPTY as "zero added lines" would report that violation as "nothing to
        scan" — reintroducing the unfalsifiable exit code this card exists to
        remove. EMPTY is therefore "the diff names no files at all".

        Asserted on the SCANNED DIFF, not the exit code: the removed stub body
        must reach the g0 scanner and produce its violation.
        """
        repo = tmp_path / "deletions"
        repo.mkdir()
        _git(repo, "init", "-q", "-b", "main")
        _git(repo, "config", "user.name", "t")
        _git(repo, "config", "user.email", "t@example.com")
        _git(repo, "remote", "add", "origin", "https://github.com/acme/widgets.git")
        src = repo / "src"
        src.mkdir()
        (src / "real.py").write_text("def kept():\n    return 1\n")
        (src / "stub.py").write_text("def handler():\n    pass\n")
        (src / "gone.py").write_text("def removed():\n    pass\n")
        _git(repo, "add", "-A")
        _git(repo, "commit", "-q", "-m", "base with two empty bodies")
        # The base is pinned to THIS commit and `main` never advances: the
        # deletion is committed on a branch off it, so the diff really is
        # delete-only. (Committing on main would move main to HEAD and make
        # the diff genuinely empty, which tests nothing.)
        base = _git(repo, "rev-parse", "HEAD").stdout.strip()
        _git(repo, "update-ref", "refs/remotes/origin/main", base)
        _git(repo, "symbolic-ref", "refs/remotes/origin/HEAD", "refs/heads/main")
        _git(repo, "checkout", "-q", "-b", "deletions")
        _git(repo, "rm", "-q", "src/stub.py", "src/gone.py")
        _git(repo, "commit", "-q", "-m", "remove the empty bodies")

        # The fixture must actually be delete-only, or it proves nothing.
        raw = _git(repo, "diff", "--unified=0", f"{base}...HEAD")
        assert raw.returncode == 0 and "+" not in raw.stdout.split("+++")[0], (
            "fixture must add nothing"
        )
        assert raw.stdout.count("\n-") >= 0 and raw.stdout.strip(), (
            "fixture must remove lines"
        )
        assert "+def" not in raw.stdout and "+pass" not in raw.stdout, (
            "fixture must not add the stub bodies back:\n" + raw.stdout
        )

        code = main(["check", "--repo", str(repo)])
        out = capsys.readouterr().out
        receipt = _receipt(repo)

        assert receipt["state"] == "SCANNED", (
            "a delete-only diff names files, so it is not EMPTY: "
            f"{receipt['state_reason']}"
        )
        assert receipt["added_lines"] == 0
        assert receipt["removed_lines"] > 0
        assert sorted(receipt["files"]) == ["src/gone.py", "src/stub.py"]
        # The removed lines must reach the gates, so a rule that reads them
        # can fire. Asserted on the g0 parser's own view of the exact bytes
        # the receipt describes, not on an exit code: `empty-body` reads ADDED
        # lines, and the rules that read removed lines (comment-out,
        # test-deletion) need their own shape, covered separately.
        from hermes_pipeline.g0 import parse_diff
        scanned = _git(repo, "diff", "--unified=0", f"{base}...HEAD").stdout
        parsed = {f.path: f for f in parse_diff(scanned)}
        assert sorted(parsed) == ["src/gone.py", "src/stub.py"]
        assert not any(f.added for f in parsed.values()), "nothing was added"
        assert sum(len(f.removed) for f in parsed.values()) == receipt["removed_lines"]
        assert "PASS: g0-laziness" in out and code == 0, (
            "with no violation present the ladder is entitled to pass; what "
            "must not happen is reporting this as EMPTY and scanning nothing"
        )
        # WHY a diff with no violation present is entitled to PASS (asked for
        # by review, t_1a5bf7be). This assertion is load-bearing: it pins a
        # *passing* verdict as the expected outcome, so the test is checking
        # that the ladder actually ran g0 and found nothing wrong — not that
        # it declined to run. A delete-only diff is a real, scannable diff, so
        # PASS is the honest verdict and exit 0 is correct.
        #
        # The risk it guards is the opposite one: a diff that names files and
        # contains no violation is "clean", whereas EMPTY means "nothing was
        # scanned" and is a distinct state with a different meaning. The defect
        # this card exists to remove made those two share an exit code, so an
        # implementation that called this diff EMPTY would still exit 0 — and
        # would pass a reader who only checked the exit code. The assertions
        # above (state == SCANNED, added_lines == 0, both file names present)
        # are what make the exit code meaningful here; this one states the
        # expected verdict out loud so a future edit cannot quietly turn the
        # assertion into "no crash".


class TestNonZeroDiffReturnCode:
    """AC5: a failed `git diff` is a failure, not a scannable empty string."""

    def test_not_a_git_repository_exits_nonzero(self, tmp_path, capsys):
        plain = tmp_path / "notarepo"
        plain.mkdir()
        code = main(["check", "--repo", str(plain)])
        err = capsys.readouterr().err
        assert code == 2
        assert "PASS: g0-laziness" not in capsys.readouterr().out
        assert "not a git repository" in err.lower()

    def test_not_a_git_repository_writes_no_passing_artifact(self, tmp_path, capsys):
        """A reader must never find a green ladder that never ran."""
        plain = tmp_path / "notarepo2"
        plain.mkdir()
        main(["check", "--repo", str(plain)])
        capsys.readouterr()
        artifact = json.loads(
            (plain / ".hermes" / "artifacts" / "last-check.json").read_text()
        )
        assert artifact["exit_code"] == 2
        assert artifact["gates"] == []
        assert artifact["diff"]["state"] == "ERROR"

    def test_unusable_range_reports_rc_and_stderr(self, tmp_path, capsys):
        """`--diff-source` naming a range git cannot resolve: rc surfaces, and
        the empty string is never handed to a gate."""
        repo = tmp_path / "badbase"
        repo.mkdir()
        _git(repo, "init", "-q", "-b", "main")
        _git(repo, "config", "user.name", "t")
        _git(repo, "config", "user.email", "t@example.com")
        (repo / "a.txt").write_text("x\n")
        _git(repo, "add", "-A")
        _git(repo, "commit", "-q", "-m", "only")

        code = main([
            "check", "--repo", str(repo),
            "--diff-source", "refs/heads/vanished...HEAD",
        ])
        err = capsys.readouterr().err
        assert code == 2
        assert "exit: 128" in err
        assert "ambiguous argument" in err
        assert "PASS: g0-laziness" not in capsys.readouterr().out

    def test_artifact_records_the_failed_diff_command(self, tmp_path, capsys):
        repo = tmp_path / "badbase2"
        repo.mkdir()
        _git(repo, "init", "-q", "-b", "main")
        _git(repo, "config", "user.name", "t")
        _git(repo, "config", "user.email", "t@example.com")
        (repo / "a.txt").write_text("x\n")
        _git(repo, "add", "-A")
        _git(repo, "commit", "-q", "-m", "only")

        main([
            "check", "--repo", str(repo),
            "--diff-source", "refs/heads/vanished...HEAD",
        ])
        capsys.readouterr()
        receipt = _receipt(repo)
        assert receipt["state"] == "ERROR"
        assert receipt["returncode"] == 128
        assert "vanished" in receipt["command"]
        assert receipt["base"] == "refs/heads/vanished"

    def test_dangling_origin_head_falls_through_the_chain(self, tmp_path, capsys):
        """An origin/HEAD pointing at a branch that does not exist is not an
        answer. The chain continues instead of scanning against a dangling ref.

        `origin/main` is pinned to the BASE commit, not to HEAD, because a
        remote ref sitting at distance 0 from HEAD is the tip and is never a
        base (card t_1a5bf7be). With it at HEAD the chain legitimately runs
        out and this run is a hard failure — correct behaviour, but it tests
        the "no base at all" path rather than the dangling-symref one, so the
        fixture is given a base that can actually be resolved.
        """
        repo = tmp_path / "dangling"
        repo.mkdir()
        _git(repo, "init", "-q", "-b", "main")
        _git(repo, "config", "user.name", "t")
        _git(repo, "config", "user.email", "t@example.com")
        _git(repo, "remote", "add", "origin", "https://github.com/acme/w.git")
        (repo / "a.txt").write_text("x\n")
        _git(repo, "add", "-A")
        _git(repo, "commit", "-q", "-m", "base")
        base = _git(repo, "rev-parse", "HEAD").stdout.strip()
        _git(repo, "update-ref", "refs/remotes/origin/main", base)
        _git(repo, "symbolic-ref", "refs/remotes/origin/HEAD",
             "refs/remotes/origin/ghost")
        _git(repo, "checkout", "-q", "-b", "work")
        (repo / "b.txt").write_text("y\n")
        _git(repo, "add", "-A")
        _git(repo, "commit", "-q", "-m", "work")

        code = main(["check", "--repo", str(repo)])
        out = capsys.readouterr().out
        assert code == 0
        receipt = _receipt(repo)
        assert receipt["base"] != "refs/remotes/origin/ghost"
        assert "not a symref to a commit" in out or "origin/main" in out


class TestReporting:
    """AC6: the resolved base and the exact command are printed every run."""

    def test_prints_resolved_base_and_command(self, feature_repo, capsys):
        _git(feature_repo, "symbolic-ref", "refs/remotes/origin/HEAD",
             "refs/heads/main")
        main(["check", "--repo", str(feature_repo)])
        out = capsys.readouterr().out
        receipt = _receipt(feature_repo)
        assert f"base: {receipt['base']}" in out
        assert receipt["command"] in out
        assert f"git diff --unified=0 {receipt['base']}...HEAD" in out

    def test_resolution_trail_is_printed_for_reviewers(self, feature_repo, capsys):
        _git(feature_repo, "update-ref", "--no-deref", "-d",
             "refs/remotes/origin/HEAD")
        main(["check", "--repo", str(feature_repo)])
        out = capsys.readouterr().out
        assert "resolved via" in out
        assert "origin/HEAD" in out


class TestDiffSource:
    """AC7: --diff-source names the diff for CI and the value is recorded."""

    @pytest.mark.parametrize("spec", ["main...HEAD", "main..HEAD"])
    def test_diff_source_range_is_used_and_recorded(self, feature_repo, capsys, spec):
        """Both spec shapes must name their real base.

        A two-dot spec (`A..HEAD`) contains no `...`, so a split on `...`
        alone leaves `base` as the whole `A..HEAD` string — a base that was
        never scanned (card t_0ca82b32).
        """
        code = main([
            "check", "--repo", str(feature_repo),
            "--diff-source", spec,
        ])
        out = capsys.readouterr().out
        assert code == 1
        assert f"git diff --unified=0 {spec}" in out
        receipt = _receipt(feature_repo)
        assert receipt["source"] == "git"
        assert receipt["declared"] == spec
        assert receipt["base"] == "main"

    def test_diff_source_file_is_read_and_recorded(self, feature_repo, capsys):
        patch = feature_repo / "ci.patch"
        patch.write_text(
            "diff --git a/src/z.py b/src/z.py\n"
            "--- a/src/z.py\n+++ b/src/z.py\n"
            "@@ -0,0 +2 @@\n"
            "+def handler():\n"
            "+    pass\n"
        )
        code = main([
            "check", "--repo", str(feature_repo),
            "--diff-source", str(patch),
        ])
        out = capsys.readouterr().out
        assert code == 1
        assert "GATE:g0:empty-body" in out
        receipt = _receipt(feature_repo)
        assert receipt["source"] == "file"
        assert receipt["declared"] == str(patch)
        assert receipt["base"] is None

    def test_diff_source_overrides_base_resolution(self, feature_repo, capsys):
        _git(feature_repo, "update-ref", "--no-deref", "-d",
             "refs/remotes/origin/HEAD")
        _git(feature_repo, "remote", "rm", "origin")
        main([
            "check", "--repo", str(feature_repo),
            "--diff-source", "main...HEAD",
        ])
        receipt = _receipt(feature_repo)
        assert receipt["base"] == "main"
        assert receipt["resolved_via"] == "--diff-source"

    def test_diff_source_missing_file_fails_loudly(self, feature_repo, capsys):
        code = main([
            "check", "--repo", str(feature_repo),
            "--diff-source", str(feature_repo / "nope.patch"),
        ])
        err = capsys.readouterr().err
        assert code == 2
        assert "nope.patch" in err
