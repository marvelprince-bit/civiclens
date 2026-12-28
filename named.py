#!/usr/bin/env python3
"""Named in reports 0.1: people and institutions that published reports name in connection with election misconduct, with place, source and outcome.

    py named.py load WORKSPACE FILE.csv        add or update entries (a change is a new version; the old one stays visible)
    py named.py extract WORKSPACE [--limit N]  an AI provider reads saved documents and lists names it finds. Nothing is published from this step.
    py named.py candidates WORKSPACE           list what extract found, privately
    py named.py promote WORKSPACE ID --category C --outlet NAME --date YYYY-MM-DD [--outcome O] [--reviewed]
    py named.py show WORKSPACE

CSV columns: person, role, category, place, what_the_report_says, outlet, report_date, source_url, outcome, outcome_url, response, reviewed, as_of
  what_the_report_says: one or two sentences in your own words saying what the report says. Never a long quote. It is the report's statement, not CivicLens's.
  category: public_office_holder, candidate, election_official, party_official, security_agent, other.
  outcome: reported_only, investigated, charged, court_finding, cleared, retracted, disputed. Anything beyond reported_only needs outcome_url (the document that shows it).
  response: the named person's or institution's own response, or a link to it, when there is one.
  reviewed: yes once a person has checked the entry. See "what is shown" below.

What is shown publicly: entries about people acting in a public capacity (office holders, candidates, election officials, party officials) with the source and outcome beside them;
entries for any other category once a person has marked them reviewed, or a charge or court finding is documented. Everything else is kept privately and counted. Nothing is deleted.
Every entry says who reported it and when. Nothing here says a person did what a report says; it says the report exists, what it says, and what happened after.
A report that is retracted or cleared stays listed, with that outcome next to it. A named person can send a response, which is added beside the entry.
This is a legal risk in Nigeria (defamation and cybercrime law). Have a Nigerian media or digital-rights lawyer read the wording before it goes live.
"""
import argparse
import csv
import hashlib
import json
import os
import re
import sys

import human_queue as HQ
import investigator as inv
import providers as PV
import results as R
import triage as TR
import versioned as V

CATS = ("public_office_holder", "candidate", "election_official", "party_official", "security_agent", "other")
PUBLIC_CATS = ("public_office_holder", "candidate", "election_official", "party_official")
OUTCOMES = {"reported_only": "Reported; no outcome recorded", "investigated": "An investigation is reported", "charged": "A charge is documented", "court_finding": "A court finding is documented",
            "cleared": "A document reports the person was cleared", "retracted": "The report was retracted or corrected", "disputed": "The person or institution disputes the report"}
NEEDS_DOC = ("investigated", "charged", "court_finding", "cleared", "retracted")
KEYS = ("source_url", "person")
VALS = ("role", "category", "place", "what", "outlet", "report_date", "outcome", "outcome_url", "response", "reviewed", "as_of")

CSCHEMA = """CREATE TABLE IF NOT EXISTS named_candidates(id INTEGER PRIMARY KEY AUTOINCREMENT, sha256 TEXT, source_id TEXT, source_url TEXT, person TEXT, role TEXT, place TEXT, what TEXT,
  found_at TEXT, provider TEXT, status TEXT);
CREATE TABLE IF NOT EXISTS named_scanned(sha256 TEXT PRIMARY KEY, at TEXT, found INTEGER);"""


def parse_row(raw, default_election=None):
    g = lambda k: (raw.get(k) or "").strip()
    person, src = V.txt(g("person"), 120), V.link(g("source_url"))
    if not person or not src:
        raise ValueError("person and a source_url are both needed: no name is listed without the report it came from")
    cat = g("category").lower() or "other"
    out = g("outcome").lower() or "reported_only"
    if cat not in CATS:
        raise ValueError("category must be one of %s" % ", ".join(CATS))
    if out not in OUTCOMES:
        raise ValueError("outcome must be one of %s" % ", ".join(OUTCOMES))
    od = V.link(g("outcome_url"))
    if out in NEEDS_DOC and not od:
        raise ValueError("outcome %s needs an outcome_url" % out)
    what = V.txt(g("what_the_report_says"), 400)
    if not what:
        raise ValueError("say in your own words what the report says")
    return {"source_url": src, "person": person, "role": V.txt(g("role"), 120), "category": cat, "place": V.txt(g("place"), 160), "what": what, "outlet": V.txt(g("outlet"), 80),
            "report_date": V.txt(g("report_date"), 20), "outcome": out, "outcome_url": od, "response": V.txt(g("response"), 400), "reviewed": "yes" if g("reviewed").lower() == "yes" else "no",
            "as_of": V.txt(g("as_of"), 40), "document": g("document")}


def _desc(r, cur):
    return "%s named in a report by %s: outcome now \"%s\" (was \"%s\")." % (r["person"], r["outlet"] or "an outlet", OUTCOMES[r["outcome"]].lower(), OUTCOMES[cur["outcome"]].lower() if cur else "none")


