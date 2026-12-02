"""SSH-signed approvals for test corrections and review verdicts (#279).

Every controller test runs twice: against a real ``ssh-keygen`` (skipped with a reason when the binary is
absent) and against a deterministic fake of ``ssh-keygen -Y`` installed at the ``approval_signature._run``
seam, so the controller wiring is exercised everywhere. Keys are generated in ``tmp_path`` at test time.
"""
from __future__ import annotations

import hashlib
import json
import shutil
import subprocess
import sys
from pathlib import Path

import pytest

sys.path.insert(0, str(Path(__file__).resolve().parent / "v2"))

from agentic_pipeline import approval_signature as sig  # noqa: E402
from agentic_pipeline import test_correction as tc  # noqa: E402
from agentic_pipeline._controller_approvals import payload_for  # noqa: E402
from agentic_pipeline.acceptance_executor import freeze  # noqa: E402
from agentic_pipeline.controller import Controller, ControllerError, controller_cli_main  # noqa: E402
from agentic_pipeline.manifest import ManifestError, load_validate  # noqa: E402
from test_release_boundary import FEATURE, _eligible  # noqa: E402
from test_test_correction import SKIP, _git, env  # noqa: E402,F401  (env is a fixture)

HAVE_SSH = shutil.which("ssh-keygen") is not None
MANIFEST = "approvals:\n  allowed_signers: .apipe/allowed_signers\n  require_signature: [{kinds}]\n"


# --- ssh-keygen backends ------------------------------------------------------------------------------

class RealKeys:
    name = "real"

    def __init__(self, tmp_path: Path):
        self.dir = tmp_path / "keys"
        self.dir.mkdir()

    def key(self, label: str) -> Path:
        path = self.dir / label
        if not path.exists():
            subprocess.run(["ssh-keygen", "-q", "-t", "ed25519", "-N", "", "-C", label, "-f", str(path)], check=True)
        return path

    def allowed_line(self, principal: str, label: str) -> str:
        public = (self.key(label).with_suffix(".pub")).read_text().split()
        return f'{principal} namespaces="{sig.NAMESPACE}" {public[0]} {public[1]}\n'

    def sign(self, payload: bytes, label: str) -> str:
        return sig.sign(payload, self.key(label))


class FakeKeys:
    """Deterministic stand-in for ``ssh-keygen -Y find-principals|verify|sign``; a 'key' is just its label."""
    name = "fake"

    def __init__(self, tmp_path: Path, monkeypatch):
        self.calls: list[str] = []
        monkeypatch.setattr(sig, "_run", self._run)

    def key(self, label: str) -> str:
        return label

    def allowed_line(self, principal: str, label: str) -> str:
        return f'{principal} namespaces="{sig.NAMESPACE}" fake-key {label}\n'

    def sign(self, payload: bytes, label: str) -> str:
        return f"FAKESIG\nkey={label}\nns={sig.NAMESPACE}\nsha={hashlib.sha256(payload).hexdigest()}\n"

    @staticmethod
    def _field(text: str, name: str) -> str:
        return next(line.split("=", 1)[1] for line in text.splitlines() if line.startswith(name + "="))

    def _run(self, argv, stdin):
        self.calls.append(argv[2])
        opts = dict(zip(argv[3::2], argv[4::2]))
        if not Path(opts["-f"]).is_file():
            return subprocess.CompletedProcess(argv, 255, b"", b"No such file\n")
        signature = Path(opts["-s"]).read_text()
        label = self._field(signature, "key")
        lines = [ln.split() for ln in Path(opts["-f"]).read_text().splitlines() if ln.strip()]
        owners = [ln[0] for ln in lines if ln[-1] == label]
        if argv[2] == "find-principals":
            return subprocess.CompletedProcess(argv, 0 if owners else 1, ("\n".join(owners) + "\n").encode(), b"")
        ok = (opts["-I"] in owners and opts["-n"] == self._field(signature, "ns")
              and self._field(signature, "sha") == hashlib.sha256(stdin).hexdigest())
        out = f'Good "{opts["-n"]}" signature for {opts["-I"]} with ED25519 key SHA256:fake{label}\n'.encode()
        return subprocess.CompletedProcess(argv, 0 if ok else 255, out if ok else b"",
                                           b"" if ok else b"Could not verify signature.\n")


