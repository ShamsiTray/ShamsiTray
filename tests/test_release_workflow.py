"""Behavioral tests for the release workflow's publish and feed jobs.

The workflow's PowerShell steps are extracted from ``.github/workflows/release.yml``
and run under ``pwsh`` with a fake ``gh`` on PATH. The feed job additionally
uses real local Git repositories so the fetch/reset/commit/push path is
exercised against an actual remote.
"""
import hashlib
import json
import os
import shutil
import subprocess
import sys
from pathlib import Path
from types import SimpleNamespace

import pytest

ROOT = Path(__file__).resolve().parent.parent
WORKFLOW = ROOT / ".github" / "workflows" / "release.yml"
VERSION = "1.2.3"
TAG = f"v{VERSION}"
REPO = "ShamsiTray/ShamsiTray"
PUBLISH_STEP = "Publish the release"
FEED_STEP = "Build and commit update.json from the published release"


def _require_windows_tools():
    if os.name != "nt":
        pytest.skip("the release workflow tests exercise PowerShell on Windows")
    pwsh = shutil.which("pwsh")
    if not pwsh:
        pytest.skip("pwsh is not installed")
    if not shutil.which("git"):
        pytest.skip("git is not installed")
    return pwsh


def _workflow_step_script(step_name: str) -> str:
    lines = WORKFLOW.read_text(encoding="utf-8").splitlines()
    marker = f"- name: {step_name}"
    try:
        start = next(i for i, line in enumerate(lines)
                     if line.strip() == marker)
    except StopIteration:
        raise AssertionError(f"workflow step not found: {step_name}")
    run_index = None
    for index in range(start + 1, len(lines)):
        if lines[index].strip().startswith("- name:"):
            break
        if lines[index].strip() == "run: |":
            run_index = index
            break
    assert run_index is not None, f"step {step_name!r} has no run block"
    run_indent = len(lines[run_index]) - len(lines[run_index].lstrip())
    body = []
    body_indent = None
    for line in lines[run_index + 1:]:
        if not line.strip():
            body.append("")
            continue
        indent = len(line) - len(line.lstrip())
        if indent <= run_indent:
            break
        if body_indent is None:
            body_indent = indent
        body.append(line[body_indent:] if indent >= body_indent else line[indent:])
    while body and not body[-1]:
        body.pop()
    return "\n".join(body) + "\n"


def _run_pwsh(script_path: Path, cwd: Path, env: dict, timeout: int = 90):
    pwsh = _require_windows_tools()
    return subprocess.run(
        [pwsh, "-NoLogo", "-NoProfile", "-NonInteractive", "-File",
         str(script_path)],
        cwd=str(cwd), env=env, capture_output=True, text=True,
        encoding="utf-8", errors="replace", timeout=timeout)


@pytest.fixture
def fake_gh(tmp_path):
    bin_dir = tmp_path / "fake-bin"
    bin_dir.mkdir()
    fake_py = Path(__file__).resolve().parent / "fake_gh.py"
    cmd = bin_dir / "gh.cmd"
    cmd.write_text(
        "@echo off\r\n"
        f'"{sys.executable}" "{fake_py}" %*\r\n'
        "exit /b %ERRORLEVEL%\r\n",
        encoding="utf-8",
    )
    return bin_dir


def _base_env(fake_gh: Path, state_path: Path) -> dict:
    env = os.environ.copy()
    env["PATH"] = str(fake_gh) + os.pathsep + env.get("PATH", "")
    env["FAKE_GH_STATE"] = str(state_path)
    env["GH_TOKEN"] = "test-token"
    env["GITHUB_REPOSITORY"] = REPO
    env["PYTHONIOENCODING"] = "utf-8"
    env["PYTHONUTF8"] = "1"
    return env


def _write_state(path: Path, **overrides) -> None:
    state = {
        "release_exists": True,
        "assets": [],
        "body": "",
        "upload_mode": "ok",
        "calls": [],
    }
    state.update(overrides)
    path.write_text(json.dumps(state), encoding="utf-8")


def _read_state(path: Path) -> dict:
    return json.loads(path.read_text(encoding="utf-8"))


def _file_asset(path: Path) -> dict:
    data = path.read_bytes()
    return {
        "name": path.name,
        "size": len(data),
        "digest": "sha256:" + hashlib.sha256(data).hexdigest(),
    }


def _norm(path) -> str:
    return os.path.normcase(os.path.normpath(str(Path(path).resolve())))


