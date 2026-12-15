"""Give the built Setup the app's icon without branding its uninstaller.

Inno has one icon directive and it names both binaries: ``SetupIconFile`` is
"a custom program icon to use for Setup/Uninstall", and ``UninstallIconFile``
is obsolete for exactly that reason - the uninstaller is the setup executable
with a mode word flipped, so whatever Setup wears, ``unins000.exe`` wears in
``{app}``. Splitting them therefore has to happen after the compile.

The two icons do not come from the same place at runtime, which is what makes
the split possible: Explorer reads the icon group of the OUTER Setup.exe (Inno's
SetupLdr), while the uninstaller is extracted from the setup's own payload -
the inner Setup exe, whose icons the compiler stamped from that same directive.
Stamping the outer file leaves the payload (and therefore ``unins000.exe``)
alone.

What makes it delicate is that SetupLdr carries its payload appended past the
PE image plus an RCDATA offset table (``TSetupLdrOffsetTable``, id 11111)
holding that payload's absolute offsets. Windows' resource writer re-lays the
image and drops everything past it, so the stamp puts the payload back and
re-points the table by exactly the amount the image grew - patched in place,
because a second resource write would move the image again. Every step is
checked (table version and size, payload layout, final size against the table,
offsets inside the file, the icon read back), and a layout this code does not
recognise refuses the build instead of shipping a setup whose installer cannot
find its payload. The release workflow's silent install is the backstop that
proves the payload still runs.
"""
from dataclasses import dataclass
from pathlib import Path
import struct
import zlib

ROOT = Path(__file__).resolve().parent.parent
APP_ICON_PATH = ROOT / "assets" / "images" / "icons" / "icon.ico"

RT_ICON = 3
RT_GROUP_ICON = 14
RT_RCDATA = 10

OFFSET_TABLE_ID = 11111
# TSetupLdrOffsetTable, as Inno's Shared.Struct.pas lays it out.
OFFSET_TABLE_LAYOUT = "<12sIqqIIqqIi"
OFFSET_TABLE_FIELDS = ("ID", "Version", "TotalSize", "OffsetEXE",
                       "UncompressedSizeEXE", "CRCEXE", "Offset0", "Offset1",
                       "ReservedPadding", "TableCRC")
OFFSET_TABLE_VERSION = 2
ICON_GROUP_NAMES = ("MAINICON", "MAINICON_DARK")

# The replacement images get ids of their own; the stock ones stay behind as
# orphaned RT_ICON entries (a few KB nothing refers to any more), because
# pywin32's UpdateResource cannot delete a resource.
NEW_ICON_ID_BASE = 300


class SetupIconError(RuntimeError):
    """The setup's layout is not one this stamp knows how to edit."""


@dataclass(frozen=True)
class StampedSetup:
    """What the stamp did, for the build log."""
    images: int
    size: int


def sections(data: bytes) -> dict[str, tuple[int, int, int, int]]:
    """PE section name -> (virtual address, virtual size, raw pointer, raw size)."""
    lfanew = struct.unpack_from("<I", data, 0x3C)[0]
    count = struct.unpack_from("<H", data, lfanew + 6)[0]
    optional_size = struct.unpack_from("<H", data, lfanew + 20)[0]
    table = lfanew + 24 + optional_size
    out = {}
    for i in range(count):
        name = data[table + 40 * i:table + 40 * i + 8].rstrip(b"\x00").decode(
            errors="replace")
        vsize, vaddr, rawsize, rawptr = struct.unpack_from(
            "<IIII", data, table + 40 * i + 8)
        out[name] = (vaddr, vsize, rawptr, rawsize)
    return out


def image_end(data: bytes) -> int:
    """The offset where an appended payload begins (this is what Inno assumes)."""
    return max(ptr + size for _vaddr, _vsize, ptr, size in sections(data).values())


def resource_entries(data: bytes):
    """Every resource leaf as ((type, name, language), rva, size)."""
    _vaddr, _vsize, base, _rawsize = sections(data)[".rsrc"]
    entries = []

    def walk(offset, level, key):
        named, ids = struct.unpack_from("<HH", data, base + offset + 12)
        for i in range(named + ids):
            name_field, child = struct.unpack_from(
                "<II", data, base + offset + 16 + 8 * i)
            if name_field & 0x80000000:
                str_offset = name_field & 0x7FFFFFFF
                length = struct.unpack_from("<H", data, base + str_offset)[0]
                value = data[base + str_offset + 2:
                             base + str_offset + 2 + 2 * length].decode("utf-16-le")
            else:
                value = name_field
            target = child & 0x7FFFFFFF
            if level < 2:
                walk(target, level + 1, key + (value,))
            else:
                rva, size = struct.unpack_from("<II", data, base + target)
                entries.append((key + (value,), rva, size))

    walk(0, 0, ())
    return entries


def resource_location(path: Path, kind: int, name) -> tuple[int, int] | None:
    """(file offset, size) of one resource's bytes."""
    data = Path(path).read_bytes()
    vaddr, _vsize, base, _size = sections(data)[".rsrc"]
    for key, rva, size in resource_entries(data):
        if key[0] == kind and key[1] == name:
            return rva - vaddr + base, size
    return None


def resource_bytes(path: Path, kind: int, name) -> bytes | None:
    """One resource's bytes, or None when the file is not PE-shaped at all.

    Every caller treats an unreadable file as "this build is not one I know",
    so a truncated or foreign file must answer None rather than a struct error
    from a header walk that has already run off the end.
    """
    try:
        located = resource_location(path, kind, name)
    except (struct.error, KeyError, IndexError):
        return None
    if located is None:
        return None
    offset, size = located
    with Path(path).open("rb") as handle:
        handle.seek(offset)
        return handle.read(size)


