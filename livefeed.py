"""Reads archived news pages, live blogs and statements for ward, local government and state results, and files each one as a reported total (reported_totals.py).

What goes in is only what can be checked: the words must be on the stored page, every figure must stand next to its own party or count in those words (figbind.py), one quote may cover one area
only, and the area must match INEC's polling unit list. Anything that does not match is counted and listed as unmatched, never guessed.

Which election a result belongs to is decided per result, never assumed (which_election): the page must be first archived on or after that election's day, must say when it was published, and the
kind of contest must be stated (in the quote, else the title, else the page if it names one kind only). Whatever fails is kept in lf_held with the reason and is not filed.

A fixed-rule reader always runs (results lists as Nigerian sites print them, and plain sentences); an AI model, when one is configured, adds what the rules did not find. The result is a
"reported" total: one origin until a second independent origin gives the same figures.
"""
import difflib
import hashlib
import json
import os
import re
import sys
from urllib.parse import urlparse

import ag_collation as COL
import agents as A
import contests as CT
import figbind as FB
import human_queue as HQ
import investigate as IV
import parties as PT
import reported_totals as RT

RULES = "2026-12-25"                                              # change this when the reading rules change: pages with something left over are then read again
PARTIES = PT.ALL
PROMPT = """You read a news page or live blog about a Nigerian election. List every ward, local government or state RESULT it reports. Leave out results of single polling units.
Answer with JSON only: {"reports": [{"level": "ward" or "lga" or "state", "state": "...", "lga": "...", "ward": "...", "figures": {"valid": number, "registered": number, "accredited": number, "rejected": number, "votes_cast": number, "APC": number, ...},
"quote": "the exact words, copied word for word from the page, covering this one area only and naming it"}]}. The Accord party is written A. Use digits only, no commas. Leave out anything you are unsure of. Never invent a figure."""

SCHEMA = """
CREATE TABLE IF NOT EXISTS lf_done(sha256 TEXT PRIMARY KEY, at TEXT, added INTEGER);
CREATE TABLE IF NOT EXISTS lf_state(sha256 TEXT PRIMARY KEY, list_key TEXT, left_over INTEGER, tries INTEGER, at TEXT, note TEXT);
CREATE TABLE IF NOT EXISTS lf_held(id INTEGER PRIMARY KEY AUTOINCREMENT, sha256 TEXT, url TEXT, level TEXT, state TEXT, lga TEXT, ward TEXT, figures TEXT, quote TEXT, reason TEXT, held_at TEXT, UNIQUE(sha256, quote, reason));
"""


def cfg(d):
    return A.config(d).get("livefeed") or {}


def sentences(text):
    return [s.strip() for s in re.split(r"(?<=[.!?])\s+|\n+", text or "") if len(s.strip()) > 15]


def _figures(s, parties=PARTIES):
    """Figures that stand next to one name each. A name given two different numbers makes the sentence unusable (it covers more than one place)."""
    figs = {}
    for name, vals in FB.bind(s).items():
        if len(vals) != 1:
            return {}
        figs[name if name in RT.METRICS else "votes for " + name] = next(iter(vals))
    return figs


def _ward_name(s):
    m = re.search(r"([A-Z][\w'’\-/ ]{1,40}?)\s+(?:Ward|ward)\b", s) or re.search(r"\b(Ward\s+[A-Z0-9]\w*)", s)
    return m.group(1).strip() if m else None


