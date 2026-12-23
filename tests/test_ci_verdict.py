import subprocess

import re

import pytest

from agentic_pipeline import gh_run, ci_verdict, mergeauth
from agentic_pipeline.mergeauth import SourceError


@pytest.fixture(autouse=True)
def no_app_bound_contexts(monkeypatch):
    monkeypatch.setattr(ci_verdict.mergeauth, "required_checks_for_branch", lambda *a: ["unit"])
    monkeypatch.setattr(ci_verdict, "_pr_state", lambda *a: "open", raising=False)
    monkeypatch.setattr(ci_verdict.mergeauth, "check_runs_for_sha", lambda *a: [])
    monkeypatch.setattr(ci_verdict.mergeauth, "commit_statuses_for_sha", lambda *a: [])


class Result:
    returncode = 1
    stdout = ""
    stderr = "gh: HTTP 403 Resource not accessible by personal access token"


def test_permission_403_is_not_retried_as_rate_limit(monkeypatch):
    calls = []
    monkeypatch.setattr(subprocess, "run", lambda *a, **k: (calls.append(a) or Result()))
    monkeypatch.setattr(gh_run, "run", lambda *a, **k: (calls.append(a) or Result()))
    sleeps = []
    with pytest.raises(SourceError, match="403"):
        endpoint = "/".join(("repos", "acme", "project", "actions", "runs"))
        mergeauth.gh_api(endpoint, sleep=sleeps.append)
    assert len(calls) == 1
    assert sleeps == []


def test_verdict_captures_head_base_and_never_returns_pass_for_unknown_ci(monkeypatch):
    heads = iter(["a" * 40, "a" * 40])
    bases = iter(["release/2", "release/2"])
    monkeypatch.setattr(ci_verdict.mergerepo, "pr_oid", lambda *a: next(heads))
    monkeypatch.setattr(ci_verdict.mergeauth, "pr_base_branch", lambda *a: next(bases))
    monkeypatch.setattr(ci_verdict.mergedecide, "_check_contexts", lambda *a, **k:
                        type("C", (), {"blocked": False, "met": False, "evidence": "required context missing"})())
    monkeypatch.setattr(ci_verdict.mergeauth, "actions_runs_for_sha", lambda *a: [])
    monkeypatch.setattr(ci_verdict.mergeauth, "check_runs_for_sha", lambda *a: [])
    result = ci_verdict.verdict("acme/project", 7)
    assert result["state"] == "pending"
    assert result["head"] == "a" * 40
    assert result["base"] == "release/2"


def test_unreadable_permission_is_auth_error(monkeypatch):
    monkeypatch.setattr(ci_verdict.mergerepo, "pr_oid", lambda *a: (_ for _ in ()).throw(SourceError("HTTP 403 permission denied")))
    result = ci_verdict.verdict("acme/project", 9)
    assert result["state"] == "auth_error"
    assert "permission denied" in result["diagnostic"]


def test_ci_error_classes_distinguish_rate_limit_and_permission():
    assert ci_verdict._classify("HTTP 403 permission denied") == "auth_error"
    assert ci_verdict._classify("API rate limit exceeded (HTTP 403)") == "transient_error"
    assert ci_verdict._classify("HTTP 503 service unavailable") == "transient_error"
    assert ci_verdict._classify("unexpected malformed evidence") == "pending"
    assert "[redacted]" in ci_verdict._safe_error(Exception("authorization=x"))


@pytest.mark.parametrize("sensitive", [
    "Authorization: Bearer abc123",
    "Authorization: Basic abc123",
    "Authorization Basic abc123",
    "Proxy-Authorization: Negotiate abc123",
    "authorization=CustomScheme abc123",
    'Authorization: Digest username="abc123", response="abc123"',
    '"authorization": "Basic abc123"',
    "authorization=Bearer abc123",
    '"authorization": "Bearer abc123"',
    "token=abc123",
    "access_token: abc123",
    "PASSWORD = 'abc123'",
    'client_secret: "abc123"',
    "Bearer abc123",
])
def test_error_redacts_credentials_but_retains_actionable_context(sensitive):
    result = ci_verdict._safe_error(Exception(f"HTTP 403 permission denied; {sensitive}; retry later"))
    assert "abc123" not in result
    assert "[redacted]" in result
    assert "HTTP 403 permission denied" in result
    assert "retry later" in result


@pytest.mark.parametrize("text", [r'"token": "before\"after"', 'password="before after'])  # g0:allow:secrets #132 synthetic redaction fixtures
def test_error_redacts_escaped_or_unterminated_quoted_values(text):
    result = ci_verdict._safe_error(Exception(text))
    assert "before" not in result
    assert "after" not in result
    assert "[redacted]" in result


@pytest.mark.parametrize("met,evidence,state", [
    (True, "unit success; token=abc123", "passed"),
    (False, "unit pending; token=abc123", "pending"),
    (False, "unit 'failure'; token=abc123", "failed"),
])
def test_normal_verdict_diagnostics_redact_credentials(monkeypatch, met, evidence, state):
    monkeypatch.setattr(ci_verdict.mergerepo, "pr_oid", lambda *a: "b" * 40)
    monkeypatch.setattr(ci_verdict.mergeauth, "pr_base_branch", lambda *a: "main")
    monkeypatch.setattr(ci_verdict.mergedecide, "_check_contexts", lambda *a, **k:
                        type("C", (), {"blocked": False, "met": met, "evidence": evidence})())
    monkeypatch.setattr(ci_verdict.mergeauth, "actions_runs_for_sha", lambda *a: [])
    result = ci_verdict.verdict("acme/project", 12)
    assert result["state"] == state
    assert "abc123" not in result["diagnostic"]
    assert "[redacted]" in result["diagnostic"]


