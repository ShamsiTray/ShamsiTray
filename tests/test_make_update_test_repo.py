"""Tests for build/make_update_test_repo.py - the derived repository that
rehearses a real update (see AGENTS.md section 4).

The generator's whole value is that it fails loudly instead of producing a
half-renamed build, so the important test is the boring one: every rewrite it
declares still matches the real tree, exactly as many times as it claims. That
turns "the app moved on" from a broken rehearsal into a red test.
"""
import subprocess
import sys
from pathlib import Path

import pytest

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT / "build"))
import make_update_test_repo as gen  # noqa: E402

SLUG = "someone/ShamsiTray-UpdateTest"
NAME = "ShamsiTrayTest"


def test_every_rewrite_still_matches_the_real_tree():
    """The staleness gate: each (path, old) pair must occur exactly ``count``
    times today. A mismatch means the app's own text moved and the derivation
    would leave a build that updates from the wrong repo or wears half an
    identity.

    It guards the upstream tree only: a derived copy is already rewritten, and
    the generator is not meant to run on its own output."""
    source = (ROOT / "src" / "config.py").read_text(encoding="utf-8")
    if 'UPDATE_REPO_SLUG = "ShamsiTray/ShamsiTray"' not in source:
        pytest.skip("a derived update-test copy: its rewrites have already run")

    stale = []
    for rewrite in gen.rewrites_for(SLUG, NAME):
        path = ROOT / rewrite.path
        assert path.is_file(), f"{rewrite.path} has moved or gone"
        found = path.read_text(encoding="utf-8").count(rewrite.old)
        if found != rewrite.count:
            stale.append(f"{rewrite.path}: {rewrite.old!r} found {found}, "
                         f"expected {rewrite.count}")

    assert not stale, "the update-test derivation is stale:\n" + "\n".join(stale)


def test_the_rewrites_move_the_endpoints_and_the_identity():
    rewrites = gen.rewrites_for(SLUG, NAME)
    applied = {r.old: r.new for r in rewrites}

    assert applied['UPDATE_REPO_SLUG = "ShamsiTray/ShamsiTray"'] == (
        f'UPDATE_REPO_SLUG = "{SLUG}"')
    assert applied['APP_NAME = "ShamsiTray"'] == f'APP_NAME = "{NAME}"'
    assert applied['APP_EXE_NAME = "ShamsiTray.exe"'] == (
        f'APP_EXE_NAME = "{NAME}.exe"')
    # The freeze's exe stem is APP_EXE_NAME's stem, or the updater's
    # postcondition (the live exe's version) would look at another file.
    assert applied['"value": "ShamsiTray"'] == f'"value": "{NAME}"'
    assert applied[
        'assert \'DestDir: "{localappdata}\\\\ShamsiTray"\' in seed'
    ] == f'assert \'DestDir: "{{localappdata}}\\\\{NAME}"\' in seed'


def test_the_installer_identity_is_derived_per_slug_but_stable():
    """Regenerating the same slug must not mint a second AppId: a test build
    that installs beside the previous one instead of upgrading it is exactly
    the installed-flavor update path this repository exists to exercise."""
    first = [r for r in gen.rewrites_for(SLUG, NAME) if "AppId" in r.old][0]
    again = [r for r in gen.rewrites_for(SLUG, NAME) if "AppId" in r.old][0]
    other = [r for r in gen.rewrites_for("other/repo", NAME)
             if "AppId" in r.old][0]

    assert first.new == again.new
    assert first.new != other.new
    assert first.new.startswith("AppId={{")
    assert first.new.endswith("}")


def test_every_rewrite_changes_its_text():
    for rewrite in gen.rewrites_for(SLUG, NAME):
        assert rewrite.old != rewrite.new, rewrite.path


def test_apply_rewrites_lands_every_substitution(tmp_path):
    (tmp_path / "a.txt").write_text("one two one", encoding="utf-8")
    (tmp_path / "b.txt").write_text("three", encoding="utf-8")
    rewrites = [
        gen.Rewrite("a.txt", "one", "ONE", count=2),
        gen.Rewrite("b.txt", "three", "THREE"),
    ]

    gen.apply_rewrites(tmp_path, rewrites)

    assert (tmp_path / "a.txt").read_text(encoding="utf-8") == "ONE two ONE"
    assert (tmp_path / "b.txt").read_text(encoding="utf-8") == "THREE"