# ------------------------------------------------------------------ results lists, as sites print them
NAME = r"[A-Z][A-Za-z/'’‘.\- ]{1,34}?"
STOP_AT = r"(?=\s+(?:[Rr]egistered|[Aa]ccredited|[Tt]otal|[Vv]alid|[Cc]ollation|PU\b|LGA?\b|A\s*[:–-]|APC\b|AA\b|Accord\b|[A-Z][A-Za-z/' -]{2,25}\s+(?:LOCAL|Local)\s+(?:GOV|Gov)|[\u200b-\u200f]|\d)|\s*[:\n(]|\s*$)"
HEADS = [("ward", re.compile(r"\bRA\s*:\s*(?P<name>[A-Z][A-Za-z/'’‘.\- ]{1,34}?)\s*\(\s*(?P<no>\d{1,3})\s*\)")),
         ("ward", re.compile(r"\bRA\s*:?\s*(?P<no>\d{1,3})\b(?:\s*\((?P<name>[^()]{2,44})\))?")),
         ("ward", re.compile(r"(?P<name>%s)\s*\(\s*(?:Ward|WARD)\s*(?P<no>\d{1,3})\s*\)" % NAME)),
         ("ward", re.compile(r"(?P<name>[A-Z][A-Za-z/'’‘.\- ]{1,34}?(?:\s\d)?)\s*[—–-]\s*(?:RA|Ward|WARD)\s*(?P<no>\d{1,3})\b(?!\s*[—–,-]\s*[A-Z][a-z])")),
         ("ward", re.compile(r"\b(?:Ward|WARD)\s*(?P<no>\d{1,3})\s*[—–,:-]\s*(?P<name>[A-Z][A-Za-z/'’‘.\- ]{1,34}?(?:\s\d)?)%s" % STOP_AT)),
         ("lga", re.compile(r"\b(?:LGA?|Local Government(?: Area)?)\s*:\s*(?P<name>%s)(?=\s+(?:RA\b|Area\b|Ward\b|Location\b)|%s)" % (NAME, STOP_AT[3:-1]))),
         ("lga", re.compile(r"(?P<name>[A-Z][A-Za-z/'’-]+(?:\s[A-Z][A-Za-z/'’-]+){0,3})\s+(?:LGA|(?:LOCAL|Local)\s+(?:GOVERNMENT|Government)(?:\s+(?:AREA|Area))?)\b"))]
UNIT_MARK = re.compile(r"\bPU\s*:?\s*\d|\b[Pp]olling [Uu]nit\s*:?\s*\d|\d{1,2}[/-]\d{1,2}[/-]\d{1,2}[/-]\d{3}")
FILLER = re.compile(r"\b(?:area|local|government|lga?|collation|centre|center|results?|total|final|votes?|declared|by|inec|as|the|for|governorship|presidential|election|state|of|number|party|location|office)\b|[^A-Za-z]", re.I)


def _headers(t):
    hs = []
    for i, (kind, rx) in enumerate(HEADS):
        for m in rx.finditer(t):
            hs.append((m.start(), m.end(), kind, (m.group("name") or "").strip(" .-") if "name" in m.groupdict() else "", int(m.groupdict().get("no") or 0) or None))
    hs.sort(key=lambda h: (h[0], -(h[1] - h[0])))
    out, end = [], -1
    for h in hs:
        if h[0] >= end:
            out.append(h); end = h[1]
    return out


def list_blocks(t, unclear=None):
    """One dict per printed results list: level, ward, ward_no, lga, figures, quote, span. A block runs from its heading to the next heading, or to the first name printed a second time."""
    hs = _headers(t)
    groups = []
    for h in hs:                                                  # headings with no figure between them belong together ("LGA: Ife Central RA: 02 (Ilare II)", "IMESI ILE (Ward 06) OBOKUN LOCAL GOVERNMENT AREA")
        if groups and not re.search(r"\d", re.sub(r"\(\s*\d{1,3}\s*\)", "", t[groups[-1][-1][1]:h[0]])) and h[0] - groups[-1][-1][1] <= 160:
            groups[-1].append(h)
        else:
            groups.append([h])
    out = []
    for i, g in enumerate(groups):
        start, body_at = g[0][0], g[-1][1]
        stop = groups[i + 1][0][0] if i + 1 < len(groups) else len(t)
        stop = min(stop, start + 1400)
        body = t[body_at:stop]
        _, ts = FB.tokens(body)
        seen, cut, last_num, first_num = set(), len(body), None, None
        prev_end = 0
        for k, tok in enumerate(ts):
            if tok[2] == "num":
                if first_num is None:
                    first_num = tok[0]
                if tok[0] - prev_end > 60:
                    cut = prev_end; break
                last_num = tok[1]; prev_end = tok[1]
                continue
            if tok[3] in seen:
                cut = tok[0]; break
            seen.add(tok[3]); prev_end = max(prev_end, tok[1])
        # a repeated name may be printed after its number ("4,326 - Number of registered voters"): drop trailing words that belong to the next list
        quote = t[start:body_at + min(cut, len(body))]
        figs = {}
        for name, vals in FB.bind(t[body_at:body_at + cut]).items():
            if len(vals) == 1:
                figs[name if name in RT.METRICS else "votes for " + name] = next(iter(vals))
        if len([k for k in figs if k.startswith("votes for")]) < 3:
            if len([k for k in figs if k.startswith("votes for")]) == 2:
                _unclear(unclear, quote, "A list with only two parties' figures: it may be part of a result.")
            continue
        _, ends = FB.tokens(quote)
        if ends:
            end = max(x[1] for x in ends)
            suffix = re.match(r"\s*(?:votes?|ballots?)?\s*,?\s*respectively\b", quote[end:], re.I)
            quote = quote[:end + (suffix.end() if suffix else 0)].strip()
        wards = [h for h in g if h[2] == "ward"]
        lgas = [h for h in g if h[2] == "lga"]
        lead = body[:first_num or 0]
        first_name = min([x[0] for x in ts if x[2] != "num"] + [first_num or 0])
        if UNIT_MARK.search(t[start:body_at + (first_num or 0) + 4]):
            _unclear(unclear, quote, "This is one polling unit's result, not a ward total.")
            continue                                              # one polling unit's result, not a ward total
        if wards:
            w = max(wards, key=lambda h: (bool(h[3]), h[0]))
            out.append({"level": "ward", "ward": w[3], "ward_no": w[4], "lga": lgas[0][3] if lgas else "", "state": "", "figures": figs, "quote": quote, "span": (start, start + len(quote))})
        elif lgas and not FILLER.sub("", lead[:first_name]).strip():
            out.append({"level": "lga", "ward": "", "ward_no": None, "lga": lgas[-1][3], "state": "", "figures": figs, "quote": quote, "span": (start, start + len(quote))})
    return out


