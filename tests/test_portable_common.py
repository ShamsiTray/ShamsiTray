"""Tests for portable_common: the Qt-free shared module of the portable story."""
import hashlib
import json
import os
import stat
import subprocess
import sys
import threading
import time
from pathlib import Path

import pytest

import portable_common as pc
import updater_main as um
from portable_common import (ManifestError, ZipEntryError, banned_runtime_modules,
                             bundle_manifest_text, find_path_conflicts,
                             normalize_version, parse_manifest,
                             read_file_version, validate_zip_entry_name,
                             zip_entry_is_swap_owned)

SRC_DIR = Path(__file__).resolve().parent.parent / "src"

# tmp_path lives under the real %LOCALAPPDATA%\Temp, which is also a temp
# root, so the "outside the temp dir" fixtures below need it pointed away.
pytestmark = pytest.mark.usefixtures("isolated_local_temp")


# --- zip entry name validation ----------------------------------------------------

_BAD_NAMES = [
    "",                                  # empty
    "..",                                # a dot-dot segment
    "a/../../evil.exe",                  # traversal mid-path
    "/abs/setup.exe",                    # absolute
    "C:/Windows/evil.exe",               # drive letter
    "app:data.json",                     # colon anywhere (ADS)
    "PySide6\\QtCore.pyd",               # backslash in the name
    "trailing.exe ",                     # trailing space (Windows strips silently)
    "trailing.exe.",                     # trailing dot
    "dir/ ",                             # segment that is pure filler
    "CON",                               # DOS device itself
    "COM1",                              # DOS device port
    "lpt9.log",                          # device with extension
    "bin\x1fary",                        # control character
]


@pytest.mark.parametrize("name", _BAD_NAMES, ids=repr)
def test_zip_entry_names_never_extract(name):
    with pytest.raises(ZipEntryError):
        validate_zip_entry_name(name, root=SRC_DIR)


@pytest.mark.parametrize("name", _BAD_NAMES, ids=repr)
def test_manifest_lines_pass_the_same_rules(name):
    """The manifest allows nothing the extractor would refuse. The reader
    trims each line itself, so the rule differences are exactly: a name
    whose harm is only surrounding whitespace arrives legal only when its
    trimmed form is itself legal (trim made it so), an empty line is a blank
    separator and drops silently, everything else fails the same way a zip
    entry does."""
    if not name.strip():
        assert parse_manifest(f"ShamsiTray.exe\n{name}\n") == ("ShamsiTray.exe",)
        return
    stripped = name.strip()
    if stripped != name:
        try:
            validate_zip_entry_name(stripped)
        except ZipEntryError:
            with pytest.raises(ManifestError):
                parse_manifest(f"ShamsiTray.exe\n{name}\n")
            return
        assert parse_manifest(f"ShamsiTray.exe\n{name}\n") == (
            "ShamsiTray.exe", stripped)
        return
    with pytest.raises(ManifestError):
        parse_manifest(f"ShamsiTray.exe\n{name}\n")


def test_long_path_is_rejected_against_the_extraction_root(tmp_path):
    """A deep USB mount must never half-extract through MAX_PATH: refuse,
    never the \\\\?\\ mask. Names validated without a root (a manifest's
    relative paths) carry no length cap - the root pins the real rule."""
    long_name = "/".join("y" * 30 for _ in range(9))
    assert validate_zip_entry_name(long_name) is None
    with pytest.raises(ZipEntryError):
        validate_zip_entry_name(long_name, root=tmp_path)


def test_manifest_parses_comments_blank_lines_and_trims(tmp_path):
    text = ("# ShamsiTray portable bundle manifest\n"
            "\n"
            "ShamsiTray.exe\n"
            "  PySide6/QtCore.pyd  \n"          # surrounding whitespace is trimmed
            "assets/data/holidays.json\n")
    assert parse_manifest(text) == (
        "ShamsiTray.exe", "PySide6/QtCore.pyd", "assets/data/holidays.json")


def test_zip_entry_is_swap_owned():
    assert zip_entry_is_swap_owned("portable.flag")
    assert zip_entry_is_swap_owned("Data/settings.json")
    assert zip_entry_is_swap_owned("Data/logs/app.log")
    assert zip_entry_is_swap_owned("Data")          # the folder entry itself
    assert not zip_entry_is_swap_owned("ShamsiTray.exe")
    assert not zip_entry_is_swap_owned("UserData/x")            # only the real Data
    assert not zip_entry_is_swap_owned("data/settings.json")    # case matters


def test_find_path_conflicts_is_fat_safe():
    """USB sticks are usually FAT/exFAT: the collision pass is NFC- and
    case-insensitive, and counts a file-vs-directory clash as a conflict."""
    assert find_path_conflicts([
        "ShamsiTray.exe", "PySide6/QtCore.pyd", "PySide6/QtCore.pdb",
    ]) is None  # common parent folders are the one legal repeat
    assert find_path_conflicts(["ShamsiTray.exe", "shamsitray.EXE"]) == "shamsitray.exe"
    # One name composed, one decomposed: textually different, one file on FAT.
    assert find_path_conflicts(["rtl/caf\u00e9.txt", "rtl/cafe\u0301.txt"]) is not None
    assert find_path_conflicts(["Data", "Data/settings.json"]) == "data"   # file vs dir
    assert find_path_conflicts(["a/b", "a/b/c"]) == "a/b"                  # dir vs file


def test_find_path_conflicts_repeated_files_conflict():
    """Two entries carrying the SAME name (a set, not a common parent) is a
    collision of its own - the extractor would silently overwrite."""
    assert find_path_conflicts(["PySide6/QtCore.pyd", "PySide6/QtCore.pyd"]) == "pyside6/qtcore.pyd"
    assert find_path_conflicts(["a/b.txt", "a/b.txt"]) == "a/b.txt"


# --- bundle manifest ----------------------------------------------------------

def test_bundle_manifest_lists_every_file_sorted(tmp_path):
    (tmp_path / "ShamsiTray.exe").write_text("x")
    sub = tmp_path / "PySide6"
    sub.mkdir()
    (sub / "QtCore.pyd").write_text("x")
    (sub / "zlib1.dll").write_text("x")
    (tmp_path / "portable.flag").write_text("")

    body = bundle_manifest_text(tmp_path)
    assert body == ("PySide6/QtCore.pyd\n"
                    "PySide6/zlib1.dll\n"
                    "ShamsiTray.exe\n"
                    "portable.flag\n")
    # The text is round-trip: packager output parses back into the same list.
    assert parse_manifest(body) == (
        "PySide6/QtCore.pyd", "PySide6/zlib1.dll", "ShamsiTray.exe", "portable.flag")


def test_bundle_manifest_self_lists_after_it_exists(tmp_path):
    """The manifest is written, then re-walked: the second pass lists the
    manifest itself (the packager's idempotence loop)."""
    (tmp_path / "ShamsiTray.exe").write_text("x")
    first = bundle_manifest_text(tmp_path)
    (tmp_path / pc.MANIFEST_NAME).write_text(first, encoding="utf-8")
    assert parse_manifest(bundle_manifest_text(tmp_path)) == (
        "ShamsiTray.exe", "bundle_manifest.txt")


# --- version normalization ----------------------------------------------------

@pytest.mark.parametrize("raw,expected", [
    ("1.4.0", "1.4.0.0"),
    ("1.4", "1.4.0.0"),
    ("5", "5.0.0.0"),
    ("1.4.0.1", "1.4.0.1"),
    ("  1.4.0  ", "1.4.0.0"),      # surrounding whitespace tolerated
    ("01.02.03.04", "1.2.3.4"),    # leading zeros are legal in version resources
])
def test_normalize_version_pads_to_four_parts(raw, expected):
    assert normalize_version(raw) == expected


@pytest.mark.parametrize("raw", ["", "1.4.x", "1.4.0-beta", "1.4.0.0.0", "v1.4.0",
                                 "\uff11.\uff12.\uff13", "\u0661.\u0662.\u0663",
                                 None, {}])
def test_normalize_version_refuses_the_uncomparable(raw):
    """More than four parts, a pre-release suffix, a 'v' prefix (resources
    never carry one - the caller strips release tags), non-ASCII digit
    variants, blank, None and dict-like junk are all 'unknown', never a
    false match. Numeric scalars convert (JSON may hand an int)."""
    assert normalize_version(raw) is None


def test_normalize_version_values_are_json_scalars():
    """The protocol value rides Data/pending_update.json: it must serialize."""
    assert json.dumps(normalize_version("1.4.0")) == '"1.4.0.0"'


def test_version_fits_file_resource_limits_each_component_to_16_bits():
    assert pc.version_fits_file_resource(normalize_version("1.4.2")) is True
    assert pc.version_fits_file_resource(normalize_version("65535.0.0.0")) is True
    assert pc.version_fits_file_resource(normalize_version("1.65536.0")) is False
    assert pc.version_fits_file_resource(normalize_version("1.4.0.65536")) is False
    assert pc.version_fits_file_resource(None) is False


# --- ctypes version resource reader ------------------------------------------

@pytest.mark.skipif(pc._VERSION_DLL is None, reason="version.dll unavailable on this OS")
def test_read_file_version_reads_the_running_python_exe():
    parts = read_file_version(sys.executable)
    if parts is None:
        pytest.skip("the running python.exe carries no version resource")
    assert len(parts) == 4
    assert all(isinstance(n, int) and n >= 0 for n in parts)
    # The interpreter at least claims a version in its own major line.
    assert "3.12" in sys.version or str(parts[0]) in sys.version.split()[0]


@pytest.mark.skipif(pc._VERSION_DLL is None, reason="version.dll unavailable on this OS")
def test_read_file_version_returns_none_for_a_non_pe_file(tmp_path):
    plain = tmp_path / "plain.txt"
    plain.write_text("not an executable", encoding="utf-8")
    assert read_file_version(plain) is None
    assert read_file_version(tmp_path / "missing.exe") is None


# --- updater runtime guard ----------------------------------------------------

def test_banned_runtime_modules_lists_leaks_only():
    fake = {"json": object(), "config": object(), "PySide6": object()}
    assert banned_runtime_modules(fake) == ["PySide6", "config"]
    assert banned_runtime_modules({"os": object()}) == []
    assert banned_runtime_modules({}) == []


def test_importing_portable_common_pollutes_nothing():
    """The real self-check, run like the updater runs it: a fresh interpreter
    imports the module alone and must come up with zero banned modules."""
    probe = ("import sys, json; "
             f"sys.path.insert(0, r'{SRC_DIR}'); "
             "import portable_common; "
             "print(json.dumps(portable_common.banned_runtime_modules(sys.modules)))")
    result = subprocess.run([sys.executable, "-c", probe],
                            capture_output=True, text=True, check=True)
    assert json.loads(result.stdout.strip()) == []


# --- bundle-identity constants the updater and packager consume ---------------

def test_the_bundle_identity_constants():
    assert pc.APP_EXE_NAME == "ShamsiTray.exe"
    assert pc.PENDING_UPDATE_FILE == "pending_update.json"
    assert pc.MANIFEST_NAME == "bundle_manifest.txt"
    assert pc.PORTABLE_MARKER_FILE == "portable.flag"
    assert pc.PORTABLE_DATA_DIR_NAME == "Data"
    assert pc.UPDATER_PROTOCOL_VERSION == 1


# --- sha256 file digest -------------------------------------------------------

def test_sha256_file_digests_and_refuses_missing(tmp_path):
    payload = b"\x00\x01shamsi"
    target = tmp_path / "x.bin"
    target.write_bytes(payload)
    assert pc.sha256_file(target) == hashlib.sha256(payload).hexdigest()
    assert pc.sha256_file(tmp_path / "missing.bin") is None


# --- pending record writer / ownership / readiness --------------------------------

def test_write_pending_record_cleans_its_tmp_on_failure(tmp_path, monkeypatch):
    record_path = tmp_path / "pending_update.json"
    record_path.write_text('{"old": 1}', encoding="utf-8")
    record = {"protocol": 1, "state": "staged", "target_version": "2.0.0.1",
              "zip_sha256": "0" * 64, "zip_path": "z.zip",
              "updater_temp_path": "u.exe", "attempts": 0, "pid": 1}

    def failing_replace(src, dst):
        raise OSError("injected replace failure")

    monkeypatch.setattr(pc.os, "replace", failing_replace)
    with pytest.raises(OSError):
        pc.write_pending_record(record_path, record)

    assert record_path.read_text(encoding="utf-8") == '{"old": 1}'
    assert not record_path.with_name(record_path.name + ".tmp").exists()


def test_ownership_marker_round_trip_and_containment(tmp_path, monkeypatch):
    temp_dir = tmp_path / "Temp"
    temp_dir.mkdir()
    monkeypatch.setattr(pc, "shared_temp_dir", lambda: temp_dir)
    app = _portable_tree(tmp_path)
    copy = pc.updater_copy_path(app)
    copy.write_bytes(b"MZ")

    owner_path = pc.write_update_owner(app, copy, "2.0.0.1")

    assert owner_path == pc.update_owner_path(app)
    owner = pc._read_update_owner(app)
    assert owner == {"protocol": pc.UPDATER_PROTOCOL_VERSION,
                     "updater_temp_path": str(copy),
                     "target_version": "2.0.0.1"}
    assert pc.remove_update_owner(app) is True
    assert not owner_path.exists()
    assert pc.remove_update_owner(app) is True   # missing is already gone

    # A marker naming a path outside the temp dir is ignored.
    pc.write_update_owner(app, tmp_path / "outside.exe", "2.0.0.1")
    assert pc._read_update_owner(app) is None

    # A temp-contained path under another name belongs to a different copy
    # (or a tampered marker, not this copy's updater copy) and is ignored.
    foreign = temp_dir / "ShamsiTrayPendingUpdater-0000000000000000.exe"
    foreign.write_bytes(b"MZ")
    pc.write_update_owner(app, foreign, "2.0.0.1")
    assert pc._read_update_owner(app) is None


