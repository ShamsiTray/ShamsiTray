"""Tests for core.update_checker: pure helpers plus the full networking
behaviour against a local HTTP server (check round-trips, streaming installer
download, sha256 verification, cancel, truncated transfers, error paths).
"""
import hashlib
import json
import threading
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer

import pytest
from PySide6.QtNetwork import QNetworkReply

from config import APP_CONFIG
from core.update_checker import (APP_STATE_CURRENT, APP_STATE_FAILED,
                                 APP_STATE_SKIPPED, APP_STATE_UNAVAILABLE,
                                 APP_STATE_UPDATE_FOUND,
                                 HOLIDAYS_STATE_CURRENT, HOLIDAYS_STATE_FAILED,
                                 HOLIDAYS_STATE_UPDATED, HOLIDAYS_URL_ENV,
                                 NETWORK_TIMEOUT_MS, PORTABLE_ZIP_ASSET_PREFIX,
                                 PORTABLE_ZIP_ASSET_SUFFIX,
                                 RELEASE_NOTES_LINE_CHARS, RELEASE_NOTES_MAX_LINES,
                                 UpdateChecker, _find_update_asset,
                                 clear_applied_installer, digest_hex,
                                 is_newer_version, is_prerelease_tag,
                                 is_safe_download_url, release_notes_excerpt,
                                 should_notify, update_download_path)

# tmp_path lives under the real %LOCALAPPDATA%\Temp, which is also a temp
# root, so the "outside the temp dir" fixture below needs it pointed away.
pytestmark = pytest.mark.usefixtures("isolated_local_temp")

# --- pure helpers (kept from the original suite) ------------------------------


def test_is_newer_version_basic():
    assert is_newer_version('1.4.0', '1.3.1')
    assert is_newer_version('v1.4.0', '1.3.1')
    assert is_newer_version('1.10.0', '1.9.9')
    assert is_newer_version('2.0', '1.9.9')


def test_is_newer_version_not_newer():
    assert not is_newer_version('1.3.1', '1.3.1')
    assert not is_newer_version('1.3.0', '1.3.1')
    assert not is_newer_version('1.3', '1.3.1')  # zero-padded compare, not newer
    assert not is_newer_version('0.9.9', '1.0.0')


def test_is_newer_version_garbage_is_false():
    assert not is_newer_version('', '1.0.0')
    assert not is_newer_version('junk', '1.0.0')
    assert not is_newer_version('1.x.y', '1.0.0')
    assert not is_newer_version('1.4.0', 'oops')


def test_is_newer_version_compares_prerelease_suffix_by_base():
    """A suffixed tag must be comparable, not silently refused - int('0-beta')
    used to raise, and the whole tag then read as "up to date"."""
    assert is_newer_version('1.5.0-beta', '1.4.0')
    assert not is_newer_version('1.4.0-rc1', '1.4.0')   # same base, not newer
    assert is_newer_version('2.0-beta', '1.9.9')        # the numeric base decides


def test_is_prerelease_tag_rules():
    assert is_prerelease_tag('1.5.0-beta')
    assert is_prerelease_tag('v2.0-rc1')
    assert not is_prerelease_tag('1.5.0')
    assert not is_prerelease_tag('v1.4.0')


def test_is_prerelease_payload_prefers_the_github_flag():
    """The payload's own ``prerelease`` flag decides when present: a name-based
    rule alone would blackball a STABLE tag like ``1.4.1-hotfix`` forever. The
    suffix check stays only as the fallback for payloads without the field."""
    from core.update_checker import is_prerelease_payload
    assert not is_prerelease_payload({"prerelease": False}, "1.4.1-hotfix")
    assert is_prerelease_payload({"prerelease": True}, "1.5.0")
    assert not is_prerelease_payload({"prerelease": False}, "2.0.0")
    assert is_prerelease_payload({}, "1.5.0-beta")
    assert not is_prerelease_payload({}, "1.5.0")
    assert is_prerelease_payload({"prerelease": None}, "1.5.0-beta")


def test_is_safe_download_url_pins_github_https():
    assert is_safe_download_url(
        'https://github.com/ShamsiTray/ShamsiTray/releases/download/v1.5.0/ShamsiTraySetup-1.5.0.exe')
    assert is_safe_download_url('https://objects.githubusercontent.com/x/ShamsiTraySetup.exe')
    assert not is_safe_download_url('http://github.com/ShamsiTray/ShamsiTray/releases/download/x.exe')
    assert not is_safe_download_url('https://example.invalid/installer.exe')
    assert not is_safe_download_url('https://evil-github.com/installer.exe')  # suffix is dot-anchored
    assert not is_safe_download_url('')
    assert not is_safe_download_url('not a url at all')


def test_digest_hex_parses_github_format():
    assert digest_hex('sha256:ABCDEF') == 'abcdef'
    assert digest_hex('sha256:9966b08c') == '9966b08c'


def test_digest_hex_rejects_other_algorithms():
    assert digest_hex('md5:abc') is None
    assert digest_hex('') is None
    assert digest_hex('sha256') is None


def test_should_notify_respects_ignored_version():
    assert should_notify('1.4.0', None)
    assert should_notify('1.4.0', '1.3.9')
    assert not should_notify('1.4.0', '1.4.0')


def test_network_timeout_is_slow_route_safe():
    assert NETWORK_TIMEOUT_MS == 20000  # 15s timed out on slow GitHub routes


# --- release notes excerpt (the offer's changelog) ----------------------------


def test_release_notes_excerpt_flattens_markdown():
    body = """## What's Changed

* Add the **release pipeline** by @someone in [#12](https://github.com/x/y/pull/12)
* Fix `portable` staging

**Full Changelog**: https://github.com/x/y/compare/v1.0.0...v1.1.0
"""
    assert release_notes_excerpt(body) == (
        "What's Changed\n"
        "• Add the release pipeline by @someone in #12\n"
        "• Fix portable staging")


def test_release_notes_excerpt_skips_the_digest_section_only():
    """A publisher appends the artifact digests after the human notes; the
    offer never prints hashes into its card - and the prose below them is
    still the release's own words, so it survives."""
    body = ("### Changes\n\n- one thing\n\n### SHA256\n\n```text\n"
            "abc  ShamsiTraySetup-1.4.1.exe\n```\n\n"
            "The same list rides this release as `SHA256SUMS.txt`.\n\n"
            "### Updating\n\n- **Portable copy**: replace the folder")
    assert release_notes_excerpt(body) == (
        "Changes\n• one thing\nUpdating\n• Portable copy: replace the folder")


def test_release_notes_excerpt_of_the_shipped_release_body():
    """The body the app's own release workflow publishes.

    GitHub's generated notes are only a changelog link when a tag carries no
    commits, so the digest block was the body's first real section - and a cut
    there left the offer with no notes at all, which is what a user sees as a
    missing notes area."""
    body = (
        "**Full Changelog**: https://github.com/x/y/compare/v1.0.0...v1.1.0\n"
        "\n### SHA256\n\n```text\n"
        "c3948d0988214684d7a4629c73fd303183793a5aea3763b9d07ec7c4e89b0e61  ShamsiTrayPortable-1.4.7.zip\n"
        "```\n\nThe same list rides this release as `SHA256SUMS.txt`.\n"
        "\n### Updating\n"
        "\n- **Installed copy**: download `ShamsiTraySetup-*.exe` below and run it.\n"
        "- **Portable copy**: replace the folder with the extracted zip.\n")
    assert release_notes_excerpt(body) == (
        "Updating\n"
        "• Installed copy: download ShamsiTraySetup-*.exe below and run it.\n"
        "• Portable copy: replace the folder with the extracted zip.")