def _unclear(out, quote, why):
    if out is not None:
        out.append((quote, why))


def prose_candidates(text, unclear=None):
    """A ward sentence with two or more party scores. In speech the ward is often named in one sentence and the scores read in the next, so such a pair is joined (only when the first one has no scores)."""
    out = []
    ss = sentences(text)
    for i, s in enumerate(ss):
        name = _ward_name(s)
        if not name or len(s) > 900 or UNIT_MARK.search(s):
            if (name or UNIT_MARK.search(s)) and len([k for k in _figures(s) if k.startswith("votes for")]) >= 2:
                _unclear(unclear, s, "The sentence is too long to be sure which figures belong to which ward." if len(s) > 900 else "This is one polling unit's result, not a ward total.")
            continue
        figs = _figures(s)
        quote = s
        if not [k for k in figs if k.startswith("votes for")] and i + 1 < len(ss) and not _ward_name(ss[i + 1]) and not FB.bind(s):
            figs, quote = _figures(ss[i + 1]), s + " " + ss[i + 1]
        if len(re.findall(r"\b[Ww]ard\b", quote)) > 1 and len({RT.norm_area(x) for x in re.findall(r"([A-Z][\w'’\-/]*)\s+[Ww]ard\b", quote)}) > 1:
            if [k for k in figs if k.startswith("votes for")]:
                _unclear(unclear, quote, "Two wards are named together, so it is not certain whose figures these are.")
            continue                                              # two wards in one sentence: whose figures they are is not certain
        if len([k for k in figs if k.startswith("votes for")]) >= 2:
            out.append({"level": "ward", "ward": name, "ward_no": None, "state": "", "lga": "", "figures": figs, "quote": quote})
    return out


def rule_candidates(text, parties=PARTIES, unclear=None):
    blocks = list_blocks(text, unclear)
    rest, last = [], 0
    for b in blocks:
        rest.append(text[last:b["span"][0]]); last = b["span"][1]
    rest.append(text[last:])
    return blocks + [c for part in rest for c in prose_candidates(part, unclear)]


def ai_candidates(prov, text, d=None, unclear=None):
    t = IV.metered(d, prov, PROMPT + "\n\nPAGE:\n" + text[:60000], 4000)
    j = IV.parse_json(t)
    if j is None:
        raise ValueError("the AI's answer could not be read")           # not the same as "nothing found": the page is read again
    rows = j.get("reports") or []
    out = []
    for r in rows:
        f = {}
        for k, v in (r.get("figures") or {}).items():
            try:
                v = float(str(v).replace(",", ""))
            except ValueError:
                _unclear(unclear, r.get("quote") or json.dumps(r)[:800], "The figure given for %s is not a number: %s" % (k, v))
                continue
            k = "A" if str(k).strip().upper() in ("A", "ACCORD", "ACCORD PARTY") else k
            f[k if k in ("valid", "registered", "accredited", "rejected", "votes_cast") else "votes for " + str(k).upper()] = int(v)
        out.append({"level": r.get("level") or "ward", "state": r.get("state") or "", "lga": r.get("lga") or "", "ward": r.get("ward") or "", "figures": f, "quote": r.get("quote") or "", "ward_no": None, "ai": True})
    return out


