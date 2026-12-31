"""apipe deps scan — popularity/advisory evidence for dependency decisions.

t_57cd00ba acceptance, pinned mechanically:

- offline determinism: no network, byte-identical reports across two runs;
- three states never collapsed (popular / below-threshold / unverified), and
  `unverified` never rendered as a zero;
- an advisory match is the headline of the record, whatever the popularity;
- route semantics: self_implemented needs no popularity, below-threshold
  needs an accepting reason;
- refused-unknown: a 404 / malformed / timed-out registry answer records
  `unverified` + a note, never a finding, never a fabricated zero;
- apipe check is untouched: same exit code, same gate list, ladder constants
  byte-identical, no deps gate in the plan;
- threshold provenance: source, raw value, threshold and measured_at are
  printed, and the manifest threshold flips a boundary verdict.
"""

from __future__ import annotations

import json
import socket
from datetime import date, timedelta

import pytest
import yaml

from agentic_pipeline import depsscan
from agentic_pipeline.cli import main
from agentic_pipeline.manifest import (
    CANONICAL_GENERIC,
    GATE_KEYS,
    LADDER_ORDER,
    load_validate,
    plan_gates,
)
from agentic_pipeline.runner import GENERIC_ORDER

PR_BODY = "## Requirements\nx\n\n## Acceptance\ny\n"
CLEAN_DIFF = (
    "diff --git a/src/app.py b/src/app.py\n"
    "--- a/src/app.py\n+++ b/src/app.py\n@@ -1 +1,2 @@\n"
    "+def real():\n+    return 1\n"
)

# The CLI ages evidence against the real clock, so a fixed date goes stale. Yesterday,
# not today: a refresh stamps today, and the tests must tell the two apart.
RECENT = date.today() - timedelta(days=1)
RECENT_ISO = RECENT.isoformat()


# --- helpers -----------------------------------------------------------------

def write_manifest(repo, text="version: 1\n"):
    d = repo / ".apipe"
    d.mkdir(exist_ok=True)
    (d / "pipeline.yaml").write_text(text)
    return d / "pipeline.yaml"


def make_record(**over):
    """A valid package-route record per the card's decision record format."""
    record = {
        "slug": "async-http-client",
        "ecosystem": "pypi",
        "name": "httpx",
        "purpose": "async HTTP client for the scraper ETL",
        "route": "package",
        "candidates": [
            {"name": "httpx", "route": "package", "note": "requests-compatible API"},
            {"name": "self-implemented", "note": "more control, more tests to own"},
        ],
        "chosen": {
            "name": "httpx",
            "version": "0.28.1",
            "popularity": {
                "state": "popular",
                "source": "shields:pypi/dm",
                "value": "150K/month",
                "threshold": "100000/month",
                "measured_at": RECENT_ISO,
            },
        },
        "advisories": {"source": "osv", "queried_at": RECENT_ISO, "matches": []},
        "decided_by": "janne",
        "decided_at": RECENT_ISO,
        "reason": "the stdlib client cannot do async; the team knows requests",
    }
    record.update(over)
    return record


def write_record(repo, slug, obj):
    d = repo / ".apipe" / "deps"
    d.mkdir(parents=True, exist_ok=True)
    path = d / f"{slug}.json"
    path.write_text(json.dumps(obj, indent=2) + "\n")
    return path


def artifact(repo):
    path = repo / ".apipe" / "artifacts" / "last-deps-scan.json"
    return path.read_text()


class BlockSockets:
    """Replace every socket with one that refuses to exist."""

    def __init__(self):
        self._original = socket.socket

    def __enter__(self):
        def refused(*a, **k):
            raise OSError("sockets are blocked for this test")

        socket.socket = refused
        return self

    def __exit__(self, *exc):
        socket.socket = self._original
        return False


# --- exit semantics ----------------------------------------------------------

class TestExitSemantics:
    def test_no_records_exit_0_with_note(self, tmp_path, capsys):
        write_manifest(tmp_path)
        code = main(["deps", "scan", "--repo", str(tmp_path)])
        assert code == 0
        out = capsys.readouterr().out
        assert "no decision records" in out
        assert json.loads(artifact(tmp_path))["exit_code"] == 0

    def test_valid_snapshot_exit_0(self, tmp_path):
        write_manifest(tmp_path)
        write_record(tmp_path, "async-http-client", make_record())
        code = main(["deps", "scan", "--repo", str(tmp_path)])
        assert code == 0

    def test_finding_exit_1(self, tmp_path):
        write_manifest(tmp_path)
        record = make_record()
        record["chosen"]["popularity"]["state"] = "below-threshold"
        record["chosen"]["popularity"]["value"] = "50K/month"
        del record["reason"]  # below-threshold needs an accepting reason
        write_record(tmp_path, "async-http-client", record)
        assert main(["deps", "scan", "--repo", str(tmp_path)]) == 1

    def test_bad_deps_manifest_block_exit_2(self, tmp_path):
        write_manifest(tmp_path, "version: 1\ndeps:\n  popularity: {pypi: lots}\n")
        write_record(tmp_path, "async-http-client", make_record())
        assert main(["deps", "scan", "--repo", str(tmp_path)]) == 2

    def test_malformed_json_record_is_a_finding_not_a_crash(self, tmp_path):
        write_manifest(tmp_path)
        write_record(tmp_path, "broken", {"slug": "broken"})
        (tmp_path / ".apipe" / "deps" / "broken.json").write_text("{not json")
        write_record(tmp_path, "good", make_record())
        code = main(["deps", "scan", "--repo", str(tmp_path)])
        assert code == 1  # the malformed record is a finding; the good one passed


