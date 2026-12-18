"""English spelling for scanned addresses.

A scan can read a letter as the digit that looks like it ("FLO0R" for
"FLOOR"). Such a word is put right only when exactly one English word fits
and the change is only look-alike digit -> letter. Numbers, codes, special
characters and names are never touched: a word that is not plain English
(a name, "NAGAR", "SALAI") has no dictionary match, so it stays as read.

Sample: fix("3RD FLO0R.22, ANNA SALA1") -> "3RD FLOOR.22, ANNA SALA1"
(SALA1 is not English, so it is left as read).
"""
import itertools
import re

# What a digit (or stroke) on a scan can really be, as a letter.
_LOOK_ALIKES = {"0": "O", "1": "IL", "5": "S", "8": "B", "|": "IL"}
# A word of letters and look-alikes. One touching another digit ("3RD",
# "B2B") never matches; numbers and ordinals ("1500", "10TH") have under
# three letters, so they never change (see _fix_word).
_WORD = re.compile(r"(?<![A-Za-z0-9|])[A-Za-z0158|]*[A-Za-z][A-Za-z0158|]*(?![A-Za-z0-9|])")
# Common English words only, not the rare entries of the dictionary.
_MIN_FREQUENCY = 1e-6

_checker = None


def _dictionary():
    global _checker
    if _checker is None:
        from spellchecker import SpellChecker
        _checker = SpellChecker()
    return _checker


def _fix_word(word):
    odd = [i for i, c in enumerate(word) if c in _LOOK_ALIKES]
    letters = len(word) - len(odd)
    if not odd or len(odd) > 4 or len(word) < 4 or letters < 3:
        return word
    words = _dictionary()
    found = set()
    for choice in itertools.product(*(_LOOK_ALIKES[word[i]] for i in odd)):
        chars = list(word)
        for i, letter in zip(odd, choice):
            # The case of the letter next to it ("Flo0r" -> "Floor").
            near = next((word[j] for j in (i - 1, i + 1) if 0 <= j < len(word) and word[j].isalpha()), "A")
            chars[i] = letter if near.isupper() else letter.lower()
        candidate = "".join(chars)
        low = candidate.lower()
        if low in words and words.word_usage_frequency(low) >= _MIN_FREQUENCY:
            found.add(candidate)
    return found.pop() if len(found) == 1 else word


def fix(text):
    """`text` with each look-alike-misread English word put right."""
    if not text or not re.search(r"[0158|]", str(text)):
        return text
    return _WORD.sub(lambda m: _fix_word(m.group()), str(text))
