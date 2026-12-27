"""
Tests for the standalone portable self-updater (src/updater_main.py).

Every run executes against a crafted fake app folder in tmp_path, with the
staged zip, manifest and pending-update record all real files - the swap,
staging checks, rollback and record writes run for real. Injected failure
lives at the seams the file system cannot force: a monkeypatched ``_rename``
(which still PERFORMS the rename until its failing call number), ``_popen``,
the version reader and the process-wait seam.
"""
import json
import os
import shutil
import subprocess
import sys
import zipfile
from pathlib import Path

import pytest

import portable_common as pc
import updater_main as um

# tmp_path lives under the real %LOCALAPPDATA%\Temp, which is also a temp
# root, so the "outside the temp dir" fixtures below need it pointed away.
pytestmark = pytest.mark.usefixtures("isolated_local_temp")

TARGET = "2.0.0.1"
NEW_EXE = b"new-exe-bytes"
OLD_EXE = b"old-exe-bytes"


def _manifest_text(names):
    # The shipped manifest self-lists: the staged-vs-manifest check compares
    # against every file the bundle carries, the manifest included.
    return "\n".join(sorted(names)) + "\n"


def _bundle_contents():
    return {
        pc.APP_EXE_NAME: NEW_EXE,
        "PySide6/QtCore.pyd": b"qt-new",
        pc.PORTABLE_MARKER_FILE: b"",
    }


class FakeProc:
    """subprocess.Popen stand-in whose poll() answers instantly.

    ``rc=None`` keeps the process "running" for the confirm window; a set
    rc is returned at the first poll, so no time is burned. The harness's
    ``_popen`` writes the readiness file for a healthy launch unless
    ``signals_ready`` is False (the "survived but never confirmed" boot).
    """

    def __init__(self, rc=None, signals_ready=True):
        self.rc = rc
        self.signals_ready = signals_ready
        self.terminated = False
        self.killed = False

    def poll(self):
        return self.rc

    def terminate(self):
        self.terminated = True

    def kill(self):
        self.killed = True

    def wait(self, timeout=None):
        return self.rc if self.rc is not None else 0


class StuckProc(FakeProc):
    """A boot whose terminate/kill never yields a confirmed exit."""

    def wait(self, timeout=None):
        raise subprocess.TimeoutExpired("ShamsiTray.exe", timeout or 0)


class Harness:
    """The fake staged situation and the patch surface of one updater run."""

    def __init__(self, tmp_path, monkeypatch):
        self.tmp = tmp_path
        self.app_dir = tmp_path / "ShamsiTray"
        (self.app_dir / pc.PORTABLE_DATA_DIR_NAME).mkdir(parents=True)
        (self.app_dir / pc.PORTABLE_DATA_DIR_NAME / "settings.json").write_text(
            '{"theme": "dark"}', encoding="utf-8")
        (self.app_dir / pc.PORTABLE_MARKER_FILE).write_bytes(b"")
        (self.app_dir / pc.APP_EXE_NAME).write_bytes(OLD_EXE)
        (self.app_dir / "PySide6" / "QtCore.pyd").parent.mkdir()
        self.record = {
            "protocol": pc.UPDATER_PROTOCOL_VERSION,
            "state": "staged",
            "target_version": TARGET,
            "zip_sha256": "",
            "zip_path": "",
            "updater_temp_path": str(tmp_path / f"{pc.TEMP_COPY_STEM}-"
                                      f"{pc.app_identity_digest(self.app_dir)}.exe"),
            "attempts": 0,
            "pid": 999_999_999,
        }
        self.zip_path = tmp_path / "ShamsiTrayPortable-2.0.0.1.zip"
        self.replace_zip(_bundle_contents())

        self.boxes = []
        self.launches = []
        self._patch(monkeypatch)

    # --- crafting ---------------------------------------------------------------

    def write_zip(self, contents, with_manifest=True):
        payloads = dict(contents)
        if with_manifest and pc.MANIFEST_NAME not in payloads:
            names = [*payloads, pc.MANIFEST_NAME]
            payloads[pc.MANIFEST_NAME] = _manifest_text(names).encode("utf-8")
        with zipfile.ZipFile(self.zip_path, "w") as zf:
            for name, payload in payloads.items():
                zf.writestr(name, payload)

    def replace_zip(self, contents, with_manifest=True):
        """Re-pack the zip and re-stamp the record's digest to match."""
        self.write_zip(contents, with_manifest=with_manifest)
        self.record["zip_path"] = str(self.zip_path)
        self.record["zip_sha256"] = pc.sha256_file(self.zip_path)
        self.write_record()

    @property
    def record_path(self):
        return (self.app_dir / pc.PORTABLE_DATA_DIR_NAME
                / pc.PENDING_UPDATE_FILE)

    def write_record(self):
        self.record_path.write_text(
            json.dumps({key: self.record.get(key) for key in
                        ("protocol", "state", "target_version", "zip_sha256",
                         "zip_path", "updater_temp_path", "attempts", "pid")},
                       ensure_ascii=False, indent=2) + "\n",
            encoding="utf-8")

    def read_back_record(self):
        return json.loads(self.record_path.read_text(encoding="utf-8"))

    # --- reading the result -----------------------------------------------------

    def snapshot(self):
        """Every file of the app folder byte-for-byte, minus the record."""
        out = {}
        for path in sorted(self.app_dir.rglob("*")):
            rel = path.relative_to(self.app_dir).as_posix()
            if rel == f"{pc.PORTABLE_DATA_DIR_NAME}/{pc.PENDING_UPDATE_FILE}":
                out[rel] = b""
                continue
            out[rel] = path.read_bytes() if path.is_file() else None
        return out

    def stage_path(self):
        return self.app_dir.with_name(self.app_dir.name + ".new")

    def backup_path(self):
        return self.app_dir.with_name(self.app_dir.name + ".old")

    def box_text(self):
        return "\n".join(text for text, _icon in self.boxes)

    # --- patch surface -----------------------------------------------------------

    def _patch(self, monkeypatch):
        self._monkey = monkeypatch
        # The pytest process has imported the whole app (config, PySide6...);
        # the banned-module check is a FRESH-process verdict, so the harness
        # zeroes it (the dedicated test below re-injects a leak).
        monkeypatch.setattr(pc, "banned_runtime_modules", lambda m: [])
        monkeypatch.setattr(um, "_message_box", self._box)
        monkeypatch.setattr(um, "_wait_pid_exit", lambda pid, ms: None)
        monkeypatch.setattr(um, "_file_version", lambda path: TARGET)
        monkeypatch.setattr(um, "LAUNCH_CONFIRM_MS", 10)
        monkeypatch.setattr(um, "_LAUNCH_POLL_INTERVAL_S", 0.001)
        monkeypatch.setattr(um, "_popen", self._popen)
        monkeypatch.setattr(um, "_log_path", lambda: self.tmp / "updater.log")
        monkeypatch.setattr(pc, "shared_temp_dir", lambda: self.tmp)
        self._proc = FakeProc(rc=None)
        self._popen_error = None
        self._rename_calls = None

    def _box(self, text, icon):
        self.boxes.append((text, icon))

    def _popen(self, argv, **kwargs):
        self.launches.append((argv, kwargs))
        if self._popen_error is not None:
            raise self._popen_error
        token = (kwargs.get("env") or {}).get(pc.UPDATE_READY_TOKEN_ENV)
        if token and self._proc.signals_ready:
            pc.signal_update_ready(token)
        return self._proc

    def patch_rename_to_fail_on(self, failing_calls, error=None):
        """Real os.rename, injecting ``error`` (or a plain OSError) at the
        given call numbers."""
        real = os.rename
        calls = []

        def fake(src, dst):
            calls.append((src, dst))
            if len(calls) in failing_calls:
                raise (error if error is not None
                       else OSError(f"injected rename failure #{len(calls)}"))
            real(src, dst)

        self._rename_calls = calls
        self._monkey.setattr(um, "_rename", fake)

    def run(self):
        return um.run([pc.UPDATER_EXE_NAME, str(self.app_dir)])


