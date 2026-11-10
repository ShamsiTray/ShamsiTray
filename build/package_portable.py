"""The portable release packager: the self-updater exe + the bundle zip.

One release step:

    python build/package_portable.py

Steps: the 4-way version gate, PyInstaller builds the Qt-free updater
(onefile, its own version resource from build/updater_details.txt), the built
exe must read back the configured file version, then it must pass its own
``--self-check`` (no leaked Qt module may ever reach a bundle), and finally
the app tree is packaged into ShamsiTrayPortable-<version>.zip.

Zip layout - pinned to what the updater's extractor joins onto its staging
folder (src/updater_main.py::_stage_new_tree):

- entries are paths relative to the tree root, no top-level folder;
- forward slashes, NFC names, every name re-validated here with the same
  portable_common rules the updater applies on extraction;
- no ``Data/`` entries: the user's store is the old tree's; the marker MAY
  ride the zip top-level, because extraction is swap-owned and skips it -
  its zip copy serves the manual-install case, the swap copies the old
  tree's file.

The marker is created ONLY in a staging copy of the app tree - never in the
tree itself, which is the folder the Inno installer packages (an installed
copy containing portable.flag would resolve as the portable flavor; the
installer script refuses such a folder at compile time too). The manifest is
written as the packaging's LAST act so its own walk lists the manifest file
(self-listing), and the finished zip is re-opened and judged exactly as the
updater will judge it: manifest-set equality, marker present, no Data.
"""
import argparse
import os
import shutil
import stat
import subprocess
import sys
import tempfile
import unicodedata
import zipfile
from pathlib import Path, PurePosixPath
from typing import Optional, Sequence, Tuple

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT / "src"))

import portable_common as pc  # noqa: E402
import check_versions  # noqa: E402

# Mirror of update_checker's portable asset shape. That module is Qt-bound;
# this script (and the updater) must stay Qt-free, so the name lives here
# too - tests pin the two spellings to each other.
ZIP_ASSET_NAME_PREFIX = "ShamsiTrayPortable"

UPDATER_EXE_NAME = pc.UPDATER_EXE_NAME


class PackagingError(Exception):
    """A release-blocking packaging verdict; main() prints it and exits."""


def _check_dist_purity(dist: Path) -> None:
    """The tree the installer packages must never carry the portable story."""
    if (dist / pc.PORTABLE_MARKER_FILE).is_file():
        raise PackagingError(
            f"{pc.PORTABLE_MARKER_FILE} sits in the app tree ({dist}) - an "
            "installed build would resolve as the portable flavor. The "
            "packager stages its marker copy, it must never write it here.")
    if (dist / pc.PORTABLE_DATA_DIR_NAME).exists():
        raise PackagingError(
            f"{dist / pc.PORTABLE_DATA_DIR_NAME} exists inside the app tree "
            "- a user store never rides a release bundle; repackage from a "
            "clean tree (the update swap moves the user's Data by rename).")


def _write_manifest(staging: Path) -> None:
    """The self-listing allowlist: touch first, then write, then read-only.

    The walk must see the manifest file itself (idempotent contract,
    portable_common.bundle_manifest_text); the read-only bit survives into
    the zip entry and is why the updater's rmtree forces read-only files.
    """
    manifest_path = staging / pc.MANIFEST_NAME
    manifest_path.touch()
    manifest_path.write_text(pc.bundle_manifest_text(staging), encoding="utf-8")
    os.chmod(manifest_path, stat.S_IREAD)


def _zip_tree(staging: Path, zip_path: Path) -> Tuple[Path, str]:
    """The staging tree -> one zip; every entry re-validated packaging-side.

    Returns the zip path and its sha256 digest - the digest a release note
    carries is computed with the same sha256_file the updater re-verifies
    against the record, so no second digester can drift.
    """
    entries = []
    for dirpath, _dirnames, filenames in os.walk(staging):
        for name in filenames:
            path = Path(dirpath) / name
            relative = unicodedata.normalize(
                "NFC", path.relative_to(staging).as_posix())
            try:
                pc.validate_zip_entry_name(relative, root=staging)
            except pc.ZipEntryError as e:
                raise PackagingError(f"the bundle cannot carry {relative!r}: {e}")
            if PurePosixPath(pc.nfc_key(relative)).parts[0] \
                    == pc.PORTABLE_DATA_DIR_NAME:
                raise PackagingError(
                    f"{relative} must never ride a bundle (the user's Data "
                    "is the old tree's)")
            entries.append((relative, path))
    entries.sort(key=lambda rel_path: rel_path[0])

    with zipfile.ZipFile(zip_path, "w", zipfile.ZIP_DEFLATED) as zf:
        for relative, path in entries:
            zf.write(path, arcname=relative)

    _verify_bundle_contract(zip_path)
    return zip_path, pc.sha256_file(zip_path)


