"""The post-compile half of "Setup wears the app icon, unins000.exe does not".

Inno has one icon directive and its help says it names both binaries, so the
split is applied to the compiled Setup instead. That means editing a PE image
whose payload is appended past it and locating that payload through an offset
table - the arithmetic here is what decides whether a shipped installer can
still find the files it is supposed to install.
"""
import struct
import sys
import zlib
from pathlib import Path

import pytest

sys.path.insert(0, str(Path(__file__).resolve().parent.parent / "build"))
import setup_icon as si  # noqa: E402


def _table(**overrides) -> bytes:
    values = {
        "ID": b"probe-table!",
        "Version": si.OFFSET_TABLE_VERSION,
        "TotalSize": 2_000_000,
        "OffsetEXE": 900_000,
        "UncompressedSizeEXE": 5_000_000,
        "CRCEXE": 1234,
        "Offset0": 880_000,
        "Offset1": 0,
        "ReservedPadding": 0,
        "TableCRC": 0,
    }
    values.update(overrides)
    return struct.pack(si.OFFSET_TABLE_LAYOUT,
                       *[values[field] for field in si.OFFSET_TABLE_FIELDS])


def _read(raw: bytes) -> dict:
    return dict(zip(si.OFFSET_TABLE_FIELDS,
                    struct.unpack(si.OFFSET_TABLE_LAYOUT, raw)))


def test_the_patch_shifts_every_absolute_offset_by_the_same_delta():
    """A resource write re-lays the image, so the payload moves by exactly the
    growth: every absolute offset in the table moves with it and nothing else
    (the version, the payload's own sizes, the padding) moves."""
    before = _read(_table())
    after = _read(si.patch_offset_table(_table(), 4608))

    for field in ("TotalSize", "OffsetEXE", "Offset0"):
        assert after[field] == before[field] + 4608
    for field in ("Version", "UncompressedSizeEXE", "CRCEXE", "ReservedPadding"):
        assert after[field] == before[field]


def test_an_absent_second_offset_stays_absent():
    """Offset1 is 0 when Inno spanned the payload; shifting a zero would name a
    real file position and break that layout."""
    assert _read(si.patch_offset_table(_table(Offset1=0), 4608))["Offset1"] == 0
    assert _read(si.patch_offset_table(_table(Offset1=880_128), 4608))[
        "Offset1"] == 880_128 + 4608


def test_the_patch_reseals_the_tables_own_crc():
    """The table carries a CRC over all of its prior fields; a re-pointed table
    still wearing the old seal is a table Inno is entitled to refuse."""
    patched = si.patch_offset_table(_table(), 4608)

    assert (_read(patched)["TableCRC"] & 0xFFFFFFFF) == (
        zlib.crc32(patched[:-4]) & 0xFFFFFFFF)
    assert patched[:-4] != _table()[:-4]


def test_the_reseal_reflects_the_delta():
    assert si.patch_offset_table(_table(), 1)[-4:] != si.patch_offset_table(
        _table(), 0)[-4:]


def test_a_file_that_is_not_a_pe_image_is_refused_with_a_readable_reason(tmp_path):
    """The stamp refuses a layout it does not recognise instead of shipping a
    setup whose installer cannot find its payload - including a file that is
    not a PE at all, which must not surface as a struct error."""
    for content in (b"", b"not a portable executable", b"MZ" + b"\x00" * 40):
        target = tmp_path / "Setup.exe"
        target.write_bytes(content)
        with pytest.raises(si.SetupIconError, match="not an Inno Setup build"):
            si.stamp_setup_icon(target)


def _ico(images: list[bytes]) -> bytes:
    header = struct.pack("<HHH", 0, 1, len(images))
    entries = b""
    payload = b""
    offset = 6 + 16 * len(images)
    for body in images:
        entries += struct.pack("<BBBBHHII", 32, 32, 0, 0, 1, 32, len(body), offset)
        payload += body
        offset += len(body)
    return header + entries + payload


def test_every_image_of_the_app_icon_replaces_the_setups_own_group():
    """The setup's icon group is rewritten to point at the app's images, each
    written under an id of its own so the stock images it no longer refers to
    cannot be mistaken for them."""
    icon = _ico([b"small", b"medium", b"large"])

    writes = si._icon_writes(icon, {"MAINICON"})
    images = [w for w in writes if w[0] == si.RT_ICON]
    groups = [w for w in writes if w[0] == si.RT_GROUP_ICON]

    assert [w[2] for w in images] == [b"small", b"medium", b"large"]
    assert [w[1] for w in images] == [si.NEW_ICON_ID_BASE + i for i in range(3)]
    assert len(groups) == 1 and groups[0][1] == "MAINICON"

    group = groups[0][2]
    assert struct.unpack_from("<H", group, 4)[0] == 3
    assert [struct.unpack_from("<H", group, 6 + 14 * i + 12)[0] for i in range(3)] \
        == [si.NEW_ICON_ID_BASE + i for i in range(3)]
    assert [struct.unpack_from("<I", group, 6 + 14 * i + 8)[0] for i in range(3)] \
        == [5, 6, 5]


