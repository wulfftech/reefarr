"""A source check that raises puts no login and no query on the series form, and a
listing that fails logs no password from the source's yt-dlp options.

validate.check_source makes a raise a verdict, and the verdict's summary is drawn
on the series form, a page with no login. What was raised can repeat the address
it was about, user:pass@ and ?token= included, so the summary carries it masked
the way the log line beside it is (sources.base.mask_address): scheme, host and
path stay, and what went wrong stays.

flat_entries' log line also runs yt-dlp's text through ytdlopts.redact with the
listing's own options, so a password a source's options hold (a paid source's
login reaches yt-dlp that way) is withheld if yt-dlp ever repeats it.
"""

from __future__ import annotations

import logging

from reefarr import validate
from reefarr.sources import base

from test_grab_log_mask import _fake_ydl

PASSWORD = "hunter2"
TOKEN = "SEKRIT"
ADDRESS = f"http://user:{PASSWORD}@127.0.0.1:9/list?token={TOKEN}"


class _Raises:
    """A YoutubeDL whose listing raises something that isn't a DownloadError,
    naming the address it was given, as an extractor's own bug would."""

    def __init__(self, opts):
        pass

    def __enter__(self):
        return self

    def __exit__(self, *exc):
        return False

    def extract_info(self, url, download=False):
        raise RuntimeError(f"the extractor fell over on {url}")


def test_a_check_that_raises_draws_the_host_and_no_secret_on_the_form(monkeypatch):
    monkeypatch.setattr(base, "YoutubeDL", _Raises)

    verdict = validate.check_source("youtube", {"url": ADDRESS}, limit=40)

    assert verdict.ok is False
    assert PASSWORD not in verdict.summary and TOKEN not in verdict.summary, verdict.summary
    assert "127.0.0.1:9/list" in verdict.summary, verdict.summary
    assert "the extractor fell over" in verdict.summary, "what went wrong is the row's point"


def test_a_failed_listing_withholds_a_password_from_its_options(monkeypatch, caplog):
    monkeypatch.setattr(base, "YoutubeDL",
                        _fake_ydl(lambda url: f"ERROR: [generic] list: login {PASSWORD} refused"))

    with caplog.at_level(logging.WARNING, logger=base.log.name):
        assert base.flat_entries("http://127.0.0.1:9/list", limit=40,
                                 extra={"password": PASSWORD}) == []

    assert any("could not list" in r.getMessage() for r in caplog.records), caplog.text
    assert PASSWORD not in caplog.text, caplog.text
