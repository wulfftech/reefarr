"""A save of config.yml is on disk before it has config.yml's name.

Without an fsync between the write and the rename, a filesystem may journal the
rename first, and a power cut between them leaves config.yml naming a file that is
empty or short. The other state files tolerate a lost write; this one is the file
somebody wrote by hand.
"""

from __future__ import annotations

import os

from reefarr import configwriter
from reefarr.web import _SCAN_DEFAULTS

_CONFIG = "sonarr:\n  url: http://sonarr:8989\nmanage:\n  enabled: true\n"


def test_the_whole_text_is_synced_to_disk_before_the_rename(tmp_path, monkeypatch):
    path = tmp_path / "config.yml"
    path.write_bytes(_CONFIG.encode("utf-8"))
    events = []
    real_fsync, real_replace = os.fsync, os.replace

    def fsync(fd):
        # what the temp file holds on disk at this moment, which the flush puts there
        (tmp,) = [p for p in tmp_path.iterdir() if p.name.endswith(".tmp")]
        events.append(("fsync", tmp.name, tmp.read_bytes()))
        return real_fsync(fd)

    def replace(src, dst, *args, **kwargs):
        events.append(("replace", os.path.basename(src), None))
        return real_replace(src, dst, *args, **kwargs)

    monkeypatch.setattr(os, "fsync", fsync)
    monkeypatch.setattr(os, "replace", replace)

    configwriter.update_settings(path, "manage", {"enabled": False}, _SCAN_DEFAULTS)

    written = path.read_bytes()
    assert b"enabled: false" in written
    assert [kind for kind, _, _ in events] == ["fsync", "replace"]
    (_, synced_name, synced_bytes), (_, renamed_name, _) = events
    assert synced_name == renamed_name
    assert synced_bytes == written