def test_release_notes_excerpt_drops_fences_rules_and_html():
    body = ("<!-- generated -->\n---\n\n```\nnot prose\n```\n\nReal line")
    assert release_notes_excerpt(body) == "Real line"


def test_release_notes_excerpt_is_bounded():
    body = "\n".join(f"- line {i}" for i in range(50))
    notes = release_notes_excerpt(body)
    assert len(notes.split("\n")) == RELEASE_NOTES_MAX_LINES

    long = release_notes_excerpt("x" * 400)
    assert len(long) == RELEASE_NOTES_LINE_CHARS
    assert long.endswith("…")


def test_release_notes_excerpt_cuts_a_runaway_line_at_a_word_boundary():
    """A release written as one long paragraph is wrapped by the card, so a
    normal sentence passes whole; only a runaway line is bounded, and the cut
    lands between words so it never severs a word or a URL mid-token."""
    sentence = " ".join(f"word{i}" for i in range(80))
    notes = release_notes_excerpt(sentence)
    assert len(notes) <= RELEASE_NOTES_LINE_CHARS
    assert notes.endswith("…")
    cut = notes[:-1]
    assert sentence.startswith(cut)
    assert sentence[len(cut)] == " "  # the cut landed on a word boundary

    roomy = "s" * (RELEASE_NOTES_LINE_CHARS - 1)
    assert release_notes_excerpt(roomy) == roomy


def test_release_notes_excerpt_empty_body_is_empty():
    assert release_notes_excerpt("") == ""
    assert release_notes_excerpt(None) == ""


# --- local HTTP server harness -------------------------------------------------


class _RouteHandler(BaseHTTPRequestHandler):
    routes: dict = {}      # class attr replaced per server instance
    hits: dict = {}        # path -> request count
    slow_gate = None       # optional threading.Event gate before answering

    def do_GET(self):
        # NOTE: self.routes/self.hits resolve to the per-fixture subclass
        # dicts; referencing _RouteHandler here would share state across tests.
        self.hits[self.path] = self.hits.get(self.path, 0) + 1
        route = self.routes.get(self.path)
        if route is None:
            self.send_error(404)
            return
        status, headers, body = route
        if self.slow_gate is not None:
            # Block until released (capped: never wedge the suite).
            self.slow_gate.wait(timeout=5)
        self.send_response(status)
        for key, value in headers.items():
            self.send_header(key, value)
        if "Content-Length" not in headers:
            self.send_header("Content-Length", str(len(body)))
        self.end_headers()
        self.wfile.write(body)

    def log_message(self, *args):
        pass


@pytest.fixture
def http_server():
    handler = type("Handler", (_RouteHandler,), {"routes": {}, "hits": {}, "slow_gate": None})
    # The routes dict must be per-instance; class attrs above are templates.
    handler.routes = {}
    handler.hits = {}
    server = ThreadingHTTPServer(("127.0.0.1", 0), handler)
    thread = threading.Thread(target=server.serve_forever, daemon=True)
    thread.start()
    yield handler, f"http://127.0.0.1:{server.server_address[1]}"
    server.shutdown()
    server.server_close()


def _release_payload(tag="v99.0.0", asset=True, prerelease=None, zip_asset=False,
                     body=None):
    payload = {"tag_name": tag}
    if body is not None:
        payload["body"] = body
    if asset or zip_asset:
        payload["assets"] = []
    if asset:
        payload["assets"].append({
            "name": f"ShamsiTraySetup-{tag.lstrip('v')}.exe",
            # Offers from other hosts/schemes are refused at the offer boundary,
            # so the stub payload has to carry a pinned-safe URL.
            "browser_download_url": (
                "https://github.com/ShamsiTray/ShamsiTray/releases/download/"
                f"{tag}/ShamsiTraySetup-{tag.lstrip('v')}.exe"),
            "digest": "sha256:" + "ab" * 32,
        })
    if zip_asset:
        payload["assets"].append({
            "name": f"ShamsiTrayPortable-{tag.lstrip('v')}.zip",
            "browser_download_url": (
                "https://github.com/ShamsiTray/ShamsiTray/releases/download/"
                f"{tag}/ShamsiTrayPortable-{tag.lstrip('v')}.zip"),
            "digest": "sha256:" + "cd" * 32,
        })
    if prerelease is not None:
        payload["prerelease"] = prerelease
    return json.dumps(payload).encode()


def _holidays_payload(version=990001):
    return json.dumps({
        "version": version,
        "holidays": {"1405": {"01-01": ["نوروز"], "03-15": ["جشن"]}},
    }).encode()


@pytest.fixture
def checker(qtbot):
    return UpdateChecker(current_data_version=0)


def _collect(checker):
    got = {"app": [], "holidays": 0, "none": 0, "failed": [], "concluded": [],
           "rounds": []}
    checker.app_update_available.connect(
        lambda v, u, s, n: got["app"].append((v, u, s, n)))
    checker.holidays_updated.connect(lambda: got.__setitem__("holidays", got["holidays"] + 1))
    checker.no_updates.connect(lambda: got.__setitem__("none", got["none"] + 1))
    checker.check_failed.connect(lambda r: got["failed"].append(r))
    checker.check_concluded.connect(lambda f: got["concluded"].append(f))
    checker.round_finished.connect(lambda a, h: got["rounds"].append((a, h)))
    return got


# --- check() round-trips --------------------------------------------------------


def test_check_reports_app_update_and_holiday_update(http_server, checker, qtbot, monkeypatch, user_data):
    handler, base = http_server
    handler.routes["/api"] = (200, {"Content-Type": "application/json"}, _release_payload())
    handler.routes["/holidays.json"] = (200, {"Content-Type": "application/json"}, _holidays_payload())
    monkeypatch.setattr(APP_CONFIG, "APP_RELEASES_API_URL", f"{base}/api")
    monkeypatch.setenv(HOLIDAYS_URL_ENV, f"{base}/holidays.json")

    got = _collect(checker)
    checker.check()
    qtbot.waitUntil(lambda: bool(got["concluded"]), timeout=10000)

    assert len(got["app"]) == 1
    version, url, sha, notes = got["app"][0]
    assert version == "99.0.0"
    assert url == ("https://github.com/ShamsiTray/ShamsiTray/releases/download/"
                   "v99.0.0/ShamsiTraySetup-99.0.0.exe")
    assert sha == "ab" * 32
    assert notes == ""  # this payload carries no release body
    assert got["holidays"] == 1
    assert got["none"] == 0
    assert got["failed"] == []
    assert got["concluded"] == [False]  # success conclusion for retry logic
    assert got["rounds"] == [(APP_STATE_UPDATE_FOUND, HOLIDAYS_STATE_UPDATED)]
    # The store was atomically replaced with the remote data.
    assert APP_CONFIG.HOLIDAYS_STORE_PATH.exists()


