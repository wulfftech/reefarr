"""The download queue's child: one download, its import, and its report.

fetchone.run is driven with everything that has a side effect handed in: a
Sonarr that answers from lists, a download() that records what it was asked
and makes a file (or doesn't), an import that records when it was called,
and a watchdog that records being armed. The Reporter is the real one,
writing into tmp_path, because the report file is half of the contract with
the pump and is read back here as the pump reads it.

The watchdog is driven one check() at a time, with fake clocks, a fake
getppid and a killer that only records. The real killer is os.killpg(0,
SIGKILL): run under pytest it would take the test run and whatever shell
started it, and on this Windows box it doesn't exist. Nothing here ever lets
it be called.
"""

from __future__ import annotations

import datetime as dt
import io
import json
import logging
import os
import sys
import threading
import types

import pytest

from reefarr import __main__ as cli
from reefarr import credentials, downloads, fetchone, staging, ytdlopts
from reefarr.config import ProviderSpec, QueueSpec, SeriesSpec, SourceSpec

from helpers import episode
from test_probecache import make_cfg

NOW = dt.datetime(2026, 9, 27, 12, tzinfo=dt.timezone.utc)
TVDB = 81189
KEY = "81189:2:5"
ID = "3c9d0e5b7a1f2468"
TOKEN = "0123456789abcdef"
TAIL = " [WEBDL-480p][AAC 2.0][h264]-youtube"
STEM = "Mr. Men - S02E05 - Mr. Uppity" + TAIL
URL = "https://www.youtube.com/watch?v=jMC66Cq9Hd4"
SIBLING = ".tvg-youtube-8wanaz8aj2g"
CS_URL = "https://curiositystream.com/video/2"
CS_STEM = "Mr. Men - S02E05 - Mr. Uppity [WEBDL-1080p][AAC 2.0][h264]-curiositystream"
PASSWORD = "correct horse battery staple"


def raw_payload(**over) -> dict:
    """A valid scheduled payload for KEY, as the pump would send it."""
    raw = {
        "key": KEY, "id": ID, "origin": "cycle",
        "tvdb_id": TVDB, "season": 2, "episode": 5,
        "series_title": "Mr. Men", "episode_title": "Mr. Uppity",
        "source_type": "youtube", "source": "youtube", "video_id": "jMC66Cq9Hd4",
        "url": URL, "stem": STEM, "ytdl": {"player_client": "android"},
        "started_at": "2026-09-27T11:00:00+00:00", "token": TOKEN,
        "protect": [SIBLING],
    }
    raw.update(over)
    return raw


def payload_bytes(**over) -> bytes:
    return json.dumps(raw_payload(**over)).encode("utf-8")


def payload(**over) -> downloads.Payload:
    parsed = downloads.parse_payload(payload_bytes(**over))
    assert isinstance(parsed, downloads.Payload), f"precondition: a valid payload ({parsed})"
    return parsed


def manual(**over) -> downloads.Payload:
    """A manual grab of the same episode: no source type, the grab's source."""
    return payload(**{"origin": "manual", "source_type": None, **over})


def config(tmp_path, **over):
    return make_cfg(tmp_path, series=[SeriesSpec(tvdb_id=TVDB, sources=[SourceSpec(type="youtube")])],
                    credentials_file=tmp_path / "credentials.json", **over)


class FakeSonarr:
    """series_by_tvdb and episodes from what it's given; `raises` on either."""

    def __init__(self, *, series=..., episodes=None, raises=None):
        self.series = {"id": 7, "title": "Mr. Men", "monitored": True} if series is ... else series
        self.episode_list = [episode(season=2, number=5, title="Mr. Uppity")] \
            if episodes is None else episodes
        self.raises = raises
        self.asked: list[str] = []

    def series_by_tvdb(self, tvdb_id):
        self.asked.append("series")
        if self.raises == "series":
            raise ConnectionError("http://sonarr.invalid/api/v3/series refused")
        return self.series if self.series is None or tvdb_id == TVDB else None

    def episodes(self, series_id):
        self.asked.append("episodes")
        if self.raises == "episodes":
            raise ConnectionError("gone")
        return self.episode_list

    def add_series(self, payload):  # pragma: no cover - the test is that it's never called
        raise AssertionError("nothing in the queue may add a series")


class FakeDownload:
    """download()'s stand-in. Makes the finished file under the stem, as the
    real one renames it, unless told to return None or raise."""

    def __init__(self, *, result="file", raises=None, during=None):
        self.result = result
        self.raises = raises
        self.during = during
        self.calls: list[dict] = []

    def __call__(self, cand, staging_dir, stem, cfg, progress_hook=None, keep_stems=()):
        self.calls.append({"cand": cand, "staging_dir": staging_dir, "stem": stem, "cfg": cfg,
                           "progress_hook": progress_hook, "keep_stems": keep_stems})
        if self.during is not None:
            self.during()
        if self.raises is not None:
            raise self.raises
        if self.result is None:
            return None
        staging_dir.mkdir(parents=True, exist_ok=True)
        path = staging_dir / f"{stem}.mkv"
        path.write_bytes(b"video")
        return path


class FakeImport:
    def __init__(self, *, outcome=None, raises=None, during=None):
        self.outcome = outcome or staging.Import("imported", "imported")
        self.raises = raises
        self.during = during
        self.calls: list[tuple] = []

    def __call__(self, sonarr, path, sonarr_dir, *, tick=None):
        self.calls.append((sonarr, path, sonarr_dir, tick))
        if self.during is not None:
            self.during()
        if self.raises is not None:
            raise self.raises
        return self.outcome


class FakeWatchdog:
    def __init__(self):
        self.armed = False
        self.events: list[str] = []

    def arm(self):
        self.armed = True
        self.events.append("arm")

    def disarm(self):
        self.armed = False
        self.events.append("disarm")


class Clock:
    """A wall clock and a monotonic one, moved together."""

    def __init__(self, wall=NOW):
        self.wall = wall
        self.mono_s = 1000.0

    def now(self):
        return self.wall

    def mono(self):
        return self.mono_s

    def advance(self, seconds):
        self.wall += dt.timedelta(seconds=seconds)
        self.mono_s += seconds


class Child:
    """One run() with every piece to hand."""

    def __init__(self, tmp_path, *, cfg=None, sonarr=None, download=None, import_file=None):
        self.cfg = cfg or config(tmp_path)
        self.sonarr = sonarr or FakeSonarr()
        self.download = download or FakeDownload()
        self.import_file = import_file or FakeImport()
        self.clock = Clock()
        self.child_dir = downloads.child_dir_for(self.cfg.downloads_file)
        self.reporter = fetchone.Reporter(self.child_dir, TOKEN, now=self.clock.now,
                                          mono=self.clock.mono)
        self.watchdog = FakeWatchdog()

    def run(self, p=None) -> int:
        return fetchone.run(self.cfg, p or payload(), sonarr=self.sonarr, download=self.download,
                            import_file=self.import_file, reporter=self.reporter,
                            watchdog=self.watchdog)

    def report(self) -> dict | None:
        path = self.child_dir / f"{TOKEN}.json"
        return json.loads(path.read_text(encoding="utf-8")) if path.exists() else None


