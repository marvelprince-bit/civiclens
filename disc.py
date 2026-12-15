#!/usr/bin/env python3
"""CivicLens discrepancy log 0.1: every place where documents do not agree, logged with its evidence level, kept for good, packaged for a court on request.

    python disc.py refresh DIR                    run every rule again over everything held, log what is found, mark what no longer holds as cleared
    python disc.py list DIR [--kind K] [--level L] [--status open|cleared]
    python disc.py show DIR ID                     the item, its history and the documents behind it
    python disc.py bundle DIR ID [--out FOLDER]   a self-contained evidence package for one item (private; never published)

What a logged item is: a prompt to open two documents and look. It is not proof of anything and not a claim about anyone. A difference can have ordinary causes (a typing slip,
a late upload, a form not yet loaded, a misreading by the AI). Each item carries its evidence level:
  Established  it rests on documents and figures nobody had to read by machine, or on figures a person confirmed, so anyone can reproduce it from the files.
  Preliminary  it rests on an AI reading, an image similarity, or a single person's observation that has not been confirmed.
Nothing is deleted. When a rule stops holding (a person corrects a figure), the item is marked cleared with the time and stays in the history. The same rules run on every unit.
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
import results as R

SCHEMA = """
CREATE TABLE IF NOT EXISTS discrepancies(id TEXT PRIMARY KEY, election TEXT, kind TEXT, scope TEXT, detail TEXT, level TEXT, status TEXT, first_seen TEXT, last_seen TEXT, cleared_at TEXT, shas TEXT);
CREATE TABLE IF NOT EXISTS discrepancy_history(id TEXT, ts TEXT, change TEXT, level TEXT, detail TEXT);
"""
KINDS = {"sum_differs": "Figures on a form do not add up as printed", "header_mismatch": "Unit code on the form differs from the unit it is listed under",
         "same_file": "The same file is listed for more than one unit", "same_link": "The same link is listed for more than one unit", "same_doc": "The same document is listed for more than one unit",
         "chain_differs": "Sum of the parts differs from the total published above them", "chain_arith": "A published total does not add up as printed",
         "near_duplicate_image": "Forms for different units look visually near identical", "observation": "A person looking at a form reports something unusual on it",
         "unit_not_in_list": "A form is listed for a unit that is not in the latest polling unit list"}
OBS_TEXT = {"overwriting": "overwriting", "strikethrough": "strike-through", "correction_fluid": "correction fluid", "signature_missing": "no signature in a signature box",
            "stamp_missing": "no stamp where one is printed", "words_digits_mismatch": "figures in words that differ from the digits", "other_handwritten_note": "an extra handwritten note",
            "page_cut_off": "a page that is cut off", "not_a_result_form": "a page that is not a result form"}


def open_db(d):
    import reader
    import suspect
    db = reader.open_db(d)
    db.executescript(SCHEMA)
    db.executescript(suspect.SCHEMA)
    return db


def did(election, kind, scope):
    return hashlib.sha256(("%s|%s|%s" % (election, kind, scope)).encode()).hexdigest()[:12]


def item(election, kind, scope, detail, level, shas=()):
    return {"id": did(election, kind, scope), "election": election, "kind": kind, "scope": scope, "detail": detail, "level": level, "shas": sorted(set(s for s in shas if s))}


def _units(db):
    rows = db.execute("SELECT r.*, u.state, u.lga, u.ward FROM pu_results r JOIN pu_units u ON u.election=r.election AND u.pu_code=r.pu_code "
                      "WHERE r.version=(SELECT MAX(version) FROM pu_results WHERE election=r.election AND pu_code=r.pu_code)").fetchall()
    return rows


def rules(d, db):
    import reader
    found = []
    # 1. figures that do not add up as printed
    for u in _units(db):
        if u["status"] != "differs":
            continue
        bad = [c for c in json.loads(u["checks"]) if c["status"] == "differs"]
        lvl = "Preliminary" if u["source"] == "inec-form-ai" else "Established"
        found.append(item(u["election"], "sum_differs", u["pu_code"], {"unit": u["pu_code"], "state": u["state"], "form_url": u["form_url"], "source": u["source"],
                                                                      "checks": [{"check": c["label"], "detail": c["detail"]} for c in bad]}, lvl, [u["form_sha256"]]))
    # 2. unit code on the form against the unit it is listed under
    for s in db.execute("SELECT * FROM form_status WHERE reading IN ('agreed','confirmed','disputed')").fetchall():
        r = db.execute("SELECT json FROM form_reads WHERE election=? AND pu_code=? AND form_sha256=? AND ok=1 ORDER BY pass_no LIMIT 1", (s["election"], s["pu_code"], s["form_sha256"])).fetchone()
        if not r:
            continue
        read_code = reader.norm_code(json.loads(r["json"])["header"]["pu_code"])
        if read_code and read_code != reader.norm_code(s["pu_code"]):
            ents = reader.last_entries(db, s["election"], s["pu_code"], s["form_sha256"])
            by_person = any(e["pu_code"] == read_code for e in ents.values())
            found.append(item(s["election"], "header_mismatch", s["pu_code"], {"listed_under": s["pu_code"], "code_on_form": read_code}, "Established" if by_person else "Preliminary", [s["form_sha256"]]))
    # 3. same file, link or document listed for several units (no reading involved)
    try:
        import irev
        for el, x in irev.read_forms(d).items():
            for kind, key in (("same_file", "same_file"), ("same_link", "same_link"), ("same_doc", "same_doc")):
                for k, codes in x["checks"][key]:
                    found.append(item(el, kind, k, {"units": codes, "value": k}, "Established", [k] if kind == "same_file" else []))
    except Exception:
        pass
    # 4. things people saw on the form: ticked at the desk, or an AI suspicion that two people checked and saw. A suspicion seen by only one person stays private.
    seen = {}
    for el, code, sha in {(r["election"], r["pu_code"], r["form_sha256"]) for r in db.execute("SELECT election, pu_code, form_sha256 FROM form_entries").fetchall()}:
        for name, e in reader.last_entries(db, el, code, sha).items():
            for o in e["observations"]:
                seen.setdefault((el, code, sha, o), set()).add(name)
    import suspect
    as_obs = {"words_differ_from_digits": "words_digits_mismatch"}
    for sp in db.execute("SELECT * FROM suspicions").fetchall():
        o = as_obs.get(sp["kind"], sp["kind"])
        if o in OBS_TEXT and suspect.status(db, sp["id"], suspect.threshold(d)) == "confirmed":
            last = {}
            for c in db.execute("SELECT checker, verdict FROM suspicion_checks WHERE suspicion_id=? ORDER BY id", (sp["id"],)).fetchall():
                last[c["checker"]] = c["verdict"]
            seen.setdefault((sp["election"], sp["pu_code"], sp["form_sha256"], o), set()).update(n for n, v in last.items() if v == "seen")
    for (el, code, sha, o), names in seen.items():
        found.append(item(el, "observation", "%s|%s" % (code, o), {"unit": code, "observed": OBS_TEXT.get(o, o), "people_who_saw_it": len(names)}, "Established" if len(names) >= 2 else "Preliminary", [sha]))
    # 5. the chain of totals
    try:
        import chain
        found += chain.items(d, db)
    except ImportError:
        pass
    # 6. near identical images
    try:
        import imgfp
        found += imgfp.items(d, db)
    except ImportError:
        pass
    # 7. a form for a unit that INEC's latest polling unit list does not contain (only when a list is loaded)
    try:
        import pulist
        db.executescript(pulist.SCHEMA)
        for el in {r["election"] for r in _units(db)}:
            codes, label = pulist.latest_codes(db, el)
            if codes is None:
                continue
            for u in _units(db):
                if u["election"] == el and u["pu_code"] not in codes:
                    found.append(item(el, "unit_not_in_list", u["pu_code"], {"unit": u["pu_code"], "list": label, "form_url": u["form_url"]}, "Established", [u["form_sha256"]]))
    except ImportError:
        pass
    return found


def refresh(d, publish=True):
    db = open_db(d)
    st = {"new": 0, "changed": 0, "cleared": 0, "reopened": 0, "open": 0}
    try:
        found = {x["id"]: x for x in rules(d, db)}
        now = inv.now()
        evs = []
        for i, x in found.items():
            cur = db.execute("SELECT * FROM discrepancies WHERE id=?", (i,)).fetchone()
            det = json.dumps(x["detail"], sort_keys=True, ensure_ascii=False)
            shas = json.dumps(x["shas"])
            if not cur:
                db.execute("INSERT INTO discrepancies VALUES(?,?,?,?,?,?,?,?,?,?,?)", (i, x["election"], x["kind"], x["scope"], det, x["level"], "open", now, now, None, shas))
                db.execute("INSERT INTO discrepancy_history VALUES(?,?,?,?,?)", (i, now, "logged", x["level"], det))
                st["new"] += 1
                evs.append("Logged: %s (%s, %s). Evidence level: %s. A prompt to open the documents, not a finding about anyone." % (KINDS[x["kind"]], x["election"], x["scope"].split("|")[0][:60], x["level"]))
            else:
                reopened = cur["status"] == "cleared"
                if reopened or cur["level"] != x["level"] or cur["detail"] != det:
                    db.execute("INSERT INTO discrepancy_history VALUES(?,?,?,?,?)", (i, now, "reopened" if reopened else "updated", x["level"], det))
                    if reopened:
                        st["reopened"] += 1
                    else:
                        st["changed"] += 1
                        if cur["level"] != x["level"]:
                            evs.append("Evidence level changed from %s to %s: %s (%s, %s)." % (cur["level"], x["level"], KINDS[x["kind"]], x["election"], x["scope"].split("|")[0][:60]))
                db.execute("UPDATE discrepancies SET detail=?, level=?, status='open', last_seen=?, cleared_at=NULL, shas=? WHERE id=?", (det, x["level"], now, shas, i))
        for cur in db.execute("SELECT * FROM discrepancies WHERE status='open'").fetchall():
            if cur["id"] not in found:
                db.execute("UPDATE discrepancies SET status='cleared', cleared_at=? WHERE id=?", (now, cur["id"]))
                db.execute("INSERT INTO discrepancy_history VALUES(?,?,?,?,?)", (cur["id"], now, "cleared", cur["level"], cur["detail"]))
                st["cleared"] += 1
                evs.append("Cleared: %s (%s, %s) no longer holds on the latest documents and readings. It stays in the log." % (KINDS[cur["kind"]], cur["election"], cur["scope"].split("|")[0][:60]))
        for t in evs[:60]:
            inv.event(db, "discrepancy_logged", t, author="system")
        if len(evs) > 60:
            inv.event(db, "discrepancy_logged", "%d more changes to the discrepancy log in this update. See the data file." % (len(evs) - 60), author="system")
        st["open"] = db.execute("SELECT COUNT(*) FROM discrepancies WHERE status='open'").fetchone()[0]
        write_csv(db, d)
        db.commit()
        if publish and evs:
            inv.publish(db, d, "election", inv.load_config(d).get("publisher", "operator"))
            db.commit()
    finally:
        db.close()
    return st


def write_csv(db, d):
    import csv
    rows = db.execute("SELECT * FROM discrepancies ORDER BY election, kind, scope").fetchall()
    buf = io.StringIO()
    w = csv.writer(buf, lineterminator="\n")
    w.writerow(["id", "election", "kind", "what", "scope", "evidence_level", "status", "first_logged", "last_seen", "cleared_at", "document_fingerprints", "detail"])
    for r in rows:
        w.writerow([R.csv_cell(x) for x in (r["id"], r["election"], r["kind"], KINDS[r["kind"]], r["scope"], r["level"], r["status"], r["first_seen"], r["last_seen"], r["cleared_at"] or "",
                                           " ".join(json.loads(r["shas"])), r["detail"])])
    data = buf.getvalue().encode("utf-8")
    os.makedirs(os.path.join(d, "public", "results"), exist_ok=True)
    with open(os.path.join(d, "public", "results", "discrepancies.csv"), "wb") as fh:
        fh.write(data)
    db.execute("INSERT OR REPLACE INTO datasets(name,path,sha256,rows,updated,note) VALUES(?,?,?,?,?,?)", ("discrepancies", "results/discrepancies.csv", hashlib.sha256(data).hexdigest(), len(rows), inv.now(),
               "Every logged discrepancy with its evidence level and the fingerprints of the documents behind it. Prompts to open documents, not findings about anyone."))


def read(d, kind=None, level=None, status=None):
    if not os.path.exists(os.path.join(d, "ledger.sqlite")):
        return []
    db = open_db(d)
    try:
        q, a = "SELECT * FROM discrepancies WHERE 1=1", []
        for col, v in (("kind", kind), ("level", level), ("status", status)):
            if v:
                q += " AND %s=?" % col
                a.append(v)
        out = []
        for r in db.execute(q + " ORDER BY election, kind, scope", a).fetchall():
            x = dict(r)
            x["detail"] = json.loads(r["detail"])
            x["shas"] = json.loads(r["shas"])
            out.append(x)
        return out
    finally:
        db.close()


def history(d, i):
    db = open_db(d)
    try:
        return [dict(r) for r in db.execute("SELECT ts, change, level, detail FROM discrepancy_history WHERE id=? ORDER BY rowid", (i,)).fetchall()]
    finally:
        db.close()


def bundle(d, i, out=None):
    """A package a lawyer or a court can check without trusting us: the item, its history, the documents, every reading and entry, and the fingerprints."""
    import reader
    db = open_db(d)
    try:
        x = db.execute("SELECT * FROM discrepancies WHERE id=?", (i,)).fetchone()
        if not x:
            raise SystemExit("No such item.")
        item_ = dict(x)
        item_["detail"], item_["shas"] = json.loads(x["detail"]), json.loads(x["shas"])
        units = set()
        det = item_["detail"]
        for k in ("unit", "listed_under"):
            if det.get(k):
                units.add(det[k])
        units.update(det.get("units", []) if isinstance(det.get("units"), list) else [])
        if item_["kind"] in ("observation", "header_mismatch", "sum_differs"):
            units.add(item_["scope"].split("|")[0])
        files, reads, entries = {}, [], []
        for u in sorted(units):
            for r in db.execute("SELECT * FROM irev_forms WHERE election=? AND pu_code=? ORDER BY version", (x["election"], u)).fetchall():
                if r["form_sha256"]:
                    p, ext = reader.object_path(d, r["form_sha256"], r["form_url"] or "")
                    if os.path.exists(p):
                        files["forms/%s%s" % (r["form_sha256"], ext)] = p
            for r in db.execute("SELECT * FROM form_reads WHERE election=? AND pu_code=? ORDER BY pass_no", (x["election"], u)).fetchall():
                reads.append({k: r[k] for k in ("pu_code", "form_sha256", "pass_no", "reader", "read_at", "ok", "json", "error")})
            for r in db.execute("SELECT * FROM form_entries WHERE election=? AND pu_code=? ORDER BY id", (x["election"], u)).fetchall():
                entries.append({k: r[k] for k in ("pu_code", "form_sha256", "typist", "entered_at", "fields")})
        for s in item_["shas"]:
            for p in (os.path.join(d, "archive", "objects", f) for f in os.listdir(os.path.join(d, "archive", "objects")) if f.startswith(s)):
                files.setdefault("forms/" + os.path.basename(p), p)
        lp = os.path.join(d, "public", "changelog.jsonl")
        head = None
        if os.path.exists(lp):
            with open(lp, "rb") as fh:
                ls = [z for z in fh.read().splitlines() if z.strip()]
            head = {"entries": len(ls), "last_entry_sha256": hashlib.sha256(ls[-1]).hexdigest() if ls else None}
        leads = []
        try:
            import suspect
            for sp in db.execute("SELECT * FROM suspicions WHERE election=? ORDER BY score DESC", (x["election"],)).fetchall():
                if sp["pu_code"] in units:
                    leads.append({"id": sp["id"], "pu_code": sp["pu_code"], "kind": sp["kind"], "what": suspect.TEXT[sp["kind"]], "detail": json.loads(sp["detail"]), "status": suspect.status(db, sp["id"], suspect.threshold(d)),
                                  "checks": [dict(c) for c in db.execute("SELECT checker, verdict, note, checked_at FROM suspicion_checks WHERE suspicion_id=? ORDER BY id", (sp["id"],)).fetchall()]})
        except Exception:
            pass
        manifest = {"made_at": inv.now(), "item": item_, "private_leads_about_these_units": leads,
                    "private_leads_note": "Leads are suspicions logged by the AI for a person to check. They are not findings. Unchecked or dismissed leads are included so nothing is hidden.", "history": history(d, i), "ai_readings": reads, "typed_entries": entries, "public_history_head": head,
                    "files": {k: hashlib.sha256(open(p, "rb").read()).hexdigest() for k, p in sorted(files.items())},
                    "how_to_check": ["Each file's SHA-256 above must equal the sha256 of the file in the forms folder (the file name is the same fingerprint).",
                                     "Open the forms and compare the figures with the item.", "The history head shows where the public hash-chained history stood when this package was made.",
                                     "This package shows documents and readings. It does not decide why they differ."]}
        mdata = json.dumps(manifest, indent=1, ensure_ascii=False).encode("utf-8")
        out = out or os.path.join(d, "bundles")
        os.makedirs(out, exist_ok=True)
        zp = os.path.join(out, "evidence_%s.zip" % i)
        with zipfile.ZipFile(zp, "w", zipfile.ZIP_DEFLATED) as z:
            z.writestr("manifest.json", mdata)
            for k, p in sorted(files.items()):
                z.write(p, k)
        inv.event(db, "evidence_bundle_made", "An evidence package was made for logged item %s (%s). Its manifest fingerprint is %s. The package is private." % (i, KINDS[x["kind"]], hashlib.sha256(mdata).hexdigest()[:16]), author="system")
        db.commit()
        inv.publish(db, d, "election", inv.load_config(d).get("publisher", "operator"))
        db.commit()
        return zp
    finally:
        db.close()


def main(argv=None):
    ap = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    sub = ap.add_subparsers(dest="cmd", required=True)
    r = sub.add_parser("refresh"); r.add_argument("dir")
    l = sub.add_parser("list"); l.add_argument("dir"); l.add_argument("--kind"); l.add_argument("--level"); l.add_argument("--status")
    s = sub.add_parser("show"); s.add_argument("dir"); s.add_argument("id")
    b = sub.add_parser("bundle"); b.add_argument("dir"); b.add_argument("id"); b.add_argument("--out")
    a = ap.parse_args(argv)
    if a.cmd == "refresh":
        print(json.dumps(refresh(a.dir), indent=1))
    elif a.cmd == "list":
        for x in read(a.dir, a.kind, a.level, a.status):
            print("%s | %s | %s | %s | %s | %s" % (x["id"], x["election"], KINDS[x["kind"]], x["scope"].split("|")[0], x["level"], x["status"]))
    elif a.cmd == "show":
        print(json.dumps({"item": [x for x in read(a.dir) if x["id"] == a.id], "history": history(a.dir, a.id)}, indent=1, ensure_ascii=False))
    else:
        print(bundle(a.dir, a.id, a.out))
    return 0


if __name__ == "__main__":
    sys.exit(main())
