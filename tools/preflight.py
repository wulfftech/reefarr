"""Run the code about to be deployed against the box's REAL config directory, before any
container is rebuilt.

Pipe it into a throwaway container that mounts the new source tree and the live config/
directory READ-ONLY, with no network and a dummy Sonarr key:

    docker run --rm -i --network none --entrypoint python \
        -e PYTHONDONTWRITEBYTECODE=1 -e SONARR_API_KEY=preflight-not-the-real-key \
        -v <new reefarr/ dir>:/app/reefarr:ro -v <the box's config dir>:/config:ro \
        "$IMG" - < tools/preflight.py

where $IMG is the image the running loop container uses. Its libraries are the running build's,
not the new one's: where requirements.txt changed, the rebuild installs them afresh, so the
children this starts are started again in the rebuilt web container after the deploy.

Why it exists: a green test suite has never seen the operator's files. Three things in this
code can refuse or drop what a real install holds, and each is checked here against the real
files: Config.load refuses an empty or key-less config.yml and a manage.platforms list with a
non-name, so a config it would not accept stops the loop at its first load and it never comes
back; the state readers keep a field only if it has the shape the program wrote, so a reader
stricter than an old writer silently loses a cache (a 50-minute rescan, a full re-probe); and
the config write guard refuses a layout it cannot write back, which the scan's unattended
writes would otherwise find at 3 a.m. It also starts the two children the web container
spawns, the grab page's look-up and the series form's source check, and requests every page
that reads a state file.

What it prints: file NAMES and sizes, how many entries each reader kept of what the file held,
statuses, and exception types with the file:line where they were raised. Never a value from a
state file, never the Sonarr address or key, never a webhook URL. It only reads. Exit status
is 0 when the config loads, no reader dropped an entry, the guard accepts the layout and no
page raised; 1 otherwise. A 502 from a page is its own "Sonarr did not answer" (there is no
network here, on purpose) and is not a failure.

To try it without the box, point it at a scratch directory holding a copy of
config.example.yml as config.yml (it writes nothing there):

    PYTHONPATH=<checkout> PF_APP_DIR=<checkout> SONARR_API_KEY=x TVG_CONFIG=<dir>/config.yml \
        python tools/preflight.py

State files named by Config's defaults live under /config, which on a Windows machine is
the drive-root \\config directory, so the retention lines read whatever is there. It is not part
of the test suite, so run it that way after changing anything it calls.
"""
import os
import sys
import traceback

path = os.environ.get("TVG_CONFIG", "/config/config.yml")
problems = []

# 1. the loader, on the real file. This is the one that can take the loop down.
try:
    from reefarr.config import Config
    cfg = Config.load(path)
    print(f"[config] loads: {len(cfg.series)} series")
except SystemExit as e:
    print(f"[config] REFUSED at load: {e}")
    sys.exit(1)
except BaseException as e:  # noqa: BLE001 - a preflight has to report anything
    tb = traceback.extract_tb(e.__traceback__)[-1]
    print(f"[config] raised {type(e).__name__} at {os.path.basename(tb.filename)}:{tb.lineno}")
    sys.exit(1)

# 2. the state files, by name and size, so a missing one is visible rather than assumed
for name in sorted(os.listdir(os.path.dirname(path))):
    if name.startswith(".") and name.endswith(".json"):
        print(f"[state] {name}: {os.path.getsize(os.path.join(os.path.dirname(path), name))} bytes")

# 2b. RETENTION. The readers got stricter in this range: an entry with a wrong-typed field is
# dropped. A differential over files written by the OLD code kept 100% of them, but the box's
# files are weeks old, so count what the new readers keep of the real ones. Raw counts come from
# json.load; kept counts from the reader's own loaded table. Counts only, never a key or a value.
import json  # noqa: E402

cfg_dir = os.path.dirname(path)


def _raw_count(p):
    try:
        with open(p, "rb") as f:
            data = json.loads(f.read().decode("utf-8-sig"))
    except Exception as e:  # noqa: BLE001
        return None, type(e).__name__
    return (len(data) if isinstance(data, dict) else None), "ok"


def _retention(label, p, reader_count):
    if not os.path.exists(p):
        print(f"[retention] {label}: no file")
        return
    raw, why = _raw_count(p)
    try:
        kept = reader_count(p)
    except BaseException as e:  # noqa: BLE001
        tb = traceback.extract_tb(e.__traceback__)[-1]
        print(f"[retention] {label}: reader RAISED {type(e).__name__} at {os.path.basename(tb.filename)}:{tb.lineno}")
        problems.append("retention " + label)
        return
    verdict = "" if raw is None or kept == raw else f"  <-- kept {kept} of {raw}; look at why"
    print(f"[retention] {label}: file has {raw if raw is not None else '?'} entries ({why}), reader kept {kept}{verdict}")
    if raw is not None and kept < raw:
        problems.append("retention " + label)


