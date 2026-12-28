#!/usr/bin/env python3
"""CivicLens investigator: the autonomous investigation loop. It runs every cycle whether or not anyone has sent anything.

    python investigate.py run DIR [--docs 40]      one pass: understand, connect, investigate, challenge, verify, publish, remember
    python investigate.py show DIR                  the cases, newest first

What one pass does, in order
  1. Understand   Every newly archived public document (crawler versions and kept news or observer pages) is read once. Measurable statements are taken out:
                  who said it, about what, which quantity, the number, the unit, the period, and the exact sentence. With AI keys configured, a model lists them;
                  without keys, fixed rules do (investigator.extract_claims). A statement is kept only if its sentence is printed in the document word for
                  word and its number is printed in that sentence. So nothing can come from a model's invention.
  2. Connect      Statements about the same quantity (same metric and unit, similar subject words) from different documents are compared by the engine.
                  Equal figures strengthen each other. Different figures open a case. A promise or plan with no later document about delivery opens a
                  "missing evidence" case.
  3. Investigate  Every open case writes search questions (terms) that steer what the crawler fetches first (crawl.extra_questions_file). The crawler still
                  follows its allowlist and robots.txt; questions only change the order.
  4. Challenge    For each difference the engine lists ordinary explanations it can test (different periods, units, rounding, an earlier and a later version
                  of the same page). If a second AI model is configured, it is asked for further ordinary reasons; its words are kept, labelled as AI text.
  5. Verify       Before anything is published, the engine re-opens both archived files, checks their SHA-256, finds both sentences and both numbers again, and
                  recomputes the difference. If a second AI model is configured it must confirm that the two sentences describe the same quantity for the same
                  period. Without that confirmation, or with periods that differ or are unknown, the case stays a lead and is not published.
  6. Publish      A verified difference is published as two documents that differ, with both sentences' sources, archive fingerprints and the arithmetic, and the
                  words "not a statement about cause". No intent, no accusation (agents.publish refuses banned words).
  7. Remember     Every step is written once and never edited. When a later document touches an existing case, the case is re-examined; when figures that
                  differed later agree, that is published as an update. Questions that cannot yet be answered stay open and listed.
Public files: public/investigations.json (every case, its steps and evidence), public/intelligence_activity.json (counts), and the crawl questions file.
Settings ("investigate" in sources.json, all optional): extractor (provider), checker (provider, a different model), docs_per_pass 40, min_subject_overlap 0.6,
rounding_tolerance 0.005, publish true.
"""
import argparse
import hashlib
import html
import json
import os
import re
import sqlite3
import sys
import time

import human_queue as HQ
import investigator as inv

SCHEMA = """
CREATE TABLE IF NOT EXISTS iv_docs(sha256 TEXT PRIMARY KEY, source_id TEXT, url TEXT, host TEXT, title TEXT, ext TEXT, at TEXT, status TEXT, claims INTEGER, method TEXT, error TEXT);
CREATE TABLE IF NOT EXISTS iv_claims(id INTEGER PRIMARY KEY AUTOINCREMENT, sha256 TEXT, url TEXT, host TEXT, doc_date TEXT, at TEXT, actor TEXT, subject TEXT, metric TEXT,
  value REAL, unit TEXT, period TEXT, kind TEXT, quote TEXT, method TEXT, UNIQUE(sha256, subject, metric, value, quote));
CREATE TABLE IF NOT EXISTS iv_cases(id TEXT PRIMARY KEY, opened_at TEXT, origin TEXT, question TEXT, subject TEXT, metric TEXT, unit TEXT, period TEXT, claim_a INTEGER, claim_b INTEGER);
CREATE TABLE IF NOT EXISTS iv_keys(claim_id INTEGER PRIMARY KEY, country TEXT, level TEXT, state TEXT, sub TEXT, election_type TEXT, years TEXT);
CREATE TABLE IF NOT EXISTS iv_steps(id INTEGER PRIMARY KEY AUTOINCREMENT, case_id TEXT, at TEXT, step TEXT, status TEXT, text TEXT, data TEXT);
"""
WRITE_ONCE = ("iv_claims", "iv_cases", "iv_steps", "iv_keys")
STEPS = ("understand", "connect", "investigate", "challenge", "verify", "publish", "remember")
METRICS = ("registered_voters", "collected_pvcs", "uncollected_pvcs", "polling_units", "accredited_voters", "votes_cast", "valid_votes", "rejected_votes",
           "party_votes", "devices", "staff", "budget_amount", "amount_released", "amount_spent", "contract_value", "contracts_awarded", "count", "percentage", "date_deadline", "other")
KINDS = ("promise", "plan", "announcement", "budget", "award", "release", "spend", "delivery", "count", "result", "statement")
FORWARD = ("promise", "plan", "announcement", "budget")
BACKWARD = ("delivery", "spend", "release", "award", "count", "result")
STOP = set("the a an of for to in on and or by at from with as is was were be been will shall would its their this that these those into over under per about than".split())
EXTRACT_PROMPT = """You read a public document about Nigerian elections, electoral bodies or public money related to elections.
List every MEASURABLE statement: a number tied to a quantity (voters, cards, polling units, devices, staff, money, contracts, votes, dates).
Answer with JSON only: {"claims": [{"actor": "who says or does it", "subject": "what the number is about, short and specific, e.g. 'INEC 2027 general election budget'",
"metric": one of %s, "value": the number as printed (digits only, no commas), "unit": "naira" or "people" or "units" or "percent" or another short word,
"period": "the year or date range the number refers to, or empty", "kind": one of %s, "quote": "the single sentence that contains the number, copied exactly"}]}
Rules: copy the quote character for character from the document. Do not calculate, convert or round. Do not add statements that are not printed. If none, {"claims": []}.
DOCUMENT:
"""
SAME_PROMPT = """Two sentences from two public documents. Do they state the SAME quantity, about the SAME thing, for the SAME period (so that their numbers should be equal)?
Answer JSON only: {"same": true or false, "reason": "one short sentence", "ordinary_explanations": ["ordinary reasons the numbers could differ, e.g. different date, definition, revision, rounding"]}
A: "%s" (from %s)
B: "%s" (from %s)"""


def now():
    return inv.now()


def open_db(d):
    import agents as A
    db = A.open_db(d)
    db.executescript(SCHEMA)
    for t in WRITE_ONCE:
        db.executescript("CREATE TRIGGER IF NOT EXISTS %s_no_update BEFORE UPDATE ON %s BEGIN SELECT RAISE(ABORT,'%s is write-once'); END;"
                         "CREATE TRIGGER IF NOT EXISTS %s_no_delete BEFORE DELETE ON %s BEGIN SELECT RAISE(ABORT,'%s is write-once'); END;" % (t, t, t, t, t, t))
    return db


def cfg(d):
    try:
        return inv.load_config(d).get("investigate") or {}
    except OSError:
        return {}


def norm_space(s):
    return " ".join(html.unescape(s or "").split())


def doc_text(ext, data, path):
    import triage
    return norm_space(triage.page_text(ext, data, path, limit=120000))


