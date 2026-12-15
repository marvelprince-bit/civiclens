#!/usr/bin/env python3
"""CivicLens form reader 0.1: an AI reads every result form kept in the archive, a person confirms what matters, and nothing is published as fact on the AI's word alone.

    python reader.py read DIR --election NAME [--limit 100] [--unit CODE]   read kept forms that have not been read (needs the reader set up in sources.json)
    python reader.py read-collation DIR --election NAME --level ward|lga|state|national [--state S --lga L --ward W] --url INEC_LINK --file IMAGE
    python reader.py status DIR [--election NAME]                 how many forms are in each reading state

Set up (sources.json):  "reader": {"backend": "anthropic", "model": "claude-sonnet-5-5", "passes": 2, "max_forms_per_run": 200, "max_tokens_per_run": 2000000, "delay": 1.0}
and the key in the environment variable ANTHROPIC_API_KEY (never written to a file). The images are sent to the AI service named in "api_url". They are INEC's published
forms and carry handwritten names and signatures of officials, so decide that you are comfortable with that before you switch the reader on. Nothing else is sent.

What happens to each form.
  1. The image is read in 'passes' independent passes (different wording each time). The AI returns the form type, the header, every figure and party vote as written,
     what is written in words, the full text on the page, and anything odd it sees (overwriting, strike-through, missing signature or stamp).
  2. If the passes agree on every number, the figures are stored as 'read by AI, awaiting confirmation'. If they disagree, no figures are stored and the form goes to the desk.
  3. Arithmetic checks run on the figures. Anything that would be a discrepancy is logged, marked Preliminary because it rests on an AI reading.
  4. At the review desk a person types the figures blind, then sees the AI's. A person who matches the AI, or two people who match each other, confirm the figures. Only then do
     they count in the Live totals, and discrepancies that rest on them become Established.
The AI's remarks about signatures, stamps and overwriting are never published until a person has looked and agrees. The full page text stays in the private ledger.

Not proven: how accurately the AI reads real handwritten forms. Measure it before relying on it: the desk records every disagreement between a person and the AI, so the error
rate is known and published.
"""
import argparse
import base64
import hashlib
import io
import json
import os
import re
import sys
import time
import urllib.error
import urllib.request

import investigator as inv
import privacy
import results as R

