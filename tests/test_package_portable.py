"""
Round-trip tests for the portable packager (build/package_portable.py).

The packager and the updater are a writer/reader pair - the manifest
self-listing contract and the zip layout are exactly the kind of agreement
that drifts silently. These tests build a tiny fake app tree, run the
packager, and feed the finished zip through the exact reader judgments: the
updater's sha256 record check, its manifest-set equivalence, and its full
swap. The version gate (build/check_versions.py, now 4-way) is second here:
fake repositories drive its mismatch logic without touching the real ones.
"""
import os
import re
import shutil
import sys
import unicodedata
import zipfile
from pathlib import Path, PurePosixPath

import pytest

import portable_common as pc
import updater_main as um
from config import APP_CONFIG
from core.update_checker import (INSTALLER_ASSET_PREFIX, INSTALLER_ASSET_SUFFIX,
                                 _find_update_asset)

sys.path.insert(0, str(Path(__file__).resolve().parent.parent / "build"))
import package_portable as pkg  # noqa: E402
import build_installer as bi  # noqa: E402
import check_versions  # noqa: E402

ZIP_VERSION = "2.0.0"


@pytest.fixture(autouse=True)
def stamp_tray_exe_version(monkeypatch):
    """The fake trees' tray exe is not a real PE file, so the version gate
    reads a stamp of its own here; the dedicated tests below patch again."""
    monkeypatch.setattr(pkg, "_read_back_version",
                        lambda exe: f"{ZIP_VERSION}.0")


def make_dist(tmp_path):
    """A minimal PyInstaller one-folder tree, Persian names included - the
    NFC pin only bites when the walk carries more than ASCII."""
    dist = tmp_path / "dist" / "ShamsiTray"
    (dist / "PySide6" / "plugins").mkdir(parents=True)
    (dist / "shiboken6").mkdir()
    (dist / pc.APP_EXE_NAME).write_bytes(b"app-exe")
    (dist / "PySide6" / "QtCore.pyd").write_bytes(b"qt")
    (dist / "PySide6" / "plugins" / "qwindows.dll").write_bytes(b"plat")
    (dist / "assets").mkdir()
    (dist / "assets" / "holidays.json").write_bytes(b"[]")
    (dist / "assets" / "تقویم.json").write_bytes(b"{}")
    return dist


def make_updater(tmp_path):
    exe = tmp_path / pkg.UPDATER_EXE_NAME
    exe.write_bytes(b"updater-exe")
    return exe


def package(tmp_path, dist=None):
    return pkg.package_portable(
        dist or make_dist(tmp_path), make_updater(tmp_path),
        tmp_path / "out", ZIP_VERSION)


def zip_names(zip_path):
    with zipfile.ZipFile(zip_path) as zf:
        return [n for n in zf.namelist() if not n.endswith("/")]


# --- zip layout -----------------------------------------------------------------

def test_the_bundle_carries_the_tree_with_no_extra_wrapper(tmp_path):
    """Entries are relative to the tree root - the updater's extractor joins
    every name onto its staging folder, so a top-level wrapper folder would
    produce a nested, marker-less install."""
    zip_path, _ = package(tmp_path)

    names = zip_names(zip_path)
    assert pc.APP_EXE_NAME in names
    assert "PySide6/QtCore.pyd" in names
    assert pkg.UPDATER_EXE_NAME in names
    assert not any(n.startswith("ShamsiTray/") for n in names)
    assert not any("\\" in n for n in names)


def test_bundle_names_are_nfc_like_every_reader_judgment(tmp_path):
    """The manifest and staged-set comparisons key on NFC (FAT-safe), so a
    packager that shipped non-NFC names would melt against its own allowlist
    - here the packaged spellings normalize to themselves."""
    zip_path, _ = package(tmp_path)

    names = zip_names(zip_path)
    assert all(n == unicodedata.normalize("NFC", n) for n in names)
    assert any("تقویم.json" in n for n in names)


def test_the_marker_rides_the_bundle_but_data_never_does(tmp_path):
    """The zip's marker copy serves the manual install; a user Data store is
    the old tree's and must never be packaged."""
    zip_path, _ = package(tmp_path)

    names = zip_names(zip_path)
    assert pc.PORTABLE_MARKER_FILE in names
    assert not any(PurePosixPath(n).parts[0] == pc.PORTABLE_DATA_DIR_NAME
                   for n in names)


def test_the_manifest_self_lists_every_zip_member(tmp_path):
    """The reader's own judgment, replayed packaging-side: parsed manifest ==
    the full entry list, NFC/casefold. Writer/reader drift dies here."""
    zip_path, _ = package(tmp_path)

    names = zip_names(zip_path)
    assert pc.MANIFEST_NAME in names
    with zipfile.ZipFile(zip_path) as zf:
        manifest = pc.parse_manifest(
            zf.read(pc.MANIFEST_NAME).decode("utf-8"))
    assert {pc.nfc_key(n) for n in names} == {pc.nfc_key(m) for m in manifest}


def test_the_digest_is_the_one_the_updater_reverifies_against(tmp_path):
    zip_path, digest = package(tmp_path)
    assert pc.sha256_file(zip_path) == digest


def test_the_bundle_name_matches_the_asset_shape_the_app_updates_from(tmp_path):
    """update_checker pins the release asset by prefix+suffix; the Qt-free
    packager cannot import it, so the two spellings are pinned here."""
    from core import update_checker

    zip_path, _ = package(tmp_path)
    assert pkg.ZIP_ASSET_NAME_PREFIX == update_checker.PORTABLE_ZIP_ASSET_PREFIX
    assert zip_path.name.startswith(pkg.ZIP_ASSET_NAME_PREFIX)
    assert zip_path.name.endswith(update_checker.PORTABLE_ZIP_ASSET_SUFFIX)


