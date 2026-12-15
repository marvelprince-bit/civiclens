"""Automatic privacy protection. No human approval step: every document is scanned on the way in.

Policy
  1. A document that looks like voter-level data (many personal identifiers, or a table whose header carries personal
     columns) is QUARANTINED: it is hashed so its existence is on record, but it is not published, not analysed, and the
     crawler does not keep its bytes at all. The quarantine itself is published (reason and counts, never values).
  2. In every other document, identifier-like strings (phone numbers, emails, 11-digit and 19-character ID numbers) are
     REDACTED from anything the system stores or publishes (excerpts).
  3. Aggregate figures (totals per state, LGA, ward, polling unit) are never touched.

These are pattern heuristics. They will miss free-text names and will sometimes quarantine a legitimate document; both
outcomes are logged. Not yet tested on real Nigerian voter files.
"""
import re

PATTERNS = [
    ("email", re.compile(r"[A-Za-z0-9._%+-]+@[A-Za-z0-9.-]+\.[A-Za-z]{2,}")),
    ("phone", re.compile(r"(?<!\d)(?:\+?234|0)[789][01]\d{8}(?!\d)")),
    ("vin", re.compile(r"(?<![A-Za-z0-9])(?=[0-9A-Z]*\d)(?=[0-9A-Z]*[A-Z])[0-9A-Z]{19}(?![A-Za-z0-9])")),
    ("nin", re.compile(r"(?<![\d,.])\d{11}(?![\d,])")),
]
COLUMN_TERMS = ["surname", "first name", "other names", "date of birth", "dob", "occupation", "gender", "address", "phone", "vin", "nin"]
ID_HITS_LIMIT = 10
MIN_LINES_FOR_TABLE = 25


def scan(text):
    """Return {'counts': {kind: n}, 'voter_level': bool, 'reason': str}. Values are never returned."""
    counts, taken = {}, []
    for kind, pat in PATTERNS:
        n = 0
        for m in pat.finditer(text):
            if any(a <= m.start() < b for a, b in taken):
                continue
            taken.append((m.start(), m.end()))
            n += 1
        counts[kind] = n
    ids = counts["phone"] + counts["vin"] + counts["nin"]
    lines = text.splitlines()
    header_lines = sum(1 for ln in lines if sum(1 for t in COLUMN_TERMS if t in ln.lower()) >= 3)
    reason = ""
    if ids >= ID_HITS_LIMIT:
        reason = "%d personal identifier-like strings" % ids
    elif header_lines and len(lines) >= MIN_LINES_FOR_TABLE:
        reason = "table header with personal columns"
    return {"counts": counts, "voter_level": bool(reason), "reason": reason}


def scan_bytes(data):
    return scan(data.decode("latin-1", "ignore"))


def redact(text):
    for kind, pat in PATTERNS:
        text = pat.sub("[redacted %s]" % kind, text)
    return text