HAND = {"pen_colour": ("blue", "black", "red", "other"), "pen_type": ("ballpoint", "marker", "pencil", "other"), "slant": ("left", "upright", "right", "mixed"), "style": ("print", "cursive", "mixed")}
DIGITS = ("1_with_base", "1_plain", "7_crossed", "7_plain", "4_open", "4_closed", "0_slashed", "0_plain", "9_loop", "9_hook", "2_loop", "2_flat", "5_two_strokes", "5_one_stroke", "8_two_loops", "8_figure")
OBS = ("overwriting", "strikethrough", "correction_fluid", "signature_missing", "stamp_missing", "words_digits_mismatch", "other_handwritten_note", "page_cut_off", "not_a_result_form")
FIG = ("registered", "accredited", "valid", "rejected", "votes_cast")
FORMS = ("EC8A", "EC8B", "EC8C", "EC8D", "EC8E", "other")
DEFAULT_URL = "https://api.anthropic.com/v1/messages"
SCHEMA = """
CREATE TABLE IF NOT EXISTS form_reads(election TEXT, pu_code TEXT, form_sha256 TEXT, pass_no INTEGER, reader TEXT, read_at TEXT, ok INTEGER, json TEXT, error TEXT,
  tokens_in INTEGER, tokens_out INTEGER, PRIMARY KEY(election, pu_code, form_sha256, pass_no));
CREATE TABLE IF NOT EXISTS form_status(election TEXT, pu_code TEXT, form_sha256 TEXT, reading TEXT, updated_at TEXT, note TEXT, PRIMARY KEY(election, pu_code, form_sha256));
CREATE TABLE IF NOT EXISTS form_entries(id INTEGER PRIMARY KEY AUTOINCREMENT, election TEXT, pu_code TEXT, form_sha256 TEXT, typist TEXT, entered_at TEXT, fields TEXT);
CREATE TABLE IF NOT EXISTS agg_reads(election TEXT, level TEXT, state TEXT, lga TEXT, ward TEXT, form_sha256 TEXT, reading TEXT, updated_at TEXT, PRIMARY KEY(election, level, state, lga, ward));
"""
PROMPTS = (
    "You are reading a photographed or scanned Nigerian election result form. Return ONLY one JSON object, no other text. Copy every digit exactly as written, one digit at a time. "
    "Use null for anything you cannot read with certainty. Never guess, never correct arithmetic, never fill a value from another box. Do not infer who wrote anything.",
    "Read this result form carefully. Start with the printed header, then every handwritten box in order, then any words written beside a number. Output a single JSON object and nothing else. "
    "If a digit is unclear, put null for that whole number. Do not do any calculations and do not fix mistakes you think you see.",
    "Transcribe this election result form into one JSON object and nothing else. Check each number twice before writing it. A number you cannot read with certainty is null. "
    "Report what is on the page, not what it should be.",
)
SHAPE = ('Shape: {"form_type": "EC8A|EC8B|EC8C|EC8D|EC8E|other", "header": {"election_type": str|null, "state": str|null, "lga": str|null, "ward": str|null, "pu_name": str|null, "pu_code": str|null}, '
         '"figures": {"registered": int|null, "accredited": int|null, "valid": int|null, "rejected": int|null, "votes_cast": int|null}, "parties": {"<party code as printed>": int|null}, '
         '"words": {"<figure or party code>": {"text": str, "value": int|null}}, '
         '"observations": [{"type": "overwriting|strikethrough|correction_fluid|signature_missing|stamp_missing|words_digits_mismatch|other_handwritten_note|page_cut_off|not_a_result_form", "where": str, "note": str}], '
         '"hand": {"pen_colour": "blue|black|red|other|null", "pen_type": "ballpoint|marker|pencil|other|null", "slant": "left|upright|right|mixed|null", "style": "print|cursive|mixed|null", '
         '"distinct_hands_in_figures": int|null, "digit_notes": ["choose only from: 1_with_base, 1_plain, 7_crossed, 7_plain, 4_open, 4_closed, 0_slashed, 0_plain, 9_loop, 9_hook, 2_loop, 2_flat, 5_two_strokes, 5_one_stroke, 8_two_loops, 8_figure"]}, '
         '"concerns": [{"what": "anything unusual that the lists above do not cover, one short sentence, never a person\'s name", "where": str}], '
         '"illegible": [str], "transcript": "all text on the page, line by line, exactly as written"}. '
         'For "hand", describe only the handwriting in the figure and party vote boxes, using only the listed words. This is a private note for a person to check later.')


def open_db(d):
    db = R.open_results_db(d)
    db.executescript(SCHEMA)
    return db


def _int(v):
    if isinstance(v, bool):
        return None
    if isinstance(v, int):
        return v if 0 <= v <= 10 ** 9 else None
    if isinstance(v, str) and re.fullmatch(r"\d{1,10}", v.strip()):
        return int(v.strip())
    return None


def validate(j):
    """Reject anything that is not the expected shape. Returns a clean dict. Numbers that are not whole numbers become None."""
    if not isinstance(j, dict):
        raise ValueError("not a JSON object")
    ft = str(j.get("form_type") or "other").upper()
    h = j.get("header") if isinstance(j.get("header"), dict) else {}
    fg = j.get("figures") if isinstance(j.get("figures"), dict) else {}
    pv = j.get("parties") if isinstance(j.get("parties"), dict) else {}
    out = {"form_type": ft if ft in FORMS else "other",
           "header": {k: (str(h.get(k))[:120] if h.get(k) not in (None, "") else None) for k in ("election_type", "state", "lga", "ward", "pu_name", "pu_code")},
           "figures": {k: _int(fg.get(k)) for k in FIG},
           "parties": {re.sub(r"[^A-Za-z0-9]", "", str(k)).upper()[:12]: _int(v) for k, v in pv.items() if re.sub(r"[^A-Za-z0-9]", "", str(k))},
           "words": {}, "observations": [], "illegible": [str(x)[:40] for x in (j.get("illegible") or [])][:30], "transcript": str(j.get("transcript") or "")[:20000]}
    for k, v in (j.get("words") or {}).items() if isinstance(j.get("words"), dict) else []:
        if isinstance(v, dict):
            out["words"][str(k)[:20]] = {"text": str(v.get("text") or "")[:80], "value": _int(v.get("value"))}
    hd = j.get("hand") if isinstance(j.get("hand"), dict) else {}
    out["hand"] = {k: (str(hd.get(k)).lower() if str(hd.get(k)).lower() in v else None) for k, v in HAND.items()}
    out["hand"]["distinct_hands_in_figures"] = _int(hd.get("distinct_hands_in_figures"))
    out["hand"]["digit_notes"] = sorted({x for x in (hd.get("digit_notes") or []) if x in DIGITS}) if isinstance(hd.get("digit_notes"), list) else []
    out["concerns"] = [{"what": privacy.redact(str(c.get("what") or ""))[:200], "where": str(c.get("where") or "")[:60]} for c in (j.get("concerns") or []) if isinstance(c, dict) and c.get("what")][:10]
    for o in j.get("observations") or []:
        if isinstance(o, dict) and o.get("type") in OBS:
            out["observations"].append({"type": o["type"], "where": str(o.get("where") or "")[:80], "note": str(o.get("note") or "")[:200]})
    return out


