"""Per-harness capability report; ``hpipe capabilities [--json]``.

The single source of truth is the "Per-harness capability table" in
``docs/portable-lifecycle-contract.md``. This module only reads it and fails
closed: a cell is ``supported`` only when it says so *and* links evidence;
anything else that is not plainly ``unsupported`` is ``unverified``.
"""

from __future__ import annotations

import argparse
import json
import re
from pathlib import Path

from .harness_inventory import HARNESSES, inventory

DOC = Path(__file__).resolve().parents[2] / "docs" / "portable-lifecycle-contract.md"
HEADING = "### Per-harness capability table"
STATES = ("supported", "unverified", "unsupported")


def _cells(line: str) -> list[str]:
    return [c.strip() for c in line.strip().strip("|").split("|")]


def classify(cell: str) -> str:
    text = cell.strip().lower()
    if text.startswith("unsupported"):
        return "unsupported"
    if text.startswith("supported") and "](" in cell:
        return "supported"
    return "unverified"


def parse_table(text: str) -> dict[str, dict[str, dict[str, str]]]:
    """Return {harness: {capability: {"state", "detail"}}} from the doc table."""
    _, _, rest = text.partition(HEADING)
    columns: list[str] = []
    table: dict[str, dict[str, dict[str, str]]] = {}
    for line in rest.splitlines():
        if line.startswith("#"):
            break
        if not line.startswith("|"):
            continue
        cells = _cells(line)
        if not columns:
            columns = cells[1:]
            continue
        if set(cells[0]) <= set("- :"):
            continue
        harness = cells[0].strip("`")
        table[harness] = {
            col: {"state": classify(cell), "detail": cell}
            for col, cell in zip(columns, cells[1:])
        }
    return table


def report(doc: Path = DOC, inventory_fn=inventory) -> dict:
    try:
        table = parse_table(doc.read_text(encoding="utf-8"))
        source_ok = bool(table)
    except OSError:
        table, source_ok = {}, False
    columns = next(iter(table.values()), {}).keys()
    versions = {row["harness"]: row for row in inventory_fn()}
    harnesses = []
    for name in HARNESSES:
        row = versions.get(name, {})
        caps = table.get(name) or {
            col: {"state": "unverified", "detail": "no row in capability table"}
            for col in columns
        }
        harnesses.append({
            "harness": name,
            "install_status": row.get("status", "missing"),
            "version": row.get("version"),
            "capabilities": caps,
        })
    return {"source": str(doc.name), "source_readable": source_ok, "harnesses": harnesses}


def render_text(data: dict) -> str:
    lines = [f"source: {data['source']}" + ("" if data["source_readable"] else " (unreadable: all unverified)")]
    for h in data["harnesses"]:
        lines.append(f"{h['harness']}: {h['install_status']} version={h['version'] or 'unknown'}")
        for cap, cell in h["capabilities"].items():
            lines.append(f"  {cap}: {cell['state']}")
    return "\n".join(lines)


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(prog="hpipe capabilities")
    parser.add_argument("--json", action="store_true", dest="as_json")
    parser.add_argument("--harness", default=None, help="report only this harness")
    args = parser.parse_args(argv)
    data = report()
    if args.harness is not None:
        if args.harness not in HARNESSES:
            print(f"hpipe capabilities: unknown harness {args.harness!r}; known: {', '.join(HARNESSES)}")
            return 2
        data["harnesses"] = [h for h in data["harnesses"] if h["harness"] == args.harness]
    print(json.dumps(data, indent=2) if args.as_json else render_text(data))
    return 0
