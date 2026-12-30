"""Per-source yt-dlp options, as a small closed vocabulary.

Why a vocabulary and not just "a dict of yt-dlp options"
-------------------------------------------------------
The web UI has no auth in front of it, on purpose (see web/__init__.py's trust
boundary note). yt-dlp's option dict is not inert data: `exec_cmd`,
`postprocessor_args` and `external_downloader` all end up as a subprocess. A
form that wrote arbitrary keys into that dict would turn an unauthenticated LAN
page into a shell, which is a different thing entirely from "a page that edits
config.yml".

So the per-source surface is a fixed set of keys, each one validated, each one
translating into something yt-dlp treats as data rather than as a command. The
global `yt_dlp.extra_opts` in config.yml keeps its full power — that file is
edited by whoever owns the box, and it already could do this.

What's here today
-----------------
    player_client   which YouTube innertube client to ask
    format          a yt-dlp format selector

Both exist because of one concrete failure. Every "Made for Kids" video on the
ZeeKay channel (Junior Vets' only source) is delivered by SABR: the formats are
advertised in `adaptiveFormats` with no URL and no signature, and the only
client YouTube still hands a real progressive URL to is `android`. Setting that
globally would be wrong — it caps every other series at whatever the android
client is given, which for Tom Scott means losing 2160p — so it has to be
per-source or not at all.

Adding a key here is deliberate work: decide it can't execute anything, give it
a validator, and give the form a field. That friction is the feature.
"""

from __future__ import annotations

import hashlib
import json
import re

# a client name: lowercase words, optionally prefixed with "-" to exclude one.
# Shape only. The set of clients yt-dlp knows changes with every other release
# and lives behind a private name in the extractor, so pinning a list here would
# be wrong within a month — a typo surfaces as a yt-dlp warning and an empty
# format list, which is exactly what the validation check in the form reports.
_CLIENT = re.compile(r"^-?[a-z0-9_]+$")

# What the series form's Player client list offers. A suggestion, not the
# validation: clean() still takes any name of _CLIENT's shape, and a value in
# config.yml that isn't one of these (a pair, an exclusion, a client a later
# yt-dlp adds) is offered on that source as it is, so a save keeps it. Kept to
# the clients yt-dlp has had for years; android is the one that matters
# (see the module docstring).
PLAYER_CLIENTS = ("android", "android_vr", "ios", "mweb", "tv", "web", "web_safari")

# yt-dlp format selectors are parsed, never evaluated, so the only thing worth
# refusing is the shape of an accident: a newline (someone pasted a block) or
# something long enough that it plainly isn't a selector.
_MAX_FORMAT = 200

KEYS = ("player_client", "format")

# yt-dlp options that carry a secret. Never part of a cache key, never logged.
# These are not in KEYS and never come from the form — credentials.py owns them
# — but merge() puts them in the same dict, so fingerprint() has to know.
_SECRETS = ("password", "videopassword")

# what the block is called inside one `sources:` entry in config.yml. Mirrors
# the top-level `yt_dlp:` key, which does the same job globally.
SOURCE_KEY = "yt_dlp"


class BadOption(ValueError):
    """A per-source option that can't be used. Carries a message for the form."""


def clean(raw: dict | None) -> dict:
    """Validate what a human typed, and give back the mapping to store.

    Returns the *stored* shape (what goes in config.yml under a source's
    `yt_dlp:`), not the yt-dlp shape — see resolve() for that. Blank values are
    dropped, so clearing a field in the form clears the setting.
    """
    if raw and not isinstance(raw, dict):
        # a scalar where the block goes, `yt_dlp: android` say. Refused by name
        # rather than as .items() on a string, which said nothing about where
        raise BadOption(f"{SOURCE_KEY}: has to be a block of settings, each indented under it "
                        f"({', '.join(f'{key}:' for key in KEYS)})")
    out: dict = {}
    for key, value in (raw or {}).items():
        if key not in KEYS:
            raise BadOption(f"unknown yt-dlp option {key!r}; have: {', '.join(KEYS)}")
        if value is None:
            continue
        text = str(value).strip()
        if not text:
            continue
        if key == "player_client":
            clients = [c.strip() for c in text.split(",") if c.strip()]
            for client in clients:
                if not _CLIENT.match(client):
                    raise BadOption(
                        f"{client!r} is not a player client name — expected something "
                        "like android, ios, tv, web, or -web to exclude one"
                    )
            out["player_client"] = ",".join(clients)
        elif key == "format":
            if "\n" in text or len(text) > _MAX_FORMAT:
                raise BadOption("that doesn't look like a format selector — one line, e.g. bv*[height<=720]+ba/b")
            out["format"] = text
    return out


