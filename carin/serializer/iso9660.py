"""A small ISO 9660 level 1 writer: one root directory with a few files, as much as a CARiN map CD needs.

The V32 software of the BMW Mk4 unit, run in the emulator, looks at two fields of the volume descriptor before it accepts a
disc: the volume id must begin with `NAV_DB`, and the volume set id must be `CARIN` (blanks there are refused as "Incorrect
CD/DVD"). It does not need what the BMW CDs have besides: a second volume descriptor, CD-XA attributes, `/CARINET`.
"""
from __future__ import annotations

import datetime
import struct
from typing import NamedTuple, Sequence, Tuple

SECTOR = 2048
SYSTEM_AREA = 16                  # sectors before the volume descriptors
VOLUME_ID_PREFIX = "NAV_DB"
VOLUME_SET = "CARIN"
MIN_SECTORS = 302                 # images are padded to this; nothing shorter was tried. A CD track has 300 sectors or more
DATE = datetime.date(2026, 12, 31)  # fixed, so that the same input gives the same image

PVD_LBA, TERMINATOR_LBA, PATH_L_LBA, PATH_M_LBA, ROOT_LBA, FIRST_FILE_LBA = range(SYSTEM_AREA, SYSTEM_AREA + 6)


def _pad(data: bytes) -> bytes:
    return data + bytes(-len(data) % SECTOR)


def _both32(n: int) -> bytes:
    return struct.pack("<I", n) + struct.pack(">I", n)


def _both16(n: int) -> bytes:
    return struct.pack("<H", n) + struct.pack(">H", n)


def _text(value: str, size: int) -> bytes:
    data = value.encode("ascii")
    if len(data) > size:
        raise ValueError(f"{value!r} is longer than the {size} characters of its field")
    return data.ljust(size)


def _record(name: bytes, lba: int, size: int, date: datetime.date, directory: bool = False) -> bytes:
    body = _both32(lba) + _both32(size) + bytes((date.year - 1900, date.month, date.day, 0, 0, 0, 0))
    body += bytes((2 if directory else 0, 0, 0)) + _both16(1) + bytes((len(name),)) + name
    body += bytes((len(name) + 1) % 2)                          # a record has an even length
    return bytes((len(body) + 2, 0)) + body


def _path_table(order: str) -> bytes:
    return struct.pack(order + "BBIH", 1, 0, ROOT_LBA, 1) + b"\0\0"


class Layout(NamedTuple):
    """An image without the bytes of its files."""
    head: bytes                       # all that comes before the first file, whole sectors
    starts: Tuple[int, ...]           # where each file begins, in bytes. Up to the next one, and behind the last, the image is 0
    size: int                         # of the image, in bytes


def build_iso(files: Sequence[Tuple[str, bytes]], volume_id: str, **options) -> bytes:
    """An image of 2048-byte sectors with `files` in the root directory, laid down in the order given. The names and `options` are those of `layout_of`."""
    layout = layout_of([(name, len(data)) for name, data in files], volume_id, **options)
    return b"".join((layout.head, *(_pad(data) for _, data in files))).ljust(layout.size, b"\0")


def layout_of(files: Sequence[Tuple[str, int]], volume_id: str, *, volume_set: str = VOLUME_SET,
              system_id: str = "CARIN OSM", date: datetime.date = DATE, min_sectors: int = MIN_SECTORS) -> Layout:
    """The image of files with these names and sizes, for who writes them into it one by one.

    Names are 1 to 8 characters of A-Z, 0-9 and _, and are written without a version number, as on the BMW CDs. COPYRIGH,
    ABSTRACT and BIBLIOGR are named in the volume descriptor when they are among the files.
    """
    names = [name for name, _ in files]
    for name in names:
        if not 1 <= len(name) <= 8 or set(name) - set("ABCDEFGHIJKLMNOPQRSTUVWXYZ0123456789_"):
            raise ValueError(f"{name!r} is not an ISO 9660 level 1 name without extension")
    if len(set(names)) != len(names):
        raise ValueError("two files have the same name")
    if not volume_id.startswith(VOLUME_ID_PREFIX):
        raise ValueError(f"volume id {volume_id!r} does not begin with {VOLUME_ID_PREFIX}: the unit would refuse the disc")

    lba, extents = FIRST_FILE_LBA, []
    for name, size in files:
        extents.append((name.encode("ascii"), lba, size))
        lba += -(-size // SECTOR)
    total = max(lba, min_sectors)
    root = _record(b"\0", ROOT_LBA, SECTOR, date, directory=True)
    directory = root + _record(b"\1", ROOT_LBA, SECTOR, date, directory=True)
    directory += b"".join(_record(*e, date) for e in sorted(extents))
    if len(directory) > SECTOR:
        raise ValueError("the root directory does not fit in one sector")

    stamp = date.strftime("%Y%m%d").encode("ascii") + b"00000000\0"
    unset = b"0" * 16 + b"\0"
    pvd = b"".join((
        b"\1CD001\1\0", _text(system_id, 32), _text(volume_id, 32), bytes(8), _both32(total), bytes(32),
        _both16(1), _both16(1), _both16(SECTOR),                 # volumes in the set, number of this one, sector size
        _both32(len(_path_table("<"))), struct.pack("<II", PATH_L_LBA, 0), struct.pack(">II", PATH_M_LBA, 0), root,
        _text(volume_set, 128), b" " * 3 * 128,                  # volume set; publisher, preparer, application: none
        *(_text(n if n in names else "", 37) for n in ("COPYRIGH", "ABSTRACT", "BIBLIOGR")),
        stamp, stamp, unset, unset,                              # created, modified, expires, effective
        b"\1\0"))
    head = (bytes(SYSTEM_AREA * SECTOR), pvd, b"\xffCD001\1", _path_table("<"), _path_table(">"), directory)
    return Layout(b"".join(map(_pad, head)), tuple(at * SECTOR for _, at, _ in extents), total * SECTOR)