# ── F1: stdin is input ───────────────────────────────────────────────────


def _no_side_effects(monkeypatch):
    """Everything main() could reach past the payload, made to fail loudly."""
    calls = []

    def load(*a, **k):
        calls.append("Config.load")
        raise AssertionError("config.yml was loaded for a payload that was refused")

    monkeypatch.setattr(fetchone.Config, "load", load)
    monkeypatch.setattr(fetchone, "download", lambda *a, **k: calls.append("download"))
    monkeypatch.setattr(fetchone, "run", lambda *a, **k: calls.append("run"))
    return calls


@pytest.mark.parametrize("body", [
    payload_bytes(stem="../evil"),
    payload_bytes(stem="../evil" + TAIL),
    payload_bytes(token="../x"),
    payload_bytes(token="0123456789ABCDEF"),
    payload_bytes(token=None),
    payload_bytes(started_at=None),
    payload_bytes(started_at="2026-09-27T11:00:00"),   # naive
    payload_bytes(video_id="$SONARR_API_KEY"),
    payload_bytes(protect=["../x"]),
    b"",
    b"not json",
    b"[" * 5000,
], ids=["stem ../evil", "stem ../evil with a tail", "token ../x", "token upper", "no token",
        "no started_at", "naive started_at", "video_id $VAR", "protect ../x", "empty", "not json",
        "nested"])
def test_a_hostile_payload_is_21_and_nothing_is_built(tmp_path, monkeypatch, body):
    """The pump built it from a validated entry, but stdin is still input,
    and it's checked by the file's own rules before anything else happens:
    no config read, no report written, no download."""
    calls = _no_side_effects(monkeypatch)

    assert fetchone.main(tmp_path / "config.yml", io.BytesIO(body)) == fetchone.EXIT_REFUSED

    assert calls == []
    assert not list(tmp_path.rglob("*.json"))


def test_stdin_is_read_no_further_than_64_kib(tmp_path, monkeypatch):
    """A payload is one entry and a list of stems; a stdin that goes on for a
    megabyte isn't one, and reading all of it is memory for nothing. What
    was read is 64 KiB, which parse_payload refuses as too big."""
    calls = _no_side_effects(monkeypatch)
    stream = io.BytesIO(b" " * (1024 * 1024) + payload_bytes())

    assert fetchone.main(tmp_path / "config.yml", stream) == fetchone.EXIT_REFUSED

    assert stream.tell() == downloads.MAX_PAYLOAD_BYTES
    assert calls == []


def test_a_stream_that_hands_back_less_than_asked_is_read_to_the_end():
    """A raw pipe's read(n) can return fewer than n bytes before the end: one
    read would be half a payload, and a refused download."""
    data = payload_bytes()

    class Trickle:
        def __init__(self):
            self.left = data

        def read(self, n):
            chunk, self.left = self.left[:min(n, 100)], self.left[min(n, 100):]
            return chunk

    assert fetchone._read_capped(Trickle(), downloads.MAX_PAYLOAD_BYTES) == data


def test_a_stdin_that_isnt_there_is_an_empty_payload(tmp_path, monkeypatch):
    calls = _no_side_effects(monkeypatch)

    assert fetchone.main(tmp_path / "config.yml", None) == fetchone.EXIT_REFUSED
    assert calls == []


# ── F2: Sonarr is asked again ────────────────────────────────────────────


@pytest.mark.parametrize("case, reason", [
    ("has a file", "Sonarr has it now"),
    ("episode unmonitored", "S02E05 is unmonitored in Sonarr"),
    ("not in config.yml", "Mr. Men isn't in config.yml any more"),
    ("series gone", "Sonarr no longer has that series"),
    ("series unmonitored", "Mr. Men is unmonitored in Sonarr"),
    ("episode gone", "Sonarr has no S02E05 for Mr. Men"),
])
def test_a_scheduled_entry_sonarr_no_longer_wants_is_21_and_never_downloaded(tmp_path, case,
                                                                             reason):
    """It may have waited hours for its turn. Downloading an episode that has
    been filled, unmonitored or taken out of config.yml since is a day of
    somebody else's bandwidth for a file Sonarr refuses."""
    cfg = config(tmp_path)
    sonarr = FakeSonarr()
    if case == "has a file":
        sonarr.episode_list = [episode(season=2, number=5, has_file=True)]
    elif case == "episode unmonitored":
        sonarr.episode_list = [episode(season=2, number=5, monitored=False)]
    elif case == "not in config.yml":
        cfg.series = [SeriesSpec(tvdb_id=1, sources=[])]
    elif case == "series gone":
        sonarr.series = None
    elif case == "series unmonitored":
        sonarr.series["monitored"] = False
    elif case == "episode gone":
        sonarr.episode_list = [episode(season=2, number=6), episode(season=1, number=5)]
    child = Child(tmp_path, cfg=cfg, sonarr=sonarr)

    assert child.run() == fetchone.EXIT_REFUSED

    assert child.download.calls == []
    assert child.watchdog.events == []
    report = child.report()
    assert report["phase"] == "finished"
    assert report["outcome"] == {"state": "refused", "detail": reason}


@pytest.mark.parametrize("case", ["has a file", "episode unmonitored", "not in config.yml",
                                  "series unmonitored"])
def test_a_manual_grab_only_needs_the_episode_to_exist(tmp_path, case):
    """grab_manual's rule: the page offers "has a file already", and the
    person who pasted the link is the match. Only a missing series or
    episode stops it."""
    cfg = config(tmp_path)
    sonarr = FakeSonarr()
    if case == "has a file":
        sonarr.episode_list = [episode(season=2, number=5, has_file=True)]
    elif case == "episode unmonitored":
        sonarr.episode_list = [episode(season=2, number=5, monitored=False)]
    elif case == "not in config.yml":
        cfg.series = []
    elif case == "series unmonitored":
        sonarr.series["monitored"] = False
    child = Child(tmp_path, cfg=cfg, sonarr=sonarr)

    assert child.run(manual()) == fetchone.EXIT_OK

    assert len(child.download.calls) == 1


@pytest.mark.parametrize("case", ["series gone", "episode gone"])
def test_a_manual_grab_for_an_episode_sonarr_lost_is_refused(tmp_path, case):
    sonarr = FakeSonarr()
    if case == "series gone":
        sonarr.series = None
    else:
        sonarr.episode_list = []
    child = Child(tmp_path, sonarr=sonarr)

    assert child.run(manual()) == fetchone.EXIT_REFUSED
    assert child.download.calls == []


# ── F3: not started ──────────────────────────────────────────────────────