# --- what the packager must refuse -----------------------------------------------

def _raw_zip(tmp_path, names, manifest_names=None):
    path = tmp_path / "raw.zip"
    manifest = "".join(f"{n}\n" for n in (manifest_names or names))
    with zipfile.ZipFile(path, "w") as zf:
        zf.writestr(pc.MANIFEST_NAME, manifest)
        for name in names:
            if name != pc.MANIFEST_NAME:
                zf.writestr(name, b"x")
    return path


def test_the_bundle_contract_enforces_the_updaters_entry_limit(
        tmp_path, monkeypatch):
    """More entries than the updater accepts must fail at packaging time,
    while an archive exactly at the limit stays valid."""
    names = [pc.PORTABLE_MARKER_FILE, pc.MANIFEST_NAME, "extra.txt"]
    raw = _raw_zip(tmp_path, names)
    monkeypatch.setattr(pc, "MAX_ZIP_ENTRIES", 3)
    pkg._verify_bundle_contract(raw)

    monkeypatch.setattr(pc, "MAX_ZIP_ENTRIES", 2)
    with pytest.raises(pkg.PackagingError, match="entry"):
        pkg._verify_bundle_contract(raw)


def test_the_bundle_contract_refuses_conflicting_normalized_names(tmp_path):
    """Two entries whose NFC forms collide are refused before the manifest
    set comparison can collapse them."""
    names = [pc.PORTABLE_MARKER_FILE, pc.MANIFEST_NAME,
             "assets/caf\u00e9.txt", "assets/cafe\u0301.txt"]
    raw = _raw_zip(tmp_path, names)
    with pytest.raises(pkg.PackagingError, match="conflict"):
        pkg._verify_bundle_contract(raw)


def test_a_marked_app_tree_is_never_packaged(tmp_path):
    """The dist folder is the source the installer packages - a marker inside
    it would resolve an installed build as the portable flavor."""
    dist = make_dist(tmp_path)
    (dist / pc.PORTABLE_MARKER_FILE).touch()
    with pytest.raises(pkg.PackagingError, match="portable.flag"):
        package(tmp_path, dist=dist)


def test_a_lived_in_app_tree_is_never_packaged(tmp_path):
    dist = make_dist(tmp_path)
    (dist / pc.PORTABLE_DATA_DIR_NAME).mkdir()
    (dist / pc.PORTABLE_DATA_DIR_NAME / "settings.json").write_text("{}")
    with pytest.raises(pkg.PackagingError, match="Data"):
        package(tmp_path, dist=dist)


def test_a_missing_app_tree_is_refused(tmp_path):
    with pytest.raises(pkg.PackagingError, match="not found"):
        package(tmp_path, dist=tmp_path / "gone")


# --- what the staged tree itself must be -----------------------------------------

def test_an_app_tree_missing_a_binding_dir_is_refused(tmp_path):
    """The tree's shape is the release's claim: a freeze without the
    PySide6/shiboken6 binding dirs is not the app the installer packages."""
    dist = make_dist(tmp_path)
    shutil.rmtree(dist / "shiboken6")
    with pytest.raises(pkg.PackagingError, match="shiboken6"):
        package(tmp_path, dist=dist)


def test_a_mixed_binding_tree_is_refused(tmp_path):
    """The drift the gate exists for: a mixed-venv freeze froze a second Qt
    binding beside PySide6 - the app boots from such a tree, so only the
    packager can refuse it."""
    dist = make_dist(tmp_path)
    (dist / "PyQt6").mkdir()
    (dist / "greenlet" / "extra").mkdir(parents=True)
    with pytest.raises(pkg.PackagingError, match="PyQt6"):
        package(tmp_path, dist=dist)


def test_an_app_tree_without_the_tray_exe_is_refused(tmp_path):
    dist = make_dist(tmp_path)
    (dist / pc.APP_EXE_NAME).unlink()
    with pytest.raises(pkg.PackagingError, match="ShamsiTray.exe"):
        package(tmp_path, dist=dist)


def test_a_stale_tray_exe_version_refuses_packaging(tmp_path, monkeypatch):
    """The packaging folder is refreshed by hand between freezes - a copy
    from yesterday's freeze must stop the packaging instead of shipping its
    exe under today's bundle name."""
    monkeypatch.setattr(pkg, "_read_back_version", lambda exe: "1.3.9.0")
    dist = make_dist(tmp_path)
    with pytest.raises(pkg.PackagingError, match="1.3.9.0"):
        package(tmp_path, dist=dist)


def test_an_unreadable_tray_exe_version_refuses_packaging(
        tmp_path, monkeypatch):
    monkeypatch.setattr(pkg, "_read_back_version", lambda exe: None)
    dist = make_dist(tmp_path)
    with pytest.raises(pkg.PackagingError, match="unknown"):
        package(tmp_path, dist=dist)


def _fresh_source_tree(tmp_path):
    """A fake repository: the freeze's inputs (src/, run.py, one bundled
    asset) beside the fake dist the gates judge."""
    root = tmp_path
    (root / "src").mkdir()
    (root / "src" / "main.py").write_text("APP = 1\n", encoding="utf-8")
    (root / "run.py").write_text("main()\n", encoding="utf-8")
    (root / "assets" / "data").mkdir(parents=True)
    (root / "assets" / "data" / "holidays.json").write_text("[]",
                                                            encoding="utf-8")
    return root, make_dist(root)


