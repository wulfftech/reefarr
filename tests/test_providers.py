"""Provider settings: the layer between "this box" and "this one address".

The budget is the reason this layer exists. A single global max_per_run is spent
by whichever series is processed first, so a run that finds thirty YouTube
episodes never reaches CuriosityStream at all — and the provider you most want
to go easy on is the paid one with a rate limit, which is precisely the one a
global counter starves.
"""

from __future__ import annotations

import pytest

from helpers import candidate, episode
from reefarr import ytdlopts
from reefarr.config import ProviderSpec, SeriesSpec, SourceSpec
from reefarr.sources import build


# ── config ─────────────────────────────────────────────────────────────────


def load(raw, tmp_path, monkeypatch):
    import reefarr.config as config_mod

    monkeypatch.setenv("SONARR_API_KEY", "key")
    monkeypatch.setattr(config_mod.yaml, "safe_load", lambda *a, **k: raw)
    path = tmp_path / "config.yml"
    path.write_text("safe_load is stubbed", encoding="utf-8")
    return config_mod.Config.load(path)


SERIES = [{"tvdb_id": 1, "sources": [{"type": "youtube", "url": "https://example.invalid/a"}]}]


def test_a_provider_block_is_read(tmp_path, monkeypatch):
    cfg = load({"series": SERIES, "providers": {"curiositystream": {"max_per_run": 3}}},
               tmp_path, monkeypatch)
    assert cfg.provider("curiositystream").max_per_run == 3


def test_a_provider_with_no_block_gets_the_defaults(tmp_path, monkeypatch):
    """Never None, so no caller has to decide what a missing block means."""
    cfg = load({"series": SERIES}, tmp_path, monkeypatch)
    assert cfg.provider("youtube") == ProviderSpec(max_per_run=None, ytdl={})


def test_a_provider_yt_dlp_block_is_validated_at_load(tmp_path, monkeypatch):
    with pytest.raises(SystemExit) as raised:
        load({"series": SERIES,
              "providers": {"youtube": {"yt_dlp": {"player_client": "android; rm -rf /"}}}},
             tmp_path, monkeypatch)
    assert "providers.youtube" in str(raised.value)


# ── the yt-dlp layering: global, provider, source ──────────────────────────


def test_a_provider_default_reaches_a_source_that_sets_nothing():
    source = build("youtube", {"url": "https://example.invalid/a"},
                   None, {"player_client": "ios"})
    assert source.ytdl_opts == ytdlopts.resolve({"player_client": "ios"})


def test_a_source_beats_its_provider():
    """The whole point of three layers. ZeeKay needs `android`; nothing else on
    YouTube should be dragged down to what android is served."""
    source = build("youtube",
                   {"url": "https://example.invalid/a", "yt_dlp": {"player_client": "android"}},
                   None, {"player_client": "ios"})
    clients = source.ytdl_opts["extractor_args"]["youtube"]["player_client"]
    assert clients == ["android"]


def test_layers_combine_where_they_do_not_collide():
    source = build("youtube",
                   {"url": "https://example.invalid/a", "yt_dlp": {"player_client": "android"}},
                   None, {"format": "bv*[height<=720]+ba/b"})
    assert source.ytdl_opts["format"] == "bv*[height<=720]+ba/b"
    assert source.ytdl_opts["extractor_args"]["youtube"]["player_client"] == ["android"]


# what each source type needs to be constructed at all — the layering under
# test doesn't care, but build() can't be asked without them
_CONSTRUCT = {
    "curiositystream": {"series": "2"},
    "iview": {"show": "planet-america"},
    "tenplay": {"show": "the-loud-house"},
    "youtube": {"url": "https://example.invalid/a"},
}


@pytest.mark.parametrize("kind", sorted(_CONSTRUCT))
def test_resolve_opts_is_exactly_what_build_hangs_on_the_source(kind, tmp_path, monkeypatch):
    """resolve_opts() is build()'s option half, so the options can be put back
    together from a source type and its stored block where there is no source
    object. If build() kept its own copy of the layering, the two would drift
    and the only symptom would be one download quietly getting another format
    or no login. Every layer is in play: provider under source, and a login on
    the type that takes one. The pinned values below stop both drifting the
    same wrong way together."""
    from reefarr import credentials
    from reefarr.sources import REGISTRY, resolve_opts

    assert set(_CONSTRUCT) == set(REGISTRY), "a new source type needs its row here"
    for var in (v for pair in credentials.ENV_VARS.values() for v in pair):
        monkeypatch.delenv(var, raising=False)
    store = tmp_path / "credentials.json"
    for service in {cls.NETRC_SERVICE for cls in REGISTRY.values()} - {None}:
        credentials.save(store, service, "viewer@example.com", "hunter2")
    provider = {"format": "bv*[height<=720]+ba/b", "player_client": "ios"}
    own = {"player_client": "android"}

    built = build(kind, {**_CONSTRUCT[kind], "yt_dlp": own}, store, provider).ytdl_opts
    alone = resolve_opts(kind, own, store, provider)

    assert alone == built
    assert alone["format"] == "bv*[height<=720]+ba/b"
    assert alone["extractor_args"]["youtube"]["player_client"] == ["android"]
    if REGISTRY[kind].NETRC_SERVICE:
        assert (alone["username"], alone["password"]) == ("viewer@example.com", "hunter2")
    else:
        assert "password" not in alone


