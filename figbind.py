"""Which name does a printed number belong to? A quote like "APC 450, LP 300" holds both numbers, so finding a number somewhere in the quote does not prove whose it is.
Here every party name, every count label (valid votes, registered voters ...) and every number in a quote is put in order, and a number belongs to a name only when it stands next to it.
"""
import re

import parties as P

NUM = r"(?<![\d.,A-Za-z])(\d{1,3}(?:,\d{3})+|\d+)(?:\.0+)?(?![\d]|[.,]\d|[A-Za-z])"
DASH = r"[:\-\u2010-\u2015=]"
METRIC_WORDS = [("rejected", r"(?:number of )?(?:rejected|invalid|void(?:ed)?)\b(?: (?:votes?|ballots?))?"),
                ("votes_cast", r"(?:total )?(?:number of )?votes? (?:cast|polled)\b(?! (?:for|by))"),
                ("valid", r"(?:total )?(?:number of )?valid\b(?: votes?)?"),
                ("registered", r"(?:total )?(?:number of )?registered(?: voters?)?\b|\bregistration figure\b"),
                ("accredited", r"(?:total )?(?:number of )?accredited(?: voters?)?\b|\baccreditation\b")]


def _party_patterns(extra=()):
    out = []
    for code, names in P.NAMES.items():
        for n in names:
            out.append((code, r"\b%s\b(?:\s*\(\s*%s\s*\))?" % (re.escape(n).replace(r"\ ", r"\s+"), code), re.I))
        if code == "A":                                      # one letter: only as a list label ("A: 1,689", "A - 1,400"), never the word "a" or "Ward A"
            out.append((code, r"(?<![\w&/'’])A(?=\s*%s\s*\d)(?!\s*%s\s*\d+\s*%s)" % (DASH, DASH, DASH), 0))
            out.append((code, r"(?<![\w&/'’])A(?=\s\d)(?<!Ward A)(?<!ward A)", 0))
        else:
            out.append((code, r"(?<![\w&])%s(?![\w&])" % code, 0))
    for code in extra:
        if code not in P.NAMES and re.fullmatch(r"[A-Z][A-Z&]{1,9}", code):
            out.append((code, r"(?<![\w&])%s(?![\w&])" % re.escape(code), 0))
    return out


BASE = _party_patterns()

UNITS = re.compile(r"\b(?:polling[\s-]+(?:units?|stations?|centres?|centers?|booths?)|PUs?|wards?|LGAs?|local government areas?|seats?|states?)\b", re.I)
# "12 polling units", "1 ward", "12 of 15 wards" count areas. "900 Ward B" does not: a number followed by one named area is the end of one row and the start of the next.
_ONE = r"(?:polling[\s-]+(?:unit|station|centre|center|booth)|PU|ward|LGA|local government area|seat|state)"
_MANY = r"(?:polling[\s-]+(?:units|stations|centres|centers|booths)|PUs|wards|LGAs|local government areas|seats|states)"
COUNTED = r"(?:\s+of\s+(?:the\s+)?(?:\d+\s+)?(?:%s|%s)\b|\s+%s\b|(?<=\b1)\s+%s\b(?!\s+[A-Z0-9][\w'/-]*\s*[,:;(-]))" % (_MANY, _ONE, _MANY, _ONE)
UNIT_COUNT = re.compile(r"(?i:\d%s)(?!\s*[:=]\s*\d)|(?i:%s)\s+(?:won|carried|secured)\b" % (COUNTED.replace("[A-Z0-9][", "(?-i:[A-Z0-9])["), UNITS.pattern))
TAIL = re.compile(r"(?i:%s)" % COUNTED.replace("[A-Z0-9][", "(?-i:[A-Z0-9])["))
ORDER = re.compile(r"\brespectively\b", re.I)
JOIN = re.compile(r"\s*(?:,\s*(?:and\b)?|and\b|&)\s*", re.I)
BREAK = re.compile(r"[!?]|\.(?!\d)|\n\s*\n")


def _ordered(q, ts):
    """Reserve parallel lists before adjacency matching. Never guess a partial pairing."""
    reserved, pairs = set(), {}
    for i, t in enumerate(ts):
        if t[2] != "party" or i in reserved:
            continue
        j = i + 1
        while j < len(ts) and ts[j][2] == "party" and JOIN.fullmatch(q[ts[j-1][1]:ts[j][0]]):
            j += 1
        if j-i < 2 or j == len(ts) or ts[j][2] != "num":
            continue
        k = j + 1
        while k < len(ts) and ts[k][2] == "num" and JOIN.fullmatch(q[ts[k-1][1]:ts[k][0]]):
            k += 1
        reserved.update(range(j,k))
        bridge = q[ts[j-1][1]:ts[j][0]]
        tail = q[ts[k-1][1]:]
        parties = [x[3] for x in ts[i:j]]
        if (len(set(parties)) == j-i == k-j
                and re.fullmatch(r"\s*,?\s*(?:respectively\s+)?(?:(?:have|had|each)\s+)?(?:got|polled|scored|received|won|secured|garnered|recorded|obtained|had|earned|bagged|with|were|tallied)?\s*[:=-]?\s*",bridge,re.I)
                and re.match(r"\s*(?:votes?|ballots?)?\s*,?\s*respectively\b",tail,re.I)
                and not re.match(r"\s*,?\s*respectively\s+" + UNITS.pattern,tail,re.I)
                and (not UNIT_COUNT.search(q) or re.match(r"\s*(?:votes?|ballots?)\b",tail,re.I))):
            pairs.update(zip(range(j,k),parties))
    return reserved, pairs