_FROZEN_LAST_WEEK = 1_000_000.0


def test_a_tree_older_than_a_source_change_is_refused(tmp_path):
    """Same-version staleness is invisible to the version stamp: a source
    change after the freeze leaves the staged exe right-versioned, older
    code - the mtime walk is the refusal that catches it."""
    root, dist = _fresh_source_tree(tmp_path)
    os.utime(dist / pc.APP_EXE_NAME,
             (_FROZEN_LAST_WEEK, _FROZEN_LAST_WEEK))

    with pytest.raises(pkg.PackagingError, match="re-freeze"):
        pkg._check_tree_freshness(dist, root=root)


def test_a_fresh_tree_passes_the_freshness_gate(tmp_path):
    root, dist = _fresh_source_tree(tmp_path)
    pkg._check_tree_freshness(dist, root=root)


def test_bytecode_never_counts_as_a_source_change(tmp_path):
    """The suite's __pycache__ lands fresh on every run - it is not a change
    the frozen exe could carry, so it must never read as one."""
    root, dist = _fresh_source_tree(tmp_path)
    pycache = root / "src" / "__pycache__"
    pycache.mkdir()
    (pycache / "main.cpython-312.pyc").write_bytes(b"junk")

    pkg._check_tree_freshness(dist, root=root)


def test_a_stale_bundled_asset_is_refused(tmp_path):
    """The bundled data is a freeze input exactly like src/: yesterday's
    holidays.json under today's bundle name is the same staleness."""
    root, dist = _fresh_source_tree(tmp_path)
    os.utime(dist / pc.APP_EXE_NAME,
             (_FROZEN_LAST_WEEK, _FROZEN_LAST_WEEK))
    os.utime(root / "src" / "main.py", (_FROZEN_LAST_WEEK, _FROZEN_LAST_WEEK))
    os.utime(root / "run.py", (_FROZEN_LAST_WEEK, _FROZEN_LAST_WEEK))
    # holidays.json stays fresh - the one newest input, naming itself.

    with pytest.raises(pkg.PackagingError, match="holidays.json"):
        pkg._check_tree_freshness(dist, root=root)


# --- the packaging folder the packager owns ---------------------------------------

def test_the_refresh_replaces_the_packaging_tree_from_the_freeze(tmp_path):
    source = make_dist(tmp_path)
    target = tmp_path / "output" / "ShamsiTray"
    target.mkdir(parents=True)
    (target / pc.PORTABLE_MARKER_FILE).touch()
    (target / pc.PORTABLE_DATA_DIR_NAME).mkdir()
    (target / "stale.dll").write_bytes(b"old")

    pkg.refresh_packaging_tree(source, target)

    assert (target / pc.APP_EXE_NAME).is_file()
    assert (target / "PySide6" / "QtCore.pyd").is_file()
    assert not (target / pc.PORTABLE_MARKER_FILE).exists()
    assert not (target / pc.PORTABLE_DATA_DIR_NAME).exists()
    assert not (target / "stale.dll").exists()
    # The freeze is the source, never the victim.
    assert (source / pc.APP_EXE_NAME).is_file()


def test_the_refresh_refuses_a_missing_freeze(tmp_path):
    with pytest.raises(pkg.PackagingError, match="freeze the app first"):
        pkg.refresh_packaging_tree(tmp_path / "dist" / "ShamsiTray",
                                   tmp_path / "out")


def test_an_impure_freeze_never_clobbers_the_packaging_tree(tmp_path):
    """The freeze is judged pure BEFORE the old packaging folder is deleted:
    a bad freeze must refuse, not destroy the good tree that was there."""
    source = make_dist(tmp_path)
    (source / pc.PORTABLE_MARKER_FILE).touch()
    target = tmp_path / "output" / "ShamsiTray"
    target.mkdir(parents=True)
    (target / "stale.dll").write_bytes(b"old")

    with pytest.raises(pkg.PackagingError, match="portable.flag"):
        pkg.refresh_packaging_tree(source, target)

    assert (target / "stale.dll").is_file()


def test_a_locked_packaging_tree_refuses_the_refresh(tmp_path, monkeypatch):
    source = make_dist(tmp_path)
    target = tmp_path / "output" / "ShamsiTray"
    target.mkdir(parents=True)

    def locked(path, *args, **kwargs):
        raise PermissionError(5, "locked by a running copy")

    monkeypatch.setattr(pkg.shutil, "rmtree", locked)

    with pytest.raises(pkg.PackagingError, match="running"):
        pkg.refresh_packaging_tree(source, target)


def test_a_freeze_that_is_the_packaging_folder_is_left_alone(tmp_path):
    """The GUI's own output can already BE the packaging folder; wiping it to
    copy it onto itself would destroy the only tree both flavors need."""
    target = tmp_path / "output" / "ShamsiTray"
    target.mkdir(parents=True)
    (target / pc.APP_EXE_NAME).write_bytes(b"app-exe")
    (target / "keep.dll").write_bytes(b"keep")

    pkg.refresh_packaging_tree(target, target)

    assert (target / pc.APP_EXE_NAME).is_file()
    assert (target / "keep.dll").is_file()


