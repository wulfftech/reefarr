"""The staging ledger and the loop's caches when their files can't be decoded.

A Runner loads the probe cache, the catalogue cache, the status cache and the
staging ledger in __init__, so a load that raises takes out the whole cycle,
and at every cycle: the loop builds a Runner each time round and none of them
catches an exception from its own constructor. Each of the four catches OSError
and ValueError and nothing else. A file nested too deep for json.loads
("[[[[..." a hundred thousand levels down) makes it raise RecursionError, which
is neither, so a hand-made file of that shape would be a daemon that cannot run
until somebody deletes it. Saves are flat dicts, so nothing here writes one;
somebody has to.

Each is checked against the same three bad files, nested too deep, plain
garbage and bytes that are not UTF-8, and each has to read as an empty cache.
Only the first raises; the other two pin what is already right.

The ledger is the one where empty needs a second look, because it is the only
one of the four that gates something other than a lookup. What it gates is the
reuse of a file already sitting in staging: a file goes to Sonarr, not to the
network, only if the ledger says it came from this very video. An empty ledger
vouches for nothing, so every leftover is downloaded over instead of reused
(costing bandwidth and the run's budget, nothing more) and the file it
replaces is only replaced once the new one has arrived. Nothing is deleted on
the strength of the ledger, and nothing is imported on the strength of an
empty one: safe here means "vouch for nothing", which is what an empty ledger
already is. The test at the bottom runs that through the Runner.
"""

from __future__ import annotations

import json

import pytest

from test_probecache import make_cfg
from test_staging import _episode_and_plan, _runner, _Sonarr, _touch
from reefarr import cutoffcache, staging
from reefarr.cataloguecache import CatalogueCache
from reefarr.probecache import ProbeCache
from reefarr.runner import Runner
from reefarr.statuscache import StatusStore

BAD_FILES = {
    # what json.loads recurses on: no error of its own, a RecursionError
    "too-deep": ("[" * 100000).encode("ascii"),
    "garbage": b"{this is not json at all",
    # Windows-1252 smart quotes and a NUL, not valid UTF-8 anywhere
    "binary": b"\xff\xfe\x00\x80\x93\x94\x00\xc3\x28",
}


@pytest.fixture(params=sorted(BAD_FILES))
def bad_bytes(request):
    return BAD_FILES[request.param]


# ── each on its own ──────────────────────────────────────────────────────────


def test_a_ledger_that_cant_be_decoded_vouches_for_nothing(tmp_path, bad_bytes):
    path = tmp_path / "ledger.json"
    path.write_bytes(bad_bytes)
    ledger = staging.Ledger(path)
    assert not ledger.came_from("x.mkv", "youtube:v1")


def test_a_probe_cache_that_cant_be_decoded_is_an_empty_one(tmp_path, bad_bytes):
    path = tmp_path / "probe.json"
    path.write_bytes(bad_bytes)
    assert ProbeCache(path).lookup("youtube:v1", retry_days=7) is None


def test_a_catalogue_cache_that_cant_be_decoded_is_an_empty_one(tmp_path, bad_bytes):
    path = tmp_path / "catalogue.json"
    path.write_bytes(bad_bytes)
    assert CatalogueCache(path).lookup("1:", ttl_hours=24) is None


def test_a_status_cache_that_cant_be_decoded_is_an_empty_one(tmp_path, bad_bytes):
    path = tmp_path / "status.json"
    path.write_bytes(bad_bytes)
    store = StatusStore(path)
    assert store.get(1) is None
    assert store.staging() == []


def test_a_cutoff_cache_that_cant_be_decoded_is_no_cache(tmp_path, bad_bytes):
    # not loaded by a Runner, but it is the same hole and already shut; pinned
    # here beside the others so it stays that way
    path = tmp_path / "cutoff.json"
    path.write_bytes(bad_bytes)
    assert cutoffcache.read(path) == {}


# ── through the Runner, which loads all four at once ─────────────────────────


