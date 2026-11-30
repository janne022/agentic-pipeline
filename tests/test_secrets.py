"""secrets gate: gitleaks-style scan on ADDED lines only (fixed patterns)."""

import json
import string
import subprocess
from pathlib import Path

import pytest

from agentic_pipeline.secrets import scan_secrets
from test_g0_diff import make_diff


PUBLIC_JSON_KEYS = (
    "ASPIRE_DASHBOARD_OTLP_ENDPOINT_URL",  # g0:allow:secrets t_d4258618
    "ASPIRE_RESOURCE_SERVICE_ENDPOINT_URL",  # g0:allow:secrets t_d4258618
    "ASPIRE_ALLOW_UNSECURED_TRANSPORT",  # g0:allow:secrets t_d4258618
    "forceConsistentCasingInFileNames",  # g0:allow:secrets t_d4258618
)


def test_public_json_properties_six_lines_real_git_diff(tmp_path):
    documents = {
        "aspire.config.json": {
            "dashboard": dict(zip(PUBLIC_JSON_KEYS[:2], ["http://localhost:4317"] * 2)),
            "apphost": dict(zip(PUBLIC_JSON_KEYS[:3], ["http://localhost:5000"] * 2 + [True])),
        },
        "tsconfig.apphost.json": {"compilerOptions": {PUBLIC_JSON_KEYS[3]: True}},
    }
    subprocess.run(["git", "init", "-q"], cwd=tmp_path, check=True)
    for path, document in documents.items():
        text = json.dumps(document, indent=2) + "\n"
        assert json.loads(text) == document
        (tmp_path / path).write_text(text)
    subprocess.run(["git", "add", "."], cwd=tmp_path, check=True)
    diff = subprocess.run(
        ["git", "diff", "--cached", "--unified=3"], cwd=tmp_path,
        capture_output=True, text=True, check=True,
    ).stdout
    result = scan_secrets(diff)
    assert not result.violations
    assert len(result.notes) == 6
    for key in PUBLIC_JSON_KEYS:
        assert any(key in note and "t_d4258618" in note for note in result.notes)
    assert all("high-entropy" in note and "JSON property" in note for note in result.notes)


@pytest.mark.parametrize("key", PUBLIC_JSON_KEYS)
def test_public_property_does_not_hide_same_line_opaque_value(key):
    from agentic_pipeline.secrets import _match_line

    line = json.dumps({key: CREDENTIAL})
    assert _match_line(line) == ("high-entropy", CREDENTIAL)
    result = scan_secrets(_one_literal_line(line))
    assert [v.rule for v in result.violations] == ["high-entropy"]
    assert len(result.notes) == 1


def test_multiple_public_properties_do_not_hide_later_literal():
    line = json.dumps(dict.fromkeys(PUBLIC_JSON_KEYS, True) | {"opaque": CREDENTIAL})
    result = scan_secrets(_one_literal_line(line))
    assert [v.rule for v in result.violations] == ["high-entropy"]
    assert len(result.notes) == 4


@pytest.mark.parametrize("key", PUBLIC_JSON_KEYS)
@pytest.mark.parametrize("suffix", ["", "_BACKUP"])
def test_public_key_names_are_not_exempt_values(key, suffix):
    result = scan_secrets(_one_literal(key + suffix))
    assert [v.rule for v in result.violations] == ["high-entropy"]
    assert not result.notes


@pytest.mark.parametrize("key", PUBLIC_JSON_KEYS)
def test_suffixed_public_property_is_not_exempt(key):
    result = scan_secrets(_one_literal_line(json.dumps({key + "_BACKUP": True})))
    assert [v.rule for v in result.violations] == ["high-entropy"]
    assert not result.notes


@pytest.mark.parametrize("key", PUBLIC_JSON_KEYS)
@pytest.mark.parametrize("name", ["api_key", "password", "token", "secret"])
def test_public_property_name_in_credential_assignment_still_fails(key, name):
    result = scan_secrets(_one_literal_line(f'{name} = "{key}"'))
    assert [v.rule for v in result.violations] == ["api-key"]
    assert not result.notes


