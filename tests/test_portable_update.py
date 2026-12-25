"""
Tests for the app-side portable staging (src/core/portable_update.py).

The module is Qt-free, so no QApplication is involved. Each test executes
against a crafted fake portable tree in tmp_path with a real release zip;
the only injected seam is ``_launch`` (the one Popen the app side makes),
plus the shared record writer where a failure must be simulated. Every
refusal test pins the SAME invariant: the app stays able to run again with
nothing half-written - no temp copy, no record.
"""
import json
import os
import stat
import zipfile
from pathlib import Path

import pytest

import portable_common as pc
from core import portable_update
import updater_main as um

OLD_EXE = b"old-exe-bytes"
UPDATER_BYTES = b"MZ-fake-updater-image"


@pytest.fixture
def tree(tmp_path, monkeypatch):
    """A fake portable tree, a real release zip, and a private tempdir.

    The zip mirrors the packager's layout (entries + self-listing manifest)
    so the app-staged situation also passes the updater's own zip checks.
    ``shared_temp_dir`` is pointed at the tree's private folder so a
    staged copy can never collide with another test's (or crash across a
    retargeted TEMP).
    """
    app_dir = tmp_path / "ShamsiTray"
    (app_dir / pc.PORTABLE_DATA_DIR_NAME).mkdir(parents=True)
    (app_dir / pc.PORTABLE_DATA_DIR_NAME / "settings.json").write_text(
        '{"theme": "dark"}', encoding="utf-8")
    (app_dir / pc.PORTABLE_MARKER_FILE).write_bytes(b"")
    (app_dir / pc.APP_EXE_NAME).write_bytes(OLD_EXE)
    (app_dir / pc.UPDATER_EXE_NAME).write_bytes(UPDATER_BYTES)

    zip_path = tmp_path / "ShamsiTrayPortable-2.0.0.1.zip"
    payloads = {
        pc.APP_EXE_NAME: b"new-exe-bytes",
        "PySide6/QtCore.pyd": b"qt-new",
        pc.PORTABLE_MARKER_FILE: b"",
    }
    # The shipped manifest self-lists, exactly as bundle_manifest_text writes it.
    payloads[pc.MANIFEST_NAME] = (
        "\n".join(sorted([*payloads, pc.MANIFEST_NAME])) + "\n").encode("utf-8")
    with zipfile.ZipFile(zip_path, "w") as zf:
        for name, payload in payloads.items():
            zf.writestr(name, payload)

    temp_dir = tmp_path / "Temp"
    temp_dir.mkdir()
    monkeypatch.setattr(pc, "shared_temp_dir", lambda: temp_dir)

    temp_copy = portable_update.temp_copy_path(app_dir)
    return app_dir, zip_path, temp_copy


def test_happy_path_stages_record_copies_updater_and_launches(tree, monkeypatch):
    launched = []
    monkeypatch.setattr(portable_update, "_launch",
                        lambda argv: launched.append(argv))
    app_dir, zip_path, temp_copy = tree

    portable_update.stage_and_launch(app_dir, zip_path, "2.0.0.1", pc.sha256_file(zip_path))

    # The updater copy runs from %TEMP%, NOT the bundled one, and is
    # byte-equal; the argv hands it the app folder it owns.
    assert launched == [[str(temp_copy), str(app_dir)]]
    assert temp_copy.read_bytes() == UPDATER_BYTES

    record = json.loads((app_dir / pc.PORTABLE_DATA_DIR_NAME
                         / pc.PENDING_UPDATE_FILE).read_text(encoding="utf-8"))
    assert tuple(record) == pc.RECORD_FIELDS
    assert record == {
        "protocol": pc.UPDATER_PROTOCOL_VERSION,
        "state": "staged",
        "target_version": "2.0.0.1",
        "zip_sha256": pc.sha256_file(zip_path),
        "zip_path": str(zip_path),
        "updater_temp_path": str(temp_copy),
        "attempts": 0,
        "pid": os.getpid(),
    }