def number_printed(value, sentence):
    """The number appears in the sentence as printed: with or without thousands separators, with an optional decimal part."""
    v = float(value)
    whole = int(v) if v == int(v) else None
    for m in re.finditer(r"(?<![\d.,])(\d{1,3}(?:,\d{3})+|\d+)(?:\.(\d+))?(?!\d|,\d)", sentence):
        x = float(m.group(1).replace(",", "") + ("." + m.group(2) if m.group(2) else ""))
        if abs(x - v) < 1e-9 or (whole is not None and m.group(2) and set(m.group(2)) == {"0"} and int(x) == whole):
            return True
    return False


def words(s):
    return {w for w in re.findall(r"[a-z0-9]+", (s or "").lower()) if w not in STOP and len(w) > 1}


def overlap(a, b):
    A, B = words(a), words(b)
    return len(A & B) / max(1, len(A | B))


def years(s):
    return set(re.findall(r"\b(19\d\d|20\d\d)\b", s or ""))


STATES = ("abia adamawa akwa ibom anambra bauchi bayelsa benue borno cross river delta ebonyi edo ekiti enugu gombe imo jigawa kaduna kano katsina kebbi kogi kwara lagos nasarawa "
          "niger ogun ondo osun oyo plateau rivers sokoto taraba yobe zamfara abuja fct").split()
STATE_NAMES = ("abia", "adamawa", "akwa ibom", "anambra", "bauchi", "bayelsa", "benue", "borno", "cross river", "delta", "ebonyi", "edo", "ekiti", "enugu", "gombe", "imo", "jigawa",
               "kaduna", "kano", "katsina", "kebbi", "kogi", "kwara", "lagos", "nasarawa", "ogun", "ondo", "osun", "oyo", "plateau", "rivers", "sokoto", "taraba", "yobe", "zamfara",
               "fct", "abuja")
NATIONAL = re.compile(r"\b(nationwide|national(?:ly)?|across the country|all (?:36 )?states|entire country|whole country|in nigeria|nigeria['\u2019]s|nigerians? (?:registered|voters))\b", re.I)
# Names of institutions that contain the word "national" say nothing about the place a figure covers.
INSTITUTION = re.compile(r"\b(?:independent national electoral commission|national (?:assembly|population commission|bureau of statistics|identity management commission|commissioners?|chair(?:man|person)|secretar(?:y|iat)|"
                         r"convention|working committee|executive committee|judicial council|security adviser|youth service corps|orientation agency|peace committee|party|leader|publicity secretary))\b", re.I)
COUNTRIES = ("gambia", "ghana", "kenya", "liberia", "sierra leone", "senegal", "cameroon", "benin", "togo", "ivory coast", "mali", "burkina faso", "chad", "uganda", "tanzania", "zambia",
             "zimbabwe", "malawi", "south africa", "ethiopia", "egypt", "united states", "united kingdom", "india", "venezuela", "germany", "france", "brazil")
SUBUNIT = re.compile(r"\b(?:ward|polling unit|pu|lga|local government area|registration area)s?\b", re.I)
SUBKEY_AFTER = re.compile(r"\b(?i:ward|polling unit|pu|lga|local government area|registration area)s?\s*(?:of|no\.?|number|code|:|-)?\s*((?:[A-Z0-9][\w/\-]*)(?:\s+[A-Z0-9][\w/\-]*){0,2})")
SUBKEY_BEFORE = re.compile(r"\b((?:[A-Z0-9][\w\-]*)(?:\s+[A-Z0-9][\w\-]*){0,1})\s+(?i:ward|lga|local government area|registration area)\b")
ELECTIONS_KIND = (("presidential", r"presidential"), ("governorship", r"governorship|gubernatorial"), ("senate", r"senate|senatorial"),
                  ("house of representatives", r"house of representatives|federal constituency|reps\b"), ("state assembly", r"state (?:house of )?assembly"),
                  ("area council", r"area council|fct council|council(?:lor)? election|chairmanship"), ("by-election", r"by-?election"), ("rerun", r"re-?run|supplementary"))


def scope(text):
    """What place the sentence is about, only as far as the sentence itself says: state names, 'country:x', 'national', a named ward or polling unit as 'sub:name',
    a bare 'sub' when a ward, LGA or polling unit is mentioned without a name, or empty when it says nothing."""
    t = (text or "").lower()
    out = {n for n in STATE_NAMES if re.search(r"\b%s\b" % re.escape(n), t)}
    if "abuja" in out or "fct" in out:
        out = (out - {"abuja"}) | {"fct"}
    out |= {"country:" + c for c in COUNTRIES if re.search(r"\b%s\b" % re.escape(c), t)}
    if NATIONAL.search(INSTITUTION.sub(" ", text or "")):
        out.add("national")
    if SUBUNIT.search(text or ""):
        keys = {m.group(1).strip().lower() for m in SUBKEY_AFTER.finditer(text or "")} | {m.group(1).strip().lower() for m in SUBKEY_BEFORE.finditer(text or "")}
        out |= {"sub:" + k for k in keys} if keys else {"sub"}
    return frozenset(out)


def election_kinds(text):
    t = (text or "").lower()
    return frozenset(k for k, rx in ELECTIONS_KIND if re.search(rx, t))


GROUPS = (("male", r"\bmales?\b|\bmen\b"), ("female", r"\bfemales?\b|\bwomen\b"), ("youth", r"\byouths?\b|\byoung (?:people|voters|nigerians|persons)\b"),
          ("elderly", r"\belderly\b|\bsenior citizens?\b"), ("students", r"\bstudents?\b"), ("disability", r"\bdisabilit(?:y|ies)\b|\bpwds?\b"),
          ("new registrants", r"\b(?:newly|new) (?:registered|registrants?|voters)\b|\bfresh registra"), ("diaspora", r"\bdiaspora\b"),
          ("farmers", r"\bfarmers?\b"), ("traders", r"\btraders?\b|\bbusiness ?(?:men|women|people)\b"), ("civil servants", r"\bcivil servants?\b"), ("displaced", r"\bidps?\b|\binternally displaced\b"))
AGE_BAND = re.compile(r"\b(?:aged?|ages|between)\s*(?:of\s*)?(?:between\s*)?(\d{2})\s*(?:-|\u2013|\u2014|to|and)\s*(\d{2})\b(?! (?:per ?cent|million|billion))|\b(\d{2})\s*(?:-|\u2013|\u2014|to)\s*(\d{2})[\s-]*(?:years?|year-olds?)\b", re.I)
AGE_OPEN = re.compile(r"\b(?:aged?|above|over)\s*(\d{2})(?: years?)?(?: and (?:above|over|older))?\b(?! (?:per ?cent|million|billion))|\b(\d{2}) years? and (?:above|over|older)\b", re.I)
_NUM = r"(?<![\d.,])%s(?!\d|,\d)"


def _spans(value, text):
    v = float(value or 0)
    if v != int(v):
        return []
    return [m for n in {"{:,}".format(int(v)), str(int(v))} for m in re.finditer(_NUM % re.escape(n), text or "")]