def _verify_bundle_contract(zip_path: Path) -> None:
    """Reopen the finished zip and judge it exactly as the updater will.

    Manifest-set equality with the full name list is the self-listing
    contract enforced at packaging time - the writer checking itself against
    the reader's rules before a release ever carries it.
    """
    try:
        with zipfile.ZipFile(zip_path) as zf:
            names = [n for n in zf.namelist() if not n.endswith("/")]
            manifest = pc.parse_manifest(
                zf.read(pc.MANIFEST_NAME).decode("utf-8"))
    except (OSError, zipfile.BadZipFile, UnicodeDecodeError,
            pc.ManifestError) as e:
        raise PackagingError(f"the finished bundle does not open ({e})")

    if pc.PORTABLE_MARKER_FILE not in names:
        raise PackagingError(
            f"the bundle misses {pc.PORTABLE_MARKER_FILE} - a manual "
            "installation would not resolve as portable")
    data_entries = [n for n in names
                    if PurePosixPath(pc.nfc_key(n)).parts[0]
                    == pc.PORTABLE_DATA_DIR_NAME]
    if data_entries:
        raise PackagingError(f"the bundle must never carry {data_entries}")

    name_keys = {pc.nfc_key(n) for n in names}
    manifest_keys = {pc.nfc_key(entry) for entry in manifest}
    if name_keys != manifest_keys:
        missing = sorted(manifest_keys - name_keys)
        extra = sorted(name_keys - manifest_keys)
        raise PackagingError(
            "the bundle manifest and its entries disagree - "
            f"manifest-listed but absent: {missing or 'none'}; "
            f"present but unlisted: {extra or 'none'}")


def package_portable(dist: Path, updater_exe: Path, out_dir: Path,
                     version: str) -> Tuple[Path, str]:
    """Package the portable bundle; returns (zip_path, sha256_hex).

    The whole portable story from the app's eyes: `dist` is the clean
    PyInstaller one-folder tree (no marker, no Data), `updater_exe` the
    freshly built + self-checked ShamsiTrayUpdater.exe. The staging copy in
    a scratch folder receives the marker and the updater, then the
    manifest, then the zip - everything else stays byte-clean in `dist`,
    which the installer flow packages separately.
    """
    dist, updater_exe, out_dir = (Path(dist), Path(updater_exe), Path(out_dir))
    if not dist.is_dir():
        raise PackagingError(f"the app tree to package was not found: {dist}")
    if not updater_exe.is_file():
        raise PackagingError(
            f"the built updater exe is missing: {updater_exe} - build it "
            "with this script or pass --updater-exe")
    _check_dist_purity(dist)

    out_dir.mkdir(parents=True, exist_ok=True)
    zip_path = out_dir / f"{ZIP_ASSET_NAME_PREFIX}-{version}.zip"

    with tempfile.TemporaryDirectory(
            prefix=f"shamsitray-portable-{version}-") as scratch:
        staging = Path(scratch) / "tree"
        shutil.copytree(dist, staging)
        # The marker lives ONLY in this staging copy (never in `dist`).
        (staging / pc.PORTABLE_MARKER_FILE).write_bytes(b"")
        shutil.copy2(updater_exe, staging / UPDATER_EXE_NAME)
        _write_manifest(staging)
        # Scratched via a temp name so a half-built zip can never be
        # mistaken for a finished release artifact if the walk dies.
        partial = zip_path.with_name(zip_path.name + ".partial")
        zip_built, digest = _zip_tree(staging, partial)
        if digest is None:
            raise PackagingError(f"the finished bundle unreadable: {zip_built}")
        os.replace(zip_built, zip_path)
    return zip_path, digest


