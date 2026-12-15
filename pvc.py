"""Reads polling unit tables of PVC collection published by INEC (PDF) from the archive.

Each row: S/N, STATE, LGA, Registration Area, Polling Unit, code (NN-NN-NN-NNN), registered, collected, uncollected.
Only the code, the location text and the three counts are kept. The check is the same for every row: collected + uncollected = registered.

    python pvc.py scan DIR            # parse every archived PDF that looks like such a table, print a summary, change nothing
    python pvc.py ingest DIR          # store the rows, write public/pvc/<name>.csv, record events, republish
"""
import argparse
import csv
import hashlib
import io
import json
import os
import re
import sqlite3
import sys

import investigator as inv
import privacy

ROW = re.compile(r"^(?P<loc>.+?)\s*(?P<code>\d{2}-\d{2}-\d{2}-\d{3})\s+(?P<reg>\d[\d,]*)\s+(?P<col>\d[\d,]*)\s+(?P<unc>\d[\d,]*)(?:\s+(?P<pct>\d{1,3}(?:\.\d+)?)\s*%)?\s*$")
HEADER = re.compile(r"registered\s+voters.*collected|collected\s+pvcs?", re.I)
SCHEMA = """
CREATE TABLE IF NOT EXISTS pvc_rows(source_id TEXT, sha256 TEXT, state TEXT, code TEXT, location TEXT, registered INTEGER, collected INTEGER,
  uncollected INTEGER, status TEXT, PRIMARY KEY(sha256, code));
CREATE TABLE IF NOT EXISTS pvc_docs(sha256 TEXT PRIMARY KEY, source_id TEXT, url TEXT, title TEXT, csv TEXT, rows INTEGER, registered INTEGER, collected INTEGER,
  uncollected INTEGER, p_registered INTEGER, p_collected INTEGER, p_uncollected INTEGER, seen_at TEXT);
"""


def num(s):
    return int(s.replace(",", ""))


def parse(text):
    """Returns (rows, skipped_lines). A row that wraps onto two lines is joined if the first line has no code."""
    rows, skipped, pend = [], [], ""
    for raw in text.splitlines():
        line = re.sub(r"\s+", " ", raw).strip()
        if not line:
            continue
        m = ROW.search((pend + " " + line).strip() if pend else line)
        if m:
            loc = re.sub(r"^\d{1,5}(?:\s+|(?=[A-Z]{2,}))", "", m.group("loc")).strip()
            rows.append({"location": privacy.redact(loc)[:200], "code": m.group("code"), "registered": num(m.group("reg")),
                         "collected": num(m.group("col")), "uncollected": num(m.group("unc")),
                         "pct": float(m.group("pct")) if m.group("pct") else None})
            pend = ""
        elif re.match(r"^\d{1,5}\s*[A-Za-z]", line) and len(line) < 250:
            pend = line
        else:
            pend = ""
            skipped.append(line)
    return rows, skipped


TOTAL = re.compile(r"^\s*TOTAL\s+(\d[\d,]*)\s+(\d[\d,]*)\s+(\d[\d,]*)(?:\s+\d{1,3}(?:\.\d+)?\s*%)?\s*$", re.I)


def printed_total(text):
    """The document's own TOTAL line (registered, collected, uncollected), or None. If it appears more than once, the last one."""
    t = None
    for raw in text.splitlines():
        m = TOTAL.match(re.sub(r"\s+", " ", raw).strip())
        if m:
            t = (num(m.group(1)), num(m.group(2)), num(m.group(3)))
    return t


def reconcile(rows, printed):
    """Sum of the rows against the printed total. Returns a dict, or None if the document prints no total."""
    if not printed:
        return None
    got = (sum(r["registered"] for r in rows), sum(r["collected"] for r in rows), sum(r["uncollected"] for r in rows))
    return {"printed": printed, "rows_sum": got, "difference": tuple(g - p for g, p in zip(got, printed)), "matches": got == printed}


def status(r):
    """collected + uncollected = registered. If the document prints a percentage, it must match collected / registered to two decimals."""
    if r["collected"] + r["uncollected"] != r["registered"]:
        return "differs"
    p = r.get("pct")
    if p is not None and r["registered"] and abs(round(100.0 * r["collected"] / r["registered"], 2) - p) > 0.011:
        return "differs"
    return "ok"