@pytest.mark.parametrize("where", ["series", "episodes"])
def test_sonarr_raising_is_22_and_leaves_the_report_at_starting(tmp_path, caplog, where):
    """Nothing was asked of the provider, and it isn't a failure: the pump
    puts it back to wait five minutes and gives the provider its gap back.
    As a crash it would be a failure that burned the gap. The report stays
    at "starting", so the exit code alone decides, and what's logged is
    how it failed, never requests' message, which quotes the URL."""
    child = Child(tmp_path, sonarr=FakeSonarr(raises=where))

    with caplog.at_level(logging.WARNING):
        assert child.run() == fetchone.EXIT_NOT_STARTED

    assert child.download.calls == []
    report = child.report()
    assert report["phase"] == "starting" and report["outcome"] is None
    assert "Sonarr didn't answer (ConnectionError)" in caplog.text
    assert "sonarr.invalid" not in caplog.text


def _stub_yaml(monkeypatch, parsed):
    """Config.load over the stubbed PyYAML: `parsed` is what it parses to, or
    an exception class it raises."""
    import reefarr.config as config_mod

    def safe_load(*a, **k):
        if isinstance(parsed, type) and issubclass(parsed, BaseException):
            raise parsed()
        return parsed

    monkeypatch.setenv("SONARR_API_KEY", "key")
    monkeypatch.setattr(config_mod.yaml, "safe_load", safe_load)


@pytest.mark.parametrize("problem", ["missing", "not yaml", "refused"])
def test_a_config_that_wont_load_is_22(tmp_path, monkeypatch, problem):
    """A half-saved config.yml says nothing about the download, and the
    loop keeps working on its last good one. Raised out of here it would be
    a traceback and exit 1, which the pump counts as a failed download."""
    import reefarr.config as config_mod

    path = tmp_path / "config.yml"
    if problem != "missing":
        path.write_text("safe_load is stubbed", encoding="utf-8")
    _stub_yaml(monkeypatch, config_mod.yaml.YAMLError if problem == "not yaml"
               else {"queue": True})
    ran = []
    monkeypatch.setattr(fetchone, "run", lambda *a, **k: ran.append(1))

    assert fetchone.main(path, io.BytesIO(payload_bytes())) == fetchone.EXIT_NOT_STARTED
    assert ran == []


# ── F4 and F5: the login is resolved here ────────────────────────────────


def _cs_login(tmp_path, monkeypatch):
    for var in credentials.ENV_VARS["curiositystream"]:
        monkeypatch.delenv(var, raising=False)
    credentials.save(tmp_path / "credentials.json", "curiositystream", "viewer@example.com",
                     PASSWORD)


def test_a_scheduled_curiositystream_entry_gets_its_login_here(tmp_path, monkeypatch):
    """The payload names a source type and carries no login; the child
    resolves one the way build() does, from the credential file, with the
    provider's layer under the source's own."""
    _cs_login(tmp_path, monkeypatch)
    cfg = config(tmp_path, providers={"curiositystream": ProviderSpec(ytdl={"format": "b"})})
    cfg.series = [SeriesSpec(tvdb_id=TVDB, sources=[SourceSpec(type="curiositystream")])]
    sent = payload_bytes(source_type="curiositystream", source="curiositystream",
                         video_id="2", url=CS_URL, stem=CS_STEM, ytdl={"player_client": "web"})
    child = Child(tmp_path, cfg=cfg)

    assert child.run(downloads.parse_payload(sent)) == fetchone.EXIT_OK

    opts = child.download.calls[0]["cand"].ytdl_opts
    assert (opts["username"], opts["password"]) == ("viewer@example.com", PASSWORD)
    assert opts["format"] == "b"
    assert opts["extractor_args"] == {"youtube": {"player_client": ["web"]}}
    assert b"viewer@example.com" not in sent and PASSWORD.encode() not in sent
    assert PASSWORD not in json.dumps(child.report())


def test_a_manual_curiositystream_grab_gets_no_login(tmp_path, monkeypatch):
    """runner.grab_manual's rule, unchanged: the grab's own block and nothing
    under or over it. Merging the login into manual grabs would change what a
    pasted address does, and nobody decided that."""
    _cs_login(tmp_path, monkeypatch)
    cfg = config(tmp_path, providers={"curiositystream": ProviderSpec(ytdl={"format": "b"})})
    child = Child(tmp_path, cfg=cfg)

    p = manual(source="curiositystream", video_id="2", url=CS_URL, stem=CS_STEM,
               ytdl={"player_client": "web"})
    assert child.run(p) == fetchone.EXIT_OK

    opts = child.download.calls[0]["cand"].ytdl_opts
    assert opts == ytdlopts.resolve({"player_client": "web"})
    assert "password" not in opts and "username" not in opts


@pytest.mark.parametrize("url", [
    "https://vimeo.com/76979871",
    "https://www.dailymotion.com/video/x7tgad0",
    "https://www.youtube.com/watch?v=jMC66Cq9Hd4",
    "https://evil-curiositystream.com/video/2",
])
def test_a_login_type_with_somebody_elses_address_is_21_and_no_login_is_looked_up(
        tmp_path, monkeypatch, url):
    """.downloads.json is hand-editable. An entry saying curiositystream with
    another site's address would get the CuriosityStream login merged in,
    and yt-dlp picks the extractor by the address: one with a login of its
    own posts it to its own site. Refused before the login is looked up,
    before Sonarr is asked, and with the reason on the page."""
    _cs_login(tmp_path, monkeypatch)
    looked_up = []
    real_get = credentials.get
    monkeypatch.setattr(credentials, "get",
                        lambda *a, **k: looked_up.append(a) or real_get(*a, **k))
    cfg = config(tmp_path)
    cfg.series = [SeriesSpec(tvdb_id=TVDB, sources=[SourceSpec(type="curiositystream")])]
    child = Child(tmp_path, cfg=cfg)
    p = payload(source_type="curiositystream", source="curiositystream", video_id="2", url=url,
                stem=CS_STEM)

    assert child.run(p) == fetchone.EXIT_REFUSED

    assert child.download.calls == []
    assert looked_up == []
    assert child.sonarr.asked == []
    assert child.report()["outcome"] == {
        "state": "refused",
        "detail": "its address isn't on curiositystream's site, so it can't have that login"}


@pytest.mark.parametrize("url", [CS_URL, "https://app.curiositystream.com/video/2"])
def test_a_login_type_on_its_own_site_gets_its_login(tmp_path, monkeypatch, url):
    _cs_login(tmp_path, monkeypatch)
    cfg = config(tmp_path)
    cfg.series = [SeriesSpec(tvdb_id=TVDB, sources=[SourceSpec(type="curiositystream")])]
    child = Child(tmp_path, cfg=cfg)
    p = payload(source_type="curiositystream", source="curiositystream", video_id="2", url=url,
                stem=CS_STEM)

    assert child.run(p) == fetchone.EXIT_OK

    assert child.download.calls[0]["cand"].ytdl_opts["password"] == PASSWORD


