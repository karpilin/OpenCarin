#!/usr/bin/env python3
"""Take the RoadRunner (RR) unit's software, BMWC01S V32, out of the BMW update CD.

    uv run python tools/unit_emulator/unit_firmware.py [--iso "dataset/NAV_SW(v32).iso"] [--work DIR]

Writes <work>/firmware/BMWC01S/ (the directory V_2/RR/0101/BMWC01S of the disc) and <work>/firmware/voices/ (the
voice directory that lng_rel.tbl names for this software). <work> is --work, else the environment variable
OCUE_WORK, else build/unit_emulator in the repository, which git ignores. Nothing in it may be published.
"""

from __future__ import annotations

import argparse
import contextlib
import hashlib
import json
import os
import sys
from pathlib import Path
from typing import Dict, Iterator, List, Optional

try:
    import fcntl
except ImportError:             # Windows: extraction works there, without protection against a second process
    fcntl = None

REPO = Path(__file__).resolve().parents[2]
sys.path.insert(0, str(REPO))

from carin.parser.iso import IsoFile, IsoImage  # noqa: E402

ISO = REPO / "dataset" / "NAV_SW(v32).iso"
ISO_SHA256 = "d93f10c10282612134101fe2d99d8da8dd1c7a374c03764f07caba6377065a07"
UNIT_DIR = "/V_2/RR/0101/BMWC01S/"
VOICE_ROOT = "/V_2/"
REFERENCE = REPO / "firmware_extracted" / "V_2_RR_0101_BMWC01S_app_sw_bsw2"
CHUNK = 1 << 22


class Firmware:
    """The extracted files. `unit` = directory BMWC01S, `voices` = voice directory, `sha256` = digest of all files."""

    def __init__(self, root: Path):
        self.root = root
        self.unit = root / "BMWC01S"
        self.voices = root / "voices"
        self.files: Dict[str, str] = json.loads((root / "manifest.json").read_text())
        self.sha256 = hashlib.sha256(json.dumps(self.files, sort_keys=True).encode()).hexdigest()

    def read(self, name: str) -> bytes:
        return (self.unit / name).read_bytes()

    @property
    def version(self) -> str:
        """Software version from sw_rel.tbl, "1000" for V32."""
        return self.read("sw_rel.tbl")[:4].decode("ascii")


def work_dir(option: Optional[str] = None) -> Path:
    return Path(option or os.environ.get("OCUE_WORK") or REPO / "build" / "unit_emulator").resolve()


@contextlib.contextmanager
def locked(work: Path) -> Iterator[None]:
    """One process at a time fills the caches of a work directory; a second one waits. Not to be nested."""
    work.mkdir(parents=True, exist_ok=True)
    with open(work / "lock", "a") as f:
        if fcntl:
            fcntl.flock(f, fcntl.LOCK_EX)        # released when the file is closed, also by a crash
        yield


def voice_path(sw_rel: bytes, lng_rel: bytes) -> str:
    """Voice directory of this software. lng_rel.tbl: 88-byte records of software version, voice version, path."""
    version = sw_rel[:4]
    for o in range(0, len(lng_rel) - 87, 88):
        if lng_rel[o:o + 4] == version:
            return VOICE_ROOT + lng_rel[o + 8:o + 88].split(b"\0")[0].decode("ascii").strip()
    raise ValueError("lng_rel.tbl names no voices for software " + version.decode("latin1"))


def _copy(image: IsoImage, entry: IsoFile, target: Path) -> str:
    target.parent.mkdir(parents=True, exist_ok=True)
    digest = hashlib.sha256()
    with open(target, "wb") as out:
        for o in range(0, entry.size, CHUNK):
            part = image.read(entry, o, CHUNK)
            if len(part) != min(CHUNK, entry.size - o):
                raise ValueError(f"the update CD image ends inside {entry.path}: it is incomplete")
            digest.update(part)
            out.write(part)
    return digest.hexdigest()


def extract(work: Path, iso: Path = ISO) -> Firmware:
    """Extract unless a complete earlier extraction is there (manifest.json is written last)."""
    root = work / "firmware"
    if not (root / "manifest.json").exists():
        with locked(work):
            if not (root / "manifest.json").exists():
                _extract(root, iso)
    return Firmware(root)


def _extract(root: Path, iso: Path) -> None:
    if not iso.exists():
        raise FileNotFoundError(f"{iso}: the BMW V32 update CD is needed once (--iso FILE)")
    digest = hashlib.sha256()
    with open(iso, "rb") as f:
        for part in iter(lambda: f.read(CHUNK), b""):
            digest.update(part)
    if digest.hexdigest() != ISO_SHA256:
        print(f"WARNING: {iso.name} has sha256 {digest.hexdigest()},\n         expected {ISO_SHA256}."
              " This is not the image the tool was tested with; continuing.", file=sys.stderr)
    image = IsoImage(str(iso))
    try:
        def small(name: str) -> bytes:
            entry = image.files[UNIT_DIR + name]
            return image.read(entry, 0, entry.size)

        voices = voice_path(small("sw_rel.tbl"), small("lng_rel.tbl"))
        files = {}
        for path, entry in sorted(image.files.items()):
            for prefix, folder in ((UNIT_DIR, "BMWC01S/"), (voices, "voices/")):
                if path.startswith(prefix):
                    name = folder + path[len(prefix):]
                    files[name] = _copy(image, entry, root / name)
        if "voices/voice.lst" not in files:
            raise ValueError(f"{iso}: no voices in {voices}: the image is incomplete")
    except KeyError as e:
        raise ValueError(f"{iso}: no {e} on this disc") from None
    finally:
        image.close()
    if REFERENCE.exists() and hashlib.sha256(REFERENCE.read_bytes()).hexdigest() != files["BMWC01S/app_sw/bsw2"]:
        raise ValueError(f"app_sw/bsw2 differs from {REFERENCE.name}: not the V32 software")
    part = root / "manifest.part"
    part.write_text(json.dumps(files, indent=1, sort_keys=True) + "\n")
    part.replace(root / "manifest.json")


def main(argv: List[str]) -> int:
    ap = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    ap.add_argument("--iso", type=Path, default=ISO)
    ap.add_argument("--work", help="work directory (default: $OCUE_WORK, then build/unit_emulator)")
    a = ap.parse_args(argv)
    try:
        fw = extract(work_dir(a.work), a.iso)
    except (OSError, ValueError) as e:
        print(f"error: {e}", file=sys.stderr)
        return 1
    print(f"software {fw.version}, {len(fw.files)} files in {fw.root}")
    return 0


if __name__ == "__main__":
    raise SystemExit(main(sys.argv[1:]))
