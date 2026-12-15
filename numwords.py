"""Whole numbers written in English words, as on Nigerian result forms ("Three hundred and ten thousand, four hundred and sixty-eight only"), turned into integers.

Deterministic and strict: the conversion is done here, never by an AI model. Anything not understood returns None (treated as unreadable), never a guess.
Accepts: and / & / commas / hyphens, "only", "votes", "nil", "none", "zero", digits mixed in ("310 thousand"), British "a hundred", common misspellings
(fourty, ninty, thousands, hundreds, milion). Refuses: fractions, decimals, out-of-order words ("hundred thousand five hundred hundred").
"""
import re

UNITS = {"zero": 0, "nil": 0, "none": 0, "one": 1, "a": 1, "two": 2, "three": 3, "four": 4, "five": 5, "six": 6, "seven": 7, "eight": 8, "nine": 9, "ten": 10,
         "eleven": 11, "twelve": 12, "thirteen": 13, "fourteen": 14, "fifteen": 15, "sixteen": 16, "seventeen": 17, "eighteen": 18, "nineteen": 19}
TENS = {"twenty": 20, "thirty": 30, "forty": 40, "fourty": 40, "fifty": 50, "sixty": 60, "seventy": 70, "eighty": 80, "ninety": 90, "ninty": 90}
SCALES = {"thousand": 1000, "thousands": 1000, "million": 1000000, "millions": 1000000, "milion": 1000000}
SKIP = {"and", "only", "votes", "vote", "&", "naira"}
FIX = {"fourty": "forty", "ninty": "ninety", "hundreds": "hundred", "eigth": "eight", "eighteeen": "eighteen", "thirthy": "thirty"}


def to_int(text):
    if text is None:
        return None
    s = str(text).lower().strip()
    if not s:
        return None
    if re.fullmatch(r"[\d,\s]+", s):
        d = re.sub(r"[,\s]", "", s)
        return int(d) if d else None
    s = re.sub(r"[-–—_/]", " ", s.replace(",", " ").replace(".", " "))
    words = [FIX.get(w, w) for w in s.split() if w not in SKIP]
    if not words:
        return None
    if all(w in ("zero", "nil", "none") for w in words):
        return 0
    total, group, last = 0, 0, None   # last: kind of the previous token, to refuse disorder
    seen_scales = []
    for w in words:
        if re.fullmatch(r"\d{1,3}", w):
            if last in ("unit", "tens", "num"):
                return None
            group += int(w); last = "num"; continue
        if w in UNITS and w not in ("zero", "nil", "none"):
            if last in ("unit", "num") or (last == "tens" and UNITS[w] >= 10):
                return None
            group += UNITS[w]; last = "unit"; continue
        if w in TENS:
            if last in ("unit", "tens", "num") or group % 100 >= 10:
                return None
            group += TENS[w]; last = "tens"; continue
        if w == "hundred":
            if not 1 <= group <= 9 or last not in ("unit", "num"):
                return None
            group *= 100; last = "hundred"; continue
        if w in SCALES:
            sc = SCALES[w]
            if group == 0 or (seen_scales and sc >= seen_scales[-1]):
                return None
            total += group * sc; group = 0; seen_scales.append(sc); last = "scale"; continue
        return None
    return total + group
