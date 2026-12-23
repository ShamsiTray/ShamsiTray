"""The freeze step: PyInstaller driven by build/PyinstallerConfig.json.

    python build/freeze_app.py

``PyinstallerConfig.json`` is the freeze's single source of truth - it is the
configuration auto-py-to-exe's Convert button runs - but a release built on
CI cannot press a button, and a workflow restating the flags would be a
second, silently drifting definition of the same tree. This script translates
that configuration into PyInstaller's command line, so the GUI freeze and the
workflow freeze are the same tree by construction.

The tree lands in ``output/ShamsiTray`` (PyInstaller's ``--distpath output``
plus the configuration's own name), which is the packaging folder BOTH
release artifacts read: no hand-made ``dist/`` folder and no by-hand copy is
part of the process.
"""
import argparse
import json
import shlex
import sys
from pathlib import Path
from typing import Optional, Sequence

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT / "build"))

import build_progress  # noqa: E402
import check_versions  # noqa: E402

CONFIG_PATH = ROOT / "build" / "PyinstallerConfig.json"
DEFAULT_DIST_DIR = ROOT / "output"

# optionDest -> (flag, how the value is spent).
#   "flag"        True appends the flag, False appends nothing
#   "flag-or-off" True appends the flag, False appends its explicit opposite
#   "value"       one flag plus one argument
#   "datas"       "--add-data" per entry, source made absolute
#   "list"        one flag per value
#   "positional"  a bare script argument
# The optionDest names are auto-py-to-exe's, not PyInstaller's.
_OPTION_MAP = {
    "noconfirm": ("--noconfirm", "flag"),
    "onefile": ("--onefile", "flag-or-off"),
    "console": ("--console", "flag-or-off"),
    "icon_file": ("--icon", "path"),
    "name": ("--name", "value"),
    "contents_directory": ("--contents-directory", "value"),
    "clean_build": ("--clean", "flag"),
    "strip": ("--strip", "flag"),
    "noupx": ("--noupx", "flag"),
    "disable_windowed_traceback": ("--disable-windowed-traceback", "flag"),
    "version_file": ("--version-file", "path"),
    "uac_admin": ("--uac-admin", "flag"),
    "uac_uiaccess": ("--uac-uiaccess", "flag"),
    "argv_emulation": ("--argv-emulation", "flag"),
    "bootloader_ignore_signals": ("--bootloader-ignore-signals", "flag"),
    "datas": ("--add-data", "datas"),
    "pathex": ("--paths", "path"),
    "excludes": ("--exclude-module", "list"),
    "filenames": (None, "positional"),
    "hidden_imports": ("--hidden-import", "list"),
    "collect_all": ("--collect-all", "list"),
}

# The explicit opposite of a boolean flag. Both halves of each pair are
# spelled here so neither can be guessed wrong at the call site.
_OPPOSITE_FLAG = {
    "--onefile": "--onedir",
    "--console": "--windowed",
}

PHASES = (
    ("version gate", 1),
    ("pyinstaller", 12),
    ("tree check", 1),
)


class FreezeError(Exception):
    """A freeze that cannot be started or whose tree is unusable."""


def load_config(path: Path = CONFIG_PATH) -> dict:
    """Parse the auto-py-to-exe configuration file."""
    try:
        return json.loads(path.read_text(encoding="utf-8"))
    except OSError as e:
        raise FreezeError(f"cannot read {path}: {e}") from e
    except ValueError as e:
        raise FreezeError(f"{path} is not valid JSON: {e}") from e


RECURSION_LIMIT = 5000
# The limit must be raised in the interpreter running PyInstaller: setting it
# in this process would leave the child at the default.
_RECURSION_WRAPPER = (
    "import sys; "
    f"sys.setrecursionlimit({RECURSION_LIMIT}); "
    "from PyInstaller.__main__ import run; run()"
)


def _non_pyinstaller_options(config: dict) -> dict:
    options = config.get("nonPyinstallerOptions")
    return options if isinstance(options, dict) else {}


def _entries(config: dict) -> list:
    """The configuration's options, refusing the kinds a script cannot honour."""
    non_pyinstaller = _non_pyinstaller_options(config)
    manual = str(non_pyinstaller.get("manualArguments") or "").strip()
    if manual:
        # Silently dropping extra arguments would freeze a tree that differs
        # from the GUI's, which is the one thing translating the file exists
        # to prevent.
        raise FreezeError(
            "nonPyinstallerOptions.manualArguments is not empty; a script "
            f"cannot honour hand-written arguments ({manual!r})")
    return list(config.get("pyinstallerOptions") or [])


