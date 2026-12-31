#!/usr/bin/env python3
"""Which blocks of the CARiN database the emulated unit reads, and which of them its software asked for.

    uv run --with-requirements tools/unit_emulator/requirements.txt \\
        python tools/unit_emulator/trace_disc.py dataset/GBR_IR_13_14.img --step scale:-1 --step drive:50:90:60
    uv run --with-requirements tools/unit_emulator/requirements.txt \\
        python tools/unit_emulator/trace_disc.py dataset/GBR_IR_13_14.img --run build/unit_emulator/runs/GBR_IR_13_14

The first form runs the unit itself (the sequence of run_disc.py, then the steps) and writes blocks.csv, demand.csv,
trace.json and pictures. The second reads the reads.csv and result.json that run_disc.py left in a directory and adds
blocks.csv and trace.json; the demand cannot be had from them. README.md, "Block trace", explains the columns.
Exit codes: 0 done; 1 error, also when --expect is given and READ commands failed or the image is incomplete; 2 usage; 3 the unit says that there is no disc; 4 the unit refuses the disc; 6 it shows no
list of destinations for another reason (3, 4, 6 as in run_disc.py: no map, no steps); 7 the demand is not what --expect says; 12 the software reset the unit, then there are no tables.
"""

from __future__ import annotations

import argparse
import csv
import json
import math
import re
import struct
import sys
import zlib
from pathlib import Path
from typing import Callable, Dict, Iterable, Iterator, List, NamedTuple, Optional, Sequence, Tuple

sys.path.insert(0, str(Path(__file__).resolve().parents[2]))
sys.path.insert(0, str(Path(__file__).resolve().parent))

from carin.parser.iso import CARIN_WINDOW, ISO_SECTOR  # noqa: E402
from disc import FileMap, is_database  # noqa: E402
from disc_blocks import DiscBlocks, Hit, format_types, type_name  # noqa: E402
from run_disc import ACCEPTED, NO_DISC, REFUSED, RESET, RESET_CODE, UnitReset, controls, count_traps, default_name, map_drawn, missing_sectors, pane_share, verdict  # noqa: E402
from mk4emu.unit import EmulatorError, Frame, Read, Unit, format_disc_patch  # noqa: E402
from unit_firmware import ISO, extract, work_dir  # noqa: E402
from unit_flash import LANGUAGES, POSITION, join_position, make_flash, parse_position  # noqa: E402

READER = "db_bh_read"            # the process (and module) that reads the database from the disc
CALLS = "I_OPEN,I_CLOSE,I_READ,I_SEEK"               # what the log is limited to
LATER = "later"
START = ("menu", "navigation", "list", "map")        # phases before the steps, in this order
OUTPUTS = ("blocks.csv", "demand.csv", "trace.json")
SCALE_ENTRY = 3                  # detents from the top of the map's menu to "Scale", without a destination

Marks = List[Tuple[str, float]]  # (phase, emulated ms at which it ended), ascending


def phase_of(ms: float, marks: Marks) -> str:
    """The phase in which something happened; a phase includes its last moment."""
    for name, end in marks:
        if ms <= end:
            return name
    return LATER


# ---------------------------------------------------------------- the demand: reads of the database module
class Request(NamedTuple):
    """Bytes the software read from a file of the disc in one call, or in calls that follow each other without a gap."""
    ms: float
    path: str                    # path on the disc, spelled as the software opened it
    offset: int                  # bytes
    length: int


_LINE = re.compile(r"([0-9.]+) +[0-9]+ (\S+) +I_(OPEN|CLOSE|READ|SEEK)( ->)? (.*)")     # " ->": the call has returned
_BLOCK = re.compile(r"\[([0-9a-f]{8}(?: [0-9a-f]{8})*)\]")


def _disc_path(name: str) -> str:
    """The path on the disc in a name such as /c0/_129_/cd/carindb; "" for a pipe, a file of the flash, the raw device."""
    path = re.search(r"/cd(/.+)$", name)
    return path.group(1) if path else ""


