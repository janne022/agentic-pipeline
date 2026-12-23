"""`apipe ticket`: durable task tickets for elephant-goldfish handover (#397).

The main session writes one ticket per task under `.apipe/tickets/<id>.md`.
A subagent starts from a bounded brief rendered from that ticket and answers
with a fixed-shape report that `check-report` validates. The only write is `new`
creating the one ticket file. Only `new` for an issue reads anything outside the
repository: the origin remote and, with `gh`, the issue's labels, to refuse an
issue with a hold label (#475). See docs/tickets.md.
"""

from __future__ import annotations

import argparse
import json
import re
import subprocess
import sys
from pathlib import Path

from . import gh_run

TICKET_DIR = Path(".apipe/tickets")

ROLES = {
    "backend-worker": "worker",
    "frontend-worker": "worker",
    "designer": "worker",
    "qa-judge": "review",
    "spec-verifier": "notes",
    "researcher": "notes",
    "planner": "notes",
    "prototype": "prototype",
    "prototype-judge": "judge",
}

REQUIRED_SECTIONS = ("Goal", "Requirements", "Acceptance")
OPTIONAL_SECTIONS = ("Prototypes", "Files", "Out of scope", "Decisions")
_ALL_SECTIONS = REQUIRED_SECTIONS + OPTIONAL_SECTIONS
_CANONICAL = ("Goal", "Requirements", "Acceptance", "Prototypes", "Files", "Out of scope", "Decisions")

DEFAULT_BRIEF_BYTES = 6000
MIN_BRIEF_BYTES = 500
MAX_REPORT_BYTES = {"worker": 2000, "review": 3000, "notes": 2000, "prototype": 2500, "judge": 4000}

_ID_RE = re.compile(r"[a-z0-9][a-z0-9-]{0,63}")
_HEX40 = re.compile(r"[0-9a-f]{40}")
_ID_ISSUE_RE = re.compile(r"([0-9]+)(?=-|$)")
_HEADING = re.compile(r"^## (.+?)[ \t]*$")
_JSON_MARK = "```json findings"


class TicketError(ValueError):
    """A ticket, brief or usage problem (CLI exit 2)."""


class ReportViolation(TicketError):
    """A report does not match its shape (CLI exit 1)."""


def _check_id(tid: str) -> str:
    if not isinstance(tid, str) or not _ID_RE.fullmatch(tid):
        raise TicketError(f"invalid ticket id {tid!r}: use [a-z0-9][a-z0-9-]{{0,63}}")
    return tid


def ticket_path(repo, id: str) -> Path:  # noqa: A002 - spec name
    return Path(repo) / TICKET_DIR / f"{_check_id(id)}.md"


def _one_line(text: str) -> str:
    return text.replace("\r\n", " ").replace("\n", " ").replace("\r", " ").strip()


def _split_sections(text: str) -> tuple[dict[str, str], list[str]]:
    sections: dict[str, str] = {}
    order: list[str] = []
    cur: str | None = None
    buf: list[str] = []

    def flush() -> None:
        if cur is not None:
            sections[cur] = "\n".join(buf).strip()

    for line in text.split("\n"):
        m = _HEADING.match(line)
        if m:
            flush()
            cur = m.group(1)
            if cur in sections or cur in order:
                raise TicketError(f"duplicate section: {cur}")
            order.append(cur)
            buf = []
        elif cur is not None:
            buf.append(line)
    flush()
    return sections, order


def parse_ticket(text: str) -> dict:
    lines = text.replace("\r\n", "\n").split("\n")
    m = re.fullmatch(r"# Ticket ([a-z0-9][a-z0-9-]{0,63}): (.*)", lines[0]) if lines else None
    if not m:
        raise TicketError("malformed ticket header: expected '# Ticket <id>: <title>'")
    if len(lines) < 5 or lines[1] != "":
        raise TicketError("malformed ticket header: expected a blank line after the title")
    im = re.fullmatch(r"issue: (#\d+|none)", lines[2])
    if not im:
        raise TicketError("malformed ticket header: expected 'issue: #<n>' or 'issue: none'")
    bm = re.fullmatch(r"branch: (\S.*)", lines[3])
    if not bm:
        raise TicketError("malformed ticket header: expected 'branch: <branch>' or 'branch: none'")
    sections, _ = _split_sections("\n".join(lines[4:]))
    return {"id": m.group(1), "title": m.group(2), "issue": im.group(1),
            "branch": bm.group(1), "sections": sections}


