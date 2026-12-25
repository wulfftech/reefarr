"""Saves that overlap leave config.yml whole and lose nothing.

The web app is threaded (Flask's app.run), so a double-click on Save is two requests
in two threads, each loading config.yml, changing what it loaded and replacing the
file. Real files and real ruamel, as in test_configwriter.py. What is pinned:

  * every entry point holds one lock for its whole load, change and write, so an
    overlapping second save loads the first's result: an identical one finds its
    entry already as posted and writes nothing (the add form's too, which asks for
    that: repeat_ok), and a different one lands on top;
  * no parser or emitter is shared between two calls, lock or not;
  * each write goes through a temp file of its own, made exclusively in the file's
    directory, private, given the file's permission bits before a byte goes into it,
    and never left behind: a failed write, a refused save and a read-only config.yml
    on Windows included;
  * what one form can make a save cost, and so how long the pages that go through
    configwriter wait behind it, is capped (the body as a whole at 128 KB, a seasons
    list at 100 numbers or the count the stored entry already has), and the pages that
    read with Config.load are not among the ones that wait.

Threads are pushed into each other with a barrier and a very short switch interval,
and the two windows that matter (between the load and the replace, and between the
temp file and the replace) are held open on purpose in the tests that need them, so
that a missing lock fails the run every time.

PyYAML is checked through the real one (see _PYYAML): conftest stubs it for the suite.
"""

from __future__ import annotations

import errno
import inspect
import io
import os
import re
import shutil
import stat
import sys
import threading
import time
from pathlib import Path

import pytest
import ruamel.yaml

from reefarr import config as config_module
from reefarr import configwriter
from reefarr.config import NotYaml
from reefarr.configwriter import (add_series_entry, add_source_to_series, check_editable,
                                     check_settings, get_series_entry, update_provider,
                                     update_series_entry, update_settings, update_sonarr_web_url,
                                     update_split_series)

# names, never test functions, or they would be collected twice
from test_configwriter import _PYYAML
from test_web import _FakeSonarr, web_client  # noqa: F401

_JOIN_SECONDS = 60


@pytest.fixture(autouse=True)
def _threads_switch_often():
    """A switch every ten microseconds instead of every five milliseconds. ruamel is
    pure Python, and at the default a short parse finishes inside one slice, so two
    threads only meet by luck."""
    before = sys.getswitchinterval()
    sys.setswitchinterval(1e-5)
    yield
    sys.setswitchinterval(before)


def _config(count: int = 60) -> str:
    entries = "".join(f"  - tvdb_id: {i}\n    sources:\n      - type: iview\n        show: show-{i}\n"
                      for i in range(1, count + 1))
    return "sonarr:\n  url: http://sonarr:8989\n\nmanage:\n  enabled: false\n\nseries:\n" + entries


def _write(tmp_path, text: str):
    path = tmp_path / "config.yml"
    path.write_text(text, encoding="utf-8", newline="")
    return path


def _plain(text: str):
    return ruamel.yaml.YAML(typ="safe").load(text)


def _loads(path) -> dict:
    """The file as data, having checked that both parsers that read it take it."""
    text = path.read_text(encoding="utf-8")
    plain = _plain(text)
    if _PYYAML is not None:
        assert _PYYAML.safe_load(text) == plain
    return plain


def _together(calls) -> list:
    """Each call in a thread of its own, all released at once. What each raised, or
    None: a call that raises must not be able to hide behind the ones that don't."""
    barrier = threading.Barrier(len(calls))
    raised: list = [None] * len(calls)

    def go(i, call):
        barrier.wait()
        try:
            call()
        except BaseException as exc:
            raised[i] = exc

    threads = [threading.Thread(target=go, args=(i, call), daemon=True) for i, call in enumerate(calls)]
    for thread in threads:
        thread.start()
    for thread in threads:
        thread.join(_JOIN_SECONDS)
    assert not any(thread.is_alive() for thread in threads), "a save never came back"
    return raised


# ── the four writers, each with what it should leave in the file ─────────


def _edit(path, i):
    return update_series_entry(path, i + 1, {"tvdb_id": i + 1, "note": f"edited {i}",
                                             "sources": [{"type": "iview", "show": f"edited-{i}"}]})


def _edited(data, i):
    entry = next(s for s in data["series"] if s["tvdb_id"] == i + 1)
    entry.clear()
    entry.update({"tvdb_id": i + 1, "note": f"edited {i}", "sources": [{"type": "iview", "show": f"edited-{i}"}]})


