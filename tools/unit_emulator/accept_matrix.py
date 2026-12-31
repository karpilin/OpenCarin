#!/usr/bin/env python3
"""Which discs does the V32 software accept? Runs a list of cases through evidence/checks/unit_disc.py and prints a table.

    python tools/unit_emulator/accept_matrix.py --dataset dataset --jobs 6 --out /tmp/matrix
    python tools/unit_emulator/accept_matrix.py --only 'cd-bsw' --twice
    python tools/unit_emulator/accept_matrix.py --list

The emulator is the package mk4emu: pip install -r tools/unit_emulator/requirements.txt, or put
"uv run --with-requirements tools/unit_emulator/requirements.txt" before the command.

A case is an image, a place and changes of single fields (the options of unit_disc.py). `claim` is what a registry claim
that was read from the firmware by hand says about the case; the column "claim" compares it with the outcome. With a claim that
the disc is not accepted only "refused" and "unclear" agree; a reset, a crash or "no-disc" is left open there. The table
is a list of observations in the emulator, not a test: the exit code is 0 when every case ran (and, with --twice, came out
the same both times) and no READ command failed on a complete image, 1 otherwise, 77 when the emulator cannot run here.
A reset of the unit by the software is an outcome ("reset", see unit_disc.py), not a failed case.
"""

from __future__ import annotations

import argparse
import json
import re
import shlex
import sys
import time
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path
from typing import List, NamedTuple, Optional, Sequence, Tuple

REPO = Path(__file__).resolve().parents[2]
sys.path[:0] = [str(REPO), str(REPO / "evidence" / "checks")]

try:
    import unit_disc  # noqa: E402  (puts tools/unit_emulator on sys.path)
except ImportError as e:
    if __name__ != "__main__" or (e.name or "").split(".")[0] != "mk4emu":     # not installed, or a version without a name used here
        raise
    print(f"CANNOT RUN: {e}")
    sys.exit(77)
from carin.parser.iso import IsoImage  # noqa: E402
from mk4emu.unit import EmulatorError  # noqa: E402
from unit_firmware import work_dir  # noqa: E402
from unit_flash import POSITION  # noqa: E402

YES, CRASHED = unit_disc.run_disc.ACCEPTED, unit_disc.CRASHED
TURNED_AWAY = (unit_disc.run_disc.REFUSED, unit_disc.run_disc.UNCLEAR)
NO = "not accepted"            # a prediction only: the claims name error values, not the page that is shown
CD, DVD = "GBR_IR_13_14.img", "NAV_DB_21729.ISO"
CD_LIST1 = "BSW-REL 91.0 91.1 92.5"           # start of the first of the CD's two BSW-REL lines
BLOCK_IDS = (0, 1, 2, 0xFF, 0x101)            # sector number << 8 | length; block 0 is 1 or 2 units long on the discs
CD_LIST2 = "BSW-REL 96.0 96.1 96.2 97.0 98 10 11"


class Case(NamedTuple):
    name: str
    image: str
    changes: Tuple[Tuple[str, str], ...] = ()
    position: Tuple[float, float] = POSITION
    claim: str = ""                              # registry ID, and
    predicted: Optional[str] = None              # what it predicts, YES or NO

    def command(self, state: str = "", drawn: Optional[bool] = None, page: str = "") -> str:
        """The check that reproduces this case, from the root of the repository."""
        words = ["python", "evidence/checks/unit_disc.py", "dataset/" + self.image]
        if self.position != POSITION:
            words.append("--pos=%g,%g" % self.position)
        for kind, text in self.changes:
            words += [f"--{kind}", text]
        if state:
            words += ["--expect", state]
        if state in (YES, CRASHED):
            words += ["--expect-map", "yes" if drawn else "no"]
        elif state in (unit_disc.run_disc.UNCLEAR, unit_disc.run_disc.RESET):
            words += ["--expect-page", page]
        return shlex.join(words)


def _bib(old: str, new: str) -> Tuple[str, str]:
    return "replace", f"/BIBLIOGR:{old}={new}"


def _db_rel(number: int) -> Tuple[str, str]:
    return _bib("DB-REL  34", "DB-REL  %2d" % number)


def _superblock(offset: int, value: int) -> Tuple[str, str]:
    return "patch-file", f"@SUPERBLOCK:{offset:#x}={value:04x}"