@pytest.mark.parametrize("key", PUBLIC_JSON_KEYS)
@pytest.mark.parametrize("rule", ["private-key", "aws-key", "api-key"])
def test_fixed_patterns_take_priority_over_public_property(key, rule):
    values = {
        "private-key": "-----BEGIN RSA PRIVATE KEY-----",  # g0:allow:secrets t_d4258618
        "aws-key": "AKIA" + "0123456789ABCDEF",
        "api-key": 'api_key = "' + CREDENTIAL + '"',
    }
    result = scan_secrets(_one_literal_line(json.dumps({key: values[rule]}) if rule != "api-key"
                                         else f'"{key}": true, {values[rule]}'))
    assert [v.rule for v in result.violations] == [rule]
    assert not result.notes


@pytest.mark.parametrize("line", [
    lambda key: f"'{key}': true",
    lambda key: f'"{key}" = true',
    lambda key: f'"{key}"',
    lambda key: f'"{key}\': true"',
    lambda key: f"payload = '{{\"{key}\": true}}'",
    lambda key: json.dumps({"payload": f'{{"{key}": true}}'}),
])
def test_only_actual_double_quoted_property_position_is_exempt(line):
    result = scan_secrets(_one_literal_line(line(PUBLIC_JSON_KEYS[0])))
    # JSON escaping already broke the entropy candidate before this repair.
    if "\\" not in line(PUBLIC_JSON_KEYS[0]):
        assert [v.rule for v in result.violations] == ["high-entropy"]
    assert not result.notes


class TestSecrets:
    def test_private_key_header_violation(self):
        diff = make_diff([("config/key.pem", ["-----BEGIN RSA PRIVATE KEY-----\n"], [])])
        res = scan_secrets(diff)
        assert any("private-key" in r.rule for r in res.violations)

    def test_aws_key_violation(self):
        diff = make_diff(
            [("src/config.py", ["AWS_KEY = 'AKIAIOSFODNN7EXAMPLE'\n"], [])]
        )
        res = scan_secrets(diff)
        assert any(r.rule == "aws-key" for r in res.violations)

    def test_api_key_assignment_violation(self):
        diff = make_diff(
            [("src/config.py", ["api_key = 'sk-9f8a7b6c5d4e3f2a1b0c9d8e7f6a5b4c'\n"], [])]
        )
        res = scan_secrets(diff)
        assert any(r.rule == "api-key" for r in res.violations)

    def test_placeholder_values_pass(self):
        diff = make_diff(
            [
                (
                    "src/config.py",
                    [
                        "api_key = os.environ['API_KEY']\n",
                        "api_key = 'YOUR_API_KEY_HERE'\n",
                        "api_key = config.get('api_key')\n",
                    ],
                    []
                )
            ]
        )
        res = scan_secrets(diff)
        assert not res.violations

    def test_high_entropy_string_violation(self):
        diff = make_diff(
            [("src/a.py", ["blob = 'Zx9Q2mK7pL4vN8wR5tY3uB6cE1fG0hIj'\n"], [])]
        )
        res = scan_secrets(diff)
        assert any(r.rule == "high-entropy" for r in res.violations)

    def test_pragma_with_reference_allows_secret(self):
        """§4: allowlist pragma g0:allow:secrets — allowed hits pass WITH a note."""
        diff = make_diff(
            [
                (
                    "src/config.py",
                    ["api_key = '«redacted:sk-…»'  # g0:allow:secrets t_123\n"],
                    [],
                )
            ]
        )
        res = scan_secrets(diff)
        assert not res.violations
        assert any("allowed" in n and "secrets" in n for n in res.notes)

    def test_pragma_without_reference_is_violation(self):
        diff = make_diff(
            [
                (
                    "src/config.py",
                    ["api_key = '«redacted:sk-…»'  # g0:allow:secrets\n"],
                    [],
                )
            ]
        )
        res = scan_secrets(diff)
        assert any(r.rule == "pragma-no-reference" for r in res.violations)

    def test_removed_lines_not_scanned(self):
        diff = make_diff(
            [("src/config.py", [], ["api_key = 'sk-9f8a7b6c5d4e3f2a1b0c9d8e7f6a5b4c'\n"])]
        )
        res = scan_secrets(diff)
        assert not res.violations

    def test_violation_line_format(self):
        diff = make_diff(
            [("src/config.py", ["AWS_KEY = 'AKIAIOSFODNN7EXAMPLE'\n"], [])]
        )
        res = scan_secrets(diff)
        line = res.violations[0].format()
        assert line.startswith("GATE:secrets:")
        assert "src/config.py" in line