def norm_code(c):
    if not c:
        return None
    m = re.search(r"(\d{1,2})\s*/\s*(\d{1,2})\s*/\s*(\d{1,2})\s*/\s*(\d{1,4})", str(c))
    return "/".join(str(int(x)) for x in m.groups()) if m else None


def same_code(a, b):
    return norm_code(a) is not None and norm_code(a) == norm_code(b)


def numbers(r):
    """The comparable numeric content of a validated read or a desk entry."""
    return {"figures": dict(r["figures"]), "parties": {k: v for k, v in sorted(r["parties"].items())}}


def agree(reads):
    """True when every pass has the same figures, the same party votes, and the same form pu_code. Returns (bool, fields that differ)."""
    base = reads[0]
    diff = set()
    for r in reads[1:]:
        for k in FIG:
            if r["figures"][k] != base["figures"][k]:
                diff.add(k)
        for p in set(r["parties"]) | set(base["parties"]):
            if r["parties"].get(p) != base["parties"].get(p):
                diff.add(p)
        if norm_code(r["header"]["pu_code"]) != norm_code(base["header"]["pu_code"]):
            diff.add("pu_code")
    return (not diff), sorted(diff)


# ------------------------------------------------------------------ backends
class Anthropic:
    name = "anthropic"

    def __init__(self, conf, key=None):
        self.model = conf.get("model") or "claude-sonnet-5-5"
        self.url = conf.get("api_url") or DEFAULT_URL
        self.key = key or os.environ.get("ANTHROPIC_API_KEY", "")
        if not self.key:
            raise SystemExit("Set the ANTHROPIC_API_KEY environment variable first. It is never written to a file.")
        import urllib.parse
        host = urllib.parse.urlparse(self.url).hostname
        if not (self.url.startswith("https://") or host in ("127.0.0.1", "localhost")):
            raise SystemExit("reader.api_url must be https.")

    def read(self, image, mime, pass_no):
        prompt = PROMPTS[pass_no % len(PROMPTS)] + " " + SHAPE
        body = json.dumps({"model": self.model, "max_tokens": 6000, "messages": [{"role": "user", "content": [
            {"type": "image", "source": {"type": "base64", "media_type": mime, "data": base64.b64encode(image).decode()}}, {"type": "text", "text": prompt}]}]}).encode()
        last = None
        for attempt in range(4):
            req = urllib.request.Request(self.url, data=body, method="POST", headers={"content-type": "application/json", "x-api-key": self.key, "anthropic-version": "2023-06-01"})
            try:
                from providers import provider_open
                with provider_open(req, timeout=120) as r:
                    payload = r.read(8_000_001)
                    if len(payload) > 8_000_000: raise ValueError("provider response too large")
                    j = json.loads(payload)
                text = "".join(c.get("text", "") for c in j.get("content", []) if c.get("type") == "text")
                u = j.get("usage") or {}
                return text, int(u.get("input_tokens") or 0), int(u.get("output_tokens") or 0)
            except urllib.error.HTTPError as e:
                last = "HTTP %d" % e.code
                if e.code not in (429, 500, 502, 503, 529):
                    break
            except Exception as e:
                last = type(e).__name__
            time.sleep(min(2 ** attempt, 8) if os.environ.get("CIVICLENS_FAST") is None else 0)
        raise RuntimeError(last or "failed")


def build_prompt(pass_no):
    return PROMPTS[pass_no % len(PROMPTS)] + " " + SHAPE


