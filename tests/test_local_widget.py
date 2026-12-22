"""The ``/widget`` page and its endpoint (#748)."""
import json
import shutil
import subprocess
import threading
from datetime import datetime, timedelta, timezone

import pytest

from agentic_pipeline.controller import Controller
from agentic_pipeline.local_board import (
    STALL_AFTER_SECONDS, WIDGET_EVENTS_SHOWN, WIDGET_OTHERS_SHOWN, WIDGET_PAGE, BoardServer, widget_payload,
    widget_state,
)

from test_local_board import call, headers

NOW = datetime(2026, 12, 22, 14, 0, tzinfo=timezone.utc)
STALE = STALL_AFTER_SECONDS + 60


def event(kind, ago=60, milestone=None, seq=1):
    return {"seq": seq, "event_type": kind, "occurred_at": (NOW - timedelta(seconds=ago)).isoformat(),
            "actor_role": "controller", "milestone_id": milestone, "run_id": None, "new_revision": seq}


def feature(state="ACTIVE", milestones=("RUNNING",), ci="NOT_STARTED", qa="NOT_REQUESTED", leased=False, **extra):
    return {"feature_state": state, "ci_state": ci, "qa_state": qa,
            "milestones": {f"m{i}": {"id": f"m{i}", "ordinal": i, "state": s} for i, s in enumerate(milestones)},
            "active_leases": [{"milestone_id": "m0", "worker_id": "w", "run_id": "r"}] if leased else [],
            "feature_dependencies": [], "worktree_hold": None, "product_direction": {"required": False}, **extra}


RUN_4 = [event("MILESTONE_VERIFIED", 3600, "m0")] + [event("MILESTONE_SCHEDULED", 30) for _ in range(94)]


@pytest.mark.parametrize("case, given, events, verdict, step, mark", [
    ("active", feature(leased=True), [event("MILESTONE_LEASE_ACQUIRED", 60, "m0")], "moving", "worker", "current"),  # g0:allow:secrets #748 public event names and test sentinels
    ("verifying", feature(milestones=("VERIFYING",)), [event("REQUEST_MILESTONE_VERIFICATION")],  # g0:allow:secrets #748 public event names and test sentinels
     "moving", "verification", "current"),
    ("waiting for CI", feature("CI_WAIT", ("VERIFIED",), ci="PENDING"), [event("CI_NOTIFICATION_PROCESSED")],  # g0:allow:secrets #748 public event names and test sentinels
     "waiting", "ci", "current"),
    ("CI wait too long", feature("CI_WAIT", ("VERIFIED",), ci="PENDING"), [event("CI_NOTIFICATION_PROCESSED", STALE)],  # g0:allow:secrets #748 public event names and test sentinels
     "stalled", "ci", "problem"),
    ("CI passed", feature("INTEGRATION_READY", ("VERIFIED",), ci="SUCCESS"), [event("CI_NOTIFICATION_PROCESSED")],  # g0:allow:secrets #748 public event names and test sentinels
     "moving", "ci", "current"),
    ("CI failed", feature("ACTIVE", ("VERIFIED",), ci="FAILED"), [event("CI_NOTIFICATION_PROCESSED")],  # g0:allow:secrets #748 public event names and test sentinels
     "moving", "ci", "problem"),
    ("run 4", feature("ACTIVE", ("VERIFIED", "QUEUED")), RUN_4, "stalled", "worker", "problem"),
    ("silent worker", feature(leased=True), [event("MILESTONE_LEASE_ACQUIRED", STALE, "m0")],  # g0:allow:secrets #748 public event names and test sentinels
     "stalled", "worker", "problem"),
    ("QA defects", feature("QA_DEFECTS", ("VERIFIED",), ci="SUCCESS", qa="DEFECTS_FOUND"),
     [event("SUBSTANTIVE_DEFECT_RECORDED")], "moving", "review", "problem"),  # g0:allow:secrets #748 public event names and test sentinels
    ("merge is the owner's", feature("QA_APPROVED", ("VERIFIED",), ci="SUCCESS", qa="APPROVED"),
     [event("REVIEW_APPROVED", STALE)], "owner", "merge", "current"),
    ("blocked", feature("BLOCKED_EXTERNAL", ("BLOCKED_EXTERNAL",)), [event("BLOCKED_EXTERNAL")],
     "owner", "worker", "problem"),
    ("draft", feature("DRAFT", ()), [event("FEATURE_CREATED")], "owner", "worker", "current"),
    ("direction", feature(product_direction={"required": True, "state": "pending"}), [event("CONTRACT_APPROVED")],
     "owner", "worker", "current"),
    ("held", feature(worktree_hold="An overlapping worktree has an active lease."), [event("CONTRACT_APPROVED")],
     "owner", "worker", "current"),
    ("finished", feature("LANDED_VERIFIED", ("VERIFIED",), ci="SUCCESS", qa="APPROVED"),
     [event("LANDING_VERIFIED", 10 ** 6)], "finished", "merge", "done"),
    ("cancelled", feature("CANCELLED"), [event("FEATURE_CREATED", STALE)], "finished", "worker", "todo"),
])
def test_state_table(case, given, events, verdict, step, mark):
    view = widget_state(given, events, NOW)
    assert (view["verdict"], view["step"]) == (verdict, step), view
    assert {s["key"]: s["state"] for s in view["steps"]}[step] == mark
    assert [s["key"] for s in view["steps"]] == ["worker", "verification", "ci", "review", "merge"]