def test_check_carries_the_release_notes_to_the_offer(
        http_server, checker, qtbot, monkeypatch, user_data):
    """The offer's changelog is the release body, reduced by the checker: the
    download decision is informed before the asset is fetched."""
    handler, base = http_server
    body = ("## What's Changed\n\n* Added the **portable updater**\n\n"
            "### SHA256\n\n```text\nab  ShamsiTraySetup-99.0.0.exe\n```\n")
    handler.routes["/api"] = (200, {}, _release_payload(body=body))
    handler.routes["/holidays.json"] = (200, {}, _holidays_payload(990001))
    monkeypatch.setattr(APP_CONFIG, "APP_RELEASES_API_URL", f"{base}/api")
    monkeypatch.setenv(HOLIDAYS_URL_ENV, f"{base}/holidays.json")

    got = _collect(checker)
    checker.check()
    qtbot.waitUntil(lambda: bool(got["concluded"]), timeout=10000)

    assert got["app"][0][3] == "What's Changed\n• Added the portable updater"


def test_check_uses_github_url_without_env_override(http_server, checker, qtbot, monkeypatch, user_data):
    handler, base = http_server
    handler.routes["/api"] = (200, {}, _release_payload("1.0.0"))
    handler.routes[APP_CONFIG.HOLIDAYS_UPDATE_URL] = (200, {}, _holidays_payload(0))
    monkeypatch.setattr(APP_CONFIG, "APP_RELEASES_API_URL", f"{base}/api")
    monkeypatch.delenv(HOLIDAYS_URL_ENV, raising=False)
    # The default holidays URL points at raw.githubusercontent.com; point the
    # checker at it via a stubbed config URL instead of real network.
    monkeypatch.setattr(APP_CONFIG, "HOLIDAYS_UPDATE_URL", f"{base}/gh-holidays")
    handler.routes["/gh-holidays"] = (200, {}, _holidays_payload(0))

    got = _collect(checker)
    checker.check()
    qtbot.waitUntil(lambda: bool(got["concluded"]), timeout=10000)
    assert handler.hits["/gh-holidays"] == 1


def test_check_is_noop_while_a_round_is_pending(http_server, checker, qtbot, monkeypatch, user_data):
    handler, base = http_server
    handler.routes["/api"] = (200, {}, _release_payload("1.0.0"))
    handler.routes["/holidays.json"] = (200, {}, _holidays_payload(0))
    monkeypatch.setattr(APP_CONFIG, "APP_RELEASES_API_URL", f"{base}/api")
    monkeypatch.setenv(HOLIDAYS_URL_ENV, f"{base}/holidays.json")

    checker.check()
    assert checker._pending == 2
    checker.check()  # second call must be ignored
    assert checker._pending == 2
    qtbot.waitUntil(lambda: checker._pending == 0, timeout=10000)


def test_check_up_to_date_emits_no_updates(http_server, checker, qtbot, monkeypatch, user_data):
    handler, base = http_server
    handler.routes["/api"] = (200, {}, _release_payload("1.0.0"))
    # Valid remote data, genuinely older than the local store (HOL-2: a
    # version-0/unversioned payload is now treated as invalid, not "up to date").
    handler.routes["/holidays.json"] = (200, {}, _holidays_payload(990001))
    monkeypatch.setattr(APP_CONFIG, "APP_RELEASES_API_URL", f"{base}/api")
    monkeypatch.setenv(HOLIDAYS_URL_ENV, f"{base}/holidays.json")
    stale_checker = UpdateChecker(current_data_version=990002)

    got = _collect(stale_checker)
    stale_checker.check()
    qtbot.waitUntil(lambda: bool(got["concluded"]), timeout=10000)
    assert got["none"] == 1
    assert got["app"] == [] and got["holidays"] == 0
    assert got["concluded"] == [False]
    assert got["rounds"] == [(APP_STATE_CURRENT, HOLIDAYS_STATE_CURRENT)]


def test_check_unversioned_remote_is_refused_not_applied(http_server, checker, qtbot, monkeypatch, user_data):
    """HOL-2: the live GitHub file has no version field; it must be refused
    (never silently applied as version 0), logged, and - since the holiday
    refresh has its own lifecycle - it must NOT fail the round for the app
    update's retry machinery. With the remote file unversioned, every round
    used to conclude 'failed' and the auto-retry kept re-offering the update
    popup every 10 minutes no matter what the user answered."""
    handler, base = http_server
    handler.routes["/api"] = (200, {}, _release_payload("1.0.0"))
    handler.routes["/holidays.json"] = (200, {}, json.dumps({"holidays": {"1403": {"01-01": ["N"]}}}).encode())
    monkeypatch.setattr(APP_CONFIG, "APP_RELEASES_API_URL", f"{base}/api")
    monkeypatch.setenv(HOLIDAYS_URL_ENV, f"{base}/holidays.json")

    got = _collect(checker)
    checker.check()
    qtbot.waitUntil(lambda: bool(got["concluded"]), timeout=10000)
    assert got["holidays"] == 0                          # never applied
    assert not APP_CONFIG.HOLIDAYS_STORE_PATH.exists()   # store untouched
    # App check was clean (up to date) and stays the round's verdict:
    assert got["failed"] == []                           # no check_failed
    # With the holiday fetch FAILED, "app and holiday file are up to date" must
    # NOT fire - it used to, which told the user everything was current while
    # the holiday half had failed.
    assert got["none"] == 0
    assert got["concluded"] == [False]                   # no 10-min retry loop
    assert got["rounds"] == [(APP_STATE_CURRENT, HOLIDAYS_STATE_FAILED)]


def test_check_holiday_only_update_still_concludes_clean(http_server, checker, qtbot, monkeypatch, user_data):
    handler, base = http_server
    handler.routes["/api"] = (200, {}, _release_payload("1.0.0"))
    handler.routes["/holidays.json"] = (200, {}, _holidays_payload(5))
    monkeypatch.setattr(APP_CONFIG, "APP_RELEASES_API_URL", f"{base}/api")
    monkeypatch.setenv(HOLIDAYS_URL_ENV, f"{base}/holidays.json")

    got = _collect(checker)
    checker.check()
    qtbot.waitUntil(lambda: bool(got["concluded"]), timeout=10000)
    assert got["holidays"] == 1
    assert got["none"] == 0  # holiday data WAS applied: no "no updates" signal
    assert got["concluded"] == [False]


def test_check_connection_refused_reports_failure(checker, qtbot, monkeypatch, user_data):
    """Both requests hit a dead port: check_failed + failed conclusion."""
    monkeypatch.setattr(APP_CONFIG, "APP_RELEASES_API_URL", "http://127.0.0.1:9/api")
    monkeypatch.setenv(HOLIDAYS_URL_ENV, "http://127.0.0.1:9/holidays.json")

    got = _collect(checker)
    checker.check()
    qtbot.waitUntil(lambda: bool(got["concluded"]), timeout=10000)
    assert got["failed"] == ["network"]
    assert got["concluded"] == [True]
    assert got["none"] == 0


def test_check_bad_json_counts_as_failed(http_server, checker, qtbot, monkeypatch, user_data):
    handler, base = http_server
    handler.routes["/api"] = (200, {}, b"this is not json{")
    handler.routes["/holidays.json"] = (200, {}, b"nor is this]")
    monkeypatch.setattr(APP_CONFIG, "APP_RELEASES_API_URL", f"{base}/api")
    monkeypatch.setenv(HOLIDAYS_URL_ENV, f"{base}/holidays.json")

    got = _collect(checker)
    checker.check()
    qtbot.waitUntil(lambda: bool(got["concluded"]), timeout=10000)
    assert got["failed"] == ["network"]
    assert got["concluded"] == [True]


