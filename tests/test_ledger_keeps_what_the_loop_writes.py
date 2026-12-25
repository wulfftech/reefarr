"""The staging ledger reads back every entry the loop writes.

Ledger reads an entry only when it is a file name and a "source:id" it could have
been given, and a bound on the second that is under what a writer can produce
drops that writer's entry the next time the file is read: the leftover in staging
is then no video's, and the next grab of it downloads again. The longest key the
loop writes is a manual grab's with the download queue off, whose id is the pasted
address itself when yt-dlp's own is not one the grab can use, so what is pinned
here is that grab, through Runner.grab_manual and the ledger's own save, at the
longest address a paste is allowed and the longest source name a grab carries.
"""

from __future__ import annotations

import pytest

from test_manualgrab import _payload, _runner
from reefarr import staging

# check_url's limit on a pasted address, and manualgrab.HANDLE's on a source's name
ADDRESS = "https://example.com/" + "a" * (2048 - len("https://example.com/"))
SOURCE = "s" * 128


@pytest.mark.parametrize("source, address", [
    ("", "https://example.com/watch/v/" + "q" * 300),   # a signed CDN link: what turned this up
    (SOURCE, ADDRESS),                                    # the longest a key can be
], ids=["a 328-character link", "the longest key"])
def test_a_manual_grabs_ledger_entry_is_read_back_by_the_next_runner(tmp_path, monkeypatch, source, address):
    runner, fetched, _ = _runner(tmp_path, monkeypatch)
    assert len(ADDRESS) == 2048

    # video_id "" is what the form writes for an id it could not use: the loop falls back to the address
    runner.grab_manual(_payload(url=address, video_id="", source=source))
    name = fetched[0]["stem"] + ".mkv"
    key = f"{source or 'manual'}:{address}"
    assert runner.ledger.came_from(name, key), "the grab recorded it"
    runner.ledger.save(runner.cfg.staging_dir)

    assert staging.Ledger(runner.ledger.path).came_from(name, key), "and the next Runner still knows it"
