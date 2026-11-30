from copy import deepcopy

import pytest

from agentic_pipeline import landing, mergeauth

HEAD, LAND, TIP, BLOB = (c * 40 for c in "abcd")
REPO = "owner/repo"


@pytest.fixture
def github(monkeypatch):
    pr = {"number": 1, "state": "closed", "merged": True, "merge_commit_sha": LAND,
          "head": {"sha": HEAD}, "base": {"ref": "main", "repo": {"full_name": REPO}}, "changed_files": 2}
    files = [{"filename": "new.txt", "status": "added"}, {"filename": "old.txt", "status": "removed"}]
    tree = {"truncated": False, "tree": [{"path": "new.txt", "mode": "100644", "type": "blob", "sha": BLOB}]}
    data = {"pr": pr, "tip": TIP, "comparison": {"status": "ahead", "base_commit": {"sha": LAND},
            "merge_base_commit": {"sha": LAND}}, "files": files, "head_tree": deepcopy(tree), "target_tree": deepcopy(tree)}
    def api(endpoint):
        if endpoint.endswith("/pulls/1"): return deepcopy(data["pr"])
        if endpoint.endswith("/branches/main"): return {"commit": {"sha": data["tip"]}}
        if "/compare/" in endpoint: return deepcopy(data["comparison"])
        if f"/git/trees/{HEAD}?" in endpoint: return deepcopy(data["head_tree"])
        if f"/git/trees/{TIP}?" in endpoint: return deepcopy(data.get("tip_tree", data["target_tree"]))
        if f"/git/trees/{LAND}?" in endpoint: return deepcopy(data["target_tree"])
        raise AssertionError(endpoint)
    monkeypatch.setattr(mergeauth, "gh_api", api)
    monkeypatch.setattr(mergeauth, "_gh_api_pages", lambda endpoint: [deepcopy(data["files"])])
    return data


def run():
    return landing.verify_github_landing(REPO, 1, HEAD, LAND, "main", ["new.txt"], ["old.txt"])


def test_merged_content_and_deletion_are_verified(github):
    assert run() == {"target_tip": TIP, "changed_paths_checked": 2}


@pytest.mark.parametrize(("mode", "kind"), [("040000", "tree"), ("120000", "blob")])
def test_expected_file_must_be_a_regular_file(github, mode, kind):
    entry = {"path": "not-a-file", "mode": mode, "type": kind, "sha": BLOB}
    github["head_tree"]["tree"].append(entry)
    github["target_tree"]["tree"].append(deepcopy(entry))
    with pytest.raises(mergeauth.SourceError, match="expected file"):
        landing.verify_github_landing(REPO, 1, HEAD, LAND, "main", ["not-a-file"], [])


@pytest.mark.parametrize("mutate", [
    lambda d: d["pr"].update(merged=False),
    lambda d: d["pr"]["head"].update(sha=LAND),
    lambda d: d["pr"]["base"].update(ref="other"),
    lambda d: d["pr"].update(head=[]),
    lambda d: d["pr"]["base"].update(repo=[]),
    lambda d: d["pr"].update(merge_commit_sha=HEAD),
    lambda d: d["comparison"].update(status="diverged"),
    lambda d: d["comparison"].update(status=[]),
    lambda d: d["comparison"].update(merge_base_commit=[]),
    lambda d: d["files"].pop(),
    lambda d: d["files"][0].update(filename="../outside"),
    lambda d: d["files"][0].update(status=[]),
    lambda d: d["target_tree"].update(truncated=True),
    lambda d: d["target_tree"]["tree"][0].update(sha=HEAD),
    lambda d: d["target_tree"]["tree"].append({"path": "old.txt", "mode": "100644", "type": "blob", "sha": BLOB}),
    lambda d: (d["target_tree"].update(tree=[]), d["head_tree"].update(tree=[])),
])
def test_incomplete_or_mismatched_evidence_is_rejected(github, mutate):
    mutate(github)
    with pytest.raises(mergeauth.SourceError):
        run()


def test_renamed_file_requires_old_path_absent(github):
    github["pr"]["changed_files"] = 1
    github["files"] = [{"filename": "new.txt", "previous_filename": "old.txt", "status": "renamed"}]
    assert run()["changed_paths_checked"] == 2
    github["target_tree"]["tree"].append({"path": "old.txt", "mode": "100644", "type": "blob", "sha": BLOB})
    with pytest.raises(mergeauth.SourceError):
        run()


def test_branch_moving_during_readback_is_rejected(github, monkeypatch):
    original = mergeauth.gh_api
    count = 0
    def api(endpoint):
        nonlocal count
        if endpoint.endswith("/branches/main"):
            count += 1
            if count == 2:
                return {"commit": {"sha": HEAD}}
        return original(endpoint)
    monkeypatch.setattr(mergeauth, "gh_api", api)
    with pytest.raises(mergeauth.SourceError, match="changed during readback"):
        run()


def test_landing_verifies_after_later_commit_touches_same_path(github):
    later = deepcopy(github["target_tree"])
    later["tree"][0]["sha"] = HEAD
    github["tip_tree"] = later
    assert run() == {"target_tip": TIP, "changed_paths_checked": 2}