def resolve(stored: dict | None) -> dict:
    """The stored mapping as real yt-dlp options.

    Runs clean() again on the way through: config.yml can be hand-edited, and
    this is the only place between that file and a YoutubeDL constructor.
    """
    stored = clean(stored)
    opts: dict = {}
    if "player_client" in stored:
        clients = stored["player_client"].split(",")
        opts["extractor_args"] = {"youtube": {"player_client": clients}}
    if "format" in stored:
        opts["format"] = stored["format"]
    return opts


def player_client(opts: dict | None) -> str | None:
    """resolve() in reverse, for the one key a failed probe's row has to name:
    the YouTube client(s) these options ask for, spelt as the config spells
    them, or None when yt-dlp chooses.

    Read off the resolved options rather than off the source's stored block,
    because the resolved dict is what the probe actually ran under (it rides on
    the candidate as ytdl_opts), and a message about which client was asked
    must not be able to disagree with the request.
    """
    clients = ((opts or {}).get("extractor_args") or {}).get("youtube") or {}
    clients = clients.get("player_client") if isinstance(clients, dict) else None
    if not clients:
        return None
    if isinstance(clients, str):
        clients = [clients]
    return ",".join(str(c) for c in clients)


def merge(*layers: dict | None) -> dict:
    """Later layers win, shallowly — except `extractor_args`, which merges.

    Shallow everywhere else is right: a source that sets `format` means to
    replace the global one. But `extractor_args` is a namespace keyed by
    extractor, so replacing it wholesale would mean a source setting a YouTube
    player client silently discarded a global setting for some other extractor.
    One level of merge, then plain replacement inside it.
    """
    out: dict = {}
    for layer in layers:
        for key, value in (layer or {}).items():
            if key == "extractor_args" and isinstance(value, dict):
                merged = dict(out.get("extractor_args") or {})
                for extractor, args in value.items():
                    if isinstance(args, dict) and isinstance(merged.get(extractor), dict):
                        merged[extractor] = {**merged[extractor], **args}
                    else:
                        merged[extractor] = args
                out["extractor_args"] = merged
            else:
                out[key] = value
    return out


def fingerprint(opts: dict | None) -> str:
    """A short, stable tag for one set of resolved options — "" when there are none.

    The probe cache remembers failures for probe_retry_days, which is exactly
    the behaviour you don't want the moment a source's options change: every
    Junior Vets candidate is cached as "probe failed" under the default client,
    and without this, switching that source to `android` would go on reporting
    those cached failures for a week. Mixing this into the cache key gives the
    new options their own namespace.

    Empty options hash to the empty string rather than to a hash of `{}`, so
    every source that doesn't set any keeps the cache entries it already has.
    Deploying this feature must not re-probe the entire library.

    Passwords are replaced with a marker before hashing, for two reasons. A
    truncated hash of a JSON blob whose other fields are all knowable is a
    password oracle, and this one would sit in a cache file next to the probe
    results — small, but free to avoid. And it is the wrong behaviour anyway:
    changing a password should not discard everything already learned under the
    same subscription. Whether a login is set at all still changes the tag,
    because that genuinely changes what a probe can see.

    The extractor lock that goes with a login (sources.locked) is left out: it says where the
    login may go and not what a probe sees, and with it in, every video already probed under a
    login would be probed again.
    """
    if not opts:
        return ""
    redacted = {
        key: ("<set>" if key in _SECRETS and value else value)
        for key, value in opts.items() if key != "allowed_extractors"
    }
    blob = json.dumps(redacted, sort_keys=True, default=str)
    return hashlib.sha256(blob.encode("utf-8")).hexdigest()[:8]


# what redact() gives back in place of text that contains a secret
WITHHELD = "the message isn't shown, because it contains the stored login"


def redact(text: str, opts: dict | None, *said: str) -> str:
    """`text`, or WITHHELD if a secret in `opts` occurs in it or in any of
    `said`, the text it was cut down from.

    For yt-dlp's error text, on its way to a log or the add form. yt-dlp has
    no reason to repeat a password, but "never logged" shouldn't rest on that.

    The whole text goes, not just the secret. A marker where the secret was
    spells it out whenever the password is a word yt-dlp uses anyway:
    "curiosity" makes "[curiositystream] 1000: curiositystream said: ..." into
    "[<hidden>stream] 1000: <hidden>stream said: ...", which anybody who knows
    how yt-dlp tags an error can read back. Withholding it all still says the
    password is in there somewhere. That's the least any check can give away
    short of never showing yt-dlp's text at all, and it only ever says it about
    a password made of yt-dlp's own words.

    `said` is there because a reason is tidied before it's shown: collapsed to
    one line and cut at a length. A password with a run of spaces in it, or one
    the cut goes through, no longer matches afterwards, but still shows.
    """
    for key in _SECRETS:
        secret = (opts or {}).get(key)
        if secret and any(str(secret) in t for t in (text, *said)):
            return WITHHELD
    return text
