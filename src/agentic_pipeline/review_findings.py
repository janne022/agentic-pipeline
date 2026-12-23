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

from . import run_trace
from .run_trace import STATIONS  # noqa: F401  (re-exported vocabulary)

CLASSES = (
    "spec-gap", "spec-ambiguity", "missing-negative-test", "test-weakening",
    "logic-bug", "integration-regression", "security", "fail-open", "docs-drift",
    "tooling-infra", "scope-creep", "other",
)
# Station vocabulary: single source is run_trace (PR #267).
PIPELINE_ORDER = (
    "spec", "product-direction", "planner-contract", "spec-verification", "worker",
    "gate", "milestone-verification", "ci", "qa-review", "release",
)
SEVERITIES = ("blocking", "advisory")
# "not-actioned" is an addition for the harvest: advisory text with no issue logged.
DISPOSITIONS = ("repaired-in-qa", "sent-back", "follow-up", "owner-decision", "not-actioned")


class FindingsError(ValueError):
    pass


valid_station = run_trace.valid_station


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


# ---------------------------------------------------------------- structured findings

FINDING_KEYS = ("id", "severity", "class", "escaped_from", "found_at", "disposition", "summary", "evidence")
# A defect dict carrying any of these keys claims the structured schema; dicts with only the
# legacy keys (defect_id, description, category) stay accepted as they were.
STRUCTURED_MARKERS = ("class", "escaped_from", "found_at", "disposition", "severity", "evidence", "summary")
_EVIDENCE = re.compile(r"[^\s:][^:\n]*:\d+(?:[-–]\d+)?")
# Optional finding-level evidence strength (#477), weakest to strongest: the strongest evidence
# the reviewer has for the finding. Missing is valid and counted as "unknown" by the report.
EVIDENCE_LEVELS = ("said", "line", "reasoned", "ran", "reproduced")
_RAN_OR_ABOVE = EVIDENCE_LEVELS[EVIDENCE_LEVELS.index("ran"):]


def is_structured(defect: Any) -> bool:
    return isinstance(defect, dict) and any(k in defect for k in STRUCTURED_MARKERS)


def validate_finding(finding: Any) -> list[str]:
    """Problems with one structured finding (empty when valid)."""
    if not isinstance(finding, dict):
        return ["finding is not an object"]
    errs = []
    if not isinstance(finding.get("id"), str) or not finding["id"].strip():
        errs.append("id missing")
    if finding.get("severity") not in SEVERITIES:
        errs.append(f"unknown severity {finding.get('severity')!r}")
    if finding.get("class") not in CLASSES:
        errs.append(f"unknown class {finding.get('class')!r}")
    for key in ("escaped_from", "found_at"):
        if not valid_station(finding.get(key)):
            errs.append(f"unknown station for {key}: {finding.get(key)!r}")
    if finding.get("disposition") not in DISPOSITIONS:
        errs.append(f"unknown disposition {finding.get('disposition')!r}")
    if not isinstance(finding.get("summary"), str) or not finding["summary"].strip():
        errs.append("summary missing")
    ev = finding.get("evidence")
    if not isinstance(ev, list):
        errs.append("evidence must be a list of file:line strings")
    else:
        for item in ev:
            if not isinstance(item, str) or not _EVIDENCE.fullmatch(item.strip()):
                errs.append(f"evidence entry is not file:line: {item!r}")
    if "level" in finding and finding["level"] not in EVIDENCE_LEVELS:
        errs.append(f"unknown evidence level {finding['level']!r} (expected one of {', '.join(EVIDENCE_LEVELS)})")
    return errs


def validate_findings(findings: Any) -> list[str]:
    """Problems with a list of structured findings, each prefixed with its index."""
    if not isinstance(findings, list):
        return ["findings is not a list"]
    errs: list[str] = []
    seen: set[str] = set()
    for i, f in enumerate(findings):
        errs.extend(f"findings[{i}]: {e}" for e in validate_finding(f))
        fid = f.get("id") if isinstance(f, dict) else None
        if isinstance(fid, str) and fid in seen:
            errs.append(f"findings[{i}]: duplicate id {fid!r}")
        if isinstance(fid, str):
            seen.add(fid)
    return errs