@pytest.fixture(params=["fake", "real"])
def keys(request, tmp_path, monkeypatch):
    if request.param == "real":
        if not HAVE_SSH:
            pytest.skip("ssh-keygen is not installed in this environment")
        return RealKeys(tmp_path)
    return FakeKeys(tmp_path, monkeypatch)


def _write_signers(root: Path, keys, *pairs: tuple[str, str]) -> None:
    (root / ".apipe").mkdir(parents=True, exist_ok=True)
    (root / ".apipe" / "allowed_signers").write_text("".join(keys.allowed_line(p, k) for p, k in pairs), encoding="utf-8")


def _configure(root: Path, keys, kinds: str, *pairs: tuple[str, str]) -> None:
    (root / ".apipe").mkdir(parents=True, exist_ok=True)
    (root / ".apipe" / "pipeline.yaml").write_text(MANIFEST.format(kinds=kinds), encoding="utf-8")
    _write_signers(root, keys, *(pairs or (("owner", "owner-key"),)))


def _refused(code, fn, *a, **kw):
    with pytest.raises(ControllerError) as exc:
        fn(*a, **kw)
    assert exc.value.code == code, exc.value.code
    return exc.value


# --- payload and manifest -----------------------------------------------------------------------------

def test_canonical_payload_is_sorted_compact_json():
    fields = sig.review_verdict_fields(repository="o/r", feature_id="f", head_sha="a" * 40, verdict="APPROVED",
                                       findings=[], signer="owner")
    raw = sig.canonical_payload(fields)
    assert raw == json.dumps(json.loads(raw), sort_keys=True, separators=(",", ":")).encode()
    assert json.loads(raw)["kind"] == "review_verdict" and json.loads(raw)["signer"] == "owner"
    assert b" " not in raw and sig.findings_digest([]) == sig.findings_digest(None)
    other = sig.review_verdict_fields(repository="o/r", feature_id="f", head_sha="a" * 40, verdict="APPROVED",
                                      findings=["x"], signer="owner")
    assert sig.canonical_payload(other) != raw


def test_manifest_defaults_to_no_signature_required(tmp_path):
    m = load_validate(tmp_path / "missing.yaml")
    assert m.approvals_require_signature == [] and m.approvals_allowed_signers is None
    assert load_validate(Path(__file__).resolve().parents[1] / ".apipe" / "pipeline.yaml").approvals_require_signature == []


def test_manifest_accepts_valid_approvals(tmp_path):
    p = tmp_path / "pipeline.yaml"
    p.write_text(MANIFEST.format(kinds="test_correction, review_verdict, test_correction"), encoding="utf-8")
    m = load_validate(p)
    assert m.approvals_require_signature == ["test_correction", "review_verdict"]
    assert m.approvals_allowed_signers == ".apipe/allowed_signers"


@pytest.mark.parametrize("text", [
    "approvals: yes\n",
    "approvals:\n  require_signature: test_correction\n  allowed_signers: s\n",
    "approvals:\n  require_signature: [owner_name]\n  allowed_signers: s\n",
    "approvals:\n  require_signature: [test_correction]\n",
    "approvals:\n  require_signature: [test_correction]\n  allowed_signers: /etc/signers\n",
    "approvals:\n  require_signature: [test_correction]\n  allowed_signers: ../signers\n",
    "approvals:\n  require_signature: [test_correction]\n  allowed_signers: a/../../signers\n",
    "approvals:\n  require_signature: [test_correction]\n  allowed_signers: 'C:\\signers'\n",
    "approvals:\n  other: 1\n",
])
def test_manifest_rejects_bad_approvals(tmp_path, text):
    p = tmp_path / "pipeline.yaml"
    p.write_text(text, encoding="utf-8")
    with pytest.raises(ManifestError):
        load_validate(p)


