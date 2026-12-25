"""Derive the update-test repository: a disposable copy of this app that
updates from itself.

    python build/make_update_test_repo.py --slug me/ShamsiTray-UpdateTest \
        --out ..\\ShamsiTray-UpdateTest [--create-repo --confirm-public-repo]

Why a derived repository at all: the update check is pinned to GitHub over
TLS (core/update_checker.is_safe_download_url), so a local HTTP mock can never
stand in for a release. The only honest rehearsal is a real repository with
real release assets and real digests - which means the build under test must
ASK that repository for updates. Two edits make this copy do that:

1. ``Config.UPDATE_REPO_SLUG`` - every update endpoint derives from it, so one
   line moves the whole update traffic.
2. The app's identity (``ShamsiTrayTest`` by default): a separate exe name,
   data dir, autostart Run value, single-instance lock and installer AppId.
   Without it the test build would contend with a real install for its lock,
   hijack its Run key, and let its installer upgrade the real one.

The copy is generated from a COMMIT (``git archive HEAD``), because that is
what a CI checkout sees; uncommitted work in the source repository cannot
leak into it. Every rewrite is counted and verified, so when the app moves
and a pattern no longer matches, this script fails loudly instead of
producing a half-renamed build.
"""
import argparse
import io
import shutil
import subprocess
import sys
import tarfile
import uuid
from dataclasses import dataclass
from pathlib import Path
from typing import Optional, Sequence

ROOT = Path(__file__).resolve().parent.parent

DEFAULT_APP_NAME = "ShamsiTrayTest"


@dataclass(frozen=True)
class Rewrite:
    """One exact-text substitution, expected to land ``count`` times."""

    path: str
    old: str
    new: str
    count: int = 1


def rewrites_for(slug: str, name: str) -> list:
    """Every substitution that turns this app into a self-hosting test copy."""
    # A stable AppId per test repository: regenerating the same slug must not
    # mint a second installer identity (that would let one test build install
    # beside the previous one instead of upgrading it - exactly the behavior
    # the installed-flavor update test is about).
    app_id = str(uuid.uuid5(uuid.NAMESPACE_URL,
                            f"https://github.com/{slug}")).upper()
    repo_url = f"https://github.com/{slug}"
    return [
        # --- who the builds update FROM -------------------------------------
        Rewrite("src/config.py",
                'UPDATE_REPO_SLUG = "ShamsiTray/ShamsiTray"',
                f'UPDATE_REPO_SLUG = "{slug}"'),
        # --- who the builds ARE ---------------------------------------------
        Rewrite("src/config.py",
                'APP_NAME = "ShamsiTray"',
                f'APP_NAME = "{name}"'),
        Rewrite("src/portable_common.py",
                'APP_EXE_NAME = "ShamsiTray.exe"',
                f'APP_EXE_NAME = "{name}.exe"'),
        # --- the freeze's exe name (must match APP_EXE_NAME) -----------------
        Rewrite("build/PyinstallerConfig.json",
                '"value": "ShamsiTray"',
                f'"value": "{name}"'),
        # --- exe properties --------------------------------------------------
        Rewrite("build/details.txt",
                "StringStruct('FileDescription', 'ShamsiTray')",
                f"StringStruct('FileDescription', '{name}')"),
        Rewrite("build/details.txt",
                "StringStruct('OriginalFilename', 'ShamsiTray.exe')",
                f"StringStruct('OriginalFilename', '{name}.exe')"),
        Rewrite("build/details.txt",
                "StringStruct('ProductName', 'ShamsiTray')",
                f"StringStruct('ProductName', '{name}')"),
        Rewrite("build/updater_details.txt",
                "StringStruct('FileDescription', 'ShamsiTray Updater')",
                f"StringStruct('FileDescription', '{name} Updater')"),
        Rewrite("build/updater_details.txt",
                "StringStruct('ProductName', 'ShamsiTray')",
                f"StringStruct('ProductName', '{name}')"),
        # --- the installer ---------------------------------------------------
        Rewrite("build/SetupScript.iss",
                '#define MyAppName      "ShamsiTray"',
                f'#define MyAppName      "{name}"'),
        Rewrite("build/SetupScript.iss",
                '#define MyAppExeName   "ShamsiTray.exe"',
                f'#define MyAppExeName   "{name}.exe"'),
        Rewrite("build/SetupScript.iss",
                "AppId={{0A346829-B64E-488A-84B0-9D4D97BDBE84}",
                "AppId={{" + app_id + "}"),
        Rewrite("build/SetupScript.iss",
                "{localappdata}\\ShamsiTray",
                "{localappdata}\\" + name,
                count=2),
        Rewrite("build/SetupScript.iss",
                "'Software\\ShamsiTray'",
                f"'Software\\{name}'"),
        Rewrite("build/SetupScript.iss",
                "AppPublisherURL=https://github.com/ShamsiTray/ShamsiTray",
                f"AppPublisherURL={repo_url}"),
        Rewrite("build/SetupScript.iss",
                "AppSupportURL=https://github.com/ShamsiTray/ShamsiTray/issues",
                f"AppSupportURL={repo_url}/issues"),
        Rewrite("build/SetupScript.iss",
                "AppUpdatesURL=https://github.com/ShamsiTray/ShamsiTray/releases/latest",
                f"AppUpdatesURL={repo_url}/releases/latest"),
        # --- the assertions that pin the product's own name ------------------
        # The copy runs the same suite in its own CI, and these five lines are
        # the ones that hard-code the identity the rewrites above just moved.
        Rewrite("tests/test_config.py",
                'assert APP_CONFIG.APP_NAME == "ShamsiTray"',
                f'assert APP_CONFIG.APP_NAME == "{name}"'),
        Rewrite("tests/test_installer_script.py",
                'assert \'DestDir: "{localappdata}\\\\ShamsiTray"\' in seed',
                f'assert \'DestDir: "{{localappdata}}\\\\{name}"\' in seed'),
        Rewrite("tests/test_portable_common.py",
                'assert pc.APP_EXE_NAME == "ShamsiTray.exe"',
                f'assert pc.APP_EXE_NAME == "{name}.exe"'),
        Rewrite("tests/test_package_portable.py",
                'match="ShamsiTray.exe"',
                f'match="{name}.exe"'),
        Rewrite("tests/test_f12_wording_and_data.py",
                'archive.writestr("ShamsiTray.exe", b"stub")',
                'archive.writestr(pc.APP_EXE_NAME, b"stub")'),
    ]