def _cfg_with_every_cache_bad(tmp_path, bad_bytes):
    cfg = make_cfg(
        tmp_path,
        catalogue_cache=tmp_path / ".catalogue-cache.json",
        status_cache=tmp_path / ".status.json",
        progress_file=tmp_path / ".progress.json",
    )
    for path in (cfg.probe_cache, cfg.catalogue_cache, cfg.status_cache, staging.ledger_path(cfg)):
        path.write_bytes(bad_bytes)
    return cfg


def test_a_runner_is_built_over_every_cache_being_undecodable(tmp_path, bad_bytes):
    cfg = _cfg_with_every_cache_bad(tmp_path, bad_bytes)
    runner = Runner(cfg, sonarr=None, dry_run=True, verify_parse=False)
    assert runner.cache.lookup("youtube:v1", retry_days=7) is None
    assert runner.catalogue.lookup("1:", ttl_hours=24) is None
    assert runner.status.get(1) is None
    assert not runner.ledger.came_from("x.mkv", "youtube:v1")
    # and left where they are: reading a file is not a reason to remove it
    for path in (cfg.probe_cache, cfg.catalogue_cache, cfg.status_cache, staging.ledger_path(cfg)):
        assert path.read_bytes() == bad_bytes


def test_the_next_save_writes_over_every_undecodable_cache(tmp_path, bad_bytes):
    """Nothing deletes them and nothing logs about them each cycle: the caches
    come back to life the first time the Runner saves, like a truncated one."""
    cfg = _cfg_with_every_cache_bad(tmp_path, bad_bytes)
    runner = Runner(cfg, sonarr=None, dry_run=True, verify_parse=False)
    cfg.staging_dir.mkdir()
    runner.cache.save()
    runner.catalogue.save()
    runner.status.save()
    runner.ledger.save(cfg.staging_dir)
    for path in (cfg.probe_cache, cfg.catalogue_cache, cfg.status_cache, staging.ledger_path(cfg)):
        assert json.loads(path.read_text(encoding="utf-8")) == {}


# ── what an empty ledger does downstream ─────────────────────────────────────


def test_a_leftover_is_downloaded_over_not_trusted_when_the_ledger_cant_be_decoded(
        tmp_path, monkeypatch, bad_bytes):
    """Fail safe means vouch for nothing. The file already in staging shares
    this release's name, and the ledger that would have said whether it is this
    video is unreadable, so it is downloaded over, and Sonarr is handed the new
    match, never the old file on the strength of a name. Nothing is deleted
    that was not replaced, and the ledger that comes out the other end is one
    that can be read again, and vouches for the new file."""
    downloaded: list = []
    runner = _runner(tmp_path, monkeypatch, downloaded, ident="v1")
    # the default is /config/.status.json, and the ledger is beside it
    runner.cfg.status_cache = tmp_path / ".status.json"
    ledger_file = staging.ledger_path(runner.cfg)
    ledger_file.parent.mkdir(parents=True, exist_ok=True)
    ledger_file.write_bytes(bad_bytes)
    runner.ledger = staging.Ledger(ledger_file)      # what Runner.__init__ does
    spec, ep, plan, stem = _episode_and_plan(runner)
    other = _touch(runner.cfg.staging_dir, "Somebody Else - S2026E99 [WEBDL-720p]-youtube.mkv",
                   content=b"not ours")
    _touch(runner.cfg.staging_dir, f"{stem}.mkv", content=b"v0")
    seen = {}

    class _Watching(_Sonarr):
        def scan(self, path, import_mode="Move"):
            seen["bytes"] = (self.staging_dir / path.rsplit("/", 1)[1]).read_bytes()
            return super().scan(path, import_mode)

    runner.sonarr = _Watching(runner.cfg.staging_dir, takes_on=())

    result = runner._fulfil(spec, "A Show", ep, plan)
    runner.ledger.save(runner.cfg.staging_dir)

    assert downloaded == ["v1"], "nothing is vouched for, so the leftover is not reused"
    assert seen["bytes"] == b"v1"
    assert other.read_bytes() == b"not ours", "the ledger is never a reason to remove a file"
    assert result.status == "unimported"             # Sonarr took nothing: the file is still staged
    assert json.loads(ledger_file.read_text(encoding="utf-8")) == {f"{stem}.mkv": "youtube:v1"}
