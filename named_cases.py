"""Named-person cases: the only way CivicLens publishes a name together with a reported allegation.

Two kinds, two different gates.
  record_fact  A public official or a company that a public record itself names in connection with an act (signed, approved, paid, awarded).
               Published after the approver signs off. The record's own words and fingerprint are stored.
  allegation   Someone else says something about a named person. CivicLens publishes that it was said, by whom, and never that it is true.
               Needs: identity established from a source, the allegation found word for word in a stored document, the person contacted, a reply
               (or the reply window passed), a status, and the sign-off of a configured approver.

Never accepted at all: a voter, a minor, a case with no source, or wording the agent guard refuses (fraud, guilty, and so on).
Everything is an event in a write-once table; a published case can be corrected or withdrawn, and the history stays.
Not legal advice: a Nigerian lawyer must set the rules for this before it is used for real cases.
"""
import argparse
import json
import os
import re
import sys
import time

import agents as A
from evidence_workflow import require
import investigate as IV

SCHEMA = """
CREATE TABLE IF NOT EXISTS nc_events(id INTEGER PRIMARY KEY AUTOINCREMENT, case_id TEXT, at TEXT, kind TEXT, actor TEXT, text TEXT, data TEXT);
"""
KINDS = ("record_fact", "allegation")
SUBJECTS = ("official", "company", "party_official", "private_person")
REFUSED = ("voter", "minor", "child")
STATUSES = ("reported", "supported by evidence", "officially confirmed", "disproved")
PUBLISHABLE = ("reported", "supported by evidence", "officially confirmed")
DEFAULTS = {"approvers": [], "reply_window_days": 3}


def now():
    return time.strftime("%Y-%m-%dT%H:%M:%SZ", time.gmtime())


def open_db(d):
    db = A.open_db(d)
    db.executescript(SCHEMA)
    db.executescript("CREATE TRIGGER IF NOT EXISTS nc_events_no_update BEFORE UPDATE ON nc_events BEGIN SELECT RAISE(ABORT,'nc_events is write-once'); END;"
                     "CREATE TRIGGER IF NOT EXISTS nc_events_no_delete BEFORE DELETE ON nc_events BEGIN SELECT RAISE(ABORT,'nc_events is write-once'); END;")
    return db


def cfg(d):
    out = dict(DEFAULTS)
    try:
        out.update(A.config(d).get("named_cases") or {})
    except Exception:
        pass
    return out


def norm(s):
    return re.sub(r"\s+", " ", (s or "").strip()).lower()


def ev(db, case, kind, actor, text="", data=None, at=None):
    db.execute("INSERT INTO nc_events(case_id,at,kind,actor,text,data) VALUES(?,?,?,?,?,?)", (case, at or now(), kind, actor, text, json.dumps(data or {}, sort_keys=True)))


def events(db, case):
    return [dict(r) for r in db.execute("SELECT * FROM nc_events WHERE case_id=? ORDER BY id", (case,))]


def case(db, cid):
    es = events(db, cid)
    if not es or es[0]["kind"] != "open":
        raise ValueError("no such case: %s" % cid)
    c = json.loads(es[0]["data"])
    c.update({"id": cid, "opened_at": es[0]["at"], "status": "reported", "contacted_at": None, "reply": None, "signed_off_by": None, "published": 0, "withdrawn": False, "history": []})
    for e in es[1:]:
        dd = json.loads(e["data"])
        if e["kind"] == "contact":
            c["contacted_at"] = e["at"]; c["contact_method"] = dd.get("method")
        elif e["kind"] == "reply":
            c["reply"] = e["text"]; c["reply_at"] = e["at"]; c["reply_by"] = dd.get("by")
        elif e["kind"] == "status":
            c["status"] = dd["status"]
        elif e["kind"] == "sign_off":
            c["signed_off_by"] = e["actor"]
        elif e["kind"] == "published":
            c["published"] += 1; c["history"].append({"at": e["at"], "text": e["text"]})
        elif e["kind"] == "withdrawn":
            c["withdrawn"] = True; c["withdrawn_reason"] = e["text"]; c["history"].append({"at": e["at"], "text": "Withdrawn: " + e["text"]})
    return c


def check_source(d, sha, quote):
    """The quote must be word for word in a stored document with that fingerprint."""
    if not sha:
        return False, "no source fingerprint given"
    p, ext = IV.object_path(d, sha, None, None)
    if not p:
        return False, "the source document is not in the archive"
    data = open(p, "rb").read()
    import hashlib
    if hashlib.sha256(data).hexdigest() != sha:
        return False, "the stored source does not match its fingerprint"
    if IV.norm_space(quote) not in IV.norm_space(IV.doc_text(ext, data, p)):
        return False, "the quoted words are not in the stored source"
    return True, "source and quote verified"