def test_vendored_manifest_stays_in_sync():
    src = (Path(__file__).resolve().parents[1] / "src" / "agentic_pipeline" / "manifest.py").read_text(encoding="utf-8")
    vendored = (Path(__file__).resolve().parents[1] / ".apipe" / "pipeline" / "manifest.py").read_text(encoding="utf-8")
    assert "_validate_approvals" in vendored
    def section(text):
        tail = text.split("def _validate_approvals", 1)[1]
        return tail.split("\n\n\n", 1)[0]
    assert section(src) == section(vendored)


# --- verify() -------------------------------------------------------------------------------------------

def test_verify_accepts_only_the_allowed_key_payload_and_principal(keys, tmp_path):
    _write_signers(tmp_path, keys, ("owner", "owner-key"))
    signers = tmp_path / ".apipe" / "allowed_signers"
    payload = b'{"a":1}'
    good = keys.sign(payload, "owner-key")
    assert sig.verify(payload, good, allowed_signers_path=signers, principal="owner").principal == "owner"
    for bad_payload, bad_sig, who in [(b'{"a":2}', good, "owner"), (payload, keys.sign(payload, "agent-key"), "owner"),
                                      (payload, good, "someone-else")]:
        with pytest.raises(sig.ApprovalSignatureError):
            sig.verify(bad_payload, bad_sig, allowed_signers_path=signers, principal=who)
    with pytest.raises(sig.ApprovalSignatureError):
        sig.verify(payload, good, allowed_signers_path=signers, principal="owner", namespace="other-namespace")
    with pytest.raises(sig.ApprovalSignatureError):
        sig.verify(payload, "", allowed_signers_path=signers, principal="owner")


# --- test correction -------------------------------------------------------------------------------------

PATHS = ["tests/test_a.py"]


def _correction(env, keys, kinds="test_correction", signers=(("owner", "owner-key"),), tmp_path_root=None):
    root = tmp_path_root or (env.db.parent / "root")
    _configure(root, keys, kinds, *signers)
    env.ctrl.root = root
    cid = env.request(PATHS)["correction_id"]
    env.hashes = dict(diff_hash=tc.correction_diff_hash(env.repo, env.base, PATHS), contract_hash=env.contract_hash)
    env.root, env.cid = root, cid
    return env


def _corr_payload(e, signer="owner", **override):
    fields = {**e.hashes, **override}
    return payload_for(e.root, "test_correction", feature_id="f", correction_id=e.cid, signer=signer, **fields)


def _approve(e, signature, approver="owner", **kw):
    return e.ctrl.approve_test_correction("f", e.cid, approver=approver, signature=signature, **{**e.hashes, **kw})


def _status(e):
    import sqlite3
    with sqlite3.connect(e.db) as db:
        return db.execute("SELECT status FROM test_corrections WHERE correction_id = ?", (e.cid,)).fetchone()[0]


def test_correction_default_keeps_unsigned_names_working(env):
    cid = env.request(PATHS)["correction_id"]
    out = env.approve(cid, PATHS)
    assert out["status"] == "APPROVED" and "signed_by" not in out


def test_correction_forged_name_without_signature_is_refused(env, keys):
    e = _correction(env, keys)
    _refused("approval_signature_required", _approve, e, None)
    _refused("approval_signature_required", _approve, e, "  ")
    assert _status(e) == "REQUESTED"


def test_correction_signature_by_another_key_is_refused(env, keys):
    e = _correction(env, keys)
    _refused("approval_signature_invalid", _approve, e, keys.sign(_corr_payload(e), "agent-key"))
    assert _status(e) == "REQUESTED"