@pytest.mark.parametrize("url", [
    "https://www.curiositystream.com/video/2",
    "https://curiositystream.com:443/video/2",
    "https://curiositystream.com./video/2",
    "https://curiositystream.com/collections/2",
    "https://curiositystream.com/?next=/video/2",
])
def test_an_address_on_the_site_its_extractor_doesnt_take_gets_no_login(tmp_path, monkeypatch, url):
    """yt-dlp gives each of these to its generic extractor (or, for the collection, to one that
    hands on every video in it), with the login in the options."""
    _cs_login(tmp_path, monkeypatch)
    cfg = config(tmp_path)
    cfg.series = [SeriesSpec(tvdb_id=TVDB, sources=[SourceSpec(type="curiositystream")])]
    child = Child(tmp_path, cfg=cfg)
    p = payload(source_type="curiositystream", source="curiositystream", video_id="2", url=url,
                stem=CS_STEM)

    assert child.run(p) == fetchone.EXIT_REFUSED
    assert child.download.calls == []
    assert child.report()["outcome"]["detail"] == (
        "its address isn't one curiositystream's extractor takes, so it can't have that login")


def test_a_type_with_no_login_isnt_held_to_its_host(tmp_path):
    """Nothing to leak without a login, and iview's shareUrl is ABC's to
    move: held to its host, every iview download would be refused the day
    it did."""
    child = Child(tmp_path)

    assert child.run(payload(url="https://example.com/watch/1")) == fetchone.EXIT_OK
    assert child.download.calls[0]["cand"].url == "https://example.com/watch/1"


def test_a_manual_grab_isnt_held_to_its_sources_host(tmp_path, monkeypatch):
    """A manual entry has no type, so no login to leak, whatever its source
    field says: it goes, with the grab's block alone."""
    _cs_login(tmp_path, monkeypatch)
    child = Child(tmp_path)

    p = manual(source="curiositystream", video_id="2", url="https://vimeo.com/76979871",
               stem=CS_STEM)
    assert child.run(p) == fetchone.EXIT_OK

    assert "password" not in child.download.calls[0]["cand"].ytdl_opts


def test_options_that_wont_resolve_are_refused_before_the_provider_is_asked(tmp_path,
                                                                            monkeypatch):
    def broken(*a, **k):
        raise ytdlopts.BadOption("nope")

    monkeypatch.setattr(fetchone.sources, "resolve_opts", broken)
    child = Child(tmp_path)

    assert child.run() == fetchone.EXIT_REFUSED

    assert child.download.calls == []
    assert child.report()["outcome"]["state"] == "refused"


# ── F6: a failed download ────────────────────────────────────────────────


def test_a_download_that_comes_back_empty_is_20_with_a_failed_report(tmp_path):
    child = Child(tmp_path, download=FakeDownload(result=None))

    assert child.run() == fetchone.EXIT_FAILED

    assert child.report()["outcome"] == {"state": "failed", "detail": fetchone.FAILED_DETAIL}
    assert child.import_file.calls == []


def test_a_download_that_raises_is_20_and_never_logs_the_password(tmp_path, monkeypatch,
                                                                  caplog):
    """yt-dlp's text is whatever it was given, and a login is in what it was
    given. Withheld whole, in the log and in the report the web shows."""
    _cs_login(tmp_path, monkeypatch)
    cfg = config(tmp_path)
    cfg.series = [SeriesSpec(tvdb_id=TVDB, sources=[SourceSpec(type="curiositystream")])]
    boom = RuntimeError(f"login with {PASSWORD} was refused")
    child = Child(tmp_path, cfg=cfg, download=FakeDownload(raises=boom))
    p = payload(source_type="curiositystream", source="curiositystream", video_id="2",
                url=CS_URL, stem=CS_STEM)

    with caplog.at_level(logging.DEBUG):
        assert child.run(p) == fetchone.EXIT_FAILED

    report = child.report()
    assert report["outcome"]["state"] == "failed"
    assert ytdlopts.WITHHELD in report["outcome"]["detail"]
    assert PASSWORD not in json.dumps(report)
    assert PASSWORD not in caplog.text
    assert child.watchdog.events == ["arm", "disarm"]


def test_the_password_is_withheld_before_the_message_is_cut(tmp_path, monkeypatch):
    """Cut first, a password straddling the cut would no longer match the
    whole password, and its first half would show."""
    _cs_login(tmp_path, monkeypatch)
    cfg = config(tmp_path)
    cfg.series = [SeriesSpec(tvdb_id=TVDB, sources=[SourceSpec(type="curiositystream")])]
    boom = RuntimeError("x" * 270 + PASSWORD)
    child = Child(tmp_path, cfg=cfg, download=FakeDownload(raises=boom))
    p = payload(source_type="curiositystream", source="curiositystream", video_id="2",
                url=CS_URL, stem=CS_STEM)

    child.run(p)

    detail = child.report()["outcome"]["detail"]
    assert ytdlopts.WITHHELD in detail
    assert PASSWORD[:8] not in detail


def test_a_download_that_raises_says_what_it_raised(tmp_path):
    """...and one with no secret in it says what went wrong, cut short."""
    boom = OSError("disk full " + "x" * 1000)
    child = Child(tmp_path, download=FakeDownload(raises=boom))

    assert child.run() == fetchone.EXIT_FAILED

    detail = child.report()["outcome"]["detail"]
    assert detail.startswith("the download stopped with an error: OSError: disk full")
    assert len(detail) < downloads.DETAIL_CHARS


# ── F7 and F8: the import ────────────────────────────────────────────────


def test_importing_is_reported_before_the_import_starts(tmp_path):
    """That report is what frees the entry's place in the queue, and an
    import can sit behind Sonarr's own disk work for many minutes. The
    backstop is disarmed by then: the import has its own cap."""
    seen = []
    child = Child(tmp_path)

    def during():
        seen.append((child.report(), child.watchdog.armed))

    child.import_file.during = during

    assert child.run() == fetchone.EXIT_OK

    report, armed = seen[0]
    assert report["phase"] == "importing"
    assert report["final_name"] == STEM + ".mkv"
    assert armed is False
    # and the name is one the pump will believe
    entry = types.SimpleNamespace(token=TOKEN, stem=STEM)
    assert downloads.read_report(child.child_dir, TOKEN, entry).final_name == STEM + ".mkv"


def test_the_import_is_handed_the_file_the_download_made(tmp_path):
    child = Child(tmp_path)

    child.run()

    sonarr, path, sonarr_dir, tick = child.import_file.calls[0]
    assert sonarr is child.sonarr
    assert path == child.cfg.staging_dir / f"{STEM}.mkv"
    assert sonarr_dir == child.cfg.sonarr_staging_dir
    assert tick == child.reporter.beat


@pytest.mark.parametrize("state", ["imported", "pending", "stuck"])
def test_the_import_outcome_is_the_last_report_and_the_exit_is_0(tmp_path, state):
    child = Child(tmp_path, import_file=FakeImport(outcome=staging.Import(state, f"it was {state}")))

    assert child.run() == fetchone.EXIT_OK

    report = child.report()
    assert report["phase"] == "finished"
    assert report["outcome"] == {"state": state, "detail": f"it was {state}"}
    assert report["final_name"] == STEM + ".mkv"