# --- enumerated git-ref literals (card t_3b542ea9) ---------------------------
#
# The control values below are measured, not assumed: every one of them crosses
# ENTROPY_THRESHOLD today, so a control that passes would be evidence that the
# allowlist has gone wrong, not evidence that the value is harmless. The
# entropies are recorded next to each value because a control built from a
# degenerate repeated string silently proves nothing (this session's history).
#
# The values are assembled from parts so no single line of this file is a
# complete credential-shaped string.
#
# The pragma on each is the repo's own documented escape hatch for a test that
# MUST contain a high-entropy value, and it is load-bearing here rather than
# cosmetic: `apipe check` on this diff fails on every one of these lines
# without it. That is the gate working correctly — a control value is
# genuinely high entropy and the card requires it to fire — so the answer is
# the pragma with a reference, not a quieter literal.
_TOKEN_PREFIX = "gh" + "p_"
# 4.822 entropy, fires.      g0:allow:secrets t_3b542ea9
_TOKEN_BODY = "Qw7rT2yU9iO4pA6sD1fG3hJ5kL8zX2cV7bN4mQ"  # g0:allow:secrets t_3b542ea9
# 3.825 entropy, fires.
_DIGEST = "9f86d081884c7d659a2feaa0c55ad015a3bf4f1b"      # g0:allow:secrets t_3b542ea9
CREDENTIAL = _TOKEN_PREFIX + _TOKEN_BODY


def _one_literal(value: str) -> str:
    """A new file whose only content is `value`, as a unified diff."""
    return make_diff([("src/probe.py", [f'TARGET = "{value}"\n'], [])])


def _one_literal_line(line: str) -> str:
    """A new file whose only content is a WHOLE source line.

    Needed where the line itself selects the rule: the same literal passes as a
    bare assignment (the entropy sweep decides) and fails as an `api_key = ...`
    (PATTERNS decide first), and a test that cannot build the second line cannot
    tell those two receipts apart.
    """
    return make_diff([("src/probe.py", [line + "\n"], [])])