@pytest.fixture
def staged(tmp_path, monkeypatch):
    return Harness(tmp_path, monkeypatch)


def assert_refused(staged, token, before):
    """The shared refusal verdict: exit 1, a named reason, nothing moved."""
    rc = staged.run()
    assert rc == um.REFUSED_EXIT
    assert staged.boxes, "the user must be told why, not just refused"
    assert token.lower() in staged.box_text().lower()
    assert staged.snapshot() == before


# --- the happy swap ------------------------------------------------------------

def test_update_swaps_verifies_and_relaunches(staged):
    """The full round: extract, staged checks, swap, postconditions, launch -
    and the retention line: the record is consumed and .old stays."""
    rc = staged.run()

    assert not staged.boxes, staged.box_text()
    assert rc == um.UPDATED_EXIT
    # The new tree is live and complete.
    assert (staged.app_dir / pc.APP_EXE_NAME).read_bytes() == NEW_EXE
    assert (staged.app_dir / "PySide6" / "QtCore.pyd").read_bytes() == b"qt-new"
    assert (staged.app_dir / pc.PORTABLE_MARKER_FILE).is_file()
    assert (staged.backup_path() / pc.PORTABLE_MARKER_FILE).is_file()
    # The user's store rode through untouched.
    assert (staged.app_dir / "Data" / "settings.json").read_text() == \
        '{"theme": "dark"}'
    # The record is consumed; the previous tree stays for manual rollback.
    assert not staged.record_path.exists()
    backup = staged.backup_path()
    assert (backup / pc.APP_EXE_NAME).read_bytes() == OLD_EXE
    assert not (backup / pc.PORTABLE_DATA_DIR_NAME).exists()
    retired = json.loads(
        (backup / pc.RETIRED_BACKUP_MARKER_NAME).read_text(encoding="utf-8"))
    assert retired == {"protocol": pc.UPDATER_PROTOCOL_VERSION,
                       "target_version": TARGET}
    assert not staged.stage_path().exists()
    # The new app launched from its own folder.
    (argv, kwargs) = staged.launches[0]
    assert argv == [str(staged.app_dir / pc.APP_EXE_NAME)]
    assert kwargs["cwd"] == str(staged.app_dir)


def test_a_failed_retired_marker_write_still_succeeds_and_keeps_backup(
        staged, monkeypatch):
    """The update itself is already proven live; a marker write failure only
    means the next boot treats the backup as unverified and leaves it in
    place for the user."""
    def refuse_marker(backup, target_version):
        raise OSError("disk full")

    monkeypatch.setattr(pc, "write_retired_backup_marker", refuse_marker)

    assert staged.run() == um.UPDATED_EXIT
    assert not staged.boxes
    assert staged.backup_path().is_dir()
    assert not (staged.backup_path()
                / pc.RETIRED_BACKUP_MARKER_NAME).exists()


def test_the_staged_tree_carries_the_marker_before_it_is_published(
        staged, monkeypatch):
    """A boot starting the new exe in the rename window must resolve portable:
    the staged tree already carries the marker when it is lifted into place,
    and the backup keeps the old tree's copy for rollback."""
    seen = []
    real_rename = um._rename

    def watched(src, dst):
        if Path(src) == staged.stage_path() and Path(dst) == staged.app_dir:
            seen.append((Path(src) / pc.PORTABLE_MARKER_FILE).is_file())
        real_rename(src, dst)

    monkeypatch.setattr(um, "_rename", watched)
    assert staged.run() == um.UPDATED_EXIT
    assert seen == [True]
    assert (staged.backup_path() / pc.PORTABLE_MARKER_FILE).is_file()