def test_ownership_marker_rejects_a_foreign_protocol(tmp_path, monkeypatch):
    temp_dir = tmp_path / "Temp"
    temp_dir.mkdir()
    monkeypatch.setattr(pc, "shared_temp_dir", lambda: temp_dir)
    app = _portable_tree(tmp_path)
    copy = pc.updater_copy_path(app)
    copy.write_bytes(b"MZ")
    owner_path = pc.write_update_owner(app, copy, "2.0.0.1")
    assert pc._read_update_owner(app) is not None
    owner = json.loads(owner_path.read_text(encoding="utf-8"))
    owner["protocol"] = pc.UPDATER_PROTOCOL_VERSION + 1
    owner_path.write_text(json.dumps(owner), encoding="utf-8")
    assert pc._read_update_owner(app) is None


def test_await_update_ready_waits_while_the_marker_names_a_live_updater(
        tmp_path, monkeypatch):
    """A manual boot yields before the lock while an updater owns the
    folder, wakes when the updater removes its marker, treats a cap hit as
    busy, and leaves a stale marker in place for the post-lock heal (the
    wait is read-only)."""
    temp_dir = tmp_path / "Temp"
    temp_dir.mkdir()
    monkeypatch.setattr(pc, "shared_temp_dir", lambda: temp_dir)
    app = _portable_tree(tmp_path)
    copy = pc.updater_copy_path(app)
    copy.write_bytes(b"MZ")
    monkeypatch.setattr(pc, "APPLY_SETTLE_POLL_S", 0.01)

    assert pc.await_update_ready(app) is False  # no marker

    pc.write_update_owner(app, copy, "2.0.0.1")
    monkeypatch.setattr(pc, "_updater_process_alive", lambda path: True)
    assert pc.await_update_ready(app, timeout_s=0.05) is True
    assert pc._read_update_owner(app) is not None

    # The updater finishing removes the marker and releases the waiting boot.
    # A fake sleep performs the removal on the poller's own thread: deleting
    # the marker from a timer thread races the poller's read on Windows
    # (os.open without FILE_SHARE_DELETE refuses the unlink).
    sleeps = []

    def finish_updater(seconds):
        sleeps.append(seconds)
        assert pc.remove_update_owner(app)

    monkeypatch.setattr(pc.time, "sleep", finish_updater)
    assert pc.await_update_ready(app, timeout_s=2.0) is False
    assert sleeps
    monkeypatch.setattr(pc.time, "sleep", lambda seconds: None)
    assert not pc.update_owner_path(app).exists()

    # A stale marker whose copy no longer runs never blocks a boot; the
    # read-only wait leaves it for the post-lock heal to clear.
    pc.write_update_owner(app, copy, "2.0.0.1")
    monkeypatch.setattr(pc, "_updater_process_alive", lambda path: False)
    assert pc.await_update_ready(app) is False
    assert pc.update_owner_path(app).is_file()


def test_heal_keeps_a_live_marker_published_after_the_wait(
        tmp_path, monkeypatch):
    """A new run's marker published between the settle and the cleanup is
    kept: liveness is rechecked under the run lock before removal."""
    temp_dir = tmp_path / "Temp"
    temp_dir.mkdir()
    monkeypatch.setattr(pc, "shared_temp_dir", lambda: temp_dir)
    app = _portable_tree(tmp_path)
    (app / pc.PORTABLE_DATA_DIR_NAME).mkdir()
    copy = pc.updater_copy_path(app)
    copy.write_bytes(b"MZ")
    pc.write_update_owner(app, copy, "2.0.0.1")
    monkeypatch.setattr(pc, "_wait_for_settle", lambda *a, **k: (0.4, "settled"))
    monkeypatch.setattr(pc, "_updater_process_alive", lambda path: True)

    result = pc.heal_interrupted_update(app)

    assert result.apply_settle_reason == "settled"
    assert pc.update_owner_path(app).is_file()


def test_heal_leaves_the_marker_when_another_run_holds_the_lock(
        tmp_path, monkeypatch):
    """A busy run lock means a live updater owns the folder (it takes the
    lock before publishing its marker): stale-marker cleanup must not race
    that run, so the marker is left for it or a later boot."""
    temp_dir = tmp_path / "Temp"
    temp_dir.mkdir()
    monkeypatch.setattr(pc, "shared_temp_dir", lambda: temp_dir)
    app = _portable_tree(tmp_path)
    (app / pc.PORTABLE_DATA_DIR_NAME).mkdir()
    copy = pc.updater_copy_path(app)
    copy.write_bytes(b"MZ")
    pc.write_update_owner(app, copy, "2.0.0.1")
    monkeypatch.setattr(pc, "_wait_for_settle", lambda *a, **k: (0.0, "settled"))
    monkeypatch.setattr(pc, "_updater_process_alive", lambda path: False)

    with pc.updater_run_lock(app):
        pc.heal_interrupted_update(app)
        assert pc.update_owner_path(app).is_file()

    assert pc.update_owner_path(app).is_file()


def test_updater_run_lock_serializes_runs_and_releases_on_exit(
        tmp_path, monkeypatch):
    monkeypatch.setattr(pc, "shared_temp_dir", lambda: tmp_path)
    app = _portable_tree(tmp_path)
    other_root = tmp_path / "other"
    other_root.mkdir()
    other_app = _portable_tree(other_root, name="ShamsiTray")
    with pc.updater_run_lock(app):
        with pytest.raises(pc.UpdaterBusyError):
            with pc.updater_run_lock(app):
                pass
        # Runs on a different app folder never serialize against each other.
        with pc.updater_run_lock(other_app):
            pass
    # Released cleanly: a later run acquires it again.
    with pc.updater_run_lock(app):
        pass


def test_autostart_run_lock_serializes_on_the_shared_value_name(
        tmp_path, monkeypatch):
    """Every portable copy shares one Run value name, so the lock is keyed by
    that name (not by any app folder): a second holder waits out the bound and
    reports busy, while another value name never serializes."""
    monkeypatch.setattr(pc, "_autostart_lock_dir", lambda: tmp_path)
    monkeypatch.setattr(pc, "AUTOSTART_LOCK_WAIT_S", 0.05)
    value_name = "ShamsiTray Portable"
    if os.name == "nt":
        assert pc.autostart_lock_path(value_name) == \
            pc.autostart_lock_path("shamsitray portable")
    assert pc.autostart_lock_path(value_name) != \
        pc.autostart_lock_path("ShamsiTray")
    with pc.autostart_run_lock(value_name):
        with pytest.raises(pc.AutostartBusyError):
            with pc.autostart_run_lock(value_name):
                pass
        with pc.autostart_run_lock("ShamsiTray"):
            pass
    with pc.autostart_run_lock(value_name):
        pass


def test_autostart_run_lock_is_shared_across_process_temp_dirs(tmp_path):
    """Two copies with different TMP/TEMP/TMPDIR settings still serialize:
    the lock location never follows a process-specific temp override."""
    if os.name != "nt":
        pytest.skip("shared known-folder lock directory is Windows-specific")
    other_temp = tmp_path / "other-temp"
    other_temp.mkdir()
    value_name = f"ShamsiTray Portable lock test {os.getpid()}"
    probe = (
        "import os, sys, tempfile\n"
        f"sys.path.insert(0, {str(SRC_DIR)!r})\n"
        "import portable_common as pc\n"
        f"assert os.path.normcase(os.path.realpath(tempfile.gettempdir())) == "
        f"os.path.normcase(os.path.realpath({str(other_temp)!r})), "
        "tempfile.gettempdir()\n"
        "try:\n"
        f"    with pc.autostart_run_lock({value_name!r}, wait_s=0.0):\n"
        "        print('ACQUIRED')\n"
        "except pc.AutostartBusyError:\n"
        "    print('BUSY')\n"
    )
    env = os.environ.copy()
    env["TMPDIR"] = str(other_temp)
    env["TEMP"] = str(other_temp)
    env["TMP"] = str(other_temp)
    with pc.autostart_run_lock(value_name):
        result = subprocess.run(
            [sys.executable, "-c", probe], env=env,
            capture_output=True, text=True, timeout=30)
    assert result.returncode == 0, result.stderr
    assert result.stdout.strip() == "BUSY"


def test_autostart_run_lock_zero_wait_refuses_without_waiting(
        tmp_path, monkeypatch):
    """A non-blocking attempt is used by updater-launched boot reconciliation
    so a held lock cannot outlast the updater's readiness window."""
    monkeypatch.setattr(pc, "_autostart_lock_dir", lambda: tmp_path)
    monkeypatch.setattr(pc, "AUTOSTART_LOCK_WAIT_S", 5.0)
    value_name = "ShamsiTray Portable"
    with pc.autostart_run_lock(value_name):
        started = time.monotonic()
        with pytest.raises(pc.AutostartBusyError):
            with pc.autostart_run_lock(value_name, wait_s=0.0):
                pass
        assert time.monotonic() - started < 1.0


def test_autostart_run_lock_setup_failure_is_a_refusal(
        tmp_path, monkeypatch):
    """A lock file that cannot be opened is the same refusal as a busy lock,
    not an OSError escaping a boot reconciliation."""
    monkeypatch.setattr(
        pc, "autostart_lock_path",
        lambda value_name: tmp_path / "missing" / "autostart.lock")
    with pytest.raises(pc.AutostartBusyError):
        with pc.autostart_run_lock("ShamsiTray Portable"):
            pass


def test_shared_temp_dir_ignores_process_temp_overrides(tmp_path, monkeypatch):
    """A boot launched with a different TMP/TEMP must resolve the same temp
    folder as the updater, not one of its own."""
    if os.name != "nt":
        pytest.skip("the known-folder temp is Windows-specific")
    other = tmp_path / "other-temp"
    other.mkdir()
    monkeypatch.setenv("TMP", str(other))
    monkeypatch.setenv("TEMP", str(other))
    monkeypatch.setenv("TMPDIR", str(other))
    monkeypatch.setattr(pc.tempfile, "tempdir", None)
    try:
        known = pc._local_appdata_temp()
    except (OSError, AttributeError):
        pytest.skip("the LocalAppData known folder is unavailable on this host")
    if not known.is_dir():
        pytest.skip("the known-folder Temp directory is unavailable on this host")
    assert pc.shared_temp_dir() == known
    assert pc.shared_temp_dir() != other
    assert pc.shared_temp_dir().is_dir()


@pytest.mark.parametrize("failure", ["lookup", "missing"])
def test_shared_temp_dir_fallback_is_per_user_not_process_temp(
        tmp_path, monkeypatch, failure):
    """When the known-folder lookup fails or its Temp directory is absent, the
    fallback is still a deterministic per-user location, never the process
    TMP/TEMP or LOCALAPPDATA override that could split launches into different
    namespaces."""
    if os.name != "nt":
        pytest.skip("the known-folder temp is Windows-specific")
    other = tmp_path / "other-temp"
    other.mkdir()
    monkeypatch.setenv("TMP", str(other))
    monkeypatch.setenv("TEMP", str(other))
    monkeypatch.setenv("TMPDIR", str(other))
    profile = tmp_path / "profile"
    profile.mkdir()
    monkeypatch.setattr(pc, "_profile_dir", lambda: profile)
    monkeypatch.setenv("LOCALAPPDATA", str(tmp_path / "ignored-local"))
    monkeypatch.setattr(pc.tempfile, "tempdir", None)
    if failure == "lookup":
        def failed():
            raise OSError("shell lookup failed")
        monkeypatch.setattr(pc, "_local_appdata_temp", failed)
    else:
        missing = tmp_path / "Absent" / "Temp"
        monkeypatch.setattr(pc, "_local_appdata_temp", lambda: missing)

    resolved = pc.shared_temp_dir()

    assert resolved == profile / "AppData" / "Local" / "Temp"
    assert resolved != other
    assert resolved != tmp_path / "ignored-local" / "Temp"
    assert pc.shared_temp_dir() == resolved


def test_shared_temp_dir_fallback_ignores_differing_environment(
        tmp_path, monkeypatch):
    """Two launches with different LOCALAPPDATA values must agree on the
    fallback folder, or one boot could miss the live updater's signals."""
    if os.name != "nt":
        pytest.skip("the known-folder temp is Windows-specific")
    profile = tmp_path / "profile"
    profile.mkdir()
    monkeypatch.setattr(pc, "_profile_dir", lambda: profile)
    monkeypatch.setattr(pc, "_local_appdata_temp",
                        lambda: tmp_path / "Absent" / "Temp")

    monkeypatch.setenv("LOCALAPPDATA", str(tmp_path / "one"))
    first = pc.shared_temp_dir()
    monkeypatch.setenv("LOCALAPPDATA", str(tmp_path / "two"))
    second = pc.shared_temp_dir()

    assert first == second == profile / "AppData" / "Local" / "Temp"


def test_shared_temp_dir_refuses_when_no_shared_folder_resolves(monkeypatch):
    """With neither the known folder nor the shell profile available, the
    shared namespace is refused rather than guessed from the environment."""
    if os.name != "nt":
        pytest.skip("the known-folder temp is Windows-specific")

    def failed():
        raise OSError("shell lookup failed")

    monkeypatch.setattr(pc, "_local_appdata_temp", failed)
    monkeypatch.setattr(pc, "_profile_dir", failed)

    with pytest.raises(OSError):
        pc.shared_temp_dir()