_FENCE = re.compile(r"^[ \t]*```[ \t]*([^\n`]*)\n(.*?)^[ \t]*```[ \t]*$", re.S | re.M)


def _findings_blocks(text: str) -> list[str]:
    """Bodies of all fenced json blocks named `findings` (info string or preceding line)."""
    found: list[str] = []
    for m in _FENCE.finditer(text):
        info = m.group(1).strip().lower()
        if not info.startswith("json"):
            continue
        before = text[:m.start()].rstrip().splitlines()
        label = before[-1].lower() if before else ""
        if "findings" in info or "findings" in label:
            found.append(m.group(2))
    return found


def _findings_block(text: str) -> str | None:
    """Body of the last fenced json block named `findings` (info string or preceding line)."""
    blocks = _findings_blocks(text)
    return blocks[-1] if blocks else None


def parse_verdict_block(text: str) -> tuple[list[dict], bool]:
    """(findings, block_present). Raises FindingsError on invalid JSON or schema."""
    body = _findings_block(text)
    if body is None:
        return [], False
    def no_duplicates(pairs: list[tuple[str, Any]]) -> dict:
        out: dict = {}
        for key, value in pairs:
            if key in out:
                raise ValueError(f"duplicate key {key!r}")
            out[key] = value
        return out

    try:
        data = json.loads(body, object_pairs_hook=no_duplicates)
    except ValueError as exc:  # JSONDecodeError is a ValueError
        raise FindingsError(f"findings block is not valid JSON: {exc}") from exc
    except RecursionError:
        raise FindingsError("findings block is not valid JSON: nested too deeply") from None
    if isinstance(data, dict) and set(data) == {"findings"}:
        data = data["findings"]
    errs = validate_findings(data)
    if errs:
        raise FindingsError("findings block violates the schema: " + "; ".join(errs))
    return data, True


def parse_verdict_findings(text: str) -> list[dict]:
    """Validated findings of a verdict comment; [] when the block is missing
    (use parse_verdict_block to tell that apart from an empty list)."""
    return parse_verdict_block(text)[0]


REPORT_MAX_BYTES = 1024 * 1024
REPORT_VERDICTS = {"APPROVE": "APPROVED", "REQUEST_CHANGES": "DEFECTS_FOUND", "CANNOT_JUDGE": "INCONCLUSIVE"}


def report_to_review(data: bytes) -> tuple[str, str, list[dict]]:
    """(head_sha, controller verdict, defects) of a qa-judge report (the format of
    `apipe ticket check-report --role qa-judge`). Raises FindingsError, whose message says what to change.
    The rules stay in tickets.check_report and parse_verdict_block; this only maps their result."""
    from . import tickets
    if len(data) > REPORT_MAX_BYTES:
        raise FindingsError(f"report is {len(data)} bytes, over the {REPORT_MAX_BYTES} byte limit; send the final message only")
    try:
        text = data.decode("utf-8")
    except UnicodeDecodeError:
        raise FindingsError("report is not UTF-8; save it as UTF-8") from None
    try:
        text = tickets.check_report("qa-judge", text)
    except tickets.TicketError as exc:
        raise FindingsError(f"report does not pass `apipe ticket check-report --role qa-judge`:\n{exc}") from None
    blocks = _findings_blocks(text)
    if len(blocks) != 1:
        raise FindingsError(
            f"report has {len(blocks)} `json findings` blocks; it needs exactly one (use [] when there are no findings)")
    defects, _ = parse_verdict_block(text)
    scalar = {k: m.group(1).strip() for k in ("VERDICT", "HEAD")
              if (m := re.search(rf"^{k}[ \t]*:[ \t]*(.*)$", text, re.M))}
    verdict = REPORT_VERDICTS[scalar["VERDICT"]]
    blocking = _check_verdict_matches(scalar["VERDICT"], defects)
    # The text and the block must agree: every non-repaired blocking finding has its `[blocking]` line, and the text
    # has no more such lines than the block has blocking findings (a repaired-in-qa one may be left out of the text).
    lines = tickets.review_blocking_lines(text)
    open_blocking = sum(1 for f in blocking if f["disposition"] != "repaired-in-qa")
    if not open_blocking <= lines <= len(blocking):
        raise FindingsError(
            f"FINDINGS has {lines} `[blocking]` line(s) but the findings block has {len(blocking)} blocking finding(s)"
            f" ({open_blocking} not repaired-in-qa); make them agree (only a repaired-in-qa finding may be left out of FINDINGS)")
    return scalar["HEAD"], verdict, defects


