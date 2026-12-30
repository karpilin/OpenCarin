#!/usr/bin/env python3
"""Evidence check: what the unmodified V32 software of the RoadRunner unit does with a disc image, run in the emulator.

    python evidence/checks/unit_disc.py dataset/GBR_IR_13_14.img --expect accepted --expect-map yes
    python evidence/checks/unit_disc.py dataset/GBR_IR_13_14.img --patch-file @PVD:0x28=58 --expect refused --expect-reads 1
    python evidence/checks/unit_disc.py dataset/NAV_DB_21729.ISO --replace "/BIBLIOGR:BSW-REL 10 11=BSW-REL 10 12" --expect refused

Boots the emulated unit (tools/unit_emulator) on IMAGE at --pos, opens the navigation page and the map, and compares the
outcome with the expectations, which must all hold. The image is never written: changes are laid over it while it is read.
"none" as IMAGE is an empty drive.

States (--expect), stricter than those of run_disc.py:
  accepted   the page is the list "Destination input", the superblock of the database was read, and no process of the
             software took a trap
  reset      the software asked for a reset of the unit on the way to the map. The run ends there, so there is no map, and no
             page when the reset came before it. A reset counts more than traps: with both the state is "reset", and the
             INFO line has the traps
  crashed    not refused and no reset, but at least one process took a trap (address error, segmentation violation) on the
             way to the map; the picture may still look normal. The INFO line names the processes
  refused    the page is "Incorrect CD/DVD"
  no-disc    the page is "No CD/DVD"
  unclear    anything else, for example "Please wait a moment ..."

Changes, applied in the order given, all of the same length as what they replace (offsets decimal or 0x hex, user data):
  --patch OFFSET=HEX            bytes at an absolute offset of the disc
  --patch-file FILE:OFFSET=HEX  bytes in a file of the disc; @PVD = primary volume descriptor, @SUPERBLOCK = block 0 of
                                the database, wherever it lies, 1024 bytes on a disc with 512-byte units, else 2048
  --replace FILE:OLD=NEW        text that occurs exactly once in FILE; \\r, \\n, \\xNN, \\\\ are understood, \\x3d is "="
  --rename PATH=NAME            the name in a directory record: hides a file, or gives it another name

Exit codes: 0 every expectation holds, 1 one does not, 2 usage (also: a change that does not fit the disc, or a file that
is not on it), 3 the run ended with an error, or a READ command failed or the image is shorter than its volume descriptor
says (a damaged image is not the disc a claim names; --allow-damaged lifts this), or --expect-s6-bits found nothing to judge
by and no other expectation failed, 77 the check cannot run here (not Linux, no compiler, no update CD, no image). Only 0 and 1 say something about
the claim.
Needs Linux (or Docker, tools/unit_emulator/README.md) and, once per work directory, dataset/NAV_SW(v32).iso, so a claim
lists that file in `needs` together with the image. A result is "run in the emulator", never "run on a unit".
"""

from __future__ import annotations

import argparse
import csv
import hashlib
import json
import os
import re
import struct
import subprocess
import sys
import zlib
from pathlib import Path
from typing import Dict, Iterator, List, NamedTuple, Optional, Sequence, Tuple

REPO = Path(__file__).resolve().parents[2]
TOOL = REPO / "tools" / "unit_emulator"
sys.path[:0] = [str(REPO), str(TOOL)]

from carin.parser import cf1  # noqa: E402
from carin.parser.iso import BLOCK_HDR, CARIN_WINDOW, ISO_SECTOR, CarinVolume, IsoFile, IsoImage  # noqa: E402
from disc import apply_patches  # noqa: E402
from image_patch import SUPERBLOCK_BYTES  # noqa: E402
import run_disc  # noqa: E402
from unit import EmulatorError, Read, Unit, format_disc_patch  # noqa: E402
from unit_firmware import ISO, extract, locked, work_dir  # noqa: E402
from unit_flash import POSITION, join_position, make_flash, parse_position  # noqa: E402

