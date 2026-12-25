"""An address, and the login or token it can carry, stays off the pages with no
login, and the log keeps only its host and path.

Each case here was a path that put requests' or yt-dlp's own message on a page:

  * a failed manual grab's "Recently" row on the grab page (runner.run_manual),
    where requests' message is Sonarr's address, and an InvalidURL's is the
    whole sonarr.url, login included;
  * a pending import's "lost track of Sonarr's import (...)", which reaches the
    tracked-series rows and the download queue's results (staging.import_file);
  * a playback check's reason and error on the series form (playability), where
    yt-dlp's "Unsupported URL: <url>" repeats a listed entry's address;
  * a source check whose build() raises something that isn't BadOption or
    TypeError (validate.check_source said it never raises), and a CuriosityStream
    series given as an address, which the check named by type alone and never
    masked.

Two more are about the log: tenplay's failed request quoted the whole address,
and a DNS fallback lookup had no wall-clock bound across its two resolvers.
"""

from __future__ import annotations

import logging
import re
import time

import pytest

from reefarr import addresses, nearmiss, playability, runner as runner_mod, staging, validate
from reefarr.sources import base
from reefarr.sources.base import Candidate
from reefarr.sources.curiositystream import CuriositystreamSource
from reefarr.sources.tenplay import TenplaySource
from reefarr.sources.youtube import YoutubeSource

from test_manualgrab import _payload, _runner
from test_staging import OURS, _Sonarr, _touch

PASSWORD = "hunter2pw"
TOKEN = "SECRETTOKEN123"
SONARR = f"http://admin:{PASSWORD}@sonarr.lan:8989/api/v3/series?apikey={TOKEN}"


class _Response:
    status_code = 500


class _HTTPError(Exception):
    """requests' shape: a `response` slot, and a message quoting the address."""

    def __init__(self, message, response=None):
        super().__init__(message)
        self.response = response


def _secret_free(text):
    for secret in (PASSWORD, TOKEN, "sonarr.lan"):
        assert secret not in text, text


# ── the grab page's "Recently" ─────────────────────────────────────────────


@pytest.mark.parametrize("exc, says", [
    (_HTTPError(f"500 Server Error: Internal Server Error for url: {SONARR}", _Response()),
     "_HTTPError: HTTP 500"),
    # requests' InvalidURL for a sonarr.url it can't take apart: nothing answered
    (_HTTPError(f"Invalid URL '{SONARR}': No host supplied"), "_HTTPError"),
])
def test_a_failed_manual_grab_says_a_network_error_by_type_and_status(tmp_path, monkeypatch, exc, says):
    runner, _, _ = _runner(tmp_path, monkeypatch)

    def blow_up(grab):
        raise exc
    monkeypatch.setattr(runner, "grab_manual", blow_up)

    outcome = runner.run_manual(_payload())

    assert outcome["state"] == "failed"
    assert outcome["detail"] == says
    _secret_free(outcome["detail"])


def test_a_failed_manual_grab_keeps_what_went_wrong_without_the_address(tmp_path, monkeypatch):
    runner, _, _ = _runner(tmp_path, monkeypatch)

    def blow_up(grab):
        raise ValueError(f"no episode slot at {SONARR} for S01E02")
    monkeypatch.setattr(runner, "grab_manual", blow_up)

    detail = runner.run_manual(_payload())["detail"]

    assert detail == "ValueError: no episode slot at <url> for S01E02"


def test_a_manual_grab_whose_exception_text_cannot_be_read_is_its_type(tmp_path, monkeypatch):
    class Unreadable(Exception):
        def __str__(self):
            raise RuntimeError("no text")

    runner, _, _ = _runner(tmp_path, monkeypatch)

    def blow_up(grab):
        raise Unreadable()
    monkeypatch.setattr(runner, "grab_manual", blow_up)

    assert runner.run_manual(_payload())["detail"] == "Unreadable"


# ── a pending import ───────────────────────────────────────────────────────


class _SonarrDropsMidWait(_Sonarr):
    def wait_for_command(self, command_id, timeout, sleep=time.sleep, **kw):
        raise _HTTPError(f"HTTPConnectionPool(host='sonarr.lan', port=8989): Max retries exceeded "
                         f"with url: /api/v3/command/1?apikey={TOKEN}")


