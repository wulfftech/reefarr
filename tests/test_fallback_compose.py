"""The reefarr-fallback service in docker-compose.yml.

It is the same image as the other two with a different command, and it gets less than either:
no staging mount (everything it grabs goes through Sonarr's download client) and no port (its
page is the web container's). tini as PID 1 for the reason the others have it.
"""

from __future__ import annotations

from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent


def _service(name: str) -> str:
    text = (ROOT / "docker-compose.yml").read_text(encoding="utf-8").replace("\r\n", "\n")
    block = text.split(f"\n  {name}:\n", 1)[1]
    return block.split("\nnetworks:\n", 1)[0].split("\n  reefarr", 1)[0]


def test_the_fallback_runs_the_fallback_command_under_tini():
    block = _service("reefarr-fallback")
    assert 'command: ["fallback"]' in block
    assert "init: true" in block
    assert "restart: unless-stopped" in block


def test_the_fallback_gets_no_staging_mount_and_no_port():
    block = _service("reefarr-fallback")
    assert "/staging" not in block and "ports:" not in block
    assert "- ./config:/config" in block


def test_the_fallback_is_kept_from_watchtower_and_gets_the_key_and_the_zone():
    block = _service("reefarr-fallback")
    assert "com.centurylinklabs.watchtower.enable=false" in block
    assert "SONARR_API_KEY=${SONARR_API_KEY:?" in block
    assert "TZ=${TZ:-Etc/UTC}" in block


def test_the_project_has_a_name_of_its_own():
    """So the box's checkout can move folders without compose calling it a new project."""
    text = (ROOT / "docker-compose.yml").read_text(encoding="utf-8")
    assert "\nname: reefarr\n" in text.replace("\r\n", "\n")