def refuse_held_issue(repo, number: int) -> None:
    """Raise when issue `number` carries a hold label of .apipe/labels.yaml (#475).

    A check that cannot run does not block: one warning on stderr says why.
    """
    from . import labels

    def unchecked(why: str) -> None:
        print(f"apipe ticket: warning: the hold-label check for issue #{number} did not run: "
              f"{' '.join(why.split())}", file=sys.stderr)

    try:
        if not (Path(repo) / labels.CONFIG_PATH).is_file():
            return unchecked(f"no {labels.CONFIG_PATH}")
        hold = {name.casefold() for name in labels.load_taxonomy(repo).hold}
        if not hold:
            return None
        slug = labels._origin_slug(repo)
        proc = gh_run.run(["gh", "api", f"repos/{slug}/issues/{number}"], cwd=repo, errors="replace")
    except subprocess.TimeoutExpired as exc:
        return unchecked(gh_run.timeout_message(exc))
    except (OSError, ValueError, labels.GhError, labels.LabelConfigError) as exc:
        return unchecked(str(exc))
    if proc.returncode != 0:
        return unchecked(proc.stderr.strip() or f"gh exited {proc.returncode}")
    try:
        names = [str(label["name"]) for label in json.loads(proc.stdout)["labels"]]
    except (ValueError, KeyError, TypeError) as exc:
        return unchecked(f"unreadable gh answer ({type(exc).__name__})")
    held = [name for name in names if name.casefold() in hold]
    if held:
        raise TicketError(
            f"issue #{number} has the hold label {', '.join(map(repr, held))}: it is the owner's draft "
            "and no ticket is written for it until the owner removes the label")


def new_ticket(repo, id, *, title, draft_text, issue=None, branch=None, force=False) -> Path:  # noqa: A002
    path = ticket_path(repo, id)
    title = _one_line(title or "")
    if not title:
        raise TicketError("title must not be empty")
    if issue is None:
        issue_s = "none"
    else:
        num = str(issue).strip().lstrip("#")
        if not num.isdigit():
            raise TicketError(f"invalid issue {issue!r}: expected a number")
        issue_s = f"#{int(num)}"
    branch_s = _one_line(branch) if branch else "none"
    if not branch_s:
        branch_s = "none"

    sections, order = _split_sections(draft_text.replace("\r\n", "\n"))
    for name in order:
        if name not in _ALL_SECTIONS:
            raise TicketError(
                f"unknown section: {name} (allowed: {', '.join(_ALL_SECTIONS)})")
    for name in REQUIRED_SECTIONS:
        if name not in sections:
            raise TicketError(f"missing required section: {name}")
        if not sections[name]:
            raise TicketError(f"required section is blank: {name}")

    blocks = [f"## {name}\n{sections[name]}" for name in _CANONICAL if name in sections]
    in_id = _ID_ISSUE_RE.match(id)
    if issue is not None:
        refuse_held_issue(repo, int(num))
    elif in_id:
        refuse_held_issue(repo, int(in_id.group(1)))
    text = f"# Ticket {id}: {title}\n\nissue: {issue_s}\nbranch: {branch_s}\n\n" + "\n\n".join(blocks) + "\n"
    path.parent.mkdir(parents=True, exist_ok=True)
    try:
        with open(path, "wb" if force else "xb") as fh:
            fh.write(text.encode("utf-8"))
    except FileExistsError:
        raise TicketError(f"ticket already exists: {path} (use --force to overwrite)") from None
    return path


# --- report shapes -----------------------------------------------------------