def test_staging_notes_the_update_for_the_next_boot(tree, monkeypatch):
    """The updater is silent on success, so the app leaves a note naming the
    swap's two ends: only the new build's own boot can prove the target
    version is what now runs, and that boot turns the note into a notice."""
    app_dir, zip_path, _temp_copy = tree
    monkeypatch.setattr(portable_update, "_launch", lambda argv: None)

    portable_update.stage_and_launch(app_dir, zip_path, "2.0.0.1",
                                     pc.sha256_file(zip_path),
                                     from_version="1.4.3")

    note = json.loads(pc.update_handoff_path(app_dir).read_text(encoding="utf-8"))
    assert note["from"] == "1.4.3" and note["to"] == "2.0.0.1"
    assert isinstance(note["at"], (int, float))
    assert pc.take_update_announcement(app_dir, "2.0.0.1") == "2.0.0.1"


def test_a_launch_refusal_removes_the_handoff_note(tree, monkeypatch):
    """The note must never outlive a refused launch: the next boot would find
    a swap note for an update that was never staged."""
    app_dir, zip_path, _temp_copy = tree

    def boom(argv):
        raise OSError("spawn refused")

    monkeypatch.setattr(portable_update, "_launch", boom)

    with pytest.raises(portable_update.PortableApplyError, match="launch"):
        portable_update.stage_and_launch(app_dir, zip_path, "2.0.0.1",
                                         pc.sha256_file(zip_path),
                                         from_version="1.4.3")

    assert not pc.update_handoff_path(app_dir).exists()


def test_an_unwritable_handoff_note_never_refuses_the_update(tree, monkeypatch):
    """The confirmation is a nicety; the update is the job. A note that cannot
    be written costs a silent success, never a refused swap."""
    app_dir, zip_path, _temp_copy = tree
    launched = []
    monkeypatch.setattr(portable_update, "_launch",
                        lambda argv: launched.append(argv))

    def boom(app_dir, from_version, to_version):
        raise OSError("read-only data dir")

    monkeypatch.setattr(pc, "record_update_handoff", boom)

    portable_update.stage_and_launch(app_dir, zip_path, "2.0.0.1",
                                     pc.sha256_file(zip_path),
                                     from_version="1.4.3")

    assert launched
    assert (app_dir / pc.PORTABLE_DATA_DIR_NAME
            / pc.PENDING_UPDATE_FILE).is_file()


def test_a_read_only_updater_source_stages_a_writable_copy(tree, monkeypatch):
    """copy2 preserves the read-only attribute, and the boot heal probes
    liveness by write-opening the staged copy: a read-only staged copy
    would read as a RUNNING image for the whole cap. The stager clears the
    attribute, so a dead copy probes dead (the real probe drives this)."""
    app_dir, zip_path, temp_copy = tree
    source = app_dir / pc.UPDATER_EXE_NAME
    os.chmod(source, stat.S_IREAD)
    monkeypatch.setattr(portable_update, "_launch", lambda argv: None)
    try:
        portable_update.stage_and_launch(app_dir, zip_path, "2.0.0.1", pc.sha256_file(zip_path))
        assert pc._updater_process_alive(temp_copy) is False
    finally:
        os.chmod(source, stat.S_IWRITE)


def test_app_written_record_passes_the_updater_reader(tree, monkeypatch):
    """The staging half cannot invent a record the standalone updater
    refuses: um._read_record validates the app-written file, and _verify_zip
    re-verifies the staged zip against the record's digest (the round trip
    both sides of the protocol depend on)."""
    app_dir, zip_path, _ = tree
    monkeypatch.setattr(portable_update, "_launch", lambda argv: None)
    portable_update.stage_and_launch(app_dir, zip_path, "2.0.0.1", pc.sha256_file(zip_path))

    record, record_path = um._read_record(app_dir)
    assert record_path.name == pc.PENDING_UPDATE_FILE
    assert record["target_version"] == "2.0.0.1"
    with um._verify_zip(record) as zf:
        assert zf.namelist()


