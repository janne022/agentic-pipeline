"""t_c5a1ec08 — .NET/MILTON support gaps.

Three verified defects, each with the fixture that reproduces it:

1. `hpipe ci-template` hardcoded `dotnet-version: '9.0.x'` regardless of the
   repo's target framework; a MILTON-shaped repo (net10.0) could not restore.
2. `hpipe init` proposed nothing for a .NET repo — `detect_markers()` had no
   csproj/slnx branch.
3. `supplychain.py` was JS-only and passed silently for a NuGet/uv lockfile.

No fixture in here is a copy of MILTON code; they mirror its LAYOUT
(`MILTON.slnx` at the root, `*.Tests.csproj`, `<TargetFramework>net10.0</TargetFramework>`).
"""

import json
import re
from pathlib import Path

import yaml

from hermes_pipeline import cli, runner
from hermes_pipeline.citemplate import SETUP_STACKS, _setup_steps, generate_workflow
from hermes_pipeline.init import detect_markers
from hermes_pipeline.manifest import load_validate
from hermes_pipeline.supplychain import check_supply_chain

ROOT = Path(__file__).resolve().parent.parent


def _manifest(tmp_path, stacks="[dotnet]"):
    d = tmp_path / ".hermes"
    d.mkdir(parents=True, exist_ok=True)
    p = d / "pipeline.yaml"
    p.write_text(f"version: 1\nstacks: {stacks}\n")
    return load_validate(p)


def _csproj(path: Path, tfm: str) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(
        '<Project Sdk="Microsoft.NET.Sdk">\n'
        f"  <TargetFramework>{tfm}</TargetFramework>\n"
        "</Project>\n"
    )


class TestDotnetSetupStep:
    """Gap 1: the emitted SDK version comes from the repo, never a guess."""

    def test_dotnet_tfm_net10_emits_dotnet_version_10(self, tmp_path):
        _csproj(tmp_path / "App" / "App.csproj", "net10.0")
        text = generate_workflow(_manifest(tmp_path), repo_root=tmp_path)
        assert "dotnet-version: '10.0.x'" in text

    def test_dotnet_mixed_tfms_emit_the_highest_declared(self, tmp_path):
        """net8.0 and net10.0 both declared -> the HIGHEST wins, asserted."""
        _csproj(tmp_path / "Legacy" / "Legacy.csproj", "net8.0")
        _csproj(tmp_path / "Modern" / "Modern.csproj", "net10.0")
        text = generate_workflow(_manifest(tmp_path), repo_root=tmp_path)
        assert "dotnet-version: '10.0.x'" in text
        assert "8.0.x" not in text

    def test_dotnet_without_csproj_or_global_json_emits_no_setup_dotnet(self, tmp_path):
        """No marker -> no setup-dotnet step. A guessed version is a red CI
        that looks like the repo's fault."""
        text = generate_workflow(_manifest(tmp_path), repo_root=tmp_path)
        assert "setup-dotnet" not in text
        assert "dotnet-version" not in text
        # it still checks out: the generic gates have a diff to read
        assert "actions/checkout" in text

    def test_globaljson_sdk_version_wins_over_csproj_tfm(self, tmp_path):
        (tmp_path / "global.json").write_text('{"sdk": {"version": "10.0.302"}}\n')
        _csproj(tmp_path / "App" / "App.csproj", "net8.0")
        text = generate_workflow(_manifest(tmp_path), repo_root=tmp_path)
        assert "dotnet-version: '10.0.x'" in text
        assert "8.0.x" not in text

    def test_globaljson_alone_names_the_sdk(self, tmp_path):
        (tmp_path / "global.json").write_text('{"sdk": {"version": "9.0.100"}}\n')
        text = generate_workflow(_manifest(tmp_path), repo_root=tmp_path)
        assert "dotnet-version: '9.0.x'" in text

    def test_ci_template_cli_reads_the_tfm_from_the_repo(self, tmp_path):
        """The CLI path (the one `hpipe ci-template --repo X` takes) too."""
        _csproj(tmp_path / "App" / "App.csproj", "net10.0")
        _manifest(tmp_path)
        assert cli.main(["ci-template", "--repo", str(tmp_path)]) == 0
        out = tmp_path / ".github" / "workflows" / "pipeline.yml"
        assert "dotnet-version: '10.0.x'" in out.read_text(encoding="utf-8")

    def test_empty_setup_steps_fall_back_to_checkout(self):
        # `_setup_steps` with no `repo_root` reads no workflow, so this is the
        # t_e14ae0d5 floor; an unknown stack still gets a real checkout.
        assert _setup_steps(["go"]) == ["      - uses: actions/checkout@v7"]


