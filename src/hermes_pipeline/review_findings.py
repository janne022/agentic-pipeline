"""Structured qa-judge review findings: schema, vocabulary, harvest parser, report.

The harvest turns qa-judge verdict comments (free-form markdown) into verdict and
finding records. Labels (class, escaped_from, found_at, disposition) live in a
separate file so a reviewer can revise them without touching raw data.
"""
from __future__ import annotations

import json
import re
from collections import Counter, defaultdict
from pathlib import Path
from typing import Any, Iterable

CLASSES = (
    "spec-gap", "spec-ambiguity", "missing-negative-test", "test-weakening",
    "logic-bug", "integration-regression", "security", "fail-open", "docs-drift",
    "tooling-infra", "scope-creep", "other",
)
# Station vocabulary of the run trace (PR #267, run_trace.STATIONS). Duplicated here
# until #267 lands; unify with run_trace.STATIONS afterwards.
STATIONS = (
    "spec", "product-direction", "planner-contract", "spec-verification", "worker",
    "milestone-verification", "ci", "qa-review", "release", "gate", "pipeline-tooling",
)
PIPELINE_ORDER = (
    "spec", "product-direction", "planner-contract", "spec-verification", "worker",
    "gate", "milestone-verification", "ci", "qa-review", "release",
)
SEVERITIES = ("blocking", "advisory")
# "not-actioned" is an addition for the harvest: advisory text with no issue logged.
DISPOSITIONS = ("repaired-in-qa", "sent-back", "follow-up", "owner-decision", "not-actioned")
_GATE_RE = re.compile(r"gate:[a-z0-9][a-z0-9_-]{0,63}")


class FindingsError(ValueError):
    pass


def valid_station(value: Any) -> bool:
    return isinstance(value, str) and (value in STATIONS or bool(_GATE_RE.fullmatch(value)))


def _rank(station: str) -> int | None:
    base = "gate" if station.startswith("gate:") else station
    return PIPELINE_ORDER.index(base) if base in PIPELINE_ORDER else None


def validate_label(label: Any) -> list[str]:
    """Return a list of problems with one label record (empty when valid)."""
    if not isinstance(label, dict):
        return ["label is not an object"]
    errs = []
    if not isinstance(label.get("id"), str) or not label["id"]:
        errs.append("id missing")
    if label.get("class") not in CLASSES:
        errs.append(f"unknown class {label.get('class')!r}")
    for key in ("escaped_from", "found_at"):
        if not valid_station(label.get(key)):
            errs.append(f"unknown station for {key}: {label.get(key)!r}")
    if label.get("disposition") not in DISPOSITIONS:
        errs.append(f"unknown disposition {label.get('disposition')!r}")
    if "post_merge" in label and not isinstance(label["post_merge"], bool):
        errs.append("post_merge must be a bool")
    if not isinstance(label.get("rationale"), str) or not label["rationale"].strip():
        errs.append("rationale missing")
    return errs


def validate_dataset(findings: list[dict], labels: list[dict]) -> list[str]:
    """Validate labels, uniqueness and that every label refers to a finding."""
    ids = {f["id"] for f in findings}
    errs: list[str] = []
    seen: set[str] = set()
    for lab in labels:
        for e in validate_label(lab):
            errs.append(f"{lab.get('id')}: {e}")
        lid = lab.get("id") if isinstance(lab, dict) else None
        if lid in seen:
            errs.append(f"{lid}: duplicate label")
        seen.add(lid)
        if lid not in ids:
            errs.append(f"{lid}: label for unknown finding")
    return errs


# ---------------------------------------------------------------- parsing

_VERDICT_HEAD = re.compile(
    r"qa[- ]?judge|qa review|qa verdict|independent (?:targeted )?(?:qa )?review|"
    r"^\s*(?:approve|request[ _]changes)\b|^\*\*qa-judge", re.I)
_REQUEST = re.compile(r"request[ _]changes|not approved|changes requested", re.I)
_APPROVE = re.compile(r"\bapprove[ds]?\b", re.I)
_HEX = re.compile(r"\b([0-9a-f]{7,40})\b")
_ROUND = re.compile(r"round[ -]?(\d+)", re.I)
_REF = re.compile(r"(?<![\w/.])((?:[\w.\-]+/)*[\w.\-]+\.(?:py|md|yml|yaml|json|ts|tsx|js|cjs|mjs|sh|html|toml|tsv)):(\d+)(?:[-–](\d+))?")
_HEADER = re.compile(
    r"^\s*(?:#{1,4}\s*)?\**\s*(blocking|non-blocking|follow-ups?|advisory|nits?)\b\**\s*:?\**\s*(.*)$", re.I)