def _source(path, i):
    return add_source_to_series(path, i + 1, {"type": "youtube", "url": f"https://www.youtube.com/@job{i}"})


def _sourced(data, i):
    entry = next(s for s in data["series"] if s["tvdb_id"] == i + 1)
    entry["sources"].append({"type": "youtube", "url": f"https://www.youtube.com/@job{i}"})


def _append(path, i):
    return add_series_entry(path, {"tvdb_id": 1000 + i, "sources": [{"type": "iview", "show": f"new-{i}"}]})


def _appended(data, i):
    data["series"].append({"tvdb_id": 1000 + i, "sources": [{"type": "iview", "show": f"new-{i}"}]})


def _flag(path, i):
    return update_settings(path, None, {f"flag_{i}": True}, {f"flag_{i}": False})


def _flagged(data, i):
    data[f"flag_{i}"] = True


_WRITERS = [(_edit, _edited), (_source, _sourced), (_append, _appended), (_flag, _flagged)]


def _jobs(threads: int) -> list[int]:
    """Enough jobs that every writer runs at least once, one to a thread where
    there are threads to spare."""
    return list(range(max(threads, len(_WRITERS))))


def _expected(count: int, jobs: list[int]) -> dict:
    """What the file holds once every job has run, worked out on the data. Every job
    names a series or a key of its own, so what is left does not depend on the order
    they went in."""
    data = _plain(_config(count))
    for i in jobs:
        _WRITERS[i % len(_WRITERS)][1](data, i)
    data["series"].sort(key=lambda s: s["tvdb_id"])
    return data


def _sorted(data: dict) -> dict:
    data["series"].sort(key=lambda s: s["tvdb_id"])
    return data


@pytest.mark.parametrize("threads", [2, 8, 24])
def test_overlapping_writers_all_land_and_the_file_loads(tmp_path, threads):
    path = _write(tmp_path, _config(60))
    jobs = _jobs(threads)
    per_thread = [jobs[t::threads] for t in range(threads)]

    def run(mine):
        for i in mine:
            _WRITERS[i % len(_WRITERS)][0](path, i)

    raised = _together([lambda mine=mine: run(mine) for mine in per_thread])

    assert raised == [None] * threads
    assert _sorted(_loads(path)) == _expected(60, jobs)
    assert [p.name for p in tmp_path.iterdir()] == ["config.yml"]


def test_the_expected_file_is_what_the_same_jobs_run_one_at_a_time_leave(tmp_path):
    path = _write(tmp_path, _config(12))
    jobs = _jobs(4)

    for i in jobs:
        _WRITERS[i % len(_WRITERS)][0](path, i)

    assert _sorted(_loads(path)) == _expected(12, jobs)


# ── a second save loads the first's result ───────────────────────────────


class _Dumps:
    """configwriter._dump, counted and slowed: the wait is between a save's load and
    its replace, inside the call and so inside the lock where there is one."""

    def __init__(self, monkeypatch, pause: float = 0.03):
        self.count = 0
        self._real = configwriter._dump
        self._pause = pause
        monkeypatch.setattr(configwriter, "_dump", self)

    def __call__(self, path, doc):
        self.count += 1
        time.sleep(self._pause)
        return self._real(path, doc)


def test_two_identical_saves_write_once(tmp_path, monkeypatch):
    path = _write(tmp_path, _config(60))
    dumps = _Dumps(monkeypatch)
    entry = {"tvdb_id": 30, "note": "same", "sources": [{"type": "iview", "show": "same"}]}

    raised = _together([lambda: update_series_entry(path, 30, entry)] * 2)

    assert raised == [None, None]
    assert dumps.count == 1
    assert next(s for s in _loads(path)["series"] if s["tvdb_id"] == 30) == entry


def test_two_different_saves_are_both_in_the_file(tmp_path, monkeypatch):
    path = _write(tmp_path, _config(60))
    _Dumps(monkeypatch)

    raised = _together([lambda: _edit(path, 4), lambda: _edit(path, 5)])

    data = _loads(path)
    assert raised == [None, None]
    assert [s["note"] for s in data["series"] if s["tvdb_id"] in (5, 6)] == ["edited 4", "edited 5"]


def test_two_identical_adds_write_once_where_a_repeat_is_ok(tmp_path, monkeypatch):
    path = _write(tmp_path, _config(60))
    dumps = _Dumps(monkeypatch)
    entry = {"tvdb_id": 999, "note": "same", "sources": [{"type": "iview", "show": "same"}]}

    raised = _together([lambda: add_series_entry(path, entry, repeat_ok=True)] * 2)

    assert raised == [None, None]
    assert dumps.count == 1
    assert [s for s in _loads(path)["series"] if s["tvdb_id"] == 999] == [entry]


