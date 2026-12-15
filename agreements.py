#!/usr/bin/env python3
"""Cross-checks between records that should agree, with permanent observations and investigations that reopen.

    py agreements.py run WORKSPACE        run every cross-check, keep every result (agreements too), reopen or resolve investigations
    py agreements.py show WORKSPACE [--open]

What it keeps (nothing is ever deleted):
  observations    every result of every cross-check, including agreements and ordinary results, with the fingerprints of the records used and how many times it was seen
  investigations  one per cross-check and subject whose records disagree: its evidence fingerprint, the ordinary explanations looked for, what was found, and a history.
                  New or changed records change the fingerprint and the investigation is reopened automatically; if the records later agree it is marked resolved and stays on file.
Cross-checks now: X1 successive polling unit lists, unit counts per state; X2 each list against a published reference table; X3 unit numbers within a ward that skip a number (lists with codes);
X4 polling units known to the results store against the latest list, per state.
Ordinary explanations are searched for automatically: archived documents that mention the size of the difference near the words "polling unit". Finding such a document does not close the question, it is shown beside it.
A disagreement is a disagreement between two records. It says nothing about why, or who. Nothing here is a finding of wrongdoing.
"""
import argparse
import csv
import hashlib
import json
import os
import re
import sys

import investigator as inv
import results as R
import unitdir as U

SCHEMA = """CREATE TABLE IF NOT EXISTS x_observations(key TEXT PRIMARY KEY, check_id TEXT, subject TEXT, agrees INTEGER, detail TEXT, evidence TEXT, first_seen TEXT, last_seen TEXT, sightings INTEGER);
CREATE TABLE IF NOT EXISTS x_investigations(key TEXT PRIMARY KEY, check_id TEXT, subject TEXT, status TEXT, detail TEXT, evidence_fp TEXT, explanations TEXT, opened TEXT, last_checked TEXT);
CREATE TABLE IF NOT EXISTS x_history(key TEXT, at TEXT, what TEXT, evidence_fp TEXT, detail TEXT);"""
TEXTEXT = (".txt", ".html", ".htm", ".md", ".json", ".csv", ".xml")
TITLE = {"X1": "Polling unit counts differ between two lists", "X2": "A list differs from a published reference table", "X3": "A ward's unit numbers skip a number", "X4": "Units in the results store differ from the latest list"}


def open_db(d):
    db = R.open_results_db(d)
    db.executescript(SCHEMA)
    return db


def _fp(x):
    return hashlib.sha256(json.dumps(x, sort_keys=True).encode()).hexdigest()


def mentions(d, number, db, limit=400):
    """Archived text documents that contain the number near the words 'polling unit'. Looks only at what has been saved."""
    out = []
    if not db.execute("SELECT 1 FROM sqlite_master WHERE name='versions'").fetchone():
        return out
    pat = re.compile(r"(?<![\d,.])%s(?![\d,])" % re.escape("{:,}".format(number)) + "|" + r"(?<![\d,.])%d(?![\d,])" % number)
    for v in db.execute("SELECT sha256, ext FROM versions WHERE ext IN (%s) LIMIT ?" % ",".join("?" * len(TEXTEXT)), TEXTEXT + (limit,)).fetchall():
        p = os.path.join(d, "archive", "objects", v["sha256"] + v["ext"])
        try:
            t = open(p, encoding="utf-8", errors="replace").read(2000000)
        except OSError:
            continue
        for m in pat.finditer(t):
            near = t[max(0, m.start() - 120): m.end() + 120].lower()
            if "polling unit" in near or "polling-unit" in near:
                out.append({"document_sha256": v["sha256"], "near_text": re.sub(r"\s+", " ", t[max(0, m.start() - 80): m.end() + 80])})
                break
    return out[:5]


