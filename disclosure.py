#!/usr/bin/env python3
"""CivicLens disclosure 0.1: when a tribunal, court or anyone else asks for the documents behind a number, we hand over everything we hold about it, with nothing personal, and the public can see that we did.

    python disclosure.py request DIR --type tribunal --ref "EPT/PRE/2027/01" --election pres [--unit 13/02/03/005 ...] [--note TEXT]
    python disclosure.py prepare DIR ID          build the package (private) and run the personal data check
    python disclosure.py review DIR ID --reviewer "Full Name" --member readings.json --verdict include|exclude [--note TEXT]
    python disclosure.py status DIR ID                  every part of the package and where its review stands
    python disclosure.py release DIR ID --approver "Full Name" [--public]
    python disclosure.py decline DIR ID --approver "Full Name" --reason TEXT
    python disclosure.py list DIR

Rule. Everything that was vetted is already public. A request does not unlock secrets: it asks us to hand over, in one checkable package, what we hold about the places named (or about the whole
election if no unit is named). The package holds: INEC's own forms as we archived them, every reading and every person's entry about those forms, every discrepancy and its history, the private
suspicion leads with who checked them, the figures, the published evidence records, the public history and its anchors, and a manifest with the SHA-256 of every file, so a court can check it without trusting us.
Nothing personal. Before a package can be released every text file is scanned for phone numbers, emails and ID-like numbers; if any is found the package is blocked until the source is fixed.
The AI's page transcripts are left out (they can contain officials' handwritten names). Our own checkers appear as checker-1, checker-2 and so on; the key is kept privately and can be given
to a court. Files that members of the public sent us are never in a package: only their published, redacted records and fingerprints are. INEC's forms are INEC's public documents and carry the
officials' names and signatures as INEC published them. If a court order requires more, a lawyer decides that, not this tool.
A person decides what goes out. We have no interest of our own in any outcome: the tool applies the same rules to every request and a named person looks at each part of the package (the forms as one part,
then each file) and marks it include or exclude. Release needs every part reviewed, by at least as many different people as "disclosure": {"reviewers_required": N} says (default 1; two is better).
A part any reviewer excludes is removed from the package, and the public log says how many parts were withheld by review, so withholding is itself visible.
Everything is logged in the public history: that a request was received (type and case reference), that a package was released (its fingerprint, size and scope) or declined (the reason).
Who asked is recorded only as a type and a case reference. A released package can also be published for everyone with --public.
This is not legal advice. Have a lawyer read the wording the first time.
"""
import argparse
import hashlib
import io
import json
import os
import re
import sys
import zipfile

import investigator as inv
import privacy
import results as R

TYPES = {"tribunal": "Election tribunal or court", "court": "Other court", "party": "Political party", "candidate": "Candidate", "observer": "Observer group", "media": "Media",
         "official": "Official body", "public": "Member of the public"}
SCHEMA = """
CREATE TABLE IF NOT EXISTS disclosures(id TEXT PRIMARY KEY, received_at TEXT, requester_type TEXT, ref TEXT, election TEXT, units TEXT, note TEXT, status TEXT,
  decided_by TEXT, decided_at TEXT, reason TEXT, package_sha256 TEXT, files INTEGER, blocked TEXT);
CREATE TABLE IF NOT EXISTS disclosure_reviews(id INTEGER PRIMARY KEY AUTOINCREMENT, disclosure_id TEXT, reviewer TEXT, member TEXT, verdict TEXT, note TEXT, at TEXT);
"""


def open_db(d):
    import reader
    import suspect
    db = reader.open_db(d)
    db.executescript(SCHEMA)
    db.executescript(suspect.SCHEMA)
    import intake
    return db


def _clip(s, n):
    return privacy.redact(re.sub(r"\s+", " ", (s or "").strip()))[:n]


