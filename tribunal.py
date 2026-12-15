#!/usr/bin/env python3
"""Tribunal packs: CivicLens records arranged the way an election petition has to carry its evidence.

    py tribunal.py ctc-list DIR ELECTION OUT.csv [--state SS]        which certified true copies to request from INEC, most important first, with a request letter draft
    py tribunal.py pack DIR SUBMISSION_ID OUT [--include-files]        one capture: court pack, witness statement draft, document list, certified copies needed, timing record
    py tribunal.py bundle DIR ELECTION OUT [--state SS] [--include-files]   every capture of an election (or a state), one folder per capture and an index

Built to the published rules, not to a lawyer's review (none was used):
  * A petition must be filed with its list of witnesses, their written statements on oath, and copies or a list of every document relied on
    (First Schedule to the Electoral Act, paragraph 4(5)); a petition that fails this can be struck out. So each pack carries a witness list,
    a statement draft and a document list from the start.
  * Result sheets are public documents; the only copy a court accepts in place of the original is a certified true copy from INEC. A witness's photo
    does not replace it. The photo shows what was posted at the unit at a time, and it shows which certified copies to ask for. So the packs say which
    forms to request, and the pack never presents a photo as proof of what INEC's form says.
  * A photo or other electronic record needs a person or a certificate to establish how it was produced (Evidence Act 2011, s.84). The court pack
    carries a certificate draft; the witness statement covers the phone and the taking of the photo. Only witnesses who opted in can be asked.
  * Records made once a case is expected can be challenged as made in anticipation of it. The timing record shows when each CivicLens record
    first entered the signed public history, so its age can be checked against the petition's filing date.
Form series used: EC8A polling unit, EC8B ward, EC8C LGA, EC8D state, EC8E declaration (as in the 2023 presidential election; check the series
INEC uses for each election). Nothing here is legal advice; whoever files decides what to use.
"""
import argparse
import csv
import io
import json
import os
import re
import shutil
import sys
from datetime import datetime, timedelta

import capture as CP
import courtpack
import merkle
import witness as WT

LEVELS = (("EC8A", "polling unit result", 4), ("EC8B", "ward collation", 3), ("EC8C", "LGA collation", 2), ("EC8D", "state collation", 1), ("EC8E", "declaration of result", 0))
HOW = {"posted": "posted at the polling unit after counting", "handed": "handed to me as a copy", "watched": "being filled in or announced", "other": "[describe]"}


def chain(pu):
    parts = pu.split("/")
    out = []
    for form, what, n in LEVELS:
        code = "/".join(parts[:n]) if n else "national"
        out.append({"form": form, "what": what, "code": code})
    return out


def _wat(ts):
    try:
        t = datetime.fromisoformat(ts.replace("Z", "+00:00"))
        return (t + timedelta(hours=1)).strftime("%d %B %Y at %H:%M:%S") + " Nigerian time (WAT)"
    except Exception:
        return ts


def _captures(db, election, state=None):
    q = ("SELECT c.submission_id, c.received_at, c.how_seen, c.files, s.pu_code, s.status, s.fingerprint FROM captures c JOIN submissions s ON s.id=c.submission_id "
         "WHERE s.election=?")
    rows = [dict(r) for r in db.execute(q + " ORDER BY c.id", (election,))]
    if state:
        rows = [r for r in rows if r["pu_code"].split("/")[0] == str(int(state))]
    return rows


def _compare(db, sid):
    try:
        return [dict(r) for r in db.execute("SELECT result, differences, compared_at FROM citizen_compare WHERE submission_id=?", (sid,))]
    except Exception:
        return []


def _irev(db, election, pu):
    try:
        return db.execute("SELECT COUNT(*) FROM irev_forms WHERE election=? AND pu_code=?", (election, pu)).fetchone()[0]
    except Exception:
        return 0