def group_of(value, text):
    """Which part of the population the sentence ties this number to: '' for everyone, otherwise the named groups ('age 18-34', 'female', ...).
    A number introduced as the whole ('out of 93,469,008', 'a total of ...') is everyone even when the same sentence also talks about a group."""
    t = text or ""
    g = {n for n, rx in GROUPS if re.search(rx, t, re.I)}
    g |= {"age %s-%s" % (m.group(1) or m.group(3), m.group(2) or m.group(4)) for m in AGE_BAND.finditer(t)}
    if not any(x.startswith("age ") for x in g):
        g |= {"age %s+" % (m.group(1) or m.group(2)) for m in AGE_OPEN.finditer(t)}
    if not g:
        return ""
    for m in _spans(value, t):
        if re.search(r"(?:\bout of|\bof (?:the|a) total(?: of)?|\ba total of|\btotal(?: number)? of|\boverall|\bof the)\s*(?:the\s*)?$", t[:m.start()], re.I):
            return ""
    return ",".join(sorted(g))


def value_years(value, text):
    """The year printed straight after the number ('37,060,399 in 2023'), when there is one: a sentence can give one figure for 2023 and another for 2027."""
    out = set()
    for m in _spans(value, text):
        k = re.match(r"\s*(?:registered voters|voters|people|persons|nigerians)?\s*(?:in|for|as of|as at|by|during|ahead of(?: the)?|before(?: the)?)\s+(?:\w+\s+)?((?:19|20)\d\d)\b", (text or "")[m.end():], re.I)
        if k:
            out.add(k.group(1))
    return out


# The cover price of a gazette or a journal subscription is not election money.
COVER_PRICE = re.compile(r"\bper copy\b|\b(?:annual )?subscription\b|\b(?:surface|air) mail\b", re.I)


def claim_key(c):
    """The structured place, election and year of a statement, as fields (not words): country, level (national, state, sub, none), state, sub (named ward, LGA or polling unit), election type, years."""
    text = (c.get("quote") or "") + " " + (c.get("subject") or "")
    sc = scope(text)
    states = sorted(x for x in sc if x in STATE_NAMES or x == "fct")
    countries = sorted(x[8:] for x in sc if x.startswith("country:"))
    subs = sorted(x[4:] for x in sc if x.startswith("sub:"))
    level = "sub" if ("sub" in sc or subs) else "state" if states else "national" if "national" in sc else "none"
    country = countries[0] if countries else "nigeria"
    return {"country": country, "level": level, "state": ",".join(states), "sub": ",".join(subs), "election_type": ",".join(sorted(election_kinds(text))),
            "years": ",".join(sorted(value_years(c.get("value"), c.get("quote")) or years((c.get("period") or "") + " " + (c.get("quote") or ""))))}


def store_keys(db):
    """Writes each statement's structured key once. Returns how many were added."""
    k = 0
    for r in db.execute("SELECT * FROM iv_claims WHERE id NOT IN (SELECT claim_id FROM iv_keys)").fetchall():
        c = dict(r)
        key = claim_key(c)
        db.execute("INSERT OR IGNORE INTO iv_keys VALUES(?,?,?,?,?,?,?)", (c["id"], key["country"], key["level"], key["state"], key["sub"], key["election_type"], key["years"]))
        k += 1
    return k


def _fields(k):
    return {f: {x for x in (k[f] or "").split(",") if x} for f in ("state", "sub", "election_type", "years")}


def _place(k):
    return ", ".join([k["country"]] + ([k["level"]] if k["level"] != "none" else []) + [x for x in (k["state"], k["sub"]) if x]) if (k["level"] != "none" or k["state"] or k["sub"]) else "none stated"


def comparable(a, b, ratio=3.0):
    """Can two statements be about the same thing at all? Decided on the structured key (country, level, state, named ward or unit, election type, years) that is stored for every
    statement in iv_keys, not on a fresh match of words: different countries, places, elections or years, or one far larger than the other with no place stated, mean they are not,
    and no case is opened. Returns (True, '') or (False, reason)."""
    if a.get("url") and a.get("url") == b.get("url"):
        return False, "both are saved copies of the same web page, so this is one document and not two"
    if COVER_PRICE.search(a.get("quote") or "") or COVER_PRICE.search(b.get("quote") or ""):
        return False, "a cover price or subscription price of a publication is not election money"
    ga, gb = group_of(a.get("value"), a.get("quote")), group_of(b.get("value"), b.get("quote"))
    if ga != gb:
        return False, "the figures count different groups of people (%s and %s)" % (ga or "everyone", gb or "everyone")
    if len(ga.split(",")) > 1:
        return False, "the sentence names several groups of people and does not make clear which one the figure counts"
    ka, kb = claim_key(a), claim_key(b)
    fa, fb = _fields(ka), _fields(kb)
    if (ka["level"] == "sub" and not fa["sub"]) or (kb["level"] == "sub" and not fb["sub"]):
        return False, "a ward, local government area or polling unit is mentioned without a name, so the two cannot be matched to the same place"
    if (ka["country"], ka["level"], ka["state"], ka["sub"]) != (kb["country"], kb["level"], kb["state"], kb["sub"]):
        return False, "the two sentences are about different places (%s and %s)" % (_place(ka), _place(kb))
    ea, eb = fa["election_type"], fb["election_type"]
    rules = any(str(x.get("method") or "").startswith(("rules", "pdf-two-readings")) for x in (a, b))      # both are fixed-rule readings
    if ea != eb and ((ea and eb) or rules):
        return False, "the two sentences are about different elections (%s and %s)" % (", ".join(sorted(ea)) or "none stated", ", ".join(sorted(eb)) or "none stated")
    ya, yb = fa["years"], fb["years"]
    if ya and yb and not (ya & yb):
        return False, "the figures refer to different years"
    if ka["level"] == "none":
        if rules:
            return False, "a fixed-rule reading cannot tell the place, and neither sentence states one"
        hi, lo = max(abs(a["value"]), abs(b["value"])), min(abs(a["value"]), abs(b["value"]))
        if lo == 0 or hi / lo > ratio:
            return False, "the figures differ by more than %gx and no place is stated, which usually means different levels, not a discrepancy" % ratio
    return True, ""


# ---------------------------------------------------------------- 1. understand
def providers(d, env):
    import providers as PV
    c = cfg(d)
    conf = inv.load_config(d)
    pool = [c.get("extractor"), c.get("checker")] + list((conf.get("ai_reader") or {}).get("readers") or []) + [(conf.get("ai_reader") or {}).get("arbiter")] + list((conf.get("ai_reader") or {}).get("rereaders") or [])
    out, seen = [], set()
    for p in pool:
        if p and p.get("model") and (p.get("name"), p.get("model")) not in seen and (not p.get("key_env") or env.get(p["key_env"])):
            seen.add((p.get("name"), p.get("model")))
            pr = PV.Provider(p, env)
            pr.paid = p.get("name") in (c.get("paid_providers") or []) or bool(p.get("paid"))
            out.append(pr)
    return out


