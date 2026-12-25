"""Agents `challenges` and `claims`: what fact-checkers and transcription reviewers did, done by AI, in public.

challenges: anyone can challenge one machine reading (POST /api/challenge with the election, the unit, the photo fingerprint shown in the public line, and the row).
  Two further AI models, different from the ones that made the reading, read only that cell, blind. If they agree on a different value, the reading is corrected
  (write-once correction record, applied everywhere from then on); if they disagree with each other, the cell becomes unreadable; if they agree with it, it is confirmed.
  The outcome is published either way, and every finding that relied on the cell is re-checked; one that no longer holds is withdrawn in public.
claims: anyone can send a circulating image of a result sheet (POST /api/blob, then /api/claim) or its link, with the unit it is said to show.
  The agent compares it with the witness photos held for that unit (exact file, then visual fingerprint) and, if the operator allows images to go to AI services,
  reads it with the same two-reader method and compares the figures, cell by cell with digit ranges, with the witness photo and with INEC's form.
  The verdict (same picture, a picture sent for another unit, figures match, figures differ, or nothing to compare) is published; the image and the link stay private.
  A link is fetched only from hosts listed in agents.claims.fetch_hosts, robots.txt honoured, images only.
"""
import hashlib
import json
import os
import re
import urllib.parse

import addup
import agents as A
import ag_crosscheck as XC
import ai_reader as AI
import providers as PV
import autoread as AR
import capture as CP
import intake as IN
import investigator as inv
import readqueue as RQ
from evidence_workflow import require
from transcribe import merge

MIME = {".jpg": "image/jpeg", ".png": "image/png", ".webp": "image/webp"}


open_db = A.open_db


def _parties(d):
    return (A.config(d).get("ai_reader") or {}).get("parties") or AR.DEFAULT_PARTIES


def _common(d, m):
    require(isinstance(m, dict), "invalid request")
    el = str(m.get("election") or "").strip().lower()
    require(el in CP.cfg(d)["elections"], "Choose the election.")
    pu = str(m.get("pu_code") or "").strip()
    require(IN.CODE.fullmatch(pu) is not None, "The polling unit code must look like 13/02/03/005.")
    return el, pu


# ------------------------------------------------------------------ intake (called by the capture server)
def receive_challenge(d, m):
    el, pu = _common(d, m)
    photo = str(m.get("photo") or "").strip().lower()
    require(re.fullmatch(r"[0-9a-f]{12,64}", photo) is not None, "Give the photo fingerprint shown in the public record (at least 12 characters).")
    row = str(m.get("row") or "").strip().upper()
    require(row in _parties(d) + AR.ACCOUNT, "Choose the row of the form you are challenging.")
    note = IN.clean_text(m.get("note"), 500)
    db = open_db(d)
    try:
        cid = db.execute("INSERT INTO agent_challenges(received_at,election,pu_code,photo,row,note) VALUES(?,?,?,?,?,?)", (inv.now(), el, pu, photo, row, note)).lastrowid
        db.commit()
    finally:
        db.close()
    return {"challenge": cid, "statement": "Received. Two further AI models will re-read this cell, and the outcome will be published in the public history whatever it is."}


def _store(d, sha):
    p, ext = CP._find(d, sha)
    require(p is not None, "the image was not uploaded yet")
    require(ext in MIME or ext == ".heic", "only photos can be checked")
    od = os.path.join(d, "archive", "objects")
    os.makedirs(od, exist_ok=True)
    dst = os.path.join(od, sha + ext)
    if os.path.abspath(p) != os.path.abspath(dst):
        if os.path.exists(dst):
            os.remove(p)
        else:
            os.replace(p, dst)
    require(hashlib.sha256(open(dst, "rb").read()).hexdigest() == sha, "stored file does not match its fingerprint")
    return ext


def receive_claim(d, m):
    el, pu = _common(d, m)
    sha = str(m.get("sha256") or "").strip().lower() or None
    url = str(m.get("url") or "").strip() or None
    require(sha or url, "Send the image, its link, or both.")
    ext = None
    if sha:
        require(CP.HEX64.fullmatch(sha) is not None, "invalid fingerprint")
        ext = _store(d, sha)
    if url:
        u = urllib.parse.urlparse(url)
        require(u.scheme == "https" and u.hostname and len(url) <= 500, "The link must start with https:// and be under 500 characters.")
    note = IN.clean_text(m.get("note"), 500)
    db = open_db(d)
    try:
        cid = db.execute("INSERT INTO agent_claims(received_at,election,pu_code,file_sha256,ext,url,note) VALUES(?,?,?,?,?,?,?)", (inv.now(), el, pu, sha, ext, url, note)).lastrowid
        db.commit()
    finally:
        db.close()
    return {"claim": cid, "statement": "Received. The image will be compared with the photos and figures CivicLens holds for this unit; the verdict is published, the image and link are not."}