SPEC = V.Spec("named", "named_reports", KEYS, VALS, (), V.schema_for("named_reports", KEYS, VALS), "named_reports.csv",
              "People named in published reports about election conduct, with the source, place and outcome.", "named_new", "named_changed", "named_loaded", "Named in reports", _desc)


def load(d, path, election=None, base=None, publish=True):
    return V.load(d, path, SPEC, parse_row, election, base, publish)


def read(d):
    return V.read(d, SPEC)


def shown(r):
    return r["category"] in PUBLIC_CATS or r["reviewed"] == "yes" or (r["outcome"] in ("charged", "court_finding") and bool(r["outcome_url"]))


def summary(d):
    rows = read(d)
    return {"entries": len(rows), "shown": sum(1 for r in rows if shown(r)), "held_for_review": sum(1 for r in rows if not shown(r)),
            "by_outcome": {k: sum(1 for r in rows if r["outcome"] == k) for k in OUTCOMES}}


# ---------------------------------------------------------------- finding names automatically (private)
SYSTEM = ("You read one saved document. List people or institutions the document itself names in connection with misconduct, irregularities or alleged offences in an election. "
          "Return only JSON. Copy each name exactly as written in the document. Do not add names from your own knowledge. Do not say anyone is guilty.")
SHAPE = ('Return {"people":[{"name":"exactly as written","role":"as written or empty","place":"as written or empty","what":"under 30 words, what the document says, in your own words"}]}. '
         'If the document names nobody in this way return {"people":[]}.')


def _norm(s):
    return re.sub(r"\s+", " ", re.sub(r"[^\w\s]", " ", s.lower())).strip()


def _names(text, doc, unclear=None):
    """Names the document itself prints. Anything else goes on `unclear` for a person: (words, reason)."""
    unclear = unclear if unclear is not None else []
    try:
        j = json.loads(text[text.index("{"): text.rindex("}") + 1])
    except ValueError:
        unclear.append(("A saved report", "The AI's answer about names in this report could not be read, so a person has to read the report."))
        return []
    body, out = _norm(doc), []
    for p in j.get("people") or []:
        if not isinstance(p, dict):
            continue
        n = V.txt(str(p.get("name") or ""), 120)
        if len(n.split()) < 2 or _norm(n) not in body:
            if n:
                unclear.append(("%s: %s" % (n, V.txt(str(p.get("what") or ""), 300)), "Only one name is given, so it could be anyone." if _norm(n) in body else
                                "This name is NOT printed in the report as the AI wrote it. It may be a misspelling or a mistake. Read the report."))
            continue
        out.append({"name": n, "role": V.txt(str(p.get("role") or ""), 120), "place": V.txt(str(p.get("place") or ""), 160), "what": V.txt(str(p.get("what") or ""), 300)})
    return out


def extract(d, limit=20, gateway=None):
    conf = inv.load_config(d)
    gw = gateway or PV.Gateway(d, conf.get("reader") or {}, lambda p: "", lambda t: None)
    db = R.open_results_db(d)
    db.executescript(CSCHEMA)
    st = {"documents_read": 0, "names_found": 0, "skipped_not_in_text": 0}
    try:
        rows = db.execute("SELECT v.source_id, v.sha256, v.ext, s.url FROM versions v LEFT JOIN sources s ON s.id=v.source_id").fetchall()
        for r in rows:
            if st["documents_read"] >= limit:
                break
            if db.execute("SELECT 1 FROM named_scanned WHERE sha256=?", (r["sha256"],)).fetchone():
                continue
            path = os.path.join(d, "archive", "objects", r["sha256"] + (r["ext"] or ""))
            if not os.path.exists(path):
                continue
            with open(path, "rb") as fh:
                data = fh.read()
            doc = TR.page_text(r["ext"] or "", data, path, 12000)
            if len(doc) < 200:
                db.execute("INSERT OR IGNORE INTO named_scanned VALUES(?,?,0)", (r["sha256"], inv.now()))
                continue
            db.commit()
            text, prov = gw.complete("Document:\n" + doc + "\n\n" + SHAPE, SYSTEM, max_tokens=1500)
            unclear = []
            names = _names(text, doc, unclear)
            for what, why in unclear:
                HQ.send(db, "named", what, why, sha256=r["sha256"], url=r["url"] or "")
            st["skipped_not_in_text"] += len(unclear)
            st["documents_read"] += 1
            for n in names:
                db.execute("INSERT INTO named_candidates(sha256,source_id,source_url,person,role,place,what,found_at,provider,status) VALUES(?,?,?,?,?,?,?,?,?,'pending')",
                           (r["sha256"], r["source_id"], r["url"] or "", n["name"], n["role"], n["place"], n["what"], inv.now(), prov))
            st["names_found"] += len(names)
            db.execute("INSERT OR REPLACE INTO named_scanned VALUES(?,?,?)", (r["sha256"], inv.now(), len(names)))
        db.commit()
    finally:
        db.close()
    return st


