"""db-guard gate (C5): destructive ops must target names matching db_guard.pattern."""

from pathlib import Path

import agentic_pipeline.dbguard as dbguard
from agentic_pipeline.dbguard import scan_db_guard
from test_g0_diff import make_diff

# Assembled, not written whole: this file is scanned by db-guard on every diff
# that touches it, and a bare op literal would be flagged in the gate's own
# test source (the same self-scan paradox that motivated the pragma escape).
_DROP = "DROP " + "DATABASE "


class TestDbGuard:
    def test_default_allows_only_delimited_test_or_ci_tokens(self):
        for name in ("test", "ci", "app_test", "test_app", "app_ci"):
            result = scan_db_guard(make_diff([("m/x.sql", [_DROP + name + ";\n"], [])]))
            assert not result.violations, name
        for name in ("city" + "_production", "contest", "production", "app_testimonial"):
            result = scan_db_guard(make_diff([("m/x.sql", [_DROP + name + ";\n"], [])]))
            assert any(v.rule == "db-name-guard" for v in result.violations), name

    def test_cli_database_flags_use_the_delimiter_safe_default(self):
        for flag in ("--database", "--db"):
            for name, allowed in (("app_test", True), ("city_production", False)):
                diff = make_diff(
                    [("scripts/reset.sh", [f"db " + f"reset {flag} {name}\n"], [])]
                )
                result = scan_db_guard(diff)
                assert not result.violations if allowed else any(
                    v.rule == "db-name-guard" for v in result.violations
                ), (flag, name)

    def test_database_url_uses_the_delimiter_safe_default(self):
        for name, allowed in (("app_ci", True), ("contest", False)):
            diff = make_diff(
                [("scripts/reset.sh", [f"DATABASE_URL=postgres://host/{name} db " + "reset\n"], [])]
            )
            result = scan_db_guard(diff)
            assert not result.violations if allowed else any(
                v.rule == "db-name-guard" for v in result.violations
            ), name

    def test_invalid_pattern_fails_closed(self):
        diff = make_diff([("m/x.sql", [_DROP + "prod;\n"], [])])
        result = scan_db_guard(diff, pattern="[")
        assert any(v.rule == "db-name-guard" for v in result.violations)

    def test_drop_database_on_nonmatching_name_violation(self):
        diff = make_diff([("migrations/01_drop.sql", ["DROP DATABASE skafferi;\n"], [])])
        res = scan_db_guard(diff, pattern="test|ci")
        assert any(r.rule == "db-name-guard" for r in res.violations)

    def test_drop_database_on_test_name_passes(self):
        diff = make_diff([("migrations/01_drop.sql", ["DROP DATABASE skafferi_ci;\n"], [])])
        res = scan_db_guard(diff, pattern="test|ci")
        assert not res.violations

    def test_drop_table_violation(self):
        diff = make_diff([("migrations/x.sql", ["DROP TABLE users;\n"], [])])
        res = scan_db_guard(diff, pattern="test|ci")
        assert any(r.rule == "db-name-guard" for r in res.violations)

    def test_truncate_and_drop_schema(self):
        diff = make_diff(
            [("m/x.sql", ["TRUNCATE orders;\n", "DROP SCHEMA shop;\n"], [])]
        )
        res = scan_db_guard(diff, pattern="test|ci")
        assert len([r for r in res.violations if r.rule == "db-name-guard"]) == 2

    def test_create_database_is_destructive_op(self):
        diff = make_diff([("m/x.sql", ["CREATE DATABASE production;\n"], [])])
        res = scan_db_guard(diff, pattern="test|ci")
        assert any(r.rule == "db-name-guard" for r in res.violations)

    def test_migrate_down_flagged(self):
        diff = make_diff([("scripts/reset.sh", ["./manage.py migrate --down\n"], [])])
        res = scan_db_guard(diff, pattern="test|ci")
        assert any(r.rule == "db-name-guard" for r in res.violations)

    def test_db_drop_and_db_reset_flags(self):
        diff = make_diff(
            [("scripts/reset.sh", ["bin/console db reset\n", "bin/console db drop\n"], [])]
        )
        res = scan_db_guard(diff, pattern="test|ci")
        assert len(res.violations) == 2

    def test_seed_fake_data_flagged(self):
        diff = make_diff([("scripts/seed.sh", ["bin/console seed-fake-data\n"], [])])
        res = scan_db_guard(diff, pattern="test|ci")
        assert any(r.rule == "db-name-guard" for r in res.violations)

    def test_name_from_database_url_env(self):
        # URL assignment alone is harmless; with a destructive op the URL's
        # last path segment is the extracted name.
        ok = make_diff(
            [("scripts/x.sh", ["DATABASE_URL=postgres://u:p@host/skafferi_ci\n"], [])]
        )
        res_ok = scan_db_guard(ok, pattern="test|ci")
        assert not res_ok.violations

        bad = make_diff(
            [
                (
                    "scripts/x.sh",
                    [
                        "DATABASE_URL=postgres://u:p@host/skafferi_prod "
                        "bin/console db reset\n"
                    ],
                    [],
                )
            ]
        )
        res = scan_db_guard(bad, pattern="test|ci")
        assert any(r.rule == "db-name-guard" for r in res.violations)

    def test_unparseable_name_is_violation(self):
        diff = make_diff([("m/x.sql", ["DROP DATABASE ;\n"], [])])
        res = scan_db_guard(diff, pattern="test|ci")
        assert any(r.rule == "db-name-unparseable" for r in res.violations)

    def test_custom_pattern(self):
        diff = make_diff([("m/x.sql", ["DROP DATABASE dev_scratch;\n"], [])])
        res = scan_db_guard(diff, pattern="test|ci|scratch")
        assert not res.violations

    def test_quoted_name(self):
        diff = make_diff([("m/x.sql", ['DROP DATABASE "skafferi_test";\n'], [])])
        res = scan_db_guard(diff, pattern="test|ci")
        assert not res.violations