def _upload_invocation(calls):
    uploads = [call for call in calls if call[:2] == ["release", "upload"]]
    assert len(uploads) == 1, uploads
    call = uploads[0]
    tag, paths, flags = call[2], [], set()
    index = 3
    while index < len(call):
        token = call[index]
        if token == "--repo":
            flags.add(token)
            index += 2
        elif token.startswith("--"):
            flags.add(token)
            index += 1
        else:
            paths.append(token)
            index += 1
    return tag, paths, flags


@pytest.fixture
def publish_stage(tmp_path, fake_gh):
    dist = tmp_path / "dist"
    dist.mkdir()
    installer = dist / f"ShamsiTraySetup-{VERSION}.exe"
    installer.write_bytes(b"installer-build-bytes")
    portable = dist / f"ShamsiTrayPortable-{VERSION}.zip"
    portable.write_bytes(b"portable-build-bytes")
    runner_temp = tmp_path / "runner-temp"
    runner_temp.mkdir()
    (runner_temp / "body.md").write_text("Release notes\n", encoding="utf-8")
    state_path = tmp_path / "gh-state.json"
    script_path = tmp_path / "publish-step.ps1"
    script_path.write_text(_workflow_step_script(PUBLISH_STEP),
                           encoding="utf-8")
    env = _base_env(fake_gh, state_path)
    env["GITHUB_REF_NAME"] = TAG
    env["RUNNER_TEMP"] = str(runner_temp)
    stage = SimpleNamespace(
        root=tmp_path,
        installer=installer,
        portable=portable,
        state_path=state_path,
        script_path=script_path,
        env=env,
        write_state=lambda **kw: _write_state(state_path, **kw),
        read_state=lambda: _read_state(state_path),
        run=lambda: _run_pwsh(script_path, tmp_path, env),
        assets=lambda: [_file_asset(installer), _file_asset(portable)],
    )
    return stage


def test_publish_accepts_existing_assets_only_when_name_size_and_digest_match(
        publish_stage):
    publish_stage.write_state(assets=publish_stage.assets())

    result = publish_stage.run()

    assert result.returncode == 0, result.stderr
    assert "already exists with both verified assets" in result.stdout
    calls = publish_stage.read_state()["calls"]
    assert [call[:2] for call in calls] == [
        ["release", "view"],
        ["release", "view"],
    ]
    assert "--json" in calls[1]


def test_publish_treats_a_differently_cased_asset_name_as_missing(
        publish_stage):
    """GitHub asset names are case-sensitive here: a lowercase spelling is
    not the built installer and must be replaced/uploaded under its real name."""
    installer_asset = _file_asset(publish_stage.installer)
    wrong_case = dict(installer_asset, name=installer_asset["name"].lower())
    publish_stage.write_state(
        assets=[wrong_case, _file_asset(publish_stage.portable)])

    result = publish_stage.run()

    assert result.returncode == 0, result.stderr
    state = publish_stage.read_state()
    tag, paths, flags = _upload_invocation(state["calls"])
    assert tag == TAG
    assert "--clobber" in flags
    assert [_norm(p) for p in paths] == [_norm(publish_stage.installer)]
    expected = publish_stage.assets()[0]
    assert any(asset["name"] == expected["name"]
               and asset["digest"] == expected["digest"]
               for asset in state["assets"])


def test_publish_replaces_assets_whose_digest_or_size_differs(
        publish_stage):
    installer_asset = _file_asset(publish_stage.installer)
    portable_asset = _file_asset(publish_stage.portable)
    stale_installer = dict(installer_asset,
                           digest="sha256:" + "00" * 32)
    stale_portable = dict(portable_asset, size=portable_asset["size"] + 1)
    publish_stage.write_state(
        assets=[stale_installer, stale_portable])

    result = publish_stage.run()

    assert result.returncode == 0, result.stderr
    state = publish_stage.read_state()
    tag, paths, flags = _upload_invocation(state["calls"])
    assert tag == TAG
    assert "--clobber" in flags
    assert {_norm(p) for p in paths} == {
        _norm(publish_stage.installer),
        _norm(publish_stage.portable),
    }
    assert {asset["name"]: asset for asset in state["assets"]} == {
        asset["name"]: asset for asset in publish_stage.assets()
    }


def test_publish_accepts_a_failed_upload_when_the_release_now_verifies(
        publish_stage):
    """Another actor can complete the release while our upload is failing:
    re-reading the release and finding both exact files accepts it anyway."""
    expected = publish_stage.assets()
    publish_stage.write_state(
        assets=[],
        upload_mode="fail_after_complete",
        complete_assets=expected,
    )

    result = publish_stage.run()

    assert result.returncode == 0, result.stderr
    assert "verified assets despite upload" in result.stdout
    state = publish_stage.read_state()
    assert [call[:2] for call in state["calls"]] == [
        ["release", "view"],
        ["release", "view"],
        ["release", "upload"],
        ["release", "view"],
    ]
    assert state["assets"] == expected