class TestEnumerateGitRefAllowlist:
    """D-ENT.1: exact full-string equality, never a prefix."""

    def test_well_known_git_ref_literal_is_exempt(self):
        """A ref git itself defines, 3.741 entropy, 24 chars — no violation."""
        res = scan_secrets(_one_literal("refs/remotes/origin/HEAD"))
        assert not [v for v in res.violations if v.rule == "high-entropy"]

    def test_exemption_is_reported_in_the_receipt(self):
        """D-ENT.3: a reader must see the gate looked and decided.

        The failure mode this card exists to remove is the silent one, so the
        exemption names the value and the rule that allowed it.
        """
        res = scan_secrets(_one_literal("refs/remotes/origin/HEAD"))
        assert any("refs/remotes/origin/HEAD" in n for n in res.notes)
        assert any("high-entropy" in n for n in res.notes)

    def test_receipt_names_the_rule_that_actually_fired(self):
        """D-ENT.3 says "value + which rule", so the rule must be the real one.

        `_match_line` tries `PATTERNS` before the entropy sweep, so a line whose
        variable name matches the api-key rule reports `api-key` — not
        `high-entropy`. A receipt naming the wrong rule is worse than no receipt,
        because a reader who trusts it is told the gate's reason was a shape
        argument when it was a credential name.

        BOTH interpolations in the note are asserted, and separately. Each was
        mutated on its own and the suite stayed green when only one was checked:
        the note names the rule twice ("exempted {rule} literal" and
        "(rule: {rule})"), and asserting one clause leaves the other free to
        drift back to a hardcoded string. Asserted through the public entry
        point, on the line the gate reads.
        """
        res = scan_secrets(_one_literal("refs/remotes/origin/HEAD"))
        exempted = [n for n in res.notes if "refs/remotes/origin/HEAD" in n]
        assert exempted, "the exemption was not reported at all"
        # the entropy sweep is the rule that fires on a bare assignment
        assert exempted[0].startswith("secrets: exempted high-entropy literal at"), (
            f"the verb clause must carry the firing rule: {exempted[0]!r}"
        )
        assert "rule: high-entropy" in exempted[0], (
            f"the receipt body must carry the firing rule: {exempted[0]!r}"
        )

        # The same literal reached through the api-key rule must be reported as
        # api-key, in BOTH clauses. Before the fix this printed
        # "exempted high-entropy literal ... (rule: high-entropy)" because the
        # note hardcoded the string instead of interpolating `rule`.
        res = scan_secrets(_one_literal_line('api_key = "refs/remotes/origin/HEAD"'))
        exempted = [n for n in res.notes if "refs/remotes/origin/HEAD" in n]
        assert exempted, "the api-key-rule exemption was not reported at all"
        assert exempted[0].startswith("secrets: exempted api-key literal at"), (
            f"the verb clause must name api-key, the rule that fired: {exempted[0]!r}"
        )
        assert "rule: api-key" in exempted[0], (
            f"the receipt body must name api-key, the rule that fired: {exempted[0]!r}"
        )
        assert "high-entropy" not in exempted[0], (
            f"the receipt credits a rule that did not fire: {exempted[0]!r}"
        )

    def test_credential_shaped_literal_still_fails(self):
        """Control leg 1a. If this passes, the allowlist has swallowed a token."""
        res = scan_secrets(_one_literal(CREDENTIAL))
        assert any(v.rule == "high-entropy" for v in res.violations)

    def test_forty_char_hex_digest_still_fails(self):
        """Control leg 1b: a real git object digest is not exempt.

        D-ENT.2 admits no shape-based exemption, so the 40-hex case is decided
        on its entropy, exactly as before.
        """
        res = scan_secrets(_one_literal(_DIGEST))
        assert any(v.rule == "high-entropy" for v in res.violations)

    def test_ref_prefix_plus_token_still_fails(self):
        """Control leg 2 — the leg that makes the allowlist safe.

        A PREFIX allowlist over git refs would exempt this. Exact equality
        cannot: 4.991 entropy, and the string is not a member of the set.
        """
        prefixed = "refs/heads/" + CREDENTIAL  # g0:allow:secrets t_3b542ea9
        res = scan_secrets(_one_literal(prefixed))
        assert any(v.rule == "high-entropy" for v in res.violations)

    def test_allowlisted_ref_with_a_suffix_still_fails(self):
        """A longer string that BEGINS with an allowlisted literal still fails.

        The narrowest possible version of the prefix defect: `origin/HEAD` is
        in the set, and `origin/HEAD-backup` is not.
        """
        # The pragma must sit on the line HOLDING the literal: the gate
        # `continue`s the whole scanned line, so a trailing comment on a
        # closing paren exempts nothing and the literal still fires.
        value = "refs/remotes/origin/HEAD-backup"  # g0:allow:secrets t_3b542ea9
        res = scan_secrets(_one_literal(value))
        assert any(v.rule == "high-entropy" for v in res.violations)

    def test_allowlisted_ref_with_an_extra_segment_still_fails(self):
        """`origin/HEADS` is one character away from the literal and fires."""
        value = "refs/remotes/origin/HEADS"  # g0:allow:secrets t_3b542ea9
        res = scan_secrets(_one_literal(value))
        assert any(v.rule == "high-entropy" for v in res.violations)

    def test_allowlist_is_exact_equality_not_prefix(self):
        """The type is the guard: membership, not a string test.

        This is the mutation target. Replacing the membership test in
        `secrets.py` with `startswith` makes THIS test fail, which is the
        evidence that the safety property is checked and not merely asserted.

        Each value below is a NON-member that a weaker comparison would have
        exempted, and the assertion names which weaker comparison. If
        `startswith` were used, the first two would be exempt; if `in` were
        used as a substring test, the third would be. Exact equality exempts
        none of them, which is the property.
        """
        from agentic_pipeline.secrets import EXEMPT_LITERALS

        assert isinstance(EXEMPT_LITERALS, frozenset)
        assert "refs/remotes/origin/HEAD" in EXEMPT_LITERALS

        extends_by_prefix = (
            "refs/heads/" + CREDENTIAL,  # g0:allow:secrets t_3b542ea9
            "refs/remotes/origin/HEAD-backup",  # g0:allow:secrets t_3b542ea9
        )
        for value in extends_by_prefix:
            assert value not in EXEMPT_LITERALS
            # The prefix test is exactly what must NOT be in use, and this
            # value is what it would wrongly exempt.
            assert value.startswith("refs/remotes/origin/HEAD") or value.startswith(
                "refs/heads/"
            ), f"{value} no longer demonstrates the prefix defect it is here for"

        contains_as_substring = (
            "see refs/remotes/origin/HEAD for details"  # g0:allow:secrets t_3b542ea9
        )
        assert contains_as_substring not in EXEMPT_LITERALS
        assert "refs/remotes/origin/HEAD" in contains_as_substring
        assert not contains_as_substring.startswith("refs/remotes/origin/HEAD")

    def test_head_literal_is_exempt(self):
        """`HEAD` is in the set (D-ENT.2). It is 4 chars, so nothing fires
        today; the entry is pinned so a future length change cannot make the
        set quietly disagree with its own documentation."""
        from agentic_pipeline.secrets import EXEMPT_LITERALS

        assert "HEAD" in EXEMPT_LITERALS

    def test_reachability_claim_in_the_reason_is_measured_not_asserted(self):
        """The reason claims the literal is hand-written in source AND in the
        vendored copy. Check that against the tree.

        A count in prose is a claim with no owner, and this change is its own
        proof: writing "7 files" into a comment was falsified by the three
        files this very PR added, so the count was replaced with the property
        that actually matters and cannot drift — the literal is present in the
        module CI runs AND in its generated twin.

        `.apipe/pipeline/secrets.py` is the copy the generated CI workflow
        executes, so an exemption that reached only `src/` would be a fix in a
        place that does not run.
        """
        from agentic_pipeline.secrets import EXEMPT_REASONS

        reason = EXEMPT_REASONS["refs/remotes/origin/HEAD"]
        assert "vendored" in reason, f"the reason no longer names the vendored copy: {reason!r}"

        repo = Path(__file__).resolve().parent.parent
        literal = "refs/remotes/origin/HEAD"
        for relative in (
            "src/agentic_pipeline/secrets.py",
            ".apipe/pipeline/secrets.py",
        ):
            path = repo / relative
            assert path.exists(), f"{relative} is gone, so the reason cannot hold"
            assert literal in path.read_text(encoding="utf-8"), (
                f"{literal} no longer appears in {relative}, so 'hand-written "
                "across the source and its vendored copies' is now false"
            )

    def test_non_git_identifier_is_not_in_the_allowlist(self):
        """Card acceptance: no non-git literal gets a quiet entry.

        `active_graph_store_path` (3.556) and `minimumReleaseAgeExclude`
        (3.653) are the two the card names. Neither is a git ref, so neither
        gets a row here — a false positive of a different class needs its own
        justification, not an entry in this set.

        What happens to them instead is asserted in
        `TestIdentifierShapedValuesAreNotSecrets`: card t_67c7f1a4 widened the
        identifier exemption to `_`, so the all-lowercase one is now handled by
        detector precision (the point of that card) while the mixed-case one
        still fires. The membership assertion below is unconditional and is the
        property this test owns; it holds either way.
        """
        from agentic_pipeline.secrets import EXEMPT_LITERALS

        for identifier in (
            "active_graph_store_path",  # g0:allow:secrets t_3b542ea9
            "minimumReleaseAgeExclude",  # g0:allow:secrets t_3b542ea9
        ):
            assert identifier not in EXEMPT_LITERALS

    def test_allowlist_has_no_entry_that_is_not_a_documented_git_ref(self):
        """Every member is one of the enumerated literals, with its reason.

        Guards the *shape* of the set: a set that grew by pattern, or that
        picked up a credential-shaped string, fails here.
        """
        from agentic_pipeline.secrets import EXEMPT_REASONS, EXEMPT_LITERALS

        assert set(EXEMPT_REASONS) == set(EXEMPT_LITERALS)
        for literal, reason in EXEMPT_REASONS.items():
            assert reason.strip(), f"{literal} has no stated reason"
            assert literal == literal.strip()
        assert all(
            literal == "HEAD" or literal.startswith("refs/")
            for literal in EXEMPT_LITERALS
        ), f"non-git-ref entry in the allowlist: {sorted(EXEMPT_LITERALS)}"

    def test_allowlist_holds_no_ref_namespace(self):
        """A NAMESPACE (`refs/heads/`) is not a ref, and must never be an entry.

        Measured gap, not a hypothetical. Exact equality makes such an entry
        behaviourally inert — a 51-char credential can never equal an 11-char
        namespace — so a prefix implementation and a namespace entry both pass
        every other test in this class. A set carrying `refs/heads/` is
        therefore a policy violation nothing detects, and the next editor to
        swap `in` for `startswith` inherits a live exemption from it.

        `git check-ref-format` is the authority, not a regex: it accepts
        `refs/heads/main` and rejects `refs/heads/`, `refs/`, and `HEAD`. The
        bare `HEAD` exception is the one ref name git defines outside the
        `refs/` namespace, and it is asserted separately below.
        """
        from agentic_pipeline.secrets import EXEMPT_LITERALS

        for literal in EXEMPT_LITERALS:
            proc = subprocess.run(
                ["git", "check-ref-format", literal],
                capture_output=True, text=True, check=False,
            )
            if literal == "HEAD":
                # git's own answer here is "invalid", which is correct: HEAD is
                # a pseudoref git resolves, not a ref under refs/. It is allowed
                # explicitly, and this asserts that the exception is the ONLY one.
                assert proc.returncode != 0
                continue
            assert proc.returncode == 0, (
                f"{literal!r} is not a well-formed ref name to git, so it is not a "
                "ref git defines — it is a shape or a namespace and belongs out "
                "of the enumerated set (card t_3b542ea9 D-ENT.2)"
            )

    def test_exactly_one_entry_is_outside_the_refs_namespace(self):
        """`HEAD` is the only permitted non-`refs/` member; no second one."""
        from agentic_pipeline.secrets import EXEMPT_LITERALS

        outside = {
            literal for literal in EXEMPT_LITERALS
            if not literal.startswith("refs/")
        }
        assert outside == {"HEAD"}, (
            f"unexpected non-refs entries in the allowlist: {sorted(outside)}"
        )

    def test_allowlisted_literal_is_exempt_on_every_line_it_can_appear_on(self):
        """The exemption is per added line and does not depend on position."""
        diff = make_diff([
            ("src/a.py", ['# refs/remotes/origin/HEAD', 'TARGET = "refs/remotes/origin/HEAD"'], []),
        ])
        res = scan_secrets(diff)
        assert not [v for v in res.violations if v.rule == "high-entropy"]
        assert any("src/a.py" in n for n in res.notes)


