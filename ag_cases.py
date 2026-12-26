"""Agent `cases`: what a tribunal clerk or a party's legal desk did by hand, done automatically, so that a person only has to read, sign and file.

For every capture behind a published finding (a failed check, two witness photos that differ, a photo that differs from INEC's form, a collated total that cannot be
reconciled), and not kept out as a reused photo, it builds the tribunal pack (tribunal.py: court pack, witness statement draft, document list, certified copies needed,
timing record) under DIR/cases/<election>/<state>/, once. Every day it rebuilds the list of certified true copies to request for each election, with the request letter draft.
DIR/cases/INDEX.csv lists every pack, the published findings it supports, and the steps only a person can take.
Everything here is private: packs carry witness details only where the witness consented, and originals only with --include-files.
"""
import csv
import json
import os
import shutil

import agents as A
import investigator as inv

KSCHEMA = """
CREATE TABLE IF NOT EXISTS agent_cases(submission_id INTEGER PRIMARY KEY, at TEXT, path TEXT, reasons TEXT);
CREATE TRIGGER IF NOT EXISTS agent_cases_no_update BEFORE UPDATE ON agent_cases BEGIN SELECT RAISE(ABORT,'agent_cases is write-once'); END;
"""
PEOPLE = ("the witness reads the statement draft, corrects it and swears it before a commissioner for oaths; a person who managed the system signs the certificate for "
          "electronic evidence (Evidence Act s.84); someone applies to INEC for the certified true copies listed; counsel files within the petition deadline")


def _safe(s):
    return "".join(ch if ch.isalnum() or ch in "-_" else "_" for ch in str(s or "unknown"))[:60]


def reasons_by_submission(db):
    why = {}
    for r in db.execute("SELECT submission_id, checks FROM ai_form_reads_latest WHERE published=1"):
        for c in json.loads(r[1] or "[]"):
            if c["status"] == "fails":
                why.setdefault(r[0], set()).add("check fails: " + c["check"])
    for k, kind in db.execute("SELECT key, kind FROM agent_published WHERE key LIKE 'ww:%' OR key LIKE 'wi:%' OR key LIKE 'wu:%' OR key LIKE 'col:%' OR key LIKE 'cs:%'"):
        p = k.split(":")
        if p[0] == "ww":
            for s in p[1:3]:
                why.setdefault(int(s), set()).add("two witness photos differ")
        elif p[0] == "wi":
            why.setdefault(int(p[1]), set()).add("photo differs from INEC's form")
        elif p[0] == "cs":
            if p[1] == "pair":
                for s_ in p[2:4]:
                    why.setdefault(int(s_), set()).add("two photos of a collation sheet differ")
            else:
                why.setdefault(int(p[2]), set()).add({"units": "collation sheet cannot be reconciled with the unit forms", "inec": "collation sheet differs from INEC's total",
                                                      "child": "collation sheet cannot be reconciled with the sheets below it"}.get(p[1], "collation sheet finding"))
        elif p[0] == "wu":
            why.setdefault(int(p[1]), set()).add("posted form differs from the form INEC uploaded")
        else:
            try:
                sids = json.loads(db.execute("SELECT submissions FROM collation_findings WHERE key=?", (k,)).fetchone()[0])
            except Exception:
                sids = []
            for s in sids:
                why.setdefault(int(s), set()).add("part of a collated total that cannot be reconciled")
    withdrawn = {k.split(":", 1)[1] for (k,) in db.execute("SELECT key FROM agent_published WHERE key LIKE 'withdraw-key:%'")}
    return why, withdrawn


def cases(d, db, env):
    import tribunal
    db.executescript(KSCHEMA)
    why, _ = reasons_by_submission(db)
    q = A.quarantined(db)
    base = os.path.join(d, "cases")
    os.makedirs(base, exist_ok=True)
    n = {"packs_built": 0, "failed": 0, "ctc_lists": 0}
    done = {r[0] for r in db.execute("SELECT submission_id FROM agent_cases")}
    db.commit()
    for sid in sorted(set(why) - done - q):
        s = db.execute("SELECT election, pu_code FROM submissions WHERE id=?", (sid,)).fetchone()
        if not s:
            continue
        st = ""
        try:
            r = db.execute("SELECT state FROM pu_list WHERE pu_code=? LIMIT 1", (s[1],)).fetchone()
            st = r[0] if r else ""
        except Exception:
            pass
        out = os.path.join(base, _safe(s[0]), _safe(st or s[1].split("/")[0]), "%s_capture%d" % (_safe(s[1]), sid))
        os.makedirs(os.path.dirname(out), exist_ok=True)
        tmp = out + ".building"
        shutil.rmtree(tmp, ignore_errors=True)
        try:
            tribunal.pack(d, sid, tmp)
            shutil.rmtree(out, ignore_errors=True)
            os.replace(tmp, out)
            if os.path.exists(out + ".FAILED.txt"):
                os.remove(out + ".FAILED.txt")
        except (Exception, SystemExit) as e:
            shutil.rmtree(tmp, ignore_errors=True)
            if "not in the public history yet" in str(e):
                n["waiting_for_seal"] = n.get("waiting_for_seal", 0) + 1
                continue
            n["failed"] += 1
            open(out + ".FAILED.txt", "w", encoding="utf-8").write("%s: %s\n" % (type(e).__name__, e))
            continue
        db.execute("INSERT INTO agent_cases VALUES(?,?,?,?)", (sid, inv.now(), os.path.relpath(out, d), json.dumps(sorted(why[sid]))))
        db.commit()
        n["packs_built"] += 1
    day = inv.now()[:10]
    for (el,) in db.execute("SELECT DISTINCT s.election FROM agent_cases k JOIN submissions s ON s.id=k.submission_id").fetchall():
        p = os.path.join(base, _safe(el), "certified_copies_to_request_%s.csv" % day)
        if not os.path.exists(p):
            os.makedirs(os.path.dirname(p), exist_ok=True)
            tribunal.ctc_list(d, el, p)
            n["ctc_lists"] += 1
    rows = db.execute("SELECT k.submission_id, s.election, s.pu_code, k.path, k.reasons, k.at FROM agent_cases k JOIN submissions s ON s.id=k.submission_id ORDER BY s.election, s.pu_code").fetchall()
    with open(os.path.join(base, "INDEX.csv"), "w", newline="", encoding="utf-8") as fh:
        w = csv.writer(fh)
        w.writerow(["submission", "election", "pu_code", "pack_folder", "findings_it_supports", "forensic_leads", "kept_out_as_reused_photo", "built_at", "what_a_person_must_do"])
        for r in rows:
            try:
                leads = [l["kind"] for (lj,) in db.execute("SELECT leads FROM forensic_exams WHERE source='witness' AND ref=?", (str(r[0]),)) for l in json.loads(lj)]
            except Exception:
                leads = []
            w.writerow([r[0], r[1], r[2], r[3], "; ".join(json.loads(r[4])), "; ".join(sorted(set(leads))), "yes" if r[0] in q else "", r[5], PEOPLE])
    return n