_BRACKET_BLOCK = re.compile(r"^\s*\*\*\[blocking\]\s*(.*?)\**\s*$", re.I)
_BOLD_HEAD = re.compile(r"^\s*(?:#{1,4}\s+|\*\*[^*]+\*\*\s*:?\s*$|\*\*[^*]+:\*\*)")
_ITEM = re.compile(r"^(?:[-*]\s+(?:\[[ xX]\]\s*)?|\d+[.)]\s+)(.*)$")
_NONE = re.compile(
    r"^(?:none|n/a|no blocking|0|findings?:\s*none|\(?(?:non-)?blocking\)?\W*$)(?:\b|$)", re.I)
_META = re.compile(r"^\s*(?:reviewer|reviewed (?:full )?head|head|base|task|pr)\b[^\n]*$", re.I | re.M)


def _late_rank(label: dict) -> int | None:
    if label.get("post_merge"):
        return len(PIPELINE_ORDER)
    return _rank(label["found_at"])


def _verdict_of(body: str) -> str | None:
    head = body[:400]
    if not _VERDICT_HEAD.search(head):
        return None
    first = body.strip().splitlines()[0] if body.strip() else ""
    for scope in (first, head):
        if _REQUEST.search(scope):
            return "REQUEST_CHANGES"
        if _APPROVE.search(scope):
            return "APPROVE"
    return None


def _clean(text: str) -> str:
    return re.sub(r"\s+", " ", text).strip()


MAX_TEXT = 480


def _trim(text: str) -> str:
    """Stored finding text is capped; the comment url holds the full text. `refs`
    come from the stored text."""
    if len(text) <= MAX_TEXT:
        return text
    return text[:MAX_TEXT].rsplit(" ", 1)[0] + " …"


def _refs(text: str) -> list[str]:
    out: list[str] = []
    for m in _REF.finditer(text):
        ref = f"{m.group(1)}:{m.group(2)}" + (f"-{m.group(3)}" if m.group(3) else "")
        if ref not in out:
            out.append(ref)
    return out


def _split_items(lines: list[str]) -> list[str]:
    """Top-level list items (with their indented continuation), else paragraphs."""
    items: list[list[str]] = []
    open_group = False  # an item ending in ':' absorbs the bullets that follow it
    for ln in lines:
        if not ln.strip():
            open_group = False
            continue
        m = _ITEM.match(ln)  # top-level only: no leading indent
        if m and items and open_group:
            items[-1].append(m.group(1))
        elif m:
            items.append([m.group(1)])
        elif items:
            items[-1].append(ln.strip())
        else:
            items.append([ln.strip()])
        if not (m and open_group):
            open_group = items[-1][-1].rstrip().endswith(":")
    texts = (_clean(" ".join(i)) for i in items)
    return [_trim(t) for t in texts if len(t) >= 20 and not t.startswith(("*(Posted", "(minor", "(added"))]


def parse_comment(body: str) -> dict | None:
    """Parse one comment body. Returns None when it is not a verdict comment,
    else {verdict, round, head, findings:[{severity, text, refs}]}."""
    body = body.replace("\\n", "\n") if "\n" not in body and "\\n" in body else body
    verdict = _verdict_of(body)
    if verdict is None:
        return None
    first = body.strip().splitlines()[0] if body.strip() else ""
    rm = _ROUND.search(first)
    head = None
    for m in _HEX.finditer(body[:700]):
        tok = m.group(1)
        if re.search(r"[a-f]", tok) and re.search(r"\d", tok):
            head = tok
            break
    sections: list[tuple] = []  # (severity, lines, one_finding)
    cur: tuple | None = None
    for ln in body.splitlines()[1:]:
        mb = _BRACKET_BLOCK.match(ln)
        if mb:
            cur = ("blocking", ["- " + mb.group(1) + ":"], True)
            sections.append(cur)
            continue
        mh = _HEADER.match(ln)
        if mh and not _ITEM.match(ln.strip()):
            kw = mh.group(1).lower()
            sev = "blocking" if kw == "blocking" else "advisory"
            rest = _clean(mh.group(2).replace("**", ""))
            if re.fullmatch(r"\([^)]*\)", rest):
                rest = ""
            cur = (sev, [], False)
            sections.append(cur)
            if rest:  # inline form: the section is this one line
                if not _NONE.match(rest):
                    if sev == "advisory" and "; " in rest:
                        cur[1].extend("- " + p for p in rest.split("; ") if p.strip())
                    else:
                        cur[1].append("- " + rest)
                cur = None
            continue
        if _BOLD_HEAD.match(ln) and not _ITEM.match(ln):
            cur = None
            continue
        if cur is not None:
            cur[1].append(ln)
    findings = []
    for sev, lines, single in sections:
        texts = [_trim(_clean(" ".join(ln.lstrip("- ") for ln in lines)))] if single else _split_items(lines)
        for text in texts:
            if _NONE.match(text):
                continue
            findings.append({"severity": sev, "text": text, "refs": _refs(text)})
    if not sections and verdict == "REQUEST_CHANGES":
        lines = body.strip().splitlines()
        rest = _clean(_META.sub("", "\n".join(lines[1:] if len(lines) > 1 else lines)))
        if rest and not _NONE.match(rest):
            findings.append({"severity": "blocking", "text": _trim(rest), "refs": _refs(rest)})
    return {"verdict": verdict, "round": int(rm.group(1)) if rm else None,
            "head": head, "findings": findings}