def test_update_clears_leftover_staging_first(staged):
    junk = staged.stage_path()
    junk.mkdir()
    (junk / pc.STAGING_MARKER_NAME).write_text("owned\n", encoding="utf-8")
    (junk / "stale.dll").write_bytes(b"x")
    assert staged.run() == um.UPDATED_EXIT
    assert not staged.stage_path().exists()
    assert not (staged.app_dir / pc.STAGING_MARKER_NAME).exists()


def test_unowned_staging_leftover_is_refused_and_left_untouched(staged):
    junk = staged.stage_path()
    junk.mkdir()
    (junk / "someone-elses.txt").write_text("keep", encoding="utf-8")
    before = staged.snapshot()

    rc = staged.run()

    assert rc == um.REFUSED_EXIT
    assert "staging" in staged.box_text().lower()
    assert staged.snapshot() == before
    assert (junk / "someone-elses.txt").read_text(encoding="utf-8") == "keep"


def test_failed_ownership_probe_leaves_an_unowned_staging_folder_untouched(
        staged, monkeypatch):
    """A probe error while an unrelated .new folder occupies the staging path
    must not clean up a folder this attempt did not create."""
    staging = staged.stage_path()
    real_verify_space = um._verify_space

    def verify_space_then_place_foreign_folder(app_dir, zf):
        real_verify_space(app_dir, zf)
        # Appeared after preflight, so the staging step sees it first.
        staging.mkdir()
        (staging / "someone-elses.txt").write_text("keep", encoding="utf-8")

    monkeypatch.setattr(um, "_verify_space",
                        verify_space_then_place_foreign_folder)

    def probe_permission_error(path):
        raise PermissionError("injected ownership probe failure")

    monkeypatch.setattr(pc, "staging_dir_is_owned", probe_permission_error)

    rc = staged.run()

    assert rc == um.REFUSED_EXIT
    assert "staging the update failed" in staged.box_text().lower()
    assert (staging / "someone-elses.txt").read_text(encoding="utf-8") == "keep"


def test_update_continues_an_applying_record(staged):
    """state=applying entry (a crashed previous attempt) runs the same round."""
    staged.record["state"] = "applying"
    staged.write_record()
    assert staged.run() == um.UPDATED_EXIT


def test_update_consumes_the_own_temp_copy(staged):
    copy = Path(staged.record["updater_temp_path"])
    copy.write_bytes(b"MZ")
    assert staged.run() == um.UPDATED_EXIT
    assert not copy.exists()


def test_a_successful_swap_keeps_the_shared_payload(staged, monkeypatch):
    """The release zip is shared by copies under the temp dir; one updater
    finishing must not remove another copy's still-needed payload."""
    monkeypatch.setattr(pc.tempfile, "gettempdir", lambda: str(staged.tmp))
    payload = staged.zip_path.read_bytes()
    assert staged.run() == um.UPDATED_EXIT
    assert staged.zip_path.read_bytes() == payload


def test_a_payload_outside_the_temp_dir_is_left_alone(staged, monkeypatch):
    """No cleanup path ever unlinks a record's zip_path: the payload stays
    wherever the record named it, inside or outside the temp dir."""
    monkeypatch.setattr(pc.tempfile, "gettempdir",
                        lambda: str(staged.tmp / "elsewhere"))
    assert staged.run() == um.UPDATED_EXIT
    assert staged.zip_path.is_file()


def test_failure_outcome_writes_the_record_failed(staged):
    staged._popen_error = OSError("no process could be created")
    assert staged.run() == um.FAILED_RESTORED_EXIT
    record = staged.read_back_record()
    assert record["state"] == "failed"
    assert record["attempts"] == 0
    assert record["zip_path"] == staged.record["zip_path"]


def test_launch_environment_is_sanitized(staged, monkeypatch):
    monkeypatch.setenv("_PYI_ARCHIVE_FILE", "stale")
    monkeypatch.setenv("_MEIPASS2", "legacy")
    monkeypatch.setenv("PATH", "kept")
    monkeypatch.setenv(pc.UPDATE_READY_TOKEN_ENV, "stale-token")
    assert staged.run() == um.UPDATED_EXIT
    (_argv, kwargs) = staged.launches[0]
    env = kwargs["env"]
    assert not [key for key in env if key.startswith(("_PYI_", "_MEI"))]
    assert env["PYINSTALLER_RESET_ENVIRONMENT"] == "1"
    assert env["PATH"] == "kept"
    token = env[pc.UPDATE_READY_TOKEN_ENV]
    assert token != "stale-token"
    assert pc.valid_update_token(token) == token


def test_the_run_is_logged(staged):
    assert staged.run() == um.UPDATED_EXIT
    text = (staged.tmp / "updater.log").read_text(encoding="utf-8")
    assert "update run:" in text
    assert "outcome: updated" in text


# --- pre-flight refusals --------------------------------------------------------

def _refusal_cases(staged):
    """case id -> (mutator, the token the notice must name)."""
    return {
        "marker_missing": (
            lambda: (staged.app_dir / pc.PORTABLE_MARKER_FILE).unlink(),
            "portable.flag"),
        "no_record": (lambda: staged.record_path.unlink(), "no update is staged"),
        "old_leftover": (lambda: staged.backup_path().mkdir(), "previous update"),
        "protocol_mismatch": (
            lambda: (staged.record.__setitem__("protocol", 99),
                     staged.write_record()),
            "protocol"),
        "failed_state": (
            lambda: (staged.record.__setitem__("state", "failed"),
                     staged.write_record()),
            "failed"),
        "bad_target_version": (
            lambda: (staged.record.__setitem__("target_version", "1.4.0-beta"),
                     staged.write_record()),
            "target version"),
        "bad_checksum_field": (
            lambda: (staged.record.__setitem__("zip_sha256", "zz"),
                     staged.write_record()),
            "sha256"),
        "zip_missing": (lambda: staged.zip_path.unlink(), "zip is missing"),
        "temp_copy_outside_tempdir": (
            lambda: (staged.record.__setitem__(
                "updater_temp_path", str(Path(sys.executable).resolve())),
                staged.write_record()),
            "temp folder"),
    }