@pytest.mark.parametrize("override", [{"diff_hash": "d" * 64}, {"contract_hash": "e" * 64}])
def test_correction_signature_over_different_hashes_is_refused(env, keys, override):
    e = _correction(env, keys)
    _refused("approval_signature_invalid", _approve, e, keys.sign(_corr_payload(e, **override), "owner-key"))
    assert _status(e) == "REQUESTED"


def test_correction_signature_for_another_correction_is_refused(env, keys):
    e = _correction(env, keys)
    other = payload_for(e.root, "test_correction", feature_id="f", correction_id=e.cid + 1, signer="owner", **e.hashes)
    _refused("approval_signature_invalid", _approve, e, keys.sign(other, "owner-key"))


def test_correction_review_signature_cannot_be_reused_as_correction_approval(env, keys):
    e = _correction(env, keys)
    review = payload_for(e.root, "review_verdict", feature_id="f", head_sha="a" * 40, verdict="APPROVED", findings=[],
                         signer="owner")
    _refused("approval_signature_invalid", _approve, e, keys.sign(review, "owner-key"))


def test_correction_name_must_equal_the_signer(env, keys):
    e = _correction(env, keys, signers=(("owner", "owner-key"), ("other", "other-key")))
    signed_by_owner = keys.sign(_corr_payload(e), "owner-key")
    _refused("approval_signer_mismatch", _approve, e, signed_by_owner, approver="other")
    _refused("approval_signer_mismatch", _approve, e, keys.sign(_corr_payload(e, signer="other"), "other-key"),
             approver="owner")
    assert _status(e) == "REQUESTED"


def test_correction_valid_signature_is_accepted_journaled_and_replays_without_ssh(env, keys, monkeypatch):
    e = _correction(env, keys)
    signature = keys.sign(_corr_payload(e), "owner-key")
    out = _approve(e, signature)
    assert out["status"] == "APPROVED" and out["approver"] == "owner"
    assert out["signed_by"]["signer"] == "owner" and out["signed_by"]["key_fingerprint"].startswith("SHA256:")
    assert out["signed_by"]["signature_sha256"] == hashlib.sha256(signature.encode()).hexdigest()
    kind = "TEST_CORRECTION_APPROVED"  # g0:allow:secrets docs/authority-inventory.md public event enum, not a credential
    events = [ev for ev in e.ctrl.list_events("f") if ev["event_type"] == kind]
    event = events[0]
    assert event["details"]["signer"] == "owner" and event["details"]["key_fingerprint"] == out["signed_by"]["key_fingerprint"]
    assert signature not in json.dumps(event)

    def boom(*a, **k):
        raise AssertionError("replay must not run ssh-keygen")
    monkeypatch.setattr(sig, "_run", boom)
    assert e.ctrl.verify_journal_replay("f") is True


def test_correction_unsigned_kind_stays_unsigned_when_only_reviews_require_signatures(env, keys):
    e = _correction(env, keys, kinds="review_verdict")
    assert _approve(e, None)["status"] == "APPROVED"


def test_correction_broken_config_fails_closed(env, keys):
    e = _correction(env, keys)
    (e.root / ".apipe" / "pipeline.yaml").write_text("approvals: [broken\n", encoding="utf-8")
    _refused("approval_signature_invalid", _approve, e, keys.sign(_corr_payload(e), "owner-key"))
    (e.root / ".apipe" / "pipeline.yaml").write_text(MANIFEST.format(kinds="test_correction"), encoding="utf-8")
    (e.root / ".apipe" / "allowed_signers").unlink()  # signers file gone: nothing can verify
    _refused("approval_signature_invalid", _approve, e, keys.sign(_corr_payload(e), "owner-key"))


# --- allowed_signers is protected ---------------------------------------------------------------------------