def _results(d, db):
    x = U.read(d)
    snaps = x["snaps"]
    res = []
    for a, b in zip(snaps, snaps[1:]):
        for st in sorted(set(a["states"]) | set(b["states"])):
            ca, cb = a["states"].get(st, 0), b["states"].get(st, 0)
            res.append(("X1", st, ca == cb, "%s: %d units in the older list, %d in the newer (difference %+d)" % (st, ca, cb, cb - ca), {"older": a["sha256"], "newer": b["sha256"], "older_count": ca, "newer_count": cb}, abs(cb - ca)))
    by = {}
    for r in x["ref"]:
        by.setdefault((r["label"], r["url"]), {})[r["state"]] = r["count"]
    for (lab, url), m in by.items():
        for s in snaps:
            for st, c in sorted(m.items()):
                cs = s["states"].get(st, 0)
                res.append(("X2", st, c == cs, "%s: %d in %s, %d in the list taken %s (difference %+d)" % (st, c, lab, cs, s["taken"] or "undated", cs - c), {"list": s["sha256"], "reference": lab, "reference_count": c, "list_count": cs}, abs(cs - c)))
    for s in snaps:
        if not s["has_codes"]:
            continue
        w = {}
        for r in db.execute("SELECT code FROM dir_rows WHERE snap=?", (s["sha256"],)):
            p = r[0].split("/")
            if len(p) == 4 and p[3].isdigit():
                w.setdefault("/".join(p[:3]), []).append(int(p[3]))
        for k, v in sorted(w.items()):
            miss = sorted(set(range(1, max(v) + 1)) - set(v))
            res.append(("X3", "%s %s" % (s["sha256"][:12], k), not miss, "ward %s: highest unit number %d, %d units, missing numbers %s" % (k, max(v), len(v), ", ".join(map(str, miss[:10])) or "none"),
                        {"list": s["sha256"], "ward_code": k, "highest": max(v), "units": len(v), "missing": miss[:20]}, len(miss)))
    if snaps and db.execute("SELECT 1 FROM sqlite_master WHERE name='pu_units'").fetchone():
        last = snaps[-1]
        have = {U._k(r[0]): r[1] for r in db.execute("SELECT state, COUNT(*) FROM pu_units GROUP BY state")}
        known = {U._k(k): k for k in last["states"]}
        for ks, n in sorted(have.items()):
            if ks in known:
                cs = last["states"][known[ks]]
                res.append(("X4", known[ks], n == cs, "%s: %d units in the results store, %d in the latest list (a store holding only some units is expected to be lower)" % (known[ks], n, cs), {"list": last["sha256"], "store_count": n, "list_count": cs}, abs(cs - n)))
    return res


def run(d, now=None):
    now = now or inv.now()
    db = open_db(d)
    st = {"observations": 0, "disagreements": 0, "opened": 0, "reopened": 0, "resolved": 0}
    try:
        for check, subject, agrees, detail, ev, size in _results(d, db):
            key = _fp([check, subject, ev.get("older") or ev.get("list") or "", ev.get("newer") or ""])[:32]
            fp = _fp(ev)
            if db.execute("UPDATE x_observations SET last_seen=?, sightings=sightings+1, agrees=?, detail=?, evidence=? WHERE key=?", (now, int(agrees), detail, json.dumps(ev), key)).rowcount == 0:
                db.execute("INSERT INTO x_observations VALUES(?,?,?,?,?,?,?,?,1)", (key, check, subject, int(agrees), detail, json.dumps(ev), now, now))
                st["observations"] += 1
            row = db.execute("SELECT * FROM x_investigations WHERE key=?", (key,)).fetchone()
            if agrees:
                if row and row["status"] != "resolved":
                    db.execute("UPDATE x_investigations SET status='resolved', last_checked=?, evidence_fp=?, detail=? WHERE key=?", (now, fp, detail, key))
                    db.execute("INSERT INTO x_history VALUES(?,?,?,?,?)", (key, now, "resolved: the records now agree", fp, detail))
                    st["resolved"] += 1
                continue
            st["disagreements"] += 1
            ex = {"documents_mentioning_the_difference": mentions(d, size, db) if size > 1 else [],
                  "ordinary_explanations_to_check": ["a list taken on a different date", "units created, merged or renamed by INEC", "a list that holds only some units", "different wording of names in the two sources"]}
            if not row:
                db.execute("INSERT INTO x_investigations VALUES(?,?,?,?,?,?,?,?,?)", (key, check, subject, "open", detail, fp, json.dumps(ex), now, now))
                db.execute("INSERT INTO x_history VALUES(?,?,?,?,?)", (key, now, "opened", fp, detail))
                st["opened"] += 1
            elif row["evidence_fp"] != fp or row["status"] == "resolved":
                db.execute("UPDATE x_investigations SET status='reopened', evidence_fp=?, detail=?, explanations=?, last_checked=? WHERE key=?", (fp, detail, json.dumps(ex), now, key))
                db.execute("INSERT INTO x_history VALUES(?,?,?,?,?)", (key, now, "reopened: the records changed", fp, detail))
                st["reopened"] += 1
            else:
                db.execute("UPDATE x_investigations SET last_checked=?, explanations=? WHERE key=?", (now, json.dumps(ex), key))
        db.commit()
        _csv(d, db)
    finally:
        db.close()
    return st