def test_empty_schedules_are_not_progress_and_the_reason_says_why_and_since_when():
    view = widget_state(feature("ACTIVE", ("VERIFIED", "QUEUED")), RUN_4, NOW)
    assert view["age_seconds"] == 3600 and view["since"] == RUN_4[0]["occurred_at"]
    assert "94 schedule requests" in view["reason"] and "since 22 Dec 13:00 UTC" in view["reason"]


def test_only_empty_schedules_in_the_window_reports_a_lower_bound():
    view = widget_state(feature(), [event("MILESTONE_SCHEDULED", 120)] * 5, NOW)
    assert view["verdict"] == "stalled" and "at least 2 min" in view["reason"]


@pytest.mark.parametrize("noise", ["FINAL_QA_REFUSED", "RUN_TRACE_NOTE", "FEATURE_CARD_UPDATED"])
def test_repeatable_events_do_not_reset_the_clock(noise):
    events = [event("MILESTONE_VERIFIED", STALE, "m0"), event(noise, 5)]
    assert widget_state(feature(), events, NOW)["verdict"] == "stalled"


def test_scheduling_the_same_milestone_again_does_not_reset_the_clock():
    events = [event("MILESTONE_SCHEDULED", STALE, "m0"), event("MILESTONE_SCHEDULED", 5, "m0")]
    assert widget_state(feature(), events, NOW)["age_seconds"] == STALE


def test_no_events_and_a_broken_time_say_unknown():
    for events in ([], [{**event("FEATURE_CREATED"), "occurred_at": "not a time"}]):
        view = widget_state(feature(), events, NOW)
        assert view["age_seconds"] is None and "unknown" in view["reason"]


@pytest.fixture
def board(tmp_path):
    controller = Controller(tmp_path / "controller.db", root=tmp_path)
    server = BoardServer(controller)
    thread = threading.Thread(target=server.serve_forever, daemon=True)
    thread.start()
    yield server, controller
    server.shutdown()
    server.server_close()
    thread.join()


def make(controller, tmp_path, name):
    controller.create_feature(feature_id=name, repository="owner/repo", worktree_path=str(tmp_path),
                              branch="main", base_sha="a" * 40, idempotency_key="create-" + name)


def test_payload_has_no_features(board):
    server, _ = board
    assert call(server, "GET", "/api/widget") == (200, {"main": None, "others": [], "more": 0})


def test_main_feature_has_the_latest_event_and_others_are_bounded(board, tmp_path):
    server, controller = board
    names = [f"card-{i:02}" for i in range(WIDGET_OTHERS_SHOWN + 3)]
    for name in names:
        make(controller, tmp_path, name)
    controller.update_feature_card("card-01", title="Latest", description="", expected_revision=1,
                                   idempotency_key="edit")
    code, data = call(server, "GET", "/api/widget")
    assert code == 200 and data["main"]["feature_id"] == "card-01" and data["main"]["title"] == "Latest"
    assert data["main"]["verdict"] == "owner"
    assert len(data["others"]) == WIDGET_OTHERS_SHOWN and data["more"] == 2
    assert set(data["others"][0]) == {"feature_id", "title", "verdict", "headline"}
    assert len(data["main"]["events"]) <= WIDGET_EVENTS_SHOWN


def test_pr_link_needs_a_well_formed_repository_and_number(board, tmp_path):
    server, controller = board
    make(controller, tmp_path, "card-a")
    assert call(server, "GET", "/api/widget")[1]["main"]["pr_url"] is None
    with controller._connect() as conn:
        conn.execute("UPDATE features SET pr_number = 7")
    assert call(server, "GET", "/api/widget")[1]["main"]["pr_url"] == "https://github.com/owner/repo/pull/7"
    with controller._connect() as conn:
        conn.execute("UPDATE features SET repository = '../evil'")
    main = call(server, "GET", "/api/widget")[1]["main"]
    assert main["pr_url"] is None and main["pr_number"] is None