def test_an_import_that_raises_is_pending_and_still_exit_0(tmp_path):
    """staging.import_file lets sonarr.scan() raise. The file is downloaded
    and sits in staging, and the next sweep hands it over: pending, not a
    failure, and not a traceback that makes the pump count one."""
    child = Child(tmp_path, import_file=FakeImport(raises=ConnectionError("sonarr went away")))

    assert child.run() == fetchone.EXIT_OK

    outcome = child.report()["outcome"]
    assert outcome["state"] == "pending"
    assert "Sonarr couldn't be reached (ConnectionError)" in outcome["detail"]
    assert "staging sweep" in outcome["detail"]


# ── F9: the siblings' temps ──────────────────────────────────────────────


def test_keep_stems_is_the_payloads_protect_list(tmp_path):
    """Beside another download, one stream of a bv*+ba pair can sit idle
    for hours, and this child's stale cleanup would take it for dead."""
    child = Child(tmp_path)

    child.run(payload(protect=[SIBLING, ".tvg-iview-NC2607H023S00"]))

    call = child.download.calls[0]
    assert call["keep_stems"] == (SIBLING, ".tvg-iview-NC2607H023S00")


def test_the_download_is_the_payloads_video_under_its_stem(tmp_path):
    child = Child(tmp_path)

    child.run()

    call = child.download.calls[0]
    cand = call["cand"]
    assert (cand.source, cand.id, cand.url) == ("youtube", "jMC66Cq9Hd4", URL)
    assert call["stem"] == STEM
    assert call["staging_dir"] == child.cfg.staging_dir
    assert call["cfg"] is child.cfg
    assert call["progress_hook"] == child.reporter.hook


def test_the_backstop_is_armed_for_exactly_the_download(tmp_path):
    seen = []
    child = Child(tmp_path)
    child.download.during = lambda: seen.append(child.watchdog.armed)

    child.run()

    assert seen == [True]
    assert child.watchdog.events == ["arm", "disarm"]


# ── the report ───────────────────────────────────────────────────────────


def _reporter(tmp_path):
    clock = Clock()
    reporter = fetchone.Reporter(tmp_path, TOKEN, now=clock.now, mono=clock.mono)
    return reporter, clock, tmp_path / f"{TOKEN}.json"


def _read(path) -> dict:
    return json.loads(path.read_text(encoding="utf-8"))


def test_the_first_bytes_are_a_phase_change_and_written_at_once(tmp_path):
    reporter, clock, path = _reporter(tmp_path)
    reporter.phase("starting")
    clock.advance(0.5)

    reporter.hook({"status": "downloading", "downloaded_bytes": 100, "total_bytes": 400})

    report = _read(path)
    assert report["phase"] == "downloading"
    assert report["downloaded_bytes"] == 100 and report["percent"] == 25.0
    assert report["last_bytes_at"] == downloads.iso(clock.now())


def test_progress_is_written_at_most_every_two_seconds(tmp_path):
    """The hook fires constantly and the report sits on the config volume."""
    reporter, clock, path = _reporter(tmp_path)
    reporter.hook({"status": "downloading", "downloaded_bytes": 1, "total_bytes": 400})
    clock.advance(1)

    reporter.hook({"status": "downloading", "downloaded_bytes": 200, "total_bytes": 400})
    assert _read(path)["downloaded_bytes"] == 1

    clock.advance(1)
    reporter.hook({"status": "downloading", "downloaded_bytes": 300, "total_bytes": 400})
    assert _read(path)["downloaded_bytes"] == 300


def test_a_stream_finishing_reads_as_all_of_it(tmp_path):
    reporter, clock, path = _reporter(tmp_path)
    reporter.hook({"status": "downloading", "downloaded_bytes": 1, "total_bytes": 400})
    clock.advance(2)

    reporter.hook({"status": "finished"})

    report = _read(path)
    assert (report["percent"], report["speed"], report["eta"]) == (100.0, None, 0)


def test_last_bytes_at_moves_only_when_bytes_grow(tmp_path):
    """A stalled download is alive with an old last_bytes_at; that's how the
    page tells a slow server from a dead child. A repeated count, or the
    drop back to 0 when the second stream of a pair starts, isn't bytes."""
    reporter, clock, path = _reporter(tmp_path)
    reporter.hook({"status": "downloading", "downloaded_bytes": 100})
    moved_at = downloads.iso(clock.now())

    for count in (100, 50, 0):
        clock.advance(3)
        reporter.hook({"status": "downloading", "downloaded_bytes": count})
        assert _read(path)["last_bytes_at"] == moved_at

    clock.advance(3)
    reporter.hook({"status": "downloading", "downloaded_bytes": 10})
    assert _read(path)["last_bytes_at"] == downloads.iso(clock.now())


def test_the_heartbeat_rewrites_updated_every_fifteen_seconds_and_nothing_else(tmp_path):
    reporter, clock, path = _reporter(tmp_path)
    reporter.hook({"status": "downloading", "downloaded_bytes": 100})
    before = _read(path)

    clock.advance(14)
    reporter.beat()
    assert _read(path) == before

    clock.advance(1)
    reporter.beat()
    after = _read(path)
    assert after["updated"] == downloads.iso(clock.now())
    assert after["last_bytes_at"] == before["last_bytes_at"]
    assert {k: v for k, v in after.items() if k != "updated"} == \
           {k: v for k, v in before.items() if k != "updated"}


def test_a_hook_that_isnt_progress_writes_nothing(tmp_path):
    reporter, clock, path = _reporter(tmp_path)
    reporter.hook({"status": "downloading", "downloaded_bytes": 100})
    before = _read(path)
    clock.advance(5)

    reporter.hook({"status": "error"})

    assert _read(path) == before


def test_a_bool_is_not_a_byte_count(tmp_path):
    """True is 1 to Python, and would be a byte arriving."""
    reporter, _, path = _reporter(tmp_path)

    reporter.hook({"status": "downloading", "downloaded_bytes": True})

    assert _read(path)["last_bytes_at"] is None


def test_the_first_heartbeat_writes(tmp_path):
    reporter, _, path = _reporter(tmp_path)

    reporter.beat()

    assert _read(path)["phase"] == "starting"


@pytest.mark.parametrize("d", [
    None,
    {"status": "downloading", "downloaded_bytes": "12", "total_bytes": "x"},
    {"status": "downloading", "downloaded_bytes": float("nan"), "total_bytes": 10},
    {"status": "downloading", "downloaded_bytes": True},
    {"status": "error"},
])
def test_the_hook_never_raises_into_yt_dlp(tmp_path, d):
    """An exception out of a progress hook is an exception out of the
    download. Whatever yt-dlp hands it, a report isn't worth one."""
    reporter, _, _ = _reporter(tmp_path)

    reporter.hook(d)


