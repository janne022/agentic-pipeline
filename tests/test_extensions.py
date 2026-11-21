"""Per-repo extensions: schema, spine invariants and the effective flow (phase 1).

Design: docs/extending.md, decision `user-extensions`. Phase 1 validates and
reports; it wires nothing into the belt, the ladder or the role renderer, and
it says so (`wired: False` plus a `not wired` note) rather than skipping
silently.

Written by the planner before the implementation. Do not weaken these tests;
a test that looks wrong goes back to the planner.
"""

from __future__ import annotations

import json
from pathlib import Path

import pytest

from hermes_pipeline import agent_roles
from hermes_pipeline import extensions as ext
from hermes_pipeline.cli import main as hpipe
from hermes_pipeline.manifest import CANONICAL_GENERIC, ManifestError, load_validate

REPO = Path(__file__).resolve().parents[1]


def write(repo: Path, rel: str, text: str) -> Path:
    p = repo / rel
    p.parent.mkdir(parents=True, exist_ok=True)
    p.write_text(text, encoding="utf-8")
    return p


def manifest(repo: Path, body: str) -> Path:
    return write(repo, ".hermes/pipeline.yaml", "version: 1\n" + body)


def errors_of(repo: Path) -> list[str]:
    with pytest.raises(ext.ExtensionError) as ei:
        ext.load(repo)
    assert ei.value.errors, "ExtensionError must carry at least one message"
    return ei.value.errors


def joined(errors: list[str]) -> str:
    return "\n".join(errors)


# --------------------------------------------------------------------------
# Public surface
# --------------------------------------------------------------------------


def test_public_constants():
    assert ext.API_VERSION == 1
    assert ext.HOOK_POINTS == (
        "before_dispatch", "after_worker", "before_verify", "after_verify",
        "before_ci", "after_ci", "before_review", "after_review",
        "on_stop", "on_merge_decision",
    )
    assert ext.SLOTS == ("implementer", "reviewer", "verifier", "planner",
                         "researcher", "designer", "helper")
    assert ext.PORTS == ("worker", "verifier", "ci", "qa", "merge")
    assert ext.ON_FAIL == ("return_to_worker", "stop", "warn")
    assert ext.SPINE_GATES == CANONICAL_GENERIC
    assert issubclass(ext.ExtensionError, ValueError)


def test_every_builtin_role_has_a_slot():
    """A new built-in role must be classified before it ships."""
    names = set(agent_roles.load_manifest())
    assert set(ext.BUILTIN_SLOTS) == names
    assert ext.BUILTIN_SLOTS["qa-judge"] == "reviewer"
    assert ext.BUILTIN_SLOTS["spec-verifier"] == "verifier"
    assert ext.BUILTIN_SLOTS["backend-worker"] == "implementer"
    assert ext.BUILTIN_SLOTS["frontend-worker"] == "implementer"
    assert set(ext.BUILTIN_SLOTS.values()) <= set(ext.SLOTS)


# --------------------------------------------------------------------------
# No extensions: the built-in line
# --------------------------------------------------------------------------


def test_no_manifest_is_the_builtin_line(tmp_path):
    s = ext.load(tmp_path)
    assert s.custom_gates == {} and s.roles == {} and s.routing == []
    assert s.steps == [] and s.ports == {} and s.extensions == []
    flow = ext.effective_flow(tmp_path)
    assert flow["api_version"] == 1
    gates = {g["name"]: g for g in flow["gates"]}
    for name in CANONICAL_GENERIC:
        assert gates[name]["origin"] == "spine"
        assert gates[name]["wired"] is True
    assert {r["name"] for r in flow["roles"]} == set(agent_roles.load_manifest())
    assert all(r["origin"] == "builtin" for r in flow["roles"])
    # The routing the belt hard-codes today, expressed as rules.
    assert flow["routing"] == [
        {"id": "builtin-ui", "when": {"surfaces": ["ui"]}, "role": "frontend-worker",
         "tier": None, "origin": "builtin"},
        {"id": "builtin-default", "default": True, "role": "backend-worker",
         "tier": None, "origin": "builtin"},
    ]
    assert flow["steps"] == []
    assert flow["ports"] == {p: {"impl": "builtin", "origin": "builtin"} for p in ext.PORTS}
    assert flow["not_wired"] == []


