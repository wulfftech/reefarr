"""The speech-to-text service for episode verification (docs/verification.md).

Whisper `small` (faster-whisper, int8) on the GPU, behind OpenAI's transcription call:

    POST /v1/audio/transcriptions   multipart: file (the audio), model, response_format
                                    -> {"text", "language", "language_probability",
                                        "duration", "seconds"}
    GET  /health                    -> {"ok": true, "model": "small", "loaded": ...}

It is a separate service on a machine with a GPU because a media server's CPUs are
usually Plex's: on a mid-range card the trial transcribed at 26 times real time, about 51 s for a
22-minute episode, in about 1 GB of the card. The reefarr-episodemgr container is its one client.

- One transcription at a time: the GPU is shared with other services, and a second request
  waits its turn rather than doubling the memory. It waits before its audio is read (SLOT):
  uploads of 200 MB waiting in memory would pass the container's 4 GB. A client that goes quiet
  for QUIET_SECONDS is dropped, so it can't keep the others waiting.
- The model is loaded on first use and dropped when the GPU fails, so the next request loads it
  again: the card has been lost after unattended driver updates before, and a service that
  stays broken until someone restarts it is worse than one request that fails. A failure is a
  503 with a reason in a few words, which the client says as "can't tell".
- The model is dropped after IDLE_SECONDS with no request, too. The card is shared, and a
  check is asked for now and then: loaded, Whisper small held about 400 MB of it

  between checks. Loading it again costs a few seconds on the next request.
- An upload is capped (MAX_BYTES), written to a temporary file of its own, and deleted after.
  Nothing it hears is kept or logged; a log line is the duration, the time taken and the
  language.

There is no login: it is on the LAN only, and what it does is turn audio into text.
"""

from __future__ import annotations

import email.parser
import email.policy
import gc
import json
import logging
import os
import tempfile
import threading
import time
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer

MODEL_DIR = os.environ.get("STT_MODEL_DIR", "/models/small")
MODEL_NAME = os.environ.get("STT_MODEL", "small")
PORT = int(os.environ.get("STT_PORT", "8610"))
# 16 kHz mono Opus at 24 kbit/s, which is what the client sends, is about 11 MB an hour
MAX_BYTES = 200 * 1024 * 1024
# how long the model stays loaded with nothing asked of it, and how often that is looked at
IDLE_SECONDS = int(os.environ.get("STT_IDLE_SECONDS", "600"))
IDLE_CHECK = 60
QUIET_SECONDS = 60
# held from before an upload is read until its answer is sent
SLOT = threading.Semaphore(1)

log = logging.getLogger("stt")


class Whisper:
    def __init__(self):
        self.model = None
        self.lock = threading.Lock()
        self.used = time.monotonic()

    def _load(self):
        from faster_whisper import WhisperModel

        began = time.monotonic()
        self.model = WhisperModel(MODEL_DIR, device="cuda", compute_type="int8")
        log.info("loaded %s in %.1f s", MODEL_NAME, time.monotonic() - began)

    def transcribe(self, path: str, language: str | None) -> dict:
        with self.lock:
            if self.model is None:
                self._load()
            began = time.monotonic()
            try:
                segments, info = self.model.transcribe(path, beam_size=5, vad_filter=True,
                                                       language=language)
                text = " ".join(s.text.strip() for s in segments)
            except RuntimeError:
                # CUDA's errors are RuntimeErrors: drop the model so the next request loads it
                # again on whatever the card is now
                self.model = None
                raise
            took = time.monotonic() - began
            self.used = time.monotonic()
        return {"text": text, "language": info.language,
                "language_probability": round(info.language_probability, 3),
                "duration": round(info.duration, 1), "seconds": round(took, 1)}


    def unload_if_idle(self, now: float | None = None) -> bool:
        """Drop the model when nothing has asked for IDLE_SECONDS. Whether it was dropped."""
        now = time.monotonic() if now is None else now
        with self.lock:
            if self.model is None or now - self.used < IDLE_SECONDS:
                return False
            self.model = None
            gc.collect()
        log.info("unloaded %s after %d s with nothing asked", MODEL_NAME, IDLE_SECONDS)
        return True