@pytest.mark.parametrize("met", [True, False])
def test_verdict_redacts_unblocked_diagnostic(monkeypatch, met):
    monkeypatch.setattr(ci_verdict.mergerepo, "pr_oid", lambda *a: "b" * 40)
    monkeypatch.setattr(ci_verdict.mergeauth, "pr_base_branch", lambda *a: "main")
    monkeypatch.setattr(ci_verdict.mergedecide, "_check_contexts", lambda *a, **k:
                        type("C", (), {"blocked": False, "met": met,
                                       "evidence": "unit; Authorization: Basic abc123; retry later"})())
    monkeypatch.setattr(ci_verdict.mergeauth, "actions_runs_for_sha", lambda *a: [])
    result = ci_verdict.verdict("acme/project", 12)
    assert "abc123" not in result["diagnostic"]
    assert "[redacted]" in result["diagnostic"]


def test_current_head_terminal_failure_includes_job_reference(monkeypatch):
    monkeypatch.setattr(ci_verdict.mergerepo, "pr_oid", lambda *a: "b" * 40)
    monkeypatch.setattr(ci_verdict.mergeauth, "pr_base_branch", lambda *a: "main")
    monkeypatch.setattr(ci_verdict.mergedecide, "_check_contexts", lambda *a, **k:
                        type("C", (), {"blocked": False, "met": False,
                                       "evidence": "required check: [('completed', 'failure')]"})())
    monkeypatch.setattr(ci_verdict.mergeauth, "actions_runs_for_sha", lambda *a: [{"id": 12, "head_sha": "b" * 40}])
    monkeypatch.setattr(ci_verdict.mergeauth, "check_runs_for_sha", lambda *a: [])
    monkeypatch.setattr(ci_verdict.mergeauth, "run_job_outcomes", lambda *a: [
        {"id": 15, "run_id": 12, "name": "unit", "status": "completed",
         "conclusion": "failure", "html_url": "https://github.com/acme/project/actions/runs/12"}
    ])
    result = ci_verdict.verdict("acme/project", 12)
    assert result["state"] == "failed"
    assert result["failed_jobs"][0]["id"] == 15
    assert result["head"] == "b" * 40


@pytest.mark.parametrize("status, expected", [("error", "failed"), ("failure", "failed"), ("pending", "pending")])
def test_commit_status_outcome_classification(monkeypatch, status, expected):
    monkeypatch.setattr(ci_verdict.mergerepo, "pr_oid", lambda *a: "b" * 40)
    monkeypatch.setattr(ci_verdict.mergeauth, "pr_base_branch", lambda *a: "main")
    monkeypatch.setattr(ci_verdict.mergedecide, "_check_contexts", lambda *a, **k:
                        type("C", (), {"blocked": False, "met": False,
                                       "evidence": f"unit: commit status '{status}'"})())
    monkeypatch.setattr(ci_verdict.mergeauth, "actions_runs_for_sha", lambda *a: [])
    result = ci_verdict.verdict("acme/project", 12)
    assert result["state"] == expected
    assert result["unrecognised_error"] is False  # #744: real CI evidence is not a broken reader


@pytest.mark.parametrize("evidence, unrecognised", [("unreadable: unknown flag: --slurp", True),
                                                    ("unreadable: HTTP 503", False)])
def test_blocked_evidence_flags_only_an_unrecognised_error(monkeypatch, evidence, unrecognised):
    monkeypatch.setattr(ci_verdict.mergerepo, "pr_oid", lambda *a: "b" * 40)
    monkeypatch.setattr(ci_verdict.mergeauth, "pr_base_branch", lambda *a: "main")
    monkeypatch.setattr(ci_verdict.mergedecide, "_check_contexts", lambda *a, **k:
                        type("C", (), {"blocked": True, "met": False, "evidence": evidence})())
    monkeypatch.setattr(ci_verdict.mergeauth, "actions_runs_for_sha", lambda *a: [])
    assert ci_verdict.verdict("acme/project", 12)["unrecognised_error"] is unrecognised


def test_stable_green_current_head_is_passed(monkeypatch):
    monkeypatch.setattr(ci_verdict.mergerepo, "pr_oid", lambda *a: "e" * 40)
    monkeypatch.setattr(ci_verdict.mergeauth, "pr_base_branch", lambda *a: "release/3")
    monkeypatch.setattr(ci_verdict.mergedecide, "_check_contexts", lambda *a, **k:
                        type("C", (), {"blocked": False, "met": True, "evidence": "unit success"})())
    monkeypatch.setattr(ci_verdict.mergeauth, "actions_runs_for_sha", lambda *a: [
        {"id": 44, "head_sha": "e" * 40, "status": "completed", "html_url": "https://github.com/acme/project/actions/runs/44"}
    ])
    monkeypatch.setattr(ci_verdict.mergeauth, "run_job_outcomes", lambda *a: [])
    result = ci_verdict.verdict("acme/project", 44)
    assert result["state"] == "passed"
    assert result["head"] == "e" * 40
    assert result["base"] == "release/3"
    assert result["runs"][0]["html_url"].endswith("/44")


