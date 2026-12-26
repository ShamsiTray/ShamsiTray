"""Tests for core.update_checker: pure helpers plus the full networking
behaviour against a local HTTP server (check round-trips, streaming installer
download, sha256 verification, cancel, truncated transfers, error paths).
"""
import builtins
import hashlib
import json
import logging
import os
import threading
import datetime
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path

import pytest
from PySide6.QtNetwork import QNetworkReply

from config import APP_CONFIG
from core.update_checker import (APP_STATE_CURRENT, APP_STATE_FAILED,
                                 APP_STATE_LIMITED, APP_STATE_SKIPPED,
                                 APP_STATE_UNAVAILABLE, APP_STATE_UPDATE_FOUND,
                                 DOWNLOAD_SEGMENTS,
                                 FAILURE_SERVER, FAILURE_SLOW, FAILURE_UNREACHABLE,
                                 HOLIDAYS_STATE_CURRENT, HOLIDAYS_STATE_FAILED,
                                 HOLIDAYS_STATE_UPDATED, HOLIDAYS_URL_ENV,
                                 NETWORK_TIMEOUT_MS, PORTABLE_ZIP_ASSET_PREFIX,
                                 PORTABLE_ZIP_ASSET_SUFFIX, RATE_LIMIT_FALLBACK_S,
                                 RELEASE_NOTES_LINE_CHARS, RELEASE_NOTES_MAX_LINES,
                                 RELEASE_NOTES_VIEW_LINES,
                                 RELEASE_SOURCE_API, RELEASE_SOURCE_FEED,
                                 UpdateCache, UpdateChecker,
                                 _content_range_start, _find_update_asset,
                                 classify_network_failure,
                                 clear_applied_installer, digest_hex,
                                 discard_pending_installer,
                                 is_newer_version, is_prerelease_tag,
                                 is_safe_download_url, is_valid_sha256,
                                 parse_release_feed, rate_limit_wait,
                                 release_asset_url,
                                 release_notes_excerpt, should_notify,
                                 update_download_path)
from utils.json_settings import JsonSettings

# tmp_path lives under the real %LOCALAPPDATA%\Temp, which is also a temp
# root, so the "outside the temp dir" fixture below needs it pointed away.
pytestmark = pytest.mark.usefixtures("isolated_local_temp")


def _download_url(tag: str, name: str) -> str:
    """The asset URL the client derives for a release.

    Spelled through the configured slug rather than a literal one: the path
    shape is what these tests pin, and a derived build points at another
    repository (the update-test rehearsal rewrites the slug and nothing else).
    """
    return (f"https://github.com/{APP_CONFIG.UPDATE_REPO_SLUG}"
            f"/releases/download/{tag}/{name}")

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


# --- rate limits and failure causes -------------------------------------------
#
# GitHub answers an unauthenticated client 60 requests an hour, and its
# secondary limits answer 403/429. Pressing "check" through that is what turns a
# pause into a longer ban, so the checker honours the wait the server names - and
# a refusal must never read as the user's own connection being down.


def _stamp(now, seconds):
    """An RFC 9110 HTTP date ``seconds`` after a NAIVE LOCAL ``now``."""
    import datetime
    moment = (now + datetime.timedelta(seconds=seconds)).astimezone(
        datetime.timezone.utc)
    return moment.strftime("%a, %d %b %Y %H:%M:%S GMT")


def test_rate_limit_wait_reads_retry_after_seconds():
    import datetime
    now = datetime.datetime(2026, 5, 1, 12, 0, 0)
    limit = rate_limit_wait(429, {"Retry-After": "120"}, "", now)
    assert limit.wait_s == 120
    assert limit.until == now + datetime.timedelta(seconds=120)


def test_rate_limit_wait_reads_an_http_date_retry_after():
    """RFC 9110 allows ``retry-after`` as an HTTP date, which is the shape a
    proxy or a secondary-limit response may use."""
    import datetime
    now = datetime.datetime(2026, 5, 1, 12, 0, 0)
    limit = rate_limit_wait(429, {"retry-after": _stamp(now, 90)}, "", now)
    assert 85 <= limit.wait_s <= 95


def test_rate_limit_wait_reads_the_primary_limits_reset_stamp():
    """The primary limit reports no ``retry-after``: it only says when the
    window RESETS, as an epoch stamp."""
    import datetime
    now = datetime.datetime(2026, 5, 1, 12, 0, 0)
    headers = {"X-RateLimit-Remaining": "0",
               "X-RateLimit-Reset": str(int(now.timestamp()) + 600)}
    limit = rate_limit_wait(403, headers, '{"message": "API rate limit exceeded"}', now)
    assert limit.wait_s == 600


def test_rate_limit_wait_falls_back_when_the_response_names_no_wait():
    import datetime
    now = datetime.datetime(2026, 5, 1, 12, 0, 0)
    limit = rate_limit_wait(429, {}, "", now)
    assert limit.wait_s == RATE_LIMIT_FALLBACK_S


def test_rate_limit_wait_demands_proof_for_a_403():
    """A bare 403 is a permission problem, not "too many requests": telling the
    user to wait for a limit that is not there would be its own wrong answer."""
    import datetime
    now = datetime.datetime(2026, 5, 1, 12, 0, 0)
    assert rate_limit_wait(403, {}, "", now) is None
    assert rate_limit_wait(403, {"X-RateLimit-Remaining": "0"}, "", now) is not None
    assert rate_limit_wait(403, {}, '{"message": "API rate limit exceeded"}', now) is not None
    # 429 needs no proof; anything else is not a rate limit at all.
    assert rate_limit_wait(429, {}, "", now) is not None
    assert rate_limit_wait(500, {"Retry-After": "30"}, "", now) is None
    assert rate_limit_wait(200, {}, "", now) is None


def test_classify_network_failure_keeps_causes_apart():
    assert classify_network_failure("HostNotFoundError") == FAILURE_UNREACHABLE
    assert classify_network_failure("ConnectionRefusedError") == FAILURE_UNREACHABLE
    assert classify_network_failure("TimeoutError") == FAILURE_SLOW
    assert classify_network_failure("OperationCanceledError") == FAILURE_SLOW
    assert classify_network_failure("ProtocolInvalidOperationError") == FAILURE_SERVER
    assert classify_network_failure("") == FAILURE_SERVER


# --- release notes excerpt (the offer's changelog) ----------------------------


def test_release_notes_excerpt_keeps_the_outline():
    """Markdown decoration goes, the STRUCTURE stays: a heading is marked
    ``# `` and a list item ``- ``, which is what lets the offer lay the
    changelog out as sections instead of one flat wall of sentences.

    A bold run survives as ``**…**`` for the same reason - it is the one level
    INSIDE a row, and the offer colours and weights it.
    """
    body = """## What's Changed

* Add the **release pipeline** by @someone in [#12](https://github.com/x/y/pull/12)
* Fix `portable` staging

**Full Changelog**: https://github.com/x/y/compare/v1.0.0...v1.1.0
"""
    assert release_notes_excerpt(body) == (
        "- Add the **release pipeline** by @someone in #12\n"
        "- Fix portable staging")


def test_release_notes_excerpt_drops_githubs_own_heading():
    """«What's Changed» is GitHub's wrapper, not this release's outline: every
    generated body carries it above the real sections, so keeping it would make
    the offer's first caption a heading that names the sheet. A body heading of
    the same shape from a publisher still survives (only that exact wording is
    dropped, curly apostrophe included)."""
    assert release_notes_excerpt(
        "## What's Changed\n\n### New\n\n- one") == "# New\n- one"
    assert release_notes_excerpt(
        "## What’s Changed\n\n- one") == "- one"


def test_release_notes_excerpt_skips_the_digest_section_only():
    """A publisher appends the artifact digests after the human notes; the
    offer never prints hashes into its card - and the prose below them is
    still the release's own words, so it survives."""
    body = ("### Changes\n\n- one thing\n\n### SHA256\n\n```text\n"
            "abc  ShamsiTraySetup-1.4.1.exe\n```\n\n"
            "The same list rides this release as `SHA256SUMS.txt`.\n\n"
            "### Updating\n\n- **Portable copy**: replace the folder")
    assert release_notes_excerpt(body) == (
        "# Changes\n- one thing\n# Updating\n- **Portable copy**: replace the folder")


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
        "# Updating\n"
        "- **Installed copy**: download ShamsiTraySetup-*.exe below and run it.\n"
        "- **Portable copy**: replace the folder with the extracted zip.")


def test_release_notes_excerpt_drops_fences_rules_and_html():
    body = ("<!-- generated -->\n---\n\n```\nnot prose\n```\n\nReal line")
    assert release_notes_excerpt(body) == "Real line"


def test_release_notes_excerpt_is_not_a_display_budget():
    """The card SCROLLS, so the excerpt carries the whole changelog: a release
    as long as the app's own 1.4.9 body (32 rows) arrives intact, and the line
    bound only catches what no card could read.

    This is the regression the reader reported as "cuts off most of the text":
    the old bound was the card's own visible line count, so two thirds of a
    real changelog was dropped before the card ever saw it."""
    body = "\n".join(f"- change {i}" for i in range(32))
    lines = release_notes_excerpt(body).split("\n")
    assert len(lines) == 32
    assert lines[0] == "- change 0" and lines[-1] == "- change 31"


def test_release_notes_excerpt_stops_at_its_sanity_ceiling():
    body = "\n".join(f"- change {i}" for i in range(RELEASE_NOTES_MAX_LINES + 20))
    lines = release_notes_excerpt(body).split("\n")
    assert len(lines) == RELEASE_NOTES_MAX_LINES + 1
    assert lines[-1] == "…"
    assert all(line.startswith("- ") for line in lines[:-1])


def test_the_notes_window_is_smaller_than_the_content_bound():
    """Two different numbers doing two different jobs: the card shows a WINDOW
    of RELEASE_NOTES_VIEW_LINES rows and scrolls, while the excerpt is bounded
    by a ceiling no real changelog reaches."""
    assert RELEASE_NOTES_VIEW_LINES < RELEASE_NOTES_MAX_LINES