class DeriveError(Exception):
    """A derivation that cannot be trusted; nothing is pushed."""


def export_tree(dest: Path, from_worktree: bool = False) -> None:
    """Fill ``dest`` from the source repository's HEAD (or its working tree)."""
    if from_worktree:
        _copy_worktree(dest)
        return
    archive = subprocess.run(
        ["git", "-C", str(ROOT), "archive", "--format=tar", "HEAD"],
        check=False, capture_output=True)
    if archive.returncode != 0:
        raise DeriveError(
            "git archive failed: " + archive.stderr.decode(
                "utf-8", "replace").strip())
    dest.mkdir(parents=True, exist_ok=True)
    with tarfile.open(fileobj=io.BytesIO(archive.stdout)) as tar:
        tar.extractall(dest, filter="data")


# Never copied from a working tree: build products, caches and the repository
# itself. A derived copy must look like a checkout, not like this machine.
_WORKTREE_SKIP_TOP = (
    ".git", "output", "dist", "__pycache__", ".venv", "venv",
    ".ruff_cache", ".pytest_cache", ".mypy_cache",
    "build/pyi-work", "build/pyi-spec",
)


def _is_within(path: Path, parent: Path) -> bool:
    try:
        path.resolve().relative_to(parent.resolve())
    except ValueError:
        return False
    return True


def _copy_worktree(dest: Path) -> None:
    """Copy the working tree, minus build products and caches."""
    if _is_within(dest, ROOT):
        raise DeriveError(
            f"destination {dest} is inside the source working tree {ROOT}; "
            "choose a folder outside the repository")
    dest.mkdir(parents=True, exist_ok=True)
    for source in ROOT.rglob("*"):
        relative = source.relative_to(ROOT).as_posix()
        if any(relative == skip or relative.startswith(skip + "/")
               for skip in _WORKTREE_SKIP_TOP):
            continue
        if "__pycache__" in relative or relative.endswith(".pyc"):
            continue
        target = dest / relative
        if source.is_dir():
            target.mkdir(parents=True, exist_ok=True)
        else:
            target.parent.mkdir(parents=True, exist_ok=True)
            shutil.copy2(source, target)


def apply_rewrites(dest: Path, rewrites: Sequence[Rewrite]) -> None:
    """Apply every rewrite; a pattern that no longer matches is a failure."""
    for rewrite in rewrites:
        path = dest / rewrite.path
        try:
            text = path.read_text(encoding="utf-8")
        except OSError as e:
            raise DeriveError(f"cannot read {rewrite.path}: {e}") from e
        found = text.count(rewrite.old)
        if found != rewrite.count:
            raise DeriveError(
                f"{rewrite.path}: expected {rewrite.count} occurrence(s) of "
                f"{rewrite.old!r}, found {found}. The app has moved on and "
                "this derivation would leave a half-renamed build behind.")
        path.write_text(text.replace(rewrite.old, rewrite.new),
                        encoding="utf-8")