def test_an_alias_of_the_packaging_folder_is_left_alone(tmp_path):
    """A junction/symlink spelling of the same folder must not wipe the
    tree it points at while copying it onto itself."""
    target = tmp_path / "output" / "ShamsiTray"
    target.mkdir(parents=True)
    (target / pc.APP_EXE_NAME).write_bytes(b"app-exe")
    (target / "keep.dll").write_bytes(b"keep")
    alias = tmp_path / "alias"
    try:
        os.symlink(target, alias, target_is_directory=True)
    except OSError as exc:                       # pragma: no cover - no privilege
        pytest.skip(f"cannot create an alias directory: {exc}")

    assert pkg._same_path(alias, target)
    pkg.refresh_packaging_tree(alias, target)
    assert (target / pc.APP_EXE_NAME).is_file()
    assert (target / "keep.dll").is_file()


def test_a_freeze_inside_the_packaging_folder_refuses_before_deleting(tmp_path):
    """--freeze naming a folder under output\\ShamsiTray must never delete
    that folder before reading the freeze it contains."""
    target = tmp_path / "output" / "ShamsiTray"
    source = target / "inner"
    (source / "PySide6").mkdir(parents=True)
    (source / pc.APP_EXE_NAME).write_bytes(b"app-exe")
    (target / "keep.dll").write_bytes(b"keep")

    with pytest.raises(pkg.PackagingError, match="overlap"):
        pkg.refresh_packaging_tree(source, target)

    assert (source / pc.APP_EXE_NAME).is_file()
    assert (target / "keep.dll").is_file()


def test_a_packaging_folder_inside_the_freeze_refuses_before_deleting(tmp_path):
    """The reverse nesting is just as destructive: the refresh would copy a
    folder into itself."""
    source = make_dist(tmp_path)
    target = source / "packaging"
    target.mkdir()
    (target / "keep.dll").write_bytes(b"keep")

    with pytest.raises(pkg.PackagingError, match="overlap"):
        pkg.refresh_packaging_tree(source, target)

    assert (source / pc.APP_EXE_NAME).is_file()
    assert (target / "keep.dll").is_file()


# --- the freeze is found, not hand-placed -----------------------------------------

def test_the_freeze_is_found_where_the_gui_wrote_it(tmp_path):
    """A GUI freeze writes its output next to wherever it was started, so
    the documented dist/<stem> is not the only place a real tree lands. No
    candidate carries the tray exe except the GUI's output folder here."""
    source = tmp_path / "dist" / "ShamsiTray"        # absent: CLI never ran
    gui_output = tmp_path / "output" / "ShamsiTray"
    (gui_output / "PySide6").mkdir(parents=True)
    (gui_output / pc.APP_EXE_NAME).write_bytes(b"app-exe")

    assert pkg.resolve_freeze_tree(source=source) == gui_output


def test_the_current_output_freeze_outranks_a_stale_dist_tree(tmp_path):
    """freeze_app.py writes output/ShamsiTray directly; an old dist copy
    left behind must not be selected and copied over the fresh freeze."""
    legacy = tmp_path / "dist" / "ShamsiTray"
    (legacy / "PySide6").mkdir(parents=True)
    (legacy / pc.APP_EXE_NAME).write_bytes(b"old-app")
    current = tmp_path / "output" / "ShamsiTray"
    (current / "PySide6").mkdir(parents=True)
    (current / pc.APP_EXE_NAME).write_bytes(b"new-app")

    assert pkg.freeze_candidates(legacy)[:2] == (current, legacy)
    assert pkg.resolve_freeze_tree(source=legacy) == current


def test_a_workpath_is_never_mistaken_for_a_freeze(tmp_path):
    """PyInstaller's analysis folder shares the tree's name; only a folder
    carrying the tray exe is a freeze."""
    source = tmp_path / "dist" / "ShamsiTray"
    (tmp_path / "build" / "ShamsiTray" / "localpycs").mkdir(parents=True)
    found = tmp_path / "output" / "ShamsiTray"
    found.mkdir(parents=True)
    (found / pc.APP_EXE_NAME).write_bytes(b"app-exe")

    assert pkg.resolve_freeze_tree(source=source) == found


def test_no_freeze_anywhere_names_every_place_it_looked(tmp_path):
    source = tmp_path / "dist" / "ShamsiTray"

    with pytest.raises(pkg.PackagingError) as refused:
        pkg.resolve_freeze_tree(source=source)

    message = str(refused.value)
    assert "freeze the app first" in message
    # Each candidate is spelled out, so the user can see where a tree of
    # their own would have been picked up - and --freeze is named as the way
    # out for a tree somewhere else.
    for candidate in pkg.freeze_candidates(source):
        assert str(candidate) in message
    assert "--freeze" in message


def test_an_explicit_freeze_wins_over_the_discovery(tmp_path):
    named = tmp_path / "somewhere" / "ShamsiTray"
    (named / "PySide6").mkdir(parents=True)
    (named / pc.APP_EXE_NAME).write_bytes(b"app-exe")
    target = tmp_path / "output" / "ShamsiTray"
    target.mkdir(parents=True)

    assert pkg.sync_packaging_tree(target, freeze=named) == named

    assert (target / pc.APP_EXE_NAME).is_file()


def test_the_sync_refreshes_the_default_folder_from_the_discovered_freeze(
        tmp_path, monkeypatch):
    source = make_dist(tmp_path)
    target = tmp_path / "output" / "ShamsiTray"
    target.mkdir(parents=True)
    (target / "stale.dll").write_bytes(b"old")
    monkeypatch.setattr(pkg, "DEFAULT_PACKAGING_DIR", target)
    monkeypatch.setattr(pkg, "FROZEN_APP_TREE", source)

    assert pkg.sync_packaging_tree(target) == source

    assert (target / pc.APP_EXE_NAME).is_file()
    assert not (target / "stale.dll").exists()