def _check_verdict_matches(verdict: str, defects: list[dict]) -> list[dict]:
    """The blocking findings; raises when the verdict and the block contradict each other."""
    blocking = [f for f in defects if f["severity"] == "blocking"]
    if verdict == "APPROVE" and any(f["disposition"] != "repaired-in-qa" for f in blocking):
        raise FindingsError("VERDICT is APPROVE but the findings block has a blocking finding whose disposition is not "
                            "repaired-in-qa; change the verdict to REQUEST_CHANGES or the finding")
    if verdict == "REQUEST_CHANGES" and not blocking:
        raise FindingsError("VERDICT is REQUEST_CHANGES but the findings block has no blocking finding; add one or "
                            "change the verdict")
    return blocking


# ---------------------------------------------------------------- the PR comment

COMMENT_MAX_CHARS = 65536  # GitHub's limit for one comment
_VERDICT_LINE = re.compile(r"^[ \t#>*`]*VERDICT[ \t*`]*:(.*)$", re.M)
_HEAD_LINE = re.compile(r"^[ \t#>*`]*HEAD[ \t*`]*:(.*)$", re.M)
# The same lines behind a list marker, a table cell, a quote or emphasis, which `dev_mcp.last_verdict` and a reader
# take for the verdict too. Only a recognised value counts, so a sentence about the head is not one.
_WRAPPED = r"^(?:[^\w\n]|_|\d+[.)]|\[[xX]\])*{}[ \t*_`]*[:|][\W_]*({})(?![A-Za-z0-9])"
_WRAPPED_VERDICT = re.compile(_WRAPPED.format("VERDICT", r"APPROVE|REQUEST[ _\-]CHANGES|CANNOT[ _\-]JUDGE"), re.M | re.I)
_WRAPPED_HEAD = re.compile(_WRAPPED.format("HEAD", "[0-9a-f]{7,40}"), re.M | re.I)


def _normalise_verdict(value: str) -> str:
    return re.sub(r"[ \-]", "_", value.strip(" \t*`.").upper())


def verdict_comment(data: bytes, head: str) -> str:
    """The PR comment for a reviewer's report: verdict, full head, then the rest of the report as it is,
    the `json findings` block included. Raises FindingsError, whose message says what to change."""
    if not re.fullmatch(r"[0-9a-f]{40}", head):
        raise FindingsError("--head must be the full 40-hex head SHA of the pull request")
    if len(data) > REPORT_MAX_BYTES:
        raise FindingsError(f"report is {len(data)} bytes, over the {REPORT_MAX_BYTES} byte limit")
    try:
        text = data.decode("utf-8-sig")
    except UnicodeDecodeError:
        raise FindingsError("report is not UTF-8; save it as UTF-8") from None
    text = text.replace("\r\n", "\n").replace("\r", "\n")
    blocks = _findings_blocks(text)
    if len(blocks) != 1:
        raise FindingsError(
            f"report has {len(blocks)} `json findings` blocks; it needs exactly one (use [] when there are no findings)")
    defects, _ = parse_verdict_block(text)
    verdicts = {_normalise_verdict(m.group(1)) for m in _VERDICT_LINE.finditer(text)}
    if not verdicts:
        raise FindingsError("report has no VERDICT line")
    verdicts |= {_normalise_verdict(m.group(1)) for m in _WRAPPED_VERDICT.finditer(text)}
    if len(verdicts) > 1:
        raise FindingsError(f"report has contradicting VERDICT lines: {', '.join(sorted(verdicts))}")
    verdict = verdicts.pop()
    if verdict not in REPORT_VERDICTS:
        raise FindingsError(f"unknown VERDICT {verdict!r} (expected {', '.join(REPORT_VERDICTS)})")
    heads = {m.group(1).strip(" \t*`.") for m in _HEAD_LINE.finditer(text)}
    if not heads:
        raise FindingsError("report has no HEAD line")
    if len(heads) > 1:
        raise FindingsError("report names more than one HEAD")
    named = heads.pop()
    if not re.fullmatch(r"[0-9a-f]{40}", named):
        raise FindingsError(f"report HEAD {named!r} is not a full 40-hex SHA")
    if named != head:
        raise FindingsError(f"report HEAD {named} is not the head given with --head ({head}); review the current head")
    others = sorted({m.group(1) for m in _WRAPPED_HEAD.finditer(text) if not head.startswith(m.group(1).lower())})
    if others:
        raise FindingsError(f"report names more than one HEAD: {head} and {', '.join(others)}")
    _check_verdict_matches(verdict, defects)
    rest = _HEAD_LINE.sub("\x00", _VERDICT_LINE.sub("\x00", text))
    rest = rest.replace("\x00\n", "").replace("\x00", "").strip("\n")
    out = f"## qa-judge verdict\n\nVERDICT: {verdict}\nHEAD: {head}\n\n{rest}\n"
    if len(out) > COMMENT_MAX_CHARS:
        raise FindingsError(f"comment is {len(out)} characters, over GitHub's {COMMENT_MAX_CHARS}; shorten the evidence")
    return out