def ctc_list(d, election, out, state=None):
    db = CP.open_db(d)
    try:
        caps = _captures(db, election, state)
        units = {}
        for c in caps:
            u = units.setdefault(c["pu_code"], {"captures": [], "witnesses": 0, "differs": False, "irev": _irev(db, election, c["pu_code"])})
            u["captures"].append(c["submission_id"])
            if WT.status(db, c["submission_id"]) == "registered":
                u["witnesses"] += 1
            if any((x["result"] or "").lower() not in ("same", "match", "matches", "identical") for x in _compare(db, c["submission_id"])):
                u["differs"] = True
    finally:
        db.close()
    want = {}
    for pu, u in units.items():
        pri = 1 if u["differs"] else 2 if not u["irev"] else 3
        why = ("witness photo differs from INEC's portal copy" if u["differs"] else "no portal copy found for this unit" if not u["irev"] else "witness photo held")
        for f in chain(pu):
            k = (f["form"], f["code"])
            w = want.setdefault(k, {"priority": pri, "form": f["form"], "what": f["what"], "code": f["code"], "units": set(), "captures": set(), "witnesses": 0, "reasons": set()})
            w["priority"] = min(w["priority"], pri)
            w["units"].add(pu); w["captures"].update(u["captures"]); w["witnesses"] += u["witnesses"]; w["reasons"].add(why)
    rows = sorted(want.values(), key=lambda w: (w["priority"], [x[0] for x in LEVELS].index(w["form"]), w["code"]))
    with open(out, "w", newline="", encoding="utf-8") as fh:
        wr = csv.writer(fh)
        wr.writerow(["priority", "form", "what", "code", "polling_units", "captures", "witnesses_opted_in", "reasons"])
        for w in rows:
            wr.writerow([w["priority"], w["form"], w["what"], w["code"], len(w["units"]), " ".join(str(x) for x in sorted(w["captures"])), w["witnesses"], "; ".join(sorted(w["reasons"]))])
    letter = os.path.splitext(out)[0] + "_request_letter_DRAFT.txt"
    forms = "\n".join("  %d. %s (%s), %s %s" % (i + 1, w["form"], w["what"], "unit/area code" if w["code"] != "national" else "", w["code"]) for i, w in enumerate(rows))
    open(letter, "w", encoding="utf-8").write(
        "DRAFT. Complete the blanks; check names, addresses and fees with the INEC office before sending.\n\n"
        "To: The Resident Electoral Commissioner / The Secretary to the Commission, Independent National Electoral Commission, ______________________\n"
        "From: ______________________ (name, address, phone)\nDate: ______________\n\n"
        "REQUEST FOR CERTIFIED TRUE COPIES OF ELECTION DOCUMENTS: %s\n\n"
        "I request certified true copies of the following documents in the custody of the Commission, and undertake to pay the prescribed fees:\n\n%s\n\n"
        "Please let me know the fees payable and when the copies can be collected.\n\nYours faithfully,\n\n______________________\n" % (election, forms))
    return {"forms": len(rows), "units": len(units), "csv": out, "letter": letter}


def _timing(d, fingerprint, pu):
    lp, _ = merkle._paths(d)
    lines = [x for x in open(lp, "rb").read().split(b"\n") if x.strip()] if os.path.exists(lp) else []
    cps = merkle.checkpoints(d)
    import anchor
    tokens = [a for a in anchor.read(d) if a.get("granted")]
    out = []
    for i, raw in enumerate(lines):
        t = raw.decode("utf-8", "replace")
        if fingerprint in t or (pu and ('"%s"' % pu in t or " %s " % pu in t or " %s." % pu in t or " %s," % pu in t)):
            try:
                j = json.loads(t)
            except ValueError:
                j = {}
            cp = next((c for c in cps if c["size"] > i), None)
            out.append({"line": i, "recorded_at": j.get("ts"), "kind": j.get("kind"), "text": (j.get("text") or "")[:300],
                        "covered_by_checkpoint": {"time": cp["time"], "size": cp["size"], "root": cp["root"]} if cp else None,
                        "timestamp_tokens": [{"tsa_url": a["tsa_url"], "stamped_at": a["at"]} for a in tokens if cp and a["checkpoint_size"] >= cp["size"]]})
    return out