def request(d, rtype, ref, election, units=(), note="", publish=True):
    if rtype not in TYPES:
        raise ValueError("type must be one of %s" % ", ".join(TYPES))
    ref = _clip(ref, 80)
    if not ref:
        raise ValueError("a case or reference number is needed")
    units = sorted({u.strip() for u in units if u.strip()})
    bad = [u for u in units if not re.match(r"^\d{1,2}/\d{1,2}/\d{1,2}/\d{1,4}$", u)]
    if bad:
        raise ValueError("not a unit code: %s" % bad[0])
    db = open_db(d)
    try:
        i = hashlib.sha256(("%s|%s|%s|%s" % (inv.now(), rtype, ref, election)).encode()).hexdigest()[:10]
        db.execute("INSERT INTO disclosures VALUES(?,?,?,?,?,?,?,?,?,?,?,?,?,?)", (i, inv.now(), rtype, ref, R.clean(election, 60), json.dumps(units), _clip(note, 300), "received", None, None, None, None, None, None))
        inv.event(db, "disclosure_requested", "A request for documents was received from a %s (reference %s) about %s. It covers %s." % (
            TYPES[rtype].lower(), ref, R.clean(election, 60), ("%d named polling units" % len(units)) if units else "the whole election"), author="system")
        db.commit()
        if publish:
            inv.publish(db, d, "election", inv.load_config(d).get("publisher", "operator"))
        return i
    finally:
        db.close()


class _Pseudo:
    def __init__(self):
        self.m = {}

    def __call__(self, name):
        name = (name or "").strip()
        return self.m.setdefault(name, "checker-%d" % (len(self.m) + 1))