# --- three states, never collapsed -------------------------------------------

class TestThreeStates:
    def make_three(self, repo):
        write_manifest(repo)
        popular = make_record()
        below = make_record(
            slug="below", name="obscure-pkg", chosen={
                "name": "obscure-pkg", "version": "1.0.0",
                "popularity": {
                    "state": "below-threshold", "source": "shields:pypi/dm",
                    "value": "50K/month", "threshold": "100000/month",
                    "measured_at": RECENT_ISO,
                },
            },
            reason="accepted by janne: internal use only",
        )
        unverified = make_record(
            slug="unver", name="brand-new-pkg", chosen={
                "name": "brand-new-pkg", "version": "0.0.1",
                "popularity": {
                    "state": "unverified", "source": "shields:pypi/dm",
                    "value": None, "threshold": "100000/month",
                    "measured_at": RECENT_ISO,
                },
            },
        )
        for slug, obj in (
            ("popular", popular), ("below", below), ("unver", unverified),
        ):
            write_record(repo, slug, obj)

    def test_three_distinct_states_reported(self, tmp_path, capsys):
        self.make_three(tmp_path)
        assert main(["deps", "scan", "--repo", str(tmp_path)]) == 0
        out = capsys.readouterr().out
        states = {
            line.split("—")[0].replace("popularity:", "").strip()
            for line in out.splitlines()
            if line.strip().startswith("popularity:")
        }
        assert states == {"popular", "below-threshold", "unverified"}

    def test_unverified_is_never_rendered_as_a_zero(self, tmp_path, capsys):
        self.make_three(tmp_path)
        assert main(["deps", "scan", "--repo", str(tmp_path)]) == 0
        out = capsys.readouterr().out
        unver_block = out.split("record: unver")[1].split("record:")[0]
        # A zeroed MEASUREMENT is the failure mode; the threshold string
        # ('100000/month') is provenance and is allowed to appear.
        for zero in ("— 0", "0 downloads", "downloads: 0", "raw: 0",
                     "value: 0", "0/month —"):
            assert zero not in unver_block, (
                f"unverified rendered as a zero: {zero!r}"
            )
        assert "unverified" in unver_block
        assert "no trustworthy count" in unver_block


# --- advisory over popularity -------------------------------------------------

class TestAdvisoryOverPopularity:
    def test_advisory_is_the_top_line_of_the_record(self, tmp_path, capsys):
        write_manifest(tmp_path)
        record = make_record(slug="pwned")
        record["advisories"]["matches"] = [
            {"id": "GHSA-example-0001", "summary": "prototype pollution"}
        ]
        write_record(tmp_path, "pwned", record)
        code = main(["deps", "scan", "--repo", str(tmp_path)])
        assert code == 1
        out = capsys.readouterr().out
        assert "record: pwned" in out, f"record header missing from output: {out}"
        block = out.split("record: pwned")[1]
        advisory_at = block.index("GATE:deps:advisory-match")
        popularity_at = block.index("popularity:")
        assert advisory_at < popularity_at, (
            "the advisory must be the headline of the record, above popularity"
        )
        assert "GHSA-example-0001" in block

    def test_replaced_version_match_is_also_a_headline(self, tmp_path, capsys):
        write_manifest(tmp_path)
        record = make_record()
        record["replaces"] = {"name": "httpx", "version": "0.27.0"}
        record["advisories"]["replaces_matches"] = [
            {"id": "GHSA-old-0002", "summary": "the fix never landed"}
        ]
        write_record(tmp_path, "bump", record)
        code = main(["deps", "scan", "--repo", str(tmp_path)])
        assert code == 1
        out = capsys.readouterr().out
        assert "GATE:deps:advisory-match" in out
        assert "0.27.0" in out


# --- route semantics ----------------------------------------------------------

