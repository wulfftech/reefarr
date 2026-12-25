"""helpers.real_pyyaml: the real PyYAML, past conftest's stub, and the stub left as it was.

Every test that says something about how config.yml reads back asks it for the
parser Config.load uses, and skips where it answers None. So a None where PyYAML is
installed would turn those tests into skips that pass, and a stub left out of
place would hand every later test the real parser, or half of it. Whether PyYAML
is installed is asked of its distribution's metadata, which needs no import and
so is a second opinion a None can be held to.
"""

from __future__ import annotations

import importlib.metadata
import sys

from helpers import real_pyyaml


def _installed() -> bool:
    try:
        importlib.metadata.distribution("PyYAML")
    except importlib.metadata.PackageNotFoundError:
        return False
    return True


def _yaml_modules() -> dict:
    return {name: mod for name, mod in sys.modules.items() if name == "yaml" or name.startswith("yaml.")}


def test_it_is_the_real_parser_where_pyyaml_is_installed_and_none_where_it_is_not():
    found = real_pyyaml()

    if not _installed():
        assert found is None
        return
    # YAML 1.1's yes, which the stub would answer {} to
    assert found is not None and found.safe_load("a: [1, yes]") == {"a": [1, True]}


def test_the_stub_is_left_as_it_was():
    """And nothing of the real one is left beside it. conftest's stub is one module
    with no submodules, so a yaml.* still loaded is the real PyYAML's, and every
    earlier call would have left it there for this one to find."""
    before = _yaml_modules()

    real_pyyaml()

    assert _yaml_modules() == before
    assert list(before) == ["yaml"], "only the stub, and none of the real one's submodules"
    assert sys.modules["yaml"].safe_load("a: 1") == {}, "conftest's stub, which answers {}"


def test_each_call_is_a_copy_of_its_own():
    """Each file that keeps one as _PYYAML has a module of its own."""
    first, second = real_pyyaml(), real_pyyaml()

    assert first is None or first is not second