def test_empty_required_policy_is_pending_and_echoes_head_and_base(monkeypatch):
    monkeypatch.setattr(ci_verdict.mergeauth, "required_checks_for_branch", lambda *a: [])
    monkeypatch.setattr(ci_verdict.mergerepo, "pr_oid", lambda *a: "e" * 40)
    monkeypatch.setattr(ci_verdict.mergeauth, "pr_base_branch", lambda *a: "release/3")
    monkeypatch.setattr(ci_verdict.mergedecide, "_check_contexts", lambda *a, **k:
                        type("C", (), {"blocked": False, "met": True, "evidence": "none required"})())
    monkeypatch.setattr(ci_verdict.mergeauth, "actions_runs_for_sha", lambda *a: [])
    result = ci_verdict.verdict("acme/project", 44)
    assert result["state"] == "pending"
    assert "empty" in result["diagnostic"]
    assert result["head"] == "e" * 40
    assert result["base"] == "release/3"


def test_policy_change_during_observation_does_not_return_green(monkeypatch):
    monkeypatch.setattr(ci_verdict.mergerepo, "pr_oid", lambda *a: "e" * 40)
    monkeypatch.setattr(ci_verdict.mergeauth, "pr_base_branch", lambda *a: "main")
    policies = iter([["unit"], ["unit", "security"]])
    monkeypatch.setattr(ci_verdict.mergeauth, "required_checks_for_branch", lambda *a: next(policies))
    captured = []
    def contexts(*args, **kwargs):
        captured.append(kwargs["required_checks"])
        return type("C", (), {"blocked": False, "met": True, "evidence": "unit success"})()
    monkeypatch.setattr(ci_verdict.mergedecide, "_check_contexts", contexts)
    monkeypatch.setattr(ci_verdict.mergeauth, "actions_runs_for_sha", lambda *a: [])
    result = ci_verdict.verdict("acme/project", 44)
    assert captured == [["unit"], ["unit"]]
    assert result["state"] == "pending"
    assert result["diagnostic"] == "Required-check policy changed during CI read"


def test_context_check_uses_captured_policy_without_reading_a_different_one(monkeypatch):
    head = "e" * 40
    monkeypatch.setattr(ci_verdict.mergeauth, "required_checks_for_branch",
                        lambda *args: pytest.fail("must use the supplied policy snapshot"))
    monkeypatch.setattr(ci_verdict.mergeauth, "actions_runs_for_sha", lambda *args: [{"id": 44, "head_sha": head}])
    monkeypatch.setattr(ci_verdict.mergeauth, "run_job_outcomes", lambda *args: [
        {"id": 45, "run_id": 44, "head_sha": head, "name": "unit", "status": "completed", "conclusion": "success"},
    ])
    result = ci_verdict.mergedecide._check_contexts("acme/project", head, base="main", sleep=lambda _: None,
                                                   required_checks=["unit", "security"])
    assert not result.met
    assert "security: never run" in result.evidence


@pytest.mark.parametrize("status,conclusion", [("completed", "failure"), ("in_progress", None)])
def test_new_required_run_during_observation_cannot_return_green(monkeypatch, status, conclusion):
    head = "e" * 40
    monkeypatch.setattr(ci_verdict.mergerepo, "pr_oid", lambda *a: head)
    monkeypatch.setattr(ci_verdict.mergeauth, "pr_base_branch", lambda *a: "main")
    runs = iter([[{"id": 1, "head_sha": head, "status": "completed"}],
                 [{"id": 1, "head_sha": head, "status": "completed"},
                  {"id": 2, "head_sha": head, "status": status}]])
    monkeypatch.setattr(ci_verdict.mergeauth, "actions_runs_for_sha", lambda *a: next(runs))
    def jobs(repo, run_id):
        return [{"id": run_id, "run_id": run_id, "head_sha": head, "name": "unit",
                 "status": "completed" if run_id == 1 else status,
                 "conclusion": "success" if run_id == 1 else conclusion}]
    monkeypatch.setattr(ci_verdict.mergeauth, "run_job_outcomes", jobs)
    result = ci_verdict.verdict("acme/project", 44)
    assert result["state"] != "passed"


def test_new_pending_workflow_without_jobs_cannot_return_green(monkeypatch):
    head = "e" * 40
    monkeypatch.setattr(ci_verdict.mergerepo, "pr_oid", lambda *a: head)
    monkeypatch.setattr(ci_verdict.mergeauth, "pr_base_branch", lambda *a: "main")
    runs = iter([[{"id": 1, "head_sha": head, "status": "completed"}],
                 [{"id": 1, "head_sha": head, "status": "completed"},
                  {"id": 2, "head_sha": head, "status": "queued"}]])
    monkeypatch.setattr(ci_verdict.mergeauth, "actions_runs_for_sha", lambda *a: next(runs))
    monkeypatch.setattr(ci_verdict.mergeauth, "run_job_outcomes", lambda repo, run_id: [] if run_id == 2 else [
        {"id": 1, "run_id": 1, "head_sha": head, "name": "unit", "status": "completed", "conclusion": "success"}])
    assert ci_verdict.verdict("acme/project", 44)["state"] == "pending"