def test_portable_temp_namespace_ignores_a_foreign_process_temp(
        tmp_path, monkeypatch):
    """With the process temp override pointing elsewhere, a record copy under
    the shared temp still counts as contained, and the locks and readiness
    file all land in the shared folder."""
    shared = tmp_path / "shared"
    shared.mkdir()
    other = tmp_path / "other"
    other.mkdir()
    monkeypatch.setattr(pc, "shared_temp_dir", lambda: shared)
    monkeypatch.setattr(pc.tempfile, "tempdir", str(other))
    monkeypatch.setattr(pc.tempfile, "gettempdir", lambda: str(other))

    app = _portable_tree(tmp_path)
    copy = pc.updater_copy_path(app)
    copy.write_bytes(b"MZ")
    record = {"updater_temp_path": str(copy)}
    assert pc.contained_temp_path(str(copy)) == copy
    assert pc.contained_temp_path(str(copy), app) == copy
    assert pc._contained_temp_copy(record, app) == copy
    assert pc.update_ready_path(pc.new_update_token()).parent == shared
    assert pc.updater_lock_path(app).parent == shared
    assert um._log_path().parent == shared


def test_boot_failure_log_lands_beside_temp_without_creating_data(
        tmp_path, monkeypatch):
    temp_dir = tmp_path / "Temp"
    temp_dir.mkdir()
    monkeypatch.setattr(pc, "boot_log_path",
                        lambda: temp_dir / pc.BOOT_LOG_NAME)
    app_dir = tmp_path / "ShamsiTray"

    path = pc.record_boot_failure("Data restore failed: access denied")

    assert path == temp_dir / pc.BOOT_LOG_NAME
    assert "access denied" in path.read_text(encoding="utf-8")
    assert not app_dir.exists()


def test_boot_failure_log_never_raises(tmp_path, monkeypatch):
    monkeypatch.setattr(pc, "boot_log_path",
                        lambda: tmp_path / "missing" / pc.BOOT_LOG_NAME)
    assert pc.record_boot_failure("boom") is None


def test_readiness_token_round_trip_and_validation(tmp_path, monkeypatch):
    temp_dir = tmp_path / "Temp"
    temp_dir.mkdir()
    monkeypatch.setattr(pc, "shared_temp_dir", lambda: temp_dir)

    token = pc.new_update_token()
    assert pc.valid_update_token(token) == token
    for bad in ("", "abc", "A" * 32, "g" * 32, token + "0", None, 123):
        assert pc.valid_update_token(bad) is None
    with pytest.raises(ValueError):
        pc.update_ready_path("bad token")
    ready_path = pc.update_ready_path(token)
    assert ready_path.parent == temp_dir
    assert not pc.update_ready_confirmed(token)
    before = time.monotonic_ns()
    assert pc.signal_update_ready(token) is True
    after = time.monotonic_ns()
    assert pc.update_ready_confirmed(token)
    ready_at = pc.update_ready_signal_time_ns(token)
    assert ready_at is not None and before <= ready_at <= after
    assert ready_path.read_text(encoding="utf-8").splitlines()[:2] == [
        token, str(ready_at)]
    # A token without its signal stamp (or a stamp that is not a number)
    # cannot be judged against the confirm deadline, so it is not readiness.
    ready_path.write_text(token + "\n", encoding="utf-8")
    assert pc.update_ready_signal_time_ns(token) is None
    assert pc.update_ready_confirmed(token) is False
    ready_path.write_text(f"{token}\nnot-a-timestamp\n", encoding="utf-8")
    assert pc.update_ready_signal_time_ns(token) is None


def test_sanitized_launch_env_strips_a_stale_readiness_token(monkeypatch):
    monkeypatch.setenv(pc.UPDATE_READY_TOKEN_ENV, "stale-token")
    monkeypatch.setenv("PATH", "kept")
    env = pc.sanitized_launch_env()
    assert pc.UPDATE_READY_TOKEN_ENV not in env
    assert env["PATH"] == "kept"
    assert env["PYINSTALLER_RESET_ENVIRONMENT"] == "1"


# --- swap sibling names ---------------------------------------------------------

def test_update_scratch_dirs_names_the_siblings(tmp_path):
    staging, backup = pc.update_scratch_dirs(tmp_path / "ShamsiTray")
    assert staging == tmp_path / "ShamsiTray.new"
    assert backup == tmp_path / "ShamsiTray.old"
    assert pc.STAGING_SUFFIX == ".new" and pc.BACKUP_SUFFIX == ".old"


# --- boot self-heal -------------------------------------------------------------

@pytest.fixture(autouse=True)
def fast_settle(monkeypatch):
    """The boot heal's settle wait runs on real time; every test here gets a
    near-instant cap so a live record cannot slow the suite down. The
    dedicated timing tests below set the constants themselves. The liveness
    probe reads "alive" by default: a fake temp copy is never a running
    image, so the probe's own tests capture the real function before any
    stubbing and the liveness-specific tests fake their verdicts."""
    monkeypatch.setattr(pc, "APPLY_LIVENESS_CAP_S", 0.05)
    monkeypatch.setattr(pc, "APPLY_SETTLE_POLL_S", 0.01)
    monkeypatch.setattr(pc, "APPLY_SETTLE_HOLD_S", 0.01)
    monkeypatch.setattr(pc, "_updater_process_alive", lambda path: True)


def _portable_tree(tmp_path, name="ShamsiTray"):
    app = tmp_path / name
    app.mkdir()
    (app / pc.PORTABLE_MARKER_FILE).write_bytes(b"")
    return app


def test_heal_moves_a_lost_data_dir_back_and_consumes_what_rode_along(
        tmp_path, monkeypatch):
    """The failed-swap composite: the live folder has no Data, the backup
    sibling carries it with the STALE staged record inside (the record was
    written pre-swap and rode the rename). One heal repairs both facts:
    the store comes back and the record it carries is consumed, with the
    temp updater copy it names cleaned from the private tempdir."""
    temp_dir = tmp_path / "Temp"
    temp_dir.mkdir()
    monkeypatch.setattr(pc, "shared_temp_dir", lambda: temp_dir)
    app = _portable_tree(tmp_path)

    # The user's store intact inside the backup, with the stale record and
    # a (fake) staged updater copy named by it.
    backup = tmp_path / "ShamsiTray.old"
    backup_data = backup / pc.PORTABLE_DATA_DIR_NAME
    backup_data.mkdir(parents=True)
    (backup_data / "settings.json").write_text('{"k":1}', encoding="utf-8")
    (backup_data / "user_events.json").write_text("{}", encoding="utf-8")
    temp_copy = pc.updater_copy_path(app)
    temp_copy.write_bytes(b"MZ-copy")
    record = {
        "protocol": pc.UPDATER_PROTOCOL_VERSION, "state": "staged",
        "target_version": "2.0.0.1", "zip_sha256": "0" * 64,
        "zip_path": r"C:\Downloads\ShamsiTrayPortable-2.0.0.1.zip",
        "updater_temp_path": str(temp_copy), "attempts": 0, "pid": 1234,
    }
    (backup_data / pc.PENDING_UPDATE_FILE).write_text(
        json.dumps(record), encoding="utf-8")

    result = pc.heal_interrupted_update(app)

    assert result == pc.HealResult(data_restored=True, record_consumed=True,
                                   temp_cleared=True)
    live_data = app / pc.PORTABLE_DATA_DIR_NAME
    assert (live_data / "settings.json").read_text(encoding="utf-8") == '{"k":1}'
    assert (live_data / "user_events.json").is_file()
    assert not (live_data / pc.PENDING_UPDATE_FILE).exists()
    assert not temp_copy.exists()
    assert backup.is_dir()          # the backup TREE survives untouched...
    assert not backup_data.exists() # ...the store moved out of it exactly once


def test_heal_consumes_a_leftover_record_in_a_healthy_tree(
        tmp_path, monkeypatch):
    """A failed (and rolled-back) update leaves a state=failed record in the
    live Data: the next boot consumes it silently. No re-offer, no relaunch
    - the next update check stages a fresh one."""
    temp_dir = tmp_path / "Temp"
    temp_dir.mkdir()
    monkeypatch.setattr(pc, "shared_temp_dir", lambda: temp_dir)
    app = _portable_tree(tmp_path)
    live_data = app / pc.PORTABLE_DATA_DIR_NAME
    live_data.mkdir()
    (live_data / "settings.json").write_text('{"k":2}', encoding="utf-8")
    temp_copy = pc.updater_copy_path(app)
    temp_copy.write_bytes(b"MZ-copy")
    record = {"state": "failed", "updater_temp_path": str(temp_copy)}
    (live_data / pc.PENDING_UPDATE_FILE).write_text(
        json.dumps(record), encoding="utf-8")

    result = pc.heal_interrupted_update(app)

    assert result.data_restored is False   # Data was never missing
    assert result.record_consumed is True
    assert result.temp_cleared is True
    assert not (live_data / pc.PENDING_UPDATE_FILE).exists()
    assert (live_data / "settings.json").is_file()
    assert not temp_copy.exists()


def test_heal_is_a_no_op_without_the_portable_marker(tmp_path):
    """An installed copy (or a dev checkout) can never lose its Data to a
    portable swap: without the marker NOTHING is repaired, renamed or
    consumed, whatever looks tempting beside the folder."""
    app = tmp_path / "Installed"
    app.mkdir()
    (app.parent / "Installed.old" / pc.PORTABLE_DATA_DIR_NAME).mkdir(parents=True)
    (app.parent / "Installed.old" / pc.PORTABLE_DATA_DIR_NAME
     / pc.PENDING_UPDATE_FILE).write_text("{}", encoding="utf-8")

    result = pc.heal_interrupted_update(app)

    assert result == pc.HealResult()
    assert not (app / pc.PORTABLE_DATA_DIR_NAME).exists()
    assert (app.parent / "Installed.old" / pc.PORTABLE_DATA_DIR_NAME
            / pc.PENDING_UPDATE_FILE).is_file()


def test_heal_names_the_failure_when_the_restore_rename_fails(
        tmp_path, monkeypatch):
    """A non-directory standing at Data (a crash left a file) defeats the
    rename; the heal reports it as data_error instead of clobbering, keeps
    the ownership marker as provenance for the next boot, and the backup
    stays exactly as it was. Once the obstacle is cleared the retry
    restores the store and clears the marker."""
    monkeypatch.setattr(pc, "APPLY_SETTLE_POLL_S", 0.01)
    monkeypatch.setattr(pc, "APPLY_SETTLE_HOLD_S", 0.01)
    app = _portable_tree(tmp_path)
    (app / pc.PORTABLE_DATA_DIR_NAME).write_text("not a dir", encoding="utf-8")
    backup_data = tmp_path / "ShamsiTray.old" / pc.PORTABLE_DATA_DIR_NAME
    backup_data.mkdir(parents=True)
    (backup_data / "settings.json").write_text('{"k":3}', encoding="utf-8")
    # The restore only trusts a backup tied to this copy via its marker.
    pc.write_update_owner(app, pc.updater_copy_path(app), "2.0.0.1")

    result = pc.heal_interrupted_update(app)

    assert result.data_restored is False
    assert result.data_error
    assert (app / pc.PORTABLE_DATA_DIR_NAME).is_file()   # untouched
    assert (backup_data / "settings.json").is_file()     # untouched
    assert pc.update_owner_path(app).is_file()           # provenance kept
    assert pc._read_update_owner(app) is not None

    (app / pc.PORTABLE_DATA_DIR_NAME).unlink()

    retry = pc.heal_interrupted_update(app)

    assert retry.data_restored is True
    assert retry.data_error == ""
    assert (app / pc.PORTABLE_DATA_DIR_NAME / "settings.json").read_text(
        encoding="utf-8") == '{"k":3}'
    assert not pc.update_owner_path(app).exists()


def test_heal_leaves_an_unverified_backup_data_folder_untouched(
        tmp_path, monkeypatch):
    """A fresh marked copy has no Data; an unrelated Data folder under the
    derived backup sibling name carries no marker or record tying it to this
    copy, so the heal refuses to adopt it and leaves both trees alone."""
    app = _portable_tree(tmp_path)
    backup_data = tmp_path / "ShamsiTray.old" / pc.PORTABLE_DATA_DIR_NAME
    backup_data.mkdir(parents=True)
    (backup_data / "settings.json").write_text('{"unrelated":true}',
                                               encoding="utf-8")

    result = pc.heal_interrupted_update(app)

    assert result == pc.HealResult(backup_unverified=True)
    assert not (app / pc.PORTABLE_DATA_DIR_NAME).exists()
    assert (backup_data / "settings.json").read_text(
        encoding="utf-8") == '{"unrelated":true}'


