# 08 - A trip in the emulated unit

Goal: the shortest whole trip in `tools/unit_emulator`: the unmodified V32 software of the RoadRunner unit boots on a disc
image, gets a destination through its own speller, calculates a route and guides a car that drives 1 km. Everything below
was **run in the emulator, not on a unit**; emulated times say nothing about a unit's speed.

## Run it

Needs the tool as in `tools/unit_emulator/README.md` (Linux or its Docker image, with the package mk4emu:
`pip install -r tools/unit_emulator/requirements.txt`), the BMW V32 update CD and the disc `GBR_IR_13_14.img` (CD-ID 21462):

```
python examples/08_unit_emulator/trip.py dataset/GBR_IR_13_14.img
```

`route.png` (map with the route, first manoeuvre) and `end.png` go to `<work>/example_08/`, which git ignores. Exit code 0: route
found, track driven, software still alive. The same with a picture every 10 s, the disc reads and all samples as JSON, and with
expectations that decide the exit code:

```
python tools/unit_emulator/drive_route.py dataset/GBR_IR_13_14.img --country "UNITED KINGDOM" --town DARTFORD \
    --street "SPITAL STREET" --track examples/08_unit_emulator/track_orpington.txt --streets \
    --expect route_km=21 --expect "roads=AUSTIN RD.; POVEREST RD.; CRAY AV."
```

## Output of trip.py

Two runs from separate work directories printed the same.

```
  33.5 s  destination list, 15 reads
 142.2 s  country: 'UNITED KINGDOM', letters turned to: -
 142.2 s  town: 'DARTFORD, KENT', letters turned to: DARTF
 142.2 s  street: 'SPITAL STREET', letters turned to: SPIT
 160.4 s  route: 21 km, 33 reads
 160.4 s      0 m  on: -, next: -
 165.4 s     34 m  on: AUSTIN RD., ORPING, next: -
 169.4 s     78 m  on: AUSTIN RD., ORPING, next: POVEREST RD.
 177.4 s    139 m  on: POVEREST RD., ORPI, next: -
 178.4 s    147 m  on: POVEREST RD., ORPI, next: CRAY AV.
 218.4 s    555 m  on: CRAY AV., ORPINGT, next: -
 219.4 s    564 m  on: CRAY AV., ORPINGT, next: M25 DARTFORD TUN
 262.8 s  end of the track, picture 6a5a8740dbdb, 33 reads
 263.3 s  the software still reacts to the knob
```

Left: emulated time and metres along the track. "on" and "next" are the two lines of text of the guidance page, which the unit
cuts at the edge of the screen: the road it believes it is on and the one after the next manoeuvre. They change where the
track changes roads (corners at 134 m and 550 m), so the unit follows the car on its map.

The pictures show German menus. The example uses a flash image without voices (`silent_flash`), and without a voice of the menu's language
the software falls back to German. `drive_route.py --speech` installs voices: English menus, and the announcements go to the
emulated speech output. The last line of the output checks that the software did not stop.

## The track

`track_orpington.txt`: 13 points of public roads in Orpington, Kent: Austin Road, Poverest Road, Cray Avenue. The roads are those
the unit's own route takes from there. The points are the bends and corners of these roads as `tools/export/export_routable.py`
gives them for the same disc, rounded to 5 decimals (1 m). Any text file with one `lat,lon` per line works; the car starts at
the first point. `drive_route.py --track` also takes a GPX file, with `--replay` at the times recorded in it; `trip.py` reads only the fixed track.

## What it does not show

- One route, one place, 1 km, one destination. Which other names were entered, and which entries of the unit's lists cannot be, is in the
  README of the tool. Nothing was compared with a real unit or with another router.
- The car follows the track, not the instructions. Leave the route and the unit calculates again; that was seen, not studied.