def open_case(db, d, spec, opened_by):
    """spec: kind, subject_type, name, role, identity_source_url, identity_quote, source_url, source_sha256, source_quote, summary, alleged_by (allegation only)."""
    need = ("kind", "subject_type", "name", "role", "identity_source_url", "identity_quote", "source_url", "source_sha256", "source_quote", "summary")
    miss = [k for k in need if not str(spec.get(k) or "").strip()]
    require(not miss, "missing: " + ", ".join(miss))
    require(spec["kind"] in KINDS, "kind must be one of %s" % ", ".join(KINDS))
    st = spec["subject_type"]
    require(st not in REFUSED and not spec.get("is_minor"), "voters and minors are never named")
    require(st in SUBJECTS, "subject_type must be one of %s" % ", ".join(SUBJECTS))
    require(not (st == "private_person" and spec["kind"] == "record_fact"), "a private person is only ever named in an allegation case that is signed off")
    require(norm(spec["name"]) in norm(spec["identity_quote"]), "the identity quote does not contain the person's name")
    require(spec["kind"] != "allegation" or str(spec.get("alleged_by") or "").strip(), "an allegation case must say who made the allegation")
    A.guard(spec["summary"])                                   # the same wording rules as every other public line
    require(len(spec["summary"]) >= 20, "the summary is too short to be read on its own")
    cid = "nc-" + time.strftime("%Y%m%d%H%M%S", time.gmtime()) + "-" + str(db.execute("SELECT COUNT(*) FROM nc_events WHERE kind='open'").fetchone()[0] + 1)
    keep = {k: spec.get(k) for k in need + ("alleged_by",)}
    ok, why = check_source(d, spec["source_sha256"], spec["source_quote"])
    keep["source_verified"] = ok
    keep["source_check"] = why
    ev(db, cid, "open", opened_by, spec["summary"], keep)
    ev(db, cid, "status", opened_by, "", {"status": "reported"})
    return cid


def contact(db, cid, method, note, by, at=None):
    c = case(db, cid)
    require(not c["withdrawn"], "the case is withdrawn")
    ev(db, cid, "contact", by, note, {"method": method}, at)


def reply(db, cid, text, by, at=None):
    require(str(text).strip(), "empty reply")
    ev(db, cid, "reply", by, text, {"by": by}, at)


def set_status(db, cid, status, by):
    require(status in STATUSES, "status must be one of %s" % ", ".join(STATUSES))
    ev(db, cid, "status", by, "", {"status": status})


def days_since(iso, today=None):
    t0 = time.mktime(time.strptime(iso[:19], "%Y-%m-%dT%H:%M:%S"))
    t1 = today if today is not None else time.mktime(time.gmtime())
    return (t1 - t0) / 86400.0


def line(c):
    who = "%s, %s" % (c["name"], c["role"])
    if c["kind"] == "record_fact":
        base = "Public record: %s names %s in connection with this: %s." % (c["source_url"], who, c["summary"].rstrip("."))
    else:
        base = "Reported allegation, not verified by CivicLens: %s says of %s: %s." % (c["alleged_by"], who, c["summary"].rstrip("."))
    base += " Status: %s." % c["status"]
    if c.get("reply"):
        base += " Reply from %s: %s." % (c["name"], c["reply"].strip().rstrip("."))
    elif c["kind"] == "allegation":
        base += " %s was contacted for a reply and had not replied when this was published." % c["name"]
    return base + " Only a court decides that anything is a crime. Source and fingerprint %s are kept on the case page; %s." % (c["source_sha256"][:12], A.NOT_CAUSE)


def sign_off(db, d, cid, approver, status=None, confirm_private=False, today=None):
    """Publishes the case if every gate passes; otherwise raises with the reason. Returns True if a public line was written."""
    conf = cfg(d)
    require(approver in (conf.get("approvers") or []), "%s is not an approver for named cases" % approver)
    c = case(db, cid)
    require(not c["withdrawn"], "the case is withdrawn")
    if status:
        set_status(db, cid, status, approver)
        c = case(db, cid)
    require(c["status"] in PUBLISHABLE, "a case with status '%s' is not published" % c["status"])
    require(c["source_verified"], "the source is not verified (%s)" % c.get("source_check"))
    if c["subject_type"] == "private_person":
        require(confirm_private, "naming a private person needs the approver's explicit confirmation")
    if c["kind"] == "allegation":
        require(c["contacted_at"], "the named person has not been contacted")
        waited = days_since(c["contacted_at"], today)
        require(c["reply"] or waited >= float(conf.get("reply_window_days", 3)), "the reply window is still open (%.1f of %s days)" % (waited, conf.get("reply_window_days", 3)))
    ev(db, cid, "sign_off", approver, "", {"confirm_private": bool(confirm_private)})
    c = case(db, cid)
    text = line(c)
    n = c["published"] + 1
    ok = A.publish(db, d, "named_case", "nc:%s:%d" % (cid, n), "named_case" if n == 1 else "named_case_update", text)
    if ok:
        ev(db, cid, "published", approver, text, {"version": n})
    return ok