def test_this_repo_manifest_is_valid_and_declared_gates_are_builtin():
    flow = ext.effective_flow(REPO)
    gates = {g["name"]: g for g in flow["gates"]}
    assert gates["unit"]["origin"] == "builtin"
    assert gates["unit-graph"]["origin"] == "builtin"
    assert [g["name"] for g in flow["gates"][:5]] == [
        "g0-laziness", "secrets", "db-guard", "pr-checklist", "supply-chain"]


# --------------------------------------------------------------------------
# Custom gates (validated in phase 1, run in phase 3)
# --------------------------------------------------------------------------


def test_custom_gate_is_placed_after_its_anchor_and_marked_not_wired(tmp_path):
    manifest(tmp_path, """
gates:
  unit: {cmd: "pytest -q"}
  custom:
    license-headers: {cmd: "python check.py", after: secrets}
    perf: {cmd: "python perf.py", after: license-headers, required: false, scope: repo}
""")
    flow = ext.effective_flow(tmp_path)
    names = [g["name"] for g in flow["gates"]]
    i = names.index("secrets")
    assert names[i + 1:i + 3] == ["license-headers", "perf"]
    lic = next(g for g in flow["gates"] if g["name"] == "license-headers")
    assert lic["origin"] == "user" and lic["wired"] is False
    assert lic["source"] == ".hermes/pipeline.yaml"
    assert lic["required"] is True
    assert any("gates.custom" in n for n in flow["not_wired"])


def test_custom_gate_without_after_goes_last(tmp_path):
    manifest(tmp_path, 'gates:\n  custom:\n    tail: {cmd: "true"}\n')
    assert ext.effective_flow(tmp_path)["gates"][-1]["name"] == "tail"


@pytest.mark.parametrize("name", list(CANONICAL_GENERIC) + ["unit", "doc-claims", "unit_graph"])
def test_custom_gate_may_not_take_a_builtin_name(tmp_path, name):
    manifest(tmp_path, f'gates:\n  custom:\n    {name}: {{cmd: "true"}}\n')
    assert any(name in e and "built-in" in e for e in errors_of(tmp_path))


@pytest.mark.parametrize("body, needle", [
    ('bad: {cmd: "true", after: nowhere}', "nowhere"),
    ('a: {cmd: "true", after: b}\n    b: {cmd: "true", after: a}', "cycle"),
    ('x: {cmd: ""}', "cmd"),
    ('x: {cmd: "a\\nb"}', "cmd"),
    ('x: {cmd: "true", scope: everything}', "scope"),
    ('x: {cmd: "true", timeout_minutes: 0}', "timeout_minutes"),
    ('x: {cmd: "true", colour: red}', "colour"),
    ('x: {cmd: "true", paths: "src/**"}', "paths"),
    ('Bad_Name: {cmd: "true"}', "Bad_Name"),
])
def test_custom_gate_schema_errors(tmp_path, body, needle):
    manifest(tmp_path, f"gates:\n  custom:\n    {body}\n")
    assert needle in joined(errors_of(tmp_path))


def test_hpipe_check_refuses_custom_gates_until_they_run(tmp_path):
    """Fail closed: a declared required gate is never silently skipped."""
    p = manifest(tmp_path, 'gates:\n  custom:\n    x: {cmd: "true"}\n')
    with pytest.raises(ManifestError) as ei:
        load_validate(p)
    assert any("gates.custom" in e and "not run" in e for e in ei.value.errors)


@pytest.mark.parametrize("section, body", [
    ("flow", "flow:\n  steps:\n    - {id: s, at: after_ci, run: x}\n"),
    ("ports", "ports:\n  ci: 'a:B'\n"),
    ("extensions", "extensions:\n  - {package: a}\n"),
])
def test_manifest_load_warns_for_declared_but_unwired_sections(tmp_path, section, body):
    """manifest.py is vendored into CI (pyyaml only), so it cannot import the
    extension loader. It warns and points at `hpipe ext validate` instead."""
    m = load_validate(manifest(tmp_path, body))
    assert any(w.startswith(section + ":") and "not wired" in w and "hpipe ext validate" in w
               for w in m.warnings)


def test_manifest_does_not_warn_about_roles_once_they_are_rendered(tmp_path):
    m = load_validate(manifest(tmp_path, "roles:\n  frontend-worker: {remove: true}\n"))
    assert not any(w.startswith("roles:") for w in m.warnings)


