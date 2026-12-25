"""What a button's route tells the page it redirects to, carried in the address so a link can't say it.

A POST answers with a redirect, and the banner on the page it lands on ("Bluey added to Sonarr", or
the reason nothing was) needs the show's title or the refusal, which only the route knew. In the
address they were anybody's: a link could put its own words in Reefarr's banner and ask for something
to be pasted. So the route seals what it says with a key this process made up when it started, and a
page draws only what is sealed. The words stay readable in the address and survive a reload; after a
restart the banner on an old address is gone, which is all that is lost.
"""

from __future__ import annotations

import hashlib
import hmac
import json
import secrets

from werkzeug.datastructures import MultiDict

# every argument that is a banner's, on whichever page. All of them are sealed together, one that is
# absent included, so a link can't add one to an address that was sealed without it
SAID = ("added", "edited", "already", "wired", "unwired", "entry", "sourced", "series_title", "also",
        "tvdb", "season", "problem")
SEAL = "seal"


class Banners:
    def __init__(self):
        self._key = secrets.token_bytes(32)

    def _mark(self, said: dict) -> str:
        # by name, so a value can't be read as the next one's
        body = json.dumps([[name, said.get(name)] for name in SAID])
        return hmac.new(self._key, body.encode("ascii"), hashlib.sha256).hexdigest()

    def seal(self, **said) -> dict:
        """The arguments a route hands url_for: what it says and the seal. A None is left out, as
        url_for leaves it out."""
        said = {name: str(value) for name, value in said.items() if value is not None}
        unknown = set(said) - set(SAID)
        if unknown:
            raise TypeError(f"not a banner's argument: {sorted(unknown)}")
        return {**said, SEAL: self._mark(said)}

    def read(self, args) -> MultiDict:
        """The request's arguments where the seal is this process's own, else none of them."""
        said = {name: args.get(name) for name in SAID}
        mark = args.get(SEAL) or ""
        if hmac.compare_digest(mark.encode("utf-8", "replace"), self._mark(said).encode("ascii")):
            return MultiDict({name: value for name, value in said.items() if value is not None})
        return MultiDict()