# ------------------------------------------------------------------ which area
def area_index(areas):
    """ward name -> {(state, lga, ward)}, plus the ward number inside its local government (from the unit code NN/NN/WW/NNN) and the local governments."""
    ix = {"ward": {}, "no": {}, "lga": {}, "state": {}}
    for pu, (st, lg, wd, _) in areas.items():
        h = (st, lg, wd)
        ix["ward"].setdefault(RT.norm_area(wd), set()).add(h)
        ix["lga"].setdefault(RT.norm_area(lg), set()).add((st, lg, ""))
        ix["state"].setdefault(RT.norm_area(st), set()).add((st, "", ""))
        parts = pu.split("/")
        if len(parts) == 4 and parts[2].isdigit():
            ix["no"][h] = int(parts[2])
    return ix


def _said_lgas(ix, quote):
    """Local governments the quote names as such ("LG: Ife Central", "Obokun Local Government Area"), limited to names on INEC's list."""
    out = set()
    q = RT.norm_area(quote)
    for name in ix["lga"]:
        if name and re.search(r"\blga? %s\b|\blocal government (?:area )?%s\b|\b%s (?:lga?|local government)\b" % ((re.escape(name),) * 3), q):
            out.add(name)
    return {n for n in out if not any(n != m and n in m for m in out)}


def _one(hits, words):
    """Narrow by the state named in the words, when several states share the name."""
    if len(hits) > 1:
        w = " %s " % RT.norm_area(words)
        hits = {h for h in hits if " %s " % RT.norm_area(h[0]) in w}
    return sorted(hits)[0] if len(hits) == 1 else None


def match(ix, cand, cutoff=0.9, context=""):
    """The area in INEC's list that a candidate names, or None with the reason. `context` is the page title, used only for the state's name."""
    words = "%s %s %s" % (cand["quote"], cand.get("state", ""), context)
    said = _said_lgas(ix, cand["quote"])
    lga_c = RT.norm_area(re.sub(r"\b(lga|local government( area)?|area)\b", "", cand.get("lga") or "", flags=re.I))
    if lga_c in ix["lga"] and not said:
        said = {lga_c}
    if cand.get("level") == "state":
        hit = _one(ix["state"].get(RT.norm_area(re.sub(r"\bstate\b", "", cand.get("state") or "", flags=re.I)), set()), words)
        return (hit, "") if hit and RT.norm_area(hit[0]) in RT.norm_area(cand["quote"] + " " + context) else (None, "no state of that name in INEC's list, or the words do not name it")
    if cand.get("level") == "lga":
        hit = _one(ix["lga"].get(lga_c, set()), words)
        if not hit:
            return None, "no local government of that name in INEC's list, or several states have one"
        return (hit, "") if lga_c in RT.norm_area(cand["quote"]) else (None, "the quoted words do not name the local government")
    no = cand.get("ward_no")
    if cand.get("ai"):                                            # the model's word for the area counts only as far as the quoted words name it, and name nothing else
        core = RT.norm_area(re.sub(r"\bward\b", "", cand["ward"], flags=re.I))
        if not core or core not in RT.norm_area(cand["quote"]):
            return None, "the quoted words do not name the ward"
        if len({(h[3], h[4]) for h in _headers(cand["quote"]) if h[2] == "ward"}) > 1:
            return None, "the quoted words cover more than one ward"
        if lga_c and not re.search(r"\b%s\b" % re.escape(lga_c), RT.norm_area(cand["quote"] + " " + context)):
            said = _said_lgas(ix, cand["quote"])                  # the model's own guess at the local government is not evidence
    full = RT.norm_area(cand["ward"])
    name = RT.norm_area(re.sub(r"\bward\b", "", cand["ward"], flags=re.I))
    hits = ix["ward"].get(full) or ix["ward"].get(name) or set()
    if not hits and name:
        w = name.split()
        for i in range(1, len(w)):                                # words of the line above run into the name in flattened pages: "ilobu olobu a" holds "olobu a"
            tail = " ".join(w[i:])
            if len(tail) >= 4 and tail in ix["ward"]:
                hits = ix["ward"][tail]; break
    if not hits and name:
        close = difflib.get_close_matches(name, list(ix["ward"]), n=2, cutoff=cutoff)
        if len(close) == 1:
            hits = ix["ward"][close[0]]
        elif close:
            return None, "the ward name is close to more than one ward in the list"
    if not hits and no and len(said) == 1 and (not name or cand.get("ward_no_is_enough")):
        hits = {h for h, n in ix["no"].items() if n == no and RT.norm_area(h[1]) in said}
    if not hits:
        return None, "no ward of that name in INEC's polling unit list"
    if said:
        hits = {h for h in hits if RT.norm_area(h[1]) in said}
        if not hits:
            return None, "the local government named with it does not have that ward"
    if len(hits) > 1:
        q = RT.norm_area(cand["quote"])
        narrowed = {h for h in hits if RT.norm_area(h[1]) and re.search(r"\b%s\b" % re.escape(RT.norm_area(h[1])), q)}
        if len(narrowed) != 1:
            narrowed = {h for h in (narrowed or hits) if " %s " % RT.norm_area(h[0]) in " %s " % RT.norm_area(words)}
        if len(narrowed) != 1 and no:
            narrowed = {h for h in (narrowed or hits) if ix["no"].get(h) == no} if said else narrowed
        if len(narrowed) != 1:
            return None, "several wards share this name and the page does not say which local government"
        hits = narrowed
    hit = sorted(hits)[0]
    if no and ix["no"].get(hit) and ix["no"][hit] != no:
        return None, "the page numbers this ward %d but INEC's list numbers it %d" % (no, ix["no"][hit])
    return hit, ""