def test_a_repeat_of_an_add_is_refused_unless_it_is_ok_and_a_different_one_always_is(tmp_path):
    """The scan's add is the default, and what is already there was put there on
    purpose: it says so and leaves it (manage._wire). Only the form's second click
    asks for a repeat to be let through, and only an identical one is."""
    path = _write(tmp_path, _config(3))
    entry = {"tvdb_id": 9, "note": "mine", "sources": [{"type": "iview", "show": "c"}]}
    add_series_entry(path, entry)
    before = path.read_bytes()

    with pytest.raises(ValueError, match="tvdb_id 9 is already in config.yml"):
        add_series_entry(path, entry)
    with pytest.raises(ValueError, match="tvdb_id 9 is already in config.yml"):
        add_series_entry(path, {**entry, "note": "not mine"}, repeat_ok=True)
    assert path.read_bytes() == before

    add_series_entry(path, entry, repeat_ok=True)

    assert path.read_bytes() == before


_FORM = {"source_count": "1", "s1_type": "iview", "s1_value": "same", "note": "hello", "confirm": "1"}


def _double_submit(web_client, monkeypatch, url: str, tvdb_id: int):
    """The same form posted twice at once to `url`, with the write held open so that the
    second is well inside the first. What each answered, the writes made and the entry."""
    client, config_path, _ = web_client
    config_path.write_text(_config(60), encoding="utf-8", newline="")
    _FakeSonarr.series = [{"tvdbId": tvdb_id, "title": "The Show", "monitored": True}]
    dumps = _Dumps(monkeypatch)
    statuses: list = [None, None]

    def submit(i):
        def post():
            statuses[i] = client.application.test_client().post(url, data=_FORM).status_code
        return post

    raised = _together([submit(0), submit(1)])

    assert raised == [None, None]
    entries = [s for s in _loads(config_path)["series"] if s["tvdb_id"] == tvdb_id]
    return statuses, dumps.count, entries


def test_a_double_submit_of_the_edit_form_saves_once_and_says_so_twice(web_client, monkeypatch):
    statuses, writes, entries = _double_submit(web_client, monkeypatch, "/series/30/edit", 30)

    assert statuses == [302, 302]
    assert writes == 1
    assert entries == [{"tvdb_id": 30, "note": "hello", "sources": [{"type": "iview", "show": "same"}]}]


def test_a_double_submit_of_the_add_form_saves_once_and_says_so_twice(web_client, monkeypatch):
    """Its button reads Save this series too, and the second click is the one the
    browser shows: an error page over a series that was added."""
    statuses, writes, entries = _double_submit(web_client, monkeypatch, "/series/999", 999)

    assert statuses == [302, 302]
    assert writes == 1
    assert entries == [{"tvdb_id": 999, "note": "hello", "sources": [{"type": "iview", "show": "same"}]}]


def test_a_second_add_that_is_not_the_same_is_still_refused(web_client):
    """A stale second tab with different values must not replace what the first one
    added, and says why."""
    client, config_path, _ = web_client
    config_path.write_text(_config(3), encoding="utf-8", newline="")
    _FakeSonarr.series = [{"tvdbId": 999, "title": "New", "monitored": True}]

    first = client.post("/series/999", data=_FORM)
    second = client.post("/series/999", data={**_FORM, "note": "another tab"})

    assert first.status_code == 302
    assert second.status_code == 400
    assert "tvdb_id 999 is already in config.yml" in second.get_data(as_text=True)
    added = [s for s in _loads(config_path)["series"] if s["tvdb_id"] == 999]
    assert [s["note"] for s in added] == ["hello"]


# ── every entry point takes the lock ─────────────────────────────────────