def test_publish_fails_loudly_when_the_upload_fails_and_assets_stay_wrong(
        publish_stage):
    installer_asset = _file_asset(publish_stage.installer)
    publish_stage.write_state(
        assets=[installer_asset],
        upload_mode="fail",
    )

    result = publish_stage.run()

    combined = result.stdout + result.stderr
    assert result.returncode != 0
    assert "missing or mismatched assets" in combined
    assert "them failed (1)" in combined


def test_publish_verifies_and_repairs_assets_after_creating_a_new_release(
        publish_stage):
    """A freshly created release is re-read and verified before the feed job
    can copy its remote asset metadata."""
    publish_stage.write_state(release_exists=False, assets=[],
                              create_mode="mismatch")

    result = publish_stage.run()

    assert result.returncode == 0, result.stderr
    state = publish_stage.read_state()
    assert [call[:2] for call in state["calls"]] == [
        ["release", "view"],
        ["release", "create"],
        ["release", "view"],
        ["release", "upload"],
        ["release", "view"],
    ]
    tag, paths, flags = _upload_invocation(state["calls"])
    assert tag == TAG
    assert "--clobber" in flags
    assert [_norm(p) for p in paths] == [_norm(publish_stage.installer)]
    assert {asset["name"]: asset for asset in state["assets"]} == {
        asset["name"]: asset for asset in publish_stage.assets()}


# --- the feed job -----------------------------------------------------------

def _git(args, cwd) -> str:
    result = subprocess.run(
        ["git", "-c", "core.autocrlf=false", *args],
        cwd=str(cwd), capture_output=True, text=True, encoding="utf-8",
        errors="replace", timeout=30)
    assert result.returncode == 0, (
        f"git {' '.join(args)} failed:\n{result.stdout}\n{result.stderr}")
    return result.stdout.strip()


def _init_remote(tmp_path: Path, files: dict):
    bare = tmp_path / "origin.git"
    _git(["init", "--bare", "--initial-branch=main", str(bare)], tmp_path)
    seed = tmp_path / "seed"
    seed.mkdir()
    _git(["init", "--initial-branch=main"], seed)
    _git(["config", "user.name", "Test"], seed)
    _git(["config", "user.email", "test@example.com"], seed)
    for name, content in files.items():
        (seed / name).write_text(content, encoding="utf-8", newline="\n")
    _git(["add", "-A"], seed)
    _git(["commit", "-m", "seed main"], seed)
    _git(["remote", "add", "origin", str(bare)], seed)
    _git(["push", "origin", "main"], seed)

    checkout = tmp_path / "checkout"
    checkout.mkdir()
    _git(["init", "--initial-branch=main"], checkout)
    _git(["config", "core.autocrlf", "false"], checkout)
    _git(["remote", "add", "origin", str(bare)], checkout)
    _git(["fetch", "origin", "main"], checkout)
    _git(["checkout", "-B", "main", "origin/main"], checkout)
    return bare, seed, checkout


def _bare_ref(bare: Path, ref: str) -> str:
    return _git(["--git-dir", str(bare), "rev-parse", ref], bare.parent)


def _bare_file(bare: Path, ref_path: str) -> str:
    return _git(["--git-dir", str(bare), "show", ref_path], bare.parent)


def _seed_feed_release(state_path):
    assets = [
        {
            "name": "ShamsiTraySetup-1.5.0.exe",
            "size": 30644236,
            "digest": "sha256:" + "aa" * 32,
        },
        {
            "name": "ShamsiTrayPortable-1.5.0.zip",
            "size": 4096,
            "digest": "sha256:" + "bb" * 32,
        },
    ]
    _write_state(
        state_path,
        release_exists=True,
        body="Release notes for v1.5.0",
        assets=assets,
    )
    return assets


def _feed_env(fake_gh: Path, state_path: Path, tag: str) -> dict:
    env = _base_env(fake_gh, state_path)
    env["GITHUB_REF_NAME"] = tag
    return env


def _feed_script(tmp_path: Path) -> Path:
    script = tmp_path / "feed-step.ps1"
    script.write_text(_workflow_step_script(FEED_STEP), encoding="utf-8")
    return script


