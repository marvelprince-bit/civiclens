"""Agent `forensics`: the document and field examination that Testigo Digital (Proyecto FITE) and GroundWatch describe, done for every photo, kept as private LEADS.

Principles adopted (from Testigo Digital's published methodology, credited, no code or text reused): numbers matching does not establish visual identity, so
numeric and visual integrity are examined separately; AI output is never published as a finding without mathematical, visual or documentary confirmation;
originals are never modified (every measurement here works on a copy in memory).

For every witness form photo and every form copy kept from INEC's portal:
  file      format, size, dimensions, SHA-256
  metadata  EXIF date and time, camera make and model, editing software named in the file (Photoshop, GIMP, Snapseed, PicsArt, Lightroom, Canva and others),
            GPS present or not
  compression  JPEG quantisation quality estimate; error-level map (re-saved at quality 90): how uneven the difference is across the page, as a ratio of the
            brightest block to the median block (re-touched regions often stand out; so do stamps and dark ink, so this is a lead, never a finding)
  copy-move identical textured blocks at the same offset many times over (a region copied inside the image); printed grids repeat too, so the offset is
            recorded for a person or a second model to look at
  visual    optional (agents.forensics.ai_visual): two AI models, blind, describe corrections or overwriting per row, the presence of the stamp and the presiding
            officer's signature, the number of party agents' signatures, and whether the sheet is cut, torn or incomplete; only what both report is kept
Field checks for witness submissions (GroundWatch's advertised checks, implemented here independently):
  the photo's EXIF time against the phone's time at sending; the photo's EXIF GPS against the location the witness shared; two witnesses of one unit more than
  3 km apart; one connection sending photos for many units within minutes ("rapid batch").
Nothing here is published line by line. The public sees counts (public/agents/forensics_summary.json); the leads go into the private tribunal index for a
person to examine, because a lead is a reason to look, not evidence.
"""
import io
import json
import math
import os

import agents as A
import investigator as inv
import readqueue as RQ

FSCHEMA = """
CREATE TABLE IF NOT EXISTS forensic_exams(file_sha256 TEXT, source TEXT, ref TEXT, election TEXT, pu_code TEXT, at TEXT, facts TEXT, leads TEXT, PRIMARY KEY(file_sha256, source, ref));
CREATE TRIGGER IF NOT EXISTS forensic_exams_no_update BEFORE UPDATE ON forensic_exams BEGIN SELECT RAISE(ABORT,'forensic_exams is write-once'); END;
CREATE TABLE IF NOT EXISTS field_leads(key TEXT PRIMARY KEY, at TEXT, kind TEXT, submissions TEXT, detail TEXT);
CREATE TRIGGER IF NOT EXISTS field_leads_no_update BEFORE UPDATE ON field_leads BEGIN SELECT RAISE(ABORT,'field_leads is write-once'); END;
"""
EDITORS = ("photoshop", "gimp", "snapseed", "picsart", "lightroom", "pixelmator", "affinity", "canva", "paint.net", "inshot", "photo editor", "polarr", "facetune", "fotor",
           "pixlr", "remini", "photoroom", "meitu")
VISUAL_PROMPT = """You are examining a photographed Nigerian polling unit result form (EC8A) for its physical condition. Describe only what you can see; never guess.
Answer with JSON only:
{"corrected_rows": ["row names where a figure is overwritten, crossed out, or covered with correction fluid"],
 "stamp_present": true or false or null, "presiding_officer_signature_present": true or false or null, "party_agent_signatures": number or null,
 "cut_torn_or_incomplete": true or false or null, "notes": "one short sentence"}
"""
STANDARD_LUMA = [16, 11, 10, 16, 24, 40, 51, 61, 12, 12, 14, 19, 26, 58, 60, 55, 14, 13, 16, 24, 40, 57, 69, 56, 14, 17, 22, 29, 51, 87, 80, 62, 18, 22, 37, 56, 68, 109, 103, 77,
                 24, 35, 55, 64, 81, 104, 113, 92, 49, 64, 78, 87, 103, 121, 120, 101, 72, 92, 95, 98, 112, 100, 103, 99]