def validate_defects(defects: Any) -> list[str]:
    """Problems with the structured entries of a controller `defects` list. Strings and
    legacy dicts (no schema keys) are accepted unchanged; dicts claiming the schema must be valid."""
    if defects is None:
        return []
    if not isinstance(defects, list):
        return ["defects is not a list"]
    structured = [(i, d) for i, d in enumerate(defects) if is_structured(d)]
    errs: list[str] = []
    for i, d in structured:
        errs.extend(f"defects[{i}]: {e}" for e in validate_finding(d))
    ids = [d["id"] for _, d in structured if isinstance(d.get("id"), str)]
    errs.extend(f"duplicate finding id {x!r}" for x in sorted({x for x in ids if ids.count(x) > 1}))
    return errs


def finding_label(finding: dict) -> dict:
    return {"id": finding["id"], "class": finding["class"], "escaped_from": finding["escaped_from"],
            "found_at": finding["found_at"], "disposition": finding["disposition"],
            "rationale": finding["summary"]}


# ---------------------------------------------------------------- parsing

_VERDICT_HEAD = re.compile(
    r"qa[- ]?judge|qa review|qa verdict|independent (?:targeted )?(?:qa )?review|"
    r"^\s*(?:approve|request[ _]changes)\b|^\*\*qa-judge", re.I)
_REQUEST = re.compile(r"request[ _\-]changes|not approved|changes requested", re.I)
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


_TRAILING_VERDICT = re.compile(r"^VERDICT:[ \t]*(APPROVE|REQUEST_CHANGES|CANNOT_JUDGE)[ \t]*$", re.M)
_TRAILING_HEAD = re.compile(r"^HEAD:[ \t]*([0-9a-f]{40})[ \t]*$", re.M)


def _trailing_verdict(body: str) -> str | None:
    """The last whole `VERDICT:` line outside fences, of a review comment or one with a findings block."""
    lines = _TRAILING_VERDICT.findall(_FENCE.sub("", body))
    if not lines or not (_VERDICT_HEAD.search(body[:400]) or _findings_block(body) is not None):
        return None
    if lines[-1] == "CANNOT_JUDGE" and _findings_block(body) is None:
        return None
    return lines[-1]


def _late_rank(label: dict) -> int | None:
    if label.get("post_merge"):
        return len(PIPELINE_ORDER)
    return _rank(label["found_at"])


def _verdict_of(body: str) -> str | None:
    explicit = _VERDICT_LINE.search(body[:700])
    if explicit:
        value = _normalise_verdict(explicit.group(1))
        for name in ("REQUEST_CHANGES", "APPROVE"):
            if value.startswith(name):
                return name
    trailing = _trailing_verdict(body)
    if trailing:
        return trailing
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


