"""Tests for portable_common: the Qt-free shared module of the portable story."""
import hashlib
import json
import subprocess
import sys
from pathlib import Path

import pytest

import portable_common as pc
from portable_common import (ManifestError, ZipEntryError, banned_runtime_modules,
                             bundle_manifest_text, find_path_conflicts,
                             normalize_version, parse_manifest,
                             read_file_version, validate_zip_entry_name,
                             zip_entry_is_swap_owned)

SRC_DIR = Path(__file__).resolve().parent.parent / "src"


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
    whose harm is only surrounding whitespace arrives legal (trim made it
    so), an empty line is a blank separator and drops silently, everything
    else fails the same way a zip entry does."""
    if not name.strip():
        assert parse_manifest(f"ShamsiTray.exe\n{name}\n") == ("ShamsiTray.exe",)
        return
    if name.strip() != name:
        assert parse_manifest(f"ShamsiTray.exe\n{name}\n") == ("ShamsiTray.exe", name.strip())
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


# --- swap sibling names ---------------------------------------------------------

def test_update_scratch_dirs_names_the_siblings(tmp_path):
    staging, backup = pc.update_scratch_dirs(tmp_path / "ShamsiTray")
    assert staging == tmp_path / "ShamsiTray.new"
    assert backup == tmp_path / "ShamsiTray.old"
    assert pc.STAGING_SUFFIX == ".new" and pc.BACKUP_SUFFIX == ".old"


# --- boot self-heal -------------------------------------------------------------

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
    monkeypatch.setattr(pc.tempfile, "gettempdir", lambda: str(temp_dir))
    app = _portable_tree(tmp_path)

    # The user's store intact inside the backup, with the stale record and
    # a (fake) staged updater copy named by it.
    backup = tmp_path / "ShamsiTray.old"
    backup_data = backup / pc.PORTABLE_DATA_DIR_NAME
    backup_data.mkdir(parents=True)
    (backup_data / "settings.json").write_text('{"k":1}', encoding="utf-8")
    (backup_data / "user_events.json").write_text("{}", encoding="utf-8")
    temp_copy = temp_dir / "ShamsiTrayPendingUpdater.exe"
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
    monkeypatch.setattr(pc.tempfile, "gettempdir", lambda: str(temp_dir))
    app = _portable_tree(tmp_path)
    live_data = app / pc.PORTABLE_DATA_DIR_NAME
    live_data.mkdir()
    (live_data / "settings.json").write_text('{"k":2}', encoding="utf-8")
    temp_copy = temp_dir / "ShamsiTrayPendingUpdater.exe"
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


def test_heal_names_the_failure_when_the_restore_rename_fails(tmp_path):
    """A non-directory standing at Data (a crash left a file) defeats the
    rename; the heal reports it as data_error instead of clobbering, and
    the backup stays exactly as it was."""
    app = _portable_tree(tmp_path)
    (app / pc.PORTABLE_DATA_DIR_NAME).write_text("not a dir", encoding="utf-8")
    backup_data = tmp_path / "ShamsiTray.old" / pc.PORTABLE_DATA_DIR_NAME
    backup_data.mkdir(parents=True)
    (backup_data / "settings.json").write_text('{"k":3}', encoding="utf-8")

    result = pc.heal_interrupted_update(app)

    assert result.data_restored is False
    assert result.data_error
    assert (app / pc.PORTABLE_DATA_DIR_NAME).is_file()   # untouched
    assert (backup_data / "settings.json").is_file()     # untouched


def test_heal_consumes_an_unreadable_record_without_inventing_a_temp(
        tmp_path, monkeypatch):
    """A corrupt record is still consumed; the 'temp cleared' answer stays
    False because no name was readable, and nothing else is touched."""
    temp_dir = tmp_path / "Temp"
    temp_dir.mkdir()
    monkeypatch.setattr(pc.tempfile, "gettempdir", lambda: str(temp_dir))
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
    monkeypatch.setattr(pc.tempfile, "gettempdir", lambda: str(private_temp))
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
    temp_copy = private_temp / "ShamsiTrayPendingUpdater.exe"
    temp_copy.write_bytes(b"MZ-copy")
    alias = _short_name_alias(temp_copy)
    if alias is None:
        pytest.skip("this volume offers no alternate spelling to test with")

    monkeypatch.setattr(pc.tempfile, "gettempdir", lambda: str(private_temp))
    app = _portable_tree(tmp_path)
    (app / pc.PORTABLE_DATA_DIR_NAME).mkdir()
    record = {"state": "staged", "updater_temp_path": alias}
    (app / pc.PORTABLE_DATA_DIR_NAME / pc.PENDING_UPDATE_FILE).write_text(
        json.dumps(record), encoding="utf-8")

    result = pc.heal_interrupted_update(app)

    assert result.record_consumed is True
    assert result.temp_cleared is True
    assert not temp_copy.exists()