def jpeg_quality(im):
    """IJG quality estimate from the luminance table (inverse of the standard scaling)."""
    q = getattr(im, "quantization", None)
    if not q or 0 not in q:
        return None
    t = list(q[0])
    ratio = sum(t) / float(sum(STANDARD_LUMA))
    if ratio <= 0:
        return None
    s = ratio * 100
    return int(round(100 - s / 2)) if s <= 100 else int(round(5000 / s))


def ela_ratio(im):
    from PIL import Image, ImageChops
    import numpy as np
    g = im.convert("RGB")
    if max(g.size) > 1600:
        g.thumbnail((1600, 1600))
    b = io.BytesIO(); g.save(b, "JPEG", quality=90)
    diff = np.asarray(ImageChops.difference(g, Image.open(io.BytesIO(b.getvalue()))).convert("L"), dtype=np.float32)
    h, w = diff.shape
    bs = 32
    blocks = diff[: h // bs * bs, : w // bs * bs].reshape(h // bs, bs, w // bs, bs).mean(axis=(1, 3)).ravel()
    med = float(np.median(blocks)) + 0.5
    return round(float(blocks.max()) / med, 2), round(float(diff.mean()), 3)


def copy_move(im, min_matches=150, block=16, max_group=12, max_width=4200):
    """Regions copied inside one image. Every 16x16 position (step 1) is described by its 4x4 grid of 4x4-pixel means, quantised; textured positions with an
    identical description are grouped; a copied region gives hundreds of pairs at one offset. Patterns that repeat more than max_group times (printed grids,
    ruled lines) are ignored, because a copy shows up as a pair, not a crowd. The page is reduced only by a whole factor, so offsets stay exact."""
    import numpy as np
    g = im.convert("L")
    k = max(1, -(-g.size[0] // max_width))
    if k > 1:
        g = g.resize((g.size[0] // k, g.size[1] // k), resample=0)
    a = np.asarray(g, dtype=np.float64)
    h, w = a.shape
    if h < 64 or w < 64:
        return None
    I = np.pad(a, ((1, 0), (1, 0))).cumsum(0).cumsum(1)
    I2 = np.pad(a * a, ((1, 0), (1, 0))).cumsum(0).cumsum(1)
    def box(S, n):
        return (S[n:, n:] - S[:-n, n:] - S[n:, :-n] + S[:-n, :-n]) / (n * n)
    cell = box(I, 4)                                   # mean of the 4x4 cell starting at each pixel
    mean16, sq16 = box(I, block), box(I2, block)
    std = np.sqrt(np.maximum(sq16 - mean16 ** 2, 0))
    H, W = h - block + 1, w - block + 1
    key = np.zeros((H, W), dtype=np.uint64)
    for i in range(4):
        for j in range(4):
            q = np.clip(cell[4 * i:4 * i + H, 4 * j:4 * j + W] // 16, 0, 15).astype(np.uint64)
            key = (key << np.uint64(4)) | q
    mask = std[:H, :W] >= 18
    ys, xs = np.nonzero(mask)
    if len(ys) == 0:
        return None
    ks = key[ys, xs]
    order = np.argsort(ks, kind="stable")
    ks, ys, xs = ks[order], ys[order], xs[order]
    starts = np.flatnonzero(np.r_[True, ks[1:] != ks[:-1]])
    ends = np.r_[starts[1:], len(ks)]
    offs = {}
    for s_, e_ in zip(starts, ends):
        n_ = e_ - s_
        if n_ < 2 or n_ > max_group:
            continue
        for p in range(s_, e_):
            for q in range(p + 1, e_):
                dx, dy = int(xs[q] - xs[p]), int(ys[q] - ys[p])
                if dx * dx + dy * dy < (2 * block) ** 2:
                    continue
                if dx < 0 or (dx == 0 and dy < 0):
                    dx, dy = -dx, -dy
                offs[(dx, dy)] = offs.get((dx, dy), 0) + 1
    if not offs:
        return None
    (dx, dy), c = max(offs.items(), key=lambda kv: kv[1])
    return {"offset": [dx * k, dy * k], "matching_positions": c, "scale": k} if c >= min_matches else None


def exif_facts(im):
    out = {}
    try:
        ex = im.getexif()
    except Exception:
        return out
    tags = {271: "make", 272: "model", 305: "software", 306: "datetime", 36867: "datetime_original"}
    for k, name in tags.items():
        v = ex.get(k)
        if v:
            out[name] = str(v)[:100]
    try:
        sub = ex.get_ifd(0x8769)
        if sub.get(36867):
            out["datetime_original"] = str(sub.get(36867))[:40]
    except Exception:
        pass
    try:
        gps = ex.get_ifd(0x8825)
        if gps and gps.get(2) and gps.get(4):
            def deg(v, ref):
                d_ = float(v[0]) + float(v[1]) / 60 + float(v[2]) / 3600
                return -d_ if ref in ("S", "W") else d_
            out["gps"] = {"lat": deg(gps[2], gps.get(1)), "lon": deg(gps[4], gps.get(3))}
    except Exception:
        pass
    return out


def examine(data):
    from PIL import Image
    im = Image.open(io.BytesIO(data))
    facts = {"format": im.format, "width": im.size[0], "height": im.size[1], "bytes": len(data)}
    facts.update(exif_facts(im))
    leads = []
    sw = (facts.get("software") or "").lower()
    if any(e in sw for e in EDITORS):
        leads.append({"kind": "editing_software", "detail": "the file names %s as the software that last wrote it" % facts["software"]})
    if im.format == "JPEG":
        facts["jpeg_quality_estimate"] = jpeg_quality(im)
    try:
        r, m = ela_ratio(im)
        facts["ela_block_ratio"], facts["ela_mean"] = r, m
        if r >= 12:
            leads.append({"kind": "uneven_recompression", "detail": "one region differs from a re-save %sx more than a typical region" % r})
    except Exception as e:
        facts["ela_error"] = str(e)[:100]
    try:
        cm = copy_move(im)
        if cm:
            facts["copy_move"] = cm
            leads.append({"kind": "repeated_region", "detail": "%d textured positions repeat at offset %s pixels (a copied region; check it on the image)" % (cm["matching_positions"], cm["offset"])})
    except Exception as e:
        facts["copy_move_error"] = str(e)[:100]
    return facts, leads


def _dist_km(a, b):
    R_ = 6371.0
    p1, p2 = math.radians(a["lat"]), math.radians(b["lat"])
    dp, dl = p2 - p1, math.radians(b["lon"] - a["lon"])
    h = math.sin(dp / 2) ** 2 + math.cos(p1) * math.cos(p2) * math.sin(dl / 2) ** 2
    return 2 * R_ * math.asin(math.sqrt(h))


def _exif_time(s):
    import datetime
    try:
        return datetime.datetime.strptime(s[:19], "%Y:%m:%d %H:%M:%S")
    except Exception:
        return None


def _visual(d, env, data, mime):
    import ai_reader as AI
    import re
    cfg = A.config(d).get("ai_reader") or {}
    (r1, r2), _ = AI.providers_from(dict(cfg, _data=d), env)
    got = []
    for p in (r1, r2):
        raw = AI.ask(p, data, mime, VISUAL_PROMPT, 800)
        m = re.search(r"\{.*\}", raw, re.S)
        got.append(json.loads(m.group(0)) if m else {})
    a, b = got
    agree = {"corrected_rows": sorted(set(map(str, a.get("corrected_rows") or [])) & set(map(str, b.get("corrected_rows") or [])))}
    for k in ("stamp_present", "presiding_officer_signature_present", "party_agent_signatures", "cut_torn_or_incomplete"):
        if a.get(k) is not None and a.get(k) == b.get(k):
            agree[k] = a[k]
    return agree, [r1.model, r2.model]


def forensics(d, db, env):
    db.executescript(FSCHEMA)
    fc = A.acfg(d, "forensics")
    use_ai = bool(fc.get("ai_visual", True)) and bool((A.config(d).get("ai_reader") or {}).get("readers"))
    limit = int(fc.get("max_per_round", 200))
    n = {"examined": 0, "with_leads": 0, "field_leads": 0}
    todo = []
    for r in db.execute("SELECT c.submission_id, c.files, c.phone_time, c.location, c.received_at, s.election, s.pu_code FROM captures c JOIN submissions s ON s.id=c.submission_id ORDER BY c.id"):
        for f in json.loads(r["files"]):
            if f.get("kind") == "image" and f.get("role") in ("form", "close-up"):
                todo.append(("witness", str(r["submission_id"]), f["sha256"], f["ext"], r["election"], r["pu_code"], dict(r)))
    try:
        for r in db.execute("SELECT form_sha256, election, pu_code, version FROM irev_forms WHERE form_sha256 IS NOT NULL"):
            todo.append(("uploaded", "v%d" % r["version"], r["form_sha256"], None, r["election"], r["pu_code"], None))
    except Exception:
        pass
    done = {(r[0], r[1], r[2]) for r in db.execute("SELECT file_sha256, source, ref FROM forensic_exams")}
    queue = RQ.state(db, "forensics")
    for source, ref, sha, ext, el, pu, cap in todo:
        if (sha, source, ref) in done or n["examined"] >= limit or not RQ.due(queue.get("%s:%s:%s" % (sha, source, ref))):
            continue
        od = os.path.join(d, "archive", "objects")
        p = next((os.path.join(od, sha + e) for e in ([ext] if ext else []) + [".jpg", ".jpeg", ".png", ".webp", ".pdf"] if os.path.exists(os.path.join(od, sha + e))), None)
        if not p:
            continue
        data = open(p, "rb").read()
        if p.endswith(".pdf"):
            import ai_reader as AI
            facts, leads = {"format": "PDF", "bytes": len(data)}, []
            try:
                data = AI.pdf_first_page_png(data)
                f2, l2 = examine(data); facts["first_page"] = f2; leads += l2
            except Exception as e:
                facts["error"] = str(e)[:100]
            mime = "image/png"
        else:
            try:
                facts, leads = examine(data)
            except Exception as e:
                facts, leads = {"error": str(e)[:200]}, []
            mime = {".jpg": "image/jpeg", ".jpeg": "image/jpeg", ".png": "image/png", ".webp": "image/webp"}.get(os.path.splitext(p)[1])
        if cap:
            t = _exif_time(facts.get("datetime_original") or "")
            pt = _exif_time((cap.get("phone_time") or "").replace("-", ":").replace("T", " "))
            if t and pt and abs((pt - t).total_seconds()) > 36 * 3600:
                leads.append({"kind": "photo_time_far_from_sending", "detail": "taken %s, sent %s" % (facts["datetime_original"], cap["phone_time"])})
            loc = json.loads(cap["location"]) if cap.get("location") else None
            if loc and facts.get("gps") and _dist_km(loc, facts["gps"]) > 1.0:
                leads.append({"kind": "gps_mismatch", "detail": "the photo's own GPS is %.1f km from the location shared when sending" % _dist_km(loc, facts["gps"])})
        if use_ai and mime:
            try:
                vis, models = _visual(d, env, data, mime)
                facts["visual"], facts["visual_models"] = vis, models
                if vis.get("corrected_rows"):
                    leads.append({"kind": "corrections_seen", "detail": "both models see corrections or overwriting in: " + ", ".join(vis["corrected_rows"])})
                for k, word in (("stamp_present", "no stamp"), ("presiding_officer_signature_present", "no presiding officer's signature")):
                    if vis.get(k) is False:
                        leads.append({"kind": k.replace("_present", "_missing"), "detail": "both models see " + word})
                if vis.get("cut_torn_or_incomplete") is True:
                    leads.append({"kind": "sheet_damaged", "detail": "both models see the sheet cut, torn or incomplete"})
            except RQ.unavailable() as e:
                RQ.log(db, "forensics", "%s:%s:%s" % (sha, source, ref), "unavailable", e)
                n["waiting"] = n.get("waiting", 0) + 1
                continue                                                       # examined again later, not recorded half done
            except Exception as e:
                facts["visual_error"] = str(e)[:200]
        db.execute("INSERT INTO forensic_exams VALUES(?,?,?,?,?,?,?,?)", (sha, source, ref, el, pu, inv.now(), json.dumps(facts, default=str), json.dumps(leads)))
        n["examined"] += 1; n["with_leads"] += bool(leads)
    n["field_leads"] = field_checks(db, fc)
    db.commit()
    s = {"generated_at": inv.now(), "examined": db.execute("SELECT COUNT(*) FROM forensic_exams").fetchone()[0],
         "with_leads": db.execute("SELECT COUNT(*) FROM forensic_exams WHERE leads<>'[]'").fetchone()[0],
         "field_leads": db.execute("SELECT COUNT(*) FROM field_leads").fetchone()[0],
         "by_kind": {}, "note": "Leads are reasons for a person to look, not findings. Their details stay private and go to the tribunal index."}
    for (lj,) in db.execute("SELECT leads FROM forensic_exams WHERE leads<>'[]'"):
        for l in json.loads(lj):
            s["by_kind"][l["kind"]] = s["by_kind"].get(l["kind"], 0) + 1
    for (k,) in db.execute("SELECT kind FROM field_leads"):
        s["by_kind"][k] = s["by_kind"].get(k, 0) + 1
    A.write_public(d, "forensics_summary.json", s)
    return n


def field_checks(db, fc):
    """Two witnesses of one unit far apart; one connection sending many units within minutes."""
    import datetime
    n = 0
    rows = [dict(r) for r in db.execute("SELECT c.submission_id, c.location, c.received_at, c.client, s.election, s.pu_code, s.fingerprint FROM captures c "
                                         "JOIN submissions s ON s.id=c.submission_id ORDER BY c.received_at")]
    by = {}
    for r in rows:
        if r["location"]:
            by.setdefault((r["election"], r["pu_code"]), []).append(r)
    far = float(fc.get("witness_spread_km", 3.0))
    for (el, pu), rs in by.items():
        for i in range(len(rs)):
            for j in range(i + 1, len(rs)):
                a, b = json.loads(rs[i]["location"]), json.loads(rs[j]["location"])
                dk = _dist_km(a, b)
                if dk > far:
                    key = "spread:%d:%d" % (rs[i]["submission_id"], rs[j]["submission_id"])
                    n += db.execute("INSERT OR IGNORE INTO field_leads VALUES(?,?,?,?,?)", (key, inv.now(), "witnesses_far_apart",
                                    json.dumps([rs[i]["submission_id"], rs[j]["submission_id"]]), "unit %s: locations %.1f km apart" % (pu, dk))).rowcount
    win, many = int(fc.get("batch_window_minutes", 10)), int(fc.get("batch_units", 5))
    byc = {}
    for r in rows:
        try:
            who = (json.loads(r.get("client") or "{}") or {}).get("connection")
        except ValueError:
            who = None
        if who:
            byc.setdefault(who, []).append(r)
    for who, rs in byc.items():
        ts = [(datetime.datetime.strptime(r["received_at"][:19], "%Y-%m-%dT%H:%M:%S"), r) for r in rs if r.get("received_at")]
        for i in range(len(ts)):
            group = [r for t, r in ts[i:] if (t - ts[i][0]).total_seconds() <= win * 60]
            units = {r["pu_code"] for r in group}
            if len(units) >= many:
                key = "batch:%s:%d" % (str(who)[:16], group[0]["submission_id"])
                n += db.execute("INSERT OR IGNORE INTO field_leads VALUES(?,?,?,?,?)", (key, inv.now(), "rapid_batch",
                                json.dumps([r["submission_id"] for r in group]), "%d units sent from one connection within %d minutes" % (len(units), win))).rowcount
                break
    return n