def test_manifest_stays_importable_without_the_package():
    src = (REPO / "src/hermes_pipeline/manifest.py").read_text(encoding="utf-8")
    assert "extensions" not in [line.split()[1].lstrip(".") for line in src.splitlines()
                                if line.startswith(("from .", "import "))]


# --------------------------------------------------------------------------
# Roles
# --------------------------------------------------------------------------


def test_new_role_extending_a_builtin_inherits_and_overrides(tmp_path):
    write(tmp_path, ".hermes/roles/db.md", "Do migrations.\n")
    manifest(tmp_path, """
roles:
  db-worker:
    slot: implementer
    extends: backend-worker
    description: "Implements schema migrations."
    body: .hermes/roles/db.md
    skills: [testing-integration]
""")
    flow = ext.effective_flow(tmp_path)
    db = next(r for r in flow["roles"] if r["name"] == "db-worker")
    base = agent_roles.load_manifest()["backend-worker"]
    assert db["origin"] == "user" and db["slot"] == "implementer"
    assert db["access"] == "write"
    assert db["tools"] == base["tools"]
    assert db["body"] == ".hermes/roles/db.md"
    assert db["skills"] == ["testing-integration"]
    assert db["wired"] is True  # rendered since phase 4


def test_append_and_remove_on_builtins(tmp_path):
    write(tmp_path, ".hermes/roles/house.md", "House rules.\n")
    manifest(tmp_path, """
roles:
  backend-worker: {append: .hermes/roles/house.md}
  frontend-worker: {remove: true}
""")
    flow = ext.effective_flow(tmp_path)
    names = {r["name"] for r in flow["roles"]}
    assert "frontend-worker" not in names
    assert flow["removed_roles"] == ["frontend-worker"]
    be = next(r for r in flow["roles"] if r["name"] == "backend-worker")
    assert be["origin"] == "builtin+user" and be["append"] == ".hermes/roles/house.md"
    # Removing frontend-worker also removes the built-in ui routing rule.
    assert [r["role"] for r in flow["routing"]] == ["backend-worker"]


def test_new_role_needs_slot_description_and_body_or_extends(tmp_path):
    manifest(tmp_path, "roles:\n  lone: {}\n")
    msg = joined(errors_of(tmp_path))
    assert "lone" in msg and "slot" in msg and "description" in msg


def test_new_role_without_extends_needs_access_and_tools(tmp_path):
    write(tmp_path, ".hermes/roles/a.md", "x\n")
    manifest(tmp_path, 'roles:\n  a: {slot: helper, description: "A", body: .hermes/roles/a.md}\n')
    msg = joined(errors_of(tmp_path))
    assert "access" in msg and "tools" in msg


@pytest.mark.parametrize("slot", ["reviewer", "verifier"])
def test_reviewer_and_verifier_roles_must_be_read_only(tmp_path, slot):
    write(tmp_path, ".hermes/roles/r.md", "x\n")
    manifest(tmp_path, f"""
roles:
  sec:
    slot: {slot}
    description: "Security review"
    access: write
    tools: [Read, Edit]
    body: .hermes/roles/r.md
""")
    assert "read-only" in joined(errors_of(tmp_path))


def test_reviewer_extending_a_writer_is_refused(tmp_path):
    manifest(tmp_path, 'roles:\n  rev: {slot: reviewer, extends: backend-worker, description: "R"}\n')
    assert "read-only" in joined(errors_of(tmp_path))


@pytest.mark.parametrize("tools, needle", [
    ("[Read, Agent]", "delegat"),
    ("[Read, Teleport]", "Teleport"),
    ("[Read, Write]", "read-only"),
])
def test_role_tool_rules_reuse_the_role_validator(tmp_path, tools, needle):
    write(tmp_path, ".hermes/roles/h.md", "x\n")
    manifest(tmp_path, f"""
roles:
  h: {{slot: helper, description: "H", access: read-only, tools: {tools}, body: .hermes/roles/h.md}}
""")
    assert needle in joined(errors_of(tmp_path))


def test_removing_the_last_reviewer_is_refused(tmp_path):
    manifest(tmp_path, "roles:\n  qa-judge: {remove: true}\n")
    msg = joined(errors_of(tmp_path))
    assert "reviewer" in msg and "spine" in msg


