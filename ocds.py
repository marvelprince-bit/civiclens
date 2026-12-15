#!/usr/bin/env python3
"""Procurement records (OCDS): public contract data kept as it was published, and checked only against itself.

    py ocds.py load WORKSPACE FILE_OR_FOLDER.json [...]    import release or record packages you saved
    py ocds.py scan WORKSPACE                              import any saved .json document in the archive that is OCDS (the crawler keeps those)
    py ocds.py check WORKSPACE                             run the checks, keep every flag permanently
    py ocds.py show WORKSPACE [--code P4]

Sources: Nigeria's federal open contracting portal (NOCOPO, Bureau of Public Procurement) and many state portals publish OCDS JSON; the Open Contracting Partnership's data registry lists them
(data.open-contracting.org, publications for Nigeria). Check each source's licence before republishing. This tool reads only what those publishers released. It never logs in anywhere.

What is kept: every release exactly as imported, write-once, with its fingerprint. A later release for the same contracting process is a new version; nothing is overwritten.
What is checked, using only the record itself and its earlier versions (settings under "procurement" in sources.json, all optional):
  P1  the contract value differs from the award value for the same award
  P2  the contract value rose between published versions by at least increase_percent (default 25), with both numbers
  P3  the tender records a single tenderer
  P4  recorded payments add up to more than the contract value
  P5  dates are out of order (contract signed before the award, or award before the tender closed)
  P6  another contracting process has the same buyer, supplier, title and value
  P7  the value is at least outlier_times (default 10) the median of at least 8 processes in the same buyer and category (a lead only; large projects exist)
  P8  a contract signed more than no_payment_days (default 180) ago has no payment record published (says nothing about whether payment was made)
"buyers": ["Independent National Electoral Commission"] limits the checks to buyers whose name contains one of those words; everything is still imported and kept.
These are properties of published records. Each has ordinary explanations (variations, currency, data entry, staged payments). A flag does not say anyone did anything wrong, and the page says so.
Company and agency names are shown as the record gives them. Nothing links any named person or company to anything outside the record. Have a Nigerian lawyer read the page wording.
"""
import argparse
import hashlib
import json
import os
import re
import statistics
import sys
from collections import defaultdict

import investigator as inv
import results as R

SCHEMA = """CREATE TABLE IF NOT EXISTS ocds_releases(sha256 TEXT PRIMARY KEY, ocid TEXT, release_id TEXT, date TEXT, imported_at TEXT, json TEXT, source TEXT);
CREATE TABLE IF NOT EXISTS ocds_scanned(sha256 TEXT PRIMARY KEY, at TEXT, found INTEGER);
CREATE TABLE IF NOT EXISTS fin_flags(key TEXT PRIMARY KEY, ocid TEXT, code TEXT, buyer TEXT, supplier TEXT, amount REAL, currency TEXT, detail TEXT, first_seen TEXT, last_seen TEXT, still_raised INTEGER);"""
TEXT = {"P1": "Contract value differs from the award value", "P2": "Contract value rose between published versions", "P3": "Only one tenderer is recorded", "P4": "Recorded payments exceed the contract value",
        "P5": "Dates are out of order", "P6": "Another process has the same buyer, supplier, title and value", "P7": "Value is far above others in the same buyer and category (a lead only)",
        "P8": "No payment record is published for a contract signed some time ago"}
DEFAULTS = {"increase_percent": 25, "outlier_times": 10, "no_payment_days": 180, "buyers": []}


def open_db(d):
    db = R.open_results_db(d)
    db.executescript(SCHEMA)
    return db


def conf(d):
    return dict(DEFAULTS, **(inv.load_config(d).get("procurement") or {}))


def _releases(doc):
    out = []
    if not isinstance(doc, dict):
        return out
    for r in doc.get("releases") or []:
        if isinstance(r, dict) and r.get("ocid"):
            out.append(r)
    for rec in doc.get("records") or []:
        if not isinstance(rec, dict):
            continue
        rel = [x for x in (rec.get("releases") or []) if isinstance(x, dict) and x.get("ocid")]
        out += rel or ([rec["compiledRelease"]] if isinstance(rec.get("compiledRelease"), dict) and rec["compiledRelease"].get("ocid") else [])
    return out