def test_check_release_without_a_flavor_asset_is_unavailable(http_server, checker, qtbot, monkeypatch, user_data):
    """A newer release with no update asset for the running flavor is
    UNAVAILABLE, not "current": a manual check must not say «بروز است» while a
    newer release sits on the server, and no clean "last checked" is stamped."""
    handler, base = http_server
    handler.routes["/api"] = (200, {}, _release_payload("99.0.0", asset=False))
    handler.routes["/holidays.json"] = (200, {}, _holidays_payload(990001))
    monkeypatch.setattr(APP_CONFIG, "APP_RELEASES_API_URL", f"{base}/api")
    monkeypatch.setenv(HOLIDAYS_URL_ENV, f"{base}/holidays.json")
    stale_checker = UpdateChecker(current_data_version=990002)

    got = _collect(stale_checker)
    stale_checker.check()
    qtbot.waitUntil(lambda: bool(got["concluded"]), timeout=10000)
    assert got["app"] == []            # no installer -> no offer
    assert got["none"] == 0            # and NOT a clean "no updates" answer
    assert got["concluded"] == [True]  # no clean stamp: re-checked later
    assert got["rounds"] == [(APP_STATE_UNAVAILABLE, HOLIDAYS_STATE_CURRENT)]


def test_portable_check_offers_the_zip_not_the_installer(http_server, checker, qtbot, monkeypatch, user_data):
    """A portable copy's round picks the portable zip: a release carrying both
    assets offers the zip (whose payload the updater stages), never the exe -
    an update offer of an installer it cannot apply would read as an
    installer-shaped dead end."""
    monkeypatch.setattr(APP_CONFIG, "IS_PORTABLE_BUILD", True)
    handler, base = http_server
    handler.routes["/api"] = (200, {}, _release_payload("99.0.0", zip_asset=True))
    handler.routes["/holidays.json"] = (200, {}, _holidays_payload())
    monkeypatch.setattr(APP_CONFIG, "APP_RELEASES_API_URL", f"{base}/api")
    monkeypatch.setenv(HOLIDAYS_URL_ENV, f"{base}/holidays.json")

    got = _collect(checker)
    checker.check()
    qtbot.waitUntil(lambda: bool(got["concluded"]), timeout=10000)

    assert len(got["app"]) == 1
    version, url, sha, _notes = got["app"][0]
    assert version == "99.0.0"
    assert url.endswith("ShamsiTrayPortable-99.0.0.zip")
    assert sha == "cd" * 32


def test_portable_check_reports_unavailable_on_installer_only_release(http_server, checker, qtbot, monkeypatch, user_data):
    """A portable copy is never offered the installer: an exe-only release is
    UNAVAILABLE for it (a portable zip has not been published), and a manual
    check does not answer «بروز است» for lack of the right asset."""
    monkeypatch.setattr(APP_CONFIG, "IS_PORTABLE_BUILD", True)
    handler, base = http_server
    handler.routes["/api"] = (200, {}, _release_payload("99.0.0"))
    handler.routes["/holidays.json"] = (200, {}, _holidays_payload(990001))
    monkeypatch.setattr(APP_CONFIG, "APP_RELEASES_API_URL", f"{base}/api")
    monkeypatch.setenv(HOLIDAYS_URL_ENV, f"{base}/holidays.json")
    stale_checker = UpdateChecker(current_data_version=990002)

    got = _collect(stale_checker)
    stale_checker.check()
    qtbot.waitUntil(lambda: bool(got["concluded"]), timeout=10000)
    assert got["rounds"] == [(APP_STATE_UNAVAILABLE, HOLIDAYS_STATE_CURRENT)]


def test_check_release_without_valid_digest_skips_offer(http_server, checker, qtbot, monkeypatch, user_data):
    """UPD-1: a missing or malformed digest must never be offered for download.

    The empty digest used to slip through as '' and skip the download-time
    sha256 comparison entirely - an unverified installer was accepted.
    """
    handler, base = http_server
    for digest in (None, "", "sha256:short", "sha256:" + "zz" * 32, "md5:" + "ab" * 32):
        payload = _release_payload()
        obj = json.loads(payload)
        if digest is None:
            del obj["assets"][0]["digest"]
        else:
            obj["assets"][0]["digest"] = digest
        handler.routes["/api"] = (200, {}, json.dumps(obj).encode())
        handler.routes["/holidays.json"] = (200, {}, _holidays_payload(990001))
        monkeypatch.setattr(APP_CONFIG, "APP_RELEASES_API_URL", f"{base}/api")
        monkeypatch.setenv(HOLIDAYS_URL_ENV, f"{base}/holidays.json")

        got = _collect(checker)
        checker.check()
        qtbot.waitUntil(lambda: bool(got["concluded"]), timeout=10000)
        assert got["app"] == [], f"digest {digest!r} must not be offered"
        # The offer is unavailable, not a clean "up to date" (the holidays half
        # of the tuple varies: the first loop iteration applies the remote file,
        # later ones see it as current).
        assert got["rounds"][0][0] == APP_STATE_UNAVAILABLE
        assert got["concluded"] == [True]


def test_is_valid_sha256_rules():
    from core.update_checker import is_valid_sha256
    assert is_valid_sha256("ab" * 32)
    assert is_valid_sha256("AB" * 32)
    assert not is_valid_sha256(None)
    assert not is_valid_sha256("")
    assert not is_valid_sha256("ab" * 31)   # 63 chars
    assert not is_valid_sha256("ab" * 33)   # 65 chars
    assert not is_valid_sha256("zz" * 32)   # non-hex
    assert not is_valid_sha256("sha256:" + "ab" * 32)  # raw field, not the digest


def test_find_update_asset_matching_rules():
    payload = {"assets": [
        {"name": "ShamsiTray-1.4.0.zip"},
        {"name": "ShamsiTraySetup-1.4.0.exe", "browser_download_url": "u"},
        {"name": "OtherSetup-1.4.0.exe"},
    ]}
    assert UpdateChecker._find_update_asset(payload)["name"] == "ShamsiTraySetup-1.4.0.exe"
    assert UpdateChecker._find_update_asset({"assets": []}) is None
    assert UpdateChecker._find_update_asset({}) is None


def test_find_update_asset_prefers_tag_version():
    """UPD-2: with duplicate installer assets, the release's own version wins,
    matched as a complete version token so v1.4.1 never selects v1.4.10."""
    payload = {"tag_name": "v99.0.0", "assets": [
        {"name": "ShamsiTraySetup-98.0.0.exe", "browser_download_url": "stale"},
        {"name": "ShamsiTraySetup-99.0.0.exe", "browser_download_url": "fresh"},
    ]}
    assert UpdateChecker._find_update_asset(payload)["name"] == "ShamsiTraySetup-99.0.0.exe"
    # No tag match (or no tag at all) falls back to the first candidate.
    no_tag = {"assets": payload["assets"]}
    assert UpdateChecker._find_update_asset(no_tag)["name"] == "ShamsiTraySetup-98.0.0.exe"
    other = {"tag_name": "v100.0.0", "assets": payload["assets"]}
    assert UpdateChecker._find_update_asset(other) is None
    # A version token must match in full: 1.4.1 is not a prefix-match for 1.4.10.
    boundary = {"tag_name": "v1.4.1", "assets": [
        {"name": "ShamsiTraySetup-1.4.10.exe", "browser_download_url": "future"},
        {"name": "ShamsiTraySetup-1.4.1.exe", "browser_download_url": "fresh"},
    ]}
    assert UpdateChecker._find_update_asset(boundary)["name"] == \
        "ShamsiTraySetup-1.4.1.exe"
    no_exact = {"tag_name": "v1.4.1", "assets": [
        {"name": "ShamsiTraySetup-1.4.10.exe", "browser_download_url": "future"},
    ]}
    assert UpdateChecker._find_update_asset(no_exact) is None


