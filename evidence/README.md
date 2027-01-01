# Evidence registry

The single source of truth for what this project knows about CARiN databases and the
navigation firmware. Prose in `docs/` explains; this registry **decides**. A statement is only
`verified` when a command in the registry reproduces it.

## Claim file format

One TOML file per area in `claims/` (`architecture`, `geo`, `road`, `codec`, `tmc`, `firmware`).
Each `[[claim]]` table:

| key | type | meaning |
|---|---|---|
| `id` | string | stable ID: `<AREA>-<NNNN>`, never reused (e.g. `GEO-0007`); the area is the file name in capitals or its short form (`architecture` → `ARCH`, `firmware` → `FW`) |
| `statement` | string | one falsifiable sentence, in English |
| `status` | enum | `verified`, `partial`, `unknown`, `hypothesis`, `refuted` (see below) |
| `scope.discs` | list of strings | CD-IDs the claim was checked on (see `docs/carindb/09-known-discs.md`) |
| `scope.db_rel` | list of ints | DB-REL values covered |
| `scope.units` | list of strings | `cc93`, `roadrunner`, `mk3`, or empty for pure disc data |
| `docs` | list of strings | `path#anchor` of the prose that explains the claim |
| `source` | string | where the claim first came from (`own`, `issue #N`, `PR #N`, `QGIS_VDO`, ...) |
| `notes` | string | optional caveats |
| `[[claim.evidence]]` | table list | proof, see below |

### Evidence entries

`kind = "check"`: a command that must exit 0 on a clean checkout with the dataset present.

| key | meaning |
|---|---|
| `cmd` | shell command, run from the repo root |
| `needs` | list of dataset files it reads (relative to `dataset/`), so the runner can skip if absent |
| `timeout_s` | optional |
| `disc` | optional CD-ID (digits) the check covers, e.g. `"21734"`. Needed when the image file name does not contain the CD-ID (`High_2019_WE_SC_SL.bin` is CD-ID 21734). Without it the runner falls back to matching the CD-ID as a substring of the `needs` file names |

Exit codes of a check: 0 is `passed`, 77 is `skipped`, everything else is `failed`. A check that runs longer than
`timeout_s` (default 600) is `timeout`; `error` means that the shell could not be started. 77 means "cannot run here" (as
in automake). It is for what `needs` cannot express, such as Linux or a C compiler. Dataset files belong in `needs`; a
check may also use 77 when it finds one missing itself. The check prints the reason as its last line; the runner shows it
in the progress line and stores it as `skipped_reason` in `status.json`, as it does for a missing `needs` file. A skipped
check is no proof: a `verified` claim with only skipped checks is still listed by `evidence check` ("no passing check (all
skipped)"). A mistyped path in `cmd` can end as `skipped` too, so run a new claim once on a machine that has everything
and see it pass. Never use 77 for a check that ran and did not hold, and never exit with a count of failures (333 arrives
as 77).

`kind = "firmware"`: a pointer into a real binary, never into hand-disassembled text.

| key | meaning |
|---|---|
| `binary` | file name in `firmware_extracted/` or the module extracted from `NAV_SW(v32).iso` |
| `sha256` | hash of that binary |
| `address` | address(es) in Ghidra's listing |
| `what` | what the instruction sequence shows |

`kind = "external"`: a contributor observation nobody here re-ran. Cannot carry `verified`. Keys: `ref` (free text: issue/PR, contributor, disc, doc section) and optional `url`.

### Status rules

- `verified`: at least one `check` evidence that passed on the last run, on every disc in `scope.discs` (a disc is covered by a passing check whose `disc` equals it, or, when `disc` is absent, whose `needs` file name contains it).
- `partial`: structure known, meaning not; or verified on fewer discs than the claim is stated for.
- `hypothesis`: plausible, no proof. Never build on it.
- `unknown`: explicitly not determined.
- `refuted`: proven false. Keep the claim with the evidence that killed it.
- A claim resting only on firmware text read by hand, on CC-93 alone, or on a contributor's word
  is at most `partial`.
- Scope is part of the claim: a statement verified on DB-REL 34 DVDs says nothing about DB-REL 22/26
  until a check passes there.

## Runner

`tools/evidence` (Rust) runs the checks, writes `evidence/status.json` and fails if a `verified` claim has no
passing check. Identical commands run once and their result is shared by every claim that lists them (the
disc scans are the expensive ones). Default is `--jobs 1`: the disc scans are memory and I/O heavy.

The heavy disc checks are the Rust subcommands of `tools/discverify` (`layout`, `system-blocks`, `frame-poi`, `subrel`,
`tmc-index`, `tmc-locations`, `oracle-type00`, `oracle-scale-layers`, `tile00-relayout`, `road-0e-links`,
`house-numbers`; see `tools/discverify/README.md`); none of the disc scans runs longer than about 20 s. ROAD-0064 to ROAD-0067 share two Python scans of 2 to 3 minutes each (`checks/road_chains.py`). ROAD-0068 to ROAD-0071 share two of 2 and 3 minutes (`checks/far_lines.py`). Build both tools once:

```
cargo build --release --manifest-path tools/evidence/Cargo.toml
cargo build --release --manifest-path tools/discverify/Cargo.toml
CARIN_DATASET=$PWD/dataset tools/evidence/target/release/evidence run
tools/evidence/target/release/evidence check
tools/evidence/target/release/evidence report --out docs/evidence --html docs/site/evidence.html --status-html docs/site/status.html
```

The emulator checks (`checks/unit_disc.py`, `checks/unit_tool.py`, `checks/osm_disc.py`; FW-0073 to FW-0117) are slower. FW-0073 to FW-0088: 80 commands of 4 s to about
90 s each with `--jobs 6`, 38 minutes in sum, and `run --only FW --jobs 6` took 7 minutes (24 threads shared with other work,
caches filled). With the default of one job expect that sum. FW-0089 to FW-0095 add 14 commands of 4 s to 100 s, 7 minutes with one job, FW-0096 to FW-0106 another 31 of 6 s to 3 minutes, 10 minutes with one job, FW-0107 to FW-0113 another 22 of 8 s to 3 minutes, 9 minutes with one job, FW-0114 to FW-0116 share one that runs 17 discs, 4 at a time, in 2 to 3 minutes, FW-0117 runs three discs in about a minute; FW-0107 to FW-0113 build maps with points of interest and need Python 3.11. They need Linux, make, a C compiler and `NAV_SW(v32).iso`; without these they are skipped.
They also need the package mk4emu, which `uv run --with-requirements tools/unit_emulator/requirements.txt` in their commands fetches from
GitHub with git; when uv cannot fetch it, the checks are `failed`, not skipped, and the reason is only in
`output_tail` of `status.json`. To leave them out, run the other areas with `--only`.