def test_missing_bundled_updater_refuses_without_writing(tree):
    app_dir, zip_path, temp_copy = tree
    (app_dir / pc.UPDATER_EXE_NAME).unlink()

    with pytest.raises(portable_update.PortableApplyError, match="missing"):
        portable_update.stage_and_launch(app_dir, zip_path, "2.0.0.1", pc.sha256_file(zip_path))

    assert not (app_dir / pc.PORTABLE_DATA_DIR_NAME
                / pc.PENDING_UPDATE_FILE).exists()
    assert not temp_copy.exists()


def test_missing_marker_refuses_before_staging(tree, monkeypatch):
    """The updater refuses a markerless tree; the app side runs the same
    read-only tree preflight while the app is still alive to show it."""
    app_dir, zip_path, temp_copy = tree
    (app_dir / pc.PORTABLE_MARKER_FILE).unlink()
    monkeypatch.setattr(portable_update, "_launch",
                        lambda argv: pytest.fail("must not launch"))

    with pytest.raises(portable_update.PortableApplyError,
                       match="portable.flag"):
        portable_update.stage_and_launch(app_dir, zip_path, "2.0.0.1",
                                         pc.sha256_file(zip_path))

    assert not (app_dir / pc.PORTABLE_DATA_DIR_NAME
                / pc.PENDING_UPDATE_FILE).exists()
    assert not temp_copy.exists()


def test_missing_app_exe_refuses_before_staging(tree, monkeypatch):
    app_dir, zip_path, temp_copy = tree
    (app_dir / pc.APP_EXE_NAME).unlink()
    monkeypatch.setattr(portable_update, "_launch",
                        lambda argv: pytest.fail("must not launch"))

    with pytest.raises(portable_update.PortableApplyError,
                       match="ShamsiTray.exe"):
        portable_update.stage_and_launch(app_dir, zip_path, "2.0.0.1",
                                         pc.sha256_file(zip_path))

    assert not (app_dir / pc.PORTABLE_DATA_DIR_NAME
                / pc.PENDING_UPDATE_FILE).exists()
    assert not temp_copy.exists()


def test_leftover_backup_refuses_before_staging(tree, monkeypatch):
    """A previous update's .old backup is a deliberate state the updater
    refuses to overwrite; staging refuses it before the app quits instead."""
    app_dir, zip_path, temp_copy = tree
    backup = app_dir.parent / f"{app_dir.name}{pc.BACKUP_SUFFIX}"
    backup.mkdir()
    monkeypatch.setattr(portable_update, "_launch",
                        lambda argv: pytest.fail("must not launch"))

    with pytest.raises(portable_update.PortableApplyError,
                       match="previous update"):
        portable_update.stage_and_launch(app_dir, zip_path, "2.0.0.1",
                                         pc.sha256_file(zip_path))

    assert not (app_dir / pc.PORTABLE_DATA_DIR_NAME
                / pc.PENDING_UPDATE_FILE).exists()
    assert not temp_copy.exists()


def test_unowned_staging_folder_refuses_before_staging(tree, monkeypatch):
    """A folder occupying the derived .new path that the updater did not
    create is left untouched: the app-side preflight refuses before quitting
    instead of letting the updater claim or delete it."""
    app_dir, zip_path, temp_copy = tree
    staging = app_dir.parent / f"{app_dir.name}{pc.STAGING_SUFFIX}"
    staging.mkdir()
    (staging / "someone-elses.txt").write_text("keep", encoding="utf-8")
    monkeypatch.setattr(portable_update, "_launch",
                        lambda argv: pytest.fail("must not launch"))

    with pytest.raises(portable_update.PortableApplyError,
                       match="staging"):
        portable_update.stage_and_launch(app_dir, zip_path, "2.0.0.1",
                                         pc.sha256_file(zip_path))

    assert (staging / "someone-elses.txt").read_text(encoding="utf-8") == "keep"
    assert not (app_dir / pc.PORTABLE_DATA_DIR_NAME
                / pc.PENDING_UPDATE_FILE).exists()
    assert not temp_copy.exists()