_SETTINGS_FILE = _config(3) + "providers:\n  youtube:\n    max_per_run: 2\n"
_ENTRY_POINTS = {
    "check_editable": lambda p: check_editable(p, adding=True),
    "check_settings": lambda p: check_settings(p, "manage"),
    "get_series_entry": lambda p: get_series_entry(p, 2),
    "update_settings": lambda p: update_settings(p, "manage", {"enabled": True}, {"enabled": False}),
    "update_provider": lambda p: update_provider(p, "youtube", {"max_per_run": 3}),
    "update_sonarr_web_url": lambda p: update_sonarr_web_url(p, "http://sonarr.lan:8989"),
    "update_split_series": lambda p: update_split_series(p, 295, {"rule": "fixed", "at": 675}),
    "update_series_entry": lambda p: update_series_entry(
        p, 2, {"tvdb_id": 2, "note": "n", "sources": [{"type": "iview", "show": "b"}]}),
    "add_source_to_series": lambda p: add_source_to_series(p, 2, {"type": "youtube", "url": "https://x"}),
    "add_series_entry": lambda p: add_series_entry(
        p, {"tvdb_id": 9, "sources": [{"type": "iview", "show": "c"}]}),
}


def test_every_public_function_is_one_of_the_entry_points_below():
    public = {name for name, obj in vars(configwriter).items()
              if inspect.isfunction(obj) and not name.startswith("_")
              and obj.__module__ == configwriter.__name__}

    assert public == set(_ENTRY_POINTS)


@pytest.mark.parametrize("name", sorted(_ENTRY_POINTS))
def test_an_entry_point_reads_renders_and_writes_only_with_the_lock_held(tmp_path, monkeypatch, name):
    path = _write(tmp_path, _SETTINGS_FILE)
    seen: list[tuple[str, bool]] = []

    for inside in ("_load", "_render", "_dump"):
        real = getattr(configwriter, inside)

        def watched(*args, _real=real, _name=inside, **kwargs):
            seen.append((_name, configwriter._lock._is_owned()))
            return _real(*args, **kwargs)

        monkeypatch.setattr(configwriter, inside, watched)

    _ENTRY_POINTS[name](path)

    assert seen, f"{name} never read the file"
    assert all(held for _, held in seen), seen


# ── nothing about a parse is shared ──────────────────────────────────────


def test_parsers_and_emitters_share_no_state_between_threads(tmp_path):
    """_load and _render below the lock, called from several threads at once, give
    what one thread gets alone. A YAML() shared by two calls fails this whatever
    holds the lock above it."""
    path = _write(tmp_path, _config(4))
    solo = configwriter._render(configwriter._load(path))

    def churn():
        for _ in range(2):
            text = configwriter._render(configwriter._load(path))
            assert text == solo
            configwriter._reads_back(text)

    raised = _together([churn] * 3)

    assert raised == [None] * 3


# ── the temp file ────────────────────────────────────────────────────────


def _replaced(monkeypatch) -> list[tuple[Path, Path]]:
    """Every os.replace's (source, destination), still carried out."""
    seen: list[tuple[Path, Path]] = []
    real = os.replace

    def replace(src, dst):
        seen.append((Path(src), Path(dst)))
        return real(src, dst)

    monkeypatch.setattr(os, "replace", replace)
    return seen


def test_each_write_goes_through_a_temp_file_of_its_own(tmp_path, monkeypatch):
    path = _write(tmp_path, _config(3))
    replaced = _replaced(monkeypatch)

    for i in range(3):
        update_settings(path, None, {f"flag_{i}": True}, {f"flag_{i}": False})

    sources = [src for src, _ in replaced]
    assert len(set(sources)) == 3
    for src in sources:
        assert src.parent == tmp_path
        assert src.name != "config.yml.tmp"
        assert src.name.startswith("config.yml.") and src.name.endswith(".tmp")
    assert {dst for _, dst in replaced} == {path}
    assert [p.name for p in tmp_path.iterdir()] == ["config.yml"]


@pytest.mark.skipif(sys.platform == "win32",
                    reason="Windows refuses a rename over a file another thread has open; "
                           "the names are pinned above")
def test_dumps_that_overlap_do_not_share_a_temp_file(tmp_path, monkeypatch):
    """_dump called from several threads at once, below the lock, with each held
    between its write and its replace: every one has a file of its own to write and
    to rename, and what is left is one of the texts whole."""
    path = _write(tmp_path, _config(6))
    docs = [configwriter._load(path) for _ in range(4)]
    for i, doc in enumerate(docs):
        doc["flag"] = i
    texts = {configwriter._render(doc) for doc in docs}
    real = os.replace

    def slow(src, dst):
        time.sleep(0.05)
        return real(src, dst)

    monkeypatch.setattr(os, "replace", slow)

    raised = _together([lambda doc=doc: configwriter._dump(path, doc) for doc in docs])

    assert raised == [None] * 4
    assert path.read_text(encoding="utf-8") in texts
    assert [p.name for p in tmp_path.iterdir()] == ["config.yml"]


