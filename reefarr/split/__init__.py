"""The episode splitter: files in the library that Sonarr has mapped to more than one episode, cut
into one file per episode once the operator approves their series. See docs/splitting.md.

    find.py      which files hold more than one episode, and which of them are long enough to
                 hold them (the rest are Sonarr mapping problems, not splits)
    measure.py   black, silence and keyframes around each join, kept raw, and their cache
    rules.py     where each file is cut, by its series' rule, and the digest an approval binds to
    cut.py       the cut by stream copy (each seek found by trying), the held copy, the checks
    smart.py     what a smart cut can match, per codec, and how its parts join: pure
    smartcut.py  a smart cut carried out: one piece re-encoded from the cut to its first
                 keyframe and stream-copied from there, joined and checked
    state.py     .split.json, .split-history.json and .split-asks.json
    pictures.py  the pictures either side of each cut, for the page
    daemon.py    the reefarr-episodemgr container's splitter turn: find, measure, propose, act on the asks
    flow.py      one approved file through Sonarr: check, hold, cut, name, preview, import,
                 confirm, clean up; and put back, and carry on
"""
