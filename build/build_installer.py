"""The installer build step: sync + gate the app tree, then ISCC.

    python build/build_installer.py

The installer packages the same folder the portable bundle packages
(SetupScript.iss sources ..\\output\\ShamsiTray), so it runs the same sync
and the same gates - a hotfix that skips the portable step still cannot
build from whatever the folder happens to hold. The sync finds the freeze
wherever PyInstaller left it (package_portable.sync_packaging_tree), so a
GUI freeze already in output/ShamsiTray needs no hand-made dist/ folder and
no by-hand copy. A raw ISCC run skips every gate; it is a debugging
convenience, never a release step.

The three steps report through build_progress: one weighted bar on stderr,
or one plain line per phase when the output is redirected. ISCC's own
output is streamed into that bar, so a slow compile shows life instead of a
silent prompt.
"""
import argparse
import os
import shutil
import sys
from pathlib import Path
from typing import Optional, Sequence

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT / "build"))

import build_progress  # noqa: E402
import package_portable as pkg  # noqa: E402
import check_versions  # noqa: E402
import setup_icon  # noqa: E402

_ISS_SCRIPT = ROOT / "build" / "SetupScript.iss"

# Phase weights are roughly how long each step takes, so the one bar moves at
# a believable pace (ISCC compiles the whole tree; the gates only read it).
INSTALLER_PHASES = (
    ("packaging tree", 3),
    ("app tree gates", 2),
    ("inno setup", 8),
    ("setup icon", 1),
)


def find_iscc() -> Optional[Path]:
    """The Inno Setup 6/7 compiler: the default install dirs, then PATH."""
    for env in ("ProgramFiles(x86)", "ProgramFiles"):
        base = os.environ.get(env)
        if base:
            for dirname in ("Inno Setup 6", "Inno Setup 7"):
                candidate = Path(base) / dirname / "ISCC.exe"
                if candidate.is_file():
                    return candidate
    which = shutil.which("ISCC.exe")
    return Path(which) if which else None


def main(argv: Optional[Sequence[str]] = None) -> int:
    parser = argparse.ArgumentParser(
        description="Sync the packaging folder with the current freeze, gate "
                    "it, and build the installer (build/SetupScript.iss).")
    parser.add_argument(
        "--dist", type=Path, default=pkg.DEFAULT_PACKAGING_DIR,
        help="the app tree the installer packages (default: "
             "output/ShamsiTray; a non-default folder is used as it is)")
    parser.add_argument(
        "--refresh", action=argparse.BooleanOptionalAction, default=True,
        help="make the packaging folder hold the current freeze before "
             "gating (default: on, and only for the default folder)")
    parser.add_argument(
        "--freeze", type=Path, default=None,
        help="the PyInstaller one-folder tree to copy into the packaging "
             "folder (default: find it - dist/ShamsiTray, build/dist, "
             "build/, build/output or output/ - so the GUI's own output "
             "needs no hand-made dist/ folder)")
    parser.add_argument(
        "--check-only", action="store_true",
        help="sync and gate, but skip the ISCC build")
    parser.add_argument(
        "--iscc", type=Path, default=None,
        help="explicit path to ISCC.exe (default: the standard Inno Setup 6/7 "
             "install dirs, then PATH)")
    args = parser.parse_args(argv)

    bar = build_progress.Progress(INSTALLER_PHASES)
    try:
        return _release(args, bar)
    except pkg.PackagingError as e:
        bar.close()
        print(f"INSTALLER BUILD FAILED: {e}", file=sys.stderr)
        return 1
    finally:
        bar.close()


def _release(args: argparse.Namespace,
             bar: build_progress.Progress) -> int:
    # Same first act as the portable flow: a stale version resource stops
    # everything before any tree is touched.
    rc = check_versions.check_versions()
    if rc != 0:
        return rc
    version = check_versions.app_version()
    if not version:
        print("build/check_versions.py: APP_VERSION unreadable", file=sys.stderr)
        return 2

    bar.start("packaging tree")
    freeze = pkg.sync_packaging_tree(args.dist, freeze=args.freeze,
                                     refresh=args.refresh, progress=bar)
    if freeze is not None:
        bar.log(f"freeze          : {freeze}")
    bar.complete()

    bar.start("app tree gates")
    pkg.gate_app_tree(args.dist, version)
    bar.complete()

    if args.check_only:
        print("the staged app tree passed every gate")
        return 0

    if args.dist.resolve() != pkg.DEFAULT_PACKAGING_DIR.resolve():
        print(f"INSTALLER BUILD FAILED: SetupScript.iss packages "
              f"{pkg.DEFAULT_PACKAGING_DIR}, not the custom --dist "
              f"{args.dist} - use --check-only to gate a custom tree, or "
              f"compile the default packaging folder", file=sys.stderr)
        return 1

    iscc = args.iscc if args.iscc is not None else find_iscc()
    if iscc is None:
        print("INSTALLER BUILD FAILED: ISCC.exe not found - install Inno "
              "Setup 6/7 or put it on PATH (or pass --iscc <path>\\ISCC.exe)",
              file=sys.stderr)
        return 1
    if not iscc.is_file():
        print(f"INSTALLER BUILD FAILED: the --iscc path does not name a "
              f"file: {iscc}", file=sys.stderr)
        return 1

    bar.start("inno setup")
    result = build_progress.run_streaming([str(iscc), str(_ISS_SCRIPT)],
                                          cwd=ROOT, timeout=1200, progress=bar)
    if result.timed_out:
        raise pkg.PackagingError("ISCC timed out after 1200 s")
    if result.returncode != 0:
        raise pkg.PackagingError(
            f"ISCC exited {result.returncode}:\n{result.tail[-3000:]}")
    bar.complete()

    # The one thing Inno cannot express: the app's logo on Setup while
    # unins000.exe keeps its tool icon (see build/setup_icon.py). A stamp that
    # does not recognise the layout refuses the build rather than shipping a
    # setup whose installer cannot find its payload.
    bar.start("setup icon")
    setup_exe = ROOT / "output" / f"ShamsiTraySetup-{version}.exe"
    try:
        stamped = setup_icon.stamp_setup_icon(setup_exe)
    except (setup_icon.SetupIconError, OSError) as e:
        raise pkg.PackagingError(f"the setup icon was not applied: {e}")
    bar.log(f"setup icon      : {stamped.images} image(s), "
            f"{stamped.size} bytes")
    bar.complete()
    print("the installer is under output/ (ShamsiTraySetup-<version>.exe)")
    return 0


if __name__ == "__main__":
    sys.exit(main())
