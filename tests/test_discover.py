"""missing_series(): the diff between what Sonarr monitors and what config.yml
knows how to fetch. Pure logic over two duck-typed stand-ins — Sonarr talks
HTTP for real via the stubbed `requests` module (see conftest.py), which is
more than this needs, so a fake with just the two methods missing_series()
actually calls is enough.
"""

from __future__ import annotations

import types

from reefarr.config import Config, SeriesSpec, SourceSpec
from reefarr.discover import missing_series


class _FakeSonarr:
    def __init__(self, series: list[dict]):
        self._series = series

    def all_series(self) -> list[dict]:
        return self._series


def _sonarr_series(tvdb_id, title, monitored=True) -> dict:
    return {"tvdbId": tvdb_id, "title": title, "monitored": monitored}


def _cfg(tmp_path, series_specs) -> Config:
    return Config(
        sonarr_url="http://sonarr.invalid",
        sonarr_api_key="key",
        staging_dir=tmp_path / "staging",
        sonarr_staging_dir="/downloads/reefarr",
        series=series_specs,
        probe_cache=tmp_path / "probe-cache.json",
    )


def _spec(tvdb_id) -> SeriesSpec:
    return SeriesSpec(tvdb_id=tvdb_id, sources=[SourceSpec(type="iview", options={"show": "whatever"})])


def test_returns_monitored_series_with_no_config_entry(tmp_path):
    sonarr = _FakeSonarr([_sonarr_series(1, "Planet America")])
    cfg = _cfg(tmp_path, [])

    result = missing_series(cfg, sonarr)

    assert result == [{"tvdbId": 1, "title": "Planet America", "monitored": True}]


def test_excludes_series_already_in_config(tmp_path):
    sonarr = _FakeSonarr([_sonarr_series(1, "Planet America"), _sonarr_series(2, "Q&A")])
    cfg = _cfg(tmp_path, [_spec(1)])

    result = missing_series(cfg, sonarr)

    assert [s["tvdbId"] for s in result] == [2]


def test_excludes_unmonitored_series_even_without_a_config_entry(tmp_path):
    sonarr = _FakeSonarr([_sonarr_series(1, "Dead Show", monitored=False)])
    cfg = _cfg(tmp_path, [])

    assert missing_series(cfg, sonarr) == []


def test_sorts_by_title_case_insensitively(tmp_path):
    sonarr = _FakeSonarr([
        _sonarr_series(3, "zebra"),
        _sonarr_series(1, "Apple"),
        _sonarr_series(2, "banana"),
    ])
    cfg = _cfg(tmp_path, [])

    result = missing_series(cfg, sonarr)

    assert [s["title"] for s in result] == ["Apple", "banana", "zebra"]


def test_empty_when_everything_is_already_configured(tmp_path):
    sonarr = _FakeSonarr([_sonarr_series(1, "Planet America")])
    cfg = _cfg(tmp_path, [_spec(1)])

    assert missing_series(cfg, sonarr) == []


# ── CLI wiring: `reefarr discover` ──────────────────────────────────────


def test_cmd_discover_prints_each_missing_series(capsys):
    from reefarr.__main__ import cmd_discover

    sonarr = _FakeSonarr([_sonarr_series(256949, "Planet America")])
    cfg = types.SimpleNamespace(series=[])  # cmd_discover only ever reads .series

    rc = cmd_discover(cfg, sonarr, None)

    out = capsys.readouterr().out
    assert rc == 0
    assert "Planet America" in out
    assert "256949" in out


def test_cmd_discover_reports_nothing_missing(capsys):
    from reefarr.__main__ import cmd_discover

    sonarr = _FakeSonarr([])
    cfg = types.SimpleNamespace(series=[])

    rc = cmd_discover(cfg, sonarr, None)

    assert rc == 0
    assert "nothing missing" in capsys.readouterr().out


def test_cli_discover_subcommand_dispatches_end_to_end(monkeypatch, capsys):
    """argparse wiring: `reefarr discover` reaches cmd_discover with a real
    Config/Sonarr pair, same swap-the-imported-names style as test_cli.py's
    _patch_run_deps."""
    from reefarr import __main__ as cli

    fake_cfg = types.SimpleNamespace(dns_fallback=[], sonarr_url="http://sonarr.invalid", sonarr_api_key="key", series=[])
    monkeypatch.setattr(cli, "Config", types.SimpleNamespace(load=lambda path: fake_cfg))
    monkeypatch.setattr(cli, "Sonarr", lambda *a, **kw: _FakeSonarr([_sonarr_series(5, "Wired Show")]))

    rc = cli.main(["discover"])

    assert rc == 0
    assert "Wired Show" in capsys.readouterr().out