# ------------------------------------------------------------------ challenges agent
def _path(d, sha):
    p, ext = CP._find(d, sha)
    return p, ext


def _rereaders(d, env, exclude):
    cfg = A.config(d).get("ai_reader") or {}
    ps = []
    for c in cfg.get("rereaders") or []:
        p = PV.Provider(c, env)
        if p.model not in exclude and p.model not in [x.model for x in ps]:
            ps.append(p)
    return ps[:2]


def _recheck_published(db, d, sid, parties):
    """After a correction, withdraw every published finding about this photo that no longer holds."""
    out = 0
    R = {(r["submission_id"], r["sha"]): r for r in A.readings(db, include_quarantined=True)}
    inec = XC.latest_inec(db)
    for k, text in db.execute("SELECT key, text FROM agent_published WHERE key LIKE 'ww:%' OR key LIKE 'wi:%'").fetchall():
        parts = k.split(":")
        if parts[0] == "ww" and str(sid) in parts[1:3]:
            a = [r for (s, _), r in R.items() if s == int(parts[1])]
            b = [r for (s, _), r in R.items() if s == int(parts[2])]
            holds = bool(a and b and XC.diffs(a[0]["values"], b[0]["values"])[0])
        elif parts[0] == "wi" and parts[1] == str(sid):
            a = [r for (s, _), r in R.items() if s == sid]
            row = inec.get((parts[2], a[0]["pu_code"])) if a else None
            holds = bool(a and row and XC.diffs(a[0]["values"], XC.inec_values(row, row["parties"]))[0])
        else:
            continue
        if not holds:
            out += A.publish(db, d, "challenges", "withdraw-key:" + k, "finding_withdrawn",
                             "A finding published earlier no longer holds after a public challenge and a re-read, and is withdrawn: \"%s\" %s." % (text[:240] + ("..." if len(text) > 240 else ""), A.NOT_CAUSE.capitalize()))
    for r in db.execute("SELECT id, submission_id, file_sha256, pu_code, election, checks FROM ai_form_reads WHERE submission_id=? AND published=1", (sid,)).fetchall():
        now = [x for x in A.readings(db, include_quarantined=True) if x["read_id"] == r[0]]
        if not now:
            continue
        new = {c["check"]: c["status"] for c in AR.checks({k: {"FIGURE": v} for k, v in now[0]["values"].items()}, parties,
                                                          {"words": now[0]["words"], "parties_printed": now[0]["parties_printed"]})}
        for c in json.loads(r[5] or "[]"):
            if c["status"] == "fails" and new.get(c["check"]) != "fails":
                out += A.publish(db, d, "challenges", "unfail:%d:%s" % (r[0], c["check"]), "finding_withdrawn",
                                 "Polling unit %s (%s), witness photo %s: the published finding that check '%s' fails no longer holds after a public challenge and a re-read, and is withdrawn. %s."
                                 % (r[3], r[4], r[2][:16], c["check"], A.NOT_CAUSE.capitalize()))
    return out