def build(d, i):
    """Returns (zip bytes, manifest, blocked {member: reason}, private checker key). Nothing is written."""
    import reader
    import suspect
    db = open_db(d)
    try:
        q = db.execute("SELECT * FROM disclosures WHERE id=?", (i,)).fetchone()
        if not q:
            raise ValueError("no such request")
        el, units = q["election"], set(json.loads(q["units"]))
        ps = _Pseudo()
        inscope = (lambda u: u in units) if units else (lambda u: True)
        members, forms = {}, {}
        # forms archived from INEC's portal
        for r in db.execute("SELECT * FROM irev_forms WHERE election=? ORDER BY pu_code, version", (el,)).fetchall():
            if inscope(r["pu_code"]) and r["form_sha256"]:
                p, ext = reader.object_path(d, r["form_sha256"], r["form_url"] or "")
                if os.path.exists(p):
                    forms["forms/%s%s" % (r["form_sha256"], ext)] = p
        reads = []
        for r in db.execute("SELECT * FROM form_reads WHERE election=? ORDER BY pu_code, pass_no", (el,)).fetchall():
            if not inscope(r["pu_code"]):
                continue
            j = json.loads(r["json"]) if r["json"] else {}
            j.pop("transcript", None)
            reads.append({"pu_code": r["pu_code"], "form_sha256": r["form_sha256"], "pass_no": r["pass_no"], "reader": r["reader"], "read_at": r["read_at"], "ok": r["ok"], "reading": j, "error": r["error"]})
        members["readings.json"] = reads
        ents = []
        for r in db.execute("SELECT * FROM form_entries WHERE election=? ORDER BY id", (el,)).fetchall():
            if inscope(r["pu_code"]):
                ents.append({"pu_code": r["pu_code"], "form_sha256": r["form_sha256"], "person": ps(r["typist"]), "entered_at": r["entered_at"], "fields": json.loads(r["fields"])})
        members["people_entries.json"] = ents
        leads = []
        for sp in db.execute("SELECT * FROM suspicions WHERE election=? ORDER BY score DESC, id", (el,)).fetchall():
            if inscope(sp["pu_code"]):
                leads.append({"id": sp["id"], "pu_code": sp["pu_code"], "kind": sp["kind"], "what": suspect.TEXT[sp["kind"]], "detail": json.loads(sp["detail"]), "status": suspect.status(db, sp["id"], suspect.threshold(d)),
                              "checks": [{"person": ps(c["checker"]), "verdict": c["verdict"], "note": privacy.redact(c["note"] or ""), "checked_at": c["checked_at"]} for c in
                                         db.execute("SELECT * FROM suspicion_checks WHERE suspicion_id=? ORDER BY id", (sp["id"],)).fetchall()]})
        members["private_leads.json"] = {"note": "Suspicions logged by the AI for a person to check. They are leads, not findings. Unchecked and dismissed leads are included so nothing is hidden.", "leads": leads}
        ds = []
        for x in db.execute("SELECT * FROM discrepancies WHERE election=? ORDER BY first_seen, id", (el,)).fetchall():
            det = json.loads(x["detail"])
            touched = {det.get("unit"), det.get("listed_under")} | set(det.get("units", []) if isinstance(det.get("units"), list) else []) | {x["scope"].split("|")[0]}
            if not units or (touched & units):
                ds.append({**{k: x[k] for k in ("id", "kind", "scope", "level", "status", "first_seen", "last_seen", "cleared_at")}, "detail": det, "shas": json.loads(x["shas"]),
                           "history": [dict(h) for h in db.execute("SELECT ts, change, level, detail FROM discrepancy_history WHERE id=? ORDER BY ts", (x["id"],)).fetchall()]})
        members["discrepancies.json"] = ds
        us = [dict(u) for k, v in R.read_all(d).items() if k == el for u in v["units"] if inscope(u["pu_code"])]
        members["figures.json"] = [{k: u.get(k) for k in ("pu_code", "state", "lga", "ward", "registered", "accredited", "valid", "rejected", "votes_cast", "parties", "form_url", "form_sha256", "source", "status", "withdrawn")} for u in us]
        subs = []
        try:
            import intake
            for s in intake.read_published(d):
                if (not s.get("election") or s["election"] == el) and (not units or s.get("pu_code") in units):
                    subs.append({k: s.get(k) for k in ("created_at", "pu_code", "category", "description", "level", "receipt_hash")})
        except Exception:
            pass
        try:
            import flagarchive
            db.executescript(flagarchive.SCHEMA)
            fa = [dict(r) for r in db.execute("SELECT election, pu_code, version, code, tier1, detail, source, first_seen, last_seen, sightings, still_raised FROM flag_archive WHERE election=? ORDER BY pu_code, code", (el,)).fetchall() if inscope(r["pu_code"])]
            members["flag_archive.json"] = {"note": "Every flag ever raised for these places, including flags no longer raised and coverage gaps (G1: nothing exists for the unit; G2: only one copy exists). Flags are leads, not findings; honest clerical slips raise the same flags as manipulation.", "flags": fa}
            members["signal_archive.json"] = [dict(r) for r in db.execute("SELECT run_at, election, test, forms, result, significant FROM signal_archive WHERE election=? ORDER BY run_at", (el,)).fetchall()]
        except Exception:
            pass
        try:
            import media
            db.executescript(media.SCHEMA)
            members["media_decisions.json"] = {"note": "Released and held photos and videos with the reasons. The files themselves sent by the public are not included; a lawyer decides whether a court order requires them.",
                                              "released": [dict(r) for r in db.execute("SELECT id, submission_id, original_sha256, kind, public_sha256, blurred, auto_blurred, released_at, status, withdrawn_reason FROM media_release").fetchall()],
                                              "held": [dict(r) for r in db.execute("SELECT * FROM media_holds").fetchall()]}
        except Exception:
            pass
        members["published_evidence_records.json"] = {"note": "Only records already published, with their redacted descriptions. Files sent by the public are never included.", "records": subs}
        withheld = db.execute("SELECT COUNT(*) FROM submissions WHERE status!='published'").fetchone()[0] if _has(db, "submissions") else 0
        out, texts = {}, {}
        for name, obj in members.items():
            texts[name] = json.dumps(obj, indent=1, ensure_ascii=False, sort_keys=True)
        for name in ("changelog.jsonl", "anchors.txt"):
            p = os.path.join(d, "public", name)
            if os.path.exists(p):
                with open(p, encoding="utf-8") as fh:
                    texts["history/" + name] = fh.read()
        blocked = {}
        for name, t in texts.items():
            if name.startswith("history/"):
                continue                                         # already public, published through the same filters
            if privacy.redact(t) != t:
                blocked[name] = "contains phone, email or ID-like numbers; fix the source before release"
            sc = privacy.scan(t)
            if sc["voter_level"]:
                blocked[name] = sc["reason"]
        buf = io.BytesIO()
        hashes = {}
        with zipfile.ZipFile(buf, "w", zipfile.ZIP_DEFLATED) as z:
            for name in sorted(texts):
                b = texts[name].encode("utf-8")
                hashes[name] = hashlib.sha256(b).hexdigest()
                z.writestr(name, b)
            for name, p in sorted(forms.items()):
                with open(p, "rb") as fh:
                    b = fh.read()
                hashes[name] = hashlib.sha256(b).hexdigest()
                z.writestr(name, b)
            manifest = {"request": {"id": q["id"], "received_at": q["received_at"], "type": q["requester_type"], "reference": q["ref"], "election": el, "units": sorted(units) or "all"},
                        "counts": {"forms": len(forms), "readings": len(reads), "people_entries": len(ents), "private_leads": len(leads), "discrepancies": len(ds), "figures": len(us), "published_evidence_records": len(subs)},
                        "withheld": {"files_sent_by_the_public": "never included", "unpublished_submissions": withheld, "ai_page_transcripts": "left out, they can contain officials' handwritten names",
                                     "checker_names": "shown as checker-N; the key is held privately"},
                        "about_the_forms": "INEC's public documents as archived. They carry officials' handwritten names and signatures as INEC published them.",
                        "sha256_of_each_file": hashes, "generated_at": inv.now(),
                        "how_to_check": "Compute the SHA-256 of any file and compare with this list. history/changelog.jsonl is hash-chained and its head is anchored in history/anchors.txt. Not legal advice."}
            z.writestr("manifest.json", json.dumps(manifest, indent=1, ensure_ascii=False, sort_keys=True))
        return buf.getvalue(), manifest, blocked, {v: k for k, v in ps.m.items()}
    finally:
        db.close()