def _unlabelled_block(text: str) -> list[dict]:
    """The findings of a block that fails the schema: severity, text and file:line refs, no labels."""
    try:
        data = json.loads(_findings_block(text) or "")
    except (ValueError, RecursionError):
        return []
    if isinstance(data, dict):
        data = data.get("findings")
    out = []
    for item in data if isinstance(data, list) else []:
        said = (item.get("summary") or item.get("title")) if isinstance(item, dict) else None
        if not isinstance(said, str) or not said.strip():
            return []  # not a list of findings: keep the reading of the text
        evidence = item.get("evidence")
        out.append({"severity": "blocking" if item.get("severity") == "blocking" else "advisory",
                    "text": _trim(_clean(said)),
                    "refs": [e for e in (evidence if isinstance(evidence, list) else [])
                             if isinstance(e, str) and _EVIDENCE.fullmatch(e.strip())]})
    return out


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
    explicit = _HEAD_LINE.search(body[:700])
    named = _HEX.search(explicit.group(1)) if explicit else None
    if not named:  # the `HEAD:` line may follow the findings block
        named = _TRAILING_HEAD.search(_FENCE.sub("", body))
    if named:
        head = named.group(1)
    for m in _HEX.finditer("" if head else body[:700]):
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
    block = "missing"
    try:
        structured, present = parse_verdict_block(body)
    except FindingsError:
        structured, present, block = [], False, "invalid"
        listed = _unlabelled_block(body)
        if len(listed) >= len(findings):
            findings = listed or findings
    if present:
        block = "present"
        findings = [{"severity": f["severity"], "text": _trim(_clean(f["summary"])),
                     "refs": list(f["evidence"]), "structured": f} for f in structured]
    return {"verdict": verdict, "round": int(rm.group(1)) if rm else None,
            "head": head, "findings": findings, "findings_block": block}


_FOLLOWUP_HEAD = re.compile(r"^follow-ups from (?:the )?(?:qa-judge )?(?:reviews? of )?(?:the )?#(\d+)", re.I)


def harvest(comments: Iterable[dict], min_pr: int = 120, max_pr: int = 268,
            recovered: frozenset[tuple[int, str]] = frozenset()
            ) -> tuple[list[dict], list[dict], list[dict], list[dict]]:
    """Return (verdicts, findings, followups, unparsed) in stable order. `recovered` names the
    (pr, head) whose findings come from the session log."""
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
            # The reviewer's own block, recovered from the session log, replaces a summary without it.
            if p["findings_block"] != "present" and any(n == pr and _same_head(h, p["head"]) for n, h in recovered):
                p.update(findings=[], findings_block="recovered")
            verdicts.append({"id": vid, "pr": pr, "ordinal": ordinal,
                             "round": p["round"] if p["round"] is not None else ordinal,
                             "head": p["head"][:12] if p["head"] else None, "verdict": p["verdict"], "url": p["url"],
                             "created_at": p["created_at"], "n_findings": len(p["findings"]),
                             "findings_block": p["findings_block"]})
            if p["findings_block"] == "invalid":
                unparsed.append({"verdict": vid, "url": p["url"],
                                 "reason": "findings block is invalid; fell back to the heuristic parser"})
            if p["verdict"] == "REQUEST_CHANGES" and p["findings_block"] != "recovered" and not any(
                    f["severity"] == "blocking" for f in p["findings"]):
                unparsed.append({"verdict": vid, "url": p["url"],
                                 "reason": "REQUEST_CHANGES without a blocking finding"})
            for idx, f in enumerate(p["findings"], 1):
                findings.append({"id": f"{vid}.{idx}", "pr": pr, "verdict": vid,
                                 "round": verdicts[-1]["round"], "index": idx,
                                 "severity": f["severity"], "text": f["text"],
                                 "refs": f["refs"], "url": p["url"],
                                 **({"structured": f["structured"]} if "structured" in f else {})})
    followups.sort(key=lambda x: (x["pr"], x["created_at"], x["issue"]))
    return verdicts, findings, followups, unparsed


