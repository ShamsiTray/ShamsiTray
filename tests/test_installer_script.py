"""Deliberate installer-script invariants that the build gates cannot express.

The version, asset-name, and Start Menu layout pins live in
``test_package_portable.py``; this module covers the remaining choices in
``build/SetupScript.iss`` that protect user data, scope, and OS support.
"""
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
ISS = ROOT / "build" / "SetupScript.iss"


def _script_text() -> str:
    return ISS.read_text(encoding="utf-8")


def _logical_lines(text: str) -> list[str]:
    """Non-comment Inno lines with backslash continuations joined."""
    lines: list[str] = []
    pending = ""
    for raw in text.splitlines():
        stripped = raw.strip()
        if not stripped or stripped.startswith(";"):
            continue
        if stripped.endswith("\\"):
            pending += stripped[:-1].rstrip() + " "
            continue
        lines.append((pending + stripped).strip())
        pending = ""
    assert not pending
    return lines


def _sections(text: str) -> dict[str, list[str]]:
    sections: dict[str, list[str]] = {}
    current = None
    for line in _logical_lines(text):
        if line.startswith("[") and line.endswith("]"):
            current = line
            sections.setdefault(current, [])
        elif current is not None:
            sections[current].append(line)
    return sections


def test_holiday_seed_never_overwrites_user_data_and_survives_uninstall():
    sections = _sections(_script_text())
    seeds = [line for line in sections["[Files]"]
             if "assets\\data\\holidays.json" in line]
    assert len(seeds) == 1
    seed = seeds[0]
    assert 'DestDir: "{localappdata}\\ShamsiTray"' in seed
    assert "Flags: onlyifdoesntexist uninsneveruninstall" in seed


def test_installer_never_writes_the_autostart_run_key():
    sections = _sections(_script_text())
    assert "[Registry]" not in sections
    text = _script_text()
    # The uninstaller may only delete the entry the app created itself.
    assert "RegWrite" not in text
    writes_to_run = [
        line for line in _logical_lines(text)
        if "Software\\Microsoft\\Windows\\CurrentVersion\\Run" in line
        and not line.startswith("RegDeleteValue(")
    ]
    assert writes_to_run == []


def test_launch_page_entry_is_optional_and_silent_install_never_launches():
    sections = _sections(_script_text())
    runs = sections["[Run]"]
    assert len(runs) == 1
    assert runs[0].startswith('Filename: "{app}\\{#MyAppExeName}"')
    assert "Flags: nowait postinstall skipifsilent" in runs[0]


def test_install_delete_never_targets_the_install_directory():
    sections = _sections(_script_text())
    install_delete = sections["[InstallDelete]"]
    assert install_delete
    assert all("{app}" not in line for line in install_delete)


def test_minimum_windows_is_1809_and_scope_dialog_is_allowed():
    lines = _logical_lines(_script_text())
    assert "MinVersion=10.0.17763" in lines
    assert "UsePreviousPrivileges=yes" in lines
    assert "PrivilegesRequiredOverridesAllowed=dialog" in lines


def test_process_probe_uses_native_powershell():
    """Inno 7's {sys} is WOW64 PowerShell, blind to the 64-bit tray's path.

    Inno 6's Exec rewrote {sys} to Sysnative for a 32-bit Setup; Inno 7 does
    not, so AppProcessProbe must name the native System32 directory itself.
    """
    text = _script_text()
    assert "'{sysnative}\\WindowsPowerShell\\v1.0\\powershell.exe'" in text
    assert "'{sys}\\WindowsPowerShell\\v1.0\\powershell.exe'" not in text


def test_portable_flag_guard_is_a_compile_time_error():
    text = _script_text()
    guard = (
        '#if FileExists(AddBackslash(SourcePath) + '
        '"..\\output\\ShamsiTray\\portable.flag")\n'
    )
    start = text.index(guard)
    lines = text[start:].splitlines()
    assert lines[0] == guard.rstrip("\n")
    assert lines[1].startswith("#error portable.flag sits in output")
    assert lines[2].strip() == "#endif"