from reefarr import probecache, cataloguecache, statuscache, manage  # noqa: E402

_retention("probe cache", str(cfg.probe_cache), lambda p: len(probecache.ProbeCache(p)._data))
_retention("catalogue cache", str(cfg.catalogue_cache), lambda p: len(cataloguecache.CatalogueCache(p)._data))
_retention("status cache", str(cfg.status_cache), lambda p: len(statuscache.StatusStore(p)._data))
# the quality fallback's file, a document rather than a table, so its lists are counted one by one
try:
    from reefarr import fallback  # noqa: E402

    fb_path = str(cfg.fallback_file)
    if os.path.exists(fb_path):
        raw_fb = json.loads(open(fb_path, "rb").read().decode("utf-8-sig"))
        read_fb = fallback.read(fb_path)
        for key in ("grabs", "episodes", "log", "cleared", "stall_watch", "stall_episodes",
                    "leftovers"):
            r = len(raw_fb.get(key) or []) if isinstance(raw_fb.get(key), (list, dict)) else 0
            k = len(read_fb[key])
            print(f"[retention] fallback {key}: file {r}, kept {k}{'' if r == k else f'  <-- kept {k} of {r}'}")
            if k < r:
                problems.append("retention fallback " + key)
    else:
        print("[retention] fallback: no file")
except BaseException as e:  # noqa: BLE001
    tb = traceback.extract_tb(e.__traceback__)[-1]
    print(f"[retention] fallback RAISED {type(e).__name__} at {os.path.basename(tb.filename)}:{tb.lineno}")
    problems.append("retention fallback")
try:
    sp_state = str(cfg.manage.state_file)
    if os.path.exists(sp_state):
        raw_state = json.loads(open(sp_state, "rb").read().decode("utf-8-sig"))
        read = manage.read_state(sp_state)
        for group in ("arrivals", "candidates", "absent"):
            r = len(raw_state.get(group) or []) if isinstance(raw_state.get(group), list) else 0
            k = len(manage.rows_in(read, group))
            flag = "" if r == k else f"  <-- kept {k} of {r}"
            print(f"[retention] stored scan {group}: file {r}, kept {k}{flag}")
            if k < r:
                problems.append("retention stored scan " + group)
        for key in ("known", "added", "resolved"):
            r, k = raw_state.get(key), read.get(key)
            r_n = sum(len(v) for v in r.values()) if key == "known" and isinstance(r, dict) else (len(r) if hasattr(r, "__len__") else 0)
            k_n = sum(len(v) for v in k.values()) if key == "known" and isinstance(k, dict) else (len(k) if hasattr(k, "__len__") else 0)
            flag = "" if r_n == k_n else f"  <-- kept {k_n} of {r_n}"
            print(f"[retention] stored scan {key}: file {r_n}, kept {k_n}{flag}")
            if k_n < r_n:
                problems.append("retention stored scan " + key)
    else:
        print("[retention] stored scan: no file")
except BaseException as e:  # noqa: BLE001
    tb = traceback.extract_tb(e.__traceback__)[-1]
    print(f"[retention] stored scan RAISED {type(e).__name__} at {os.path.basename(tb.filename)}:{tb.lineno}")
    problems.append("retention stored scan")

# 2c. THE WRITE GUARD, dry. Every config write is now read back before anything is touched, and a
# layout it cannot write is refused. check_editable renders in memory and writes nothing (this
# mount is read-only anyway): if the live config.yml is laid out in a way the guard refuses, the
# operator finds out here, before an unattended auto_source write hits it at 3 a.m.
from reefarr import configwriter  # noqa: E402

for adding in (False, True):
    try:
        configwriter.check_editable(path, adding=adding)
        print(f"[guard] check_editable(adding={adding}): ok (a save{' or add' if adding else ''} would go through)")
    except BaseException as e:  # noqa: BLE001
        # the message carries a line number and a layout name, never file content
        print(f"[guard] check_editable(adding={adding}) REFUSED: {type(e).__name__}: {str(e)[:300]}")
        if adding:
            print("[guard]   (an ADD refused means Manage Add and auto_source cannot append a series; edits may still save)")
        else:
            problems.append("guard edits")

# 2d. THE LOOK-UP CHILD. /grab/look now runs `python -m reefarr probe-one` in a child process.
# Prove this image can start it, from /app, and that it answers with one JSON line. No network:
# the address is refused at once, which is the answer we want to see.
import subprocess  # noqa: E402