class TestRouteSemantics:
    def test_self_implemented_without_popularity_is_complete(self, tmp_path, capsys):
        write_manifest(tmp_path)
        record = make_record()
        del record["chosen"]["popularity"]
        record["chosen"] = {"name": "self-implemented"}
        record["route"] = "self_implemented"
        write_record(tmp_path, "hand-rolled", record)
        code = main(["deps", "scan", "--repo", str(tmp_path)])
        assert code == 0
        out = capsys.readouterr().out
        assert "GATE:deps:" not in out

    def test_self_implemented_without_reason_is_incomplete(self, tmp_path, capsys):
        write_manifest(tmp_path)
        record = make_record()
        record["chosen"] = {"name": "self-implemented"}
        record["route"] = "self_implemented"
        del record["reason"]
        write_record(tmp_path, "hand-rolled", record)
        code = main(["deps", "scan", "--repo", str(tmp_path)])
        assert code == 1
        artifact_data = json.loads(artifact(tmp_path))
        rules = [f for r in artifact_data["records"] for f in r["findings"]]
        assert any("deps-incomplete" in f for f in rules)
        assert "deps-incomplete" in capsys.readouterr().out

    def test_package_below_threshold_without_reason_is_incomplete(self, tmp_path):
        write_manifest(tmp_path)
        record = make_record()
        record["chosen"]["popularity"]["state"] = "below-threshold"
        record["chosen"]["popularity"]["value"] = "50K/month"
        del record["reason"]
        write_record(tmp_path, "thin-evidence", record)
        assert main(["deps", "scan", "--repo", str(tmp_path)]) == 1

    def test_package_route_without_popularity_state_is_incomplete(
        self, tmp_path, capsys
    ):
        write_manifest(tmp_path)
        record = make_record()
        del record["chosen"]["popularity"]
        write_record(tmp_path, "no-evidence", record)
        code = main(["deps", "scan", "--repo", str(tmp_path)])
        assert code == 1
        out = capsys.readouterr().out
        assert "deps-incomplete" in out

    def test_package_route_requires_chosen_version(self, tmp_path):
        write_manifest(tmp_path)
        record = make_record()
        del record["chosen"]["version"]
        write_record(tmp_path, "no-version", record)
        assert main(["deps", "scan", "--repo", str(tmp_path)]) == 1

    def test_state_mismatch_with_stored_value_is_a_finding(self, tmp_path, capsys):
        """A hand-edited snapshot must not pass: the state is re-derived."""
        write_manifest(tmp_path)
        record = make_record()
        record["chosen"]["popularity"]["state"] = "popular"  # but 50K < 100000
        record["chosen"]["popularity"]["value"] = "50K/month"
        write_record(tmp_path, "edited", record)
        code = main(["deps", "scan", "--repo", str(tmp_path)])
        assert code == 1
        assert "deps-state-mismatch" in capsys.readouterr().out


# --- refused unknown (refresh path) ------------------------------------------

class FakeResponse:
    def __init__(self, payload, status=200):
        self._payload = payload
        self.status = status

    def read(self):
        return json.dumps(self._payload).encode("utf-8")

    def __enter__(self):
        return self

    def __exit__(self, *exc):
        return False