@pytest.mark.parametrize("case", [
    "marker_missing", "no_record", "old_leftover",
    "protocol_mismatch", "failed_state",
    "bad_target_version", "bad_checksum_field", "zip_missing",
    "temp_copy_outside_tempdir"])
def test_preflight_refusals_name_the_reason_in_the_notice(staged, case):
    mutator, token = _refusal_cases(staged)[case]
    mutator()
    before = staged.snapshot()
    assert_refused(staged, token, before)


def test_a_refusal_leaves_the_staged_record_untouched(staged):
    before = staged.record_path.read_text(encoding="utf-8")
    (staged.app_dir / pc.PORTABLE_MARKER_FILE).unlink()
    assert staged.run() == um.REFUSED_EXIT
    assert staged.record_path.read_text(encoding="utf-8") == before


def test_refusal_of_a_tampered_zip(staged):
    """The record's digest is the trust boundary: a flipped byte refuses."""
    before = staged.snapshot()
    payload = bytearray(staged.zip_path.read_bytes())
    payload[-3] ^= 0xFF
    staged.zip_path.write_bytes(bytes(payload))
    assert_refused(staged, "sha256 verification", before)


def test_refusal_of_conflicting_zip_paths(staged):
    before = staged.snapshot()
    staged.replace_zip({**_bundle_contents(),
                        "a/b.pyd": b"x", "a/b.pyd/c.txt": b"y"})
    assert_refused(staged, "conflicting path", before)


def test_refusal_of_unsafe_zip_entry_names(staged, tmp_path):
    before = staged.snapshot()
    zip_path = tmp_path / "bad-names.zip"
    with zipfile.ZipFile(zip_path, "w") as zf:
        zf.writestr("../evil.pyd", b"out")
    staged.record.update(zip_path=str(zip_path),
                         zip_sha256=pc.sha256_file(zip_path))
    staged.write_record()
    assert_refused(staged, "unsafe entry name", before)


def test_refusal_of_too_many_entries(staged, monkeypatch):
    monkeypatch.setattr(pc, "MAX_ZIP_ENTRIES", 3)
    before = staged.snapshot()
    staged.replace_zip({**_bundle_contents(),
                        "one.dll": b"1", "two.dll": b"2"})
    assert_refused(staged, "too many entries", before)


def test_refusal_of_a_missing_manifest(staged):
    before = staged.snapshot()
    staged.replace_zip(_bundle_contents(), with_manifest=False)
    assert_refused(staged, "manifest", before)


def test_refusal_of_a_manifest_mismatch(staged):
    before = staged.snapshot()
    contents = _bundle_contents()
    contents[pc.MANIFEST_NAME] = _manifest_text(
        [*contents, "ghost.dll"]).encode("utf-8")
    staged.replace_zip(contents)
    assert_refused(staged, "do not match the bundle manifest", before)


def test_refusal_of_a_staged_version_mismatch(staged, monkeypatch):
    monkeypatch.setattr(um, "_file_version", lambda path: "9.9.9.9")
    before = staged.snapshot()
    assert_refused(staged, "not the target", before)


def test_refusal_when_free_space_is_short(staged, monkeypatch):
    monkeypatch.setattr(um, "_disk_free", lambda path: 0)
    before = staged.snapshot()
    assert_refused(staged, "free space", before)


def test_parent_wait_deadline_resets_the_record_and_refuses(staged):
    """A wedged app exits this updater at the deadline: nothing moved, and
    the staged record goes back to `staged` so a later boot re-offers."""
    before = staged.snapshot()

    def wedged(pid, timeout_ms):
        raise TimeoutError(f"process {pid}")

    staged._monkey.setattr(um, "_wait_pid_exit", wedged)
    assert_refused(staged, "did not exit", before)
    assert staged.read_back_record()["state"] == "staged"
    # This attempt's extracted staging tree does not survive the abort.
    assert not staged.stage_path().exists()


def test_a_failed_first_rename_removes_the_staging_tree(staged):
    """A failure before the staged tree moved into place leaves it beside the
    app folder; the abort must clean up its own .new tree (never the live
    tree) so a retry does not trip the free-space check."""
    before = staged.snapshot()
    staged.patch_rename_to_fail_on({1})

    rc = staged.run()

    assert rc == um.FAILED_RESTORED_EXIT
    assert staged.snapshot() == before
    assert not staged.stage_path().exists()
    assert not staged.backup_path().exists()


# --- swap failures: every forward step reverses --------------------------------

@pytest.mark.parametrize("failing_call,verdict",
                         [(1, "not applied"), (2, "back in place"),
                          (3, "back in place")],
                         ids=["retire", "lift", "data"])
def test_a_failure_in_any_rename_step_restores_the_previous_version(
        staged, failing_call, verdict):
    """Every forward step reverses. The FIRST one has nothing to reverse, so
    the report says the update was not applied instead of claiming a swap was
    undone - the folder was simply never touched."""
    before = staged.snapshot()
    staged.patch_rename_to_fail_on({failing_call})

    rc = staged.run()

    assert rc == um.FAILED_RESTORED_EXIT
    assert staged.snapshot() == before, "the original tree must be intact"
    assert staged.read_back_record()["state"] == "failed"
    assert verdict in staged.box_text()
    if failing_call == 1:
        assert "Nothing was moved" in staged.box_text()
        assert "reversed" not in staged.box_text()


@pytest.mark.parametrize("failing_call", [1, 2, 3],
                         ids=["retire", "lift", "data"])
def test_a_failed_run_leaves_no_staging_tree(staged, failing_call):
    """The extracted tree (the whole bundle) never outlives a failed apply:
    the next attempt re-extracts from the zip anyway, and a leftover sat on
    the user's disk until then."""
    staged.patch_rename_to_fail_on({failing_call})

    assert staged.run() == um.FAILED_RESTORED_EXIT

    assert not staged.stage_path().exists(), "the staging tree must not linger"