def test_release_notes_excerpt_cuts_a_runaway_line_at_a_word_boundary():
    """A release written as one long paragraph is wrapped by the card, so a
    normal sentence passes whole; only a runaway line is bounded, and the cut
    lands between words so it never severs a word or a URL mid-token."""
    sentence = " ".join(f"word{i}" for i in range(200))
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
    range_support = False  # answer a ``Range`` with 206 + that slice, and
                           # advertise ``Accept-Ranges: bytes`` on a HEAD
    ignore_range = False   # answer Range GETs with 200 + the whole body
    range_status = None    # or with this status, to refuse the range
    head_status = None     # answer every HEAD with this status instead
    head_gate = None       # or hold every HEAD until this Event is set
    request_headers: list = []
    heads: list = []            # request headers of every HEAD (the size probe)
    hold_range_start = None     # hold the answer to this range...
    hold_release = None         # ...until this Event is set
    hold_status = 500           # ...then answer it with this status

    def do_HEAD(self):
        # Not counted in ``hits``: a probe is not a body request, and every
        # download assertion counts bodies.
        self.heads.append(dict(self.headers.items()))
        if self.head_gate is not None:
            self.head_gate.wait(timeout=10)
        if self.head_status:
            self.send_response(self.head_status)
            self.send_header("Content-Length", "0")
            self.end_headers()
            return
        route = self.routes.get(self.path)
        if route is None:
            self.send_error(404)
            return
        status, headers, body = route
        self.send_response(status)
        for key, value in headers.items():
            if key.lower() != "content-length":
                self.send_header(key, value)
        self.send_header("Content-Length", str(len(body)))
        if self.range_support:
            self.send_header("Accept-Ranges", "bytes")
        self.end_headers()

    def do_GET(self):
        # NOTE: self.routes/self.hits resolve to the per-fixture subclass
        # dicts; referencing _RouteHandler here would share state across tests.
        self.hits[self.path] = self.hits.get(self.path, 0) + 1
        self.request_headers.append(dict(self.headers.items()))
        route = self.routes.get(self.path)
        if route is None:
            self.send_error(404)
            return
        status, headers, body = route
        if self.slow_gate is not None:
            # Block until released (capped: never wedge the suite).
            self.slow_gate.wait(timeout=5)
        range_header = (self.headers.get("Range") or "").strip()
        if (range_header and not self.ignore_range
                and (self.range_support or self.range_status)):
            if self.range_status:
                self.send_response(self.range_status)
                self.send_header("Content-Length", "0")
                self.end_headers()
                return
            span = _range_span(range_header, len(body))
            if span:
                start, end = span
                if (self.hold_range_start is not None
                        and start == self.hold_range_start):
                    if self.hold_release is not None:
                        self.hold_release.wait(timeout=10)
                    self.send_response(self.hold_status)
                    self.send_header("Content-Length", "0")
                    self.end_headers()
                    return
                self.send_response(206)
                self.send_header("Content-Range", f"bytes {start}-{end}/{len(body)}")
                self.send_header("Content-Length", str(end - start + 1))
                self.send_header("Accept-Ranges", "bytes")
                self.end_headers()
                self.wfile.write(body[start:end + 1])
                return
        self.send_response(status)
        for key, value in headers.items():
            self.send_header(key, value)
        if "Content-Length" not in headers:
            self.send_header("Content-Length", str(len(body)))
        self.end_headers()
        self.wfile.write(body)

    def log_message(self, *args):
        pass

    def handle_error(self, request, client_address):
        # A cancelled or timed-out transfer closes its socket mid-body by
        # design; the default traceback is noise from the test double.
        pass


def _range_span(range_header: str, size: int):
    """The (start, end) a ``bytes=N-`` or ``bytes=N-M`` request asks for."""
    if not range_header.lower().startswith("bytes="):
        return None
    first, _, last = range_header[len("bytes="):].strip().partition("-")
    try:
        start = int(first)
        end = int(last) if last else size - 1
    except ValueError:
        return None
    if not 0 <= start < size:
        return None
    end = min(end, size - 1)
    if end < start:
        return None
    return start, end


@pytest.fixture
def http_server():
    handler = type("Handler", (_RouteHandler,), {"routes": {}, "hits": {}, "slow_gate": None})
    # The routes dict must be per-instance; class attrs above are templates.
    handler.routes = {}
    handler.hits = {}
    handler.request_headers = []
    handler.heads = []
    handler.hold_range_start = None
    handler.hold_release = None
    handler.ignore_range = False
    handler.head_gate = None
    server = ThreadingHTTPServer(("127.0.0.1", 0), handler)
    thread = threading.Thread(target=server.serve_forever, daemon=True)
    thread.start()
    yield handler, f"http://127.0.0.1:{server.server_address[1]}"
    server.shutdown()
    server.server_close()


def _release_payload(tag="v99.0.0", asset=True, prerelease=None, zip_asset=False,
                     body=None, size=30644236):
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
            "browser_download_url": _download_url(
                tag, f"ShamsiTraySetup-{tag.lstrip('v')}.exe"),
            "digest": "sha256:" + "ab" * 32,
            "size": size,
        })
    if zip_asset:
        payload["assets"].append({
            "name": f"ShamsiTrayPortable-{tag.lstrip('v')}.zip",
            "browser_download_url": _download_url(
                tag, f"ShamsiTrayPortable-{tag.lstrip('v')}.zip"),
            "digest": "sha256:" + "cd" * 32,
            "size": 51925549,
        })
    if prerelease is not None:
        payload["prerelease"] = prerelease
    return json.dumps(payload).encode()


def _feed_payload(tag="v99.0.0", notes="", schema=1, setup=True, zip_asset=False,
                  setup_sha="ab" * 32, setup_size=30644236):
    """A static ``update.json``: the release's files, and nothing about URLs."""
    assets = []
    if setup:
        assets.append({
            "name": f"ShamsiTraySetup-{tag.lstrip('v')}.exe",
            "size": setup_size,
            "sha256": setup_sha,
        })
    if zip_asset:
        assets.append({
            "name": f"ShamsiTrayPortable-{tag.lstrip('v')}.zip",
            "size": 51925549,
            "sha256": "cd" * 32,
        })
    return json.dumps({
        "schema": schema,
        "tag": tag,
        "notes": notes,
        "assets": assets,
    }).encode()


def _holidays_payload(version=990001):
    return json.dumps({
        "version": version,
        "holidays": {"1405": {"01-01": ["نوروز"], "03-15": ["جشن"]}},
    }).encode()


@pytest.fixture
def checker(user_data, qtbot):
    """The checker the tray builds: a cache over the temp settings store."""
    return UpdateChecker(
        current_data_version=0,
        cache=UpdateCache(JsonSettings(APP_CONFIG.SETTINGS_FILE_PATH)))


def _collect(checker):
    got = {"app": [], "holidays": 0, "none": 0, "failed": [], "concluded": [],
           "rounds": []}
    checker.app_update_available.connect(
        lambda v, u, s, n, size: got["app"].append((v, u, s, n, size)))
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
    monkeypatch.setattr(APP_CONFIG, "APP_UPDATE_FEED_URL", f"{base}/feed")
    monkeypatch.setenv(HOLIDAYS_URL_ENV, f"{base}/holidays.json")

    got = _collect(checker)
    checker.check()
    qtbot.waitUntil(lambda: bool(got["concluded"]), timeout=10000)

    assert len(got["app"]) == 1
    version, url, sha, notes, size = got["app"][0]
    assert version == "99.0.0"
    assert size == 30644236
    assert url == _download_url("v99.0.0", "ShamsiTraySetup-99.0.0.exe")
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
    monkeypatch.setattr(APP_CONFIG, "APP_UPDATE_FEED_URL", f"{base}/feed")
    monkeypatch.setenv(HOLIDAYS_URL_ENV, f"{base}/holidays.json")

    got = _collect(checker)
    checker.check()
    qtbot.waitUntil(lambda: bool(got["concluded"]), timeout=10000)

    assert got["app"][0][3] == "- Added the **portable updater**"


def test_check_uses_github_url_without_env_override(http_server, checker, qtbot, monkeypatch, user_data):
    handler, base = http_server
    handler.routes["/api"] = (200, {}, _release_payload("1.0.0"))
    handler.routes[APP_CONFIG.HOLIDAYS_UPDATE_URL] = (200, {}, _holidays_payload(0))
    monkeypatch.setattr(APP_CONFIG, "APP_RELEASES_API_URL", f"{base}/api")
    monkeypatch.setattr(APP_CONFIG, "APP_UPDATE_FEED_URL", f"{base}/feed")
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
    monkeypatch.setattr(APP_CONFIG, "APP_UPDATE_FEED_URL", f"{base}/feed")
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
    monkeypatch.setattr(APP_CONFIG, "APP_UPDATE_FEED_URL", f"{base}/feed")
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
    monkeypatch.setattr(APP_CONFIG, "APP_UPDATE_FEED_URL", f"{base}/feed")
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
    monkeypatch.setattr(APP_CONFIG, "APP_UPDATE_FEED_URL", f"{base}/feed")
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
    monkeypatch.setattr(APP_CONFIG, "APP_UPDATE_FEED_URL", "http://127.0.0.1:9/feed")
    monkeypatch.setenv(HOLIDAYS_URL_ENV, "http://127.0.0.1:9/holidays.json")

    got = _collect(checker)
    checker.check()
    qtbot.waitUntil(lambda: bool(got["concluded"]), timeout=10000)
    assert got["failed"] == [FAILURE_UNREACHABLE]
    assert checker.app_failure_reason() == FAILURE_UNREACHABLE
    assert got["concluded"] == [True]
    assert got["none"] == 0


def test_check_bad_json_counts_as_failed(http_server, checker, qtbot, monkeypatch, user_data):
    handler, base = http_server
    handler.routes["/api"] = (200, {}, b"this is not json{")
    handler.routes["/holidays.json"] = (200, {}, b"nor is this]")
    monkeypatch.setattr(APP_CONFIG, "APP_RELEASES_API_URL", f"{base}/api")
    monkeypatch.setattr(APP_CONFIG, "APP_UPDATE_FEED_URL", f"{base}/feed")
    monkeypatch.setenv(HOLIDAYS_URL_ENV, f"{base}/holidays.json")

    got = _collect(checker)
    checker.check()
    qtbot.waitUntil(lambda: bool(got["concluded"]), timeout=10000)
    # An unreadable body is GitHub answering with something unusable: the
    # user's connection had nothing to do with it.
    assert got["failed"] == [FAILURE_SERVER]
    assert got["concluded"] == [True]

def test_check_release_without_a_flavor_asset_is_unavailable(http_server, checker, qtbot, monkeypatch, user_data):
    """A newer release with no update asset for the running flavor is
    UNAVAILABLE, not "current": a manual check must not say «بروز است» while a
    newer release sits on the server, and no clean "last checked" is stamped."""
    handler, base = http_server
    handler.routes["/api"] = (200, {}, _release_payload("99.0.0", asset=False))
    handler.routes["/holidays.json"] = (200, {}, _holidays_payload(990001))
    monkeypatch.setattr(APP_CONFIG, "APP_RELEASES_API_URL", f"{base}/api")
    monkeypatch.setattr(APP_CONFIG, "APP_UPDATE_FEED_URL", f"{base}/feed")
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
    monkeypatch.setattr(APP_CONFIG, "APP_UPDATE_FEED_URL", f"{base}/feed")
    monkeypatch.setenv(HOLIDAYS_URL_ENV, f"{base}/holidays.json")

    got = _collect(checker)
    checker.check()
    qtbot.waitUntil(lambda: bool(got["concluded"]), timeout=10000)

    assert len(got["app"]) == 1
    version, url, sha, _notes, size = got["app"][0]
    assert version == "99.0.0"
    assert url.endswith("ShamsiTrayPortable-99.0.0.zip")
    assert sha == "cd" * 32
    assert size == 51925549   # the ZIP's own size, not the installer's


