#!/usr/bin/env python3
"""CivicLens private suspicion log 0.1: the AI notes every reason to look twice at a form, privately, and people check the facts.

    python suspect.py list DIR [--status open] [--kind K]     the private log, highest score first
    python suspect.py clusters DIR                             look for rare handwriting styles that recur across polling units
    python suspect.py rates DIR                                how often people confirmed each kind of suspicion (so the AI's usefulness is known)

What this is. While reading a form the AI records anything unusual: overwriting, strike-through, correction fluid, a missing signature or stamp, figures in words that differ
from the digits, more than one hand or ink in the figure boxes, anything else it finds odd, and the style of the handwriting (pen, slant, how it forms certain digits).
Across forms, a handwriting style that is rare yet recurs on several polling units is logged as a cluster. Every one of these is a suspicion, not a finding.
Nothing here is ever published. The log lives in the private ledger; the public pages do not show it, count it, or name it unless you switch on counts-only
("suspicions": {"public_counts": true}). A person opens the form and records what they see: seen, not seen, or unclear, with a note. One person who sees it confirms it (set confirmations_required to 2 to ask for two). Only objective items that people confirm feed the public Discrepancy log, through the usual evidence levels. A bundle for a court includes the private leads
about its units, labelled as leads.

Limits, plainly. Handwriting description by a machine is coarse and many people write alike, so a cluster is a reason to look at the forms side by side and nothing more. It is
not forensic handwriting comparison and must never be presented as such. If it ever matters in a case, a qualified forensic document examiner has to look at the originals.
The check records show how many suspicions people dismissed, so the false alarm rate is known and no suspicion is treated as stronger than the record supports.
"""
import argparse
import hashlib
import json
import math
import sys
from collections import defaultdict

import investigator as inv
import privacy
import results as R

SCHEMA = """
CREATE TABLE IF NOT EXISTS suspicions(id TEXT PRIMARY KEY, election TEXT, pu_code TEXT, form_sha256 TEXT, kind TEXT, score REAL, detail TEXT, created_at TEXT);
CREATE TABLE IF NOT EXISTS suspicion_checks(id INTEGER PRIMARY KEY AUTOINCREMENT, suspicion_id TEXT, checker TEXT, verdict TEXT, note TEXT, checked_at TEXT);
"""
KINDS = {"overwriting": 3, "strikethrough": 3, "correction_fluid": 3, "signature_missing": 2, "stamp_missing": 1, "words_digits_mismatch": 4, "other_handwritten_note": 1, "page_cut_off": 1,
         "figures_hands_differ": 2, "ai_concern": 1, "many_illegible": 1, "words_differ_from_digits": 4, "handwriting_cluster": 2}
TEXT = {"overwriting": "overwriting", "strikethrough": "strike-through", "correction_fluid": "correction fluid", "signature_missing": "a signature box that looks empty", "stamp_missing": "no stamp where one is printed",
        "words_digits_mismatch": "figures in words that differ from the digits (AI observation)", "other_handwritten_note": "an extra handwritten note", "page_cut_off": "a page that is cut off",
        "figures_hands_differ": "more than one hand or ink in the figure boxes", "ai_concern": "something else the AI found unusual", "many_illegible": "several boxes the AI could not read",
        "words_differ_from_digits": "a figure written in words whose value differs from the digits", "handwriting_cluster": "a rare handwriting style that recurs on several polling units"}


def open_db(d):
    import reader
    db = reader.open_db(d)
    db.executescript(SCHEMA)
    return db


def sid(*parts):
    return hashlib.sha256("|".join(str(p) for p in parts).encode()).hexdigest()[:12]


def _add(db, election, code, sha, kind, detail, key=""):
    i = sid(election, kind, code, key or json.dumps(detail, sort_keys=True))
    if db.execute("SELECT 1 FROM suspicions WHERE id=?", (i,)).fetchone():
        return False
    db.execute("INSERT INTO suspicions VALUES(?,?,?,?,?,?,?,?)", (i, election, code, sha, kind, KINDS[kind], json.dumps(detail, sort_keys=True, ensure_ascii=False), inv.now()))
    return True


def scan_unit(db, election, code, sha, reads):
    """Log every suspicion from all passes (a union, so nothing one pass noticed is lost). Safe to run again."""
    db.executescript(SCHEMA)
    n = 0
    seen = set()
    for r in reads:
        for o in r["observations"]:
            if o["type"] in KINDS and (o["type"], o["where"]) not in seen:
                seen.add((o["type"], o["where"]))
                n += _add(db, election, code, sha, o["type"], {"where": o["where"], "ai_note": privacy.redact(o["note"])[:200]}, o["type"] + "|" + o["where"])
        for c in r.get("concerns", []):
            n += _add(db, election, code, sha, "ai_concern", {"what": c["what"], "where": c["where"]}, c["what"][:80])
        for k, w in r["words"].items():
            v = r["figures"].get(k) if k in r["figures"] else r["parties"].get(k)
            if w.get("value") is not None and v is not None and w["value"] != v:
                n += _add(db, election, code, sha, "words_differ_from_digits", {"field": k, "in_words": w["text"], "words_value": w["value"], "digits": v}, k)
        if (r.get("hand", {}).get("distinct_hands_in_figures") or 0) >= 2:
            n += _add(db, election, code, sha, "figures_hands_differ", {"hands": r["hand"]["distinct_hands_in_figures"]}, "hands")
        if len(r["illegible"]) >= 3:
            n += _add(db, election, code, sha, "many_illegible", {"fields": r["illegible"][:10]}, "illegible")
    return n