def discs() -> List[Case]:
    """Every image at a city inside its coverage, as it is and with the other sub-revision in the superblock."""
    paris = (48.8566, 2.3522)
    places = [("GBR_IR_13_14.img", (51.5074, -0.1278)), ("GER_13_14.img", (52.52, 13.405)), ("SPA_POR_13_14.img", (40.4168, -3.7038)),
              ("BNL_13_14.img", (52.3702, 4.8952)), ("CE_13_14.img", (47.3769, 8.5417)), ("EE_13_14.img", (50.0755, 14.4378)),
              ("N_FR_13_14.img", paris), ("S_FR_13_14.img", (43.2965, 5.3698)), ("GRE_IT_13_14.img", (41.9028, 12.4964)),
              ("SCA_13_14.img", (59.3293, 18.0686)), ("MRE_13_14.img", paris), ("NAV_DB_21729.ISO", paris),
              ("NAV_DB_21730.ISO", (52.2297, 21.0122)), ("HIGH_2019_13092018_POI_20210715.iso", (55.7558, 37.6173))]
    return ([Case("disc-" + name.split(".")[0], name, position=place, claim="FW-0068", predicted=YES) for name, place in places]
            + [Case("subrev-" + name.split(".")[0], name, (_superblock(0x22, 9 if name.endswith(".img") else 8),), place)
               for name, place in places])


def other_cities() -> List[Case]:
    """Further cities, unchanged and with the other sub-revision. With discs() every disc has one where the software crashes
    with the other sub-revision and, except SCA_13_14.img, one where it does not."""
    east, high = "NAV_DB_21730.ISO", "HIGH_2019_13092018_POI_20210715.iso"
    places = [("dublin", "GBR_IR_13_14.img", (53.3498, -6.2603)), ("lisbon", "SPA_POR_13_14.img", (38.7223, -9.1393)),
              ("brussels", "BNL_13_14.img", (50.8503, 4.3517)), ("manchester", "GBR_IR_13_14.img", (53.4808, -2.2426)),
              ("frankfurt", "GER_13_14.img", (50.1109, 8.6821)), ("rotterdam", "BNL_13_14.img", (51.9244, 4.4777)),
              ("geneva", "CE_13_14.img", (46.2044, 6.1432)), ("warsaw-ee", "EE_13_14.img", (52.2297, 21.0122)),
              ("lille", "N_FR_13_14.img", (50.6292, 3.0573)), ("bordeaux", "S_FR_13_14.img", (44.8378, -0.5792)),
              ("athens", "GRE_IT_13_14.img", (37.9838, 23.7275)), ("oslo", "SCA_13_14.img", (59.9139, 10.7522)),
              ("london-mre", "MRE_13_14.img", (51.5074, -0.1278)), ("madrid-21729", "NAV_DB_21729.ISO", (40.4168, -3.7038)),
              ("budapest-21730", east, (47.4979, 19.0402)), ("warsaw-21735", high, (52.2297, 21.0122))]
    return ([Case("city-" + city, name, position=place, claim="FW-0068", predicted=YES) for city, name, place in places]
            + [Case("subrev-" + city, name, (_superblock(0x22, 9 if name.endswith(".img") else 8),), place) for city, name, place in places])


def second_place() -> List[Case]:
    """The decisive fields once more on another CD and another DVD, at another place."""
    bnl, east = ("BNL_13_14.img", (52.3702, 4.8952)), ("NAV_DB_21730.ISO", (52.2297, 21.0122))

    def case(name, at, *changes, claim="", predicted=None):
        return Case(name, at[0], changes, at[1], claim, predicted)

    out = []
    for short, at in (("bnl", bnl), ("21730", east)):
        out += [case(f"{short}-volid-NAV_DX", at, ("patch-file", "@PVD:0x2D=58"), claim="FW-0070", predicted=NO),
                case(f"{short}-rename-BIBLIOGR", at, ("rename", "/BIBLIOGR=XIBLIOGR"), claim="FW-0070", predicted=NO),
                case(f"{short}-CARINET-id-00000101", at, ("patch-file", "/CARINET:0=00000101"))]
    return out + [
        case("bnl-sb-unit-512", bnl, _superblock(0x2C, 512)), case("bnl-sb-unit-0", bnl, _superblock(0x2C, 0)),
        case("21730-sb-unit-2048", east, _superblock(0x2C, 2048)),
        case("21730-bsw-only-10", east, _bib("BSW-REL 10 11", "BSW-REL 10 10"), claim="FW-0068", predicted=NO),
        case("21730-rename-DB_1", east, ("rename", "/DB/DB_1=XB_1"))]