def test_check_reports_the_assets_own_size_to_the_offer(
        http_server, checker, qtbot, monkeypatch, user_data):
    """The size is a fact of the RELEASE, so the offer can say what a download
    will cost before a byte of it is fetched."""
    handler, base = http_server
    handler.routes["/api"] = (200, {}, _release_payload(size=30644236))
    handler.routes["/holidays.json"] = (200, {}, _holidays_payload(990001))
    monkeypatch.setattr(APP_CONFIG, "APP_RELEASES_API_URL", f"{base}/api")
    monkeypatch.setattr(APP_CONFIG, "APP_UPDATE_FEED_URL", f"{base}/feed")
    monkeypatch.setenv(HOLIDAYS_URL_ENV, f"{base}/holidays.json")

    got = _collect(checker)
    checker.check()
    qtbot.waitUntil(lambda: len(got["app"]) == 1, timeout=10000)
    assert got["app"][0][4] == 30644236

    # 0 means the release named no size; the offer words that as "no size",
    # never as a zero-byte download.
    handler.routes["/api"] = (200, {}, _release_payload(tag="v99.0.1", size=None))
    checker.check()
    qtbot.waitUntil(lambda: len(got["app"]) == 2, timeout=10000)
    assert got["app"][1][4] == 0


def test_portable_check_reports_unavailable_on_installer_only_release(http_server, checker, qtbot, monkeypatch, user_data):
    """A portable copy is never offered the installer: an exe-only release is
    UNAVAILABLE for it (a portable zip has not been published), and a manual
    check does not answer «بروز است» for lack of the right asset."""
    monkeypatch.setattr(APP_CONFIG, "IS_PORTABLE_BUILD", True)
    handler, base = http_server
    handler.routes["/api"] = (200, {}, _release_payload("99.0.0"))
    handler.routes["/holidays.json"] = (200, {}, _holidays_payload(990001))
    monkeypatch.setattr(APP_CONFIG, "APP_RELEASES_API_URL", f"{base}/api")
    monkeypatch.setattr(APP_CONFIG, "APP_UPDATE_FEED_URL", f"{base}/feed")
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
        monkeypatch.setattr(APP_CONFIG, "APP_UPDATE_FEED_URL", f"{base}/feed")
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

    def fake_get(url, handler, extra_headers=None):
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

    assert clear_applied_installer(settings, "1.4.5") == "1.4.5"
    assert not payload.exists()
    assert not settings.value(APP_CONFIG.PENDING_INSTALLER_PATH_SETTING_KEY)
    assert not settings.value(APP_CONFIG.PENDING_INSTALLER_TARGET_SETTING_KEY)


def test_the_cleanup_pads_versions_like_every_other_comparison(
        tmp_path, monkeypatch):
    """``1.4 == 1.4.0``: the release tag and the version resource need not
    spell the same number of parts."""
    settings, payload = _recorded_installer(tmp_path, monkeypatch,
                                            target="1.4")

    assert clear_applied_installer(settings, "1.4.0") == "1.4"
    assert not payload.exists()


def test_a_boot_at_another_version_keeps_the_installer(
        tmp_path, monkeypatch):
    """Equality, never «newer»: a later install is not proof THIS file ran."""
    settings, payload = _recorded_installer(tmp_path, monkeypatch)

    assert clear_applied_installer(settings, "1.4.4") == ""
    assert payload.is_file()
    assert settings.value(APP_CONFIG.PENDING_INSTALLER_PATH_SETTING_KEY)


def test_a_payload_windows_already_swept_only_clears_the_record(
        tmp_path, monkeypatch):
    settings, payload = _recorded_installer(tmp_path, monkeypatch)
    payload.unlink()

    assert clear_applied_installer(settings, "1.4.5") == "1.4.5"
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

    assert clear_applied_installer(settings, "1.4.5") == "1.4.5"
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

    assert clear_applied_installer(settings, "1.4.5") == ""
    assert settings.value(APP_CONFIG.PENDING_INSTALLER_PATH_SETTING_KEY)
    assert settings.value(APP_CONFIG.PENDING_INSTALLER_TARGET_SETTING_KEY)


def test_an_unrecorded_boot_reads_nothing(tmp_path, monkeypatch):
    settings = _DictSettings()

    assert clear_applied_installer(settings, "1.4.5") == ""
    assert settings.values == {}


def test_discarding_a_retained_installer_clears_the_pair_and_temp_payload(
        tmp_path, monkeypatch):
    """A fresh installation over retained data inherits update bookkeeping
    from the old copy; nothing it names may become an announcement, and a
    payload still inside the temp dir is cleaned up silently."""
    settings, payload = _recorded_installer(tmp_path, monkeypatch)

    discard_pending_installer(settings)

    assert not payload.exists()
    assert not settings.value(APP_CONFIG.PENDING_INSTALLER_PATH_SETTING_KEY)
    assert not settings.value(APP_CONFIG.PENDING_INSTALLER_TARGET_SETTING_KEY)


def test_discarding_an_installer_outside_the_temp_dir_only_forgets_it(
        tmp_path, monkeypatch):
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

    discard_pending_installer(settings)

    assert outside.is_file()
    assert not settings.value(APP_CONFIG.PENDING_INSTALLER_PATH_SETTING_KEY)
    assert not settings.value(APP_CONFIG.PENDING_INSTALLER_TARGET_SETTING_KEY)


def test_discarding_an_unremovable_installer_still_clears_the_pair(
        tmp_path, monkeypatch):
    settings, payload = _recorded_installer(tmp_path, monkeypatch)
    real_unlink = type(payload).unlink

    def refusing_unlink(self, *args, **kwargs):
        if self.name == payload.name:
            raise PermissionError("still running")
        return real_unlink(self, *args, **kwargs)

    monkeypatch.setattr(type(payload), "unlink", refusing_unlink)

    discard_pending_installer(settings)

    assert payload.is_file()
    assert not settings.value(APP_CONFIG.PENDING_INSTALLER_PATH_SETTING_KEY)
    assert not settings.value(APP_CONFIG.PENDING_INSTALLER_TARGET_SETTING_KEY)


def test_discarding_an_unrecorded_installer_writes_nothing():
    settings = _DictSettings()

    discard_pending_installer(settings)

    assert settings.values == {}


# --- update download ----------------------------------------------------------


def test_content_range_start_reads_the_first_byte():
    assert _content_range_start(b"bytes 1234-5678/9012") == 1234
    assert _content_range_start(b"bytes 0-10/11") == 0
    assert _content_range_start(b"") is None
    assert _content_range_start(b"items 1-2/3") is None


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


def test_download_truncated_body_keeps_the_prefix_a_retry_resumes(http_server, checker, qtbot, tmp_path):
    """Server declares more Content-Length than it sends, then closes.

    The bytes it did deliver stay in the .part: that prefix is what a retry
    continues from instead of fetching the whole asset again.
    """
    handler, base = http_server
    payload = b"x" * 60000
    handler.routes["/installer.exe"] = (200, {"Content-Length": str(len(payload))}, payload[:20000])
    destination = tmp_path / "ShamsiTraySetup-99.0.0.exe"
    part = destination.with_name(destination.name + ".part")

    failed = []
    checker.download_failed.connect(lambda reason: failed.append(reason))
    checker.download_update(f"{base}/installer.exe", destination,
                               hashlib.sha256(payload).hexdigest())
    qtbot.waitUntil(lambda: bool(failed), timeout=15000)

    assert failed and "canceled" not in failed[0]
    assert not destination.exists()
    assert part.exists() and part.read_bytes() == payload[:20000]

    # The retry continues it once the server can answer a range request.
    handler.range_support = True
    handler.routes["/installer.exe"] = (200, {}, payload)
    with qtbot.waitSignal(checker.update_downloaded, timeout=15000) as blocker:
        checker.download_update(f"{base}/installer.exe", destination,
                                   hashlib.sha256(payload).hexdigest())

    assert blocker.args == [str(destination), "",
                            hashlib.sha256(payload).hexdigest()]
    assert destination.read_bytes() == payload
    assert not part.exists()
    assert handler.request_headers[-1].get("Range") == "bytes=20000-"


def test_a_transport_failure_after_a_valid_resume_keeps_the_prefix(
        checker, qtbot, tmp_path):
    """A dropped link mid-206 must not throw away the collected prefix: the
    retry continues from where the bytes stopped instead of starting over."""
    payload = b"z" * 100000
    prefix = payload[:40000]
    destination = tmp_path / "ShamsiTraySetup-99.0.0.exe"
    part = destination.with_name(destination.name + ".part")
    part.write_bytes(prefix)
    seen = []

    class TruncatedResume(BaseHTTPRequestHandler):
        def do_GET(self):
            seen.append(dict(self.headers.items()))
            self.send_response(206)
            self.send_header(
                "Content-Range",
                f"bytes {len(prefix)}-{len(payload) - 1}/{len(payload)}")
            self.send_header("Content-Length",
                             str(len(payload) - len(prefix)))
            self.end_headers()
            self.wfile.write(payload[len(prefix):len(prefix) + 2000])
            self.wfile.flush()

        def log_message(self, *args):
            pass

        def handle_error(self, request, client_address):
            pass

    server = ThreadingHTTPServer(("127.0.0.1", 0), TruncatedResume)
    thread = threading.Thread(target=server.serve_forever, daemon=True)
    thread.start()
    failed = []
    try:
        checker.download_failed.connect(lambda reason: failed.append(reason))
        checker.download_update(
            f"http://127.0.0.1:{server.server_address[1]}/installer.exe",
            destination, hashlib.sha256(payload).hexdigest())
        qtbot.waitUntil(lambda: bool(failed), timeout=15000)
    finally:
        server.shutdown()
        server.server_close()

    assert failed and "canceled" not in failed[0]
    assert len(seen) == 1                      # no from-zero restart
    assert seen[0].get("Range") == f"bytes={len(prefix)}-"
    assert not destination.exists()
    assert part.exists()
    kept = part.read_bytes()
    assert kept.startswith(prefix)
    assert len(kept) > len(prefix)             # the newly received bytes stay too