def _has(db, t):
    return bool(db.execute("SELECT 1 FROM sqlite_master WHERE name=?", (t,)).fetchone())


def prepare(d, i):
    data, man, blocked, key = build(d, i)
    db = open_db(d)
    try:
        os.makedirs(os.path.join(d, "disclosures"), exist_ok=True)
        if blocked:
            db.execute("UPDATE disclosures SET status='blocked', blocked=? WHERE id=?", (json.dumps(blocked), i))
            db.commit()
            return {"status": "blocked", "blocked": blocked}
        p = os.path.join(d, "disclosures", i + ".zip")
        with open(p, "wb") as fh:
            fh.write(data)
        with open(os.path.join(d, "disclosures", i + ".checker_key.json"), "w", encoding="utf-8") as fh:
            json.dump(key, fh, indent=1, ensure_ascii=False)
        db.execute("UPDATE disclosures SET status='prepared', package_sha256=?, files=?, blocked=NULL WHERE id=?", (hashlib.sha256(data).hexdigest(), len(man["sha256_of_each_file"]) + 1, i))
        db.commit()
        return {"status": "prepared", "path": p, "sha256": hashlib.sha256(data).hexdigest(), "counts": man["counts"]}
    finally:
        db.close()


def _parts(zf):
    return ["forms/"] * any(n.startswith("forms/") for n in zf.namelist()) + sorted(n for n in zf.namelist() if not n.startswith("forms/") and n != "manifest.json")


def review(d, i, reviewer, member, verdict, note=""):
    reviewer = " ".join((reviewer or "").split())[:80]
    if not reviewer or verdict not in ("include", "exclude"):
        raise ValueError("a reviewer's full name and a verdict of include or exclude are needed")
    db = open_db(d)
    try:
        q = db.execute("SELECT status FROM disclosures WHERE id=?", (i,)).fetchone()
        if not q or q["status"] != "prepared":
            raise ValueError("only a prepared package can be reviewed")
        with zipfile.ZipFile(os.path.join(d, "disclosures", i + ".zip")) as z:
            if member not in _parts(z):
                raise ValueError("no such part; the parts are: %s" % ", ".join(_parts(z)))
        db.execute("INSERT INTO disclosure_reviews(disclosure_id,reviewer,member,verdict,note,at) VALUES(?,?,?,?,?,?)", (i, reviewer, member, verdict, _clip(note, 200), inv.now()))
        db.commit()
    finally:
        db.close()