def tokens(quote, extra=()):
    """[(start, end, kind, value)] in order; kind is 'party', 'metric' or 'num'. Longer names win where two overlap."""
    q = re.sub(r"[\u200b-\u200f\u202a-\u202e\ufeff]", " ", quote or "")
    found = []
    for code, rx, fl in (_party_patterns(extra) if extra else BASE):
        found += [(m.start(), m.end(), "party", code) for m in re.finditer(rx, q, fl)]
    for name, rx in METRIC_WORDS:
        found += [(m.start(), m.end(), "metric", name) for m in re.finditer(r"\b(?:%s)" % rx, q, re.I)]
    found += [(m.start(), m.end(), "num", int(m.group(1).replace(",", ""))) for m in re.finditer(NUM, q)]
    found.sort(key=lambda t: (t[0], -(t[1] - t[0])))
    out, end = [], -1
    for t in found:
        if t[0] >= end:
            out.append(t); end = t[1]
    return q, out


def bind(quote, extra=()):
    """{'APC': {450}, 'valid': {900}, ...}: the numbers that stand next to each name. A number is given to one name only."""
    q, ts = tokens(quote, extra)
    out = {}
    if (UNITS.search(q) or ORDER.search(q)) and BREAK.search(q):
        for part in BREAK.split(q):
            for name, vals in bind(part, extra).items():
                out.setdefault(name,set()).update(vals)
        return out
    reserved, pairs = _ordered(q, ts)
    unit_context = UNIT_COUNT.search(q) or re.search(r"^\s*(?:polling[\s-]+(?:units?|stations?|booths?)|PUs?)\s*[:=-]\s*[A-Z]",q,re.I)
    names = [i for i, t in enumerate(ts) if t[2] != "num"]
    follow = sum(1 for i in names if i + 1 < len(ts) and ts[i + 1][2] == "num")
    ahead = sum(1 for i in names if i > 0 and ts[i - 1][2] == "num")
    dashed_after = sum(1 for i in names if i > 0 and ts[i - 1][2] == "num" and re.fullmatch(r"\s*%s\s*" % DASH, q[ts[i - 1][1]:ts[i][0]]))
    label_first_all = bool(names) and follow == len(names)
    for i, t in enumerate(ts):
        if t[2] != "num":
            continue
        if i in reserved:
            if i in pairs:
                out.setdefault(pairs[i],set()).add(t[3])
            continue
        prev = ts[i - 1] if i and ts[i - 1][2] != "num" else None
        nxt = ts[i + 1] if i + 1 < len(ts) and ts[i + 1][2] != "num" else None
        owner = None
        gap_n = q[t[1]:nxt[0]] if nxt else ""
        gap_p = q[prev[1]:t[0]] if prev else ""
        if nxt and re.fullmatch(r"\s*(?:votes?\s*)?(?:(?:were |was )?(?:for|to|went to|goes to|in favou?r of|were|as)\s+(?:the\s+)?|\(\s*)", gap_n, re.I):
            owner = nxt                                       # "450 votes for APC", "450 (APC)", "2,000 were valid"
        elif nxt and re.fullmatch(r"\s*%s\s*" % DASH, gap_n) and not re.search(DASH + r"\s*$", gap_p):
            owner = nxt                                       # "4,706 - Number of registered voters"
        elif nxt and nxt[2] == "metric" and re.fullmatch(r"\s*", gap_n) and not (prev and (re.search(DASH + r"\s*$", gap_p) or label_first_all)) and re.search(r"voters?|votes?|ballots?", q[nxt[0]:nxt[1]], re.I):
            owner = nxt                                       # "450 rejected votes", "2,831 accredited voters"
        elif prev and len(gap_p) <= 90 and not re.search(r"[!?]\s|\.\s+[A-Z]", gap_p):
            owner = prev
        elif nxt and not prev and ahead == len(names) and dashed_after:
            owner = nxt
        if owner and owner[2] == "party":
            after = q[t[1]:]
            if TAIL.match(q, t[1]):
                continue
            if unit_context and not (re.match(r"\s*(?:votes?|ballots?)\b",after,re.I)
                                     or re.search(r"\b(?:votes?|ballots?)\s*(?:of|:|=)?\s*$",gap_p,re.I)):
                continue
        if owner:
            out.setdefault(owner[3], set()).add(t[3])
    return out


def says(quote, key, value, extra=()):
    """True when the quote gives this value to this name. key: 'votes for APC' or a metric name."""
    name = key[len("votes for "):] if key.startswith("votes for ") else key
    return int(value) in bind(quote, extra or (() if name in P.NAMES or not key.startswith("votes for ") else (name,))).get(name, set())