def test_download_resumes_a_part_from_the_byte_it_holds(http_server, checker, qtbot, tmp_path):
    """A .part left behind is continued with ``Range``, not refetched whole."""
    handler, base = http_server
    handler.range_support = True
    payload = b"A" * 70000 + b"B" * 30000
    handler.routes["/installer.exe"] = (200, {}, payload)
    destination = tmp_path / "ShamsiTraySetup-99.0.0.exe"
    destination.with_name(destination.name + ".part").write_bytes(payload[:40000])

    progress = []
    checker.download_progress.connect(lambda r, t: progress.append((r, t)))
    with qtbot.waitSignal(checker.update_downloaded, timeout=15000) as blocker:
        checker.download_update(f"{base}/installer.exe", destination,
                                   hashlib.sha256(payload).hexdigest(), "99.0.0")

    assert blocker.args == [str(destination), "99.0.0",
                            hashlib.sha256(payload).hexdigest()]
    assert destination.read_bytes() == payload
    assert handler.hits["/installer.exe"] == 1
    assert handler.request_headers[0].get("Range") == "bytes=40000-"
    # The dialog's counter names the whole asset, not this connection's share.
    assert progress[-1] == (len(payload), len(payload))


def test_download_takes_the_whole_body_when_the_server_ignores_the_range(http_server, checker, qtbot, tmp_path):
    """A 200 answer to a Range request must replace the prefix, not extend it."""
    handler, base = http_server
    payload = b"the real installer" * 4000
    handler.routes["/installer.exe"] = (200, {}, payload)
    destination = tmp_path / "ShamsiTraySetup-99.0.0.exe"
    destination.with_name(destination.name + ".part").write_bytes(payload[:5000])

    failed = []
    checker.download_failed.connect(lambda reason: failed.append(reason))
    with qtbot.waitSignal(checker.update_downloaded, timeout=15000) as blocker:
        checker.download_update(f"{base}/installer.exe", destination,
                                   hashlib.sha256(payload).hexdigest())

    assert failed == []
    assert blocker.args == [str(destination), "",
                            hashlib.sha256(payload).hexdigest()]
    assert destination.read_bytes() == payload            # not prefix + whole
    assert handler.request_headers[0].get("Range") == "bytes=5000-"


def test_download_restarts_from_zero_when_the_resumed_bytes_fail_the_digest(http_server, checker, qtbot, tmp_path):
    """A stale .part from the same file name is dropped, once, on a bad digest."""
    handler, base = http_server
    handler.range_support = True
    payload = b"release bytes" * 2000
    handler.routes["/installer.exe"] = (200, {}, payload)
    destination = tmp_path / "ShamsiTraySetup-99.0.0.exe"
    # A prefix of the right length that belongs to no version of this asset.
    destination.with_name(destination.name + ".part").write_bytes(b"stale" * 2000)

    failed = []
    checker.download_failed.connect(lambda reason: failed.append(reason))
    with qtbot.waitSignal(checker.update_downloaded, timeout=15000) as blocker:
        checker.download_update(f"{base}/installer.exe", destination,
                                   hashlib.sha256(payload).hexdigest())

    assert failed == []
    assert blocker.args == [str(destination), "",
                            hashlib.sha256(payload).hexdigest()]
    assert destination.read_bytes() == payload
    assert handler.hits["/installer.exe"] == 2            # resumed, then whole
    assert handler.request_headers[1].get("Range") is None


def test_download_restarts_from_zero_when_the_server_refuses_the_range(http_server, checker, qtbot, tmp_path):
    """416 leaves nothing to continue, so the asset is fetched whole."""
    handler, base = http_server
    handler.range_status = 416
    payload = b"installer" * 3000
    handler.routes["/installer.exe"] = (200, {}, payload)
    destination = tmp_path / "ShamsiTraySetup-99.0.0.exe"
    destination.with_name(destination.name + ".part").write_bytes(payload[:9000])

    failed = []
    checker.download_failed.connect(lambda reason: failed.append(reason))
    with qtbot.waitSignal(checker.update_downloaded, timeout=15000) as blocker:
        checker.download_update(f"{base}/installer.exe", destination,
                                   hashlib.sha256(payload).hexdigest())

    assert failed == []
    assert blocker.args == [str(destination), "",
                            hashlib.sha256(payload).hexdigest()]
    assert destination.read_bytes() == payload
    assert handler.hits["/installer.exe"] == 2
    assert handler.request_headers[1].get("Range") is None


def test_download_restart_happens_only_once(http_server, checker, qtbot, tmp_path):
    """A digest that never matches keeps its failure instead of looping."""
    handler, base = http_server
    payload = b"real installer bytes"
    handler.routes["/installer.exe"] = (200, {}, payload)
    destination = tmp_path / "ShamsiTraySetup-99.0.0.exe"
    destination.with_name(destination.name + ".part").write_bytes(b"stale prefix")

    failed = []
    checker.download_failed.connect(lambda reason: failed.append(reason))
    checker.download_update(f"{base}/installer.exe", destination, "00" * 32)
    qtbot.waitUntil(lambda: bool(failed), timeout=15000)
    qtbot.wait(200)

    assert failed == ["Downloaded update failed the sha256 check; it was not saved."]
    assert handler.hits["/installer.exe"] == 2


# --- parallel transfer: the fresh-download fast path -------------------------

_SEGMENT_SPAN = 700_000
# Over DOWNLOAD_SEGMENT_MIN_BYTES, and exactly six equal spans of _SEGMENT_SPAN.
_SEGMENTED_SIZE = DOWNLOAD_SEGMENTS * _SEGMENT_SPAN