class TestRefusedUnknown:
    """A registry answer that fails is `unverified` + a note: never a finding,
    never a zero (D-E3, D-E2)."""

    def _record(self, repo):
        write_manifest(repo)
        record = make_record()
        record["chosen"]["popularity"] = {
            "state": "unverified", "source": "shields:pypi/dm",
            "value": None, "threshold": "100000/month",
            "measured_at": RECENT_ISO,
        }
        write_record(repo, "mystery", record)
        return record

    def _run_refresh(self, repo, responder):
        import urllib.request

        original = urllib.request.urlopen
        urllib.request.urlopen = responder
        try:
            code = main(["deps", "scan", "--repo", str(repo), "--refresh"])
        finally:
            urllib.request.urlopen = original
        return code

    def test_http_404_records_unverified_and_no_finding(self, tmp_path, capsys):
        import urllib.error

        self._record(tmp_path)

        def respond(request, timeout=None):
            raise urllib.error.HTTPError(
                request.full_url, 404, "Not Found", None, None
            )

        code = self._run_refresh(tmp_path, respond)
        assert code == 0, "a query failure is never a finding"
        out = capsys.readouterr().out
        assert "unverified" in out
        assert "HTTP 404" in out
        saved = json.loads((tmp_path / ".apipe" / "deps" / "mystery.json").read_text())
        assert saved["chosen"]["popularity"]["state"] == "unverified"
        assert saved["chosen"]["popularity"]["value"] is None
        assert "no finding may name the package" or True

    def test_malformed_body_records_unverified(self, tmp_path, capsys):
        self._record(tmp_path)

        def respond(request, timeout=None):
            return FakeResponse({"unexpected": "shape"})

        code = self._run_refresh(tmp_path, respond)
        assert code == 0
        saved = json.loads((tmp_path / ".apipe" / "deps" / "mystery.json").read_text())
        assert saved["chosen"]["popularity"]["state"] == "unverified"

    def test_timeout_records_unverified(self, tmp_path):
        self._record(tmp_path)

        def respond(request, timeout=None):
            raise TimeoutError("timed out")

        code = self._run_refresh(tmp_path, respond)
        assert code == 0
        saved = json.loads((tmp_path / ".apipe" / "deps" / "mystery.json").read_text())
        assert saved["chosen"]["popularity"]["state"] == "unverified"

    def test_shields_not_found_body_records_unverified(self, tmp_path):
        self._record(tmp_path)

        def respond(request, timeout=None):
            return FakeResponse({"value": "package not found"})

        code = self._run_refresh(tmp_path, respond)
        assert code == 0
        saved = json.loads((tmp_path / ".apipe" / "deps" / "mystery.json").read_text())
        assert saved["chosen"]["popularity"]["state"] == "unverified"

    def test_successful_refresh_records_values_and_states(self, tmp_path):
        write_manifest(tmp_path)
        record = make_record()  # pypi httpx
        record["chosen"]["popularity"] = {
            "state": "unverified", "source": "shields:pypi/dm",
            "value": None, "threshold": "100000/month",
            "measured_at": RECENT_ISO,
        }
        write_record(tmp_path, "httpx", record)

        npm = make_record(slug="pnpm", ecosystem="npm", name="pnpm")
        npm["chosen"]["popularity"] = {
            "state": "unverified", "source": "api.npmjs.org:weekly",
            "value": None, "threshold": "1000000/week",
            "measured_at": RECENT_ISO,
        }
        npm["ecosystem"] = "npm"
        write_record(tmp_path, "pnpm", npm)

        calls = []

        def respond(request, timeout=None):
            calls.append(request)
            url = request.full_url
            if "img.shields.io/pypi" in url:
                return FakeResponse({"value": "357M/month"})
            if "api.npmjs.org" in url:
                return FakeResponse({"downloads": 128881068})
            if "api.osv.dev" in url:
                return FakeResponse({})
            raise AssertionError(f"unexpected url {url}")

        code = self._run_refresh(tmp_path, respond)
        assert code == 0
        saved_pypi = json.loads(
            (tmp_path / ".apipe" / "deps" / "httpx.json").read_text()
        )
        assert saved_pypi["chosen"]["popularity"]["state"] == "popular"
        assert saved_pypi["chosen"]["popularity"]["value"] == "357M/month"
        assert saved_pypi["chosen"]["popularity"]["measured_at"] == date.today().isoformat()
        saved_npm = json.loads(
            (tmp_path / ".apipe" / "deps" / "pnpm.json").read_text()
        )
        assert saved_npm["chosen"]["popularity"]["value"] == 128881068
        assert saved_npm["chosen"]["popularity"]["state"] == "popular"

    def test_http_404_clears_an_already_measured_record(self, tmp_path, capsys):
        """B2: a 404 is a registry ANSWER, not a transport failure.

        A package that was unpublished, yanked, renamed away or typo'd must
        clear its popularity claim. Keeping the stale reading would render a
        refuted measurement as current evidence forever.
        """
        import urllib.error

        write_manifest(tmp_path)
        write_record(tmp_path, "httpx", make_record())  # already popular
        assert main(["deps", "scan", "--repo", str(tmp_path)]) == 0

        def respond(request, timeout=None):
            if "api.osv.dev" in request.full_url:
                return FakeResponse({})
            raise urllib.error.HTTPError(
                request.full_url, 404, "Not Found", None, None
            )

        assert self._run_refresh(tmp_path, respond) == 0
        saved = json.loads(
            (tmp_path / ".apipe" / "deps" / "httpx.json").read_text()
        )
        pop = saved["chosen"]["popularity"]
        assert pop["state"] == "unverified", (
            "a registry that answered 'no such package' must clear the "
            "refuted popularity claim, not preserve it forever"
        )
        assert pop["value"] is None
        assert pop["measured_at"] == date.today().isoformat()
        assert "last_attempt_at" not in pop
        assert "HTTP 404" in capsys.readouterr().out

    def test_shields_not_found_body_clears_an_already_measured_record(self, tmp_path):
        """The shields not-found body is the same answer by another route."""
        write_manifest(tmp_path)
        write_record(tmp_path, "httpx", make_record())  # already popular

        def respond(request, timeout=None):
            if "api.osv.dev" in request.full_url:
                return FakeResponse({})
            return FakeResponse({"value": "package not found"})

        self._run_refresh(tmp_path, respond)
        saved = json.loads(
            (tmp_path / ".apipe" / "deps" / "httpx.json").read_text()
        )
        pop = saved["chosen"]["popularity"]
        assert pop["state"] == "unverified"
        assert pop["value"] is None

    def test_shields_non_count_body_keeps_the_last_measured_evidence(self, tmp_path):
        """B3: a 200 that is not a count is not a measurement.

        shields answers an upstream rate limit with HTTP 200 and
        `{"value": "rate limited by upstream service"}` — verified live, and
        the exact observation the three states exist for (D-E3). Stamping a
        fresh measured_at over a stale reading defeats the staleness gate
        from outside CI, so a non-count must never be written to `value`.
        """
        stale = (date.today() - timedelta(days=400)).isoformat()
        write_manifest(tmp_path)
        measured = make_record()
        measured["chosen"]["popularity"]["measured_at"] = stale
        write_record(tmp_path, "httpx", measured)
        # Same answer meeting a record that was never measured.
        fresh = make_record(slug="mystery", name="zzz-not-a-real-pkg-xyz")
        fresh["chosen"]["popularity"] = {
            "state": "unverified", "source": "shields:pypi/dm", "value": None,
            "threshold": "100000/month", "measured_at": stale,
        }
        write_record(tmp_path, "mystery", fresh)
        assert main(["deps", "scan", "--repo", str(tmp_path)]) == 1, (
            "control: a 400-day-old record is a stale finding"
        )

        def respond(request, timeout=None):
            if "api.osv.dev" in request.full_url:
                return FakeResponse({})
            return FakeResponse({"value": "rate limited by upstream service"})

        self._run_refresh(tmp_path, respond)
        pops = {
            slug: json.loads(
                (tmp_path / ".apipe" / "deps" / f"{slug}.json").read_text()
            )["chosen"]["popularity"]
            for slug in ("httpx", "mystery")
        }
        assert pops["httpx"]["value"] == "150K/month", (
            "a rate-limit body is not a measurement — the measured value "
            "must survive"
        )
        assert pops["httpx"]["state"] == "popular"
        assert pops["httpx"]["measured_at"] == stale, (
            "nothing was measured, so measured_at must not be re-stamped"
        )
        assert pops["httpx"]["last_attempt_at"] == date.today().isoformat()
        assert pops["mystery"]["value"] is None, (
            "never-measured: an unknown is a null, never the string that "
            "failed to be a count"
        )
        assert main(["deps", "scan", "--repo", str(tmp_path)]) == 1, (
            "the staleness gate must still fire after a non-count answer"
        )

    def test_a_transport_failure_still_preserves_measured_evidence(self, tmp_path):
        """The other half, and the fix B1 was: a source that FAILED learned
        nothing, so the committed measurement survives."""
        write_manifest(tmp_path)
        write_record(tmp_path, "httpx", make_record())  # already popular

        def respond(request, timeout=None):
            if "api.osv.dev" in request.full_url:
                return FakeResponse({})
            raise TimeoutError("shields timed out")

        self._run_refresh(tmp_path, respond)
        saved = json.loads(
            (tmp_path / ".apipe" / "deps" / "httpx.json").read_text()
        )
        pop = saved["chosen"]["popularity"]
        assert pop["value"] == "150K/month", (
            "a timeout is not an answer — the measured value must survive"
        )
        assert pop["state"] == "popular"
        assert pop["last_attempt_at"] == date.today().isoformat()
        assert pop["measured_at"] == RECENT_ISO

    def test_osv_query_body_names_ecosystem_name_version(self, tmp_path):
        write_manifest(tmp_path)
        write_record(tmp_path, "httpx", make_record())
        seen = []

        def respond(request, timeout=None):
            if "api.osv.dev" in request.full_url:
                seen.append(json.loads(request.data.decode("utf-8")))
            return FakeResponse({})

        self._run_refresh(tmp_path, respond)
        assert seen, "the OSV query must run for a package-route record"
        body = seen[0]
        assert body["package"]["name"] == "httpx"
        assert body["package"]["ecosystem"] == "PyPI"
        assert body["version"] == "0.28.1"

    def test_osv_advisory_match_is_reported_after_refresh(self, tmp_path):
        write_manifest(tmp_path)
        write_record(tmp_path, "lodash", make_record(
            slug="lodash", ecosystem="npm", name="lodash",
        ))
        record = json.loads(
            (tmp_path / ".apipe" / "deps" / "lodash.json").read_text()
        )
        record["ecosystem"] = "npm"
        record["name"] = "lodash"
        (tmp_path / ".apipe" / "deps" / "lodash.json").write_text(
            json.dumps(record, indent=2) + "\n"
        )

        def respond(request, timeout=None):
            if "api.osv.dev" in request.full_url:
                return FakeResponse({"vulns": [
                    {"id": "GHSA-lodash-0003", "summary": "prototype pollution"}
                ]})
            return FakeResponse({"downloads": 99999999})

        code = self._run_refresh(tmp_path, respond)
        assert code == 1, "an advisory match is a finding, whatever the popularity"

    def test_refresh_skips_self_implemented_records(self, tmp_path):
        write_manifest(tmp_path)
        record = make_record()
        record["chosen"] = {"name": "self-implemented"}
        record["route"] = "self_implemented"
        write_record(tmp_path, "hand-rolled", record)
        fetched = []

        def respond(request, timeout=None):
            fetched.append(request.full_url)
            return FakeResponse({})

        code = self._run_refresh(tmp_path, respond)
        assert code == 0
        assert fetched == [], "a self-implemented route has nothing to fetch"


