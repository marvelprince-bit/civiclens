"""Reads archived news pages, live blogs and statements for ward, local government and state results, and files each one as a reported total (reported_totals.py).

What goes in is only what can be checked: the sentence must be word for word in the stored page, every figure must be printed in that sentence, and the ward must match a ward in INEC's
polling unit list (by name, with the local government or state when the name is not unique). Anything that does not match is counted and listed as unmatched, never guessed.
The reading is done by an AI model when one is configured, and by a fixed rule (a ward sentence with two or more party scores) when not. The result is a "reported" total: one origin
until a second independent origin gives the same figures.
"""
import difflib
import json
import os
import re
import sys

import ag_collation as COL
import agents as A
import investigate as IV
import reported_totals as RT

PARTIES = ("APC", "PDP", "LP", "NNPP", "ADC", "APGA", "SDP", "YPP", "ZLP", "AA", "AAC", "ADP", "APM", "APP", "BP", "NRM", "PRP")
PROMPT = """You read a news page or live blog about a Nigerian election. List every ward, local government or state RESULT it reports.
Answer with JSON only: {"reports": [{"level": "ward" or "lga" or "state", "state": "...", "lga": "...", "ward": "...", "figures": {"valid": number, "registered": number, "accredited": number, "APC": number, ...},
"quote": "the exact sentence, copied word for word from the page"}]}. Use digits only, no commas. Leave out anything you are unsure of. Never invent a figure."""


def cfg(d):
    return A.config(d).get("livefeed") or {}


def sentences(text):
    return [s.strip() for s in re.split(r"(?<=[.!?])\s+|\n+", text or "") if len(s.strip()) > 15]


def _figures(s, parties):
    figs = {}
    for p in parties:
        mm = re.search(r"\b%s\b[\s:,\-]*(?:polled|scored|got|garnered|with|had|won)?[\s:,\-]*(\d{1,3}(?:,\d{3})+|\d+)\b" % p, s)
        if mm:
            figs["votes for " + p] = int(mm.group(1).replace(",", ""))
    mv = re.search(r"(?:total )?valid votes?[^\d]{0,25}(\d{1,3}(?:,\d{3})+|\d+)", s, re.I)
    if mv:
        figs["valid"] = int(mv.group(1).replace(",", ""))
    return figs


def _ward_name(s):
    m = re.search(r"([A-Z][\w'’\-/ ]{1,40}?)\s+(?:Ward|ward)\b", s) or re.search(r"\b(Ward\s+[A-Z0-9]\w*)", s)
    return m.group(1).strip() if m else None


def rule_candidates(text, parties=PARTIES):
    """A ward sentence with two or more party scores. In speech the ward is often named in one sentence and the scores read in the next, so such a pair is joined (only when the first one has no scores)."""
    out = []
    ss = sentences(text)
    for i, s in enumerate(ss):
        name = _ward_name(s)
        if not name:
            continue
        figs = _figures(s, parties)
        quote = s
        if not [k for k in figs if k.startswith("votes for")] and i + 1 < len(ss) and not _ward_name(ss[i + 1]):
            figs, quote = _figures(ss[i + 1], parties), s + " " + ss[i + 1]
        if len([k for k in figs if k.startswith("votes for")]) >= 2:
            out.append({"level": "ward", "ward": name, "state": "", "lga": "", "figures": figs, "quote": quote})
    return out


def ai_candidates(prov, text, d=None):
    t = IV.metered(d, prov, PROMPT + "\n\nPAGE:\n" + text[:60000], 4000)
    rows = (IV.parse_json(t) or {}).get("reports") or []
    out = []
    for r in rows:
        f = {}
        for k, v in (r.get("figures") or {}).items():
            try:
                v = float(str(v).replace(",", ""))
            except ValueError:
                continue
            f[k if k in ("valid", "registered", "accredited", "rejected", "votes_cast") else "votes for " + str(k).upper()] = int(v)
        out.append({"level": r.get("level") or "ward", "state": r.get("state") or "", "lga": r.get("lga") or "", "ward": r.get("ward") or "", "figures": f, "quote": r.get("quote") or ""})
    return out


def area_index(areas):
    ix = {}
    for st, lg, wd, _ in areas.values():
        ix.setdefault(RT.norm_area(wd), set()).add((st, lg, wd))
    return ix