def test_the_sync_skips_a_non_default_folder_and_the_refresh_switch(
        tmp_path, monkeypatch):
    source = make_dist(tmp_path)
    target = tmp_path / "elsewhere" / "ShamsiTray"
    target.mkdir(parents=True)
    monkeypatch.setattr(pkg, "DEFAULT_PACKAGING_DIR",
                        tmp_path / "output" / "ShamsiTray")
    monkeypatch.setattr(pkg, "FROZEN_APP_TREE", source)

    # An explicit --dist is used as it is, and --no-refresh means the same.
    assert pkg.sync_packaging_tree(target) is None
    assert pkg.sync_packaging_tree(
        tmp_path / "output" / "ShamsiTray", refresh=False) is None
    assert not (target / pc.APP_EXE_NAME).exists()


def test_the_portable_release_needs_no_dist_folder(tmp_path, monkeypatch,
                                                   capsys):
    """The end-to-end shape of the fix: a freeze sitting exactly where the
    GUI wrote it (the packaging folder) packages with no dist/ folder, no
    copy, and no --freeze."""
    monkeypatch.setattr(pkg, "FROZEN_APP_TREE", tmp_path / "dist" / "ShamsiTray")
    packaging = tmp_path / "output" / "ShamsiTray"
    monkeypatch.setattr(pkg, "DEFAULT_PACKAGING_DIR", packaging)
    gui_freeze = make_dist(tmp_path)                 # = dist/ShamsiTray
    shutil.move(str(gui_freeze), str(packaging))
    shutil.rmtree(tmp_path / "dist")

    assert pkg.resolve_freeze_tree() == packaging
    assert pkg.sync_packaging_tree(packaging) == packaging

    zip_path, digest = pkg.package_portable(
        packaging, make_updater(tmp_path), tmp_path / "out", ZIP_VERSION)
    with zipfile.ZipFile(zip_path) as zf:
        assert pc.MANIFEST_NAME in zf.namelist()
        assert pc.PORTABLE_MARKER_FILE in zf.namelist()
    assert digest == pc.sha256_file(zip_path)
    assert not (packaging / pc.PORTABLE_MARKER_FILE).exists()


# --- the one gate, both flows -------------------------------------------------------

def test_the_gate_runs_purity_before_the_shape_gates(tmp_path):
    """One gate, fixed order: the purity verdict wins over the tree-shape
    verdicts so the message never buries which rule fired."""
    dist = make_dist(tmp_path)
    (dist / pc.PORTABLE_MARKER_FILE).touch()
    shutil.rmtree(dist / "shiboken6")

    with pytest.raises(pkg.PackagingError, match="portable.flag"):
        pkg.gate_app_tree(dist, ZIP_VERSION)


def test_the_installer_wrapper_refreshes_and_gates(tmp_path, monkeypatch,
                                                   capsys):
    """The installer flow runs the SAME refresh + gates as the portable one:
    a hotfix that skips the portable step still cannot build from whatever
    the packaging folder happens to hold."""
    source = make_dist(tmp_path)
    target = tmp_path / "output" / "ShamsiTray"
    target.mkdir(parents=True)
    (target / "stale.dll").write_bytes(b"old")
    monkeypatch.setattr(pkg, "FROZEN_APP_TREE", source)
    monkeypatch.setattr(pkg, "DEFAULT_PACKAGING_DIR", target)
    monkeypatch.setattr(bi.check_versions, "check_versions", lambda: 0)
    monkeypatch.setattr(bi.check_versions, "app_version", lambda: ZIP_VERSION)

    assert bi.main(["--check-only"]) == 0

    assert (target / pc.APP_EXE_NAME).is_file()
    assert not (target / "stale.dll").exists()
    assert "passed every gate" in capsys.readouterr().out


def test_the_installer_wrapper_refuses_a_missing_freeze(
        tmp_path, monkeypatch, capsys):
    monkeypatch.setattr(pkg, "FROZEN_APP_TREE", tmp_path / "dist" / "gone")
    monkeypatch.setattr(pkg, "DEFAULT_PACKAGING_DIR", tmp_path / "out")
    monkeypatch.setattr(bi.check_versions, "check_versions", lambda: 0)
    monkeypatch.setattr(bi.check_versions, "app_version", lambda: ZIP_VERSION)

    assert bi.main(["--check-only"]) == 1
    assert "freeze the app first" in capsys.readouterr().err


def test_find_iscc_returns_none_without_an_install(tmp_path, monkeypatch):
    monkeypatch.delenv("ProgramFiles(x86)", raising=False)
    monkeypatch.delenv("ProgramFiles", raising=False)
    monkeypatch.setattr(bi.shutil, "which", lambda name: None)

    assert bi.find_iscc() is None


def test_find_iscc_searches_the_inno_setup_6_and_7_dirs(tmp_path, monkeypatch):
    """The bare search covers both compiler generations: an Inno Setup
    7-only machine finds its ISCC without --iscc, and a machine with both
    keeps finding 6 first (its pre-7 choice)."""
    monkeypatch.setenv("ProgramFiles(x86)", str(tmp_path / "x86"))
    monkeypatch.setenv("ProgramFiles", str(tmp_path / "pf"))
    monkeypatch.setattr(bi.shutil, "which", lambda name: None)

    seven_dir = tmp_path / "pf" / "Inno Setup 7"
    seven_dir.mkdir(parents=True)
    seven = seven_dir / "ISCC.exe"
    seven.write_bytes(b"stub")
    assert bi.find_iscc() == seven

    six_dir = tmp_path / "x86" / "Inno Setup 6"
    six_dir.mkdir(parents=True)
    six = six_dir / "ISCC.exe"
    six.write_bytes(b"stub")
    assert bi.find_iscc() == six