def test_feed_publishes_on_fresh_main_even_after_remote_advanced(
        tmp_path, fake_gh):
    """The feed commit is built on the latest origin/main: an intervening
    commit since checkout must not turn the push into a non-fast-forward."""
    old_feed = {
        "schema": 1,
        "tag": "v1.4.0",
        "notes": "old",
        "assets": [{
            "name": "ShamsiTraySetup-1.4.0.exe",
            "size": 1,
            "sha256": "cc" * 32,
        }],
    }
    bare, seed, checkout = _init_remote(tmp_path, {
        "README.md": "repo\n",
        "update.json": json.dumps(old_feed) + "\n",
    })
    (seed / "later.txt").write_text("landed after checkout\n",
                                    encoding="utf-8", newline="\n")
    _git(["add", "later.txt"], seed)
    _git(["commit", "-m", "advance main"], seed)
    _git(["push", "origin", "main"], seed)
    advanced = _bare_ref(bare, "main")
    assert _git(["-C", str(checkout), "rev-parse", "HEAD"], checkout) != (
        advanced)

    state_path = tmp_path / "gh-state.json"
    released_assets = _seed_feed_release(state_path)
    script = _feed_script(tmp_path)
    result = _run_pwsh(
        script, checkout, _feed_env(fake_gh, state_path, "v1.5.0"))

    assert result.returncode == 0, result.stderr
    assert "Published update.json for v1.5.0." in result.stdout
    head = _bare_ref(bare, "main")
    assert head != advanced
    assert _bare_ref(bare, "main^") == advanced
    assert _bare_file(bare, "main:later.txt") == "landed after checkout"
    feed = json.loads(_bare_file(bare, "main:update.json"))
    assert feed == {
        "schema": 1,
        "tag": "v1.5.0",
        "notes": "Release notes for v1.5.0",
        "assets": [{
            "name": asset["name"],
            "size": asset["size"],
            "sha256": asset["digest"].split(":", 1)[1],
        } for asset in released_assets],
    }


def test_feed_retries_a_rejected_push_on_top_of_latest_main(
        tmp_path, fake_gh):
    """A transient push rejection is retried from a fresh fetch/reset and
    lands on main without needing an operator rerun."""
    bare, _seed, checkout = _init_remote(tmp_path, {
        "README.md": "repo\n",
    })
    marker = tmp_path / "first-push-attempted"
    hook = bare / "hooks" / "pre-receive"
    marker_path = marker.as_posix().replace("'", "'\\''")
    hook.write_text(
        "#!/bin/sh\n"
        f"if [ ! -f '{marker_path}' ]; then\n"
        f"  touch '{marker_path}'\n"
        "  echo 'simulated transient push rejection' >&2\n"
        "  exit 1\n"
        "fi\n"
        "exit 0\n",
        encoding="utf-8", newline="\n",
    )
    os.chmod(hook, 0o755)

    state_path = tmp_path / "gh-state.json"
    _seed_feed_release(state_path)
    script = _feed_script(tmp_path)
    # Keep the retry behavior intact while avoiding the multi-second backoff.
    original = script.read_text(encoding="utf-8")
    fast = original.replace("$retryDelaysSeconds = @(2, 4, 8, 16)",
                            "$retryDelaysSeconds = @(0, 0, 0, 0)")
    assert fast != original
    script.write_text(fast, encoding="utf-8")
    result = _run_pwsh(
        script, checkout, _feed_env(fake_gh, state_path, "v1.5.0"))

    assert result.returncode == 0, result.stderr
    assert "Attempt 1/5 did not publish update.json" in result.stdout
    assert "Published update.json for v1.5.0." in result.stdout
    assert marker.is_file()
    feed = json.loads(_bare_file(bare, "main:update.json"))
    assert feed["tag"] == "v1.5.0"


def test_feed_never_replaces_a_newer_feed_already_on_main(
        tmp_path, fake_gh):
    newer_feed = {
        "schema": 1,
        "tag": "v2.0.0",
        "notes": "newer",
        "assets": [{
            "name": "ShamsiTraySetup-2.0.0.exe",
            "size": 1,
            "sha256": "dd" * 32,
        }],
    }
    bare, _seed, checkout = _init_remote(tmp_path, {
        "README.md": "repo\n",
        "update.json": json.dumps(newer_feed) + "\n",
    })
    before = _bare_ref(bare, "main")

    state_path = tmp_path / "gh-state.json"
    _seed_feed_release(state_path)
    script = _feed_script(tmp_path)
    result = _run_pwsh(
        script, checkout, _feed_env(fake_gh, state_path, "v1.5.0"))

    assert result.returncode == 0, result.stderr
    assert ("already names newer v2.0.0; leaving it instead of v1.5.0."
            in result.stdout)
    assert _bare_ref(bare, "main") == before
    assert json.loads(_bare_file(bare, "main:update.json")) == newer_feed