def volume_cases(short: str, image: str) -> List[Case]:
    def case(name, claim, predicted, *changes):
        return Case(f"{short}-{name}", image, changes, claim=claim, predicted=predicted)

    return [
        case("unpatched", "", None),
        case("volid-first-letter", "FW-0070", NO, ("patch-file", "@PVD:0x28=58")),
        case("volid-NAV_DX", "FW-0070", NO, ("patch-file", "@PVD:0x2D=58")),
        case("volid-NAV_DBX", "FW-0070", YES, ("patch-file", "@PVD:0x2E=58")),
        case("volid-lower-case", "FW-0070", NO, ("patch-file", "@PVD:0x28=6e61765f6462")),
        case("sysid", "", None, ("patch-file", "@PVD:0x08=" + "58" * 8)),
        case("pvd-bibliographic-name-unknown", "FW-0070", NO, ("patch-file", "@PVD:0x308=58")),
        case("pvd-bibliographic-name-is-COPYRIGH", "FW-0070", NO, ("patch-file", "@PVD:0x308=" + b"COPYRIGH".hex())),
        case("pvd-abstract-name-unknown", "", None, ("patch-file", "@PVD:0x2E3=58")),
        case("pvd-copyright-name-unknown", "", None, ("patch-file", "@PVD:0x2BE=58")),
        case("rename-BIBLIOGR", "FW-0070", NO, ("rename", "/BIBLIOGR=XIBLIOGR")),
        case("rename-ABSTRACT", "", None, ("rename", "/ABSTRACT=XBSTRACT")),
        case("rename-COPYRIGH", "", None, ("rename", "/COPYRIGH=XOPYRIGH")),
        case("rename-CARINET", "", None, ("rename", "/CARINET=XARINET")),
        case("rename-and-damage-CARINET", "", None, ("rename", "/CARINET=XARINET"), ("patch-file", "/CARINET:0=" + "00" * 512)),
        *[case(f"CARINET-id-{v:08x}", "", None, ("patch-file", f"/CARINET:0={v:08x}")) for v in BLOCK_IDS],
        *[case(f"sb-id-{v:08x}", "", None, ("patch-file", f"@SUPERBLOCK:0={v:08x}")) for v in BLOCK_IDS],
        case("CARINET-after-header", "", None, ("patch-file", "/CARINET:8=" + "00" * 2040)),
        case("CARINET-second-sector", "", None, ("patch-file", "/CARINET:2048=" + "00" * 2048)),
        case("bib-CD-ID-changed", "FW-0071", YES, _bib("CD-ID  2", "CD-ID  3")),
        case("bib-CD-ID-zero", "FW-0071", YES, _bib("CD-ID  21", "CD-ID  00")),
        case("bib-CD-ID-no-key", "", None, _bib("CD-ID", "XX-ID")),
        case("damage-ABSTRACT", "", None, ("patch-file", "/ABSTRACT:0=" + "00" * 512)),
        case("damage-COPYRIGH", "", None, ("patch-file", "/COPYRIGH:0=" + "00" * 512)),
        case("damage-CARINET-superblock", "", None, ("patch-file", "/CARINET:0=" + "00" * 512)),
        case("damage-CARINET-64k", "", None, ("patch-file", "/CARINET:0=" + "00" * 65536)),
        *[case(f"dbrel-{n}", "FW-0068", YES, _db_rel(n)) for n in (13, 14, 32, 33, 35, 99)],
        case("dbrel-no-key", "FW-0068", YES, _bib("DB-REL", "XX-REL")),
    ]


def cd_lists() -> List[Case]:
    """The CD has two BSW-REL lines; "no list" replaces both keys, "old list" keeps all values but 10 and 11."""
    def case(name, predicted, *changes):
        return Case("cd-bsw-" + name, CD, changes, claim="FW-0068", predicted=predicted)

    def tail(text):
        return _bib(CD_LIST2, CD_LIST2[:-len(text)] + text)

    no_list = (_bib(CD_LIST1, "XX" + CD_LIST1[2:]), _bib(CD_LIST2, "XX" + CD_LIST2[2:]))
    return [
        case("old-list", NO, tail("98 98 98")),
        case("only-10", NO, tail("98 10 98")),
        case("only-11", YES, tail("98 98 11")),
        case("only-11-first-line", YES, _bib(CD_LIST1, "BSW-REL 11.0 91.1 92.5"), tail("98 98 98")),
        case("no-lists", NO, *no_list),
        *[case(f"no-lists-dbrel-{n}", YES if 14 <= n < 33 else NO, *no_list, _db_rel(n)) for n in (13, 14, 32, 33, 35)],
        *[case(f"old-list-dbrel-{n}", YES if 14 <= n < 33 else NO, tail("98 98 98"), _db_rel(n)) for n in (13, 14, 22, 32, 33)],
        case("no-lists-no-dbrel", NO, *no_list, _bib("DB-REL", "XX-REL")),
    ]