# ------------------------------------------------------------------ which election
KINDS = [("by-election or rerun", r"\bbye?-?\s?elections?\b|\bre-?run\b|\bsupplementary (?:election|poll)"),
         ("party primary", r"\b(?:direct |indirect |party |presidential |governorship |senatorial |guber )?primar(?:y|ies)\b(?!\s+(?:school|health|sch|care|education))|\bprimary election"),
         ("local council", r"\blocal government (?:council )?(?:elections?|polls?)\b|\bcouncil (?:elections?|polls?)\b|\bchairmanship\b|\bcouncillorship\b"),
         ("presidential", r"\bpresidential\b(?!\s+(?:villa|spokes|aide|committee|panel|candidate|adviser))"),
         ("governorship", r"\bgovernorship\b(?!\s+(?:candidate|aspirant))|\bgubernatorial\b|\bguber\b"),
         ("senate", r"\bsenatorial\b(?!\s+(?:candidate|aspirant))|\bsenate (?:election|seat|poll|result|race)s?\b"),
         ("house", r"\bhouse of rep(?:resentative)?s?\b|\bfederal constituency\b|\breps (?:election|seat|poll|result)s?\b"),
         ("state_assembly", r"\bhouses? of assembly\b|\bstate assembly\b|\bstate constituency\b"),
         ("national assembly", r"\bnational assembly (?:election|poll|seat|result)s?\b|\bnass (?:election|poll|result)s?\b")]
ELECTION_OF = {"presidential": "pres2027", "governorship": "gov2027", "senate": "sen2027", "house": "rep2027", "state_assembly": "sha2027"}


def kinds_in(text):
    return {k for k, rx in KINDS if re.search(rx, text or "", re.I)}


def years_in(text):
    return {int(y) for y in re.findall(r"(?<![\d,./])((?:19|20)\d\d)(?![\d,/]|\.\d)", text or "") if 1979 <= int(y) <= 2035}