def get_backend(conf, d=None):
    rc = (conf.get("reader") or {})
    if rc.get("providers"):
        import providers
        if d is None:
            raise SystemExit("a workspace folder is needed for the provider gateway")
        return providers.Gateway(d, rc, build_prompt, parse_reply)
    if rc.get("backend") != "anthropic":
        raise SystemExit('Set "reader": {"backend": "anthropic", ...} in sources.json. See the top of reader.py.')
    return Anthropic(rc)


def prepare_image(data, ext):
    """Return (bytes, mime). Large images are shrunk for sending only; the archived original is never changed."""
    mime = {".jpg": "image/jpeg", ".jpeg": "image/jpeg", ".png": "image/png", ".webp": "image/webp"}.get(ext.lower())
    if not mime:
        raise ValueError("not an image type that can be read (%s)" % ext)
    if len(data) <= 4_500_000:
        return data, mime
    from PIL import Image
    im = Image.open(io.BytesIO(data)).convert("RGB")
    im.thumbnail((2600, 2600))
    b = io.BytesIO()
    im.save(b, "JPEG", quality=88)
    return b.getvalue(), "image/jpeg"


def parse_reply(text):
    m = re.search(r"\{.*\}", text, re.S)
    if not m:
        raise ValueError("no JSON in reply")
    return validate(json.loads(m.group(0)))


# ------------------------------------------------------------------ storing figures
def put_figures(db, election, unit, fig, parties, source, event_note=None):
    """Store figures for a unit as a new version when they differ from the latest. Returns (version, changed)."""
    code = unit["pu_code"]
    cur = db.execute("SELECT * FROM pu_results WHERE election=? AND pu_code=? ORDER BY version DESC LIMIT 1", (election, code)).fetchone()
    row = {**fig, "parties": {k: v for k, v in parties.items() if v is not None}}
    row["votes_cast"] = fig.get("votes_cast")
    checks, status = R.check_unit(row)
    if cur and all(cur[k] == fig[k] for k in FIG) and json.loads(cur["parties"]) == row["parties"]:
        if cur["source"] != source:
            db.execute("UPDATE pu_results SET source=? WHERE election=? AND pu_code=? AND version=?", (source, election, code, cur["version"]))
        return cur["version"], False
    db.execute("INSERT OR IGNORE INTO pu_units(election,pu_code,state,lga,ward,name) VALUES(?,?,?,?,?,?)", (election, code, unit["state"], unit["lga"], unit["ward"], unit["pu_name"]))
    v = (cur["version"] + 1) if cur else 1
    db.execute("INSERT INTO pu_results(election,pu_code,version,seen_at,published_at,registered,accredited,valid,rejected,votes_cast,parties,form_url,form_sha256,source,checks,status) "
               "VALUES(?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?)", (election, code, v, inv.now(), unit["uploaded_at"], fig["registered"], fig["accredited"], fig["valid"], fig["rejected"], fig["votes_cast"],
                                                           json.dumps(row["parties"], sort_keys=True), unit["form_url"], unit["form_sha256"], source, json.dumps(checks), status))
    if cur:
        inv.event(db, "result_changed", "%s %s: figures changed (version %d to %d)%s." % (unit["state"], code, cur["version"], v, event_note or ""), author="system")
    return v, bool(cur)


def set_status(db, election, code, sha, reading, note=""):
    db.execute("INSERT OR REPLACE INTO form_status(election,pu_code,form_sha256,reading,updated_at,note) VALUES(?,?,?,?,?,?)", (election, code, sha, reading, inv.now(), note))


def units_to_read(db, election, limit, codes=None):
    q = ("SELECT f.* FROM irev_forms f WHERE f.election=? AND f.form_sha256 IS NOT NULL AND f.version=(SELECT MAX(version) FROM irev_forms WHERE election=f.election AND pu_code=f.pu_code) "
         "AND NOT EXISTS (SELECT 1 FROM form_status s WHERE s.election=f.election AND s.pu_code=f.pu_code AND s.form_sha256=f.form_sha256) ORDER BY f.state, f.lga, f.ward, f.pu_code")
    rows = db.execute(q, (election,)).fetchall()
    if codes:
        rows = [r for r in rows if r["pu_code"] in set(codes)]
    return rows[:limit]


def object_path(d, sha, url):
    ext = os.path.splitext(url.split("?")[0])[1].lower()[:8] or ".jpg"
    return os.path.join(d, "archive", "objects", sha + ext), ext