def init_repository(dest: Path, app_name: str) -> None:
    """Commit the derived tree as one initial commit on ``main``."""
    def git(*args: str) -> None:
        result = subprocess.run(["git", "-C", str(dest), *args],
                                check=False, capture_output=True, text=True)
        if result.returncode != 0:
            raise DeriveError(
                f"git {' '.join(args)} failed: "
                f"{(result.stderr or result.stdout).strip()}")

    git("init", "-b", "main")
    git("add", "-A")
    git("-c", "user.name=ShamsiTray Test Repo",
        "-c", "user.email=update-test@example.invalid",
        "commit", "-m",
        f"chore: derive {app_name} from ShamsiTray for update testing")


def create_remote(dest: Path, slug: str) -> None:
    """Create the PUBLIC GitHub repository and push the derived commit.

    The generated copy reads the releases API and update feed without
    credentials, so a private repository would leave every update check
    unable to discover its releases.
    """
    result = subprocess.run(
        ["gh", "repo", "create", slug, "--public", "--source", str(dest),
         "--remote", "origin", "--push"],
        check=False, capture_output=True, text=True)
    if result.returncode != 0:
        raise DeriveError(
            f"gh repo create failed: {(result.stderr or result.stdout).strip()}")


def _next_steps(slug: str, app_name: str) -> str:
    repo = f"https://github.com/{slug}"
    return f"""
Derived {app_name} for {slug}.

The copy updates from itself (Config.UPDATE_REPO_SLUG) and owns its own
identity, so it cannot collide with a real ShamsiTray install.

Rehearse an update, in this order (see AGENTS.md section 4 for how the
pipeline and the identity rewrite work):

1. Baseline release - the version the test copy starts at
     git push -u origin main
     git tag -a v1.4.0 -m "Baseline" && git push origin v1.4.0
   The tag push builds, smoke-tests and publishes it:
     {repo}/actions

2. Install the baseline (installed flavor)
     {repo}/releases  ->  ShamsiTraySetup-1.4.0.exe
   Or reuse the portable flavor instead:
     ShamsiTrayPortable-1.4.0.zip, extracted anywhere

3. Ship an update
     # bump APP_VERSION in src/config.py, SetupScript.iss,
     # build/details.txt and build/updater_details.txt, then:
     python build/check_versions.py
     git commit -am "chore: bump to 1.4.1"
     git tag -a v1.4.1 -m "Update" && git push && git push origin v1.4.1

4. In the installed copy: tray menu -> the update-check row, then take the
   offered download. In the portable copy the same press stages the zip and
   swaps the tree. Either way the app should be on 1.4.1 afterwards.

A dry run of the pipeline (build + smoke test, no release) is the release
workflow's manual dispatch with dry_run left on:
     gh workflow run release.yml --ref main
"""


def main(argv: Optional[Sequence[str]] = None) -> int:
    parser = argparse.ArgumentParser(
        description="Generate the derived update-test repository.")
    parser.add_argument("--slug", required=True,
                        help="GitHub repository to point the copy at, "
                             "owner/name")
    parser.add_argument("--out", type=Path, required=True,
                        help="an empty (or absent) folder to generate into")
    parser.add_argument("--name", default=DEFAULT_APP_NAME,
                        help=f"the copy's app name (default: {DEFAULT_APP_NAME})")
    parser.add_argument("--from-worktree", action="store_true",
                        help="copy the working tree instead of HEAD (for "
                             "iterating on this script; a CI checkout only ever "
                             "sees commits, so this is not the shape a release "
                             "is rehearsed from)")
    parser.add_argument("--create-repo", action="store_true",
                        help="also create the PUBLIC GitHub repository and push")
    parser.add_argument("--confirm-public-repo", action="store_true",
                        help="confirm the created repository is public (the "
                             "test app reads GitHub without credentials)")
    args = parser.parse_args(argv)

    slug = args.slug.strip().strip("/")
    if slug.count("/") != 1:
        print(f"--slug must be owner/name, got {args.slug!r}", file=sys.stderr)
        return 2
    if args.create_repo and not args.confirm_public_repo:
        print("--create-repo requires --confirm-public-repo: the generated "
              "copy reads GitHub without credentials, so the repository must "
              "be public", file=sys.stderr)
        return 2
    dest = args.out.resolve()
    if dest.exists() and any(dest.iterdir()):
        print(f"{dest} is not empty; refusing to generate into it",
              file=sys.stderr)
        return 2

    try:
        export_tree(dest, from_worktree=args.from_worktree)
        apply_rewrites(dest, rewrites_for(slug, args.name))
        init_repository(dest, args.name)
        if args.create_repo:
            create_remote(dest, slug)
    except DeriveError as e:
        print(f"DERIVATION FAILED: {e}", file=sys.stderr)
        if dest.exists() and not args.create_repo:
            # Leave nothing half-derived behind; the failure message above is
            # the whole report.
            shutil.rmtree(dest, ignore_errors=True)
        return 1

    print(_next_steps(slug, args.name))
    return 0


if __name__ == "__main__":
    sys.exit(main())