_TRUNC = "TRUNC" + "ATE"


class TestDbGuardNonSqlContexts:
    """#308: a package name is not SQL, and a generated lockfile holds none."""

    # The exact pnpm-lock.yaml shape that failed janne022/andaluz-casa-nextjs.
    _PNPM_LINES = [
        "  semver-" + _TRUNC.lower() + "@3.0.0:\n",
        "    resolution: {integrity: sha512-abc}\n",
        "    engines: {node: '>=12'}\n",
    ]

    def test_pnpm_lockfile_line_is_skipped(self):
        res = scan_db_guard(make_diff([("pnpm-lock.yaml", self._PNPM_LINES, [])]))
        assert res.violations == []
        assert any("skipped package-manager lockfile pnpm-lock.yaml" in n for n in res.notes)

    def test_every_listed_lockfile_is_skipped_even_with_sql_text(self):
        line = _DROP + "prod;\n"
        for name in sorted(dbguard.LOCKFILES):
            for path in (name, "apps/web/" + name):
                res = scan_db_guard(make_diff([(path, [line], [])]))
                assert res.violations == [], path

    def test_lockfile_lookalike_is_still_scanned(self):
        for path in ("pnpm-lock.yaml.sql", "migrations/yarn.lock.sql", "my-pnpm-lock.yaml"):
            res = scan_db_guard(make_diff([(path, [_DROP + "prod;\n"], [])]))
            assert any(v.rule == "db-name-guard" for v in res.violations), path

    def test_hyphen_or_underscore_joined_identifier_is_not_an_op(self):
        lines = [
            '    "semver-' + _TRUNC.lower() + '": "^3.0.0",\n',
            "import t from '" + _TRUNC.lower() + "-text'\n",
            "require('lodash." + _TRUNC.lower() + "')\n",
            "load('" + _TRUNC.lower() + ".js')\n",
            "def " + _TRUNC.lower() + "_helper(x): pass\n",
            "def drop_table_helper(x): pass\n",
            "x = my_" + _TRUNC.lower() + "(s)\n",
        ]
        for line in lines:
            res = scan_db_guard(make_diff([("src/app.py", [line], [])]))
            assert res.violations == [], line

    def test_real_destructive_sql_is_still_flagged(self):
        cases = [
            ("migrations/0002.sql", _TRUNC + " orders;\n", "db-name-guard"),
            ("migrations/0002.sql", _TRUNC + " TABLE orders;\n", "db-name-guard"),
            ("migrations/0002.sql", "DROP " + "TABLE users;\n", "db-name-guard"),
            ("migrations/0002.sql", _DROP + "prod;\n", "db-name-guard"),
            ("src/db.py", 'cur.execute("' + _TRUNC + ' orders")\n', "db-name-guard"),
            ("src/db.py", 'cur.execute("' + _DROP + 'prod")\n', "db-name-guard"),
            ("src/db.ts", "await knex('orders')." + _TRUNC.lower() + "();\n", "db-name-unparseable"),
            ("src/db.ts", "await db." + _TRUNC.lower() + " ('orders');\n", "db-name-unparseable"),
            ("scripts/x.sh", "tool --" + _TRUNC.lower() + " orders\n", "db-name-guard"),
            ("migrations/0002.sql", "-- " + _TRUNC + " orders;\n", "db-name-guard"),
            ("migrations/0002.sql", "(" + _TRUNC + " orders);\n", "db-name-guard"),
        ]
        for path, line, rule in cases:
            res = scan_db_guard(make_diff([(path, [line], [])]), pattern="test|ci")
            assert any(v.rule == rule for v in res.violations), (line, res.violations)


