"""A stuck message .notified.json couldn't keep goes once per restart, not once a cycle.

A stuck file is marked sent only after the receiver says 2xx, and the mark is
a line in .notified.json. With /config full, or its mount gone read-only, or a
directory sitting where the file should be, that line is never written, so the
next cycle finds the file stuck and not marked, and sends the same message
again: every cycle, for as long as the store stays broken, with only the loop's
backoff to space them out.

The fetch loop remembers what it sent and the store wouldn't take, in
memory, for the life of the process (notify.Notified says how). The memory is
handed down on the config the loop re-reads each cycle, because a Runner, a
Notifier and a Notified are all built afresh every cycle and a set kept on any
of them would remember nothing. The tests that matter most are the ones that
run the loop's own cycle more than once against a store that can't be written:
those are what prove the memory survives a cycle, and everything else here is
what it must and mustn't do while it does.

No test here can reach a network: test_notify's `post` fixture (imported below,
and autouse there) stands in for requests.post.
"""

from __future__ import annotations

import json
import logging
import os
import types
from pathlib import Path

import pytest

from test_notify import (GRABBED, ON, REFUSED, URL, _cfg, _cycle, _no_space, _notified,  # noqa: F401
                         _refuse_replace, _stuck, _stuck_leftover, post)
from test_staging import OURS, _Sonarr, _touch
from reefarr import __main__ as cli
from reefarr import notify
from reefarr import pump as pump_mod
from reefarr.config import ManageSpec, NotifySpec

NAME = f"{OURS}.mkv"


def _loop_cfg(tmp_path):
    """A config as the fetch loop hands one to its Runners: notify on, and the
    loop's memory on it (what cmd_run puts there, and _reload carries over)."""
    cfg = _cfg(tmp_path, ON)
    cfg.notify_unsaved = {}
    return cfg


def _store_down(tmp_path) -> None:
    """.notified.json unwritable and, being a directory, unreadable as well:
    the same OSError a full or read-only /config gives the write, and the only
    way to break this one file and nothing else beside it."""
    _notified(tmp_path).mkdir()


def _store_up(tmp_path) -> None:
    _notified(tmp_path).rmdir()


def _events(post) -> list[tuple[str, str]]:
    return [(b["event"], b["file"]) for b in post.bodies()]


# ── one message, not one a cycle ─────────────────────────────────────────────


def test_an_unwritable_store_costs_one_message_not_one_a_cycle(tmp_path, post):
    cfg = _loop_cfg(tmp_path)
    _stuck_leftover(cfg)
    _store_down(tmp_path)

    for _ in range(4):
        _cycle(cfg, NAME)

    assert _events(post) == [("stuck", NAME)]


def test_without_the_loops_memory_it_still_goes_every_run(tmp_path, post):
    # a one-shot `reefarr run`, or any Runner nobody gave a memory to, has
    # none: with nowhere to write it down, it says it again
    cfg = _cfg(tmp_path, ON)
    _stuck_leftover(cfg)
    _store_down(tmp_path)

    for _ in range(3):
        _cycle(cfg, NAME)

    assert len(post.calls) == 3


def test_the_memory_holds_what_the_store_would_have(tmp_path, post):
    cfg = _loop_cfg(tmp_path)
    path = _stuck_leftover(cfg)
    _store_down(tmp_path)

    notifier = notify.Notifier(cfg)
    notifier.saw(NAME, _stuck(), found_by="import", series="A Show", episode="S2026E25", tvdb_id=1)
    notifier.flush()

    entry = cfg.notify_unsaved[NAME]
    assert (entry["mtime_ns"], entry["series"], entry["episode"], entry["tvdb_id"]) == \
        (path.stat().st_mtime_ns, "A Show", "S2026E25", 1)


# ── send then remember, never the other way round ────────────────────────────


@pytest.mark.parametrize("step", [
    ConnectionError("receiver is down"), TimeoutError("timed out"), 500, 404, 302, None])
def test_a_message_that_didnt_send_is_not_remembered(tmp_path, post, step):
    cfg = _loop_cfg(tmp_path)
    _stuck_leftover(cfg)
    _store_down(tmp_path)
    post.script = [step]

    _cycle(cfg, NAME)
    assert cfg.notify_unsaved == {}
    _cycle(cfg, NAME)      # it goes again, because nobody has heard it
    _cycle(cfg, NAME)      # and now somebody has

    assert len(post.calls) == 2
    assert list(cfg.notify_unsaved) == [NAME]


