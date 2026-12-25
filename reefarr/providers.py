"""The provider reference, providers.toml beside this file, read once.

Every per-provider fact the code needs that isn't code: a provider's name, its
pacing defaults, its hosts, its login's environment variables, its TVDB networks,
and whether its sources number seasons by year. The modules that used to keep
their own table of these (downloads, catalogues, credentials) read them here, so a
new provider is one entry in providers.toml rather than a line in each.

TOML because Python reads it without a dependency (tomllib), and it takes the
comments that say why each value is what it is.

The file ships with the code and nothing writes it, so a mistake in it is a
mistake in the code: load() refuses it whole and the import fails, and
tests/test_provider_reference.py fails first. This module imports nothing of the
project's, so the modules that read it (credentials among them) can import it
without a cycle.
"""

from __future__ import annotations

from dataclasses import dataclass
from pathlib import Path

import tomllib

PATH = Path(__file__).with_name("providers.toml")
REQUIRED = frozenset({"name", "gap_minutes", "hosts", "domains", "networks", "year_seasons"})
KEYS = REQUIRED | {"max_concurrent", "login"}


@dataclass(frozen=True)
class Login:
    service: str
    env: tuple[str, str]


@dataclass(frozen=True)
class Provider:
    type: str
    name: str
    gap_minutes: float
    max_concurrent: int | None
    hosts: frozenset[str]
    domains: tuple[str, ...]
    login: Login | None
    networks: tuple[str, ...]
    year_seasons: bool


def _texts(value, where: str) -> tuple[str, ...]:
    if not isinstance(value, list) or not all(isinstance(v, str) and v for v in value):
        raise ValueError(f"{where}: a list of text")
    return tuple(value)


def _number(value, where: str, whole=False):
    ok = isinstance(value, int) if whole else isinstance(value, (int, float))
    if not ok or isinstance(value, bool) or value < (1 if whole else 0):
        raise ValueError(f"{where}: {'a whole number from 1' if whole else 'a number from 0'}")
    return value


def _provider(kind: str, raw) -> Provider:
    where = f"providers.toml: {kind}"
    if not isinstance(raw, dict) or set(raw) - KEYS or not REQUIRED <= set(raw):
        raise ValueError(f"{where}: needs {', '.join(sorted(REQUIRED))}, may have "
                         f"max_concurrent and login, and nothing else")
    if not isinstance(raw["name"], str) or not raw["name"]:
        raise ValueError(f"{where}.name: text")
    if not isinstance(raw["year_seasons"], bool):
        raise ValueError(f"{where}.year_seasons: true or false")
    login = None
    if "login" in raw:
        got = raw["login"]
        if not isinstance(got, dict) or set(got) != {"service", "env"} \
                or not isinstance(got["service"], str) or not got["service"]:
            raise ValueError(f"{where}.login: a service and env")
        env = _texts(got["env"], f"{where}.login.env")
        if len(env) != 2:
            raise ValueError(f"{where}.login.env: the user name's variable and the password's")
        login = Login(got["service"], env)
    return Provider(
        type=kind, name=raw["name"],
        gap_minutes=_number(raw["gap_minutes"], f"{where}.gap_minutes"),
        max_concurrent=None if "max_concurrent" not in raw
        else _number(raw["max_concurrent"], f"{where}.max_concurrent", whole=True),
        hosts=frozenset(h.casefold() for h in _texts(raw["hosts"], f"{where}.hosts")),
        domains=tuple(d.casefold() for d in _texts(raw["domains"], f"{where}.domains")),
        login=login,
        networks=_texts(raw["networks"], f"{where}.networks"),
        year_seasons=raw["year_seasons"])


def load(path: Path = PATH) -> tuple[dict[str, Provider], float]:
    """Every provider, by source type, and the gap for an address on none of them."""
    doc = tomllib.loads(path.read_text(encoding="utf-8"))
    if not isinstance(doc, dict) or set(doc) != {"providers", "other"} \
            or not isinstance(doc["providers"], dict) or not doc["providers"]:
        raise ValueError("providers.toml: a [providers] table and an [other] table, and nothing else")
    other = doc["other"]
    if not isinstance(other, dict) or set(other) != {"gap_minutes"}:
        raise ValueError("providers.toml: [other] holds gap_minutes and nothing else")
    known = {kind: _provider(kind, raw) for kind, raw in doc["providers"].items()}
    return known, _number(other["gap_minutes"], "providers.toml: other.gap_minutes")


PROVIDERS, OTHER_GAP_MINUTES = load()


def get(kind) -> Provider | None:
    return PROVIDERS.get(kind) if isinstance(kind, str) else None


def on_site(host: str) -> str | None:
    """The provider whose site `host` is (lower case, no trailing dot), or None.
    A domain takes its own name and any host under it, and the dot is the whole
    point: "evil-youtube.com" ends with "youtube.com" and is nobody's."""
    for kind, p in PROVIDERS.items():
        if host in p.hosts or any(host == d or host.endswith("." + d) for d in p.domains):
            return kind
    return None