class TestDbGuardAllowPragma:
    """`db-guard:allow:<rule> <reference>` per added line — g0's escape hatch.

    Motivated by the vendored-copy self-scan paradox (t_17e366ac): an adoptee's
    `.apipe/pipeline/dbguard.py` names the destructive-op keywords in its own
    docstring and op regex, so any diff touching the file failed db-guard on
    its own source with no way to record an escape.
    Fail-closed: a pragma without a reference is itself a violation.
    """

    def test_referenced_pragma_allows_the_line(self):
        diff = make_diff(
            [("m/x.sql", [_DROP + "prod;  # db-guard:allow:db-name-guard t_1234\n"], [])]
        )
        res = scan_db_guard(diff, pattern="test|ci")
        assert res.violations == []
        assert any("allowed db-name-guard" in n for n in res.notes)

    def test_referenceless_pragma_is_still_a_violation(self):
        diff = make_diff(
            [("m/x.sql", [_DROP + "prod;  # db-guard:allow:db-name-guard\n"], [])]
        )
        res = scan_db_guard(diff, pattern="test|ci")
        assert [v.rule for v in res.violations] == ["pragma-no-reference"]

    def test_pragma_for_another_rule_does_not_allow(self):
        diff = make_diff(
            [
                (
                    "m/x.sql",
                    [_DROP + "prod;  # db-guard:allow:db-name-unparseable t_1234\n"],
                    [],
                )
            ]
        )
        res = scan_db_guard(diff, pattern="test|ci")
        assert any(v.rule == "db-name-guard" for v in res.violations)

    def test_referenced_pragma_allows_the_unparseable_rule(self):
        diff = make_diff(
            [("m/x.sql", [_DROP + ";  # db-guard:allow:db-name-unparseable t_1234\n"], [])]
        )
        res = scan_db_guard(diff, pattern="test|ci")
        assert res.violations == []

    def test_referenced_pragma_allows_a_cli_op_with_no_target(self):
        diff = make_diff(
            [("scripts/reset.sh", ["./manage.py migrate --down  # db-guard:allow:db-name-guard t_1234\n"], [])]
        )
        res = scan_db_guard(diff, pattern="test|ci")
        assert res.violations == []

    def test_pragma_on_one_line_does_not_cover_another(self):
        diff = make_diff(
            [
                (
                    "m/x.sql",
                    [
                        _DROP + "prod;  # db-guard:allow:db-name-guard t_1234\n",
                        _DROP + "other_prod;\n",
                    ],
                    [],
                )
            ]
        )
        res = scan_db_guard(diff, pattern="test|ci")
        assert [v.line for v in res.violations] == [2]

    def test_vendored_source_does_not_self_flag(self):
        """Round-trip the module's own source as an all-added vendor diff."""
        src = Path(dbguard.__file__).read_text(encoding="utf-8")
        diff = make_diff([(".apipe/pipeline/dbguard.py", src.splitlines(), [])])
        res = scan_db_guard(diff, pattern="test|ci")
        assert res.violations == []
        assert res.notes  # the escapes are recorded, not silently dropped