def _read_back_version(exe: Path) -> Optional[str]:
    parts = pc.read_file_version(exe)
    if parts is None:
        return None
    return ".".join(str(n) for n in parts)


def verify_updater(exe: Path, version: str) -> None:
    """The packaging step's updater gate: its version stamp + its self-check.

    Version first: PyInstaller silently ignores an unreachable version-file,
    and an exe whose Properties disagree with the release is exactly the
    drift this step exists to fail. Then the frozen exe's own smoke test -
    `--self-check` runs the banned-module verdict with no dialogs, so a
    leaked Qt module stops packaging instead of shipping inside a bundle.
    """
    expected = f"{version}.0"
    stamp = _read_back_version(exe)
    if stamp != expected:
        raise PackagingError(
            f"{exe.name} carries file version {stamp or 'unknown'}, expected "
            f"{expected} - the version resource (build/updater_details.txt) "
            "did not reach the build")

    result = subprocess.run([str(exe), "--self-check"],
                            capture_output=True, text=True, timeout=120)
    if result.returncode != 0:
        raise PackagingError(
            f"the updater self-check exited {result.returncode} "
            f"(never a shippable build): "
            f"{(result.stderr or result.stdout).strip()!r}")
    if result.stderr:
        raise PackagingError(
            f"the updater self-check printed to stderr: {result.stderr!r}")


def build_updater() -> Path:
    """PyInstaller the Qt-free updater; returns the built exe."""
    build_dir = ROOT / "output" / "UpdaterBuild"
    dist_dir = build_dir / "dist"
    cmd = [
        sys.executable, "-m", "PyInstaller",
        "--noconfirm", "--clean",
        "--onefile", "--windowed",
        "--name", UPDATER_EXE_NAME.removesuffix(".exe"),
        "--icon", str(ROOT / "assets" / "images" / "icons" / "icon.ico"),
        "--version-file", str(ROOT / "build" / "updater_details.txt"),
        "--paths", str(ROOT / "src"),
        "--distpath", str(dist_dir),
        "--workpath", str(build_dir / "work"),
        "--specpath", str(build_dir),
        str(ROOT / "src" / "updater_main.py"),
    ]
    result = subprocess.run(cmd, cwd=ROOT, capture_output=True, text=True,
                            timeout=900)
    exe = dist_dir / UPDATER_EXE_NAME
    if result.returncode != 0 or not exe.is_file():
        tail = (result.stderr or result.stdout)[-3000:]
        raise PackagingError(f"building {UPDATER_EXE_NAME} failed "
                             f"({result.returncode}):\n{tail}")
    return exe


def main(argv: Optional[Sequence[str]] = None) -> int:
    parser = argparse.ArgumentParser(
        description="Package the portable release bundle "
                    "(ShamsiTrayPortable-<version>.zip).")
    parser.add_argument(
        "--dist", type=Path, default=ROOT / "output" / "ShamsiTray",
        help="the clean PyInstaller app tree the installer also packages "
             "(default: output/ShamsiTray)")
    parser.add_argument(
        "--out", type=Path, default=ROOT / "output",
        help="where the bundle zip is written (default: output)")
    parser.add_argument(
        "--updater-exe", type=Path, default=None,
        help="use a prebuilt updater exe instead of building one (its "
             "self-check and version stamp are still verified)")
    args = parser.parse_args(argv)

    # The version gate runs FIRST and loudly: a stale updater_details.txt
    # must stop the packaging before any build happens.
    version_rc = check_versions.check_versions()
    if version_rc != 0:
        return version_rc
    version = check_versions.app_version()
    if not version:
        print("build/check_versions.py: APP_VERSION unreadable", file=sys.stderr)
        return 2

    try:
        updater_exe = (Path(args.updater_exe) if args.updater_exe
                       else build_updater())
        verify_updater(updater_exe, version)
        zip_path, digest = package_portable(
            args.dist, updater_exe, args.out, version)
    except PackagingError as e:
        print(f"PORTABLE PACKAGING FAILED: {e}", file=sys.stderr)
        return 1

    print()
    print(f"portable bundle : {zip_path}")
    print(f"sha256          : {digest}")
    print("attach the zip and its sha256 digest to the GitHub release "
          "(ShamsiTrayPortable-*.zip is the asset a portable copy updates "
          "from).")
    return 0


if __name__ == "__main__":
    sys.exit(main())