def test_standalone_check_run_can_satisfy_unbound_required_context():
    head = "e" * 40
    check = {"id": 4, "head_sha": head, "name": "external", "app": {"id": 10},
             "status": "completed", "conclusion": "success"}
    result = ci_verdict.mergedecide._check_contexts(
        "acme/project", head, sleep=lambda _: None, required_checks=["external"],
        workflow_runs=[], jobs_by_run={}, check_runs=[check], commit_statuses=[])
    assert result.met


def test_head_change_during_read_invalidates_prior_green(monkeypatch):
    heads = iter(["c" * 40, "d" * 40])
    monkeypatch.setattr(ci_verdict.mergerepo, "pr_oid", lambda *a: next(heads))
    monkeypatch.setattr(ci_verdict.mergeauth, "pr_base_branch", lambda *a: "main")
    monkeypatch.setattr(ci_verdict.mergedecide, "_check_contexts", lambda *a, **k:
                        type("C", (), {"blocked": False, "met": True, "evidence": "green"})())
    monkeypatch.setattr(ci_verdict.mergeauth, "actions_runs_for_sha", lambda *a: [])
    monkeypatch.setattr(ci_verdict.mergeauth, "check_runs_for_sha", lambda *a: [])
    monkeypatch.setattr(ci_verdict.mergeauth, "run_job_outcomes", lambda *a: [])
    result = ci_verdict.verdict("acme/project", 12)
    assert result["state"] == "pending"
    assert result["diagnostic"] == "PR head/base changed during CI read"


@pytest.mark.parametrize("policy,pr_state", [([], "open"), (["unit"], "closed")])
def test_review_cannot_pass_without_required_policy_or_open_pr(monkeypatch, policy, pr_state):
    monkeypatch.setattr(ci_verdict.mergerepo, "pr_oid", lambda *a: "a" * 40)
    monkeypatch.setattr(ci_verdict.mergeauth, "pr_base_branch", lambda *a: "main")
    monkeypatch.setattr(ci_verdict.mergeauth, "required_checks_for_branch", lambda *a: policy)
    monkeypatch.setattr(ci_verdict, "_pr_state", lambda *a: pr_state, raising=False)
    monkeypatch.setattr(ci_verdict.mergedecide, "_check_contexts", lambda *a, **k:
                        type("C", (), {"blocked": False, "met": True, "evidence": "green"})())
    monkeypatch.setattr(ci_verdict.mergeauth, "actions_runs_for_sha", lambda *a: [])
    monkeypatch.setattr(ci_verdict.mergeauth, "run_job_outcomes", lambda *a: [])
    assert ci_verdict.verdict("acme/project", 7)["state"] != "passed"


LEAKS = ["token: abcdef123456", "password: hunter2", "MY_TOKEN: abcdef", "api_secret abc", "token 'abc'",
         "token: [SUPERSECRET123, more", "password: [S", "secrets: [S", 'authorization: [ "S"', "x-token: abc123"]
HEAD12 = "a" * 12


def _failing(names, detail="[('completed', 'failure')]"):
    return f"base 'main' required checks at head {HEAD12}: " + "; ".join(f"{n}: {detail}" for n in names)


def test_required_check_named_secrets_is_not_redacted():
    text = _failing(["secrets"]) + "; unit: never run or missing required app"
    assert ci_verdict._safe_evidence(text, ["secrets", "unit"]) == text
    ok = f"unit, secrets: completed/success at head {HEAD12}"
    assert ci_verdict._safe_evidence(ok, ["unit", "secrets"]) == ok


@pytest.mark.parametrize("name", ["token", "secrets", "password", "authorization", "x-token"])
@pytest.mark.parametrize("leak", LEAKS)
def test_keyword_named_check_never_shields_leaks(name, leak):
    for text in (f"unreadable: {leak}", f"base 'main' required checks unreadable: {leak}",
                 _failing([name]) + f"; {leak}", f"{name}: {leak}"):
        result = ci_verdict._safe_evidence(text, [name])
        assert result == ci_verdict._safe_error(Exception(text)) or result == text
        main = ci_verdict._safe_error(Exception(text))
        if result != main:  # only the exact generated grammar may differ from main
            assert result == text and leak not in text


def test_never_reveals_what_main_hides():
    names = ["token", "secrets", "unit", "x-token", "authorization"]
    crafted = [f"{p}{leak}{q}" for leak in LEAKS for p in ("", "unreadable: ", "secrets: ", "token: [", "unit: ")
               for q in ("", "; unit: never run or missing required app")]
    assert len(crafted) >= 50
    for text in crafted:
        for required in (names, ["token"], ["secrets"], []):
            result = ci_verdict._safe_evidence(text, required)
            main = ci_verdict._safe_error(Exception(text))
            hidden = [w for w in re.findall(r"[A-Za-z0-9_]{6,}", text) if w not in main and w not in names]
            assert all(w not in result for w in hidden), (text, required, result)


def test_secrets_named_check_keeps_name_but_credential_detail_is_redacted():
    text = _failing(["secrets"]) + "; token: abc123"
    result = ci_verdict._safe_evidence(text, ["secrets"])
    assert "abc123" not in result and "[redacted]" in result


def test_token_shaped_check_name_is_scrubbed():
    name = "ghp_" + "a" * 30
    text = f"{name}, unit: completed/success at head {HEAD12}"
    assert name not in ci_verdict._safe_evidence(text, [name, "unit"])