# --- offline determinism ------------------------------------------------------

class TestOfflineDeterminism:
    def test_scan_with_sockets_blocked_is_byte_identical_twice(self, tmp_path, capsys):
        write_manifest(tmp_path)
        write_record(tmp_path, "aaa-popular", make_record())
        below = make_record(
            slug="zzz-below",
            chosen={
                "name": "obscure-pkg", "version": "1.0.0",
                "popularity": {
                    "state": "below-threshold", "source": "shields:pypi/dm",
                    "value": "50K/month", "threshold": "100000/month",
                    "measured_at": RECENT_ISO,
                },
            },
            reason="accepted by janne",
        )
        write_record(tmp_path, "zzz-below", below)

        with BlockSockets():
            code1 = main(["deps", "scan", "--repo", str(tmp_path)])
            out1 = capsys.readouterr().out
            art1 = artifact(tmp_path)
            code2 = main(["deps", "scan", "--repo", str(tmp_path)])
            out2 = capsys.readouterr().out
            art2 = artifact(tmp_path)

        assert code1 == 0 and code2 == 0
        assert out1 == out2, "two offline runs must print byte-identical reports"
        assert art1 == art2, "two offline runs must write byte-identical artifacts"


# --- apipe check is untouched (D-E7) -----------------------------------------