def test_freeze_covers_the_configured_allowed_signers_file(tmp_path, keys):
    _configure(tmp_path, keys, "test_correction")
    before = freeze(tmp_path)
    assert ".apipe/allowed_signers" in before
    with (tmp_path / ".apipe" / "allowed_signers").open("a", encoding="utf-8") as fh:
        fh.write(keys.allowed_line("owner", "agent-key"))
    assert freeze(tmp_path)[".apipe/allowed_signers"] != before[".apipe/allowed_signers"]


def test_freeze_without_approvals_config_is_unchanged(tmp_path):
    assert ".apipe/allowed_signers" not in freeze(tmp_path)


def test_candidate_changing_allowed_signers_is_refused_at_verification(env, keys):
    e = _correction(env, keys)
    _approve(e, keys.sign(_corr_payload(e), "owner-key"))  # cover the weakening so the signer check is what refuses
    (e.repo / "tests" / "test_b.py").write_text("def test_b():\n    assert 1\n")  # the fixture also weakened test_b
    signers = e.repo / ".apipe" / "allowed_signers"
    signers.parent.mkdir(parents=True, exist_ok=True)
    signers.write_text(keys.allowed_line("worker", "agent-key"), encoding="utf-8")  # the worker adds its own key
    _git(e.repo, "add", "-A")
    _git(e.repo, "commit", "-qm", "worker adds a signer")
    _refused("approval_signers_modified", e.verify)


# --- review verdict ----------------------------------------------------------------------------------------

def _review_setup(tmp_path, keys, kinds="review_verdict", signers=(("owner", "owner-key"),)):
    ctrl, head = _eligible(tmp_path, MANIFEST.format(kinds=kinds), review=False)
    _write_signers(ctrl.root, keys, *signers)
    return ctrl, head


def _review_payload(ctrl, head, verdict="APPROVED", signer="owner", findings=None, other_head=None):
    return payload_for(ctrl.root, "review_verdict", feature_id=FEATURE, head_sha=other_head or head, verdict=verdict,
                       findings=findings or [], signer=signer)


def _review(ctrl, head, signature, reviewer="owner", key="rev-1", verdict="APPROVED", **kw):
    return ctrl.record_review_verdict(FEATURE, head_sha=head, verdict=verdict, reviewer=reviewer,
                                      idempotency_key=key, signature=signature, **kw)


def _verdict(ctrl):
    return ctrl.get_feature(FEATURE)["qa_state"]


def test_review_default_keeps_unsigned_names_working(tmp_path):
    ctrl, head = _eligible(tmp_path, None, review=False)
    assert _review(ctrl, head, None, reviewer="qa-judge")["verdict"] == "APPROVED"


def test_review_forged_name_without_signature_is_refused(tmp_path, keys):
    ctrl, head = _review_setup(tmp_path, keys)
    _refused("approval_signature_required", _review, ctrl, head, None, reviewer="qa-judge")
    assert _verdict(ctrl) == "ELIGIBLE"


def test_review_signature_by_another_key_is_refused(tmp_path, keys):
    ctrl, head = _review_setup(tmp_path, keys)
    _refused("approval_signature_invalid", _review, ctrl, head, keys.sign(_review_payload(ctrl, head), "agent-key"))
    assert _verdict(ctrl) == "ELIGIBLE"


def test_review_signature_over_different_head_verdict_or_findings_is_refused(tmp_path, keys):
    ctrl, head = _review_setup(tmp_path, keys)
    for payload in (_review_payload(ctrl, head, other_head="f" * 40), _review_payload(ctrl, head, verdict="DEFECTS_FOUND")):
        _refused("approval_signature_invalid", _review, ctrl, head, keys.sign(payload, "owner-key"))
    signed_clean = keys.sign(_review_payload(ctrl, head, verdict="DEFECTS_FOUND"), "owner-key")
    _refused("approval_signature_invalid", _review, ctrl, head, signed_clean, verdict="DEFECTS_FOUND", defects=["real defect"])
    assert _verdict(ctrl) == "ELIGIBLE"


