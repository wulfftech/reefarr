"""The staging ledger, .notified.json and the credentials file, against every hostile shape.

The ledger and .notified.json are written and read by the loop alone, but the
loop reads them at the start of every cycle (a Runner loads the ledger in
__init__; notify loads .notified.json at the flush that ends a run), so a file
that makes either raise is a loop that cannot run a cycle until somebody deletes
it. The credentials file is read by the Settings page, the add form and every
CuriosityStream download. See hostile.py for what the matrix does and what it
holds each reader to.

The credentials family never puts a credential in a message: its values are
dummy strings and every assertion is about a type.
"""

from __future__ import annotations

import json

from hostile import Family, assert_holds, is_int, run_matrix
from test_hostile_caches import _get_ok, _text
from test_probecache import make_cfg
from test_web import _FakeSonarr, web_client  # noqa: F401  (a fixture, used by name)
from reefarr import credentials, notify, staging
from reefarr.config import NotifySpec

STEM_A = "Some Show - S01E01 - Pilot [WEBDL-720p][AAC 2.0][h264]-youtube"
STEM_B = "Other Show - S01E02 - Two [WEBDL-720p][AAC 2.0][h264]-youtube"
FILES = (f"{STEM_A}.mkv", f"{STEM_B}.mkv")


# ── the staging ledger ───────────────────────────────────────────────────────


def _write_ledger(path, staging_dir):
    staging_dir.mkdir(parents=True, exist_ok=True)
    ledger = staging.Ledger(path)
    for name, key in zip(FILES, ("youtube:vid1", "youtube:vid2")):
        (staging_dir / name).write_bytes(b"x")
        ledger.record(name, key)
    ledger.save(staging_dir)


def _read_ledger(path):
    ledger = staging.Ledger(path)
    return {"vouches": {name: ledger.came_from(name, key)
                        for name, key in zip(FILES, ("youtube:vid1", "youtube:vid2"))},
            "data": ledger._data}


def _ledger_contract(out) -> None:
    """A dict of file name to "source:id", every one a string: it is compared
    to, saved whole, and pruned against a directory listing."""
    assert isinstance(out["data"], dict)
    for name, key in out["data"].items():
        assert isinstance(name, str) and isinstance(key, str), f"entry {name[:30]!r}: {type(key).__name__}"


def _ledger_use(out, path, staging_dir) -> None:
    """What a Runner does with it: vouch, record a download, save whole at the end
    (which prunes against staging and dumps it), and the next Runner reads that."""
    ledger = staging.Ledger(path)
    ledger.came_from(FILES[0], "youtube:vid1")
    ledger.record("New - S01E01 [WEBDL-720p][AAC 2.0][h264]-youtube.mkv", "youtube:vid9")
    ledger.save(staging_dir)
    again = staging.Ledger(path)
    _ledger_contract({"data": again._data})


def test_the_ledger_survives_the_matrix(tmp_path):
    path, staging_dir = tmp_path / ".staging-ledger.json", tmp_path / "staging"
    fam = Family(
        name="staging ledger", path=path,
        write=lambda: _write_ledger(path, staging_dir),
        read=_read_ledger,
        check=_ledger_contract,
        use=lambda out: _ledger_use(out, path, staging_dir),
        parts=lambda out: dict(out["vouches"]),
        keyed=lambda parent: len(parent) == 0,
        names=True,
    )
    assert_holds(run_matrix(fam))


# ── .notified.json ───────────────────────────────────────────────────────────

URL = "http://ha.local:8123/api/webhook/DUMMYWEBHOOKID"


class _Post:
    """requests.post as far as the body goes: it encodes json= with allow_nan
    off, and a body that can't be encoded is a message that is not sent."""

    def __init__(self):
        self.bodies: list[dict] = []
        self.unsendable: list[str] = []

    def __call__(self, url, **kw):
        body = kw["json"]
        try:
            json.dumps(body, allow_nan=False).encode("utf-8")
        except (TypeError, ValueError) as exc:
            self.unsendable.append(f"{body.get('event')}: {exc}")
            raise
        self.bodies.append(body)

        class Answer:
            status_code = 200

            def close(self):
                pass
        return Answer()


def _notify_cfg(tmp_path):
    cfg = make_cfg(tmp_path, max_per_run=20, status_cache=tmp_path / "status.json",
                   catalogue_cache=tmp_path / "catalogue-cache.json",
                   progress_file=tmp_path / "progress.json",
                   notify=NotifySpec(enabled=True, url=URL))
    cfg.staging_dir.mkdir(parents=True, exist_ok=True)
    return cfg


def _stuck() -> staging.Import:
    return staging.Import("stuck", "Sonarr didn't import it after 2 scan(s); it's still in staging")


def _write_notified(cfg):
    """Two files found stuck and told about, through the Notifier that does it."""
    notifier = notify.Notifier(cfg)
    for name, episode, tvdb in zip(FILES, ("S01E01", "S01E02"), (1, 2)):
        (cfg.staging_dir / name).write_bytes(b"x")
        notifier.saw(name, _stuck(), found_by="import", series="Some Show", episode=episode, tvdb_id=tvdb)
    notifier.flush()