def parse_json(text):
    m = re.search(r"\{.*\}", text or "", re.S)
    return json.loads(m.group(0)) if m else None


def metered(d, prov, prompt, max_tokens):
    """Every model call is counted against the provider's token_cap and logged in the private ledger."""
    import time as _t
    import providers as PV
    if getattr(prov, "token_cap", 0) and getattr(prov, "used", 0) >= prov.token_cap:
        raise RuntimeError("token cap reached for this run")
    t0 = _t.time()
    try:
        t, ti, to = prov.call(None, None, prompt, max_tokens=max_tokens)
    except Exception as e:
        if d and hasattr(prov, "name"):
            PV.log_call(d, prov, False, str(e) if isinstance(e, RuntimeError) else type(e).__name__, 0, 0, int((_t.time() - t0) * 1000))
        raise
    prov.used = getattr(prov, "used", 0) + ti + to
    if d and hasattr(prov, "name"):
        PV.log_call(d, prov, True, "", ti, to, int((_t.time() - t0) * 1000))
    return t


def ai_claims(prov, text, d=None):
    t = metered(d, prov, EXTRACT_PROMPT % (", ".join(METRICS), ", ".join(KINDS)) + text[:60000], 4000)
    j = parse_json(t)
    if j is None:
        raise ValueError("the AI's answer could not be read")
    return j.get("claims") or []


RULE_METRIC = {"registered": "registered_voters", "pvc_collected": "collected_pvcs", "pvc_uncollected": "uncollected_pvcs", "accredited": "accredited_voters",
               "votes_cast": "votes_cast", "valid_votes": "valid_votes", "rejected_votes": "rejected_votes"}


def rule_claims(text):
    """Without AI: the fixed-rule extractor (metric phrase directly before the number). The subject is the metric plus the years in the sentence."""
    out = []
    for c in inv.extract_claims(text):
        if c.get("confidence") != "high":
            continue
        q = c["excerpt"]
        m = RULE_METRIC.get(c["metric"], "other")
        out.append({"actor": "", "subject": (inv.LABEL.get(c["metric"], c["metric"]) + " " + " ".join(sorted(years(q)))).strip(), "metric": m, "value": c["value"], "unit": "people",
                    "period": " ".join(sorted(years(q))), "kind": "statement", "quote": q})
    return out


def keep_claim(c, text):
    """Returns the cleaned claim, or None if its sentence or number is not printed in the document."""
    try:
        v = float(str(c.get("value")).replace(",", ""))
    except (TypeError, ValueError):
        return None
    q = norm_space(c.get("quote"))
    if len(q) < 12 or q not in text or not number_printed(v, q):
        return None
    m = c.get("metric") if c.get("metric") in METRICS else "other"
    k = c.get("kind") if c.get("kind") in KINDS else "statement"
    return {"actor": norm_space(c.get("actor"))[:120], "subject": norm_space(c.get("subject"))[:200] or m.replace("_", " "), "metric": m, "value": v,
            "unit": norm_space(c.get("unit"))[:30].lower(), "period": norm_space(c.get("period"))[:40], "kind": k, "quote": q[:600]}


def pending_docs(db, d, limit):
    rows = []
    for r in db.execute("SELECT v.source_id, v.sha256, v.ext, v.first_seen, s.url, s.title FROM versions v LEFT JOIN sources s ON s.id=v.source_id ORDER BY v.first_seen"):
        rows.append((r[1], r[0], r[4], r[5], r[2], r[3]))
    try:
        for r in db.execute("SELECT url, sha256, title, decided_at FROM triage WHERE decision='keep' ORDER BY decided_at"):
            rows.append((r[1], None, r[0], r[2], None, r[3]))
    except Exception:
        pass
    done = {r[0] for r in db.execute("SELECT sha256 FROM iv_docs")}
    out, seen = [], set()
    for sha, sid, url, title, ext, first in rows:
        if sha and sha not in done and sha not in seen:
            seen.add(sha)
            out.append({"sha256": sha, "source_id": sid, "url": url or "", "title": title or "", "ext": ext, "date": first or ""})
    return out[:limit]


def object_path(d, sha, ext=None, source_id=None):
    od = os.path.join(d, "archive", "objects")
    for e in ([ext] if ext else []) + [".html", ".htm", ".pdf", ".txt", ".json", ".csv"]:
        if e and os.path.exists(os.path.join(od, sha + e)):
            return os.path.join(od, sha + e), e
    if source_id:                                   # a registered source kept as archive/<id>.<ext>: used only if its bytes still have this fingerprint
        p = inv.find_local(d, source_id)
        if p and hashlib.sha256(open(p, "rb").read()).hexdigest() == sha:
            return p, os.path.splitext(p)[1]
    return None, None


TRANSIENT = ("HTTP 429", "HTTP 500", "HTTP 502", "HTTP 503", "HTTP 504", "HTTP 529", "TimeoutError", "URLError", "timeout", "ConnectionResetError", "RemoteDisconnected", "token cap reached")


def transient(e):
    """A rate limit or outage (normal on free plans): the work is left for the next pass instead of being decided without the model."""
    return any(t in str(e) or t == type(e).__name__ for t in TRANSIENT)