def documents(d):
    db = sqlite3.connect(os.path.join(d, "ledger.sqlite"))
    db.row_factory = sqlite3.Row
    try:
        q = ("SELECT s.id, s.title, s.url, v.sha256, v.ext FROM sources s JOIN versions v ON v.source_id=s.id "
             "WHERE v.ext='.pdf' ORDER BY s.id, v.first_seen")
        return [dict(r) for r in db.execute(q)]
    finally:
        db.close()


def load(d, doc):
    p = os.path.join(d, "archive", "objects", doc["sha256"] + doc["ext"])
    return parse(inv.read_text(p) or "")


def scan(d, out=sys.stdout):
    found = 0
    for doc in documents(d):
        rows, skipped = load(d, doc)
        if len(rows) < 5:
            continue
        found += 1
        withnums = [l for l in skipped if re.search(r"\d{2}-\d{2}-\d{2}-\d{3}", l) or len(re.findall(r"\d+", l)) >= 3]
        bad = [r for r in rows if status(r) == "differs"]
        codes = [r["code"] for r in rows]
        print("%s\n  rows %d, not adding up %d, repeated codes %d, skipped lines %d (%d contain a code or 3+ numbers), registered %d, collected %d, uncollected %d" % (
            doc["url"], len(rows), len(bad), len(codes) - len(set(codes)), len(skipped), len(withnums), sum(r["registered"] for r in rows),
            sum(r["collected"] for r in rows), sum(r["uncollected"] for r in rows)), file=out)
        rec = reconcile(rows, printed_total(inv.read_text(os.path.join(d, "archive", "objects", doc["sha256"] + doc["ext"])) or ""))
        if rec:
            print("  printed total %s; sum of rows %s; %s" % (rec["printed"], rec["rows_sum"],
                  "MATCH" if rec["matches"] else "DIFFERS by (registered, collected, uncollected) %s" % (rec["difference"],)), file=out)
        for l in withnums[:6]:
            print("  skipped: " + l[:140], file=out)
        for r in bad[:3]:
            print("  e.g. %s reg %d col %d unc %d" % (r["code"], r["registered"], r["collected"], r["uncollected"]), file=out)
    print("%d documents parsed as polling unit tables" % found, file=out)
    return found


def csv_name(doc):
    name = re.sub(r"[^A-Za-z0-9_.-]+", "-", os.path.basename(doc["url"]))[:80].rsplit(".", 1)[0]
    return name + "-" + doc["sha256"][:8] + ".csv"


def _doc_row(db, d, doc, rows, csvname):
    p = printed_total(inv.read_text(os.path.join(d, "archive", "objects", doc["sha256"] + doc["ext"])) or "") or (None, None, None)
    seen = {}
    for r in rows:
        seen.setdefault(r["code"], r)
    v = list(seen.values())
    db.execute("INSERT OR REPLACE INTO pvc_docs VALUES(?,?,?,?,?,?,?,?,?,?,?,?,?)", (
        doc["sha256"], doc["id"], doc["url"], doc["title"], csvname, len(v), sum(r["registered"] for r in v), sum(r["collected"] for r in v),
        sum(r["uncollected"] for r in v), p[0], p[1], p[2], inv.now()))


def read_summary(d):
    """For the site: one entry per document with sums, printed totals and the rows that do not add up. Empty if nothing was ingested."""
    path = os.path.join(d, "ledger.sqlite")
    if not os.path.exists(path):
        return []
    db = sqlite3.connect(path)
    db.row_factory = sqlite3.Row
    try:
        docs = [dict(r) for r in db.execute("SELECT * FROM pvc_docs ORDER BY url")]
        for x in docs:
            x["flagged"] = [dict(r) for r in db.execute(
                "SELECT code, location, registered, collected, uncollected FROM pvc_rows WHERE sha256=? AND status='differs' ORDER BY code", (x["sha256"],))]
        return docs
    except sqlite3.OperationalError:
        return []
    finally:
        db.close()


def registered_changes(d):
    """Polling units whose registered count differs between INEC documents (other versions of the same file, or another document with the same unit code).
    Registers legitimately change over time. This only lists where the printed numbers differ."""
    path = os.path.join(d, "ledger.sqlite")
    if not os.path.exists(path):
        return []
    db = sqlite3.connect(path)
    db.row_factory = sqlite3.Row
    try:
        q = ("SELECT r.code, r.location, r.registered, x.url, x.seen_at, x.sha256 FROM pvc_rows r JOIN pvc_docs x ON x.sha256=r.sha256 ORDER BY r.code, x.seen_at, x.url")
        by = {}
        for r in db.execute(q):
            by.setdefault(r["code"], []).append(dict(r))
    except sqlite3.OperationalError:
        return []
    finally:
        db.close()
    out = []
    for code, obs in by.items():
        if len({o["sha256"] for o in obs}) > 1 and len({o["registered"] for o in obs}) > 1:
            out.append({"code": code, "location": obs[-1]["location"], "observations": obs, "change": obs[-1]["registered"] - obs[0]["registered"]})
    return sorted(out, key=lambda x: x["code"])