def test_heal_rejects_a_backup_record_tied_to_another_copy(
        tmp_path, monkeypatch):
    """A pending record inside the backup only proves ownership when its
    updater temp path carries THIS copy's deterministic name; a record from
    another copy leaves the backup untouched."""
    temp_dir = tmp_path / "Temp"
    temp_dir.mkdir()
    monkeypatch.setattr(pc, "shared_temp_dir", lambda: temp_dir)
    app = _portable_tree(tmp_path)
    other = _portable_tree(tmp_path, "OtherApp")
    backup_data = tmp_path / "ShamsiTray.old" / pc.PORTABLE_DATA_DIR_NAME
    backup_data.mkdir(parents=True)
    (backup_data / "settings.json").write_text('{"k":4}', encoding="utf-8")
    record = {
        "protocol": pc.UPDATER_PROTOCOL_VERSION, "state": "staged",
        "target_version": "2.0.0.1", "zip_sha256": "0" * 64,
        "zip_path": r"C:\Downloads\ShamsiTrayPortable-2.0.0.1.zip",
        "updater_temp_path": str(pc.updater_copy_path(other)),
        "attempts": 0, "pid": 1234,
    }
    (backup_data / pc.PENDING_UPDATE_FILE).write_text(
        json.dumps(record), encoding="utf-8")

    result = pc.heal_interrupted_update(app)

    assert result.backup_unverified is True
    assert result.data_restored is False
    assert not (app / pc.PORTABLE_DATA_DIR_NAME).exists()
    assert (backup_data / "settings.json").is_file()


def test_heal_rejects_a_backup_record_without_the_current_protocol(
        tmp_path, monkeypatch):
    temp_dir = tmp_path / "Temp"
    temp_dir.mkdir()
    monkeypatch.setattr(pc, "shared_temp_dir", lambda: temp_dir)
    app = _portable_tree(tmp_path)
    backup_data = tmp_path / "ShamsiTray.old" / pc.PORTABLE_DATA_DIR_NAME
    backup_data.mkdir(parents=True)
    (backup_data / "settings.json").write_text('{"k":5}', encoding="utf-8")
    record = {"protocol": pc.UPDATER_PROTOCOL_VERSION + 1, "state": "staged",
              "updater_temp_path": str(pc.updater_copy_path(app))}
    (backup_data / pc.PENDING_UPDATE_FILE).write_text(
        json.dumps(record), encoding="utf-8")

    result = pc.heal_interrupted_update(app)

    assert result.backup_unverified is True
    assert not (app / pc.PORTABLE_DATA_DIR_NAME).exists()
    assert (backup_data / pc.PENDING_UPDATE_FILE).is_file()


def test_heal_rejects_a_marker_naming_another_copies_temp_updater(
        tmp_path, monkeypatch):
    """A marker beside this app folder whose temp path carries another
    copy's identity is not provenance, and the refused boot leaves it and
    the unrelated backup untouched."""
    temp_dir = tmp_path / "Temp"
    temp_dir.mkdir()
    monkeypatch.setattr(pc, "shared_temp_dir", lambda: temp_dir)
    app = _portable_tree(tmp_path)
    other = _portable_tree(tmp_path, "OtherApp")
    backup_data = tmp_path / "ShamsiTray.old" / pc.PORTABLE_DATA_DIR_NAME
    backup_data.mkdir(parents=True)
    (backup_data / "settings.json").write_text('{"k":9}', encoding="utf-8")
    pc.write_update_owner(app, pc.updater_copy_path(other), "2.0.0.1")

    result = pc.heal_interrupted_update(app)

    assert result.backup_unverified is True
    assert not (app / pc.PORTABLE_DATA_DIR_NAME).exists()
    assert (backup_data / "settings.json").is_file()
    assert pc.update_owner_path(app).is_file()


def test_a_valid_ownership_marker_restores_its_backup_data(
        tmp_path, monkeypatch):
    """The marker beside the app names this copy's deterministic updater
    copy and is honest provenance for the swap's backup, even after the
    pending record rotated out of the backup; the stale marker is cleared
    once the store is home."""
    temp_dir = tmp_path / "Temp"
    temp_dir.mkdir()
    monkeypatch.setattr(pc, "shared_temp_dir", lambda: temp_dir)
    app = _portable_tree(tmp_path)
    backup_data = tmp_path / "ShamsiTray.old" / pc.PORTABLE_DATA_DIR_NAME
    backup_data.mkdir(parents=True)
    (backup_data / "settings.json").write_text('{"k":6}', encoding="utf-8")
    temp_copy = pc.updater_copy_path(app)
    temp_copy.write_bytes(b"MZ-copy")
    pc.write_update_owner(app, temp_copy, "2.0.0.1")
    monkeypatch.setattr(pc, "_updater_process_alive", lambda path: False)

    result = pc.heal_interrupted_update(app)

    assert result.backup_unverified is False
    assert result.data_restored is True
    assert (app / pc.PORTABLE_DATA_DIR_NAME / "settings.json").read_text(
        encoding="utf-8") == '{"k":6}'
    assert not (backup_data / "settings.json").exists()
    assert not pc.update_owner_path(app).exists()


def test_heal_consumes_an_unreadable_record_without_inventing_a_temp(
        tmp_path, monkeypatch):
    """A corrupt record is still consumed; the 'temp cleared' answer stays
    False because no name was readable, and nothing else is touched."""
    temp_dir = tmp_path / "Temp"
    temp_dir.mkdir()
    monkeypatch.setattr(pc, "shared_temp_dir", lambda: temp_dir)
    app = _portable_tree(tmp_path)
    (app / pc.PORTABLE_DATA_DIR_NAME).mkdir()
    (app / pc.PORTABLE_DATA_DIR_NAME / pc.PENDING_UPDATE_FILE).write_text(
        "{not json", encoding="utf-8")

    result = pc.heal_interrupted_update(app)

    assert result.record_consumed is True
    assert result.temp_cleared is False
    assert not (app / pc.PORTABLE_DATA_DIR_NAME / pc.PENDING_UPDATE_FILE).exists()


def test_heal_temp_seatbelt_ignores_paths_outside_the_tempdir(
        tmp_path, monkeypatch):
    """The recorded temp path is only ever cleaned under the machine's temp
    dir: a corrupted record naming an arbitrary path never makes the app
    delete anything outside it (the record itself is still consumed)."""
    private_temp = tmp_path / "Temp"
    private_temp.mkdir()
    monkeypatch.setattr(pc, "shared_temp_dir", lambda: private_temp)
    app = _portable_tree(tmp_path)
    (app / pc.PORTABLE_DATA_DIR_NAME).mkdir()
    outside = tmp_path / "elsewhere" / "evil.exe"
    outside.parent.mkdir()
    outside.write_bytes(b"MZ")
    record = {"state": "staged", "updater_temp_path": str(outside)}
    (app / pc.PORTABLE_DATA_DIR_NAME / pc.PENDING_UPDATE_FILE).write_text(
        json.dumps(record), encoding="utf-8")

    result = pc.heal_interrupted_update(app)

    assert result.record_consumed is True
    assert result.temp_cleared is False
    assert outside.is_file()


def test_heal_never_deletes_a_temp_file_under_another_name(
        tmp_path, monkeypatch):
    """A record carried over from another copy or edited on the portable
    drive can name any contained path, so the heal only removes the temp file
    when it carries THIS copy's deterministic updater name; an unrelated temp
    file stays untouched while the record is still consumed."""
    temp_dir = tmp_path / "Temp"
    temp_dir.mkdir()
    monkeypatch.setattr(pc, "shared_temp_dir", lambda: temp_dir)
    app = _portable_tree(tmp_path)
    (app / pc.PORTABLE_DATA_DIR_NAME).mkdir()
    victim = temp_dir / "unrelated-file.txt"
    victim.write_text("keep", encoding="utf-8")
    record = {"state": "staged", "updater_temp_path": str(victim)}
    (app / pc.PORTABLE_DATA_DIR_NAME / pc.PENDING_UPDATE_FILE).write_text(
        json.dumps(record), encoding="utf-8")

    result = pc.heal_interrupted_update(app)

    assert result.record_consumed is True
    assert result.temp_cleared is False
    assert victim.read_text(encoding="utf-8") == "keep"


def _short_name_alias(path: Path):
    """An 8.3-alias spelling of an existing Windows path, or None."""
    if not sys.platform.startswith("win"):
        return None
    import ctypes
    buf = ctypes.create_unicode_buffer(260)
    length = ctypes.windll.kernel32.GetShortPathNameW(
        str(path), buf, len(buf))
    if not length:
        return None
    alias = buf.value
    if alias == str(path):
        return None                   # no alternate spelling on this volume
    return alias


def test_heal_temp_seatbelt_deletes_across_temp_spellings(
        tmp_path, monkeypatch):
    """TEMP can be spelled one way in the staging process and another way in
    the healing one (this machine's own TEMP env is 8.3 short); the seatbelt
    judges resolved paths, so an alias-spelled-but-legitimate copy leaves the
    record instead of waiting for the day-old sweep."""
    private_temp = tmp_path / "Temp"
    private_temp.mkdir()
    monkeypatch.setattr(pc, "shared_temp_dir", lambda: private_temp)
    monkeypatch.setattr(pc, "_updater_process_alive", lambda path: False)
    app = _portable_tree(tmp_path)
    temp_copy = pc.updater_copy_path(app)
    temp_copy.write_bytes(b"MZ-copy")
    alias = _short_name_alias(temp_copy)
    if alias is None:
        pytest.skip("this volume offers no alternate spelling to test with")

    (app / pc.PORTABLE_DATA_DIR_NAME).mkdir()
    record = {"state": "staged", "updater_temp_path": alias}
    (app / pc.PORTABLE_DATA_DIR_NAME / pc.PENDING_UPDATE_FILE).write_text(
        json.dumps(record), encoding="utf-8")

    result = pc.heal_interrupted_update(app)

    assert result.record_consumed is True
    assert result.temp_cleared is True
    assert not temp_copy.exists()


def test_contained_temp_file_accepts_only_a_file_under_the_tempdir(
        tmp_path, monkeypatch):
    """The one containment rule both cleanup paths share: a live file under
    the machine's temp dir, named by a string or by a Path, and nothing
    else - not a directory, not a missing file, not a path outside."""
    temp_dir = tmp_path / "Temp"
    temp_dir.mkdir()
    monkeypatch.setattr(pc.tempfile, "gettempdir", lambda: str(temp_dir))
    inside = temp_dir / "ShamsiTraySetup-1.4.5.exe"
    inside.write_bytes(b"MZ")
    outside = tmp_path / "elsewhere.exe"
    outside.write_bytes(b"MZ")

    assert pc.contained_temp_file(str(inside)) == inside
    assert pc.contained_temp_file(inside) == inside      # the record's Path
    assert pc.contained_temp_file(outside) is None
    assert pc.contained_temp_file(temp_dir) is None      # a dir, not a file
    assert pc.contained_temp_file(str(temp_dir / "gone.exe")) is None
    assert pc.contained_temp_file("") is None
    assert pc.contained_temp_file(None) is None
    assert pc.contained_temp_file(7) is None


def test_temp_roots_ask_both_temp_spellings(tmp_path, monkeypatch):
    """TEMP and %LOCALAPPDATA%\\Temp do not have to agree, and Explorer's
    zip-launch extraction uses the second one - both are asked, resolved, and
    de-duplicated when they name the same folder."""
    temp_dir = tmp_path / "Temp"
    temp_dir.mkdir()
    local_app_data = tmp_path / "LocalAppData"
    monkeypatch.setattr(pc.tempfile, "gettempdir", lambda: str(temp_dir))
    monkeypatch.setenv("LOCALAPPDATA", str(local_app_data))

    assert pc.temp_roots() == (temp_dir.resolve(),
                               (local_app_data / "Temp").resolve())

    # Both spellings naming one folder is one root, not two.
    monkeypatch.setenv("LOCALAPPDATA", str(tmp_path))
    assert pc.temp_roots() == (temp_dir.resolve(),)


def test_app_folder_in_temp_answers_only_for_a_folder_under_temp(
        tmp_path, monkeypatch):
    """The zip-launch shape and its neighbours.

    A folder under temp is the unpacked bundle; a sibling whose name merely
    STARTS with the temp root's name is not inside it, a folder that does not
    exist answers no, and every spelling of the same folder answers the same
    (the reason the comparison resolves and normcases)."""
    temp_dir = tmp_path / "Temp"
    temp_dir.mkdir()
    monkeypatch.setattr(pc, "temp_roots", lambda: (temp_dir.resolve(),))
    unpacked = temp_dir / "Temp1_ShamsiTrayPortable-1.4.7.zip"
    unpacked.mkdir()
    extracted = tmp_path / "ShamsiTrayPortable-1.4.7"
    extracted.mkdir()
    neighbour = tmp_path / "Temp-backup"
    neighbour.mkdir()

    assert pc.app_folder_in_temp(unpacked) is True
    assert pc.app_folder_in_temp(str(unpacked)) is True
    assert pc.app_folder_in_temp(unpacked / ".." / unpacked.name) is True
    assert pc.app_folder_in_temp(str(unpacked).upper()) is True
    assert pc.app_folder_in_temp(extracted) is False
    assert pc.app_folder_in_temp(neighbour) is False
    assert pc.app_folder_in_temp(tmp_path / "gone") is False
    assert pc.app_folder_in_temp(None) is False
    assert pc.app_folder_in_temp("") is False
    assert pc.app_folder_in_temp(7) is False


# --- yielding to a live updater -------------------------------------------------

def _live_record_tree(tmp_path, monkeypatch, state="applying", target=None):
    """A portable tree whose live Data holds a LIVE record naming a temp
    updater copy that really exists."""
    temp_dir = tmp_path / "Temp"
    temp_dir.mkdir()
    monkeypatch.setattr(pc, "shared_temp_dir", lambda: temp_dir)
    app = _portable_tree(tmp_path)
    live_data = app / pc.PORTABLE_DATA_DIR_NAME
    live_data.mkdir()
    (live_data / "settings.json").write_text('{"k":1}', encoding="utf-8")
    temp_copy = pc.updater_copy_path(app)
    temp_copy.write_bytes(b"MZ-copy")
    record = {"state": state, "updater_temp_path": str(temp_copy)}
    if target is not None:
        record["target_version"] = target
    (live_data / pc.PENDING_UPDATE_FILE).write_text(json.dumps(record),
                                                    encoding="utf-8")
    return app, live_data / pc.PENDING_UPDATE_FILE, temp_copy