def understand(db, d, env, limit, provs):
    n = {"docs_read": 0, "claims_kept": 0, "claims_refused": 0, "ai_deferred": "", "docs_reanalysed": 0}
    todo = pending_docs(db, d, limit)
    if provs and len(todo) < limit:        # an AI model is now available: documents that were only read by fixed rules are read again, a few per pass
        for r in db.execute("SELECT i.sha256, i.source_id, i.url, i.title, i.ext, i.at, (SELECT MIN(first_seen) FROM versions v WHERE v.sha256=i.sha256) AS fs FROM iv_docs i "
                            "WHERE i.status='read' AND (i.method IS NULL OR i.method NOT LIKE 'ai:%') ORDER BY i.at LIMIT ?", (limit - len(todo),)).fetchall():
            todo.append({"sha256": r[0], "source_id": r[1], "url": r[2] or "", "title": r[3] or "", "ext": r[4], "date": r[6] or r[5] or "", "redo": True})
    for doc in todo:
        p, ext = object_path(d, doc["sha256"], doc["ext"], doc["source_id"])
        host = (re.match(r"https?://([^/]+)", doc["url"] or "") or [None, ""])[1]
        if not p:
            db.execute("INSERT OR IGNORE INTO iv_docs VALUES(?,?,?,?,?,?,?,?,?,?,?)", (doc["sha256"], doc["source_id"], doc["url"], host, doc["title"], ext, now(), "missing", 0, None, "archived copy not found"))
            continue
        text = doc_text(ext, open(p, "rb").read(), p)
        if len(text) < 40:
            db.execute("INSERT OR IGNORE INTO iv_docs VALUES(?,?,?,?,?,?,?,?,?,?,?)", (doc["sha256"], doc["source_id"], doc["url"], host, doc["title"], ext, now(), "no_text", 0, None, "no readable text (a scan needs OCR)"))
            continue
        method, raw, err = "rules", None, None
        if provs:
            try:
                raw, method = ai_claims(provs[0], text, d), "ai:" + provs[0].model
            except Exception as e:
                if transient(e):
                    n["ai_deferred"] = "%s unavailable (%s): remaining documents wait for the next pass" % (provs[0].model, str(e)[:60])
                    break
                err = "AI extraction failed (%s); fixed rules used" % str(e)[:120]
        if raw is None:
            raw = rule_claims(text)
        kept = 0
        for c in raw:
            k = keep_claim(c, text)
            if not k:
                n["claims_refused"] += 1
                if method.startswith("ai:") and isinstance(c, dict):
                    HQ.send(db, "statement", "%s: %s = %s. Words given: %s" % (c.get("subject"), c.get("metric"), c.get("value"), c.get("quote") or "none"),
                            "The figure or the words could not be found in the document as the AI gave them.", sha256=doc["sha256"], url=doc["url"] or "")
                continue
            db.execute("INSERT OR IGNORE INTO iv_claims(sha256,url,host,doc_date,at,actor,subject,metric,value,unit,period,kind,quote,method) VALUES(?,?,?,?,?,?,?,?,?,?,?,?,?,?)",
                       (doc["sha256"], doc["url"], host, doc["date"], now(), k["actor"], k["subject"], k["metric"], k["value"], k["unit"], k["period"], k["kind"], k["quote"], method))
            kept += 1
        if doc.get("redo"):
            db.execute("UPDATE iv_docs SET at=?, claims=?, method=?, error=? WHERE sha256=?", (now(), kept, method, err, doc["sha256"]))
            n["docs_reanalysed"] += 1
        else:
            db.execute("INSERT OR IGNORE INTO iv_docs VALUES(?,?,?,?,?,?,?,?,?,?,?)", (doc["sha256"], doc["source_id"], doc["url"], host, doc["title"], ext, now(), "read", kept, method, err))
        n["docs_read"] += 1
        n["claims_kept"] += kept
    return n


def pdf_leads(db, d, limit=25):
    """Figures from the archive's official PDFs, as private leads. Only a number that BOTH independent readings (text layer and OCR) printed the same number of times is used, and only from a
    sentence the fixed-rule reader recognises. These claims carry no archived web copy, so the verify step cannot re-open them: a case that rests on one stays a lead and is never published."""
    n = {"pdf_docs": 0, "pdf_claims": 0}
    path = os.path.join(d, "documents.db")
    if not os.path.exists(path):
        return n
    dr = sqlite3.connect(path)
    dr.row_factory = sqlite3.Row
    try:
        done = {r[0] for r in db.execute("SELECT sha256 FROM iv_docs WHERE method='pdf-two-readings'")}
        for doc in dr.execute("SELECT sha256, name FROM dr_docs WHERE kind='official' ORDER BY name").fetchall():
            if doc["sha256"] in done:
                continue
            if n["pdf_docs"] >= limit:
                break
            agreed = {(r[0], r[1]) for r in dr.execute("SELECT page, value FROM dr_numbers WHERE sha256=? AND status='agreed'", (doc["sha256"],))}
            kept = 0
            for pg in dr.execute("SELECT page, text FROM dr_pages WHERE sha256=? AND reader='layer' AND text != '' ORDER BY page", (doc["sha256"],)).fetchall():
                flat = norm_space(pg["text"])
                for cl in rule_claims(pg["text"]):
                    k = keep_claim(cl, flat)
                    if not k or (pg["page"], int(k["value"])) not in agreed:
                        continue
                    db.execute("INSERT OR IGNORE INTO iv_claims(sha256,url,host,doc_date,at,actor,subject,metric,value,unit,period,kind,quote,method) VALUES(?,?,?,?,?,?,?,?,?,?,?,?,?,?)",
                               (doc["sha256"], "", "archive PDF (private)", "", now(), "", k["subject"], k["metric"], k["value"], k["unit"], k["period"], k["kind"], k["quote"], "pdf-two-readings"))
                    kept += 1
            db.execute("INSERT OR IGNORE INTO iv_docs VALUES(?,?,?,?,?,?,?,?,?,?,?)", (doc["sha256"], "archive", "", "archive PDF (private)", doc["name"], "pdf", now(), "read", kept, "pdf-two-readings", None))
            n["pdf_docs"] += 1
            n["pdf_claims"] += kept
    finally:
        dr.close()
    return n


# ---------------------------------------------------------------- 2. connect
def step(db, case, name, status, text, data=None):
    db.execute("INSERT INTO iv_steps(case_id,at,step,status,text,data) VALUES(?,?,?,?,?,?)", (case, now(), name, status, text, json.dumps(data or {}, default=str)))


def status_of(db, case):
    r = db.execute("SELECT status FROM iv_steps WHERE case_id=? ORDER BY id DESC LIMIT 1", (case,)).fetchone()
    return r[0] if r else None


def same_quantity(a, b, tol):
    return a["metric"] == b["metric"] and (a["unit"] or "") == (b["unit"] or "") and overlap(a["subject"], b["subject"]) >= tol


def fmtv(v):
    return "{:,}".format(int(v)) if float(v) == int(v) else "{:,}".format(v)


def buckets(claims):
    out = {}
    for c in claims:
        out.setdefault((c["metric"], c["unit"] or ""), []).append(c)
    return out


ACTIVE = ("open", "lead", "seeking", "challenged", "unresolved")


# Only money and things can be delivered, released or spent. An age limit, a percentage, a deadline or a head count cannot, so no such question is opened for them.
DELIVERABLE = ("budget_amount", "amount_released", "amount_spent", "contract_value", "contracts_awarded", "devices", "polling_units")


def not_deliverable(c):
    """Why a statement cannot open a 'where is the evidence of delivery' question, or ''."""
    if COVER_PRICE.search(c["quote"] or ""):
        return "a cover price or subscription price of a publication is not election money"
    if c["metric"] not in DELIVERABLE:
        return "a %s is not something that is delivered, released or spent" % (c["metric"] or "figure").replace("_", " ")
    return ""


def pair_key(a, b):
    """One question per pair of figures: the same two numbers for the same quantity, place, election and years are one case, however many pages repeat them.
    Pairs that can be re-checked against an archived page are kept apart from pairs that cannot, so an uncheckable pair never hides a checkable one."""
    ks = sorted(((x["value"],) + tuple(claim_key(x)[f] for f in ("country", "level", "state", "sub", "election_type")) for x in (a, b)), key=str)
    return (a["metric"], a["unit"] or "", bool(a["url"] and b["url"]), tuple(ks))


