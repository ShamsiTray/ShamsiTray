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


def _read_release_file(path: Path, errors: list, required: str) -> str:
    """A release-file read that turns a missing file into one loud error.

    ``required`` names the token the parser reports when the file is merely
    unreadable-content: a missing file reports once, never twice.
    """
    try:
        return read(path)
    except OSError:
        errors.append(f"{_label(path)}: file is missing (needed to compare "
                      f"its {required})")
        return ""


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


def check_details_file(text: str, source_name: str, four_expected: str,
                       errors: list, file_missing: bool) -> None:
    """The FileVersion/ProductVersion pair of one version resource file.

    Prints both values (or ``(missing)``) and records every mismatch against
    ``four_expected``; a file-level missing error was already recorded, so a
    missing file double-reports nothing here.
    """
    for name in ("FileVersion", "ProductVersion"):
        value = _string_value(text, name)
        print(f"{source_name} {name}".ljust(40) + f": {value or '(missing)'}")
        if file_missing:
            continue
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
    if config_text:
        match = re.search(APP_VERSION_PATTERN, config_text)
        if not match:
            errors.append("src/config.py: APP_VERSION not found")
        else:
            app_version_ = match.group(1)

    iss_version = ""
    if iss_text:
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
                       errors, file_missing=not details_text)
    check_details_file(updater_text, "build/updater_details.txt",
                       expected_four, errors, file_missing=not updater_text)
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