def republish(db, d, cid, approver):
    """After a reply arrives or the status changes: a new public line on the same case, the earlier line stays in the history."""
    return sign_off(db, d, cid, approver)


def withdraw(db, d, cid, approver, reason):
    require(approver in (cfg(d).get("approvers") or []), "%s is not an approver for named cases" % approver)
    c = case(db, cid)
    ev(db, cid, "withdrawn", approver, reason, {})
    if c["published"]:
        A.publish(db, d, "named_case", "nc:%s:withdrawn" % cid, "finding_withdrawn", "Correction: the entry about %s, %s, is withdrawn: %s; %s." % (c["name"], c["role"], reason.rstrip("."), A.NOT_CAUSE))


def export(db, d):
    """Public file: published, not withdrawn, cases only. Contact details and the approver's private notes are not in it."""
    ids = [r[0] for r in db.execute("SELECT DISTINCT case_id FROM nc_events WHERE kind='open' ORDER BY id")]
    out = []
    for cid in ids:
        c = case(db, cid)
        if not c["published"]:
            continue
        out.append({"id": cid, "kind": c["kind"], "name": c["name"], "role": c["role"], "status": c["status"], "summary": c.get("summary"),
                    "alleged_by": c.get("alleged_by"), "source_url": c["source_url"], "source_sha256": c["source_sha256"], "source_quote": c["source_quote"][:600],
                    "identity_source_url": c["identity_source_url"], "contacted": bool(c["contacted_at"]), "contacted_on": (c["contacted_at"] or "")[:10], "reply": c.get("reply"),
                    "withdrawn": c["withdrawn"], "history": c["history"],
                    "notice": "A reported allegation is not a finding. Only a court decides that something is a crime."})
    os.makedirs(os.path.join(d, "public"), exist_ok=True)
    with open(os.path.join(d, "public", "named_cases.json"), "w", encoding="utf-8") as fh:
        json.dump({"generated": now(), "cases": out}, fh, indent=1, ensure_ascii=False)
    return len(out)


def main(argv=None):
    ap = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    ap.add_argument("data")
    s = ap.add_subparsers(dest="cmd", required=True)
    o = s.add_parser("open"); o.add_argument("spec_json"); o.add_argument("--by", required=True)
    c = s.add_parser("contact"); c.add_argument("case"); c.add_argument("--method", required=True); c.add_argument("--note", default=""); c.add_argument("--by", required=True)
    r = s.add_parser("reply"); r.add_argument("case"); r.add_argument("text"); r.add_argument("--by", required=True)
    g = s.add_parser("sign"); g.add_argument("case"); g.add_argument("--approver", required=True); g.add_argument("--status"); g.add_argument("--confirm-private", action="store_true")
    w = s.add_parser("withdraw"); w.add_argument("case"); w.add_argument("reason"); w.add_argument("--approver", required=True)
    s.add_parser("show").add_argument("case")
    s.add_parser("export")
    a = ap.parse_args(argv)
    db = open_db(a.data)
    try:
        if a.cmd == "open":
            print(open_case(db, a.data, json.load(open(a.spec_json, encoding="utf-8")), a.by))
        elif a.cmd == "contact":
            contact(db, a.case, a.method, a.note, a.by)
        elif a.cmd == "reply":
            reply(db, a.case, a.text, a.by)
        elif a.cmd == "sign":
            print("published" if sign_off(db, a.data, a.case, a.approver, a.status, a.confirm_private) else "not published (already published or halted)")
        elif a.cmd == "withdraw":
            withdraw(db, a.data, a.case, a.approver, a.reason)
        elif a.cmd == "show":
            print(json.dumps(case(db, a.case), indent=1, ensure_ascii=False))
        else:
            print(export(db, a.data), "published cases")
        db.commit()
    except Exception as e:
        db.rollback()
        print("refused:", e)
        return 1
    finally:
        db.close()
    return 0


if __name__ == "__main__":
    sys.exit(main())