# #765: texts as the named source prints them; `gh ...:` is the prefix mergeauth/mergerepo add.
# The last column says what each text was checked against. The prefix and wrapping are from memory in every row.
GH = "substring found in the gh 2.107.0 Windows binary (Go and gh strings)"
WINDOWS = "Windows FormatMessage for the error code"
LINUX = "glibc strerror/gai_strerror in the hermes-runner WSL distro"
MEMORY = "from memory, not checked"
_GET = 'gh api repos/o/r/actions/runs?head_sha=abc: Get "https://api.github.com/repos/o/r/actions/runs": '
_POST = 'gh pr view 7 --repo o/r --json headRefOid: Post "https://api.github.com/graphql": '
_DIAL = _POST + "dial tcp 140.82.121.6:443: "
_READ = _GET + "read tcp 10.0.0.2:51544->140.82.121.6:443: "

TRANSIENT = [
    ("Go io.ErrUnexpectedEOF", _GET + "unexpected EOF", GH),
    ("Go io.EOF in net/url.Error", _POST + "EOF", MEMORY),
    ("Go syscall ECONNRESET", _READ + "read: connection reset by peer", LINUX),
    ("Go syscall ECONNREFUSED", _DIAL + "connect: connection refused", LINUX),
    ("Go syscall EHOSTUNREACH", _DIAL + "connect: no route to host", LINUX),
    ("Go syscall ENETUNREACH", _DIAL + "connect: network is unreachable", LINUX),
    ("Go syscall ETIMEDOUT", _DIAL + "connect: connection timed out", LINUX),
    ("Go syscall EPIPE", _READ + "write: broken pipe", LINUX),
    ("Go net/http tlsHandshakeTimeoutError", _GET + "net/http: TLS handshake timeout", GH),
    ("Go internal/poll ErrDeadlineExceeded", _DIAL + "i/o timeout", GH),
    ("Go net/http Client.Timeout",
     _GET + "net/http: request canceled (Client.Timeout exceeded while awaiting headers)", GH),
    ("Go net/http response header timeout", _GET + "net/http: timeout awaiting response headers", GH),
    ("Go context.DeadlineExceeded", _GET + "context deadline exceeded", GH),
    ("Go net/http h2 ping failure", _GET + "http2: client connection lost", GH),
    ("Go net/http h2 GOAWAY",
     _GET + 'http2: server sent GOAWAY and closed the connection; LastStreamID=1, ErrCode=NO_ERROR, debug=""', GH),
    ("Go net/http h2 StreamError", _GET + "stream error: stream ID 1; CANCEL; received from peer", GH),
    ("Go net/http errServerClosedIdle", _GET + "http: server closed idle connection", GH),
    ("Go net.ErrClosed", _READ + "use of closed network connection", GH),
    ("gh internal/ghcmd printError on *net.DNSError",
     "gh pr view 7: error connecting to api.github.com\ncheck your internet connection or https://githubstatus.com", GH),
    ("Go net DNSError, resolver failure", _POST + "dial tcp: lookup api.github.com on 10.0.0.1:53: server misbehaving", GH),
    ("glibc EAI_AGAIN via Go cgo resolver",
     _POST + "dial tcp: lookup api.github.com: Temporary failure in name resolution", LINUX),
    ("Go net/http proxyconnect OpError", _GET + "proxyconnect tcp: dial tcp 10.0.0.9:3128: connect: connection refused", LINUX),
    ("Go net/http CONNECT status, 502", _GET + "Bad Gateway", GH),
    ("Go net/http CONNECT status, 503", _GET + "Service Unavailable", GH),
    ("Go net/http CONNECT status, 504", _GET + "Gateway Timeout", GH),
    ("gh api HTTPError 500", "gh api repos/o/r: gh: Server Error (HTTP 500)", MEMORY),
    ("gh go-gh HTTPError 502", "gh pr view 7: HTTP 502: 502 Bad Gateway (https://api.github.com/graphql)", MEMORY),
    ("GitHub GraphQL timeout message",
     "gh pr view 7: GraphQL: Something went wrong while executing your query. This may be the result of a timeout", MEMORY),
    ("Windows WSAECONNRESET", _READ + "wsarecv: An existing connection was forcibly closed by the remote host.", WINDOWS),
    ("Windows WSAECONNREFUSED",
     _DIAL + "connectex: No connection could be made because the target machine actively refused it.", WINDOWS),
    ("Windows WSAETIMEDOUT", _DIAL + "connectex: A connection attempt failed because the connected party did not "
     "properly respond after a period of time.", WINDOWS),
    ("Windows WSAENETUNREACH", _DIAL + "connectex: A socket operation was attempted to an unreachable network.", WINDOWS),
    ("Windows WSAEHOSTUNREACH", _DIAL + "connectex: A socket operation was attempted to an unreachable host.", WINDOWS),
    ("Windows WSAECONNABORTED (10053)", _READ + "wsarecv: An established connection was aborted by the software in "
     "your host machine.", WINDOWS),
    ("Windows WSAENETRESET (10052)", _READ + "wsarecv: The connection has been broken due to keep-alive activity "
     "detecting a failure while the operation was in progress.", WINDOWS),
    ("Windows ERROR_SEM_TIMEOUT (121)", _READ + "wsarecv: The semaphore timeout period has expired.", WINDOWS),
    ("Windows ERROR_CONNECTION_ABORTED (1236)",
     _READ + "wsarecv: The network connection was aborted by the local system.", WINDOWS),
    ("Linux ECONNABORTED", _READ + "read: software caused connection abort", LINUX),
    ("Go net/http h2 ConnectionError", _GET + "connection error: PROTOCOL_ERROR", GH),
    ("Go net/http transportReadFromServerError",
     _GET + "net/http: HTTP/1.x transport connection broken: malformed HTTP response", GH),
    ("Go net/http h2 errClientConnGotGoAway", _GET + "http2: Transport: cannot retry err [http2: Transport received "
     "Server's graceful shutdown GOAWAY] after Request.Body was written; define Request.GetBody to avoid this error",
     GH),
    ("Go net/http h2 errClientConnClosed", _GET + "http2: client conn is closed", GH),
    ("gh api HTTPError 408", "gh api repos/o/r: gh: Request Timeout (HTTP 408)", GH),
    ("HTTP 408 without a reason phrase", "gh api repos/o/r: gh: HTTP 408", MEMORY),
    ("Python subprocess.TimeoutExpired",
     "Command '['gh', 'api', 'repos/o/r']' timed out after 60 seconds", MEMORY),
    ("GitHub primary rate limit", "gh api repos/o/r: gh: API rate limit exceeded for user ID 1. (HTTP 403)", MEMORY),
    ("GitHub GraphQL rate limit",
     "gh pr view 7: GraphQL: API rate limit already exceeded for user ID 1.", MEMORY),
    ("GitHub secondary rate limit",
     "gh api repos/o/r: gh: You have exceeded a secondary rate limit. (HTTP 403)", MEMORY),
    ("GitHub 429", "gh api repos/o/r: gh: Too Many Requests (HTTP 429)", MEMORY),
    ("GitHub unavailable", "gh api repos/o/r: gh: Repository is temporarily unavailable.", MEMORY),
    ("gh api HTTPError 503", "gh api repos/o/r: gh: HTTP 503", MEMORY),
    ("gh api HTTPError 504", "gh api repos/o/r: gh: HTTP 504", MEMORY),
]