class TestDotnetMarkers:
    """Gap 2: `hpipe init` proposes real commands for a .NET repo."""

    def test_init_proposes_dotnet_build_and_test_from_the_solution(self, tmp_path):
        (tmp_path / "MILTON.slnx").write_text(
            "<Solution>\n  <Project Path=\"src/App/App.csproj\" />\n</Solution>\n"
        )
        _csproj(tmp_path / "src" / "App" / "App.csproj", "net10.0")
        _csproj(tmp_path / "src" / "App.Tests" / "App.Tests.csproj", "net10.0")
        m = detect_markers(tmp_path)
        assert m["build"] == "dotnet build MILTON.slnx"
        assert m["unit"] == "dotnet test MILTON.slnx"

    def test_csproj_without_a_test_project_proposes_no_test_command(self, tmp_path):
        _csproj(tmp_path / "Solo" / "Solo.csproj", "net10.0")
        m = detect_markers(tmp_path)
        assert m["build"].startswith("dotnet build ")
        assert "unit" not in m

    def test_sln_extension_is_accepted_too(self, tmp_path):
        (tmp_path / "App.sln").write_text("Microsoft Visual Studio Solution File\n")
        _csproj(tmp_path / "App" / "App.csproj", "net10.0")
        m = detect_markers(tmp_path)
        assert m["build"] == "dotnet build App.sln"

    def test_test_project_marked_by_property_not_name(self, tmp_path):
        """A test project that does not say `Tests` in its name still counts."""
        (tmp_path / "App.slnx").write_text("<Solution />\n")
        _csproj(tmp_path / "App" / "App.csproj", "net10.0")
        spec = tmp_path / "App" / "Spec" / "Spec.csproj"
        spec.parent.mkdir(parents=True, exist_ok=True)
        spec.write_text(
            '<Project Sdk="Microsoft.NET.Sdk">\n'
            "  <PropertyGroup>\n"
            "    <TargetFramework>net10.0</TargetFramework>\n"
            "    <IsTestProject>true</IsTestProject>\n"
            "  </PropertyGroup>\n"
            "</Project>\n"
        )
        m = detect_markers(tmp_path)
        assert m["unit"] == "dotnet test App.slnx"


class TestUncoveredEcosystemIsReported:
    """Gap 3: JS-only supply-chain must SAY it did not cover the repo."""

    def test_packages_lock_json_warns_naming_nuget(self, tmp_path):
        (tmp_path / "packages.lock.json").write_text("{}\n")
        res = check_supply_chain(tmp_path)
        assert not res.skipped
        assert res.violations == []
        joined = " ".join(res.warnings)
        assert "packages.lock.json" in joined
        assert "NuGet" in joined

    def test_uv_lock_warns_naming_uv(self, tmp_path):
        (tmp_path / "uv.lock").write_text("version = 1\n")
        res = check_supply_chain(tmp_path)
        assert not res.skipped
        assert res.violations == []
        joined = " ".join(res.warnings)
        assert "uv.lock" in joined
        assert "uv" in joined.lower()

    def test_no_lockfile_at_all_is_still_skipped(self, tmp_path):
        res = check_supply_chain(tmp_path)
        assert res.skipped
        assert res.warnings == []

    def test_js_cooldown_is_still_enforced(self, tmp_path):
        (tmp_path / "pnpm-lock.yaml").write_text("")
        res = check_supply_chain(tmp_path)
        assert [v.rule for v in res.violations] == ["cooldown-missing"]

    def test_runner_warns_and_still_exits_zero(self, tmp_path):
        """Advisory, not a new blocking rule: WARN status, exit 0."""
        (tmp_path / "packages.lock.json").write_text("{}\n")
        code = runner.run_checks(tmp_path, only=["supply-chain"])
        artifact = json.loads(
            (tmp_path / ".hermes" / "artifacts" / "last-check.json").read_text()
        )
        assert code == 0, artifact
        gate = artifact["gates"][0]
        assert gate["name"] == "supply-chain"
        assert gate["status"] == "WARN", gate
        assert "NuGet" in " ".join(gate["warnings"]), gate


class TestReadmeStacksAgree:
    """Anti-drift guard: the README stack list is the emitted one."""

    def test_readme_stack_list_matches_setup_stacks(self):
        readme = (ROOT / "README.md").read_text(encoding="utf-8")
        section = readme.split("## Stacks", 1)[1].strip()
        paragraph = section.split("\n\n", 1)[0]
        listed = re.findall(r"`([a-z0-9-]+)`", paragraph)
        assert listed == list(SETUP_STACKS), paragraph

    def test_every_listed_stack_gets_a_real_setup_step(self, tmp_path):
        """Each listed stack emits an action beyond the checkout.

        `dotnet` is version-sourced, so the fixture declares an SDK; without
        one it correctly emits no setup step (asserted above).
        """
        (tmp_path / "global.json").write_text('{"sdk": {"version": "10.0.302"}}\n')
        for stack in SETUP_STACKS:
            steps = _setup_steps([stack], repo_root=tmp_path)
            assert steps != ["      - uses: actions/checkout@v7"], stack


class TestGeneratedWorkflowStillParses:
    def test_dotnet_workflow_is_valid_yaml(self, tmp_path):
        _csproj(tmp_path / "App" / "App.csproj", "net10.0")
        wf = yaml.safe_load(generate_workflow(_manifest(tmp_path), repo_root=tmp_path))
        dotnet_steps = [s for s in wf["jobs"]["g0-laziness"]["steps"]
                        if "setup-dotnet" in str(s)]
        assert dotnet_steps[0]["with"]["dotnet-version"] == "10.0.x"