def parse_requests(lines: Iterable[str], process: str = READER) -> Iterator[Request]:
    """The reads of one process from files of the disc, out of a --syscalls log.

    The log has a line when a program makes a call, with the parameter block of the call, and one when the call returns, with
    the words of the block that the kernel has changed: +20 is the path number after an open, and the number of bytes after a
    read that got fewer than it asked for. Calls that drivers make on behalf of the process ("system state") are not requests.
    """
    paths: Dict[int, str] = {}
    at: Dict[int, int] = {}
    called: List[int] = []       # parameter block of the call that has not returned yet
    name = ""
    last: Optional[Request] = None
    for line in lines:
        m = _LINE.match(line)
        if m is None or m.group(2) != process:
            continue
        call, returned, rest = m.group(3), m.group(4), m.group(5)
        if returned:
            changed = re.search(r"\+20=([0-9a-f]{8})", rest)
            result = int(changed.group(1), 16) if changed else called[5] if len(called) > 5 else 0
            if call == "OPEN" and called and rest.startswith("ok"):
                paths[result], at[result] = _disc_path(name), 0
            elif call == "READ" and called:
                at[called[3]] = at.get(called[3], 0) + (result if rest.startswith("ok") else 0)
            called = []
            continue
        block = _BLOCK.search(rest)
        called = [int(w, 16) for w in block.group(1).split()] if block else []
        if len(called) < 6:
            continue
        number = called[3]
        if call == "OPEN":
            text = re.match(r"'(.*?)'  \[", rest)
            name = text.group(1) if text else ""
        elif call == "CLOSE":
            paths.pop(number, None)
        elif call == "SEEK":
            at[number] = called[4]
        elif paths.get(number):
            new = Request(float(m.group(1)), paths[number], at.get(number, 0), called[5])
            if last and last.path == new.path and last.offset + last.length == new.offset and not is_database(_db(new.path)):
                last = last._replace(length=last.length + new.length)        # BIBLIOGR is read byte by byte
                continue
            if last:
                yield last
            last = new
    if last:
        yield last


def other_readers(lines: Iterable[str]) -> List[str]:
    """Processes besides READER that opened a file of the database: what they read is not in the demand."""
    found = set()
    for line in lines:
        m = _LINE.match(line)
        if m and m.group(3) == "OPEN" and not m.group(4) and m.group(2) != READER:
            text = re.match(r"'(.*?)'  \[", m.group(5))
            if text and is_database(_db(_disc_path(text.group(1)))):
                found.add(m.group(2))
    return sorted(found)


def _db(path: str) -> str:
    """Spelling that disc.is_database knows."""
    return path.lower() if path.lower() == "/carindb" else path.upper()


# ---------------------------------------------------------------- tables
def _write(path: Path, header: Sequence[str], rows: Iterable[Sequence[object]]) -> None:
    with open(path, "w", newline="") as f:
        out = csv.writer(f, lineterminator="\n")
        out.writerow(header)
        out.writerows(rows)


def write_blocks(path: Path, reads: Sequence[Read], marks: Marks, files: FileMap, blocks: DiscBlocks) -> None:
    """One line per READ command of the drive. `block` and `blocks` say what the read covers, whole or in part."""
    rows = []
    for r in reads:
        hits = blocks.covering(r.lba, r.count)
        parts = files.split(r.lba, r.count)
        name = next((p for p, _, _ in parts if is_database(p)), parts[0][0])
        rows.append(("%.3f" % r.ms, phase_of(r.ms, marks), r.lba, r.count, name,
                     hits[0].block.sector if hits else "", len(hits), format_types(hits)))
    _write(path, ("ms", "phase", "lba", "count", "file", "block", "blocks", "types"), rows)


class Demand(NamedTuple):
    request: Request
    hits: List[Hit]              # empty for a file that is not the database
    read: bool                   # the drive had to read for it