@pytest.mark.parametrize("winerror", [5, 32, 33])
def test_a_blocked_folder_is_reported_as_possibly_in_use(staged, winerror):
    """A folder move refused by a hold can arrive as access denied (5) just as
    often as a sharing/lock violation (32/33), so all three word the cause as
    possibly held or denied, name what to close, and keep the raw WinError and
    paths in the log only."""
    raw_path = "C:/private/ShamsiTray"
    error = PermissionError(
        13, f"Access is denied: {raw_path} -> {raw_path}.old")
    error.winerror = winerror
    staged.patch_rename_to_fail_on({1}, error=error)

    assert staged.run() == um.FAILED_RESTORED_EXIT

    text = staged.box_text()
    assert "Windows refused to move the app folder" in text
    assert "another program may have the app folder open" in text
    assert "or Windows denied access" in text
    for holder in ("File Explorer", "terminal", "archive tool",
                   "antivirus scan"):
        assert holder in text
    assert "Close anything using that folder" in text
    assert "open ShamsiTray and check for updates again" in text
    assert "WinError" not in text
    assert raw_path not in text
    assert "Nothing was moved" in text
    assert not staged.stage_path().exists()

    log = (staged.tmp / "updater.log").read_text(encoding="utf-8")
    assert f"[WinError {winerror}]" in log
    assert raw_path in log
    assert "nothing had been moved" in log


@pytest.mark.parametrize("winerror", [5, 32, 33])
def test_a_mid_swap_blocked_folder_still_reverses_and_cleans_up(staged,
                                                               winerror):
    """The reported shape when the hold bites on a later move: the app folder
    already retired to the backup, then the lift is refused. The previous
    version comes back, the staging tree does not survive, and the report
    names the possible holder instead of a raw WinError."""
    raw_path = "C:/private/ShamsiTray"
    error = PermissionError(13, f"Access is denied: {raw_path}")
    error.winerror = winerror
    before = staged.snapshot()
    staged.patch_rename_to_fail_on({2}, error=error)

    assert staged.run() == um.FAILED_RESTORED_EXIT

    text = staged.box_text()
    assert "another program may have the app folder open" in text
    assert "or Windows denied access" in text
    assert "back in place" in text
    assert "Close anything using that folder" in text
    assert "open ShamsiTray and check for updates again" in text
    assert "WinError" not in text
    assert raw_path not in text
    assert staged.snapshot() == before
    assert not staged.stage_path().exists()
    assert not staged.backup_path().exists()

    log = (staged.tmp / "updater.log").read_text(encoding="utf-8")
    assert f"[WinError {winerror}]" in log
    assert raw_path in log


def test_rollback_failure_names_the_manual_recovery(staged):
    """The restore being blocked too leaves .old in place, and the error
    message names the recovery: rename {app}.old back to {app}."""
    staged.patch_rename_to_fail_on({2, 3})

    rc = staged.run()

    assert rc == um.FAILED_UNRESTORED_EXIT
    text = staged.box_text()
    assert "manual recovery" in text
    assert "rename" in text
    assert str(staged.backup_path()) in text
    assert staged.backup_path().exists()


def test_rollback_keeps_both_trees_when_data_cannot_be_evacuated(staged):
    """A reverse move of Data failing must stop the rollback before it deletes
    the live tree or restores the backup: the store is still inside the new
    tree, so both trees stay and the notice says where the store remains."""
    staged._popen_error = OSError("no process could be created")
    # Calls 1-3 are the forward walk (app->old, new->app, Data->app); call 4
    # is the rollback's Data move back under the backup.
    staged.patch_rename_to_fail_on({4})

    rc = staged.run()

    assert rc == um.FAILED_UNRESTORED_EXIT
    text = staged.box_text()
    assert "still inside" in text
    assert str(staged.backup_path()) in text
    assert str(staged.app_dir / pc.PORTABLE_DATA_DIR_NAME) in text
    # Neither tree was deleted; the store stays in the live folder.
    assert (staged.app_dir / pc.APP_EXE_NAME).read_bytes() == NEW_EXE
    assert (staged.app_dir / pc.PORTABLE_DATA_DIR_NAME / "settings.json").read_text(
        encoding="utf-8") == '{"theme": "dark"}'
    assert (staged.backup_path() / pc.APP_EXE_NAME).read_bytes() == OLD_EXE
    assert staged.read_back_record()["state"] == "failed"


def test_rollback_evacuates_data_a_racing_boot_restored_into_the_live_tree(
        staged, monkeypatch):
    """The forward Data rename's source can vanish because a racing boot
    restored the store into the live tree mid-swap, leaving moved_data
    false while the only store sits in the tree rollback would delete.
    Rollback notices the live Data and moves it back under the backup
    before removing the new tree, so the update rolls back intact."""
    real = os.rename
    calls = []

    def racing_boot(src, dst):
        calls.append((Path(src), Path(dst)))
        if len(calls) == 3:
            # The boot's restore moved Data from the backup into the live
            # tree first; the updater's own rename then has no source.
            real(staged.backup_path() / pc.PORTABLE_DATA_DIR_NAME,
                 staged.app_dir / pc.PORTABLE_DATA_DIR_NAME)
            raise OSError("source vanished")
        real(src, dst)

    monkeypatch.setattr(um, "_rename", racing_boot)
    rc = staged.run()

    assert rc == um.FAILED_RESTORED_EXIT
    assert (staged.app_dir / pc.APP_EXE_NAME).read_bytes() == OLD_EXE
    assert (staged.app_dir / pc.PORTABLE_DATA_DIR_NAME / "settings.json").read_text(
        encoding="utf-8") == '{"theme": "dark"}'
    assert not staged.backup_path().exists()
    assert not staged.stage_path().exists()
    assert staged.read_back_record()["state"] == "failed"


