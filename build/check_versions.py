"""Release version-consistency gate.

Asserts the four places the app version must agree actually do:

1. ``src/config.py``              -> ``APP_VERSION = "X.Y.Z"`` (source of truth)
2. ``build/SetupScript.iss``      -> ``#define MyAppVersion "X.Y.Z"``
3. ``build/details.txt``          -> ``filevers``/``prodvers`` (X.Y.Z.0) and the
                                    ``FileVersion``/``ProductVersion`` strings
4. ``build/updater_details.txt``  -> the same resource contract for the
                                    portable self-updater exe (a stale copy
                                    ships an updater whose file stamp and
                                    Task Manager identity disagree with the
                                    release it updates to)

Run before tagging a release:

    python build/check_versions.py

Exits 0 when everything matches; exits 1 and prints every mismatch found, so a
single forgotten bump can never ship a release whose updater offers the wrong
version to its own users.
"""
import re
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent

APP_VERSION_PATTERN = r'APP_VERSION\s*=\s*"(\d+\.\d+\.\d+)"'


def read(path: Path) -> str:
    return path.read_text(encoding="utf-8")


def _label(path: Path) -> str:
    return path.relative_to(ROOT).as_posix()


def _read_release_file(path: Path, errors: list, required: str) -> str | None:
    """A release-file read that turns an unreadable file into one loud error.

    Returns None only when the read failed (an error was recorded); an
    existing but empty file returns "" so its missing declarations are each
    reported by the checkers below rather than being mistaken for absence.
    """
    try:
        return read(path)
    except OSError:
        errors.append(f"{_label(path)}: file is missing (needed to compare "
                      f"its {required})")
        return None


def app_version() -> str:
    """The app version from config.py, '' when unreadable or unparseable."""
    try:
        text = read(ROOT / "src" / "config.py")
    except OSError:
        return ""
    match = re.search(APP_VERSION_PATTERN, text)
    return match.group(1) if match else ""


def _string_value(text: str, name: str) -> str:
    """The ``StringStruct('Name', 'value')`` body, '' when absent."""
    match = re.search(r"StringStruct\('" + name + r"',\s*'([\d.]+)'\)", text)
    return match.group(1) if match else ""


def _tuple_value(text: str, name: str) -> str:
    """The ``FixedFileInfo(name=(a, b, c, d))`` value as ``a.b.c.d``."""
    match = re.search(
        r"\b" + name + r"\s*=\s*\(\s*(\d+)\s*,\s*(\d+)\s*,\s*(\d+)\s*,\s*(\d+)\s*\)",
        text)
    if not match:
        return ""
    return ".".join(match.groups())


def check_details_file(text: str, source_name: str, four_expected: str,
                       errors: list, file_unreadable: bool) -> None:
    """The version resource's tuples and strings, checked against the app.

    Prints every value (or ``(missing)``) and records every mismatch against
    ``four_expected``; an unreadable file already recorded its single error,
    so nothing is reported twice for it. An existing empty file is NOT
    unreadable: every missing declaration is reported here.
    """
    if file_unreadable:
        for label in ("filevers", "prodvers", "FileVersion", "ProductVersion"):
            print(f"{source_name} {label}".ljust(40) + ": (missing)")
        return
    for name in ("filevers", "prodvers"):
        value = _tuple_value(text, name)
        print(f"{source_name} {name}".ljust(40) + f": {value or '(missing)'}")
        if not value:
            errors.append(f"{source_name}: {name} FixedFileInfo not found")
        elif value != four_expected:
            errors.append(f"{source_name}: {name} {value!r} != "
                          f"{four_expected!r} (from APP_VERSION)")
    for name in ("FileVersion", "ProductVersion"):
        value = _string_value(text, name)
        print(f"{source_name} {name}".ljust(40) + f": {value or '(missing)'}")
        if not value:
            errors.append(f"{source_name}: {name} StringStruct not found")
        elif value != four_expected:
            errors.append(f"{source_name}: {name} {value!r} != "
                          f"{four_expected!r} (from APP_VERSION)")


def check_versions() -> int:
    errors: list = []

    config_text = _read_release_file(ROOT / "src" / "config.py", errors,
                                     required="APP_VERSION")
    iss_text = _read_release_file(ROOT / "build" / "SetupScript.iss", errors,
                                  required="MyAppVersion")
    details_text = _read_release_file(ROOT / "build" / "details.txt", errors,
                                      required="FileVersion")
    updater_text = _read_release_file(
        ROOT / "build" / "updater_details.txt", errors,
        required="FileVersion")

    app_version_ = ""
    if config_text is not None:
        match = re.search(APP_VERSION_PATTERN, config_text)
        if not match:
            errors.append("src/config.py: APP_VERSION not found")
        else:
            app_version_ = match.group(1)

    iss_version = ""
    if iss_text is not None:
        match = re.search(r'#define\s+MyAppVersion\s+"(\d+\.\d+\.\d+)"',
                          iss_text)
        if not match:
            errors.append("build/SetupScript.iss: MyAppVersion not found")
        else:
            iss_version = match.group(1)

    expected_four = f"{app_version_}.0"

    print(f"src/config.py APP_VERSION        : {app_version_ or '(missing)'}")
    print(f"build/SetupScript.iss MyAppVersion: {iss_version or '(missing)'}")
    check_details_file(details_text, "build/details.txt", expected_four,
                       errors, file_unreadable=details_text is None)
    check_details_file(updater_text, "build/updater_details.txt",
                       expected_four, errors,
                       file_unreadable=updater_text is None)
    print()

    if app_version_ and iss_version != app_version_:
        errors.append(f"SetupScript.iss MyAppVersion {iss_version!r} "
                      f"!= APP_VERSION {app_version_!r}")

    if errors:
        print("VERSION MISMATCH - resolve before tagging the release:")
        for error in errors:
            print(f"  - {error}")
        return 1
    print("All version strings agree.")
    return 0


if __name__ == "__main__":
    sys.exit(check_versions())
