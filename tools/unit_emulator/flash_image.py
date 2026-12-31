#!/usr/bin/env python3
"""NAND flash image of the RoadRunner (RR) unit, BMWC01S: builder, reader, and two files inside it.

    uv run python tools/unit_emulator/flash_image.py IMG ls
    uv run python tools/unit_emulator/flash_image.py IMG cat /compunit/cfg/nav.tib
    uv run python tools/unit_emulator/flash_image.py IMG extract OUTDIR

Format (read from `lowboot` and the drivers, and accepted by the firmware in the emulator): a raw dump of 528-byte
pages (512 data + 16 spare), 32 pages per block, SmartMedia numbering (zones of 1024 blocks, 1000 logical blocks each),
an MBR and one FAT12/FAT16 partition with long names. An image from this module has no second boot stage: it is for
the emulator only and must never be written to a real unit.

The same input tree gives the same bytes: the only date is a constant.

Ported from the mk4-nav-re workspace of karpilin (flash_build.py, cfg_tree2img.py, cfg_nandfs.py, cfg_nvr.py, cfg_pos.py).
"""

from __future__ import annotations

import os
import struct
import sys
from pathlib import Path
from typing import Dict, Iterator, List, NamedTuple, Optional, Tuple, Union

sys.path.insert(0, str(Path(__file__).resolve().parents[2]))

from carin.parser.iso import LON_ORIGIN, K, to_carin  # noqa: E402

SECTOR = 512
SPARE = 16
PAGE = SECTOR + SPARE
PAGES = 32                       # pages per block
BLOCK = PAGE * PAGES
ZONE_BLOCKS = 1024
ZONE_LOGICAL = 1000
SIZES_MB = (16, 32, 64, 128)
CLUSTER_SECTORS = 32
ROOT_ENTRIES = (256, 512)        # the first number that keeps each FAT copy inside one flash block: 256 for 16 and 32 MB, 512 above
# signature the flash driver compares at byte 0 and byte 256 of the first good block
CIS_SIG = bytes.fromhex("0103d901ff1802df0120")
FAT_DATE = (2009 - 1980) << 9 | 9 << 5 | 15   # invented, constant: images are reproducible


# ---------------------------------------------------------------- SmartMedia ECC and block addresses
def _ecc_table() -> List[Tuple[int, int]]:
    table = []
    for b in range(256):
        parity = [bin(b & m).count("1") & 1 for m in (0x55, 0xAA, 0x33, 0xCC, 0x0F, 0xF0)]
        table.append((sum(p << i for i, p in enumerate(parity)), parity[4] ^ parity[5]))
    return table


_ECC = _ecc_table()


def ecc256(data: bytes) -> bytes:
    """Three bytes: LP07..00, LP15..08, CP5..0 + 11 (inverted, so erased data gives FF FF FF)."""
    cp = odd = even = 0
    for i, b in enumerate(data):
        c, p = _ECC[b]
        cp ^= c
        if p:
            odd ^= i
            even ^= ~i & 0xFF
    lp = 0
    for i in range(8):
        lp |= ((even >> i) & 1) << (2 * i) | ((odd >> i) & 1) << (2 * i + 1)
    lp = ~lp & 0xFFFF
    return bytes([lp & 0xFF, lp >> 8, (~cp & 0x3F) << 2 | 3])


def block_address(logical: int) -> int:
    """0001 aaaaaaaaaa p, even parity over 16 bits."""
    v = 0x1000 | logical << 1
    return v | (bin(v).count("1") & 1)


def page_with_spare(data: bytes, address: int) -> bytes:
    a = struct.pack(">H", address)
    return data + b"\xff" * 6 + a + ecc256(data[256:]) + a + ecc256(data[:256])


# ---------------------------------------------------------------- file tree
class Dir:
    def __init__(self) -> None:
        self.items: Dict[str, Union["Dir", bytes]] = {}


def put(root: Dir, path: str, content: Optional[bytes]) -> None:
    """Store a file, or make a directory when `content` is None."""
    parts = [p for p in path.split("/") if p]
    d = root
    for p in parts[:-1]:
        d = d.items.setdefault(p, Dir())
        if not isinstance(d, Dir):
            raise ValueError(f"{path}: {p} is a file")
    if content is None:
        d.items.setdefault(parts[-1], Dir())
    else:
        d.items[parts[-1]] = bytes(content)