# a one-line item with a note under a noted key: what a second source with two keys is
# refused on (test_configwriter_unloadable_output.py has the rest of the shapes)
_REFUSED = "series:\n  - tvdb_id: 1\n    sources:  # order\n      - {type: iview, show: a}  # canonical\n"


def _fail_replace(monkeypatch):
    def replace(src, dst):
        raise OSError("the volume went read-only")

    monkeypatch.setattr(os, "replace", replace)


def _fail_copymode(monkeypatch):
    def copymode(src, dst):
        raise OSError("no permission to copy the mode")

    monkeypatch.setattr(shutil, "copymode", copymode)


class _FullDisk(io.TextIOWrapper):
    """What the temp file is opened as when the disk has no room: it is made, and
    the first write to it fails."""

    def write(self, s):
        raise OSError(errno.ENOSPC, "No space left on device")


def _fail_write(monkeypatch):
    def full_disk(name, mode, **kwargs):
        assert mode == "x", "the temp file is made exclusively or not at all"
        return _FullDisk(io.open(name, "xb", opener=kwargs.get("opener")),
                         encoding=kwargs["encoding"], newline=kwargs["newline"])

    # configwriter's own name for open, which is the builtin until this is set
    monkeypatch.setattr(configwriter, "open", full_disk, raising=False)


@pytest.mark.parametrize("outcome", ["written", "refused-layout", "no-such-file",
                                     "replace-fails", "copymode-fails", "write-fails"])
def test_no_temp_file_is_left_behind(tmp_path, monkeypatch, outcome):
    path = tmp_path / "config.yml"
    if outcome != "no-such-file":
        _write(tmp_path, _REFUSED if outcome == "refused-layout" else _config(3))
    before = path.read_bytes() if path.exists() else None
    if outcome == "replace-fails":
        _fail_replace(monkeypatch)
    if outcome == "copymode-fails":
        _fail_copymode(monkeypatch)
    if outcome == "write-fails":
        _fail_write(monkeypatch)
    refused_with = {"refused-layout": NotYaml, "no-such-file": FileNotFoundError,
                    "replace-fails": OSError, "copymode-fails": OSError, "write-fails": OSError}

    def save():
        if outcome == "refused-layout":
            return add_source_to_series(path, 1, {"type": "youtube", "url": "https://x"})
        return update_settings(path, None, {"flag": True}, {"flag": False})

    if outcome == "written":
        save()
        assert b"flag: true" in path.read_bytes()
    else:
        with pytest.raises(refused_with[outcome]):
            save()
        # the file is as it was, or is still not there
        assert (path.read_bytes() if path.exists() else None) == before

    assert sorted(p.name for p in tmp_path.iterdir()) == (["config.yml"] if path.exists() else [])


def test_a_temp_name_that_is_taken_is_refused_and_the_file_on_it_left_alone(tmp_path, monkeypatch):
    path = _write(tmp_path, _config(3))
    taken = tmp_path / "config.yml.taken.tmp"
    taken.write_text("somebody else's", encoding="utf-8")
    monkeypatch.setattr(configwriter, "_tmp_name", lambda target: taken)

    with pytest.raises(FileExistsError):
        update_settings(path, None, {"flag": True}, {"flag": False})

    assert taken.read_text(encoding="utf-8") == "somebody else's"
    assert path.read_text(encoding="utf-8") == _config(3)


def test_the_files_mode_is_copied_onto_the_temp_file_before_anything_is_written_to_it(
        tmp_path, monkeypatch):
    path = _write(tmp_path, _config(3))
    events: list[tuple] = []
    real_replace, real_copymode = os.replace, shutil.copymode

    class Watching(io.TextIOWrapper):
        def write(self, s):
            events.append(("write", None, None))
            return super().write(s)

    def watched_open(name, mode, **kwargs):
        # the order they are called in, and not what is on disk when: a text this small
        # sits in the file object's buffer until the file is closed
        return Watching(io.open(name, "xb", opener=kwargs.get("opener")),
                        encoding=kwargs["encoding"], newline=kwargs["newline"])

    def copymode(src, dst):
        events.append(("copymode", Path(src), Path(dst)))
        return real_copymode(src, dst)

    def replace(src, dst):
        events.append(("replace", Path(src), Path(dst)))
        return real_replace(src, dst)

    monkeypatch.setattr(configwriter, "open", watched_open, raising=False)
    monkeypatch.setattr(shutil, "copymode", copymode)
    monkeypatch.setattr(os, "replace", replace)

    update_settings(path, None, {"flag": True}, {"flag": False})

    assert [kind for kind, *_ in events] == ["copymode", "write", "replace"]
    (_, mode_from, mode_onto), _, (_, renamed, renamed_to) = events
    assert mode_from == path
    assert mode_onto == renamed
    assert renamed_to == path


