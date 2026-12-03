"""The manifest's optional `features:` list (part of #420)."""

from __future__ import annotations

import pytest

from agentic_pipeline.manifest import (
    FeatureDecl,
    ManifestError,
    load_validate,
    normalise_feature_name,
)


def _load(tmp_path, text: str):
    p = tmp_path / "pipeline.yaml"
    p.write_text(text, encoding="utf-8")
    return load_validate(p)


def test_no_features_key_behaves_as_before(tmp_path):
    assert _load(tmp_path, "version: 1\n").features == []
    assert _load(tmp_path, "version: 1\nfeatures:\n").features == []


def test_strings_and_mappings(tmp_path):
    m = _load(
        tmp_path,
        "features:\n"
        "  - Cart\n"
        "  - name: '  Payment   flow '\n"
        "    paths: [src/pay, ./docs/pay.md, features/pay.feature/]\n"
        "  - {name: Refund}\n",
    )
    assert m.features == [
        FeatureDecl("Cart", ()),
        FeatureDecl("Payment flow", ("src/pay", "docs/pay.md", "features/pay.feature")),
        FeatureDecl("Refund", ()),
    ]


@pytest.mark.parametrize(
    "body, needle",
    [
        ("features: Cart\n", "features: must be a list"),
        ("features: [3]\n", "features[0]: must be a name or a mapping"),
        ("features: ['']\n", "name must be a non-empty string"),
        ("features: ['   ']\n", "name must be a non-empty string"),
        ("features: [{paths: [a]}]\n", "name must be a non-empty string"),
        ("features: [{name: ''}]\n", "name must be a non-empty string"),
        ("features: [{name: A, colour: red}]\n", "features[0].colour: unknown key"),
        ("features: [{name: A, paths: a}]\n", "paths: must be a list"),
        ("features: [{name: A, paths: ['']}]\n", "paths[0]: must be a non-empty string"),
        ("features: [{name: A, paths: [3]}]\n", "paths[0]: must be a non-empty string"),
        ("features: [{name: A, paths: ['a\\b']}]\n", "must use '/' separators"),
        ("features: [{name: A, paths: ['/abs']}]\n", "must be relative"),
        ("features: [{name: A, paths: ['C:x']}]\n", "must be relative"),
        ("features: [{name: A, paths: ['a/*']}]\n", "must not contain glob characters"),
        ("features: [{name: A, paths: ['a/../b']}]\n", "must not contain '..'"),
        ("features: [{name: A, paths: ['.']}]\n", "names the repository root"),
        ("features: [{name: A, paths: [a, ./a/]}]\n", "is a duplicate entry"),
        ("features: [Cart, '  cart ']\n", "duplicates features[0]"),
        ("features: [Cart, {name: CART}]\n", "duplicates features[0]"),
    ],
)
def test_each_refused_form(tmp_path, body, needle):
    with pytest.raises(ManifestError) as err:
        _load(tmp_path, body)
    assert needle in "\n".join(err.value.errors)


def test_a_name_of_200_characters_is_accepted(tmp_path):
    assert _load(tmp_path, f"features: ['{'a' * 200}']\n").features[0].name == "a" * 200


@pytest.mark.parametrize(
    "body, needle",
    [
        ("features: ['" + "a" * 201 + "']\n", "name is 201 characters; at most 200"),
        ("features: ['" + "a" * 120_000 + "']\n", "at most 200 are allowed"),
        ("features: [{name: '" + "a" * 300 + "', paths: [x]}]\n", "at most 200 are allowed"),
        ('features: ["bad\\x00name"]\n', "name must not contain control characters"),
        ('features: ["bell\\x07"]\n', "name must not contain control characters"),
    ],
)
def test_long_or_control_names_are_refused_without_echoing_them(tmp_path, body, needle):
    with pytest.raises(ManifestError) as err:
        _load(tmp_path, body)
    text = "\n".join(err.value.errors)
    assert needle in text
    assert len(text) < 200


def test_whitespace_runs_do_not_count_toward_the_limit(tmp_path):
    spaced = "a" + " " * 500 + "b"
    assert _load(tmp_path, f"features: ['{spaced}']\n").features[0].name == "a b"


def test_vendored_messages_are_unchanged(tmp_path):
    with pytest.raises(ManifestError) as err:
        _load(tmp_path, "vendored: ['/abs', 'a/*', 'x/../y', '.', 'ok', 'ok']\n")
    assert err.value.errors == [
        "vendored[0]: '/abs' must be relative (no leading '/')",
        "vendored[1]: 'a/*' must not contain glob characters",
        "vendored[2]: 'x/../y' must not contain '..'",
        "vendored[3]: '.' names the repository root",
        "vendored[5]: 'ok' is a duplicate entry",
    ]


def test_normalise_collapses_case_and_whitespace():
    assert normalise_feature_name("  Add   TO\tCart ") == "add to cart"