def test_rollback_keeps_both_trees_when_racing_boot_data_cannot_be_evacuated(
        staged, monkeypatch):
    """When moving the racing boot's live Data back under the backup also
    fails, rollback must not delete the live tree: both trees stay, the
    store remains in the live folder, and the notice names the manual move."""
    real = os.rename
    calls = []

    def racing_boot(src, dst):
        calls.append((Path(src), Path(dst)))
        if len(calls) == 3:
            real(staged.backup_path() / pc.PORTABLE_DATA_DIR_NAME,
                 staged.app_dir / pc.PORTABLE_DATA_DIR_NAME)
            raise OSError("source vanished")
        if len(calls) == 4:
            raise OSError("reverse move refused")
        real(src, dst)

    monkeypatch.setattr(um, "_rename", racing_boot)
    rc = staged.run()

    assert rc == um.FAILED_UNRESTORED_EXIT
    text = staged.box_text()
    assert "manual recovery" in text
    assert str(staged.backup_path()) in text
    assert str(staged.app_dir / pc.PORTABLE_DATA_DIR_NAME) in text
    assert (staged.app_dir / pc.APP_EXE_NAME).read_bytes() == NEW_EXE
    assert (staged.app_dir / pc.PORTABLE_DATA_DIR_NAME / "settings.json").read_text(
        encoding="utf-8") == '{"theme": "dark"}'
    assert (staged.backup_path() / pc.APP_EXE_NAME).read_bytes() == OLD_EXE
    assert not staged.stage_path().exists()


def test_stale_backup_after_a_completed_update_only_asks_to_move_it(staged):
    """A completed update leaves .old as the manual rollback copy while the
    live tree owns the store: the refusal must not tell the user to restore
    that backup over live Data."""
    backup = staged.backup_path()
    backup.mkdir()
    (backup / pc.APP_EXE_NAME).write_bytes(OLD_EXE)

    rc = staged.run()

    assert rc == um.REFUSED_EXIT
    text = staged.box_text()
    assert "move it out of the way" in text.lower()
    assert "restore the previous version" not in text.lower()
    assert (staged.app_dir / pc.PORTABLE_DATA_DIR_NAME / "settings.json").exists()


def test_stale_backup_with_an_interrupted_layout_names_the_restore(staged):
    """When the backup still holds Data and the live tree has none, the
    previous run was interrupted mid-swap: the refusal names the restore."""
    backup = staged.backup_path()
    (backup / pc.PORTABLE_DATA_DIR_NAME).mkdir(parents=True)
    (backup / pc.PORTABLE_DATA_DIR_NAME / "settings.json").write_text(
        '{"k":1}', encoding="utf-8")
    (staged.app_dir / pc.PORTABLE_DATA_DIR_NAME / "settings.json").unlink()
    shutil.rmtree(staged.app_dir / pc.PORTABLE_DATA_DIR_NAME)

    rc = staged.run()

    assert rc == um.REFUSED_EXIT
    text = staged.box_text()
    lower = text.lower()
    assert "restore the previous version" in lower
    assert str(backup).lower() in lower
    assert "without deleting it" in lower
    assert str(staged.app_dir / pc.PORTABLE_DATA_DIR_NAME).lower() not in lower
    assert "from the set-aside folder" not in lower


def test_postcondition_failure_swaps_back(staged):
    """The live tree must prove its version AFTER the swap; a mismatch rolls
    the whole walk back before anything is launched."""
    calls = []

    def fake_version(path):
        calls.append(str(path))
        return TARGET if len(calls) == 1 else None

    before = staged.snapshot()
    staged._monkey.setattr(um, "_file_version", fake_version)
    assert staged.run() == um.FAILED_RESTORED_EXIT
    assert staged.snapshot() == before
    assert staged.launches == [], "nothing may launch behind failed checks"
    assert "back in place" in staged.box_text()


def test_an_instant_boot_exit_is_a_failed_enablement(staged):
    """rc 0 included: a tray app does not quit seconds after boot, so ANY
    exit inside the confirm window is a failed boot and rolls back."""
    for bad_rc in (0, 1):
        before = staged.snapshot()
        # A failed attempt rewrites the on-disk record to state=failed, which
        # the next run refuses; re-stage it per rc.
        staged.record["state"] = "staged"
        staged.write_record()
        staged._proc = FakeProc(rc=bad_rc)
        assert staged.run() == um.FAILED_RESTORED_EXIT
        assert staged.snapshot() == before
        assert staged.read_back_record()["state"] == "failed"


def test_contention_exit_is_refused_and_left_applied_without_rollback(staged):
    """The contention exit is not startup readiness: the child never ran
    its checks because another instance holds the lock. The updater leaves
    the applied tree, marks the record dead so no boot waits on it, reports
    the refusal, and never rolls back under a live instance."""
    staged._proc = FakeProc(rc=pc.ALREADY_RUNNING_EXIT, signals_ready=False)

    rc = staged.run()

    assert rc == um.REFUSED_EXIT
    assert staged.boxes
    text = staged.box_text().lower()
    assert "another shamsitray instance" in text
    assert "left applied" in text
    assert staged._proc.terminated is False
    assert (staged.app_dir / pc.APP_EXE_NAME).read_bytes() == NEW_EXE
    assert (staged.backup_path() / pc.APP_EXE_NAME).read_bytes() == OLD_EXE
    assert staged.read_back_record()["state"] == "failed"


def test_a_slow_boot_confirming_readiness_after_two_seconds_is_accepted(
        tmp_path, monkeypatch):
    """A healthy cold start can exceed two seconds; the confirm window must
    wait long enough for the readiness signal instead of rolling it back."""
    now = [0.0]
    monkeypatch.setattr(um.time, "monotonic", lambda: now[0])
    monkeypatch.setattr(
        um.time, "monotonic_ns", lambda: int(round(now[0] * 1_000_000_000)))
    monkeypatch.setattr(
        um.time, "sleep", lambda seconds: now.__setitem__(0, now[0] + seconds))
    monkeypatch.setattr(
        um.pc, "update_ready_signal_time_ns",
        lambda token: 5_000_000_000 if now[0] >= 5.0 else None)
    monkeypatch.setattr(um, "_log_path", lambda: tmp_path / "updater.log")

    assert um._launch_confirmed(FakeProc(rc=None), "0" * 32) is None
    assert now[0] >= 5.0