WHISPER = Whisper()


def _unloader() -> None:
    while True:
        time.sleep(IDLE_CHECK)
        WHISPER.unload_if_idle()


def form(content_type: str, body: bytes) -> dict:
    """A multipart/form-data body as {field name: bytes}."""
    head = f"Content-Type: {content_type}\r\nMIME-Version: 1.0\r\n\r\n".encode("latin-1")
    message = email.parser.BytesParser(policy=email.policy.HTTP).parsebytes(head + body)
    out = {}
    if message.is_multipart():
        for part in message.iter_parts():
            name = part.get_param("name", header="content-disposition")
            if isinstance(name, str):
                out[name] = part.get_payload(decode=True) or b""
    return out


class Handler(BaseHTTPRequestHandler):
    server_version = "reefarr-stt"
    sys_version = ""
    timeout = QUIET_SECONDS

    def log_message(self, fmt, *args):  # the request line carries nothing worth a log
        pass

    def _answer(self, status: int, body: dict) -> None:
        data = json.dumps(body).encode("utf-8")
        self.send_response(status)
        self.send_header("Content-Type", "application/json")
        self.send_header("Content-Length", str(len(data)))
        self.end_headers()
        self.wfile.write(data)

    def do_GET(self):
        if self.path == "/health":
            self._answer(200, {"ok": True, "model": MODEL_NAME,
                               "loaded": WHISPER.model is not None})
        else:
            self._answer(404, {"error": "not found"})

    def do_POST(self):
        if self.path != "/v1/audio/transcriptions":
            self._answer(404, {"error": "not found"})
            return
        try:
            length = int(self.headers.get("Content-Length") or "")
        except ValueError:
            self._answer(411, {"error": "a length is needed"})
            return
        if length <= 0 or length > MAX_BYTES:
            self._answer(413, {"error": f"the audio has to be under {MAX_BYTES // 2 ** 20} MB"})
            return
        content_type = self.headers.get("Content-Type") or ""
        if not content_type.startswith("multipart/form-data"):
            self._answer(400, {"error": "send the audio as multipart form data"})
            return
        with SLOT:
            self._transcribe(content_type, length)

    def _transcribe(self, content_type: str, length: int) -> None:
        fields = form(content_type, self.rfile.read(length))
        audio = fields.get("file")
        if not audio:
            self._answer(400, {"error": "no file in the form"})
            return
        language = (fields.get("language") or b"").decode("ascii", "replace").strip() or None
        if language is not None and not (language.isalpha() and len(language) <= 3):
            self._answer(400, {"error": "language has to be a code like en"})
            return
        with tempfile.NamedTemporaryFile(suffix=".audio", delete=False) as fh:
            fh.write(audio)
            path = fh.name
        try:
            got = WHISPER.transcribe(path, language)
        except RuntimeError as exc:
            log.warning("the GPU failed (%s); the model is loaded again next time",
                        type(exc).__name__)
            self._answer(503, {"error": "the GPU failed"})
            return
        except Exception as exc:  # noqa: BLE001 - audio PyAV can't read, mostly
            log.warning("couldn't transcribe (%s)", type(exc).__name__)
            self._answer(400, {"error": "the audio couldn't be read"})
            return
        finally:
            os.unlink(path)
        log.info("%.0f s of audio in %.1f s, %s (%.2f)", got["duration"], got["seconds"],
                 got["language"], got["language_probability"])
        self._answer(200, got)


def main() -> None:
    logging.basicConfig(level=logging.INFO, format="%(asctime)s %(levelname)s %(message)s")
    log.info("listening on %s with %s", PORT, MODEL_NAME)
    threading.Thread(target=_unloader, daemon=True).start()
    ThreadingHTTPServer(("0.0.0.0", PORT), Handler).serve_forever()


if __name__ == "__main__":
    main()
