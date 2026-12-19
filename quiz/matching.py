"""Lenient matching of typed answers: which ones are right beyond doubt, despite spelling.

Only clear matches are accepted. Anything else goes to the scorer, so a miss here costs one tap while
a wrong match would cost a team its place: every rule below leans towards leaving it to the scorer.
"""

import json
import re
import unicodedata

ARTICLES = {"the", "a", "an"}
WORDS = {"xmas": "christmas", "ii": "2", "iii": "3", "ones": "1s"}
for _n, _names in enumerate((("zero",), ("one", "first", "1st"), ("two", "second", "2nd"), ("three", "third", "3rd"),
                             ("four", "fourth"), ("five", "fifth"), ("six", "sixth"), ("seven", "seventh"),
                             ("eight", "eighth"), ("nine", "ninth"), ("ten", "tenth"), ("eleven", "eleventh"),
                             ("twelve", "twelfth"))):
    for _name in _names:
        WORDS[_name] = str(_n)


def words(text: str, articles=False) -> list[str]:
    """Lower-case words without accents, punctuation or (unless asked for) articles; number words as figures."""
    text = unicodedata.normalize("NFKD", text.casefold())
    text = "".join(ch for ch in text if not unicodedata.combining(ch))
    text = re.sub(r"['’‘`]", "", text).replace("&", " and ")
    found = re.findall(r"[^\W_]+", text)
    if not articles:
        found = [w for w in found if w not in ARTICLES] or found      # "The The" keeps its words
    return [WORDS.get(w, re.sub(r"^(\d+)th$", r"\1", w)) for w in found]


def same(a: str, b: str) -> bool:
    """The same answer, apart from capitals, punctuation, articles and spacing."""
    return any("".join(words(a, articles)) == "".join(words(b, articles)) and words(a, articles)
               for articles in (False, True)) or a.strip() == b.strip()      # "???" has no words


def typos(a: str, b: str) -> int:
    """Letters added, missed, changed or swapped with the next one between two words."""
    before, row = [], list(range(len(b) + 1))
    for i, ca in enumerate(a, 1):
        older, before, row = before, row, [i]
        for j, cb in enumerate(b, 1):
            cost = min(before[j] + 1, row[j - 1] + 1, before[j - 1] + (ca != cb))
            if i > 1 and j > 1 and ca == b[j - 2] and a[i - 2] == cb:
                cost = min(cost, older[j - 2] + 1)
            row.append(cost)
    return row[-1]


def _word_matches(given: str, key: str) -> bool:
    if given == key:
        return True
    shorter = min(len(given), len(key))
    if shorter < 5 or given[0] != key[0] or any(ch.isdigit() for ch in given + key):
        return False        # short words, first letters and numbers have to be right: Iran/Iraq, WW1/WW2
    return typos(given, key) <= (1 if shorter < 10 else 2)


def keys(answer: str, accepted) -> list[str]:
    """Every wording to accept. A title with a bracketed part counts by either part of two or more words."""
    if isinstance(accepted, str):
        accepted = json.loads(accepted)
    found = []
    for text in [answer, *accepted]:
        found.append(text)
        if "(" in text:
            parts = [re.sub(r"\(.*?\)", " ", text), *re.findall(r"\((.*?)\)", text)]
            found += [p.strip() for p in parts if len(words(p)) >= 2]
    return [k for k in found if words(k)]


def matches(given: str, answer: str, accepted=()) -> bool:
    mine = words(given)
    if not mine:
        return False
    for key in keys(answer, accepted):
        theirs = words(key)
        if same(given, key):
            return True
        if len(mine) == len(theirs) and all(_word_matches(g, k) for g, k in zip(mine, theirs)):
            return True
    return False


def exact(given: str, answer: str, accepted=()) -> bool:
    return any(same(given, key) for key in keys(answer, accepted))