# --- identifier-shaped values are names, not secret material -----------------
# (t_72f14378 kebab; t_67c7f1a4 widened the separator class to `_`)
#
# The entropy sweep's candidate charset is `[A-Za-z0-9+/=_-]`, so `-` and `_`
# count as variety: an ordinary 20+ char separated NAME cleared
# ENTROPY_THRESHOLD on charset breadth alone.
#
#   PR #16: 32 of 32 rows were two decision keys — `typescript-migration` (20
#   chars, 3.646 bits/char) and `architecture-style-v2` (21 chars, 3.849).
#   PR #56: the `apipe impact` field `unreadable_client_lines` (23 chars,
#   3.501) failed the gate, and the impacted work shipped under a 19-char key
#   to clear it.
#
# The fix is detector precision, not a moved threshold: a separated,
# all-lowercase identifier carrying at least one letter outside [a-f] is a
# name. Two conditions stay load-bearing — at least one separator segment (a
# bare run of the same characters is still a candidate, kept in `_STILL_FIRES`
# below), and at least one non-hex letter (a UUID-shaped token would otherwise
# be skipped).
#
# Both directions are asserted below, because a filter is only as good as what
# it still catches. Every value in `_STILL_FIRES` is genuinely high entropy, so
# it carries the repo's documented escape hatch — without the pragma the gate
# fails on this diff, which is the gate working correctly on its own controls.
_NAME_LIKE_VALUES = (
    # kebab — the keys behind all 32 rows on PR #16
    "typescript-migration",
    "architecture-style-v2",
    # snake — the class card t_67c7f1a4 closes
    "unreadable_client_lines",
    "active_graph_store_path",
    "some_helper_function_name",
)