def read_unit(d, db, backend, election, u, passes, delay=0.0):
    import review_archive as AR
    path, ext = object_path(d, u["form_sha256"], u["form_url"])
    code, sha = u["pu_code"], u["form_sha256"]
    try:
        with open(path, "rb") as fh:
            img, mime = prepare_image(fh.read(), ext)
    except Exception as e:
        set_status(db, election, code, sha, "unreadable", "image: %s" % type(e).__name__)
        return "unreadable", 0
    reads, tokens = [], 0
    for p in range(passes):
        try:
            text, ti, to = backend.read(img, mime, p)
            tokens += ti + to
            AR.record(d,"form_read","before_parse",text,provider=backend.name+":"+backend.model,context={"election":election,"pu_code":code,"source_sha256":sha,"pass":p})
            r = parse_reply(text)
            db.execute("INSERT OR REPLACE INTO form_reads VALUES(?,?,?,?,?,?,?,?,?,?,?)", (election, code, sha, p, backend.name + ":" + backend.model, inv.now(), 1, json.dumps(r), None, ti, to))
            reads.append(r)
        except AR.ArchiveError: raise
        except Exception as e:
            db.execute("INSERT OR REPLACE INTO form_reads VALUES(?,?,?,?,?,?,?,?,?,?,?)", (election, code, sha, p, backend.name + ":" + backend.model, inv.now(), 0, None, str(e)[:200], 0, 0))
        if delay:
            time.sleep(delay)
    if reads:
        import suspect
        suspect.scan_unit(db, election, code, sha, reads)
    if len(reads) < passes:
        set_status(db, election, code, sha, "unreadable", "a pass failed")
        return "unreadable", tokens
    ok, diff = agree(reads)
    if not ok:
        set_status(db, election, code, sha, "disagree", "passes differ on: " + ", ".join(diff))
        return "disagree", tokens
    r = reads[0]
    if r["form_type"] != "EC8A" or any(o["type"] == "not_a_result_form" for o in r["observations"]):
        set_status(db, election, code, sha, "other_form", "the page was read as %s" % r["form_type"])
        return "other_form", tokens
    put_figures(db, election, u, r["figures"], r["parties"], "inec-form-ai")
    set_status(db, election, code, sha, "agreed", "")
    return "agreed", tokens


def run(d, election, limit=None, backend=None, publish=True, codes=None):
    conf = inv.load_config(d)
    rc = conf.get("reader") or {}
    backend = backend or get_backend(conf, d)
    passes = max(1, min(3, int(rc.get("passes", 2))))
    limit = min(int(limit or rc.get("max_forms_per_run", 200)), int(rc.get("max_forms_per_run", 200)))
    cap = int(rc.get("max_tokens_per_run", 2_000_000))
    db = open_db(d)
    st = {"read": 0, "agreed": 0, "disagree": 0, "unreadable": 0, "other_form": 0, "tokens": 0, "stopped_at_token_cap": False}
    try:
        for u in units_to_read(db, election, limit, codes):
            res, tok = read_unit(d, db, backend, election, u, passes, float(rc.get("delay", 0)))
            st["read"] += 1
            st[res] += 1
            st["tokens"] += tok
            db.commit()
            if st["tokens"] >= cap:
                st["stopped_at_token_cap"] = True
                break
        if st["read"]:
            inv.event(db, "forms_read", "AI reading of kept forms for %s: %d forms, %d agreed across passes, %d disagreed and go to a person, %d could not be read. Readings are unconfirmed until a person checks them." % (
                election, st["read"], st["agreed"], st["disagree"], st["unreadable"]), author="system")
        db.commit()
    finally:
        db.close()
    import disc
    import suspect
    st["handwriting_clusters_logged"] = suspect.scan_clusters(d)
    st["discrepancies"] = disc.refresh(d, publish=publish)
    return st


# ------------------------------------------------------------------ the desk's side: entries and confirmation
def last_entries(db, election, code, sha):
    out = {}
    for r in db.execute("SELECT * FROM form_entries WHERE election=? AND pu_code=? AND form_sha256=? ORDER BY id", (election, code, sha)).fetchall():
        out[r["typist"]] = json.loads(r["fields"])
    return out