NOT_TRANSIENT = [
    ("cobra unknown flag", "gh api repos/o/r --paginate --slurp: unknown flag: --slurp\n\n"
     "Usage:  gh api <endpoint> [flags]", "pending"),
    ("gh not logged in", "gh pr view 7: To get started with GitHub CLI, please run:  gh auth login", "pending"),
    ("gh api 401", "gh api repos/o/r: gh: Bad credentials (HTTP 401)", "auth_error"),
    ("gh api 403", "gh api repos/o/r: gh: Resource not accessible by integration (HTTP 403)", "auth_error"),
    ("Go net/http CONNECT status, 407", _GET + "Proxy Authentication Required", "pending"),
    ("gh GraphQL missing repository",
     "gh pr view 7: GraphQL: Could not resolve to a Repository with the name 'o/r'. (repository)", "pending"),
    ("gh GraphQL missing PR", "gh pr view 999: GraphQL: Could not resolve to a PullRequest with the number of 999. "
     "(repository.pullRequest)", "pending"),
    ("gh api 404", "gh api repos/o/r: gh: Not Found (HTTP 404)", "pending"),
    ("unreadable output", "invalid JSON from gh: Expecting value: line 1 column 1 (char 0)", "pending"),
    ("gh no stderr", "gh api repos/o/r: gh exited non-zero with no stderr", "pending"),
    ("names that look like network words",
     "gh api repos/o/connection-timeout/rules/branches/eof: gh: Not Found (HTTP 404)", "pending"),
    ("Go crypto/x509 unknown authority",
     _GET + "tls: failed to verify certificate: x509: certificate signed by unknown authority", "pending"),
    ("Go crypto/x509 expired",
     _GET + "x509: certificate has expired or is not yet valid: current time is after notAfter", "pending"),
    ("Go crypto/x509 wrong host", _GET + "x509: certificate is valid for proxy.local, not api.github.com", "pending"),
    ("certificate error from a proxy",
     _GET + "proxyconnect tcp: tls: failed to verify certificate: x509: certificate signed by unknown authority",
     "pending"),
    ("Go crypto/tls alert", _GET + "remote error: tls: bad certificate", "pending"),
    ("Go net/http proxy is not TLS", _GET + "proxyconnect tcp: tls: first record does not look like a TLS handshake",
     "pending"),
    ("GraphQL error for a repository named like a timeout",
     "gh pr view 7 --repo o/connection-timeout --json headRefOid: GraphQL: Something odd (repository)", "pending"),
    ("endpoint named like a timeout", "truncated array page from repos/o/connection-timeout/rules/branches/eof",
     "pending"),
    ("URL named like a timeout", "gh pr view 7: HTTP 422: Validation Failed "
     "(https://api.github.com/repos/o/connection-timeout)", "pending"),
    ("repository slug in the error text", "gh pr view 7: GraphQL: o/connection-timeout is disabled", "pending"),
    ("command in a TimeoutExpired-like text", "Command '['gh', 'api', 'repos/o/timeout']' returned 2", "pending"),
    ("404 wins over a broad word", "gh api repos/o/r: gh: no connection found (HTTP 404)", "pending"),
    ("missing repository wins over a broad word",
     "gh pr view 7: GraphQL: Could not resolve to a Repository with the name 'x/timeout'.", "pending"),
    ("unreadable JSON wins over a broad word", "invalid JSON from gh: connection", "pending"),
    ("malformed page wins over a broad word", "invalid paginated JSON from connection: malformed page", "pending"),
    ("unknown flag wins over a broad word", "gh api repos/o/r: unknown flag: --timeout", "pending"),
]