# ---------------------------------------------------------------- FAT volume
def _short_name(name: str, used: set) -> bytes:
    base, _, ext = name.upper().partition(".")

    def clean(s: str) -> str:
        return "".join(c if (c.isascii() and c.isalnum()) or c in "_-~!#$%&" else "_" for c in s)

    base, ext = clean(base), clean(ext)
    short, k = base[:8], 0
    while (short, ext[:3]) in used or (k == 0 and (len(base) > 8 or len(ext) > 3)):
        k += 1
        short = "%s~%d" % (base[:8 - len(str(k)) - 1], k)
    used.add((short, ext[:3]))
    return short.ljust(8).encode() + ext[:3].ljust(3).encode()


def _dir_entries(name: str, short: bytes, attr: int, cluster: int, size: int) -> bytes:
    checksum = 0
    for c in short:
        checksum = ((checksum >> 1 | (checksum & 1) << 7) + c) & 0xFF
    chars = [ord(c) for c in name]
    n = (len(chars) + 12) // 13
    if len(chars) % 13:
        chars.append(0)
    chars += [0xFFFF] * (n * 13 - len(chars))
    out = b""
    for i in range(n, 0, -1):
        c = chars[(i - 1) * 13:i * 13]
        out += struct.pack("<B5HBBB6HH2H", i | (0x40 if i == n else 0), *c[:5], 0x0F, 0, checksum, *c[5:11], 0, *c[11:])
    return out + _entry(short, attr, cluster, size)


def _entry(short: bytes, attr: int, cluster: int, size: int) -> bytes:
    return struct.pack("<11sBBBHHHHHHHI", short, attr, 0, 0, 0, FAT_DATE, FAT_DATE, 0, 0, FAT_DATE, cluster, size)


def _geometry(sectors: int, root_entries: int) -> Tuple[int, int, int, int]:
    """(first sector of the partition, sectors of a FAT, first sector of the data area, clusters)"""
    spc, fat_size = CLUSTER_SECTORS, 1
    while True:                  # smallest FAT that covers the clusters
        meta = 1 + 2 * fat_size + root_entries // 16
        data = 32 + (meta + 31) // 32 * 32     # the flash driver refuses writes to sectors 0-31 (MBR block): the FAT must lie above
        clusters = (sectors - data) // spc
        need = ((clusters + 2) * 3 + 1) // 2 if clusters < 4086 else (clusters + 2) * 2
        if (need + SECTOR - 1) // SECTOR <= fat_size:
            return data - meta, fat_size, data, clusters
        fat_size += 1


