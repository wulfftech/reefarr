"""`reefarr episodemgr` is a command the CLI knows, and it hands the config path to the supervisor.

The container's compose `command:` is ["episodemgr"]. The first deploy of the merged container
restart-looped on "invalid choice: 'episodemgr'": cmd_episodemgr existed and every test called the
supervisor directly, so nothing ever parsed the word the container starts with.
"""

from __future__ import annotations

import reefarr.__main__ as cli
import reefarr.episodemgr as episodemgr


def test_the_container_command_reaches_the_supervisor_with_the_config_path(monkeypatch, tmp_path):
    seen = []
    monkeypatch.setattr(episodemgr, "run", lambda path: seen.append(path) or 0)
    monkeypatch.setattr(cli.Config, "load", staticmethod(lambda path: _Cfg()))
    monkeypatch.setattr(cli, "Sonarr", lambda *a, **k: object())

    config = str(tmp_path / "config.yml")
    assert cli.main(["-c", config, "episodemgr"]) == 0
    assert seen == [config]


class _Cfg:
    dns_fallback = None
    sonarr_url = "http://sonarr.invalid"
    sonarr_api_key = "k"
