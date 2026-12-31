"""The package mk4emu, the emulator itself: finds it, checks its version, builds its binary.

mk4emu is a project of its own (https://github.com/karpilin/mk4emu). requirements.txt beside this file names the commit that
is used here. Import this module before anything of mk4emu: where the package is missing the ImportError says what to install.

Importing it also changes Unit.main_menu of the package, see _main_menu_or_default.

The package holds the C sources; build() makes the binary from a copy of them in the work directory, never in the installed
package, which can be a cache that other programs share.
"""

from __future__ import annotations

import hashlib
import os
import shutil
import subprocess
import sys
from pathlib import Path
from typing import List

sys.path.insert(0, str(Path(__file__).resolve().parent))

from unit_firmware import locked  # noqa: E402

VERSION = "0.1.0"                # of the commit in requirements.txt: the stored results were measured with it
REQUIREMENTS = "tools/unit_emulator/requirements.txt"
INSTALL = (f"pip install -r {REQUIREMENTS}, or start the command with: "
           f"uv run --with-requirements {REQUIREMENTS} python (in the root of the repository; needs git and network access)")
GIVEN = ("MK4EMU_BIN", "OCUE_EMU")       # variables that name a finished binary, in the order in which mk4emu reads them

try:
    from mk4emu import SOURCES, __version__
except ImportError:
    raise ImportError(f"the emulator, the Python package mk4emu, is not installed: {INSTALL}", name="mk4emu") from None

if __version__ != VERSION:
    print(f"WARNING: mk4emu {__version__} is installed, but {VERSION} is the version used here, with which the stored results were "
          f"measured. To install it: {INSTALL}", file=sys.stderr)

from mk4emu.unit import COMPUTER, GPS_NAVIGATION, MONITOR_OFF, SETTINGS, EmulatorError, Unit  # noqa: E402

_main_menu = Unit.main_menu
ALWAYS = [COMPUTER, GPS_NAVIGATION, MONITOR_OFF, SETTINGS]       # the main menu of a unit without --car, in the order of the knob


def _main_menu_or_default(self: Unit, grey: bool = True) -> List[int]:
    """Unit.main_menu, but ALWAYS when the memory of the software has no list of the entries, or one that lacks an entry of ALWAYS.
    A disc can crash the software before the list is complete. open_main(), and what calls it, must then go on: the tools here
    tell from the page and the traps what the disc did, and an error in place of that would say nothing about the disc."""
    try:
        entries = _main_menu(self, grey)
    except EmulatorError:
        return list(ALWAYS)
    return entries if set(ALWAYS) <= set(entries) else list(ALWAYS)


Unit.main_menu = _main_menu_or_default


def _sources() -> List[Path]:
    return sorted(p for pattern in ("*.c", "*.h", "Makefile") for p in Path(SOURCES).glob(pattern))


def build(work: Path) -> Path:
    """The binary, made in <work>/mk4emu-<version>-<digest of the sources>/ unless it is there; also sets $MK4EMU_BIN, where
    mk4emu.unit and child processes look for it. A binary named by $MK4EMU_BIN or $OCUE_EMU is taken as it is. EmulatorError
    when there is none. Takes the lock of the work directory: not to be called by a process that holds it."""
    for name in GIVEN:
        if os.environ.get(name):
            given = Path(os.environ[name])
            if not given.is_file():
                raise EmulatorError(f"{name}={given}: no such file")
            return given
    digest = hashlib.sha256()
    for path in _sources():
        data = path.read_bytes()
        digest.update(b"%s %d\n" % (path.name.encode(), len(data)) + data)
    folder = work / f"mk4emu-{__version__}-{digest.hexdigest()[:12]}"
    binary = folder / "mk4emu"
    if not binary.is_file():
        try:
            with locked(work):
                if not binary.is_file():         # else another process made it while this one waited
                    _build(folder)
        except OSError as e:
            raise EmulatorError(f"the work directory {work} cannot be written, or make cannot be started: {e}") from None
    os.environ[GIVEN[0]] = str(binary)
    return binary


def _build(folder: Path) -> None:
    """The whole directory or nothing: it gets its name when the binary is complete. The name before that is always the same,
    because the binary holds it (debug information) and the names of cached files depend on the bytes of the binary."""
    part = folder.with_name(folder.name + ".part")
    for old in (part, folder):
        if old.exists():
            shutil.rmtree(old)
    part.mkdir()
    for path in _sources():
        shutil.copyfile(path, part / path.name)
    try:
        subprocess.run(["make", "-C", str(part), "mk4emu"], check=True, stdout=subprocess.PIPE, stderr=subprocess.STDOUT, text=True)
    except subprocess.CalledProcessError as e:
        tail = " | ".join(e.output.strip()[-500:].splitlines())      # one line: a runner may show only the last one
        raise EmulatorError(f"make failed for mk4emu (a C compiler is needed): {tail}") from None
    except FileNotFoundError as e:
        raise EmulatorError(f"mk4emu cannot be built (make and a C compiler are needed): {e}") from None
    part.rename(folder)