# ── the budget ─────────────────────────────────────────────────────────────


def runner_with(tmp_path, providers, max_per_run=20):
    from test_probecache import make_runner

    runner = make_runner(tmp_path, max_per_run=max_per_run)
    runner.cfg.providers = providers
    runner.cfg.provider = lambda name: providers.get(name) or ProviderSpec()
    runner.provider_budget = {
        name: spec.max_per_run for name, spec in providers.items()
        if spec.max_per_run is not None
    }
    return runner


def test_a_provider_with_no_budget_of_its_own_is_never_blocked_by_one(tmp_path):
    runner = runner_with(tmp_path, {"curiositystream": ProviderSpec(max_per_run=3)})
    assert runner._budget_spent("youtube") is None


def test_a_provider_budget_blocks_only_that_provider(tmp_path):
    runner = runner_with(tmp_path, {"curiositystream": ProviderSpec(max_per_run=3)})
    runner.provider_budget["curiositystream"] = 0

    assert runner._budget_spent("curiositystream") is not None
    assert runner._budget_spent("youtube") is None, "the global budget still has room"


def test_the_global_budget_still_stops_everything(tmp_path):
    runner = runner_with(tmp_path, {"curiositystream": ProviderSpec(max_per_run=3)})
    runner.budget = 0
    assert "max_per_run=20" in runner._budget_spent("curiositystream")


def test_the_message_says_which_counter_refused(tmp_path):
    """Two different situations with two different fixes. Reporting the wrong
    one sends somebody to change the wrong number."""
    runner = runner_with(tmp_path, {"curiositystream": ProviderSpec(max_per_run=3)})
    runner.provider_budget["curiositystream"] = 0

    reason = runner._budget_spent("curiositystream")
    assert reason == "curiositystream: max_per_run=3 reached"

    runner.budget = 0
    assert runner._budget_spent("curiositystream") == "max_per_run=20 reached"


def test_a_zero_provider_budget_turns_that_provider_off(tmp_path):
    """A legitimate thing to want: keep a source configured, stop grabbing from
    it for now, without editing every series that uses it."""
    runner = runner_with(tmp_path, {"youtube": ProviderSpec(max_per_run=0)})
    assert runner._budget_spent("youtube") is not None


# ── and it is actually spent, in the runner ────────────────────────────────


class _FakeSource:
    name = "youtube"
    ytdl_opts: dict = {}

    def __init__(self, cands):
        self._cands = cands

    def enumerate(self, limit):
        return self._cands

    def resolve(self, cand):
        return cand


def test_a_grab_spends_both_counters(tmp_path, monkeypatch):
    import reefarr.runner as runner_mod
    from test_probecache import make_runner

    cand = candidate(source="youtube", ident="v1", title="A Real Episode",
                     air="2026-08-17", resolved=True)
    monkeypatch.setattr(runner_mod, "build",
                        lambda *a, **k: _FakeSource([cand]))
    monkeypatch.setattr(runner_mod, "download", lambda *a, **k: tmp_path / "out.mkv")

    class _Sonarr:
        scanned: list = []

        def scan(self, path, import_mode="Move"):
            type(self).scanned.append(path)
            return {}

        def wait_for_command(self, command_id, timeout, **kw):
            return None  # nothing to follow; the downloaded path doesn't exist, so it reads as imported

    runner = make_runner(tmp_path, max_per_run=20)
    runner.sonarr = _Sonarr()
    runner.cfg.providers = {"youtube": ProviderSpec(max_per_run=2)}
    runner.cfg.provider = lambda name: runner.cfg.providers.get(name) or ProviderSpec()
    runner.provider_budget = {"youtube": 2}
    runner.verify_parse = False
    runner.dry_run = False  # make_runner defaults it on; the budget is what's under test

    ep = episode(title="A Real Episode", air="2026-08-17")
    spec = SeriesSpec(tvdb_id=1, sources=[SourceSpec(type="youtube", options={"url": "u"})])
    result = runner._fulfil(spec, "A Show", ep, runner._plan(spec, [ep], "A Show"))

    assert result.status == "grabbed", result.detail
    assert runner.budget == 19
    assert runner.provider_budget["youtube"] == 1


def test_an_exhausted_provider_reports_budget_not_failure(tmp_path, monkeypatch):
    import reefarr.runner as runner_mod
    from test_probecache import make_runner

    cand = candidate(source="youtube", ident="v1", title="A Real Episode",
                     air="2026-08-17", resolved=True)
    monkeypatch.setattr(runner_mod, "build", lambda *a, **k: _FakeSource([cand]))

    runner = make_runner(tmp_path, max_per_run=20)
    runner.cfg.providers = {"youtube": ProviderSpec(max_per_run=1)}
    runner.cfg.provider = lambda name: runner.cfg.providers.get(name) or ProviderSpec()
    runner.provider_budget = {"youtube": 0}
    runner.verify_parse = False
    runner.dry_run = False  # a dry run never reaches the budget check

    ep = episode(title="A Real Episode", air="2026-08-17")
    spec = SeriesSpec(tvdb_id=1, sources=[SourceSpec(type="youtube", options={"url": "u"})])
    result = runner._fulfil(spec, "A Show", ep, runner._plan(spec, [ep], "A Show"))

    assert result.status == "budget"
    assert result.detail == "youtube: max_per_run=1 reached"
    assert result.release, "it found the episode — it just isn't taking it this run"