def test_only_what_was_actually_sent_is_remembered(tmp_path, post):
    # the receiver dies on the second of three: the first is remembered, the
    # second failed and the third was never tried, and both of those go again
    cfg = _loop_cfg(tmp_path)
    names = [NAME, GRABBED, "Tom Scott - S2026E26 [WEBDL-2160p][Opus][AV1]-youtube.mkv"]
    for name in names:
        _touch(cfg.staging_dir, name)
    _store_down(tmp_path)
    post.script = [200, 500]

    _cycle(cfg, *names)
    assert list(cfg.notify_unsaved) == [names[0]]

    _cycle(cfg, *names)
    assert [b["file"] for b in post.bodies()] == [names[0], names[1], names[1], names[2]]
    assert sorted(cfg.notify_unsaved) == sorted(names)


def test_a_file_that_changed_before_the_flush_is_not_remembered(tmp_path, post):
    # found stuck, and by the flush a different file is under the name (or none
    # is): nothing about it is sent, so nothing about it can be said to have been
    cfg = _loop_cfg(tmp_path)
    path = _stuck_leftover(cfg)
    _store_down(tmp_path)
    notifier = notify.Notifier(cfg)
    notifier.saw(NAME, _stuck(), found_by="sweep")
    then = path.stat().st_mtime - 60
    os.utime(path, (then, then))

    notifier.flush()

    assert post.calls == []
    assert cfg.notify_unsaved == {}


# ── it ends with the file ────────────────────────────────────────────────────


def test_a_file_that_leaves_and_comes_back_is_news_again(tmp_path, post):
    # the same name at the same mtime, which a restore from a backup that
    # keeps timestamps gives: only the file having gone in between separates
    # this from the copy already said
    cfg = _loop_cfg(tmp_path)
    path = _stuck_leftover(cfg)
    stamp = path.stat().st_mtime_ns
    _store_down(tmp_path)
    _cycle(cfg, NAME)

    path.unlink()
    _cycle(cfg)
    assert cfg.notify_unsaved == {}

    path.write_bytes(b"x")
    os.utime(path, ns=(stamp, stamp))
    _cycle(cfg, NAME)
    _cycle(cfg, NAME)

    # and no "cleared" for the one that left: that waits for a save that works
    assert _events(post) == [("stuck", NAME), ("stuck", NAME)]


def test_a_file_that_leaves_while_notify_is_off_is_forgotten_too(tmp_path, post):
    # flush() with notify off still forgets what has left (see _forget_gone),
    # and with the store broken there is no file for it to look in, so the
    # memory has to be pruned before that early return
    cfg = _loop_cfg(tmp_path)
    path = _stuck_leftover(cfg)
    stamp = path.stat().st_mtime_ns
    _store_down(tmp_path)
    _cycle(cfg, NAME)

    path.unlink()
    cfg.notify = NotifySpec(enabled=False, url=URL)
    _cycle(cfg)
    assert cfg.notify_unsaved == {}

    cfg.notify = ON
    path.write_bytes(b"x")
    os.utime(path, ns=(stamp, stamp))
    _cycle(cfg, NAME)

    assert _events(post) == [("stuck", NAME), ("stuck", NAME)]


def test_a_staging_dir_that_cant_be_listed_forgets_nothing(tmp_path, monkeypatch, post):
    # unreadable says nothing about whether the file has gone (see _listing), so
    # what was sent stays remembered, and stays suppressed when it can be read
    cfg = _loop_cfg(tmp_path)
    _stuck_leftover(cfg)
    _store_down(tmp_path)
    _cycle(cfg, NAME)

    def refuse(self):
        raise PermissionError(13, "Permission denied", str(self))

    with monkeypatch.context() as m:
        m.setattr(type(cfg.staging_dir), "iterdir", refuse)
        _cycle(cfg)
    assert list(cfg.notify_unsaved) == [NAME]

    _cycle(cfg, NAME)
    assert len(post.calls) == 1


