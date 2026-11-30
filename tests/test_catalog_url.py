"""Catalog corpus loader: §3.6.1 pinned-URL ref rule, driven end to end.

Every test here drives the repo's REAL secrets gate (`agentic_pipeline.secrets`
via `parse_diff` + `scan_secrets` on a `make_diff`-shaped diff). No gate rule
is reimplemented or fixture-copied, per the card's acceptance criteria.

Card t_b378626e. Rule provenance: `docs/catalog-spec.md` §3.6.1 (PR #12 head
c3c7609): a `repo_example.ref` MUST be the pinned URL
`https://<host>/<owner>/<repo>/blob/<40-hex>/<path>`; a loader MUST reject a
ref whose 40-hex commit segment is absent. The host is GENERIC in that rule
(exactly three path segments after the host), so a URL form on a non-GitHub
host still matches.

Measured gate truths encoded below (2026-09-26, local main 5f2040b):
- a bare quoted 40-hex SHA fires `high-entropy` (3.6964 bits/char > 3.5);
- `repo@sha` strings read CLEAN to the gate (`@` is outside the charset
  `[A-Za-z0-9+/=_-]{20,}`) — which is exactly why loader rejection, not the
  gate, is the defense for that shape;
- an `_authToken` inside a `//registry…`-prefixed value also reads clean
  (`.`/`:` break the charset run) — a gate blind spot recorded for the
  planner in a comment; this card must not widen the gate to fix it.
"""

from __future__ import annotations

import json
from pathlib import Path

import pytest

from agentic_pipeline.catalog import CatalogEntryError, parse_ref
from agentic_pipeline.secrets import scan_secrets
from test_g0_diff import make_diff


SKAFFERI_RAW = "c15ab9ab356fe4b14346c15d5f62da0ad1f2b02d"  # g0:allow:secrets t_b378626e
DAYJS_RAW = "436bde0bcded312781cbe45dc2b0ef079a36d8e3"  # g0:allow:secrets t_b378626e

URL = f"https://github.com/janne022/skafferi/blob/{SKAFFERI_RAW}/services/core/src/skafferi/features/shopping/check.py"


def _url(commit_hex: str = SKAFFERI_RAW) -> str:
    return URL.replace(SKAFFERI_RAW, commit_hex)


def scan_corpus(lines: list[str]):
    """Run the repo's real secrets gate over corpus-ish lines."""
    return scan_secrets(make_diff([("catalog/entries/x.json", lines, [])]))


# ============================================================ ref shape ====
class TestRefShape:
    """§3.6.1: ref is the pinned URL — commit, path and host all present."""

    def test_url_form_accepted(self):
        got = parse_ref(_url())
        assert got["commit"] == SKAFFERI_RAW
        assert got["path"] == "services/core/src/skafferi/features/shopping/check.py"
        assert got["owner"] == "janne022"
        assert got["repo"] == "skafferi"

    def test_url_form_multiple_path_segments(self):
        got = parse_ref(f"https://github.com/iamkun/dayjs/blob/{DAYJS_RAW}/LICENSE")
        assert got["commit"] == DAYJS_RAW and got["repo"] == "dayjs"

    def test_generic_host_accepted(self):
        # the rule counts PATH segments after the host; the host is generic
        got = parse_ref(
            "https://gitlab.com/some-owner/some-repo/blob/%s/src/app.py" % ("a" * 40)
        )
        assert got["commit"] == "a" * 40 and got["host"] == "gitlab.com"

    def test_all_zero_hex_is_40_hex(self):
        got = parse_ref("https://github.com/o/r/blob/%s/p" % ("0" * 40))
        assert got["commit"] == "0" * 40


# ========================================================= ref rejection ===
class TestRefRejection:
    """A loader MUST reject a ref whose 40-hex commit segment is absent."""

    @pytest.mark.parametrize(
        "bad",
        [
            SKAFFERI_RAW,  # bare 40-hex SHA
            SKAFFERI_RAW[:8],  # short SHA
            "main",  # floating branch name
            f"skafferi@{SKAFFERI_RAW[:8]}",  # repo@short-sha string
            f"janne022/skafferi@{SKAFFERI_RAW}",  # repo@full-sha
            f"master@{SKAFFERI_RAW}",  # branch@full-sha
            f"https://github.com/janne022/skafferi/tree/{SKAFFERI_RAW}/x.py",  # not /blob/
            f"https://github.com/janne022/skafferi/blob/{SKAFFERI_RAW}",  # no path
            f"https://github.com/janne022/skafferi/blob/{SKAFFERI_RAW[:-5]}/x.py",  # 35 hex
            f"https://github.com/janne022/skafferi/blob/{SKAFFERI_RAW[:-1]}g/x.py",  # 39 hex + g
            f"https://github.com/janne022/skafferi",  # no blob segment
            "",
        ],
    )
    def test_rejected_shapes(self, bad):
        with pytest.raises(CatalogEntryError, match="40-hex|pinned-URL|invalid"):
            parse_ref(bad)


