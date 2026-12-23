"""The portable release packager: the self-updater exe + the bundle zip.

One release step:

    python build/package_portable.py

Steps: the 4-way version gate, the packaging folder is made to hold the
current freeze - found wherever PyInstaller left it (resolve_freeze_tree),
so no hand-made dist/ folder and no by-hand copy is part of the process, and
a freeze the GUI already wrote into output/ShamsiTray needs no copy at all -
then PyInstaller builds the Qt-free updater (onefile, its own version
resource from build/updater_details.txt), the built exe must read back the
configured file version, then it must pass its own ``--self-check`` (no
leaked Qt module may ever reach a bundle), the staged app tree itself is
judged (binding dirs, the tray exe's version stamp, its mtime against the
newest freeze input), and finally the tree is packaged into
ShamsiTrayPortable-<version>.zip.

Every step reports through build_progress (one weighted bar on stderr, one
plain line per phase when the output is redirected), so a two-minute freeze
does not read as a hang.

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
import build_progress  # noqa: E402
import check_versions  # noqa: E402

# Mirror of update_checker's portable asset shape. That module is Qt-bound;
# this script (and the updater) must stay Qt-free, so the name lives here
# too - tests pin the two spellings to each other.
ZIP_ASSET_NAME_PREFIX = "ShamsiTrayPortable"

UPDATER_EXE_NAME = pc.UPDATER_EXE_NAME

# The freeze's landing zone and the folder BOTH release flavors package
# (the installer script and this packager). One name per role, spelled once:
# PyInstaller's documented output is dist/<exe-stem>, and the packaging
# folder is what both artifact steps read.
DEFAULT_PACKAGING_DIR = ROOT / "output" / "ShamsiTray"
FROZEN_APP_TREE = ROOT / "dist" / Path(pc.APP_EXE_NAME).stem

# The release steps' phases and weights (build_progress): a phase's weight is
# roughly how long it takes, so the one bar moves at a believable pace.
PACKAGE_PHASES = (
    ("packaging tree", 3),
    ("updater build", 8),
    ("updater check", 1),
    ("bundle staging", 3),
    ("bundle zip", 7),
)

# The freeze's data inputs, exactly as PyinstallerConfig.json bundles them
# (never the git-ignored PSD/screenshot/badge siblings): a change to any of
# them is a change the frozen exe cannot carry. A new bundled asset must
# join both this list and that config.
BUNDLED_ASSET_INPUTS = (
    "assets/fonts",
    "assets/data/holidays.json",
    "assets/images/icons/icon.ico",
    "assets/images/welcome.gif",
    "THIRD-PARTY-NOTICES.txt",
)

# Not freeze inputs: the test suite's bytecode lands here fresh on every
# run and must never read as a source change.
_IGNORED_INPUT_DIRS = {"__pycache__"}
_IGNORED_INPUT_SUFFIXES = (".pyc", ".pyo")

# The app tree is a PySide6 freeze; these top-level directories are its
# shape. A mixed-venv freeze (a second Qt binding beside PySide6) boots
# fine, so the tree's own shape is the only place the drift can be refused.
REQUIRED_BINDING_DIRS = ("PySide6", "shiboken6")
REFUSED_BINDING_DIRS = ("PyQt6", "greenlet")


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


def _check_app_bindings(dist: Path) -> None:
    """The tree must be the PySide6 freeze the release claims to package."""
    for name in REQUIRED_BINDING_DIRS:
        if not (dist / name).is_dir():
            raise PackagingError(
                f"the app tree misses the {name}/ binding directory ({dist}) "
                "- it is not the PySide6 freeze the release packages; "
                "re-freeze the app")
    for name in REFUSED_BINDING_DIRS:
        if (dist / name).is_dir():
            raise PackagingError(
                f"{name}/ sits in the app tree ({dist}) - a mixed-venv "
                "freeze must never be packaged; re-freeze in the PySide6 "
                "venv")


def _check_app_exe_version(dist: Path, version: str) -> None:
    """The staged tray exe must carry the release's own file version.

    The packaging folder (output/ShamsiTray) is refreshed by hand between
    freezes, so a stale copy is a real hazard: the version stamp is the one
    check that can fail loudly against yesterday's freeze. It rides the same
    read-back the updater gate runs (verify_updater).
    """
    exe = dist / pc.APP_EXE_NAME
    if not exe.is_file():
        raise PackagingError(
            f"the app tree carries no {pc.APP_EXE_NAME} ({dist})")
    expected = f"{version}.0"
    stamp = _read_back_version(exe)
    if stamp != expected:
        raise PackagingError(
            f"{pc.APP_EXE_NAME} carries file version {stamp or 'unknown'}, "
            f"expected {expected} - the app tree is stale; re-freeze the "
            "app and refresh the packaging folder")


def gate_app_tree(dist: Path, version: str) -> None:
    """Every judgment the staged tree must pass before any packaging.

    The installer flow runs it too (build_installer): both release flavors
    package the same refreshed folder, so one gate guards them both.
    """
    _check_dist_purity(dist)
    _check_app_bindings(dist)
    _check_app_exe_version(dist, version)
    _check_tree_freshness(dist)


def _resolved_path(path: Path) -> Path:
    """Absolute real path, following aliases, junctions and symlinks."""
    return Path(os.path.abspath(path)).resolve()


def _same_path(left: Path, right: Path) -> bool:
    """Two spellings of one folder (relative/absolute, case, alias, slash)."""
    return (os.path.normcase(str(_resolved_path(left)))
            == os.path.normcase(str(_resolved_path(right))))


def _is_within(child: str, parent: str) -> bool:
    return (child == parent
            or child.startswith(parent.rstrip("\\/") + os.sep))


def _count_files(tree: Path) -> int:
    total = 0
    for _dirpath, _dirnames, filenames in os.walk(tree):
        total += len(filenames)
    return total


def _copy_tree(source: Path, target: Path,
               progress: Optional[build_progress.Progress] = None) -> None:
    """copytree with a live file count; a silent long copy reads as a hang."""
    if progress is None:
        shutil.copytree(source, target)
        return
    total = _count_files(source) or 1
    copied = 0

    def copy_file(src: str, dst: str, **kwargs) -> str:
        nonlocal copied
        result = shutil.copy2(src, dst, **kwargs)
        copied += 1
        progress.fraction(copied, total, f"{copied}/{total} files")
        return result

    shutil.copytree(source, target, copy_function=copy_file)


def refresh_packaging_tree(source: Path, target: Path,
                           progress: Optional[build_progress.Progress] = None
                           ) -> None:
    """Replace the packaging folder with the current freeze.

    The freeze must exist and be pure BEFORE the old packaging folder is
    deleted, so a bad freeze never clobbers a good tree, and a folder a
    running copy holds refuses the refresh instead of half-updating it. A
    source that IS the target is a no-op: the GUI freeze can already sit in
    the packaging folder, and wiping the folder to copy it onto itself would
    destroy the one tree both release flavors need.
    """
    if _same_path(source, target):
        return
    resolved_source = os.path.normcase(str(_resolved_path(source)))
    resolved_target = os.path.normcase(str(_resolved_path(target)))
    if (_is_within(resolved_source, resolved_target)
            or _is_within(resolved_target, resolved_source)):
        raise PackagingError(
            f"the freeze ({source}) and the packaging folder ({target}) "
            "overlap - one cannot be copied from inside the folder the "
            "refresh replaces; move one of them out of the other")
    if not source.is_dir():
        raise PackagingError(
            f"the freeze to refresh from was not found: {source} - freeze "
            "the app first (build/PyinstallerConfig.json)")
    _check_dist_purity(source)
    if target.exists():
        try:
            shutil.rmtree(target)
        except OSError as e:
            raise PackagingError(
                f"the packaging folder could not be cleared ({e}) - a "
                "running copy of the app may hold it; exit that copy and "
                "re-run")
    _copy_tree(source, target, progress)


def freeze_candidates(source: Optional[Path] = None) -> Tuple[Path, ...]:
    """Where a PyInstaller one-folder freeze plausibly landed, best first.

    Only ``dist/<stem>`` is documented, and only a CLI freeze run from the
    repo root writes it there. A GUI freeze writes its output directory
    relative to wherever it was started: the repo root's ``output/``, or
    ``build/`` and ``build/output/`` when it was started from ``build/``.
    ``source`` is the documented path (its two parents are the repo root),
    so tests can drive a fake repository.
    """
    source = FROZEN_APP_TREE if source is None else Path(source)
    root = source.parent.parent
    stem = source.name
    return (
        # freeze_app.py writes output/ShamsiTray directly, so it is the
        # current release step's tree and outranks any stale legacy copy.
        root / "output" / stem,
        source,
        root / "build" / "dist" / stem,
        root / "build" / stem,
        root / "build" / "output" / stem,
    )


def resolve_freeze_tree(preferred: Optional[Path] = None,
                        source: Optional[Path] = None) -> Path:
    """The one-folder tree PyInstaller produced, wherever it landed.

    This is what removes the hand-made ``dist/`` folder from the release
    process: a GUI freeze already in ``output/ShamsiTray`` - the folder both
    artifact steps package - is a perfectly good freeze, and copying it
    somewhere first was never part of the contract. A candidate counts only
    when it carries the tray exe, so a PyInstaller workpath (which shares the
    stem's name) is never mistaken for a tree.
    """
    if preferred is not None:
        candidates: Tuple[Path, ...] = (Path(preferred),)
    else:
        candidates = freeze_candidates(source)
    for candidate in candidates:
        if (candidate / pc.APP_EXE_NAME).is_file():
            return candidate
    searched = ", ".join(str(candidate) for candidate in candidates)
    raise PackagingError(
        "the freeze to package was not found - freeze the app first "
        f"(build/PyinstallerConfig.json); searched: {searched}. A tree "
        "elsewhere is reachable with --freeze <folder>")


def sync_packaging_tree(dist: Path, *, freeze: Optional[Path] = None,
                        refresh: bool = True,
                        progress: Optional[build_progress.Progress] = None
                        ) -> Optional[Path]:
    """Make ``dist`` the tree the release packages; returns what fed it.

    An explicit freeze always wins (that is the user naming the tree). With
    no flag, the default packaging folder is refreshed from the
    auto-discovered freeze, and a freeze that IS the packaging folder needs
    no copy at all. Returns None when no freeze was consulted.
    """
    if freeze is not None:
        refresh_packaging_tree(Path(freeze), dist, progress=progress)
        return Path(freeze)
    if not refresh or not _same_path(dist, DEFAULT_PACKAGING_DIR):
        return None
    source = resolve_freeze_tree()
    if not _same_path(source, dist):
        refresh_packaging_tree(source, dist, progress=progress)
    return source


def _newest_freeze_input(root: Path) -> Optional[Tuple[float, str]]:
    """The newest mtime among the freeze's inputs, with its owning file.

    The whole pathex (src/) plus the entry script plus exactly the bundled
    data. `root` is a parameter so tests can drive a fake repository.
    """
    newest: Optional[Tuple[float, str]] = None

    def consider(path: Path) -> None:
        nonlocal newest
        mtime = path.stat().st_mtime
        if newest is None or mtime > newest[0]:
            newest = (mtime, path.relative_to(root).as_posix())

    def walk_dir(base: Path) -> None:
        for dirpath, dirnames, filenames in os.walk(base):
            dirnames[:] = [d for d in dirnames
                           if d not in _IGNORED_INPUT_DIRS]
            for name in filenames:
                if name.endswith(_IGNORED_INPUT_SUFFIXES):
                    continue
                consider(Path(dirpath) / name)

    for relative in ("run.py", "src", *BUNDLED_ASSET_INPUTS):
        path = root / relative
        if path.is_file():
            consider(path)
        elif path.is_dir():
            walk_dir(path)
    return newest


def _check_tree_freshness(dist: Path, root: Optional[Path] = None) -> None:
    """The staged exe must be newer than the newest freeze input.

    The version stamp cannot see same-version staleness: a source change
    AFTER the freeze leaves the staged exe right-versioned, older code -
    exactly how a frozen E2E shipped a stale exe. The walk is the catch.
    Runs after _check_app_exe_version, which already refuses a missing exe.
    """
    root = root if root is not None else ROOT
    newest = _newest_freeze_input(root)
    if newest is None:
        return
    exe = dist / pc.APP_EXE_NAME
    if not exe.is_file():
        raise PackagingError(
            f"the app tree carries no {pc.APP_EXE_NAME} ({dist})")
    if exe.stat().st_mtime < newest[0]:
        raise PackagingError(
            f"{pc.APP_EXE_NAME} predates a source change ({newest[1]} is "
            "newer than the staged exe) - the app tree is stale; re-freeze "
            "the app and re-run packaging (a branch switch or a fresh "
            "checkout also refreshes the sources' stamps - a re-freeze "
            "resolves that too)")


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


def _zip_tree(staging: Path, zip_path: Path,
              progress: Optional[build_progress.Progress] = None
              ) -> Tuple[Path, str]:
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

    total = len(entries) or 1
    with zipfile.ZipFile(zip_path, "w", zipfile.ZIP_DEFLATED) as zf:
        for index, (relative, path) in enumerate(entries, start=1):
            zf.write(path, arcname=relative)
            if progress is not None:
                progress.fraction(index, total, f"{index}/{total} entries")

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

    if len(names) > pc.MAX_ZIP_ENTRIES:
        raise PackagingError(
            f"the bundle holds {len(names)} entries, more than the "
            f"updater's {pc.MAX_ZIP_ENTRIES}-entry limit")
    conflict = pc.find_path_conflicts(names)
    if conflict is not None:
        raise PackagingError(
            f"the bundle carries conflicting paths: {conflict}")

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
                     version: str,
                     progress: Optional[build_progress.Progress] = None
                     ) -> Tuple[Path, str]:
    """Package the portable bundle; returns (zip_path, sha256_hex).

    The whole portable story from the app's eyes: `dist` is the clean
    PyInstaller one-folder tree (no marker, no Data), `updater_exe` the
    freshly built + self-checked updater exe. The staging copy in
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
    gate_app_tree(dist, version)

    out_dir.mkdir(parents=True, exist_ok=True)
    zip_path = out_dir / f"{ZIP_ASSET_NAME_PREFIX}-{version}.zip"

    if progress is not None:
        progress.start("bundle staging")
    with tempfile.TemporaryDirectory(
            prefix=f"shamsitray-portable-{version}-") as scratch:
        staging = Path(scratch) / "tree"
        _copy_tree(dist, staging, progress)
        # The marker lives ONLY in this staging copy (never in `dist`).
        (staging / pc.PORTABLE_MARKER_FILE).write_bytes(b"")
        shutil.copy2(updater_exe, staging / UPDATER_EXE_NAME)
        _write_manifest(staging)
        if progress is not None:
            progress.complete()

        if progress is not None:
            progress.start("bundle zip")
        # Scratched via a temp name so a half-built zip can never be
        # mistaken for a finished release artifact if the walk dies.
        partial = zip_path.with_name(zip_path.name + ".partial")
        zip_built, digest = _zip_tree(staging, partial, progress)
        if digest is None:
            raise PackagingError(f"the finished bundle unreadable: {zip_built}")
        os.replace(zip_built, zip_path)
        # The contract check (_verify_bundle_contract) runs inside the zip
        # walk, so the finished bundle is already judged here.
        if progress is not None:
            progress.complete()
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


def build_updater(progress: Optional[build_progress.Progress] = None) -> Path:
    """PyInstaller the Qt-free updater; returns the built exe.

    No icon on purpose: the updater ships inside the portable folder beside the
    app's own exe, and the app's logo on both made them read as two copies of
    the same program.
    """
    build_dir = ROOT / "output" / "UpdaterBuild"
    dist_dir = build_dir / "dist"
    cmd = [
        sys.executable, "-m", "PyInstaller",
        "--noconfirm", "--clean",
        "--onefile", "--windowed",
        "--name", UPDATER_EXE_NAME.removesuffix(".exe"),
        "--version-file", str(ROOT / "build" / "updater_details.txt"),
        "--paths", str(ROOT / "src"),
        "--distpath", str(dist_dir),
        "--workpath", str(build_dir / "work"),
        "--specpath", str(build_dir),
        str(ROOT / "src" / "updater_main.py"),
    ]
    result = build_progress.run_streaming(cmd, cwd=ROOT, timeout=900,
                                          progress=progress)
    exe = dist_dir / UPDATER_EXE_NAME
    if result.timed_out:
        raise PackagingError(
            f"building {UPDATER_EXE_NAME} timed out after 900 s")
    if result.returncode != 0 or not exe.is_file():
        tail = result.tail[-3000:] or "(no output)"
        raise PackagingError(f"building {UPDATER_EXE_NAME} failed "
                             f"({result.returncode}):\n{tail}")
    return exe


def main(argv: Optional[Sequence[str]] = None) -> int:
    parser = argparse.ArgumentParser(
        description="Package the portable release bundle "
                    "(ShamsiTrayPortable-<version>.zip).")
    parser.add_argument(
        "--dist", type=Path, default=DEFAULT_PACKAGING_DIR,
        help="the app tree both release flavors package (default: "
             "output/ShamsiTray; a non-default folder is used as it is)")
    parser.add_argument(
        "--refresh", action=argparse.BooleanOptionalAction, default=True,
        help="make the packaging folder hold the current freeze before "
             "packaging (default: on, and only for the default packaging "
             "folder)")
    parser.add_argument(
        "--freeze", type=Path, default=None,
        help="the PyInstaller one-folder tree to copy into the packaging "
             "folder (default: find it - dist/ShamsiTray, build/dist, "
             "build/, build/output or output/ - so the GUI's own output "
             "needs no hand-made dist/ folder)")
    parser.add_argument(
        "--out", type=Path, default=ROOT / "output",
        help="where the bundle zip is written (default: output)")
    parser.add_argument(
        "--updater-exe", type=Path, default=None,
        help="use a prebuilt updater exe instead of building one (its "
             "self-check and version stamp are still verified)")
    args = parser.parse_args(argv)

    bar = build_progress.Progress(PACKAGE_PHASES)
    try:
        return _release(args, bar)
    except PackagingError as e:
        bar.close()
        print(f"PORTABLE PACKAGING FAILED: {e}", file=sys.stderr)
        return 1
    finally:
        bar.close()


def _release(args: argparse.Namespace,
             bar: build_progress.Progress) -> int:
    # The version gate runs FIRST and loudly: a stale updater_details.txt
    # must stop the packaging before any build happens.
    version_rc = check_versions.check_versions()
    if version_rc != 0:
        return version_rc
    version = check_versions.app_version()
    if not version:
        print("build/check_versions.py: APP_VERSION unreadable", file=sys.stderr)
        return 2

    bar.start("packaging tree")
    freeze = sync_packaging_tree(args.dist, freeze=args.freeze,
                                 refresh=args.refresh, progress=bar)
    if freeze is not None:
        bar.log(f"freeze          : {freeze}")
    bar.complete()

    if args.updater_exe is not None:
        updater_exe = Path(args.updater_exe)
    else:
        bar.start("updater build")
        updater_exe = build_updater(progress=bar)
        bar.complete()

    bar.start("updater check")
    verify_updater(updater_exe, version)
    bar.complete()

    zip_path, digest = package_portable(
        args.dist, updater_exe, args.out, version, progress=bar)

    print()
    print(f"portable bundle : {zip_path}")
    print(f"sha256          : {digest}")
    print("attach the zip and its sha256 digest to the GitHub release "
          "(ShamsiTrayPortable-*.zip is the asset a portable copy updates "
          "from).")
    return 0


if __name__ == "__main__":
    sys.exit(main())