_FOLLOWUP_HEAD = re.compile(r"^follow-ups from (?:the )?(?:qa-judge )?(?:reviews? of )?(?:the )?#(\d+)", re.I)


def harvest(comments: Iterable[dict], min_pr: int = 120, max_pr: int = 268
            ) -> tuple[list[dict], list[dict], list[dict], list[dict]]:
    """Return (verdicts, findings, followups, unparsed) in stable order."""
    by_pr: dict[int, list[dict]] = defaultdict(list)
    followups: list[dict] = []
    unparsed: list[dict] = []
    for c in comments:
        url = c.get("html_url") or c.get("url") or ""
        num = int(str(c["issue_url"]).rsplit("/", 1)[1])
        body = c.get("body") or ""
        fm = _FOLLOWUP_HEAD.match(body.strip())
        if fm and "/issues/" in url:
            pr = int(fm.group(1))
            if min_pr <= pr <= max_pr:
                items = _split_items([ln for ln in body.splitlines()[1:]])
                followups.append({"pr": pr, "issue": num, "url": url,
                                  "created_at": c["created_at"], "items": items})
            continue
        if "/pull/" not in url or not (min_pr <= num <= max_pr):
            continue
        parsed = parse_comment(body)
        if parsed is None:
            continue
        parsed.update(pr=num, url=url, created_at=c["created_at"], cid=c.get("id", 0))
        by_pr[num].append(parsed)
    verdicts: list[dict] = []
    findings: list[dict] = []
    for pr in sorted(by_pr):
        for ordinal, p in enumerate(sorted(by_pr[pr], key=lambda x: (x["created_at"], x["cid"])), 1):
            vid = f"{pr}.{ordinal}"
            verdicts.append({"id": vid, "pr": pr, "ordinal": ordinal,
                             "round": p["round"] if p["round"] is not None else ordinal,
                             "head": p["head"][:12] if p["head"] else None, "verdict": p["verdict"], "url": p["url"],
                             "created_at": p["created_at"], "n_findings": len(p["findings"])})
            if p["verdict"] == "REQUEST_CHANGES" and not any(
                    f["severity"] == "blocking" for f in p["findings"]):
                unparsed.append({"verdict": vid, "url": p["url"],
                                 "reason": "REQUEST_CHANGES without a blocking finding"})
            for idx, f in enumerate(p["findings"], 1):
                findings.append({"id": f"{vid}.{idx}", "pr": pr, "verdict": vid,
                                 "round": verdicts[-1]["round"], "index": idx,
                                 "severity": f["severity"], "text": f["text"],
                                 "refs": f["refs"], "url": p["url"]})
    followups.sort(key=lambda x: (x["pr"], x["created_at"], x["issue"]))
    return verdicts, findings, followups, unparsed


# ---------------------------------------------------------------- io

def read_jsonl(path: Path) -> list[dict]:
    if not path.exists():
        return []
    return [json.loads(ln) for ln in path.read_text(encoding="utf-8").splitlines() if ln.strip()]


def write_jsonl(path: Path, rows: list[dict]) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text("".join(json.dumps(r, sort_keys=True, ensure_ascii=False) + "\n" for r in rows),
                    encoding="utf-8", newline="\n")


# ---------------------------------------------------------------- report