def dvd_lists() -> List[Case]:
    def case(name, predicted, new, *more):
        return Case("dvd-bsw-" + name, DVD, (_bib("BSW-REL 10 11", new), *more), claim="FW-0068", predicted=predicted)

    return [
        case("only-10", NO, "BSW-REL 10 10"),
        case("only-11", YES, "BSW-REL 11 11"),
        case("11.5", YES, "BSW-REL 11.50"),
        case("12-13", NO, "BSW-REL 12 13"),
        case("0011", NO, "BSW-REL 00011"),
        case("110-111", NO, "BSW-REL 0 111"),
        case("no-list", NO, "XXX-REL 10 11"),
        *[case(f"12-13-dbrel-{n}", YES if 14 <= n < 33 else NO, "BSW-REL 12 13", _db_rel(n)) for n in (13, 14, 20, 32, 33, 35)],
    ]


def database() -> List[Case]:
    def case(name, image, *changes, claim="", predicted=None):
        return Case(name, image, changes, claim=claim, predicted=predicted)

    sb = _superblock
    return [
        *[case(f"cd-sb-subrev-{v}", CD, sb(0x22, v)) for v in (7, 9, 0x60)],
        *[case(f"dvd-sb-subrev-{v}", DVD, sb(0x22, v)) for v in (9, 8, 0)],
        *[case(f"cd-sb-unit-{v}", CD, sb(0x2C, v)) for v in (0, 512, 1024, 2047, 2049, 4096)],
        case("dvd-sb-unit-2048", DVD, sb(0x2C, 0x800)), case("dvd-sb-unit-0", DVD, sb(0x2C, 0)),
        case("cd-sb-subrev-9-unit-512", CD, sb(0x22, 9), sb(0x2C, 0x200)),
        case("dvd-sb-subrev-8-unit-2048", DVD, sb(0x22, 8), sb(0x2C, 0x800)),
        *[case(f"cd-sb-dbrel-{v}", CD, sb(0x1A, v)) for v in (13, 14, 15, 16, 17, 18, 19, 20, 21, 22, 23, 26, 27, 28, 29, 30, 32, 33, 35)],
        *[case(f"dvd-sb-dbrel-{v}", DVD, sb(0x1A, v)) for v in (33, 35)],
        case("cd-sb-wrong-type", CD, sb(4, 0x13)),
        case("cd-rename-carindb", CD, ("rename", "/carindb=xarindb")),
        case("dvd-rename-DB_0", DVD, ("rename", "/DB/DB_0=XB_0")), case("dvd-rename-DB_1", DVD, ("rename", "/DB/DB_1=XB_1")),
        case("dvd-rename-DB", DVD, ("rename", "/DB=XB")),
    ]


def all_cases() -> List[Case]:
    return discs() + other_cities() + volume_cases("cd", CD) + cd_lists() + volume_cases("dvd", DVD) + dvd_lists() + database() + second_place()


VERDICT = {True: "agrees", False: "DISAGREES", None: "open"}


def agrees(predicted: Optional[str], state: str) -> Optional[bool]:
    """Whether an outcome is what a claim predicts; None = no prediction, or an outcome that says nothing about it."""
    if predicted is None:
        return None
    if predicted == YES or state == YES:
        return predicted == state
    return True if state in TURNED_AWAY else None


def run_case(case: Case, fw, work: Path, dataset: Path, out: Path, times: int) -> dict:
    start = time.monotonic()
    row = {"case": case.name, "image": case.image, "changes": [f"--{k} {t}" for k, t in case.changes],
           "position": list(case.position), "claim": case.claim, "predicted": case.predicted, "repeatable": None}
    try:
        disc, patches = dataset / case.image, []
        if case.changes:
            image = IsoImage(str(disc))
            patches = unit_disc.compose(image, case.changes)
            image.close()
        results = [unit_disc.observe(fw, work, disc, case.position, patches, out / case.name / str(i)) for i in range(times)]
        row.update(results[0], damage=unit_disc.damage(results[0]))
        if times > 1:
            row["repeatable"] = len({r["fingerprint"] for r in results}) == 1
        row["agrees"] = agrees(case.predicted, row["disc_state"])
    except (OSError, ValueError, EmulatorError) as e:
        row.update(error=str(e), disc_state="error", map_drawn=None, page="-", reads=None, sectors_read=None, last_read="",
                   traps=0, trap_processes=[], reset_ms=None, agrees=None, damage="")
    row["command"] = case.command("" if "error" in row else row["disc_state"], row["map_drawn"], row["page"])
    row["host_s"] = round(time.monotonic() - start, 1)
    return row