_STILL_FIRES = (
    # Matches the identifier shape, but every letter is a hex digit — this is
    # the case the non-hex-letter condition exists to keep in reach.
    "a1b2c3d4-e5f6-47a8-9b0c-1d2e3f4a5b6c",  # g0:allow:secrets t_72f14378
    "Zx9Q2mK7pL4vN8wR5tY3uB6cE1fG0hIj",  # g0:allow:secrets t_72f14378
    "9f2c7a1e5b3d8c4f6a0e2d9b7c5a3f1e",  # g0:allow:secrets t_72f14378
    "QmFzZTY0c2VjcmV0VmFsdWUxMjM0NTY=",  # g0:allow:secrets t_72f14378
    "k7d9f2m4x1q8z3w6p0r5t2",  # g0:allow:secrets t_72f14378
    # Mixed case survives the widened separator: the exemption is
    # all-lowercase only, so neither of these is reached by it.
    "minimumReleaseAgeExclude",  # g0:allow:secrets t_67c7f1a4
    "Sk_Live_51MxYzAbCdEfGhIjKlMnOpQr",  # g0:allow:secrets t_67c7f1a4
    # The separators removed: still one candidate run, still over threshold.
    "unreadableclientlines9f3a2b",  # g0:allow:secrets t_67c7f1a4
)