def test_interrupted_backup_refusal_names_the_manual_restore(tree, monkeypatch):
    """When the user's store only lives inside the .old backup, the refusal
    carries the same manual-restore path the updater's preflight words."""
    app_dir, zip_path, temp_copy = tree
    backup = app_dir.parent / f"{app_dir.name}{pc.BACKUP_SUFFIX}"
    backup.mkdir()
    os.rename(app_dir / pc.PORTABLE_DATA_DIR_NAME,
              backup / pc.PORTABLE_DATA_DIR_NAME)
    monkeypatch.setattr(portable_update, "_launch",
                        lambda argv: pytest.fail("must not launch"))

    with pytest.raises(portable_update.PortableApplyError,
                       match="interrupted"):
        portable_update.stage_and_launch(app_dir, zip_path, "2.0.0.1",
                                         pc.sha256_file(zip_path))
    assert not temp_copy.exists()


def test_locked_temp_copy_refuses_with_running_copy_hint(tree, monkeypatch):
    """A copy locked for execution defeats the temp write; the refusal says
    what to look for instead of a bare Windows copy error. The locked exe
    is simulated at the same seam (copy2) a real lock surfaces through."""
    app_dir, zip_path, _ = tree

    def copy_onto_locked(src, dst):
        raise PermissionError(5, "Access is denied", str(dst))

    monkeypatch.setattr(portable_update.shutil, "copy2", copy_onto_locked)

    with pytest.raises(portable_update.PortableApplyError,
                       match="another copy"):
        portable_update.stage_and_launch(app_dir, zip_path, "2.0.0.1", pc.sha256_file(zip_path))

    assert not (app_dir / pc.PORTABLE_DATA_DIR_NAME
                / pc.PENDING_UPDATE_FILE).exists()


def test_missing_zip_refuses_before_anything(tree):
    app_dir, zip_path, temp_copy = tree
    gone = zip_path.parent / "ShamsiTrayPortable-9.9.9.zip"

    with pytest.raises(portable_update.PortableApplyError,
                       match="unreadable"):
        portable_update.stage_and_launch(app_dir, gone, "9.9.9", "ab" * 32)

    assert list(temp_copy.parent.iterdir()) == []
    assert not (app_dir / pc.PORTABLE_DATA_DIR_NAME
                / pc.PENDING_UPDATE_FILE).exists()


def test_unreadable_zip_refuses(tree, tmp_path):
    """An unreadable zip hashes to None: sha256_file answers None on a
    folder stand-in, and the apply refuses on the same gate as a missing
    file."""
    app_dir, zip_path, temp_copy = tree
    impostor = tmp_path / "not-a-file.zip"
    impostor.mkdir()

    with pytest.raises(portable_update.PortableApplyError,
                       match="unreadable"):
        portable_update.stage_and_launch(app_dir, impostor, "9.9.9", "ab" * 32)

    assert not (app_dir / pc.PORTABLE_DATA_DIR_NAME
                / pc.PENDING_UPDATE_FILE).exists()


def test_record_write_failure_removes_the_temp_copy(tree, monkeypatch):
    app_dir, zip_path, temp_copy = tree

    def boom(path, record):
        raise OSError("disk full")

    monkeypatch.setattr(pc, "write_pending_record", boom)

    with pytest.raises(portable_update.PortableApplyError, match="record"):
        portable_update.stage_and_launch(app_dir, zip_path, "2.0.0.1", pc.sha256_file(zip_path))

    assert not temp_copy.exists()
    assert not (app_dir / pc.PORTABLE_DATA_DIR_NAME
                / pc.PENDING_UPDATE_FILE).exists()


def test_launch_failure_removes_record_and_temp_copy(tree, monkeypatch):
    """A refused launch is the last chance to leave no half-staged update:
    the app stays running and the record the launcher never consumed is
    un-written so it cannot re-offer on a later boot."""
    app_dir, zip_path, temp_copy = tree

    def boom(argv):
        raise OSError("spawn refused")

    monkeypatch.setattr(portable_update, "_launch", boom)

    with pytest.raises(portable_update.PortableApplyError, match="launch"):
        portable_update.stage_and_launch(app_dir, zip_path, "2.0.0.1", pc.sha256_file(zip_path))

    assert not (app_dir / pc.PORTABLE_DATA_DIR_NAME
                / pc.PENDING_UPDATE_FILE).exists()
    assert not temp_copy.exists()