def test_find_update_asset_rejects_a_conflicting_version_on_a_sole_zip():
    """A release that only lists another version's portable zip must not offer
    it: the updater refuses an executable whose version differs from the target."""
    payload = {"tag_name": "v1.4.2", "assets": [
        {"name": "ShamsiTrayPortable-1.4.1.zip", "browser_download_url": "u"},
    ]}
    assert _find_update_asset(
        payload, PORTABLE_ZIP_ASSET_PREFIX, PORTABLE_ZIP_ASSET_SUFFIX) is None
    # A name with no version token stays eligible; a conflicting one does not.
    untagged = {"tag_name": "v1.4.2", "assets": [
        {"name": "ShamsiTrayPortable-latest.zip", "browser_download_url": "u"},
        {"name": "ShamsiTrayPortable-1.4.1.zip", "browser_download_url": "stale"},
    ]}
    assert _find_update_asset(
        untagged, PORTABLE_ZIP_ASSET_PREFIX,
        PORTABLE_ZIP_ASSET_SUFFIX)["name"] == "ShamsiTrayPortable-latest.zip"


def test_find_update_asset_shape_is_flavor_scoped(monkeypatch):
    """A release carries the installer AND the portable zip; each flavor must
    land on its own asset - a portable copy must never be offered the exe it
    cannot apply, an installed copy never the zip it does not stage."""
    payload = {"tag_name": "v1.4.0", "assets": [
        {"name": "ShamsiTraySetup-1.4.0.exe"},
        {"name": "ShamsiTrayPortable-1.4.0.zip"},
    ]}
    # The dev/CI run is the installed flavor.
    assert UpdateChecker._find_update_asset(payload)["name"] == "ShamsiTraySetup-1.4.0.exe"
    monkeypatch.setattr(APP_CONFIG, "IS_PORTABLE_BUILD", True)
    assert UpdateChecker._find_update_asset(payload)["name"] == "ShamsiTrayPortable-1.4.0.zip"
    # A stale zip re-uploaded under both flavors' names matches only its own.
    twin = {"tag_name": "v1.4.0", "assets": [
        {"name": "ShamsiTrayPortable-1.3.9.zip"},
        {"name": "ShamsiTrayPortable-1.4.0.zip"},
    ]}
    assert UpdateChecker._find_update_asset(twin)["name"] == "ShamsiTrayPortable-1.4.0.zip"


def test_check_returns_true_only_when_a_round_starts(checker, monkeypatch):
    """UPD-6: callers must be able to tell a no-op check from a real one.

    The request helper is stubbed: a bare check() here fired real rounds at the
    app's GitHub endpoints - the autouse no-stray-network fixture only drops the
    *scheduled* auto check, not a direct check() - and never waited for the
    replies. The pending-round counter the second assertion rests on is the
    stub's own increment, exactly as ``_get`` raises it.
    """
    urls = []

    def fake_get(url, handler):
        urls.append(url)
        checker._pending += 1

    monkeypatch.setattr(checker, "_get", fake_get)

    assert checker.check() is True
    assert checker.check() is False  # pending round: no-op
    assert len(urls) == 2  # app + holidays; the no-op added none


def test_file_sha256_matches_hashlib(tmp_path):
    from core.update_checker import file_sha256
    p = tmp_path / "blob.bin"
    p.write_bytes(b"some installer bytes")
    assert file_sha256(p) == hashlib.sha256(b"some installer bytes").hexdigest()
    assert file_sha256(tmp_path / "missing.bin") is None


def test_the_update_payload_lands_in_the_temp_dir(tmp_path, monkeypatch):
    """The payload's only consumer is the apply, so it lands where Windows
    already sweeps it - under the release's own asset name, which is what a
    reused copy must still answer to."""
    import core.update_checker as update_checker_module

    temp = tmp_path / "temp"
    temp.mkdir()
    monkeypatch.setattr(update_checker_module.tempfile, "gettempdir",
                        lambda: str(temp))

    path = update_download_path(
        "https://github.com/o/r/releases/download/v1.4.5/"
        "ShamsiTrayPortable-1.4.5.zip")

    assert path == temp / "ShamsiTrayPortable-1.4.5.zip"


# --- the installed flavor's payload cleanup ------------------------------------

class _DictSettings:
    """The value()/setValue() shape the cleanup reads, over a plain dict."""

    def __init__(self, values=None):
        self.values = dict(values or {})

    def value(self, key, default=None):
        if key in self.values:
            return self.values[key]
        return default

    def setValue(self, key, value):
        self.values[key] = value


def _recorded_installer(tmp_path, monkeypatch, target="1.4.5"):
    import core.update_checker as update_checker_module

    temp = tmp_path / "Temp"
    temp.mkdir()
    monkeypatch.setattr(update_checker_module.tempfile, "gettempdir",
                        lambda: str(temp))
    payload = temp / "ShamsiTraySetup-1.4.5.exe"
    payload.write_bytes(b"MZ-setup")
    settings = _DictSettings({
        APP_CONFIG.PENDING_INSTALLER_PATH_SETTING_KEY: str(payload),
        APP_CONFIG.PENDING_INSTALLER_TARGET_SETTING_KEY: target,
    })
    return settings, payload


def test_a_boot_at_the_recorded_version_removes_the_installer(
        tmp_path, monkeypatch):
    """The installer relaunches the app, so the first boot already running
    the recorded target version is the install's proof and the file's only
    consumer is gone."""
    settings, payload = _recorded_installer(tmp_path, monkeypatch)

    assert clear_applied_installer(settings, "1.4.5") == payload
    assert not payload.exists()
    assert not settings.value(APP_CONFIG.PENDING_INSTALLER_PATH_SETTING_KEY)
    assert not settings.value(APP_CONFIG.PENDING_INSTALLER_TARGET_SETTING_KEY)


def test_the_cleanup_pads_versions_like_every_other_comparison(
        tmp_path, monkeypatch):
    """``1.4 == 1.4.0``: the release tag and the version resource need not
    spell the same number of parts."""
    settings, payload = _recorded_installer(tmp_path, monkeypatch,
                                            target="1.4")

    assert clear_applied_installer(settings, "1.4.0") == payload
    assert not payload.exists()


def test_a_boot_at_another_version_keeps_the_installer(
        tmp_path, monkeypatch):
    """Equality, never «newer»: a later install is not proof THIS file ran."""
    settings, payload = _recorded_installer(tmp_path, monkeypatch)

    assert clear_applied_installer(settings, "1.4.4") is None
    assert payload.is_file()
    assert settings.value(APP_CONFIG.PENDING_INSTALLER_PATH_SETTING_KEY)