@pytest.mark.skipif(sys.platform == "win32", reason="Windows has no permission bits to keep")
@pytest.mark.parametrize("mode", [0o640, 0o600, 0o444, 0o400])
def test_the_files_permission_bits_survive_a_save(tmp_path, mode):
    path = _write(tmp_path, _config(3))
    path.chmod(mode)

    update_settings(path, None, {"flag": True}, {"flag": False})

    assert stat.S_IMODE(path.stat().st_mode) == mode
    assert b"flag: true" in path.read_bytes()


@pytest.mark.skipif(sys.platform == "win32", reason="Windows has no permission bits to keep")
def test_the_temp_file_is_made_private_and_is_never_more_readable_than_the_file(tmp_path, monkeypatch):
    """A config.yml an operator narrowed to 0600 (a pasted sonarr.api_key is why) has
    its whole text sitting in the temp file for a write. Made with the process's
    default bits, 0644 under the usual umask, that is a copy anybody on the mount can
    read; it starts at 0600 and only ever gets what the file has."""
    path = _write(tmp_path, _config(3))
    path.chmod(0o600)
    seen: list[int] = []
    real = shutil.copymode

    def copymode(src, dst):
        seen.append(stat.S_IMODE(os.stat(dst).st_mode))
        return real(src, dst)

    monkeypatch.setattr(shutil, "copymode", copymode)
    before = os.umask(0o022)
    try:
        update_settings(path, None, {"flag": True}, {"flag": False})
    finally:
        os.umask(before)

    assert seen == [0o600]
    assert stat.S_IMODE(path.stat().st_mode) == 0o600


def test_a_config_that_goes_while_the_mode_is_copied_is_still_written(tmp_path, monkeypatch):
    """The loop and the web container share the mount, and a file replaced by the
    other one is not there for an instant on some filesystems: no bits to copy is not a
    refusal, and the save goes ahead."""
    path = _write(tmp_path, _config(3))
    real = shutil.copymode

    def copymode(src, dst):
        os.remove(src)
        return real(src, dst)

    monkeypatch.setattr(shutil, "copymode", copymode)

    update_settings(path, None, {"flag": True}, {"flag": False})

    assert b"flag: true" in path.read_bytes()
    assert [p.name for p in tmp_path.iterdir()] == ["config.yml"]


@pytest.mark.parametrize("cannot", [PermissionError(errno.EACCES, "no"), OSError(errno.EIO, "no")])
def test_a_clean_up_that_cannot_remove_the_temp_file_does_not_stand_in_for_the_error(
        tmp_path, monkeypatch, cannot):
    """Whatever the disk says to the unlink, what is raised is what ended the save. The
    one file left is nobody's to remove from here."""
    path = _write(tmp_path, _config(3))
    _fail_replace(monkeypatch)

    def unlink(self, missing_ok=False):
        raise cannot

    monkeypatch.setattr(Path, "unlink", unlink)

    with pytest.raises(OSError, match="^the volume went read-only$"):
        update_settings(path, None, {"flag": True}, {"flag": False})

    left = [p for p in tmp_path.iterdir() if p.name != "config.yml"]
    assert len(left) == 1
    assert path.read_bytes() == _config(3).encode("utf-8")


def _replace_says_no(monkeypatch):
    """os.replace over a read-only config.yml, as Windows answers it. POSIX lets the
    directory decide and would go ahead, so there the answer is given."""

    def replace(src, dst):
        raise PermissionError(errno.EACCES, "Access is denied")

    monkeypatch.setattr(os, "replace", replace)


def test_a_read_only_config_leaves_no_temp_file_and_the_error_is_the_replaces(tmp_path, monkeypatch):
    """The temp file has the bits the config has, read-only included, and Windows
    will not delete a read-only file: the clean-up has to make it writable first,
    and whatever it cannot do must not stand in for the error that ended the save."""
    path = _write(tmp_path, _config(3))
    path.chmod(stat.S_IREAD)
    _replace_says_no(monkeypatch)
    try:
        for _ in range(3):
            # exactly the replace's message: a clean-up's own would say WinError 5
            with pytest.raises(PermissionError, match=r"^\[Errno 13\] Access is denied$"):
                update_settings(path, None, {"flag": True}, {"flag": False})
        assert [p.name for p in tmp_path.iterdir()] == ["config.yml"]
        assert path.read_bytes() == _config(3).encode("utf-8")
    finally:
        path.chmod(stat.S_IWRITE | stat.S_IREAD)