def import_doc(db, doc, source=""):
    n = 0
    for r in _releases(doc):
        blob = json.dumps(r, sort_keys=True, ensure_ascii=False)
        sha = hashlib.sha256(blob.encode()).hexdigest()
        if db.execute("SELECT 1 FROM ocds_releases WHERE sha256=?", (sha,)).fetchone():
            continue
        db.execute("INSERT INTO ocds_releases VALUES(?,?,?,?,?,?,?)", (sha, str(r["ocid"])[:80], str(r.get("id") or "")[:80], str(r.get("date") or "")[:30], inv.now(), blob, source[:200]))
        n += 1
    return n


def load(d, paths):
    db = open_db(d)
    total = files = 0
    try:
        todo = []
        for p in paths:
            if os.path.isdir(p):
                todo += [os.path.join(p, f) for f in sorted(os.listdir(p)) if f.lower().endswith(".json")]
            else:
                todo.append(p)
        for p in todo:
            try:
                doc = json.load(open(p, encoding="utf-8-sig"))
            except (OSError, ValueError):
                continue
            files += 1
            total += import_doc(db, doc, os.path.basename(p))
        db.commit()
    finally:
        db.close()
    return {"files": files, "new_releases": total}


def scan(d):
    db = open_db(d)
    st = {"documents_checked": 0, "ocds_documents": 0, "new_releases": 0}
    try:
        if not db.execute("SELECT 1 FROM sqlite_master WHERE name='versions'").fetchone():
            return st
        for v in db.execute("SELECT sha256, ext FROM versions WHERE ext='.json'").fetchall():
            if db.execute("SELECT 1 FROM ocds_scanned WHERE sha256=?", (v["sha256"],)).fetchone():
                continue
            st["documents_checked"] += 1
            n = 0
            try:
                doc = json.load(open(os.path.join(d, "archive", "objects", v["sha256"] + ".json"), encoding="utf-8-sig"))
                n = import_doc(db, doc, "archive:" + v["sha256"][:12])
            except (OSError, ValueError):
                pass
            st["ocds_documents"] += 1 if n else 0
            st["new_releases"] += n
            db.execute("INSERT OR REPLACE INTO ocds_scanned VALUES(?,?,?)", (v["sha256"], inv.now(), n))
        db.commit()
    finally:
        db.close()
    return st


# ------------------------------------------------------------------ checks
def _amt(v):
    try:
        return float((v or {}).get("amount")), str((v or {}).get("currency") or "")
    except (TypeError, ValueError):
        return None, ""


def _day(s):
    m = re.match(r"(\d{4})-(\d{2})-(\d{2})", str(s or ""))
    return m.group(0) if m else None


def _age_days(a, b):
    import datetime
    try:
        return (datetime.date.fromisoformat(a) - datetime.date.fromisoformat(b)).days
    except ValueError:
        return 0


def _norm(s):
    return re.sub(r"\s+", " ", re.sub(r"[^\w\s]", " ", str(s or "").lower())).strip()


def _merge(rels):
    """Fold a process's releases (oldest first) into one view; later values replace earlier ones, awards and contracts merge by id."""
    out = {}
    for r in rels:
        for k, v in r.items():
            if k in ("awards", "contracts") and isinstance(v, list):
                cur = {x.get("id"): x for x in out.get(k, [])}
                for x in v:
                    if isinstance(x, dict):
                        cur[x.get("id")] = dict(cur.get(x.get("id"), {}), **x)
                out[k] = list(cur.values())
            elif isinstance(v, dict) and isinstance(out.get(k), dict):
                out[k] = dict(out[k], **v)
            else:
                out[k] = v
    return out


def _processes(db):
    by = defaultdict(list)
    for r in db.execute("SELECT * FROM ocds_releases ORDER BY date, imported_at").fetchall():
        by[r["ocid"]].append(json.loads(r["json"]))
    return by