def test_review_name_must_equal_the_signer(tmp_path, keys):
    ctrl, head = _review_setup(tmp_path, keys, signers=(("owner", "owner-key"), ("other", "other-key")))
    signed_by_owner = keys.sign(_review_payload(ctrl, head), "owner-key")
    _refused("approval_signer_mismatch", _review, ctrl, head, signed_by_owner, reviewer="other")
    _refused("approval_signer_mismatch", _review, ctrl, head, signed_by_owner, reviewer="qa-judge")
    assert _verdict(ctrl) == "ELIGIBLE"


def test_review_valid_signature_is_accepted_journaled_idempotent_and_replays(tmp_path, keys, monkeypatch):
    ctrl, head = _review_setup(tmp_path, keys)
    signature = keys.sign(_review_payload(ctrl, head), "owner-key")
    out = _review(ctrl, head, signature)
    assert out["verdict"] == "APPROVED" and out["signed_by"]["signer"] == "owner"
    event = [ev for ev in ctrl.list_events(FEATURE) if ev["event_type"] == "REVIEW_APPROVED"][0]
    assert event["details"]["signed_by"]["key_fingerprint"].startswith("SHA256:")
    assert event["details"]["signed_by"]["signature_sha256"] == hashlib.sha256(signature.encode()).hexdigest()
    assert signature not in json.dumps(event)

    def boom(*a, **k):
        raise AssertionError("no ssh-keygen on replay or idempotent retry")
    monkeypatch.setattr(sig, "_run", boom)
    assert ctrl.verify_journal_replay(FEATURE) is True
    assert _review(ctrl, head, signature)["verdict"] == "APPROVED"  # cached, no re-verification
    _refused("idempotency_payload_conflict", _review, ctrl, head, None)  # dropping the signature changes the binding


def test_review_idempotency_binds_the_signature_digest(tmp_path, keys):
    ctrl, head = _review_setup(tmp_path, keys)
    first = keys.sign(_review_payload(ctrl, head), "owner-key")
    _review(ctrl, head, first)
    _refused("idempotency_payload_conflict", _review, ctrl, head, first + "\n# altered")


def test_review_unrequired_kind_ignores_signatures_config(tmp_path, keys):
    ctrl, head = _review_setup(tmp_path, keys, kinds="test_correction")
    assert _review(ctrl, head, None, reviewer="qa-judge")["verdict"] == "APPROVED"


# --- CLI ---------------------------------------------------------------------------------------------------

def test_cli_print_payload_matches_what_the_controller_verifies(tmp_path, keys, capsys):
    ctrl, head = _review_setup(tmp_path, keys)
    argv = ["--db", str(tmp_path / "ctrl.db"), "--repo", str(ctrl.root), "record-review", "--feature", FEATURE,
            "--head-sha", head, "--verdict", "APPROVED", "--reviewer", "owner", "--idempotency-key", "cli-1"]
    assert controller_cli_main([*argv, "--print-payload"]) == 0
    printed = capsys.readouterr().out.encode()
    assert printed == _review_payload(ctrl, head)
    sigfile = tmp_path / "payload.sig"
    sigfile.write_text(keys.sign(printed, "owner-key"), encoding="utf-8")
    assert controller_cli_main([*argv, "--signature-file", str(sigfile)]) == 0
    assert json.loads(capsys.readouterr().out)["signed_by"]["signer"] == "owner"
    assert Controller  # imported for the surface


def _tc_argv(e, *extra, approver="owner", **override):
    h = {**e.hashes, **override}
    return ["--db", str(e.db), "--repo", str(e.root), "approve-test-correction", "--feature", "f",
            "--correction-id", str(e.cid), "--approver", approver, "--diff-hash", h["diff_hash"],
            "--contract-hash", h["contract_hash"], *extra]


def _db_dump(db):
    import sqlite3
    with sqlite3.connect(db) as conn:
        return list(conn.iterdump())