def group_image_ids(path: Path, name: str = "MAINICON") -> list[int] | None:
    """The RT_ICON ids one icon group refers to."""
    raw = resource_bytes(path, RT_GROUP_ICON, name)
    if raw is None:
        return None
    count = struct.unpack_from("<H", raw, 4)[0]
    return [struct.unpack_from("<H", raw, 6 + 14 * i + 12)[0] for i in range(count)]


def read_offset_table(path: Path) -> dict | None:
    """The build's own layout description, or None when the file has none.

    An unreadable file answers None too: "this is not a setup I know" is the
    same verdict either way, and the caller words it as a refusal.
    """
    try:
        raw = resource_bytes(path, RT_RCDATA, OFFSET_TABLE_ID)
    except OSError:
        return None
    if raw is None or len(raw) != struct.calcsize(OFFSET_TABLE_LAYOUT):
        return None
    return dict(zip(OFFSET_TABLE_FIELDS,
                    struct.unpack(OFFSET_TABLE_LAYOUT, raw)))


def patch_offset_table(raw: bytes, delta: int) -> bytes:
    """Shift every absolute offset in the table by `delta` and re-seal it."""
    values = dict(zip(OFFSET_TABLE_FIELDS,
                      struct.unpack(OFFSET_TABLE_LAYOUT, raw)))
    for field in ("TotalSize", "OffsetEXE", "Offset0"):
        values[field] += delta
    if values["Offset1"]:
        values["Offset1"] += delta
    packed = struct.pack(OFFSET_TABLE_LAYOUT,
                         *[values[field] for field in OFFSET_TABLE_FIELDS])
    return packed[:-4] + struct.pack("<I", zlib.crc32(packed[:-4]) & 0xFFFFFFFF)


def _update_resource(path: Path, writes) -> None:
    """Windows' own resource writer (the one Inno's compiler uses too)."""
    import win32api

    handle = win32api.BeginUpdateResource(str(path), False)
    try:
        for kind, name, data in writes:
            win32api.UpdateResource(handle, kind, name, data, 0)
    finally:
        win32api.EndUpdateResource(handle, False)


def _icon_writes(icon: bytes, groups: set[str]) -> list[tuple[int, object, bytes]]:
    count = struct.unpack_from("<H", icon, 4)[0]
    group = bytearray(struct.pack("<HHH", 0, 1, count))
    writes: list[tuple[int, object, bytes]] = []
    for i in range(count):
        (width, height, colours, reserved, planes, bits, size,
         offset) = struct.unpack_from("<BBBBHHII", icon, 6 + 16 * i)
        image_id = NEW_ICON_ID_BASE + i
        writes.append((RT_ICON, image_id, icon[offset:offset + size]))
        group += struct.pack("<BBBBHHIH", width, height, colours, reserved,
                             planes, bits, size, image_id)
    for name in ICON_GROUP_NAMES:
        if name in groups:
            writes.append((RT_GROUP_ICON, name, bytes(group)))
    return writes


def stamp_setup_icon(setup: Path, icon_path: Path = APP_ICON_PATH) -> StampedSetup:
    """Replace the compiled Setup's icon group, leaving its payload alone."""
    setup = Path(setup)
    icon_path = Path(icon_path)

    table = read_offset_table(setup)
    if table is None:
        raise SetupIconError(
            f"{setup.name}: no SetupLdr offset table - not an Inno Setup build")
    if table["Version"] != OFFSET_TABLE_VERSION:
        raise SetupIconError(
            f"{setup.name}: offset table version {table['Version']} is not "
            f"{OFFSET_TABLE_VERSION}")

    original = setup.read_bytes()
    payload_start = image_end(original)
    payload = original[payload_start:]
    if not payload or table["TotalSize"] != len(original):
        raise SetupIconError(
            f"{setup.name}: the file does not carry the payload its offset "
            f"table describes")

    groups = {name for name in ICON_GROUP_NAMES
              if resource_bytes(setup, RT_GROUP_ICON, name)}
    if not groups:
        raise SetupIconError(f"{setup.name}: no icon group to replace")

    icon = icon_path.read_bytes()
    if struct.unpack_from("<H", icon, 4)[0] < 1:
        raise SetupIconError(f"{icon_path.name}: the icon carries no image")

    _update_resource(setup, _icon_writes(icon, groups))

    # The write re-laid the image, so the payload goes back at the new image end
    # and the table is re-pointed by that delta - in place, because another
    # resource write would move the image again and unsay it.
    delta = image_end(setup.read_bytes()) - payload_start
    with setup.open("ab") as handle:
        handle.write(payload)
    located = resource_location(setup, RT_RCDATA, OFFSET_TABLE_ID)
    if located is None or located[1] != struct.calcsize(OFFSET_TABLE_LAYOUT):
        raise SetupIconError(f"{setup.name}: the offset table moved out of reach")
    table_offset, table_size = located
    with setup.open("r+b") as handle:
        handle.seek(table_offset)
        raw = handle.read(table_size)
        handle.seek(table_offset)
        handle.write(patch_offset_table(raw, delta))

    final = setup.stat().st_size
    landed = read_offset_table(setup)
    if landed is None or landed["TotalSize"] != final:
        raise SetupIconError(
            f"{setup.name}: the re-pointed table disagrees with the file size "
            f"({landed['TotalSize'] if landed else '?'} != {final})")
    if landed["Offset0"] > final or landed["OffsetEXE"] > final:
        raise SetupIconError(
            f"{setup.name}: the re-pointed offsets fall outside the file")
    ids = group_image_ids(setup)
    if not ids:
        raise SetupIconError(f"{setup.name}: the icon did not land")
    return StampedSetup(images=len(ids), size=final)