def test_the_memory_is_bounded(tmp_path, monkeypatch, post):
    # a long-lived loop must not grow it for ever. Two limits: it only holds
    # files that are still in staging (below), and, for a staging dir that
    # can't be listed for as long as the process lives, a ceiling of its own,
    # dropping the oldest first
    monkeypatch.setattr(notify, "MAX_UNSAVED", 3)
    cfg = _loop_cfg(tmp_path)
    names = [f"Tom Scott - S2026E{n} [WEBDL-2160p][Opus][AV1]-youtube.mkv" for n in range(20, 25)]
    for name in names:
        _touch(cfg.staging_dir, name)
    _store_down(tmp_path)

    _cycle(cfg, *names)

    assert len(post.calls) == 5
    assert list(cfg.notify_unsaved) == names[-3:]


def test_the_oldest_is_the_one_the_ceiling_drops_even_when_a_name_is_marked_again(
        tmp_path, monkeypatch):
    # a name marked a second time (a fresh copy under it, sent again) is the
    # newest thing in the memory, not still the first
    monkeypatch.setattr(notify, "MAX_UNSAVED", 2)
    unsaved: dict = {}
    store = notify.Notified(_notified(tmp_path), unsaved)

    for name, mtime in [("a.mkv", 1), ("b.mkv", 2), ("a.mkv", 3), ("c.mkv", 4)]:
        store.mark(name, {}, mtime)

    assert list(unsaved) == ["a.mkv", "c.mkv"]
    assert unsaved["a.mkv"]["mtime_ns"] == 3


def test_forgetting_against_a_listing_that_isnt_there_forgets_nothing():
    unsaved = {"a.mkv": {"mtime_ns": 1}}

    notify._forget_unsaved(unsaved, None)

    assert unsaved == {"a.mkv": {"mtime_ns": 1}}


def test_a_copy_under_a_name_the_file_already_has_is_remembered_over_it(tmp_path, monkeypatch, post):
    # .notified.json still holds the copy that was stuck last week. Somebody
    # removed it by hand, the episode was downloaded again, and Sonarr refused
    # that one too; the message went, and the save didn't. The file's word for
    # the name is out of date, and the memory's is the one that counts
    cfg = _loop_cfg(tmp_path)
    path = _stuck_leftover(cfg)
    _notified(tmp_path).write_text(json.dumps({NAME: {"mtime_ns": 1}}), encoding="utf-8")

    with monkeypatch.context() as m:
        m.setattr(notify.os, "replace", _refuse_replace)
        _cycle(cfg, NAME)
        _cycle(cfg, NAME)

    assert len(post.calls) == 1
    assert cfg.notify_unsaved[NAME]["mtime_ns"] == path.stat().st_mtime_ns


def test_a_file_that_is_gone_is_pruned_from_the_memory(tmp_path, post):
    cfg = _loop_cfg(tmp_path)
    names = [f"Tom Scott - S2026E{n} [WEBDL-2160p][Opus][AV1]-youtube.mkv" for n in range(20, 25)]
    for name in names:
        _touch(cfg.staging_dir, name)
    _store_down(tmp_path)
    _cycle(cfg, *names)
    assert sorted(cfg.notify_unsaved) == sorted(names)

    for name in names[:4]:
        (cfg.staging_dir / name).unlink()
    _cycle(cfg)
    assert list(cfg.notify_unsaved) == names[4:]

    (cfg.staging_dir / names[4]).unlink()
    _cycle(cfg)
    assert cfg.notify_unsaved == {}


# ── with a store that works, nothing is held in memory ───────────────────────


def test_a_store_that_works_leaves_the_memory_empty(tmp_path, post):
    cfg = _loop_cfg(tmp_path)
    _stuck_leftover(cfg)

    for _ in range(3):
        _cycle(cfg, NAME)
        assert cfg.notify_unsaved == {}

    assert len(post.calls) == 1
    assert NAME in json.loads(_notified(tmp_path).read_text(encoding="utf-8"))