def build_report(verdicts: list[dict], findings: list[dict], labels: list[dict]) -> dict:
    lab = {x["id"]: x for x in labels}
    joined = [dict(f, **{k: v for k, v in lab[f["id"]].items() if k != "id"})
              for f in findings if f["id"] in lab]
    by_class = Counter(j["class"] for j in joined)
    by_station = Counter(j["escaped_from"] for j in joined)
    sev_class: dict[str, dict[str, int]] = {}
    for j in joined:
        sev_class.setdefault(j["class"], {"blocking": 0, "advisory": 0})[j["severity"]] += 1
    late = []
    for j in joined:
        a, b = _rank(j["escaped_from"]), _late_rank(j)
        if a is not None and b is not None and a < b:
            late.append(j)
    patterns: dict[tuple[str, str], list[int]] = defaultdict(list)
    for j in joined:
        patterns[(j["class"], j["escaped_from"])].append(j["pr"])
    top = sorted(patterns.items(), key=lambda kv: (-len(kv[1]), kv[0]))[:8]
    bpat: dict[tuple[str, str], list[int]] = defaultdict(list)
    for j in joined:
        if j["severity"] == "blocking":
            bpat[(j["class"], j["escaped_from"])].append(j["pr"])
    btop = sorted(bpat.items(), key=lambda kv: (-len(kv[1]), kv[0]))[:8]
    prs = defaultdict(list)
    for v in verdicts:
        prs[v["pr"]].append(v)
    rounds = Counter()
    first_approved = 0
    for pr, vs in prs.items():
        vs.sort(key=lambda v: v["ordinal"])
        n = next((i for i, v in enumerate(vs, 1) if v["verdict"] == "APPROVE"), len(vs))
        rounds[n] += 1
        if vs[0]["verdict"] == "APPROVE":
            first_approved += 1
    return {
        "verdicts": len(verdicts), "prs": len(prs), "findings": len(findings),
        "labelled": len(joined), "unlabelled": len(findings) - len(joined),
        "by_class": dict(sorted(by_class.items(), key=lambda kv: (-kv[1], kv[0]))),
        "by_escaped_from": dict(sorted(by_station.items(), key=lambda kv: (-kv[1], kv[0]))),
        "severity_by_class": {k: sev_class[k] for k in sorted(sev_class)},
        "found_late": {"count": len(late),
                       "by_escaped_from": dict(sorted(Counter(j["escaped_from"] for j in late).items()))},
        "top_patterns": [{"class": k[0], "escaped_from": k[1], "count": len(v),
                          "example_prs": sorted(set(v))[:5]} for k, v in top],
        "top_blocking_patterns": [{"class": k[0], "escaped_from": k[1], "count": len(v),
                                   "example_prs": sorted(set(v))[:5]} for k, v in btop],
        "rounds_to_approval": {str(k): rounds[k] for k in sorted(rounds)},
        "approved_round_1": {"prs": first_approved, "of": len(prs),
                             "share": round(first_approved / len(prs), 3) if prs else 0.0},
    }


def render_report(rep: dict) -> str:
    out = [f"verdicts: {rep['verdicts']} on {rep['prs']} PRs; findings: {rep['findings']} "
           f"({rep['labelled']} labelled, {rep['unlabelled']} unlabelled)", "", "by class:"]
    for k, v in rep["by_class"].items():
        sc = rep["severity_by_class"][k]
        out.append(f"  {k}: {v} (blocking {sc['blocking']}, advisory {sc['advisory']})")
    out += ["", "by escaped_from:"] + [f"  {k}: {v}" for k, v in rep["by_escaped_from"].items()]
    fl = rep["found_late"]
    out += ["", f"found late (escaped earlier than found): {fl['count']}"]
    out += [f"  {k}: {v}" for k, v in fl["by_escaped_from"].items()]
    out += ["", "top patterns (class / escaped_from):"]
    out += [f"  {p['count']}x {p['class']} / {p['escaped_from']}  e.g. "
            + ", ".join(f"#{n}" for n in p["example_prs"]) for p in rep["top_patterns"]]
    out += ["", "top blocking patterns:"]
    out += [f"  {p['count']}x {p['class']} / {p['escaped_from']}  e.g. "
            + ", ".join(f"#{n}" for n in p["example_prs"]) for p in rep["top_blocking_patterns"]]
    out += ["", "rounds to approval (PRs): "
            + ", ".join(f"{k}: {v}" for k, v in rep["rounds_to_approval"].items())]
    a = rep["approved_round_1"]
    out.append(f"approved in round 1: {a['prs']}/{a['of']} ({a['share']:.1%})")
    return "\n".join(out) + "\n"


def report_main(data_dir: Path, as_json: bool) -> int:
    verdicts = read_jsonl(data_dir / "verdicts.jsonl")
    findings = read_jsonl(data_dir / "raw.jsonl") + read_jsonl(data_dir / "manual.jsonl")
    labels = read_jsonl(data_dir / "labels.jsonl")
    errs = validate_dataset(findings, labels)
    if errs:
        for e in errs:
            print(f"invalid: {e}")
        return 1
    rep = build_report(verdicts, findings, labels)
    print(json.dumps(rep, sort_keys=True, indent=2) if as_json else render_report(rep), end="" if not as_json else "\n")
    return 0
