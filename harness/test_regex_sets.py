"""The matcher against Python's `re`, and on what `re` cannot finish."""
import re

import pytest
from regex_sets import Regex

TEXTS = ["", "a", "b", "ab", "aab", "abab", "aaa", "a\n", "\n", "7", "42", "-1.5", "[1,2]", "[1, 2]", "[1,2,3]", '"a\\"b"', "\u00e9", "A_1-00", "ba"]


@pytest.mark.parametrize("pattern", [
    "a*", "a+b", "(a|ab)(b|)", "(ab)*", "(a|b){2,3}", "a{2}", "[^a]", "[a-c]+", r"\w+-\d{2}", r"-?(0|[1-9][0-9]*)(\.[0-9]+)?", ".+", "(?=.*b)[ab]+",
    "(?!a).*", "^a|b$", r'"([^"\\\x00-\x1F]|\\["\\])*"', r"\[(([0-9])(,[ ]?([0-9])){0,1})?\]", "(a*)*", "(a|b|)+", r"[^\d\s]", "a*?b", "()", "(a|aa){2}"])
def test_agrees_with_re(pattern):
    matcher = Regex(pattern)
    assert [text for text in TEXTS if matcher.fullmatch(text)] == [text for text in TEXTS if re.fullmatch(pattern, text)]


def test_an_ambiguous_list_that_is_too_long_is_refused_at_once():
    number = r"(-?[0-9]+|-?[0-9]+(\.[0-9]+)?)"
    matcher = Regex(rf"\[{number}(,{number}){{0,39}}\]")
    assert matcher.fullmatch("[" + ",".join(["1"] * 40) + "]")
    assert not matcher.fullmatch("[" + ",".join(["1"] * 41) + "]")


def test_what_it_cannot_follow_is_an_error():
    with pytest.raises(ValueError):
        Regex(r"(a|b)\1")
