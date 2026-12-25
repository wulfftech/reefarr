"""A pasted address is masked wherever the look-up logs it.

The parent's own look-up lines carry the host alone (manualgrab._host_of). The
child's probe logs "could not probe <address>: <yt-dlp's text>", and yt-dlp's
text carries the address in a derived form: its generic extractor's "video id"
is what is left after the last "/" of the whole address, cut at the last ".",
percent-decoded. A token is therefore not always a substring of the query it
came from (a JWT loses its signature, "%2F" comes back as "/", a "/" inside
the query moves the start of the id), and every one of those shapes is here.
The traceback answer_probe logs when yt-dlp raises has the same text on its
last line, and so has the one run_manual logs when a queued paste fails. So all
of them are masked: scheme, host and path stay, and the user:pass@, the query
and the fragment do not.

What the page shows, and what the probe cache keeps, is failure_reason's, and
it is not touched: the phrases sources.base matches on ("Requested format is
not available", ...) are in it as yt-dlp wrote them.
"""

from __future__ import annotations

import http.server
import json
import logging
import os
import subprocess
import sys
import threading
from pathlib import Path
from urllib.parse import unquote

import pytest

from reefarr import manualgrab
from reefarr.sources import base

from test_manualgrab import _payload, _runner

ROOT = Path(__file__).resolve().parent.parent
TOKEN = "SECRETTOKEN123"
PASSWORD = "hunter2pw"
ADDRESS = f"http://me:{PASSWORD}@example.test/some/video?token={TOKEN}&u=me#{TOKEN}frag"

# (address path, the distinctive parts of it that must never be logged). Each
# is a shape where yt-dlp's id is not the raw query: cut at a dot, decoded, or
# started inside the query by a "/".
SHAPES = [
    ("/video?token=eyJhbGciOi.PAYLOADSECRET.SIGSECRET", ["PAYLOADSECRET", "SIGSECRET", "eyJhbGciOi"]),
    ("/video?sig=abc%2Fdef%3D%3DSECRETB", ["SECRETB", "abc%2Fdef", "abc/def"]),
    ("/video?next=/a/b&token=SECRETC", ["SECRETC", "next=/a"]),
    ("/video?next=/a/b&token=SECRETC#FRAGSECRET", ["SECRETC", "FRAGSECRET", "next=/a"]),
    ("/video?file=SECRETD.mp4&t=1", ["SECRETD"]),
    ("/video#SECRETE.tail", ["SECRETE"]),
    ("/video?token=S%C3%A9cretF", ["cretF"]),
    ("/video?token=SEC%20RETG", ["RETG"]),
]


def _yt_dlp_says(url, message="Unable to download webpage: HTTP Error 404: Not Found"):
    """yt-dlp's text for a generic-extractor failure. The id is its own
    derivation, written out again here (InfoExtractor._generic_id) so that this
    does not lean on the code under test; the real-child tests below run the
    real one. yt_dlp itself is a stub under conftest."""
    return f"ERROR: [generic] {unquote(os.path.splitext(url.rstrip('/').split('/')[-1])[0])}: {message}"


def _fake_ydl(text):
    """A YoutubeDL that refuses with `text`, or with what `text(url)` says."""
    class Fake:
        def __init__(self, opts):
            pass

        def __enter__(self):
            return self

        def __exit__(self, *exc):
            return False

        def extract_info(self, url, download=False):
            raise base.DownloadError(text(url) if callable(text) else text)
    return Fake


def test_the_query_the_login_and_the_fragment_are_masked_in_the_address_and_the_text():
    text = f"ERROR: [generic] video?token={TOKEN}&u=me: Unable to download webpage"

    assert base.mask_address(ADDRESS, ADDRESS) == "http://<hidden>@example.test/some/video?<hidden>#<hidden>"
    masked = base.mask_address(text, ADDRESS)
    assert TOKEN not in masked
    assert masked == "ERROR: [generic] video?<hidden>: Unable to download webpage"


@pytest.mark.parametrize("path, secrets", SHAPES)
def test_the_id_yt_dlp_derives_from_the_address_is_masked_too(path, secrets):
    url = f"https://example.test{path}"
    said = _yt_dlp_says(url)
    assert any(s in said for s in secrets), "precondition: yt-dlp's text does show a part of it"

    masked = base.mask_address(said, url)

    for secret in secrets:
        assert secret not in masked, masked
    assert masked.startswith("ERROR: [generic] ") and masked.endswith(": Unable to download webpage: HTTP Error 404: Not Found")


def test_what_precedes_the_query_in_yt_dlps_id_stays():
    url = "https://example.test/some/video?token=abc.SECRETTAIL"

    assert base.mask_address(_yt_dlp_says(url), url).startswith("ERROR: [generic] video?<hidden>: ")


