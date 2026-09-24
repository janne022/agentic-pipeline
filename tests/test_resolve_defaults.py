"""resolve_defaults: owner/name/default_branch from git (t_0b7d66f8 c7)."""

from hermes_pipeline.manifest import load_validate, resolve_defaults


class TestResolveDefaults:
    def test_https_remote_parsed(self, tmp_path, make_git_repo):
        repo = make_git_repo(remote_url="https://github.com/acme/widgets.git")
        m = load_validate(repo / ".hermes" / "pipeline.yaml")
        m = resolve_defaults(m, repo)
        assert m.owner == "acme"
        assert m.name == "widgets"

    def test_ssh_remote_parsed_and_git_suffix_stripped(self, tmp_path, make_git_repo):
        repo = make_git_repo(remote_url="git@github.com:acme/things.git")
        m = load_validate(repo / ".hermes" / "pipeline.yaml")
        m = resolve_defaults(m, repo)
        assert m.owner == "acme"
        assert m.name == "things"

    def test_manifest_values_win_over_git(self, tmp_path, make_git_repo):
        repo = make_git_repo(remote_url="https://github.com/acme/widgets.git")
        p = repo / ".hermes" / "pipeline.yaml"
        p.parent.mkdir(parents=True)
        p.write_text("version: 1\nrepo: { owner: other, name: repo2 }\n")
        m = load_validate(p)
        m = resolve_defaults(m, repo)
        assert m.owner == "other"
        assert m.name == "repo2"

    def test_default_branch_from_origin_head(self, tmp_path, make_git_repo):
        repo = make_git_repo(branch="trunk")
        m = load_validate(repo / ".hermes" / "pipeline.yaml")
        m = resolve_defaults(m, repo)
        assert m.default_branch == "trunk"

    def test_default_branch_falls_back_to_main(self, tmp_path, make_git_repo):
        repo = make_git_repo(branch="main")
        m = load_validate(repo / ".hermes" / "pipeline.yaml")
        m = resolve_defaults(m, repo)
        assert m.default_branch == "main"

    def test_no_remote_leaves_owner_none(self, tmp_path):
        import subprocess

        repo = tmp_path / "bare"
        repo.mkdir()
        subprocess.run(["git", "init", "-b", "main"], cwd=repo, check=True)
        m = load_validate(repo / ".hermes" / "pipeline.yaml")
        m = resolve_defaults(m, repo)
        assert m.owner is None
        assert m.name is None