def test_a_float_byte_count_is_counted(tmp_path):
    reporter, _, path = _reporter(tmp_path)

    reporter.hook({"status": "downloading", "downloaded_bytes": 100.7, "total_bytes_estimate": 400.0})

    report = _read(path)
    assert (report["downloaded_bytes"], report["total_bytes"]) == (100, 400)


def test_every_write_holds_the_lock(tmp_path, monkeypatch):
    """yt-dlp calls the hook from its fragment threads, and the watchdog
    calls beat() from its own, and all of them write through one .tmp."""
    reporter, clock, _ = _reporter(tmp_path)
    held = []
    real = downloads.write_report

    def write(*a, **k):
        held.append(reporter._lock.locked())
        return real(*a, **k)

    monkeypatch.setattr(downloads, "write_report", write)
    reporter.phase("starting")
    reporter.hook({"status": "downloading", "downloaded_bytes": 1})
    clock.advance(20)
    reporter.beat()
    reporter.finish("imported", "imported")

    assert held == [True, True, True, True]


def test_hooks_from_many_threads_leave_a_readable_report(tmp_path):
    reporter, clock, path = _reporter(tmp_path)

    def pound(start):
        for n in range(start, start + 50):
            clock.advance(2)
            reporter.hook({"status": "downloading", "downloaded_bytes": n})

    threads = [threading.Thread(target=pound, args=(i * 1000,)) for i in range(4)]
    for t in threads:
        t.start()
    for t in threads:
        t.join()

    assert _read(path)["phase"] == "downloading"


# ── F10: the watchdog ────────────────────────────────────────────────────


class Killed(Exception):
    pass


class Dog:
    """A Watchdog with every outside thing faked, and a config.yml cap the
    test can change."""

    def __init__(self, *, cap=24.0, started=NOW, ppid=4242):
        self.clock = Clock()
        self.parent = ppid
        self.kills: list[int] = []
        self.file_cap: float | None = cap
        self.reads = 0
        self.watchdog = fetchone.Watchdog(
            "config.yml", started, cap, ppid=ppid, now=self.clock.now, mono=self.clock.mono,
            getppid=lambda: self.parent, kill=lambda: self.kills.append(1),
            load_cap=self._load)

    def _load(self, path):
        assert path == "config.yml"
        self.reads += 1
        return self.file_cap

    def at(self, seconds_after_start):
        """Move the clocks to this long after started_at (NOW)."""
        self.clock.advance((NOW + dt.timedelta(seconds=seconds_after_start) - self.clock.wall)
                           .total_seconds())
        return self


# written out rather than read off the module, so a changed constant there
# is a failing test here and not a test that moves with it
GRACE = 15 * 60
REREAD = 5 * 60
DEADLINE = 24 * 3600 + GRACE


def test_a_changed_parent_kills_the_group():
    """The loop that started this download has gone. Outside docker, a new
    loop would start the same entry again on the same temp stem."""
    dog = Dog()
    assert dog.watchdog.check() is None

    dog.parent = 1

    assert dog.watchdog.check() == "orphan"
    assert dog.kills == [1]


def test_the_orphan_check_runs_armed_or_not():
    dog = Dog()
    dog.watchdog.arm()
    dog.parent = 1

    assert dog.watchdog.check() == "orphan"


def test_the_backstop_fires_at_started_at_plus_cap_plus_fifteen_minutes():
    dog = Dog()
    dog.watchdog.arm()

    dog.at(DEADLINE - 1)
    assert dog.watchdog.check() is None and dog.kills == []

    dog.at(DEADLINE)
    assert dog.watchdog.check() == "backstop"
    assert dog.kills == [1]


def test_the_backstop_counts_from_started_at_not_from_the_child_starting():
    """An interrupted entry resumes with its started_at kept: the hours
    before the restart count against the cap."""
    dog = Dog(started=NOW - dt.timedelta(hours=23))
    dog.watchdog.arm()

    dog.at(3600 + GRACE)

    assert dog.watchdog.check() == "backstop"


def test_a_disarmed_backstop_never_fires():
    """Disarmed once download() returns: the import has its own cap."""
    dog = Dog()
    dog.watchdog.arm()
    dog.watchdog.disarm()

    dog.at(DEADLINE * 2)

    assert dog.watchdog.check() is None and dog.kills == []


def test_a_cap_raised_in_config_yml_spares_the_download():
    """Raised to spare one slow download, and it has to spare it here as
    well as in the pump, or the child kills itself on the old cap anyway."""
    dog = Dog()
    dog.watchdog.arm()
    dog.file_cap = 48.0

    dog.at(DEADLINE)
    assert dog.watchdog.check() is None
    assert dog.watchdog.cap_hours == 48.0

    dog.at(48 * 3600 + GRACE)
    assert dog.watchdog.check() == "backstop"


def test_a_cap_lowered_in_config_yml_fires_sooner():
    dog = Dog()
    dog.watchdog.arm()
    dog.file_cap = 2.0

    dog.at(REREAD)
    dog.watchdog.check()
    dog.at(2 * 3600 + GRACE)

    assert dog.watchdog.check() == "backstop"


def test_the_cap_is_read_at_most_every_five_minutes():
    dog = Dog()
    dog.watchdog.arm()
    dog.file_cap = 30.0

    for seconds in range(5, REREAD, 5):
        dog.at(seconds)
        dog.watchdog.check()
    assert dog.reads == 0 and dog.watchdog.cap_hours == 24.0

    dog.at(REREAD)
    dog.watchdog.check()
    assert dog.reads == 1 and dog.watchdog.cap_hours == 30.0

    dog.at(REREAD + 5)
    dog.watchdog.check()
    assert dog.reads == 1


def test_a_cap_raised_a_minute_before_the_deadline_still_counts():
    """The five-minute interval would miss it; the look before firing
    doesn't."""
    dog = Dog()
    dog.watchdog.arm()
    dog.at(DEADLINE - 60)
    dog.watchdog.check()
    reads = dog.reads
    dog.file_cap = 30.0

    dog.at(DEADLINE)

    assert dog.watchdog.check() is None
    assert dog.reads == reads + 1


def test_a_config_yml_that_wont_load_keeps_the_last_good_cap():
    dog = Dog()
    dog.watchdog.arm()
    dog.file_cap = 48.0
    dog.at(REREAD)
    dog.watchdog.check()
    dog.file_cap = None

    dog.at(DEADLINE)
    assert dog.watchdog.check() is None
    assert dog.watchdog.cap_hours == 48.0


@pytest.mark.parametrize("bad", [0, -1, float("nan"), float("inf"), True, "48"])
def test_a_cap_that_isnt_one_keeps_the_last_good_cap(bad):
    dog = Dog()
    dog.watchdog.arm()
    dog.file_cap = bad

    dog.at(REREAD)
    dog.watchdog.check()

    assert dog.watchdog.cap_hours == 24.0