def clean_entry(f):
    e = {"figures": {k: _int(f.get("figures", {}).get(k)) for k in FIG}, "parties": {re.sub(r"[^A-Za-z0-9]", "", k).upper()[:12]: _int(v) for k, v in (f.get("parties") or {}).items() if re.sub(r"[^A-Za-z0-9]", "", k)},
         "pu_code": norm_code(f.get("pu_code")), "observations": sorted({o for o in (f.get("observations") or []) if o in OBS})}
    return e


def entry_numbers(e):
    return {"figures": e["figures"], "parties": {k: v for k, v in sorted(e["parties"].items())}, "pu_code": e["pu_code"]}


def ai_numbers(r):
    return {"figures": r["figures"], "parties": {k: v for k, v in sorted(r["parties"].items())}, "pu_code": norm_code(r["header"]["pu_code"])}


def enter(d, election, code, typist, fields):
    """A person's blind entry. Saved write-once. Returns the reading state after resolving."""
    typist = re.sub(r"\s+", " ", (typist or "").strip())[:40]
    if not typist:
        raise ValueError("a name is needed so the entry can be traced")
    db = open_db(d)
    try:
        u = db.execute("SELECT * FROM irev_forms WHERE election=? AND pu_code=? ORDER BY version DESC LIMIT 1", (election, code)).fetchone()
        if not u or not u["form_sha256"]:
            raise ValueError("no kept form for that unit")
        e = clean_entry(fields)
        db.execute("INSERT INTO form_entries(election,pu_code,form_sha256,typist,entered_at,fields) VALUES(?,?,?,?,?,?)", (election, code, u["form_sha256"], typist, inv.now(), json.dumps(e)))
        state = resolve(db, election, dict(u))
        db.commit()
    finally:
        db.close()
    import disc
    disc.refresh(d)
    return state


def resolve(db, election, u):
    """Confirmed when two people match, or one person matches the AI's agreed reading. Writes the confirmed figures. Anything else stays open."""
    code, sha = u["pu_code"], u["form_sha256"]
    ents = last_entries(db, election, code, sha)
    ai = None
    st = db.execute("SELECT reading FROM form_status WHERE election=? AND pu_code=? AND form_sha256=?", (election, code, sha)).fetchone()
    if st and st["reading"] in ("agreed", "confirmed"):
        r = db.execute("SELECT json FROM form_reads WHERE election=? AND pu_code=? AND form_sha256=? AND ok=1 ORDER BY pass_no LIMIT 1", (election, code, sha)).fetchone()
        if r:
            ai = ai_numbers(json.loads(r["json"]))
    names = sorted(ents)
    winner = None
    for i, a in enumerate(names):
        for b in names[i + 1:]:
            if entry_numbers(ents[a]) == entry_numbers(ents[b]):
                winner = ents[a]
    if winner is None and ai is not None:
        for a in names:
            if entry_numbers(ents[a]) == ai:
                winner = ents[a]
    if winner is not None:
        v, changed = put_figures(db, election, u, winner["figures"], winner["parties"], "inec-form-confirmed", " after a person confirmed the form")
        set_status(db, election, code, sha, "confirmed", "by %s" % ", ".join(names))
        if not (st and st["reading"] == "confirmed"):
            inv.event(db, "figures_confirmed", "%s %s: the figures on the form were confirmed by a person%s." % (u["state"], code, " (they differ from the AI's first reading)" if (ai is not None and entry_numbers(winner) != ai) else ""), author="system")
        return "confirmed"
    if ents:
        set_status(db, election, code, sha, "disputed", "people and the AI do not agree yet")
        return "disputed"
    return st["reading"] if st else "unread"


def error_rate(db, election=None):
    """How often people's confirmed figures differ from the AI's agreed reading. Published, so nobody has to trust the reader blindly."""
    q = "SELECT s.election, s.pu_code, s.form_sha256 FROM form_status s WHERE s.reading='confirmed'" + (" AND s.election=?" if election else "")
    n = diff = 0
    for s in db.execute(q, (election,) if election else ()).fetchall():
        r = db.execute("SELECT json FROM form_reads WHERE election=? AND pu_code=? AND form_sha256=? AND ok=1 ORDER BY pass_no LIMIT 1", (s["election"], s["pu_code"], s["form_sha256"])).fetchone()
        cur = db.execute("SELECT * FROM pu_results WHERE election=? AND pu_code=? ORDER BY version DESC LIMIT 1", (s["election"], s["pu_code"])).fetchone()
        if not r or not cur:
            continue
        a = json.loads(r["json"])
        n += 1
        if any(cur[k] != a["figures"][k] for k in FIG) or json.loads(cur["parties"]) != {k: v for k, v in a["parties"].items() if v is not None}:
            diff += 1
    return {"confirmed_with_an_ai_reading": n, "person_differed_from_ai": diff}