def test_a_store_that_works_isnt_second_guessed_by_the_memory(tmp_path, post):
    # "lose .notified.json and you are told about each file still stuck once
    # more", the README says, and that stays true in the loop: with the store
    # writable the memory has nothing in it to say otherwise
    cfg = _loop_cfg(tmp_path)
    _stuck_leftover(cfg)

    _cycle(cfg, NAME)
    _notified(tmp_path).unlink()
    _cycle(cfg, NAME)
    _cycle(cfg, NAME)

    assert len(post.calls) == 2


def test_a_restart_does_not_repeat_what_the_file_remembers(tmp_path, post):
    first = _loop_cfg(tmp_path)
    _stuck_leftover(first)
    _cycle(first, NAME)

    restarted = _loop_cfg(tmp_path)     # a new process: a new, empty memory
    _cycle(restarted, NAME)

    assert len(post.calls) == 1


def test_a_store_that_comes_back_is_given_what_was_sent_meanwhile(tmp_path, post):
    cfg = _loop_cfg(tmp_path)
    path = _stuck_leftover(cfg)
    notifier = notify.Notifier(cfg)
    notifier.saw(NAME, _stuck(), found_by="import", series="A Show", episode="S2026E25", tvdb_id=1)
    _store_down(tmp_path)
    notifier.flush()
    _store_up(tmp_path)

    _cycle(cfg, NAME)      # writable again: no repeat, and it is written down now

    kept = json.loads(_notified(tmp_path).read_text(encoding="utf-8"))
    assert kept[NAME]["mtime_ns"] == path.stat().st_mtime_ns
    assert kept[NAME]["series"] == "A Show"
    assert cfg.notify_unsaved == {}
    # so a restart, with no memory, has it from the file
    _cycle(_loop_cfg(tmp_path), NAME)
    assert len(post.calls) == 1
    # and the "cleared" for it, when it goes, is the ordinary one
    path.unlink()
    _cycle(cfg)
    assert _events(post) == [("stuck", NAME), ("cleared", NAME)]
    assert post.bodies("cleared")[0]["series"] == "A Show"


def test_the_save_warning_promises_a_repeat_only_after_a_restart(tmp_path, post, caplog):
    # what the log says has to be true of the loop it is logged from: it does
    # not send the same message again next run
    remembering = _loop_cfg(tmp_path)
    _stuck_leftover(remembering)
    _store_down(tmp_path)

    with caplog.at_level(logging.WARNING, logger="reefarr.notify"):
        _cycle(remembering, NAME)
    said = " ".join(r.getMessage() for r in caplog.records if "couldn't save" in r.getMessage())
    assert "notified again after a restart" in said
    assert "next run" not in said

    caplog.clear()
    forgetful = _cfg(tmp_path, ON)
    with caplog.at_level(logging.WARNING, logger="reefarr.notify"):
        _cycle(forgetful, NAME)
    said = " ".join(r.getMessage() for r in caplog.records if "couldn't save" in r.getMessage())
    assert "notified again next run" in said


# ── the trap: it has to survive what the loop rebuilds every cycle ───────────


class _StopLoop(Exception):
    """Our own way of ending an intentionally-infinite while True in a test."""


def _run_the_loop(tmp_path, monkeypatch, cycles):
    """cmd_run's own loop, for `cycles` cycles, over real Runners and a real
    staging sweep: a Config built afresh on every read (as the real one is),
    Sonarr refusing the one file in staging, and the wait between cycles cut
    out. Returns the Configs that were read."""
    seed = _cfg(tmp_path, ON)
    _stuck_leftover(seed)
    sonarr = _Sonarr(seed.staging_dir, takes_on=())
    read: list = []

    def load(path):
        # the weekly catalogue scan is on by default, and it is somebody
        # else's network
        read.append(_cfg(tmp_path, ON, manage=ManageSpec(enabled=False)))
        return read[-1]

    waits: list = []

    def wait(cfg, sonarr, args, schedule, seconds):
        waits.append(seconds)
        if len(waits) >= cycles:
            raise _StopLoop

    monkeypatch.setattr(cli, "Config", types.SimpleNamespace(load=load))
    monkeypatch.setattr(cli, "Sonarr", lambda *a, **kw: sonarr)
    monkeypatch.setattr(cli, "_wait", wait)
    with pytest.raises(_StopLoop):
        cli.main(["run", "--interval", "60", "--no-refresh-ytdlp"])
    return read