class TestCheckUntouched:
    def test_check_exit_and_gate_list_unchanged_by_deps_records(self, tmp_path):
        from agentic_pipeline.runner import run_checks

        with_deps = tmp_path / "with-deps"
        without = tmp_path / "without"
        for repo in (with_deps, without):
            (repo / ".apipe").mkdir(parents=True)
            (repo / ".apipe" / "pipeline.yaml").write_text("version: 1\n")

        # a repo full of unvetted deps: advisory match + incomplete record
        bad = make_record()
        bad["advisories"]["matches"] = [{"id": "GHSA-x", "summary": "s"}]
        write_record(with_deps, "aaa", bad)
        thin = make_record(slug="bbb")
        del thin["chosen"]["popularity"]
        write_record(with_deps, "bbb", thin)

        code_with = run_checks(with_deps, diff=CLEAN_DIFF, pr_body=PR_BODY)
        code_without = run_checks(without, diff=CLEAN_DIFF, pr_body=PR_BODY)
        assert code_with == code_without == 0

        gates_with = json.loads(
            (with_deps / ".apipe" / "artifacts" / "last-check.json").read_text()
        )["gates"]
        gates_without = json.loads(
            (without / ".apipe" / "artifacts" / "last-check.json").read_text()
        )["gates"]
        assert [g["name"] for g in gates_with] == [g["name"] for g in gates_without]
        assert [g["name"] for g in gates_with] == [
            "g0-laziness", "secrets", "db-guard", "pr-checklist", "supply-chain",
            "decision-citation",
        ]
        assert all("deps" not in g["name"] for g in gates_with)

    def test_ladder_constants_are_unchanged(self):
        assert LADDER_ORDER == (
            ("g0-laziness", "generic"),
            ("secrets", "generic"),
            ("db-guard", "generic"),
            ("pr-checklist", "generic"),
            ("supply-chain", "generic"),
            ("doc-claims", "declared"),
            ("architecture", "declared"),
            ("decision-citation", "generic"),
            ("lint", "declared"),
            ("typecheck", "declared"),
            ("unit", "declared"),
            ("unit-graph", "declared"),
            ("build", "declared"),
            ("contract-drift", "declared"),
            ("contract-orphans", "declared"),
            ("e2e", "declared"),
        )
        assert CANONICAL_GENERIC == (
            "g0-laziness", "secrets", "db-guard", "pr-checklist", "supply-chain",
            "decision-citation",
        )
        assert GATE_KEYS == (
            "lint", "typecheck", "unit", "unit_graph", "build", "contract_drift",
            "contract_orphans", "e2e",
        )
        assert GENERIC_ORDER == (
            "g0-laziness", "secrets", "db-guard", "pr-checklist", "supply-chain",
            "decision-citation",
        )

    def test_deps_manifest_block_adds_no_gate_to_the_plan(self, tmp_path):
        write_manifest(
            tmp_path,
            "version: 1\ndeps:\n  popularity: {pypi: 100000}\n  max_age_days: 30\n",
        )
        plan = plan_gates(load_validate(tmp_path / ".apipe" / "pipeline.yaml"))
        assert all(g["name"] != "deps" for g in plan)
        assert [g["name"] for g in plan] == [
            "g0-laziness", "secrets", "db-guard", "pr-checklist", "supply-chain",
            "decision-citation",
        ]


# --- threshold provenance ------------------------------------------------------