def test_the_installer_wrapper_accepts_an_explicit_iscc_path(
        tmp_path, monkeypatch, capsys):
    """An ISCC outside the standard locations is reachable by path: the
    explicit --iscc wins over the search, and a bogus path refuses instead
    of silently searching."""
    fake_iscc = tmp_path / "custom" / "ISCC.exe"
    fake_iscc.parent.mkdir()
    fake_iscc.write_bytes(b"stub")
    source = make_dist(tmp_path)
    target = tmp_path / "output" / "ShamsiTray"
    monkeypatch.setattr(pkg, "FROZEN_APP_TREE", source)
    monkeypatch.setattr(pkg, "DEFAULT_PACKAGING_DIR", target)
    monkeypatch.setattr(bi.check_versions, "check_versions", lambda: 0)
    monkeypatch.setattr(bi.check_versions, "app_version", lambda: ZIP_VERSION)
    monkeypatch.setattr(bi, "find_iscc",
                        lambda: None)     # the search finds nothing
    invoked = {}

    def fake_run(cmd, **kwargs):
        invoked["cmd"] = cmd
        return pkg.build_progress.CommandResult(returncode=0, tail="")

    monkeypatch.setattr(bi.build_progress, "run_streaming", fake_run)
    stamped = {}
    monkeypatch.setattr(
        bi.setup_icon, "stamp_setup_icon",
        lambda path, *a, **k: stamped.update(path=path) or
        bi.setup_icon.StampedSetup(images=7, size=1234))

    assert bi.main(["--iscc", str(fake_iscc)]) == 0
    assert invoked["cmd"][0] == str(fake_iscc)
    # The stamp's subject is the file ISCC was told to write: OutputDir +
    # OutputBaseFilename in build/SetupScript.iss.
    assert stamped["path"] == bi.ROOT / "output" / f"ShamsiTraySetup-{ZIP_VERSION}.exe"

    assert bi.main(["--iscc", str(tmp_path / "missing.exe")]) == 1
    assert "does not name a file" in capsys.readouterr().err


def test_the_installer_wrapper_refuses_to_compile_a_custom_dist(
        tmp_path, monkeypatch, capsys):
    """SetupScript.iss sources the fixed packaging folder: compiling it after
    gating a custom --dist would package an ungated tree, so the wrapper
    refuses instead of silently shipping output/ShamsiTray."""
    fake_iscc = tmp_path / "ISCC.exe"
    fake_iscc.write_bytes(b"stub")
    custom = make_dist(tmp_path)
    default = tmp_path / "output" / "ShamsiTray"
    default.mkdir(parents=True)
    (default / "stale.dll").write_bytes(b"old")
    monkeypatch.setattr(pkg, "DEFAULT_PACKAGING_DIR", default)
    monkeypatch.setattr(bi.check_versions, "check_versions", lambda: 0)
    monkeypatch.setattr(bi.check_versions, "app_version", lambda: ZIP_VERSION)
    monkeypatch.setattr(bi, "find_iscc", lambda: None)

    def no_compile(*args, **kwargs):
        pytest.fail("ISCC must not run for a custom --dist")

    monkeypatch.setattr(bi.build_progress, "run_streaming", no_compile)

    assert bi.main(["--dist", str(custom), "--no-refresh",
                    "--iscc", str(fake_iscc)]) == 1
    err = capsys.readouterr().err
    assert "SetupScript.iss" in err
    assert "--dist" in err
    assert bi.main(["--dist", str(custom), "--no-refresh",
                    "--check-only"]) == 0


def test_the_installer_wrapper_refuses_a_setup_it_cannot_stamp(
        tmp_path, monkeypatch, capsys):
    """The icon stamp is part of the build, not an extra: a Setup layout it does
    not recognise must stop the release rather than ship an installer whose
    payload it has just re-pointed by guesswork."""
    fake_iscc = tmp_path / "ISCC.exe"
    fake_iscc.write_bytes(b"stub")
    source = make_dist(tmp_path)
    monkeypatch.setattr(pkg, "FROZEN_APP_TREE", source)
    monkeypatch.setattr(pkg, "DEFAULT_PACKAGING_DIR",
                        tmp_path / "output" / "ShamsiTray")
    monkeypatch.setattr(bi.check_versions, "check_versions", lambda: 0)
    monkeypatch.setattr(bi.check_versions, "app_version", lambda: ZIP_VERSION)
    monkeypatch.setattr(bi.build_progress, "run_streaming",
                        lambda *a, **k: pkg.build_progress.CommandResult(
                            returncode=0, tail=""))

    def refuse(path, *args, **kwargs):
        raise bi.setup_icon.SetupIconError(f"{path.name}: not an Inno Setup build")

    monkeypatch.setattr(bi.setup_icon, "stamp_setup_icon", refuse)

    assert bi.main(["--iscc", str(fake_iscc)]) == 1
    assert "the setup icon was not applied" in capsys.readouterr().err