def signature(h):
    if not h or not (h.get("pen_colour") and h.get("slant") and h.get("style")) or len(h.get("digit_notes") or []) < 2:
        return None
    return "|".join([h["pen_colour"], h.get("pen_type") or "?", h["slant"], h["style"], ",".join(h["digit_notes"])])


def scan_clusters(d):
    """A style that is rare overall (at most cluster_rarity_percent of read forms) yet used on at least cluster_min_units different polling units. Needs enough forms to judge rarity."""
    conf = (inv.load_config(d).get("suspicions") or {})
    min_forms, min_units, rarity = int(conf.get("cluster_min_forms", 200)), int(conf.get("cluster_min_units", 3)), float(conf.get("cluster_rarity_percent", 1.0))
    db = open_db(d)
    made = 0
    try:
        for el in [r[0] for r in db.execute("SELECT DISTINCT election FROM form_reads").fetchall()]:
            by = defaultdict(list)
            total = 0
            for r in db.execute("SELECT pu_code, form_sha256, json FROM form_reads WHERE election=? AND ok=1 AND pass_no=0", (el,)).fetchall():
                sg = signature(json.loads(r["json"]).get("hand"))
                total += 1
                if sg:
                    by[sg].append((r["pu_code"], r["form_sha256"]))
            if total < min_forms:
                continue
            for sg, members in by.items():
                units = sorted({m[0] for m in members})
                if len(units) >= min_units and 100.0 * len(units) / total <= rarity:
                    detail = {"style": sg, "units": units[:60], "unit_count": len(units), "forms_read": total, "share_of_forms_percent": round(100.0 * len(units) / total, 3),
                              "note": "A rare style that recurs. Open the forms side by side. Many people write alike, so this proves nothing alone."}
                    made += _add(db, el, units[0], members[0][1], "handwriting_cluster", detail, sg)
        db.commit()
    finally:
        db.close()
    return made


# ------------------------------------------------------------------ people check the facts
VERDICTS = ("seen", "not_seen", "unclear")


def check(d, sid_, checker, verdict, note=""):
    checker = " ".join((checker or "").split())[:40]
    if not checker:
        raise ValueError("a name is needed so the check can be traced")
    if verdict not in VERDICTS:
        raise ValueError("verdict must be seen, not_seen or unclear")
    db = open_db(d)
    try:
        if not db.execute("SELECT 1 FROM suspicions WHERE id=?", (sid_,)).fetchone():
            raise ValueError("no such suspicion")
        db.execute("INSERT INTO suspicion_checks(suspicion_id,checker,verdict,note,checked_at) VALUES(?,?,?,?,?)", (sid_, checker, verdict, privacy.redact(note or "")[:300], inv.now()))
        db.commit()
        return status(db, sid_, threshold(d))
    finally:
        db.close()


def threshold(d):
    """How many different people must see a suspicion to confirm it. Default 1; set "suspicions": {"confirmations_required": 2} to ask for two."""
    try:
        return max(1, int((inv.load_config(d).get("suspicions") or {}).get("confirmations_required", 1)))
    except Exception:
        return 1


def status(db, sid_, need=1):
    last = {}
    for r in db.execute("SELECT checker, verdict FROM suspicion_checks WHERE suspicion_id=? ORDER BY id", (sid_,)).fetchall():
        last[r["checker"]] = r["verdict"]
    seen, no = sum(1 for v in last.values() if v == "seen"), sum(1 for v in last.values() if v == "not_seen")
    if seen and no:
        return "disputed"
    if seen >= need:
        return "confirmed"
    if seen:
        return "seen_by_one"
    if no >= need:
        return "dismissed"
    if no:
        return "not_seen_by_one"
    return "unchecked" if not last else "unclear"


def read(d, st=None, kind=None, limit=None):
    import os
    if not os.path.exists(os.path.join(d, "ledger.sqlite")):
        return []
    db = open_db(d)
    try:
        out = []
        need = threshold(d)
        for r in db.execute("SELECT * FROM suspicions ORDER BY score DESC, created_at, id").fetchall():
            if kind and r["kind"] != kind:
                continue
            s = status(db, r["id"], need)
            if st == "open" and s not in ("unchecked", "unclear", "seen_by_one", "not_seen_by_one", "disputed"):
                continue
            if st and st != "open" and s != st:
                continue
            x = dict(r)
            x["detail"], x["status"] = json.loads(r["detail"]), s
            x["checks"] = [dict(c) for c in db.execute("SELECT checker, verdict, note, checked_at FROM suspicion_checks WHERE suspicion_id=? ORDER BY id", (r["id"],)).fetchall()]
            out.append(x)
            if limit and len(out) >= limit:
                break
        return out
    finally:
        db.close()


