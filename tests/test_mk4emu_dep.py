"""tools/unit_emulator/mk4emu_dep.py: finding the package mk4emu, its version, and building its binary in the work directory.

The first part runs without mk4emu, with an empty stand-in for the package or one that cannot be imported. The rest is skipped
when mk4emu is not installed.
"""

import os
import re
import shutil
import subprocess
import sys
from pathlib import Path

import pytest

REPO = Path(__file__).resolve().parents[1]
TOOL = REPO / "tools" / "unit_emulator"
INSTALL = "pip install -r tools/unit_emulator/requirements.txt"
IMPORT = f"import sys; sys.path[:0] = [{str(REPO)!r}, {str(TOOL)!r}]; import mk4emu_dep"
STAND_IN = ("COMPUTER = GPS_NAVIGATION = MONITOR_OFF = SETTINGS = 0\nclass EmulatorError(RuntimeError):\n    pass\n"
            "class Unit:\n    main_menu = None\n")                 # what mk4emu_dep.py takes from mk4emu.unit


def pinned_version():
    return re.search(r'^VERSION = "(.+?)"', (TOOL / "mk4emu_dep.py").read_text(encoding="utf-8"), re.MULTILINE).group(1)


def python(package_dir, *args):
    """Python with `package_dir` before the installed packages."""
    environment = {**os.environ, "PYTHONPATH": str(package_dir)}
    return subprocess.run([sys.executable, *map(str, args)], capture_output=True, text=True, cwd=REPO, env=environment)


@pytest.fixture
def no_package(tmp_path):
    (tmp_path / "mk4emu.py").write_text("raise ModuleNotFoundError(\"No module named 'mk4emu'\", name='mk4emu')\n")
    return tmp_path


def test_the_pin():
    """One requirement, a full commit, and the version in its comment is the one that mk4emu_dep.py expects."""
    text = (TOOL / "requirements.txt").read_text(encoding="utf-8")
    lines = [line for line in text.splitlines() if line and not line.startswith("#")]
    assert len(lines) == 1 and re.fullmatch(r"mk4emu @ git\+https://github\.com/karpilin/mk4emu@[0-9a-f]{40}", lines[0])
    assert re.findall(r"mk4emu v(\d+\.\d+\.\d+)", text) == [pinned_version()]


@pytest.mark.parametrize("script", ["evidence/checks/unit_disc.py", "evidence/checks/unit_tool.py", "tools/unit_emulator/accept_matrix.py"])
def test_a_check_cannot_run_without_the_package(no_package, script):
    """77, not 1: a claim must not fail because something is not installed. The runner shows the last line."""
    done = python(no_package, script, "none", "--expect", "no-disc")
    assert done.returncode == 77, done.stderr
    last = done.stdout.splitlines()[-1]
    assert last.startswith("CANNOT RUN: ") and "mk4emu" in last and INSTALL in last and "uv run --with-requirements" in last


@pytest.mark.parametrize("script", ["evidence/checks/unit_disc.py", "evidence/checks/unit_tool.py", "tools/unit_emulator/accept_matrix.py"])
def test_a_check_cannot_run_with_a_version_that_lacks_a_name(tmp_path, script):
    (tmp_path / "mk4emu").mkdir()
    (tmp_path / "mk4emu" / "__init__.py").write_text("SOURCES = None\n__version__ = '0.0.9'\n")
    unit = tmp_path / "mk4emu" / "unit.py"
    for text, name in (("", "COMPUTER"), (STAND_IN, "Read")):            # of mk4emu_dep.py, and of the modules after it
        unit.write_text(text)
        done = python(tmp_path, script, "none", "--expect", "no-disc")
        last = done.stdout.splitlines()[-1]
        assert done.returncode == 77 and last.startswith(f"CANNOT RUN: cannot import name '{name}' from 'mk4emu.unit'")
        assert "WARNING: mk4emu 0.0.9 is installed" in done.stderr and INSTALL in done.stderr


@pytest.mark.parametrize("script", ["run_disc.py", "trace_disc.py", "drive_route.py", "edit_roundtrip.py", "image_patch.py",
                                    "unit_flash.py", "live.py", "../../examples/08_unit_emulator/trip.py"])
def test_a_tool_says_what_to_install(no_package, script):
    done = python(no_package, TOOL / script, "none")
    assert done.returncode == 1 and INSTALL in done.stderr.splitlines()[-1]