def _read_notified(path, cfg):
    told = notify.Notified(path)
    mtimes = {name: (cfg.staging_dir / name).stat().st_mtime_ns for name in FILES
              if (cfg.staging_dir / name).exists()}
    return {"entries": {name: told.entry(name) for name in FILES},
            "told": {name: told.told(name, mtime) for name, mtime in mtimes.items()},
            "gone": told.gone({FILES[1]}), "data": told._data}


def _notified_contract(out) -> None:
    """The fields a "cleared" message is built from, which go in a JSON body."""
    for entry in out["entries"].values():
        assert isinstance(entry, dict)
        assert _text(entry.get("series")) and _text(entry.get("episode")) and _text(entry.get("at"))
        assert entry.get("tvdb_id") is None or is_int(entry["tvdb_id"])
        assert entry.get("mtime_ns") is None or is_int(entry["mtime_ns"])


def _notified_use(out, cfg, post) -> None:
    """The flush that ends a run, with one of the two files gone from staging (a
    "cleared" for it) and the other still there (nothing to say): it must not
    raise, and what it sends must be sendable."""
    post.unsendable.clear()
    gone = cfg.staging_dir / FILES[0]
    saved = gone.read_bytes() if gone.exists() else b"x"
    gone.unlink(missing_ok=True)
    try:
        before = len(post.bodies)
        notifier = notify.Notifier(cfg)
        notifier.flush()
        notify.Notifier(cfg).flush()  # and the next run's
        for body in post.bodies[before:]:
            assert _text(body["series"]) and _text(body["episode"])
            assert body["tvdb_id"] is None or is_int(body["tvdb_id"])
        assert not post.unsendable, post.unsendable
    finally:
        gone.write_bytes(saved)


def test_notified_survives_the_matrix(tmp_path, monkeypatch):
    monkeypatch.delenv("NOTIFY_WEBHOOK_URL", raising=False)
    monkeypatch.setattr(notify, "_warned_no_url", False)
    monkeypatch.setattr(notify, "_stalled", None)
    post = _Post()
    monkeypatch.setattr(notify.requests, "post", post, raising=False)
    cfg = _notify_cfg(tmp_path)
    path = cfg.status_cache.with_name(notify.NOTIFIED_FILE)
    fam = Family(
        name=".notified.json", path=path,
        write=lambda: _write_notified(cfg),
        read=lambda path: _read_notified(path, cfg),
        check=_notified_contract,
        use=lambda out: _notified_use(out, cfg, post),
        parts=lambda out: {name: entry for name, entry in out["entries"].items()},
        keyed=lambda parent: len(parent) == 0,
        names=True,
    )
    assert_holds(run_matrix(fam))


# ── the credentials file ─────────────────────────────────────────────────────

DUMMY_USER, DUMMY_PASSWORD = "dummy-user", "dummy-password"


def _write_credentials(path):
    credentials.save(path, "curiositystream", DUMMY_USER, DUMMY_PASSWORD)
    credentials.save(path, "another", "dummy-user-2", "dummy-password-2")


def _read_credentials(path):
    return {"got": {service: credentials.get(path, service) for service in ("curiositystream", "another")},
            "status": {service: credentials.status(path, service) for service in ("curiositystream", "another")},
            "data": credentials._read(path)}


def _credentials_contract(out) -> None:
    """Never a value in a message. The source builder hands the pair to yt-dlp,
    so both are strings."""
    for service, got in out["got"].items():
        assert got is None or (set(got) == {"username", "password"}
                               and isinstance(got["username"], str) and got["username"]
                               and isinstance(got["password"], str) and got["password"]), \
            f"{service}: a login that is not two strings"
    for service, status in out["status"].items():
        assert set(status) == {"set", "username", "from_env"}, service
        assert status["set"] in (True, False) and isinstance(status["username"], str), service
        assert status["from_env"] in (True, False), service
        assert (out["got"][service] is not None) == status["set"], f"{service}: set disagrees with get"


def _credentials_use(out, path) -> None:
    """The Settings form's save and clear read the whole file and write it back."""
    credentials.save(path, "curiositystream", DUMMY_USER, DUMMY_PASSWORD)
    after = credentials._read(path)
    assert isinstance(after.get("curiositystream"), dict)
    credentials.clear(path, "another")
    credentials.clear(path, "curiositystream")


def test_credentials_survive_the_matrix(web_client, tmp_path, monkeypatch):  # noqa: F811
    client, _, _ = web_client
    for var in ("CURIOSITYSTREAM_USERNAME", "CURIOSITYSTREAM_PASSWORD"):
        monkeypatch.delenv(var, raising=False)
    _FakeSonarr.series = [{"tvdbId": 99, "title": "Some Series", "id": 199, "monitored": True}]
    path = tmp_path / "credentials.json"
    fam = Family(
        name="credentials", path=path,
        write=lambda: _write_credentials(path),
        read=_read_credentials,
        check=_credentials_contract,
        use=lambda out: _credentials_use(out, path),
        pages=lambda: _get_ok(client, "/settings", "/series/99"),
        snapshot=lambda out: repr(out["status"]) + repr(sorted(out["got"])),
        parts=lambda out: {"curiositystream": out["status"]["curiositystream"],
                           "another": out["status"]["another"]},
        touches=lambda doc, p: {p[0]},
        keyed=lambda parent: len(parent) == 0,
        names=True,
        # half of a password is a wrong one, so a login is handed on as it is
        text_limit=None,
    )
    assert_holds(run_matrix(fam))