def test_load_cap_reads_queue_max_hours_and_none_for_a_broken_file(tmp_path, monkeypatch):
    path = tmp_path / "config.yml"
    path.write_text("safe_load is stubbed", encoding="utf-8")
    _stub_yaml(monkeypatch, {"queue": {"max_hours": 48}})
    assert fetchone._load_cap(path) == 48

    _stub_yaml(monkeypatch, {"queue": True})
    assert fetchone._load_cap(path) is None
    assert fetchone._load_cap(tmp_path / "missing.yml") is None


def test_the_watchdog_thread_checks_and_beats_until_stopped():
    """start() is what makes any of it happen in the real child."""
    killed = threading.Event()
    beats = []
    parent = [4242]
    watchdog = fetchone.Watchdog("config.yml", NOW, 24.0, ppid=4242, getppid=lambda: parent[0],
                                 kill=killed.set, load_cap=lambda p: 24.0,
                                 beat=lambda: beats.append(1), interval=0.01)
    watchdog.start()
    try:
        deadline = threading.Event()
        deadline.wait(0.1)
        assert beats, "the heartbeat runs on the watchdog's thread"
        parent[0] = 1
        assert killed.wait(5)
    finally:
        watchdog.stop()


def test_the_watchdog_thread_survives_its_own_errors():
    calls = []

    def getppid():
        calls.append(1)
        raise OSError("no")

    def beat():
        calls.append(2)
        raise OSError("no")

    watchdog = fetchone.Watchdog("config.yml", NOW, 24.0, ppid=1, getppid=getppid,
                                 kill=lambda: None, load_cap=lambda p: 24.0, beat=beat,
                                 interval=0.01)
    watchdog.start()
    try:
        done = threading.Event()
        for _ in range(500):
            if calls.count(1) >= 2 and calls.count(2) >= 2:
                break
            done.wait(0.01)
        assert calls.count(1) >= 2 and calls.count(2) >= 2
    finally:
        watchdog.stop()


def test_the_real_watchdog_kills_with_the_group_killer():
    """Every Watchdog in this file was handed a killer that only records.
    The one main() builds takes the default, which is only named here."""
    assert fetchone.Watchdog.__init__.__kwdefaults__["kill"] is fetchone._kill_group


class _Signals:
    """os and signal's process calls, faked, so _kill_group can be run on
    any box without sending anything. raising=False: Windows has none of
    killpg, getpgrp or SIGKILL."""

    def __init__(self, monkeypatch, *, pgrp, pid=500):
        self.sent: list[tuple] = []
        monkeypatch.setattr(fetchone.os, "getpgrp", lambda: pgrp, raising=False)
        monkeypatch.setattr(fetchone.os, "getpid", lambda: pid)
        monkeypatch.setattr(fetchone.os, "killpg", lambda g, s: self.sent.append(("killpg", g, s)),
                            raising=False)
        monkeypatch.setattr(fetchone.os, "kill", lambda p, s: self.sent.append(("kill", p, s)))
        monkeypatch.setattr(fetchone.signal, "SIGKILL", 9, raising=False)


def test_the_group_killer_kills_the_whole_group_it_leads(monkeypatch):
    """The pump starts the child with start_new_session=True, so it leads a
    group of one download: yt-dlp, its fragment threads, its ffmpeg."""
    fake = _Signals(monkeypatch, pgrp=500)

    fetchone._kill_group()

    assert fake.sent == [("killpg", 0, 9)]


def test_the_group_killer_only_kills_itself_in_somebody_elses_group(monkeypatch):
    """Started by hand from a script, the group is the script's, and killing
    that would kill the caller."""
    fake = _Signals(monkeypatch, pgrp=77)

    fetchone._kill_group()

    assert fake.sent == [("kill", 500, 9)]


# The real killer, once, in a process of its own. It leads a new session, as
# the pump starts it, so the group it kills holds it and its sleeping child
# and nothing of this test run's. The script stubs the three runtime
# dependencies the way conftest does, since the child process has no conftest.
_KILLER_SCRIPT = """
import subprocess, sys, time, types

for name, attrs in (("yt_dlp", {"YoutubeDL": object}),
                    ("yt_dlp.utils", {"DownloadError": Exception}),
                    ("requests", {"Session": object}),
                    ("yaml", {"safe_load": lambda *a, **k: {}, "YAMLError": Exception})):
    module = types.ModuleType(name)
    module.__dict__.update(attrs)
    sys.modules[name] = module
sys.modules["yt_dlp"].utils = sys.modules["yt_dlp.utils"]

sleeper = subprocess.Popen([sys.executable, "-c", "import time; time.sleep(60)"])
print(sleeper.pid, flush=True)
from reefarr import fetchone
fetchone._kill_group()
time.sleep(60)
"""


@pytest.mark.skipif(not (hasattr(os, "killpg") and hasattr(os, "waitid")),
                    reason="process groups are POSIX; this box has neither killpg nor waitid")
def test_the_group_killer_really_takes_the_whole_group(tmp_path):
    """yt-dlp's ffmpeg is a child of the child. Killing only the child
    leaves it writing into staging; the group takes it too."""
    import subprocess
    from pathlib import Path

    script = tmp_path / "child.py"
    script.write_text(_KILLER_SCRIPT, encoding="utf-8")
    env = {**os.environ, "PYTHONPATH": str(Path(__file__).resolve().parent.parent)}
    proc = subprocess.Popen([sys.executable, str(script)], stdout=subprocess.PIPE, env=env,
                            start_new_session=True)
    try:
        grandchild = int(proc.stdout.readline())
        assert proc.wait(timeout=30) == -9
        # reparented to init when its parent died, and reaped there
        gone = threading.Event()
        for _ in range(100):
            try:
                os.kill(grandchild, 0)
            except ProcessLookupError:
                break
            gone.wait(0.05)
        else:
            os.kill(grandchild, 9)
            pytest.fail("the sleeping grandchild outlived the group kill")
    finally:
        if proc.poll() is None:
            os.killpg(proc.pid, 9)
            proc.wait()


# ── the log ──────────────────────────────────────────────────────────────


def test_every_line_is_labelled_with_the_episode_and_video_once():
    stream = io.StringIO()
    handlers = [logging.StreamHandler(stream), logging.StreamHandler(stream)]
    logger = logging.getLogger("reefarr.test_fetchone_label")
    logger.propagate = False
    for handler in handlers:
        handler.setFormatter(logging.Formatter("%(levelname)s %(message)s"))
        logger.addHandler(handler)
    try:
        fetchone._label_log(payload(), handlers=handlers)
        logger.warning("got %d of %s", 5, "it")
    finally:
        for handler in handlers:
            logger.removeHandler(handler)

    assert stream.getvalue().splitlines() == [
        "WARNING [S02E05 youtube:jMC66Cq9Hd4] got 5 of it",
        "WARNING [S02E05 youtube:jMC66Cq9Hd4] got 5 of it",
    ]