def ingest(d, publish=True):
    db = inv.open_db(d)
    db.executescript(SCHEMA)
    os.makedirs(os.path.join(d, "public", "pvc"), exist_ok=True)
    n_docs = n_rows = n_bad = 0
    for doc in documents(d):
        have_rows = db.execute("SELECT 1 FROM pvc_rows WHERE sha256=? LIMIT 1", (doc["sha256"],)).fetchone()
        have_doc = db.execute("SELECT 1 FROM pvc_docs WHERE sha256=? LIMIT 1", (doc["sha256"],)).fetchone()
        if have_rows and have_doc:
            continue
        rows, _ = load(d, doc)
        if len(rows) < 5:
            continue
        if have_rows:  # stored by an earlier version: only add the document summary, no new event
            _doc_row(db, d, doc, rows, csv_name(doc))
            continue
        seen = set()
        for r in rows:
            if r["code"] in seen:
                continue
            seen.add(r["code"])
            st = status(r)
            n_bad += st == "differs"
            db.execute("INSERT OR IGNORE INTO pvc_rows VALUES(?,?,?,?,?,?,?,?,?)", (doc["id"], doc["sha256"], r["location"].split(" ")[0].upper(), r["code"], r["location"],
                                                                                   r["registered"], r["collected"], r["uncollected"], st))
        n_docs += 1
        n_rows += len(seen)
        name = re.sub(r"[^A-Za-z0-9_.-]+", "-", os.path.basename(doc["url"]))[:80].rsplit(".", 1)[0]
        path = os.path.join(d, "public", "pvc", name + "-" + doc["sha256"][:8] + ".csv")
        buf = io.StringIO()
        w = csv.writer(buf, lineterminator="\n")
        w.writerow(["code", "location", "registered", "collected", "uncollected", "check", "source_url", "source_sha256"])
        for r in db.execute("SELECT * FROM pvc_rows WHERE sha256=? ORDER BY code", (doc["sha256"],)):
            w.writerow([r["code"], r["location"], r["registered"], r["collected"], r["uncollected"], r["status"], doc["url"], doc["sha256"]])
        data = buf.getvalue().encode("utf-8")
        with open(path, "wb") as fh:
            fh.write(data)
        db.execute("INSERT OR REPLACE INTO datasets(name,path,sha256,rows,updated,note) VALUES(?,?,?,?,?,?)",
                   ("pvc:" + name, "pvc/" + os.path.basename(path), hashlib.sha256(data).hexdigest(), len(seen), inv.now(),
                    "Rows read from an INEC PDF by fixed rules. Check the PDF."))
        rec = reconcile(rows, printed_total(inv.read_text(os.path.join(d, "archive", "objects", doc["sha256"] + doc["ext"])) or ""))
        bad = sum(1 for r in rows if status(r) == "differs")
        msg = "PVC table read from %s: %d polling units, %d rows whose figures do not add up as printed." % (doc["url"], len(seen), bad)
        if rec:
            msg += (" The sum of the rows equals the total printed in the document." if rec["matches"] else
                    " The sum of the rows differs from the total printed in the document by %s (registered, collected, uncollected)." % (rec["difference"],))
        inv.event(db, "results_updated", msg, author="system")
        _doc_row(db, d, doc, rows, csv_name(doc))
    db.commit()
    if publish and n_docs:
        inv.publish(db, d, "election", (inv.load_config(d) or {}).get("publisher", "operator"))
        db.commit()
    db.close()
    return {"documents": n_docs, "rows": n_rows, "not_adding_up": n_bad}


def main(argv=None):
    ap = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    sp = ap.add_subparsers(dest="cmd", required=True)
    for n in ("scan", "ingest"):
        sp.add_parser(n).add_argument("dir")
    a = ap.parse_args(argv)
    if a.cmd == "scan":
        scan(a.dir)
    else:
        print(json.dumps(ingest(a.dir)))
    return 0


if __name__ == "__main__":
    sys.exit(main())