def test_qa_judge_can_be_replaced_by_another_reviewer(tmp_path):
    write(tmp_path, ".hermes/roles/r.md", "x\n")
    manifest(tmp_path, """
roles:
  qa-judge: {remove: true}
  strict-judge: {slot: reviewer, extends: qa-judge, description: "Stricter", body: .hermes/roles/r.md}
""")
    flow = ext.effective_flow(tmp_path)
    assert [r["name"] for r in flow["roles"] if r["slot"] == "reviewer"] == ["strict-judge"]


@pytest.mark.parametrize("victims, slot", [
    ("backend-worker: {remove: true}\n  frontend-worker: {remove: true}", "implementer"),
    ("spec-verifier: {remove: true}", "verifier"),
])
def test_slot_minimums_hold(tmp_path, victims, slot):
    manifest(tmp_path, f"roles:\n  {victims}\n")
    assert slot in joined(errors_of(tmp_path))


@pytest.mark.parametrize("path", ["../outside.md", "/etc/passwd", "docs/x.md", ".hermes/roles/missing.md",
                                  ".hermes/roles/x.txt"])
def test_role_body_paths_are_confined_to_hermes_roles(tmp_path, path):
    write(tmp_path, "docs/x.md", "x\n")
    write(tmp_path, ".hermes/roles/x.txt", "x\n")
    manifest(tmp_path, f'roles:\n  backend-worker: {{append: "{path}"}}\n')
    assert "append" in joined(errors_of(tmp_path))


def test_role_body_symlink_escape_is_refused(tmp_path):
    outside = write(tmp_path, "secret.md", "x\n")
    (tmp_path / ".hermes/roles").mkdir(parents=True)
    (tmp_path / ".hermes/roles/link.md").symlink_to(outside)
    manifest(tmp_path, "roles:\n  backend-worker: {append: .hermes/roles/link.md}\n")
    assert "append" in joined(errors_of(tmp_path))


@pytest.mark.parametrize("body, needle", [
    ("x: {slot: boss, extends: planner, description: D}", "boss"),
    ("x: {slot: helper, extends: nobody, description: D}", "nobody"),
    ("x: {slot: helper, extends: planner, description: D, flavour: y}", "flavour"),
    ("planner: {slot: helper}", "planner"),
    ("Bad_Name: {slot: helper, extends: planner, description: D}", "Bad_Name"),
    # YAML double quotes turn \\n into a real line break.
    ('x: {slot: helper, extends: planner, description: "a\\nb"}', "description"),
    ("x: {slot: helper, extends: planner, description: D, skills: nope}", "skills"),
])
def test_role_schema_errors(tmp_path, body, needle):
    manifest(tmp_path, f"roles:\n  {body}\n")
    assert needle in joined(errors_of(tmp_path))


# --------------------------------------------------------------------------
# Routing
# --------------------------------------------------------------------------


def test_user_routing_replaces_the_builtin_rules(tmp_path):
    manifest(tmp_path, """
flow:
  routing:
    - {when: {surfaces: [db]}, role: backend-worker, tier: strong}
    - {when: {risk: [high]}, role: backend-worker}
    - {default: frontend-worker}
""")
    r = ext.effective_flow(tmp_path)["routing"]
    assert [x["id"] for x in r] == ["rule-1", "rule-2", "default"]
    assert r[0] == {"id": "rule-1", "when": {"surfaces": ["db"]}, "role": "backend-worker",
                    "tier": "strong", "origin": "user"}
    assert r[2]["default"] is True and r[2]["role"] == "frontend-worker"


@pytest.mark.parametrize("rules, needle", [
    ("- {when: {surfaces: [db]}, role: backend-worker}", "default"),
    ("- {default: backend-worker}\n    - {when: {surfaces: [db]}, role: backend-worker}", "last"),
    ("- {default: backend-worker}\n    - {default: backend-worker}", "default"),
    ("- {when: {surfaces: [db]}, role: qa-judge}\n    - {default: backend-worker}", "implementer"),
    ("- {when: {surfaces: [db]}, role: ghost}\n    - {default: backend-worker}", "ghost"),
    ("- {when: {colour: [db]}, role: backend-worker}\n    - {default: backend-worker}", "colour"),
    ("- {when: {surfaces: db}, role: backend-worker}\n    - {default: backend-worker}", "surfaces"),
    ("- {when: {}, role: backend-worker}\n    - {default: backend-worker}", "when"),
    ("- {when: {surfaces: [db]}, role: backend-worker, tier: huge}\n    - {default: backend-worker}", "tier"),
])
def test_routing_schema_errors(tmp_path, rules, needle):
    manifest(tmp_path, f"flow:\n  routing:\n    {rules}\n")
    assert needle in joined(errors_of(tmp_path))


