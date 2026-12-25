"""No test's state lands in the shared /config directory.

Every state file a Config names by default is under /config, which outside a
container is one directory at the root of the drive, shared by every checkout
and every parallel run on the machine. conftest._state_stays_in_tmp_path moves
each of those defaults under the test's own tmp_path. These pin that it does,
for each way a test gets a Config, so a new default path or a new way of
building one can't quietly start writing there again.
"""

from __future__ import annotations

import dataclasses
from pathlib import Path

from reefarr import config as config_mod
from reefarr.config import ManageSpec

from test_probecache import make_cfg, make_runner

VOLUME = Path("/config")


def _state_paths(obj) -> dict:
    """{field: value} for every field whose default is a file under /config."""
    return {f.name: getattr(obj, f.name) for f in dataclasses.fields(obj)
            if isinstance(f.default, Path) and f.default.parent == VOLUME}


def _outside(paths: dict, tmp_path: Path) -> dict:
    return {name: path for name, path in paths.items() if tmp_path not in Path(path).parents}


def test_a_config_built_directly_keeps_every_state_file_in_tmp_path(tmp_path):
    """make_cfg names only probe_cache, which is how the status cache, the
    staging ledger, the progress snapshot and the catalogue cache used to end
    up in /config."""
    cfg = make_cfg(tmp_path)
    paths = {**_state_paths(cfg), **{f"manage.{k}": v for k, v in _state_paths(cfg.manage).items()}}

    # 14 since episode verification's .verify.json
    assert len(paths) == 14, "precondition: every /config default is being looked at"
    assert _outside(paths, tmp_path) == {}


def test_the_download_queue_file_stays_in_tmp_path_both_ways_in(tmp_path, monkeypatch):
    """By name, as well as by the count above: the queue's file is the one a
    test run writing to /config would do most damage with, because a pump
    reads what it finds there as downloads to start. Kills the default being
    moved out from under /config (the fixture then can't see it) and
    Config.load spelling it out as anything but the dataclass's default."""
    assert tmp_path in make_cfg(tmp_path).downloads_file.parents

    monkeypatch.setenv("SONARR_API_KEY", "key")
    monkeypatch.setattr(config_mod.yaml, "safe_load", lambda *a, **k: {"sonarr": {}})
    path = tmp_path / "config.yml"
    path.write_text("safe_load is stubbed", encoding="utf-8")
    loaded = config_mod.Config.load(path).downloads_file

    assert tmp_path in loaded.parents
    assert loaded.name == ".downloads.json"


def test_a_loaded_config_keeps_every_state_file_in_tmp_path(tmp_path, monkeypatch):
    """Config.load spells each default out itself rather than leaving it to the
    dataclass, so it is a separate way in."""
    monkeypatch.setenv("SONARR_API_KEY", "key")
    monkeypatch.setattr(config_mod.yaml, "safe_load", lambda *a, **k: {"sonarr": {}})
    path = tmp_path / "config.yml"
    path.write_text("safe_load is stubbed", encoding="utf-8")

    cfg = config_mod.Config.load(path)

    assert _outside({**_state_paths(cfg), **_state_paths(cfg.manage)}, tmp_path) == {}


def test_a_runner_keeps_what_it_derives_in_tmp_path(tmp_path):
    """The staging ledger and .notified.json have no path of their own: each
    sits beside the status cache, so they follow wherever that went."""
    runner = make_runner(tmp_path)

    assert tmp_path in runner.ledger.path.parents
    assert tmp_path in runner.progress.path.parents
    assert tmp_path in runner.notifier.path.parents


def test_a_path_a_test_names_itself_is_left_alone(tmp_path):
    named = tmp_path / "status.json"

    assert make_cfg(tmp_path, status_cache=named).status_cache == named
    assert ManageSpec(state_file=named).state_file == named
