"""The release: the published-image compose file covers every service, the version a tag has to
match is one the changelog has notes for, and the workflow's jobs wait for one another.

Read as text, because the yaml module is stubbed in this suite."""
import re
import subprocess
from pathlib import Path

import pytest

import reefarr

ROOT = Path(__file__).resolve().parent.parent


def _text(name):
    return (ROOT / name).read_text(encoding="utf-8").replace("\r\n", "\n")


def _blocks(text, key):
    """What is indented under a top-level key, as {name: its lines}."""
    body = re.split(rf"^{key}:\n", text, flags=re.M)[1]
    body = re.split(r"^\S", body, flags=re.M)[0]
    parts = re.split(r"^  ([\w-]+):\n", body, flags=re.M)
    return dict(zip(parts[1::2], parts[2::2]))


def test_every_service_that_is_built_has_the_published_image():
    built = {name for name, block in _blocks(_text("docker-compose.yml"), "services").items()
             if re.search(r"^    build:", block, re.M)}
    published = _blocks(_text("docker-compose.image.yml"), "services")
    assert built and set(published) == built
    for name, block in published.items():
        lines = [line.strip() for line in block.splitlines() if line.strip()]
        assert lines == ["build: !reset null",
                         "image: ghcr.io/wulfftech/reefarr:${REEFARR_VERSION:-latest}"], name


def test_the_source_install_still_builds():
    assert "ghcr.io" not in _text("docker-compose.yml")


def test_the_version_is_one_a_tag_can_carry():
    assert re.fullmatch(r"\d+\.\d+\.\d+", reefarr.__version__)
    # the line release.yml looks for, whole
    assert f'__version__ = "{reefarr.__version__}"' in _text("reefarr/__init__.py").split("\n")


def test_the_changelog_has_notes_for_this_version():
    section = _text("CHANGELOG.md").split(f"\n## [{reefarr.__version__}]", 1)
    assert len(section) == 2
    assert section[1].split("\n## [", 1)[0].split("\n", 1)[1].strip()


@pytest.mark.skipif(not Path("/bin/bash").exists(), reason="needs bash")
def test_the_notes_are_one_versions_own(tmp_path):
    (tmp_path / "scripts").mkdir()
    script = tmp_path / "scripts" / "release-notes.sh"
    script.write_text(_text("scripts/release-notes.sh"), encoding="utf-8", newline="\n")
    (tmp_path / "CHANGELOG.md").write_text(
        "# Changelog\n\n## [0.2.0]\n\nnew\n\n## [0.1.10]\n\n \n\n## [0.1.1]\n\nold\n",
        encoding="utf-8", newline="\n")

    def notes(version):
        return subprocess.run(["bash", str(script), version], capture_output=True, text=True)

    assert notes("0.2.0").stdout.strip() == "new"
    assert notes("0.1.1").stdout.strip() == "old"
    assert notes("0.1.10").returncode != 0      # a heading with nothing under it
    assert notes("0.1").returncode != 0         # the start of a version is not the version
    assert notes("9.9.9").returncode != 0


def test_no_tag_people_install_by_moves_before_the_checks_pass():
    jobs = _blocks(_text(".github/workflows/release.yml"), "jobs")

    def needs(name):
        said = re.search(r"^    needs: (.+)$", jobs[name], re.M)
        return set(re.findall(r"[\w-]+", said.group(1))) if said else set()

    assert {"check", "test", "image", "smoke"} <= needs("promote")
    assert "promote" in needs("github-release")
    assert "check" in needs("image")
    assert re.search(r"^          tags: \$\{\{ env\.IMAGE \}\}:sha-\S*", jobs["image"], re.M)
    for name, block in jobs.items():
        assert name == "promote" or ":latest\"" not in block, name


def test_a_tag_does_not_start_the_suite_twice():
    on = _text(".github/workflows/tests.yml").split("\non:\n", 1)[1].split("\n\n", 1)[0]
    assert 'push:\n    branches: ["**"]' in on
    assert "workflow_call:" in on