_SHAPES = {
    "worker": """\
STATUS: done | blocked | failed
COMMIT: <40-hex sha> | none
FILES:
- <path>
TESTS:
- <command> -> <result>
UNVERIFIED:
- <item> | none""",
    "review": """\
VERDICT: APPROVE | REQUEST_CHANGES | CANNOT_JUDGE
HEAD: <40-hex sha>
EVIDENCE:
- <check> -> <result>
FINDINGS:
- [blocking] <file:line> <problem> -> <consequence>   (or - none)
FOLLOW-UPS:
- <item> | none
(optionally a trailing ```json findings block)""",
    "notes": """\
SUMMARY: <one or two lines>
FINDINGS:
- <finding> | none
SOURCES:
- <file, URL or command> | none""",
    "prototype": """\
OPTION: <option name>
BRANCH: spike/<name>
STATUS: done | blocked | failed
COMMANDS:
- <command> -> <result>
RESULTS:
- <criterion>: <evidence> | missing
BUDGET:
- time: <spent>
- tool calls: <n>
- lines changed: <n>
UNVERIFIED:
- <item> | none""",
    "judge": """\
PICK: <option name> | NONE
TABLE:
- <option> | <criterion> | <evidence or missing>
REASONS:
- <reason>
UNVERIFIED:
- <item> | none""",
}

_KEYS = {
    "worker": ("STATUS", "COMMIT", "FILES", "TESTS", "UNVERIFIED"),
    "review": ("VERDICT", "HEAD", "EVIDENCE", "FINDINGS", "FOLLOW-UPS"),
    "notes": ("SUMMARY", "FINDINGS", "SOURCES"),
    "prototype": ("OPTION", "BRANCH", "STATUS", "COMMANDS", "RESULTS", "BUDGET", "UNVERIFIED"),
    "judge": ("PICK", "TABLE", "REASONS", "UNVERIFIED"),
}
_SCALARS = {"STATUS", "COMMIT", "VERDICT", "HEAD", "OPTION", "BRANCH", "PICK"}


def _shape_for(role: str) -> str:
    try:
        return ROLES[role]
    except KeyError:
        raise TicketError(f"unknown role {role!r}; known roles: {', '.join(ROLES)}") from None


def _normalise(text: str) -> str:
    t = text.replace("\r\n", "\n").replace("\r", "\n").strip()
    lines = t.split("\n")
    if len(lines) >= 2 and re.fullmatch(r"```[\w-]*", lines[0].strip()) and lines[-1].strip() == "```":
        t = "\n".join(lines[1:-1]).strip()
    return t


def _bullets(body: list[str]) -> list[str]:
    return [ln[2:].strip() for ln in body if ln.startswith("- ") and ln[2:].strip()]


def _split_keys(t: str, keys: tuple[str, ...]) -> tuple[list[tuple[str, str, list[str]]], list[str]]:
    """(key, value, body lines) per `KEY:` line of a report, and the text before the first key."""
    key_re = re.compile(r"^(" + "|".join(re.escape(k) for k in keys) + r")[ \t]*:[ \t]*(.*)$")
    found: list[tuple[str, str, list[str]]] = []
    before: list[str] = []
    for line in t.split("\n"):
        m = key_re.match(line)
        if m:
            found.append((m.group(1), m.group(2).strip(), []))
        elif found:
            found[-1][2].append(line)
        elif line.strip():
            before.append(line)
    return found, before


_BLOCKING_MARK = re.compile(r"\[\s*blocking\s*\]", re.I)


def review_blocking_lines(text: str) -> int:
    """Number of `- ` lines under the first FINDINGS of a review report that carry the `[blocking]`
    marker (any case, spaces inside the brackets allowed; check_report accepts only `[blocking]`)."""
    t = _normalise(text)
    idx = t.find(_JSON_MARK)
    if idx != -1 and (idx == 0 or t[idx - 1] == "\n"):
        t = t[:idx]
    found, _ = _split_keys(t, _KEYS["review"])
    body = next((b for k, _, b in found if k == "FINDINGS"), [])
    return sum(1 for b in _bullets(body) if _BLOCKING_MARK.search(b))