def candidates(d, status="pending"):
    db = R.open_results_db(d)
    db.executescript(CSCHEMA)
    try:
        return [dict(x) for x in db.execute("SELECT * FROM named_candidates WHERE status=? ORDER BY id", (status,)).fetchall()]
    finally:
        db.close()


def promote(d, cid, category, outlet="", date="", outcome="reported_only", outcome_url="", reviewed=False):
    db = R.open_results_db(d)
    db.executescript(CSCHEMA)
    try:
        c = db.execute("SELECT * FROM named_candidates WHERE id=?", (cid,)).fetchone()
        if not c:
            raise SystemExit("no such candidate")
        tmp = os.path.join(d, "named_promote.csv")
        with open(tmp, "w", newline="", encoding="utf-8") as fh:
            w = csv.writer(fh)
            w.writerow(["person", "role", "category", "place", "what_the_report_says", "outlet", "report_date", "source_url", "outcome", "outcome_url", "reviewed"])
            w.writerow([c["person"], c["role"], category, c["place"], c["what"], outlet, date, c["source_url"], outcome, outcome_url, "yes" if reviewed else "no"])
        res = load(d, tmp)
        os.remove(tmp)
        db.execute("UPDATE named_candidates SET status='promoted' WHERE id=?", (cid,))
        db.commit()
        return res
    finally:
        db.close()


def page(d, base, title, wrap, E, extra=""):
    rows = read(d)
    vis = [r for r in rows if shown(r)]
    held = len(rows) - len(vis)
    intro = ("<h1>Named in reports</h1><div class=box>This page lists people and institutions that published reports have named in connection with election conduct, where it happened, and what has happened since. "
             "Each entry says who reported it and when, and links to the report. <b>CivicLens does not say that anyone did what a report says.</b> It records that the report exists, what it says, "
             "the response of the person named if one has been sent, and any later document: an investigation, a charge, a court finding, a clearing, or a retraction. "
             "Entries about people acting in a public capacity are shown with their sources. Entries about anyone else are shown only after a person has checked them, or when a charge or court finding is documented. "
             "To send a response or a correction, use the contact on the About page. Responses and corrections are added beside the entry, and the old text stays visible in the entry's history.</div>")
    cards = "".join(
        "<div class=box><p><b>%s</b>%s%s</p><p>%s</p><p>Reported by %s%s. <a href=\"%s\">Report</a></p><p>Outcome on record: <b>%s</b>%s</p>%s%s</div>" % (
            E(r["person"]), (" · " + E(r["role"])) if r["role"] else "", (" · " + E(r["place"])) if r["place"] else "", E(r["what"]), E(r["outlet"] or "an outlet"),
            (" on " + E(r["report_date"])) if r["report_date"] else "", E(r["source_url"]), E(OUTCOMES[r["outcome"]]),
            (" (<a href=\"%s\">document</a>)" % E(r["outcome_url"])) if r["outcome_url"] else "", ("<p>Response: %s</p>" % E(r["response"])) if r["response"] else "",
            ("<p class=mono>Earlier versions of this entry: %d</p>" % len(r["earlier"])) if r["earlier"] else "") for r in vis)
    body = intro + (cards or "<p>No entries are shown yet.</p>") + ("<p>%d further entr%s kept privately until checked.</p>" % (held, "y is" if held == 1 else "ies are") if held else "") + ("<hr>" + extra.replace("<h1>", "<h2>").replace("</h1>", "</h2>") if extra else "")
    return {"named.html": wrap("Named in reports", "Who published reports name, where, and what followed.", body, "", base, "named.html", title)}


def main(argv=None):
    ap = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    sub = ap.add_subparsers(dest="cmd", required=True)
    a = sub.add_parser("load"); a.add_argument("dir"); a.add_argument("file")
    b = sub.add_parser("extract"); b.add_argument("dir"); b.add_argument("--limit", type=int, default=20)
    c = sub.add_parser("candidates"); c.add_argument("dir")
    p = sub.add_parser("promote"); p.add_argument("dir"); p.add_argument("id", type=int); p.add_argument("--category", required=True); p.add_argument("--outlet", default=""); p.add_argument("--date", default="")
    p.add_argument("--outcome", default="reported_only"); p.add_argument("--outcome-url", default=""); p.add_argument("--reviewed", action="store_true")
    s = sub.add_parser("show"); s.add_argument("dir")
    x = ap.parse_args(argv)
    if x.cmd == "load":
        print(json.dumps(load(x.dir, x.file), indent=1))
    elif x.cmd == "extract":
        print(json.dumps(extract(x.dir, x.limit), indent=1))
    elif x.cmd == "candidates":
        for r in candidates(x.dir):
            print("%d | %s | %s | %s | %s" % (r["id"], r["person"], r["role"], r["place"], r["source_url"]))
    elif x.cmd == "promote":
        print(json.dumps(promote(x.dir, x.id, x.category, x.outlet, x.date, x.outcome, x.outcome_url, x.reviewed), indent=1))
    else:
        print(json.dumps(summary(x.dir), indent=1))
    return 0


if __name__ == "__main__":
    sys.exit(main())