@pytest.mark.parametrize("version, warned", [(None, False), ("0.0.9", True)])
def test_another_version_is_reported(tmp_path, version, warned):
    (tmp_path / "mk4emu").mkdir()
    (tmp_path / "mk4emu" / "__init__.py").write_text(f"SOURCES = None\n__version__ = {version or pinned_version()!r}\n")
    (tmp_path / "mk4emu" / "unit.py").write_text(STAND_IN)
    done = python(tmp_path, "-c", IMPORT)
    assert done.returncode == 0 and done.stdout == ""
    if warned:
        assert done.stderr.startswith("WARNING: mk4emu 0.0.9 is installed") and pinned_version() in done.stderr and INSTALL in done.stderr
    else:
        assert done.stderr == ""


@pytest.fixture
def dep(monkeypatch):
    """The module, with no binary named in the environment."""
    pytest.importorskip("mk4emu", reason="needs the package mk4emu: " + INSTALL)
    monkeypatch.syspath_prepend(str(TOOL))
    import mk4emu_dep
    for name in mk4emu_dep.GIVEN:
        monkeypatch.setenv(name, "")             # and what build() sets is taken back
    return mk4emu_dep


def test_the_main_menu_of_a_software_that_crashed_early(dep, monkeypatch):
    """No process that holds the list of the entries, no list in its memory, or an unfinished one: "GPS navigation" is one detent away."""
    from mk4emu import unit
    table = b"".join(b"\0\0\0%c\1\1\0\0...." % n for n in range(11, 23))
    places = b"".join(n.to_bytes(4, "big", signed=True) for n in (0, 2, -1, 4, -1, -1, -1, -1, -1, -1, 10, 11))    # with a telephone
    u = unit.Unit.__new__(unit.Unit)
    u._main_item, turned = unit.COMPUTER, []
    monkeypatch.setattr(u, "menu", lambda: None, raising=False)
    for name in ("settle", "push"):
        monkeypatch.setattr(u, name, lambda: None, raising=False)
    monkeypatch.setattr(u, "turn", turned.append, raising=False)
    monkeypatch.setattr(u, "ps", lambda: [{"name": "device_dialog", "data": 64}], raising=False)
    monkeypatch.setattr(u, "mem", lambda address, size: places + table, raising=False)
    assert u.main_menu() == [unit.COMPUTER, unit.GPS_NAVIGATION, unit.TELEPHONE, unit.MONITOR_OFF, unit.SETTINGS]
    for memory in (bytes(100), b"\xff" * 48 + table):
        monkeypatch.setattr(u, "mem", lambda address, size: memory)
        assert u.main_menu() == u.main_menu(grey=False) == [unit.COMPUTER, unit.GPS_NAVIGATION, unit.MONITOR_OFF, unit.SETTINGS]
    monkeypatch.setattr(u, "ps", lambda: [])
    u.open_main(unit.GPS_NAVIGATION)
    assert turned == [1]


# ---------------------------------------------------------------- the binary
@pytest.fixture
def small(dep, tmp_path, monkeypatch):
    """Sources that are "built" in no time, by a Makefile that adds a line to the file `made`."""
    if not shutil.which("make"):
        pytest.skip("there is no make")
    sources = tmp_path / "sources"
    sources.mkdir()
    (sources / "main.c").write_text("one")
    (sources / "Makefile").write_text(f"mk4emu: main.c\n\techo made >> {tmp_path}/made\n\tsleep 0.5\n\tcp main.c mk4emu\n")
    monkeypatch.setattr(dep, "SOURCES", sources)
    return sources


def test_build_in_the_work_directory(dep, tmp_path):
    """The real sources. Nothing appears in the package, and mk4emu.unit finds the binary."""
    if not sys.platform.startswith("linux") or not shutil.which("make") or not shutil.which("cc"):
        pytest.skip("needs Linux, make and a C compiler")
    from mk4emu.unit import emulator_path

    def package():
        return {p: p.stat().st_mtime_ns for p in Path(dep.SOURCES).iterdir() if p.name != "__pycache__"}

    before = package()
    binary = dep.build(tmp_path / "work")
    assert package() == before
    assert re.fullmatch(rf"mk4emu-{re.escape(pinned_version())}-[0-9a-f]{{12}}", binary.parent.name) and binary.parent.parent == tmp_path / "work"
    assert emulator_path() == binary and os.environ["MK4EMU_BIN"] == str(binary)
    assert subprocess.run([str(binary)], capture_output=True).returncode == 2          # usage: it runs
    assert not list((tmp_path / "work").glob("*.part"))


