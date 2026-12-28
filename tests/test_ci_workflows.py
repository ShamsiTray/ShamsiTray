"""Static contract tests for the GitHub Actions workflow files.

The publish/feed PowerShell bodies are exercised under ``pwsh`` in
``test_release_workflow.py``; these tests pin the wiring those steps rely on:
immutable action pins, the CI/release split of the reusable build, and the
scheduled dependency audit staying outside pull-request gates.
"""
import re
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
WORKFLOWS = ROOT / ".github" / "workflows"

USES_LINE = re.compile(r"^\s*(?:-\s*)?uses:\s*(\S+)(?:\s+#\s*(\S.*))?$")
PINNED_REMOTE = re.compile(r"^[A-Za-z0-9_.-]+/[A-Za-z0-9_.-]+@[0-9a-f]{40}$")


def _workflow(name: str) -> str:
    return (WORKFLOWS / name).read_text(encoding="utf-8")


def _uses_entries(name: str) -> list[tuple[str, str | None]]:
    entries = []
    for line in _workflow(name).splitlines():
        match = USES_LINE.match(line)
        if match:
            entries.append((match.group(1), match.group(2)))
    return entries


def _all_uses_entries() -> list[tuple[str, str, str | None]]:
    return [
        (path.name, ref, comment)
        for path in sorted(WORKFLOWS.glob("*.yml"))
        for ref, comment in _uses_entries(path.name)
    ]


def test_every_remote_action_is_pinned_to_a_full_commit_sha_with_version_comment():
    entries = [
        (workflow, ref, comment)
        for workflow, ref, comment in _all_uses_entries()
        if not ref.startswith("./")
    ]
    assert entries, "expected workflows to reference remote actions"
    for workflow, ref, comment in entries:
        assert PINNED_REMOTE.match(ref), (
            f"{workflow}: action {ref!r} is not pinned to a 40-character commit SHA"
        )
        assert comment and re.fullmatch(r"v\d+", comment), (
            f"{workflow}: action {ref!r} needs a '# vN' comment naming its major tag"
        )


def test_local_workflow_references_stay_local_paths():
    locals_ = [
        ref for _, ref, _ in _all_uses_entries() if ref.startswith("./")
    ]
    assert locals_ and all(
        ref.startswith("./.github/workflows/") and ref.endswith(".yml")
        for ref in locals_
    )


def test_shared_actions_use_one_pin_across_workflows():
    seen: dict[str, str] = {}
    for workflow, ref, _ in _all_uses_entries():
        if ref.startswith("./"):
            continue
        action, sha = ref.split("@", 1)
        if action in seen:
            assert seen[action] == sha, (
                f"{workflow}: {action} is pinned to {sha}, other workflows use {seen[action]}"
            )
        else:
            seen[action] = sha
    assert {
        "actions/checkout",
        "actions/setup-python",
        "actions/download-artifact",
        "actions/upload-artifact",
    } <= set(seen)


def test_ci_calls_the_reusable_build_without_packaging():
    text = _workflow("ci.yml")
    assert "pull_request:" in text
    assert "push:" in text and "branches: [main]" in text
    assert "uses: ./.github/workflows/windows.yml" in text
    assert "package: false" in text
    assert "package: true" not in text
    assert "contents: read" in text


def test_windows_workflow_runs_every_gate_before_packaging():
    text = _workflow("windows.yml")
    assert "workflow_call:" in text
    assert "workflow_dispatch:" in text
    assert "package:" in text and "default: true" in text
    assert "type: boolean" in text
    for command in (
        "python build/check_versions.py",
        "python -m ruff check src/ tests/ run.py build/",
        "python -m pytest -q",
    ):
        assert command in text
    assert "needs: checks" in text
    assert "if: ${{ inputs.package }}" in text
    assert "contents: read" in text
    # Both artifacts boot through --self-check before the release assets leave
    # the runner: the portable bundle and the installed flavor.
    assert text.count("ArgumentList '--self-check'") == 2
    assert "portable.flag" in text
    # The installer build uses current stable Inno Setup 7, not Chocolatey's
    # older 6.7.1 package.
    assert "choco install innosetup" not in text
    assert "innosetup-7.1.1-x64.exe" in text
    assert "Inno Setup 7\\ISCC.exe" in text


def test_release_workflow_publishes_only_from_tags_and_feeds_after_publishing():
    text = _workflow("release.yml")
    assert 'tags: ["v*"]' in text
    assert "workflow_dispatch:" in text
    assert "default: true" in text
    assert "contents: write" in text
    assert "uses: ./.github/workflows/windows.yml" in text
    assert "package: true" in text
    assert "needs: [build, guard]" in text
    assert "startsWith(github.ref, 'refs/tags/')" in text
    assert "inputs.dry_run == false" in text
    assert "needs: publish" in text


def test_dependency_audit_is_scheduled_and_not_a_pull_request_gate():
    text = _workflow("audit.yml")
    triggers = text.split("\non:", 1)[1].split("\npermissions:", 1)[0]
    assert "schedule:" in triggers
    assert "cron:" in triggers
    assert "workflow_dispatch:" in triggers
    assert "pull_request" not in triggers
    assert "push:" not in triggers
    assert "contents: read" in text
    assert "python -m pip install pip-audit" in text
    assert "python -m pip_audit -r requirements.txt -r requirements-dev.txt" in text
