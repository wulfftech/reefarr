"""Two saves of the credential store at once keep both.

save() and clear() each read the file and write the whole of it back, and the web
container serves requests on threads. Each test holds the first one between its
read and its write while the second runs, which is the window two near-
simultaneous presses on the Settings page share.
"""

from __future__ import annotations

import threading

import pytest

from reefarr import credentials


@pytest.fixture
def held(monkeypatch):
    """held(first, second): run `first` on a thread and stop it once it has read the
    file; run `second` on another, give it time to finish if nothing stops it, then
    let the first go on. Both are joined before this returns."""
    real_read = credentials._read

    def run(first, second):
        has_read, go_on = threading.Event(), threading.Event()

        def read(path):
            data = real_read(path)
            if threading.current_thread().name == "first":
                has_read.set()
                go_on.wait(5)
            return data

        monkeypatch.setattr(credentials, "_read", read)
        one = threading.Thread(target=first, name="first")
        two = threading.Thread(target=second, name="second")
        one.start()
        assert has_read.wait(5)
        two.start()
        two.join(0.5)  # with nothing between them, the second save is done by now
        go_on.set()
        one.join(5)
        two.join(5)
        monkeypatch.undo()

    return run


@pytest.fixture
def path(tmp_path, monkeypatch):
    for names in credentials.ENV_VARS.values():
        for var in names:
            monkeypatch.delenv(var, raising=False)
    return tmp_path / ".credentials.json"


def test_two_services_saved_at_once_are_both_kept(path, held):
    held(lambda: credentials.save(path, "curiositystream", "one", "first password"),
         lambda: credentials.save(path, "10play", "two", "second password"))

    assert credentials.get(path, "curiositystream") == {"username": "one",
                                                        "password": "first password"}
    assert credentials.get(path, "10play") == {"username": "two", "password": "second password"}


def test_a_login_saved_while_another_is_forgotten_is_kept(path, held):
    credentials.save(path, "curiositystream", "one", "first password")

    held(lambda: credentials.clear(path, "curiositystream"),
         lambda: credentials.save(path, "10play", "two", "second password"))

    assert credentials.get(path, "curiositystream") is None
    assert credentials.get(path, "10play") == {"username": "two", "password": "second password"}