def test_a_payload_windows_already_swept_only_clears_the_record(
        tmp_path, monkeypatch):
    settings, payload = _recorded_installer(tmp_path, monkeypatch)
    payload.unlink()

    assert clear_applied_installer(settings, "1.4.5") is None
    assert not settings.value(APP_CONFIG.PENDING_INSTALLER_PATH_SETTING_KEY)
    assert not settings.value(APP_CONFIG.PENDING_INSTALLER_TARGET_SETTING_KEY)


def test_an_installer_outside_the_temp_dir_is_forgotten_not_deleted(
        tmp_path, monkeypatch):
    """The path came out of a settings file: a hand-edited one must never
    make the app an arbitrary-file-delete primitive."""
    import core.update_checker as update_checker_module

    temp = tmp_path / "Temp"
    temp.mkdir()
    monkeypatch.setattr(update_checker_module.tempfile, "gettempdir",
                        lambda: str(temp))
    outside = tmp_path / "elsewhere" / "ShamsiTraySetup-1.4.5.exe"
    outside.parent.mkdir()
    outside.write_bytes(b"MZ-setup")
    settings = _DictSettings({
        APP_CONFIG.PENDING_INSTALLER_PATH_SETTING_KEY: str(outside),
        APP_CONFIG.PENDING_INSTALLER_TARGET_SETTING_KEY: "1.4.5",
    })

    assert clear_applied_installer(settings, "1.4.5") is None
    assert outside.is_file()
    assert not settings.value(APP_CONFIG.PENDING_INSTALLER_PATH_SETTING_KEY)


def test_a_failed_unlink_keeps_the_record_for_a_later_boot(
        tmp_path, monkeypatch):
    settings, payload = _recorded_installer(tmp_path, monkeypatch)
    real_unlink = type(payload).unlink

    def refusing_unlink(self, *args, **kwargs):
        if self.name == payload.name:
            raise PermissionError("still running")
        return real_unlink(self, *args, **kwargs)

    monkeypatch.setattr(type(payload), "unlink", refusing_unlink)

    assert clear_applied_installer(settings, "1.4.5") is None
    assert settings.value(APP_CONFIG.PENDING_INSTALLER_PATH_SETTING_KEY)
    assert settings.value(APP_CONFIG.PENDING_INSTALLER_TARGET_SETTING_KEY)


def test_an_unrecorded_boot_reads_nothing(tmp_path, monkeypatch):
    settings = _DictSettings()

    assert clear_applied_installer(settings, "1.4.5") is None
    assert settings.values == {}


# --- update download ----------------------------------------------------------


def test_download_update_streams_and_verifies(http_server, checker, qtbot, tmp_path):
    handler, base = http_server
    payload = b"A" * 70000 + b"B" * 30000  # 100 KB: several readyRead chunks
    handler.routes["/installer.exe"] = (200, {}, payload)
    destination = tmp_path / "ShamsiTraySetup-99.0.0.exe"

    progress, failed = [], []
    checker.download_progress.connect(lambda r, t: progress.append((r, t)))
    checker.download_failed.connect(lambda reason: failed.append(reason))

    with qtbot.waitSignal(checker.update_downloaded, timeout=15000) as blocker:
        checker.download_update(f"{base}/installer.exe", destination,
                                   hashlib.sha256(payload).hexdigest())

    assert blocker.args == [str(destination), "",
                            hashlib.sha256(payload).hexdigest()]
    assert destination.read_bytes() == payload          # byte-exact
    assert not destination.with_name(destination.name + ".part").exists()
    assert failed == []
    assert progress and progress[-1][0] > 0             # progress flowed


def test_download_progress_reports_totals(http_server, checker, qtbot, tmp_path):
    handler, base = http_server
    payload = b"x" * 5000
    handler.routes["/installer.exe"] = (200, {}, payload)
    destination = tmp_path / "out.exe"

    progress = []
    checker.download_progress.connect(lambda r, t: progress.append((r, t)))
    with qtbot.waitSignal(checker.update_downloaded, timeout=15000):
        checker.download_update(f"{base}/installer.exe", destination, "")

    received, total = progress[-1]
    assert received == len(payload)
    assert total == len(payload)  # Content-Length known


def test_download_sha_mismatch_discards_file(http_server, checker, qtbot, tmp_path):
    handler, base = http_server
    payload = b"real installer bytes"
    handler.routes["/installer.exe"] = (200, {}, payload)
    destination = tmp_path / "ShamsiTraySetup-99.0.0.exe"

    failed, downloaded = [], []
    checker.download_failed.connect(lambda reason: failed.append(reason))
    checker.update_downloaded.connect(lambda path, ver, sha: downloaded.append(path))

    checker.download_update(f"{base}/installer.exe", destination, "00" * 32)
    qtbot.waitUntil(lambda: bool(failed), timeout=15000)

    assert failed == ["Downloaded update failed the sha256 check; it was not saved."]
    assert downloaded == []
    assert not destination.exists()                     # never saved
    assert not destination.with_name(destination.name + ".part").exists()


def test_download_truncated_body_fails_and_cleans_part(http_server, checker, qtbot, tmp_path):
    """Server declares more Content-Length than it sends, then closes."""
    handler, base = http_server
    payload = b"partial"
    handler.routes["/installer.exe"] = (200, {"Content-Length": str(len(payload) + 1000)}, payload)
    destination = tmp_path / "ShamsiTraySetup-99.0.0.exe"

    failed = []
    checker.download_failed.connect(lambda reason: failed.append(reason))
    checker.download_update(f"{base}/installer.exe", destination,
                               hashlib.sha256(payload).hexdigest())
    qtbot.waitUntil(lambda: bool(failed), timeout=15000)

    assert failed and "canceled" not in failed[0]
    assert not destination.exists()
    assert not destination.with_name(destination.name + ".part").exists()


def test_cancel_download_aborts_and_cleans_up(http_server, checker, qtbot, tmp_path):
    """A cancel while the server is stalled yields download_failed('canceled'),
    no destination file and no stray .part."""
    handler, base = http_server
    gate = threading.Event()
    release = threading.Event()
    handler.slow_gate = gate

    def hold():
        gate.set()      # announce the request arrived
        release.wait(timeout=5)

    # Replace the generic gate behaviour for this route via the gate event:
    # the handler waits on gate (set by us only after the request arrives? no)
    # - simplest: wait until the request arrives, then keep holding.
    class HoldOnce(_RouteHandler):
        def do_GET(self):
            gate.set()
            release.wait(timeout=5)
            self.send_response(200)
            self.send_header("Content-Length", "10")
            self.end_headers()
            self.wfile.write(b"0123456789")

    server2 = ThreadingHTTPServer(("127.0.0.1", 0), HoldOnce)
    thread2 = threading.Thread(target=server2.serve_forever, daemon=True)
    thread2.start()
    try:
        destination = tmp_path / "ShamsiTraySetup-99.0.0.exe"
        failed = []
        checker.download_failed.connect(lambda reason: failed.append(reason))

        checker.download_update(f"http://127.0.0.1:{server2.server_address[1]}/exe",
                                   destination, "")
        assert gate.wait(timeout=5), "server never saw the request"
        checker.cancel_download()
        qtbot.waitUntil(lambda: bool(failed), timeout=10000)
        assert failed == ["canceled"]
        assert not destination.exists()
        assert not destination.with_name(destination.name + ".part").exists()
    finally:
        release.set()
        server2.shutdown()
        server2.server_close()