def challenges(d, db, env):
    gate = A.gate_ok(d)
    parties = _parties(d)
    n = {"handled": 0, "corrected": 0, "confirmed": 0, "made_unreadable": 0, "withdrawn": 0}
    for c in db.execute("SELECT * FROM agent_challenges WHERE id NOT IN (SELECT challenge_id FROM agent_challenge_results) ORDER BY id").fetchall():
        R = [r for r in A.readings(db, c["election"], include_quarantined=True) if r["pu_code"] == c["pu_code"] and r["sha"].startswith(c["photo"])]
        def done(outcome, detail):
            db.execute("INSERT INTO agent_challenge_results VALUES(?,?,?,?)", (c["id"], inv.now(), outcome, json.dumps(detail, default=str)))
            n["handled"] += 1
        if not R:
            done("no_reading", {"why": "no machine reading of a photo with that fingerprint for that unit"}); continue
        r = R[0]
        prior = db.execute("SELECT r.challenge_id FROM agent_challenge_results r JOIN agent_challenges c ON c.id=r.challenge_id WHERE c.pu_code=? AND c.row=? AND ? LIKE c.photo || '%' "
                           "AND r.outcome IN ('corrected','confirmed','made_unreadable')", (c["pu_code"], c["row"], r["sha"])).fetchone()
        if prior:
            done("already_reread", {"earlier_challenge": prior[0]}); continue
        old = r["values"].get(c["row"])
        ps = _rereaders(d, env, set(r["models"]))
        if len(ps) < 2:
            done("not_reread", {"why": "two re-reader models different from the original readers are not configured (ai_reader.rereaders)"}); continue
        p, ext = _path(d, r["sha"])
        if not p or ext not in MIME:
            done("not_reread", {"why": "photo not available in a readable format"}); continue
        img = open(p, "rb").read()
        key = c["row"] + "|FIGURE"
        task = AR.task_for(parties)
        vals, raws = [], []
        for prov in ps:
            v, raw, _ = AI.read_cells(prov, img, MIME[ext], task, keys=[key])
            vals.append(v[key]); raws.append({"model": prov.model, "raw": raw})
        new, conflict = merge(vals[0], vals[1])
        if conflict:
            new = None
        detail = {"read_id": r["read_id"], "row": c["row"], "old": old, "rereads": vals, "new": new, "models": [x.model for x in ps], "raw": raws}
        if new == old and not conflict:
            outcome = "confirmed"
        else:
            outcome = "made_unreadable" if new is None else "corrected"
            db.execute("INSERT INTO agent_corrections(submission_id,file_sha256,cell,old,new,at,record) VALUES(?,?,?,?,?,?,?)",
                       (r["submission_id"], r["sha"], key, json.dumps(old), json.dumps(new), inv.now(), json.dumps(detail, default=str)))
        done(outcome, detail)
        n[outcome] += 1
        text = ("Re-read after a public challenge: polling unit %s (%s), witness photo %s, row %s. Earlier machine reading: %s. Two further AI models (%s), reading this cell blind, give %s. "
                "The reading is %s. %s." % (c["pu_code"], c["election"], r["sha"][:16], c["row"], A.fmt(old), ", ".join(detail["models"]), " and ".join(A.fmt(v) for v in vals),
                                             {"confirmed": "confirmed", "corrected": "corrected to %s" % A.fmt(new), "made_unreadable": "now treated as unreadable, because the two re-readers disagree"}[outcome],
                                             A.NOT_CAUSE.capitalize()))
        if gate:
            A.publish(db, d, "challenges", "challenge:%d" % c["id"], "challenge_outcome", text)
        else:
            A.hold(db, "challenges", "challenge:%d" % c["id"], "challenge_outcome", text, "accuracy gate not passed")
        if outcome != "confirmed":
            n["withdrawn"] += _recheck_published(db, d, r["submission_id"], parties)
    return n


# ------------------------------------------------------------------ claims agent
def _fetch(d, url):
    import crawler
    hosts = A.acfg(d, "claims").get("fetch_hosts") or []
    host = urllib.parse.urlparse(url).hostname
    if host not in hosts:
        return None, None, "the link's host is not in the list of hosts CivicLens fetches from"
    c = crawler.Crawler({"allowed_hosts": hosts, "delay": 1.0})
    if not c.can_fetch(url):
        return None, None, "robots.txt does not allow fetching this link"
    code, h, data, final, _ = c.get(url, max_bytes=15_000_000)
    ctype = (h.get("Content-Type") or h.get("content-type") or "").split(";")[0].strip().lower()
    if code != 200 or not ctype.startswith("image/"):
        return None, None, "the link did not return an image (status %s, %s)" % (code, ctype or "no type")
    s = IN.sniff(data[:64] + b"\0" * 16)
    if not s or s[1] != "image" or s[0] not in MIME:
        return None, None, "the image format is not one CivicLens reads"
    return data, s[0], None


