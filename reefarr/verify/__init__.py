"""Episode verification: a series' files checked, on the page's ask, against what TVDB says each
episode is. See docs/verification.md.

    stills.py    each file's keyframes against the season's TVDB stills
    dialogue.py  the dialogue (a subtitle file, or a transcript) against TVDB's descriptions
    stt.py       a file's audio cut small and sent to the speech-to-text service
    verdict.py   scores to verdicts: normalised per season, each kind's, and one overall
    state.py     .verify.json, its asks, its cache, and each series' results under .verify.d/
    daemon.py    the reefarr-episodemgr container's verification turn: take the asks, check a file a turn
"""