def test_the_installer_asset_name_is_what_the_update_checker_matches():
    """The installer's output file is the release asset an installed copy
    updates through: the .iss OutputBaseFilename must be macro-driven off
    the version define and compose to the update checker's own asset
    shape - and the checker's matcher must resolve that name in a release
    payload."""
    iss_text = (Path(__file__).resolve().parent.parent / "build"
                / "SetupScript.iss").read_text(encoding="utf-8")
    version = re.search(r'#define MyAppVersion\s+"([^"]+)"', iss_text)
    output_base = re.search(r"^OutputBaseFilename=(.+)$", iss_text,
                            re.MULTILINE)
    assert version and output_base
    version = version.group(1)
    raw_name = output_base.group(1).strip()
    # Macro-driven, so the base name can never drift from the version define
    # (check_versions ties that define to config.py); Inno's OutputBaseFilename
    # is the base WITHOUT extension - Inno appends .exe itself.
    assert raw_name == f"{INSTALLER_ASSET_PREFIX}-{{#MyAppVersion}}"
    asset_name = (raw_name.replace("{#MyAppVersion}", version)
                  + INSTALLER_ASSET_SUFFIX)
    assert asset_name == (f"{INSTALLER_ASSET_PREFIX}-{version}"
                          f"{INSTALLER_ASSET_SUFFIX}")

    found = _find_update_asset(
        {"tag_name": f"v{version}", "assets": [{"name": asset_name}]},
        INSTALLER_ASSET_PREFIX, INSTALLER_ASSET_SUFFIX)
    assert found is not None and found["name"] == asset_name


def test_the_uninstaller_marks_retained_data_using_the_config_filename():
    """A retained store after uninstall must make the next install's first
    boot a fresh baseline: SetupScript.iss writes the marker only in the
    keep-settings branch, under the filename Config consumes."""
    iss_text = (Path(__file__).resolve().parent.parent / "build"
                / "SetupScript.iss").read_text(encoding="utf-8")
    assert f"\\{APP_CONFIG.UNINSTALLED_MARKER_NAME}" in iss_text
    keep_branch = iss_text.split("  // Check if user wants to remove settings and data", 1)[1]
    keep_branch = keep_branch.split("  // Clean up the installation directory", 1)[0]
    assert "else" in keep_branch and "SaveStringToFile" in keep_branch
    assert "ShouldRemoveSettings()" in keep_branch


def test_the_start_menu_holds_only_the_app_shortcut():
    """The Start Menu carries one app shortcut directly in Programs: no
    ShamsiTray folder to open first, and no uninstaller entry - Apps &
    Features owns removal. An upgrade removes the legacy folder's two old
    shortcuts before laying out the current install."""
    root = Path(__file__).resolve().parent.parent
    iss_text = (root / "build" / "SetupScript.iss").read_text(encoding="utf-8")
    assert "DefaultGroupName" not in iss_text
    assert "AllowNoIcons" not in iss_text
    assert 'Name: "{autoprograms}\\{#MyAppName}"' in iss_text
    assert 'Name: "{autodesktop}\\{#MyAppName}"' in iss_text
    assert "{uninstallexe}" not in iss_text

    # The only {group} uses are the two named stale shortcuts and the
    # empty-folder cleanup inside [InstallDelete]; no other section may
    # place or remove user-chosen Start Menu content.
    lines = iss_text.splitlines()
    section = None
    group_uses = []
    for line in lines:
        stripped = line.strip()
        if stripped.startswith("[") and stripped.endswith("]"):
            section = stripped
        elif "{group}" in line:
            group_uses.append((section, stripped))
    assert group_uses == [
        ("[InstallDelete]",
         'Type: files; Name: "{group}\\{#MyAppName}.lnk"'),
        ("[InstallDelete]",
         'Type: files; Name: "{group}\\Uninstall {#MyAppName}.lnk"'),
        ("[InstallDelete]", 'Type: dirifempty; Name: "{group}"'),
    ]


# --- the zip through the updater's machinery --------------------------------------

def test_the_packaged_bundle_passes_the_updaters_full_swap(
        tmp_path, monkeypatch):
    """The round trip: a real fake install stages the PACKAGED zip + its
    digest as a pending update, and the updater runs its whole
    verify/stage/swap/postcondition/launch round on it. The bundle's own
    contents are read first: the payload stays because another portable copy
    can share the same downloaded zip under the temp dir."""
    from test_portable_updater import Harness

    zip_path, digest = package(tmp_path)
    with zipfile.ZipFile(zip_path) as zf:
        expected = {name: zf.read(name) for name in zf.namelist()
                    if not name.endswith("/") and not pc.zip_entry_is_swap_owned(name)}

    harness = Harness(tmp_path, monkeypatch)
    harness.record["zip_path"] = str(zip_path)
    harness.record["zip_sha256"] = digest
    harness.write_record()

    assert harness.run() == um.UPDATED_EXIT
    assert harness.boxes == []
    for name, payload in expected.items():
        assert (harness.app_dir / name).read_bytes() == payload
    # The staged tree's manifest judged the swap; the live tree keeps it.
    assert (harness.app_dir / pc.MANIFEST_NAME).is_file()
    # The payload stays for any other copy sharing the temp-dir download.
    assert zip_path.is_file()


def test_a_manifest_that_skips_itself_is_refused_by_the_reader(
        tmp_path, monkeypatch):
    """The drift these round-trips exist for: a writer that walks before the
    manifest file exists lists every bundle file but itself. With the marker
    carried too, ONLY the missing self-line separates the two sides - and the
    updater must refuse."""
    from test_portable_updater import Harness, _manifest_text

    harness = Harness(tmp_path, monkeypatch)
    contents = {
        pc.APP_EXE_NAME: b"new-exe",
        "PySide6/QtCore.pyd": b"qt-new",
        pc.PORTABLE_MARKER_FILE: b"",
    }
    contents[pc.MANIFEST_NAME] = _manifest_text(sorted(contents)).encode(
        "utf-8")
    harness.replace_zip(contents)

    assert harness.run() == um.REFUSED_EXIT
    assert "manifest" in harness.box_text().lower()