def status(d, i):
    """{part: {'include': [names], 'exclude': [names], 'state': 'included'|'excluded'|'needs review'}} using each reviewer's latest word on each part."""
    need = max(1, int(((inv.load_config(d).get("disclosure") or {}).get("reviewers_required", 1))))
    db = open_db(d)
    try:
        with zipfile.ZipFile(os.path.join(d, "disclosures", i + ".zip")) as z:
            parts = _parts(z)
        last = {}
        for r in db.execute("SELECT * FROM disclosure_reviews WHERE disclosure_id=? ORDER BY id", (i,)).fetchall():
            last[(r["member"], r["reviewer"])] = r["verdict"]
    finally:
        db.close()
    out = {}
    for m in parts:
        inc = sorted(r for (mm, r), v in last.items() if mm == m and v == "include")
        exc = sorted(r for (mm, r), v in last.items() if mm == m and v == "exclude")
        out[m] = {"include": inc, "exclude": exc, "state": "excluded" if exc else ("included" if len(inc) >= need else "needs review")}
    return out


def release(d, i, approver, public=False, publish=True):
    approver = " ".join((approver or "").split())[:80]
    if not approver:
        raise ValueError("the approver's full name is needed")
    db = open_db(d)
    try:
        q = db.execute("SELECT * FROM disclosures WHERE id=?", (i,)).fetchone()
        if not q or q["status"] != "prepared":
            raise ValueError("only a prepared package can be released (blocked or unprepared requests cannot)")
        p = os.path.join(d, "disclosures", i + ".zip")
        with open(p, "rb") as fh:
            sha = hashlib.sha256(fh.read()).hexdigest()
        if sha != q["package_sha256"]:
            raise ValueError("the package file no longer matches its fingerprint; prepare it again")
        st = status(d, i)
        todo = [m for m, v in st.items() if v["state"] == "needs review"]
        if todo:
            raise ValueError("every part must be reviewed by a person first; still waiting: %s" % ", ".join(todo))
        dropped = [m for m, v in st.items() if v["state"] == "excluded"]
        if dropped:
            with zipfile.ZipFile(p) as zin:
                man = json.loads(zin.read("manifest.json"))
                out = io.BytesIO()
                with zipfile.ZipFile(out, "w", zipfile.ZIP_DEFLATED) as zo:
                    for n in zin.namelist():
                        if n == "manifest.json" or any((m == "forms/" and n.startswith("forms/")) or n == m for m in dropped):
                            continue
                        zo.writestr(n, zin.read(n))
                    for n in list(man["sha256_of_each_file"]):
                        if any((m == "forms/" and n.startswith("forms/")) or n == m for m in dropped):
                            del man["sha256_of_each_file"][n]
                    man["withheld_by_human_review"] = {"parts": dropped, "note": "A named person reviewed every part and chose to leave these out."}
                    zo.writestr("manifest.json", json.dumps(man, indent=1, ensure_ascii=False, sort_keys=True))
            with open(p, "wb") as fh:
                fh.write(out.getvalue())
            sha = hashlib.sha256(out.getvalue()).hexdigest()
            db.execute("UPDATE disclosures SET package_sha256=?, files=? WHERE id=?", (sha, len(man["sha256_of_each_file"]) + 1, i))
        if public:
            os.makedirs(os.path.join(d, "public", "disclosures"), exist_ok=True)
            with open(p, "rb") as a, open(os.path.join(d, "public", "disclosures", "%s.zip" % i), "wb") as b:
                b.write(a.read())
        db.execute("UPDATE disclosures SET status='released', decided_by=?, decided_at=? WHERE id=?", (approver, inv.now(), i))
        inv.event(db, "disclosure_released", "Documents were released in answer to the request from a %s (reference %s) about %s: %d files, package fingerprint %s. Every part was reviewed by a person; %d part%s withheld by that review.%s" % (
            TYPES[q["requester_type"]].lower(), q["ref"], q["election"], q["files"], sha, len(dropped), "" if len(dropped) == 1 else "s", " The package is public." if public else ""), author="system")
        db.commit()
        if publish:
            inv.publish(db, d, "election", inv.load_config(d).get("publisher", "operator"))
        return sha
    finally:
        db.close()


