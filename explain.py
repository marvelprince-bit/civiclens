#!/usr/bin/env python3
"""Ordinary explanations for a difference between two numbers that should agree.

    py explain.py cells research/v16_cell_audit.json          classify every differing cell in a cell audit
    py explain.py pair 1661 2661                              classify one pair
    py explain.py pair "8, 442" 8442

For two figures that should be equal, this lists the plain, everyday reasons they might differ, using only the two figures and how they are written:
  formatting       explicitly identified possible grouping convention; malformed input remains unverified
  one digit        same length, exactly one digit differs (1,661 against 2,661); the place of the digit is given
  transposition    two neighbouring digits are swapped (4,356 against 4,365)
  digit added      one figure is the other with one extra digit
  small            the gap is at most 5 votes or 0.05 percent
  scale            one figure is about 10 or 100 or 1000 times the other
A match is a candidate explanation, not a conclusion: a typing slip in a spreadsheet explains why two spreadsheets disagree, and says nothing about the official record.
A difference with no candidate stays marked "no ordinary explanation found" and is kept. Nothing is dropped because it has a candidate.
"""
import argparse
import json
import re
import sys

PLACES = ["units", "tens", "hundreds", "thousands", "ten thousands", "hundred thousands", "millions", "ten millions"]


def _num(s):
    if type(s) is int:
        return s if 0 <= s < 10**30 else None
    if type(s) is not str or len(s)>48: return None
    t=s.strip()
    return int(t.replace(',', '')) if re.fullmatch(r"(?:[0-9]+|[0-9]{1,3}(?:,[0-9]{3})+)", t) else None

def _grouping_candidate(s):
    # Never use this as a validated value. Only a specific, plausible grouping convention.
    if type(s) is not str or len(s)>48: return None
    t=s.strip()
    if re.fullmatch(r"[0-9]{1,3}(?:, *[0-9]{3})+", t):
        return int(t.replace(',', '').replace(' ', ''))
    if re.fullmatch(r"[0-9]{1,3}(?:\.[0-9]{3})+", t):
        return int(t.replace('.', ''))
    return None

def classify(a, b):
    """Patterns only, never attribution. Strict counts; alternate grouping is hypothetical."""
    out=[]
    na,nb=_num(a),_num(b)
    if na is None or nb is None:
        ca=na if na is not None else _grouping_candidate(a)
        cb=nb if nb is not None else _grouping_candidate(b)
        if ca is None or cb is None: return []
        if ca==cb:
            return [{"kind":"formatting","detail":"Possible thousands-grouping convention; raw record remains unparsed pending primary evidence.","status":"hypothesis_only"}]
        # Compare only under explicit alternative-grouping assumption, never repair raw data.
        return [dict(x,status="conditional_grouping_hypothesis") for x in classify(ca,cb)]
    if na == nb:
        return [{"kind": "equal", "detail": "no difference"}]
    sa, sb = str(na), str(nb)
    if len(sa) == len(sb):
        pos = [i for i in range(len(sa)) if sa[i] != sb[i]]
        if len(pos) == 1:
            p = len(sa) - 1 - pos[0]
            out.append({"kind": "one digit", "detail": "only the %s digit differs (%s against %s)" % (PLACES[p] if p < len(PLACES) else "10^%d" % p, "{:,}".format(na), "{:,}".format(nb))})
        elif len(pos) == 2 and pos[1] == pos[0] + 1 and sa[pos[0]] == sb[pos[1]] and sa[pos[1]] == sb[pos[0]]:
            out.append({"kind": "transposition", "detail": "two neighbouring digits are swapped (%s against %s)" % ("{:,}".format(na), "{:,}".format(nb))})
    elif abs(len(sa) - len(sb)) == 1:
        lo, hi = (sa, sb) if len(sa) < len(sb) else (sb, sa)
        if any(hi[:i] + hi[i + 1:] == lo for i in range(len(hi))):
            out.append({"kind": "digit added", "detail": "%s is %s with one digit added" % ("{:,}".format(int(hi)), "{:,}".format(int(lo)))})
    gap = abs(na - nb)
    if gap <= 5 or gap * 2000 <= max(na, nb):
        out.append({"kind": "small", "detail": "gap of %d, at most 5 votes or 0.05 percent; magnitude is not a causal explanation" % gap, "status":"magnitude_only"})
    big, small = max(na, nb), min(na, nb)
    if small > 0:
        for f in (10, 100, 1000):
            if abs(big - small*f)*100 < 2*small*f:
                out.append({"kind": "scale", "detail": "one figure is about %d times the other" % f})
    return out


def classify_cells(path):
    d = json.load(open(path, encoding="utf-8-sig"))
    d = d.get("audit", d)
    res = []
    for c in d["cells"]:
        if c.get("status") == "equal":
            continue
        raw = c.get("state_raw")
        ex = classify(c.get("lga_sum"), raw)
        res.append({"id": c["id"], "status": c["status"], "lga_sum": c.get("lga_sum"), "other": raw, "delta": c.get("delta"), "explanations": ex})
    return res


def main(argv=None):
    ap = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    sub = ap.add_subparsers(dest="cmd", required=True)
    c = sub.add_parser("cells"); c.add_argument("file")
    p = sub.add_parser("pair"); p.add_argument("a"); p.add_argument("b")
    x = ap.parse_args(argv)
    if x.cmd == "pair":
        r = classify(x.a, x.b)
        print(json.dumps(r, indent=1) if r else "no ordinary explanation found")
        return 0
    rows = classify_cells(x.file)
    kept = sum(1 for r in rows if r["explanations"])
    for r in rows:
        print("%-16s %-9s %9s vs %-9s delta %-6s %s" % (r["id"], r["status"], r["lga_sum"], r["other"], r["delta"], "; ".join(e["kind"] for e in r["explanations"]) or "NO ORDINARY EXPLANATION FOUND"))
    print("\n%d differing cells; %d have a candidate ordinary explanation; %d do not (kept, not dropped)." % (len(rows), kept, len(rows) - kept))
    return 0


if __name__ == "__main__":
    sys.exit(main())