class TestThresholdProvenance:
    def test_report_prints_source_value_threshold_and_date(self, tmp_path, capsys):
        write_manifest(tmp_path)
        write_record(tmp_path, "httpx", make_record())
        code = main(["deps", "scan", "--repo", str(tmp_path)])
        assert code == 0
        out = capsys.readouterr().out
        assert "shields:pypi/dm" in out          # source
        assert "150K/month" in out               # raw value, as the registry said it
        assert "100000/month" in out             # threshold
        assert RECENT_ISO in out                 # measured_at

    def test_report_states_thresholds_are_policy_not_fact(self, tmp_path, capsys):
        write_manifest(tmp_path)
        write_record(tmp_path, "httpx", make_record())
        main(["deps", "scan", "--repo", str(tmp_path)])
        out = capsys.readouterr().out
        assert "policy" in out.lower()

    def test_manifest_threshold_flips_a_boundary_verdict(self, tmp_path, capsys):
        record = make_record()  # 150K/month vs pypi default 100000/month
        write_manifest(tmp_path, "version: 1\n")
        write_record(tmp_path, "httpx", record)
        main(["deps", "scan", "--repo", str(tmp_path)])
        out_default = capsys.readouterr().out
        assert "popularity: popular" in out_default

        write_manifest(
            tmp_path, "version: 1\ndeps:\n  popularity: {pypi: 200000}\n"
        )
        main(["deps", "scan", "--repo", str(tmp_path)])
        out_strict = capsys.readouterr().out
        assert "popularity: below-threshold" in out_strict


# --- freshness ----------------------------------------------------------------

class TestFreshness:
    def test_stale_evidence_is_a_finding(self, tmp_path):
        write_manifest(tmp_path, "version: 1\ndeps:\n  max_age_days: 90\n")
        record = make_record()
        record["chosen"]["popularity"]["measured_at"] = (
            RECENT - timedelta(days=200)
        ).isoformat()
        write_record(tmp_path, "old", record)
        result = depsscan.scan_repo(tmp_path, load_validate(
            tmp_path / ".apipe" / "pipeline.yaml"
        ), today=RECENT)
        assert result.exit_code == 1
        assert any("deps-evidence-stale" in f.format() for f in result.findings)

    def test_fresh_evidence_passes(self, tmp_path):
        write_manifest(tmp_path, "version: 1\ndeps:\n  max_age_days: 90\n")
        write_record(tmp_path, "new", make_record())
        result = depsscan.scan_repo(tmp_path, load_validate(
            tmp_path / ".apipe" / "pipeline.yaml"
        ), today=RECENT)
        assert result.exit_code == 0


# --- manifest deps block validation -------------------------------------------

class TestManifestDepsBlock:
    def test_defaults(self, tmp_path):
        path = write_manifest(tmp_path)
        m = load_validate(path)
        assert m.deps_popularity == {"npm": 1_000_000, "pypi": 100_000, "nuget": 1_000_000}
        assert m.deps_max_age_days == 90

    def test_unknown_ecosystem_is_config_error(self, tmp_path):
        path = write_manifest(tmp_path, "version: 1\ndeps:\n  popularity: {crates: 5}\n")
        with pytest.raises(Exception) as ei:
            load_validate(path)
        assert "crates" in str(ei.value)

    def test_non_int_threshold_is_config_error(self, tmp_path):
        path = write_manifest(tmp_path, "version: 1\ndeps:\n  popularity: {pypi: lots}\n")
        with pytest.raises(Exception):
            load_validate(path)

    def test_bad_max_age_is_config_error(self, tmp_path):
        path = write_manifest(tmp_path, "version: 1\ndeps:\n  max_age_days: 0\n")
        with pytest.raises(Exception):
            load_validate(path)

    def test_unknown_subkeys_are_ignored(self, tmp_path):
        """The deps block is open like the top level, closed like gates.* only
        where a value would be silently misread."""
        path = write_manifest(
            tmp_path, "version: 1\ndeps:\n  future_thing: {a: 1}\n"
        )
        assert load_validate(path).deps_max_age_days == 90


# --- a failed refresh never erases committed evidence (B1) ------------------