class _FakeClock:
    """A controlled clock/sleep for the settle wait: each poll advances it
    deterministically and runs the next scenario step, so no test depends
    on thread scheduling or wall-clock timing."""

    def __init__(self, on_sleep=None):
        self.now = 0.0
        self.on_sleep = on_sleep
        self.sleeps = 0

    def monotonic(self):
        return self.now

    def sleep(self, seconds):
        self.now += seconds
        self.sleeps += 1
        if self.on_sleep is not None:
            self.on_sleep(self, self.sleeps)


def test_the_heal_yields_to_a_live_applying_record_until_it_settles(
        tmp_path, monkeypatch):
    """A boot racing the updater's swap window (state=applying, the updater
    alive at its temp copy) waits for the apply to settle instead of moving
    Data out from under the swap: when the updater rewrites the record to
    its failed-rollback state, the wait ends and the ordinary repairs run."""
    app, record_path, temp_copy = _live_record_tree(tmp_path, monkeypatch)
    monkeypatch.setattr(pc, "APPLY_LIVENESS_CAP_S", 5.0)
    monkeypatch.setattr(pc, "APPLY_SETTLE_POLL_S", 0.02)
    monkeypatch.setattr(pc, "APPLY_SETTLE_HOLD_S", 0.05)

    def settle_like_a_failed_rollback(clock, count):
        if count == 1:                      # after the first live poll
            record_path.write_text(json.dumps(
                {"state": "failed", "updater_temp_path": str(temp_copy)}),
                encoding="utf-8")

    monkeypatch.setattr(pc, "_updater_process_alive", lambda path: True)
    monkeypatch.setattr(pc, "time", _FakeClock(settle_like_a_failed_rollback))
    result = pc.heal_interrupted_update(app)

    # One live poll (sleep 0.02), then the settled state held for 0.05.
    assert result.apply_wait_s == pytest.approx(0.08)
    assert result.apply_settle_reason == "settled"
    assert result.record_consumed is True      # the settled record is consumed
    assert result.temp_cleared is True
    assert not record_path.exists()
    assert (app / pc.PORTABLE_DATA_DIR_NAME / "settings.json").is_file()


def test_an_unsettled_live_record_times_out_and_the_heal_leaves_everything(
        tmp_path, monkeypatch):
    """A live-but-stuck updater keeps its copy locked past the whole cap.
    The deadline bounds this boot, not the updater: it may resume its
    renames at any moment, so the boot reports busy and touches neither
    Data, the record nor the temp copy."""
    app, record_path, temp_copy = _live_record_tree(tmp_path, monkeypatch)
    monkeypatch.setattr(pc, "APPLY_LIVENESS_CAP_S", 0.15)
    monkeypatch.setattr(pc, "APPLY_SETTLE_POLL_S", 0.02)
    monkeypatch.setattr(pc, "APPLY_SETTLE_HOLD_S", 0.05)

    result = pc.heal_interrupted_update(app)

    assert result.updater_busy is True
    assert result.apply_wait_s >= 0.1
    assert result.apply_settle_reason == "deadline"
    assert result.data_restored is False
    assert result.record_consumed is False
    assert result.temp_cleared is False
    assert record_path.is_file()
    assert temp_copy.is_file()
    assert (app / pc.PORTABLE_DATA_DIR_NAME / "settings.json").is_file()


def test_a_mid_swap_record_vanish_does_not_settle_the_wait(
        tmp_path, monkeypatch):
    """Mid-swap the record's own path rides the tree renames: app -> .old
    carries it away and .old/Data -> app brings it back. A brief absence
    must not read as settled - the hold keeps the boot waiting through it,
    and the wait ends only on the real settle (the record gone for good)."""
    app, record_path, _temp_copy = _live_record_tree(tmp_path, monkeypatch)
    monkeypatch.setattr(pc, "APPLY_LIVENESS_CAP_S", 5.0)
    monkeypatch.setattr(pc, "APPLY_SETTLE_POLL_S", 0.02)
    monkeypatch.setattr(pc, "APPLY_SETTLE_HOLD_S", 0.3)

    vanish = record_path.with_name("pending_update.json.away")
    consumed = []

    def ride_the_renames(clock, count):
        if count == 1:                      # after the first live poll
            record_path.rename(vanish)      # app -> .old carried it away
        elif count == 2:
            vanish.rename(record_path)      # .old/Data -> app brought it back
        elif clock.now >= 0.39 and not consumed:
            record_path.unlink()            # _finish_success consumed it
            consumed.append(True)

    monkeypatch.setattr(pc, "_updater_process_alive", lambda path: True)
    monkeypatch.setattr(pc, "time", _FakeClock(ride_the_renames))
    result = pc.heal_interrupted_update(app)

    # The vanish lasted one poll interval (0.02s) against the 0.3s hold: the
    # wait survived it and ended on the real settle, not on the transient.
    assert result.apply_wait_s > 0.5
    assert result.apply_settle_reason == "settled"
    assert not record_path.exists()
    assert not vanish.exists()


def test_an_ownership_marker_keeps_the_boot_waiting_while_the_record_is_absent(
        tmp_path, monkeypatch):
    """Mid-swap the record rides the tree renames away; the marker beside
    the app folder names the live updater copy, so the boot keeps waiting
    for a vanish longer than the settle hold - record absence alone is not
    a settle while the updater still owns the swap."""
    temp_dir = tmp_path / "Temp"
    temp_dir.mkdir()
    monkeypatch.setattr(pc, "shared_temp_dir", lambda: temp_dir)
    app = _portable_tree(tmp_path)
    (app / pc.PORTABLE_DATA_DIR_NAME).mkdir()
    temp_copy = pc.updater_copy_path(app)
    temp_copy.write_bytes(b"MZ-copy")
    pc.write_update_owner(app, temp_copy, "2.0.0.1")
    monkeypatch.setattr(pc, "APPLY_LIVENESS_CAP_S", 5.0)
    monkeypatch.setattr(pc, "APPLY_SETTLE_POLL_S", 0.02)
    monkeypatch.setattr(pc, "APPLY_SETTLE_HOLD_S", 0.1)
    finished = []

    def finish(clock, _count):
        # Keep the marker through a span longer than the hold, with no
        # record at all, then remove it like the updater's end-of-run.
        if clock.now >= 0.2 and not finished:
            pc.remove_update_owner(app)
            temp_copy.unlink()
            finished.append(True)

    monkeypatch.setattr(pc, "_updater_process_alive", lambda path: True)
    clock = _FakeClock(finish)
    monkeypatch.setattr(pc, "time", clock)
    result = pc.heal_interrupted_update(app)

    assert result.apply_settle_reason == "settled"
    assert result.apply_wait_s >= 0.3
    assert result.record_consumed is False
    assert not pc.update_owner_path(app).exists()
    assert not temp_copy.exists()


def test_an_ownership_marker_with_a_dead_copy_ends_the_wait_as_died(
        tmp_path, monkeypatch):
    """The owner marker's copy opening for write on consecutive samples
    means the updater is gone: the wait ends at once with no settle hold
    and the stale marker is removed so a later boot does not wait again."""
    temp_dir = tmp_path / "Temp"
    temp_dir.mkdir()
    monkeypatch.setattr(pc, "shared_temp_dir", lambda: temp_dir)
    app = _portable_tree(tmp_path)
    (app / pc.PORTABLE_DATA_DIR_NAME).mkdir()
    temp_copy = pc.updater_copy_path(app)
    temp_copy.write_bytes(b"MZ-copy")
    pc.write_update_owner(app, temp_copy, "2.0.0.1")
    monkeypatch.setattr(pc, "_updater_process_alive", lambda path: False)
    monkeypatch.setattr(pc, "APPLY_LIVENESS_CAP_S", 2.0)
    monkeypatch.setattr(pc, "APPLY_SETTLE_POLL_S", 0.02)
    monkeypatch.setattr(pc, "APPLY_SETTLE_HOLD_S", 2.0)

    result = pc.heal_interrupted_update(app)

    assert result.apply_settle_reason == "updater_died"
    assert result.apply_wait_s < 1.0
    assert not pc.update_owner_path(app).exists()


def test_a_launched_successor_skips_wait_consume_and_handoff(
        tmp_path, monkeypatch):
    """The updater's own successor runs while the updater still owns the
    record and its temp copy: skipping the wait/consumption/handoff leaves
    the updater to confirm readiness (or clean up after a failed launch)."""
    app, record_path, temp_copy = _live_record_tree(
        tmp_path, monkeypatch, target="2.0.0.1")
    monkeypatch.setattr(pc, "APPLY_LIVENESS_CAP_S", 5.0)
    monkeypatch.setattr(pc, "APPLY_SETTLE_HOLD_S", 1.0)
    monkeypatch.setattr(pc, "read_file_version", lambda path: (2, 0, 0, 1))

    result = pc.heal_interrupted_update(
        app, running_version="1.4.0", launched_by_updater=True)

    assert result.apply_wait_s == 0.0
    assert result.apply_settle_reason == ""
    assert result.record_consumed is False
    assert result.handoff_required is False
    assert record_path.is_file()
    assert temp_copy.is_file()


def test_record_target_version_falls_back_to_the_ownership_marker(
        tmp_path, monkeypatch):
    temp_dir = tmp_path / "Temp"
    temp_dir.mkdir()
    monkeypatch.setattr(pc, "shared_temp_dir", lambda: temp_dir)
    app = _portable_tree(tmp_path)
    temp_copy = pc.updater_copy_path(app)
    temp_copy.write_bytes(b"MZ-copy")
    pc.write_update_owner(app, temp_copy, "2.0.0.1")
    record_path = app / pc.PORTABLE_DATA_DIR_NAME / pc.PENDING_UPDATE_FILE

    assert pc._record_target_version(app, record_path) == "2.0.0.1"


def test_a_dead_state_never_makes_the_boot_wait(tmp_path, monkeypatch):
    """A record the updater has already settled (state=failed, its rollback
    wording) is the ordinary interrupted-update case: consumed instantly,
    with no wait spent."""
    app, _record_path, _temp_copy = _live_record_tree(tmp_path, monkeypatch,
                                                      state="failed")

    result = pc.heal_interrupted_update(app)

    assert result.apply_wait_s == 0.0
    assert result.record_consumed is True


def test_a_live_state_without_a_temp_copy_never_waits(tmp_path, monkeypatch):
    """The temp copy is the updater's liveness signal: a live-state record
    naming a copy that no longer exists cannot have an updater acting on
    it, so the boot consumes the stale offer immediately."""
    temp_dir = tmp_path / "Temp"
    temp_dir.mkdir()
    monkeypatch.setattr(pc, "shared_temp_dir", lambda: temp_dir)
    app = _portable_tree(tmp_path)
    live_data = app / pc.PORTABLE_DATA_DIR_NAME
    live_data.mkdir()
    record = {"state": "applying",
              "updater_temp_path": str(temp_dir / "gone.exe")}
    (live_data / pc.PENDING_UPDATE_FILE).write_text(json.dumps(record),
                                                    encoding="utf-8")

    result = pc.heal_interrupted_update(app)

    assert result.apply_wait_s == 0.0
    assert result.record_consumed is True


def test_a_record_pointing_outside_the_tempdir_is_never_live(
        tmp_path, monkeypatch):
    """Both writers put the temp copy in the machine's temp dir, so a live
    state naming a path outside it is a corrupt record no updater could be
    running from: not live, no wait, and the seatbelt still refuses to
    delete the outside file while consuming the record."""
    temp_dir = tmp_path / "Temp"
    temp_dir.mkdir()
    monkeypatch.setattr(pc, "shared_temp_dir", lambda: temp_dir)
    app = _portable_tree(tmp_path)
    live_data = app / pc.PORTABLE_DATA_DIR_NAME
    live_data.mkdir()
    outside = tmp_path / "elsewhere" / "stray.exe"
    outside.parent.mkdir()
    outside.write_bytes(b"MZ")
    record = {"state": "applying", "updater_temp_path": str(outside)}
    (live_data / pc.PENDING_UPDATE_FILE).write_text(json.dumps(record),
                                                    encoding="utf-8")

    result = pc.heal_interrupted_update(app)

    assert result.apply_wait_s == 0.0
    assert result.apply_settle_reason == ""
    assert result.record_consumed is True
    assert result.temp_cleared is False
    assert outside.is_file()


# Captured before any stubbing: the autouse fixture fakes the probe for the
# wait tests, and the probe's own tests below need the real ctypes verdicts.
_REAL_PROBE = pc._updater_process_alive


@pytest.mark.skipif(not sys.platform.startswith("win"),
                    reason="the sharing violation is a Windows image fact")
def test_the_liveness_probe_reads_a_running_image_as_locked(tmp_path):
    """The OS fact the whole wait leans on: the running interpreter's own
    image refuses write access - os.open reports it as PermissionError with
    errno 13 and NO winerror, so keying on winerror 32 would never match and
    would read every live updater as dead - while a copy nobody runs from
    opens, and a missing path is simply gone."""
    assert _REAL_PROBE(Path(sys.executable)) is True
    copy = tmp_path / "not_running.exe"
    copy.write_bytes(b"MZ-fake-image")
    assert _REAL_PROBE(copy) is False
    assert _REAL_PROBE(tmp_path / "missing.exe") is False


