"""Tests for build/freeze_app.py - the CI freeze's translation of
build/PyinstallerConfig.json into PyInstaller's command line.

The script exists so a workflow and auto-py-to-exe's Convert button freeze the
same tree. That only holds if the translation is faithful and if it refuses a
configuration it cannot honour, which is what these tests pin: the real
configuration's argv, the refusal paths, and the tree name the packaging
folder is derived from.
"""
import json
import sys
from pathlib import Path

import pytest

sys.path.insert(0, str(Path(__file__).resolve().parent.parent / "build"))
sys.path.insert(0, str(Path(__file__).resolve().parent.parent / "src"))
import freeze_app as fa  # noqa: E402
import portable_common as pc  # noqa: E402

ROOT = Path(__file__).resolve().parent.parent


def _command(config=None, tmp_path=None):
    config = config if config is not None else fa.load_config()
    dist = tmp_path or ROOT / "output"
    return fa.build_command(
        config,
        dist_dir=dist,
        work_dir=dist / "pyi-work",
        spec_dir=dist / "pyi-spec",
    )


def _option(command, flag):
    """The argument following ``flag`` (the first, if it repeats)."""
    return command[command.index(flag) + 1]


def _all_options(command, flag):
    return [command[i + 1] for i, item in enumerate(command)
            if item == flag and i + 1 < len(command)]


def test_the_real_configuration_becomes_one_folder_windowed_freezes(tmp_path):
    """The released shape: one folder, no console, contents beside the exe.

    Every one of these is something the packaging steps later assume - a
    onefile freeze has no tree to package, a console build would open a window
    on every boot, and a contents directory would put Qt's binaries in a
    subfolder the manifest then has to carry.
    """
    command = _command(tmp_path=tmp_path)

    # The real config enables the recursion limit, which runs inside the
    # PyInstaller interpreter through a ``-c`` launcher rather than in the
    # parent process.
    assert command[:3] == [sys.executable, "-c", fa._RECURSION_WRAPPER]
    assert "--onedir" in command
    assert "--onefile" not in command
    assert "--windowed" in command
    assert "--console" not in command
    assert _option(command, "--contents-directory") == "."
    # The freeze's name is the tray exe's stem: the updater's postcondition
    # reads the version resource of APP_EXE_NAME, so a drift between the two
    # is an update that verifies the wrong file.
    assert _option(command, "--name") == Path(pc.APP_EXE_NAME).stem


def test_the_real_configuration_carries_the_release_flags(tmp_path):
    command = _command(tmp_path=tmp_path)

    assert _option(command, "--icon").endswith("icon.ico")
    assert _option(command, "--version-file") == str(
        (ROOT / "build" / "details.txt").resolve())
    assert _option(command, "--paths") == str((ROOT / "src").resolve())
    assert sorted(_all_options(command, "--exclude-module")) == [
        "PyQt6", "greenlet"]
    assert "--noconfirm" in command
    assert command[-1] == str((ROOT / "run.py").resolve())


def test_the_tree_lands_in_the_packaging_folder(tmp_path):
    """--distpath output is what makes the packaging-tree sync a no-op: the
    freeze itself is the folder both artifact steps read."""
    command = _command(tmp_path=tmp_path)

    assert _option(command, "--distpath") == str(tmp_path)
    assert fa._tree_name(fa.load_config()) == Path(pc.APP_EXE_NAME).stem


def test_every_bundled_asset_is_added_with_its_destination(tmp_path):
    command = _command(tmp_path=tmp_path)

    datas = _all_options(command, "--add-data")
    destinations = sorted(entry.split(";")[1] for entry in datas)
    # A bundled file may land at the tree root - the third-party notices do,
    # so their destination is "." rather than one of the asset folders. The
    # folders are the fixed part of the list; the root entry is not one.
    assert [d for d in destinations if d != "."] == [
        "assets/data/",
        "assets/fonts/",
        "assets/images/",
        "assets/images/icons/",
    ]
    assert destinations.count(".") <= 1
    # Sources are absolute, so the command does not depend on the cwd.
    for entry in datas:
        source = entry.split(";")[0]
        assert Path(source).is_absolute()
        assert Path(source).exists()


def test_an_option_the_script_does_not_know_refuses_the_freeze(tmp_path):
    """Silently dropping it would freeze a tree that differs from the GUI's."""
    config = {"pyinstallerOptions": [
        {"optionDest": "splash", "value": "splash.png"}]}

    with pytest.raises(fa.FreezeError, match="splash"):
        fa.build_command(config, dist_dir=tmp_path, work_dir=tmp_path,
                         spec_dir=tmp_path)