@pytest.mark.skipif(sys.platform != "win32", reason="only Windows refuses a rename over a read-only file")
def test_windows_refuses_a_save_over_a_read_only_config_and_leaves_nothing(tmp_path):
    path = _write(tmp_path, _config(3))
    path.chmod(stat.S_IREAD)
    try:
        for _ in range(3):
            with pytest.raises(PermissionError):
                update_settings(path, None, {"flag": True}, {"flag": False})
        assert [p.name for p in tmp_path.iterdir()] == ["config.yml"]
        assert path.read_bytes() == _config(3).encode("utf-8")
    finally:
        path.chmod(stat.S_IWRITE | stat.S_IREAD)


# ── nobody reads half a file ─────────────────────────────────────────────


def test_nothing_is_published_before_the_replace_and_all_of_it_is_after(tmp_path, monkeypatch):
    """A reader outside the lock reads whatever is at the path. Until the one
    os.replace it is the file as it was, and after it, the file that was staged."""
    path = _write(tmp_path, _config(3))
    before = path.read_bytes()
    real = os.replace
    seen: list[bytes] = []

    def replace(src, dst):
        seen.extend([path.read_bytes(), Path(src).read_bytes()])
        real(src, dst)
        seen.append(path.read_bytes())

    monkeypatch.setattr(os, "replace", replace)

    update_settings(path, None, {"flag": True}, {"flag": False})

    at_replace, staged, after = seen
    assert at_replace == before
    assert after == staged != before
    assert _plain(after.decode("utf-8"))["flag"] is True


def test_readers_between_saves_only_ever_see_a_whole_file(tmp_path):
    path = _write(tmp_path, _config(6))
    revisions = 4
    done = threading.Event()
    seen: list = []

    def write():
        try:
            for i in range(revisions):
                update_series_entry(path, 3, {"tvdb_id": 3, "note": f"rev {i}",
                                              "sources": [{"type": "iview", "show": f"rev-{i}"}]})
        finally:
            done.set()

    # the naps keep a reader from holding the lock, or the GIL, for the whole run
    def read_through_the_writer():
        while not done.is_set():
            seen.append(get_series_entry(path, 3).get("note"))
            check_editable(path)
            time.sleep(0.002)

    def read_the_file_itself():
        # a reader outside the lock (the fetch loop's Config.load is one) takes what
        # is on disk. Windows will not rename over a file that is open, so there the
        # only readers are the ones above.
        while not done.is_set():
            assert len(_plain(path.read_text(encoding="utf-8"))["series"]) == 6
            time.sleep(0.001)

    readers = [read_through_the_writer, read_through_the_writer]
    if sys.platform != "win32":
        readers.append(read_the_file_itself)
    raised = _together([write] + readers)

    assert raised == [None] * (1 + len(readers))
    assert seen
    assert set(seen) <= {None} | {f"rev {i}" for i in range(revisions)}
    assert [p.name for p in tmp_path.iterdir()] == ["config.yml"]


# ── what a form can make one save cost ───────────────────────────────────
# The numbers are written out, not read off web's constants: a cap that moved would
# otherwise take its own test with it.


def test_a_seasons_list_past_a_hundred_is_refused_and_nothing_is_written(web_client):
    """One lock for the process means the save that holds it is the one the series forms
    and every other save wait behind, and a seasons list is the field that costs the
    most per byte: 400 KB of numbers held it for seven seconds. A hundred is room for
    a new list (a stored one that is longer already is test_web_form_caps.py's)."""
    client, config_path, _ = web_client
    config_path.write_text(_config(5), encoding="utf-8", newline="")
    _FakeSonarr.series = [{"tvdbId": 2, "title": "Two", "monitored": True}]
    before = config_path.read_bytes()

    refused = client.post("/series/2/edit", data={
        **_FORM, "seasons": ",".join(str(n) for n in range(1, 102))})

    assert refused.status_code == 400
    assert len(re.findall(r'<p class="error">', refused.get_data(as_text=True))) == 1
    assert config_path.read_bytes() == before

    saved = client.post("/series/2/edit", data={
        **_FORM, "seasons": ",".join(str(n) for n in range(1, 101))})

    assert saved.status_code == 302
    entry = next(s for s in _loads(config_path)["series"] if s["tvdb_id"] == 2)
    assert entry["seasons"] == list(range(1, 101))


