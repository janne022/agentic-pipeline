"""secrets gate: gitleaks-style scan on ADDED lines only (fixed patterns)."""

from hermes_pipeline.secrets import scan_secrets
from test_g0_diff import make_diff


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