def build_volume(root: Dir, sectors: int) -> Tuple[bytearray, int]:
    """Sector image: MBR + partition whose data area starts on a block boundary. Returns (image, bytes in use).

    Each FAT copy lies inside one flash block. With a copy across a boundary the V32 software resets itself about 5 s after
    the start (run in the emulator: images of 64 and 128 MB with a root directory of 256 entries)."""
    spc = CLUSTER_SECTORS
    for root_entries in ROOT_ENTRIES:
        part, fat_size, data, clusters = _geometry(sectors, root_entries)
        if all(first // PAGES == (first + fat_size - 1) // PAGES for first in (part + 1, part + 1 + fat_size)):
            break
    else:
        raise ValueError("no layout keeps each FAT inside one flash block")
    if fat_size >= 128:
        raise ValueError("the boot loader rejects FATs of 128 sectors or more")
    fat12 = clusters < 4086      # same threshold as in lowboot
    part_sectors = sectors - part
    fat = [0xFF8 if fat12 else 0xFFF8, 0xFFF if fat12 else 0xFFFF] + [0] * clusters
    eof = 0xFFF if fat12 else 0xFFFF
    vol = bytearray(sectors * SECTOR)
    next_free = 2

    def alloc(content: bytes) -> int:
        nonlocal next_free
        n = (len(content) + spc * SECTOR - 1) // (spc * SECTOR)
        if not n:
            return 0
        c = next_free
        next_free += n
        if next_free - 2 > clusters:
            raise ValueError(f"flash too small: need more than {clusters} clusters")
        for i in range(c, c + n):
            fat[i] = i + 1
        fat[c + n - 1] = eof
        o = (data + (c - 2) * spc) * SECTOR
        vol[o:o + len(content)] = content
        return c

    def emit(d: Dir, parent: int, top: bool) -> int:
        size = 0 if top else 64
        shorts: Dict[str, bytes] = {}
        used: set = set()
        for name in d.items:
            shorts[name] = _short_name(name, used)
            size += 32 * ((len(name) + 12) // 13 + 1)
        me = 0 if top else alloc(b"\0" * max(size, 1))
        out = b"" if top else _entry(b".          ", 0x10, me, 0) + _entry(b"..         ", 0x10, parent, 0)
        for name, v in d.items.items():
            if isinstance(v, Dir):
                out += _dir_entries(name, shorts[name], 0x10, emit(v, me, False), 0)
            else:
                out += _dir_entries(name, shorts[name], 0x20, alloc(v), len(v))
        if top:
            if len(out) > root_entries * 32:
                raise ValueError("too many entries in the root directory")
            o = (data - root_entries // 16) * SECTOR
        else:
            o = (data + (me - 2) * spc) * SECTOR
        vol[o:o + len(out)] = out
        return me

    emit(root, 0, True)
    # MBR: only the start of entry 0 and the AA55 mark are read by the boot loader
    vol[446:462] = struct.pack("<BBBBBBBBII", 0x80, 0, 1, 0, 1 if fat12 else 6, 0xFE, 0xFF, 0xFF, part, part_sectors)
    vol[510:512] = b"\x55\xaa"
    small = part_sectors < 65536
    pbr = struct.pack("<3s8sHBHBHHBHHHII", b"\xe9\0\0", b"MSDOS5.0", SECTOR, spc, 1, 2, root_entries,
                      part_sectors if small else 0, 0xF8, fat_size, 16, 8, part, 0 if small else part_sectors)
    pbr += struct.pack("<BBBI11s8s", 0x80, 0, 0x29, 0x4D4B3400, b"NO NAME    ", b"FAT12   " if fat12 else b"FAT16   ")
    o = part * SECTOR
    vol[o:o + len(pbr)] = pbr
    vol[o + 510:o + 512] = b"\x55\xaa"
    if fat12:
        table = bytearray()
        even = fat + [0] * (len(fat) & 1)
        for a, b in zip(even[::2], even[1::2]):
            table += bytes([a & 0xFF, a >> 8 | (b & 15) << 4, b >> 4])
    else:
        table = bytearray(struct.pack("<%dH" % len(fat), *fat))
    for copy in range(2):
        o = (part + 1 + copy * fat_size) * SECTOR
        vol[o:o + len(table)] = table
    return vol, (data + (next_free - 2) * spc) * SECTOR


# ---------------------------------------------------------------- physical layout
def build_nand(vol: bytes, used: int, size_mb: int) -> bytes:
    erased = b"\xff" * BLOCK
    empty = {}                   # block address -> pages of zeros; saves most of the ECC work
    zero = bytes(SECTOR)
    out = bytearray()
    for zone in range(size_mb // 16):
        blocks = []
        if zone == 0:            # block 0 = card information; address 0000 = not a logical block
            blocks.append(page_with_spare(CIS_SIG.ljust(256, b"\0") * 2, 0) * PAGES)
        for logical in range(ZONE_LOGICAL):
            o = (zone * ZONE_LOGICAL + logical) * PAGES * SECTOR
            if o >= used:        # never written: stays unmapped, the driver reads it as FF
                break
            address = block_address(logical)
            blank = empty.setdefault(address, page_with_spare(zero, address))
            pages = []
            for i in range(o, o + PAGES * SECTOR, SECTOR):
                d = bytes(vol[i:i + SECTOR])
                pages.append(blank if d == zero else page_with_spare(d, address))
            blocks.append(b"".join(pages))
        out += b"".join(blocks) + erased * (ZONE_BLOCKS - len(blocks))
    return bytes(out)


def build_image(root: Dir, size_mb: int = 32) -> bytes:
    if size_mb not in SIZES_MB:
        raise ValueError(f"flash size must be one of {SIZES_MB} MB")
    vol, used = build_volume(root, size_mb // 16 * ZONE_LOGICAL * PAGES)
    return build_nand(vol, used, size_mb)


# ---------------------------------------------------------------- reader
class Volume:
    """The FAT volume inside a raw NAND image, also one the firmware has written to."""

    def __init__(self, image: bytes):
        self._image = image
        self._map: Dict[int, int] = {}
        for physical in range(len(image) // BLOCK):
            spare = image[physical * BLOCK + SECTOR:physical * BLOCK + PAGE]
            address = spare[6] << 8 | spare[7]
            if spare[5] != 0xFF or address >> 11 != 2 or bin(address).count("1") & 1:
                continue
            logical = physical // ZONE_BLOCKS * ZONE_LOGICAL + (address >> 1 & 0x3FF)
            # a write that was cut off leaves two copies: the one whose last page is written counts, else the first, as in bootnand.c of mk4emu
            if logical not in self._map or (self._whole(physical) and not self._whole(self._map[logical])):
                self._map[logical] = physical
        mbr = self.sector(0)
        if mbr[510:] != b"\x55\xaa":
            raise ValueError("no partition table in this flash image")
        part = struct.unpack_from("<I", mbr, 454)[0]
        b = self.sector(part)
        self._spc = b[13]
        reserved, copies, self._root_entries = struct.unpack_from("<HBH", b, 14)
        fat_size = struct.unpack_from("<H", b, 22)[0]
        sectors = struct.unpack_from("<H", b, 19)[0] or struct.unpack_from("<I", b, 32)[0]
        fat = part + reserved
        self._root = fat + copies * fat_size
        self._data = self._root + self._root_entries // 16
        self._clusters = (sectors - (self._data - part)) // self._spc
        self._fat = b"".join(self.sector(fat + i) for i in range(fat_size))
        self._fat12 = self._clusters < 4086

    def _whole(self, physical: int) -> bool:
        first = physical * BLOCK + SECTOR + 6
        last = first + (PAGES - 1) * PAGE
        return self._image[first:first + 2] == self._image[last:last + 2]

    def sector(self, n: int) -> bytes:
        physical = self._map.get(n // PAGES)
        if physical is None:
            return b"\xff" * SECTOR
        o = (physical * PAGES + n % PAGES) * PAGE
        return self._image[o:o + SECTOR]

    def _next(self, c: int) -> Optional[int]:
        if self._fat12:
            v = self._fat[c * 3 // 2] | self._fat[c * 3 // 2 + 1] << 8
            v = v >> 4 if c & 1 else v & 0xFFF
            return v if v < 0xFF0 else None
        v = struct.unpack_from("<H", self._fat, 2 * c)[0]
        return v if v < 0xFFF0 else None

    def _chain(self, cluster: Optional[int]) -> bytes:
        out = []
        while cluster and cluster >= 2 and len(out) <= self._clusters:
            first = self._data + (cluster - 2) * self._spc
            out.append(b"".join(self.sector(first + i) for i in range(self._spc)))
            cluster = self._next(cluster)
        return b"".join(out)

    @staticmethod
    def _entries(raw: bytes) -> Iterator[Tuple[str, bool, int, int]]:
        long: Dict[int, bytes] = {}
        for i in range(0, len(raw), 32):
            e = raw[i:i + 32]
            if e[0] == 0:
                break
            if e[0] == 0xE5:
                long = {}
                continue
            if e[11] == 0x0F:
                long[e[0] & 0x3F] = e[1:11] + e[14:26] + e[28:32]
                continue
            name = b"".join(long[k] for k in sorted(long)).decode("utf-16-le", "replace").split("\0")[0]
            name = name.rstrip("\uffff")
            long = {}
            if not name:
                ext = e[8:11].rstrip().decode("latin1")
                name = e[:8].rstrip().decode("latin1") + ("." + ext if ext else "")
            if name in (".", "..") or e[11] & 8:
                continue
            yield name, bool(e[11] & 16), struct.unpack_from("<H", e, 26)[0], struct.unpack_from("<I", e, 28)[0]

    def walk(self, raw: Optional[bytes] = None, prefix: str = "") -> Iterator[Tuple[str, Optional[bytes]]]:
        """(path, content) of everything; content is None for a directory."""
        if raw is None:
            raw = b"".join(self.sector(self._root + i) for i in range(self._root_entries // 16))
        for name, is_dir, cluster, size in self._entries(raw):
            path = prefix + "/" + name
            if is_dir:
                yield path, None
                yield from self.walk(self._chain(cluster), path)
            else:
                yield path, self._chain(cluster)[:size]

    def files(self) -> Dict[str, bytes]:
        return {p: b for p, b in self.walk() if b is not None}


# ---------------------------------------------------------------- /nvr/config_def, the settings of the unit
class Setting(NamedTuple):
    name: str
    description: str
    kind: str                    # m = heading, n / b = number / switch, s = string
    default: int                 # for a string: size of its field
    low: int
    high: int


def read_settings_table(tool: bytes) -> List[Setting]:
    """Names, limits and defaults, from the table inside the firmware module `config_tool`."""

    def u32(o: int) -> int:
        return struct.unpack_from(">I", tool, o)[0]

    def text(o: int) -> str:
        return tool[o:tool.index(b"\0", o)].decode("latin1").strip()

    pos = tool.index(struct.pack(">I", tool.index(b"CO_AUTO_MAP_UPDATING\0")))
    while pos >= 28:             # back to the first record
        prev = pos - 28
        if not (0x100 < u32(prev) < 0x5800 and tool[prev + 12] in b"mnsb" and u32(prev + 8) < 0x5800):
            break
        pos = prev
    out = []
    while len(out) < 304:
        default = struct.unpack_from(">h", tool, pos + 14)[0]
        low, high = struct.unpack_from(">ii", tool, pos + 16)
        out.append(Setting(text(u32(pos)), text(u32(pos + 8)), chr(tool[pos + 12]), default, low, high))
        pos += 28
    return out


CONFIG_HEADER = 0x18


def change_config(config: bytes, table: List[Setting], changes: Dict[str, Union[int, str]]) -> bytes:
    """config_def with some settings changed.

    Layout (big-endian): u16 count at 0, u16 file size at 8, u16 offset of the string area at 16, then one 8-byte
    record per setting {s16 value, u16, u32}, then the strings in table order, each in a field of fixed size.
    """
    b = bytearray(config)
    size, strings = struct.unpack_from(">H6xH", b, 8)
    if size != len(b):
        raise ValueError("config_def: the size field does not fit the file")
    index = {s.name: i for i, s in enumerate(table)}
    for name, value in changes.items():
        if name not in index:
            raise ValueError(f"unknown setting {name}")
        i = index[name]
        s = table[i]
        if s.kind == "s":
            o = strings + sum(t.default for t in table[:i] if t.kind == "s")
            raw = str(value).encode("latin1")
            if len(raw) >= s.default:
                raise ValueError(f"{name}: text too long")
            b[o:o + s.default] = raw.ljust(s.default, b"\0")
        else:
            v = int(value)
            if not s.low <= v <= s.high:
                raise ValueError(f"{name}: allowed {s.low}..{s.high}")
            struct.pack_into(">h", b, CONFIG_HEADER + 8 * i, v)
    return bytes(b)


# ---------------------------------------------------------------- /nvr/nv_dp_rr, the saved vehicle position
_LAT_KEYS = ("DP_PM_LAT", "DP_CPOS_P_COORD_P", "DP_DR_DR_POS_P")
_LON_KEYS = ("DP_PM_LON", "DP_CPOS_P_COORD_L", "DP_DR_DR_POS_L")


def change_position(lat: float, lon: float, saved: Optional[bytes] = None) -> bytes:
    """nv_dp_rr with the vehicle at (lat, lon) degrees, from a file the firmware wrote or from nothing.

    Text, lines `KEY = VALUE` ended by CR. The unit is that of the map database: 1e9 per 180 degrees, longitude
    counted from 30 degrees west (carin.parser.iso.to_carin).
    """
    x, y = to_carin(lon, lat)
    new = {k: str(y) for k in _LAT_KEYS}
    new.update({k: str(x) for k in _LON_KEYS})
    if saved is None:
        rows = [(k, "0") for k in _LAT_KEYS + _LON_KEYS]
    else:
        rows = [tuple(p.strip() for p in line.split("=", 1)) for line in saved.decode("latin1").split("\r") if "=" in line]
    return "".join("%s = %s\r" % (k, new.get(k, v)) for k, v in rows).encode("latin1")


def read_position(saved: bytes) -> Tuple[float, float]:
    kv = dict([p.strip() for p in line.split("=", 1)] for line in saved.decode("latin1").split("\r") if "=" in line)
    return int(kv["DP_PM_LAT"]) / K, int(kv["DP_PM_LON"]) / K + LON_ORIGIN


def main(argv: List[str]) -> int:
    if len(argv) < 3 or argv[2] not in ("ls", "cat", "extract") or (argv[2] != "ls") != (len(argv) == 4):
        print(__doc__)
        return 2
    volume = Volume(Path(argv[1]).read_bytes())
    for path, content in volume.walk():
        if argv[2] == "ls":
            print("%9s %s" % ("<dir>" if content is None else len(content), path))
        elif argv[2] == "cat" and path == argv[3]:
            sys.stdout.buffer.write(content or b"")
            return 0
        elif argv[2] == "extract":
            target = os.path.join(argv[3], *path.split("/"))
            os.makedirs(target if content is None else os.path.dirname(target), exist_ok=True)
            if content is not None:
                Path(target).write_bytes(content)
    return 1 if argv[2] == "cat" else 0


if __name__ == "__main__":
    raise SystemExit(main(sys.argv))