def _drive_confirm_to(monkeypatch, tmp_path, arrival_s, ready_at=None,
                      proc=None, ready_observed_at=None):
    """Run the real 30 s confirm window on a deterministic clock.

    ``arrival_s`` is when the first poll loop wakes; ``ready_at`` is the
    readiness signal's wall-clock stamp in seconds since launch (None means it
    is never written), and ``ready_observed_at`` is when a poll first sees it
    (defaults to the signal's own stamp).
    """
    now = [0.0]

    def sleep(seconds):
        if now[0] < arrival_s:
            now[0] = arrival_s
        else:
            now[0] += seconds

    if ready_observed_at is None:
        ready_observed_at = ready_at

    def signal_time(_token):
        if ready_at is None or now[0] < ready_observed_at:
            return None
        return int(round(ready_at * 1_000_000_000))

    monkeypatch.setattr(um.time, "monotonic", lambda: now[0])
    monkeypatch.setattr(um.time, "sleep", sleep)
    monkeypatch.setattr(
        um.time, "monotonic_ns", lambda: int(round(now[0] * 1_000_000_000)))
    monkeypatch.setattr(um.pc, "update_ready_signal_time_ns", signal_time)
    monkeypatch.setattr(um, "_log_path", lambda: tmp_path / "updater.log")
    return um._launch_confirmed(proc or FakeProc(rc=None), "1" * 32)


def test_readiness_is_accepted_just_below_the_confirm_boundary(
        tmp_path, monkeypatch):
    assert um.LAUNCH_CONFIRM_MS == 30_000
    proc = FakeProc(rc=None)

    result = _drive_confirm_to(monkeypatch, tmp_path, 29.999, 29.999, proc)

    assert result is None
    assert proc.terminated is False


def test_readiness_at_the_confirm_boundary_is_accepted(tmp_path, monkeypatch):
    proc = FakeProc(rc=None)

    result = _drive_confirm_to(monkeypatch, tmp_path, 30.0, 30.0, proc)

    assert result is None
    assert proc.terminated is False


@pytest.mark.parametrize("arrival_s,ready_at", [
    (30.0, None),
    (30.001, 30.001),
])
def test_the_confirm_window_times_out_at_and_above_the_boundary(
        tmp_path, monkeypatch, arrival_s, ready_at):
    proc = FakeProc(rc=None)

    result = _drive_confirm_to(
        monkeypatch, tmp_path, arrival_s, ready_at, proc)

    assert "did not confirm" in result
    assert "30 seconds" in result
    assert proc.terminated is True


def test_readiness_written_before_the_deadline_is_accepted_when_observed_after(
        tmp_path, monkeypatch):
    """A timely signal first noticed by a poll that wakes after the deadline
    still confirms the boot; the signal's stamp is what decides."""
    proc = FakeProc(rc=None)

    result = _drive_confirm_to(
        monkeypatch, tmp_path, 30.05, 29.999, proc,
        ready_observed_at=30.05)

    assert result is None
    assert proc.terminated is False


def test_readiness_written_after_the_deadline_is_rejected_during_a_read(
        tmp_path, monkeypatch):
    """A late signal must not pass through a poll that sampled the loop clock
    before reading it, even when the clock moves past the deadline while the
    readiness file is being read."""
    now = [0.0]
    reads = [0]

    def signal_time(_token):
        reads[0] += 1
        if reads[0] == 1:
            # The app publishes its readiness file after the deadline while
            # this poll is inside the read.
            now[0] = 30.001
        return 30_001_000_000

    monkeypatch.setattr(um.time, "monotonic", lambda: now[0])
    monkeypatch.setattr(
        um.time, "monotonic_ns", lambda: int(round(now[0] * 1_000_000_000)))
    monkeypatch.setattr(
        um.time, "sleep", lambda seconds: now.__setitem__(0, now[0] + seconds))
    monkeypatch.setattr(um.pc, "update_ready_signal_time_ns", signal_time)
    monkeypatch.setattr(um, "_log_path", lambda: tmp_path / "updater.log")
    proc = FakeProc(rc=None)

    result = um._launch_confirmed(proc, "1" * 32)

    assert "did not confirm" in result
    assert proc.terminated is True


def test_a_clock_gap_between_start_reads_cannot_extend_the_readiness_deadline(
        tmp_path, monkeypatch):
    """Both deadline forms come from one start sample: a scheduling gap at
    startup cannot leave deadline_ns later than the loop deadline and accept
    a readiness stamp that arrived after the nominal 30 s window."""
    now_ns = [0]

    def tick():
        sampled = now_ns[0]
        now_ns[0] += 5_000_000
        return sampled

    def sleep(_seconds):
        now_ns[0] = max(now_ns[0], 31_000_000_001)

    monkeypatch.setattr(um.time, "monotonic_ns", tick)
    monkeypatch.setattr(
        um.time, "monotonic", lambda: tick() / 1_000_000_000)
    monkeypatch.setattr(um.time, "sleep", sleep)
    monkeypatch.setattr(
        um.pc, "update_ready_signal_time_ns",
        lambda token: 30_003_000_000)
    monkeypatch.setattr(um, "_log_path", lambda: tmp_path / "updater.log")
    proc = FakeProc(rc=None)

    result = um._launch_confirmed(proc, "1" * 32)

    assert "did not confirm" in result
    assert proc.terminated is True