def rates(d):
    """Per kind: how many were logged, how many people confirmed or dismissed. Tells you how much to trust each kind of AI suspicion."""
    out = defaultdict(lambda: {"logged": 0, "confirmed": 0, "dismissed": 0, "unchecked_or_open": 0})
    for x in read(d):
        o = out[x["kind"]]
        o["logged"] += 1
        if x["status"] == "confirmed":
            o["confirmed"] += 1
        elif x["status"] == "dismissed":
            o["dismissed"] += 1
        else:
            o["unchecked_or_open"] += 1
    return dict(out)


def counts(d):
    c = defaultdict(int)
    for x in read(d):
        c[x["status"]] += 1
    return dict(c)


OBJECTIVE = ("overwriting", "strikethrough", "correction_fluid", "signature_missing", "stamp_missing", "words_differ_from_digits", "words_digits_mismatch", "page_cut_off")


def numbers(d):
    """Numbers only, safe to publish: totals, by status, and by objective kind with forms affected. No names, no free text, no form codes."""
    rows = read(d)
    by_kind = {}
    for k in OBJECTIVE:
        r = [x for x in rows if x["kind"] == k]
        if r:
            by_kind[k] = {"flags": len(r), "forms": len({x["pu_code"] for x in r}), "confirmed": sum(1 for x in r if x["status"] == "confirmed"), "dismissed": sum(1 for x in r if x["status"] == "dismissed")}
    return {"flags_total": len(rows), "forms_with_a_flag": len({x["pu_code"] for x in rows}), "by_status": counts(d), "by_kind": by_kind}


def public_rows(d):
    """Per-form flags that are safe to publish without a person's approval: objective kinds only, kind label, status, place and the INEC form link.
    No AI free text, no notes, no names, no handwriting descriptions. Off unless suspicions.public_flags is true. Dismissed flags are left out of the list but stay in the numbers."""
    import os
    if not (inv.load_config(d).get("suspicions") or {}).get("public_flags"):
        return []
    import results as R
    db = R.open_results_db(d)
    try:
        rows = []
        for x in read(d):
            if x["kind"] not in OBJECTIVE or x["status"] == "dismissed":
                continue
            u = db.execute("SELECT state,lga,ward,name FROM pu_units WHERE pu_code=? LIMIT 1", (x["pu_code"],)).fetchone()
            f = db.execute("SELECT form_url FROM pu_results WHERE pu_code=? ORDER BY version DESC LIMIT 1", (x["pu_code"],)).fetchone()
            rows.append({"pu_code": x["pu_code"], "state": u["state"] if u else "", "lga": u["lga"] if u else "", "ward": u["ward"] if u else "", "flag": TEXT[x["kind"]],
                         "status": x["status"], "people_who_checked": len({c["checker"] for c in x["checks"]}), "form_url": (f["form_url"] if f else "") or ""})
        return rows
    finally:
        db.close()


def describe(x):
    dt = x["detail"]
    base = TEXT[x["kind"]]
    if x["kind"] in ("overwriting", "strikethrough", "correction_fluid", "signature_missing", "stamp_missing", "other_handwritten_note", "page_cut_off", "words_digits_mismatch"):
        return "%s%s" % (base, (" at " + dt["where"]) if dt.get("where") else "")
    if x["kind"] == "words_differ_from_digits":
        return "%s: %s written as '%s' (%s), digits say %s" % (base, dt["field"], dt["in_words"], dt["words_value"], dt["digits"])
    if x["kind"] == "ai_concern":
        return "%s: %s" % (base, dt["what"])
    if x["kind"] == "handwriting_cluster":
        return "%s: %d units, %.3f%% of forms read. Units: %s" % (base, dt["unit_count"], dt["share_of_forms_percent"], ", ".join(dt["units"][:12]))
    return base


def main(argv=None):
    ap = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    sub = ap.add_subparsers(dest="cmd", required=True)
    l = sub.add_parser("list"); l.add_argument("dir"); l.add_argument("--status"); l.add_argument("--kind"); l.add_argument("--limit", type=int, default=50)
    c = sub.add_parser("clusters"); c.add_argument("dir")
    r = sub.add_parser("rates"); r.add_argument("dir")
    a = ap.parse_args(argv)
    if a.cmd == "list":
        for x in read(a.dir, a.status, a.kind, a.limit):
            print("%s | score %.0f | %s | %s | %s" % (x["id"], x["score"], x["pu_code"], describe(x), x["status"]))
    elif a.cmd == "clusters":
        print("clusters logged:", scan_clusters(a.dir))
    else:
        print(json.dumps(rates(a.dir), indent=1))
    return 0


if __name__ == "__main__":
    sys.exit(main())
