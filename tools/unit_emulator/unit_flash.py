#!/usr/bin/env python3
"""Flash contents of an installed RoadRunner (RR) unit, BMWC01S, made from the update CD and nothing else.

    uv run --with-requirements tools/unit_emulator/requirements.txt \\
        python tools/unit_emulator/unit_flash.py [--lang en] [--pos 51.3905,0.1050] [--voices gb_f,d_f,gb_m]

Prints the path of the image. Images are cached in <work>/flash/; the name holds a digest of everything they depend on.

What comes from where:
- code, lowboot, voices: the update CD;
- cfg/*.tib: the *.tio files in tioarch.tar in the installed syntax; not byte-identical to the updater's files (its header
  says Version=v0, here v1). SwVersion in nav.tib is the version of the CD's sw_rel.tbl, 1000 for V32, as the updater writes it;
- compunit.tib, swl.tib and the empty marker files: written here (INVENTED below);
- config_def (settings) and nv_dp_rr (saved position): the firmware writes them itself. A first boot on a flash
  without them ends with a proper switch-off, and the two files are taken out of the flash it leaves behind. Then the
  language, the car and monitor type and the position are changed in them.
"""

from __future__ import annotations

import argparse
import hashlib
import io
import re
import sys
import tarfile
from pathlib import Path
from typing import Dict, List, Optional, Sequence, Tuple

sys.path.insert(0, str(Path(__file__).resolve().parents[2]))
sys.path.insert(0, str(Path(__file__).resolve().parent))

import flash_image as fi  # noqa: E402
import mk4emu_dep  # noqa: E402  (before mk4emu: says what to install when it is missing)
from tools.firmware.os9_modules import enumerate_modules  # noqa: E402
import mk4emu.unit  # noqa: E402
from mk4emu.unit import EmulatorError, Unit, emulator_path  # noqa: E402
from unit_firmware import ISO, Firmware, extract, locked, work_dir  # noqa: E402

CODE = ("navboot", "bsw2", "bsw_tools", "ssw_tools", "tioarch.tar", "gsw_tools")
NVR_DIRS = ("/compunit/NVR2/NVRDIR1/", "/compunit/NVR2/NVRDIR2/")
# language: (value of the setting CO_UI_LANGUAGE, default voices). The unit falls back to German when no voice of
# the menu language is installed. Four voices is the most: the driver looks at four files. The updater installs three.
LANGUAGES: Dict[str, Tuple[int, Tuple[str, ...]]] = {
    "de": (0, ("gb_f", "d_f", "gb_m")), "en": (1, ("gb_f", "d_f", "gb_m")), "fr": (2, ("f_f", "gb_f", "d_f")),
    "it": (3, ("i_f", "gb_f", "d_f")), "es": (4, ("e_f", "gb_f", "d_f")), "us": (6, ("usa_f", "gb_f", "d_f")),
    "nl": (7, ("nl_f", "gb_f", "d_f"))}
POSITION = (51.3905, 0.1050)
# CO_BOARDNET 10 = E83/E85. CO_BMBT_WIDESCREEN 0 = 4:3 board monitor, the type that the stand-in car (mk4emu: car.c,
# vehicle_sim.py) reports; it also fixes the knob direction in lists: right = down (README.md, "Knob direction").
CAR_SETTINGS = {"CO_BOARDNET": 10, "CO_BMBT_WIDESCREEN": 0}

# INVENTED: a real unit has this file from the factory. HWid 0101 and the names are those of the software's directory
# on the CD (V_2/RR/0101/BMWC01S); a real file has more keys (serial number, production date, video clocks).
COMPUNIT_TIB = b"TIB_v1\nVersion=v1\n[CompUnit]\nHWid=0101\nComputerType=RR\nApplId=BMWC01S\n"


def tio_to_tib(tio: bytes) -> bytes:
    """Update format to installed format: another header, and `key~value` (weak default) becomes `key=value`."""
    lines = tio.replace(b"TIO_v1", b"TIB_v1", 1).split(b"\n")
    return b"\n".join(re.sub(rb"^([^=~]*)~", rb"\1=", line) for line in lines)


def set_version(nav_tib: bytes, version: str) -> bytes:
    """nav.tib with the software version: tioarch.tar has 0000 there, which the updater replaces."""
    new, count = re.subn(rb"(?m)^(SwVersion=)\w+", rb"\g<1>" + version.encode("ascii"), nav_tib)
    if count != 1:
        raise ValueError("nav.tib has no line SwVersion")
    return new