def blockless_verdicts(comments: Iterable[dict], since: str) -> list[dict]:
    """Verdict comments on pull requests from `since` (YYYY-MM-DD) without a valid findings block."""
    out = []
    for c in comments:
        url, body, at = c.get("html_url") or "", c.get("body") or "", c.get("created_at") or ""
        if "/pull/" not in url or at[:10] < since:
            continue
        verdict_line = _VERDICT_LINE.search(body[:700])
        if not verdict_line and _verdict_of(body) is None:
            continue
        try:
            if parse_verdict_block(body)[1]:
                continue
            state = "missing"
        except FindingsError:
            state = "invalid"
        out.append({"url": url, "created_at": at, "findings_block": state})
    return sorted(out, key=lambda r: (r["created_at"], r["url"]))


# ---------------------------------------------------------------- recovery

# Text that must not enter the public dataset: (pattern, replacement).
_PRIVATE = (
    (re.compile(r"(?:\b[A-Za-z]:|/mnt/[a-z])(?:\\|/)+Users(?:\\|/)+(?!<)[^\\/\s\"'`]+"), "<user-dir>"),
    (re.compile(r"(?<![\w.])/(?:home|Users)/(?!<|(?:runner|hermes)\b)[A-Za-z0-9_][\w.\-]*"), "<user-dir>"),
    (re.compile(r"\b[\w.+-]+@(?!(?:example|users\.noreply\.github|anthropic)\.)(?:[\w-]+\.)+[A-Za-z]{2,}\b"),
     "<email>"),
    (re.compile(r"\b(?:gh[pousr]_[A-Za-z0-9]{20,}|github_pat_\w{20,}|sk-[A-Za-z0-9_-]{20,}|AKIA[0-9A-Z]{16})"),
     "<token>"),
    (re.compile(r"\b[0-9a-f]{8}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{12}\b"), "<id>"),
)


def redact_private(text: str) -> str:
    for pattern, replacement in _PRIVATE:
        text = pattern.sub(replacement, text)
    return text


def private_text(text: str) -> bool:
    return redact_private(text) != text


def _titled(comments: list[dict], pr: int, head: str) -> tuple[int | None, None, str]:
    """(round, no verdict, url) of the last comment on `pr` whose heading states a round and names `head`."""
    for c in reversed(comments):
        url = c.get("html_url") or ""
        first = (c.get("body") or "").strip().split("\n", 1)[0]
        m = _ROUND.search(first)
        if m and url.split("#")[0].endswith(f"/pull/{pr}") and head[:7] in first:
            return int(m.group(1)), None, url
    return None, None, ""


def _same_head(a: str | None, b: str | None) -> bool:
    """Whether two heads, each full or shortened, name one commit."""
    return bool(a and b) and (a.startswith(b) or b.startswith(a))


def _identity(finding: dict) -> tuple:
    """What a finding keeps when its summary is reworded: its labels and its file:line evidence."""
    refs = frozenset(e.strip() for e in finding.get("evidence") or [] if _EVIDENCE.fullmatch(e.strip()))
    return finding.get("severity"), finding.get("class"), finding.get("escaped_from"), refs


def split_posted(rows: list[dict], verdicts: list[dict], findings: list[dict]) -> tuple[list[dict], int, int]:
    """(recovered rows to keep, rows a posted block holds, kept rows that may be in one).

    A row is in a posted block of its pull request and head when a finding there has its id, severity, class,
    station and evidence; summaries were reworded when posted, so the text does not count. A row whose id is there
    with other values, or whose values and evidence are there under another id, cannot be told apart: it is kept
    with `maybe_posted_as` naming that finding, for a reader to judge."""
    blocks = {v["id"]: v for v in verdicts if v.get("findings_block") == "present"}
    posted = [(blocks[f["verdict"]], f) for f in findings if "structured" in f and f.get("verdict") in blocks]
    kept: list[dict] = []
    matched = unsure = 0
    for row in rows:
        here = {i for i, v in blocks.items() if v["pr"] == row["pr"] and _same_head(v["head"], row["head"])}
        if not here:
            kept.append(row)
            continue
        said = row.get("structured") or {}
        near = [(f["id"], f["structured"]) for v, f in posted if v["id"] in here]
        if any(s["id"] == said.get("id") and _identity(s) == _identity(said) for _, s in near):
            matched += 1
            continue
        maybe = ([i for i, s in near if s["id"] == said.get("id")]
                 or [i for i, s in near if _identity(s)[-1] and _identity(s) == _identity(said)])
        row = {k: v for k, v in row.items() if k != "maybe_posted_as"}
        if maybe:
            row["maybe_posted_as"] = maybe[0]
            unsure += 1
        kept.append(row)
    return kept, matched, unsure