try:
    r = subprocess.run(
        [sys.executable, "-m", "reefarr", "probe-one"],
        input=json.dumps({"url": "http://127.0.0.1:9/x", "timeout": 3, "lifetime": 20}).encode(),
        capture_output=True, timeout=60, cwd=os.environ.get("PF_APP_DIR", "/app"),
    )
    out = r.stdout.decode("utf-8", "replace").strip().splitlines()
    ok = r.returncode == 0 and len(out) == 1 and out[0].startswith("{")
    print(f"[child] probe-one exit {r.returncode}, {len(out)} line(s) on stdout: {'ok' if ok else 'UNEXPECTED'}")
    if not ok:
        problems.append("probe-one child")
except BaseException as e:  # noqa: BLE001
    print(f"[child] could not run probe-one: {type(e).__name__}")
    problems.append("probe-one child")

# 2e. THE CHECK CHILD. The series form's Save checks each source in `python -m reefarr
# check-one`, the same way. A YouTube source on a local address that refuses at once lists
# nothing, which is a verdict, and one JSON line of it is the answer we want to see.
try:
    r = subprocess.run(
        [sys.executable, "-m", "reefarr", "check-one"],
        input=json.dumps({"type": "youtube", "options": {"url": "http://127.0.0.1:9/x"}, "limit": 1,
                          "expect": None, "credentials_file": None, "ytdl_defaults": None,
                          "probes": None, "min_duration": None, "lifetime": 50}).encode(),
        capture_output=True, timeout=60, cwd=os.environ.get("PF_APP_DIR", "/app"),
    )
    out = r.stdout.decode("utf-8", "replace").strip().splitlines()
    ok = r.returncode == 0 and len(out) == 1 and out[0].startswith("{")
    print(f"[child] check-one exit {r.returncode}, {len(out)} line(s) on stdout: {'ok' if ok else 'UNEXPECTED'}")
    if not ok:
        problems.append("check-one child")
except BaseException as e:  # noqa: BLE001
    print(f"[child] could not run check-one: {type(e).__name__}")
    problems.append("check-one child")

# 2f. THE EPISODE MANAGER. The reefarr-episodemgr container runs the splitter and verification as
# two processes. Build both daemons the way it does, from the real config; constructing one reads
# its cache and writes nothing (this mount is read-only anyway). The health line says whether the
# files the running containers write would pass the new container's check; it is information,
# not a failure, because on a first deploy of this change the old containers' files are what is there.
try:
    from reefarr import episodemgr, health

    episodemgr.build_split(path)
    episodemgr.build_verify(path)
    print("[episodemgr] splitter and verification daemons build: ok")
    print(f"[episodemgr] health on the files as they are: {health.episodemgr(path)[1]}")
except BaseException as e:  # noqa: BLE001
    tb = traceback.extract_tb(e.__traceback__)[-1]
    print(f"[episodemgr] RAISED {type(e).__name__} at {os.path.basename(tb.filename)}:{tb.lineno}")
    problems.append("episodemgr daemons")

# 3. every page that reads a state file, through the real app and the real files. Sonarr is
# unreachable (no network), which the pages are built to survive; a 500 is not that.
from reefarr import web  # noqa: E402

app = web.create_app(path)
app.testing = True          # let an exception raise here instead of becoming a bare 500
client = app.test_client()

pages = ["/", "/progress.json", "/manage", "/manage/rows", "/discover", "/grab", "/fallback",
         "/split", "/verify", "/activity", "/settings"]
# and a page for every series the episode splitter has found, read from its real file
from reefarr.split import state as split_state  # noqa: E402

pages += [f"/split/{sid}" for sid in split_state.read(cfg.split_file)["series"]]
# and every series episode verification has checked, read from its real file
from reefarr.verify import state as verify_state  # noqa: E402

pages += [f"/verify/{sid}" for sid in verify_state.read(cfg.verify_file)["series"]]
pages += [f"/series/{s.tvdb_id}" for s in cfg.series]
pages += [f"/series/{s.tvdb_id}/edit" for s in cfg.series]
for page in pages:
    try:
        r = client.get(page)
        body = r.get_data(as_text=True)
        flag = ""
        if page.endswith("/edit") and "which this form can't show" in body:
            flag = "  (refuses to save: an option only config.yml can hold)"
        # 502 is the pages' own "Sonarr didn't answer" (this container has no network, on purpose):
        # the state files were read by then. Anything else at 500 or above is a defect.
        note = "  (Sonarr unreachable: expected here)" if r.status_code == 502 else ""
        print(f"[page] {page:<28} {r.status_code}{flag}{note}")
        if r.status_code >= 500 and r.status_code != 502:
            problems.append(page)
    except BaseException as e:  # noqa: BLE001
        tb = traceback.extract_tb(e.__traceback__)[-1]
        print(f"[page] {page:<28} RAISED {type(e).__name__} at {os.path.basename(tb.filename)}:{tb.lineno}")
        problems.append(page)

print("[preflight]", "FAILED on " + ", ".join(problems) if problems else "ok")
sys.exit(1 if problems else 0)
