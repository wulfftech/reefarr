"""The reefarr-episodemgr service in docker-compose.yml: the splitter and verification in one
container. Library read-only at Sonarr's path, staging read-write for the splitter's pieces, two
CPUs shared at the lowest share, and healthy only while both daemons' files are fresh."""

from __future__ import annotations

from test_fallback_compose import ROOT, _service


def test_it_runs_the_episodemgr_command_under_tini():
    block = _service("reefarr-episodemgr")
    assert 'command: ["episodemgr"]' in block
    assert "init: true" in block and "restart: unless-stopped" in block


def test_it_sees_the_library_read_only_at_sonarrs_path():
    block = _service("reefarr-episodemgr")
    assert "- /media/tv:/tv:ro" in block
    assert "- /media/downloads/reefarr:/staging" in block
    assert "- ./config:/config" in block
    assert "ports:" not in block


def test_it_is_held_to_two_cpus_and_the_lowest_share():
    block = _service("reefarr-episodemgr")
    assert "cpus: 2" in block and "cpu_shares: 256" in block


def test_it_is_checked_by_both_files_and_kept_from_watchtower():
    block = _service("reefarr-episodemgr")
    assert 'test: ["CMD", "python", "-m", "reefarr.health", "episodemgr"]' in block
    assert "com.centurylinklabs.watchtower.enable=false" in block
    assert "SONARR_API_KEY=${SONARR_API_KEY:?" in block and "TZ=${TZ:-Etc/UTC}" in block


def test_the_two_old_services_are_gone():
    text = (ROOT / "docker-compose.yml").read_text(encoding="utf-8")
    assert "container_name: reefarr-split" not in text
    assert "container_name: reefarr-verify" not in text