def test_wrong_release_digest_refuses_before_staging(tree, monkeypatch):
    app_dir, zip_path, temp_copy = tree
    monkeypatch.setattr(portable_update, "_launch",
                        lambda argv: pytest.fail("must not launch"))

    with pytest.raises(portable_update.PortableApplyError,
                       match="does not match"):
        portable_update.stage_and_launch(app_dir, zip_path, "2.0.0.1",
                                         "00" * 32)

    assert not (app_dir / pc.PORTABLE_DATA_DIR_NAME
                / pc.PENDING_UPDATE_FILE).exists()
    assert not temp_copy.exists()


def test_partial_copy_failure_removes_the_created_temp_copy(tree, monkeypatch):
    app_dir, zip_path, temp_copy = tree

    def copy_writes_then_fails(src, dst):
        Path(dst).write_bytes(b"partial")
        raise OSError("disk full")

    monkeypatch.setattr(portable_update.shutil, "copy2", copy_writes_then_fails)

    with pytest.raises(portable_update.PortableApplyError,
                       match="another copy"):
        portable_update.stage_and_launch(app_dir, zip_path, "2.0.0.1",
                                         pc.sha256_file(zip_path))

    assert not temp_copy.exists()


def test_copy_failure_before_touching_a_running_copy_preserves_it(
        tree, monkeypatch):
    app_dir, zip_path, temp_copy = tree
    temp_copy.write_bytes(b"running-updater")

    def copy_fails_first(src, dst):
        raise PermissionError(5, "Access is denied", str(dst))

    monkeypatch.setattr(portable_update.shutil, "copy2", copy_fails_first)

    with pytest.raises(portable_update.PortableApplyError,
                       match="another copy"):
        portable_update.stage_and_launch(app_dir, zip_path, "2.0.0.1",
                                         pc.sha256_file(zip_path))

    assert temp_copy.read_bytes() == b"running-updater"


def test_chmod_failure_removes_the_staged_temp_copy(tree, monkeypatch):
    app_dir, zip_path, temp_copy = tree

    def chmod_fails(path, mode):
        raise OSError("chmod refused")

    monkeypatch.setattr(portable_update.os, "chmod", chmod_fails)

    with pytest.raises(portable_update.PortableApplyError,
                       match="another copy"):
        portable_update.stage_and_launch(app_dir, zip_path, "2.0.0.1",
                                         pc.sha256_file(zip_path))

    assert not temp_copy.exists()


def test_launch_uses_a_working_directory_outside_the_app_tree(
        tree, monkeypatch):
    app_dir, zip_path, temp_copy = tree
    seen = {}

    def fake_popen(argv, **kwargs):
        seen["argv"] = argv
        seen["kwargs"] = kwargs
        return object()

    monkeypatch.setattr(portable_update.subprocess, "Popen", fake_popen)
    portable_update.stage_and_launch(app_dir, zip_path, "2.0.0.1",
                                     pc.sha256_file(zip_path))

    cwd = seen["kwargs"].get("cwd")
    assert cwd is not None
    assert not Path(cwd).resolve().is_relative_to(app_dir.resolve())


def test_launch_sanitizes_pyinstaller_state_from_the_environment(
        tree, monkeypatch):
    """The onefile updater must not inherit this frozen app's PyInstaller
    bootstrap state: its `_PYI_*` vars and reset marker would make the updater
    resolve its runtime from the app's extraction folder."""
    app_dir, zip_path, _ = tree
    seen = {}

    def fake_popen(argv, **kwargs):
        seen.update(kwargs)
        return object()

    monkeypatch.setenv("_PYI_APPLICATION_HOME_DIR", r"C:\app\_internal")
    monkeypatch.setenv("PYINSTALLER_RESET_ENVIRONMENT", "0")
    monkeypatch.setattr(portable_update.subprocess, "Popen", fake_popen)
    portable_update.stage_and_launch(app_dir, zip_path, "2.0.0.1",
                                     pc.sha256_file(zip_path))

    env = seen["env"]
    assert "_PYI_APPLICATION_HOME_DIR" not in env
    assert env["PYINSTALLER_RESET_ENVIRONMENT"] == "1"
    assert env == pc.sanitized_launch_env()