def pack(d, sid, out, include_files=False):
    db = CP.open_db(d)
    try:
        cap = db.execute("SELECT c.*, s.election, s.pu_code, s.fingerprint, s.status FROM captures c JOIN submissions s ON s.id=c.submission_id WHERE c.submission_id=?", (int(sid),)).fetchone()
        if not cap:
            raise SystemExit("no capture with that submission ID")
        cap = dict(cap)
        wst = WT.status(db, int(sid))
        cmp_ = _compare(db, int(sid))
    finally:
        db.close()
    os.makedirs(out, exist_ok=False)
    ev = os.path.join(out, "evidence")
    courtpack.build(d, int(sid), ev, include_files=include_files)
    files = json.loads(cap["files"])
    rec = json.loads(cap["signed_receipt"])
    pu = cap["pu_code"]
    fps = "\n".join("       %s  (%s, %s, %d bytes)" % (f["sha256"], f["role"], f["kind"], f["size"]) for f in files)
    stmt = (
        "DRAFT WRITTEN STATEMENT ON OATH, prepared from CivicLens records. The witness must read every line, correct anything that is not exactly true,\n"
        "fill the blanks in their own words, and adopt it only if all of it is true. Do not add anything the witness did not see.\n\n"
        "I, ______________________ (full name), ______ (sex), Nigerian, of ______________________ (address), ______________________ (occupation),\n"
        "do make oath and state as follows:\n\n"
        "1. I was at polling unit %s, ______________________ (name of the polling unit), on the day of the %s election, as a ______________________ (voter / party agent / observer / journalist / other).\n"
        "2. I saw the result form (EC8A) for this polling unit %s, at about ______ (time).\n"
        "3. I photographed it myself with my phone, a ______________________ (make and model), which was working properly at the time. I did not edit, crop, filter or otherwise change the photos.\n"
        "4. I sent the photos to CivicLens through its capture page. CivicLens recorded receiving them on %s (%s UTC) and gave me a receipt, which I still hold.\n"
        "   The fingerprints (SHA-256) CivicLens recorded for my files are:\n%s\n"
        "5. The photos shown to me with these fingerprints are the photos I took.\n"
        "6. What the form showed, as I saw it: ______________________________________________________________\n"
        "7. ______________________________________________________________ (anything else the witness saw, in their own words)\n"
        "8. I make this statement conscientiously believing it to be true, and in accordance with the Oaths Act.\n\n"
        "______________________ Deponent\n\nSworn at the ______________________ Registry this ______ day of ______________ 20____\n\nBEFORE ME\n\n______________________ Commissioner for Oaths\n"
        % (pu, cap["election"], HOW.get(cap["how_seen"], "[describe]"), _wat(cap["received_at"]), cap["received_at"], fps))
    open(os.path.join(out, "witness_statement_DRAFT.txt"), "w", encoding="utf-8").write(stmt)
    ch = chain(pu)
    with open(os.path.join(out, "certified_copies_needed.csv"), "w", newline="", encoding="utf-8") as fh:
        wr = csv.writer(fh); wr.writerow(["form", "what", "code"])
        for f in ch:
            wr.writerow([f["form"], f["what"], f["code"]])
    docs = ["Certified true copies from INEC (to be obtained; see certified_copies_needed.csv):"]
    docs += ["  - %s, %s, %s" % (f["form"], f["what"], f["code"]) for f in ch]
    docs += ["", "From CivicLens (this pack):", "  - The witness's photos, identified by the fingerprints in evidence/record.json%s" % ("" if include_files else " (files not included; obtain from CivicLens with the witness's consent)"),
             "  - The signed receipt issued to the witness (evidence/published_records.json, capture.signed_receipt)",
             "  - The public-history record, Merkle proof and signed checkpoint (evidence/proof.json), with the offline checker evidence/verify_pack.py",
             "  - Certificate on electronic evidence, draft (evidence/certificate_DRAFT.txt)", "  - Timing record (timing.txt)"]
    if cmp_:
        docs += ["  - CivicLens comparison of the witness's photo with INEC's portal copy (evidence/published_records.json, comparison)"]
    open(os.path.join(out, "documents_to_rely_on.txt"), "w", encoding="utf-8").write("\n".join(docs) + "\n")
    tm = _timing(d, cap["fingerprint"], pu)
    with open(os.path.join(out, "timing.txt"), "w", encoding="utf-8") as fh:
        fh.write("When CivicLens records about this capture and this polling unit first entered the signed public history.\n"
                 "Compare these times with the date any petition was filed. Check them offline with evidence/verify_pack.py.\n\n")
        for t in tm:
            fh.write("line %d  recorded %s  (%s)\n   %s\n   %s\n\n" % (t["line"], t["recorded_at"], t["kind"], t["text"],
                     ("covered by the checkpoint signed %s (size %d)" % (t["covered_by_checkpoint"]["time"], t["covered_by_checkpoint"]["size"])) if t["covered_by_checkpoint"] else "not yet covered by a signed checkpoint"))
        if not tm:
            fh.write("No line yet. The capture enters the public history within a minute of receipt; build the pack again after that.\n")
    json.dump(tm, open(os.path.join(out, "timing.json"), "w"), indent=1)
    open(os.path.join(out, "witness.txt"), "w", encoding="utf-8").write(
        {"registered": "The person who took these photos opted in as a witness. Their details are sealed. Ask CivicLens to contact them; their details are released only with their consent (py witness.py open ... on the reviewer's computer).\n",
         "withdrawn": "The person who took these photos had opted in as a witness and then withdrew. Do not seek their details.\n",
         None: "The person who took these photos did not opt in as a witness. Their photos can show which certified copies to request; without a witness they may not be admissible on their own.\n"}[wst])
    idx = ("TRIBUNAL PACK for capture %s, polling unit %s, %s\n\n"
           "Mapped to the First Schedule to the Electoral Act, paragraph 4(5):\n"
           "  (a) list of witnesses:            witness.txt (whether the photographer opted in) and the CivicLens operator who signs the certificate\n"
           "  (b) written statements on oath:   witness_statement_DRAFT.txt (to be completed and sworn by the witness)\n"
           "  (c) copies or list of documents:  documents_to_rely_on.txt and certified_copies_needed.csv\n\n"
           "evidence/       court pack: record, signed receipt, public-history proof, checkpoint, timestamps, certificate draft, offline checker\n"
           "timing.txt      when each record first entered the signed public history\n\n"
           "A photo does not replace INEC's certified true copy. It shows what was posted at the polling unit and when, and which copies to request.\n"
           "Not legal advice.\n" % (sid, pu, cap["election"]))
    open(os.path.join(out, "00_INDEX.txt"), "w", encoding="utf-8").write(idx)
    return {"out": out, "pu_code": pu, "witness": wst, "timing_lines": len(tm), "files_included": include_files}