def table(rows: Sequence[dict]) -> str:
    lines = ["| Case | Change | Outcome | Page | Map | Traps | Reads / sectors | Last read | Claim |", "|---|---|---|---|---|---|---|---|---|"]
    for r in rows:
        changes = "; ".join(c if len(c) < 90 else c[:60] + f"... ({len(c)} characters)" for c in r["changes"]) or "none"
        claim = f"{r['claim']} {VERDICT[r['agrees']]}" if r["claim"] and "error" not in r else ""
        mark = " (NOT REPEATABLE)" if r["repeatable"] is False else ""
        drawn = "-" if r["disc_state"] not in (YES, CRASHED) else ("yes" if r["map_drawn"] else "no")
        traps = f"{r['traps']} ({', '.join(r['trap_processes'])})" if r["traps"] else "0"
        lines.append(f"| {r['case']} | {changes.replace('|', '/')} | {r['disc_state']}{mark} | {r['page']} | {drawn} | {traps} | "
                     f"{r['reads']} / {r['sectors_read']}{' (' + r['damage'] + ')' if r['damage'] else ''} | {r['last_read'].split(';')[0]} | {claim} |")
    return "\n".join(lines)


def expression(text: str) -> "re.Pattern[str]":
    try:
        return re.compile(text)
    except re.error as e:
        raise argparse.ArgumentTypeError(f"{text!r} is not a regular expression: {e}") from None


def main(argv: Sequence[str]) -> int:
    ap = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    ap.add_argument("--dataset", type=Path, default=REPO / "dataset", help="directory with the images")
    ap.add_argument("--only", type=expression, metavar="REGEX", help="run the cases whose name matches")
    ap.add_argument("--jobs", type=int, default=4)
    ap.add_argument("--twice", action="store_true", help="run every case twice and compare the digests of results and logs")
    ap.add_argument("--list", action="store_true", help="print the commands of the cases and end")
    ap.add_argument("--iso", type=Path, help="the BMW V32 update CD (default: in --dataset)")
    ap.add_argument("--work", help="work directory (default: $OCUE_WORK, then build/unit_emulator)")
    ap.add_argument("--out", type=Path, help="pictures, logs and matrix.json (default: <work>/accept)")
    a = ap.parse_args(argv)
    cases = [c for c in all_cases() if not a.only or a.only.search(c.name)]
    if not cases:
        ap.error("no such case")
    if a.list:
        for c in cases:
            print(f"{c.name}: {c.command()}")
        return 0
    work = work_dir(a.work)
    out = a.out or work / "accept"
    try:
        fw = unit_disc.prepare(work, a.iso or a.dataset / unit_disc.ISO.name)
    except unit_disc.CannotRun as e:
        print(f"CANNOT RUN: {e}", file=sys.stderr)
        return unit_disc.CANNOT_RUN
    with ThreadPoolExecutor(max(1, a.jobs)) as pool:
        rows = list(pool.map(lambda c: run_case(c, fw, work, a.dataset, out, 2 if a.twice else 1), cases))
    print(table(rows))
    out.mkdir(parents=True, exist_ok=True)
    (out / "matrix.json").write_text(json.dumps(rows, indent=1) + "\n")
    for r in rows:
        if "error" in r:
            print(f"{r['case']}: error: {r['error']}", file=sys.stderr)
        elif r["damage"]:
            print(f"{r['case']}: damaged image: {r['damage']}", file=sys.stderr)
    bad = sum("error" in r or bool(r["damage"]) or r["repeatable"] is False for r in rows)
    against = [r["case"] for r in rows if r["agrees"] is False]
    trapped = [r["case"] for r in rows if r["traps"]]
    reset = [r["case"] for r in rows if r["reset_ms"] is not None]
    print(f"\n{len(rows)} cases, {bad} failed, not repeatable or on a damaged image; against their claim: {', '.join(against) or 'none'}; "
          f"with traps: {', '.join(trapped) or 'none'}; reset: {', '.join(reset) or 'none'}")
    return 1 if bad else 0


if __name__ == "__main__":
    raise SystemExit(main(sys.argv[1:]))