def recover(rows: list[dict], verdicts: list[dict], prs: list[dict], comments: Iterable[dict] = (),
            posted: Iterable[dict] = ()) -> tuple[list[dict], list[dict], int]:
    """(findings, unmapped reviews, duplicates skipped) for findings recovered from a session log.

    Rows keep 12 characters of the head, as verdicts.jsonl does: the secrets gate refuses a quoted
    40-hex string. `rows` are findings with `head` and `at`; `verdicts` the harvested verdict comments; `prs` dicts
    with `pr`, `head` and `commits`; `posted` the harvested findings, of which `split_posted` finds the rows that a
    posted block already holds. A head is mapped by the commits of one pull request, a verdict
    comment naming it deciding between several; otherwise it is listed, never guessed. The round is the
    place of the head's verdict comment among the PR's verdicts, else the "round N" of the heading of a
    comment naming the head there, else null."""
    comments, posted = list(comments), list(posted)
    by_head: dict[str, list[dict]] = defaultdict(list)
    for r in rows:
        by_head[r["head"]].append(r)
    found: list[dict] = []
    unmapped: list[dict] = []
    duplicates = 0
    for head, items in by_head.items():
        named = [v for v in verdicts if v.get("head") and head.startswith(v["head"])]
        commented = {v["pr"] for v in named}
        committed = {p["pr"] for p in prs if head == p["head"] or head in p["commits"]}
        if len(committed) > 1:
            committed = committed & commented or committed
        candidates = committed or commented
        date = items[0].get("at") or ""
        if len(candidates) != 1:
            unmapped.append({"head": head[:12], "reviewed_on": date, "findings": len(items)})
            continue
        pr = candidates.pop()
        own = sorted((v for v in named if v["pr"] == pr), key=lambda v: v["ordinal"])
        number, verdict_id, url = (own[-1]["ordinal"], own[-1]["id"], own[-1]["url"]) if own else _titled(comments, pr, head)
        rows_of_head: list[dict] = []
        for index, item in enumerate(items, 1):  # the index is the finding's place in the review, posted or not
            structured = {k: item[k] for k in (*FINDING_KEYS, "level") if k in item}
            structured["summary"] = redact_private(structured["summary"])
            evidence = [redact_private(str(e)) for e in structured.get("evidence") or []]
            structured["evidence"] = [e for e in evidence if _EVIDENCE.fullmatch(e.strip())]
            errs = validate_finding(structured)
            if errs:
                raise FindingsError(f"recovered finding {index} of {head}: {'; '.join(errs)}")
            row = {"id": f"{pr}.s{head[:12]}.{index}", "pr": pr, "head": head[:12], "index": index,
                   "round": number, "verdict": verdict_id, "url": url, "source": "session-log", "reviewed_on": date,
                   "severity": structured["severity"], "text": structured["summary"],
                   "refs": structured["evidence"], "structured": structured}
            # Evidence without a line number is kept beside the block, not dropped.
            other = [e for e in evidence if e not in structured["evidence"]]
            if other:
                row["other_evidence"] = other
            rows_of_head.append(row)
        kept, matched, _ = split_posted(rows_of_head, own, posted)
        found.extend(kept)
        duplicates += matched
    found.sort(key=lambda f: (f["pr"], f["head"], f["index"]))
    unmapped.sort(key=lambda u: u["head"])
    return found, unmapped, duplicates


# ---------------------------------------------------------------- io