def test_routing_to_a_removed_role_is_refused(tmp_path):
    manifest(tmp_path, """
roles:
  frontend-worker: {remove: true}
flow:
  routing:
    - {when: {surfaces: [ui]}, role: frontend-worker}
    - {default: backend-worker}
""")
    assert "frontend-worker" in joined(errors_of(tmp_path))


# --------------------------------------------------------------------------
# Steps
# --------------------------------------------------------------------------


def test_steps_are_reported_with_kind_and_not_wired(tmp_path):
    write(tmp_path, ".hermes/roles/s.md", "x\n")
    manifest(tmp_path, """
roles:
  sec-reviewer: {slot: reviewer, extends: qa-judge, description: "Sec", body: .hermes/roles/s.md}
flow:
  steps:
    - {id: perf, at: after_verify, run: "python perf.py", when: {surfaces: [api]}, on_fail: return_to_worker}
    - {id: sec, at: before_review, role: sec-reviewer, on_fail: return_to_worker}
    - {id: notify, at: [on_stop, on_merge_decision], python: "my_ext.notify:hook"}
""")
    steps = ext.effective_flow(tmp_path)["steps"]
    assert [(s["id"], s["kind"], s["at"], s["on_fail"]) for s in steps] == [
        ("perf", "run", ["after_verify"], "return_to_worker"),
        ("sec", "role", ["before_review"], "return_to_worker"),
        ("notify", "python", ["on_stop", "on_merge_decision"], "warn"),
    ]
    assert all(s["origin"] == "user" and s["wired"] is False for s in steps)


@pytest.mark.parametrize("step, needle", [
    ("{id: a, at: nowhere, run: x}", "nowhere"),
    ("{id: a, at: after_ci}", "exactly one"),
    ("{id: a, at: after_ci, run: x, python: 'm:f'}", "exactly one"),
    ("{id: a, at: after_ci, python: 'not a ref'}", "python"),
    ("{id: a, at: after_ci, builtin: labels.apply}", "labels.apply"),
    ("{id: a, at: after_ci, role: backend-worker}", "slot"),
    ("{id: a, at: after_ci, role: ghost}", "ghost"),
    ("{id: a, at: after_ci, run: x, on_fail: explode}", "on_fail"),
    ("{id: a, at: on_stop, run: x, on_fail: return_to_worker}", "on_stop"),
    ("{id: a, at: before_dispatch, run: x, on_fail: return_to_worker}", "before_dispatch"),
    ("{id: Bad_Id, at: after_ci, run: x}", "Bad_Id"),
    ("{id: a, at: after_ci, run: x, extra: 1}", "extra"),
    ("{id: a, at: [], run: x}", "at"),
])
def test_step_schema_errors(tmp_path, step, needle):
    manifest(tmp_path, f"flow:\n  steps:\n    - {step}\n")
    assert needle in joined(errors_of(tmp_path))


def test_step_ids_are_unique_and_may_not_shadow_gates(tmp_path):
    manifest(tmp_path, """
flow:
  steps:
    - {id: dup, at: after_ci, run: x}
    - {id: dup, at: after_ci, run: y}
    - {id: secrets, at: after_ci, run: z}
""")
    msg = joined(errors_of(tmp_path))
    assert "dup" in msg and "secrets" in msg


# --------------------------------------------------------------------------
# Ports and extension sources
# --------------------------------------------------------------------------


def test_port_from_a_declared_extension(tmp_path):
    write(tmp_path, ".hermes/extensions/my-ci/extension.yaml", "api_version: 1\nname: my-ci\n")
    manifest(tmp_path, """
extensions:
  - {package: hpipe-ext-gitlab}
  - {path: .hermes/extensions/my-ci}
ports:
  ci: "hpipe-ext-gitlab:GitLabCI"
  worker: "my-ci:Worker"
""")
    flow = ext.effective_flow(tmp_path)
    assert flow["ports"]["ci"] == {"impl": "hpipe-ext-gitlab:GitLabCI", "origin": "user"}
    assert flow["ports"]["worker"]["origin"] == "user"
    assert flow["ports"]["merge"] == {"impl": "builtin", "origin": "builtin"}
    assert [e["name"] for e in flow["extensions"]] == ["hpipe-ext-gitlab", "my-ci"]