def bundle(d, election, out, state=None, include_files=False):
    db = CP.open_db(d)
    try:
        caps = _captures(db, election, state)
    finally:
        db.close()
    os.makedirs(out, exist_ok=False)
    rows = []
    for c in caps:
        sub = os.path.join(out, c["pu_code"].replace("/", "-"), str(c["submission_id"]))
        os.makedirs(os.path.dirname(sub), exist_ok=True)
        try:
            r = pack(d, c["submission_id"], sub, include_files)
            rows.append([c["pu_code"], c["submission_id"], c["received_at"], r["witness"] or "none", r["timing_lines"], os.path.relpath(sub, out)])
        except SystemExit as e:
            rows.append([c["pu_code"], c["submission_id"], c["received_at"], "error", 0, str(e)])
    with open(os.path.join(out, "index.csv"), "w", newline="", encoding="utf-8") as fh:
        wr = csv.writer(fh); wr.writerow(["pu_code", "submission", "received_at", "witness", "timing_lines", "folder"]); wr.writerows(rows)
    ctc_list(d, election, os.path.join(out, "certified_copies_to_request.csv"), state)
    return {"out": out, "packs": len(rows)}


def main(argv=None):
    ap = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    s = ap.add_subparsers(dest="cmd", required=True)
    a = s.add_parser("ctc-list"); a.add_argument("dir"); a.add_argument("election"); a.add_argument("out"); a.add_argument("--state")
    p = s.add_parser("pack"); p.add_argument("dir"); p.add_argument("id", type=int); p.add_argument("out"); p.add_argument("--include-files", action="store_true")
    b = s.add_parser("bundle"); b.add_argument("dir"); b.add_argument("election"); b.add_argument("out"); b.add_argument("--state"); b.add_argument("--include-files", action="store_true")
    x = ap.parse_args(argv)
    if x.cmd == "ctc-list":
        r = ctc_list(x.dir, x.election, x.out, x.state)
    elif x.cmd == "pack":
        r = pack(x.dir, x.id, x.out, x.include_files)
    else:
        r = bundle(x.dir, x.election, x.out, x.state, x.include_files)
    print(json.dumps(r, indent=1))
    return 0


if __name__ == "__main__":
    sys.exit(main())