def swl_tib(voices: Sequence[str]) -> bytes:
    """Which voices are installed. INVENTED: the updater writes such a file, this one is composed by hand."""
    text = "TIB_v1\nVersion=v1\n[SWLSpokenText]\n"
    for word in ("Need", "Req"):
        text += f"{word}SpokenTextFileCount={len(voices)}\n"
        text += "".join(f"{word}SpokenTextFile{i}={v}.csf\n" for i, v in enumerate(voices, 1))
    return (text + "[SWVersion]\nSWVersionPrevious=\n").encode("ascii")


def installed_voice(voice_list: bytes, name: str, csf: bytes) -> bytes:
    """A voice as it lies in the flash: its 48-byte record of voice.lst (records start at 42), then the .csf file."""
    for o in range(42, len(voice_list) - 47, 48):
        if voice_list[o + 1:o + 14].split(b"\0")[0] == name.encode() + b".csf":
            return voice_list[o:o + 48] + csf
    raise ValueError(f"no voice {name} in voice.lst")


def base_tree(fw: Firmware) -> fi.Dir:
    """Everything except voices and the files the firmware writes."""
    root = fi.Dir()
    for name in CODE:
        fi.put(root, "/compunit/nav/code/" + name, fw.read("app_sw/" + name))
    fi.put(root, "/compunit/boot/code/lowboot", fw.read("lowboot"))
    with tarfile.open(fileobj=io.BytesIO(fw.read("app_sw/tioarch.tar"))) as tar:
        for member in sorted(tar.getmembers(), key=lambda m: m.name):
            if member.isfile() and member.name.endswith(".tio"):
                stem = member.name.rsplit("/", 1)[-1][:-4]
                if stem == "nav" or stem.startswith("nav_"):
                    tib = tio_to_tib(tar.extractfile(member).read())
                    fi.put(root, f"/compunit/cfg/{stem}.tib", set_version(tib, fw.version) if stem == "nav" else tib)
    fi.put(root, "/compunit/cfg/tibvalid", b"")          # without this marker the .tib files are ignored
    fi.put(root, "/compunit/data/compunit.tib", COMPUNIT_TIB)
    for path in ("/compunit/data/spokentext", "/compunit/nav/data", "/compunit/swl/data", *NVR_DIRS):
        fi.put(root, path, None)
    for marker in ("STATE_X", "STATE_Y"):                # both copies of the settings directory are complete
        fi.put(root, "/compunit/NVR2/" + marker, b"")
    return root


def settings_table(fw: Firmware) -> List[fi.Setting]:
    navboot = fw.read("app_sw/navboot")
    for module in enumerate_modules(navboot):
        if module.name == "config_tool":
            return fi.read_settings_table(navboot[module.offset:module.offset + module.size])
    raise ValueError("navboot has no module config_tool")


def first_boot(fw: Firmware, work: Path) -> Dict[str, bytes]:
    """config_def and nv_dp_rr as the firmware writes them when it is switched off for the first time. No disc."""
    folder = work / f"first-boot-{_digest(fw)}"
    names = ("config_def", "nv_dp_rr")
    if not all((folder / n).exists() for n in names):
        folder.mkdir(parents=True, exist_ok=True)
        before, after = folder / "before.img", folder / "after.img"
        before.write_bytes(fi.build_image(base_tree(fw)))
        with Unit(fw, before, extra=("--nand-save", str(after)), log_dir=folder) as unit:
            unit.run(20000)
            unit.command("P 0")                          # ignition off, 13 s later the power line, then the unit saves
            while unit.state == "running" and unit.ms < 300000:
                unit.run(1000)
            state = unit.state
        if state != "switched-off":
            raise EmulatorError("first boot: the firmware did not switch itself off")
        files = fi.Volume(after.read_bytes()).files()
        for n in names:
            content = files.get(NVR_DIRS[0] + n)
            if not content:
                raise EmulatorError(f"first boot: the firmware saved no {n}")
            _write(folder / n, content)
        before.unlink()
        after.unlink()
    return {n: (folder / n).read_bytes() for n in names}


def _write(path: Path, content: bytes) -> None:
    """Whole file or nothing, so that an interrupted run leaves no half file in the cache."""
    part = path.with_name(path.name + ".part")
    part.write_bytes(content)
    part.replace(path)