def test_a_fragment_that_is_inside_the_query_does_not_leave_the_rest_of_the_query_showing():
    url = "https://example.test/v?t=abcdefgh#abc"

    assert base.mask_address(url, url) == "https://example.test/v?<hidden>#<hidden>"


def test_a_very_short_query_or_fragment_masks_only_where_it_sits_in_the_address():
    """Replacing it everywhere would eat the host and the marker itself."""
    url = "http://127.0.0.1:8080/v?1"

    assert base.mask_address(url, url) == "http://127.0.0.1:8080/v?<hidden>"
    assert base.mask_address("x 127.0.0.1 x", url) == "x 127.0.0.1 x"

    url = "http://127.0.0.1:8080/v?x"
    assert base.mask_address("next: exit 0", url) == "next: exit 0"
    assert base.mask_address(url, url) == "http://127.0.0.1:8080/v?<hidden>"

    url = "http://example.test/v#hidden"
    assert base.mask_address(url, url) == "http://example.test/v#<hidden>"

    url = "http://example.test/v?a=1#a=1"
    assert base.mask_address(url, url) == "http://example.test/v?<hidden>#<hidden>"


def test_an_id_of_one_character_is_masked_only_where_yt_dlp_puts_the_id():
    url = "http://example.test/v?a=/y"
    said = "ERROR: [generic] y: [other] yes: why: shown"

    assert base.mask_address(said, url) == "ERROR: [generic] <hidden>: [other] yes: why: shown"


def test_text_with_nothing_private_in_it_comes_back_as_it_was():
    plain = "ERROR: [generic] Unsupported URL"

    assert base.mask_address(plain, "https://example.test/video") == plain
    assert base.mask_address(plain, "https://example.test/video?") == plain
    assert base.mask_address(plain, "http://[not an address?token=x") == plain, "an address that will not parse"


@pytest.mark.parametrize("path, secrets", SHAPES)
def test_a_failed_probe_logs_the_host_and_path_and_no_secret(monkeypatch, caplog, path, secrets):
    monkeypatch.setattr(base, "YoutubeDL", _fake_ydl(_yt_dlp_says))
    url = f"http://me:{PASSWORD}@example.test{path}"

    with caplog.at_level(logging.WARNING, logger=base.log.name):
        info, reason = base.probe_or_reason(url)

    assert info is None
    line = next(r.getMessage() for r in caplog.records if "could not probe" in r.getMessage())
    for secret in (PASSWORD, *secrets):
        assert secret not in caplog.text, caplog.text
    assert "example.test/video" in line
    assert "Unable to download webpage" in line, "the reason the operator reads the log for"


def test_a_failed_probe_with_the_address_in_the_message_logs_no_secret(monkeypatch, caplog):
    said = f"ERROR: [generic] video?token={TOKEN}&u=me: Unable to download webpage: {ADDRESS} refused"
    monkeypatch.setattr(base, "YoutubeDL", _fake_ydl(said))

    with caplog.at_level(logging.WARNING, logger=base.log.name):
        base.probe_or_reason(ADDRESS)

    assert TOKEN not in caplog.text and PASSWORD not in caplog.text
    assert "refused" in caplog.text


def test_the_reason_the_page_and_the_probe_cache_get_is_the_one_it_always_was(monkeypatch):
    """Only the log line is masked. failure_reason's phrases are matched
    against yt-dlp's own words, so a marker in them would break the match."""
    said = "ERROR: [youtube] x14GvmeM1hk: Requested format is not available. Use --list-formats"
    monkeypatch.setattr(base, "YoutubeDL", _fake_ydl(said))
    url = "https://www.youtube.com/watch?v=x14GvmeM1hk"

    _, reason = base.probe_or_reason(url)

    assert reason == base.failure_reason(base.DownloadError(said), url)
    assert reason == "Requested format is not available."
    assert base.unusable_phrase(reason) == "Requested format is not available"

    # and with a query in the address, which is what a mask would have changed
    said = "ERROR: [generic] video?id=7&u=me: Requested format is not available"
    monkeypatch.setattr(base, "YoutubeDL", _fake_ydl(said))
    url = "https://example.test/video?id=7&u=me"

    _, reason = base.probe_or_reason(url)

    assert reason == base.failure_reason(base.DownloadError(said), url)
    assert "<hidden>" not in reason and "id=7" in reason
    assert base.unusable_phrase(reason) == "Requested format is not available"