def test_build_once_for_the_same_sources(dep, small, tmp_path, monkeypatch):
    first = dep.build(tmp_path)
    monkeypatch.setenv("MK4EMU_BIN", "")
    assert dep.build(tmp_path) == first and (tmp_path / "made").read_text() == "made\n"
    (small / "main.c").write_text("two")
    monkeypatch.setenv("MK4EMU_BIN", "")
    second = dep.build(tmp_path)
    assert second != first and (first.read_text(), second.read_text()) == ("one", "two")


def test_checks_that_start_together_build_once(dep, small, tmp_path):
    if not sys.platform.startswith("linux"):
        pytest.skip("the lock needs Linux")
    code = f"{IMPORT}; mk4emu_dep.SOURCES = {str(small)!r}; from pathlib import Path; print(mk4emu_dep.build(Path({str(tmp_path / 'work')!r})))"
    started = [subprocess.Popen([sys.executable, "-c", code], stdout=subprocess.PIPE, text=True) for _ in range(4)]
    printed = {p.communicate()[0] for p in started}
    assert len(printed) == 1 and Path(printed.pop().strip()).read_text() == "one" and not any(p.returncode for p in started)
    assert (tmp_path / "made").read_text() == "made\n"


def test_what_an_interrupted_build_left_is_not_used(dep, small, tmp_path, monkeypatch):
    folder = dep.build(tmp_path).parent
    monkeypatch.setenv("MK4EMU_BIN", "")
    (folder / "mk4emu").unlink()
    part = folder.with_name(folder.name + ".part")
    part.mkdir()
    (part / "mk4emu").write_text("half")
    assert dep.build(tmp_path).read_text() == "one" and not part.exists()


@pytest.mark.parametrize("name", ["MK4EMU_BIN", "OCUE_EMU"])
def test_a_given_binary_is_taken_as_it_is(dep, tmp_path, monkeypatch, name):
    from mk4emu.unit import emulator_path
    monkeypatch.setattr(dep.subprocess, "run", lambda *a, **k: pytest.fail("make was called"))
    given = tmp_path / "given"
    given.write_bytes(b"")
    monkeypatch.setenv(name, str(given))
    assert dep.build(tmp_path / "work") == emulator_path() == given and not (tmp_path / "work").exists()
    monkeypatch.setenv(name, str(tmp_path / "none"))
    with pytest.raises(dep.EmulatorError, match=f"{name}=.*none: no such file"):
        dep.build(tmp_path)


def test_the_newer_name_goes_first(dep, tmp_path, monkeypatch):
    for name in dep.GIVEN:
        (tmp_path / name).write_bytes(b"")
        monkeypatch.setenv(name, str(tmp_path / name))
    assert dep.build(tmp_path).name == "MK4EMU_BIN"


def test_no_make(dep, tmp_path, monkeypatch):
    monkeypatch.setenv("PATH", str(tmp_path))
    with pytest.raises(dep.EmulatorError, match="cannot be built .make and a C compiler are needed"):
        dep.build(tmp_path / "work")
    assert not os.environ["MK4EMU_BIN"]


def test_a_build_that_fails(dep, small, tmp_path):
    """No compiler looks like this too. The message is one line, and the next call tries again."""
    good = (small / "Makefile").read_text()
    (small / "Makefile").write_text("mk4emu:\n\t@echo 'cc: not found'\n\t@echo half > mk4emu\n\t@exit 127\n")
    for _ in range(2):
        with pytest.raises(dep.EmulatorError, match=r"make failed for mk4emu \(a C compiler is needed\): .*cc: not found \| .*127") as e:
            dep.build(tmp_path)
        assert "\n" not in str(e.value) and not os.environ["MK4EMU_BIN"]
    (small / "Makefile").write_text(good)
    assert dep.build(tmp_path).read_text() == "one"


def test_a_work_directory_that_cannot_be_made(dep, tmp_path):
    (tmp_path / "file").write_bytes(b"")
    with pytest.raises(dep.EmulatorError, match="work directory .* cannot be written"):
        dep.build(tmp_path / "file" / "work")