def check_report(role: str, text: str) -> str:
    shape = _shape_for(role)
    keys = _KEYS[shape]
    t = _normalise(text)
    json_block = ""
    if shape == "review":
        idx = t.find(_JSON_MARK)
        if idx != -1 and (idx == 0 or t[idx - 1] == "\n"):
            json_block = t[idx:].strip()
            t = t[:idx].strip()

    problems: list[str] = []
    cap = MAX_REPORT_BYTES[shape]
    size = len(t.encode("utf-8"))
    if size > cap:
        problems.append(f"report is {size} bytes, over the {cap} byte cap for {shape} reports")
    if json_block and not (json_block.count("\n") >= 1 and json_block.endswith("```")):
        if any(ln.strip() == "```" for ln in json_block.split("\n")[1:]):
            problems.append("text after the json findings block; the block must be the last thing in the report")
        else:
            problems.append("the json findings block is not closed with ```")

    found, before = _split_keys(t, keys)
    if before:
        problems.append(f"text before the first key: {before[0][:60]!r}")

    seen: list[str] = []
    for key, _, _ in found:
        if key in seen:
            problems.append(f"{key} appears more than once")
        else:
            seen.append(key)
    for key in keys:
        if key not in seen:
            problems.append(f"missing {key}")
    if seen != [k for k in keys if k in seen]:
        problems.append(f"keys out of order (expected {', '.join(keys)})")

    first: dict[str, tuple[str, list[str]]] = {}
    for key, value, body in found:
        first.setdefault(key, (value, body))
    last_key = found[-1][0] if found else None
    for idx_f, (key, value, body) in enumerate(found):
        extra = [ln for ln in body if ln.strip()]
        is_last = idx_f == len(found) - 1
        if key in _SCALARS:
            if extra:
                problems.append(f"unexpected text under {key}: {extra[0][:60]!r}")
        elif key == "SUMMARY":
            continue
        else:
            stray = [ln for ln in extra if not ln.startswith("- ")]
            if stray:
                where = "text after the last list" if is_last and key == last_key else f"unexpected text under {key}"
                problems.append(f"{where}: {stray[0][:60]!r}")
    for key in keys:
        if key not in first:
            continue
        value, body = first[key]
        if key in _SCALARS:
            _check_scalar(role, shape, key, value, problems)
        elif key == "SUMMARY":
            if not (value + "\n".join(body)).strip():
                problems.append("SUMMARY must not be empty")
        elif not _bullets(body):
            problems.append(f"{key} needs at least one '- ' line (use '- none' if empty)")

    if shape == "worker" and "STATUS" in first and first["STATUS"][0] == "done":
        if "COMMIT" in first and not _HEX40.fullmatch(first["COMMIT"][0]):
            problems.append("COMMIT must be a 40-hex sha when STATUS is done")
        if "TESTS" in first:
            real = [b for b in _bullets(first["TESTS"][1]) if b.lower() != "none"]
            if not real:
                problems.append("TESTS must list at least one test run when STATUS is done")
    if shape == "review" and "VERDICT" in first and first["VERDICT"][0] == "REQUEST_CHANGES":
        if "FINDINGS" in first and not any("[blocking]" in b for b in _bullets(first["FINDINGS"][1])):
            problems.append("REQUEST_CHANGES needs at least one [blocking] line under FINDINGS")

    if shape == "prototype":
        if "STATUS" in first and first["STATUS"][0] == "done" and "COMMANDS" in first:
            real = [b for b in _bullets(first["COMMANDS"][1]) if b.lower() != "none"]
            if not real:
                problems.append("COMMANDS must list at least one command when STATUS is done")
        if "BUDGET" in first:
            budget = [b.lower() for b in _bullets(first["BUDGET"][1])]
            for prefix in ("time:", "tool calls:", "lines changed:"):
                if not any(b.startswith(prefix) for b in budget):
                    problems.append(f"BUDGET must include a line starting {prefix!r}")
    if shape == "judge" and "TABLE" in first:
        options: set[str] = set()
        for row in _bullets(first["TABLE"][1]):
            fields = row.split(" | ")
            if len(fields) != 3 or not all(f.strip() for f in fields):
                problems.append(
                    f"TABLE row needs exactly 3 non-empty ' | '-separated fields "
                    f"(option | criterion | evidence), got {row[:60]!r}")
            else:
                options.add(fields[0].strip())
        pick = first["PICK"][0] if "PICK" in first else ""
        if pick and pick != "NONE" and pick not in options:
            problems.append(f"PICK {pick!r} is not the option of any TABLE row")

    if problems:
        raise ReportViolation("\n".join(problems))
    return t + ("\n\n" + json_block if json_block else "")