def test_an_openable_updater_copy_reads_as_dead_and_the_boot_heals_at_once(
        tmp_path, monkeypatch):
    """The temp copy is the updater's running image: write-opening it
    succeeding means no process runs from it. Two consecutive openable
    samples end the wait at once - no hold, the deadline nowhere near - and
    the boot repairs as the ordinary interrupted-update case. The real
    probe verdicts drive this one: the fake copy really is not running."""
    app, record_path, temp_copy = _live_record_tree(tmp_path, monkeypatch)
    monkeypatch.setattr(pc, "APPLY_LIVENESS_CAP_S", 2.0)
    monkeypatch.setattr(pc, "APPLY_SETTLE_POLL_S", 0.02)
    monkeypatch.setattr(pc, "APPLY_SETTLE_HOLD_S", 2.0)
    monkeypatch.setattr(pc, "_updater_process_alive", _REAL_PROBE)

    result = pc.heal_interrupted_update(app)

    assert result.apply_settle_reason == "updater_died"
    assert result.apply_wait_s < 1.0     # the 2s hold was never consulted
    assert result.record_consumed is True
    assert result.temp_cleared is True
    assert not record_path.exists()
    assert not temp_copy.exists()


# --- boot handoff (an old image over the freshly swapped tree) -------------------

def _updater_gone(monkeypatch):
    """Fake an updater that is no longer running (its temp copy opens for
    write). The wait needs two dead samples before it settles as
    "updater_died"; the autouse fixture's near-instant cap would race that
    under load, so give the samples room."""
    monkeypatch.setattr(pc, "_updater_process_alive", lambda path: False)
    monkeypatch.setattr(pc, "APPLY_LIVENESS_CAP_S", 2.0)


def test_a_boot_that_healed_the_freshly_swapped_tree_hands_off(
        tmp_path, monkeypatch):
    """The composite a slow boot can hit: the wait settled while the updater
    finished the swap, so the exe on disk now carries the target version
    while the running process is older - the heal flags the handoff and the
    ordinary repairs still ran."""
    app, record_path, _temp_copy = _live_record_tree(
        tmp_path, monkeypatch, target="2.0.0.1")
    _updater_gone(monkeypatch)
    monkeypatch.setattr(pc, "read_file_version", lambda path: (2, 0, 0, 1))

    result = pc.heal_interrupted_update(app, running_version="1.4.0")

    assert result.handoff_required is True
    assert result.version_read_failed is False
    assert result.record_consumed is True
    assert not record_path.exists()


def test_a_boot_already_running_the_target_version_never_hands_off(
        tmp_path, monkeypatch):
    """Child of the success case: the running process IS the version on
    disk (the user launched the new exe themselves) - no handoff, and no
    version-read flag either."""
    app, _record_path, _temp_copy = _live_record_tree(
        tmp_path, monkeypatch, target="2.0.0.1")
    _updater_gone(monkeypatch)
    monkeypatch.setattr(pc, "read_file_version", lambda path: (2, 0, 0, 1))

    result = pc.heal_interrupted_update(app, running_version="2.0.0.1")

    assert result.handoff_required is False
    assert result.version_read_failed is False


def test_a_disk_older_than_the_target_never_hands_off(tmp_path, monkeypatch):
    """A died-mid-swap updater leaves the OLD exe in place: the disk does
    not hold the target version, so the old image over an old tree just
    boots - no handoff into a half-swapped state."""
    app, _record_path, _temp_copy = _live_record_tree(
        tmp_path, monkeypatch, target="2.0.0.1")
    _updater_gone(monkeypatch)
    monkeypatch.setattr(pc, "read_file_version", lambda path: (1, 4, 0, 0))

    result = pc.heal_interrupted_update(app, running_version="1.4.0")

    assert result.handoff_required is False
    assert result.version_read_failed is False


def test_a_dead_state_record_never_hands_off(tmp_path, monkeypatch):
    """A record the updater already settled (state=failed) is never live:
    the settle reason stays empty and the verdict keeps the plain boot,
    even with every other fact aligned."""
    app, _record_path, _temp_copy = _live_record_tree(
        tmp_path, monkeypatch, state="failed", target="2.0.0.1")
    monkeypatch.setattr(pc, "read_file_version", lambda path: (2, 0, 0, 1))

    result = pc.heal_interrupted_update(app, running_version="1.4.0")

    assert result.apply_settle_reason == ""
    assert result.handoff_required is False


def test_a_deadline_settle_is_busy_and_never_hands_off(tmp_path, monkeypatch):
    """A live-but-stuck updater reads as "deadline": it may still hold
    renames in flight, so the heal reports busy with no repair and the
    boot never hands off."""
    app, record_path, temp_copy = _live_record_tree(
        tmp_path, monkeypatch, target="2.0.0.1")
    monkeypatch.setattr(pc, "read_file_version", lambda path: (2, 0, 0, 1))
    # The autouse fixture's probe reads "alive" and the cap is near-instant.

    result = pc.heal_interrupted_update(app, running_version="1.4.0")

    assert result.updater_busy is True
    assert result.apply_settle_reason == "deadline"
    assert result.handoff_required is False
    assert result.record_consumed is False
    assert record_path.is_file()
    assert temp_copy.is_file()


def test_a_target_captured_before_an_inactive_first_poll_settles_and_hands_off(
        tmp_path, monkeypatch):
    """The updater can finish and consume its record between the target
    capture and the wait's first poll: the wait sees "inactive", but a live
    target was captured, so the update settled and the old image hands off."""
    app, record_path, _temp_copy = _live_record_tree(
        tmp_path, monkeypatch, target="2.0.0.1")
    monkeypatch.setattr(pc, "read_file_version", lambda path: (2, 0, 0, 1))

    def consumed_before_first_poll(app_dir, record_file):
        record_file.unlink()
        return "inactive", None, ""

    monkeypatch.setattr(pc, "_poll_update_state", consumed_before_first_poll)
    result = pc.heal_interrupted_update(app, running_version="1.4.0")

    assert result.apply_settle_reason == "settled"
    assert result.handoff_required is True
    assert result.updater_busy is False


def test_an_unreadable_live_version_blocks_the_handoff_and_flags_it(
        tmp_path, monkeypatch):
    """The one fallible fact: when the updated exe's version cannot be read
    after the retries, the handoff is refused (a plain boot is always safe)
    and the flag tells the caller to log the downgrade."""
    app, _record_path, _temp_copy = _live_record_tree(
        tmp_path, monkeypatch, target="2.0.0.1")
    _updater_gone(monkeypatch)
    monkeypatch.setattr(pc, "read_file_version", lambda path: None)
    monkeypatch.setattr(pc, "HANDOFF_READ_RETRY_S", 0.01)

    result = pc.heal_interrupted_update(app, running_version="1.4.0")

    assert result.handoff_required is False
    assert result.version_read_failed is True


def test_a_flaky_version_read_retries_and_still_hands_off(
        tmp_path, monkeypatch):
    """The new image can settle slowly right after the swap; a version read
    that fails twice then succeeds still hands off."""
    app, _record_path, _temp_copy = _live_record_tree(
        tmp_path, monkeypatch, target="2.0.0.1")
    _updater_gone(monkeypatch)
    reads = iter([None, None, (2, 0, 0, 1)])
    monkeypatch.setattr(pc, "read_file_version", lambda path: next(reads))
    monkeypatch.setattr(pc, "HANDOFF_READ_RETRY_S", 0.01)

    result = pc.heal_interrupted_update(app, running_version="1.4.0")

    assert result.handoff_required is True
    assert result.version_read_failed is False


def test_a_failed_data_restore_gates_the_handoff(tmp_path, monkeypatch):
    """A boot that owes the user a danger notice must not vanish into a
    spawn: the data_error gate refuses the handoff even with every other
    fact aligned."""
    app, _record_path, _temp_copy = _live_record_tree(
        tmp_path, monkeypatch, target="2.0.0.1")
    _updater_gone(monkeypatch)
    monkeypatch.setattr(pc, "read_file_version", lambda path: (2, 0, 0, 1))
    monkeypatch.setattr(pc, "_restore_data_dir",
                        lambda app_dir: (False, "simulated restore failure"))

    result = pc.heal_interrupted_update(app, running_version="1.4.0")

    assert result.data_error == "simulated restore failure"
    assert result.handoff_required is False
    assert result.version_read_failed is False


def test_relaunch_app_spawns_the_updated_exe_detached_and_sanitized(
        tmp_path, monkeypatch):
    """The one Popen a boot makes: the updated exe, from its own directory,
    detached, with the PyInstaller inheritance vars stripped."""
    app = _portable_tree(tmp_path)
    monkeypatch.setenv("_PYI_ARCHIVE_FILE", "stale")
    monkeypatch.setenv("_MEIPASS2", "legacy")
    monkeypatch.setenv("PATH", "kept")
    calls = []

    class FakePopen:
        def __init__(self, argv, **kwargs):
            calls.append((argv, kwargs))

    monkeypatch.setattr(pc.subprocess, "Popen", FakePopen)

    pc.relaunch_app(app)

    argv, kwargs = calls[0]
    assert argv == [str(app / pc.APP_EXE_NAME)]
    assert kwargs["cwd"] == str(app)
    env = kwargs["env"]
    assert not [key for key in env if key.startswith(("_PYI_", "_MEI"))]
    assert env["PYINSTALLER_RESET_ENVIRONMENT"] == "1"
    assert env["PATH"] == "kept"
    assert kwargs["creationflags"] == pc._LAUNCH_CREATIONFLAGS


# --- the update handoff note ----------------------------------------------------

def test_the_handoff_note_announces_a_boot_at_the_target_version(tmp_path):
    """The app notes the intended update before it quits; the new build's own
    boot is the proof the swap landed, so only a boot already running the
    target version is announced. The note is consumed either way."""
    app = _portable_tree(tmp_path)
    (app / pc.PORTABLE_DATA_DIR_NAME).mkdir()

    pc.record_update_handoff(app, "1.4.3", "1.4.4")
    assert pc.take_update_announcement(app, "1.4.4") == "1.4.4"
    assert not pc.update_handoff_path(app).exists()


def test_a_boot_at_the_source_version_keeps_a_young_note(tmp_path):
    """A failed apply relaunches nothing, and the user may restart the old build
    minutes later: a young note still naming this build's own version is kept -
    the updater may be staging behind it, and its relaunch is the boot the
    confirmation belongs to. Past the stale window it is dropped."""
    app = _portable_tree(tmp_path)
    (app / pc.PORTABLE_DATA_DIR_NAME).mkdir()
    pc.record_update_handoff(app, "1.4.3", "1.4.4")
    path = pc.update_handoff_path(app)

    assert pc.take_update_announcement(app, "1.4.3") is None
    assert path.exists()

    written_at = json.loads(path.read_text(encoding="utf-8"))["at"]
    assert pc.take_update_announcement(
        app, "1.4.3", now=written_at + pc.LAST_UPDATE_STALE_S + 1) is None
    assert not path.exists()


def test_a_note_naming_neither_end_is_consumed_silently(tmp_path):
    """Running a version that is neither the source nor the target means the
    note is stale (an old failed update, a folder replaced by hand)."""
    app = _portable_tree(tmp_path)
    (app / pc.PORTABLE_DATA_DIR_NAME).mkdir()
    pc.record_update_handoff(app, "1.4.3", "1.4.4")

    assert pc.take_update_announcement(app, "1.5.0") is None
    assert not pc.update_handoff_path(app).exists()


def test_a_note_with_invalid_utf8_is_removed_instead_of_aborting(tmp_path):
    """A torn note (invalid bytes) must not abort the boot: it is consumed
    like any other malformed note, and the next call sees no note."""
    app = _portable_tree(tmp_path)
    (app / pc.PORTABLE_DATA_DIR_NAME).mkdir()
    path = pc.update_handoff_path(app)
    path.write_bytes(b"\xff")

    assert pc.take_update_announcement(app, "1.4.4") is None
    assert not path.exists()
    assert pc.take_update_announcement(app, "1.4.4") is None


def test_a_torn_note_is_consumed_instead_of_lingering(tmp_path):
    app = _portable_tree(tmp_path)
    (app / pc.PORTABLE_DATA_DIR_NAME).mkdir()
    path = pc.update_handoff_path(app)
    path.write_text("{not json", encoding="utf-8")

    assert pc.take_update_announcement(app, "1.4.4") is None
    assert not path.exists()
    # A missing note is the ordinary case, never an error.
    assert pc.take_update_announcement(app, "1.4.4") is None


# --- the superseded backup ------------------------------------------------------

def _retired_backup(app, target="1.4.4", name=None):
    """A genuine `.old` sibling as the updater leaves it after success: no
    Data (the store rides the live folder), the old exe, and the retired
    marker naming the version the swap installed."""
    backup = app.with_name(name or f"{app.name}{pc.BACKUP_SUFFIX}")
    backup.mkdir()
    (backup / pc.APP_EXE_NAME).write_bytes(b"MZ-old")
    pc.write_retired_backup_marker(backup, target)
    return backup


def test_the_retired_tree_is_removed_after_a_good_boot(tmp_path, monkeypatch):
    """The `.old` backup is the rollback window for exactly one successful
    boot; after it the folder is ~115 MB of dead program files, and the
    updater refuses the next update while one is left. The chain is walked
    because running a backup by hand produces `.old.old`, and each retired
    sibling carries its own updater marker."""
    app = _portable_tree(tmp_path)
    (app / pc.PORTABLE_DATA_DIR_NAME).mkdir()
    backup = _retired_backup(app)
    older = _retired_backup(app, name=f"{app.name}.old.old")
    # The bundle's manifest rides read-only; the walk forces it.
    manifest = older / pc.MANIFEST_NAME
    manifest.write_text("x\n", encoding="utf-8")
    os.chmod(manifest, stat.S_IREAD)
    monkeypatch.setattr(pc, "read_file_version", lambda path: (1, 4, 3, 0))

    assert pc.clean_superseded_backup(app, "1.4.4") is True
    assert not backup.exists()
    assert not older.exists()