def test_download_ignored_while_another_is_in_progress(checker, tmp_path):
    """UPD-7: a second download_update call must fail fast (False, and NO
    signal) instead of overwriting the shared reply/hasher state of the
    running one. Emitting download_failed here used to close the live
    download dialog and show "download failed" while the first transfer was
    still running fine in the background."""
    failed = []
    checker.download_failed.connect(lambda reason: failed.append(reason))
    checker._download_reply = object()  # simulate an in-flight download
    started = checker.download_update("http://127.0.0.1:9/x.exe", tmp_path / "out.exe", "")
    assert started is False
    assert failed == []  # the running download's dialog must stay untouched
    assert not (tmp_path / "out.exe").exists()


def test_cancel_download_without_active_reply_is_noop(checker):
    checker.cancel_download()  # must not raise
    assert checker._download_reply is None


def test_unwritable_destination_fails_fast(checker, tmp_path):
    blocked = tmp_path / "blocker"
    blocked.write_text("i am a file")
    destination = blocked / "sub" / "installer.exe"  # parent is a file
    failed = []
    checker.download_failed.connect(lambda reason: failed.append(reason))
    checker.download_update("http://127.0.0.1:9/installer.exe", destination, "")
    assert failed  # emitted synchronously, no network attempt


def test_error_text_includes_code_and_string(checker, qtbot):
    """_error_text formats 'Name (value): string' from a reply error."""
    class FakeError:
        name = "ConnectionRefusedError"
        value = 1

    class FakeReply:
        def error(self):
            return FakeError()

        errorString = lambda self: "connection refused"  # noqa: E731

    text = UpdateChecker._error_text(FakeReply())
    assert text == "ConnectionRefusedError (1): connection refused"


def test_operation_canceled_error_name_exists():
    # The cancel path maps this exact enum; a rename would silently change
    # the download_failed payload the controller matches on.
    assert QNetworkReply.NetworkError.OperationCanceledError is not None


# --- the round's own verdict signal ----------------------------------------------------------------


def test_stable_hotfix_tag_with_prerelease_false_is_offered(http_server, checker, qtbot, monkeypatch, user_data):
    """A stable release with a hyphenated tag (``1.4.1-hotfix``) must not be
    ignored forever - GitHub's flag says it is not a pre-release."""
    handler, base = http_server
    handler.routes["/api"] = (200, {}, _release_payload(tag="v99.0.0-hotfix", prerelease=False))
    handler.routes["/holidays.json"] = (200, {}, _holidays_payload(990001))
    monkeypatch.setattr(APP_CONFIG, "APP_RELEASES_API_URL", f"{base}/api")
    monkeypatch.setenv(HOLIDAYS_URL_ENV, f"{base}/holidays.json")

    got = _collect(checker)
    checker.check()
    qtbot.waitUntil(lambda: bool(got["concluded"]), timeout=10000)
    assert len(got["app"]) == 1
    assert got["app"][0][0] == "99.0.0-hotfix"
    assert got["rounds"] == [(APP_STATE_UPDATE_FOUND, HOLIDAYS_STATE_UPDATED)]


def test_payload_flagged_prerelease_is_skipped_even_with_plain_tag(http_server, checker, qtbot, monkeypatch, user_data):
    """The flag also flags releases a name-based rule would miss."""
    handler, base = http_server
    handler.routes["/api"] = (200, {}, _release_payload(tag="v99.0.0", prerelease=True))
    handler.routes["/holidays.json"] = (200, {}, _holidays_payload(990001))
    monkeypatch.setattr(APP_CONFIG, "APP_RELEASES_API_URL", f"{base}/api")
    monkeypatch.setenv(HOLIDAYS_URL_ENV, f"{base}/holidays.json")

    got = _collect(checker)
    checker.check()
    qtbot.waitUntil(lambda: bool(got["concluded"]), timeout=10000)
    assert got["app"] == []
    assert got["rounds"] == [(APP_STATE_CURRENT, HOLIDAYS_STATE_UPDATED)]


def test_prerelease_tag_is_skipped_not_misread_as_up_to_date(http_server, checker, qtbot, monkeypatch, user_data, caplog):
    """'v99.0.0-beta' used to parse as garbage and log "App is up to date". Now
    it is explicitly recognized as a pre-release and skipped."""
    import logging

    handler, base = http_server
    handler.routes["/api"] = (200, {}, _release_payload(tag="v99.0.0-beta"))
    handler.routes["/holidays.json"] = (200, {}, _holidays_payload(990001))
    monkeypatch.setattr(APP_CONFIG, "APP_RELEASES_API_URL", f"{base}/api")
    monkeypatch.setenv(HOLIDAYS_URL_ENV, f"{base}/holidays.json")
    stale_checker = UpdateChecker(current_data_version=990002)

    got = _collect(stale_checker)
    with caplog.at_level(logging.INFO):
        stale_checker.check()
        qtbot.waitUntil(lambda: bool(got["concluded"]), timeout=10000)
    assert got["app"] == []                                   # never offered
    assert any("pre-release" in r.message for r in caplog.records)
    assert got["rounds"] == [(APP_STATE_CURRENT, HOLIDAYS_STATE_CURRENT)]


def test_unsafe_download_url_is_never_offered(http_server, checker, qtbot, monkeypatch, user_data):
    """A http / non-GitHub browser_download_url is refused at the offer boundary
    instead of being handed to the download dialog."""
    handler, base = http_server
    for url in ("http://example.invalid/installer.exe",
                "https://example.invalid/installer.exe"):
        obj = json.loads(_release_payload())
        obj["assets"][0]["browser_download_url"] = url
        handler.routes["/api"] = (200, {}, json.dumps(obj).encode())
        handler.routes["/holidays.json"] = (200, {}, _holidays_payload(990001))
        monkeypatch.setattr(APP_CONFIG, "APP_RELEASES_API_URL", f"{base}/api")
        monkeypatch.setenv(HOLIDAYS_URL_ENV, f"{base}/holidays.json")
        stale_checker = UpdateChecker(current_data_version=990002)

        got = _collect(stale_checker)
        stale_checker.check()
        qtbot.waitUntil(lambda: bool(got["concluded"]), timeout=10000)
        assert got["app"] == [], f"{url} must not be offered"
        assert got["rounds"] == [(APP_STATE_UNAVAILABLE, HOLIDAYS_STATE_CURRENT)]
        assert got["none"] == 0


# --- the round matrix, driven through real rounds ------------------------------------------------


def test_round_matrix_app_failed_holidays_updated(http_server, checker, qtbot, monkeypatch, user_data):
    """app failed | holidays updated: «فایل تعطیلات به‌روزرسانی شد، اما بررسی برنامه
    ناموفق بود.» - the app verdict stays failed (retry logic untouched)."""
    handler, base = http_server
    handler.routes["/api"] = (200, {}, b"this is not json{")
    handler.routes["/holidays.json"] = (200, {}, _holidays_payload(5))
    monkeypatch.setattr(APP_CONFIG, "APP_RELEASES_API_URL", f"{base}/api")
    monkeypatch.setenv(HOLIDAYS_URL_ENV, f"{base}/holidays.json")

    got = _collect(checker)
    checker.check()
    qtbot.waitUntil(lambda: bool(got["concluded"]), timeout=10000)
    assert got["rounds"] == [(APP_STATE_FAILED, HOLIDAYS_STATE_UPDATED)]
    assert got["concluded"] == [True]  # app verdict still drives the retry


