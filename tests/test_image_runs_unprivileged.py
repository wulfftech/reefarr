"""The image runs as an unprivileged user, and that user can still update yt-dlp.

All three containers run from this one image, so its USER is theirs. Two things have to hold
together. The user is a numeric uid that is not root, because the box has no account for it and
the uid is what owns config/ and the staging directory there. And the packages live in a virtual
environment that user owns, because the loop refreshes yt-dlp with pip once a day: in the
system site-packages, which root owns, that refresh fails every day with nothing worse than a
warning, and a stale yt-dlp stays broken. The code itself is copied in as root, so the process
cannot rewrite what it runs.

Read as text, because the yaml module is stubbed in this suite."""
import re
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
DOCKERFILE = ROOT / "Dockerfile"
COMPOSE = ROOT / "docker-compose.yml"
README = ROOT / "README.md"


def _instructions(text):
    """The Dockerfile as (INSTRUCTION, arguments) pairs: comments dropped, continuation lines
    joined, so a word in a comment is never taken for an instruction."""
    out, pending = [], ""
    for line in text.replace("\r\n", "\n").split("\n"):
        stripped = line.strip()
        if not pending and (not stripped or stripped.startswith("#")):
            continue
        if stripped.startswith("#"):
            continue
        if stripped.endswith("\\"):
            pending += stripped[:-1] + " "
            continue
        whole = (pending + stripped).strip()
        pending = ""
        if whole:
            word, _, rest = whole.partition(" ")
            out.append((word.upper(), rest.strip()))
    return out


def _dockerfile():
    return _instructions(DOCKERFILE.read_text(encoding="utf-8"))


def _user(instructions):
    """The last USER in the file, as (uid, gid) strings, or None when there is none."""
    users = [args for word, args in instructions if word == "USER"]
    if not users:
        return None
    uid, _, gid = users[-1].partition(":")
    return uid, gid


def _index(instructions, word, pattern):
    for i, (w, args) in enumerate(instructions):
        if w == word and re.search(pattern, args):
            return i
    return None


def _user_for(instructions, at):
    """The USER in effect for the instruction at index `at`, as _user gives it."""
    return _user(instructions[:at])


def test_the_image_ends_on_a_numeric_user_that_is_not_root():
    user = _user(_dockerfile())
    assert user is not None, "the Dockerfile has no USER, so every container runs as root"
    uid, gid = user
    assert uid.isdigit() and gid.isdigit(), f"USER {uid}:{gid} is not numeric uid:gid"
    assert int(uid) != 0 and int(gid) != 0, f"USER {uid}:{gid} is root"


def test_the_requirements_are_installed_by_that_user_into_its_own_environment():
    steps = _dockerfile()
    final = _user(steps)
    assert final is not None, "the Dockerfile has no USER"
    venv_at = _index(steps, "RUN", r"-m venv /opt/venv")
    pip_at = _index(steps, "RUN", r"pip install .*-r requirements\.txt")
    assert venv_at is not None and pip_at is not None
    for at in (venv_at, pip_at):
        assert _user_for(steps, at) == final, (
            f"`RUN {steps[at][1]}` runs as {_user_for(steps, at)}, not as {final}, the user the "
            "containers run as, so the daily yt-dlp refresh cannot write there")
    assert any(w == "ENV" and re.search(r"\bPATH=/opt/venv/bin:", a) for w, a in steps), (
        "/opt/venv/bin is not first on PATH, so `python` is the system one")


def test_the_code_stays_owned_by_root():
    copies = [a for w, a in _dockerfile() if w == "COPY" and "reefarr/" in a]
    assert copies, "the Dockerfile no longer copies reefarr/"
    for args in copies:
        assert "--chown" not in args, f"COPY {args} hands the code to the user that runs it"


def test_no_service_puts_root_back():
    text = COMPOSE.read_text(encoding="utf-8").replace("\r\n", "\n")
    assert re.search(r"^    user:", text, re.M) is None, (
        "a service sets user:, which overrides the image's USER")


def test_readme_gives_the_same_uid_to_chown():
    user = _user(_dockerfile())
    assert user is not None, "the Dockerfile has no USER"
    uid, gid = user
    text = README.read_text(encoding="utf-8")
    assert f"chown -R {uid}:{gid} " in text, (
        f"README's ownership step does not use the image's USER {uid}:{gid}")


def test_a_user_in_a_comment_does_not_count():
    steps = _instructions("FROM x\n# USER 10001:10001\nRUN true \\\n  # USER 5:5\n  && true\n")
    assert _user(steps) is None
    assert _user(_instructions("FROM x\nUSER 10001:10001\nUSER root\n")) == ("root", "")
