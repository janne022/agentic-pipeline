"""Canonical REST response fields for the existing merge subprocess fixtures."""
DEFAULT_HEAD = "5ea89e3" + "0" * 33


def api_payload(payload, head=DEFAULT_HEAD):
    if isinstance(payload, dict):
        for key in ("workflow_runs", "jobs"):
            if key in payload:
                rows = [dict(row) for row in payload[key]]
                for i, row in enumerate(rows):
                    row.setdefault("id", i + 1)
                    row.setdefault("head_sha", head)
                    if key == "jobs":
                        row.setdefault("run_id", 700)
                return [{**payload, key: rows, "total_count": len(rows)}]
        if payload == {"rules": []}:
            return [[]]
    if isinstance(payload, list) and (not payload or isinstance(payload[0], dict)):
        rows = [{"id": i + 1, **row} for i, row in enumerate(payload)]
        return [rows]
    return payload