def test_with_no_handlers_named_the_label_goes_on_the_root_loggers():
    """What main() calls. _log_setup hangs the container log's handler on the
    root logger, and every reefarr logger propagates up to it; a label on
    any other logger's handlers would be on none at all, and the child's lines
    would go out unlabelled."""
    stream = io.StringIO()
    handler = logging.StreamHandler(stream)
    handler.setFormatter(logging.Formatter("%(message)s"))
    root = logging.getLogger()
    root.addHandler(handler)
    try:
        fetchone._label_log(payload())
        fetchone.log.warning("from the child")
    finally:
        root.removeHandler(handler)
        # pytest's own capture handlers hang on the root too, and were given
        # the label as well: taken off again so no later test's lines wear it
        for each in [handler, *root.handlers]:
            for label in [f for f in each.filters if isinstance(f, fetchone._Label)]:
                each.removeFilter(label)

    assert stream.getvalue().splitlines() == ["[S02E05 youtube:jMC66Cq9Hd4] from the child"]


# ── main(), wired to the real pieces ─────────────────────────────────────


def test_main_wires_the_real_pieces_together(tmp_path, monkeypatch):
    """Everything main() builds, stood in for at the module's own names:
    the config it loads is the one run() gets, the report goes beside the
    queue file, the watchdog gets the cap, the payload's start and the
    parent as it was first thing, and is started."""
    path = tmp_path / "config.yml"
    path.write_text("safe_load is stubbed", encoding="utf-8")
    _stub_yaml(monkeypatch, {"queue": {"max_hours": 30}})
    # one nobody would type by accident: a Sonarr built without it answers
    # 401 to every re-check, and every queued download is 22 for ever
    monkeypatch.setenv("SONARR_API_KEY", "the-child's-own-sonarr-key")
    monkeypatch.setattr(fetchone.os, "getppid", lambda: 4242)
    monkeypatch.setattr(fetchone, "_label_log", lambda p: labelled.append(p.key))
    labelled: list[str] = []
    dogs = []

    class Dog_:
        def __init__(self, config_path, started_at, cap, *, ppid, beat):
            self.args = (config_path, started_at, cap, ppid, beat)
            self.started = False
            dogs.append(self)

        def start(self):
            self.started = True

    monkeypatch.setattr(fetchone, "Watchdog", Dog_)
    got = {}

    def fake_run(cfg, p, **kw):
        got.update(cfg=cfg, payload=p, **kw)
        return 0

    monkeypatch.setattr(fetchone, "run", fake_run)

    assert fetchone.main(path, io.BytesIO(payload_bytes())) == 0

    cfg = got["cfg"]
    assert cfg.queue.max_hours == 30
    assert got["payload"] == payload()
    assert labelled == [KEY]
    assert got["download"] is fetchone.download
    assert got["import_file"] is staging.import_file
    assert got["sonarr"].url == cfg.sonarr_url.rstrip("/")
    assert cfg.sonarr_api_key == "the-child's-own-sonarr-key"
    assert got["sonarr"].api_key == cfg.sonarr_api_key
    assert got["reporter"]._dir == downloads.child_dir_for(cfg.downloads_file)
    assert got["reporter"]._token == TOKEN
    dog = dogs[0]
    assert got["watchdog"] is dog and dog.started
    assert dog.args == (path, payload().started_at, 30, 4242, got["reporter"].beat)


def test_no_sigterm_handler_is_installed_by_main_or_run(tmp_path, monkeypatch):
    """The default action, ending the process, is the one wanted. A handler
    that raised into yt-dlp would unwind into ThreadPoolExecutor.shutdown
    (wait=True), which can wait for ever on a fragment thread stuck on a
    silent socket, and the pump would need its KILL anyway. main() is run
    with its collaborators stood in for, as above, and run() whole."""
    installed = []
    monkeypatch.setattr(fetchone.signal, "signal", lambda *a: installed.append(a))
    before = fetchone.signal.getsignal(fetchone.signal.SIGTERM)

    path = tmp_path / "config.yml"
    path.write_text("safe_load is stubbed", encoding="utf-8")

    class Dog_:
        def __init__(self, *a, **k):
            pass

        def start(self):
            pass

    # a scoped patch for main()'s half, so the real run() and Watchdog are back
    # for the second; monkeypatch.undo() would take conftest's move of the state
    # files into tmp_path with it, and Child.run() then writes to the real /config
    with pytest.MonkeyPatch.context() as mp:
        _stub_yaml(mp, {"sonarr": {}})
        mp.setattr(fetchone, "_label_log", lambda p: None)
        mp.setattr(fetchone, "Watchdog", Dog_)
        mp.setattr(fetchone, "run", lambda *a, **k: 0)
        assert fetchone.main(path, io.BytesIO(payload_bytes())) == 0

    assert Child(tmp_path).run() == fetchone.EXIT_OK

    assert installed == []
    assert fetchone.signal.getsignal(fetchone.signal.SIGTERM) == before


# ── F11: the hidden subcommand ───────────────────────────────────────────


class _Stdin:
    def __init__(self, data: bytes):
        self.buffer = io.BytesIO(data)


def test_fetch_one_reaches_the_child_with_the_config_path_and_stdin(tmp_path, monkeypatch):
    """Dispatched before main() loads any config: here there's no config.yml
    at all, which main()'s own Config.load would stop on."""
    seen = []
    monkeypatch.setattr(fetchone, "main",
                        lambda config_path, stdin: seen.append((config_path, stdin.read())) or 21)
    monkeypatch.setattr(sys, "stdin", _Stdin(b"the payload"))

    assert cli.main(["-c", str(tmp_path / "nowhere.yml"), "fetch-one"]) == 21

    assert seen == [(str(tmp_path / "nowhere.yml"), b"the payload")]


def test_fetch_one_over_a_broken_config_is_22_not_a_traceback(tmp_path, monkeypatch):
    import reefarr.config as config_mod

    path = tmp_path / "config.yml"
    path.write_text("safe_load is stubbed", encoding="utf-8")
    _stub_yaml(monkeypatch, config_mod.yaml.YAMLError)
    monkeypatch.setattr(sys, "stdin", _Stdin(payload_bytes()))

    assert cli.main(["-c", str(path), "fetch-one"]) == fetchone.EXIT_NOT_STARTED


def test_fetch_one_with_nothing_on_stdin_is_21(tmp_path, monkeypatch):
    """What the deploy gate runs in the real image: `fetch-one </dev/null`."""
    monkeypatch.setattr(sys, "stdin", _Stdin(b""))

    assert cli.main(["-c", str(tmp_path / "config.yml"), "fetch-one"]) == fetchone.EXIT_REFUSED


def test_fetch_one_with_no_stdin_at_all_is_21(tmp_path, monkeypatch):
    monkeypatch.setattr(sys, "stdin", None)

    assert cli.main(["-c", str(tmp_path / "config.yml"), "fetch-one"]) == fetchone.EXIT_REFUSED


def test_fetch_one_is_not_in_help(capsys):
    with pytest.raises(SystemExit) as raised:
        cli.main(["--help"])
    text = capsys.readouterr().out

    assert raised.value.code == 0
    assert "fetch-one" not in text
    assert "command ..." in text