def test_manual_arguments_refuse_the_freeze(tmp_path):
    """A script cannot honour hand-written arguments, and dropping them would
    again ship a different tree than the GUI's."""
    config = {
        "pyinstallerOptions": [{"optionDest": "name", "value": "ShamsiTray"}],
        "nonPyinstallerOptions": {"manualArguments": "--hidden-import=x"},
    }

    with pytest.raises(fa.FreezeError, match="manualArguments"):
        fa.build_command(config, dist_dir=tmp_path, work_dir=tmp_path,
                         spec_dir=tmp_path)


def test_a_configuration_naming_no_freeze_is_refused():
    with pytest.raises(fa.FreezeError, match="no freeze"):
        fa._tree_name({"pyinstallerOptions": []})


def test_an_unreadable_configuration_is_a_freeze_error(tmp_path):
    missing = tmp_path / "nope.json"

    with pytest.raises(fa.FreezeError, match="cannot read"):
        fa.load_config(missing)

    broken = tmp_path / "broken.json"
    broken.write_text("{not json", encoding="utf-8")
    with pytest.raises(fa.FreezeError, match="not valid JSON"):
        fa.load_config(broken)


def test_a_boolean_false_becomes_its_explicit_opposite(tmp_path):
    """auto-py-to-exe stores ``onefile: false``; the command needs the flag
    that means it, not the absence of one."""
    config = {"pyinstallerOptions": [
        {"optionDest": "onefile", "value": False},
        {"optionDest": "console", "value": False},
        {"optionDest": "name", "value": "ShamsiTray"},
        {"optionDest": "filenames", "value": "run.py"},
    ]}

    command = fa.build_command(config, dist_dir=tmp_path, work_dir=tmp_path,
                               spec_dir=tmp_path)

    assert "--onedir" in command
    assert "--windowed" in command


def test_check_only_prints_the_command_and_builds_nothing(tmp_path, capsys):
    """The rehearsal path: a release-engineer can see exactly what CI will run
    without freezing anything (and without the version gate's side effects)."""
    rc = fa.main(["--check-only", "--dist", str(tmp_path)])

    assert rc == 0
    printed = capsys.readouterr().out
    tree = tmp_path / fa._tree_name(fa.load_config())
    assert "PyInstaller" in printed
    assert "--distpath" in printed
    assert str(tree) in printed
    assert not tree.exists()


def test_the_configuration_file_is_the_source_of_truth_for_the_freeze_name(tmp_path):
    """The name the packager reads (the tray exe's stem) comes from the same
    file, so renaming the freeze cannot leave the two disagreeing."""
    config = json.loads((ROOT / "build" / "PyinstallerConfig.json").read_text(
        encoding="utf-8"))
    names = [entry["value"] for entry in config["pyinstallerOptions"]
             if entry.get("optionDest") == "name"]

    assert names == [fa._tree_name(config)]


def test_the_recursion_limit_runs_inside_the_pyinstaller_process(
        tmp_path, monkeypatch):
    """A deep import graph needs the limit in the interpreter running
    PyInstaller; raising it in this one does nothing for the child."""
    config = {
        "pyinstallerOptions": [
            {"optionDest": "name", "value": "ShamsiTray"},
            {"optionDest": "filenames", "value": "run.py"},
        ],
        "nonPyinstallerOptions": {"increaseRecursionLimit": True},
    }
    monkeypatch.setattr(sys, "setrecursionlimit", lambda _n: pytest.fail(
        "the parent interpreter must not change its limit"))
    before = sys.getrecursionlimit()

    command = fa.build_command(config, dist_dir=tmp_path,
                               work_dir=tmp_path, spec_dir=tmp_path)

    assert command[:3] == [sys.executable, "-c", fa._RECURSION_WRAPPER]
    assert "sys.setrecursionlimit(5000)" in command[2]
    assert "from PyInstaller.__main__ import run; run()" in command[2]
    assert sys.getrecursionlimit() == before


def test_disabling_the_recursion_limit_keeps_the_module_launch(tmp_path):
    config = {
        "pyinstallerOptions": [
            {"optionDest": "name", "value": "ShamsiTray"},
            {"optionDest": "filenames", "value": "run.py"},
        ],
        "nonPyinstallerOptions": {"increaseRecursionLimit": False},
    }

    command = fa.build_command(config, dist_dir=tmp_path,
                               work_dir=tmp_path, spec_dir=tmp_path)

    assert command[:3] == [sys.executable, "-m", "PyInstaller"]


def test_the_real_check_only_run_never_mutates_the_parent_limit(tmp_path):
    """--check-only goes through main()/build(), the path that used to call
    sys.setrecursionlimit in this process."""
    before = sys.getrecursionlimit()

    assert fa.main(["--check-only", "--dist", str(tmp_path)]) == 0
    assert sys.getrecursionlimit() == before