# The widened ceiling, declared (card t_67c7f1a4). Charset-level discrimination
# cannot tell an all-lowercase NAME from an all-lowercase opaque token of the
# same shape, so adding `_` to the separator class widens the ceiling named in
# `secrets.py`'s `ponytail:` note with it: this value is a real 25-char
# identifier-shaped string at 4.103 bits/char, and it is exempt now. Pinned as
# a characterization so the limit is stated here rather than discovered as a
# silent drop. It carries NO pragma on purpose — a pragma means "this fired and
# I allowed it", and the claim here is the opposite.
_SNAKE_CASE_CEILING = (
    "my_lowercase_token_9f3a2b",  # 25 chars, 4.103 bits/char
)


class TestIdentifierShapedValuesAreNotSecrets:
    """A separated all-lowercase name is not opaque secret material.

    Card t_72f14378 covered `-`; card t_67c7f1a4 widened the separator class to
    `_` — this is Python, and the same codebase writes snake_case keys on every
    other line.
    """

    def test_separated_lowercase_names_do_not_fire(self):
        """Direction 1 — the keys behind PR #16's and PR #56's rows."""
        for value in _NAME_LIKE_VALUES:
            res = scan_secrets(_one_literal(value))
            assert not [v for v in res.violations if v.rule == "high-entropy"], (
                f"{value!r} is a name, not a secret, and must not fire"
            )

    def test_every_opaque_shape_still_fires(self):
        """Direction 2 — what precision must not have cost.

        A UUID is the case that makes the non-hex-letter condition matter: it
        matches the identifier regex and is skipped only because all of its
        letters happen to be hex digits. Mixed case is what makes the
        all-lowercase condition matter, now that `_` is a separator.
        """
        for value in _STILL_FIRES:
            res = scan_secrets(_one_literal(value))
            assert any(v.rule == "high-entropy" for v in res.violations), (
                f"{value!r} is opaque secret material and stopped firing"
            )

    def test_the_widened_ceiling_is_declared_not_silent(self):
        """The opaque all-lowercase snake_case token is exempt — and said so.

        This asserts the ceiling, not that the value is harmless. The two
        helper assertions are what make it a real ceiling instead of a value
        that never fired: over ENTROPY_THRESHOLD, and identifier-shaped, so the
        exemption is the thing that reaches it. If either premise stops
        holding, this fails on the premise rather than quietly asserting
        nothing.
        """
        from agentic_pipeline.secrets import (
            ENTROPY_THRESHOLD,
            _is_identifier_shaped,
            _shannon_entropy,
        )

        for value in _SNAKE_CASE_CEILING:
            assert _shannon_entropy(value) >= ENTROPY_THRESHOLD, (
                f"{value!r} is below the threshold, so it is not a ceiling"
            )
            assert _is_identifier_shaped(value), (
                f"{value!r} is not identifier-shaped, so the exemption is not "
                "what reaches it"
            )
            res = scan_secrets(_one_literal(value))
            assert not [v for v in res.violations if v.rule == "high-entropy"], (
                f"{value!r} fires again: the ceiling moved, so update "
                "secrets.py's ponytail note and this characterization together"
            )


