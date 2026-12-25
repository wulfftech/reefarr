"""Apply one source mutation at a time, run a test selection against each, and say which
mutants the tests did not notice.

The proof that a test pins a behaviour is that breaking the behaviour makes it fail. This
makes that cheap to ask: write the mutations once, run this, read the survivors.

usage, from the ROOT of the checkout you are working in (never from anywhere else):

    python tools/mutate.py spec.json

spec.json:

    {"file": "reefarr/x.py",                       # the default target of every mutant
     "tests": ["tests/test_x.py", "tests/test_y.py"],  # what is run against each mutant
     "mutants": [
       {"name": "what the mutation does",
        "old": "text that appears exactly once",
        "new": "what it becomes",
        "file": "optional/override.py"},
       ...]}

The repo is the current directory, so this mutates the worktree you are in and never the main
checkout. Patterns are written with \\n; a CRLF file (this repo's working tree is CRLF) gets
them converted. A mutant whose pattern is not found exactly once is reported as a survivor
and not skipped quietly, because a mutation that was never applied proves nothing. Every
touched file is put back in a `finally`, and the run ends by asserting the bytes on disk are
what they were when it started.

Run it with the interpreter that runs the suite: the mutants are tested with `sys.executable
-m pytest`. It first runs the selection UNMUTATED and stops if that fails, because a
selection that cannot pass (an interpreter missing a dependency, a test already red) would
print every mutant as killed. Read the output: a run that prints no `[killed]` or
`[SURVIVED]` line has not tested anything and is not a pass, and a `[SKIP]` (a pattern not
found exactly once) is counted as a survivor.
"""
import atexit
import json
import os
import shutil
import subprocess
import sys
import tempfile
from pathlib import Path

REPO = Path.cwd()
PY = sys.executable

if len(sys.argv) != 2:
    sys.exit(__doc__)
if not (REPO / "reefarr").is_dir() or not (REPO / "tests").is_dir():
    sys.exit(f"run this from the root of a Reefarr checkout; {REPO} is not one")

spec = json.loads(Path(sys.argv[1]).read_text(encoding="utf-8"))
default_file = spec.get("file")

originals = {}


def load(rel):
    path = REPO / rel
    if rel not in originals:
        originals[rel] = path.read_bytes()
    return path, originals[rel].decode("utf-8")


PYTEST = [PY, "-m", "pytest", *spec["tests"], "-q", "-p", "no:cacheprovider", "-x", "--no-header", "-rN",
          "-o", "addopts="]

# Every run compiles the code afresh, into a cache of its own. Python checks a .pyc against
# its source's mtime in whole seconds and its size, so a mutant the same length as the line it
# replaces ("n * 2" -> "n * 3"), written within the second the last run compiled it, ran as
# the old bytecode and was printed as a survivor. GitHub's runners showed it; nothing about a
# slower machine makes it impossible there either.
PYC_ROOT = tempfile.mkdtemp(prefix="mutate-pyc-")
atexit.register(shutil.rmtree, PYC_ROOT, True)


def fresh_bytecode() -> dict:
    return {**os.environ, "PYTHONPYCACHEPREFIX": tempfile.mkdtemp(dir=PYC_ROOT)}


# The selection has to pass as it is before a mutant's result means anything. Under an
# interpreter that cannot import the code (the machine's default python lacks ruamel.yaml,
# say) every run fails at collection, and every mutant would be printed as killed: a proof
# made of nothing. So ask first, with the interpreter that will be used, and stop if it fails.
base = subprocess.run(PYTEST, cwd=REPO, capture_output=True, text=True, env=fresh_bytecode())
if base.returncode != 0:
    shown = "\n".join([line for line in base.stdout.splitlines() if line.strip()][-8:])
    sys.exit(f"the selection does not pass unmutated under {PY}, so no mutant result would mean "
             f"anything:\n{shown}\n{base.stderr[-400:]}")

survivors = []
try:
    for m in spec["mutants"]:
        rel = m.get("file") or default_file
        if not rel:
            sys.exit(f"mutant {m['name']!r} names no file and the spec has no default")
        path, text = load(rel)
        old, new = m["old"], m["new"]
        if "\r\n" in text:
            old = old.replace("\r\n", "\n").replace("\n", "\r\n")
            new = new.replace("\r\n", "\n").replace("\n", "\r\n")
        count = text.count(old)
        if count != 1:
            print(f"[SKIP] {m['name']}: pattern found {count} times, need exactly 1")
            survivors.append(m["name"] + " (pattern not unique)")
            continue
        path.write_bytes(text.replace(old, new).encode("utf-8"))
        r = subprocess.run(PYTEST, cwd=REPO, capture_output=True, text=True, env=fresh_bytecode())
        lines = [line for line in r.stdout.splitlines() if line.strip()]
        tail = lines[-1:] or [""]
        if r.returncode == 0:
            print(f"[SURVIVED] {m['name']}: {tail[0]}")
            survivors.append(m["name"])
        else:
            failed = [line for line in lines if line.startswith("FAILED") or "Error" in line][:2]
            print(f"[killed]   {m['name']}: {tail[0]}  {failed[:1]}")
        path.write_bytes(originals[rel])
finally:
    for rel, data in originals.items():
        (REPO / rel).write_bytes(data)

for rel, data in originals.items():
    assert (REPO / rel).read_bytes() == data, f"{rel} was not restored"

print("\nsurvivors:", survivors or "none")