def evaluate(d, today=None):
    c = conf(d)
    today = _day(today or inv.now())
    db = open_db(d)
    try:
        by = _processes(db)
    finally:
        db.close()
    views = {o: (_merge(rs), rs) for o, rs in by.items()}
    want = [w.lower() for w in c["buyers"]]
    flags = []

    def add(o, code, view, detail, supplier="", amount=None, cur=""):
        flags.append({"ocid": o, "code": code, "buyer": ((view.get("buyer") or {}).get("name") or "")[:120], "supplier": supplier[:120], "amount": amount, "currency": cur, "detail": detail[:400]})
    groups = defaultdict(list)
    dup = defaultdict(list)
    for o, (v, rs) in views.items():
        buyer = ((v.get("buyer") or {}).get("name") or "")
        if want and not any(w in buyer.lower() for w in want):
            continue
        tender = v.get("tender") or {}
        awards = {a.get("id"): a for a in v.get("awards") or [] if isinstance(a, dict)}
        for k in v.get("contracts") or []:
            if not isinstance(k, dict):
                continue
            val, cur = _amt(k.get("value"))
            aw = awards.get(k.get("awardID")) or {}
            sup = ", ".join(str(s.get("name")) for s in aw.get("suppliers") or [] if isinstance(s, dict) and s.get("name"))
            aval, acur = _amt(aw.get("value"))
            if val is not None and aval is not None and cur == acur and abs(val - aval) > 0.005:
                add(o, "P1", v, "contract value %s %s, award value %s %s" % (val, cur, aval, acur), sup, val, cur)
            # P2: across published versions of this contract
            series = []
            for r in rs:
                for kk in r.get("contracts") or []:
                    if isinstance(kk, dict) and kk.get("id") == k.get("id"):
                        a2, c2 = _amt(kk.get("value"))
                        if a2 is not None:
                            series.append((a2, c2))
            if series and series[0][0] > 0 and series[-1][1] == series[0][1] and max(s[0] for s in series) >= series[0][0] * (1 + float(c["increase_percent"]) / 100.0):
                add(o, "P2", v, "published values over time: %s; first %s, highest %s (+%.1f%%)" % (", ".join(str(s[0]) for s in series[:8]), series[0][0], max(s[0] for s in series),
                                                                                     100.0 * (max(s[0] for s in series) / series[0][0] - 1)), sup, val, cur)
            tx = [_amt(t.get("value")) for t in ((k.get("implementation") or {}).get("transactions") or []) if isinstance(t, dict)]
            paid = sum(a for a, cc in tx if a is not None and cc == cur)
            if val and paid > val + 0.005:
                add(o, "P4", v, "recorded payments total %s %s, contract value %s %s" % (paid, cur, val, cur), sup, val, cur)
            d_sign, d_award, d_tend = _day(k.get("dateSigned")), _day(aw.get("date")), _day((tender.get("tenderPeriod") or {}).get("endDate"))
            if d_sign and d_award and d_sign < d_award:
                add(o, "P5", v, "contract signed %s, award dated %s" % (d_sign, d_award), sup, val, cur)
            elif d_award and d_tend and d_award < d_tend:
                add(o, "P5", v, "award dated %s, tender closed %s" % (d_award, d_tend), sup, val, cur)
            if d_sign and not tx and today and _age_days(today, d_sign) > int(c["no_payment_days"]):
                add(o, "P8", v, "contract signed %s; no payment record is published" % d_sign, sup, val, cur)
            if val is not None:
                dup[(_norm(buyer), _norm(sup), _norm(k.get("title") or tender.get("title")), val, cur)].append((o, v, sup, cur))
                groups[(_norm(buyer), _norm(tender.get("mainProcurementCategory")))].append((val, cur, o, v, sup))
        n = tender.get("numberOfTenderers")
        if isinstance(n, int) and not isinstance(n, bool) and n == 1:
            add(o, "P3", v, "numberOfTenderers is 1")
    for key, items in dup.items():
        if key[2] and len({i[0] for i in items}) > 1:
            for o, v, sup, cur in items:
                add(o, "P6", v, "same buyer, supplier, title and value as %d other process(es)" % (len({i[0] for i in items}) - 1), sup, key[3], cur)
    for key, items in groups.items():
        for cur in {i[1] for i in items}:
            vals = [i[0] for i in items if i[1] == cur and i[0] > 0]
            if len(vals) >= 8:
                med = statistics.median(vals)
                for val, cc, o, v, sup in items:
                    if cc == cur and med > 0 and val >= med * float(c["outlier_times"]):
                        add(o, "P7", v, "value %s %s is %.1f times the median %s of %d processes in this buyer and category" % (val, cur, val / med, med, len(vals)), sup, val, cur)
    return flags


