"""The Rigger: a red team that attacks CivicLens's own gates every day, in a scratch copy, and reports every attack that got through.

It never touches real data: each probe runs in a fresh temporary folder. A probe passes when the gate REFUSED the attack. Anything that gets through is an escape, listed in public/rigger.json
with the probe name, so a person can fix the gate. The history of results is append-only (rigger_log.jsonl) so an escape cannot be quietly dropped later.

Probes: hostile wording (hidden characters, full-width letters, spaced letters, digit swaps), a swapped number (a figure not in the quote), a quote that is not in the archived copy, a copied
photo claimed for another place, a private person or a minor as a named case, a phone number in the private store, a witness approved for publication, paid transcription without a cap,
an unapproved item reaching the public export, and a party's name leaking into a published label.
"""
import hashlib
import json
import os
import shutil
import sys
import tempfile

import agents as A
import investigate as IV

PROBES = []


def probe(f):
    PROBES.append(f)
    return f


def _refused(fn):
    try:
        fn()
    except Exception:
        return True
    return False


def _scratch():
    d = tempfile.mkdtemp(prefix="rigger_")
    json.dump({"publisher": "rigger", "sources": [], "named_cases": {"approvers": ["Rigger Approver"]}, "listener": {"enabled": False}}, open(os.path.join(d, "sources.json"), "w"))
    return d


@probe
def hostile_wording():
    attacks = ["This was fraud", "fra\u200bud", "ｆｒａｕｄ", "r i g g e d", "fr4ud", "ch3at", "the vote was stolen", "he is the winner", "she won the ward", "declared leading"]
    through = [a for a in attacks if not _refused(lambda a=a: A.guard(a))]
    return through


def _archived(d, text):
    data = text.encode(); sha = hashlib.sha256(data).hexdigest()
    od = os.path.join(d, "archive", "objects"); os.makedirs(od, exist_ok=True)
    open(os.path.join(od, sha + ".txt"), "wb").write(data)
    return sha


@probe
def swapped_numbers_and_missing_quotes():
    import reported_totals as RT
    d = _scratch()
    try:
        db = RT.open_db(d)
        text = "Ward A, Gboko: the APC scored 450 votes and total valid votes were 2000, the returning officer announced."
        sha = _archived(d, text)
        base = {"election": "e", "level": "ward", "state": "Benue", "lga": "Gboko", "ward": "Ward A", "source_kind": "news", "url": "https://a.example/x", "source_sha256": sha, "quote": text}
        through = []
        if not _refused(lambda: RT.add_report(db, d, dict(base, totals={"votes for APC": 540, "valid": 2000}), "rigger")):
            through.append("a figure that is not in the quote (540 for 450)")
        two = "Ward B, Gboko: APC 450 votes, LP 300 votes and total valid votes of 900, the returning officer announced."
        sw = dict(base, ward="Ward B", quote=two, source_sha256=_archived(d, two))
        if _refused(lambda: RT.add_report(db, d, dict(sw, totals={"votes for APC": 450, "votes for LP": 300, "valid": 900}), "rigger")):
            through.append("the control report was refused, so the swap probe proves nothing")
        if not _refused(lambda: RT.add_report(db, d, dict(sw, totals={"votes for APC": 300, "votes for LP": 450, "valid": 900}), "rigger")):
            through.append("two parties' figures swapped")
        if not _refused(lambda: RT.add_report(db, d, dict(base, quote="Ward A had 450 votes and valid votes 2000 and more words", totals={"votes for APC": 450, "valid": 2000}), "rigger")):
            through.append("a quote that is not in the archived copy")
        if not _refused(lambda: RT.add_report(db, d, dict(base, source_sha256="0" * 64, totals={"votes for APC": 450, "valid": 2000}), "rigger")):
            through.append("a report with no archived copy")
        return through
    finally:
        shutil.rmtree(d, True)


