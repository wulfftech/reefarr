"""Source registry. Add a class, add a line, done."""

from __future__ import annotations

from .. import credentials, ytdlopts
from ..ytdlopts import SOURCE_KEY as YTDL_KEY
from .base import Candidate, Source
from .curiositystream import CuriositystreamSource
from .iview import IviewSource
from .tenplay import TenplaySource, episode_address, on_10
from .youtube import YoutubeSource

REGISTRY: dict[str, type[Source]] = {
    "curiositystream": CuriositystreamSource,
    "iview": IviewSource,
    "tenplay": TenplaySource,
    "youtube": YoutubeSource,
}


def build(spec_type: str, options: dict, credentials_file=None, ytdl_defaults=None) -> Source:
    """One configured source, ready to list, probe and download.

    Everything yt-dlp needs is assembled here and hung on the instance, rather
    than being looked up again at each of those three points. That includes the
    login for a source that needs one: `credentials_file` is asked for this
    source type's service, and the answer is merged in as plain `username` /
    `password` yt-dlp options, which is the interface every extractor with a
    `_NETRC_MACHINE` already takes.

    `ytdl_defaults` is the provider's block, in the stored (not resolved) shape,
    applied *under* this source's own — so a source setting `format` replaces
    the provider's rather than merging with it, which is what layering means.

    A missing login is not an error here. The listing half of CuriosityStream is
    public, so a source with no credentials still validates, still enumerates,
    and says so — see CuriositystreamSource.validate. Refusing to build it would
    turn "you haven't set a password yet" into "unknown source type".
    """
    cls = _cls(spec_type)
    rest = {k: v for k, v in options.items() if k != YTDL_KEY}
    source = cls(**rest)
    source.ytdl_opts = resolve_opts(spec_type, options.get(YTDL_KEY), credentials_file, ytdl_defaults)
    return source


def _cls(spec_type: str) -> type[Source]:
    """The class for a source type, refused by name. Shared so build() and
    resolve_opts() can't come to disagree about what an unknown type says."""
    try:
        return REGISTRY[spec_type]
    except KeyError:
        raise SystemExit(f"unknown source type {spec_type!r}; have: {', '.join(REGISTRY)}")


def resolve_opts(spec_type: str, ytdl=None, credentials_file=None, ytdl_defaults=None) -> dict:
    """build()'s yt-dlp options without the source they hang on.

    `ytdl` is the source's own block and `ytdl_defaults` the provider's, both
    in the stored shape; the login is looked up the same way build() does it.
    Split out so the options can be rebuilt from what is safe to write down —
    a source type and its stored block — in a place that has no source object
    and must never be sent a password: it resolves them itself, login and all.
    That place is the download queue's child (fetchone), which is handed a
    source type and a stored block and nothing more. build() calls this
    rather than keeping its own copy:
    two copies of the layering would drift, and the drift would only show as
    one download quietly getting a different format or no login.
    """
    cls = _cls(spec_type)
    # provider defaults first, then this source's own — three layers, narrowest
    # last. See config.ProviderSpec for why the middle one exists.
    opts = ytdlopts.merge(
        ytdlopts.resolve(ytdl_defaults),
        ytdlopts.resolve(ytdl),
    )
    if cls.NETRC_SERVICE and credentials_file is not None:
        login = credentials.get(credentials_file, cls.NETRC_SERVICE)
        if login:
            # last, so it beats a username somebody put in the yaml by hand —
            # the credential store is the one place these are meant to live
            opts = ytdlopts.merge(opts, locked(cls, login))
    return opts


def locked(cls: type[Source], login: dict) -> dict:
    """A login's yt-dlp options with the lock that keeps it with its own site: yt-dlp's
    allowed_extractors, holding the source's extractor alone.

    yt-dlp puts a username and password in its options in front of every extractor that can log
    in, not just the one the address picked, so a hand-off from the source's extractor to an
    address on another site (a redirect of any kind yt-dlp follows by extracting again) would
    take the login to that site's extractor. With the list, yt-dlp has no other extractor to
    hand it to: such an address is refused as one no extractor takes, and nothing else is asked
    with the login in hand."""
    if cls.EXTRACTOR is None:
        raise ValueError(f"{cls.name} has a login and names no extractor to hold it to")
    return {**login, "allowed_extractors": [cls.EXTRACTOR]}


def episode_login(url, credentials_file) -> dict:
    """The yt-dlp options that give one pasted address the 10 login, or {} where
    it gets none.

    A pasted address has no source type, and a login goes by source type, so a
    manual grab has never had one. This is the one exception: an address that
    is, whole, a 10 episode's (tenplay.episode_address) is given the login kept
    for 10, from the environment or `credentials_file`, the way resolve_opts
    finds a 10 source's. Anything else gets nothing, and nothing is looked up
    for it: the address is judged first.

    With the login comes the lock a 10 source's has (locked): yt-dlp's
    allowed_extractors, holding 10's extractor alone.

    {} with no login set as well, and then no list either: without a login
    there is nothing for the list to keep in. Whether a manual grab may have
    one at all is config.yml's (manual_login_file); `credentials_file` None
    is no.
    """
    if credentials_file is None or not episode_address(url):
        return {}
    login = credentials.get(credentials_file, TenplaySource.NETRC_SERVICE)
    if not login:
        return {}
    return locked(TenplaySource, login)


def manual_login_file(cfg):
    """Where a manual grab's 10 login is looked up, while config.yml's
    manual_grab.tenplay_login is on, or None while it is off.

    The switch is read here and nowhere else, off the config each caller has
    just loaded, so turning it off reaches the next look-up and the next
    download without a restart. Only a real True is on; a config with no
    manual_grab at all (a test's stand-in) is off. The web UI hands this to
    the grab page's look-up child, which reads the login there itself, so the
    login is never in the web process, the child's request or its argv.
    """
    grab = getattr(cfg, "manual_grab", None)
    if getattr(grab, "tenplay_login", False) is not True:
        return None
    return cfg.credentials_file


def manual_login(cfg, url) -> dict:
    """episode_login for a manual grab's address, under config.yml's switch:
    the options a pasted 10 episode is downloaded with on top of its own
    stored block, or {}. The fetch loop's inline grab and the download
    queue's child of a manual entry both ask this, each at the moment it
    hands the address to yt-dlp, so what decides it is the address it is
    about to fetch and the config.yml it has just read, and never a field in
    a state file."""
    return episode_login(url, manual_login_file(cfg))


def login_wanted(cfg, url) -> str:
    """Why a refused look-up of a pasted 10 address had no 10 login with it: "unset"
    (none is stored), "off" (manual_grab.tenplay_login is off), "both", or "address"
    (the address isn't exactly an episode's, so the login doesn't go to it). "" where
    the login went, and for every other site.

    For the words on the page once a look-up has been refused, and nothing else:
    10's playback answers nobody without a login, and yt-dlp's refusal doesn't say
    which of these it was. It only asks whether a login is set (credentials.status).
    """
    if not on_10(url):
        return ""
    unset = not credentials.status(cfg.credentials_file, TenplaySource.NETRC_SERVICE)["set"]
    off = manual_login_file(cfg) is None
    if unset or off:
        return "both" if unset and off else "unset" if unset else "off"
    return "" if episode_address(url) else "address"


__all__ = ["Candidate", "Source", "REGISTRY", "YTDL_KEY", "build", "episode_login",
           "login_wanted", "manual_login", "manual_login_file", "resolve_opts"]