def test_cli_correction_print_payload_signs_and_is_accepted(env, keys, capsysbinary):
    e = _correction(env, keys)
    before = _db_dump(e.db)
    assert controller_cli_main(_tc_argv(e, "--print-payload")) == 0
    printed = capsysbinary.readouterr().out
    assert printed == _corr_payload(e) and not printed.endswith(b"\n")
    assert _db_dump(e.db) == before and _status(e) == "REQUESTED"  # read only: no approval, no journal event
    sigfile = e.db.parent / "payload.sig"
    sigfile.write_text(keys.sign(printed, "owner-key"), encoding="utf-8")
    assert controller_cli_main(_tc_argv(e, "--signature-file", str(sigfile))) == 0
    assert json.loads(capsysbinary.readouterr().out)["signed_by"]["signer"] == "owner"
    assert _status(e) == "APPROVED"


def test_cli_correction_print_payload_refuses_unknown_decided_and_stale(env, keys, capsysbinary):
    e = _correction(env, keys)
    before = _db_dump(e.db)

    def refused(code, argv):
        assert controller_cli_main(argv) == 1
        out = capsysbinary.readouterr()
        assert out.out == b"" and code in out.err.decode()

    refused("stale_test_correction", _tc_argv(e, "--print-payload", diff_hash="d" * 64))
    refused("stale_test_correction", _tc_argv(e, "--print-payload", contract_hash="e" * 64))
    unknown = _tc_argv(e, "--print-payload")
    unknown[unknown.index("--correction-id") + 1] = str(e.cid + 99)
    refused("correction_not_pending", unknown)
    assert _db_dump(e.db) == before
    _approve(e, keys.sign(_corr_payload(e), "owner-key"))
    refused("correction_not_pending", _tc_argv(e, "--print-payload"))


def test_cli_correction_print_payload_unknown_feature_writes_nothing(env, keys, capsysbinary):
    e = _correction(env, keys)
    before = _db_dump(e.db)  # includes the refusals table
    argv = _tc_argv(e, "--print-payload")
    argv[argv.index("--feature") + 1] = "nope"
    assert controller_cli_main(argv) == 1
    out = capsysbinary.readouterr()
    assert out.out == b"" and "feature_not_found" in out.err.decode()
    assert _db_dump(e.db) == before


def test_cli_correction_print_payload_refuses_another_features_correction(env, keys, capsysbinary):
    from test_controller import TEST_REPO
    e = _correction(env, keys)
    e.ctrl.create_feature("g", repository=TEST_REPO, worktree_path=str(e.repo), branch="main", base_sha=e.base,
                          idempotency_key="create-g")
    before = _db_dump(e.db)
    argv = _tc_argv(e, "--print-payload")
    argv[argv.index("--feature") + 1] = "g"  # correction e.cid belongs to feature "f"
    assert controller_cli_main(argv) == 1
    out = capsysbinary.readouterr()
    assert out.out == b"" and "correction_not_pending" in out.err.decode()
    assert _db_dump(e.db) == before


def test_cli_print_payload_bypasses_text_newline_translation(env, keys, monkeypatch):
    import io
    e = _correction(env, keys)
    raw = io.BytesIO()
    text = io.TextIOWrapper(raw, encoding="utf-8", newline="\r\n")  # what a Windows console stdout does
    monkeypatch.setattr(sys, "stdout", text)
    assert controller_cli_main(_tc_argv(e, "--print-payload")) == 0
    text.flush()
    assert raw.getvalue() == _corr_payload(e)


def test_invalid_unrelated_section_neither_disables_nor_blocks_approvals(env, keys):
    e = _correction(env, keys)
    with (e.root / ".apipe" / "pipeline.yaml").open("a", encoding="utf-8") as fh:
        fh.write("release:\n  enabled: maybe\n")  # invalid, but not an approvals problem
    _refused("approval_signature_required", _approve, e, None)
    assert _approve(e, keys.sign(_corr_payload(e), "owner-key"))["status"] == "APPROVED"
