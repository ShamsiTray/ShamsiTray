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
import sys
import unicodedata
import zipfile
from pathlib import Path, PurePosixPath

import pytest

import portable_common as pc
import updater_main as um

sys.path.insert(0, str(Path(__file__).resolve().parent.parent / "build"))
import package_portable as pkg  # noqa: E402
import check_versions  # noqa: E402

ZIP_VERSION = "2.0.0"


def make_dist(tmp_path):
    """A minimal PyInstaller one-folder tree, Persian names included - the
    NFC pin only bites when the walk carries more than ASCII."""
    dist = tmp_path / "dist" / "ShamsiTray"
    (dist / "PySide6" / "plugins").mkdir(parents=True)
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


# --- the zip through the updater's machinery --------------------------------------

def test_the_packaged_bundle_passes_the_updaters_full_swap(
        tmp_path, monkeypatch):
    """The round trip: a real fake install stages the PACKAGED zip + its
    digest as a pending update, and the updater runs its whole
    verify/stage/swap/postcondition/launch round on it."""
    from test_portable_updater import Harness

    zip_path, digest = package(tmp_path)
    harness = Harness(tmp_path, monkeypatch)
    harness.record["zip_path"] = str(zip_path)
    harness.record["zip_sha256"] = digest
    harness.write_record()

    assert harness.run() == um.UPDATED_EXIT
    assert harness.boxes == []
    with zipfile.ZipFile(zip_path) as zf:
        for name in zf.namelist():
            if name.endswith("/") or pc.zip_entry_is_swap_owned(name):
                continue
            assert (harness.app_dir / name).read_bytes() == zf.read(name)
    # The staged tree's manifest judged the swap; the live tree keeps it.
    assert (harness.app_dir / pc.MANIFEST_NAME).is_file()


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
               updater="1.4.0.0"):
    (tmp / "src").mkdir(parents=True)
    (tmp / "build").mkdir()
    (tmp / "src" / "config.py").write_text(f'APP_VERSION = "{app}"\n')
    (tmp / "build" / "SetupScript.iss").write_text(
        f'#define MyAppVersion   "{iss}"\n')

    def resource(version):
        return (f"VSVersionInfo(\n  kids=[StringFileInfo([StringTable("
                f"'040904B0', [\n"
                f"StringStruct('FileVersion', '{version}'),\n"
                f"StringStruct('ProductVersion', '{version}'),\n])])])\n")

    (tmp / "build" / "details.txt").write_text(resource(details))
    (tmp / "build" / "updater_details.txt").write_text(resource(updater))
    return tmp


def test_the_gate_accepts_a_fully_agreeing_tree(tmp_path, monkeypatch):
    monkeypatch.setattr(check_versions, "ROOT", _gate_tree(tmp_path))
    assert check_versions.check_versions() == 0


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
    assert "updater_details.txt" in capsys.readouterr().out


def test_app_version_parses_the_source_of_truth(tmp_path, monkeypatch):
    monkeypatch.setattr(check_versions, "ROOT", _gate_tree(tmp_path,
                                                          app="2.0.1"))
    assert check_versions.app_version() == "2.0.1"