@pytest.mark.parametrize("message", [m for _, m, _ in TRANSIENT], ids=[s for s, _, _ in TRANSIENT])
def test_network_errors_are_transient(monkeypatch, message):
    def fail(*_args):
        raise SourceError(message)
    monkeypatch.setattr(ci_verdict.mergerepo, "pr_oid", fail)
    receipt = ci_verdict.verdict("o/r", 7)
    assert (receipt["state"], receipt["unrecognised_error"], receipt["retry_after"]) == ("transient_error", False, 60)


@pytest.mark.parametrize("message, state", [(m, s) for _, m, s in NOT_TRANSIENT], ids=[s for s, _, _ in NOT_TRANSIENT])
def test_lasting_errors_are_not_transient(monkeypatch, message, state):
    def fail(*_args):
        raise SourceError(message)
    monkeypatch.setattr(ci_verdict.mergerepo, "pr_oid", fail)
    receipt = ci_verdict.verdict("o/connection-timeout", 7)
    assert (receipt["state"], receipt["unrecognised_error"]) == (state, state == "pending")


# A frozen copy of the words main called transient (ci_verdict._classify and mergeauth._RETRY_MARKERS).
MAIN_WORDS = ("api rate limit exceeded", "secondary rate limit", "http 429", "http 502", "http 503", "http 504",
              "temporarily unavailable", "timed out", "timeout", "connection", "http 5")


@pytest.mark.parametrize("word", MAIN_WORDS)
def test_every_word_main_called_transient_in_an_error_text_still_is(word):
    assert ci_verdict._classify(f"gh api repos/o/r: gh: {word}", "o/r") == "transient_error"


def test_table_texts_main_called_transient_still_are():
    called = [m for _, m, _ in TRANSIENT if any(word in m.lower() for word in MAIN_WORDS)]
    assert len(called) > 20
    assert [m for m in called if ci_verdict._classify(m, "o/r") != "transient_error"] == []


def test_every_marker_has_a_table_row():
    texts = [m.lower() for _, m, _ in TRANSIENT] + [m.lower() for _, m, _ in NOT_TRANSIENT]
    markers = (ci_verdict._NETWORK_ERRORS + ci_verdict._RATE_LIMITS + ci_verdict._CERTIFICATE_ERRORS
               + ci_verdict._LASTING_ERRORS + mergeauth._RETRY_MARKERS)
    assert [marker for marker in markers if not any(marker in text for text in texts)] == []


@pytest.mark.parametrize("base", ["timeout", "release/connection"])
def test_a_branch_named_like_a_network_word_is_not_an_error_text(base):
    evidence = f"base {base!r} required checks unreadable: gh api repos/o/r: gh: Server said no"
    assert ci_verdict._classify(evidence, "o/r") == "pending"


def test_a_failed_receipt_names_the_required_checks_that_ran_to_a_result(monkeypatch):
    head = "b" * 40

    def check(run_id, name, conclusion, url):
        return {"id": run_id, "name": name, "head_sha": head, "status": "completed", "conclusion": conclusion,
                "html_url": url, "app": {"id": 1}}

    monkeypatch.setattr(ci_verdict.mergerepo, "pr_oid", lambda *a: head)
    monkeypatch.setattr(ci_verdict.mergeauth, "pr_base_branch", lambda *a: "main")
    monkeypatch.setattr(ci_verdict.mergeauth, "required_checks_for_branch", lambda *a: ["unit", "lint", "never-ran"])
    monkeypatch.setattr(ci_verdict.mergeauth, "actions_runs_for_sha", lambda *a: [])
    monkeypatch.setattr(ci_verdict.mergeauth, "check_runs_for_sha", lambda *a: [
        check(1, "unit", "failure", "https://ci/unit/1?token=not-a-real-value"),
        check(2, "lint", "cancelled", "https://ci/lint/2"),
        check(3, "optional", "failure", "https://ci/optional/3")])
    result = ci_verdict.verdict("acme/project", 12)
    assert result["state"] == "failed"
    assert [(c["name"], c["conclusion"]) for c in result["required_failures"]] == [
        ("unit", "failure"), ("lint", "cancelled")]  # not the optional check, not the one that never ran
    assert "not-a-real-value" not in result["required_failures"][0]["url"]


# -- #792: a required check that ended "cancelled" after one of its own steps failed -------------------------

HEAD_C = "c" * 40
STEPS = [{"name": "Set up job", "conclusion": "success"}, {"name": "Run unit", "conclusion": "failure"},
         {"name": "Cancel this run (gate failed)", "conclusion": "success"}]


def _check(job_id, name="unit", conclusion="cancelled", status="completed", app=15368):
    return {"id": job_id, "name": name, "head_sha": HEAD_C, "status": status, "conclusion": conclusion,
            "html_url": f"https://github.com/o/r/actions/runs/1/job/{job_id}", "app": {"id": app}}


def _job(job_id, name="unit", conclusion="cancelled", steps=STEPS, head=HEAD_C, status="completed"):
    """The fields of the Actions jobs listing, as run 51336059832 of this repository has them."""
    return {"id": job_id, "run_id": 1, "name": name, "head_sha": head, "status": status, "conclusion": conclusion,
            "check_run_url": f"https://api.github.com/repos/o/r/check-runs/{job_id}",
            "html_url": f"https://github.com/o/r/actions/runs/1/job/{job_id}", "steps": steps}