def _segmented_payload(size: int = _SEGMENTED_SIZE) -> bytes:
    return b"0123456789abcdef" * (size // 16) + b"x" * (size % 16)


def _segment_spans(request_headers):
    return (sorted(_range_span(h["Range"], _SEGMENTED_SIZE)
                   for h in request_headers if h.get("Range")))


def test_download_splits_a_large_asset_into_parallel_ranges(http_server, checker, qtbot, tmp_path):
    """A fresh transfer over the floor is fetched as six byte ranges in one
    pass, and the assembled file still has to pass the digest."""
    handler, base = http_server
    handler.range_support = True
    payload = _segmented_payload()
    handler.routes["/installer.exe"] = (200, {}, payload)
    destination = tmp_path / "ShamsiTraySetup-99.0.0.exe"
    part = destination.with_name(destination.name + ".part")

    progress = []
    checker.download_progress.connect(lambda r, t: progress.append((r, t)))
    with qtbot.waitSignal(checker.update_downloaded, timeout=20000) as blocker:
        checker.download_update(f"{base}/installer.exe", destination,
                                hashlib.sha256(payload).hexdigest(), "99.0.0")

    assert blocker.args == [str(destination), "99.0.0",
                            hashlib.sha256(payload).hexdigest()]
    assert destination.read_bytes() == payload
    assert not part.exists()
    assert len(handler.heads) == 1                    # one probe, once
    spans = _segment_spans(handler.request_headers)
    assert len(spans) == DOWNLOAD_SEGMENTS
    assert spans[0][0] == 0
    assert all(left[1] + 1 == right[0] for left, right in zip(spans, spans[1:]))
    assert spans[-1][1] == len(payload) - 1
    assert progress[-1] == (len(payload), len(payload))


def test_download_keeps_one_stream_when_the_server_offers_no_ranges(http_server, checker, qtbot, tmp_path):
    """A probe that comes back without range support takes the old path."""
    handler, base = http_server
    payload = _segmented_payload()
    handler.routes["/installer.exe"] = (200, {}, payload)
    destination = tmp_path / "ShamsiTraySetup-99.0.0.exe"

    with qtbot.waitSignal(checker.update_downloaded, timeout=20000) as blocker:
        checker.download_update(f"{base}/installer.exe", destination,
                                hashlib.sha256(payload).hexdigest())

    assert blocker.args == [str(destination), "",
                            hashlib.sha256(payload).hexdigest()]
    assert destination.read_bytes() == payload
    assert len(handler.heads) == 1
    assert handler.hits["/installer.exe"] == 1
    assert all("Range" not in h for h in handler.request_headers)


def test_download_falls_back_to_one_stream_when_range_gets_get_200(
        http_server, checker, qtbot, tmp_path):
    """A server can advertise Accept-Ranges on HEAD and still ignore Range on
    GET; the split is dropped and the asset fetched whole, never spliced into
    segment offsets."""
    handler, base = http_server
    handler.range_support = True
    handler.ignore_range = True
    payload = _segmented_payload()
    handler.routes["/installer.exe"] = (200, {}, payload)
    destination = tmp_path / "ShamsiTraySetup-99.0.0.exe"
    part = destination.with_name(destination.name + ".part")

    failed = []
    checker.download_failed.connect(lambda reason: failed.append(reason))
    with qtbot.waitSignal(checker.update_downloaded, timeout=20000) as blocker:
        checker.download_update(f"{base}/installer.exe", destination,
                                hashlib.sha256(payload).hexdigest(), "99.0.0")

    assert failed == []
    assert blocker.args == [str(destination), "99.0.0",
                            hashlib.sha256(payload).hexdigest()]
    assert destination.read_bytes() == payload
    assert not part.exists()
    plain = [h for h in handler.request_headers if h.get("Range") is None]
    assert len(plain) == 1                 # the single-stream fallback
    assert any(h.get("Range") for h in handler.request_headers)


def test_cancel_download_during_the_size_probe(http_server, checker, qtbot, tmp_path):
    """Cancel before HEAD answers aborts the probe and leaves no .part."""
    handler, base = http_server
    handler.range_support = True
    handler.head_gate = threading.Event()
    payload = _segmented_payload()
    handler.routes["/installer.exe"] = (200, {}, payload)
    destination = tmp_path / "ShamsiTraySetup-99.0.0.exe"
    part = destination.with_name(destination.name + ".part")

    failed = []
    checker.download_failed.connect(lambda reason: failed.append(reason))
    try:
        assert checker.download_update(f"{base}/installer.exe", destination,
                                       hashlib.sha256(payload).hexdigest()) is True
        qtbot.waitUntil(lambda: bool(handler.heads), timeout=5000)
        assert checker.is_downloading()
        checker.cancel_download()
        assert not checker.is_downloading()
        handler.head_gate.set()
        qtbot.waitUntil(lambda: bool(failed), timeout=10000)
    finally:
        handler.head_gate.set()

    assert failed == ["canceled"]
    assert not destination.exists()
    assert not part.exists()
    assert handler.hits.get("/installer.exe", 0) == 0


def test_a_disk_write_failure_mid_download_fails_cleanly(
        http_server, checker, qtbot, tmp_path, monkeypatch):
    """An OSError while storing a segment must surface as download_failed, not
    escape a Qt slot and abort the process."""
    handler, base = http_server
    handler.range_support = True
    payload = _segmented_payload()
    handler.routes["/installer.exe"] = (200, {}, payload)
    destination = tmp_path / "ShamsiTraySetup-99.0.0.exe"
    part = destination.with_name(destination.name + ".part")
    part_path = os.fspath(part)

    class _FailWrite:
        def __init__(self, wrapped):
            self._wrapped = wrapped

        def write(self, data):
            raise OSError("disk full")

        def __getattr__(self, name):
            return getattr(self._wrapped, name)

    real_open = builtins.open

    def failing_open(file, mode="r", *args, **kwargs):
        handle = real_open(file, mode, *args, **kwargs)
        try:
            path = os.fspath(file)
        except TypeError:
            return handle
        if path == part_path and "w+" in mode:
            return _FailWrite(handle)
        return handle

    monkeypatch.setattr(builtins, "open", failing_open)
    failed = []
    checker.download_failed.connect(lambda reason: failed.append(reason))
    checker.download_update(f"{base}/installer.exe", destination,
                            hashlib.sha256(payload).hexdigest())
    qtbot.waitUntil(lambda: bool(failed), timeout=15000)

    assert failed == ["disk full"]
    assert not destination.exists()
    assert not part.exists()
    assert not checker.is_downloading()


def test_download_keeps_one_stream_for_an_asset_under_the_floor(http_server, checker, qtbot, tmp_path):
    """Splitting a small asset costs more round trips than it saves."""
    handler, base = http_server
    handler.range_support = True
    payload = b"small installer bytes" * 2000
    handler.routes["/installer.exe"] = (200, {}, payload)
    destination = tmp_path / "ShamsiTraySetup-99.0.0.exe"

    with qtbot.waitSignal(checker.update_downloaded, timeout=15000) as blocker:
        checker.download_update(f"{base}/installer.exe", destination,
                                hashlib.sha256(payload).hexdigest())

    assert blocker.args == [str(destination), "",
                            hashlib.sha256(payload).hexdigest()]
    assert destination.read_bytes() == payload
    assert handler.hits["/installer.exe"] == 1
    assert all("Range" not in h for h in handler.request_headers)


def test_download_falls_back_when_the_size_probe_is_refused(http_server, checker, qtbot, tmp_path):
    """A server that will not answer a HEAD still gets the asset fetched."""
    handler, base = http_server
    handler.range_support = True
    handler.head_status = 405
    payload = _segmented_payload()
    handler.routes["/installer.exe"] = (200, {}, payload)
    destination = tmp_path / "ShamsiTraySetup-99.0.0.exe"

    with qtbot.waitSignal(checker.update_downloaded, timeout=20000) as blocker:
        checker.download_update(f"{base}/installer.exe", destination,
                                hashlib.sha256(payload).hexdigest())

    assert blocker.args == [str(destination), "",
                            hashlib.sha256(payload).hexdigest()]
    assert destination.read_bytes() == payload
    assert len(handler.heads) == 1
    assert handler.hits["/installer.exe"] == 1
    assert all("Range" not in h for h in handler.request_headers)


def test_cancel_download_stops_every_segment(http_server, checker, qtbot, tmp_path):
    """Stopping covers the whole pool: the complete ranges from zero survive
    as a contiguous prefix, and the next attempt resumes from it."""
    handler, base = http_server
    handler.range_support = True
    hold = threading.Event()
    handler.hold_release = hold
    handler.hold_range_start = 5 * _SEGMENT_SPAN      # hold the last segment
    payload = _segmented_payload()
    handler.routes["/installer.exe"] = (200, {}, payload)
    destination = tmp_path / "ShamsiTraySetup-99.0.0.exe"
    part = destination.with_name(destination.name + ".part")

    progress = []
    failed = []
    checker.download_progress.connect(lambda r, t: progress.append((r, t)))
    checker.download_failed.connect(lambda reason: failed.append(reason))
    checker.download_update(f"{base}/installer.exe", destination,
                            hashlib.sha256(payload).hexdigest())
    qtbot.waitUntil(lambda: bool(progress) and progress[-1][0] >= 5 * _SEGMENT_SPAN,
                    timeout=20000)
    checker.cancel_download()
    qtbot.waitUntil(lambda: bool(failed), timeout=10000)
    hold.set()

    assert failed == ["canceled"]
    assert not destination.exists()
    assert part.exists()
    assert part.stat().st_size == 5 * _SEGMENT_SPAN
    assert part.read_bytes() == payload[:5 * _SEGMENT_SPAN]

    handler.hold_range_start = None
    with qtbot.waitSignal(checker.update_downloaded, timeout=20000) as blocker:
        checker.download_update(f"{base}/installer.exe", destination,
                                hashlib.sha256(payload).hexdigest())
    assert blocker.args == [str(destination), "",
                            hashlib.sha256(payload).hexdigest()]
    assert destination.read_bytes() == payload
    assert not part.exists()
    assert handler.request_headers[-1].get("Range") == f"bytes={5 * _SEGMENT_SPAN}-"


def test_a_failed_segment_keeps_the_contiguous_prefix_a_retry_resumes(http_server, checker, qtbot, tmp_path):
    """A preallocated file is no prefix, so the retry gets only the run of
    complete ranges from zero - and continues that as one stream."""
    handler, base = http_server
    handler.range_support = True
    hold = threading.Event()
    handler.hold_release = hold
    handler.hold_range_start = 5 * _SEGMENT_SPAN      # the last range fails
    payload = _segmented_payload()
    handler.routes["/installer.exe"] = (200, {}, payload)
    destination = tmp_path / "ShamsiTraySetup-99.0.0.exe"
    part = destination.with_name(destination.name + ".part")

    progress = []
    failed = []
    checker.download_progress.connect(lambda r, t: progress.append((r, t)))
    checker.download_failed.connect(lambda reason: failed.append(reason))
    checker.download_update(f"{base}/installer.exe", destination,
                            hashlib.sha256(payload).hexdigest())
    qtbot.waitUntil(lambda: bool(progress) and progress[-1][0] >= 5 * _SEGMENT_SPAN,
                    timeout=20000)
    hold.set()
    qtbot.waitUntil(lambda: bool(failed), timeout=20000)

    assert not destination.exists()
    assert part.exists()
    assert part.stat().st_size == 5 * _SEGMENT_SPAN
    assert part.read_bytes() == payload[:5 * _SEGMENT_SPAN]

    handler.hold_range_start = None
    with qtbot.waitSignal(checker.update_downloaded, timeout=20000) as blocker:
        checker.download_update(f"{base}/installer.exe", destination,
                                hashlib.sha256(payload).hexdigest())
    assert blocker.args == [str(destination), "",
                            hashlib.sha256(payload).hexdigest()]
    assert destination.read_bytes() == payload
    assert not part.exists()
    assert handler.request_headers[-1].get("Range") == f"bytes={5 * _SEGMENT_SPAN}-"


def test_stopping_mid_download_keeps_the_prefix_the_next_attempt_resumes(
        checker, qtbot, tmp_path):
    """Explicit stop keeps the bytes already received, and the next attempt
    continues them with Range instead of starting over."""
    payload = b"0123456789abcdef" * 4000
    cut = 40000
    started = threading.Event()
    release = threading.Event()
    seen_ranges = []

    class StopMidBody(BaseHTTPRequestHandler):
        def do_HEAD(self):
            self.send_response(200)
            self.send_header("Content-Length", str(len(payload)))
            self.end_headers()

        def do_GET(self):
            range_header = self.headers.get("Range")
            seen_ranges.append(range_header)
            if range_header:
                span = _range_span(range_header, len(payload))
                if span:
                    start, end = span
                    self.send_response(206)
                    self.send_header(
                        "Content-Range",
                        f"bytes {start}-{end}/{len(payload)}")
                    self.send_header("Content-Length", str(end - start + 1))
                    self.end_headers()
                    self.wfile.write(payload[start:end + 1])
                    return
            self.send_response(200)
            self.send_header("Content-Length", str(len(payload)))
            self.end_headers()
            if started.is_set():
                self.wfile.write(payload)
                return
            self.wfile.write(payload[:cut])
            self.wfile.flush()
            started.set()
            release.wait(timeout=30)

        def log_message(self, *args):
            pass

        def handle_error(self, request, client_address):
            pass

    server = ThreadingHTTPServer(("127.0.0.1", 0), StopMidBody)
    thread = threading.Thread(target=server.serve_forever, daemon=True)
    thread.start()
    destination = tmp_path / "ShamsiTraySetup-99.0.0.exe"
    part = destination.with_name(destination.name + ".part")
    failed = []
    checker.download_failed.connect(lambda reason: failed.append(reason))
    base = f"http://127.0.0.1:{server.server_address[1]}/installer.exe"
    try:
        checker.download_update(
            base, destination, hashlib.sha256(payload).hexdigest())
        qtbot.waitUntil(
            lambda: started.is_set() and part.exists()
            and part.stat().st_size >= cut, timeout=15000)
        checker.cancel_download()
        qtbot.waitUntil(lambda: bool(failed), timeout=10000)

        assert failed == ["canceled"]
        assert not destination.exists()
        assert part.exists()
        kept = part.read_bytes()
        assert payload.startswith(kept)
        assert len(kept) == cut

        with qtbot.waitSignal(checker.update_downloaded, timeout=15000) as blocker:
            checker.download_update(
                base, destination, hashlib.sha256(payload).hexdigest())
        assert blocker.args == [str(destination), "",
                                hashlib.sha256(payload).hexdigest()]
        assert destination.read_bytes() == payload
        assert not part.exists()
        assert seen_ranges[-1] == f"bytes={len(kept)}-"
    finally:
        release.set()
        server.shutdown()
        server.server_close()


def test_cancel_download_aborts_and_cleans_up(http_server, checker, qtbot, tmp_path):
    """A stop before any byte arrives yields download_failed('canceled')
    and leaves no empty .part behind."""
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
        # A fresh transfer asks the server for its size first, so the body
        # request arrives a turn later than the call that started it.
        qtbot.waitUntil(gate.is_set, timeout=5000)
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
    monkeypatch.setattr(APP_CONFIG, "APP_UPDATE_FEED_URL", f"{base}/feed")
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
    monkeypatch.setattr(APP_CONFIG, "APP_UPDATE_FEED_URL", f"{base}/feed")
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
    monkeypatch.setattr(APP_CONFIG, "APP_UPDATE_FEED_URL", f"{base}/feed")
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
        monkeypatch.setattr(APP_CONFIG, "APP_UPDATE_FEED_URL", f"{base}/feed")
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
    monkeypatch.setattr(APP_CONFIG, "APP_UPDATE_FEED_URL", f"{base}/feed")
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
    monkeypatch.setattr(APP_CONFIG, "APP_UPDATE_FEED_URL", f"{base}/feed")
    monkeypatch.setenv(HOLIDAYS_URL_ENV, f"{base}/holidays.json")

    got = _collect(checker)
    checker.check()
    qtbot.waitUntil(lambda: bool(got["concluded"]), timeout=10000)
    assert got["rounds"] == [(APP_STATE_FAILED, HOLIDAYS_STATE_FAILED)]
    assert got["failed"] == [FAILURE_SERVER]


def test_round_matrix_holiday_only_update_current_app(http_server, checker, qtbot, monkeypatch, user_data):
    """current | updated: the holiday data applies, the app popup stays away, and
    the round verdict names both facts."""
    handler, base = http_server
    handler.routes["/api"] = (200, {}, _release_payload("1.0.0"))
    handler.routes["/holidays.json"] = (200, {}, _holidays_payload(5))
    monkeypatch.setattr(APP_CONFIG, "APP_RELEASES_API_URL", f"{base}/api")
    monkeypatch.setattr(APP_CONFIG, "APP_UPDATE_FEED_URL", f"{base}/feed")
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
    monkeypatch.setattr(APP_CONFIG, "APP_UPDATE_FEED_URL", f"{base}/feed")
    monkeypatch.setenv(HOLIDAYS_URL_ENV, f"{base}/holidays.json")
    stale_checker = UpdateChecker(current_data_version=990002)

    got = _collect(stale_checker)
    stale_checker.check()
    qtbot.waitUntil(lambda: bool(got["concluded"]), timeout=10000)
    assert got["rounds"] == [(APP_STATE_UPDATE_FOUND, HOLIDAYS_STATE_CURRENT)]


# --- rate-limited rounds, driven through real rounds ------------------------


def test_a_403_with_an_exhausted_allowance_is_a_limited_round_not_a_failure(
        http_server, checker, qtbot, monkeypatch, user_data):
    """The shape the user hit: GitHub's hourly allowance runs out, answers 403,
    and the app called it «اتصال اینترنت را بررسی کنید». A refusal is its own
    verdict, and the wait it names is what the round reports."""
    handler, base = http_server
    handler.routes["/api"] = (403, {
        "Content-Type": "application/json",
        "X-RateLimit-Remaining": "0",
        "X-RateLimit-Reset": "9999999999",
        "retry-after": "240",
    }, b'{"message": "API rate limit exceeded"}')
    handler.routes["/holidays.json"] = (200, {}, _holidays_payload(5))
    monkeypatch.setattr(APP_CONFIG, "APP_RELEASES_API_URL", f"{base}/api")
    monkeypatch.setattr(APP_CONFIG, "APP_UPDATE_FEED_URL", f"{base}/feed")
    monkeypatch.setenv(HOLIDAYS_URL_ENV, f"{base}/holidays.json")

    got = _collect(checker)
    checker.check()
    qtbot.waitUntil(lambda: bool(got["concluded"]), timeout=10000)

    assert got["rounds"] == [(APP_STATE_LIMITED, HOLIDAYS_STATE_UPDATED)]
    assert got["failed"] == []            # a refusal is not a failure
    assert got["none"] == 0
    assert got["concluded"] == [True]     # no clean stamp; retried at the reset
    assert checker.is_rate_limited()
    assert checker.app_failure_reason() == "limited"
    assert 230 <= checker.limit_wait_seconds() <= 240


def test_a_14_hour_reset_is_clamped_by_the_caller_not_shortened_here(
        http_server, checker, qtbot, monkeypatch, user_data):
    """The checker reports the truth the server named; the controller decides
    how long a session is willing to sit on it."""
    handler, base = http_server
    handler.routes["/api"] = (403, {"X-RateLimit-Remaining": "0",
                                   "X-RateLimit-Reset": "9999999999"},
                              b'{"message": "API rate limit exceeded"}')
    handler.routes["/holidays.json"] = (200, {}, _holidays_payload(0))
    monkeypatch.setattr(APP_CONFIG, "APP_RELEASES_API_URL", f"{base}/api")
    monkeypatch.setattr(APP_CONFIG, "APP_UPDATE_FEED_URL", f"{base}/feed")
    monkeypatch.setenv(HOLIDAYS_URL_ENV, f"{base}/holidays.json")

    got = _collect(checker)
    checker.check()
    qtbot.waitUntil(lambda: bool(got["concluded"]), timeout=10000)
    assert checker.is_rate_limited()
    assert checker.limit_wait_seconds() > 3600


def test_a_limited_checker_still_asks_the_feed_but_never_the_api(
        http_server, checker, qtbot, monkeypatch, user_data):
    """Pressing «بررسی بروزرسانی» again before the reset must not ask GitHub's
    API - pressing on is what escalates a pause into a ban - but the feed is a
    plain file download outside the allowance, so the round still runs."""
    handler, base = http_server
    handler.routes["/api"] = (429, {"retry-after": "120"}, b"")
    handler.routes["/holidays.json"] = (200, {}, _holidays_payload(0))
    monkeypatch.setattr(APP_CONFIG, "APP_RELEASES_API_URL", f"{base}/api")
    monkeypatch.setattr(APP_CONFIG, "APP_UPDATE_FEED_URL", f"{base}/feed")
    monkeypatch.setenv(HOLIDAYS_URL_ENV, f"{base}/holidays.json")

    got = _collect(checker)
    checker.check()
    qtbot.waitUntil(lambda: bool(got["concluded"]), timeout=10000)
    assert handler.hits["/api"] == 1
    assert checker.is_rate_limited()

    # The feed starts answering: the round runs and offers from it, while the
    # API stays untouched for as long as the pause lasts.
    handler.routes["/feed"] = (200, {}, _feed_payload())
    assert checker.check() is True
    qtbot.waitUntil(lambda: len(got["rounds"]) == 2, timeout=10000)
    assert handler.hits["/api"] == 1      # the pause withheld it
    assert len(got["app"]) == 1
    assert got["rounds"][1][0] == APP_STATE_UPDATE_FOUND


def test_the_wait_expires_and_the_next_round_asks_again(
        http_server, checker, qtbot, monkeypatch, user_data):
    """Once the named moment passes the gate opens by itself - no reset call,
    no restart, and no permanent "you are blocked" state."""
    import datetime
    handler, base = http_server
    handler.routes["/api"] = (429, {"retry-after": "60"}, b"")
    handler.routes["/holidays.json"] = (200, {}, _holidays_payload(0))
    monkeypatch.setattr(APP_CONFIG, "APP_RELEASES_API_URL", f"{base}/api")
    monkeypatch.setattr(APP_CONFIG, "APP_UPDATE_FEED_URL", f"{base}/feed")
    monkeypatch.setenv(HOLIDAYS_URL_ENV, f"{base}/holidays.json")

    got = _collect(checker)
    checker.check()
    qtbot.waitUntil(lambda: bool(got["concluded"]), timeout=10000)
    assert checker.is_rate_limited()

    clock = [datetime.datetime.now() + datetime.timedelta(seconds=120)]
    monkeypatch.setattr("core.update_checker._now", lambda: clock[0])
    assert not checker.is_rate_limited()
    assert checker.limit_wait_seconds() == 0


def test_a_304_reuses_the_cached_release_answer(
        http_server, checker, qtbot, monkeypatch, user_data):
    """A repeat press inside one session re-reads the same answer: the request
    carries ``If-None-Match`` and GitHub's 304 costs nothing against the hourly
    allowance. The round still ends with the same offer."""
    handler, base = http_server
    seen = []

    original = _RouteHandler.do_GET

    def do_GET(self):
        if self.path == "/api":
            seen.append(self.headers.get("If-None-Match"))
        if self.path == "/api" and self.headers.get("If-None-Match") == '"v1"':
            self.send_response(304)
            self.send_header("Content-Length", "0")
            self.end_headers()
            return
        original(self)

    handler.do_GET = do_GET
    handler.routes["/api"] = (200, {"ETag": '"v1"'}, _release_payload())
    handler.routes["/holidays.json"] = (200, {}, _holidays_payload(990001))
    monkeypatch.setattr(APP_CONFIG, "APP_RELEASES_API_URL", f"{base}/api")
    monkeypatch.setattr(APP_CONFIG, "APP_UPDATE_FEED_URL", f"{base}/feed")
    monkeypatch.setenv(HOLIDAYS_URL_ENV, f"{base}/holidays.json")

    got = _collect(checker)
    checker.check()
    qtbot.waitUntil(lambda: len(got["rounds"]) == 1, timeout=10000)
    assert seen == [None]
    assert len(got["app"]) == 1

    checker.check()
    qtbot.waitUntil(lambda: len(got["rounds"]) == 2, timeout=10000)
    assert seen == [None, '"v1"']         # the second request was conditional
    assert len(got["app"]) == 2           # and the cached answer came back
    assert got["rounds"][1][0] == got["rounds"][0][0]  # same app verdict
    assert got["app"][1][:3] == got["app"][0][:3]      # same version/url/digest


# --- the static release feed --------------------------------------------------


def test_the_feed_answers_the_round_without_touching_the_api(
        http_server, checker, qtbot, monkeypatch, user_data):
    """The whole reason the feed exists: an answer that costs none of GitHub's
    hourly API allowance, which one carrier's CGNAT address can exhaust alone."""
    handler, base = http_server
    handler.routes["/feed"] = (200, {}, _feed_payload(
        notes="### Changes\n\n- one thing"))
    handler.routes["/holidays.json"] = (200, {}, _holidays_payload(990001))
    monkeypatch.setattr(APP_CONFIG, "APP_RELEASES_API_URL", f"{base}/api")
    monkeypatch.setattr(APP_CONFIG, "APP_UPDATE_FEED_URL", f"{base}/feed")
    monkeypatch.setenv(HOLIDAYS_URL_ENV, f"{base}/holidays.json")

    got = _collect(checker)
    checker.check()
    qtbot.waitUntil(lambda: bool(got["concluded"]), timeout=10000)

    assert handler.hits.get("/api", 0) == 0
    version, url, sha, notes, size = got["app"][0]
    assert version == "99.0.0"
    # The URL is a function of the tag and the file name, never a stored field.
    assert url == _download_url("v99.0.0", "ShamsiTraySetup-99.0.0.exe")
    assert sha == "ab" * 32
    assert size == 30644236
    assert notes == "# Changes\n- one thing"
    assert got["rounds"] == [(APP_STATE_UPDATE_FOUND, HOLIDAYS_STATE_UPDATED)]


def test_each_app_answer_names_its_source_in_the_log(
        http_server, checker, qtbot, monkeypatch, user_data):
    """The log answers "did this check use the feed?" - the feed's success
    line says the API was not asked, and a fallback names the API."""
    handler, base = http_server
    handler.routes["/feed"] = (200, {}, _feed_payload())
    handler.routes["/api"] = (200, {}, _release_payload())
    handler.routes["/holidays.json"] = (200, {}, _holidays_payload(0))
    monkeypatch.setattr(APP_CONFIG, "APP_RELEASES_API_URL", f"{base}/api")
    monkeypatch.setattr(APP_CONFIG, "APP_UPDATE_FEED_URL", f"{base}/feed")
    monkeypatch.setenv(HOLIDAYS_URL_ENV, f"{base}/holidays.json")

    records = []
    capture = logging.Handler()
    capture.emit = lambda record: records.append(record)
    log = logging.getLogger("core.update_checker")
    old_level = log.level
    log.addHandler(capture)
    log.setLevel(logging.INFO)
    try:
        got = _collect(checker)
        checker.check()
        qtbot.waitUntil(lambda: len(got["rounds"]) == 1, timeout=10000)

        # The feed disappears: the round must fall back and say so.
        del handler.routes["/feed"]
        checker.check()
        qtbot.waitUntil(lambda: len(got["rounds"]) == 2, timeout=10000)
    finally:
        log.removeHandler(capture)
        log.setLevel(old_level)

    messages = [record.getMessage() for record in records]
    assert any("update feed answered" in m for m in messages)
    # The line names the URL it asked, so a log alone answers which source
    # served the check without cross-referencing the settings file.
    assert any(f"{base}/feed" in m and "update feed answered" in m
               for m in messages)
    assert any("releases API answered" in m and f"{base}/api" in m
               for m in messages)
    assert any("Update feed unusable" in m for m in messages)
    assert handler.hits["/api"] == 1


def test_a_missing_feed_falls_back_to_the_releases_api(
        http_server, checker, qtbot, monkeypatch, user_data):
    """A release published without a feed still has to be found: the feed is an
    optimisation, and its absence is never read as "up to date"."""
    handler, base = http_server
    handler.routes["/api"] = (200, {}, _release_payload())
    handler.routes["/holidays.json"] = (200, {}, _holidays_payload(990001))
    monkeypatch.setattr(APP_CONFIG, "APP_RELEASES_API_URL", f"{base}/api")
    monkeypatch.setattr(APP_CONFIG, "APP_UPDATE_FEED_URL", f"{base}/feed")
    monkeypatch.setenv(HOLIDAYS_URL_ENV, f"{base}/holidays.json")

    got = _collect(checker)
    checker.check()
    qtbot.waitUntil(lambda: bool(got["concluded"]), timeout=10000)

    assert handler.hits["/api"] == 1
    assert got["app"][0][0] == "99.0.0"
    assert got["rounds"][0][0] == APP_STATE_UPDATE_FOUND


def test_a_feed_this_build_cannot_read_falls_back_instead_of_reading_current(
        http_server, checker, qtbot, monkeypatch, user_data):
    """An unknown schema is a fact about the published file, never an answer
    about the app: the round asks the API rather than reporting "up to date"."""
    handler, base = http_server
    handler.routes["/feed"] = (200, {}, _feed_payload(schema=2, tag="v1.0.0"))
    handler.routes["/api"] = (200, {}, _release_payload())
    handler.routes["/holidays.json"] = (200, {}, _holidays_payload(990001))
    monkeypatch.setattr(APP_CONFIG, "APP_RELEASES_API_URL", f"{base}/api")
    monkeypatch.setattr(APP_CONFIG, "APP_UPDATE_FEED_URL", f"{base}/feed")
    monkeypatch.setenv(HOLIDAYS_URL_ENV, f"{base}/holidays.json")

    got = _collect(checker)
    checker.check()
    qtbot.waitUntil(lambda: bool(got["concluded"]), timeout=10000)

    assert handler.hits["/api"] == 1
    assert got["app"][0][0] == "99.0.0"     # the API's release, not the feed's


def test_a_feed_asset_without_a_usable_digest_goes_to_the_api(
        http_server, checker, qtbot, monkeypatch, user_data):
    """An asset the feed cannot identify is unusable, and unusable is not
    "there is no update" - the other source may have the digest."""
    handler, base = http_server
    handler.routes["/feed"] = (200, {}, _feed_payload(setup_sha="nope"))
    handler.routes["/api"] = (200, {}, _release_payload())
    handler.routes["/holidays.json"] = (200, {}, _holidays_payload(990001))
    monkeypatch.setattr(APP_CONFIG, "APP_RELEASES_API_URL", f"{base}/api")
    monkeypatch.setattr(APP_CONFIG, "APP_UPDATE_FEED_URL", f"{base}/feed")
    monkeypatch.setenv(HOLIDAYS_URL_ENV, f"{base}/holidays.json")

    got = _collect(checker)
    checker.check()
    qtbot.waitUntil(lambda: bool(got["concluded"]), timeout=10000)

    assert handler.hits["/api"] == 1
    assert got["app"][0][2] == "ab" * 32


def test_a_304_from_the_feed_re_emits_the_stored_answer(
        http_server, checker, qtbot, monkeypatch, user_data):
    """The feed's own ETag gives a repeat press the session's 304 shortcut -
    with the answer re-emitted from what was stored beside it."""
    handler, base = http_server
    seen = []
    original = _RouteHandler.do_GET

    def do_GET(self):
        if self.path == "/feed":
            seen.append(self.headers.get("If-None-Match"))
            if self.headers.get("If-None-Match") == '"f1"':
                self.send_response(304)
                self.send_header("Content-Length", "0")
                self.end_headers()
                return
        original(self)

    handler.do_GET = do_GET
    handler.routes["/feed"] = (200, {"ETag": '"f1"'}, _feed_payload())
    handler.routes["/holidays.json"] = (200, {}, _holidays_payload(990001))
    monkeypatch.setattr(APP_CONFIG, "APP_RELEASES_API_URL", f"{base}/api")
    monkeypatch.setattr(APP_CONFIG, "APP_UPDATE_FEED_URL", f"{base}/feed")
    monkeypatch.setenv(HOLIDAYS_URL_ENV, f"{base}/holidays.json")

    got = _collect(checker)
    checker.check()
    qtbot.waitUntil(lambda: len(got["rounds"]) == 1, timeout=10000)
    assert seen == [None]

    checker.check()
    qtbot.waitUntil(lambda: len(got["rounds"]) == 2, timeout=10000)
    assert seen == [None, '"f1"']           # the second ask was conditional
    assert len(got["app"]) == 2             # the stored answer came back
    assert got["app"][1][:3] == got["app"][0][:3]
    assert handler.hits.get("/api", 0) == 0


def test_an_etag_never_crosses_between_the_feed_and_the_api(
        http_server, checker, qtbot, monkeypatch, user_data):
    """An ETag is only meaningful to the host that issued it: sending the
    feed's validator to the API would name a body the API never wrote."""
    handler, base = http_server
    seen = {}
    original = _RouteHandler.do_GET

    def do_GET(self):
        seen.setdefault(self.path, []).append(self.headers.get("If-None-Match"))
        original(self)

    handler.do_GET = do_GET
    handler.routes["/feed"] = (200, {"ETag": '"f1"'}, _feed_payload())
    handler.routes["/holidays.json"] = (200, {}, _holidays_payload(990001))
    handler.routes["/api"] = (200, {"ETag": '"a1"'}, _release_payload())
    monkeypatch.setattr(APP_CONFIG, "APP_RELEASES_API_URL", f"{base}/api")
    monkeypatch.setattr(APP_CONFIG, "APP_UPDATE_FEED_URL", f"{base}/feed")
    monkeypatch.setenv(HOLIDAYS_URL_ENV, f"{base}/holidays.json")

    got = _collect(checker)
    checker.check()
    qtbot.waitUntil(lambda: len(got["rounds"]) == 1, timeout=10000)
    assert checker._cache.answer_source() == RELEASE_SOURCE_FEED

    # The feed disappears: the fallback must not carry the feed's ETag.
    del handler.routes["/feed"]
    checker.check()
    qtbot.waitUntil(lambda: len(got["rounds"]) == 2, timeout=10000)
    assert seen["/api"] == [None]

    # Now the API's answer is the stored one, and the feed gets no validator.
    assert checker._cache.answer_source() == RELEASE_SOURCE_API
    handler.routes["/feed"] = (200, {}, _feed_payload())
    checker.check()
    qtbot.waitUntil(lambda: len(got["rounds"]) == 3, timeout=10000)
    # Its own ETag on the second ask (still the feed's answer then), and none on
    # the third - the stored answer is the API's now.
    assert seen["/feed"] == [None, '"f1"', None]
    assert seen["/api"] == [None]


def test_parse_release_feed_normalizes_into_the_api_shape():
    """One payload shape for both sources, so no offer rule knows which source
    it is reading - and no rule can disagree with the other's."""
    payload = parse_release_feed(_feed_payload(tag="v1.5.0", notes="- fixed"))
    assert payload == {
        "tag_name": "v1.5.0",
        "body": "- fixed",
        "assets": [{
            "name": "ShamsiTraySetup-1.5.0.exe",
            "browser_download_url": release_asset_url(
                "v1.5.0", "ShamsiTraySetup-1.5.0.exe"),
            "digest": "sha256:" + "ab" * 32,
            "size": 30644236,
        }],
    }
    assert payload["assets"][0]["browser_download_url"].startswith(
        _download_url("v1.5.0", ""))


def test_parse_release_feed_tolerates_a_bom():
    """The file is written by a script: a byte-order mark is a publishing
    detail, not a changed contract."""
    assert parse_release_feed(
        b"\xef\xbb\xbf" + _feed_payload())["tag_name"] == "v99.0.0"


def test_the_repositorys_own_feed_parses():
    """The committed feed is a shipped artifact like any bundled data file, and
    every installed copy reads it: it is checked, not assumed to stay valid."""
    payload = parse_release_feed(
        (Path(APP_CONFIG.PROJECT_ROOT) / "update.json").read_bytes())
    assert payload["tag_name"].startswith("v")
    assert payload["assets"], "the feed names no files"
    for asset in payload["assets"]:
        assert is_valid_sha256(digest_hex(asset["digest"])), asset["name"]
        assert asset["size"] > 0, asset["name"]
        assert asset["browser_download_url"].startswith(
            "https://github.com/")


@pytest.mark.parametrize("raw", [
    b"",                                                  # empty
    b"not json",                                          # not JSON
    b"[]",                                                # not an object
    b'{"schema": 1, "tag": "", "assets": []}',            # no tag
    b'{"schema": 1, "tag": "v9.0.0"}',                    # no asset list
    b'{"schema": 1, "tag": "v9.0.0", "assets": ["x"]}',   # asset not an object
    b'{"schema": 1, "tag": "v9.0.0", "assets": [{"size": 1, "sha256": "aa"}]}',
    b'{"schema": 1, "tag": "v9.0.0", "assets": [{"name": "a.exe", "size": 1,'
    b' "sha256": "aa"}]}',                                # short digest
    b'{"schema": 1, "tag": "v9.0.0", "assets": [{"name": "a.exe",'
    b' "sha256": "' + b"ab" * 32 + b'"}]}',               # no size
    b'{"schema": 1, "tag": "v9.0.0", "assets": []}',      # no files at all
])
def test_parse_release_feed_refuses_what_it_cannot_trust(raw):
    """Each refusal is what sends the round to the API instead of letting a
    half-written file become an offer (or a false "up to date")."""
    with pytest.raises(ValueError):
        parse_release_feed(raw)


def test_a_stored_answer_without_a_source_reads_as_the_api(update_cache):
    """A build that predates the feed stored its pair with no source key: it
    came from the API, and that is what the absent key means."""
    cache = UpdateCache(update_cache)
    cache.save_answer('"v1"', json.loads(_release_payload()))
    update_cache.setValue(APP_CONFIG.UPDATE_RELEASE_SOURCE_SETTING_KEY, "")
    assert cache.answer_source() == RELEASE_SOURCE_API
    assert cache.etag() == '"v1"'


# --- the facts that outlive a restart --------------------------------------


@pytest.fixture
def update_cache(user_data):
    """The store a boot's checker reads: the real JSON settings in temp."""
    return JsonSettings(APP_CONFIG.SETTINGS_FILE_PATH)


def test_the_stored_answer_keeps_only_what_a_304_must_re_emit(update_cache):
    """A 304 has no body, so the stored answer has to be able to produce the
    offer alone - and nothing more, since it lands in the settings file."""
    cache = UpdateCache(update_cache)
    payload = {
        "tag_name": "v9.9.9", "body": "- a row", "prerelease": False,
        "published_at": "2026-01-01T00:00:00Z", "author": {"login": "x"},
        "assets": [{"name": "ShamsiTraySetup-9.9.9.exe",
                    "browser_download_url": "https://github.com/x.exe",
                    "digest": "sha256:" + "ab" * 32, "size": 5,
                    "download_count": 9, "uploader": {"login": "x"}}],
    }
    cache.save_answer('"e1"', payload)

    assert cache.etag() == '"e1"'
    answer = cache.answer()
    assert answer["tag_name"] == "v9.9.9" and answer["body"] == "- a row"
    assert answer["prerelease"] is False
    assert "published_at" not in answer and "author" not in answer
    assert answer["assets"] == [{
        "name": "ShamsiTraySetup-9.9.9.exe",
        "browser_download_url": "https://github.com/x.exe",
        "digest": "sha256:" + "ab" * 32,
        "size": 5,
    }]

    # No ETag means no conditional request, so an answer is not worth keeping.
    cache.save_answer("", payload)
    assert cache.etag() == "" and cache.answer() is None


def test_the_new_answer_lands_before_its_etag(update_cache):
    """Each setting flushes separately, so the old ETag is invalidated first
    and the new one is committed last: an interrupted save leaves either a
    matching pair or no usable validator, never a new ETag over the old body."""
    old_payload = json.loads(_release_payload("v99.0.0"))
    new_payload = json.loads(_release_payload("v98.0.0"))
    UpdateCache(update_cache).save_answer('"old"', old_payload)

    writes = []

    class Recorder:
        def value(self, key, default=None):
            return update_cache.value(key, default)

        def setValue(self, key, value):
            writes.append((key, value))
            update_cache.setValue(key, value)

    UpdateCache(Recorder()).save_answer('"new"', new_payload)

    etag_key = APP_CONFIG.UPDATE_RELEASE_ETAG_SETTING_KEY
    assert writes[0] == (etag_key, "")
    assert writes[-1] == (etag_key, '"new"')
    assert [key for key, _value in writes] == [
        etag_key,
        APP_CONFIG.UPDATE_RELEASE_ANSWER_SETTING_KEY,
        APP_CONFIG.UPDATE_RELEASE_SOURCE_SETTING_KEY,
        etag_key,
    ]
    stored = UpdateCache(update_cache)
    assert stored.etag() == '"new"'
    assert stored.answer()["tag_name"] == "v98.0.0"

    class Interrupted(Recorder):
        def setValue(self, key, value):
            if key == etag_key and value == '"newer"':
                raise RuntimeError("interrupted")
            super().setValue(key, value)

    newer_payload = json.loads(_release_payload("v97.0.0"))
    UpdateCache(Interrupted()).save_answer('"newer"', newer_payload)
    stored = UpdateCache(update_cache)
    assert stored.etag() == ""
    assert stored.answer()["tag_name"] == "v97.0.0"


def test_an_unreadable_stored_answer_reads_as_absent(update_cache):
    update_cache.setValue(APP_CONFIG.UPDATE_RELEASE_ANSWER_SETTING_KEY, "{not json")
    assert UpdateCache(update_cache).answer() is None
    update_cache.setValue(APP_CONFIG.UPDATE_RATE_LIMIT_SETTING_KEY, "soon")
    assert UpdateCache(update_cache).pause_until() is None


def test_a_stored_pause_survives_a_new_checker(http_server, qtbot, monkeypatch,
                                               update_cache):
    """The pause GitHub named used to live in one process's memory, so the next
    boot asked again inside it - the shape that escalates a pause into a ban.

    The restart still runs its round (the feed is outside the allowance), but
    the API is withheld: what the pause governs is the API request.
    """
    handler, base = http_server
    handler.routes["/api"] = (429, {"retry-after": "120"}, b"")
    handler.routes["/holidays.json"] = (200, {}, _holidays_payload(990001))
    monkeypatch.setattr(APP_CONFIG, "APP_RELEASES_API_URL", f"{base}/api")
    monkeypatch.setattr(APP_CONFIG, "APP_UPDATE_FEED_URL", f"{base}/feed")
    monkeypatch.setenv(HOLIDAYS_URL_ENV, f"{base}/holidays.json")

    first = UpdateChecker(cache=UpdateCache(update_cache))
    got = _collect(first)
    first.check()
    qtbot.waitUntil(lambda: bool(got["concluded"]), timeout=10000)
    assert first.is_rate_limited()
    assert first.round_kind == "full"
    assert handler.hits["/api"] == 1

    restarted = UpdateChecker(cache=UpdateCache(update_cache))
    assert restarted.is_rate_limited()
    assert 0 < restarted.limit_wait_seconds() <= 120

    restart_got = _collect(restarted)
    assert restarted.check() is True            # the round runs
    qtbot.waitUntil(lambda: bool(restart_got["concluded"]), timeout=10000)
    assert handler.hits["/api"] == 1            # but the API is not asked
    assert restart_got["rounds"][0][0] == APP_STATE_LIMITED


def test_an_expired_stored_pause_is_forgotten(http_server, qtbot, monkeypatch,
                                              update_cache):
    """A pause that has already run out is no state at all: the file stops
    claiming a wait that is over."""
    handler, base = http_server
    handler.routes["/api"] = (429, {"retry-after": "60"}, b"")
    handler.routes["/holidays.json"] = (200, {}, _holidays_payload(0))
    monkeypatch.setattr(APP_CONFIG, "APP_RELEASES_API_URL", f"{base}/api")
    monkeypatch.setattr(APP_CONFIG, "APP_UPDATE_FEED_URL", f"{base}/feed")
    monkeypatch.setenv(HOLIDAYS_URL_ENV, f"{base}/holidays.json")

    first = UpdateChecker(cache=UpdateCache(update_cache))
    got = _collect(first)
    first.check()
    qtbot.waitUntil(lambda: bool(got["concluded"]), timeout=10000)
    assert first.is_rate_limited()

    later = datetime.datetime.now() + datetime.timedelta(seconds=120)
    monkeypatch.setattr("core.update_checker._now", lambda: later)
    restarted = UpdateChecker(cache=UpdateCache(update_cache))
    assert not restarted.is_rate_limited()
    assert not update_cache.value(APP_CONFIG.UPDATE_RATE_LIMIT_SETTING_KEY, "")


def test_a_304_after_a_restart_re_emits_the_stored_answer(
        http_server, qtbot, monkeypatch, update_cache):
    """The ETag alone would be useless after a restart: a 304 carries no body,
    so the answer it names is stored beside it and the first check of the new
    session still offers the release - for free."""
    handler, base = http_server
    seen = []
    original = _RouteHandler.do_GET

    def do_GET(self):
        if self.path == "/api":
            seen.append(self.headers.get("If-None-Match"))
        if self.path == "/api" and self.headers.get("If-None-Match") == '"v1"':
            self.send_response(304)
            self.send_header("Content-Length", "0")
            self.end_headers()
            return
        original(self)

    handler.do_GET = do_GET
    handler.routes["/api"] = (200, {"ETag": '"v1"'},
                              _release_payload(body="- a fixed thing"))
    handler.routes["/holidays.json"] = (200, {}, _holidays_payload(990001))
    monkeypatch.setattr(APP_CONFIG, "APP_RELEASES_API_URL", f"{base}/api")
    monkeypatch.setattr(APP_CONFIG, "APP_UPDATE_FEED_URL", f"{base}/feed")
    monkeypatch.setenv(HOLIDAYS_URL_ENV, f"{base}/holidays.json")

    first = UpdateChecker(cache=UpdateCache(update_cache))
    first_got = _collect(first)
    first.check()
    qtbot.waitUntil(lambda: bool(first_got["concluded"]), timeout=10000)
    assert len(first_got["app"]) == 1

    restarted = UpdateChecker(cache=UpdateCache(update_cache))
    got = _collect(restarted)
    restarted.check()
    qtbot.waitUntil(lambda: bool(got["concluded"]), timeout=10000)

    assert seen == [None, '"v1"']          # the restart's first ask was conditional
    assert got["app"] == first_got["app"]  # the same offer, with its size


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
    monkeypatch.setattr(APP_CONFIG, "APP_UPDATE_FEED_URL", f"{base}/feed")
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
    monkeypatch.setattr(APP_CONFIG, "APP_UPDATE_FEED_URL", f"{base}/feed")
    monkeypatch.setenv(HOLIDAYS_URL_ENV, f"{base}/holidays.json")  # decoy
    monkeypatch.setattr(APP_CONFIG, "HOLIDAYS_UPDATE_URL", f"{base}/gh-holidays")
    monkeypatch.setattr(update_checker_module.sys, "frozen", True, raising=False)

    got = _collect(checker)
    checker.check()
    qtbot.waitUntil(lambda: bool(got["concluded"]), timeout=10000)
    assert handler.hits.get("/holidays.json", 0) == 0   # the decoy was never hit
    assert handler.hits["/gh-holidays"] == 1