@pytest.mark.parametrize("body, needle", [
    ('ports:\n  deploy: "x:Y"', "deploy"),
    ('ports:\n  ci: "undeclared:Thing"', "undeclared"),
    ('ports:\n  ci: "no-colon"', "ci"),
    ("extensions:\n  - {path: .hermes/extensions/absent}", "absent"),
    ("extensions:\n  - {path: ../elsewhere}", "path"),
    ("extensions:\n  - {package: 'not a name!'}", "package"),
    ("extensions:\n  - {package: a, path: .hermes/extensions/a}", "exactly one"),
    ("extensions:\n  - {package: a}\n  - {package: a}", "duplicate"),
])
def test_port_and_extension_errors(tmp_path, body, needle):
    manifest(tmp_path, body + "\n")
    assert needle in joined(errors_of(tmp_path))


def test_repo_local_extension_needs_matching_api_version(tmp_path):
    write(tmp_path, ".hermes/extensions/old/extension.yaml", "api_version: 0\nname: old\n")
    manifest(tmp_path, "extensions:\n  - {path: .hermes/extensions/old}\n")
    assert "api_version" in joined(errors_of(tmp_path))


# --------------------------------------------------------------------------
# Unknown sections fail closed; errors are collected, not first-only
# --------------------------------------------------------------------------


def test_unknown_flow_key_is_refused(tmp_path):
    manifest(tmp_path, "flow:\n  shortcuts: [skip-review]\n")
    assert "shortcuts" in joined(errors_of(tmp_path))


def test_all_errors_are_reported_at_once(tmp_path):
    manifest(tmp_path, """
roles:
  qa-judge: {remove: true}
flow:
  steps:
    - {id: a, at: nowhere, run: x}
ports:
  deploy: "x:Y"
""")
    msg = joined(errors_of(tmp_path))
    assert "reviewer" in msg and "nowhere" in msg and "deploy" in msg


def test_spine_gates_cannot_be_removed_or_made_optional(tmp_path):
    manifest(tmp_path, "gates:\n  custom:\n    x: {cmd: 'true'}\nremove_gates: [secrets]\n")
    # `remove_gates` is not a key the pipeline knows: there is no way to say it.
    assert "remove_gates" in joined(errors_of(tmp_path))


# --------------------------------------------------------------------------
# CLI
# --------------------------------------------------------------------------


def test_cli_ext_validate_ok(tmp_path, capsys):
    manifest(tmp_path, "")
    assert hpipe(["ext", "validate", "--repo", str(tmp_path)]) == 0
    assert "ok" in capsys.readouterr().out


def test_cli_ext_validate_prints_every_error_and_exits_2(tmp_path, capsys):
    manifest(tmp_path, "ports:\n  deploy: 'x:Y'\nflow:\n  steps:\n    - {id: a, at: nowhere, run: x}\n")
    assert hpipe(["ext", "validate", "--repo", str(tmp_path)]) == 2
    out = capsys.readouterr()
    text = out.out + out.err
    assert "deploy" in text and "nowhere" in text


def test_cli_ext_validate_lists_not_wired_sections(tmp_path, capsys):
    manifest(tmp_path, "flow:\n  steps:\n    - {id: a, at: after_ci, run: x}\n")
    assert hpipe(["ext", "validate", "--repo", str(tmp_path)]) == 0
    assert "not wired" in capsys.readouterr().out


def test_cli_flow_show_json_matches_effective_flow(tmp_path, capsys):
    manifest(tmp_path, 'gates:\n  custom:\n    x: {cmd: "true", after: secrets}\n')
    assert hpipe(["flow", "show", "--repo", str(tmp_path), "--json"]) == 0
    assert json.loads(capsys.readouterr().out) == ext.effective_flow(tmp_path)


def test_cli_flow_show_text_tags_origin(tmp_path, capsys):
    manifest(tmp_path, 'gates:\n  custom:\n    x: {cmd: "true", after: secrets}\n')
    assert hpipe(["flow", "show", "--repo", str(tmp_path)]) == 0
    out = capsys.readouterr().out
    assert "secrets" in out and "[spine]" in out and "[user]" in out