def page_facts(ext, data, url):
    """Title and the dates the page itself states (published, last changed), as YYYY-MM-DD or ''."""
    raw = data[:3_000_000].decode("utf-8", "replace") if ext in (".html", ".htm") else ""
    title = ""
    m = re.search(r"(?is)<meta[^>]+property=[\"']og:title[\"'][^>]*content=[\"']([^\"']+)", raw) or re.search(r"(?is)<title[^>]*>(.*?)</title>", raw)
    if m:
        title = " ".join(re.sub(r"&#?\w+;", " ", m.group(1)).split())[:300]
    def first(keys):
        for k in keys:
            m = re.search(r"%s[\"']?\s*(?:content=|:)\s*[\"'](\d{4}-\d\d-\d\d)" % re.escape(k), raw) or re.search(r"content=[\"'](\d{4}-\d\d-\d\d)[^>]{0,40}%s" % re.escape(k), raw)
            if m:
                return m.group(1)
        return ""
    pub = first(["article:published_time", "datePublished", "og:published_time", "pubdate"])
    mod = first(["article:modified_time", "dateModified", "og:updated_time"])
    if not pub:
        m = re.search(r"/(20\d\d)/(\d\d)/(\d\d)(?:/|$)", urlparse(url or "").path)
        pub = "-".join(m.groups()) if m else ""
    return {"title": title, "published": pub, "modified": mod}


def dates_of(d):
    dates = dict((CT.ELECTION[k], v) for k, v in CT.DATES.items())
    dates.update((A.config(d).get("earlywarning") or {}).get("election_dates") or {})
    return dates


def _day(s, add=0):
    from datetime import date, timedelta
    y, m, dd = (int(x) for x in s[:10].split("-"))
    return (date(y, m, dd) + timedelta(days=add)).isoformat()


def which_election(cand, text, facts, first_seen, elections, dates, kind_map=None):
    """(election id, '') or (None, reason). Nothing is assumed: a result whose contest or date is not stated is held."""
    kind_map = dict(ELECTION_OF, **(kind_map or {}))
    quote, title = cand["quote"], facts.get("title", "")
    found, how = kinds_in(quote), "quote"
    if not found:
        found, how = kinds_in(title), "title"
    if not found:
        found, how = kinds_in(text), "page"
    if not found:
        return None, "the page does not say which contest this is"
    if len(found) > 1:
        return None, "the %s names more than one contest (%s)" % (how, ", ".join(sorted(found)))
    kind = found.pop()
    if how != "quote":
        i = text.find(quote[:80])
        near = kinds_in(text[max(0, i - 300):i]) - {kind} if i >= 0 else set()
        if near:
            return None, "the words just before it name another contest (%s)" % ", ".join(sorted(near))
    el = kind_map.get(kind)
    if not el or el not in elections:
        return None, "a %s result; that contest is not set up here" % kind.replace("_", " ")
    day = dates.get(el)
    if not day:
        return None, "no election date is set for %s" % el
    if not re.match(r"\d{4}-\d\d-\d\d", first_seen or ""):
        return None, "the archive does not say when this page was first saved"
    if first_seen[:10] < day:
        return None, "the page was archived before election day (%s), so it is not a result of this election" % day
    pub = facts.get("published") or ""
    if not pub:
        return None, "the page does not say when it was published"
    if pub < _day(day, -2) or max(pub, facts.get("modified") or "") < day:
        return None, "the page was published on %s, before the election of %s" % (pub, day)
    other = {y for y in years_in(quote) | years_in(title) if y != int(day[:4])}
    if other:
        return None, "the words name another year (%s)" % ", ".join(map(str, sorted(other)))
    return el, ""


# ------------------------------------------------------------------ filing
def _hold(db, sha, url, c, reason, n):
    n["held"] += 1
    n["held_reasons"][reason] = n["held_reasons"].get(reason, 0) + 1
    db.execute("INSERT OR IGNORE INTO lf_held(sha256,url,level,state,lga,ward,figures,quote,reason,held_at) VALUES(?,?,?,?,?,?,?,?,?,?)",
               (sha, url, c["level"], c.get("state", ""), c.get("lga", ""), c.get("ward", ""), json.dumps(c["figures"], sort_keys=True), c["quote"][:1500], reason, IV.now()))