HOLDS, FAILS, USAGE, ERROR, CANNOT_RUN = 0, 1, 2, 3, 77
CRASHED = "crashed"
STATES = (run_disc.ACCEPTED, run_disc.REFUSED, run_disc.NO_DISC, run_disc.UNCLEAR, CRASHED, run_disc.RESET)
LIST_PAGE, WAIT_PAGE, OTHER_PAGE = "destination-list", "please-wait", "other"
NO_PAGE = "none"                  # the unit was reset before it showed one
PAGES = {run_disc.REFUSED: "incorrect-disc", run_disc.NO_DISC: "no-disc"}      # recognised by run_disc.py's control runs
# SHA-256 of the RGB data of two pages of the V32 software (English, flash from unit_flash.py): the left pane of the list
# "Destination input", which shows neither the position nor anything from the disc, and the whole page "Please wait a moment ...".
LIST_PANE_SHA256 = "e0c3bfa31043edfd69a1060cd89cb158859b3ce18ae33f7eeeffa0b0de53a2ce"
WAIT_SHA256 = "3e5e97f41d7394c47d3e05f7cc35a1ecd2a0e5c3650e0a5001d3b1d1eeb060ce"
TRAP = re.compile(r"^(?:(\S+) \(pid [0-9A-Fa-f]+\):\s*\n)?Trap #([0-9A-Fa-f]{4})\(", re.MULTILINE)
CHANGES = ("patch", "patch-file", "replace", "rename")
S6_BITS = {14: 8, 16: 9}          # width of the section 6 field of a packed 0x00 tile -> sub-revision that means it
LOGS = ("result.json", "reads.csv", "log/atapi.log", "log/console.txt")
RAM_DUMP = "ram.bin"

Patch = Tuple[int, bytes]
Change = Tuple[str, str]         # (one of CHANGES, the text of the option)
Widths = Dict[int, List[Tuple[int, List[int]]]]


class CannotRun(RuntimeError):
    """The environment lacks something; no statement about the disc."""


# ---------------------------------------------------------------- changes of the disc
def _hex(text: str) -> bytes:
    data = bytes.fromhex(text)
    if not data:
        raise ValueError("no bytes given")
    return data


def _text(text: str) -> bytes:
    def one(m: "re.Match[str]") -> str:
        s = m.group(1)
        return {"r": "\r", "n": "\n", "\\": "\\"}.get(s) or chr(int(s[1:], 16))
    return re.sub(r"\\(r|n|\\|x[0-9a-fA-F]{2})", one, text).encode("latin-1")


def _split(text: str, sep: str) -> Tuple[str, str]:
    left, found, right = text.partition(sep)
    if not found or not left:
        raise ValueError(f"{text!r}: no {sep!r}")
    return left, right


def find_file(image: IsoImage, name: str) -> IsoFile:
    """A file of the disc (case ignored), or one of the two pseudo files."""
    if name == "@PVD":
        return IsoFile(name, 16, ISO_SECTOR)
    if name == "@SUPERBLOCK":
        volume = CarinVolume(image)
        return IsoFile(name, volume.parts[0].lba, max(SUPERBLOCK_BYTES, volume.sector_size))
    for path, entry in image.files.items():
        if path.upper() == name.upper():
            return entry
    raise ValueError(f"no file {name} on this disc")


def named_file(image: IsoImage, name: str) -> None:
    """ValueError unless sectors of `name` can be counted: a misspelt name would be "never read" on any disc."""
    if name.startswith("@") or not find_file(image, name).size:
        raise ValueError(f"the sectors of {name} cannot be counted")


def on_disc(image: IsoImage, offset: int, length: int) -> bytes:
    """`length` bytes of user data as they are on the disc; ValueError when they do not all lie on it."""
    data = image.read(IsoFile("disc", 0, offset + length), offset, length) if offset >= 0 else b""
    if len(data) != length:
        raise ValueError(f"{length} bytes at offset {offset} are not on this disc")
    return data