# --- the 4-way version gate --------------------------------------------------------

def _gate_tree(tmp, app="1.4.0", iss="1.4.0", details="1.4.0.0",
               updater="1.4.0.0", details_tuple=None, updater_tuple=None):
    (tmp / "src").mkdir(parents=True)
    (tmp / "build").mkdir()
    (tmp / "src" / "config.py").write_text(f'APP_VERSION = "{app}"\n')
    (tmp / "build" / "SetupScript.iss").write_text(
        f'#define MyAppVersion   "{iss}"\n')

    def resource(version, tuple_version=None):
        tuple_version = tuple_version or version
        return (f"VSVersionInfo(\n  ffi=FixedFileInfo(\n"
                f"    filevers=({', '.join(tuple_version.split('.'))}),\n"
                f"    prodvers=({', '.join(tuple_version.split('.'))})),\n"
                f"  kids=[StringFileInfo([StringTable("
                f"'040904B0', [\n"
                f"StringStruct('FileVersion', '{version}'),\n"
                f"StringStruct('ProductVersion', '{version}'),\n])])])\n")

    (tmp / "build" / "details.txt").write_text(
        resource(details, details_tuple))
    (tmp / "build" / "updater_details.txt").write_text(
        resource(updater, updater_tuple))
    return tmp


def test_the_gate_accepts_a_fully_agreeing_tree(tmp_path, monkeypatch):
    monkeypatch.setattr(check_versions, "ROOT", _gate_tree(tmp_path))
    assert check_versions.check_versions() == 0


def test_the_gate_fails_a_bumped_string_over_a_stale_binary_tuple(
        tmp_path, monkeypatch, capsys):
    """The shape seen in a real rehearsal: the bump rewrote the version
    STRINGS and left ``filevers``/``prodvers`` behind. PyInstaller stamps the
    tuple, so the exe landed at the old version and the packaging refused
    after a full build - the gate that runs first must refuse instead."""
    monkeypatch.setattr(
        check_versions, "ROOT",
        _gate_tree(tmp_path, details="1.4.0.0", details_tuple="1.3.9.0"))

    assert check_versions.check_versions() == 1
    out = capsys.readouterr().out
    assert "filevers" in out
    assert "prodvers" in out
    assert "1.3.9.0" in out


def test_the_gate_fails_a_stale_updater_resource_loudly(tmp_path, monkeypatch,
                                                       capsys):
    """The drift the 4-way gate exists for: the app bumped, the updater's
    version resource did not - a release must stop and say where."""
    monkeypatch.setattr(
        check_versions, "ROOT",
        _gate_tree(tmp_path, updater="1.3.9.0"))

    assert check_versions.check_versions() == 1
    out = capsys.readouterr().out
    assert "updater_details.txt" in out
    assert "1.3.9.0" in out


def test_the_gate_fails_a_missing_updater_file(tmp_path, monkeypatch, capsys):
    repo = _gate_tree(tmp_path)
    (repo / "build" / "updater_details.txt").unlink()
    monkeypatch.setattr(check_versions, "ROOT", repo)

    assert check_versions.check_versions() == 1
    out = capsys.readouterr().out
    assert "updater_details.txt" in out
    assert "FileVersion StringStruct not found" not in out


def test_the_gate_rejects_an_empty_resource_file(tmp_path, monkeypatch,
                                                 capsys):
    """An existing empty details file is not a missing-file case: its
    missing declarations must fail the gate instead of being skipped."""
    repo = _gate_tree(tmp_path)
    (repo / "build" / "updater_details.txt").write_text("", encoding="utf-8")
    monkeypatch.setattr(check_versions, "ROOT", repo)

    assert check_versions.check_versions() == 1
    out = capsys.readouterr().out
    assert "updater_details.txt: filevers FixedFileInfo not found" in out
    assert "updater_details.txt: FileVersion StringStruct not found" in out


def test_the_gate_rejects_a_stale_fixed_file_info_tuple(tmp_path, monkeypatch,
                                                         capsys):
    """The string pair alone is not enough: a stale filevers/prodvers tuple
    stamps the wrong binary version onto the exe."""
    repo = _gate_tree(tmp_path)
    resource = (
        "VSVersionInfo(\n  ffi=FixedFileInfo(\n"
        "    filevers=(1, 3, 9, 0),\n"
        "    prodvers=(1, 3, 9, 0)),\n"
        "  kids=[StringFileInfo([StringTable('040904B0', [\n"
        "StringStruct('FileVersion', '1.4.0.0'),\n"
        "StringStruct('ProductVersion', '1.4.0.0'),\n])])])\n")
    (repo / "build" / "updater_details.txt").write_text(resource,
                                                        encoding="utf-8")
    monkeypatch.setattr(check_versions, "ROOT", repo)

    assert check_versions.check_versions() == 1
    out = capsys.readouterr().out
    assert "updater_details.txt: filevers '1.3.9.0' != '1.4.0.0'" in out
    assert "updater_details.txt: prodvers '1.3.9.0' != '1.4.0.0'" in out


def test_app_version_parses_the_source_of_truth(tmp_path, monkeypatch):
    monkeypatch.setattr(check_versions, "ROOT", _gate_tree(tmp_path,
                                                          app="2.0.1"))
    assert check_versions.app_version() == "2.0.1"