def _file(db, d, election, sha, url, c, hit, source_kind, by, n):
    row = db.execute("SELECT 1 FROM rt_reports WHERE election=? AND level=? AND state=? AND lga=? AND ward=? AND source_sha256=? AND url=? AND totals=?",
                     (election, c["level"]) + tuple(hit) + (sha, url, json.dumps(c["figures"], sort_keys=True))).fetchone()
    if row:
        n["already_filed"] += 1
        return
    spec = {"election": election, "level": c["level"], "state": hit[0], "lga": hit[1], "ward": hit[2], "totals": c["figures"], "source_kind": source_kind, "url": url, "source_sha256": sha, "quote": c["quote"]}
    try:
        RT.add_report(db, d, spec, by)
        n["added"] += 1
    except Exception as e:
        n["refused"] += 1
        n["refused_why"].append(str(e)[:160])
        n["to_a_person"] += HQ.send(db, "ward_report", c["quote"] + "  Figures read: " + json.dumps(c["figures"], sort_keys=True), str(e), election=election, place=", ".join(x for x in reversed(hit) if x), sha256=sha, url=url)


def ingest_page(db, d, election, sha, url, text, source_kind="news", prov=None, by="livefeed", decide=None, title=""):
    """Files what one page reports. `election` is given when a person has said which election a recording or sheet is about (listener.py). When it is None, `decide(candidate)` must
    return (election, reason) for each result; a result with no election is held, not filed."""
    db.executescript(SCHEMA)
    n = {"candidates": 0, "added": 0, "already_filed": 0, "unmatched": 0, "refused": 0, "held": 0, "unmatched_names": [], "refused_why": [], "held_reasons": {}, "no_unit_list": False, "ai_failed": False, "to_a_person": 0}
    doubt = []
    cands, filed = rule_candidates(text, unclear=doubt), {}
    if prov:
        try:
            cands += ai_candidates(prov, text, d, doubt)
        except Exception:
            n["ai_failed"] = True                                 # the rules' results are still filed; the page is read again later
    n["candidates"] = len(cands)
    for q, why in doubt:
        n["to_a_person"] += HQ.send(db, "ward_report", q, why, election=election or "", sha256=sha, url=url)
    indexes = {}
    for c in cands:
        el, why = (election, "") if election else decide(c)
        if not el:
            _hold(db, sha, url, c, why, n)
            continue
        if el not in indexes:
            areas = COL.unit_areas(db, el)
            indexes[el] = area_index(areas) if areas else None
        ix = indexes[el]
        if ix is None:
            n["no_unit_list"] = True
            n["unmatched"] += 1
            continue
        hit, why = match(ix, c, context=title)
        if not hit:
            n["unmatched"] += 1
            n["unmatched_names"].append((c["ward"] or c.get("lga") or c.get("state") or ("ward %s" % c.get("ward_no")))[:60])
            n["to_a_person"] += HQ.send(db, "ward_report", c["quote"] + "  Figures read: " + json.dumps(c["figures"], sort_keys=True), why, election=el, place=n["unmatched_names"][-1], sha256=sha, url=url)
            continue
        if el == "gov2027" and not CT.governorship(next((s for s in CT.HOUSE if RT.norm_area(s) == RT.norm_area(hit[0])), "FCT" if "fct" in RT.norm_area(hit[0]) or "capital" in RT.norm_area(hit[0]) else hit[0])):
            _hold(db, sha, url, c, "%s does not elect its governor in this election" % hit[0].title(), n)
            continue
        if c.get("ai") and (el, c["level"]) + tuple(hit) in filed:
            rule = filed[(el, c["level"]) + tuple(hit)]
            off = {k: v for k, v in c["figures"].items() if rule.get(k) != v}
            if off:
                n["to_a_person"] += HQ.send(db, "ward_report", c["quote"], "The AI reader and the fixed rules read this area differently. AI: %s. Rules: %s." % (json.dumps(off, sort_keys=True), json.dumps({k: rule.get(k) for k in off}, sort_keys=True)),
                                            election=el, place=", ".join(x for x in reversed(hit) if x), sha256=sha, url=url)
            continue                                              # the fixed rules already read this area on this page
        _file(db, d, el, sha, url, c, hit, source_kind, by, n)
        filed.setdefault((el, c["level"]) + tuple(hit), c["figures"])
    return n


def list_key(db, elections, dates):
    """Changes when INEC's unit list, the elections set up here or the reading rules change: pages with something left over are then read again."""
    try:
        snaps = [tuple(r) for r in db.execute("SELECT election, snap_id FROM pu_snapshots ORDER BY 1, 2")]
    except Exception:
        snaps = []
    return hashlib.sha256(json.dumps([RULES, snaps, sorted(elections), sorted(dates.items())]).encode()).hexdigest()[:16]


MAX_TRIES = 6