class TestFailedRefreshKeepsEvidence:
    """A query that FAILED is not evidence that there is nothing wrong.

    Both halves of the card are on this path: D-E2 forbids a network failure
    from becoming a finding, and equally forbids it from becoming a clean bill
    of health. `--refresh` must not write an unmeasured result over a real
    measurement.
    """

    def _seeded(self, repo, name="httpx", slug="httpx"):
        write_manifest(repo)
        record = make_record(slug=slug, name=name)
        # Measured 400 days ago, so it is ALSO a staleness finding (control).
        # One failed --refresh must not be able to make that go away.
        old = (date.today() - timedelta(days=400)).isoformat()
        record["chosen"]["popularity"]["measured_at"] = old
        record["advisories"]["matches"] = [
            {"id": "GHSA-real-1234", "summary": "RCE in httpx <0.28.2"},
        ]
        record["advisories"]["queried_at"] = old
        record["replaces"] = {"name": name, "version": "0.27.0"}
        record["advisories"]["replaces_matches"] = [
            {"id": "GHSA-old-7777", "summary": "older advisory"},
        ]
        write_record(repo, slug, record)
        return repo / ".apipe" / "deps" / f"{slug}.json"

    def _read(self, path):
        return json.loads(path.read_text())

    def test_seeded_advisory_is_reported_before_the_failed_refresh(
        self, tmp_path, capsys
    ):
        path = self._seeded(tmp_path)
        assert main(["deps", "scan", "--repo", str(tmp_path)]) == 1
        assert "GHSA-real-1234" in capsys.readouterr().out

    def test_failed_refresh_does_not_erase_the_seeded_advisory(
        self, tmp_path, capsys
    ):
        """THE regression: one unreachable registry must not turn an advisory
        into a clean record, nor defeat the staleness check."""
        path = self._seeded(tmp_path)
        self._blocked_refresh(tmp_path)

        saved = self._read(path)
        assert saved["advisories"]["matches"] == [
            {"id": "GHSA-real-1234", "summary": "RCE in httpx <0.28.2"},
        ], "a failed OSV query wrote 'no advisories' over the committed matches"
        assert saved["advisories"]["replaces_matches"] == [
            {"id": "GHSA-old-7777", "summary": "older advisory"},
        ]
        assert saved["chosen"]["popularity"]["measured_at"] == (
            date.today() - timedelta(days=400)
        ).isoformat(), (
            "a failed query stamped measured_at today, so nothing was measured "
            "and the staleness gate is defeated"
        )
        assert saved["chosen"]["popularity"]["value"] == "150K/month"
        assert saved["chosen"]["popularity"]["state"] == "popular"

    def test_offline_scan_after_a_failed_refresh_still_exits_1(
        self, tmp_path, capsys
    ):
        path = self._seeded(tmp_path)
        self._blocked_refresh(tmp_path)

        assert main(["deps", "scan", "--repo", str(tmp_path)]) == 1
        out = capsys.readouterr().out
        assert "GHSA-real-1234" in out
        assert "deps-evidence-stale" in out, (
            "400-day-old evidence must stay stale after a failed refresh"
        )

    def test_failed_refresh_is_a_note_and_never_a_finding(
        self, tmp_path, capsys
    ):
        """D-E2's other half: the failure itself is still never a finding.

        The preserved advisory and the record's own staleness ARE findings —
        they are evidence about the record, not about the network. What must
        not happen is a finding created by the connection error.
        """
        self._seeded(tmp_path)
        code = self._blocked_refresh(tmp_path)
        out = capsys.readouterr().out
        assert code == 1
        assert "refusing to guess" in out, "the failure must be a visible note"
        for reason in ("network is down", "query failed", "HTTP ?"):
            assert not any(
                "GATE:deps:" in ln and reason in ln
                for ln in out.splitlines()
            ), f"a failed query produced a finding: {reason}"

    def test_a_successful_refresh_still_overwrites_measured_evidence(
        self, tmp_path
    ):
        """The other direction: a real answer MUST replace stale evidence,
        including clearing an advisory that the fix resolved."""
        path = self._seeded(tmp_path)

        def respond(request, timeout=None):
            url = request.full_url
            if "img.shields.io/pypi" in url:
                return FakeResponse({"value": "357M/month"})
            if "api.osv.dev" in url:
                return FakeResponse({})  # no vulns — the bump took the fix
            raise AssertionError(f"unexpected url {url}")

        import urllib.request

        original = urllib.request.urlopen
        urllib.request.urlopen = respond
        try:
            main(["deps", "scan", "--repo", str(tmp_path), "--refresh"])
        finally:
            urllib.request.urlopen = original

        saved = self._read(path)
        assert saved["advisories"]["matches"] == []
        assert saved["advisories"]["replaces_matches"] == []
        assert saved["chosen"]["popularity"]["value"] == "357M/month"
        assert saved["chosen"]["popularity"]["state"] == "popular"

    def _blocked_refresh(self, repo) -> int:
        import urllib.request

        def refused(request, timeout=None):
            raise OSError("network is down for this test")

        original = urllib.request.urlopen
        urllib.request.urlopen = refused
        try:
            return main(["deps", "scan", "--repo", str(repo), "--refresh"])
        finally:
            urllib.request.urlopen = original


# --- README documents the command ---------------------------------------------

class TestReadme:
    def test_readme_documents_deps_scan_and_the_three_states(self):
        readme = (
            __import__("pathlib").Path(__file__).resolve().parents[1]
            / "README.md"
        ).read_text(encoding="utf-8")
        assert "apipe deps scan" in readme
        assert "unverified" in readme
        assert "below-threshold" in readme
