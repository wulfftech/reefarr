"""A redirect from Bazarr's address is a refusal, not somewhere to go.

requests turns a redirected POST into a GET, so behind a proxy that sends http to https the
blacklisting came back 200 with nothing removed and was logged as done, and the API key went along
to whichever host the redirect named.
"""

from __future__ import annotations

import pytest

from reefarr import bazarr
from test_bazarr import EP, SERIES, FakeSession, Resp

NAME = "01x05-06 - D.W. All Wet.en.srt"


class Redirecting(FakeSession):
    """Answers as requests does: the redirect itself where it isn't followed, else what a GET of
    the place it names gives."""

    def __init__(self, status, methods):
        super().__init__()
        self.redirect, self.methods, self.followed = status, methods, []

    def request(self, method, url, params=None, headers=None, timeout=None, allow_redirects=True):
        if method not in self.methods:
            return super().request(method, url, params, headers, timeout)
        if not allow_redirects:
            return Resp(self.redirect)
        self.followed.append(dict(headers or {}))
        return Resp(200, {"data": []})


@pytest.mark.parametrize("status", [301, 302, 303, 307, 308])
@pytest.mark.parametrize("methods, history", [(("POST",), None), (("DELETE",), []), (("GET",), None)])
def test_a_redirect_is_an_error_and_the_key_goes_nowhere_else(status, methods, history):
    s = Redirecting(status, methods)
    if history is not None:
        s.history = history
    with pytest.raises(bazarr.BazarrError, match=str(status)):
        bazarr.Bazarr("http://bazarr:6767", "s3cret", session=s).remove(SERIES, [EP], NAME)
    assert s.followed == []