def test_readiness_written_before_the_deadline_is_accepted_when_the_deadline_sample_sees_it(
        tmp_path, monkeypatch):
    """A timely signal published after a poll's readiness read but before its
    deadline sample is re-read and accepted instead of terminating a healthy
    boot."""
    now_ns = [0]
    reads = [0]

    def signal_time(_token):
        reads[0] += 1
        if reads[0] == 1:
            now_ns[0] = 30_000_000_000
            return None
        return 29_999_000_000

    monkeypatch.setattr(um.time, "monotonic_ns", lambda: now_ns[0])
    monkeypatch.setattr(um.time, "monotonic", lambda: now_ns[0] / 1e9)
    monkeypatch.setattr(
        um.time, "sleep",
        lambda seconds: now_ns.__setitem__(
            0, now_ns[0] + int(round(seconds * 1_000_000_000))))
    monkeypatch.setattr(um.pc, "update_ready_signal_time_ns", signal_time)
    monkeypatch.setattr(um, "_log_path", lambda: tmp_path / "updater.log")
    proc = FakeProc(rc=None)

    result = um._launch_confirmed(proc, "1" * 32)

    assert result is None
    assert proc.terminated is False
    assert reads[0] == 2


def test_a_surviving_boot_that_never_confirms_readiness_rolls_back(staged):
    """The readiness file is the boot signal: a process that stays alive
    without writing it is stuck in or before startup, so the swap rolls
    back and the launched boot is terminated instead of committing."""
    staged._proc = FakeProc(rc=None, signals_ready=False)
    before = staged.snapshot()

    rc = staged.run()

    assert rc == um.FAILED_RESTORED_EXIT
    assert staged._proc.terminated is True
    assert staged._proc.killed is False
    assert staged.snapshot() == before
    assert staged.read_back_record()["state"] == "failed"
    assert "did not confirm" in staged.box_text()
    assert "0 seconds" not in staged.box_text()


def test_an_unconfirmed_termination_leaves_the_applied_tree(staged):
    """A surviving boot that never confirms readiness is terminated; when
    the child's exit cannot be confirmed, the updater refuses and leaves
    the applied tree alone so no rollback moves Data under a possibly-live
    process."""
    staged._proc = StuckProc(rc=None, signals_ready=False)

    rc = staged.run()

    assert rc == um.REFUSED_EXIT
    assert staged._proc.terminated is True
    assert staged._proc.killed is True
    assert (staged.app_dir / pc.APP_EXE_NAME).read_bytes() == NEW_EXE
    assert (staged.backup_path() / pc.APP_EXE_NAME).read_bytes() == OLD_EXE
    assert (staged.app_dir / pc.PORTABLE_DATA_DIR_NAME
            / "settings.json").is_file()
    assert staged.read_back_record()["state"] == "failed"
    text = staged.box_text().lower()
    assert "left applied" in text
    assert "could not be confirmed exited" in text


def test_the_ownership_marker_is_visible_during_apply_and_removed_after(
        staged, monkeypatch):
    owner = pc.update_owner_path(staged.app_dir)
    seen = []
    real_apply = um._apply_update

    def watched(app_dir, *args):
        seen.append(owner.is_file())
        return real_apply(app_dir, *args)

    monkeypatch.setattr(um, "_apply_update", watched)
    assert staged.run() == um.UPDATED_EXIT
    assert seen == [True]
    assert not owner.exists()


def test_update_holds_the_serialization_lock_before_the_owner_marker(staged):
    """Runs on one app folder serialize before any marker write and through
    the marker's removal in finally."""
    events = []

    class RecordingLock:
        def __enter__(self):
            events.append("lock-enter")

        def __exit__(self, *exc):
            events.append("lock-exit")

    real_write = pc.write_update_owner

    def recording_write(*args, **kwargs):
        events.append("marker")
        return real_write(*args, **kwargs)

    staged._monkey.setattr(pc, "updater_run_lock",
                           lambda app_dir: RecordingLock())
    staged._monkey.setattr(pc, "write_update_owner", recording_write)

    assert staged.run() == um.UPDATED_EXIT
    assert events[0] == "lock-enter"
    assert events[1] == "marker"
    assert events[-1] == "lock-exit"


def test_a_busy_updater_run_is_refused_before_touching_the_tree(
        staged, monkeypatch):
    class BusyLock:
        def __enter__(self):
            raise pc.UpdaterBusyError("another update is already running")

        def __exit__(self, *exc):
            pass

    monkeypatch.setattr(pc, "updater_run_lock",
                        lambda app_dir: BusyLock())
    before = staged.snapshot()
    assert_refused(staged, "another update", before)


def test_an_unwritable_ownership_marker_refuses_before_any_work(
        staged, monkeypatch):
    def fail(app_dir, updater_temp_path, target_version):
        raise OSError("disk full")

    monkeypatch.setattr(pc, "write_update_owner", fail)
    before = staged.snapshot()
    assert_refused(staged, "nothing was changed", before)


# --- process entry ----------------------------------------------------------------

def test_usage_without_the_app_folder(staged):
    assert um.run([pc.UPDATER_EXE_NAME]) == um.REFUSED_EXIT
    assert "app folder" in staged.box_text()


# --- the self-check the packager runs ----------------------------------------------

def test_self_check_is_green_and_dialogless(staged, capsys):
    """The packaging step's smoke test: exit 0, a stdout verdict, and never a
    dialog a build step cannot click."""
    assert um.run([pc.UPDATER_EXE_NAME, "--self-check"]) == 0
    assert staged.boxes == []
    assert staged.launches == []
    assert "self-check OK" in capsys.readouterr().out


def test_self_check_still_reports_banned_modules(staged, monkeypatch, capsys):
    monkeypatch.setattr(pc, "banned_runtime_modules", lambda m: ["PySide6"])
    assert um.run([pc.UPDATER_EXE_NAME, "--self-check"]) == \
        um.BANNED_MODULES_EXIT
    assert "PySide6" in capsys.readouterr().err
    assert staged.boxes == []


def test_banned_modules_fail_loud_and_dialogless(staged, monkeypatch, capsys):
    monkeypatch.setattr(pc, "banned_runtime_modules", lambda m: ["PySide6"])
    assert um.run([pc.UPDATER_EXE_NAME, str(staged.app_dir)]) == \
        um.BANNED_MODULES_EXIT
    assert "PySide6" in capsys.readouterr().err
    assert staged.boxes == [], "a build accident is not a user dialog"