def test_the_traceback_answer_probe_logs_carries_no_secret(monkeypatch, caplog):
    class Refused(Exception):
        pass
    Refused.__module__ = "yt_dlp.networking.exceptions"
    url = f"http://me:{PASSWORD}@example.test/video?token=eyJhbGciOi.PAYLOADSECRET.SIGSECRET&u=me"

    def probe(url, timeout=None):
        raise Refused(f"Unsupported url scheme at {url}: {_yt_dlp_says(url)}")
    monkeypatch.setattr(manualgrab, "probe_clients", probe)

    with caplog.at_level(logging.WARNING, logger=manualgrab.log.name):
        manualgrab.answer_probe(url, 5)

    for secret in (PASSWORD, "PAYLOADSECRET", "SIGSECRET", "eyJhbGciOi"):
        assert secret not in caplog.text, caplog.text
    assert "Traceback" in caplog.text and "Unsupported url scheme" in caplog.text
    assert "example.test" in caplog.text


def test_a_queued_paste_that_fails_is_logged_without_its_secrets(tmp_path, monkeypatch, caplog):
    """run_manual's own line: the address it names, and the traceback whose
    last line is the exception's text."""
    runner, _, _ = _runner(tmp_path, monkeypatch)
    url = f"http://me:{PASSWORD}@example.test/video?token=eyJhbGciOi.PAYLOADSECRET.SIGSECRET"

    def blow_up(grab):
        raise RuntimeError(f"{url} refused: {_yt_dlp_says(url)}")
    monkeypatch.setattr(runner, "grab_manual", blow_up)

    with caplog.at_level(logging.ERROR, logger="reefarr.runner"):
        outcome = runner.run_manual(_payload(url=url))

    assert outcome["state"] == "failed"
    for secret in (PASSWORD, "PAYLOADSECRET", "SIGSECRET", "eyJhbGciOi"):
        assert secret not in caplog.text, caplog.text
    assert "manual grab of http://<hidden>@example.test/video?<hidden> failed" in caplog.text
    assert "Traceback" in caplog.text and "RuntimeError" in caplog.text


# ── the child, where the container's log is its stderr ───────────────────


@pytest.fixture(scope="module")
def real_ytdlp():
    done = subprocess.run([sys.executable, "-c", "import yt_dlp"], capture_output=True, cwd=ROOT)
    if done.returncode != 0:
        pytest.skip("yt-dlp is not installed for a child to import")


class _NotFound(http.server.BaseHTTPRequestHandler):
    def do_GET(self):
        self.send_response(404)
        self.send_header("Content-Length", "2")
        self.end_headers()
        self.wfile.write(b"no")

    do_HEAD = do_GET

    def log_message(self, *args):
        pass


def _child_stderr(path):
    """What the real look-up child says on stderr about `path` on a local host
    that answers 404, run the way the parent starts it: five clients, five
    lines, and yt-dlp puts its own version of the address in each of them."""
    server = http.server.ThreadingHTTPServer(("127.0.0.1", 0), _NotFound)
    threading.Thread(target=server.serve_forever, daemon=True).start()
    url = f"http://me:{PASSWORD}@127.0.0.1:{server.server_address[1]}{path}"
    try:
        done = subprocess.run([sys.executable, "-m", "reefarr", "probe-one"], cwd=ROOT, timeout=60,
                              input=json.dumps({"url": url, "timeout": 5, "lifetime": 30}).encode(),
                              capture_output=True)
    finally:
        server.shutdown()
        server.server_close()
    err = done.stderr.decode("utf-8", "replace")
    assert done.returncode == 0, err
    assert "could not probe" in err, "the lines this is about were written"
    assert json.loads(done.stdout)["info"] is None
    return err


# two children, not seven: each one is a real yt-dlp start and five 404s. The
# first is a decoded token and a dotted one in one query, so that the id shows
# both; the second starts its id inside the query and takes the fragment along.
@pytest.mark.parametrize("path, secrets", [
    ("/video?sig=abc%2Fdef%3D%3DSECRETB&token=eyJhbGciOi.PAYLOADSECRET.SIGSECRET",
     ["SECRETB", "abc%2Fdef", "abc/def", "PAYLOADSECRET", "SIGSECRET", "eyJhbGciOi"]),
    ("/video?next=/a/b&token=SECRETC#FRAGSECRET", ["SECRETC", "FRAGSECRET", "next=/a"]),
])
def test_the_real_child_keeps_the_secrets_out_of_its_stderr(real_ytdlp, path, secrets):
    err = _child_stderr(path)

    for secret in (PASSWORD, *secrets):
        assert secret not in err, err
    assert "127.0.0.1" in err and "/video" in err
    assert "HTTP Error 404" in err, "the reason survives the mask"