def withdraw_noise(db):
    """Cases that do not pass the comparability rule, and repeats of a case that is already open, are withdrawn with a written reason (nothing is deleted; the case and its history stay).
    Published cases are never touched."""
    k, first, cases = 0, {}, []
    for r in db.execute("SELECT * FROM iv_cases WHERE origin='documents_differ' ORDER BY opened_at, id").fetchall():
        st = status_of(db, r["id"])
        if st == "withdrawn":
            continue
        a, b = db.execute("SELECT * FROM iv_claims WHERE id=?", (r["claim_a"],)).fetchone(), db.execute("SELECT * FROM iv_claims WHERE id=?", (r["claim_b"],)).fetchone()
        if a and b:
            cases.append((st, r, dict(a), dict(b)))
    cases.sort(key=lambda x: x[0] in ACTIVE)                                    # a published case is always the one that stays
    for st, r, a, b in cases:
        why = "" if st not in ACTIVE else comparable(a, b)[1]
        if why:
            step(db, r["id"], "verify", "withdrawn", "Withdrawn: the two statements are not comparable (%s). No discrepancy is claimed." % why)
            k += 1
            continue
        key = pair_key(a, b)
        if key in first and st in ACTIVE:
            step(db, r["id"], "verify", "withdrawn", "Withdrawn: this repeats case %s (the same two figures for the same quantity). That case stays open." % first[key])
            k += 1
            continue
        first.setdefault(key, r["id"])
    for r in db.execute("SELECT * FROM iv_cases WHERE origin='missing_evidence'").fetchall():
        a = db.execute("SELECT * FROM iv_claims WHERE id=?", (r["claim_a"],)).fetchone()
        if a and status_of(db, r["id"]) in ACTIVE and not_deliverable(a):
            step(db, r["id"], "verify", "withdrawn", "Withdrawn: %s." % not_deliverable(a))
            k += 1
    return k


def open_pairs(db):
    out = set()
    for r in db.execute("SELECT * FROM iv_cases WHERE origin='documents_differ'").fetchall():
        if status_of(db, r["id"]) != "withdrawn":
            a, b = db.execute("SELECT * FROM iv_claims WHERE id=?", (r["claim_a"],)).fetchone(), db.execute("SELECT * FROM iv_claims WHERE id=?", (r["claim_b"],)).fetchone()
            if a and b:
                out.add(pair_key(dict(a), dict(b)))
    return out


def connect(db, d, c):
    """Compares every new statement with every statement on the same quantity. Only pairs involving a statement not compared before are looked at."""
    tol = float(c.get("min_subject_overlap", 0.6))
    claims = [dict(r) for r in db.execute("SELECT * FROM iv_claims WHERE metric != 'other' ORDER BY id")]
    sp = os.path.join(d, "investigate_state.json")
    try:
        last = json.load(open(sp)).get("compared_up_to", 0)
    except Exception:
        last = 0
    n = {"compared": 0, "agree": 0, "cases_opened": 0, "missing_evidence_opened": 0}
    n["keys_stored"] = store_keys(db)
    groups = buckets(claims)
    n["withdrawn"] = withdraw_noise(db)                      # first, so a wrong older case never blocks a right new one
    known = open_pairs(db)
    for group in groups.values():
        for i, a in enumerate(group):
            for b in group[i + 1:]:
                if max(a["id"], b["id"]) <= last or a["sha256"] == b["sha256"] or overlap(a["subject"], b["subject"]) < tol:
                    continue
                if a["value"] != b["value"] and not comparable(a, b)[0]:
                    n["not_comparable"] = n.get("not_comparable", 0) + 1
                    continue
                n["compared"] += 1
                if a["value"] == b["value"]:
                    n["agree"] += 1
                    continue
                cid = "diff:" + hashlib.sha256(("%d|%d" % (min(a["id"], b["id"]), max(a["id"], b["id"]))).encode()).hexdigest()[:16]
                if db.execute("SELECT 1 FROM iv_cases WHERE id=?", (cid,)).fetchone():
                    continue
                pk = pair_key(a, b)
                if pk in known:
                    n["repeats"] = n.get("repeats", 0) + 1
                    continue
                known.add(pk)
                q = "Two public documents give different figures for %s (%s): %s and %s. Why?" % (a["subject"], a["metric"].replace("_", " "), fmtv(a["value"]), fmtv(b["value"]))
                db.execute("INSERT INTO iv_cases VALUES(?,?,?,?,?,?,?,?,?,?)", (cid, now(), "documents_differ", q, a["subject"], a["metric"], a["unit"], a["period"] or b["period"], a["id"], b["id"]))
                step(db, cid, "connect", "open", "Engine compared %s (%s) with %s (%s): different figures." % (a["host"] or a["sha256"][:12], fmtv(a["value"]), b["host"] or b["sha256"][:12], fmtv(b["value"])),
                     {"a": a["id"], "b": b["id"], "difference": b["value"] - a["value"]})
                n["cases_opened"] += 1
    for a in claims:
        if a["kind"] not in FORWARD or a["id"] <= last or not_deliverable(a):
            continue
        cid = "missing:%d" % a["id"]
        later = [b for b in groups.get((a["metric"], a["unit"] or ""), []) if b["id"] != a["id"] and b["kind"] in BACKWARD and overlap(a["subject"], b["subject"]) >= tol]
        if later or db.execute("SELECT 1 FROM iv_cases WHERE id=?", (cid,)).fetchone():
            continue
        q = "%s gives a %s of %s for %s. Is there a public document showing what was delivered, released or spent?" % (a["actor"] or a["host"] or "A public document", a["kind"], fmtv(a["value"]), a["subject"])
        db.execute("INSERT INTO iv_cases VALUES(?,?,?,?,?,?,?,?,?,?)", (cid, now(), "missing_evidence", q, a["subject"], a["metric"], a["unit"], a["period"], a["id"], None))
        step(db, cid, "investigate", "seeking", "No later document about delivery found yet; search terms sent to the crawler.", {"terms": sorted(words(a["subject"]))[:8]})
        n["missing_evidence_opened"] += 1
    if claims:
        inv.write_file(sp, json.dumps({"compared_up_to": claims[-1]["id"]}))
    # remember: missing-evidence cases that now have a later document
    for r in db.execute("SELECT * FROM iv_cases WHERE origin='missing_evidence'").fetchall():
        if status_of(db, r["id"]) != "seeking":
            continue
        a = db.execute("SELECT * FROM iv_claims WHERE id=?", (r["claim_a"],)).fetchone()
        later = [b for b in groups.get((a["metric"], a["unit"] or ""), []) if b["kind"] in BACKWARD and overlap(a["subject"], b["subject"]) >= tol]
        if later:
            b = later[0]
            step(db, r["id"], "remember", "evidence_found", "A later document gives %s for this (%s). The figures can now be compared." % (fmtv(b["value"]), b["host"] or b["sha256"][:12]), {"claim": b["id"]})
    return n


# ---------------------------------------------------------------- 3-6. investigate, challenge, verify, publish
def claim(db, i):
    r = db.execute("SELECT c.*, d.source_id AS source_id FROM iv_claims c LEFT JOIN iv_docs d ON d.sha256=c.sha256 WHERE c.id=?", (i,)).fetchone()
    return dict(r) if r else None


