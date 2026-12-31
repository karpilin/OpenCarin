# What the V32 software does with a disc, run in the emulator

> **Status (registry): FW-0073 to FW-0106, all `verified` as runs in the emulator, on DB-REL 34 discs only.** Nothing here was
> compared with a real unit. A statement without a claim id comes from the README of the tool or a command of section 7 and says so.

## 1. How the results were obtained

[`tools/unit_emulator`](../../tools/unit_emulator/README.md) runs the unmodified V32 software of the RoadRunner (BMWC01S, from
`NAV_SW(v32).iso`) from power-on to the map, a route and its guidance, with a disc image in the drive. The emulator is [mk4emu](https://github.com/karpilin/mk4emu), a project of its own. The tools around it change single
bytes of the image while they are read, log what the software asks the database for, work the knob, and compare pictures by digest. Texts
on the screen were read by eye once. The [`07_firmware_emulator`](../../examples/07_firmware_emulator) of the older chapters is something
else: it executes single functions.

The machine around the software was inferred from its drivers, and some values are invented, among them the speed of the processor, the
drive latencies and the car's sensors; the README of the tool lists them. So emulated times say nothing about a unit, and an accepted image says
nothing about a burned disc: medium, copy protection and read errors do not exist here. The emulated drive goes by the size of the image: above what a CD can hold it
reports a DVD, else a CD. The checks of the claims were run with mk4emu v0.1.0. Other numbers, here and in the notes of the claims, can come from the version just before it or, where that is said, from an earlier one (README of the tool, "Stored numbers"). Where no place is named, the car stands at 51.3905,0.1050 (St Mary Cray, Kent) for 21462 and 21729, and for the
other discs at a city inside their coverage, which the commands of the claim give. The CD is 21462 (`/carindb`, unit 2048), the DVD 21729 (`DB_0` + `DB_1`, unit 512), unless another disc is named.

## 2. What the software requires before it accepts a disc

"Refused" is the page "Incorrect CD/DVD". Only what is named was changed, the rest of the disc was the original.

| What | Result | Claim |
|---|---|---|
| Volume identifier | must begin with `NAV_DB`. Otherwise refused, the superblock is not read. `NAV_DBX` is as good as the original | FW-0073 |
| Volume set identifier (primary volume descriptor, offset 190) | on a CD it must begin with `CARIN`. Otherwise refused, the database is not read (21462, 21425). The DVDs 21729 and 21730 do not need it; it seems to depend on the medium the drive reports, which here follows from the size of the image (notes of the claim) | FW-0089 |
| `/BIBLIOGR`, `BSW-REL` and `DB-REL` | accepted when a `BSW-REL` value, cut at the first `.`, is `11`, or when `DB-REL` is 14 or 32; refused with 13 or 33 and no `11`. `10` alone is not enough | FW-0074 |
| `/BIBLIOGR` missing | not the page "Incorrect CD/DVD", but the superblock is not read: a wait note (CDs 21462, 21425), the list "Destination input" (DVDs 21729, 21730) | FW-0075 |
| `CD-ID` in `/BIBLIOGR` | no influence up to the map (21462, a flash that never saw a disc) | FW-0076 |
| `/ABSTRACT`, `/COPYRIGH`, `/CARINET` | may be missing (21462) | FW-0077 |
| `/CARINET`, if present: first 4 bytes, the `BLOCK_ID` | refused with sector number 1 or with zero, accepted with sector number 0 and length 1 or 2. With length 255 the DVD is accepted, and on the CD the software resets the unit after 3 reads, again and again (notes of the claim) | FW-0078 |
| `/carindb` (CD), `/DB/DB_0` (DVD) | without it refused (21462, 21729) | section 7, no claim |
| `/DB/DB_1` | without it the DVDs 21729 and 21730 are accepted and the map is empty | FW-0082 |
| Superblock `+0x2C` | refused when it names another sector unit than the disc has: 512 on a CD of unit 2048, 2048 on a DVD of unit 512. 0 is accepted on CD 21462 and refused on DVD 21729 (notes of the claim) | FW-0081 |
| Superblock `+0x22` (sub-revision) | never refused, see below | FW-0079, FW-0080 |

The text of `/BIBLIOGR` is a gate only. FW-0074 changed it on a DB-REL 34 database, so it does not show that a database of another DB-REL can
be read. The `DB-REL` in the superblock (`+0x1A`) is not a gate: on the CD 17 gives an accepted disc with an empty map, and 23 the pictures and
reads of the original (section 7, no claim).

**The software keeps a file about the disc** in its flash (`/compunit/nav/data/db_info`, 492 bytes, the CD-ID first), written after it has accepted one. In 15 runs (a new flash, one that
had seen CD 21462 and one that had seen CD 21425; five discs, among them copies of 21462 with another CD-ID or `+0x22`) every disc was accepted after a power cycle, with the same reads for all three flashes. But
when an edited copy with the same `CD-ID` is put in **while the unit is on**, the software makes 2 reads (112 sectors) and shows the old map; with another `CD-ID` it reads the database again and the map is a mixture of old and new.
After a power cycle the edit is shown (once each, CD 21462; README of the tool, "Power, reset and disc change"; no claim).

**`+0x22` selects a field width, and a wrong value is not refused.** 8 makes the software decode section 6 of packed `0x00` tiles with 14 bits and 9 with 16 bits,
on discs of either sector unit (six discs, FW-0079). A value that does not fit the disc can crash the database processes, depending on the place:
CD 21462 with 9 is accepted without a crash in Kent and stops at the wait note in Dublin; DVD 21729 with 8 crashes a process and still draws a map
(FW-0080). On CD 21440 in Paris the software resets the unit after the crash (notes of FW-0080). So neither the list nor a normal map proves that this field is right.

## 3. What the software reads

**Up to the map.** Block types in the order of the first request for a whole block (FW-0083); looks at a block header alone, and what follows
the superblock in its 2048-byte read, are not counted. `0x08` and `0x09` appear twice, first for the layer of the `0x00`
tiles, then for that of the `0x16` tiles:

| Disc | Order |
|---|---|
| CD 21462 | `12 07 08 09 00 0B 08 09 16 0A` |
| DVD 21729 | `12 07 08 09 1B 00 1A 0B 08 09 16 0A` |

A small disc with a newly written database gives `12 07 08 09 00 0B 0A 08 09 16` (FW-0091; [`carindb/14-osm-disc.md`](../carindb/14-osm-disc.md)).

These are requests of the module `db_bh_read`. The drive delivers more, because the software reads 64 sectors at a time; types such as
`0x01`, `0x06`, `0x0D` and `0x13` were delivered and not asked for (FW-0083, notes). `0x1B` and `0x1A` are not a matter of CD against DVD: with record 8 of the `0x07` layer
directory, the pointer to the `0x1B` block, set to zero the DVD gave the order of the CD and the same map (once, notes of FW-0083).

**When the scale changes.** The map starts at 1 km with layer `0x16` (FW-0084, notes). After one change from there the software asks for the `0x08` grid, the `0x09`
cell and the tiles of these layers, the same on both discs:

| Scale | Area layer | Claim |
|---|---|---|
| 2 km | `0x15` | section 7, no claim |
| 5 km | `0x15` | FW-0084 |
| 10 km | `0x1C` | FW-0084 |
| 20 km | `0x14` and `0x1C` | section 7, no claim |
| 50 km | `0x14` | FW-0084 |
| 100 km, 200 km | `0x1D` | FW-0084 |
| 500 km | `0x1E` | FW-0084 |
| 1000 km | `0x1E` | section 7, no claim |

At 500 m and finer it asks for `0x00`, `0x06` and `0x10` tiles and for no area layer. Blocks that are in
memory are presumably not asked for again (not tested), so this is not the list of what is drawn: with a damaged `0x16` tile the 100 m picture changes as well. The road tiles `0x01` to `0x03`
were not asked for in any of these runs, in which no route was calculated (all three: README of the tool, no claim).

## 4. What the software draws from edited blocks

The edits were made with this project's code and laid over the image. The tiles are the `0x00` and `0x16` tiles at the start position.

| Edit | Drawn on CD 21462 and DVD 21729 | Claim |
|---|---|---|
| `0x00` tile only decoded and packed again; the bytes on the disc differ | the same pictures | FW-0085 |
| street or place renamed, same length | the new name | FW-0085 |
| street segment added that the disc does not have | the new street | FW-0085 |
| area moved by 801 m | the area at the new place; on the DVD its label is no longer drawn, cause unknown | FW-0085 |

The disc reads were those of the original and no process failed. A name must be changed in every tile that holds it: changed only in the tile
under the car, the CD's label kept the old name (FW-0085, notes). The edited packed `0x16` blocks of the CD come from `encode_type14_16`
(`carin/parser/cf1/encoder_14.py`), which gives back the original bits of every packed scale layer block of CD 21462 (FW-0086). It changes field values
of an existing block; it does not build a new one. New blocks, all of them plain, are the subject of [`carindb/14-osm-disc.md`](../carindb/14-osm-disc.md): the software draws them (FW-0092).

Only drawing was looked at. Blocks that point into a changed tile were not updated, so address search and routes on these edits are untested.

**Damaged blocks** (one tile and one value each, FW-0087):

| Damage | What happens |
|---|---|
| `BLOCK_ID` of a `0x16` tile, upper 16 of the 24 bits of the sector number wrong (0xFFFF) | the tile is left out of the map, no retry, no exception |
| decoded length of a packed `0x00` tile | processor exception in `dbq` when the scale changes to 100 m; the 1 km map is complete, the 100 m map lacks streets |
| vertex count 0xFFFF in the section descriptor of the `0x16` tile (CD) | exception in `dbq`, the start-up picture stays, the keys have no effect |
| section 1 offset 0xFFF0 in the same descriptor (CD) | exception in `dbq`, the menus work, the map lacks tiles |

## 5. Destination, route and guidance

Spital Street in Dartford, entered letter by letter through the software's speller, is found on both discs. From 51.3906,0.1044 the software shows a route
of 21 km (CD) and 22 km (DVD). While the car drives 1 km of Austin Road, Poverest Road and Cray Avenue, the guidance page names these three roads in
this order (FW-0088). The car follows a track, not the instructions, and the track is geometry of the CD itself, so this shows that the software places
the car on the disc's roads, not that the roads are right.

On a disc with a newly written database destination entry and guidance work as well (FW-0093, FW-0094). There the software also shows a route to a street that no
road joins to the others (FW-0095). On such discs it obeys banned turns, closed passages, private and one-way streets (FW-0099 to FW-0102) and takes house numbers
(FW-0103) and several towns (FW-0104).

A distance alone is no route: with the car in Berlin and the British CD the page shows 926 km to Dartford and no manoeuvre within 60 s
(section 7, no claim). Other names, discs and trips, with the disc reads per phase, are in the README of the tool. A runnable trip is
[`examples/08_unit_emulator`](../../examples/08_unit_emulator/README.md).

## 6. Older statements these runs touch

| Statement | Outcome |
|---|---|
| [`03-firmware-provenance.md`](03-firmware-provenance.md) §5, points 2 to 4 (FW-0068, FW-0070, FW-0071: read, `partial`) | confirmed: `NAV_DB`, the `DB-REL` limits 14 and 33, the value 11 cut at the `.`, no influence of the `CD-ID` at a start with a flash that never saw a disc (FW-0073, FW-0074, FW-0076). When the disc is changed while the unit is on, the `CD-ID` does matter (section 2; notes of FW-0076), so there is a comparison outside the code read for FW-0071 |
| same place: a missing bibliographic file gives error 5, like a rejected one | refined: the superblock is not read in either case, but the pages differ (FW-0074, FW-0075) |
| same place, "Not found": what the sender of message 8 does with error 5 or 6 | partly answered by the pages of section 2. The error numbers were not observed. With a flash that had seen another disc nothing was refused in the runs of section 2 (no claim); an older edition was not tried (FW-0069) |
| `03-firmware-provenance.md` §2: RR release `1000` "probably matches `BSW-REL 10`" | contradicted: `10` alone is refused, `11` lets the disc in (FW-0074) |
| `03-firmware-provenance.md` §1: the RR reads DVD-9 | added: in the emulator the V32 software also accepts and draws images of the 2013/14 CDs with one `/carindb`, such as 21462 (FW-0079, FW-0083). This says nothing about the medium: the emulated drive reports a CD or a DVD by the size of the image alone |
| [`01-architecture.md`](../carindb/01-architecture.md) §3.1 and [`09-known-discs.md`](../carindb/09-known-discs.md): `+0x2C` is the sector unit or a `BLOCK_ID`, no firmware reader known (ARCH-0085) | refined: the software reacts to the field and refuses a value that names another unit; 0 passes on CD 21462 (FW-0081). A module that loads it is `db_bh_read`, at module offset `0x42F0`; it takes 0x0800 when the field is 0 (seen in the debugger on CD 21462; README of the tool, "Debugging", no claim) |
| `01-architecture.md` §3.1: not shown that the buffer with `+0x22` is the superblock (FW-0011) | supported: `db_bh_read` reads 8 and then 2048 bytes at offset 0 of the database (FW-0083, notes), and the superblock's `+0x22` takes effect (FW-0079). Stopped at the load (`db_bh_read+0x23C0`) on CD 21462, the buffer holds the superblock (README of the tool, "Debugging", no claim) |
| [`04-cf1-codec.md`](../carindb/04-cf1-codec.md) §9.11.7 (CODEC-0013) and `09-known-discs.md`, "The `< 9` branch": sub-revision or sector unit selects the widths | answered for section 6 of `0x00` in the V32 software: the sub-revision (FW-0079). The `0x0E` width was not looked at |
| [`02-geo.md`](../carindb/02-geo.md) §7.3: coarsest area layer with `50 * param 1 <= scale` (GEO-0016) | if the unit is metres on the screen, it fits all claimed scales except 200 km, where it gives `0x1E` and the software takes `0x1D` (FW-0084); 20 km gives `0x14`, and `0x1C` is asked for as well |
| `02-geo.md` §8.4: one area layer per zoom (GEO-0029) | supported by the requests at the scales of FW-0084; at 20 km two layers are asked for |
| [`06-objectives-roadmap.md`](../carindb/06-objectives-roadmap.md) §D item 14 and [`11-writer-design.md`](../carindb/11-writer-design.md) §3: no encoder for packed `0x14`-`0x16`, `0x1C`-`0x1E` | out of date for changed values in an existing block (FW-0086); still true for a new block and for the Rust tools (CODEC-0028) |

## 7. Commands

The commands of the claims are in `evidence/claims/firmware.toml`. They need Linux, make, a C compiler, the update CD and the image, and fetch mk4emu with git. The measurements without a claim:

```sh
REQ=tools/unit_emulator/requirements.txt
uv run --with-requirements $REQ python evidence/checks/unit_disc.py dataset/GBR_IR_13_14.img --patch-file @SUPERBLOCK:0x1A=0011 --expect accepted --expect-map no
uv run --with-requirements $REQ python evidence/checks/unit_disc.py dataset/GBR_IR_13_14.img --patch-file @SUPERBLOCK:0x1A=0017 --expect accepted --expect-same-as-unpatched
uv run --with-requirements $REQ python evidence/checks/unit_disc.py dataset/GBR_IR_13_14.img --rename /carindb=xarindb --expect refused
uv run --with-requirements $REQ python evidence/checks/unit_disc.py dataset/NAV_DB_21729.ISO --rename /DB/DB_0=XB_0 --expect refused
# scale:1 = 2 km, scale:4 = 20 km, scale:9 = 1000 km; the same with dataset/NAV_DB_21729.ISO
uv run --with-requirements $REQ python evidence/checks/unit_tool.py trace_disc.py dataset/GBR_IR_13_14.img --step scale:1 --expect '1=08 09 15'
uv run --with-requirements $REQ python evidence/checks/unit_tool.py trace_disc.py dataset/GBR_IR_13_14.img --step scale:4 --expect '1=08 09 14 1C'
uv run --with-requirements $REQ python evidence/checks/unit_tool.py trace_disc.py dataset/GBR_IR_13_14.img --step scale:9 --expect '1=08 09 1E'
uv run --with-requirements $REQ python evidence/checks/unit_tool.py drive_route.py dataset/GBR_IR_13_14.img --pos 52.52,13.40 \
    --country 'UNITED KINGDOM' --town DARTFORD --expect result=no-route --expect route_km=926
```

## 8. Open

- Everything about a real unit, a burned disc and other software versions.
- Discs with another DB-REL than 34, and a DB-REL 34 CD with unit 512 (the 2007 Master CD of `09-known-discs.md`).
- A flash that already knows another disc: does an older edition of the same disc matter (FW-0069)? Tried so far only with CDs 21462 and 21425 of DB-REL 34 and copies of 21462 (section 2); with DVDs not at all.
- How the software decides, when a disc is changed while the unit is on, that the old data still hold: the `CD-ID` matters, whether it is all is not known.
- Why a wrong `+0x22` crashes at some places and not at others, and the `0x0E` width it selects.
- Why 20 km takes two area layers and 200 km takes `0x1D`; the code that chooses was not followed at run time.
- Which block types a route calculation asks for. The traces of section 3 calculated no route.
- Address search, house numbers and routes on an edited disc; names of another length; new packed blocks, and new or moved blocks on an original disc.
- House numbers, points of interest, route options and traffic messages on any disc.
