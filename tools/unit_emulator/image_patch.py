#!/usr/bin/env python3
"""Make --disc-patch files from edits of the database, and read a patched disc back with the project's parser.

    python tools/unit_emulator/image_patch.py blocks IMAGE -o P --edit 0x32a39+0x10=0a0b --block 0x32a39=new.bin
    python tools/unit_emulator/image_patch.py diff ORIGINAL EDITED -o P [--file /carindb]
    python tools/unit_emulator/image_patch.py check IMAGE P [--dump DIR]

Needs the package mk4emu, for the patch format: pip install -r tools/unit_emulator/requirements.txt, or put
"uv run --with-requirements tools/unit_emulator/requirements.txt" before the command.

No image is written. A block is named by its CARINdb address (BLOCK_ID >> 8), as everywhere in carin.parser, or by file
and sector in that file, "/DB/DB_1:0x10". Offsets in a block count its bytes on the disc, so in a packed block they are
offsets into the packed data. Patch files hold database bytes when a whole block is replaced: keep them out of the repository.
`check` calls a block readable when decoding it raises no error. That does not mean that its content is sound: a damaged
block can decode to garbage. Compare the decoded blocks (--dump) with what the edit was meant to give.
Exit codes: 0 done; 1 error, or `check` found a touched block that the parser cannot read; 2 usage.
"""

from __future__ import annotations

import argparse
import struct
import sys
import zlib
from dataclasses import replace
from pathlib import Path
from typing import BinaryIO, Dict, Iterable, List, NamedTuple, Optional, Sequence, Tuple, Union

sys.path.insert(0, str(Path(__file__).resolve().parents[2]))
sys.path.insert(0, str(Path(__file__).resolve().parent))

from carin.parser.iso import (BLOCK_HDR, CARIN_WINDOW, CD_DB_NAME, ISO_SECTOR, CarinBlock,  # noqa: E402
                              CarinVolume, IsoFile, IsoImage)
from disc import apply_patches  # noqa: E402
from disc_blocks import SUPERBLOCK  # noqa: E402
from mk4emu.unit import format_disc_patch, parse_disc_patch  # noqa: E402

Patch = Tuple[int, bytes]        # byte offset in the user data of the disc, new bytes
PathLike = Union[str, Path]
CHUNK = 4 << 20
SUPERBLOCK_BYTES = 1024          # on 512-byte units the superblock is longer than the one unit its BLOCK_ID declares
GAP = 8                          # equal bytes between two differences that are still sent as one patch


class PatchError(ValueError):
    pass


class BlockEdit(NamedTuple):
    """New bytes at `offset` of the block at CARINdb address `block`. `whole`: they replace the entire block, header
    included, and are padded with zeros to the sectors its BLOCK_ID declares."""
    block: int
    offset: int
    data: bytes
    whole: bool = False


# ---------------------------------------------------------------- the patched disc, as the unit sees it
class _PatchedFile:
    """seek / read / close over another such object, with the patches laid over what is read."""

    def __init__(self, f, patches: Sequence[Patch]):
        self._f, self._patches, self._pos = f, list(patches), 0

    def seek(self, pos: int) -> None:
        self._pos = pos

    def read(self, length: int) -> bytes:
        self._f.seek(self._pos)
        data = apply_patches(self._f.read(length), self._pos, self._patches)
        self._pos += len(data)
        return data

    def close(self) -> None:
        self._f.close()


class PatchedImage(IsoImage):
    """An IsoImage with patches applied in memory: directories, files and blocks all show the edited disc."""

    def __init__(self, path: PathLike, patches: Sequence[Patch]):
        self._patches = patches
        super().__init__(str(path))

    def _read_pvd(self) -> None:             # called by IsoImage once _f gives user data
        self._f = _PatchedFile(self._f, self._patches)
        super()._read_pvd()


def load_patch(path: PathLike) -> List[Patch]:
    return parse_disc_patch(Path(path).read_text())


def save_patch(path: PathLike, patches: Sequence[Patch], comment: str = "") -> None:
    head = "".join(f"# {line}\n" for line in comment.splitlines())
    Path(path).write_text(head + format_disc_patch(patches))


