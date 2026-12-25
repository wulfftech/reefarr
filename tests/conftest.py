"""Test scaffolding.

yt-dlp, requests and PyYAML are runtime deps of the container, not of the test
run — every one of them costs a large install to assert things about pure string
and date logic. So they get stubbed at import time instead. Any test that needs
real network behaviour doesn't belong in this file's blast radius.
"""

from __future__ import annotations

import dataclasses
import functools
import sys
import types
from pathlib import Path

import pytest

# the two nets every test runs under (tests/_hygiene.py); autouse, so importing them is all it takes
from _hygiene import (  # noqa: F401
    _no_memory_guard_outlives_its_test,
    _nothing_reaches_the_real_config,
)


def _stub(name: str, **attrs) -> types.ModuleType:
    mod = types.ModuleType(name)
    for k, v in attrs.items():
        setattr(mod, k, v)
    sys.modules[name] = mod
    return mod


class _FakeYoutubeDL:
    """Records what it was asked for; returns whatever the test queued."""

    queue: list = []
    calls: list = []
    # every option dict a YoutubeDL was constructed with, in order. Separate
    # from `calls` so the (url, download) assertions already written against
    # that keep reading as one tuple per request.
    opts_seen: list = []

    def __init__(self, opts):
        self.opts = opts
        type(self).opts_seen.append(opts)

    def __enter__(self):
        return self

    def __exit__(self, *exc):
        return False

    def extract_info(self, url, download=False):
        type(self).calls.append((url, download))
        return type(self).queue.pop(0) if type(self).queue else {}


class DownloadError(Exception):
    pass


_stub("yt_dlp", YoutubeDL=_FakeYoutubeDL)
_stub("yt_dlp.utils", DownloadError=DownloadError)
sys.modules["yt_dlp"].utils = sys.modules["yt_dlp.utils"]


class _FakeSession:
    def __init__(self):
        self.headers = {}


_stub("requests", Session=_FakeSession)


class YAMLError(Exception):
    """The base of every error PyYAML raises. Config.load tells its own errors
    from anything else by it, so a test can raise one PyYAML would."""


_stub("yaml", safe_load=lambda *a, **k: {}, YAMLError=YAMLError)


# the volume both containers mount, and where every state file defaults to
_VOLUME = Path("/config")


@pytest.fixture(autouse=True)
def _no_placeholder_titles_from_another_test():
    """naming's extra placeholder titles are the process's, set by each Runner."""
    from reefarr import naming
    naming.use_placeholders(())
    yield
    naming.use_placeholders(())


@pytest.fixture(autouse=True)
def _no_sonarr_library_from_another_test():
    """sonarr's library cache is the process's (sonarr._LIBRARIES), and every test's
    fake Sonarr is at one of a few addresses: a library one test fetched would be
    handed to the next for ten seconds."""
    from reefarr import sonarr
    sonarr._LIBRARIES.clear()
    yield
    sonarr._LIBRARIES.clear()


@pytest.fixture(autouse=True)
def _state_stays_in_tmp_path(tmp_path, monkeypatch):
    """Every state file a Config or ManageSpec defaults to, moved under tmp_path.

    Those defaults are /config/..., which in a container is the shared volume
    and outside one is a directory at the root of the drive (D:\\config on a
    Windows checkout), shared by every checkout, worktree and parallel run on
    the machine. A test that built a Config without naming every path wrote
    live-looking state there: test_probecache.make_cfg named only probe_cache,
    so every Runner built from it saved the status cache, the staging ledger,
    the progress snapshot and the catalogue cache to /config, and read back
    whatever another run had left. Two runs could race, and a test could pass
    or fail on a file it never wrote.

    Here rather than in each helper, because tests build a Config or a
    ManageSpec in twenty-odd places across ten files, Config.load builds one
    too, and the next helper written would have to remember every path again. Only a path still at its default
    moves, so a test that names its own file keeps it. It goes to
    <tmp_path>/config/ under the same name, the layout the container has, and
    the writers already create the directory.
    """
    from reefarr import config as config_mod

    state = tmp_path / "config"
    for cls in (config_mod.Config, config_mod.ManageSpec):
        defaults = {f.name: f.default for f in dataclasses.fields(cls)
                    if isinstance(f.default, Path) and f.default.parent == _VOLUME}
        real = cls.__init__

        @functools.wraps(real)
        def init(self, *args, _real=real, _defaults=defaults, **kwargs):
            _real(self, *args, **kwargs)
            for name, default in _defaults.items():
                if getattr(self, name) == default:
                    setattr(self, name, state / default.name)

        monkeypatch.setattr(cls, "__init__", init)


@pytest.fixture
def ydl():
    """Hand a test control of the fake yt-dlp, and reset it afterwards."""
    _FakeYoutubeDL.queue = []
    _FakeYoutubeDL.calls = []
    _FakeYoutubeDL.opts_seen = []
    yield _FakeYoutubeDL
    _FakeYoutubeDL.queue = []
    _FakeYoutubeDL.calls = []
    _FakeYoutubeDL.opts_seen = []
