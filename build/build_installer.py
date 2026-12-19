"""The installer build step: refresh + gate the app tree, then ISCC.

    python build/build_installer.py

The installer packages the same refreshed folder the portable bundle
packages (SetupScript.iss sources ..\\output\\ShamsiTray), so it runs the
same refresh and the same gates - a hotfix that skips the portable step
still cannot build from whatever the folder happens to hold. A raw ISCC
run skips every gate; it is a debugging convenience, never a release step.
"""
import argparse
import os
import shutil
import subprocess
import sys
from pathlib import Path
from typing import Optional, Sequence

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT / "build"))

import package_portable as pkg  # noqa: E402
import check_versions  # noqa: E402

_ISS_SCRIPT = ROOT / "build" / "SetupScript.iss"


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
        description="Gate the staged app tree and build the installer "
                    "(build/SetupScript.iss).")
    parser.add_argument(
        "--dist", type=Path, default=pkg.DEFAULT_PACKAGING_DIR,
        help="the packaging folder the installer packages (default: "
             "output/ShamsiTray; an explicit --dist skips the refresh)")
    parser.add_argument(
        "--refresh", action=argparse.BooleanOptionalAction, default=True,
        help="replace the packaging folder with the current freeze before "
             "gating (default: on, and only for the default folder)")
    parser.add_argument(
        "--check-only", action="store_true",
        help="refresh and gate, but skip the ISCC build")
    parser.add_argument(
        "--iscc", type=Path, default=None,
        help="explicit path to ISCC.exe (default: the standard Inno Setup 6/7 "
             "install dirs, then PATH)")
    args = parser.parse_args(argv)

    # Same first act as the portable flow: a stale version resource stops
    # everything before any tree is touched.
    rc = check_versions.check_versions()
    if rc != 0:
        return rc
    version = check_versions.app_version()
    if not version:
        print("build/check_versions.py: APP_VERSION unreadable", file=sys.stderr)
        return 2

    if args.refresh and args.dist == pkg.DEFAULT_PACKAGING_DIR:
        try:
            pkg.refresh_packaging_tree(pkg.FROZEN_APP_TREE, args.dist)
        except pkg.PackagingError as e:
            print(f"INSTALLER BUILD FAILED: {e}", file=sys.stderr)
            return 1

    try:
        pkg.gate_app_tree(args.dist, version)
    except pkg.PackagingError as e:
        print(f"INSTALLER BUILD FAILED: {e}", file=sys.stderr)
        return 1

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
    result = subprocess.run([str(iscc), str(_ISS_SCRIPT)], cwd=ROOT,
                            capture_output=True, text=True, timeout=1200)
    if result.returncode != 0:
        tail = (result.stderr or result.stdout)[-3000:]
        print(f"INSTALLER BUILD FAILED: ISCC exited {result.returncode}:\n{tail}",
              file=sys.stderr)
        return 1
    print("the installer is under output/ (ShamsiTraySetup-<version>.exe)")
    return 0


if __name__ == "__main__":
    sys.exit(main())