def resolve(requests: Iterable[Request], reads: Sequence[Read], files: DiscFiles, blocks: DiscBlocks) -> List[Demand]:
    """Requests with the blocks they cover. `read`: before the next request the drive read a sector of this one."""
    requests = list(requests)
    out = []
    for i, q in enumerate(requests):
        until = requests[i + 1].ms if i + 1 < len(requests) else float("inf")
        hits: List[Hit] = []
        lba = files.start(q.path)
        if is_database(_db(q.path)):
            unit = blocks.unit
            first = blocks.unit_at(q.path, q.offset)
            hits = blocks.blocks_in(first, (q.offset % unit + q.length + unit - 1) // unit)
        read = False
        if lba is not None:
            low, high = lba + q.offset // ISO_SECTOR, lba + (q.offset + q.length - 1) // ISO_SECTOR
            read = any(q.ms <= r.ms < until and r.lba <= high and low < r.lba + r.count for r in reads)
        out.append(Demand(q, hits, read))
    return out


class DiscFiles(FileMap):
    """FileMap that also knows where a file starts; the software spells names its own way."""

    def __init__(self, files: Iterable[Tuple[str, int, int]]):
        files = list(files)
        super().__init__(files)
        self._start = {path.lower(): lba for path, lba, _ in files}

    def start(self, path: str) -> Optional[int]:
        return self._start.get(path.lower())


def write_demand(path: Path, demands: Sequence[Demand], marks: Marks, blocks: DiscBlocks, position: Tuple[float, float]) -> None:
    """One line per block of a request; a request for another file, or for no block, has one line without a block."""
    rows = []
    for number, d in enumerate(demands):
        q = d.request
        start = [number, "%.3f" % q.ms, phase_of(q.ms, marks), q.path, q.offset, q.length, int(d.read)]
        for hit in d.hits:
            b, layer, holds = hit.block, blocks.layer_type(hit.block), blocks.holds(hit.block, position)
            rows.append(start + [b.sector, "%02X" % b.type, b.length, hit.units, "" if layer is None else "%02X" % layer,
                                 blocks.area(b), "" if holds is None else int(holds)])
        if not d.hits:
            rows.append(start + [""] * 7)
    _write(path, ("request", "ms", "phase", "file", "offset", "bytes", "read", "block", "type", "length", "units", "layer",
                  "area", "start_position"), rows)


def unasked_patch(reads: Sequence[Read], demands: Sequence[Demand], blocks: DiscBlocks) -> List[Tuple[int, bytes]]:
    """Zeros over every database unit that the drive delivered and no request covers, as a disc patch. The software cannot
    notice it if the demand is complete: a run with it must give the same pictures."""
    delivered, asked = set(), set()
    for r in reads:
        for first, units in blocks.units_of(r.lba, r.count):
            delivered.update(range(first, first + units))
    for d in demands:
        for hit in d.hits:
            start = hit.block.sector + hit.first
            asked.update(range(start, start + hit.units))
            if hit.block.sector == 0:            # with 512-byte units the superblock is longer than it declares
                asked.update(range(start, start + max(1, 1024 // blocks.unit)))
    out = []
    for unit in sorted(delivered - asked):
        part, local = divmod(unit, CARIN_WINDOW)
        out.append((blocks.volume.parts[part].offset + local * blocks.unit, bytes(blocks.unit)))
    return out


def summarize_reads(reads: Sequence[Read], marks: Marks, blocks: DiscBlocks) -> dict:
    """Types in the order in which the drive first delivered them, with everything that came along."""
    types: Dict[int, dict] = {}
    seen: Dict[int, set] = {}
    phases: Dict[str, List[int]] = {name: [0, 0] for name, _ in marks}
    for r in reads:
        phase = phases.setdefault(phase_of(r.ms, marks), [0, 0])
        phase[0] += 1
        phase[1] += r.count
        for hit in blocks.covering(r.lba, r.count):
            t = types.setdefault(hit.block.type, {"type": type_name(hit.block.type), "first_ms": round(r.ms, 3),
                                                  "phase": phase_of(r.ms, marks), "blocks": 0, "sectors": 0.0})
            t["sectors"] += hit.units * blocks.unit / ISO_SECTOR
            seen.setdefault(hit.block.type, set()).add(hit.block.sector)
    for key, t in types.items():
        t["blocks"] = len(seen[key])
    return {"reads": len(reads), "sectors": sum(r.count for r in reads),
            "by_phase": {name: {"reads": n, "sectors": s} for name, (n, s) in phases.items()}, "types": list(types.values())}


def wanted(demand: Demand, unit: int) -> List[Hit]:
    """The blocks a request was made for. Not counted: a look at a header (less than a unit), blocks covered in part, and what
    follows the superblock in its read, which is 2048 bytes for each unit the superblock declares, whatever the block unit
    (FW-0039): on a DVD it covers more than the superblock."""
    if demand.request.length < unit:
        return []
    if demand.hits[0].block.sector == 0:
        return demand.hits[:1]
    return [hit for hit in demand.hits if hit.whole]


def summarize_demand(demands: Sequence[Demand], marks: Marks, blocks: DiscBlocks) -> dict:
    """Types in the order in which the software first asked for them; `by_phase` counts distinct blocks per type.
    `layer`: for 0x08 and 0x09 the tiles they lead to."""
    types: Dict[Tuple[int, Optional[int]], dict] = {}
    seen: Dict[Tuple[int, Optional[int]], set] = {}
    phases: Dict[str, List[int]] = {name: [0, 0, 0] for name, _ in marks}
    by_phase: Dict[str, Dict[int, Hit]] = {name: {} for name, _ in marks}          # every block once per phase
    all_blocks: Dict[int, int] = {}
    database = [d for d in demands if d.hits]
    for d in database:
        name = phase_of(d.request.ms, marks)
        phase = phases.setdefault(name, [0, 0, 0])
        phase[0] += 1
        phase[1] += d.request.length
        phase[2] += d.read
        for hit in wanted(d, blocks.unit):
            layer = blocks.layer_type(hit.block)
            key = (hit.block.type, layer)
            t = types.setdefault(key, {"type": type_name(hit.block.type), "layer": None if layer is None else "%02X" % layer,
                                       "first_ms": round(d.request.ms, 3), "phase": name, "requests": 0, "blocks": 0})
            t["requests"] += 1
            seen.setdefault(key, set()).add(hit.block.sector)
            all_blocks[hit.block.sector] = hit.block.length
            by_phase.setdefault(name, {})[hit.block.sector] = hit
    for key, t in types.items():
        t["blocks"] = len(seen[key])
    return {"requests": len(database), "header_looks": sum(d.request.length < blocks.unit for d in database),
            "requests_that_read": sum(d.read for d in database),
            "bytes": sum(d.request.length for d in database), "distinct_blocks": len(all_blocks),
            "distinct_bytes": sum(all_blocks.values()) * blocks.unit,
            "by_phase": {n: {"requests": a, "bytes": b, "requests_that_read": c, "types": format_types(by_phase[n].values())}
                         for n, (a, b, c) in phases.items()},
            "types": list(types.values())}


def print_summary(result: dict) -> None:
    reads = result["reads"]
    print(f"{result['disc']}: block unit {result['unit']} bytes; {reads['reads']} reads, {reads['sectors']} sectors"
          + (f", {result['read_errors']} READ ERRORS" if result["read_errors"] else ""))
    if result["missing_sectors"]:
        print(f"the image is {result['missing_sectors']} sectors shorter than its volume descriptor says")
    if result.get("traps"):
        print(f"{result['traps']} PROCESSOR EXCEPTIONS of the software (log/console.txt)")
    if result.get("other_readers"):
        print(f"WARNING: the database was also opened by {', '.join(result['other_readers'])}: their reads are not in the demand")
    if result["disc_state"] != ACCEPTED:
        print(f"disc: {result['disc_state']}; no map, no steps: this says only what was read up to the message page")
    elif "map_drawn" in result:
        print("map drawn: " + ("yes" if result["map_drawn"] else "no"))
    for name, p in reads["by_phase"].items():
        print(f"  {name}: {p['reads']} reads, {p['sectors']} sectors")
    print("blocks delivered, by first read:       first ms  phase        blocks  sectors")
    for t in reads["types"]:
        print("  %-36s %9.1f  %-11s %7d %8.1f" % (t["type"], t["first_ms"], t["phase"], t["blocks"], t["sectors"]))
    demand = result.get("demand")
    if not demand:
        return
    for name, p in demand["by_phase"].items():
        print(f"  {name}: {p['requests']} requests, {p['bytes']} bytes, {p['requests_that_read']} made the drive read; {p['types']}")
    print(f"asked for: {demand['requests']} requests ({demand['header_looks']} for a header only), {demand['requests_that_read']} of them made the drive read; "
          f"{demand['distinct_blocks']} blocks, {demand['distinct_bytes']} bytes")
    print("blocks asked for, by first request:    first ms  phase       requests  blocks")
    for t in demand["types"]:
        layer = f" of {t['layer']}" if t["type"][:2] in ("08", "09") and t["layer"] else ""
        print("  %-36s %9.1f  %-11s %8d %7d" % (t["type"] + layer, t["first_ms"], t["phase"], t["requests"], t["blocks"]))


def types_asked(demand: dict, where: str) -> List[str]:
    """Types in the order of the first request: "map" = from power-on to the map (0x08 and 0x09 once per layer), else the
    number of a step (every type once)."""
    if where == "map":
        return [t["type"][:2] for t in demand["types"] if t["phase"] in START]
    name = next(n for n in demand["by_phase"] if n.startswith(where + " "))
    return [item.split("*")[0] for item in demand["by_phase"][name]["types"].split()]


def parse_expect(text: str) -> Tuple[str, List[str]]:
    """map=TYPES or N=TYPES -> (where, types)."""
    m = re.fullmatch(r"(map|[1-9][0-9]*)=((?:[0-9A-Fa-f]{2}(?: |$))*)", text)
    if m is None:
        raise argparse.ArgumentTypeError(f"{text!r}: expected map=TYPES or STEP=TYPES, for example '1=08 09 15'")
    return m.group(1), m.group(2).upper().split()


# ---------------------------------------------------------------- the run
def open_map(unit: Unit, listed: Callable[[], None]) -> Frame:
    """Unit.open_map with a call of `listed` when the cursor stands on "Map", just before the push."""
    unit.right(12)
    unit.left()
    unit.settle()
    listed()
    unit.push()
    unit.run(5000)
    return unit.settle(stable=3000, timeout=60000)


def change_scale(unit: Unit, steps: int) -> None:
    """In the open map: menu, Scale, turn (positive = right = coarser). The scale field closes by itself after 3 to 4 s,
    so there is no waiting between these keys. At either end of the range (-3 and +9 from the start-up scale) turning
    further does nothing."""
    unit.push()
    unit.right(SCALE_ENTRY)
    unit.push()
    unit.turn(steps)
    unit.run(15000)


def drive(unit: Unit, kmh: float, heading: float, seconds: float) -> None:
    unit.command("H %g" % heading)
    unit.command("V %g" % kmh)
    unit.run(round(seconds * 1000))
    unit.command("V 0")
    unit.run(1000)


def parse_step(text: str) -> Tuple[str, Callable[[Unit], None]]:
    """scale:N, drive:KMH:HEADING:SECONDS or wait:MS -> (text, action)."""
    kind, *numbers = text.split(":")
    try:
        values = [float(n) for n in numbers]
        if not all(math.isfinite(v) for v in values):
            raise ValueError
        if kind == "scale" and len(values) == 1 and values[0] == int(values[0]) != 0:
            return text, lambda unit: change_scale(unit, int(values[0]))
        if kind == "drive" and len(values) == 3 and values[0] >= 0 and 0 <= values[1] < 360 and values[2] >= 0.001:
            return text, lambda unit: drive(unit, *values)
        if kind == "wait" and len(values) == 1 and values[0] >= 1:
            return text, lambda unit: unit.run(round(values[0]))
    except ValueError:
        pass
    raise argparse.ArgumentTypeError(f"{text!r}: expected scale:N, drive:KMH:HEADING:SECONDS or wait:MS")


def run(disc: Path, files: FileMap, work: Path, iso: Path, language: str, position: Tuple[float, float], out: Path,
        steps: Sequence[Tuple[str, Callable[[Unit], None]]], keep_log: bool) -> Tuple[List[Read], Marks, List[Request], dict]:
    """The sequence of run_disc.run, then the steps. Pictures go to `out`. Ends at the message page of a disc that the unit
    does not accept."""
    fw = extract(work, iso)
    flash = make_flash(fw, work, language, position)
    control = controls(fw, flash, work)
    log = out / "log" / "syscalls.txt"
    log.parent.mkdir(parents=True, exist_ok=True)
    marks: Marks = []
    frames: Dict[str, str] = {}
    try:
        with Unit(fw, flash, disc=disc, gps=position, log_dir=out / "log",
                  extra=["--syscalls", str(log), "--syscalls-only", CALLS]) as unit:

            def mark(name: str, picture: str) -> None:
                frame = unit.frame()
                frame.save(out / f"{picture}.png")
                frames[name] = frame.sha256
                marks.append((name, unit.ms))

            try:
                unit.boot_to_menu()
                mark("menu", "menu")
                page = unit.open_navigation()
                mark("navigation", "navigation")
                database = sum(n for path, n in files.totals(unit.reads()).items() if is_database(path))
                state, share = verdict(unit.status()["drive"], database, page.sha256, control), None
                if state == ACCEPTED:
                    share = pane_share(open_map(unit, lambda: mark("list", "list")))
                    mark("map", "map")
                    for i, (text, action) in enumerate(steps, 1):
                        action(unit)
                        mark(f"{i} {text}", f"step{i}")
            except EmulatorError:
                if unit.resets:
                    raise UnitReset(f"the software reset the unit at {unit.ms} ms") from None
                raise
            reads, errors = unit.reads(), unit.status()["read_errors"]
        with open(log, encoding="ascii", errors="replace") as f:       # complete only after the emulator has ended
            requests = list(parse_requests(f))
            f.seek(0)
            others = other_readers(f)
    finally:
        if log.exists() and not keep_log:
            log.unlink()                         # it holds strings out of the firmware
    if state == ACCEPTED and not any(is_database(_db(q.path)) for q in requests):
        raise EmulatorError(f"the system call log has no read of the database by {READER}")
    return reads, marks, requests, {"disc_state": state, "frames": frames, "map_drawn": map_drawn(share), "read_errors": errors,
                                    "traps": count_traps(out / "log" / "console.txt"), "other_readers": others}


def load_run(folder: Path, disc: str) -> Tuple[List[Read], Marks, Tuple[float, float], dict]:
    """Reads, phases, position, and disc state and number of failed READs from an output directory of run_disc.py for this disc. That run has no mark
    at the push that opens the map, so its last phase is called "list+map"."""
    result = json.loads((folder / "result.json").read_text())
    if result["disc"] != disc:
        raise ValueError(f"{folder} is a run with {result['disc']}, not with {disc}")
    if result["patches"]:
        raise ValueError(f"{folder} is a run with patches ({', '.join(result['patches'])}): the image does not hold the blocks the unit got")
    with open(folder / "reads.csv", newline="") as f:
        reads = [Read(float(r["ms"]), int(r["lba"]), int(r["count"])) for r in csv.DictReader(f)]
    marks = sorted((("list+map" if name == "map" else name, ms) for name, ms in result["emulated_ms"].items()), key=lambda m: m[1])
    return reads, marks, tuple(result["position"]), {key: result[key] for key in ("disc_state", "read_errors")}


def main(argv: List[str]) -> int:
    ap = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    ap.add_argument("disc", type=Path, help="disc image with a CARiN database")
    ap.add_argument("--run", type=Path, metavar="DIR", help="take reads.csv and result.json of run_disc.py from here")
    ap.add_argument("--step", type=parse_step, action="append", default=[], metavar="STEP",
                    help="after the map, repeatable: scale:N (detents, positive = coarser; from the start-up scale the range is -3 to 9, "
                         "turning further has no effect), drive:KMH:HEADING:SECONDS, wait:MS")
    ap.add_argument("--pos", type=parse_position, default=POSITION, metavar="LAT,LON")
    ap.add_argument("--out", type=Path, help="output directory (default: <work>/traces/<name>, or DIR with --run)")
    ap.add_argument("--unasked-patch", type=Path, metavar="FILE",
                    help="write a disc patch with zeros over everything that was delivered but not asked for (a check)")
    ap.add_argument("--expect", type=parse_expect, action="append", default=[], metavar="WHERE=TYPES",
                    help="exit 7 unless the types asked for, in the order of the first request, are these; WHERE = map "
                         "(power-on to the map) or the number of a step; repeatable")
    ap.add_argument("--keep-log", action="store_true", help="keep log/syscalls.txt (holds strings out of the firmware)")
    ap.add_argument("--lang", choices=LANGUAGES, default="en")
    ap.add_argument("--iso", type=Path, default=ISO, help="the BMW V32 update CD, needed once")
    ap.add_argument("--work", help="work directory (default: $OCUE_WORK, then build/unit_emulator)")
    a = ap.parse_args(join_position(argv))
    if not a.disc.is_file():
        ap.error(f"no such image: {a.disc}")
    if a.run and (a.step or a.unasked_patch or a.expect):
        ap.error("--step, --unasked-patch and --expect need a run of their own, not --run")
    if any(where != "map" and int(where) > len(a.step) for where, _ in a.expect):
        ap.error("--expect names a step that is not there")
    work = work_dir(a.work)
    name = "+".join([default_name(a.disc, a.pos, a.lang, ())] + [text.replace(":", "_") for text, _ in a.step])
    out = a.out or a.run or work / "traces" / name
    try:
        # the inputs first: a wrong call must not touch the results of an earlier one
        blocks = DiscBlocks.open(a.disc)
        files = DiscFiles((f.path, f.lba, f.size) for f in blocks.volume.image.files.values())
        demands: Optional[List[Demand]] = None
        more: dict = {}
        if a.run:
            reads, marks, position, more = load_run(a.run, a.disc.name)
        out.mkdir(parents=True, exist_ok=True)
        if a.unasked_patch:
            a.unasked_patch.parent.mkdir(parents=True, exist_ok=True)
        old = [out / o for o in OUTPUTS]         # nothing of an earlier run may look like a result of this one
        if not a.run:
            old += [out / f"{picture}.png" for picture in START] + list(out.glob("step*.png")) + ([a.unasked_patch] if a.unasked_patch else [])
        for path in old:
            if path.exists():
                path.unlink()
        if not a.run:
            position = a.pos
            reads, marks, requests, more = run(a.disc, files, work, a.iso, a.lang, position, out, a.step, a.keep_log)
            demands = resolve(requests, reads, files, blocks)
            write_demand(out / "demand.csv", demands, marks, blocks, position)
            if a.unasked_patch and more["disc_state"] == ACCEPTED:
                a.unasked_patch.write_text(format_disc_patch(unasked_patch(reads, demands, blocks)))
        write_blocks(out / "blocks.csv", reads, marks, files, blocks)
        result = {"disc": a.disc.name, "position": list(position), "unit": blocks.unit, "phases": [list(m) for m in marks],
                  **more, "missing_sectors": missing_sectors(a.disc, blocks.volume.image), "reads": summarize_reads(reads, marks, blocks)}
        if demands is not None:
            result["demand"] = summarize_demand(demands, marks, blocks)
        (out / "trace.json").write_text(json.dumps(result, indent=1) + "\n")
        blocks.close()
    except UnitReset as e:
        print(f"{RESET}: {e}", file=sys.stderr)
        return RESET_CODE
    except (OSError, ValueError, KeyError, struct.error, zlib.error, EmulatorError) as e:
        print(f"error: {e}", file=sys.stderr)
        return 1
    print_summary(result)
    print(out)
    if result["disc_state"] != ACCEPTED:
        return {NO_DISC: 3, REFUSED: 4, RESET: RESET_CODE}.get(result["disc_state"], 6)
    if a.expect and (result["read_errors"] or result["missing_sectors"]):
        print("error: the image is damaged or incomplete, which says nothing about --expect", file=sys.stderr)
        return 1
    code = 0
    for where, types in a.expect:
        found = types_asked(result["demand"], where)
        if found != types:
            print(f"--expect {where}: expected {' '.join(types)}; found {' '.join(found)}", file=sys.stderr)
            code = 7
    return code


if __name__ == "__main__":
    raise SystemExit(main(sys.argv[1:]))