def build_command(config: dict, *, dist_dir: Path,
                  work_dir: Path, spec_dir: Path) -> list:
    """The PyInstaller argv for one configuration file.

    Path-like values are made absolute against the repository root, so the
    produced command does not depend on where it is run from.
    """
    if _non_pyinstaller_options(config).get("increaseRecursionLimit"):
        command = [sys.executable, "-c", _RECURSION_WRAPPER]
    else:
        command = [sys.executable, "-m", "PyInstaller"]
    positional = []
    for entry in _entries(config):
        dest = entry.get("optionDest")
        if dest not in _OPTION_MAP:
            raise FreezeError(
                f"PyinstallerConfig.json carries an option this script does "
                f"not know: {dest!r}")
        flag, kind = _OPTION_MAP[dest]
        value = entry.get("value")
        values = value if isinstance(value, list) else [value]
        for item in values:
            if kind == "flag":
                if item:
                    command.append(flag)
            elif kind == "flag-or-off":
                command.append(flag if item else _OPPOSITE_FLAG[flag])
            elif kind == "value":
                command.extend([flag, str(item)])
            elif kind == "path":
                command.extend([flag, str((ROOT / str(item)).resolve())])
            elif kind == "datas":
                source, _, destination = str(item).partition(";")
                command.extend(
                    ["--add-data", f"{(ROOT / source).resolve()};{destination}"])
            elif kind == "list":
                command.extend([flag, str(item)])
            elif kind == "positional":
                positional.append(str((ROOT / str(item)).resolve()))
    command.extend([
        "--distpath", str(dist_dir),
        "--workpath", str(work_dir),
        "--specpath", str(spec_dir),
    ])
    return command + positional


def build(argv: Optional[Sequence[str]] = None,
          progress: Optional[build_progress.Progress] = None) -> Path:
    """Freeze the app; returns the produced one-folder tree."""
    parser = argparse.ArgumentParser(
        description="Freeze the app with build/PyinstallerConfig.json.")
    parser.add_argument(
        "--dist", type=Path, default=DEFAULT_DIST_DIR,
        help="where PyInstaller writes the tree (default: output, so the "
             "freeze itself is the packaging folder)")
    parser.add_argument(
        "--config", type=Path, default=CONFIG_PATH,
        help="the auto-py-to-exe configuration (default: "
             "build/PyinstallerConfig.json)")
    parser.add_argument(
        "--check-only", action="store_true",
        help="print the PyInstaller command without running it")
    args = parser.parse_args(argv)

    config = load_config(args.config)
    command = build_command(
        config,
        dist_dir=args.dist.resolve(),
        work_dir=(ROOT / "build" / "pyi-work").resolve(),
        spec_dir=(ROOT / "build" / "pyi-spec").resolve(),
    )

    if args.check_only:
        print(shlex.join(command))
        return args.dist.resolve() / _tree_name(config)

    if progress is not None:
        progress.start("version gate")
    rc = check_versions.check_versions()
    if rc != 0:
        raise FreezeError("the version strings do not agree; see above")
    if progress is not None:
        progress.complete()

    if progress is not None:
        progress.start("pyinstaller")
    result = build_progress.run_streaming(command, cwd=ROOT, timeout=1800,
                                          progress=progress)
    tree = args.dist.resolve() / _tree_name(config)
    if result.timed_out:
        raise FreezeError("PyInstaller timed out after 1800 s")
    if result.returncode != 0:
        tail = result.tail[-3000:] or "(no output)"
        raise FreezeError(f"PyInstaller exited {result.returncode}:\n{tail}")

    if progress is not None:
        progress.complete()
        progress.start("tree check")
    exe = tree / f"{_tree_name(config)}.exe"
    if not exe.is_file():
        raise FreezeError(f"PyInstaller produced no tray exe at {exe}")
    if progress is not None:
        progress.complete()
    return tree


def _tree_name(config: dict) -> str:
    """The freeze's name (the tray exe's stem), from the configuration."""
    for entry in config.get("pyinstallerOptions") or []:
        if entry.get("optionDest") == "name":
            return str(entry.get("value"))
    raise FreezeError("PyinstallerConfig.json names no freeze (optionDest 'name')")


def main(argv: Optional[Sequence[str]] = None) -> int:
    bar = build_progress.Progress(PHASES)
    try:
        tree = build(argv, progress=bar)
    except FreezeError as e:
        bar.close()
        print(f"FREEZE FAILED: {e}", file=sys.stderr)
        return 1
    finally:
        bar.close()
    print(f"app tree        : {tree}")
    return 0


if __name__ == "__main__":
    sys.exit(main())