def test_payload_has_no_lease_id_idempotency_key_token_or_run_id(board, tmp_path):
    server, controller = board
    make(controller, tmp_path, "card-a")
    with controller._connect() as conn:
        conn.execute("BEGIN IMMEDIATE")
        conn.execute(
            "INSERT INTO leases (lease_id, feature_id, milestone_id, canonical_worktree, worker_id, run_id, status,"
            " acquired_at, expires_at, lease_seq) VALUES ('lease-SECRET', 'card-a', 'm1', ?, 'belt-claude',"
            " 'recovered-lease-SECRET', 'ACTIVE', 0, 9e12, 1)", (str(tmp_path),))  # g0:allow:secrets #748 public event names and test sentinels
        controller._append_journal(
            conn, feature_id="card-a", milestone_id="m1", event_type="MILESTONE_LEASE_ACQUIRED", actor_role="controller",  # g0:allow:secrets #748 public event names and test sentinels
            run_id="recovered-lease-SECRET", lease_id="lease-SECRET", expected_revision=1, new_revision=2,  # g0:allow:secrets #748 public event names and test sentinels
            source_head_sha="a" * 40, contract_hash=None, evidence_ids=[], idempotency_key="idem-SECRET",
            payload_for_idempotency={}, details={"lease_id": "lease-SECRET"}, result_snapshot={})
        conn.execute("COMMIT")
    code, data = call(server, "GET", "/api/widget")
    assert code == 200 and data["main"]["worker_active"] and data["main"]["workers"] == ["belt-claude"]
    text = json.dumps(data)
    for secret in ("SECRET", "lease_id", "idempotency", "run_id", "details", server.token):
        assert secret not in text


def test_wrong_host_and_post_are_refused(board):
    server, _ = board
    for path in ("/widget", "/api/widget"):
        assert call(server, "GET", path, Host=f"evil.example:{server.server_port}")[0] == 403
        assert call(server, "POST", path, {"a": 1})[0] == 403
        assert call(server, "POST", path, {"a": 1}, **headers(server)) == (405, {"error": "read_only"})


def test_page_is_served_without_the_token_and_only_reads(board):
    server, _ = board
    code, page = call(server, "GET", "/widget")
    text = page.decode("utf-8")
    assert code == 200 and server.token not in text and "__BOARD_TOKEN__" not in text
    for banned in ("innerHTML", "outerHTML", "insertAdjacentHTML", "document.write", "method:", "POST", "X-Board-Token"):
        assert banned not in text


#: Runs the page's script against a minimal DOM: no HTML parsing exists here, so only text can be shown.
_HARNESS = r"""
const fs = require('fs');
const [page, payload] = process.argv.slice(2);
const script = fs.readFileSync(page, 'utf8').split('<script>')[1].split('</script>')[0];
const node = () => ({textContent: '', hidden: false, children: [], attrs: {},
  append(...c) { this.children.push(...c) }, replaceChildren(...c) { this.children = c },
  setAttribute(k, v) { this.attrs[k] = v }});
const nodes = {};
global.document = {hidden: false, title: '', getElementById: id => nodes[id] ||= node(),
  createElement: node, addEventListener() {}};
const timers = [];
global.setTimeout = f => (timers.push(f), timers.length);
global.clearTimeout = () => {};
let up = true;
global.fetch = async () => { if (!up) throw Error('down'); return {ok: true, json: async () => JSON.parse(payload)} };
const settle = () => new Promise(setImmediate);
(async () => {
  eval(script);
  await settle();
  const first = {title: nodes.title.textContent, kids: nodes.title.children.length, stale: nodes.stale.hidden,
    headline: nodes.headline.textContent, empty: nodes.empty.hidden};
  up = false;
  timers.at(-1)();
  await settle();
  console.log(JSON.stringify({first, after: {title: nodes.title.textContent, stale: nodes.stale.hidden,
    warning: nodes.stale.textContent}}));
})();
"""


@pytest.mark.skipif(shutil.which("node") is None, reason="needs node")
def test_html_title_is_text_and_a_lost_server_keeps_old_data(board, tmp_path):
    _, controller = board
    make(controller, tmp_path, "card-a")
    title = "<img src=x onerror=alert(1)>"
    controller.update_feature_card("card-a", title=title, description="", expected_revision=1, idempotency_key="edit")
    harness = tmp_path / "harness.js"
    harness.write_text(_HARNESS, encoding="utf-8")
    out = subprocess.run(["node", str(harness), str(WIDGET_PAGE), json.dumps(widget_payload(controller, NOW))],
                         capture_output=True, text=True, timeout=60, check=True)
    result = json.loads(out.stdout)
    assert result["first"] == {"title": title, "kids": 0, "stale": True, "headline": "Waiting for you",
                               "empty": True}
    assert result["after"]["title"] == title and result["after"]["stale"] is False
    assert "old data" in result["after"]["warning"]