def test_the_backup_survives_without_the_marker_or_during_a_swap(
        tmp_path, monkeypatch):
    """Two refusals: a dev checkout or installed copy has no marker, and a
    pending record means a swap is in flight right now."""
    monkeypatch.setattr(pc, "read_file_version", lambda path: (1, 4, 3, 0))
    plain = tmp_path / "Installed"
    backup = tmp_path / "Installed.old"
    plain.mkdir()
    backup.mkdir()
    assert pc.clean_superseded_backup(plain, "1.4.4") is False
    assert backup.is_dir()

    portable = _portable_tree(tmp_path)
    (portable / pc.PORTABLE_DATA_DIR_NAME).mkdir()
    pending = _retired_backup(portable, name="ShamsiTray.old")
    (portable / pc.PORTABLE_DATA_DIR_NAME / pc.PENDING_UPDATE_FILE).write_text(
        "{}", encoding="utf-8")
    assert pc.clean_superseded_backup(portable, "1.4.4") is False
    assert pending.is_dir()


def test_a_backup_running_this_version_is_left_alone(tmp_path, monkeypatch):
    """A tree whose exe reports the running version is this build's own copy,
    not a retired one - deleting it would destroy the user's duplicate."""
    app = _portable_tree(tmp_path)
    (app / pc.PORTABLE_DATA_DIR_NAME).mkdir()
    backup = _retired_backup(app)
    monkeypatch.setattr(pc, "read_file_version", lambda path: (1, 4, 4, 0))

    assert pc.clean_superseded_backup(app, "1.4.4") is False
    assert backup.is_dir()

    monkeypatch.setattr(pc, "read_file_version", lambda path: (1, 4, 3, 0))
    assert pc.clean_superseded_backup(app, "1.4.4") is True
    assert not backup.exists()


def test_an_unverified_backup_is_left_alone(tmp_path, monkeypatch):
    """An unrelated ShamsiTray.old folder (no exe, or an old exe with no
    updater retirement proof) was never produced by this installation's
    update; startup cleanup must not delete it or its files."""
    app = _portable_tree(tmp_path)
    (app / pc.PORTABLE_DATA_DIR_NAME).mkdir()
    stranger = app.with_name(f"{app.name}{pc.BACKUP_SUFFIX}")
    (stranger / pc.PORTABLE_DATA_DIR_NAME).mkdir(parents=True)
    (stranger / pc.PORTABLE_DATA_DIR_NAME / "settings.json").write_text(
        '{"user": true}', encoding="utf-8")
    monkeypatch.setattr(pc, "read_file_version", lambda path: None)

    assert pc.clean_superseded_backup(app, "1.4.4") is False
    assert (stranger / pc.PORTABLE_DATA_DIR_NAME / "settings.json").is_file()

    # Even with an old exe (and the exe readable), no provenance means keep.
    (stranger / pc.APP_EXE_NAME).write_bytes(b"MZ-old")
    monkeypatch.setattr(pc, "read_file_version", lambda path: (1, 4, 3, 0))
    assert pc.clean_superseded_backup(app, "1.4.4") is False
    assert (stranger / pc.PORTABLE_DATA_DIR_NAME / "settings.json").is_file()


def test_a_marked_backup_holding_data_is_never_deleted(tmp_path, monkeypatch):
    """A completed swap moved the store into the live tree; Data still inside
    the backup is not the updater's to remove, even when the marker is there."""
    app = _portable_tree(tmp_path)
    (app / pc.PORTABLE_DATA_DIR_NAME).mkdir()
    backup = _retired_backup(app)
    backup_data = backup / pc.PORTABLE_DATA_DIR_NAME
    backup_data.mkdir()
    (backup_data / "settings.json").write_text('{"keep": 1}', encoding="utf-8")
    monkeypatch.setattr(pc, "read_file_version", lambda path: (1, 4, 3, 0))

    assert pc.clean_superseded_backup(app, "1.4.4") is False
    assert (backup_data / "settings.json").is_file()


def test_retirement_provenance_must_match_this_version_and_protocol(
        tmp_path, monkeypatch):
    """A sibling carrying a stale or foreign retirement marker is unverified:
    only target == running version under this protocol lets cleanup delete it.
    A missing exe is unverified without the surviving marker."""
    app = _portable_tree(tmp_path)
    (app / pc.PORTABLE_DATA_DIR_NAME).mkdir()
    backup = _retired_backup(app, target="1.4.4")
    monkeypatch.setattr(
        pc, "read_file_version",
        lambda path: (1, 4, 3, 0) if Path(path).is_file() else None)

    assert pc.clean_superseded_backup(app, "1.4.5") is False
    assert backup.is_dir()

    marker = backup / pc.RETIRED_BACKUP_MARKER_NAME
    marker.write_text(json.dumps({
        "protocol": pc.UPDATER_PROTOCOL_VERSION + 1,
        "target_version": "1.4.4",
    }), encoding="utf-8")
    assert pc.clean_superseded_backup(app, "1.4.4") is False
    assert backup.is_dir()

    (backup / pc.APP_EXE_NAME).unlink()
    marker.unlink()
    assert pc.clean_superseded_backup(app, "1.4.4") is False
    assert backup.is_dir()


def test_a_partial_backup_removal_resumes_after_the_lock_clears(
        tmp_path, monkeypatch):
    """A locked file may let one pass delete the old exe while the backup
    survives. The retirement marker stays behind until the whole tree is gone,
    so the next boot still has authorization to finish the cleanup."""
    app = _portable_tree(tmp_path)
    (app / pc.PORTABLE_DATA_DIR_NAME).mkdir()
    backup = _retired_backup(app)
    locked = backup / "zz-locked.bin"
    locked.write_bytes(b"locked")
    monkeypatch.setattr(
        pc, "read_file_version",
        lambda path: (1, 4, 3, 0) if Path(path).is_file() else None)
    real_unlink_quiet = pc._unlink_quiet
    attempts = {"n": 0}

    def flaky_unlink_quiet(path):
        if Path(path) == locked and attempts["n"] == 0:
            attempts["n"] += 1
            return False
        return real_unlink_quiet(path)

    monkeypatch.setattr(pc, "_unlink_quiet", flaky_unlink_quiet)

    assert pc.clean_superseded_backup(app, "1.4.4") is False
    assert backup.is_dir()
    assert not (backup / pc.APP_EXE_NAME).exists()
    assert (backup / pc.RETIRED_BACKUP_MARKER_NAME).is_file()
    assert locked.is_file()

    assert pc.clean_superseded_backup(app, "1.4.4") is True
    assert not backup.exists()


def test_the_live_ownership_marker_is_also_retirement_provenance(
        tmp_path, monkeypatch):
    """While the updater still owns the folder after a successful swap, its
    ownership marker naming this running version is the same proof and the
    backup can retire before the marker is removed."""
    temp_dir = tmp_path / "Temp"
    temp_dir.mkdir()
    monkeypatch.setattr(pc, "shared_temp_dir", lambda: temp_dir)
    app = _portable_tree(tmp_path)
    (app / pc.PORTABLE_DATA_DIR_NAME).mkdir()
    backup = app.with_name(f"{app.name}{pc.BACKUP_SUFFIX}")
    backup.mkdir()
    (backup / pc.APP_EXE_NAME).write_bytes(b"MZ-old")
    pc.write_update_owner(app, pc.updater_copy_path(app), "1.4.4")
    monkeypatch.setattr(pc, "read_file_version", lambda path: (1, 4, 3, 0))

    assert pc.clean_superseded_backup(app, "1.4.4") is True
    assert not backup.exists()


def _make_dir_link(target: Path, link: Path) -> None:
    """A directory junction on Windows (no privilege needed), else a symlink."""
    if os.name == "nt":
        import _winapi
        _winapi.CreateJunction(str(target), str(link))
    else:
        os.symlink(target, link, target_is_directory=True)


def test_a_linked_backup_root_is_never_enumerated_or_removed(tmp_path, monkeypatch):
    """A `.old` that is a junction/symlink to another tree must not be walked,
    have a marker written through it, or be removed; its target stays byte for
    byte intact."""
    app = _portable_tree(tmp_path)
    (app / pc.PORTABLE_DATA_DIR_NAME).mkdir()
    target = tmp_path / "outside-tree"
    target.mkdir()
    (target / pc.APP_EXE_NAME).write_bytes(b"MZ-outside")
    (target / "keep.txt").write_text("keep", encoding="utf-8")
    marker = target / pc.RETIRED_BACKUP_MARKER_NAME
    marker.write_text('{"keep": true}\n', encoding="utf-8")
    before = {path.name: path.read_bytes() for path in target.iterdir()}
    backup = app.with_name(f"{app.name}{pc.BACKUP_SUFFIX}")
    _make_dir_link(target, backup)
    monkeypatch.setattr(pc, "read_file_version", lambda path: (1, 4, 3, 0))

    assert pc._backup_chain(app) == []
    assert pc.clean_superseded_backup(app, "1.4.4") is False
    assert pc._remove_retired_backup(backup) is False
    assert pc._is_linked_path(backup)
    assert {path.name: path.read_bytes() for path in target.iterdir()} == before


def test_a_symlinked_backup_root_is_refused(tmp_path, monkeypatch):
    """A plain directory symlink is rejected the same way as a junction."""
    try:
        probe = tmp_path / "probe-link"
        probe.symlink_to(tmp_path, target_is_directory=True)
        probe.unlink()
    except OSError as exc:                       # pragma: no cover - no privilege
        pytest.skip(f"cannot create a directory symlink: {exc}")
    app = _portable_tree(tmp_path)
    (app / pc.PORTABLE_DATA_DIR_NAME).mkdir()
    target = tmp_path / "outside-symlink-tree"
    target.mkdir()
    (target / pc.APP_EXE_NAME).write_bytes(b"MZ-outside")
    backup = app.with_name(f"{app.name}{pc.BACKUP_SUFFIX}")
    os.symlink(target, backup, target_is_directory=True)
    monkeypatch.setattr(pc, "read_file_version", lambda path: (1, 4, 3, 0))

    assert pc.clean_superseded_backup(app, "1.4.4") is False
    assert backup.is_symlink()
    assert (target / pc.APP_EXE_NAME).read_bytes() == b"MZ-outside"


def test_writing_a_marker_refuses_a_linked_root_and_linked_marker(tmp_path):
    """Marker writes refuse a linked backup root and a linked marker path
    before any bytes reach the link's target."""
    target = tmp_path / "marker-target"
    target.mkdir()
    (target / "keep.txt").write_text("keep", encoding="utf-8")
    linked_root = tmp_path / "linked-root"
    _make_dir_link(target, linked_root)
    with pytest.raises(OSError):
        pc.write_retired_backup_marker(linked_root, "1.4.4")
    assert not (target / pc.RETIRED_BACKUP_MARKER_NAME).exists()
    assert (target / "keep.txt").read_text(encoding="utf-8") == "keep"

    backup = tmp_path / "real-backup"
    backup.mkdir()
    linked_marker = backup / pc.RETIRED_BACKUP_MARKER_NAME
    marker_target = tmp_path / "marker-dir"
    marker_target.mkdir()
    _make_dir_link(marker_target, linked_marker)
    with pytest.raises(OSError):
        pc.write_retired_backup_marker(backup, "1.4.4")
    assert list(marker_target.iterdir()) == []
    tmp_target = tmp_path / "temp-target"
    backup2 = tmp_path / "real-backup-2"
    backup2.mkdir()
    try:
        os.symlink(tmp_target,
                   backup2 / (pc.RETIRED_BACKUP_MARKER_NAME + ".tmp"))
    except OSError:
        pass
    else:
        tmp_target.write_text("temp", encoding="utf-8")
        with pytest.raises(OSError):
            pc.write_retired_backup_marker(backup2, "1.4.4")
        assert tmp_target.read_text(encoding="utf-8") == "temp"


def test_a_linked_child_entry_is_unlinked_not_traversed(tmp_path, monkeypatch):
    """Cleanup unlinks a linked child instead of recursing through it: the
    linked tree outside the backup keeps every file, and the backup still
    retires."""
    app = _portable_tree(tmp_path)
    (app / pc.PORTABLE_DATA_DIR_NAME).mkdir()
    backup = _retired_backup(app)
    outside = tmp_path / "outside-child-tree"
    outside.mkdir()
    (outside / "keep.txt").write_text("keep", encoding="utf-8")
    _make_dir_link(outside, backup / "linked-dir")
    monkeypatch.setattr(pc, "read_file_version", lambda path: (1, 4, 3, 0))

    assert pc.clean_superseded_backup(app, "1.4.4") is True
    assert not backup.exists()
    assert (outside / "keep.txt").read_text(encoding="utf-8") == "keep"


