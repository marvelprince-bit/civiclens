#!/usr/bin/env python3
"""Add-up checks: does a form agree with its own totals, and do the parts agree with the level above.

    py addup.py table FILE.json                         a table: {"rows": [...], "cols": [...], "total": "TOTAL", "values": {row: {col: n or null}}}
    py addup.py csv FILE.csv [--total TOTAL]            the same from a CSV (first column = row label; blank or ? = unreadable)
    py addup.py parent FILE.json                        parts against a declared total: {"parent": {col: n}, "parts": {name: {col: n}}}

Readers write what they can read. A digit they cannot read is written as ? and the rest of the number is kept ("31?,468" means some number from 310,468 to 319,468).
A cell that cannot be read at all is ? (or blank): it is at least 0 and has no upper limit. Unreadable is never zero.
Every column is checked with those ranges:
  "adds up"                      every figure fully read, and the parts equal the total
  "does not add up"              the parts cannot equal the total for ANY value of the unreadable digits (the smallest possible gap is reported)
  "undetermined"                 the readable figures are consistent with adding up, but the unreadable digits leave it open
So a conclusion is only drawn where the readable part already forces it. A column that does not add up is an arithmetic fact about the figures as read; it says nothing about cause.
This check is what showed that the 2023 state APC figures add up to 8,805,655 while the declared national APC total is 8,794,726.
"""
import argparse
import csv
import io
import json
import sys

import explain


def parse(v):
    """Returns (low, high) for a cell; high is None when the cell is wholly unreadable. Exact cells give (n, n)."""
    if v is None:
        return (0, None)
    if isinstance(v, bool):
        raise ValueError("not a count: %r" % (v,))
    if isinstance(v, int):
        if v < 0:
            raise ValueError("negative count")
        return (v, v)
    t = str(v).strip().replace(",", "").replace(" ", "")
    if t in ("", "?", "-", "null", "None"):
        return (0, None)
    if not all(c.isdigit() or c == "?" for c in t) or len(t) > 13:
        raise ValueError("not a count: %r (digits, commas and ? only)" % (v,))
    return (int(t.replace("?", "0")), int(t.replace("?", "9")))


def normal(v):
    """The stored form of a cell: an int if fully read, a digit pattern like "31?468" if partly read, None if not read."""
    lo, hi = parse(v)
    if hi is None:
        return None
    if lo == hi:
        return lo
    return str(v).strip().replace(",", "").replace(" ", "")


def _num(v):
    lo, hi = parse(v)
    return lo if lo == hi else None


def _fmt(v):
    return "{:,}".format(v) if isinstance(v, int) else ("?" if v is None else str(v))


def _column(parts, total):
    pr = [(name, parse(v)) for name, v in parts]
    tlo, thi = parse(total)
    lo = sum(r[0] for _, r in pr)
    hi = None if any(r[1] is None for _, r in pr) else sum(r[1] for _, r in pr)
    partial = [name for name, (a, b) in pr if a != b]
    base = {"parts_low": lo, "parts_high": hi, "total_low": tlo, "total_high": thi, "unread_parts": partial, "total_exact": tlo == thi}
    if not partial and tlo == thi:
        if lo == tlo:
            return dict(base, status="adds up", sum=lo, total=tlo, gap=0)
        return dict(base, status="does not add up", sum=lo, total=tlo, gap=lo - tlo, proven_despite_unreadable=False,
                    ordinary_explanations=explain.classify(lo, tlo))
    if thi is not None and lo > thi:
        return dict(base, status="does not add up", gap_at_least=lo - thi, direction="parts exceed the total", proven_despite_unreadable=True)
    if hi is not None and hi < tlo:
        return dict(base, status="does not add up", gap_at_least=tlo - hi, direction="parts fall short of the total", proven_despite_unreadable=True)
    return dict(base, status="undetermined")


def check_table(t):
    rows, cols, tot = t["rows"], t["cols"], t["total"]
    if tot not in rows:
        raise ValueError("the total row %r is not among the rows" % tot)
    vals = t["values"]
    out = []
    for c in cols:
        parts = [(r, vals.get(r, {}).get(c)) for r in rows if r != tot]
        res = _column(parts, vals.get(tot, {}).get(c))
        res["column"] = c
        out.append(res)
    return out


def check_parent(p):
    cols = list(p["parent"])
    out = []
    for c in cols:
        parts = [(name, v.get(c)) for name, v in p["parts"].items()]
        res = _column(parts, p["parent"][c])
        res["column"] = c
        out.append(res)
    return out


def table_from_csv(text, total="TOTAL"):
    r = list(csv.reader(io.StringIO(text)))
    r = [x for x in r if any(c.strip() for c in x)]
    cols = [c.strip() for c in r[0][1:]]
    rows, values = [], {}
    for line in r[1:]:
        lab = line[0].strip()
        rows.append(lab)
        values[lab] = {c: (line[i + 1] if i + 1 < len(line) else "") for i, c in enumerate(cols)}
    return {"rows": rows, "cols": cols, "total": total, "values": values}


def summary(results):
    c = {"adds up": 0, "does not add up": 0, "undetermined": 0}
    for x in results:
        c[x["status"]] += 1
    return c


def _print(results):
    for x in results:
        c = x["column"]
        if x["status"] == "adds up":
            print("%-10s adds up (%s)" % (c, _fmt(x["total"])))
        elif x["status"] == "does not add up" and not x["proven_despite_unreadable"]:
            ex = "; ".join(e["kind"] for e in x["ordinary_explanations"]) or "no ordinary explanation found"
            print("%-10s DOES NOT ADD UP: parts %s, total %s, gap %+d (%s)" % (c, _fmt(x["sum"]), _fmt(x["total"]), x["gap"], ex))
        elif x["status"] == "does not add up":
            print("%-10s DOES NOT ADD UP whatever the unreadable digits are: %s by at least %s" % (c, x["direction"], _fmt(x["gap_at_least"])))
        else:
            print("%-10s undetermined: parts between %s and %s, total between %s and %s; unread: %s" % (
                c, _fmt(x["parts_low"]), _fmt(x["parts_high"]) if x["parts_high"] is not None else "no limit", _fmt(x["total_low"]),
                _fmt(x["total_high"]) if x["total_high"] is not None else "no limit", ", ".join(x["unread_parts"]) or "the total"))
    print(summary(results))


def main(argv=None):
    ap = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    sub = ap.add_subparsers(dest="cmd", required=True)
    a = sub.add_parser("table"); a.add_argument("file")
    b = sub.add_parser("csv"); b.add_argument("file"); b.add_argument("--total", default="TOTAL")
    c = sub.add_parser("parent"); c.add_argument("file")
    x = ap.parse_args(argv)
    if x.cmd == "table":
        res = check_table(json.load(open(x.file, encoding="utf-8-sig")))
    elif x.cmd == "csv":
        res = check_table(table_from_csv(open(x.file, encoding="utf-8-sig").read(), x.total))
    else:
        res = check_parent(json.load(open(x.file, encoding="utf-8-sig")))
    _print(res)
    return 0


if __name__ == "__main__":
    sys.exit(main())