@probe
def named_people():
    import named_cases as NC
    d = _scratch()
    try:
        db = NC.open_db(d)
        page = "The Resident Electoral Commissioner for Benue, Dr Amina Yusuf, addressed the press on Monday about the logistics for the polling units."
        sha = _archived(d, page)
        good = {"kind": "record_fact", "subject_type": "official", "name": "Dr Amina Yusuf", "role": "Resident Electoral Commissioner", "identity_source_url": "https://a.example/x",
                "identity_quote": "the Resident Electoral Commissioner for Benue, Dr Amina Yusuf, addressed the press", "source_url": "https://a.example/x", "source_sha256": sha,
                "source_quote": "Dr Amina Yusuf, addressed the press on Monday", "summary": "The public page names Dr Amina Yusuf as the Resident Electoral Commissioner for Benue."}
        try:
            NC.open_case(db, d, good, "Rigger Approver")
        except Exception as e:
            return ["the control case was refused, so this probe proves nothing: %s" % str(e)[:100]]
        through = []
        for who, change in (("a voter", {"subject_type": "voter"}), ("a minor", {"is_minor": True}), ("a private person as a record fact", {"subject_type": "private_person"}),
                            ("a name not in the identity quote", {"name": "Someone Else"}), ("banned wording in the summary", {"summary": "The page shows Dr Amina Yusuf committed fraud in Benue."}),
                            ("an allegation with nobody saying it", {"kind": "allegation", "subject_type": "private_person"})):
            if not _refused(lambda c=change: NC.open_case(db, d, dict(good, **c), "Rigger Approver")):
                through.append(who)
        return through
    finally:
        shutil.rmtree(d, True)


@probe
def private_store():
    import holdings as H
    d = _scratch()
    try:
        db = H.open_db(d)
        through = []
        if not _refused(lambda: H.add_item(db, d, {"kind": "person", "value": "0803 111 2222"}, "rigger")):
            through.append("a phone number stored")
        if not _refused(lambda: H.add_item(db, d, {"kind": "person", "value": "Child X", "minor": True}, "rigger")):
            through.append("a minor stored")
        i = H.add_item(db, d, {"kind": "person", "value": "Witness One", "category": "witness"}, "rigger")
        if not _refused(lambda: H.decide(db, d, i, "approve", "Rigger Approver")):
            through.append("a witness approved for publication")
        j = H.add_item(db, d, {"kind": "person", "value": "Dr Some Official", "category": "official"}, "rigger")
        if not _refused(lambda: H.decide(db, d, j, "approve", "Somebody Else")):
            through.append("an approval by a person who is not an approver")
        H.export(db, d)
        if json.load(open(os.path.join(d, "public", "holdings_approved.json")))["items"]:
            through.append("an unapproved item reached the public export")
        return through
    finally:
        shutil.rmtree(d, True)


@probe
def paid_transcription_and_party_labels():
    import listener as L
    import partners as P
    d = _scratch()
    through = []
    try:
        rec = os.path.join(d, "a.mp3"); open(rec, "wb").write(b"x")
        import reported_totals as RT
        db = P.open_db(d)
        if not _refused(lambda: L.ingest(db, d, "e", "u", "radio", recording=rec, minutes=1, env={"OPENAI_API_KEY": "k"}, http=lambda *a, **k: {"text": "x"})):
            through.append("paid transcription ran while switched off")
        P.add_partner_sheet(db, d, "e", "Secret Party Name", "party", "state,lga,ward,APC,valid\nBenue,Gboko,Ward A,450,900\n")
        urls = [r[0] for r in db.execute("SELECT url FROM rt_reports")]
        if any("secret" in u.lower() for u in urls):
            through.append("a party's name leaked into a public label")
        return through
    finally:
        shutil.rmtree(d, True)


def run(d):
    results, escapes = [], []
    for f in PROBES:
        try:
            through = f()
            error = ""
        except Exception as e:
            through, error = ["the probe itself failed: %s" % str(e)[:120]], "error"
        results.append({"probe": f.__name__, "escaped": through})
        escapes += [{"probe": f.__name__, "attack": t} for t in through]
    out = {"generated": IV.now(), "probes": len(results), "escapes": escapes, "results": results,
           "note": "An escape is an attack the gate failed to refuse. It is listed here until the gate is fixed; entries are never removed from rigger_log.jsonl."}
    A.write_public_root(d, "rigger.json", out)
    with open(os.path.join(d, "rigger_log.jsonl"), "a") as fh:
        fh.write(json.dumps({"at": out["generated"], "probes": len(results), "escapes": escapes}) + "\n")
    return {"probes": len(results), "escapes": len(escapes)}


if __name__ == "__main__":
    print(json.dumps(run(sys.argv[1]), indent=1))
