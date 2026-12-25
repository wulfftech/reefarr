"""Builders, so a test reads as the case it's testing and not as constructor noise."""

from __future__ import annotations

import datetime as dt
import importlib
import sys

from reefarr import manualgrab
from reefarr.sonarr import Episode
from reefarr.sources import Candidate


def episode(season=2026, number=23, title="Socialist States of America?",
            air="2026-08-17", ident=None, monitored=True, has_file=False) -> Episode:
    return Episode(
        id=ident if ident is not None else season * 1000 + number,
        series_id=1,
        season=season,
        number=number,
        title=title,
        air_date=dt.date.fromisoformat(air) if air else None,
        monitored=monitored,
        has_file=has_file,
    )


def candidate(source="iview", ident="NC2607H023S00", title=None, air=None,
              hint=None, duration=1800, height=720, resolved=False, **kw) -> Candidate:
    return Candidate(
        source=source,
        id=ident,
        url=f"https://example.invalid/{ident}",
        title=title,
        air_date=dt.date.fromisoformat(air) if air else None,
        episode_hint=hint,
        duration=duration,
        height=height,
        resolved=resolved,
        **kw,
    )


def queued_grabs(path) -> list[dict]:
    """The manual-grab queue's grabs, oldest first, without the keys they sit under."""
    return [g for _, g in manualgrab.pending_keyed(path)]


def real_pyyaml():
    """The real PyYAML, reached past conftest's stub of it, or None if it isn't
    installed, which conftest's whole point is that it needn't be.

    config.py reads config.yml with PyYAML and nothing else, in the web container
    and in the fetch loop, so a claim about what the next load reads back is a
    claim about that parser. conftest replaces the module for the entire suite
    (see its docstring), which leaves `import yaml` in a test returning a fake
    whose safe_load answers {}, and a round-trip asserted only against the
    emitter's own parser is the one gap in the form-and-loader agreement.
    Imported past sys.modules rather than added as a test dependency: everything
    else in the suite still wants the stub, so it is put back before this
    returns, and each call imports a copy of its own.
    """
    stubbed = {name: mod for name, mod in sys.modules.items()
               if name == "yaml" or name.startswith("yaml.")}
    for name in stubbed:
        del sys.modules[name]
    try:
        return importlib.import_module("yaml")
    except ModuleNotFoundError:
        return None
    finally:
        for name in [n for n in sys.modules if n == "yaml" or n.startswith("yaml.")]:
            del sys.modules[name]
        sys.modules.update(stubbed)