def test_a_form_of_two_hundred_kilobytes_is_refused_and_nothing_is_written(web_client):
    """No field on any page here comes near it, and a save of what fits costs a fifth
    of a second at most. Werkzeug's own limit is 500 KB, and what is between is the
    cap this pins."""
    client, config_path, _ = web_client
    config_path.write_text(_config(5), encoding="utf-8", newline="")
    _FakeSonarr.series = [{"tvdbId": 2, "title": "Two", "monitored": True}]
    before = config_path.read_bytes()

    refused = client.post("/series/2/edit", data={**_FORM, "note": "x" * 200_000})

    assert refused.status_code == 413
    assert config_path.read_bytes() == before

    saved = client.post("/series/2/edit", data={**_FORM, "note": "x" * 100_000})

    assert saved.status_code == 302


# ── who waits behind a save ──────────────────────────────────────────────


def _a_save_in_progress(release: threading.Event) -> threading.Thread:
    """The lock held from another thread until `release` is set. It is an RLock, so
    the test holding it itself would let every call of its own straight through."""
    held = threading.Event()

    def save():
        with configwriter._lock:
            held.set()
            release.wait(_JOIN_SECONDS)

    thread = threading.Thread(target=save, daemon=True)
    thread.start()
    assert held.wait(_JOIN_SECONDS)
    return thread


def _get_in_a_thread(app, path: str) -> tuple[threading.Thread, list]:
    """`path` fetched by a thread on a client of its own. Its status goes into the list
    when the page comes back, and never does if the page is stuck."""
    answers: list = []
    thread = threading.Thread(
        target=lambda: answers.append(app.test_client().get(path).status_code), daemon=True)
    thread.start()
    return thread, answers


def test_a_save_in_progress_holds_up_the_series_forms_and_no_other_page(web_client):
    """What waits behind the lock is what goes through configwriter: the series add
    and edit forms (Manage shows' Add and every save do too: see the entry-point test
    above). The pages that read with Config.load (the index, Settings, Manage shows,
    Discover, Grab) never ask for it, so a slow save leaves them answering, and what
    reaches them is the file it leaves behind and not a wait."""
    client, config_path, _ = web_client
    config_path.write_text(_config(5), encoding="utf-8", newline="")
    _FakeSonarr.series = [{"tvdbId": 2, "title": "Two", "monitored": True},
                          {"tvdbId": 999, "title": "New", "monitored": True}]
    app = client.application
    release = threading.Event()
    save = _a_save_in_progress(release)
    try:
        forms = {path: _get_in_a_thread(app, path) for path in ("/series/2/edit", "/series/999")}

        # one at a time: the forms are stuck and cost nothing, and pages rendering
        # together at this file's switch interval take seconds to do what one does in 20 ms
        for path in ("/", "/settings", "/manage", "/discover", "/grab"):
            thread, answers = _get_in_a_thread(app, path)
            thread.join(10)
            assert answers == [200], f"{path} did not answer while a save held the lock"
        for path, (thread, answers) in forms.items():
            thread.join(0.1)
            assert answers == [], f"{path} answered while a save held the lock"
    finally:
        release.set()
        save.join(_JOIN_SECONDS)

    for path, (thread, answers) in forms.items():
        thread.join(_JOIN_SECONDS)
        assert answers == [200], f"{path} did not come back once the save was done"


@pytest.mark.skipif(_PYYAML is None, reason="PyYAML isn't installed, and conftest stubs it out")
def test_config_load_does_not_wait_behind_a_save(tmp_path, monkeypatch):
    """The reads the test above leaves to the fixture's stand-in, made by the real one
    (on the real PyYAML, which is what conftest swaps out)."""
    monkeypatch.setattr(config_module, "yaml", _PYYAML)
    path = _write(tmp_path, "sonarr:\n  url: http://sonarr:8989\n  api_key: k\n\n"
                            "series:\n  - tvdb_id: 2\n    sources:\n      - type: iview\n        show: same\n")
    release = threading.Event()
    save = _a_save_in_progress(release)
    loaded: list = []
    thread = threading.Thread(target=lambda: loaded.append(config_module.Config.load(path)), daemon=True)
    try:
        thread.start()
        thread.join(10)
        assert len(loaded) == 1, "Config.load did not come back while a save held the lock"
        assert [spec.tvdb_id for spec in loaded[0].series] == [2]
    finally:
        release.set()
        save.join(_JOIN_SECONDS)