def directory_name(image: IsoImage, path: str) -> Patch:
    """(byte offset on the disc, bytes) of the name in the directory record of `path`, without the version number."""
    root = image.read(find_file(image, "@PVD"), 156, 34)
    lba, size = struct.unpack_from("<I4xI", root, 2)
    parts = path.strip("/").split("/")
    for depth, part in enumerate(parts):
        data, at, found = image.read(IsoFile("directory", lba, size), 0, size), 0, None
        while at < len(data):
            if data[at] == 0:                    # records do not cross sectors
                at = (at // ISO_SECTOR + 1) * ISO_SECTOR
                continue
            raw = data[at + 33:at + 33 + data[at + 32]].split(b";")[0]
            if raw.decode("latin-1").upper() == part.upper():
                found = (lba * ISO_SECTOR + at + 33, raw)
                break
            at += data[at]
        if found is None:
            raise ValueError(f"no directory record for {path}")
        if depth == len(parts) - 1:
            return found
        lba, size = struct.unpack_from("<I4xI", data, at + 2)
    raise ValueError(f"no directory record for {path}")


def compose(image: IsoImage, changes: Sequence[Change]) -> List[Patch]:
    """The changes as (byte offset of user data, bytes). A change sees those before it. ValueError when one does not fit."""
    out: List[Patch] = []
    for kind, text in changes:
        if kind == "patch":
            offset, data = _split(text, "=")
            at, new = int(offset, 0), _hex(data)
            on_disc(image, at, len(new))
            out.append((at, new))
        elif kind == "patch-file":
            name, rest = _split(text, ":")
            offset, data = _split(rest, "=")
            entry, at, new = find_file(image, name), int(offset, 0), _hex(data)
            if at < 0 or at + len(new) > entry.size:
                raise ValueError(f"{text!r}: outside {name}, which has {entry.size} bytes")
            out.append((entry.offset + at, new))
        elif kind == "replace":
            name, rest = _split(text, ":")
            old, new = (_text(t) for t in _split(rest, "="))
            if len(old) != len(new):
                raise ValueError(f"{text!r}: {len(old)} bytes cannot be replaced by {len(new)}")
            entry = find_file(image, name)
            if entry.size > 1 << 24:
                raise ValueError(f"{name} is too large for --replace, use --patch-file")
            now = apply_patches(image.read(entry, 0, entry.size), entry.offset, out)
            if now.count(old) != 1:
                raise ValueError(f"{old!r} occurs {now.count(old)} times in {name}, not once")
            out.append((entry.offset + now.index(old), new))
        elif kind == "rename":
            path, name = _split(text, "=")
            offset, old = directory_name(image, path)
            new = name.encode("latin-1")
            if len(new) != len(old):
                raise ValueError(f"{text!r}: the name {old.decode('latin-1')} has {len(old)} characters, not {len(new)}")
            out.append((offset, new))
        else:
            raise ValueError(f"unknown change {kind}")
    return out


# ---------------------------------------------------------------- expectations
class Sectors(NamedTuple):
    file: str
    minimum: bool                # True: at least `count`, False: exactly
    count: int


def parse_count(text: str) -> Tuple[bool, int]:
    """"15" or ">=15"."""
    minimum = text.startswith(">=")
    count = int(text[2:] if minimum else text)
    if count < 0:
        raise ValueError(text)
    return minimum, count


def parse_sectors(text: str) -> Sectors:
    """"/carindb=528" or "/carindb>=1"."""
    m = re.fullmatch(r"(.+?)(>?=)(\d+)", text)
    if not m:
        raise ValueError(text)
    return Sectors(m.group(1), m.group(2) == ">=", int(m.group(3)))


def _meets(value: int, minimum: bool, count: int) -> bool:
    return value >= count if minimum else value == count


def _is(minimum: bool, count: int) -> str:
    return f"{'at least ' if minimum else ''}{count}"


def sectors_of(result: dict, name: str) -> int:
    return sum(n for path, n in result["sectors_read_by_file"].items() if path.upper() == name.upper())


def compare(result: dict, expect: argparse.Namespace) -> List[Tuple[bool, str]]:
    """(holds, sentence) for every expectation that was given and can be judged."""
    out = []
    if expect.expect:
        out.append((result["disc_state"] == expect.expect, f"disc {result['disc_state']}, expected {expect.expect}"))
    if expect.expect_page:
        out.append((result["page"] == expect.expect_page, f"page {result['page']}, expected {expect.expect_page}"))
    if expect.expect_map:
        drawn = "yes" if result["map_drawn"] else "no"
        out.append((drawn == expect.expect_map, f"map drawn: {drawn}, expected {expect.expect_map}"))
    if expect.expect_reads:
        out.append((_meets(result["reads"], *expect.expect_reads),
                    f"{result['reads']} READ commands, expected {_is(*expect.expect_reads)}"))
    for want in [*expect.expect_sectors_of, *(Sectors(f, False, 0) for f in expect.expect_no_read_of)]:
        n = sectors_of(result, want.file)
        out.append((_meets(n, want.minimum, want.count),
                    f"{n} sectors of {want.file} read, expected {_is(want.minimum, want.count)}"))
    if expect.expect_s6_bits and any(result["s6_bits"].values()):
        found = result["s6_bits"]
        want, other = (len(found[bits]) for bits in (expect.expect_s6_bits, 30 - expect.expect_s6_bits))
        out.append((want > other, f"packed 0x00 tiles in the unit's RAM: {len(found[14])} as decoded with a section 6 field of "
                                  f"14 bits, {len(found[16])} with 16, expected more with {expect.expect_s6_bits}"))
    return out


# ---------------------------------------------------------------- the decoded tiles in the unit's RAM
def packed_tiles(volume: CarinVolume, reads: Sequence[Read]) -> Iterator[bytes]:
    """The packed (CF=1) 0x00 tiles that lie completely in the sectors that were read, as they are on the disc."""
    unit, seen = volume.sector_size, set()
    for r in reads:
        for index, part in enumerate(volume.parts):
            at = max(0, (r.lba - part.lba) * ISO_SECTOR // unit)
            end = min(part.size // unit, (r.lba + r.count - part.lba) * ISO_SECTOR // unit)
            while at < end:
                head = volume.read_sectors(index * CARIN_WINDOW + at, 1)
                block, kind, comp, _ = struct.unpack_from(BLOCK_HDR, head)
                length = block & 0xFF
                if block >> 8 != index * CARIN_WINDOW + at or not length:
                    at += 1
                    continue
                if kind == 0 and comp == 1 and at + length <= end and block not in seen:
                    seen.add(block)
                    yield volume.read_sectors(block >> 8, length)
                at += length


def sections(volume: CarinVolume, raw: bytes, subrel: int) -> List[bytes]:
    """The first 64 bytes of each of the 15 sections of a packed tile, decoded by carin. Empty when that fails."""
    table = volume.layout
    try:
        data = bytes(cf1.decode_ctx(raw, table, volume.db_rel, subrel, volume.sector_size).dst)
    except Exception:  # noqa: BLE001 - a wrong width may run off the block
        return []
    out = []
    for i in range(15):
        offset, count = struct.unpack_from(">HH", data, table[0x05] + 4 * i)
        out.append(data[offset:offset + 64] if count else b"")
    return out


def widths_in(ram: bytes, volume: CarinVolume, reads: Sequence[Read]) -> Widths:
    """Which of the tiles read lie in `ram` as decoded with 14 bits, and which as with 16 bits: {bits: [(BLOCK_ID, the
    numbers of the sections found)]}. Only sections that differ between the two decodings count, and one is enough."""
    found: Widths = {bits: [] for bits in S6_BITS}
    for raw in packed_tiles(volume, reads):
        both = {bits: sections(volume, raw, subrel) for bits, subrel in S6_BITS.items()}
        for bits, other in ((14, 16), (16, 14)):
            numbers = [i for i, s in enumerate(both[bits]) if len(set(s)) > 3 and len(s) == 64 and s not in both[other] and s in ram]
            if numbers:
                found[bits].append((struct.unpack_from(">I", raw)[0], numbers))
    return found


def s6_bits(fw, work: Path, disc: Path, position: Tuple[float, float], patches: Sequence[Patch], out: Path) -> Widths:
    """One more boot to the map, whose RAM is searched for the decoded tiles."""
    dump = out / RAM_DUMP
    try:                                     # the dump is written when the unit is closed, also after an error
        with Unit(fw, make_flash(fw, work, "en", position), disc=disc, gps=position, patches=[patches] if patches else [],
                  extra=("--dump", str(dump))) as unit:
            unit.boot_to_menu()
            unit.to_map()
            reads = unit.reads()
        image = IsoImage(str(disc))
        found = widths_in(dump.read_bytes(), CarinVolume(image), reads)
        image.close()
    finally:
        if dump.exists():
            dump.unlink()
    return found


# ---------------------------------------------------------------- the run
def build_emulator(work: Path) -> None:
    """Bring mk4emu up to date with make, unless OCUE_EMU names a binary. Without make an existing binary is used; a build
    that fails is never passed over in silence, because the old binary would then answer for sources it was not made from."""
    given = os.environ.get("OCUE_EMU")
    if given:
        if not Path(given).is_file():
            raise CannotRun(f"OCUE_EMU={given}: no such file")
        return
    try:
        with locked(work):
            try:
                subprocess.run(["make", "-C", str(TOOL)], check=True, stdout=subprocess.PIPE, stderr=subprocess.STDOUT, text=True)
            except subprocess.CalledProcessError as e:
                tail = " | ".join(e.output.strip()[-500:].splitlines())  # one line: a runner may show only the last one
                raise CannotRun(f"make failed for mk4emu (a C compiler is needed): {tail}") from None
            except FileNotFoundError as e:
                if not (TOOL / "build" / "mk4emu").is_file():
                    raise CannotRun(f"mk4emu cannot be built (make and a C compiler are needed): {e}") from None
                print("INFO make is not there: the mk4emu that was built earlier is used, whether or not it fits the sources")
    except OSError as e:
        raise CannotRun(f"the work directory {work} cannot be written, or make cannot be started: {e}") from None


def update_cd(option: Optional[Path]) -> Path:
    if option:
        return option
    dataset = os.environ.get("CARIN_DATASET")
    return Path(dataset) / ISO.name if dataset else ISO


def find_image(name: str) -> Optional[Path]:
    """The image; dataset/X is looked up in $CARIN_DATASET too, which the evidence runner sets. None = empty drive."""
    if name == "none":
        return None
    path, dataset = Path(name), os.environ.get("CARIN_DATASET")
    if not path.is_file() and dataset and path.parts[:1] == ("dataset",):
        path = Path(dataset).joinpath(*path.parts[1:])
    if not path.is_file():
        raise CannotRun(f"no such image: {name}")
    return path


def prepare(work: Path, iso: Optional[Path]):
    """The unit's software; everything that can be missing on a machine is found out here."""
    if not sys.platform.startswith("linux") or sys.byteorder != "little":
        raise CannotRun("the emulator needs Linux on a little-endian host; on Windows and macOS use Docker, see tools/unit_emulator/README.md")
    build_emulator(work)
    iso = update_cd(iso)
    if not (work / "firmware" / "manifest.json").exists() and not iso.is_file():
        raise CannotRun(f"the BMW V32 update CD is not there: {iso}")
    try:
        return extract(work, iso)
    except (OSError, ValueError) as e:
        raise CannotRun(f"the unit software cannot be taken out of the update CD: {e}") from None


def fingerprint(out: Path) -> str:
    """One digest over the results and logs of a run: equal runs give equal digests."""
    h = hashlib.sha256()
    for name in LOGS:
        data = (out / name).read_bytes()
        h.update(b"%d\n" % len(data) + data)
    return h.hexdigest()


def pane_sha256(png: bytes) -> str:
    """Digest of the left pane (run_disc.MAP_PANE) of a picture that unit.png_bytes wrote."""
    at, body, width = 8, b"", 0
    while at < len(png):
        size, kind = struct.unpack_from(">I4s", png, at)
        data = png[at + 8:at + 8 + size]
        if kind == b"IHDR":
            width = struct.unpack_from(">I", data)[0]
        elif kind == b"IDAT":
            body += data
        at += 12 + size
    rows, line = zlib.decompress(body), 1 + 3 * width            # every row: filter type 0, then RGB
    x, y, w, h = run_disc.MAP_PANE
    return hashlib.sha256(b"".join(rows[i * line + 1 + 3 * x:i * line + 1 + 3 * (x + w)] for i in range(y, y + h))).hexdigest()


def page_name(result: dict, navigation: Path) -> str:
    """Which page came after "GPS navigation"."""
    if "navigation" not in result["frames"]:
        return NO_PAGE
    if result["disc_state"] in PAGES:
        return PAGES[result["disc_state"]]
    if result["frames"]["navigation"] == WAIT_SHA256:
        return WAIT_PAGE
    return LIST_PAGE if pane_sha256(navigation.read_bytes()) == LIST_PANE_SHA256 else OTHER_PAGE


def traps(console: str) -> Tuple[int, List[str]]:
    """How many traps the operating system reported on the console, and in which processes."""
    found = TRAP.findall(console)
    return len(found), sorted({name or "?" for name, _ in found})


def judge(result: dict, database_opened: bool) -> str:
    """The state, from that of run_disc.py, the page and the traps; the definitions are at the top of this file."""
    if result["disc_state"] in PAGES or result["disc_state"] == run_disc.RESET:
        return result["disc_state"]
    if result["traps"]:
        return CRASHED
    if result["accepted"] and database_opened and result["page"] == LIST_PAGE:
        return run_disc.ACCEPTED
    return run_disc.UNCLEAR


def observe(fw, work: Path, disc: Optional[Path], position: Tuple[float, float], patches: Sequence[Patch], out: Path) -> dict:
    """One boot. The result of run_disc.run with the stricter `disc_state` of judge(), plus `page`, `traps`, `trap_processes`,
    `last_read` (what the last READ covered), `reads_sha256` (addresses and lengths, without the emulated times, which move by
    fractions of a millisecond when the software takes another way), `read_set_sha256` (the same sorted, so without the order)
    and `fingerprint` (everything, times too). A reset of the unit by the software is a result as well: `reset_ms` says when,
    None = there was none.

    The superblock matters because the software reads 64 sectors at a time: a disc whose database it never opens can still
    have database sectors read next to a directory. `map_drawn` stays false when no destination list was shown: the picture
    "map" is then no map, whatever its colours.
    """
    out.mkdir(parents=True, exist_ok=True)
    for name in run_disc.OUTPUTS:
        if (out / name).exists():
            (out / name).unlink()
    files = []
    if patches:
        files = [out / "patch.txt"]
        files[0].write_text(format_disc_patch(patches))
    try:
        result = run_disc.run(fw, make_flash(fw, work, "en", position), work, disc, position, out, files)
    except run_disc.UnitReset:                   # run_disc.run has written what it saw up to there
        result = json.loads((out / "result.json").read_text())
    with open(out / "reads.csv", newline="") as f:
        rows = list(csv.DictReader(f))
    reads = [(r["lba"], r["count"]) for r in rows]
    result["reads_sha256"], result["read_set_sha256"] = (hashlib.sha256(repr(x).encode()).hexdigest() for x in (reads, sorted(reads)))
    result["page"] = page_name(result, out / "navigation.png")
    result["traps"], result["trap_processes"] = traps((out / "log" / "console.txt").read_text("latin-1"))
    state = judge(result, result["accepted"] and superblock_read(disc, rows))
    result.update(disc_state=state, accepted=state == run_disc.ACCEPTED,
                  map_drawn=result["map_drawn"] and state in (run_disc.ACCEPTED, CRASHED) and result["page"] == LIST_PAGE)
    result["last_read"] = "LBA {lba}+{count}: {files}".format(**rows[-1]) if rows else ""
    result["fingerprint"] = fingerprint(out)
    return result


def superblock_read(disc: Path, rows: Sequence[Dict[str, str]]) -> bool:
    image = IsoImage(str(disc))
    lba = find_file(image, "@SUPERBLOCK").lba
    image.close()
    return any(0 <= lba - int(r["lba"]) < int(r["count"]) for r in rows)


def out_dir(work: Path, disc: Optional[Path], position: Tuple[float, float], patches: Sequence[Patch]) -> Path:
    tag = hashlib.sha256(repr((tuple(position), list(patches))).encode()).hexdigest()[:12]
    return work / "checks" / f"{disc.stem if disc else 'none'}-{tag}-{os.getpid()}"


def add_change_options(ap: argparse.ArgumentParser) -> None:
    """The four options write into one list, so that their order on the command line is kept."""
    for kind, metavar in zip(CHANGES, ("OFFSET=HEX", "FILE:OFFSET=HEX", "FILE:OLD=NEW", "PATH=NAME")):
        ap.add_argument(f"--{kind}", dest="changes", action="append", metavar=metavar,
                        type=lambda text, kind=kind: (kind, text))
    ap.set_defaults(changes=[])


def parser() -> argparse.ArgumentParser:
    ap = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    ap.add_argument("image", help='disc image, or "none"')
    ap.add_argument("--pos", type=parse_position, default=POSITION, metavar="LAT,LON", help="where the car stands")
    add_change_options(ap)
    ap.add_argument("--expect", choices=STATES)
    ap.add_argument("--expect-page", choices=(LIST_PAGE, WAIT_PAGE, *PAGES.values(), OTHER_PAGE, NO_PAGE),
                    help='the page after "GPS navigation"')
    ap.add_argument("--expect-map", choices=("yes", "no"), help="needs --expect accepted or crashed: without a list there is no map")
    ap.add_argument("--expect-reads", type=parse_count, metavar="N|>=N", help="READ commands that delivered data")
    ap.add_argument("--expect-sectors-of", type=parse_sectors, action="append", default=[], metavar="FILE=N|FILE>=N")
    ap.add_argument("--expect-no-read-of", action="append", default=[], metavar="FILE")
    ap.add_argument("--expect-s6-bits", type=int, choices=tuple(S6_BITS),
                    help="boots once more and searches the RAM for the decoded road tiles: which width of their section 6 field "
                         "(04-cf1-codec.md 9.11.7) did the software use? Holds when more tiles are found as decoded with this "
                         "width than with the other. On a disc with a changed sub-revision single sections can match the "
                         "original width as well; the INFO lines name the sections. No tile at all, which also happens on an unchanged "
                         "disc with a drawn map, says nothing: exit code 3, unless another expectation fails")
    ap.add_argument("--expect-same-as-unpatched", action="store_true",
                    help="boots twice: with and without the changes; state (also a reset), page, traps, pictures and READ commands (address, length, "
                         "order) must be equal")
    ap.add_argument("--reads-in-any-order", action="store_true",
                    help="with --expect-same-as-unpatched: the same READ commands, each as often, but not their order. A few "
                         "microseconds decide which of two READs comes first when the software asks for both at the same time: on DVD 21729 "
                         "another --drive-latency (3010 instead of 3000) changes the order on the unchanged disc")
    ap.add_argument("--allow-damaged", action="store_true",
                    help="judge the expectations although READ commands failed or the image is incomplete (default: exit code 3)")
    ap.add_argument("--iso", type=Path, help="the BMW V32 update CD, needed once (default: dataset/NAV_SW(v32).iso)")
    ap.add_argument("--work", help="work directory (default: $OCUE_WORK, then build/unit_emulator)")
    ap.add_argument("--out", type=Path, help="keep pictures and logs here (default: a directory that is removed)")
    return ap


def main(argv: Sequence[str]) -> int:
    ap = parser()
    a = ap.parse_args(join_position(argv))
    if not (a.expect or a.expect_page or a.expect_map or a.expect_reads or a.expect_sectors_of or a.expect_no_read_of
            or a.expect_s6_bits or a.expect_same_as_unpatched):
        ap.error("give at least one --expect option; to look at a disc use tools/unit_emulator/run_disc.py")
    files = [want.file for want in a.expect_sectors_of] + a.expect_no_read_of
    if a.image == "none" and (a.changes or files or a.expect_same_as_unpatched or a.expect_s6_bits):
        ap.error("an empty drive has nothing to change or to look for")
    if a.expect_map and a.expect not in (run_disc.ACCEPTED, CRASHED):
        ap.error("--expect-map needs --expect accepted or --expect crashed")
    if a.expect_same_as_unpatched and not a.changes:
        ap.error("--expect-same-as-unpatched needs a change")
    if a.reads_in_any_order and not a.expect_same_as_unpatched:
        ap.error("--reads-in-any-order belongs to --expect-same-as-unpatched")
    work = work_dir(a.work)
    try:
        disc = find_image(a.image)
        patches: List[Patch] = []
        if a.changes or files or a.expect_s6_bits:
            try:
                patches = look_up(disc, a.changes, files, bool(a.expect_s6_bits))
                if a.expect_same_as_unpatched and not changes_something(disc, patches):
                    raise ValueError("the changes leave the disc as it is, there is nothing to compare")
            except ValueError as e:
                ap.error(str(e))
        fw = prepare(work, a.iso)
        results = run_all(a, fw, work, disc, patches)
    except CannotRun as e:
        print(f"CANNOT RUN: {e}")
        return CANNOT_RUN
    except (OSError, ValueError, EmulatorError) as e:
        print(f"ERROR the run ended with an error, which says nothing about the expectations: {e}")
        return ERROR
    result = results[""]
    for offset, data in patches:
        print(f"INFO patch {offset:#x} {data.hex()}")
    print("INFO", "; ".join(result["label"]) or "no label lines")
    print(f"INFO {result['reads']} reads, {result['sectors_read']} sectors, last {result['last_read'] or 'none'}")
    print(f"INFO disc {result['disc_state']}, page {result['page']}, {trap_text(result)}{reset_text(result)}")
    for bits, tiles in result.get("s6_bits", {}).items():
        for block, numbers in tiles:
            print(f"INFO tile {block:#x}: sections {', '.join(map(str, numbers))} in RAM as decoded with {bits} bits")
    for name, one in results.items():
        if damage(one):
            print("INFO" if a.allow_damaged else "ERROR", f"{name or 'this run'}: {damage(one)}")
    if any(map(damage, results.values())) and not a.allow_damaged:
        print("ERROR the image is damaged or incomplete, which says nothing about the expectations (--allow-damaged judges them)")
        return ERROR
    checks = compare(result, a)
    if a.expect_same_as_unpatched:
        checks += same(result, results["unpatched"], a.reads_in_any_order)
    for holds, text in checks:
        print("PASS" if holds else "FAIL", text)
    failed = sum(not holds for holds, _ in checks)
    if a.expect_s6_bits and not any(result["s6_bits"].values()):
        print("INFO" if failed else "ERROR", "no decoded road tile was found in the unit's RAM, which says nothing about the width; "
              "try another place")
        if not failed:
            return ERROR
    print("SUMMARY", "FAIL" if failed else "PASS", failed, "failed assertions (run in the emulator)")
    return FAILS if failed else HOLDS


def look_up(disc: Path, changes: Sequence[Change], files: Sequence[str], database: bool) -> List[Patch]:
    """The patches; ValueError when a change does not fit, or when a file (or the database) is not on the disc."""
    image = IsoImage(str(disc))
    try:
        for name in files:
            named_file(image, name)
        if database:
            find_file(image, "@SUPERBLOCK")
        return compose(image, changes)
    finally:
        image.close()


def changes_something(disc: Path, patches: Sequence[Patch]) -> bool:
    image = IsoImage(str(disc))
    try:
        return any(apply_patches(old, offset, patches) != old
                   for offset, new in patches for old in (on_disc(image, offset, len(new)),))
    finally:
        image.close()


def same(result: dict, other: dict, any_order: bool = False) -> List[Tuple[bool, str]]:
    out, reads = [], ((("read_set_sha256",), "READ commands (address and length, in any order)") if any_order
                      else (("reads_sha256",), "READ commands (address and length)"))
    for keys, what in ((("disc_state", "page", "traps", "trap_processes"), "state, page and traps"), (("frames",), "pictures"),
                       reads):
        equal = all(result[key] == other[key] for key in keys)
        out.append((equal, f"{what} {'equal to' if equal else 'differ from'} those without the change"))
    return out


def damage(result: dict) -> str:
    """What a run says about a damaged or incomplete image, "" when there is nothing."""
    return ", ".join(text for number, text in ((result["read_errors"], f"{result['read_errors']} READ commands failed"),
                                               (result["missing_sectors"], f"the image is {result['missing_sectors']} sectors short"))
                     if number)


def trap_text(result: dict) -> str:
    return f"{result['traps']} traps in {', '.join(result['trap_processes'])}" if result["traps"] else "no trap"


def reset_text(result: dict) -> str:
    return "" if result["reset_ms"] is None else f", the software reset the unit at {result['reset_ms']} ms"


def run_all(a: argparse.Namespace, fw, work: Path, disc: Optional[Path], patches: Sequence[Patch]) -> Dict[str, dict]:
    """The boots that the options ask for: "" with the changes and, if it is needed, "unpatched" without."""
    base = a.out or out_dir(work, disc, a.pos, patches)
    results: Dict[str, dict] = {}
    try:
        for name, these in [("", patches)] + ([("unpatched", [])] if a.expect_same_as_unpatched else []):
            results[name] = observe(fw, work, disc, a.pos, these, base / name)
            if a.expect_s6_bits and not name:
                results[name]["s6_bits"] = ({bits: [] for bits in S6_BITS} if results[name]["disc_state"] == run_disc.RESET
                                            else s6_bits(fw, work, disc, a.pos, patches, base))
    finally:
        if not a.out:
            for folder in (base / "unpatched", base):
                _remove(folder)
    return results


def _remove(folder: Path) -> None:
    """Take away what observe() wrote; nothing else."""
    for name in (*run_disc.OUTPUTS, "patch.txt", RAM_DUMP):
        if (folder / name).exists():
            (folder / name).unlink()
    for sub in (folder / "log", folder):
        if sub.is_dir() and not any(sub.iterdir()):
            sub.rmdir()


if __name__ == "__main__":
    sys.exit(main(sys.argv[1:]))