def claims(d, db, env):
    db.executescript(XC.FP_SCHEMA)
    gate = A.gate_ok(d)
    acfg = A.config(d).get("ai_reader") or {}
    to_ai = bool(A.acfg(d, "claims").get("send_to_ai")) and bool(acfg.get("readers"))
    parties = _parties(d)
    n = {"checked": 0, "published": 0}
    queue = RQ.state(db, "claim")
    for c in db.execute("SELECT * FROM agent_claims WHERE id NOT IN (SELECT claim_id FROM agent_claim_results) ORDER BY id").fetchall():
        if not RQ.due(queue.get(str(c["id"]))):
            continue
        detail, data, ext = {}, None, c["ext"]
        if c["file_sha256"]:
            p, ext = _path(d, c["file_sha256"])
            data = open(p, "rb").read() if p else None
            sha = c["file_sha256"]
        else:
            data, ext, why = _fetch(d, c["url"])
            if data is None:
                db.execute("INSERT INTO agent_claim_results VALUES(?,?,?,?)", (c["id"], inv.now(), "not_fetched", json.dumps({"why": why})))
                n["checked"] += 1; continue
            sha = hashlib.sha256(data).hexdigest()
            od = os.path.join(d, "archive", "objects"); os.makedirs(od, exist_ok=True)
            dst = os.path.join(od, sha + ext)
            if not os.path.exists(dst):
                open(dst, "wb").write(data)
        detail["file_sha256"] = sha
        same = [dict(r) for r in db.execute("SELECT submission_id, pu_code, election FROM photo_fp WHERE file_sha256=?", (sha,))]
        near = []
        try:
            import imgfp
            h, _, _ = imgfp.dhash(data)
            idx, fps = XC._index(db)
            cand = set()
            for b in XC._bands(h):
                cand |= idx.get(b, set())
            for key in cand:
                dist = bin(h ^ fps[key][0]).count("1")
                if dist <= int(A.acfg(d, "reuse").get("max_distance_bits", 12)) and key[0] != sha:
                    near.append({"submission_id": key[1], "pu_code": fps[key][2], "election": fps[key][1], "distance": dist})
        except Exception:
            pass
        match = [x for x in same + near if x["election"] == c["election"]]
        verdict, lines, ai_based = None, [], False
        if any(x["pu_code"] == c["pu_code"] for x in match):
            verdict = "same_picture"
            lines.append("it is the same picture as a witness's photo of that unit held by CivicLens" + (" (a re-saved or re-sized copy)" if not any(x["pu_code"] == c["pu_code"] for x in same) else ""))
        elif match:
            verdict = "picture_of_other_unit"
            lines.append("it is the same picture as a witness's photo held by CivicLens for a different unit, %s, so it cannot be the form of %s" % (match[0]["pu_code"], c["pu_code"]))
        witness = [r for r in A.readings(db, c["election"]) if r["pu_code"] == c["pu_code"]]
        inec = XC.latest_inec(db).get((c["election"], c["pu_code"]))
        if verdict is None and to_ai and ext in MIME:
            try:
                rec = AI.run(data, MIME[ext], AR.task_for(parties), dict(acfg, _data=d, backups=[]), env, table_checks=False)     # only the certified pair may check a claim
                vals = {k: v.get("FIGURE") for k, v in rec["values"].items()}
                detail["reading"] = vals; detail["models"] = AR.models_of(rec)
                ai_based = True
                cmp_ = []
                for w in witness:
                    ds, tot = XC.diffs(vals, w["values"])
                    if ds and gate:
                        ds, _ = XC.confirm_diffs(d, db, env, ds, [(sha, 0, detail["models"]), (w["sha"], 1, w["models"])]); tot = len(ds)
                    cmp_.append(("the witness photo %s" % w["sha"][:16], ds, tot))
                if inec:
                    ds, tot = XC.diffs(vals, XC.inec_values(inec, inec["parties"]))
                    if ds and gate:
                        ds, _ = XC.confirm_diffs(d, db, env, ds, [(sha, 0, detail["models"])]); tot = len(ds)
                    cmp_.append(("INEC's published form for the unit (version %d)" % inec["version"], ds, tot))
                if not cmp_:
                    verdict = "nothing_to_compare"
                    lines.append("CivicLens holds no witness photo and no INEC form figures for that unit yet; its figures are recorded for later comparison")
                elif any(t for _, _, t in cmp_):
                    verdict = "figures_differ"
                    for who, ds, tot in cmp_:
                        if tot:
                            lines.append("its figures differ from %s in %d place(s): %s (image against %s)" % (who, tot, "; ".join("%s %s against %s" % (k, A.fmt(x), A.fmt(y)) for k, x, y in ds), who.split(" (")[0]))
                        else:
                            lines.append("its figures are consistent with %s" % who)
                else:
                    verdict = "figures_match"
                    lines.append("its figures are consistent with " + " and with ".join(w for w, _, _ in cmp_))
            except AI.ReaderUnavailable as e:
                RQ.log(db, "claim", str(c["id"]), "unavailable", e)
                n["waiting"] = n.get("waiting", 0) + 1
                continue                                                       # the claim stays open and is tried again
            except Exception as e:
                detail["error"] = str(e)[:300]
        if verdict is None:
            verdict = "nothing_to_compare"
            lines.append("no witness photo of that unit is the same picture, and its figures were not read" + ("" if to_ai else " (reading submitted images with AI is switched off)"))
        db.execute("INSERT INTO agent_claim_results VALUES(?,?,?,?)", (c["id"], inv.now(), verdict, json.dumps(dict(detail, same=same, near=near), default=str)))
        n["checked"] += 1
        text = ("Image sent to CivicLens for checking, said to show the result form of polling unit %s (%s), fingerprint %s: %s.%s %s." %
                (c["pu_code"], c["election"], sha[:16], "; ".join(lines), (" Machine-read by independent AI models (%s)." % ", ".join(detail["models"])) if ai_based else "", A.NOT_CAUSE.capitalize()))
        key = "claim:%d" % c["id"]
        if verdict == "nothing_to_compare":
            A.hold(db, "claims", key, "claim_check", text, "nothing to compare yet")
        elif ai_based and not gate:
            A.hold(db, "claims", key, "claim_check", text, "accuracy gate not passed")
        else:
            n["published"] += A.publish(db, d, "claims", key, "claim_check", text)
    return n
