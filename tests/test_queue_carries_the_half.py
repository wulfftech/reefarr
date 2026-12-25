"""Which story of two a 10 download keeps goes through the download queue whole.

A candidate's `half` (set by a 10 source with `split_at_break: true`) is what
the download reads to keep one story of a two-story half-hour. With the queue
on, the download happens hours later in a child that only has the queue's
entry, so the half is offered, kept in .downloads.json, sent in the child's
payload and handed to download() on the child's candidate. In the file and
on stdin it is 1, 2 or nothing; anything else is read as nothing, which is a
whole half-hour, and never as a reason to drop the entry.
"""

from __future__ import annotations

import json
import secrets

import pytest
from helpers import episode
from test_fetchone import Child, FakeDownload, payload, raw_payload
from test_queue_runner import TVDB, FakeQueue, cand, rig

from reefarr import downloads, naming
from reefarr.manualgrab import key_for


@pytest.mark.parametrize("half", [1, 2, None])
def test_the_runner_offers_the_candidate_s_half(tmp_path, monkeypatch, half):
    q = FakeQueue()
    runner, _ = rig(tmp_path, monkeypatch, eps={TVDB: [episode(2, 5, "Mr Uppity")]},
                    listings={TVDB: [cand("v5", "Mr Uppity", half=half)]}, queue=q)
    runner.run()
    [offer] = q.offers
    assert offer.half == half


def _offer(**over) -> downloads.Offer:
    fields = dict(key=key_for(TVDB, 1, 35), tvdb_id=TVDB, season=1, episode=35, series_title="The Loud House",
                  episode_title="Come Sale Away",
                  stem=naming.release_name("The Loud House", 1, 35, "Come Sale Away", 1080, "h264", "aac",
                                           "tenplay"),
                  source="tenplay", source_type="tenplay",
                  video_id="tpv220616upbok-2",
                  url="https://10.com.au/the-loud-house/episodes/season-1/the-loud-house-s1-ep-18/tpv220616upbok",
                  ytdl={}, origin="cycle", half=2)
    fields.update(over)
    return downloads.Offer(**fields)


def test_an_entry_keeps_it_through_the_file(tmp_path):
    now = downloads.utcnow()
    entry = downloads.entry_from_offer(_offer(), now, secrets.token_hex(8))
    assert entry is not None and entry.half == 2
    path = tmp_path / ".downloads.json"
    assert downloads.store(path, downloads.Snapshot(entries={entry.key: entry}, updated=now))
    assert json.loads(path.read_text(encoding="utf-8"))["entries"][entry.key]["half"] == 2
    assert downloads.load(path, now, owner=False).entries[entry.key].half == 2


def test_an_offer_with_none_is_a_whole_download():
    entry = downloads.entry_from_offer(_offer(half=None), downloads.utcnow(), secrets.token_hex(8))
    assert entry is not None and entry.half is None


@pytest.mark.parametrize("half", [True, False, 0, 3, -1, "1", "2", 1.0, [1], {"half": 1}])
def test_a_stored_half_that_isn_t_one_is_read_as_whole_and_the_entry_stays(tmp_path, half):
    now = downloads.utcnow()
    entry = downloads.entry_from_offer(_offer(), now, secrets.token_hex(8))
    path = tmp_path / ".downloads.json"
    assert downloads.store(path, downloads.Snapshot(entries={entry.key: entry}, updated=now))
    doc = json.loads(path.read_text(encoding="utf-8"))
    doc["entries"][entry.key]["half"] = half
    path.write_text(json.dumps(doc), encoding="utf-8")
    read = downloads.load(path, now, owner=False).entries
    assert entry.key in read and read[entry.key].half is None


def test_an_entry_from_before_it_is_a_whole_download(tmp_path):
    now = downloads.utcnow()
    entry = downloads.entry_from_offer(_offer(), now, secrets.token_hex(8))
    path = tmp_path / ".downloads.json"
    assert downloads.store(path, downloads.Snapshot(entries={entry.key: entry}, updated=now))
    doc = json.loads(path.read_text(encoding="utf-8"))
    del doc["entries"][entry.key]["half"]
    path.write_text(json.dumps(doc), encoding="utf-8")
    assert downloads.load(path, now, owner=False).entries[entry.key].half is None


def test_the_child_is_sent_it_and_reads_it():
    now = downloads.utcnow()
    entry = downloads.entry_from_offer(_offer(), now, secrets.token_hex(8))
    entry.token, entry.started_at = secrets.token_hex(8), now
    sent = downloads.child_payload(entry, ())
    assert json.loads(sent)["half"] == 2
    assert downloads.parse_payload(sent).half == 2


@pytest.mark.parametrize("half, read", [(1, 1), (2, 2), (None, None), (True, None), (5, None), ("2", None)])
def test_a_payload_s_half_is_one_two_or_nothing(half, read):
    parsed = downloads.parse_payload(json.dumps(raw_payload(half=half)).encode("utf-8"))
    assert isinstance(parsed, downloads.Payload) and parsed.half == read


class _Halving(FakeDownload):
    """FakeDownload that takes the note list a halving download is handed."""

    def __call__(self, cand, staging_dir, stem, cfg, progress_hook=None, keep_stems=(), **kw):
        self.kw = kw
        return super().__call__(cand, staging_dir, stem, cfg, progress_hook, keep_stems)


def test_the_child_s_candidate_carries_it_to_the_download(tmp_path):
    child = Child(tmp_path, download=_Halving())
    child.run(payload(half=2))
    assert child.download.calls[0]["cand"].half == 2


def test_a_whole_download_s_candidate_has_none(tmp_path):
    child = Child(tmp_path)
    child.run(payload())
    assert child.download.calls[0]["cand"].half is None
