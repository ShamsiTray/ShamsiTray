"""A tiny ``gh`` stand-in for ``tests/test_release_workflow.py``.

Only the handful of release commands the workflow script issues are modeled.
The release state and an invocation log live in the JSON file named by
``FAKE_GH_STATE`` so each test can seed a release and inspect what was asked.
"""
import hashlib
import json
import os
import sys
from pathlib import Path


def _asset_from_file(path: Path) -> dict:
    data = path.read_bytes()
    return {
        "name": path.name,
        "size": len(data),
        "digest": "sha256:" + hashlib.sha256(data).hexdigest(),
    }


def _parse_release_paths(args):
    paths = []
    index = 0
    while index < len(args):
        token = args[index]
        if token in ("--repo", "--title", "--notes-file"):
            index += 2
        elif token.startswith("--"):
            index += 1
        else:
            paths.append(token)
            index += 1
    return paths


def _release_upload(state, args) -> int:
    tag = args[0]
    files = _parse_release_paths(args[1:])
    mode = state.get("upload_mode", "ok")
    if mode in ("fail", "fail_after_complete"):
        if mode == "fail_after_complete":
            state["release_exists"] = True
            state["assets"] = list(state.get("complete_assets", []))
        print(f"simulated upload failure for {tag}", file=sys.stderr)
        return 1
    state["release_exists"] = True
    assets = list(state.get("assets", []))
    for raw in files:
        path = Path(raw)
        if not path.is_file():
            print(f"no such file: {raw}", file=sys.stderr)
            return 1
        fresh = _asset_from_file(path)
        names = [a.get("name") for a in assets]
        if fresh["name"] in names:
            assets[names.index(fresh["name"])] = fresh
        else:
            assets.append(fresh)
    state["assets"] = assets
    return 0


def _release_create(state, args) -> int:
    files = _parse_release_paths(args[1:])
    state["release_exists"] = True
    state["assets"] = [_asset_from_file(Path(raw)) for raw in files]
    if state.get("create_mode") == "mismatch":
        state["assets"][0]["digest"] = "sha256:" + "00" * 32
    return 0


def dispatch(state, args) -> int:
    if args[:2] == ["release", "view"]:
        if not state.get("release_exists"):
            print("release not found", file=sys.stderr)
            return 1
        print(json.dumps({"assets": state.get("assets", [])}))
        return 0
    if args[:2] == ["release", "upload"]:
        return _release_upload(state, args[2:])
    if args[:2] == ["release", "create"]:
        return _release_create(state, args[2:])
    if args[:1] == ["api"]:
        if not state.get("release_exists"):
            print("release not found", file=sys.stderr)
            return 1
        tag = args[1].rstrip("/").rsplit("/", 1)[-1]
        print(json.dumps({
            "tag_name": tag,
            "body": state.get("body", ""),
            "assets": state.get("assets", []),
        }))
        return 0
    print(f"unsupported fake gh invocation: {args!r}", file=sys.stderr)
    return 2


def main(argv) -> int:
    state_path = Path(os.environ["FAKE_GH_STATE"])
    state = json.loads(state_path.read_text(encoding="utf-8"))
    state.setdefault("calls", []).append(list(argv))
    try:
        return dispatch(state, argv)
    finally:
        state_path.write_text(json.dumps(state), encoding="utf-8")


if __name__ == "__main__":
    sys.exit(main(sys.argv[1:]))
