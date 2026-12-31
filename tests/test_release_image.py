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


@pytest.mark.skipif(not Path("/bin/bash").exists(), reason="needs bash")
@pytest.mark.parametrize("version, released, moves", [
    ("0.1.0", "", "0.1.0 0.1 latest"),
    ("0.1.1", "v0.1.0", "0.1.1 0.1 latest"),
    ("0.1.10", "v0.1.9 v0.1.2", "0.1.10 0.1 latest"),
    ("0.1.5", "v0.2.0 v0.1.4", "0.1.5 0.1"),         # a fix to an older line
    ("0.1.0", "v0.2.0 v0.1.1", "0.1.0"),             # an old release run again
    ("0.1.0", "v0.10.0", "0.1.0 0.1"),               # 0.10 is another line than 0.1
    ("0.2.0", "v0.1.9 v0.2.0-rc.1 junk", "0.2.0 0.2 latest"),
])
def test_only_the_highest_release_moves_the_shared_tags(version, released, moves):
    script = _text("scripts/release-tags.sh")
    ran = subprocess.run(["bash", "-c", script, "release-tags.sh", version], text=True,
                         input="".join(f"{tag}\n" for tag in released.split()), capture_output=True)
    assert (ran.returncode, ran.stdout.split()) == (0, moves.split()), ran.stderr


def test_no_tag_people_install_by_moves_before_the_checks_pass():
    jobs = _blocks(_text(".github/workflows/release.yml"), "jobs")

    def needs(name):
        said = re.search(r"^    needs: (.+)$", jobs[name], re.M)
        return set(re.findall(r"[\w-]+", said.group(1))) if said else set()

    assert {"check", "test", "image", "smoke"} <= needs("promote")
    assert "promote" in needs("github-release")
    assert "check" in needs("image")
    # an `if:` of a job's own can run it after a job it needs has failed
    assert not [name for name, block in jobs.items() if re.search(r"^    if:", block, re.M)]
    # the image job's one tag, whole
    assert re.findall(r"^          tags: (.*)$", jobs["image"], re.M) == [
        "${{ env.IMAGE }}:sha-${{ github.sha }}"]
    assert [name for name, block in jobs.items() if "imagetools create" in block] == ["promote"]
    assert 'bash scripts/smoke-image.sh "$IMAGE@$DIGEST" "$VERSION"' in jobs["smoke"]


def test_the_image_is_tried_without_a_login_before_a_tag_moves():
    promote = _blocks(_text(".github/workflows/release.yml"), "jobs")["promote"]
    assert (promote.index("docker manifest inspect") < promote.index("docker/login-action@")
            < promote.index("imagetools create"))


def test_a_released_version_is_not_built_or_moved_again():
    jobs = _blocks(_text(".github/workflows/release.yml"), "jobs")
    for name, tag in (("check", "$GITHUB_REF_NAME"), ("promote", "v$VERSION")):
        assert re.search(r'if grep -qxF "%s" <<< "\$released"; then\n.*\n +exit 1\n' % re.escape(tag),
                         jobs[name]), name
    assert jobs["promote"].index("exit 1\n          fi\n          names=") < jobs["promote"].index(
        "imagetools create")


def test_what_is_latest_is_asked_by_the_job_that_says_it():
    """ "Re-run failed jobs" keeps what a finished job answered, and another version can have
    been released since."""
    release = _blocks(_text(".github/workflows/release.yml"), "jobs")["github-release"]
    assert (release.index("gh release list") < release.index("scripts/release-tags.sh")
            < release.index("gh release create"))
    assert '--latest="$latest"' in release and "outputs.latest" not in release


def test_a_tag_does_not_start_the_suite_twice():
    on = _text(".github/workflows/tests.yml").split("\non:\n", 1)[1].split("\n\n", 1)[0]
    assert 'push:\n    branches: ["**"]' in on
    assert "workflow_call:" in on
