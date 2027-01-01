"""Read GitHub landing evidence without trusting the worker's worktree."""
from __future__ import annotations

import re
from urllib.parse import quote

from . import mergeauth


def _object(value):
    if not isinstance(value, dict):
        raise mergeauth.SourceError("malformed GitHub response")
    return value


def _path(value):
    if (not isinstance(value, str) or not value or "\x00" in value or value.startswith("/")
            or any(part in {"", ".", ".."} for part in value.split("/"))):
        raise mergeauth.SourceError("invalid repository path")
    return value


def verify_github_landing(repo: str, number: int, head: str, landing: str, branch: str,
                          present: list[str], deleted: list[str]) -> dict:
    """Check a merged PR and all of its changed paths in the tree at the landing commit.

    The landing commit must still be on the target branch; later commits to the
    target (even to the same paths) do not fail verification. This does not
    protect against later changes.
    """
    if not isinstance(repo, str) or not re.fullmatch(r"[A-Za-z0-9_.-]+/[A-Za-z0-9_.-]+", repo):
        raise mergeauth.SourceError("invalid repository")
    if (type(number) is not int or number <= 0 or not isinstance(branch, str) or not branch
            or not isinstance(head, str) or not re.fullmatch(r"[0-9a-f]{40}", head)
            or not isinstance(landing, str) or not re.fullmatch(r"[0-9a-f]{40}", landing)):
        raise mergeauth.SourceError("missing pull request or target branch")
    for path in present + deleted:
        _path(path)
    root = f"repos/{repo}"
    pull_endpoint = f"{root}/pulls/{number}"
    branch_endpoint = f"{root}/branches/{quote(branch, safe='')}"

    def pull_snapshot():
        pr = _object(mergeauth.gh_api(pull_endpoint))
        pr_head = _object(pr.get("head"))
        pr_base = _object(pr.get("base"))
        pr_repo = _object(pr_base.get("repo"))
        full_name = pr_repo.get("full_name")
        if (type(pr.get("number")) is not int or pr.get("number") != number or pr.get("state") != "closed"
                or pr.get("merged") is not True or pr.get("merge_commit_sha") != landing
                or pr_head.get("sha") != head or pr_base.get("ref") != branch
                or not isinstance(full_name, str) or full_name.lower() != repo.lower()
                or type(pr.get("changed_files")) is not int or not 0 < pr["changed_files"] <= 3000):
            raise mergeauth.SourceError("merged PR does not match the recorded head, target, or landing")
        return pr

    def target_tip():
        data = _object(mergeauth.gh_api(branch_endpoint))
        tip = _object(data.get("commit")).get("sha")
        if not isinstance(tip, str) or not re.fullmatch(r"[0-9a-f]{40}", tip):
            raise mergeauth.SourceError("target branch tip is unreadable")
        return tip

    pr = pull_snapshot()
    tip = target_tip()
    comparison = _object(mergeauth.gh_api(f"{root}/compare/{landing}...{tip}"))
    if (not isinstance(comparison.get("status"), str) or comparison.get("status") not in {"ahead", "identical"}
            or _object(comparison.get("base_commit")).get("sha") != landing
            or _object(comparison.get("merge_base_commit")).get("sha") != landing):
        raise mergeauth.SourceError("landing commit is not on the target branch")

    endpoint = f"{pull_endpoint}/files?per_page=100"
    files = mergeauth._array_rows(mergeauth._gh_api_pages(endpoint), endpoint,
                                   lambda row: row.get("filename") if isinstance(row.get("filename"), str) and row["filename"] else None)
    if len(files) != pr["changed_files"]:
        raise mergeauth.SourceError("incomplete PR file list")
    paths = set()
    for file in files:
        status = file.get("status")
        if not isinstance(status, str) or status not in {"added", "modified", "removed", "renamed", "copied", "changed", "unchanged"}:
            raise mergeauth.SourceError("unknown PR file status")
        paths.add(_path(file["filename"]))
        if status == "renamed":
            previous = file.get("previous_filename")
            if not isinstance(previous, str) or not previous:
                raise mergeauth.SourceError("renamed path is missing its original name")
            paths.add(_path(previous))

    def tree(revision):
        data = mergeauth.gh_api(f"{root}/git/trees/{revision}?recursive=1")
        if not isinstance(data, dict) or data.get("truncated") is not False or not isinstance(data.get("tree"), list):
            raise mergeauth.SourceError("tree is unreadable or truncated")
        entries = {}
        for entry in data["tree"]:
            if (not isinstance(entry, dict) or not isinstance(entry.get("path"), str)
                    or not entry["path"] or entry["path"] in entries or not isinstance(entry.get("mode"), str)
                    or not isinstance(entry.get("type"), str) or not isinstance(entry.get("sha"), str)
                    or not re.fullmatch(r"[0-9a-f]{40}", entry["sha"])):
                raise mergeauth.SourceError("malformed tree entry")
            _path(entry["path"])
            entries[entry["path"]] = (entry["mode"], entry["type"], entry["sha"])
        return entries

    source, target = tree(head), tree(landing)
    for file in files:
        path = file["filename"]
        if (file["status"] == "removed") != (path not in source):
            raise mergeauth.SourceError("PR file status does not match source tree")
    if any(source.get(path) != target.get(path) for path in paths):
        raise mergeauth.SourceError("changed content or deletion differs at the landing commit")
    if any(source.get(path, (None, None))[0:2] not in {("100644", "blob"), ("100755", "blob")}
           or target.get(path, (None, None))[0:2] not in {("100644", "blob"), ("100755", "blob")}
           for path in present):
        raise mergeauth.SourceError("expected file is absent on target")
    if any(path in source or path in target for path in deleted):
        raise mergeauth.SourceError("expected deletion remains on target")
    if target_tip() != tip or pull_snapshot() != pr:
        raise mergeauth.SourceError("target branch or PR changed during readback")
    merger = pr.get("merged_by")
    login = merger.get("login") if isinstance(merger, dict) else None
    return {"target_tip": tip, "changed_paths_checked": len(paths),
            **({"merged_by": login} if isinstance(login, str) and login else {})}