def test_a_temp_folder_inside_the_app_tree_refuses(tree, monkeypatch):
    """An updater launched from a temp folder inside the app tree cannot let
    the app folder be renamed: refusing before anything is staged leaves the
    app running with no record and no temp copy."""
    app_dir, zip_path, _ = tree

    for temp_dir in (app_dir, app_dir / "Temp"):
        temp_dir.mkdir(exist_ok=True)
        monkeypatch.setattr(pc, "shared_temp_dir", lambda t=temp_dir: t)
        with pytest.raises(portable_update.PortableApplyError,
                           match="inside the app folder"):
            portable_update.stage_and_launch(
                app_dir, zip_path, "2.0.0.1", pc.sha256_file(zip_path))
        assert not (app_dir / pc.PORTABLE_DATA_DIR_NAME
                    / pc.PENDING_UPDATE_FILE).exists()


def test_a_temp_folder_beside_the_app_tree_is_allowed(tree, monkeypatch):
    app_dir, zip_path, temp_copy = tree
    launched = []
    monkeypatch.setattr(portable_update, "_launch",
                        lambda argv: launched.append(argv))

    portable_update.stage_and_launch(app_dir, zip_path, "2.0.0.1",
                                     pc.sha256_file(zip_path))

    assert launched == [[str(temp_copy), str(app_dir)]]


def test_two_portable_copies_stage_distinct_updater_copies(
        tree, monkeypatch):
    """Separate portable folders sharing the temp dir never stage over each
    other's updater; a stale record for one consumes only its own copy."""
    app_dir, zip_path, temp_copy = tree
    other_app = app_dir.parent / "SecondCopy" / "ShamsiTray"
    (other_app / pc.PORTABLE_DATA_DIR_NAME).mkdir(parents=True)
    (other_app / pc.PORTABLE_MARKER_FILE).write_bytes(b"")
    (other_app / pc.APP_EXE_NAME).write_bytes(OLD_EXE)
    (other_app / pc.UPDATER_EXE_NAME).write_bytes(UPDATER_BYTES)
    monkeypatch.setattr(portable_update, "_launch", lambda argv: None)

    portable_update.stage_and_launch(app_dir, zip_path, "2.0.0.1",
                                     pc.sha256_file(zip_path))
    portable_update.stage_and_launch(other_app, zip_path, "2.0.0.1",
                                     pc.sha256_file(zip_path))

    other_copy = portable_update.temp_copy_path(other_app)
    assert other_copy != temp_copy
    assert temp_copy.read_bytes() == UPDATER_BYTES
    assert other_copy.read_bytes() == UPDATER_BYTES

    # Consuming this copy's stale record removes only this copy's image.
    consumed, temp_cleared = pc._consume_pending_record(app_dir)
    assert consumed is True and temp_cleared is True
    assert not temp_copy.exists()
    assert other_copy.read_bytes() == UPDATER_BYTES


def test_verify_zip_hashes_and_extracts_the_same_open_file(tree):
    """The digest check and the extraction read one open handle: replacing
    the path after verification cannot change the bytes being extracted."""
    _app_dir, zip_path, _temp_copy = tree
    record = {
        "zip_path": zip_path,
        "zip_sha256": pc.sha256_file(zip_path),
        "target_version": "2.0.0.1",
    }
    replacement = zip_path.with_name("replacement.zip")
    with zipfile.ZipFile(replacement, "w") as zf:
        zf.writestr(pc.APP_EXE_NAME, b"tampered")
        zf.writestr(pc.MANIFEST_NAME, "tampered\n")

    with um._verify_zip(record) as zf:
        try:
            os.replace(replacement, zip_path)
        except OSError:
            # Windows refuses replacing a path whose handle is open.
            pass
        assert zf.read(pc.APP_EXE_NAME) == b"new-exe-bytes"
        assert pc.APP_EXE_NAME in zf.namelist()