# ---------------------------------------------------------------- differences
def differences(old: bytes, new: bytes, at: int = 0, gap: int = GAP) -> List[Patch]:
    """Patches that turn `old`, which lies at byte `at` of the disc, into `new` (same length)."""
    if len(old) != len(new):
        raise PatchError(f"lengths differ: {len(old)} and {len(new)}")
    if old == new:
        return []
    out: List[List[int]] = []
    for base in range(0, len(old), 512):     # equal stretches are skipped at the speed of a comparison
        if old[base:base + 512] == new[base:base + 512]:
            continue
        for i in range(base, min(base + 512, len(old))):
            if old[i] != new[i]:
                if out and i - out[-1][1] <= gap:
                    out[-1][1] = i + 1
                else:
                    out.append([i, i + 1])
    return [(at + a, new[a:b]) for a, b in out]


def join(patches: Iterable[Patch]) -> List[Patch]:
    """Join patches where one ends at the byte the next begins (at the limits of the chunks of a comparison)."""
    out: List[Patch] = []
    for offset, data in patches:
        if out and out[-1][0] + len(out[-1][1]) == offset:
            out[-1] = (out[-1][0], out[-1][1] + data)
        else:
            out.append((offset, data))
    return out


def diff_streams(old: BinaryIO, new: BinaryIO, size: int, at: int = 0) -> List[Patch]:
    """Differences of two streams of `size` bytes, read side by side in pieces."""
    old.seek(0)
    new.seek(0)
    out: List[Patch] = []
    for base in range(0, size, CHUNK):
        n = min(CHUNK, size - base)
        a, b = old.read(n), new.read(n)
        if len(a) != n or len(b) != n:
            raise PatchError("a file ended early")
        if a != b:
            out += differences(a, b, at + base)
    return join(out)


class _Extent:
    """One file of an image as a stream; `file` None = the user data of the whole image."""

    def __init__(self, image: IsoImage, file: IsoFile):
        self._image, self._file, self._pos = image, file, 0

    def seek(self, pos: int) -> None:
        self._pos = pos

    def read(self, length: int) -> bytes:
        data = self._image.read(self._file, self._pos, length)
        self._pos += len(data)
        return data


def user_size(path: PathLike, image: IsoImage) -> int:
    """Bytes of user data in an image file."""
    size = Path(path).stat().st_size
    return size if image.raw_mode is None else size // 2352 * ISO_SECTOR


def diff_images(original: PathLike, edited: PathLike, file: Optional[str] = None) -> List[Patch]:
    """Patches that turn `original` into `edited`. Either may be raw or flat; both hold the same number of sectors.
    With `file`, `edited` is only that file of the disc (an edited /carindb or DB_1), of unchanged size."""
    a = IsoImage(str(original))
    try:
        if file is not None:
            if file not in a.files:
                raise PatchError(f"{original} has no file {file}")
            entry = a.files[file]
            if Path(edited).stat().st_size != entry.size:
                raise PatchError(f"{file} has {entry.size} bytes, {edited} has {Path(edited).stat().st_size}")
            with open(edited, "rb") as f:
                return diff_streams(_Extent(a, entry), f, entry.size, entry.offset)
        b = IsoImage(str(edited))
        try:
            sizes = user_size(original, a), user_size(edited, b)
            if sizes[0] != sizes[1]:
                raise PatchError("the images hold %d and %d bytes: a patch cannot change the size" % sizes)
            whole = IsoFile("(image)", 0, sizes[0])
            return diff_streams(_Extent(a, whole), _Extent(b, whole), sizes[0])
        finally:
            b.close()
    finally:
        a.close()


# ---------------------------------------------------------------- edits in terms of the database
def disc_offset(vol: CarinVolume, block: int) -> int:
    """Byte offset of a CARINdb address in the user data of the disc."""
    part, local = divmod(block, CARIN_WINDOW)
    if part >= len(vol.parts) or local >= vol.sectors[part]:
        raise PatchError(f"block {block:#x} lies outside the database")
    return vol.parts[part].offset + local * vol.sector_size


def block_address(vol: CarinVolume, name: str) -> int:
    """"0x32a39" or "/DB/DB_1:0x10" -> CARINdb address."""
    path, _, number = name.rpartition(":")
    if not path:
        return int(number, 0)
    for i, part in enumerate(vol.parts):
        if part.path == path:
            return i * CARIN_WINDOW + int(number, 0)
    raise PatchError(f"no database file {path}; the disc has " + ", ".join(p.path for p in vol.parts))