def decline(d, i, approver, reason, publish=True):
    approver, reason = " ".join((approver or "").split())[:80], _clip(reason, 200)
    if not approver or not reason:
        raise ValueError("the approver's name and a reason are needed")
    db = open_db(d)
    try:
        q = db.execute("SELECT * FROM disclosures WHERE id=?", (i,)).fetchone()
        if not q or q["status"] in ("released", "declined"):
            raise ValueError("no open request with that id")
        db.execute("UPDATE disclosures SET status='declined', decided_by=?, decided_at=?, reason=? WHERE id=?", (approver, inv.now(), reason, i))
        inv.event(db, "disclosure_declined", "The request from a %s (reference %s) was declined. Reason: %s" % (TYPES[q["requester_type"]].lower(), q["ref"], reason), author="system")
        db.commit()
        if publish:
            inv.publish(db, d, "election", inv.load_config(d).get("publisher", "operator"))
    finally:
        db.close()


def read(d):
    if not os.path.exists(os.path.join(d, "ledger.sqlite")):
        return []
    db = open_db(d)
    try:
        return [dict(r) for r in db.execute("SELECT * FROM disclosures ORDER BY received_at, id").fetchall()]
    finally:
        db.close()


def main(argv=None):
    ap = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    sub = ap.add_subparsers(dest="cmd", required=True)
    q = sub.add_parser("request"); q.add_argument("dir"); q.add_argument("--type", required=True); q.add_argument("--ref", required=True); q.add_argument("--election", required=True)
    q.add_argument("--unit", action="append", default=[]); q.add_argument("--note", default="")
    p = sub.add_parser("prepare"); p.add_argument("dir"); p.add_argument("id")
    r = sub.add_parser("release"); r.add_argument("dir"); r.add_argument("id"); r.add_argument("--approver", required=True); r.add_argument("--public", action="store_true")
    v = sub.add_parser("review"); v.add_argument("dir"); v.add_argument("id"); v.add_argument("--reviewer", required=True); v.add_argument("--member", required=True)
    v.add_argument("--verdict", required=True); v.add_argument("--note", default="")
    t = sub.add_parser("status"); t.add_argument("dir"); t.add_argument("id")
    c = sub.add_parser("decline"); c.add_argument("dir"); c.add_argument("id"); c.add_argument("--approver", required=True); c.add_argument("--reason", required=True)
    l = sub.add_parser("list"); l.add_argument("dir")
    a = ap.parse_args(argv)
    try:
        if a.cmd == "request":
            print(request(a.dir, a.type, a.ref, a.election, a.unit, a.note))
        elif a.cmd == "prepare":
            print(json.dumps(prepare(a.dir, a.id), indent=1))
        elif a.cmd == "release":
            print(release(a.dir, a.id, a.approver, a.public))
        elif a.cmd == "review":
            review(a.dir, a.id, a.reviewer, a.member, a.verdict, a.note)
            print("recorded")
        elif a.cmd == "status":
            for m, v in status(a.dir, a.id).items():
                print("%s | %s | include: %s | exclude: %s" % (m, v["state"], ", ".join(v["include"]) or "-", ", ".join(v["exclude"]) or "-"))
        elif a.cmd == "decline":
            decline(a.dir, a.id, a.approver, a.reason)
            print("declined")
        else:
            for x in read(a.dir):
                print("%s | %s | %s | %s | %s | %s" % (x["id"], x["received_at"][:10], x["requester_type"], x["ref"], x["election"], x["status"]))
    except ValueError as e:
        print("Not done:", e)
        return 1
    return 0


if __name__ == "__main__":
    sys.exit(main())
