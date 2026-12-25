"""tools/mutate.py says which mutants a test selection notices, and puts the files back.

The tool is how a behaviour is proved to be pinned: break it, and a test must fail. Its
worst failure is the quiet one. A mutant whose pattern never matched, or a tool that printed
nothing at all, looks exactly like "no survivors", and that is the false proof the tool exists
to prevent. So this runs it against a two-file repo made on the spot, where what each mutant
should do is known: one breaks something a test checks, one breaks something nothing checks,
one names a pattern that is not there.
"""

from __future__ import annotations

import json
import subprocess
import sys
from pathlib import Path

TOOL = Path(__file__).resolve().parent.parent / "tools" / "mutate.py"

SOURCE = (
    "def double(n):\n"
    "    return n * 2\n"
    "\n"
    "\n"
    "def label(n):\n"
    "    return 'big' if n > 10 else 'small'\n"
)
TEST = (
    "from reefarr import mod\n"
    "\n"
    "\n"
    "def test_double():\n"
    "    assert mod.double(3) == 6\n"
)
SPEC = {
    "file": "reefarr/mod.py",
    "tests": ["tests/test_mod.py"],
    "mutants": [
        {"name": "double is triple", "old": "return n * 2", "new": "return n * 3"},
        {"name": "label's threshold moves", "old": "n > 10", "new": "n > 11"},
        {"name": "a pattern that is not there", "old": "return n * 99", "new": "return n"},
    ],
}


def _repo(tmp_path: Path, newline: str = "\n") -> Path:
    (tmp_path / "reefarr").mkdir()
    (tmp_path / "tests").mkdir()
    (tmp_path / "reefarr" / "__init__.py").write_bytes(b"")
    (tmp_path / "reefarr" / "mod.py").write_bytes(SOURCE.replace("\n", newline).encode())
    (tmp_path / "tests" / "test_mod.py").write_bytes(TEST.encode())
    (tmp_path / "spec.json").write_text(json.dumps(SPEC), encoding="utf-8")
    return tmp_path


def _run(cwd: Path, spec: Path | str = "spec.json") -> subprocess.CompletedProcess:
    return subprocess.run([sys.executable, str(TOOL), str(spec)], cwd=cwd, capture_output=True,
                          text=True, timeout=120)


def test_it_names_what_the_tests_notice_and_what_they_do_not(tmp_path):
    repo = _repo(tmp_path)

    done = _run(repo)

    assert done.returncode == 0, done.stderr
    lines = done.stdout.splitlines()
    assert any(line.startswith("[killed]") and "double is triple" in line for line in lines), done.stdout + done.stderr
    assert any(line.startswith("[SURVIVED]") and "label's threshold moves" in line for line in lines), done.stdout + done.stderr
    assert any(line.startswith("[SKIP]") and "a pattern that is not there" in line for line in lines), done.stdout + done.stderr
    # a mutation that was never applied is a survivor, not a quiet skip
    assert "a pattern that is not there (pattern not unique)" in lines[-1]
    assert "label's threshold moves" in lines[-1]
    assert "double is triple" not in lines[-1]


def test_every_file_is_put_back_exactly(tmp_path):
    repo = _repo(tmp_path)
    before = (repo / "reefarr" / "mod.py").read_bytes()

    _run(repo)

    assert (repo / "reefarr" / "mod.py").read_bytes() == before


def test_a_crlf_file_is_mutated_with_patterns_written_for_lf(tmp_path):
    repo = _repo(tmp_path, newline="\r\n")
    before = (repo / "reefarr" / "mod.py").read_bytes()
    assert b"\r\n" in before
    # a pattern that spans a line break: with one line the conversion is never needed, and a
    # tool that skipped it would pass; this one only applies if "\n" becomes "\r\n" first
    two_lines = {**SPEC, "mutants": [{"name": "double is triple, over two lines",
                                      "old": "def double(n):\n    return n * 2",
                                      "new": "def double(n):\n    return n * 3"}]}
    (repo / "spec.json").write_text(json.dumps(two_lines), encoding="utf-8")

    done = _run(repo)

    assert any(line.startswith("[killed]") and "over two lines" in line for line in done.stdout.splitlines()), done.stdout + done.stderr
    assert "[SKIP]" not in done.stdout
    assert (repo / "reefarr" / "mod.py").read_bytes() == before


def test_a_selection_that_is_already_red_stops_it_and_nothing_is_called_killed(tmp_path):
    # the false proof: under an interpreter that cannot import the code, or with a test already
    # failing, every mutant "fails the tests" and would be printed as killed
    repo = _repo(tmp_path)
    (repo / "tests" / "test_mod.py").write_text(TEST.replace("== 6", "== 7"), encoding="utf-8")
    before = (repo / "reefarr" / "mod.py").read_bytes()

    done = _run(repo)

    assert done.returncode != 0
    assert "does not pass unmutated" in (done.stderr + done.stdout)
    assert "[killed]" not in done.stdout and "survivors" not in done.stdout
    assert (repo / "reefarr" / "mod.py").read_bytes() == before


def test_a_selection_that_cannot_import_the_code_is_refused_too(tmp_path):
    repo = _repo(tmp_path)
    (repo / "tests" / "test_mod.py").write_text("import a_module_that_is_not_installed\n", encoding="utf-8")

    done = _run(repo)

    assert done.returncode != 0
    assert "does not pass unmutated" in (done.stderr + done.stdout)
    assert "[killed]" not in done.stdout


def test_it_refuses_to_run_outside_a_checkout(tmp_path):
    repo = _repo(tmp_path)

    done = _run(repo / "tests", spec=repo / "spec.json")

    assert done.returncode != 0
    assert "not one" in (done.stderr + done.stdout)
    assert "[killed]" not in done.stdout