def read_jsonl(path: Path) -> list[dict]:
    if not path.exists():
        return []
    # Newlines only: a JSON string may hold U+2028 and the like, which `splitlines` would cut at.
    return [json.loads(ln) for ln in path.read_text(encoding="utf-8").split("\n") if ln.strip()]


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
    levels = Counter()
    for f in findings:
        lv = f.get("level") or (f.get("structured") or {}).get("level")
        levels[lv if lv in EVIDENCE_LEVELS else "unknown"] += 1
    ran = sum(levels[x] for x in _RAN_OR_ABOVE)
    return {
        "evidence_levels": {"counts": {k: levels[k] for k in (*EVIDENCE_LEVELS, "unknown")},
                            "ran_or_above": ran, "of": len(findings),
                            "share": round(ran / len(findings), 3) if findings else 0.0},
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
    el = rep["evidence_levels"]
    out.append("evidence levels: " + ", ".join(f"{k} {v}" for k, v in el["counts"].items()))
    out.append(f"evidence at ran or above: {el['ran_or_above']}/{el['of']} ({el['share']:.1%})")
    return "\n".join(out) + "\n"


def controller_dataset(db: Path) -> tuple[list[dict], list[dict], list[dict]]:
    """(verdicts, findings, labels) from structured defects stored in a controller DB.

    Reads `defects` of the review and repair journal events; legacy string/dict defects are
    ignored. `pr` carries the feature id."""
    import contextlib
    import sqlite3
    if not Path(db).is_file():
        raise FindingsError(f"controller database not found: {db}")
    verdicts: list[dict] = []
    findings: list[dict] = []
    labels: list[dict] = []
    with contextlib.closing(sqlite3.connect(f"{Path(db).resolve().as_uri()}?mode=ro", uri=True)) as conn:
        rows = conn.execute(
            "SELECT feature_id, event_type, details_json, occurred_at FROM journal_events "
            "WHERE event_type IN ('REVIEW_APPROVED', 'SUBSTANTIVE_DEFECT_RECORDED', 'REPAIR_RECORDED') "  # g0:allow:secrets docs/pipeline-v2/program.md public event enum, not a credential
            "ORDER BY feature_id, seq").fetchall()
    ordinals: dict[str, int] = defaultdict(int)
    for feature, et, details_json, at in rows:
        try:
            details = json.loads(details_json)
        except ValueError:
            continue
        if not isinstance(details, dict):
            continue
        if et != "REPAIR_RECORDED":
            ordinals[feature] += 1
            verdicts.append({"id": f"{feature}.{ordinals[feature]}", "pr": feature, "ordinal": ordinals[feature],
                             "round": ordinals[feature], "head": None,
                             "verdict": "APPROVE" if et == "REVIEW_APPROVED" else "REQUEST_CHANGES",
                             "url": "", "created_at": at, "n_findings": 0})
        vid = f"{feature}.{max(ordinals[feature], 1)}"
        for d in (details.get("defects") if isinstance(details.get("defects"), list) else []):
            if not is_structured(d) or validate_finding(d):
                continue
            fid = f"{vid}.{d['id']}"
            findings.append({"id": fid, "pr": feature, "verdict": vid, "severity": d["severity"],
                             "text": d["summary"], "refs": list(d["evidence"]), "level": d.get("level")})
            labels.append(finding_label(dict(d, id=fid)))
    return verdicts, findings, labels


def report_from_controller(db: Path, as_json: bool) -> int:
    verdicts, findings, labels = controller_dataset(db)
    rep = build_report(verdicts, findings, labels)
    print(json.dumps(rep, sort_keys=True, indent=2) if as_json else render_report(rep), end="" if not as_json else "\n")
    return 0


def report_main(data_dir: Path, as_json: bool) -> int:
    verdicts = read_jsonl(data_dir / "verdicts.jsonl")
    findings = [f for name in ("raw", "manual", "later", "recovered") for f in read_jsonl(data_dir / f"{name}.jsonl")]
    labels = read_jsonl(data_dir / "labels.jsonl")
    have = {x["id"] for x in labels}
    labels += [finding_label(dict(f["structured"], id=f["id"])) for f in findings
               if "structured" in f and f["id"] not in have]
    errs = validate_dataset(findings, labels)
    if errs:
        for e in errs:
            print(f"invalid: {e}")
        return 1
    rep = build_report(verdicts, findings, labels)
    print(json.dumps(rep, sort_keys=True, indent=2) if as_json else render_report(rep), end="" if not as_json else "\n")
    return 0