def _csv(d, db):
    p = os.path.join(d, "public", "results")
    os.makedirs(p, exist_ok=True)
    with open(os.path.join(p, "cross_check_counts.csv"), "w", newline="", encoding="utf-8") as fh:
        w = csv.writer(fh)
        w.writerow(["check", "what_it_compares", "results_kept", "agree", "disagree", "investigations_open_or_reopened", "resolved"])
        for k, t in TITLE.items():
            o = db.execute("SELECT COUNT(*), COALESCE(SUM(agrees),0) FROM x_observations WHERE check_id=?", (k,)).fetchone()
            i = db.execute("SELECT SUM(status IN ('open','reopened')), SUM(status='resolved') FROM x_investigations WHERE check_id=?", (k,)).fetchone()
            w.writerow([k, t, o[0], o[1], o[0] - o[1], i[0] or 0, i[1] or 0])


def read(d, only_open=False):
    if not os.path.exists(os.path.join(d, "ledger.sqlite")):
        return {"inv": [], "obs": 0, "agree": 0, "hist": []}
    db = open_db(d)
    try:
        q = "SELECT * FROM x_investigations" + (" WHERE status IN ('open','reopened')" if only_open else "") + " ORDER BY check_id, subject"
        o = db.execute("SELECT COUNT(*), COALESCE(SUM(agrees),0) FROM x_observations").fetchone()
        return {"inv": [dict(r) for r in db.execute(q)], "obs": o[0], "agree": o[1], "hist": [dict(r) for r in db.execute("SELECT * FROM x_history ORDER BY at")]}
    finally:
        db.close()


def page(d, base, title, wrap, E):
    x = read(d)
    intro = ("<h1>Cross-checks</h1><div class=box>Records that should agree are compared automatically, and <b>every result is kept, including agreements.</b> Where two records disagree, an investigation is opened. "
             "It reopens by itself when either record changes, and it stays on file when the records later agree. We list what the records show and the ordinary explanations we look for (a different date, units created or merged, a partial list, different wording). "
             "<b>A disagreement between two records is not a finding of wrongdoing</b>, and it says nothing about who or why. %s results kept so far, %s of them agree.</div>" % (E("{:,}".format(x["obs"])), E("{:,}".format(x["agree"]))))
    rows = ""
    for r in x["inv"]:
        ex = json.loads(r["explanations"] or "{}")
        docs = "; ".join("document %s" % q["document_sha256"][:12] for q in ex.get("documents_mentioning_the_difference", [])) or "none found in saved documents"
        rows += "<tr><td>%s</td><td>%s</td><td>%s</td><td>%s</td><td>%s</td></tr>" % (E(r["check_id"]), E(r["detail"]), E(r["status"]), E(docs), E(r["opened"][:10]))
    t = ("<h2>Investigations</h2><div class=sc><table><tr><th>Check</th><th>What the records show</th><th>Status</th><th>Saved documents that mention the size of the difference</th><th>Opened</th></tr>" + rows + "</table></div>") if rows else "<p>No disagreements on file.</p>"
    leg = "<div class=sc><table><tr><th>Check</th><th>What it compares</th></tr>" + "".join("<tr><td>%s</td><td>%s</td></tr>" % (k, E(v)) for k, v in TITLE.items()) + "</table></div>"
    return {"crosschecks.html": wrap("Cross-checks", "Records that should agree.", intro + leg + t, "", base, "crosschecks.html", title)}


def main(argv=None):
    ap = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    sub = ap.add_subparsers(dest="cmd", required=True)
    sub.add_parser("run").add_argument("dir")
    s = sub.add_parser("show"); s.add_argument("dir"); s.add_argument("--open", action="store_true")
    x = ap.parse_args(argv)
    if x.cmd == "run":
        print(json.dumps(run(x.dir), indent=1))
    else:
        r = read(x.dir, x.open)
        print("%d results kept, %d agree" % (r["obs"], r["agree"]))
        for i in r["inv"]:
            print("%s | %s | %s" % (i["check_id"], i["status"], i["detail"]))
    return 0


if __name__ == "__main__":
    sys.exit(main())