def _digest(fw: Firmware, *more: object) -> str:
    h = hashlib.sha256(repr((fw.sha256, more)).encode())
    here = Path(__file__).resolve().parent
    for path in (here / "unit_flash.py", here / "flash_image.py", Path(mk4emu.unit.__file__), emulator_path()):
        h.update(hashlib.sha256(path.read_bytes()).digest())
    return h.hexdigest()[:16]


def make_flash(fw: Firmware, work: Path, language: str = "en", position: Optional[Tuple[float, float]] = POSITION,
               voices: Optional[Sequence[str]] = None, settings: Optional[Dict[str, int]] = None) -> Path:
    """Path of the flash image, built when it is not in the cache. position=None keeps the factory position."""
    if language not in LANGUAGES:
        raise ValueError(f"language must be one of {', '.join(LANGUAGES)}")
    number, default_voices = LANGUAGES[language]
    names = tuple(default_voices if voices is None else voices)
    if len(names) > 4:
        raise ValueError("at most four voices")
    changes = {"CO_UI_LANGUAGE": number, **CAR_SETTINGS, **(settings or {})}
    mk4emu_dep.build(work)                               # the digest in the name covers the binary
    cache = work / "flash"
    target = cache / f"{language}-{_digest(fw, changes, position, names)}.img"
    if not target.exists():
        with locked(work):
            if not target.exists():
                _build(fw, cache, target, names, changes, position)
    return target


def silent_flash(fw: Firmware, work: Path, position: Tuple[float, float]) -> Path:
    """A flash image without voices: no announcements, and menus in German."""
    return make_flash(fw, work, position=position, voices=())


def _build(fw: Firmware, cache: Path, target: Path, names: Sequence[str], changes: Dict[str, int],
           position: Optional[Tuple[float, float]]) -> None:
    cache.mkdir(parents=True, exist_ok=True)
    saved = first_boot(fw, cache)
    root = base_tree(fw)
    voice_list = (fw.voices / "voice.lst").read_bytes()
    for v in names:
        if not (fw.voices / f"{v}.csf").exists():
            raise ValueError(f"no voice {v} on the update CD")
        fi.put(root, "/compunit/data/spokentext/" + v, installed_voice(voice_list, v, (fw.voices / f"{v}.csf").read_bytes()))
    fi.put(root, "/compunit/swl/data/swl.tib", swl_tib(names))
    config = fi.change_config(saved["config_def"], settings_table(fw), changes)
    place = saved["nv_dp_rr"] if position is None else fi.change_position(*position, saved=saved["nv_dp_rr"])
    for folder in NVR_DIRS:
        fi.put(root, folder + "config_def", config)
        fi.put(root, folder + "nv_dp_rr", place)
    _write(target, fi.build_image(root))


def parse_position(text: str) -> Tuple[float, float]:
    """"LAT,LON" in degrees; for argparse."""
    lat, lon = (float(x) for x in text.split(","))
    if not (-85 <= lat <= 85 and -180 <= lon <= 180):
        raise ValueError("position outside the world")
    return lat, lon


def join_position(argv: Sequence[str]) -> List[str]:
    """`--pos -33.5,-70.2` as `--pos=-33.5,-70.2`: argparse takes a value that starts with "-" for an option."""
    out: List[str] = []
    for a in argv:
        if out and out[-1] == "--pos":
            out[-1] += "=" + a
        else:
            out.append(a)
    return out


def main(argv: List[str]) -> int:
    ap = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    ap.add_argument("--iso", type=Path, default=ISO)
    ap.add_argument("--work", help="work directory (default: $OCUE_WORK, then build/unit_emulator)")
    ap.add_argument("--lang", choices=LANGUAGES, default="en")
    ap.add_argument("--pos", type=parse_position, default=POSITION, metavar="LAT,LON")
    ap.add_argument("--voices", help="comma list of names from voices/, at most four")
    a = ap.parse_args(join_position(argv))
    work = work_dir(a.work)
    try:
        print(make_flash(extract(work, a.iso), work, a.lang, a.pos, a.voices.split(",") if a.voices else None))
    except (OSError, ValueError, EmulatorError) as e:
        print(f"error: {e}", file=sys.stderr)
        return 1
    return 0


if __name__ == "__main__":
    raise SystemExit(main(sys.argv[1:]))
