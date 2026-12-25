"""A download's log lines never carry the login its options hold.

downloader.download runs yt-dlp with a source's resolved options, which for a
CuriosityStream or 10 source (and a manual grab of a 10 episode) hold a
username and password. Two kinds of line come out of it: yt-dlp's own, through
the _Logger it is handed, and download()'s "download failed for ..." with
yt-dlp's error text. Both are put through ytdlopts.redact against the merged
options, so a password that yt-dlp repeats is withheld, whichever layer put it
there.
"""

from __future__ import annotations

import logging

import pytest

from reefarr import downloader, ytdlopts
from reefarr.sources import Candidate

from test_probecache import make_cfg

PASSWORD = "correct horse battery staple"
URL = "https://10.com.au/the-loud-house/episodes/season-1/the-loud-house-s1-ep-1/tpv220616upbok"


def _yt_dlp_that_says(text: str):
    """A YoutubeDL that says `text` through every logger method, then fails with it."""

    class Says:
        def __init__(self, opts):
            self.opts = opts

        def __enter__(self):
            return self

        def __exit__(self, *exc):
            return False

        def extract_info(self, url, download=False):
            logger = self.opts["logger"]
            logger.debug(f"[10play] {text}")
            logger.info(f"[10play] {text}")
            logger.warning(text)
            logger.error(f"ERROR: [10play] tpv220616upbok: {text}")
            raise downloader.DownloadError(f"ERROR: [10play] tpv220616upbok: {text}")

    return Says


def _download(tmp_path, monkeypatch, caplog, text, *, cand_opts=None, extra_opts=None):
    monkeypatch.setattr(downloader, "YoutubeDL", _yt_dlp_that_says(text))
    cfg = make_cfg(tmp_path, ytdl_extra_opts=extra_opts or {})
    cand = Candidate(source="tenplay", id="tpv220616upbok", url=URL, ytdl_opts=cand_opts or {})
    with caplog.at_level(logging.DEBUG, logger=downloader.log.name):
        path = downloader.download(cand, tmp_path / "staging", "stem", cfg)
    assert path is None
    return caplog.text


@pytest.mark.parametrize("layer", ["candidate", "config"])
def test_a_password_yt_dlp_repeats_is_withheld_from_every_line(tmp_path, monkeypatch, caplog,
                                                               layer):
    login = {"username": "viewer@example.com", "password": PASSWORD}
    text = _download(tmp_path, monkeypatch, caplog, f"login with {PASSWORD} was refused",
                     cand_opts=login if layer == "candidate" else None,
                     extra_opts=login if layer == "config" else None)

    assert PASSWORD not in text
    # yt-dlp's four lines and download()'s own, each said, none of them with the password
    assert text.count(ytdlopts.WITHHELD) == 5, text
    assert "download failed for tenplay | tpv220616upbok" in text


def test_text_with_no_secret_in_it_is_logged_as_it_was(tmp_path, monkeypatch, caplog):
    text = _download(tmp_path, monkeypatch, caplog, "Login required to access this video",
                     cand_opts={"username": "viewer@example.com", "password": PASSWORD})

    assert text.count("Login required to access this video") == 5
    assert ytdlopts.WITHHELD not in text