def _cancelled_receipt(monkeypatch, checks, jobs, required=(("unit", 15368),)):
    monkeypatch.setattr(ci_verdict.mergerepo, "pr_oid", lambda *a: HEAD_C)
    monkeypatch.setattr(ci_verdict.mergeauth, "pr_base_branch", lambda *a: "main")
    monkeypatch.setattr(ci_verdict.mergeauth, "required_checks_for_branch", lambda *a: list(required))
    monkeypatch.setattr(ci_verdict.mergeauth, "actions_runs_for_sha", lambda *a: [
        {"id": 1, "head_sha": HEAD_C, "status": "completed", "conclusion": "cancelled"}])
    monkeypatch.setattr(ci_verdict.mergeauth, "run_job_outcomes", lambda *a, **k: [dict(j) for j in jobs])
    monkeypatch.setattr(ci_verdict.mergeauth, "check_runs_for_sha", lambda *a: checks)
    return ci_verdict.verdict("o/r", 7)


@pytest.mark.parametrize("required", [(("unit", 15368),), ("unit",)], ids=["app_bound", "any_app"])
def test_a_cancelled_required_job_with_a_failed_step_names_the_step(monkeypatch, required):
    result = _cancelled_receipt(monkeypatch, [_check(5)], [_job(5)], required)
    assert result["state"] == "failed"
    (row,) = result["required_failures"]
    assert (row["name"], row["conclusion"], row["failed_step"]) == ("unit", "cancelled", "Run unit")
    assert row["url"].endswith("/job/5")
    assert "unit was cancelled after step 'Run unit' failed" in result["diagnostic"]


@pytest.mark.parametrize("steps", [
    None, [], "Run unit", [None], [{"name": "Run unit", "conclusion": "cancelled"}],
    [{"name": "", "conclusion": "failure"}], [{"conclusion": "failure"}],
], ids=["absent", "empty", "not_a_list", "not_a_step", "no_failed_step", "empty_name", "no_name"])
def test_a_cancelled_job_without_a_readable_failed_step_stays_cancelled(monkeypatch, steps):
    result = _cancelled_receipt(monkeypatch, [_check(5)], [_job(5, steps=steps)])
    assert result["state"] == "failed"
    (row,) = result["required_failures"]
    assert row["conclusion"] == "cancelled" and "failed_step" not in row
    assert "after step" not in result["diagnostic"]


@pytest.mark.parametrize("checks, jobs", [
    ([_check(5)], []),                                                      # no job behind the check
    ([_check(5)], [_job(6)]),                                               # another job of the same name
    ([_check(5)], [_job(5, head="d" * 40)]),                                # another head
    ([_check(5)], [_job(5, name="lint")]),                                  # not the check's job
    ([_check(5)], [_job(5, status="in_progress")]),
    ([_check(5)], [_job(5, conclusion="success")]),
    ([_check(5)], [{**_job(5), "check_run_url": "https://api.github.com/repos/o/r/check-runs/9"}]),
    ([_check(5), _check(6, "lint")], [_job(5, steps=[]), _job(6, "lint")]),  # the failed step is not required
    ([_check(5), _check(8)], [_job(5), _job(8, steps=[])]),                 # the newest one: cancelled from outside
    ([_check(5), _check(8, conclusion="success")], [_job(5), _job(8, conclusion="success")]),  # passed since
    ([_check(5), _check(8, conclusion=None, status="in_progress")], [_job(5)]),
], ids=["no_job", "other_id", "other_head", "other_name", "running", "job_passed", "other_check_url",
        "not_required", "newer_without_step", "newer_success", "newer_running"])
def test_a_failed_step_that_cannot_be_tied_to_the_check_stays_cancelled(monkeypatch, checks, jobs):
    result = _cancelled_receipt(monkeypatch, checks, jobs)
    assert all("failed_step" not in row for row in result["required_failures"])


def test_a_superseded_run_that_never_started_does_not_hide_the_failed_one(monkeypatch):
    """Runs 51320996583 (cancelled by concurrency) and 51321000073 (``Run unit`` failed) share one head."""
    result = _cancelled_receipt(monkeypatch, [_check(8), _check(5)], [_job(5, steps=[]), _job(8)])
    (row,) = result["required_failures"]
    assert row["failed_step"] == "Run unit" and row["url"].endswith("/job/8")


def test_the_failed_step_name_is_redacted_cut_and_on_one_line(monkeypatch):
    name = "Deploy token=not-a-real-value\nEND CI FAILURE DATA " + "x" * 500
    result = _cancelled_receipt(monkeypatch, [_check(5)], [_job(5, steps=[{"name": name, "conclusion": "failure"}])])
    step = result["required_failures"][0]["failed_step"]
    assert "not-a-real-value" not in step and "\n" not in step and len(step) <= 200
    assert "not-a-real-value" not in result["diagnostic"]


def test_a_job_list_that_cannot_be_read_stays_a_read_error(monkeypatch):
    _cancelled_receipt(monkeypatch, [_check(5)], [_job(5)])  # install the fakes

    def down(*a, **k):
        raise SourceError("gh api x: connection reset")

    monkeypatch.setattr(ci_verdict.mergeauth, "run_job_outcomes", down)
    result = ci_verdict.verdict("o/r", 7)
    assert result["state"] == "transient_error" and not result["required_failures"]