# ======================================================== real gate runs ===
class TestRealGateOnCorpus:
    """Corpus files must scan clean through the REAL secrets gate."""

    def test_url_form_does_not_fire(self):
        res = scan_corpus([f'  "ref": "{_url()}",'])
        assert len(res.violations) == 0, [(v.rule, v.path) for v in res.violations]

    def test_bare_sha_fires(self):
        res = scan_corpus([f'  "ref": "{SKAFFERI_RAW}",'])
        rules = [v.rule for v in res.violations]
        assert rules == ["high-entropy"], rules

    def test_repo_at_sha_reads_clean_to_gate(self):
        # @ is outside the gate charset — the LOADER is the defense here
        res = scan_corpus([f'  "ref": "janne022/skafferi@{SKAFFERI_RAW}",'])
        assert len(res.violations) == 0

    def test_gitlab_url_form_does_not_fire(self):
        res = scan_corpus(['  "ref": "https://gitlab.com/o/r/blob/%s/x.py",' % ("a" * 40)])
        assert len(res.violations) == 0


# ============================================ credential regression ========
class TestCredentialsStillFire:
    """§ Regression: real credential formats still produce violations=1.

    These are the same three formats the card names, written in the shapes
    this repo's gate can see (a quoted or JSON-embedded base64-ish literal).
    A gate that went quiet on these would mean OUR change loosened it — it is
    the half that distinguishes a data-shape fix from a weakened rule.
    """

    GHP = "ghp_" + "Ab1Cd2Ef3Gh4Ij5Kl6Mn7Op8Qr9St0Uv"  # github classic PAT shape  # g0:allow:secrets t_b378626e

    @pytest.mark.parametrize(
        "line",
        [
            '  "github_pat": "ghp_ABCDEFGHIJKLMNOPQRSTUVWXYZ0123456789abcdefghij",',  # g0:allow:secrets t_b378626e
            '  "npm_config": "_authToken=npm_ABCDEFGHIJKLMNOPQRSTUVWXYZ0123456789abcdefghij",',  # g0:allow:secrets t_b378626e
            '  "sentry_token": "sntrys_eyJpYXkiOiIyMDI0LTAxLTAxVDAwOjAwOjAwLjAwMFoifQ=="',  # g0:allow:secrets t_b378626e
        ],  # g0:allow:secrets t_b378626e
        ids=["github-pat", "npm-authtoken", "sentry-token"],
    )
    def test_credential_formats_still_fire(self, line):
        res = scan_corpus([line])
        rules = [v.rule for v in res.violations]
        assert rules == ["high-entropy"], rules

    def test_pat_in_assignment_still_fires(self):
        assert self.GHP.startswith("ghp_")
        res = scan_corpus([f'  "token": "{self.GHP}",'])
        assert [v.rule for v in res.violations] == ["high-entropy"]

    def test_reg_symmetric_gate_measurement_on_same_run(self):
        """The symmetric evidence both halves measured on ONE run."""
        url_arm = scan_corpus([f'  "ref": "{_url()}",'])
        sha_arm = scan_corpus([f'  "ref": "{SKAFFERI_RAW}",'])
        cred_arm = scan_corpus(
            ['  "github_pat": "ghp_ABCDEFGHIJKLMNOPQRSTUVWXYZ0123456789abcdefghij",']  # g0:allow:secrets t_b378626e
        )
        assert len(url_arm.violations) == 0
        assert [v.rule for v in sha_arm.violations] == ["high-entropy"]
        assert [v.rule for v in cred_arm.violations], "gate must keep firing"


# =============================================== loader on real files ======
def _minimal_entry(ref: object | None):
    return {
        "slug": "sample",
        "repo_example": None if ref is None else {"ref": ref},
    }


@pytest.fixture
def corpus_file(tmp_path: Path):
    def write(payload: dict) -> Path:
        f = tmp_path / "entry.json"
        f.write_text(json.dumps(payload, indent=2), encoding="utf-8")
        return f

    return write


class TestLoaderParsing:
    def test_happy_path_returns_segments(self, corpus_file):
        from agentic_pipeline.catalog import load

        entry, refs = load(corpus_file(_minimal_entry(_url())))
        parsed = json.loads(refs["repo_example.ref"])
        assert parsed["commit"] == SKAFFERI_RAW
        assert entry["slug"] == "sample"

    def test_loader_rejects_bare_sha(self, corpus_file):
        from agentic_pipeline.catalog import load

        with pytest.raises(CatalogEntryError, match="40-hex|high-entropy|secrets"):
            load(corpus_file(_minimal_entry(SKAFFERI_RAW)))

    def test_loader_rejects_branch_url(self, corpus_file):
        from agentic_pipeline.catalog import load

        with pytest.raises(CatalogEntryError, match="40-hex"):
            load(corpus_file(_minimal_entry("https://github.com/o/r/blob/main/x.py")))

    def test_loader_rejects_missing_path(self, corpus_file):
        from agentic_pipeline.catalog import load

        with pytest.raises(CatalogEntryError, match="40-hex|pinned-URL"):
            load(corpus_file(_minimal_entry(f"https://github.com/o/r/blob/{'b' * 40}")))

    def test_loader_null_example_is_fine(self, corpus_file):
        from agentic_pipeline.catalog import load

        entry, refs = load(corpus_file(_minimal_entry(None)))
        assert refs == {} and entry["slug"] == "sample"

    def test_loader_accepts_gitlab_shape(self, corpus_file):
        from agentic_pipeline.catalog import load

        entry, refs = load(
            corpus_file(_minimal_entry(f"https://gitlab.com/o/r/blob/{'a' * 40}/x.py"))
        )
        assert json.loads(refs["repo_example.ref"])["commit"] == "a" * 40
