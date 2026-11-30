"""#303: JS/TS test idioms must not trip empty-body, api-key or ui-native-confirm."""

from __future__ import annotations

from agentic_pipeline.g0 import g0_scan
from agentic_pipeline.secrets import scan_secrets
from test_g0_diff import make_diff

NOOP = "() => " + "{}"
SPY = 'vi.spyOn(console, "error").mockImplementation(' + NOOP + ")"
# built by concatenation so this file does not trip the secrets gate itself
KEY = "tok" + "en"


def _empty_body(path, line):
    res = g0_scan(make_diff([(path, [line], [])]))
    return [v for v in res.violations if v.rule == "empty-body"]


def _api_key(path, line):
    res = scan_secrets(make_diff([(path, [line], [])]))
    return [v for v in res.violations if v.rule == "api-key"]


def test_mock_noop_not_flagged_in_test_files():
    for path in ("web/a.test.tsx", "web/a.spec.ts", "web/__tests__/a.ts"):
        assert _empty_body(path, "  " + SPY + ";") == []
        assert _empty_body(path, "  const f = vi.fn(" + NOOP + ");") == []
        assert _empty_body(path, "  const f = jest.fn(" + NOOP + ");") == []
        assert _empty_body(path, "  m.mockImplementationOnce(" + NOOP + ");") == []


def test_other_empty_bodies_still_flagged():
    assert _empty_body("web/a.test.tsx", "  const f = " + NOOP + ";")
    assert _empty_body("web/a.test.tsx", "  run(" + NOOP + ");")
    assert _empty_body("web/a.ts", "  " + SPY + ";")
    assert _empty_body("web/a.ts", "  const f = vi.fn(" + NOOP + ");")


def test_placeholder_token_not_flagged_in_test_file():
    line = "  " + KEY + ': "captcha-token",'
    assert _api_key("web/route.test.ts", line) == []


def test_placeholder_token_still_flagged_elsewhere_or_when_not_placeholder():
    line = "  " + KEY + ': "captcha-token",'
    assert _api_key("web/route.ts", line)
    assert _api_key("web/route.test.ts", "  " + KEY + ': "captcha-token-1",')
    assert _api_key("web/route.test.ts", "  " + KEY + ': "Captcha-Token",')
    assert _api_key("web/route.test.ts", "  " + KEY + ': "' + "a-" * 10 + '",')
    assert _api_key("web/route.test.ts", "  " + KEY + ': "' + "sZ9xQ2mK" + "7vB4nR8tY1wE" + '",')


def _confirm_warnings(line):
    res = g0_scan(make_diff([("web/Foo.tsx", [line], [])]))
    return [w for w in res.warnings if w.rule == "ui-native-confirm"]


def test_alert_inside_string_literal_not_flagged():
    assert _confirm_warnings('const x = "<script>alert(1)</script>Hi";') == []
    assert _confirm_warnings("const x = '<b>confirm(</b>';") == []


def test_real_alert_call_still_flagged():
    assert _confirm_warnings("  alert(1);")
    assert _confirm_warnings('  alert("saved");')
    assert _confirm_warnings('  if (window.confirm("sure?")) go();')
