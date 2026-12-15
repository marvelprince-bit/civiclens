#!/usr/bin/env python3
"""CivicLens rules 0.1: the text of the law and INEC's rules on forms, transmission, collation and petitions, copied from the official source, with a lawyer's confirmation.

    python legal.py load DIR FILE.csv         load provisions (see legal.starter.csv for the list of provisions to collect)
    python legal.py show DIR [--topic T]

CSV columns: topic, instrument, provision, text, source_url, source_name, as_of, confirmed_by, confirmed_on, note, document
  topic: accreditation, polling_unit_forms, transmission, collation, declaration, petitions, access_to_documents, other
  text: copied exactly from the official source. Leave it empty if it has not been copied yet; the row is then shown as 'to be read', with its link.
  confirmed_by, confirmed_on: the lawyer who checked that the text is exact, current and correctly cited, and the date.
CivicLens never writes or paraphrases the law. It shows what the source says and who confirmed it. Pages elsewhere on the site show a rule box only for text a lawyer has confirmed
(set "legal": {"show_unconfirmed_on_pages": true} to change that). Nothing here is legal advice.
"""
import argparse
import json
import re
import sys
from datetime import datetime

import versioned as V

TOPICS = {"accreditation": "Accreditation of voters", "polling_unit_forms": "Forms at the polling unit", "transmission": "Transmission of results", "collation": "Collation of results",
          "declaration": "Announcement and declaration", "petitions": "Election petitions and time limits", "access_to_documents": "Access to election documents", "other": "Other"}
KEYS = ("election", "instrument", "provision")
VALS = ("topic", "text", "source_url", "source_name", "as_of", "confirmed_by", "confirmed_on", "note")


def parse_row(raw, default_election=None):
    g = lambda k: (raw.get(k) or "").strip()
    topic = g("topic").lower()
    if topic not in TOPICS:
        raise ValueError("topic must be one of %s" % ", ".join(TOPICS))
    inst, prov = V.txt(g("instrument"), 120), V.txt(g("provision"), 60)
    if not inst or not prov:
        raise ValueError("instrument and provision are needed")
    url = V.link(g("source_url"))
    if not url:
        raise ValueError("source_url is needed (a link to the official text)")
    text = re.sub(r"[ \t]+", " ", g("text"))[:6000]
    by, on = V.txt(g("confirmed_by"), 80), g("confirmed_on")
    if by or on:
        if not (by and on):
            raise ValueError("confirmed_by and confirmed_on go together")
        if not text:
            raise ValueError("a lawyer cannot confirm text that has not been copied")
        try:
            datetime.strptime(on, "%Y-%m-%d")
        except ValueError:
            raise ValueError("confirmed_on must be YYYY-MM-DD")
    return {"election": "", "instrument": inst, "provision": prov, "topic": topic, "text": text, "source_url": url, "source_name": V.txt(g("source_name"), 80), "as_of": V.txt(g("as_of"), 40),
            "confirmed_by": by, "confirmed_on": on, "note": V.txt(g("note"), 200), "document": g("document")}


def _desc(r, cur):
    gone = " The lawyer's confirmation applied to the earlier text and has to be given again." if cur["confirmed_by"] and (r["text"] != cur["text"]) else ""
    return "The text held for %s %s changed.%s" % (r["instrument"], r["provision"], gone)


SPEC = V.Spec("rules", "legal_text", KEYS, VALS, (), V.schema_for("legal_text", KEYS, VALS), "rules.csv",
              "Text of the law and rules on forms, transmission, collation and petitions, copied from the official source, with who confirmed it. Not legal advice.",
              "legal_new", "legal_changed", "legal_loaded", "Rules text", _desc)


def load(d, path, base=None, publish=True):
    return V.load(d, path, SPEC, parse_row, None, base, publish)


def read(d, topic=None):
    rows = V.read(d, SPEC, "topic=?" if topic else "", (topic,) if topic else ())
    for r in rows:
        r["state"] = "confirmed" if (r["confirmed_by"] and r["text"]) else ("to be confirmed" if r["text"] else "to be read")
        if r["earlier"] and r["confirmed_by"]:
            prev = r["earlier"][-1]
            if prev["text"] != r["text"] and prev["confirmed_by"] == r["confirmed_by"] and prev["confirmed_on"] == r["confirmed_on"]:
                r["confirmed_by"], r["confirmed_on"], r["state"] = "", "", "to be confirmed"       # new text, old confirmation: does not carry over
    return rows


def rule_box(d, topic, conf=None):
    """Rows safe to show on other pages for a topic: confirmed text only, unless the operator chose otherwise."""
    import investigator as inv
    show_all = bool(((conf if conf is not None else inv.load_config(d)).get("legal") or {}).get("show_unconfirmed_on_pages"))
    return [r for r in read(d, topic) if r["text"] and (r["state"] == "confirmed" or show_all)]


def main(argv=None):
    ap = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    sub = ap.add_subparsers(dest="cmd", required=True)
    l = sub.add_parser("load"); l.add_argument("dir"); l.add_argument("file")
    s = sub.add_parser("show"); s.add_argument("dir"); s.add_argument("--topic")
    a = ap.parse_args(argv)
    if a.cmd == "load":
        print(json.dumps(load(a.dir, a.file), indent=1))
    else:
        for r in read(a.dir, a.topic):
            print("%s | %s %s | %s | %s" % (r["topic"], r["instrument"], r["provision"], r["state"], r["source_url"]))
    return 0


if __name__ == "__main__":
    sys.exit(main())