def recheck(d, c):
    """Verify step: the archived file still has the fingerprint, the sentence and the number."""
    sid = None
    try:
        sid = c.get("source_id")
    except Exception:
        pass
    p, ext = object_path(d, c["sha256"], None, sid)
    if not p:
        return False, "archived copy not found"
    data = open(p, "rb").read()
    if hashlib.sha256(data).hexdigest() != c["sha256"]:
        return False, "archived copy does not match its fingerprint"
    t = doc_text(ext, data, p)
    if c["quote"] not in t:
        return False, "sentence not found in the archived copy"
    if not number_printed(c["value"], c["quote"]):
        return False, "number not printed in the sentence"
    return True, "fingerprint, sentence and number re-checked"


def ordinary(a, b, tol):
    out = []
    ya, yb = years(a["period"] + " " + a["quote"]), years(b["period"] + " " + b["quote"])
    if ya and yb and not (ya & yb):
        out.append("the figures refer to different years (%s and %s)" % (", ".join(sorted(ya)), ", ".join(sorted(yb))))
    if (a["unit"] or "") != (b["unit"] or ""):
        out.append("the units differ")
    hi = max(abs(a["value"]), abs(b["value"])) or 1
    if abs(a["value"] - b["value"]) / hi <= tol:
        out.append("the difference is within rounding (%.2f%%)" % (100 * abs(a["value"] - b["value"]) / hi))
    if a["url"] and a["url"] == b["url"]:
        out.append("they are an earlier and a later version of the same page, so the later figure may be a revision")
    if a["kind"] in FORWARD and b["kind"] in BACKWARD or b["kind"] in FORWARD and a["kind"] in BACKWARD:
        out.append("one is a plan or promise and the other an outcome, so a difference is a gap between them, not an error in either document")
    return out


def periods_match(a, b):
    pa, pb = years(a["period"]) or years(a["quote"]), years(b["period"]) or years(b["quote"])
    return bool(pa) and pa == pb


def advance(db, d, env, c, provs):
    import agents as A
    tol = float(c.get("rounding_tolerance", 0.005))
    n = {"challenged": 0, "verified": 0, "published": 0, "held": 0, "updates": 0}
    checker = provs[1] if len(provs) > 1 else None
    for r in db.execute("SELECT * FROM iv_cases WHERE origin='documents_differ' ORDER BY opened_at").fetchall():
        st = status_of(db, r["id"])
        if st == "lead" and checker:           # a lead that was held only because no second model existed is examined again once one is configured
            last = db.execute("SELECT text FROM iv_steps WHERE case_id=? ORDER BY id DESC LIMIT 1", (r["id"],)).fetchone()
            if last and "no second AI model is configured" in (last[0] or ""):
                st = "open"
        if st not in ("open",):
            continue
        a, b = claim(db, r["claim_a"]), claim(db, r["claim_b"])
        reasons = ordinary(a, b, tol)
        ai = None
        if checker:
            try:
                t = metered(d, checker, SAME_PROMPT % (a["quote"], a["host"] or "document A", b["quote"], b["host"] or "document B"), 800)
                ai = parse_json(t)
            except Exception as e:
                if transient(e):
                    n["checker_deferred"] = n.get("checker_deferred", 0) + 1
                    continue                              # case stays open; checked again next pass
                ai = {"error": str(e)[:120]}
        step(db, r["id"], "challenge", "challenged", "Ordinary explanations tested by the engine: %s." % ("; ".join(reasons) or "none of the tested ones applies"),
             {"engine": reasons, "ai_text_by": checker.model if checker else None, "ai": ai})
        n["challenged"] += 1
        ok_a, why_a = recheck(d, a)
        ok_b, why_b = recheck(d, b)
        if not (ok_a and ok_b):
            step(db, r["id"], "verify", "unresolved", "Could not re-verify: %s / %s." % (why_a, why_b))
            continue
        blockers = []
        if any(x.startswith("the figures refer to different years") or x == "the units differ" or x.startswith("the difference is within rounding") for x in reasons):
            blockers.append("an ordinary explanation applies")
        if not periods_match(a, b):
            blockers.append("the period of one or both figures is not stated, or they differ")
        if not checker:
            blockers.append("no second AI model is configured to confirm the two sentences describe the same quantity")
        elif not (isinstance(ai, dict) and ai.get("same") is True):
            blockers.append("the second AI model did not confirm the two sentences describe the same quantity")
        if blockers:
            step(db, r["id"], "verify", "lead", "Verified as printed in both archived documents, but kept as a lead: %s." % "; ".join(blockers), {"difference": b["value"] - a["value"]})
            n["held"] += 1
            continue
        step(db, r["id"], "verify", "verified", "Both archived documents re-opened: fingerprints match, both sentences and numbers found; difference recomputed: %s." % fmtv(b["value"] - a["value"]))
        n["verified"] += 1
        if c.get("publish", True) is False:
            continue
        text = ("Two public documents give different figures for %s (%s): %s (archived %s, fingerprint %s) prints %s; %s (archived %s, fingerprint %s) prints %s. "
                "Difference %s. Both sentences are kept word for word in the archive and anyone can re-check them. Ordinary reasons such as a revision or a different "
                "definition are possible; %s." % (a["subject"], a["metric"].replace("_", " "), a["host"] or "document A", (a["doc_date"] or "")[:10], a["sha256"][:12], fmtv(a["value"]),
                                                  b["host"] or "document B", (b["doc_date"] or "")[:10], b["sha256"][:12], fmtv(b["value"]), fmtv(b["value"] - a["value"]), A.NOT_CAUSE))
        try:
            pub = A.publish(db, d, "investigate", "iv:" + r["id"], "documents_differ", text)
        except Exception as e:
            step(db, r["id"], "publish", "lead", "Not published: %s." % str(e)[:200])
            continue
        if pub:
            step(db, r["id"], "publish", "published", text)
            n["published"] += 1
        else:
            h = db.execute("SELECT why FROM agent_held WHERE key=?", ("iv:" + r["id"],)).fetchone()
            if h and h[0].startswith("wording refused"):
                step(db, r["id"], "publish", "lead", "Not published, waiting for a person: %s." % h[0][:200])
    # remember: a published difference where a newer document on the same quantity now agrees with the other side
    tolo = float(c.get("min_subject_overlap", 0.6))
    for r in db.execute("SELECT * FROM iv_cases WHERE origin='documents_differ'").fetchall():
        if status_of(db, r["id"]) != "published":
            continue
        a, b = claim(db, r["claim_a"]), claim(db, r["claim_b"])
        newer = db.execute("SELECT * FROM iv_claims WHERE id > ? ORDER BY id", (max(a["id"], b["id"]),)).fetchall()
        for x in map(dict, newer):
            if x["sha256"] not in (a["sha256"], b["sha256"]) and same_quantity(a, x, tolo) and x["value"] in (a["value"], b["value"]) and comparable(a, x)[0] and comparable(b, x)[0]:
                text = "Update on %s (%s): a newer public document (%s, fingerprint %s) prints %s, matching one of the two earlier figures; %s." % (
                    a["subject"], a["metric"].replace("_", " "), x["host"] or "document", x["sha256"][:12], fmtv(x["value"]), A.NOT_CAUSE)
                if A.publish(db, d, "investigate", "iv:%s:update:%d" % (r["id"], x["id"]), "investigation_update", text):
                    step(db, r["id"], "remember", "published", text)
                    n["updates"] += 1
                break
    return n


