"""plan_gates: ordered gate plan (C3 ladder) consumed by runner + ci-template."""

from hermes_pipeline.manifest import load_validate, plan_gates

LADDER = [
    ("g0-laziness", "generic"),
    ("secrets", "generic"),
    ("db-guard", "generic"),
    ("pr-checklist", "generic"),
    ("supply-chain", "generic"),
    ("doc-claims", "declared"),
    ("decision-citation", "generic"),
    ("lint", "declared"),
    ("typecheck", "declared"),
    ("unit", "declared"),
    ("build", "declared"),
    ("contract-drift", "declared"),
    ("contract-orphans", "declared"),
    ("e2e", "declared"),
]


def write_manifest(tmp_path, text):
    p = tmp_path / ".hermes" / "pipeline.yaml"
    p.parent.mkdir(parents=True, exist_ok=True)
    p.write_text(text)
    return load_validate(p)


class TestPlanGates:
    def test_no_manifest_yields_five_generic_gates_in_ladder_order(self, tmp_path):
        m = load_validate(tmp_path / ".hermes" / "pipeline.yaml")
        plan = plan_gates(m)
        assert [(g["name"], g["kind"]) for g in plan] == [
            (n, k) for n, k in LADDER if k == "generic"
        ]

    def test_declared_gates_interleave_in_ladder_order(self, tmp_path):
        m = write_manifest(
            tmp_path,
            "version: 1\n"
            'gates:\n  unit: { cmd: "pytest -q" }\n  lint: { cmd: "ruff check ." }\n'
            '  e2e: { cmd: "pnpm test:e2e" }\n',
        )
        plan = plan_gates(m)
        names = [g["name"] for g in plan]
        assert names == [n for n, _ in LADDER if n in
                         {"g0-laziness", "secrets", "db-guard", "pr-checklist",
                          "supply-chain", "decision-citation", "lint", "unit", "e2e"}]

    def test_plan_entry_fields(self, tmp_path):
        m = write_manifest(
            tmp_path,
            "version: 1\n"
            'gates:\n  lint: { cmd: "ruff check .", workdir: "src", timeout_minutes: 7, env: {CI: "1"} }\n',
        )
        plan = {g["name"]: g for g in plan_gates(m)}
        lint = plan["lint"]
        assert lint["cmd"] == "ruff check ."
        assert lint["workdir"] == "src"
        assert lint["timeout_minutes"] == 7
        assert lint["env"] == {"CI": "1"}
        assert lint["required"] is True

    def test_generic_gate_defaults(self, tmp_path):
        m = write_manifest(tmp_path, "version: 1\n")
        plan = {g["name"]: g for g in plan_gates(m)}
        g0 = plan["g0-laziness"]
        assert g0["kind"] == "generic"
        assert g0["required"] is True
        assert g0["timeout_minutes"] == 15
        assert g0["workdir"] == "."
        # generic gates carry no user command; the engine implements them
        assert g0["cmd"] is None

    def test_contract_drift_maps_spec_fields(self, tmp_path):
        m = write_manifest(
            tmp_path,
            "version: 1\n"
            'gates:\n  contract_drift: { spec: "o.yaml", gen_cmd: "gen", check_cmd: "git diff --exit-code src/gen", fail_hint: "run gen" }\n',
        )
        plan = {g["name"]: g for g in plan_gates(m)}
        cd = plan["contract-drift"]
        assert cd["cmd"] == "gen"
        assert cd["spec"] == "o.yaml"
        assert cd["check_cmd"] == "git diff --exit-code src/gen"
        assert cd["fail_hint"] == "run gen"
