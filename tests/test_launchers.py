"""The two launchers in `bin/` refuse an older Python before importing `cmuxwork`.

The package uses syntax newer than macOS's own `/usr/bin/python3`, so without
the check an older Python ends in a raw traceback at import time.
"""
import ast
import runpy
import sys
from pathlib import Path

import pytest

BIN = Path(__file__).resolve().parent.parent / "bin"
LAUNCHERS = ["cmux-work", "work-status"]


@pytest.mark.parametrize("name", LAUNCHERS)
def test_launcher_parses_as_python_3_9(name):
    # The check must be able to run on the older Python it refuses.
    ast.parse((BIN / name).read_text(), feature_version=(3, 9))


@pytest.mark.parametrize("name", LAUNCHERS)
def test_version_check_comes_before_the_first_cmuxwork_import(name):
    lines = (BIN / name).read_text().splitlines()
    check = next(i for i, line in enumerate(lines) if "sys.version_info" in line)
    first_import = next(i for i, line in enumerate(lines)
                        if line.startswith(("from cmuxwork", "import cmuxwork")))
    assert check < first_import


@pytest.mark.parametrize("name", LAUNCHERS)
def test_older_python_exits_2_with_one_line(name, monkeypatch, capsys):
    monkeypatch.setattr(sys, "version_info", (3, 9, 6, "final", 0))
    monkeypatch.setattr(sys, "version", "3.9.6 (default) [Clang]")
    monkeypatch.setattr(sys, "executable", "/usr/bin/python3")
    # Were the check missing, `add` alone is only a usage error: nothing runs.
    monkeypatch.setattr(sys, "argv", [name, "add"])
    with pytest.raises(SystemExit) as info:
        runpy.run_path(str(BIN / name), run_name="__main__")
    assert info.value.code == 2
    out = capsys.readouterr()
    assert out.out == ""
    assert out.err == f"{name} needs Python 3.14 or newer; /usr/bin/python3 is 3.9.6\n"