def crawl_questions(db, d):
    """Open cases become search questions for the crawler (they only change fetch order)."""
    qs = []
    for r in db.execute("SELECT * FROM iv_cases ORDER BY opened_at DESC"):
        if status_of(db, r["id"]) in ("open", "seeking", "lead", "unresolved"):
            t = sorted(words(r["subject"]) | ({r["metric"].replace("_", " ")} if r["metric"] != "other" else set()))
            if t:
                qs.append({"text": r["question"], "terms": t[:8], "case": r["id"]})
    p = os.path.join(d, "investigation_questions.json")
    inv.write_file(p, json.dumps(qs[:200], indent=1))
    return len(qs)


def export(db, d):
    cases = []
    for r in db.execute("SELECT * FROM iv_cases ORDER BY opened_at DESC"):
        steps = [dict(s) for s in db.execute("SELECT at, step, status, text FROM iv_steps WHERE case_id=? ORDER BY id", (r["id"],))]
        ev = []
        for i in (r["claim_a"], r["claim_b"]):
            c = claim(db, i) if i else None
            if c:
                ev.append({"key": claim_key(c), "group": group_of(c["value"], c["quote"]) or "everyone", "url": c["url"], "host": c["host"], "archived": c["doc_date"], "sha256": c["sha256"], "value": c["value"], "unit": c["unit"], "period": c["period"], "kind": c["kind"], "sentence": c["quote"], "read_by": c["method"]})
        cases.append({"id": r["id"], "opened": r["opened_at"], "origin": r["origin"], "question": r["question"], "subject": r["subject"], "metric": r["metric"],
                      "status": steps[-1]["status"] if steps else "open", "steps": steps, "evidence": ev})
    import relevance
    ranked = relevance.classify_cases(cases, cfg(d).get("relevance"))      # adds tier and priority to each case in place
    pub = os.path.join(d, "public")
    os.makedirs(pub, exist_ok=True)
    inv.write_file(os.path.join(pub, "investigations.json"), json.dumps({"generated": now(), "note": "Cases are questions the engine is pursuing. A published case states that documents differ; it is not a statement about cause. "
                                                                         "Tier 2027 = about the 2027 elections; baseline = an earlier election; archive = everything else. Priority (0 to 1) is a fixed formula: size of the difference in votes or voters, evidence strength, repetition.",
                                                                         "ranked_ids": [c["id"] for c in ranked], "cases": cases}, indent=1, default=str))
    return cases


def activity(db, d):
    def one(sql, default=0):
        try:
            return db.execute(sql).fetchone()[0] or 0
        except Exception:
            return default
    st = {}
    try:
        st = json.load(open(os.path.join(d, "crawl_state.json"), encoding="utf-8"))
    except Exception:
        pass
    cases = [dict(r) for r in db.execute("SELECT id, origin FROM iv_cases")]
    by = {}
    for r in cases:
        s = status_of(db, r["id"]) or "open"
        by[s] = by.get(s, 0) + 1
    a = {"generated": now(), "pages_known_to_crawler": len(st.get("urls") or st.get("pages") or {}), "crawler_runs": st.get("runs", 0),
         "hosts": one("SELECT COUNT(DISTINCT host) FROM iv_docs WHERE host != ''"),
         "documents_collected": one("SELECT COUNT(*) FROM versions"), "documents_analysed": one("SELECT COUNT(*) FROM iv_docs WHERE status='read'"),
         "statements_extracted": one("SELECT COUNT(*) FROM iv_claims"), "cases": len(cases), "cases_by_status": by,
         "missing_evidence_questions": sum(1 for r in cases if r["origin"] == "missing_evidence"),
         "published": one("SELECT COUNT(*) FROM agent_published WHERE agent='investigate'")}
    inv.write_file(os.path.join(d, "public", "intelligence_activity.json"), json.dumps(a, indent=1))
    return a


BUDGET_FILE = "ai_paid_passes.json"


def paid_passes_today(d):
    """How many runs today used a paid model. Operational counter, not evidence."""
    try:
        j = json.load(open(os.path.join(d, BUDGET_FILE)))
    except (OSError, ValueError):
        return 0
    return int(j.get("count", 0)) if j.get("day") == now()[:10] else 0


def note_paid_pass(d):
    n = paid_passes_today(d) + 1
    tmp = os.path.join(d, BUDGET_FILE + ".tmp")
    json.dump({"day": now()[:10], "count": n}, open(tmp, "w"))
    os.replace(tmp, os.path.join(d, BUDGET_FILE))
    return n


def run(d, env=None, limit=None):
    env = env if env is not None else os.environ
    c = cfg(d)
    db = open_db(d)
    try:
        provs = providers(d, env)
        out = {"ai_models": [p.model for p in provs]}
        cap = int(c.get("paid_passes_per_day", 0) or 0)       # 0 = no cap; the server default is 2
        if cap and any(getattr(p, "paid", False) for p in provs) and paid_passes_today(d) >= cap:
            provs = [p for p in provs if not getattr(p, "paid", False)]
            out["paid_ai"] = "paused: %d paid passes already used today (limit %d); free models and fixed rules continue" % (cap, cap)
            out["ai_models"] = [p.model for p in provs]
        n_limit = int(limit or c.get("docs_per_pass", 40))
        if provs and getattr(provs[0], "paid", False) and not limit:
            n_limit = int(c.get("paid_docs_per_pass", n_limit))   # a paid pass is rare, so it does more
        out.update(understand(db, d, env, n_limit, provs))
        out.update(pdf_leads(db, d, int(c.get("pdf_docs_per_pass", 25))))
        out.update(connect(db, d, c))
        out.update(advance(db, d, env, c, provs))
        if any(getattr(p, "paid", False) and getattr(p, "used", 0) for p in provs):
            out["paid_passes_today"] = note_paid_pass(d)
        out["crawl_questions"] = crawl_questions(db, d)
        db.commit()
        export(db, d)
        activity(db, d)
        db.commit()
        return out
    finally:
        db.close()


def main(argv=None):
    ap = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    s = ap.add_subparsers(dest="cmd", required=True)
    r = s.add_parser("run"); r.add_argument("dir"); r.add_argument("--docs", type=int)
    s.add_parser("show").add_argument("dir")
    a = ap.parse_args(argv)
    if a.cmd == "run":
        print(json.dumps(run(a.dir, limit=a.docs), indent=1))
    else:
        db = open_db(a.dir)
        for c in export(db, a.dir)[:50]:
            print(c["status"].ljust(15), c["question"][:150])
        db.close()
    return 0


if __name__ == "__main__":
    sys.exit(main())