def run(d, env=None, db=None):
    """Takes archived pages of the hosts and sources in settings that have not been read yet, and pages left unfinished (AI failure, no unit list then, a new list since)."""
    c = cfg(d)
    ids = c.get("source_ids") or []
    hosts = {h.lower() for h in (c.get("hosts") or [])}
    if not ids and not hosts:
        return {"livefeed": "no sources configured"}
    env = env if env is not None else os.environ
    own = db is None
    db = db or RT.open_db(d)
    db.executescript(SCHEMA)
    try:
        provs = IV.providers(d, env)
        prov = provs[0] if provs else None
        total = {"pages": 0, "added": 0, "unmatched": 0, "held": 0, "refused": 0, "to_read_again": 0, "held_reasons": {}}
        elections = c.get("elections") or list((A.config(d).get("results") or {}).get("elections") or {})
        dates = dates_of(d)
        known = [dates[e] for e in elections if dates.get(e)]
        key = list_key(db, elections, dates)
        q = "SELECT v.source_id, v.sha256, v.ext, s.url, v.first_seen FROM versions v LEFT JOIN sources s ON s.id=v.source_id"
        rows = db.execute(q + " WHERE v.source_id IN (%s)" % ",".join("?" * len(ids)), ids).fetchall() if ids else []
        if hosts:
            rows += [r for r in db.execute(q).fetchall() if (urlparse(r[3] or "").hostname or "").lower() in hosts]
        state = {r[0]: (r[1], r[2], r[3]) for r in db.execute("SELECT sha256, list_key, left_over, tries FROM lf_state")}
        seen = set()
        for r in sorted(rows, key=lambda r: r[4] or ""):          # oldest first, so a newer copy of a live blog is filed after the older one
            sha = r[1]
            if sha in seen:
                continue
            seen.add(sha)
            st = state.get(sha)
            if st and (not st[1] or (st[0] == key and st[2] >= MAX_TRIES)):
                continue
            if known and (r[4] or "")[:10] < min(known) and re.match(r"\d{4}-", r[4] or ""):
                continue                                          # archived before any election day: cannot report a result, and no AI call is spent on it
            p, ext = IV.object_path(d, sha, r[2], r[0])
            if not p:
                continue
            data = open(p, "rb").read()
            text = IV.doc_text(ext, data, p)
            facts = page_facts(ext, data, r[3])
            worth = len({t[3] for t in FB.tokens(text)[1] if t[2] == "party"}) >= 2 and re.search(r"\b(?:ward|RA|LGA?|local government|collation)\b", text, re.I)
            n = ingest_page(db, d, None, sha, r[3] or "", text, c.get("source_kind", "news"), prov if worth else None, title=facts["title"],
                            decide=lambda cand: which_election(cand, text, facts, r[4], elections, dates, c.get("contest_elections")))
            again = bool(n["ai_failed"] or n["no_unit_list"])
            left = bool(again or n["unmatched"] or n["held"])
            tries = (st[2] if st and st[0] == key else 0) + 1
            if not again and left:
                tries = MAX_TRIES                                 # read properly; only a new list, election or rule makes it worth reading again
            db.execute("INSERT OR REPLACE INTO lf_state VALUES(?,?,?,?,?,?)", (sha, key, 1 if left else 0, tries, IV.now(), "AI failed" if n["ai_failed"] else "no unit list" if n["no_unit_list"] else ""))
            if n["ai_failed"] and tries >= MAX_TRIES:
                HQ.send(db, "page", facts["title"] or r[3] or "A saved page", "The AI reader failed on this page %d times. Only the fixed rules have read it." % tries, key="livefeed:" + sha, sha256=sha, url=r[3] or "")
            if not again:
                db.execute("INSERT OR REPLACE INTO lf_done VALUES(?,?,?)", (sha, IV.now(), n["added"]))
            total["pages"] += 1
            total["to_read_again"] += 1 if again else 0
            for k in ("added", "unmatched", "held", "refused"):
                total[k] += n[k]
            for k, v in n["held_reasons"].items():
                total["held_reasons"][k] = total["held_reasons"].get(k, 0) + v
            db.commit()
        db.commit()
        return total
    finally:
        if own:
            db.close()


if __name__ == "__main__":
    sys.exit(print(json.dumps(run(sys.argv[1]))) or 0)