def test_apply_rewrites_refuses_a_pattern_that_moved(tmp_path):
    (tmp_path / "a.txt").write_text("something else", encoding="utf-8")

    with pytest.raises(gen.DeriveError, match="expected 1 occurrence"):
        gen.apply_rewrites(tmp_path, [gen.Rewrite("a.txt", "one", "ONE")])

    # Nothing was written: the refusal happens before the substitution.
    assert (tmp_path / "a.txt").read_text(encoding="utf-8") == "something else"


def test_apply_rewrites_refuses_a_wrong_count(tmp_path):
    (tmp_path / "a.txt").write_text("one one", encoding="utf-8")

    with pytest.raises(gen.DeriveError, match="found 2"):
        gen.apply_rewrites(tmp_path, [gen.Rewrite("a.txt", "one", "ONE")])


def test_apply_rewrites_refuses_a_missing_file(tmp_path):
    with pytest.raises(gen.DeriveError, match="cannot read"):
        gen.apply_rewrites(tmp_path, [gen.Rewrite("gone.txt", "x", "y")])


def test_a_working_tree_copy_never_carries_build_products_or_the_repository():
    """A derived copy must look like a checkout. Copying ``output/`` would put
    yesterday's freeze inside today's repository, and ``.git`` would carry the
    original history into it."""
    skips = gen._WORKTREE_SKIP_TOP

    for expected in (".git", "output", "dist", ".venv"):
        assert expected in skips


def test_the_slug_must_be_owner_and_name(tmp_path, capsys):
    rc = gen.main(["--slug", "just-a-name", "--out", str(tmp_path / "x")])

    assert rc == 2
    assert "owner/name" in capsys.readouterr().err


def test_a_non_empty_destination_is_refused(tmp_path, capsys):
    occupied = tmp_path / "occupied"
    occupied.mkdir()
    (occupied / "keep.txt").write_text("keep", encoding="utf-8")

    rc = gen.main(["--slug", SLUG, "--out", str(occupied)])

    assert rc == 2
    assert "not empty" in capsys.readouterr().err
    assert (occupied / "keep.txt").read_text(encoding="utf-8") == "keep"


def test_create_repo_requires_explicit_public_confirmation(tmp_path, capsys):
    """The generated app reads GitHub without credentials, so creating a
    private repository would make every update check fail."""
    dest = tmp_path / "derived"

    rc = gen.main(["--slug", SLUG, "--out", str(dest), "--create-repo"])

    assert rc == 2
    assert "--confirm-public-repo" in capsys.readouterr().err
    assert not dest.exists()


def test_create_remote_creates_a_public_repository(tmp_path, monkeypatch):
    calls = []

    def fake_run(argv, **kwargs):
        calls.append((list(argv), kwargs))
        return subprocess.CompletedProcess(argv, 0, "", "")

    monkeypatch.setattr(gen.subprocess, "run", fake_run)
    dest = tmp_path / "derived"

    gen.create_remote(dest, SLUG)

    assert calls == [(
        ["gh", "repo", "create", SLUG, "--public", "--source", str(dest),
         "--remote", "origin", "--push"],
        {"check": False, "capture_output": True, "text": True})]
    assert "--private" not in calls[0][0]


def test_a_worktree_copy_refuses_a_destination_inside_the_source(
        tmp_path, monkeypatch, capsys):
    source = tmp_path / "source"
    source.mkdir()
    (source / "app.py").write_text("print('source')\n", encoding="utf-8")
    monkeypatch.setattr(gen, "ROOT", source)
    nested = source / "derived"

    with pytest.raises(gen.DeriveError, match="inside the source working tree"):
        gen.export_tree(nested, from_worktree=True)
    assert not nested.exists()

    rc = gen.main(["--slug", SLUG, "--out", str(nested), "--from-worktree"])
    assert rc == 1
    assert "inside the source working tree" in capsys.readouterr().err
    assert not nested.exists()


def test_a_worktree_copy_supports_a_sibling_destination(tmp_path, monkeypatch):
    source = tmp_path / "source"
    source.mkdir()
    (source / "app.py").write_text("print('source')\n", encoding="utf-8")
    monkeypatch.setattr(gen, "ROOT", source)
    dest = tmp_path / "derived"

    gen.export_tree(dest, from_worktree=True)

    assert (dest / "app.py").read_text(encoding="utf-8") == "print('source')\n"
    assert not (dest / "derived").exists()
