#!/usr/bin/env python3
"""Evidence check: run one of the tools of tools/unit_emulator whose exit code proves a statement.

    python evidence/checks/unit_tool.py trace_disc.py dataset/GBR_IR_13_14.img --expect "map=12 07 08 09 00 0B 08 09 16 0A"
    python evidence/checks/unit_tool.py edit_roundtrip.py dataset/GBR_IR_13_14.img --strict --only place-name
    python evidence/checks/unit_tool.py drive_route.py dataset/GBR_IR_13_14.img --pos 51.3905,0.1050 \\
        --country "UNITED KINGDOM" --town DARTFORD --expect result=route

The first argument is the tool, the second the disc image, the rest goes to the tool as it is. The tools end
with 1 when something is missing; this script looks for it first, as unit_disc.py does, and tells "cannot run here" from
"does not hold". It needs what unit_disc.py needs, the package mk4emu (tools/unit_emulator/requirements.txt) among it. Checks
that run at the same time do not disturb each other: trace_disc.py, drive_route.py and poi_route.py write to a directory of their own, which is removed afterwards, and edit_roundtrip.py runs once at a time for an image.

Exit codes: 0 the tool ended with 0, 1 it ended with another code (printed), 2 usage, 3 trace_disc.py, drive_route.py or poi_route.py ended with
1, an error, which says nothing about the statement, 77 the check cannot run here (not Linux, mk4emu not installed, no compiler,
no update CD, no image). edit_roundtrip.py ends with 1 for an error and for a scenario that failed, so there 1 can mean either;
its output, which stands above the summary, tells which. A reset of the unit by the software is no error but an outcome in which the statement
does not hold: these three end with 12 then, which gives 1 here (drive_route.py and poi_route.py: 0 when "result=reset" is what
--expect asks for), and in edit_roundtrip.py the scenario fails. Without --expect (trace_disc.py, drive_route.py, poi_route.py) or --strict (edit_roundtrip.py)
the exit code of a tool proves little, so that option is required here.
A result is "run in the emulator", never "run on a unit".
"""

from __future__ import annotations

import subprocess
import sys
import tempfile
from pathlib import Path
from typing import Sequence

sys.path.insert(0, str(Path(__file__).resolve().parent))
try:
    from unit_disc import CANNOT_RUN, ERROR, FAILS, HOLDS, TOOL, USAGE, CannotRun, find_image, prepare, update_cd  # noqa: E402
except ImportError as e:
    if __name__ != "__main__" or (e.name or "").split(".")[0] != "mk4emu":     # not installed, or a version without a name used here
        raise
    print(f"CANNOT RUN: {e}")
    sys.exit(77)
from run_disc import RESET_CODE  # noqa: E402  (unit_disc has put tools/unit_emulator on sys.path)
from unit_firmware import locked, work_dir  # noqa: E402

PROOF = {"trace_disc.py": "--expect", "drive_route.py": "--expect", "poi_route.py": "--expect", "edit_roundtrip.py": "--strict"}


def run(tool: str, image: Path, options: Sequence[str], iso: Path, work: Path) -> int:
    command = [sys.executable, str(TOOL / tool), str(image), *options, "--iso", str(iso), "--work", str(work)]
    if tool == "edit_roundtrip.py":                      # its output directory depends on the image only
        with locked(work / "edit" / f"{image.stem}.lock"):
            return subprocess.run(command).returncode
    with tempfile.TemporaryDirectory(prefix="check-", dir=work) as out:
        return subprocess.run([*command, "--out", out]).returncode


def main(argv: Sequence[str]) -> int:
    if len(argv) < 2 or argv[0] not in PROOF or PROOF[argv[0]] not in argv:
        print("usage: unit_tool.py TOOL IMAGE OPTIONS; "
              + ", ".join(f"{tool} with {option}" for tool, option in PROOF.items()), file=sys.stderr)
        return USAGE
    work = work_dir(None)
    try:
        image = find_image(argv[1])
        if image is None:
            raise CannotRun("the tools need a disc image")
        iso = update_cd(None)
        prepare(work, iso)
    except CannotRun as e:
        print(f"CANNOT RUN: {e}")
        return CANNOT_RUN
    code = run(argv[0], image, argv[2:], iso, work)
    if code == 1 and argv[0] != "edit_roundtrip.py":
        print(f"ERROR {argv[0]} ended with an error, which says nothing about the statement")
        return ERROR
    print(f"SUMMARY {'PASS' if code == 0 else 'FAIL'}: {argv[0]} ended with {code}{', the software reset the unit' if code == RESET_CODE else ''} "
          "(run in the emulator)")
    return code if code in (HOLDS, USAGE) else FAILS


if __name__ == "__main__":
    sys.exit(main(sys.argv[1:]))