def match(ix, cand, cutoff=0.9):
    """The ward in INEC's list that a candidate names, or None with the reason."""
    full = RT.norm_area(cand["ward"])
    name = RT.norm_area(re.sub(r"\bward\b", "", cand["ward"], flags=re.I))
    hits = ix.get(full) or ix.get(name) or set()
    if not hits:
        close = difflib.get_close_matches(name, list(ix), n=2, cutoff=cutoff)
        if len(close) == 1:
            hits = ix[close[0]]
        elif close:
            return None, "the ward name is close to more than one ward in the list"
    if not hits:
        return None, "no ward of that name in INEC's polling unit list"
    if len(hits) > 1:
        q = RT.norm_area(cand["quote"] + " " + cand.get("lga", "") + " " + cand.get("state", ""))
        narrowed = {h for h in hits if RT.norm_area(h[1]) and RT.norm_area(h[1]) in q}
        if len(narrowed) != 1:
            return None, "several wards share this name and the page does not say which local government"
        hits = narrowed
    return sorted(hits)[0], ""


def ingest_page(db, d, election, sha, url, text, source_kind="news", prov=None, by="livefeed"):
    areas = COL.unit_areas(db, election)
    ix = area_index(areas)
    cands = []
    if prov:
        try:
            cands = ai_candidates(prov, text, d)
        except Exception:
            cands = []
    if not cands:
        cands = rule_candidates(text)                                  # the fixed-rule reader is the fallback when there is no model, or it fails or finds nothing
    n = {"candidates": len(cands), "added": 0, "unmatched": 0, "refused": 0, "unmatched_names": []}
    for c in cands:
        hit, why = match(ix, c)
        if not hit:
            n["unmatched"] += 1
            n["unmatched_names"].append(c["ward"][:60])
            continue
        spec = {"election": election, "level": "ward", "state": hit[0], "lga": hit[1], "ward": hit[2], "totals": c["figures"], "source_kind": source_kind, "url": url,
                "source_sha256": sha, "quote": c["quote"]}
        try:
            RT.add_report(db, d, spec, by)
            n["added"] += 1
        except Exception:
            n["refused"] += 1
    return n


def run(d, env=None, db=None):
    """Takes archived pages of the sources listed in settings livefeed.source_ids that have not been read yet."""
    c = cfg(d)
    ids = c.get("source_ids") or []
    hosts = {h.lower() for h in (c.get("hosts") or [])}
    if not ids and not hosts:
        return {"livefeed": "no sources configured"}
    env = env if env is not None else os.environ
    own = db is None
    db = db or RT.open_db(d)
    db.executescript("CREATE TABLE IF NOT EXISTS lf_done(sha256 TEXT PRIMARY KEY, at TEXT, added INTEGER);")
    try:
        provs = IV.providers(d, env)
        prov = provs[0] if provs else None
        total = {"pages": 0, "added": 0, "unmatched": 0}
        elections = c.get("elections") or list((A.config(d).get("results") or {}).get("elections") or {})
        q = "SELECT v.source_id, v.sha256, v.ext, s.url FROM versions v LEFT JOIN sources s ON s.id=v.source_id"
        rows = db.execute(q + " WHERE v.source_id IN (%s)" % ",".join("?" * len(ids)), ids).fetchall() if ids else []
        if hosts:
            from urllib.parse import urlparse
            rows += [r for r in db.execute(q).fetchall() if (urlparse(r[3] or "").hostname or "").lower() in hosts]
        for r in rows:
            if db.execute("SELECT 1 FROM lf_done WHERE sha256=?", (r[1],)).fetchone():
                continue
            p, ext = IV.object_path(d, r[1], r[2], r[0])
            if not p:
                continue
            text = IV.doc_text(ext, open(p, "rb").read(), p)
            added = 0
            for el in elections:
                n = ingest_page(db, d, el, r[1], r[3] or "", text, c.get("source_kind", "news"), prov)
                added += n["added"]; total["unmatched"] += n["unmatched"]
            db.execute("INSERT INTO lf_done VALUES(?,?,?)", (r[1], IV.now(), added))
            total["pages"] += 1; total["added"] += added
        db.commit()
        return total
    finally:
        if own:
            db.close()


if __name__ == "__main__":
    sys.exit(print(json.dumps(run(sys.argv[1]))) or 0)
