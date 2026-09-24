"""db-guard gate (C5): destructive ops must target names matching db_guard.pattern."""

from hermes_pipeline.dbguard import scan_db_guard
from test_g0_diff import make_diff


class TestDbGuard:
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