def _check_scalar(role: str, shape: str, key: str, value: str, problems: list[str]) -> None:
    if key == "STATUS" and value not in ("done", "blocked", "failed"):
        problems.append(f"STATUS must be one of done | blocked | failed, got {value!r}")
    elif key == "COMMIT" and value != "none" and not _HEX40.fullmatch(value):
        problems.append(f"COMMIT must be a 40-hex sha or none, got {value!r}")
    elif key == "VERDICT" and value not in ("APPROVE", "REQUEST_CHANGES", "CANNOT_JUDGE"):
        problems.append(f"VERDICT must be APPROVE, REQUEST_CHANGES or CANNOT_JUDGE, got {value!r}")
    elif key == "HEAD" and not _HEX40.fullmatch(value):
        problems.append(f"HEAD must be a 40-hex sha, got {value!r}")
    elif key in ("OPTION", "PICK") and not value:
        problems.append(f"{key} must not be empty")
    elif key == "BRANCH" and not (value.startswith("spike/") and len(value) > len("spike/")):
        problems.append(f"BRANCH must start with 'spike/', got {value!r}")


# --- briefs ------------------------------------------------------------------


def _read_ticket(repo, tid: str) -> tuple[Path, str, dict]:
    path = ticket_path(repo, tid)
    try:
        text = path.read_bytes().decode("utf-8").replace("\r\n", "\n")
    except FileNotFoundError:
        raise TicketError(f"no such ticket: {path}") from None
    except (OSError, UnicodeDecodeError) as exc:
        raise TicketError(f"cannot read ticket {path}: {exc}") from None
    return path, text, parse_ticket(text)


def render_brief(repo, id, role, *, findings=None, max_bytes=DEFAULT_BRIEF_BYTES) -> str:  # noqa: A002
    shape = _shape_for(role)
    if max_bytes < MIN_BRIEF_BYTES:
        raise TicketError(f"max_bytes must be >= {MIN_BRIEF_BYTES}")
    _, text, _ = _read_ticket(repo, id)
    head = (
        f"# Brief: ticket {id} ({role})\n\n"
        "You start from this ticket only. Do not ask for or rely on earlier conversation. "
        f"The ticket file is `.apipe/tickets/{id}.md`; do not edit it. "
        "A worker commits it unchanged with its change if it is not committed yet."
    )
    report = f"## Report\n\n```\n{_SHAPES[shape]}\n```\n\nYour final message is this block and nothing else."
    ticket = text.strip()

    def build(find_section: str | None) -> str:
        parts = [head, ticket]
        if find_section is not None:
            parts.append(find_section)
        parts.append(report)
        return "\n\n".join(parts) + "\n"

    def size(s: str) -> int:
        return len(s.encode("utf-8"))

    base = build(None)
    if size(base) > max_bytes:
        raise TicketError(
            f"ticket too large for a brief: {size(base)} bytes without findings, limit {max_bytes}")
    if findings is None or not findings.strip():
        return base
    full = build("## Findings to address\n\n" + findings.strip())
    if size(full) <= max_bytes:
        return full
    marker = "\n... findings truncated"
    empty = build("## Findings to address\n\n" + marker)
    budget = max_bytes - size(empty)
    if budget < 0:
        raise TicketError(
            f"ticket too large for a brief: no room for findings within {max_bytes} bytes")
    cut = findings.strip().encode("utf-8")[:budget].decode("utf-8", errors="ignore").rstrip()
    return build("## Findings to address\n\n" + cut + marker)


