"""A listing that fails, and a source check that raises, log no login and no query.

Two log lines name a source's address: sources.base.flat_entries' "could not
list <address>: <yt-dlp's text>", which the fetch loop and the series form's
check child both write, and validate.check_source's own when a check raises.
The check child's stderr is the web container's log, and an address the form
was given can carry a user:pass@ and a ?token=, and yt-dlp's text repeats it in
the derived form tests/test_grab_log_mask.py describes. So both lines go the way
the probe's does: flat_entries' through sources.base.mask_address (scheme, host
and path stay), check_source's naming the source by validate._where (its type
and host) with what it raised masked the same way. What they say about the
failure stays.
"""

from __future__ import annotations

import logging

from reefarr import validate
from reefarr.sources import base

from test_grab_log_mask import _fake_ydl, _yt_dlp_says

PASSWORD = "hunter2"
TOKEN = "SEKRIT"
ADDRESS = f"http://user:{PASSWORD}@127.0.0.1:9/list?token={TOKEN}"


def _said(url):
    # yt-dlp's text, with the address it was given written out in it as well
    return _yt_dlp_says(url, f"Unable to download webpage: {url} refused the connection")


def test_a_listing_that_fails_logs_the_host_and_path_and_no_secret(monkeypatch, caplog):
    monkeypatch.setattr(base, "YoutubeDL", _fake_ydl(_said))

    with caplog.at_level(logging.WARNING, logger=base.log.name):
        assert base.flat_entries(ADDRESS, limit=40) == []

    line = next(r.getMessage() for r in caplog.records if "could not list" in r.getMessage())
    assert PASSWORD not in caplog.text and TOKEN not in caplog.text, caplog.text
    assert "127.0.0.1:9/list" in line, line
    assert "refused the connection" in line, "the reason the operator reads the log for"


def test_a_source_check_that_raises_logs_its_host_and_no_secret(monkeypatch, caplog):
    """Anything but DownloadError comes out of flat_entries, and check_source
    makes it a verdict and a log line."""
    def raises(url):
        raise RuntimeError(f"the extractor fell over on {url}")

    class Fake:
        def __init__(self, opts):
            pass

        def __enter__(self):
            return self

        def __exit__(self, *exc):
            return False

        def extract_info(self, url, download=False):
            raises(url)

    monkeypatch.setattr(base, "YoutubeDL", Fake)

    with caplog.at_level(logging.WARNING, logger=validate.log.name):
        verdict = validate.check_source("youtube", {"url": ADDRESS, "label": "x"}, limit=40)

    assert verdict.ok is False
    line = next(r.getMessage() for r in caplog.records if r.getMessage().startswith("validating"))
    assert PASSWORD not in caplog.text and TOKEN not in caplog.text, caplog.text
    assert "youtube on 127.0.0.1" in line, line
    assert "the extractor fell over" in line, "what it raised"