def check(d, today=None):
    flags = evaluate(d, today)
    now = inv.now()
    db = open_db(d)
    new = 0
    try:
        keys = set()
        for f in flags:
            k = hashlib.sha256(("%s|%s|%s|%s" % (f["ocid"], f["code"], f["supplier"], f["detail"])).encode()).hexdigest()
            keys.add(k)
            if db.execute("UPDATE fin_flags SET last_seen=?, still_raised=1 WHERE key=?", (now, k)).rowcount == 0:
                new += 1
                db.execute("INSERT INTO fin_flags VALUES(?,?,?,?,?,?,?,?,?,?,1)", (k, f["ocid"], f["code"], f["buyer"], f["supplier"], f["amount"], f["currency"], f["detail"], now, now))
        for r in db.execute("SELECT key FROM fin_flags WHERE still_raised=1").fetchall():
            if r["key"] not in keys:
                db.execute("UPDATE fin_flags SET still_raised=0 WHERE key=?", (r["key"],))
        n_proc = db.execute("SELECT COUNT(DISTINCT ocid) FROM ocds_releases").fetchone()[0]
        db.commit()
        counts = {}
        for r in db.execute("SELECT code, COUNT(*) n, SUM(still_raised) s FROM fin_flags GROUP BY code ORDER BY code").fetchall():
            counts[r["code"]] = {"kept": r["n"], "raised_now": r["s"] or 0}
    finally:
        db.close()
    import csv
    p = os.path.join(d, "public", "results")
    os.makedirs(p, exist_ok=True)
    with open(os.path.join(p, "procurement_counts.csv"), "w", newline="", encoding="utf-8") as fh:
        w = csv.writer(fh)
        w.writerow(["check", "what_it_means", "kept", "raised_in_latest_run"])
        for k, v in counts.items():
            w.writerow([k, TEXT[k], v["kept"], v["raised_now"]])
    return {"processes": n_proc, "flags_now": len(flags), "new": new, "by_code": counts}


def read(d, code=None):
    if not os.path.exists(os.path.join(d, "ledger.sqlite")):
        return []
    db = open_db(d)
    try:
        q = "SELECT * FROM fin_flags" + (" WHERE code=?" if code else "") + " ORDER BY code, ocid"
        return [dict(r) for r in db.execute(q, (code,) if code else ()).fetchall()]
    finally:
        db.close()


def page(d, base, title, wrap, E):
    rows = read(d)
    n = 0
    if os.path.exists(os.path.join(d, "ledger.sqlite")):
        db = open_db(d)
        n = db.execute("SELECT COUNT(DISTINCT ocid) FROM ocds_releases").fetchone()[0]
        db.close()
    intro = ("<h1>Public contracts: what the records show</h1><div class=box>This page checks published procurement records against themselves and against their own earlier versions. "
             "Each line says what the record shows and gives the numbers. <b>None of these lines says that anyone did anything wrong.</b> Values change for ordinary reasons (approved variations, currency, staged payments, "
             "data entry), and a missing payment record only means none was published. Names are given as the record gives them. Every release imported is kept unchanged with its fingerprint, "
             "and every flag stays on this page, even after a later release changes the record. <b>%s contracting processes have been imported.</b> A process not imported has not been examined.</div>" % E("{:,}".format(n)))
    legend = "<div class=sc><table><tr><th>Check</th><th>What it means</th></tr>" + "".join("<tr><td>%s</td><td>%s</td></tr>" % (k, E(v)) for k, v in TEXT.items()) + "</table></div>"
    body = "".join("<tr><td>%s</td><td class=mono>%s</td><td>%s</td><td>%s</td><td>%s</td><td>%s</td></tr>" % (
        E(r["code"]), E(r["ocid"]), E(r["buyer"]), E(r["supplier"]), E(r["detail"]), "raised now" if r["still_raised"] else "no longer raised (kept)") for r in rows)
    tbl = ("<h2>Flags</h2><div class=sc><table><tr><th>Check</th><th>Contracting process</th><th>Buyer</th><th>Supplier</th><th>What the record shows</th><th>Status</th></tr>" + body + "</table></div>") if rows else "<p>No flags yet.</p>"
    return {"procurement.html": wrap("Public contracts", "What published procurement records show.", intro + legend + tbl, "", base, "procurement.html", title)}


def main(argv=None):
    ap = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    sub = ap.add_subparsers(dest="cmd", required=True)
    a = sub.add_parser("load"); a.add_argument("dir"); a.add_argument("paths", nargs="+")
    sub.add_parser("scan").add_argument("dir")
    sub.add_parser("check").add_argument("dir")
    s = sub.add_parser("show"); s.add_argument("dir"); s.add_argument("--code")
    x = ap.parse_args(argv)
    if x.cmd == "load":
        print(json.dumps(load(x.dir, x.paths), indent=1))
    elif x.cmd == "scan":
        print(json.dumps(scan(x.dir), indent=1))
    elif x.cmd == "check":
        print(json.dumps(check(x.dir), indent=1))
    else:
        for r in read(x.dir, x.code):
            print("%s | %s | %s | %s" % (r["code"], r["ocid"], r["buyer"], r["detail"]))
    return 0


if __name__ == "__main__":
    sys.exit(main())