@pytest.mark.parametrize("how", ["full", "directory"])
def test_the_loop_says_it_once_over_cycle_after_cycle(tmp_path, monkeypatch, post, how):
    """The whole point, at the level it has to hold. `full` is /config out of
    space: every save fails, the run fails, the loop backs off. `directory` is
    .notified.json alone refusing: the run still counts as fine. Either way the
    Config, the Runner and its Notifier are rebuilt every cycle, and the file
    that is still stuck is said once."""
    if how == "full":
        monkeypatch.setattr(Path, "write_text", _no_space(Path.write_text))
    else:
        _store_down(tmp_path)

    read = _run_the_loop(tmp_path, monkeypatch, cycles=4)

    assert len(read) >= 5, "a new Config every cycle, or this proves nothing"
    assert [b["file"] for b in post.bodies()] == [NAME]
    assert len({id(c.notify_unsaved) for c in read}) == 1, "one memory, carried from Config to Config"


def test_the_loop_repeats_every_cycle_without_a_memory_to_carry(tmp_path, monkeypatch, post):
    # the control: the same loop, with the memory the loop installs taken
    # away, sends every cycle. So the test above is what tells the two apart,
    # and not a Sonarr or a file that happened to be quiet
    monkeypatch.setattr(cli, "_reload", lambda args, cfg, sonarr: (
        cli.Config.load(args.config), sonarr))
    _store_down(tmp_path)

    _run_the_loop(tmp_path, monkeypatch, cycles=3)

    assert len(post.calls) == 3


def test_a_reload_carries_the_memory_to_the_config_it_reads(tmp_path, monkeypatch):
    old = _loop_cfg(tmp_path)
    old.notify_unsaved[NAME] = {"mtime_ns": 1}
    fresh = _cfg(tmp_path, ON)
    monkeypatch.setattr(cli, "Config", types.SimpleNamespace(load=lambda path: fresh))
    monkeypatch.setattr(cli, "Sonarr", lambda *a, **kw: object())
    args = types.SimpleNamespace(config=tmp_path / "config.yml", limit=None)

    cfg, _ = cli._reload(args, old, object())

    assert cfg is fresh
    assert cfg.notify_unsaved is old.notify_unsaved


def test_a_reload_that_fails_keeps_the_config_and_its_memory(tmp_path, monkeypatch):
    old = _loop_cfg(tmp_path)

    def broken(path):
        raise SystemExit("config.yml: nope")

    monkeypatch.setattr(cli, "Config", types.SimpleNamespace(load=broken))
    args = types.SimpleNamespace(config=tmp_path / "config.yml", limit=None)

    cfg, _ = cli._reload(args, old, object())

    assert cfg is old
    assert cfg.notify_unsaved == {}


def test_a_reload_gives_nothing_to_a_config_that_had_no_memory(tmp_path, monkeypatch):
    # a one-shot run's Config never had one, and a reload of it stays without
    old = _cfg(tmp_path, ON)
    fresh = _cfg(tmp_path, ON)
    monkeypatch.setattr(cli, "Config", types.SimpleNamespace(load=lambda path: fresh))
    monkeypatch.setattr(cli, "Sonarr", lambda *a, **kw: object())
    args = types.SimpleNamespace(config=tmp_path / "config.yml", limit=None)

    cfg, _ = cli._reload(args, old, object())

    assert cfg.notify_unsaved is None


def test_the_download_queues_stuck_message_shares_the_memory(tmp_path, post):
    # the pump builds a Notifier of its own for a stuck import, between
    # cycles. What it sent is what the next cycle's sweep must not send again
    cfg = _loop_cfg(tmp_path)
    _stuck_leftover(cfg)
    _store_down(tmp_path)
    entry = types.SimpleNamespace(series_title="A Show", ident="S2026E25", tvdb_id=1)
    pump = types.SimpleNamespace(_dry=lambda cfg: False)

    pump_mod.Pump._notify_stuck(pump, cfg, entry, NAME, REFUSED)
    pump_mod.Pump._notify_stuck(pump, cfg, entry, NAME, REFUSED)
    _cycle(cfg, NAME)

    assert [(b["event"], b["found_by"]) for b in post.bodies()] == [("stuck", "import")]