def raw_block(vol: CarinVolume, block: int) -> bytes:
    """Bytes on the disc of the block that starts at this address; of the superblock with the unit it does not declare."""
    disc_offset(vol, block)
    bid, kind, _, _ = struct.unpack(BLOCK_HDR, _sectors(vol, block, 1)[:8])
    if bid >> 8 != block or not bid & 0xFF:
        raise PatchError(f"no block starts at {block:#x}")
    return _sectors(vol, block, _length(vol, bid, kind))


def _length(vol: CarinVolume, bid: int, kind: int) -> int:
    """Units a block takes on the disc, from its BLOCK_ID and type."""
    return max(bid & 0xFF, SUPERBLOCK_BYTES // vol.sector_size if bid >> 8 == 0 and kind == SUPERBLOCK else 1)


def _sectors(vol: CarinVolume, block: int, count: int) -> bytes:
    data = vol.read_sectors(block, count)
    if len(data) != count * vol.sector_size:
        raise PatchError(f"the image ends before the end of block {block:#x}")
    return data


def patch_blocks(vol: CarinVolume, edits: Iterable[BlockEdit]) -> List[Patch]:
    """Patches for a list of edits, later ones on top of earlier ones; only bytes that change are in them."""
    old: Dict[int, bytes] = {}
    new: Dict[int, bytearray] = {}
    for e in edits:
        if e.block not in old:
            old[e.block] = raw_block(vol, e.block)
            new[e.block] = bytearray(old[e.block])
        room = len(old[e.block])
        if e.whole:
            if e.offset or len(e.data) > room:
                raise PatchError(f"block {e.block:#x}: {len(e.data)} bytes do not fit its {room}")
            declared = old[e.block][3] * vol.sector_size          # what follows in the superblock stays unless it is given
            new[e.block][:] = e.data.ljust(declared, b"\0") + old[e.block][max(declared, len(e.data)):]
        else:
            if e.offset < 0 or not e.data or e.offset + len(e.data) > room:
                raise PatchError(f"block {e.block:#x}: {len(e.data)} bytes at {e.offset:#x} are not inside its {room}")
            new[e.block][e.offset:e.offset + len(e.data)] = e.data
    return [p for block in sorted(old) for p in differences(old[block], bytes(new[block]), disc_offset(vol, block))]


class Touched(NamedTuple):
    block: int
    before: CarinBlock
    after: Optional[CarinBlock]              # None: the parser cannot read the block any more
    error: str


def touched_blocks(path: PathLike, patches: Sequence[Patch]) -> Tuple[List[Touched], int]:
    """The blocks the patches change, read before and after through carin.parser, and the number of patched bytes that
    lie in no block (file system, other files, gaps). Follows the block chain only around the patches. A patch outside
    the image is an error, as it is for the emulator."""
    plain, laid = IsoImage(str(path)), PatchedImage(path, patches)
    try:
        size = user_size(path, plain)
        for offset, data in patches:
            if offset < 0 or offset + len(data) > size:
                raise PatchError(f"the patch at {offset:#x} lies outside the image, which holds {size} bytes")
        vol, after = CarinVolume(plain), CarinVolume(laid)
        found: Dict[int, None] = {}
        outside = 0
        for offset, data in patches:
            at, end = offset, offset + len(data)
            while at < end:
                block = _block_at(vol, at)
                if block is None:
                    step = min(end, at - at % vol.sector_size + vol.sector_size)
                    outside += step - at
                else:
                    found[block] = None
                    step = disc_offset(vol, block) + len(raw_block(vol, block))
                at = step
        out = []
        for block in sorted(found):
            try:
                new, error = _read(after, block), ""
                if new.data is None:
                    new, error = None, "the parser cannot decode it"
            except (ValueError, RuntimeError, IndexError, struct.error, ArithmeticError) as e:
                new, error = None, f"{type(e).__name__}: {e}"
            except Exception as e:           # zlib.error derives from Exception directly
                new, error = None, f"{type(e).__name__}: {e}"
            out.append(Touched(block, _read(vol, block), new, error))
        return out, outside
    finally:
        plain.close()
        laid.close()


def _read(vol: CarinVolume, block: int) -> CarinBlock:
    """vol.block(), for the plain superblock with the unit it does not declare."""
    got = vol.block(block)
    if block == 0 and got.type == SUPERBLOCK and got.comp == 0:
        raw = raw_block(vol, block)
        got = replace(got, raw=raw, data=raw)
    return got


def _block_at(vol: CarinVolume, at: int) -> Optional[int]:
    """Address of the block whose sectors cover byte `at` of the disc: the nearest valid header before it."""
    for i, part in enumerate(vol.parts):
        local = (at - part.offset) // vol.sector_size
        if part.offset <= at and local < vol.sectors[i]:
            for sector in range(local, max(-1, local - 255), -1):
                bid, kind, _, _ = struct.unpack(BLOCK_HDR, _sectors(vol, i * CARIN_WINDOW + sector, 1)[:8])
                if bid >> 8 == i * CARIN_WINDOW + sector and bid & 0xFF:
                    return i * CARIN_WINDOW + sector if sector + _length(vol, bid, kind) > local else None
    return None


# ---------------------------------------------------------------- command line
def _edit(vol: CarinVolume, text: str) -> BlockEdit:
    place, eq, data = text.partition("=")
    block, plus, offset = place.rpartition("+")
    if not eq or not plus:
        raise PatchError(f"--edit {text}: expected BLOCK+OFFSET=HEX")
    return BlockEdit(block_address(vol, block), int(offset, 0), bytes.fromhex(data))


def _whole(vol: CarinVolume, text: str) -> BlockEdit:
    block, eq, path = text.partition("=")
    if not eq:
        raise PatchError(f"--block {text}: expected BLOCK=FILE")
    return BlockEdit(block_address(vol, block), 0, Path(path).read_bytes(), True)


def main(argv: List[str]) -> int:
    ap = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    sub = ap.add_subparsers(dest="action", required=True)
    p = sub.add_parser("blocks", help="patch from edits of blocks")
    p.add_argument("image")
    p.add_argument("--edit", action="append", default=[], metavar="BLOCK+OFFSET=HEX", help="bytes in a block, repeatable")
    p.add_argument("--block", action="append", default=[], metavar="BLOCK=FILE", help="a whole new block, applied before --edit")
    p.add_argument("-o", "--out", required=True)
    p = sub.add_parser("diff", help="patch from an edited image or an edited database file")
    p.add_argument("original")
    p.add_argument("edited")
    p.add_argument("--file", metavar="PATH", help=f"EDITED is only this file of the disc, e.g. /{CD_DB_NAME}")
    p.add_argument("-o", "--out", required=True)
    p = sub.add_parser("check", help="read the patched disc through carin.parser")
    p.add_argument("image")
    p.add_argument("patch", nargs="+")
    p.add_argument("--dump", metavar="DIR", help="write the decoded blocks before and after there")
    a = ap.parse_args(argv)
    try:
        if a.action == "check":
            return _check(a)
        if a.action == "diff":
            patches = diff_images(a.original, a.edited, a.file)
        else:
            if not a.edit and not a.block:
                ap.error("nothing to do: give --edit or --block")
            image = IsoImage(a.image)
            vol = CarinVolume(image)
            patches = patch_blocks(vol, [_whole(vol, t) for t in a.block] + [_edit(vol, t) for t in a.edit])
            image.close()
        save_patch(a.out, patches, "made by image_patch.py")
    except (OSError, ValueError, struct.error, zlib.error) as e:
        print(f"error: {e}", file=sys.stderr)
        return 1
    print(f"{a.out}: {len(patches)} patches, {sum(len(d) for _, d in patches)} bytes")
    return 0


def _check(a: argparse.Namespace) -> int:
    touched, outside = touched_blocks(a.image, [p for name in a.patch for p in load_patch(name)])
    for t in touched:
        state = f"NOT READABLE ({t.error})"
        if t.after is not None:
            changed = sum(len(d) for _, d in differences(t.before.payload, t.after.payload, gap=0)) \
                if t.before.data and len(t.before.payload) == len(t.after.payload) else None
            state = "readable, " + ("other decoded length" if changed is None else f"{changed} decoded bytes differ")
            if (t.after.type, t.after.length) != (t.before.type, t.before.length):
                state += f"; header now type {t.after.type:#04x} length {t.after.length}"
        print(f"block {t.block:#x} type {t.before.type:#04x} compression {t.before.comp}: {state}")
        if a.dump:
            Path(a.dump).mkdir(parents=True, exist_ok=True)
            for name, block in (("before", t.before), ("after", t.after)):
                if block is not None and block.data is not None:
                    (Path(a.dump) / f"{t.block:x}_{name}.bin").write_bytes(block.data)
    print(f"{len(touched)} blocks, {outside} patched bytes outside blocks")
    return 1 if any(t.after is None for t in touched) else 0


if __name__ == "__main__":
    raise SystemExit(main(sys.argv[1:]))