def test_round_matrix_app_failed_holidays_failed(http_server, checker, qtbot, monkeypatch, user_data):
    handler, base = http_server
    handler.routes["/api"] = (200, {}, b"not json{")
    handler.routes["/holidays.json"] = (200, {}, b"nor this]")
    monkeypatch.setattr(APP_CONFIG, "APP_RELEASES_API_URL", f"{base}/api")
    monkeypatch.setenv(HOLIDAYS_URL_ENV, f"{base}/holidays.json")

    got = _collect(checker)
    checker.check()
    qtbot.waitUntil(lambda: bool(got["concluded"]), timeout=10000)
    assert got["rounds"] == [(APP_STATE_FAILED, HOLIDAYS_STATE_FAILED)]
    assert got["failed"] == ["network"]


def test_round_matrix_holiday_only_update_current_app(http_server, checker, qtbot, monkeypatch, user_data):
    """current | updated: the holiday data applies, the app popup stays away, and
    the round verdict names both facts."""
    handler, base = http_server
    handler.routes["/api"] = (200, {}, _release_payload("1.0.0"))
    handler.routes["/holidays.json"] = (200, {}, _holidays_payload(5))
    monkeypatch.setattr(APP_CONFIG, "APP_RELEASES_API_URL", f"{base}/api")
    monkeypatch.setenv(HOLIDAYS_URL_ENV, f"{base}/holidays.json")

    got = _collect(checker)
    checker.check()
    qtbot.waitUntil(lambda: bool(got["concluded"]), timeout=10000)
    assert got["rounds"] == [(APP_STATE_CURRENT, HOLIDAYS_STATE_UPDATED)]
    assert got["holidays"] == 1


def test_round_matrix_update_found_holidays_current(http_server, checker, qtbot, monkeypatch, user_data):
    handler, base = http_server
    handler.routes["/api"] = (200, {}, _release_payload())
    handler.routes["/holidays.json"] = (200, {}, _holidays_payload(990001))
    monkeypatch.setattr(APP_CONFIG, "APP_RELEASES_API_URL", f"{base}/api")
    monkeypatch.setenv(HOLIDAYS_URL_ENV, f"{base}/holidays.json")
    stale_checker = UpdateChecker(current_data_version=990002)

    got = _collect(stale_checker)
    stale_checker.check()
    qtbot.waitUntil(lambda: bool(got["concluded"]), timeout=10000)
    assert got["rounds"] == [(APP_STATE_UPDATE_FOUND, HOLIDAYS_STATE_CURRENT)]


# --- quiet holidays-only rounds --------------------------------------------------------------------


def test_check_holidays_round_is_quiet_and_never_concludes(http_server, checker, qtbot, monkeypatch, user_data):
    """A holidays-only retry refreshes data and reports round_finished
    ('skipped' app verdict) but never emits the app signals or check_concluded,
    so 'last checked' and the retry machinery stay untouched."""
    handler, base = http_server
    handler.routes["/holidays.json"] = (200, {}, _holidays_payload(5))
    monkeypatch.delenv(HOLIDAYS_URL_ENV, raising=False)
    monkeypatch.setattr(APP_CONFIG, "HOLIDAYS_UPDATE_URL", f"{base}/holidays.json")

    got = _collect(checker)
    assert checker.check_holidays() is True
    qtbot.waitUntil(lambda: bool(got["rounds"]), timeout=10000)
    assert got["rounds"] == [(APP_STATE_SKIPPED, HOLIDAYS_STATE_UPDATED)]
    assert got["holidays"] == 1
    assert got["concluded"] == []          # no app verdict
    assert got["failed"] == [] and got["app"] == [] and got["none"] == 0


def test_check_holidays_failure_reports_failed_state(http_server, checker, qtbot, monkeypatch, user_data):
    handler, base = http_server
    handler.routes["/holidays.json"] = (200, {}, b"broken{")
    monkeypatch.delenv(HOLIDAYS_URL_ENV, raising=False)
    monkeypatch.setattr(APP_CONFIG, "HOLIDAYS_UPDATE_URL", f"{base}/holidays.json")

    got = _collect(checker)
    checker.check_holidays()
    qtbot.waitUntil(lambda: bool(got["rounds"]), timeout=10000)
    assert got["rounds"] == [(APP_STATE_SKIPPED, HOLIDAYS_STATE_FAILED)]
    assert got["concluded"] == []


def test_check_holidays_is_noop_while_a_round_is_pending(http_server, checker, qtbot, monkeypatch, user_data):
    handler, base = http_server
    handler.routes["/api"] = (200, {}, _release_payload("1.0.0"))
    handler.routes["/holidays.json"] = (200, {}, _holidays_payload(0))
    monkeypatch.setattr(APP_CONFIG, "APP_RELEASES_API_URL", f"{base}/api")
    monkeypatch.setenv(HOLIDAYS_URL_ENV, f"{base}/holidays.json")

    checker.check()
    assert checker.check_holidays() is False
    qtbot.waitUntil(lambda: checker._pending == 0, timeout=10000)


def test_round_kind_reports_which_kind_is_in_flight(http_server, checker, qtbot, monkeypatch, user_data):
    """The controller reads this to decide whether a manual press during a
    quiet refresh should QUEUE a full check instead of marking that refresh
    manual - a skipped round must never message, or the press is swallowed."""
    handler, base = http_server
    handler.routes["/holidays.json"] = (200, {}, _holidays_payload(5))
    monkeypatch.delenv(HOLIDAYS_URL_ENV, raising=False)
    monkeypatch.setattr(APP_CONFIG, "HOLIDAYS_UPDATE_URL", f"{base}/holidays.json")

    checker.check_holidays()
    assert checker.round_kind == "holidays"
    qtbot.waitUntil(lambda: checker._pending == 0, timeout=10000)


def test_env_override_ignored_in_frozen_build(http_server, checker, qtbot, monkeypatch, user_data):
    """SHAMSITRAY_HOLIDAYS_URL is a development hook; a frozen (installed) build
    must ignore it and use the config URL."""
    import core.update_checker as update_checker_module

    handler, base = http_server
    handler.routes["/api"] = (200, {}, _release_payload("1.0.0"))
    handler.routes["/gh-holidays"] = (200, {}, _holidays_payload(0))
    monkeypatch.setattr(APP_CONFIG, "APP_RELEASES_API_URL", f"{base}/api")
    monkeypatch.setenv(HOLIDAYS_URL_ENV, f"{base}/holidays.json")  # decoy
    monkeypatch.setattr(APP_CONFIG, "HOLIDAYS_UPDATE_URL", f"{base}/gh-holidays")
    monkeypatch.setattr(update_checker_module.sys, "frozen", True, raising=False)

    got = _collect(checker)
    checker.check()
    qtbot.waitUntil(lambda: bool(got["concluded"]), timeout=10000)
    assert handler.hits.get("/holidays.json", 0) == 0   # the decoy was never hit
    assert handler.hits["/gh-holidays"] == 1
