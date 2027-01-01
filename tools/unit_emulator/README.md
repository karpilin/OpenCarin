# Unit emulator (RoadRunner, BMWC01S, V32 software)

Runs the unmodified software of the RoadRunner (RR) unit, BMWC01S (the BMW "Mk4" navigation computer), from `lowboot` to
the map on the screen, a route and its guidance, with a disc image in the drive. It answers "what does the V32 software do with this
disc?": whether it accepts it, which blocks it reads, what it draws, also of an edited database, and where it guides the car.

It is **not** a unit. The hardware model was inferred from the drivers in the firmware, several values are invented (list
below), and nothing here was compared with real hardware. A result from this tool is "run in the emulator", never "run on
a unit". It differs from `examples/07_firmware_emulator`, which executes single functions of single modules in Unicorn.

This tool adds no firmware to the repository. (`firmware_extracted/` already holds single files of it; the extraction compares
`bsw2` with the copy there.) You need the BMW V32 update CD as `dataset/NAV_SW(v32).iso` (sha256
`d93f10c1...5a07`) and a map disc image. All products go to `build/unit_emulator/`, which git ignores: they contain
firmware, do not publish them. **Never write a flash image from this tool to a real unit**: it has no second boot stage.

The emulator itself is [mk4emu](https://github.com/karpilin/mk4emu), a project of its own that is not part of this repository. It is fetched as a Python package at the
commit named in `requirements.txt`, v0.1.0, and compiled on the machine that runs it. In this directory are OpenCarin's own tools on top of it. The reference of the emulator is
its `NOTES.md` at that commit. `flash_image.py` was ported from the mk4-nav-re workspace of karpilin and contributed by its author under this repository's licence.

**Stored numbers.** With v0.1.0, 107 commands of the tools and the 224 cases of `accept_matrix.py` gave the results stored here. The numbers that were not measured again come from the
version just before it, whose sources of the processor, the drive, the flash, the sensors and the picture are the same. "An earlier version" below is an older one that can give other results.

**Another commit of mk4emu:** change it in `requirements.txt`, and `VERSION` in `mk4emu_dep.py` with it. The numbers in this file, `KNOWN_MAPS` in `edit_roundtrip.py`, the digests in
`unit_disc.py` and the claims FW-0073 to FW-0116 must then be measured again (`evidence run --only FW`, `accept_matrix.py --twice`, the commands below).
`evidence` is the runner of the claims; how to build it is in [`evidence/README.md`](../../evidence/README.md), section Runner. That needs cargo, which the image of `Dockerfile` does not have. Another installed version gives a warning.

## Requirements

- Linux on a little-endian host, GCC or Clang, make, Python >= 3.9. About 75 MB for the caches, 35 MB more for every further position or language.
- The package mk4emu, installed with `pip install -r tools/unit_emulator/requirements.txt` or by `uv run --with-requirements`. That needs git, network access and read access to its
  repository. The tools need nothing else outside the standard library.
  All of them but `unit_firmware.py` need the package, also for `--help` and also where they run no emulator (`image_patch.py`).
- `uv run --with-requirements` keeps a copy of its own in the cache of uv and fetches it at the first run, also where pip has installed the package. In a new container that is every time, unless
  the cache directory of uv is mounted.
- Windows and macOS: Docker. The image of `Dockerfile` has the compiler, uv and mk4emu, the repository is mounted. Build it again when `requirements.txt` changes. In PowerShell:

```
docker build -t opencarin-unit tools/unit_emulator
docker run --rm -it -v "${PWD}:/repo" opencarin-unit bash
```

`python` below is `python` in that container or in an environment with the package, elsewhere
`uv run --with-requirements tools/unit_emulator/requirements.txt python`.

## Commands

```
python tools/unit_emulator/unit_firmware.py       # takes the unit's software out of the update CD
python tools/unit_emulator/unit_flash.py          # builds the flash image; runs the first boot
python tools/unit_emulator/run_disc.py dataset/GBR_IR_13_14.img --pos 51.3905,0.1050
```

The first two are not needed: the tools below do the extraction and the flash themselves when they are missing. The first tool that needs the emulator compiles it, from a copy of the sources in
`<work>/mk4emu-<version>-<digest of the sources>/`; nothing is written into the installed package.

| Tool | What it does |
|---|---|
| `run_disc.py` | boots on a disc image, opens the map, says whether the disc is accepted and what was read |
| `trace_disc.py` | which database blocks the drive delivered, and which of them the software asked for |
| `image_patch.py` | makes a disc patch from edits of the database, and reads a patched disc back with the project's parser; runs no emulator |
| `edit_roundtrip.py` | edits the database with the project's code and compares the maps drawn with and without the edit |
| `evidence/checks/unit_disc.py` | check for the evidence registry: one image, changes of single fields, expectations, exit code |
| `evidence/checks/unit_tool.py` | check for the evidence registry: runs `trace_disc.py` or `drive_route.py` (with `--expect`) or `edit_roundtrip.py` (with `--strict`); exit code 3 when one of the first two ended with an error, 1 when the software reset the unit in them (0 for `drive_route.py` with `--expect result=reset`), 77 when it cannot run here |
| `evidence/checks/osm_disc.py` | check for the evidence registry: builds a small disc from made-up roads, or with `--map` from a made-up map with everything (`evidence/checks/invented_map.py`), and runs `unit_disc.py`, `trace_disc.py` or `drive_route.py` with it, or compares the maps of several such discs (`drawn`, `ground`, `symbols`, `colours`) |
| `accept_matrix.py` | runs 224 cases through `unit_disc.py` and prints a table |
| `drive_route.py` | enters a destination, starts guidance, drives the car along a track |
| `poi_route.py` | the same with a point of interest: lists the categories and entries that the menus offer, chooses one, starts guidance to it |
| `live.py`, `live.sh` | the unit in the browser; `live.sh` is the same in Docker, also from Git Bash |
| `mk4emu_dep.py` | finds the package mk4emu, checks its version, builds the binary. A script imports it before anything of mk4emu |
| `mk4emu.unit`, `mk4emu.nav`, `mk4emu.csf` | libraries in the package: class `Unit` (knob, keys, time, pictures, disc reads, memory, breakpoints, bus, power), class `Navigator` (destination, guidance, driving), voice files |

Options of every tool that runs the unit: `--iso` (update CD) and `--work` (work directory). For a read-only source tree set `OCUE_WORK` (work
directory) and, for `uv run`, `UV_PROJECT_ENVIRONMENT` (a directory for the environment that uv makes, else `.venv` in the source tree). `MK4EMU_BIN`, or its older name `OCUE_EMU`, names a finished binary, which is then taken as it is. Several processes may share a work directory: whoever comes first
builds the binary and fills the caches under a lock (`<work>/lock`), the others wait. An incomplete image of the update CD is an error and is not cached. Two runs
at the same time need different `--out` directories if they have the same disc and options. The default directory is named after the options
(`drive_route.py`: with a digest of them), so a later run with the same ones replaces the files of the earlier. `edit_roundtrip.py` has no
`--out` and names its directory after the image file only: use different `--work` directories.

Exit codes of `run_disc.py`, `trace_disc.py`, `drive_route.py` and `poi_route.py`: 0 done, 1 error, 2 usage, 3 the unit says that there is no disc, 4 it refuses the disc, 6
neither refused nor accepted, 12 the software reset the unit, which ends the run (`reset_ms` in the result file; `trace_disc.py` then writes no tables). Their other codes, and those of the other tools, are in the sections below.

Other files:

| File | What |
|---|---|
| `disc.py`, `disc_blocks.py` | sector to file mapping, label lines, `reads.csv`; sector to block, type, layer and area |
| `unit_firmware.py`, `unit_flash.py`, `flash_image.py` | extraction; contents of the flash; its format, settings and position |
| `requirements.txt`, `Dockerfile` | the commit of mk4emu; the container |

In this file "GB CD" is `GBR_IR_13_14.img` (CD-ID 21462, 2013/14), "DVD 21729" is `NAV_DB_21729.ISO`, "DVD 21730" `NAV_DB_21730.ISO` and
"DVD 21735" `HIGH_2019_13092018_POI_20210715.iso`. Other five-digit numbers are CD-IDs too, see the table under "Names entered" (section "Trips") and
`docs/carindb/09-known-discs.md`. Where no place is named the car stands at
51.3905,0.1050 (St Mary Cray, Kent), the default of `--pos` except in `drive_route.py`. Picture digests are the first 12 digits of the SHA-256 of
the pixels, not of the PNG file.

## run_disc.py

```
python tools/unit_emulator/run_disc.py dataset/GBR_IR_13_14.img [--pos LAT,LON] [--lang de] [--patch FILE]
python tools/unit_emulator/run_disc.py none       # empty drive
```

Writes `menu.png`, `navigation.png` (the page after "GPS navigation"), `map.png` (only for an accepted disc), `reads.csv`,
`result.json` and `log/` (console, `atapi.log`), by default into `<work>/runs/<image name>`; a position, language or patch file that is
not the default is added to that name. Files of an earlier run in the same directory are removed first. `result.json` holds no
host time and no path, so two equal runs give equal files, also with binaries from different build directories.

An image that is shorter than its volume descriptor says gives a note and `missing_sectors` in `result.json`. READ commands that failed are
counted as `read_errors` and named in the summary line, and so are processor exceptions of the software (`traps`). `reset_ms` is the time of a reset, else null.

`reads.csv` has one line per READ command that delivered data (failed ones are only in `log/atapi.log`, with their sense code): `ms` (emulated), `lba`, `count` (2048-byte sectors), `file` and `offset` (sectors)
of the first sector, and `files` = everything the read covers, `path+offset:count`. The firmware reads 64 sectors at a
64-aligned address after the first read, so **a file in the list was transferred, not necessarily wanted**.

### What "accepted" means

After "GPS navigation" the software shows the list "Destination input" or, instead of it, a message page. Two of the
messages are recorded once per flash image in control runs of the same software: with an empty drive ("No CD/DVD in navigation computer. Please insert CD/DVD.") and with a blank
image of 300 zero sectors ("Incorrect CD/DVD in navigation computer. Please insert appropriate CD/DVD"). The scripts compare
digests of the picture, no text is read off it; the wording was read by eye. There are other pages: with the update CD
itself as the disc it says "CD-ROM in navigation computer. Loading software" and resets the unit 18.1 s after power-on, which ends as `reset`, exit code 12
(let go on, it does the same again after every reset, at 36.2 and 54.4 s).

| `disc_state` | Condition | Exit code |
|---|---|---|
| `no-disc` | the page equals the empty-drive control | 3 |
| `refused` | the page equals the blank-image control | 4 |
| `accepted` | the page equals neither, **and** the loader state is 3 (loaded), **and** at least one sector of `/carindb` or `/DB/DB_0`, `/DB/DB_1` was read | 0, or 5 when the map is empty |
| `reset` | the software reset the unit; the run ends there, without the pages that would have followed | 12 |
| `unclear` | anything else; look at `navigation.png` | 6 |

`map_drawn`: the most frequent colour covers less than 85 % of the map pane (225 x 210 pixels). Measured: 50 % (GB CD, Kent),
48 % (DVD 21729, Kent), 95 % (German CD at the same place: accepted, grey map). Open sea would count as "not drawn".
"Accepted" says nothing about routes, names or areas that were not looked at.

**This test is loose.** On changed discs it also calls these `accepted`: the page "Please wait a moment ...", a black screen, a software that hangs with
the BMW logo on the screen (exit code 5), and runs in which processes of the software crashed behind a normal picture (then the summary line says
`PROCESSOR EXCEPTIONS`, and `log/console.txt` has `Trap #`). `trace_disc.py` and `drive_route.py` use the same test. `unit_disc.py` is strict, see "Which discs are accepted".

## Block trace: trace_disc.py

After the first read the drive is always asked for 64 sectors, so most of what `reads.csv` lists was not wanted. This tool tells the two apart.

```
python tools/unit_emulator/trace_disc.py dataset/GBR_IR_13_14.img                                    # to the map, as run_disc.py
python tools/unit_emulator/trace_disc.py dataset/GBR_IR_13_14.img --step scale:-1 --step drive:60:90:60
python tools/unit_emulator/trace_disc.py dataset/GBR_IR_13_14.img --run build/unit_emulator/runs/GBR_IR_13_14
python tools/unit_emulator/trace_disc.py dataset/GBR_IR_13_14.img --step scale:2 --expect "1=08 09 15"   # exit 7 if it is not so
```

Steps, repeatable, are carried out in the open map: `scale:N` turns the scale by N detents from where it is (the start is 1 km; positive = coarser:
2, 5, 10, 20, 50, 100, 200, 500, 1000 km; negative: 500, 200, 100 m) and waits 15 s. From the start the range is -3 to +9; turning further has
no effect, although the step keeps the name with the N that was asked for. The others are `drive:KMH:HEADING:SECONDS` and `wait:MS`.
The default output is `<work>/traces/<name>`. `--run DIR` takes the `reads.csv` and `result.json` of an earlier `run_disc.py`; that gives
`blocks.csv` and `trace.json` but no demand. A run that had `--patch` is refused, because the image does not hold the blocks the unit got.

`--expect WHERE=TYPES` compares the types asked for, in the order of the first request. WHERE is `map` (everything from power-on to the map;
0x08 and 0x09 count once per layer they lead to) or the number of a step (every type once). Exit code 7: an `--expect` does not hold. 0 is also
given when the map is empty at this position. With 3, 4 and 6 the map is not opened and no step is carried out; the tables then hold only what
was read up to the message page. READ commands that failed, missing sectors and processor exceptions are named in the output and in `trace.json`
(`read_errors`, `missing_sectors`, `traps`); with `--expect` the first two end the tool with 1, because such an image proves nothing.

| File | One line per | Columns |
|---|---|---|
| `blocks.csv` | READ command of the drive | `ms`, `phase`, `lba`, `count`, `file`, first `block`, number of `blocks`, `types` (`09*36 16*13` = 36 blocks of type 0x09, then 13 of 0x16) |
| `demand.csv` | block of a request of the software | `request` (number), `ms`, `phase`, `file`, `offset` and `bytes` in the file, `read` (1 = the drive had to read for it), `block`, `type`, `length`, `units` covered, `layer`, `area` (lat,lon of the south-west and north-east corner), `start_position` (1 = the tile holds the place where the car started) |
| `trace.json` | | both as summaries: types by first use, by phase; the picture digests; `other_readers`, processes besides `db_bh_read` that opened a database file (none in the runs below; the output warns of them) |

Phases are named after what they end with: `menu` (power-on to the main menu), `navigation` (to the destination list), `list` (about 8 s of
scrolling to the entry "Map", up to the push), `map` (the push to the settled map), then the steps (`1 scale:-1`), and `later`. With `--run` the
push is not known, and `list` and `map` are one phase `list+map`. The software loads in the background, so a phase says when a block was asked for, not why.
A block number is `BLOCK_ID >> 8`, in units of the disc (2048 bytes on the CDs, 512 on the DVDs, where `DB_1` starts at 0x400000).
`layer` is the type of the tiles a grid (0x08) or cell (0x09) leads to, found through the index field of the `BLOCK_MAP`.

**Where the demand comes from.** `mk4emu --syscalls FILE` logs every system call with its parameters and changes nothing in the run. The requests are
those of one module, `db_bh_read`: a seek (`I_SEEK`) to a byte offset and a read (`I_READ`). Which module asked `db_bh_read` is not resolved.
The tool logs only the calls it needs (`--syscalls-only`), about 2 MB per emulated minute. The log holds file names out of the firmware and is deleted after use; `--keep-log` keeps it. Some blocks are asked for
more than once; others that a new picture must also need are not asked for again, presumably because the software still has them in memory (not tested).

**Check of the demand.** `--unasked-patch FILE` writes a disc patch with zeros over every database unit that was delivered but not asked for.
`run_disc.py --patch FILE` must then give the same pictures:

| Disc | Delivered and not asked for | Run with zeros there |
|---|---|---|
| GB CD | 616 of 885 sectors | map `bb0e424a62f5...`, same reads |
| DVD 21729 | 3250 units of 512 bytes | map `5dd27d5303c3...`, same reads |
| GB CD, then `scale:8`, `scale:1` | 622 sectors | all six pictures, reads and requests the same |
| DVD 21729, then `scale:8`, `scale:1` | 3671 units of 512 bytes | all six pictures and reads the same; the requests cannot be compared, `trace_disc.py` stops at the zeros inside packed blocks |

No other module reads the database files in these runs; `db_bh_read` also makes one read of 2048 bytes (the volume descriptor) from the raw device
`/cd@`, which `demand.csv` does not list. The other way round, zeros over the 4-byte BLOCK_ID of one tile that was asked for (GB CD, block 207417, type 0x16,
under the car) leave the map grey around the car (`875855cec7c3...`, exit 5).

### Blocks asked for up to the map

| | GB CD | DVD 21729 |
|---|---|---|
| reads / sectors | 15 / 944 | 21 / 1344 |
| requests; blocks; bytes of these blocks | 56; 65; 550,912 | 41; 40; 826,368 |
| requests that made the drive read | 14 | 15 |
| order of first use | 12, 07, 08 and 09 of layer 00, 00, 0B, 08 and 09 of layer 16, 16, 0A | the same, with 1B before and 1A after the first 00 tile |
| delivered, never asked for | 13, 0D, 0C, 06, 01 | 13, 0D, 06, 01, 17, 19 |

- Both discs: the superblock (24 bytes, 8 bytes, then 2048: the software reads 2048 bytes for each unit that the first 8 bytes declare, FW-0039,
  and both discs declare one), 0x07, then the grid, the cell and the tile of layer 0x00 under the car and its
  neighbours (5 tiles on the CD, 4 on the DVD), then layer 0x16, which draws the map at the start-up scale of 1 km.
- 0x1B and 0x1A are a matter of the disc, not of CD against DVD. The German CD (21429) and DVD 21730 ask for both before the first
  00 tile, DVD 21735 for 0x1B before and 0x1A after it; the place in the order moves with small time shifts. These four are the discs whose record 8 of the layer directory (0x07) points at a 0x1B block. On the
  other ten 2013/14 CDs that record is 0; of these the GB CD (here), the BNL CD (Amsterdam) and the northern France CD (Paris) were run, and none asked for 0x1B or 0x1A.
  With zeros over that record (4 bytes) DVD 21729 no longer asks for 0x1B and 0x1A; the order is then that of the GB CD, and the map is the same.
- At this place no request falls between the push on "Map" and the settled map, on either disc. The DVD makes five requests for 0x16 tiles while the
  cursor is still in the list; the drive had delivered them before.
- Requests for tiles, grids and cells cover whole blocks. One request may cover several neighbouring blocks (the largest seen has 64,512 bytes), but
  neighbouring blocks are also fetched by separate requests that follow each other (15 such pairs on the GB CD, 9 on the DVD). No rule is known.

### Layers per scale

Asked for after **one** change of scale from the start-up scale of 1 km (`--step scale:N` as the first step), in the order of the first request.
A new area layer starts with its 0x08 grid and 0x09 cell. The numbers are tiles:

| Scale on the screen | N | GB CD | DVD 21729 | `50 * param 1 <= scale` in metres |
|---|---|---|---|---|
| 100 m | -3 | 00*25, 06*4, 10*1 | 06*1, 10*1, 00*7 | |
| 200 m | -2 | 00*31, 06*3, 10*2 | 06*1, 10*2, 00*6 | |
| 500 m | -1 | 00*51, 06*8, 10*4 | 00*12, 06*1, 10*4 | |
| 1 km | (start) | 16 | 16 | 16 |
| 2 km | 1 | 15*27 | 15*17 | 15 |
| 5 km | 2 | 15*34 | 15*21 | 15 |
| 10 km | 3 | 1C*29 | 1C*23 | 1C |
| 20 km | 4 | 14*18, 1C*37 | 14*4, 1C*24 | 14 |
| 50 km | 5 | 14*38 | 14*12 | 14 |
| 100 km | 6 | 1D*45 | 1D*18 | 1D |
| 200 km | 7 | 1D*72 | 1D*36 | 1E |
| 500 km | 8 | 1E*42 | 1E*32 | 1E |
| 1000 km | 9 | 1E*42 | 1E*46 | 1E |

The layers and the pictures are stable, the number of tiles is not quite: it shifts by a few when something else changes the timing (200 km on the GB CD: 69, 72
and 76 tiles with three builds of the emulator that differed in one sensor each, with the same map).

The last column is the rule of `docs/carindb/02-geo.md` 7.3 (GEO-0016), **if** its scale, whose unit is not known, were the length on the screen in
metres. That fits 1 to 1000 km with two exceptions: 20 km also takes 0x1C, and 200 km takes 0x1D where the rule gives 0x1E. This is open: neither
the unit of the scale nor the reason for the two exceptions was looked for.

When the scale is turned detent by detent with 15 s at each, the software also asks for the layer of the scale before (GB CD: 50 km 14 and 1C, 100 km
14 and 1D; DVD: 50 km 1C and 14). That comes from the steps and says nothing about the scale. The road tiles 0x01, 0x02 and 0x03
were never asked for in these runs; no route was calculated.

Driving on the GB CD, `--step drive:60:90:60 --step scale:-3 --step drive:60:0:60`: 60 s east at 60 km/h at the scale of 1 km gave 2 requests (two 00 tiles) and
no read; 60 s north at 100 m gave 7 requests (seven 00 tiles, two 06, one 10) and two reads. Other steps in between change these numbers.

The traces of this section and the checks with zeros were made twice with the same result. The `area` column was not compared with an independent
decoder, and the country a block belongs to is not given.

## Testing an edit: image_patch.py and edit_roundtrip.py

`image_patch.py` turns an edit of the database into a `--disc-patch` file, so that the output of any writer of this
project can be tried in the emulator without writing an image. `edit_roundtrip.py` makes edits with the project's
code, checks that the project's reader sees them, and compares what the emulated unit draws with and without them.

```
python tools/unit_emulator/image_patch.py blocks dataset/GBR_IR_13_14.img -o build/p.txt --block 0x27006=new.bin --edit 0x32a39+0x16=ffff
python tools/unit_emulator/image_patch.py diff dataset/GBR_IR_13_14.img edited_flat_copy.iso -o build/p.txt
python tools/unit_emulator/image_patch.py diff dataset/GBR_IR_13_14.img edited_carindb --file /carindb -o build/p.txt
python tools/unit_emulator/image_patch.py check dataset/GBR_IR_13_14.img build/p.txt      # exit 1: a block is unreadable, or a patch lies outside the image
python tools/unit_emulator/run_disc.py dataset/GBR_IR_13_14.img --patch build/p.txt
python tools/unit_emulator/edit_roundtrip.py dataset/GBR_IR_13_14.img                     # all scenarios, some minutes
python tools/unit_emulator/edit_roundtrip.py dataset/GBR_IR_13_14.img --repack 1          # encoder check, no unit
python tools/unit_emulator/edit_roundtrip.py dataset/GBR_IR_13_14.img --strict --only shift  # exit code as proof, see below
```

A block is named by its CARINdb address (`BLOCK_ID >> 8`) or as `/DB/DB_1:<sector in that file>`. Offsets count the bytes on the disc: in a packed block they point into the
packed data. A whole block must fit the sectors of the old one and is padded with zeros. The superblock (block 0) of a DVD is 1024 bytes long here,
although its BLOCK_ID declares one unit of 512. `diff` takes a raw or flat
original and a flat or raw copy of the same size. `PatchedImage(path, patches)` is an `IsoImage` with the patches applied in memory; `CarinVolume(PatchedImage(...))`
decodes the edited disc. Patch files hold database bytes: keep them in `build/`.
`check` says "readable" when decoding a block raises no error. That does not mean that the content is sound: a damaged
packed block can decode to garbage and still give exit code 0. `--dump DIR` writes the decoded blocks for a comparison.

### Scenarios

Each scenario boots the unit, opens the map (1 km) and then the scale 100 m, and is
compared with the same run without a patch. Exit code 0 = every scenario that fits the disc passed, 1 = one did not, or none fits.
With `--strict` a scenario that is skipped or has no known picture fails too, and `--repack` accepts only blocks that come out
bit for bit. Use it where the exit code alone has to prove a statement, as `unit_tool.py` does for `evidence/claims`.

An edit passes when all of this holds; what does not is printed below its line:

- The parser reads the whole edited block exactly as intended, and the unit read every edited block.
- The disc is accepted, with no read error and no processor exception; console and list of disc reads equal the unpatched run.
- At the scale that does not use the block type no pixel changes. At the other one every changed pixel lies inside a box computed
  from the coordinates in the database, and enough of them change. For `new-street` the pixels along the new line must change.
- On the GB CD and DVD 21729 both maps have the digests in `KNOWN_MAPS`, taken from pictures that were read by eye. On another
  disc the line ends with "no known picture to compare with": then nothing tells which letters are drawn or how far an area
  moved exactly, and exit code 0 means only that the conditions above hold (`--strict` gives 1).

A damaged block passes when the unit did what `OUTCOMES` says: disc state, whether the process `dbq` dies, equal disc reads or not,
which maps change, and whether the tile is one plain colour. On DVDs 21730 and 21735 only `bad-id` fits, the rest is skipped; on the
German and the northern France CD nothing fits (exit code 1). The other CDs were not tried.

| Scenario | Written by | GB CD: changed pixels, box x0 y0 x1 y1 | DVD 21729 |
|---|---|---|---|
| `reencode`: `0x00` tile packed again, no change | `cf1.encode_type00` | none (710 bytes on the disc differ) | none (2,909 bytes differ) |
| `street-name`: "hood avenue" to "carin alley" in 2 tiles | `cf1.encode_type00` | 632 at 100 m, 157 85 185 164 | 632, same box |
| `new-street`: a segment that does not exist | `cf1.tile00.Tile00`, `encode_type00` | 1,158 at 100 m, 144 82 200 168 | 1,157, same box |
| `place-name`: "derry downs" to "edited name" (DVD: "petts wood" to "other name") | `cf1.encode_type14_16`; DVD (zlib block): `volume_edit.pack` | 765 at 1 km, 144 131 223 141 | 637, 0 53 66 62 |
| `one-tile`: control, the same name changed only in the tile under the car | the same | 3 at 1 km, 191 118 193 149; the label still reads DERRY DOWNS | skipped, one tile holds the name |
| `shift`: area and label of that place 801 m to the west (DVD: east) | the same | 2,449 at 1 km, 103 116 223 155 | 3,063, 0 7 91 79 |

| Damaged block | What the unit does |
|---|---|
| `bad-id`: upper 16 of the 24 bits of the sector number in the BLOCK_ID of a `0x16` block set to 0xFFFF | leaves the tile out: background colour there, the neighbouring tiles are drawn; no exception, no retry |
| `bad-count`: 0xFFFF vertices in the section descriptor (GB CD only; skipped on DVD 21729, where the descriptor is inside the zlib stream) | process `dbq` dies while the software starts (9 exceptions); the BMW logo stays, the keys have no effect; no reset up to 183 s emulated (watched once) |
| `bad-offset`: section 1 starts outside the block (GB CD only, for the same reason) | `dbq` dies (1 exception); menus and the map page work, the tile is missing and no further disc read happens |
| `bad-size`: decoded length 20 sectors instead of 5 (CD) or 81 (DVD) in a `0x00` tile | `dbq` dies (DVD: `dbpa` too) when the scale changes; the 1 km map is complete. At 100 m the CD map keeps two pieces of the yellow main road and no other street, the DVD map has no street at all |

So no check of the software objected to the edits of the first table. The wrong sector number in the BLOCK_ID was noticed (one
block each on the GB CD and DVDs 21729, 21730 and 21735). The section offset and the count (GB CD) and the decoded length (GB CD and DVD 21729) that were
tried are not checked before use: a writer has to get them right.

**Encoder of the scale layers.** The scenarios that edit content pack their blocks with `carin.parser.volume_edit.pack`, which checks that a packed (CF=1) block
decodes to the intended content; the damaged blocks are changed on the disc bytes directly. For type `0x14`-`0x16`, `0x1C`-`0x1E` it calls `encode_type14_16` (`carin/parser/cf1/encoder_14.py`), which works
on an edited copy of an existing block and needs that packed block too: field values, bounding box included, may change; the
header, the section layout and the text ranges may not, and an edit that would be lost is an error. `--repack N` packs every N-th
such block of a disc without a change: 1,559 of 1,559 come out bit for bit on the GB CD; on DVD 21729 710 of the 712 tried (every
20th), the other two use the text dictionary differently and decode to the same bytes.

Limits:

- Pointers from other blocks into an edited tile are not updated. `new-street` moves records that `0x0E`, `0x04`, neighbour tiles
  and others point at, so address search, routes and house numbers would be wrong; only drawing was looked at.
- Names of equal length only. A name that several tiles hold must be changed in all of them, as `one-tile` shows.
- One place, two scales, two discs. `KNOWN_MAPS` holds for the flash image and the emulator (mk4emu v0.1.0) it was made with; when the unpatched
  maps differ, only the computed boxes are checked. On the DVD `shift` moves the area, and its label is not drawn any more; the reason was not looked for.

## Which discs are accepted: unit_disc.py and accept_matrix.py

`evidence/checks/unit_disc.py` boots the unit on an image, with changes laid over it, and compares the outcome with expectations.
`accept_matrix.py` runs a list of 224 such cases and prints a table, with the command of every case in `<out>/matrix.json`.

```
python evidence/checks/unit_disc.py dataset/GBR_IR_13_14.img --patch-file @PVD:0x28=58 --expect refused --expect-reads 1
python evidence/checks/unit_disc.py dataset/NAV_DB_21729.ISO --replace "/BIBLIOGR:BSW-REL 10 11=BSW-REL 10 12" --expect refused
python tools/unit_emulator/accept_matrix.py --dataset dataset --jobs 6 --twice
python tools/unit_emulator/accept_matrix.py --list                    # the commands only
python tools/unit_emulator/accept_matrix.py --only 'cd-sb-'
```

Changes: `--patch OFFSET=HEX`, `--patch-file FILE:OFFSET=HEX`, `--replace FILE:OLD=NEW`, `--rename PATH=NAME`. `@PVD` is the volume
descriptor, `@SUPERBLOCK` block 0 of the database (1024 bytes on a DVD, 2048 on a CD). New data must have the length of the old. Expectations: `--expect`, `--expect-page`,
`--expect-map` (together with `--expect accepted` or `crashed`), `--expect-reads`, `--expect-sectors-of`, `--expect-no-read-of`,
`--expect-same-as-unpatched` (state, page, traps, pictures, and address, length and order of the reads; `--reads-in-any-order` leaves the order out, which on DVD 21729
changes on the unchanged disc too when the drive answers after 3010 instead of 3000 us), and `--expect-s6-bits 14|16`, which searches the unit's RAM for the decoded road tiles and wants more of them with this section 6 width than with the other
(on a changed disc single sections can match the original width too: 1 against 7 tiles on 21429 at Munich; the output names the sections).

| Exit code of `unit_disc.py` | |
|---|---|
| 0, 1 | the expectations hold; one does not |
| 2 | usage, also a change that does not fit the disc |
| 3 | the run ended with an error; or READ commands failed or the image is shorter than its volume descriptor says (`--allow-damaged` judges the expectations all the same); or there is no road tile in RAM to judge the width by and no other expectation failed. That can happen where the map is drawn, for example on the unchanged 21735 at Paris and at Berlin: take another place |
| 77 | cannot run here: not Linux, mk4emu not installed, no compiler, no update CD, no image, the work directory cannot be written, or `make` fails. When `uv` cannot fetch mk4emu, it ends with a code of its own before the check starts |

`accept_matrix.py` gives 0 when every case ran on a sound image (with `--twice`: and came out the same both times), whatever the outcomes, else 1, or 77.

The states are stricter than those of `run_disc.py`:

| State | Condition |
|---|---|
| `accepted` | the page is the list "Destination input" (its left pane is compared), the superblock was read, and no process of the software took a trap |
| `reset` | the software asked for a reset of the unit on the way to the map; the run ends there. The page is `none` when none was shown before. It outranks `crashed`: traps before it are still printed |
| `crashed` | not refused and no reset, but a process took a trap (address error, segmentation violation; read from the console log). The picture may look normal |
| `refused`, `no-disc` | as in `run_disc.py` |
| `unclear` | anything else, for example "Please wait a moment ..." (`--expect-page please-wait`) |

The digests of the list and of "Please wait a moment ..." belong to the English V32 flash image made here; with another one the result would be `unclear`. A process that fails without a
trap on the console is not noticed.

### Results per field

GB CD and DVD 21729. Rows marked * were repeated in part with CD 21425 in Amsterdam and DVD 21730 in Warsaw, with the same outcome:

| Field | Result |
|---|---|
| Volume identifier * | `NAV_DX`, `XAV_DB`, `nav_db` are refused, `NAV_DBX` is accepted: it must begin with `NAV_DB`. Refused after 1 READ on the CDs, 2 on these DVDs, before the superblock is read |
| Bibliographic file (name in the volume descriptor at +0x308) * | without it the superblock is never read: "Please wait a moment ..." (CDs), the destination list without a map (DVDs); unchanged for 120 s more on 21462 and 21729 |
| `/BIBLIOGR` * | accepted when a `BSW-REL` value, cut at the first `.`, is `11`; without such a value `DB-REL` decides: 14, 20 (DVD), 22 (CD) and 32 are accepted, 13, 33 and 35 refused with "Incorrect CD/DVD". `10` alone is not enough. On the discs `DB-REL` is 34, so the `11` lets them in |
| `CD-ID` in `/BIBLIOGR` | first digit changed, first two digits 0, or no such line: the pictures stay the same |
| `/ABSTRACT`, `/COPYRIGH` | may be missing or have their first 512 bytes zeroed |
| `/CARINET` * | may be missing. If it is there: a `BLOCK_ID` (first 4 bytes) of 0 or 0x101 (sector number 1) is refused; 1 and 2 are accepted on both discs; 0xFF is accepted on the DVD; on the CD the software resets the unit after 3 READs (8.2 s emulated), without a trap, and again every 7 to 10 s |
| Superblock `+0x00` (`BLOCK_ID`) | the same results as for `/CARINET`. The block type at `+0x04` may be wrong (CD) |
| Superblock `+0x2C` * | the sector unit: the CD needs 2048 (0 works too), 512, 1024, 2047, 2049 and 4096 are refused; the DVD is refused with 2048 and 0 |
| Superblock `+0x22` (sub-revision) * | never refused, but **a value that does not fit the disc can crash the software**, see below |
| Superblock `+0x1A` (`DB-REL`) | never refused (CD: 13 to 23, 26 to 30, 32, 33, 35; DVD: 33, 35). On the CD the map is empty with 13 to 17, has no road number signs with 18 to 22, and is the original one from 23 on |
| `/carindb` (CD), `/DB/DB_0` (DVD) | missing: refused |
| `/DB/DB_1` * | may be missing: accepted, empty map |

All 14 discs of the dataset, unchanged, are accepted and draw a map at a city inside their coverage, without a trap. The 224 cases, twice each: 18
minutes with 6 jobs on a machine shared with other work, all repeatable: 142 accepted, 55 refused, 18 crashed, 3 reset, 6 unclear. No destination, route or traffic message was tried on a
changed disc. A flash image that already knows another disc: see "Power, reset and disc change".

### A wrong sub-revision (`+0x22`)

It selects the width of section 6 of the packed `0x00` tiles, 14 bits with 8 and 16 bits with 9 and 0x60, whatever the sector unit is.
With 9 on the CDs and 8 on the DVDs. Each row holds for the one position that was tried in the city, not for the city and not for the disc. The positions are in
the commands of `accept_matrix.py --list`, except 21429 Munich (48.1351,11.5820). On 21462 the position 53.4808,-2.2426 in Manchester gives about 1600 traps (460 to 1617, depending on small time shifts) and a
black screen, and 53.4794,-2.2453, about 240 m away, one trap and the normal map:

| Outcome | Discs, for example |
|---|---|
| no trap, same map | 21462 London, 21429 Berlin, 21486 Madrid, 21426 Zurich, 21430 Rome, 21475 Paris, 21429 Munich, 21425 Rotterdam, 21729 Madrid, 21730 Budapest |
| no trap, same map with the note "Vehicle position outside map limits." over it | 21435 Prague |
| trap, normal map | 21729 Paris, 21735 Moscow, 21486 Lisbon, 21425 Brussels, 21435 Warsaw |
| trap, stays at "Please wait a moment ..." | 21425 Amsterdam, 21441 Marseille, 21431 Stockholm, 21462 Dublin, 21430 Athens |
| trap, then the software resets the unit (at 10.6 s; in 4 of 5 runs with drive latencies of 2.9 to 3.1 ms) | 21440 Paris |
| traps (1 to about 37600), black screen | 21462 Manchester (53.4808,-2.2426), 21426 Geneva, 21429 Frankfurt, 21730 Warsaw |

Almost every disc behaves differently from place to place: of 72 places tried on the 14 discs 34 crashed, and 13 discs had places of both
kinds (21431 crashed at all four cities tried). That count was made with an earlier version of the emulator. The matrix has two or more cities of every disc, 30 of the 72 places;
with v0.1.0 the same 17 of these 30 crash. The other places were not repeated.
So one place without a crash, or a normal map, does not prove that a disc is right: look at the traps, and try several places.
Why the processes crash was not traced; that the wrong width leads to bad pointers is an inference.

## Trips: drive_route.py and mk4emu.nav

`drive_route.py` boots on a disc, enters a destination through the unit's speller, starts guidance and drives the car along a track.
`mk4emu.nav` has the parts: class `Navigator` (a `Unit`) with `enter_destination`, `start_guidance`, `finest_scale`, `face`, `drive`, `responds`,
and class `Track`. Short example: `examples/08_unit_emulator`.

```
python tools/unit_emulator/drive_route.py dataset/GBR_IR_13_14.img --country "UNITED KINGDOM" --town DARTFORD \
    --street "SPITAL STREET" --track examples/08_unit_emulator/track_orpington.txt --streets
python tools/unit_emulator/drive_route.py dataset/GBR_IR_13_14.img --pos 51.3905,0.1050 --country "UNITED KINGDOM" --town DARTFORD
```

The second form has no track: it ends when there is a route. The track has one `lat,lon` per line, `#` starts a comment, or it is a GPX file: then `--replay` drives at
the times recorded in it, with its stops, instead of at `--speed` (`late_s` in `trip.json`: how many seconds the car was behind at most), and its altitudes go to the GPS receiver. The car starts at its first
point unless `--pos` says otherwise (at most 1 km away; it then drives to the start first). Without `--street` the destination is the town. `--number N` enters a house number in the street; for one that the disc does
not have the unit takes another of the same (odd or even) side, a lower one in all runs so far, and says which (`number` below), and a street without house numbers ends the run with exit code 7. Without `--country` it is
in the first entry of the unit's list, wherever the car is: "EUROPE" on DVD 21729, Andorra on the French CD 21440. Countries are written as
on the disc (`DEUTSCHLAND`, `NEDERLAND`); a wrong one is answered with the list. `--streets` drives on
the 100 m scale, which shows street names and reads more of the disc. Output, by default in `<work>/trips/<image>+<track>+<digest of the options>` (`route` without a track; `--expect` does not count):
`destination.png`, `route.png`, `drive_<ms>.png` (every `--pictures` ms, 10000), `reads.csv`, `log/` and `trip.json`: names chosen, route, phases with their
reads per file, digests, whether the software lived to the end, the number of its processor exceptions (`traps`), and a sample per emulated second (place on the track, place and heading of the car, distance left, the two lines
of road names, digests of the picture and of the manoeuvre, reads so far). `driven_m` is the way the car drove, the way to the start of the track included; `max_off_track_m` counts from the moment the car was within 30 m of the track. With `--turns player` both come from the samples, so they are a little smaller. No host times in the files, so equal runs give equal files.

| Exit code | |
|---|---|
| 0 | route found, and the track, if given, driven to its end |
| 7 | the country, town or street was not found, the street has no house numbers for `--number`, or a menu did not react as expected; the message says where it looked and what stood there. When the software had processor exceptions before, the message says that too: then the name need not be the reason |
| 8 | no route within 60 s emulated time |
| 9 | the car did not reach the end of the track in time (four times what the way takes at `--speed`, and a minute) |
| 10 | the software stopped on the way; `stopped_ms` in `trip.json` is the time of its last picture |
| 11 | an `--expect` does not hold |
| 12 | the software reset the unit; `reset_ms` in `trip.json` |

`--expect KEY=VALUE` (repeatable) compares with `facts` in `trip.json`: `result`, `traps`, `country`, `town`, `street`, `number` (the entry
as shown afterwards, in the language of the menus: `HAUSNUMMER 222`, with `--speech` `HOUSE NUMBER 222`), `route_km` (as shown), `roads` (the road
line of the guidance page in the order of driving, up to the first comma), `words` (what was said, with `--speech`), and `<phase>_reads`, `<phase>_sectors` for the phases `start`, `destination`, `route`, `scale`,
`drive`. With `--expect result=no-route` a run without a route is the good case and gives 0. A bad result that no `--expect result=` names keeps its own code.
With `--expect`, failed READ commands end the tool with 1. Processor exceptions alone do not change the exit code.

### Points of interest: poi_route.py

`poi_route.py` goes through "Information", "General Destinations" of the destination menu instead of the speller for streets; the rest of the trip is that of `drive_route.py`, with its options
`--pos`, `--speed`, `--pictures`, `--track`, `--streets`, `--expect`, `--out`, `--iso`, `--work`. Voices are always installed, so the menus are in English.

```
python tools/unit_emulator/poi_route.py dataset/GBR_IR_13_14.img --pos 51.417,0.075
python tools/unit_emulator/poi_route.py dataset/GBR_IR_13_14.img --pos 51.417,0.075 --category "PETROL STATIONS" --list 5
python tools/unit_emulator/poi_route.py dataset/GBR_IR_13_14.img --pos 51.417,0.075 --from destination --town BROMLEY \
    --country "UNITED KINGDOM" --category RESTAURANTS --spell --pick "NAME" --route
```

| Option | |
|---|---|
| `--from car` | "Info on location": the nearest ones to the car, with their distance (default) |
| `--from destination`, `--from country` | the lists of the town given with `--town`, or the national lists of its country; `--country` as in `drive_route.py` |
| `--category NAME` | as the menu shows it; without it every category that can be chosen is listed, group by group, and the run ends |
| `--list N` | reads the first N entries (8) |
| `--pick NAME[;TOWN]` | takes the first entry with this name; the town tells entries of one name apart in the list of the nearest ones |
| `--spell` | enters the name of `--pick` on the speller; for `destination` and `country` only |
| `--route` | starts guidance; `--track` implies it |

`facts` in `trip.json` has, besides those of `drive_route.py`: `groups` (how many can be chosen), `offered` (the categories, `;` between them and ` | ` between groups), `list`, `poi` (the entry taken) and
`destination_page` (the lines of the destination afterwards). The result `chosen` (exit code 0) means that no route was asked for; exit code 7 also stands for a category or an entry that is not offered.

What the menus do, seen in the emulator: groups and entries without a point of interest are grey and the cursor passes over them; when the next one that can be chosen is below the page, a detent only scrolls and the
cursor stays on its line. An entry too long for its line shows its start, and its end while the cursor is on it; the tool puts the two together. The character `+` is read as `?`.

### Voices and the language of the menus

By default trips use `silent_flash()` of `unit_flash.py`, a flash image without voices: nothing is announced, and **the menus are in German**, because the software
falls back to it without a voice of the menu's language; names come from the disc and do not change. `--speech` installs the voices: English menus, and the
announcements go to the emulated speech output. The first trip above with `--speech` ended with exit code 0, "driven", 38 reads and 2416 sectors, the same
totals as without voices. All other numbers of this section are from runs without voices.

`trip.json` lists what is said as `words`: for every clip its time, its length, the voice file and the number of the word in it. The bytes of a clip are compared with the voice files in the
flash, so the number is certain; the voice files hold no text, so which word it stands for is not said, and nobody listened. The first trip above with `--speech` has 22 clips, all of the voice `gb_f`, and
`--expect "words=174 176 90 177 178 181; 157 110 141 148 149 89 62 51; 57 200 191; 28 29 32 30 53"` holds for it (`;` = a pause). The number of clips depends on small time shifts: the
turn 80 m ahead is announced with or without its distance (17 clips with an earlier version of the emulator). Every run with a route phase ends with the MENU key and, if that does nothing, a detent: when neither changes the picture, the result
is `stopped`, exit code 10. That is a check on the emulator too: without its speech output the software stopped for good in trips with voices.

### How the pages are read

The speller draws all its characters at fixed places, on a grid of 14 pixels: offered ones white, the others black, the cursor on
orange. The lists under it use the same font. So `mk4emu.nav` learns the shapes from the running unit's picture and compares them bit for
bit; it holds the geometry, no font. A character is entered by counting the offered cells up to it and
is checked after every move. The list under the speller scrolls down but not up: to the left the cursor climbs the four visible rows and goes to the
speller, which brings the top of the list back; that is how it returns to an entry. The unit completes letters that leave no choice (`DARTF` is enough for DARTFORD) and jumps to the list when the
letters are a complete name. Assumptions: 400 x 234 pixels, the colours of the 4:3 setting that `unit_flash.py` makes, right = down in
lists, the order of the entries of "Destination input", names in capitals. Characters the speller does not have read as `?` (a slash:
`M25?A21`); an accented letter in a country name matches `?`. Tried with German and English menus.

**Which entry is taken.** The one that is the name and nothing else (`POTSDAM` behind `POTSDAM, KLEIN BENNEBEK`), else the first one with the name before the comma. A
warning names the others that were seen. **The first one need not be the city you mean:** `MÜNCHEN` gives `MÜNCHEN, BAD BERKA`, a village; the city is `MÜNCHEN, STADT`.
`NEWPORT` gives `NEWPORT, BERKELEY`. Read the summary, give the whole text of the list as the warning prints it, or pin it with `--expect "town=..."`.
Long entries are cut at the edge of the screen and must be given in that cut form: `RUE DE LA REPUBLIQUE, 1ER ARRONDISSEME` works in Lyon, the
full `... ARRONDISSEMENT` is refused, and the message shows the text to use. Two entries that are the same up to the edge cannot be told apart; the first is taken.
The search in the list ends after three entries in a row that are neither the name nor a variant of it (accent, umlaut or plain vowel), so variants between the
entries do not end it.

**Spelling.** An accented letter other than Ä, Ö, Ü cannot be chosen by knob. A name that has one is reached only when the unit completes that letter
by itself, and must then be given with the accent: in Madrid `GRAN VÍA CALLE` works, `GRAN VIA` is answered with "the unit completed the letters to 'GRAN V?A'". For towns
try the plain spelling: `KOBENHAVN` and `A CORUNA` work, `KØBENHAVN`, `A CORUÑA` and `ÅLESUND` do not. Streets may have no plain spelling.
Hyphens and apostrophes must be as on the disc: `STOKE ON TRENT` and `KINGS LYNN` work, `STOKE-ON-TRENT` and `KING'S LYNN` do not.
The disc's order of words counts too: `CALLE MAYOR`, but `GRAN VÍA CALLE` and `MARSZALKOWSKA ULICA`.

Names entered, each at least twice with the same result, with an earlier version of the emulator; later only the names of the trips measured below were entered again. "Entered" means that the page and the list show the name asked for; whether it is the right place on the ground was not checked.

| Disc | Entered |
|---|---|
| GB CD 21462 | Dartford / High Street, Newport, `NEWPORT, SHROPSHIRE`, York, `STOKE ON TRENT`, `ASHFORD, KENT` / High Street, Newchurch, Whitchurch, London / Abbey Road, High Street, Oxford Street; IRELAND: Dublin |
| German CD 21429 | `MÜNCHEN`, `MUNCHEN`, `MÜNCHEN, STADT` / Leopoldstrasse, Halle, Potsdam, Köln, Frankfurt, Berlin / Berliner Strasse, `STRASSE DES 17. JUNI`, Neustadt (also `, WAIBLINGEN`, `, HALLE SAALE`, `, BERGE OSNABRÜCK LANDKREIS`) |
| Benelux CD 21425 | Amsterdam, `AMSTERDAM, NOORD HOLLAND` / Damrak, Gent, Bruxelles, Brussel, Luxembourg, Bergen, `'S GRAVENHAGE`, `'S HERTOGENBOSCH` |
| Central Europe CD 21426 | Wien, Salzburg, `ZÜRICH` / Bahnhofstrasse, Geneve, Basel, Vaduz |
| Eastern Europe CD 21435 | Warszawa / `MARSZALKOWSKA ULICA`, Lodz, Krakow, Praha, Budapest, Bucuresti, Bratislava |
| Spain and Portugal CD 21486 | Madrid / `CALLE MAYOR`, `GRAN VÍA CALLE`, `GRAN VÍA DE HORTALEZA`, Sevilla, Malaga, Santiago, `SANTIAGO, OVIEDO`, Santiago de Compostela, `A CORUNA`, Lisboa |
| Northern France CD 21440 | Paris / Rue de Rivoli, Avenue des Champs Elysees, Versailles, Saint Denis, `SAINT DENIS, SEINE SAINT DENIS`, Lille, Le Mans |
| Southern France CD 21441 | Marseille, Lyon / Rue de la Republique (also the entry of the 1st arrondissement, in its cut form), Nice, Aix en Provence, Cannes |
| Greece and Italy CD 21430 | Roma / Via del Corso, Firenze, San Giovanni, `SAN GIOVANNI, MONTEREALE`, San Marino, Athina, Thessaloniki, in the Vatican `CITTÀ DEL VATICANO` |
| Scandinavia CD 21431 | Stockholm / Drottninggatan, Göteborg, `MALMÖ`, Oslo, `KOBENHAVN`, Helsinki |
| Major roads CD 21475 | Berlin |
| DVD 21729 | Dartford / High Street, Newport, in NEDERLAND Amsterdam, in "EUROPE" Amsterdam, Dublin, München, Dartford, Neustadt |

Refused with exit code 7, besides the spellings above: `O'CONNELL STREET` in Dublin (the disc has `... LOWER` and `... UPPER`), `VIA ROMA` in Milano, `M25` in London, `MARSZALKOWSKA` without `ULICA`,
`HIGH STREET` in `ASHFORD` (the first Ashford is one near Barnstaple), and any name behind a leading space.

### When there is a route

`route.found`: the right half of the guidance page shows a manoeuvre (white arrow or sketch) **and** a distance at the bottom right. The
distance alone is no sign. Control: GB CD, car in Berlin, destination Dartford: "926 km", an empty right half, no
change for 60 s, exit code 8. The distance can change once more after the first picture (12, then 21 km); `settled_ms` is when it
took the value that then stayed for 10 s; it is null, with a warning, when it never did.

### Turns: gyro, not heading

`drive` steers with speed and turn rate (`V`, `W`), so the software sees the turns on the gyro. `--turns jump` sets the heading (`H`), which only
the GPS receiver reports; `--start-turn` says the same for the turn to the first leg (default: as `--turns`). GB CD, Dartford, Spital Street, the same track:

| `--start-turn` | `--turns` | road line | distance shown |
|---|---|---|---|
| gyro | gyro | Austin Rd. from 23 m, Poverest Rd. from 139 m, Cray Av. from 556 m | 21, then 20 km |
| jump | gyro | nothing up to 169 m, then Poverest Rd., Cray Av. from 556 m | 21, then 20 km |
| gyro | jump | Austin Rd., Friar Rd. beside the track, Poverest Rd., Bellefield Rd. beside it, Poverest Rd., Cray Av. from 652 m | jumps between 21 and 9.7 km |
| jump | jump | Austin Rd. from 140 m, Poverest Rd., Kent Rd. beside the track, Cray Av. from 686 m | jumps between 21 and 9.5 km |

`--turns player` leaves the steering to the track player of the emulator, which turns with the gyro too: the same roads, reads and sectors as in the first row. So it is the turns that need the gyro. `face()`, which turns the car to the first leg at walking pace before the destination is entered and then puts it back in its place, only makes the first road appear
earlier. Which wrong roads appear depends on small things, such as the number of knob detents before the drive or a small change of the gyro's scale.
The car slows down for corners (down to 35 % of `--speed`) and stayed within 3 m of the track at 40 km/h.

### Trips measured

Track of 1029 m, 40 km/h, 102 s emulated, no voices. Reads / sectors per phase. Every run with a route phase ended with a software that still reacted.

| Disc, destination | start | destination | route | scale | driving | distance shown |
|---|---|---|---|---|---|---|
| GB CD, Dartford, Spital Street, `--streets` | 15 / 944 | 18 / 1152 | 0 | 4 / 256 | 1 / 64 | 12, then 21 km |
| the same at 15 km/h (256 s) | 15 / 944 | 18 / 1152 | 0 | 4 / 256 | 1 / 64 | 12, then 21 km |
| the same, track to and fro twice (4.1 km, 420 s) | 15 / 944 | 18 / 1152 | 0 | 4 / 256 | 1 / 64 | 12, then 21 km |
| DVD 21729, the same as the first | 21 / 1344 | 19 / 1216 | 0 | 6 / 384 | 0 | 12, then 22 km |
| GB CD, St Albans, Holywell Hill | 15 / 944 | 32 / 2048 | 0 | | 0 | 63, then 95 km |
| GB CD, Edinburgh | 15 / 944 | 26 / 1664 | 58 / 3712 | | 132 / 8448 | 757 km |
| DVD 21729, "EUROPE", Dartford | 21 / 1344 | 11 / 704 | 0 | | 0 | 19 km |
| GB CD, Dartford, High Street, no track | 15 / 944 | 15 / 960 | 0 | | | 10, then 17 km |
| DVD 21729, the same | 21 / 1344 | 17 / 1088 | 0 | | | 22, 16, then 22 km |
| GB CD, Newport (Berkeley), no track | 15 / 944 | 40 / 2560 | 14 / 896 | | | 259 km |
| GB CD, `NEWPORT, SHROPSHIRE`, no track | 15 / 944 | 29 / 1856 | 34 / 2176 | | | 300, then 298 km |
| German CD, car in Berlin, Potsdam, no track | 16 / 1008 | 24 / 1536 | 0 | | | 42 km |
| Benelux CD, car in Utrecht, Amsterdam, no track | 18 / 1136 | 18 / 1152 | 0 | | | 39, then 37 km |
| GB CD, car south of Dublin, Dublin, no track | 11 / 688 | 12 / 768 | 0 | | | 12 km |
| German CD, car in Kent, Berlin, no track | 6 / 368 | 8 / 512 | 0 | | | no route ("935 km"), exit 8 |
| GB CD, car in Berlin, Dartford, no track | 5 / 304 | 6 / 384 | 0 | | | no route ("926 km"), exit 8 |

- Edinburgh: from about 330 m on the software calculates the route a second time, which makes most of the reads while driving (and 2 / 128 after the end of the track); for some seconds the page then shows 574 and 686 km.
  It does so at 38, 40 and 42 km/h (60, 132 and 94 reads) and not at 30 and 50 km/h (42 reads), nor with a build whose wheel pulses do not reach the software (43 reads). Why was not looked for.
- Emulated time, GB CD with street: start 33.5 s, destination 108.7 s, route 18.2 s (the distance changes 7 s after the push, then 10 s of waiting whether it rests), scale 12.0 s, driving
  102.4 s. On the DVD the destination takes 150.7 s, its list of countries is longer.
- In every run with a route the first manoeuvre was on the screen at most 0.3 s after "Dest. guide" had been pushed. So the software calculates before the button is
  pushed; when it begins was not measured. The distance took its last value 0 to 7.3 s after the push. Why the first value differs was not looked for.
- The road line follows the track: in the first trip Austin Rd. from 23 m, Poverest Rd. from 139 m (corner at 134 m), Cray Av. from 556 m (corner at 550 m).
- A GPX track (made from the same track: 40 km/h, one stop of 10 s, rising) gives 38 / 2416 in all, as the first row, with `--replay` (at most 1.9 s behind, altitude 40 to 91 m) and with `--speed`.
- Determinism: every trip of this section was run twice, in two work directories that were empty before: all files
  of each pair identical, pictures and logs included. SHA-256 of the `trip.json` of the first row: `661786d0eb81...`.
- Host time of the first row, six runs in parallel on a busy machine: 105 s.

Limits:

- The unit's clock is not set in lockstep mode, so the arrival time stays `--:--`.
- The distances were not compared with another router.
- `--number` was tried on small discs made by `tools/build_osm_disc.py` only.
- Not tried: junctions as a destination, points of interest, route options, other languages than German and English, a track on DVD 21730 or DVD 21735.
- `--speech` was tried with the first trip above on the GB CD only.
- One start point and one track, driven once, at 15 km/h, and four times to and fro (4.1 km). Leaving the route makes the unit calculate again; that was seen, not studied.

## Lockstep protocol (`--control`) and mk4emu.unit

For scripts. Emulated time advances only while `run` is carried out; between commands the machine stands still. There is
no host clock, host date, standard input, thread or child process in this mode.

`--control fd:N` uses an inherited connected socket, `--control PATH` creates a Unix socket, waits for one client and
removes the path. A Unix socket was chosen over TCP because it needs no port number, cannot be reached from the network and,
as a `socketpair`, leaves nothing to race for or clean up; `mk4emu.unit` uses that form. When the client goes away the emulator
ends (exit code 5), also in the middle of a `run`.

One line per command (at most 2047 characters), one answer: `ok ...` or `err <reason>`. The first line, sent unasked, is `ok mk4emu lockstep 1`.

| Command | Answer / effect |
|---|---|
| `run MS` | `ok <emulated ms> <state>`. State `running`; `switched-off`; `firmware-reset`, given once, with the run cut short: the reset has been carried out and the next `run` goes on; `reset-loop`: a second reset within 1 ms, or no `lowboot` in the flash any more, the machine has stopped for good; `stopped`: paused by `break` or `watch ... stop`, the next `run` goes on; `breakpoint`: an option `--break` was reached, final |
| `run MS frame` | the same, and back early with the state `frame` when the unit has completed a frame on a bus line |
| `status` | `ok {json}`: time, instructions, `power`, `off_by`, `resets`, display on, ignition, drive (3 loaded, 5 moving, 1 ejected in the slot, 2 empty), disc and its label, counters of reads, sectors, packets, check conditions, failed READs (`read_errors`), refused drive commands (`unknown_packets`), bus frames (`frames`) and clips, speed, turn rate, heading, position, altitude, satellites, `fix` (0, 2, 3), `track`, `car`; `stop` = the reason of a pause or a reset loop |
| `frame` | `ok <width> <height> <on> <bytes>`, then that many bytes of RGB, 3 per pixel, rows from the top |
| `reads [N]` | `ok [[ms,lba,count],...]` from read number N (0) on |
| `bus [N]`, `speech [N]`, `clip N`, `console [N]` | frames on the bus lines, clips of the speech output, the ADPCM data of one, console lines |
| `R <line> <hex>` | inject a bus frame; line 1 = I-Bus, there the checksum may be left out |
| `K <text>`, `B <hex>` | type a line, or bytes, at the console of the operating system |
| `I 0\|1\|3\|7` | ignition; `P 0` switches off (ignition, 13 s, power line, the unit saves) |
| `E`, `D <path>` | take the disc out, put an image in (see below) |
| `V <km/h>`, `W <deg/s>`, `H <deg>` | speed, turn rate (positive = right), heading (0 north, 90 east) |
| `G <lat>,<lon>[,<alt>]`, `G on`, `G off`, `G KEY=VALUE` | position, GPS on or off, reception (see "Bus, speech, GPS, drive") |
| `T clear`, `T add`, `T go KMH`, `T stop`, `T seek M`, `track` | track player: the points, start, stop, place on the track; the points it has |
| `J NAME=VALUE ...` | state of the car modules of `--car` |
| `save nand PATH`, `save nvram PATH` | write the flash image or the NVSRAM as they are now |
| `mem` `peek` `poke` `regs` `bt` `ps` `events` `mods` `svcs` `break` `unbreak` `hook` `unhook` `places` `watch` `calltrace` `log` | see "Debugging" |
| `quit` | end; `--nand-save`, `--dump`, `--shot` files are written |

`mk4emu.unit` has methods for most of them; the others (`V`, `W`, `H`, `G`, `T stop` and so on) go through `Unit.command("...")`.

**Changing the disc.** The software looks for a new disc only while it knows of none (once per second), and it learns that a disc has left only
because it ejects it itself, when the eject key is pressed. So with a disc in the drive, `E` presses the key and takes the disc out of the
slot 1 s after the software has ejected it; `D` does the same and puts the new image in 3 s later. The answer `ok` comes at once, the change takes
emulated time: loader state 3, 1, 2, 5, 3, about 7 s with `D`, then some seconds until the software has read the disc. Follow it in `status`,
or use `Unit.eject()` and `Unit.insert(path)`, which wait, also for a change that is still under way, and raise an error when the disc did not change. When the software does not answer the key (while it starts up, or when it has
stopped) the disc stays in. That pin 5 is the eject key was read from the driver (`dr_atapi`, `ssp_dvd`) and confirmed in the
emulator only.

Determinism: the same sequence of commands gives the same frames and the same ATAPI log, bit for bit. A **different** split
of the same time (`run 16000` or 16 times `run 1000`) moved disc reads by up to 0.04 ms with equal pictures; keep the
sequence when you compare logs. The map also depends on the position saved in the flash image: German CD, `gps=(52.52, 13.40)`,
gives `4a10ebd45b7b...` with a flash made for that place and `4fd0efb9ecc7...` with the default one. So pass the place to both,
`make_flash(fw, work, position=...)` and `Unit(gps=...)`, as `run_disc.py` does, and compare digests only between runs with the same flash.

```python
import sys; sys.path[:0] = [".", "tools/unit_emulator"]
from unit_firmware import extract, work_dir; from unit_flash import make_flash      # these first: they say what is missing
from mk4emu.unit import Unit
work = work_dir(); fw = extract(work)
with Unit(fw, make_flash(fw, work), disc="dataset/GBR_IR_13_14.img", gps=(51.3905, 0.1050)) as u:
    u.boot_to_menu(); u.to_map().save("build/map.png")
    u.command("H 90"); u.command("V 50"); u.run(10000); print(u.status()["lon"], u.reads()[-1])
```

The examples of the next three sections begin with the same imports and with

```python
from mk4emu.nav import Navigator, Track
work = work_dir(); fw = extract(work); flash = make_flash(fw, work); GB = "dataset/GBR_IR_13_14.img"; KENT = (51.3905, 0.1050)
```

## Power, reset and disc change

**Start.** The boot stages 1 and 2 are not known; a stand-in (`--boot-nand`) reads the flash image and starts the third one, `/compunit/boot/code/lowboot`, or its
reserve `lowboo1` when that is missing or damaged, else the file of `--boot-fallback`. `stderr.txt` says which. `Unit(..., lowboot=)`: `"flash"` (default, with the `lowboot` of the update CD
as fallback), `"flash-only"`, `"firmware"` (the one of the update CD). All three give the same menu, map and reads with the images made here.

**Reset.** When the software asks for a reset, the unit starts again in place: RAM, flash and emulated time are kept. `Unit.run()` then raises `EmulatorError`, unless `allow_reset=True`;
`Unit.resets` counts. A batch run ends with exit code 3 unless `--reset-continue` is given.

**Switching off.** `switch_off()` takes about 72 s emulated, in which the software saves its settings, and ends when the software has released the power (`off_by` = `hold`; `console` and `limit` are
fallbacks for software that never does). `power_cycle()` does the same and starts again with that flash and an empty RAM; the flash file given at the start is not changed. Leave the map
with `menu()` before, or the next `to_map()` changes the scale.

```python
with Unit(fw, flash, disc=GB, gps=KENT) as u:
    u.boot_to_menu(); a = u.to_map(); u.menu()
    print(u.power_cycle())                                             # 71749 (ms)
    u.boot_to_menu(); b = u.to_map()
    print(a.sha256[:12], b.sha256[:12], len(u.reads()))                # bb0e424a62f5 3700c56e8ddf 15
```

The map after the power cycle shows the same place and scale, shifted by some pixels. That comes from files the software has written into the flash, not from the disc (a flash that ran
without a disc gives the same digest), so compare digests only between flash images with the same history.

**A flash that has seen a disc.** The software writes a file about the disc into the flash (`/compunit/nav/data/db_info`, 492 bytes, CD-ID first). No effect on acceptance was seen: with a new flash, one that
had seen CD 21462 and one that had seen CD 21425, after a power cycle, the discs 21462, 21425 and copies of 21462 with another CD-ID or sub-revision were all accepted, with the same reads
for all three. DVDs and an older edition as a whole disc were not tried.

**Changing to an edited copy while the unit is on shows old data.** CD 21462, then, after `eject()` and `insert()`, a copy on which the area and the label of a place were moved (scenario `shift` of `edit_roundtrip.py`), once each:

| Inserted | READs | Map |
|---|---|---|
| the unedited disc again | 2 | the unedited one |
| the edited copy | 2 | **the old one**, the same picture as with the unedited disc |
| the edited copy with another CD-ID in `/BIBLIOGR` | 15 | mixed: the area moved, the label at its old place |
| either copy after `power_cycle()` | 15 | the edited one |

So start a new run, or call `power_cycle()`, before you look at an edit. A change between two different discs, GB CD and German CD, is under "Measured".

## Bus, speech, GPS, drive

**Bus.** `frames()` lists what was sent on the bus lines in both directions, `wait_frame("3b .. 80", 60000)` runs until a frame comes, `send()` puts one on the bus. During guidance the unit sends town and
road as text in frames from 7F to C8 with command A4, so a test can compare names without reading the picture. **Speech.** `spoken()` names the clips by voice file and word number and gives the recordings a name (`label`, for example "left"; transcripts that come with mk4emu, not checked here),
`save_speech()` writes them as a WAV file. It holds voices of the update CD: do not publish it. Both in one trip:

```python
track = Track.load("examples/08_unit_emulator/track_orpington.txt")
with Navigator(fw, flash, disc=GB, gps=track.points[0]) as u:
    u.boot_to_menu(); u.open_navigation(); u.enter_destination("DARTFORD", "SPITAL STREET", "UNITED KINGDOM")
    u.start_guidance(); first = u.status()["frames"]; u.drive(track, 40)
    print([f.data[6:-1].rstrip(b"\0") for f in u.frames(first) if f.data[0] == 0x7F and f.data[2:4] == b"\xc8\xa4"])
    # [b'', b'ORPINGTON', b'POVEREST ROAD;', b'ORPINGTON', b'CRAY AVENUE;', b'ORPINGTON', b'CRAY AVENUE;']
    print([w.voices.get("gb_f") for w in u.spoken()])                  # [174, 176, 90, ... 30, 53], 22 words
```

**GPS and sensors.** `u.command("G alt=250")` sets the altitude; `G sats=N` the satellites (below 3 no fix, 3 a 2D fix), `G antenna=open` and `G cold=S` take the reception away; `G off` too. The map page shows the kind of fix. The car goes on
along the map without GPS, by wheel pulses and gyro, when it has driven with GPS before (about 1 km was enough, less was not tried); with a new flash and no GPS from the start it stands still.
**Tracks.** `track(points)`, `go(kmh)` and `track_state()` let the emulator drive by itself; `Navigator.drive(Track.load("x.gpx"), None)` drives a recorded track at its own times.

**Drive.** `extra=["--drive-seek", "200", "--drive-rate", "1200"]` makes a seek cost 200 ms and a READ run at 1200 kB/s (a CD drive at 8x; estimates, not measurements). GB CD: the same map and the same
15 reads, the last at 33.9 instead of 32.8 s. `open_map()` ends at 50.0 s either way because of its own waits, so take times from `reads()`.

**Not described here**, because no tool of this repository uses it: the car modules of `--car` (radio, CD changer, telephone and others; `Unit.car()`), changing voice files with `csf.py`, installing an update disc
(`run_update()`), and discs built from a folder (`insert_folder()`, which needs `genisoimage`; the `Dockerfile` does not install it). They are described in `NOTES.md` of mk4emu; its binary without arguments lists the options.

## Debugging

The emulator knows the processes and modules of the running software. A place in the code is named `MODULE+OFFSET` (hex), as in a disassembly of the module; a module that is not loaded yet is
waited for. Looking changes nothing in the run, only `poke` does. The moment at which `db_bh_read` takes the sub-revision out of the superblock:

```python
with Unit(fw, flash, disc=GB, gps=KENT) as u:
    u.set_break("db_bh_read+0x23c0")
    while u.run(1000) != "stopped":
        pass
    r = u.regs()
    print(u.ms, r["process"], r["where"])                              # 6036 db_bh_read 02308498 db_bh_read+0x23c0
    print(u.mem(r["r"][17], 0x30).hex(" ", 2))                         # register s1: the superblock in RAM, 0000 0001 0012 ...
```

| Method | What |
|---|---|
| `set_break`, `unbreak`, `places` | pause `run()` in front of an instruction |
| `hook`, `log` | write a line with time, process, arguments and call chain each time it is reached, and go on |
| `watch(first, end)`, `unwatch` | log every store of the processor into a range of RAM. Not loads, and not what the drive or the flash writes there |
| `calltrace("MODULE")` | log every call the module makes |
| `regs`, `mem`, `word`, `poke`, `bt`, `ps`, `modules`, `events`, `services` | registers, RAM, call chain, tables of the kernel |

In batch runs `--break MODULE+OFFSET` ends the run (exit code 4), and `--trace FILE --trace-range LO:HI` logs every instruction, which is the way to find loads. `--syscalls FILE` logs the system calls in every mode;
`--syscalls-only I_OPEN,I_READ` and `--syscalls-pid db_bh_read` cut it down.

Found this way, on the GB CD: the same module loads the sector unit, superblock `+0x2C`, at `+0x42f0` and uses 0x0800 when the field is 0. That is why 0 is as good as 2048 in the table of "Results per field".

## Knob direction

`F0 04 3B 49 81` is one detent to the right, `... 01` one to the left. In the main menu (a ring of four entries that remembers
its cursor) right is always "next". **In lists the direction depends on the type of the board monitor** (run in the
emulator):

- The setting `CO_BMBT_WIDESCREEN` in `config_def` gives the default: 1 (factory, 16:9) = **left** moves down, 0 (4:3) =
  **right** moves down. The palette differs slightly too, so frame digests of the two cases differ.
- The monitor's presence frame `F0 04 FF 02 xx` overrides it, but only if it arrives while the software starts up: injected at 6.665 to
  6.72 s it worked, at 6.66 s or earlier and 6.725 s or later it did not. With bits 4 and 5 of `xx` both set (30, 31, 71,
  B1) the monitor is 16:9, with 00, 01, 10, 11, 20, 41 it is 4:3.
- No effect: `CO_BM_SCREENRATIO`, `CO_BOARDNET`, the cluster's region frame (all 16 cluster types), the ignition frames (tried with an earlier version of the emulator only).

So the direction can differ between runs: `vehicle_sim.py` of mk4emu and the built-in module `bmbt` of `--car` announce the monitor (4:3 unless `--monitor 16:9` is given) at the unit's first bus
frame and hit the window; batch runs and the stand-in without `--car` do not. Flash images from `unit_flash.py` set
`CO_BMBT_WIDESCREEN=0`, which agrees with a 4:3 monitor, so **right moves down in lists in every mode** except with `--monitor 16:9`. What a real car
does was not checked.

## Batch mode and other options

The binary (`<work>/mk4emu-.../mk4emu`) without arguments lists all options. `--bus-script FILE` injects frames (`<ms> <line> <hex bytes without
checksum>`), `--max-insn N` ends the run (60,000,000 instructions = 1 emulated second), `--shot FILE.png` writes the picture,
`--dump` the RAM, `--gdc-regs` the display registers. `unit.boot_args()` gives the options that start the software. Keep
standard input at `/dev/null`: it is the console.

Exit codes of `mk4emu`: 0 `--max-insn` reached, lockstep `quit` or live mode ended; 1 a file or socket failed; 2 usage; 3 the
firmware asked for a reset (batch runs without `--reset-continue`) or resets in a loop; 4 `--break` reached; 5 interrupted by a signal or by the loss of the lockstep client;
6 the unit switched itself off (batch runs, for example after `--power-off-at MS`); 7 `--boot-nand` found nothing to start.

**Disc images**: 2048-byte sectors, or raw CD images with 2352-byte sectors (recognised by the 12-byte sync pattern; user data at +16
in Mode 1, +24 in Mode 2 Form 1). A raw sector of another mode or of Form 2 gives a read error. EDC/ECC are not checked.

**`--disc-patch FILE`** (repeatable) replaces bytes of the user data while they are read; the image is not touched. One patch
per line, `<byte offset, decimal or 0x hex> <hex bytes>`, `#` starts a comment, later patches win. Offsets count user data for
raw images too. A patch outside the image is an error.

    0x8028 58      # first letter of the volume identifier: NAV_DB -> XAV_DB

**`--atapi-log FILE`**: one line per packet command, and after a READ that delivered data `READ <emulated ms> <LBA> <sectors>`.

## Live page

```
python tools/unit_emulator/live.py GBR_IR_13_14.img      # a file in dataset/ or --discs; http://127.0.0.1:8377/
sh tools/unit_emulator/live.sh GBR_IR_13_14.img          # the same in Docker
```

`live.py` runs at the speed of the clock. The page has the picture, the keys of the monitor, the car, the bus and a map; it plays the announcements after a click. It comes
with mk4emu and is described in its `NOTES.md`, "Live window".

The car on the bus is the one built into the emulator (`--car ike,bmbt,rad,cdc,gm,lcm,pdc,rls`; telephone and TV are left out, because each adds an entry to the main menu; `--car full` has them. The module `dsp` of mk4emu is not offered). `--monitor 16:9`
makes the monitor a wide one, `--external-sim` runs `vehicle_sim.py` of mk4emu in place of the built-in car, `--no-sim` leaves only the stand-in for cluster and monitor.

Port 8377 (`--port`) serves the page `/`, its WebSocket `/ws`, `GET /status` and `GET /os9` (JSON; processes and modules), `GET /speech.json` (names of the recordings), `GET /frame.png`, `GET /nand.img` and `GET /nvram.bin` (flash and NVSRAM as they are now), and `POST /cmd`.
Requests from other web sites to this port are refused. **The flash image contains firmware:** keep the page on 127.0.0.1, the default of `--bind`. Port 8378 (127.0.0.1) is a
bus port for other programs: `T <ms> <line> <hex>` out, `R <line> <hex>` in. **It does not check where a line comes from:** it carries out the lines of an HTTP POST too, so a web page open in a browser on the same machine might send it commands (tried with a socket, not with a browser). The commands are the capital letters of the lockstep mode;
`D` takes a file name from `--discs`, `X` restarts (with the new disc, if a change is under way), `Z 1|0` pauses, `F 1|0` runs as fast as the host can, `S 1|0` starts and stops `vehicle_sim.py` (only with `--external-sim`).
Settings are saved only by "Switch off and save" (`P 0`) into `<work>/live/`; closing it otherwise is like pulling the plug.
With `live.sh` the bus port can be reached only from inside the container; only the page is published.
This mode depends on the host's clock and date and is not reproducible.

## The flash image

32 MB of 528-byte pages with SmartMedia block numbers, ECC, and a FAT volume with long names. Contents: code and voices from the CD, `*.tib` made
from `tioarch.tar`. The settings `config_def` and the position file `nv_dp_rr` are written by the firmware: `unit_flash.py` boots once
without them and without a disc, switches off with `P 0`, and takes them out of the flash (8 s). Then it sets
`CO_UI_LANGUAGE`, `CO_BOARDNET=10`, `CO_BMBT_WIDESCREEN=0` and the position. `--lang` takes de en fr it es us nl; the menu needs
a voice of its language. `--voices` takes up to four; three are the default, as the unit's updater installs them. The same input gives the same bytes; images are cached under a digest of all inputs, of the scripts
that make them and of the emulator.

`flash_image.py` also builds images of 64 and 128 MB: the menu, the map and the reads of the GB CD were the same as with 32 MB. They have 512 entries in the root directory, 32 MB has 256, so that each copy of the FAT
lies inside one flash block; with a copy across two blocks the software resets the unit about 5 s after the start.

## Memory map

A = exercised by several drivers, B = inferred from one driver, C = storage only.

| Address | What | Conf. |
|---|---|---|
| 00000000 | RAM, 64 MB | A |
| 0A000000, 0A100000 | two SC28L92 DUARTs, interrupt source 31; line 1 = I-Bus; IP2/IP3 = bus idle (high), IP0/IP1 = transmitter done | B |
| 0B000000 | debug board: 16550 console at +62, switches at 4E/5A/7A | B |
| 10000000 | NVSRAM | C |
| FF800000 | display controller, frame interrupt source 8 | A |
| FF904000 | four SPIL UARTs, sources 22, 16, 18, 21; channel 1 = OS console; channel 0 = GPS receiver, whose transmit interrupt comes one byte time after the write | A |
| FF905000 | timer 0 (source 23), 1 MHz counter +248, eight compare units; +000/+008 wheel pulse counter, bit 3 of +000 clears it once; +110 bit 1 = power hold | A |
| FF907000 | ADC, source 27, inputs chosen by nine bits; 0x002 = gyro | B |
| FF908000 | GPIO: bit 1 = power line; +14 bit 0 = reset, active low; pin interrupts, source 10: +8 mode, +C pending, +10 acknowledge, only pin 5 (eject key) is ever raised; the rest is storage | B |
| FFC00000 | ATAPI drive, source 11, with its own DMA registers (+50, +58) | A |
| FFFE6000 | NAND controller with ECC | A |
| FFFEB000 | DMA controller: only the channel at +20..+3B is modelled, and only between RAM and the NAND data port, done at once | A |
| FFFEC000 | interrupt controller | A |
| FF903000 | speech output: DMA channel to an ADPCM decoder, source 12 | B |
| 08000000, 0C000000, FF000000 (APU), FF901000 (I2C), FFFE8000, FFFEA000, FFFEE000 | | C |

What the ATAPI driver demands: DRQ at once after command A0 (it sends the packet 2 us later); +68 bit 0 gates the interrupt, with
it clear the driver polls +70; vendor command FC/55/02 gives the loader state, FC/55/01 the temperature (warning from 86).
An image of more than 449,849 sectors, which a CD cannot have, is presented as a DVD (profile 10, READ DVD STRUCTURE is answered), a smaller one as a CD. With a DVD the driver
starts its block cache at sector 0, with a CD at 16.

## Invented values

- CPU: 60,000,000 instructions per emulated second, cache sizes, PRId. **Emulated times are therefore no measure of a unit's speed.**
- Drive: name, revision "  V01.44", temperature 40, all latencies (3 ms per command, 2 ms + 0.4 ms per sector for a READ; **no seek
  time** unless `--drive-seek` is given), 2.5 s loader movement, 1 s and 3 s for the hand that takes a disc out and puts one in; that a large image is a DVD.
- ADC: known inputs have fixed readings, the values that the software's driver holds at its start (for example 0x012 = 1489, 0x00A = 1695, 0x1A0 = 3475), all others 0x800; `--adc` sets them. That a car gives such values is an assumption.
- Car: 24.6 wheel pulses per metre; the rest value of the gyro. Its scale is not invented: 20.48 ADC steps per degree/s, from 25 mV per degree/s in the positioning software and 12 bits over 5 V.
  Satellite numbers and levels, the altitude of 45 m; the GPS date 2008-12-24 in batch and lockstep runs (live: the host's date); no 1PPS interrupt unless `G pps=on`.
- Track player: acceleration, turn rate and how much it slows down in bends.
- Power: the unit counts as off 100 ms after the software has released the power; the time limits for software that never does; RAM survives a reset.
- Start from the flash: the order of the boot files, their check and the load address 80020000.
- All default values and names of the car modules of `--car`.
- The `*.tib` files are not byte-identical to those of the unit's updater: the header says `Version=v1` (updater: `v0`). No effect was seen, none was looked for. `SwVersion` in
  `nav.tib` is 1000, the version of the update CD, as after the updater was run in the emulator.
- `compunit.tib` and `swl.tib` are composed by hand; a unit's factory data (serial number, production date) are missing.

Not modelled: the sound path after the speech output (clips take their playing time and can be decoded; the rate of 8000 bytes/s, 16 kHz,
is inferred by the author of the emulator from the pitch of the voices, not read from a register; volume and fader do nothing), the traffic receiver. Radio and telephone exist only as frames on the bus, with `--car`. Not drawn: the crosshair, the effect of display registers
404/444. Written but never exercised: run-length picture mode, overlay tiles.

## Measured

`run_disc.py` and the emulator itself; the other tools have their numbers in their sections. Docker Desktop on Windows 11, 24 threads, GCC 14.2,
2026-12-30, the results again with mk4emu v0.1.0 on 2026-12-31. The host times were taken with five runs side by side on a machine busy with other work.

| Run | Result | Reads / sectors | `map` digest | Host time |
|---|---|---|---|---|
| `GBR_IR_13_14.img` (raw), 51.3905,0.1050 | accepted, map, exit 0 | 15 / 944 | `bb0e424a62f5...` | 24 s with the control runs, 15 to 20 s without |
| the same CD as a flat 2048-byte image | the same; `reads.csv` identical | 15 / 944 | `bb0e424a62f5...` | |
| the same, 53.4794,-2.2453 (Manchester; other flash, new controls) | accepted, map, exit 0 | 13 / 816 | `26a316a6c563...` | 30 s |
| `NAV_DB_21729.ISO` (DVD, 4.7 GB), 51.3905,0.1050 | accepted, map, exit 0 | 21 / 1344 | `5dd27d5303c3...` | 27 s |
| `GER_13_14.img`, same place | accepted, grey map, exit 5 | 6 / 368 | `ef3992506b49...` | 6 s |
| `NAV_SW(v32).iso` (the update CD) | reset at 18.1 s, exit 12 | 4 / 240 | | 12 s |
| `none` | no-disc, exit 3 | 0 / 0 | | 12 s |
| `GBR_IR_13_14.img` + patch `0x8028 58` | refused, exit 4 | 1 / 48 | | 12 s |

- Every run ends at 50 s emulated time = 3.0e9 instructions (33.5 s when there is no map, or at the reset).
- The runs of the table, twice from separate work directories: both directories identical, logs and pictures included.
- First 120,000 of the 210,656 sectors of the GB CD: accepted, grey map, exit 5, 4 reads, 63 read errors, `missing_sectors` 90656.
- All reads of these runs come before 33 s emulated time: the map around the car is loaded at start-up, before the map is opened. At the cities of other discs reads go on to 41.4 s.
- Disc change at 52.52,13.40 (Berlin; flash made for that place), lockstep: GB CD (grey map), eject ("No CD/DVD" page), German CD in: 16 reads, as in a run
  with the German CD from power-on (map `4a10ebd45b7b...`), and the same map but for one character of the position text beside it (`24'00` against `24' 0`). Then, while driving at 50 km/h, the BNL CD and back to the German CD:
  each change starts again at sector 16, no read errors. The session (155.5 s, 6 pictures) was run twice with identical results. In live mode such changes were made over HTTP too, last
  with v0.1.0: GB CD, German CD, disc out.
- Three `run_disc.py` processes started together: all exit 0 with identical results, 34 s.
- **Volume identifier patched to `XAV_DB`**: the loader state stays 3, there is no additional drive error, the software reads sectors 16-63 once
  (volume descriptors, `/BIBLIOGR`, `/COPYRIGH`, `/ABSTRACT`, the start of `/CARINET`) and nothing after that, neither `/carindb`
  nor a retry, and shows the "Incorrect CD/DVD" page. The original disc continues 80 ms later with sector 384. Changing the `CD001` signature
  instead (`0x8001 58`) has no effect: the disc is accepted with the same picture.

## Limits and what was not verified

- Nothing was compared with a real unit. Acceptance in the emulator is not acceptance by a drive: copy protection, media type,
  reflectivity and read errors do not exist here. The same holds for an edited database: nothing here says how a burned disc behaves.
- What was tried is in the tables, for `trace_disc.py`, `edit_roundtrip.py` and `drive_route.py` at few places on few discs; their sections have limits of their own.
- `open_main()` counts from the entry it opened last; turning the knob in the main menu by hand breaks that, and so does a reset that the script allowed. When a crash of the software left no complete list of the entries in memory,
  `mk4emu_dep.py` lets it count on the four entries of a unit without `--car`. `open_map()` relies on
  "Map" being the last entry but one of the destination list that can be selected, and `change_scale()` on "Scale" being three detents down in the menu of the map.
  `to_map()` needs `boot_to_menu()` before; without it the picture is the start logo, and no error is raised.
- The stand-in car answers ignition and presence polls only. The unit's request for region and clock (`3B 03 80 14`,
  `3B 05 80 41 ..`) stays unanswered in lockstep mode without `--car`, so no clock is shown.
- The start-up window of the monitor frame was measured in 5 ms steps with one flash image and no other traffic. It lies about 0.15 s later than with an earlier version of the emulator, whose serial ports were faster.
- The live page was checked with scripts over HTTP and WebSocket in Docker on Windows, with v0.1.0 not in a browser; macOS was not tried.
- A disc change was tried with the discs above only, not with a DVD. Removing a disc without the eject key (a fault, not a normal case) is not modelled.
- The CPU core has no test here; the tests of mk4emu compare it with Unicorn.

## Tests

`python -m pytest tests/test_unit_emulator*.py tests/test_mk4emu_dep.py` needs no firmware and no dataset. With uv:
`uv run --with pytest --with-requirements tools/unit_emulator/requirements.txt python -m pytest ...`. The whole suite of the repository, these included: 587 passed (Linux container); without
the package mk4emu 202 passed and 17 skipped. The emulator has tests of its own in its repository.

| File in `tests/` | Covers |
|---|---|
| `test_mk4emu_dep.py` | the pin, the messages when mk4emu is missing or another version, the build in the work directory, the main menu after a crash |
| `test_unit_emulator_files.py` | `flash_image.py`, `unit_firmware.py`, `disc_blocks.py`; needs no mk4emu |
| `test_unit_emulator.py` | contents of the flash, disc patches, `run_disc.py`, and what the stored results need of the emulator: a small MIPS program reads flat, Mode 1 and Mode 2 images through the emulated drive, with patches across sector boundaries, and ejects discs |
| `test_unit_emulator_core.py` | start from the flash, resets, READ commands, `live.py` and its page |
| `test_unit_emulator_trace.py` | `trace_disc.py` |
| `test_unit_emulator_patch.py` | `image_patch.py`, `edit_roundtrip.py` |
| `test_unit_emulator_accept.py` | `unit_disc.py`, `accept_matrix.py`, exit codes of `unit_tool.py` |
| `test_osm_disc_check.py` | `evidence/checks/osm_disc.py` |
| `test_unit_emulator_poi.py` | `poi_route.py`: grey groups and scrolling lists drawn by a stand-in, choosing and spelling an entry, the command line |
| `test_unit_emulator_nav.py` | `drive_route.py`, and of `mk4emu.nav` the speller and the reading of the pages |

Without mk4emu they are skipped, except `test_unit_emulator_files.py` and a part of `test_mk4emu_dep.py`; those that run the emulator also without Linux, make or a C compiler. They use synthetic data and stand-ins for the unit. What needs the real software, the way through the menus and what the pages look like, is
covered only by the measured runs above, not by the tests.