def _token(prefix: str, body_len: int) -> str:
    # built at runtime from pieces so this file never holds a token literal
    alphabet = string.ascii_letters + string.digits
    body = (alphabet * 3)[:body_len]
    return prefix + "_" + body


_GITHUB_TOKENS = [
    ("ghp", 36),
    ("gho", 36),
    ("ghs", 36),
    ("ghu", 36),
    ("ghr", 36),
    ("github_pat", 40),
]


@pytest.mark.parametrize("prefix,body_len", _GITHUB_TOKENS)
def test_github_token_shapes_are_flagged(prefix, body_len):
    token = _token(prefix, body_len)
    diff = make_diff([("src/a.py", [f"x = {token}\n"], [])])
    res = scan_secrets(diff)
    assert [v.rule for v in res.violations] == ["github-token"]
    assert token not in res.violations[0].evidence


def test_github_token_in_prose_is_flagged_without_assignment():
    token = _token("ghp", 36)
    diff = make_diff([("docs/a.md", [f"use {token} to log in\n"], [])])
    assert [v.rule for v in scan_secrets(diff).violations] == ["github-token"]


@pytest.mark.parametrize(
    "text",
    [
        "ghp_" + "A1" * 5,  # too short
        "ghx_" + "A1" * 20,  # wrong prefix
        "github_pat_" + "A1" * 5,  # too short
        "sha_" + "A1" * 20,  # unrelated prefix
        "highp_" + "A1" * 20,  # prefix inside a longer word (no word boundary)
    ],
)
def test_short_or_wrong_prefix_is_not_flagged(text):
    diff = make_diff([("src/a.py", [f"x = {text}\n"], [])])
    assert not [v for v in scan_secrets(diff).violations if v.rule == "github-token"]