def test_a_lost_import_says_the_type_on_its_row_and_the_host_in_the_log(tmp_path, caplog):
    path = _touch(tmp_path, f"{OURS}.mkv")
    sonarr = _SonarrDropsMidWait(tmp_path, takes_on=())

    with caplog.at_level(logging.WARNING, logger=staging.log.name):
        outcome = staging.import_file(sonarr, path, "/downloads/reefarr")

    assert outcome.state == "pending"
    assert outcome.detail == "lost track of Sonarr's import (_HTTPError)"
    assert TOKEN not in caplog.text, caplog.text
    assert "lost track of Sonarr's import" in caplog.text


# ── the series form's playback check ───────────────────────────────────────


LISTED = f"https://media.example.test/watch/42?sig={TOKEN}"


def test_a_playback_reason_on_the_form_masks_the_videos_address(monkeypatch, caplog):
    source = YoutubeSource(url="https://www.youtube.com/@someone")
    listed = [Candidate(source="youtube", id="42", url=LISTED, title="Episode One", duration=1500)]
    monkeypatch.setattr(playability, "probe_or_reason",
                        lambda url, opts, timeout=None: (None, f"Unsupported URL: {url}"))

    with caplog.at_level(logging.WARNING, logger=playability.log.name):
        play = playability.spot_check(source, listed, probes=1)

    reasons = " ".join(f.reason for f in play.failures)
    assert play.failures, play
    assert TOKEN not in reasons, reasons
    assert "media.example.test/watch/42" in reasons, "which address it was is the row's point"


def test_a_playback_check_that_falls_over_masks_the_sources_address(monkeypatch):
    address = f"https://www.youtube.com/playlist?list=PL1&token={TOKEN}"
    source = YoutubeSource(url=address)
    listed = [Candidate(source="youtube", id="42", url="https://www.youtube.com/watch?v=42",
                        title="Episode One", duration=1500)]

    def falls_over(*a, **k):
        raise RuntimeError(f"choosing fell over on {address}")
    monkeypatch.setattr(playability, "choose", falls_over)

    play = playability.spot_check(source, listed, probes=1)

    assert play.state == "unchecked"
    assert TOKEN not in play.error, play.error
    assert "choosing fell over" in play.error


# ── the series form's source check ─────────────────────────────────────────


def test_a_source_that_raises_while_it_is_built_is_a_verdict(monkeypatch):
    def broken(*a, **k):
        raise re.error(f"unterminated character set at position 0 ({SONARR})")
    monkeypatch.setattr(validate, "build", broken)

    verdict = validate.check_source("youtube", {"url": SONARR}, limit=40)

    assert verdict.ok is False and verdict.usable is False
    assert "could not be checked" in verdict.summary
    assert PASSWORD not in verdict.summary and TOKEN not in verdict.summary, verdict.summary


def test_a_curiositystream_series_given_as_an_address_is_masked_and_named_by_host(monkeypatch, caplog):
    address = f"https://curiositystream.com/series/2?token={TOKEN}"

    def listing_fails(self, limit):
        raise RuntimeError(f"couldn't read {address}")
    monkeypatch.setattr(CuriositystreamSource, "validate", listing_fails)

    with caplog.at_level(logging.WARNING, logger=validate.log.name):
        verdict = validate.check_source("curiositystream", {"series": address}, limit=40)

    assert TOKEN not in verdict.summary, verdict.summary
    assert TOKEN not in caplog.text, caplog.text
    assert "curiositystream on curiositystream.com" in caplog.text, caplog.text


# ── the log ────────────────────────────────────────────────────────────────


def test_a_failed_request_to_10_logs_its_host_and_path_only(monkeypatch, caplog):
    source = TenplaySource(show="the-loud-house")

    def refused(url, params=None, **kw):
        raise _HTTPError(f"404 Client Error: Not Found for url: "
                         f"https://10.com.au/api/shows/x?skipIds[]={TOKEN}")
    monkeypatch.setattr("reefarr.sources.tenplay.requests.get", refused, raising=False)

    with caplog.at_level(logging.WARNING, logger="reefarr.sources.tenplay"):
        assert source._get("/api/shows/x") is None

    assert TOKEN not in caplog.text, caplog.text
    assert "https://10.com.au/api/shows/x" in caplog.text, caplog.text


# ── one pattern ────────────────────────────────────────────────────────────


def test_the_rows_and_the_near_miss_words_find_an_address_with_one_pattern():
    assert base.ADDRESS is addresses.ADDRESS
    assert nearmiss.ADDRESS is addresses.ADDRESS
    assert runner_mod.network_failure is addresses.network_failure
