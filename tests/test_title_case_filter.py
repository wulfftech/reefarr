"""The `cap` template filter turns a pill or label word into Title Case.

It is applied to words built in Python (a status, a stage), so what is pinned
here is the rule, not any page's wording: minor words stay lower case unless
first or last, and a word with a digit, an internal capital or a known brand
spelling is left as it was spelled.
"""
import pytest

from reefarr.web import _cap


@pytest.mark.parametrize("given, wanted", [
    ("waiting for x265", "Waiting for x265"),
    ("to approve", "To Approve"),
    ("needs attention", "Needs Attention"),
    ("held by budget", "Held by Budget"),
    ("stopped at", "Stopped At"),
    ("add to sonarr", "Add to Sonarr"),
    ("ABC iview", "ABC iview"),
    ("x265 arrived", "x265 Arrived"),
    ("S01E02 name misread", "S01E02 Name Misread"),
    ("auto-add sources", "Auto-Add Sources"),
    ("yt-dlp update", "yt-dlp Update"),
    ("the tvdb match", "The TVDB Match"),
    ("lead (seconds)", "Lead (seconds)"),
    ("a", "A"),
    ("", ""),
    (None, ""),
])
def test_title_case(given, wanted):
    assert _cap(given) == wanted


def test_a_title_cased_label_is_left_alone():
    assert _cap("Waiting for x265") == "Waiting for x265"
    assert _cap(_cap("held by budget")) == _cap("held by budget")



@pytest.mark.parametrize("given, wanted", [
    ("listing youtube", "Listing youtube"),
    ("x265 arrived", "x265 arrived"),
    ("held for the yt-dlp update", "Held for the yt-dlp update"),
])
def test_sentence_case_capitalises_only_the_first_letter(given, wanted):
    from reefarr.web import _sentence
    assert _sentence(given) == wanted