def test_a_linked_marker_in_a_real_backup_is_never_trusted(tmp_path, monkeypatch):
    """A marker that is itself a link carries no provenance for the backup:
    cleanup leaves the backup alone even with live ownership, and direct
    removal refuses without touching the marker's target."""
    app = _portable_tree(tmp_path)
    (app / pc.PORTABLE_DATA_DIR_NAME).mkdir()
    backup = app.with_name(f"{app.name}{pc.BACKUP_SUFFIX}")
    backup.mkdir()
    (backup / pc.APP_EXE_NAME).write_bytes(b"MZ-old")
    marker_dir = tmp_path / "marker-outside"
    marker_dir.mkdir()
    (marker_dir / "keep.txt").write_text("keep", encoding="utf-8")
    _make_dir_link(marker_dir, backup / pc.RETIRED_BACKUP_MARKER_NAME)
    temp_dir = tmp_path / "Temp"
    temp_dir.mkdir()
    monkeypatch.setattr(pc, "shared_temp_dir", lambda: temp_dir)
    monkeypatch.setattr(pc, "read_file_version", lambda path: (1, 4, 3, 0))
    pc.write_update_owner(app, pc.updater_copy_path(app), "1.4.4")

    assert pc.clean_superseded_backup(app, "1.4.4") is False
    assert backup.is_dir()
    assert (backup / pc.APP_EXE_NAME).is_file()
    assert pc._remove_retired_backup(backup) is False
    assert (marker_dir / "keep.txt").read_text(encoding="utf-8") == "keep"
    assert backup.is_dir()


def test_rmtree_quiet_reports_a_partial_removal(tmp_path, monkeypatch):
    """A suppressed retry failure leaves the tree behind: the handler keeps
    removing the rest of the tree, and the result is False so callers do not
    log a removal that did not happen."""
    tree = tmp_path / "tree"
    tree.mkdir()
    keep = tree / "locked.bin"
    gone = tree / "free.bin"
    keep.write_bytes(b"x")
    gone.write_bytes(b"y")
    # A read-only file is what routes removal through the retry handler on
    # Windows; denying the chmod retry leaves that one entry behind.
    os.chmod(keep, stat.S_IREAD)
    real_chmod = os.chmod

    def deny_locked(path, *args, **kwargs):
        if Path(path) == keep:
            raise PermissionError("locked")
        return real_chmod(path, *args, **kwargs)

    monkeypatch.setattr(pc.os, "chmod", deny_locked)

    assert pc._rmtree_quiet(tree) is False
    assert keep.is_file()
    assert not gone.exists()
    real_chmod(keep, stat.S_IWRITE)


def test_the_boot_exit_codes_stay_outside_the_updaters_contract():
    """5 (contention) and 6 (handoff failure) are the app's own exit codes:
    distinct from each other and outside the updater's 0-4 contract, so a
    code can never mean two things across the two processes."""
    updater_codes = {um.UPDATED_EXIT, um.REFUSED_EXIT,
                     um.FAILED_RESTORED_EXIT, um.FAILED_UNRESTORED_EXIT,
                     um.BANNED_MODULES_EXIT}
    boot_codes = {pc.ALREADY_RUNNING_EXIT, pc.HANDOFF_FAILED_EXIT}
    assert len(boot_codes) == 2
    assert not boot_codes & updater_codes


# --- boot-vs-swap ordering (the race the wait exists for) ------------------------

# The updater thread's first rename waits on this event, and the boot's
# probe stub raises it: the first probe call happens only after the heal's
# pre-wait target read, so the record's target_version is captured before
# the swap moves anything.
_GO_RENAMES_TIMEOUT_S = 10.0


def _ordering_probe_stub(go_renames, alive):
    def probe(_path):
        go_renames.set()
        return alive.is_set()
    return probe


def test_a_full_successful_swap_lands_before_the_boot_repairs(
        tmp_path, monkeypatch):
    """The race the wait exists for, end to end: thread B (the updater)
    runs its whole apply - app->.old, staging->app, the user's Data back
    from the backup LAST, record consumed, temp copy gone - while thread A
    (the boot) waits. B is never obstructed, A's first repair move happens
    only after the apply, and the old image flags the handoff."""
    temp_dir = tmp_path / "Temp"
    temp_dir.mkdir()
    monkeypatch.setattr(pc, "shared_temp_dir", lambda: temp_dir)
    app = _portable_tree(tmp_path)
    (app / "old-marker.txt").write_text("old", encoding="utf-8")
    live_data = app / pc.PORTABLE_DATA_DIR_NAME
    live_data.mkdir()
    (live_data / "settings.json").write_text('{"k":1}', encoding="utf-8")
    temp_copy = pc.updater_copy_path(app)
    temp_copy.write_bytes(b"MZ-copy")
    record = {"state": "applying", "target_version": "2.0.0.1",
              "updater_temp_path": str(temp_copy)}
    record_path = live_data / pc.PENDING_UPDATE_FILE
    record_path.write_text(json.dumps(record), encoding="utf-8")
    staging = tmp_path / "ShamsiTray.new"
    staging.mkdir()
    (staging / "updated-marker.txt").write_text("new", encoding="utf-8")

    order = []
    go_renames = threading.Event()
    swap_done = threading.Event()
    record_absent = threading.Event()
    resume_after_absence = threading.Event()
    repair_started = threading.Event()
    alive = threading.Event()
    alive.set()
    # The production updater publishes its ownership marker before it starts
    # renaming and keeps it until the apply's cleanup finishes; the marker
    # is what keeps the boot yielding while the record rides the tree
    # renames away mid-swap.
    pc.write_update_owner(app, temp_copy, "2.0.0.1")

    def updater():
        go_renames.wait(_GO_RENAMES_TIMEOUT_S)
        backup = tmp_path / "ShamsiTray.old"
        os.rename(app, backup)
        order.append("swap:app->old")
        os.rename(staging, app)
        order.append("swap:staging->app")
        # Mid-swap the record rode app -> .old: hold the record-absent gap
        # across more than one settle hold. The live ownership marker must
        # keep the boot waiting, so no repair may start during the gap.
        record_absent.set()
        resume_after_absence.wait(_GO_RENAMES_TIMEOUT_S)
        os.rename(backup / pc.PORTABLE_DATA_DIR_NAME,
                  app / pc.PORTABLE_DATA_DIR_NAME)
        order.append("swap:old-data->app")
        (app / pc.PORTABLE_MARKER_FILE).write_bytes(b"")
        record_to_consume = (app / pc.PORTABLE_DATA_DIR_NAME
                             / pc.PENDING_UPDATE_FILE)
        # The healing thread may be reading the record at this instant; on
        # Windows that sharing violation is transient, like the updater's
        # best-effort unlink retried.
        for _ in range(50):
            try:
                record_to_consume.unlink()
                break
            except PermissionError:
                time.sleep(0.005)
        else:
            raise AssertionError("could not consume the staged record")
        order.append("swap:record-consumed")
        temp_copy.unlink()
        alive.clear()
        pc.remove_update_owner(app)
        order.append("swap:done")
        swap_done.set()

    monkeypatch.setattr(pc, "_updater_process_alive",
                        _ordering_probe_stub(go_renames, alive))
    monkeypatch.setattr(pc, "read_file_version", lambda path: (2, 0, 0, 1))

    real_restore = pc._restore_data_dir
    real_consume = pc._consume_pending_record

    def watched_restore(app_dir):
        repair_started.set()
        order.append("heal:restore")
        return real_restore(app_dir)

    def watched_consume(app_dir):
        repair_started.set()
        order.append("heal:consume")
        return real_consume(app_dir)

    monkeypatch.setattr(pc, "_restore_data_dir", watched_restore)
    monkeypatch.setattr(pc, "_consume_pending_record", watched_consume)
    monkeypatch.setattr(pc, "APPLY_LIVENESS_CAP_S", 30.0)
    monkeypatch.setattr(pc, "APPLY_SETTLE_POLL_S", 0.02)
    monkeypatch.setattr(pc, "APPLY_SETTLE_HOLD_S", 0.15)

    thread = threading.Thread(target=updater, daemon=True)
    thread.start()
    heal_result = {}

    def boot():
        heal_result["result"] = pc.heal_interrupted_update(
            app, running_version="1.4.0")

    boot_thread = threading.Thread(target=boot, daemon=True)
    boot_thread.start()
    try:
        assert record_absent.wait(_GO_RENAMES_TIMEOUT_S)
        # Hold the record-absent state past the settle hold: the live marker
        # keeps the boot yielding, so its repair must not have started.
        assert not repair_started.wait(0.35)
    finally:
        # Release the updater and join both workers even when an assertion
        # above failed, so no thread is left running into teardown.
        resume_after_absence.set()
        boot_thread.join(timeout=_GO_RENAMES_TIMEOUT_S)
        thread.join(timeout=_GO_RENAMES_TIMEOUT_S)
    assert not boot_thread.is_alive()
    assert not thread.is_alive()
    result = heal_result["result"]

    # B finished its whole apply (never obstructed), and every B move
    # preceded A's first repair move.
    assert swap_done.wait(timeout=0) or not thread.is_alive()
    heal_first = order.index("heal:restore")
    assert order[:4] == ["swap:app->old", "swap:staging->app",
                         "swap:old-data->app", "swap:record-consumed"]
    assert order.index("swap:old-data->app") < heal_first
    # The updated tree stands, the user's store came back inside it, and the
    # record + temp copy are consumed by the updater - the boot's own
    # repairs have nothing left to move.
    assert (app / "updated-marker.txt").read_text(encoding="utf-8") == "new"
    assert not (app / "old-marker.txt").exists()
    assert (app / pc.PORTABLE_DATA_DIR_NAME / "settings.json").is_file()
    assert not record_path.exists()
    assert not temp_copy.exists()
    backup = tmp_path / "ShamsiTray.old"
    assert (backup / "old-marker.txt").read_text(encoding="utf-8") == "old"
    assert result.data_restored is False
    assert result.record_consumed is False
    # The old image over the freshly swapped tree hands off.
    assert result.apply_settle_reason == "settled"
    assert result.handoff_required is True
    assert result.version_read_failed is False


def test_a_rolled_back_apply_leaves_the_boot_a_plain_consumption(
        tmp_path, monkeypatch):
    """Thread B's first rename fails and the updater writes state=failed
    through the shared writer: the boot's wait settles on the dead state,
    consumes the failed record and its temp copy, and boots plain - the
    tree is untouched and no handoff fires."""
    temp_dir = tmp_path / "Temp"
    temp_dir.mkdir()
    monkeypatch.setattr(pc, "shared_temp_dir", lambda: temp_dir)
    app = _portable_tree(tmp_path)
    (app / "old-marker.txt").write_text("old", encoding="utf-8")
    live_data = app / pc.PORTABLE_DATA_DIR_NAME
    live_data.mkdir()
    (live_data / "settings.json").write_text('{"k":1}', encoding="utf-8")
    temp_copy = pc.updater_copy_path(app)
    temp_copy.write_bytes(b"MZ-copy")
    record = {"protocol": pc.UPDATER_PROTOCOL_VERSION, "state": "applying",
              "target_version": "2.0.0.1", "zip_sha256": "0" * 64,
              "zip_path": r"C:\Downloads\ShamsiTrayPortable-2.0.0.1.zip",
              "updater_temp_path": str(temp_copy), "attempts": 0,
              "pid": 1234}
    record_path = live_data / pc.PENDING_UPDATE_FILE
    record_path.write_text(json.dumps(record), encoding="utf-8")
    # The rename target already exists: the updater's app->.old rename
    # fails like a real obstruction would.
    (tmp_path / "ShamsiTray.old").mkdir()

    order = []
    go_renames = threading.Event()
    swap_done = threading.Event()
    alive = threading.Event()
    alive.set()

    def updater():
        go_renames.wait(_GO_RENAMES_TIMEOUT_S)
        try:
            os.rename(app, tmp_path / "ShamsiTray.old")
            order.append("swap:app->old")      # must never happen
        except OSError:
            failed = dict(record)
            failed["state"] = "failed"
            failed["attempts"] = "1"
            pc.write_pending_record(record_path, failed)
            order.append("rollback:state-failed")
            temp_copy.unlink()
            alive.clear()
            order.append("rollback:done")
            swap_done.set()

    monkeypatch.setattr(pc, "_updater_process_alive",
                        _ordering_probe_stub(go_renames, alive))
    # The tree was never swapped: the disk still carries the OLD version.
    monkeypatch.setattr(pc, "read_file_version", lambda path: (1, 4, 0, 0))

    real_consume = pc._consume_pending_record

    def watched_consume(app_dir):
        order.append("heal:consume")
        return real_consume(app_dir)

    monkeypatch.setattr(pc, "_consume_pending_record", watched_consume)
    monkeypatch.setattr(pc, "APPLY_LIVENESS_CAP_S", 30.0)
    monkeypatch.setattr(pc, "APPLY_SETTLE_POLL_S", 0.02)
    monkeypatch.setattr(pc, "APPLY_SETTLE_HOLD_S", 0.5)

    thread = threading.Thread(target=updater, daemon=True)
    thread.start()
    result = pc.heal_interrupted_update(app, running_version="1.4.0")
    thread.join(timeout=_GO_RENAMES_TIMEOUT_S)

    # B wrote its failed state through the shared writer, and A consumed it
    # only after that.
    assert swap_done.wait(timeout=0) or not thread.is_alive()
    assert order == ["rollback:state-failed", "rollback:done", "heal:consume"]
    assert "swap:app->old" not in order
    # The tree is untouched; the failed record and its temp copy are gone.
    assert (app / "old-marker.txt").read_text(encoding="utf-8") == "old"
    assert (app / pc.PORTABLE_DATA_DIR_NAME / "settings.json").is_file()
    assert not record_path.exists()
    assert not temp_copy.exists()
    assert result.record_consumed is True
    # The dead state settled the wait, and the old image over an old tree
    # boots plain: no handoff.
    assert result.apply_settle_reason == "settled"
    assert result.handoff_required is False
    assert result.version_read_failed is False