# ------------------------------------------------------------------ collation forms read from a file the operator provides
def read_collation(d, election, level, url, path, state="", lga="", ward="", backend=None):
    conf = inv.load_config(d)
    hosts = [h.lower() for h in (conf.get("results") or {}).get("form_hosts", [])]
    if not R.host_ok(url, hosts):
        raise SystemExit("The link must be on a host listed in results.form_hosts (an INEC host).")
    backend = backend or get_backend(conf, d)
    rc = conf.get("reader") or {}
    passes = max(1, min(3, int(rc.get("passes", 2))))
    state, lga, ward = R.clean(state or ""), R.clean(lga or ""), R.clean(ward or "")
    with open(path, "rb") as fh:
        data = fh.read()
    ext = os.path.splitext(path)[1].lower()
    sha, _ = inv.store_object(d, data, ext)
    img, mime = prepare_image(data, ext)
    import review_archive as AR
    reads=[]
    for p in range(passes):
        text=backend.read(img,mime,p)[0]
        AR.record(d,"collation_read","before_parse",text,provider=backend.name+":"+backend.model,context={"source_sha256":sha,"election":election,"level":level,"pass":p})
        reads.append(parse_reply(text))
    ok, diff = agree(reads)
    db = open_db(d)
    try:
        if not ok:
            db.execute("INSERT OR REPLACE INTO agg_reads VALUES(?,?,?,?,?,?,?,?)", (election, level, state, lga, ward, sha, "disagree", inv.now()))
            db.commit()
            return {"reading": "disagree", "fields": diff}
        r = reads[0]
        rows = io.StringIO()
        import csv as _csv
        w = _csv.writer(rows)
        w.writerow(["level", "state", "lga", "ward", "form_url"] + list(FIG) + ["votes_" + p for p in sorted(r["parties"])])
        w.writerow([level, state, lga, ward, url] + [r["figures"][k] for k in FIG] + [r["parties"][p] for p in sorted(r["parties"])])
        tmp = os.path.join(d, "archive", "_collation_tmp.csv")
        with open(tmp, "w", encoding="utf-8", newline="") as fh:
            fh.write(rows.getvalue())
        db.execute("INSERT OR REPLACE INTO agg_reads VALUES(?,?,?,?,?,?,?,?)", (election, level, state, lga, ward, sha, "agreed", inv.now()))
        db.commit()
    finally:
        db.close()
    res = R.import_totals(d, tmp, election)
    os.remove(tmp)
    import disc
    disc.refresh(d)
    return {"reading": "agreed", **res}


def status(d, election=None):
    db = open_db(d)
    try:
        q = "SELECT reading, COUNT(*) n FROM form_status" + (" WHERE election=?" if election else "") + " GROUP BY reading ORDER BY reading"
        return {r["reading"]: r["n"] for r in db.execute(q, (election,) if election else ()).fetchall()}
    finally:
        db.close()


def main(argv=None):
    ap = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    sub = ap.add_subparsers(dest="cmd", required=True)
    r = sub.add_parser("read"); r.add_argument("dir"); r.add_argument("--election", required=True); r.add_argument("--limit", type=int); r.add_argument("--unit", action="append", help="read only this unit code (repeatable)")
    c = sub.add_parser("read-collation"); c.add_argument("dir"); c.add_argument("--election", required=True); c.add_argument("--level", required=True, choices=R.LEVELS)
    c.add_argument("--state", default=""); c.add_argument("--lga", default=""); c.add_argument("--ward", default=""); c.add_argument("--url", required=True); c.add_argument("--file", required=True)
    s = sub.add_parser("status"); s.add_argument("dir"); s.add_argument("--election")
    a = ap.parse_args(argv)
    if a.cmd == "read":
        print(json.dumps(run(a.dir, a.election, a.limit, codes=a.unit), indent=1))
    elif a.cmd == "read-collation":
        print(json.dumps(read_collation(a.dir, a.election, a.level, a.url, a.file, a.state, a.lga, a.ward), indent=1))
    else:
        print(json.dumps(status(a.dir, a.election), indent=1))
    return 0


if __name__ == "__main__":
    sys.exit(main())