def test_a_group_the_setup_does_not_carry_is_not_invented():
    """Only the icon groups the compiled setup already has are rewritten: a
    light-theme group this Inno version never wrote must not appear out of
    nowhere pointing at images the setup does not use."""
    icon = _ico([b"small"])

    assert [w for w in si._icon_writes(icon, {"MAINICON_DARK"})
            if w[0] == si.RT_GROUP_ICON][0][1] == "MAINICON_DARK"
    assert [w for w in si._icon_writes(icon, set())
            if w[0] == si.RT_GROUP_ICON] == []


def _settled(check, timeout=20.0):
    """Run `check` until the file it touches is no longer held by something.

    A file is denied to readers for a moment while Windows' own scanners open
    it, so a freshly installed file answers PermissionError before it answers
    anything else.
    """
    import time

    deadline = time.monotonic() + timeout
    while True:
        try:
            return check()
        except OSError:
            if time.monotonic() >= deadline:
                raise
            time.sleep(0.25)


def test_a_stamped_setup_still_installs_and_leaves_its_payload_alone(tmp_path):
    """The end-to-end promise, on a real compile: the app's icon replaces the
    Setup's own, the new offset table describes the file that exists, the
    payload is byte-identical (so the uninstaller Inno extracts from it keeps
    its icon), and the installer still runs.

    Skipped where Inno Setup is not installed - the compile is the point.
    """
    import subprocess

    import build_installer as bi

    iscc = bi.find_iscc()
    if iscc is None:
        pytest.skip("Inno Setup is not installed")

    icon_images = struct.unpack_from("<H", si.APP_ICON_PATH.read_bytes(), 4)[0]

    (tmp_path / "probe.txt").write_text("probe\n", encoding="utf-8")
    script = tmp_path / "Probe.iss"
    script.write_text(
        "[Setup]\n"
        "AppId={{77E1C1F0-1111-4222-8333-94445555CC}}\n"
        "AppName=SetupIconProbe\n"
        "AppVersion=0.0.1\n"
        "DefaultDirName={autopf}\\SetupIconProbe\n"
        "UninstallDisplayName=SetupIconProbe\n"
        "CreateAppDir=yes\n"
        "DisableProgramGroupPage=yes\n"
        # No uninstaller and therefore no uninstall entry: the test writes
        # nothing to the developer's registry and leaves nothing behind.
        "Uninstallable=no\n"
        "OutputDir=out\n"
        "OutputBaseFilename=Probe\n"
        "Compression=none\n"
        "WizardStyle=dynamic\n"
        "\n[Files]\n"
        'Source: "probe.txt"; DestDir: "{app}"; Flags: ignoreversion\n',
        encoding="utf-8")

    built = subprocess.run([str(iscc), str(script)], capture_output=True)
    assert built.returncode == 0, built.stdout[-2000:]

    setup = tmp_path / "out" / "Probe.exe"
    stock = si.group_image_ids(setup)
    assert stock and len(stock) > 1
    stock_images = [si.resource_bytes(setup, si.RT_ICON, image) for image in stock]
    payload = setup.read_bytes()[si.image_end(setup.read_bytes()):]
    assert payload

    stamped = si.stamp_setup_icon(setup)
    assert stamped.images == icon_images
    assert si.read_offset_table(setup)["TotalSize"] == setup.stat().st_size
    assert [si.resource_bytes(setup, si.RT_ICON, image)
            for image in si.group_image_ids(setup)] != stock_images

    # The payload is what carries the uninstaller, so "the uninstaller kept its
    # icon" is the same fact as "the payload was not touched": byte equality is
    # the checkable half of it (reading unins000.exe back needs the install,
    # and security software quarantines a freshly compiled uninstaller often
    # enough that the assertion would be a coin toss - it was read back by hand).
    assert setup.read_bytes()[-len(payload):] == payload

    installed = tmp_path / "installed"
    installed.mkdir()
    run = subprocess.run(
        [str(setup), "/VERYSILENT", "/SUPPRESSMSGBOXES", "/NORESTART", "/NOICONS",
         "/CURRENTUSER", f"/DIR={installed}"], capture_output=True)
    assert run.returncode == 0
    # A freshly written file can be held by a virus scan for a moment.
    assert _settled(lambda: (installed / "probe.txt").stat()).st_size > 0
