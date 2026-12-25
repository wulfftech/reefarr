"""Two keys that come out as one once their lone surrogates are scrubbed.

"a\\ud800" and "a\\ud801" both scrub to "a\\ufffd", and so is a key that was
"a\\ufffd" all along. A later one used to take the name from whichever came first;
now the key that had the name keeps it, and otherwise the first.
"""

from __future__ import annotations

from reefarr import statefile


def test_of_two_keys_that_scrub_to_one_the_first_is_kept():
    assert statefile.parse('{"a\\ud800": 1, "a\\ud801": 2}') == {"a�": 1}


def test_a_key_that_had_the_name_already_keeps_it_whichever_comes_first():
    assert statefile.parse('{"a\\ud800": 1, "a\\ufffd": 2}') == {"a�": 2}
    assert statefile.parse('{"a\\ufffd": 2, "a\\ud800": 1}') == {"a�": 2}


def test_a_key_that_scrubs_to_a_name_nobody_has_is_kept_as_it_was():
    assert statefile.parse('{"a\\ud800": {"b\\ud800": "c\\ud800"}}') == \
        {"a�": {"b�": "c�"}}