# --- listing -----------------------------------------------------------------


def list_tickets(repo) -> list[dict]:
    d = Path(repo) / TICKET_DIR
    if not d.is_dir():
        return []
    rows = []
    for p in sorted(d.glob("*.md"), key=lambda q: q.stem):
        try:
            parsed = parse_ticket(p.read_bytes().decode("utf-8"))
            rows.append({k: parsed[k] for k in ("id", "title", "issue", "branch")})
        except (TicketError, OSError, UnicodeDecodeError) as exc:
            rows.append({"id": p.stem, "title": "", "issue": "", "branch": "", "error": str(exc)})
    return rows


# --- CLI ---------------------------------------------------------------------


def _out(text: str) -> None:
    sys.stdout.buffer.write((text if text.endswith("\n") else text + "\n").encode("utf-8"))
    sys.stdout.buffer.flush()


def _read_file(path: Path) -> str:
    try:
        return path.read_bytes().decode("utf-8")
    except (OSError, UnicodeDecodeError) as exc:
        raise TicketError(f"cannot read {path}: {exc}") from None


def _read_stdin() -> str:
    buf = getattr(sys.stdin, "buffer", None)
    if buf is not None:
        return buf.read().decode("utf-8", errors="replace")
    return sys.stdin.read()


def ticket_main(argv: list[str]) -> int:
    ap = argparse.ArgumentParser(prog="apipe ticket", description="durable task tickets and briefs")
    sub = ap.add_subparsers(dest="cmd", required=True)

    p = sub.add_parser("new", help="create .apipe/tickets/<id>.md from a draft")
    p.add_argument("id")
    p.add_argument("--title", required=True)
    p.add_argument("--from", dest="draft", required=True, type=Path)
    p.add_argument("--issue")
    p.add_argument("--branch")
    p.add_argument("--repo", default=".", type=Path)
    p.add_argument("--force", action="store_true")

    p = sub.add_parser("brief", help="print the bounded brief for a role")
    p.add_argument("id")
    p.add_argument("--role", required=True)
    p.add_argument("--findings", type=Path)
    p.add_argument("--max-bytes", type=int, default=DEFAULT_BRIEF_BYTES)
    p.add_argument("--repo", default=".", type=Path)

    p = sub.add_parser("check-report", help="validate a subagent report against its shape")
    p.add_argument("--role", required=True)
    p.add_argument("--from", dest="src", default="-")

    p = sub.add_parser("list", help="list tickets")
    p.add_argument("--repo", default=".", type=Path)
    p.add_argument("--json", action="store_true")

    args = ap.parse_args(argv)
    try:
        if args.cmd == "new":
            path = new_ticket(args.repo, args.id, title=args.title, draft_text=_read_file(args.draft),
                              issue=args.issue, branch=args.branch, force=args.force)
            _out(str(path))
        elif args.cmd == "brief":
            findings = _read_file(args.findings) if args.findings else None
            _out(render_brief(args.repo, args.id, args.role, findings=findings, max_bytes=args.max_bytes))
        elif args.cmd == "check-report":
            _shape_for(args.role)
            text = _read_stdin() if args.src == "-" else _read_file(Path(args.src))
            _out(check_report(args.role, text))
        else:
            rows = list_tickets(args.repo)
            if args.json:
                _out(json.dumps(rows, indent=2, ensure_ascii=False))
            else:
                _out("\n".join(
                    f"{r['id']}  {r['issue'] or '-'}  " + (f"ERROR: {r['error']}" if "error" in r else r["title"])
                    for r in rows) if rows else "no tickets")
    except ReportViolation as exc:
        print(f"apipe ticket: {exc}", file=sys.stderr)
        return 1
    except TicketError as exc:
        print(f"apipe ticket: {exc}", file=sys.stderr)
        return 2
    return 0
