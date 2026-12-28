"""Agent `news`: what newsroom monitors and analysts did by hand (CivicLens's 2023 check of ThisDay, Channels TV and others found three slips that way), done by AI.

Input: the news and observer pages the crawler kept (triage decision "keep", hosts in crawl.context_hosts; robots.txt honoured; nothing behind a login).
For each page, two AI models read the text separately and list every state or national result figure the page attributes to INEC or its officers.
A figure is kept only when BOTH models list it identically (office, level, state, party, metric, value) AND the number is printed on the page (with or without
thousands separators). So a figure cannot come from a model's arithmetic or invention.
Comparison: figures are grouped by election, place, party and metric. Where at least `min_outlets` different outlets (default 2) print the same figure and it differs
from the collated figure CivicLens holds from INEC, that is published, naming the outlets and both figures. A single outlet's different figure is listed in the public
table only (public/agents/reported_figures.csv), because one outlet's figure is more often a slip than a second count.
Config: "agents": {"news": {"readers": [provider, provider] (default: ai_reader.readers), "elections": {"presidential": "pres2027", "governorship": "gov2027"}, "min_outlets": 2, "pages_per_round": 20}}
"""
import csv
import io
import json
import os
import re
import urllib.parse

import agents as A
import figbind as FB
import human_queue as HQ
import investigator as inv
import providers as PV
import triage
from evidence_workflow import require

NSCHEMA = """
CREATE TABLE IF NOT EXISTS news_pages(url TEXT, sha256 TEXT, at TEXT, status TEXT, figures INTEGER, models TEXT, error TEXT, PRIMARY KEY(url, sha256));
CREATE TABLE IF NOT EXISTS news_figures(url TEXT, sha256 TEXT, host TEXT, at TEXT, office TEXT, election TEXT, level TEXT, state TEXT, party TEXT, metric TEXT, value INTEGER,
  UNIQUE(url, sha256, office, level, state, party, metric, value));
CREATE TRIGGER IF NOT EXISTS news_pages_no_update BEFORE UPDATE ON news_pages BEGIN SELECT RAISE(ABORT,'news_pages is write-once'); END;
CREATE TRIGGER IF NOT EXISTS news_figures_no_update BEFORE UPDATE ON news_figures BEGIN SELECT RAISE(ABORT,'news_figures is write-once'); END;
"""
METRICS = ("party_votes", "valid", "rejected", "registered", "accredited", "votes_cast")
OFFICES = ("presidential", "governorship", "senate", "house", "assembly")
PROMPT = """You are extracting election result figures from the text of a news or observer web page about Nigeria's elections.
List ONLY figures the page states as results announced by INEC or its returning or collation officers, for a whole state or for the whole country.
For each figure give: office (one of presidential, governorship, senate, house, assembly), level (state or national), state (the state's name; empty for national),
party (the party code exactly as printed, such as APC; empty unless metric is party_votes), metric (one of party_votes, valid, rejected, registered, accredited, votes_cast),
value (the whole number exactly as printed, digits only).
Copy figures; never add, subtract or estimate. Leave out percentages, projections, figures from parties, candidates or observers' own counts, and anything you are unsure of.
Answer with JSON only: {"figures": [{"office": "", "level": "", "state": "", "party": "", "metric": "", "value": 0}]}. If there are none: {"figures": []}.

PAGE TEXT:
"""


def _key(f):
    return (f["office"], f["level"], f["state"], f["party"], f["metric"], f["value"])


def clean(fig):
    """One figure from a model, normalised, or None if it is not a usable figure."""
    try:
        office = str(fig.get("office") or "").strip().lower()
        level = str(fig.get("level") or "").strip().lower()
        state = " ".join(str(fig.get("state") or "").upper().replace("STATE", "").split())
        party = str(fig.get("party") or "").strip().upper()
        metric = str(fig.get("metric") or "").strip().lower()
        v = str(fig.get("value")).replace(",", "").replace(" ", "")
    except AttributeError:
        return None
    if office not in OFFICES or level not in ("state", "national") or metric not in METRICS or not re.fullmatch(r"\d{1,9}", v):
        return None
    if level == "national":
        state = ""
    elif not state:
        return None
    if (metric == "party_votes") != bool(party):
        return None
    if state == "FCT" or state.startswith("FEDERAL CAPITAL"):
        state = "FCT"
    return {"office": office, "level": level, "state": state, "party": party, "metric": metric, "value": int(v)}


def printed(value, text):
    """The number appears on the page as printed, with or without thousands separators."""
    forms = {str(value), "{:,}".format(value), "{:,}".format(value).replace(",", " "), "{:,}".format(value).replace(",", ".")}
    return any(re.search(r"(?<![\d.,])" + re.escape(f) + r"(?![\d]|[.,]\d)", text) for f in forms)


def extract(providers, text, unclear=None):
    """Figures both readers gave and the page prints. The rest go on `unclear` for a person: (figure, reason)."""
    lists, models = [], []
    for p in providers:
        raw, _, _ = p.call(None, None, PROMPT + text[:30000], max_tokens=4000)
        m = re.search(r"\{.*\}", raw, re.S)
        require(m is not None, "no JSON in the model's answer")
        j = json.loads(m.group(0))
        lists.append({_key(c): c for c in (clean(x) for x in (j.get("figures") or []) if isinstance(x, dict)) if c})
        models.append(p.model)
    both = [lists[0][k] for k in lists[0] if k in lists[1]]
    say = lambda f: "%s %s %s %s: %s" % (f["office"], f["state"] or "national", f["party"], f["metric"].replace("_", " "), f["value"])
    doubt = [(say(f), "Only one of the two readers saw this figure.") for a, b in ((lists[0], lists[1]), (lists[1], lists[0])) for k, f in a.items() if k not in b]
    linked = FB.bind(text[:30000], {f["party"] for f in both if f["party"]})
    good = []
    for f in both:
        if not printed(f["value"], text[:30000]):
            doubt.append((say(f), "Both readers gave this figure but the page does not print it."))
        elif f["metric"] == "party_votes" and f["value"] not in linked.get(f["party"], set()):
            doubt.append((say(f), "The page prints this figure, but not clearly beside this party."))
        else:
            good.append(f)
    if unclear is not None:
        unclear.extend(doubt)
    return good, models


def _object(d, sha):
    od = os.path.join(d, "archive", "objects")
    for ext in (".html", ".htm", ".pdf", ".txt", ".json", ".csv"):
        p = os.path.join(od, sha + ext)
        if os.path.exists(p):
            return p, ext
    return None, None


def _providers(d, env):
    cfg = A.acfg(d, "news").get("readers") or (A.config(d).get("ai_reader") or {}).get("readers") or []
    ps = [PV.Provider(c, env) for c in cfg[:2]]
    require(len(ps) == 2 and ps[0].model != ps[1].model, "news needs two different AI models (agents.news.readers or ai_reader.readers)")
    return ps


def inec_figure(db, election, level, state, party, metric):
    try:
        r = db.execute("SELECT * FROM agg_totals a WHERE election=? AND level=? AND (?='' OR UPPER(TRIM(state))=?) ORDER BY version DESC LIMIT 1",
                       (election, level, state, state)).fetchone()
    except Exception:
        return None, None
    if not r:
        return None, None
    if metric == "party_votes":
        v = {k.upper(): x for k, x in json.loads(r["parties"] or "{}").items()}.get(party)
    else:
        v = r[metric]
    return v, r["version"]


def news(d, db, env):
    db.executescript(NSCHEMA)
    c = A.acfg(d, "news")
    elections = c.get("elections") or {"presidential": "pres2027", "governorship": "gov2027"}
    try:
        kept = db.execute("SELECT url, sha256 FROM triage WHERE decision='keep' ORDER BY decided_at").fetchall()
    except Exception:
        kept = []
    todo = [r for r in kept if not db.execute("SELECT 1 FROM news_pages WHERE url=? AND sha256=?", (r[0], r[1])).fetchone()][: int(c.get("pages_per_round", 20))]
    n = {"pages_read": 0, "figures_kept": 0, "differences_published": 0}
    ps = _providers(d, env) if todo else None
    for url, sha in todo:
        p, ext = _object(d, sha)
        if not p:
            db.execute("INSERT INTO news_pages VALUES(?,?,?,?,?,?,?)", (url, sha, inv.now(), "missing", 0, None, "page copy not found"))
            HQ.send(db, "page", "A news page", "The saved copy was not found.", key="news:" + str(sha), sha256=sha, url=url); continue
        text = triage.page_text(ext, open(p, "rb").read(), p, limit=60000)
        unclear = []
        try:
            figs, models = extract(ps, text, unclear)
        except Exception as e:
            db.execute("INSERT INTO news_pages VALUES(?,?,?,?,?,?,?)", (url, sha, inv.now(), "failed", 0, None, str(e)[:300]))
            HQ.send(db, "page", "A news page", "The AI reader could not read it: %s" % str(e)[:200], key="news:" + str(sha), sha256=sha, url=url); continue
        for what, why in unclear:
            HQ.send(db, "news", what, why, sha256=sha, url=url)
        host = urllib.parse.urlparse(url).hostname or ""
        for f in figs:
            db.execute("INSERT OR IGNORE INTO news_figures VALUES(?,?,?,?,?,?,?,?,?,?,?)",
                       (url, sha, host, inv.now(), f["office"], elections.get(f["office"], f["office"]), f["level"], f["state"], f["party"], f["metric"], f["value"]))
        db.execute("INSERT INTO news_pages VALUES(?,?,?,?,?,?,?)", (url, sha, inv.now(), "read", len(figs), json.dumps(models), None))
        n["pages_read"] += 1; n["figures_kept"] += len(figs)
    groups = {}
    # Revalidate older immutable entries against the archived page once per hash.
    last_sha, linked = None, {}
    for r in db.execute("SELECT * FROM news_figures ORDER BY sha256"):
        if r["metric"] == "party_votes":
            if last_sha != r["sha256"]:
                last_sha, linked = r["sha256"], {}
                p, ext = _object(d,last_sha)
                if p:
                    try:
                        with open(p,"rb") as src:
                            page = triage.page_text(ext,src.read(),p,limit=60000)
                        parties = {x[0] for x in db.execute("SELECT DISTINCT party FROM news_figures WHERE sha256=?",(last_sha,))}
                        linked = FB.bind(page[:30000],parties)
                    except (OSError,ValueError):
                        continue
            if r["value"] not in linked.get(r["party"],set()):
                continue
        groups.setdefault((r["election"], r["level"], r["state"], r["party"], r["metric"]), {}).setdefault(r["value"], {}).setdefault(r["host"], r["url"])
    need = int(c.get("min_outlets", 2))
    rows = []
    for (el, level, st, party, metric), vals in sorted(groups.items()):
        w, ver = inec_figure(db, el, level, st, party, metric)
        for v, hosts in sorted(vals.items()):
            rows.append([el, level, st, party, metric, v, len(hosts), " ".join(sorted(hosts)), "" if w is None else w, "" if w is None else v - w])
            if w is None or v == w or len(hosts) < need:
                continue
            what = ("votes for " + party) if metric == "party_votes" else metric.replace("_", " ")
            key = "news:%s:%s:%s:%s:%s:%d:%d:%d" % (el, level, st, party, metric, v, w, ver)
            text = ("Reported figures: %d outlets (%s) print %s for %s, %s (%s). The collated figure CivicLens holds from INEC is %s (version %d); difference %+d. "
                    "Each outlet's figure was extracted by two AI models that agreed, and appears as printed on the outlet's page. A difference can be a reporting slip or an earlier "
                    "figure that was later corrected; %s." % (len(hosts), ", ".join(sorted(hosts)), A.fmt(v), what, st.title() if st else "Nigeria", el, A.fmt(w), ver, v - w, A.NOT_CAUSE))
            n["differences_published"] += A.publish(db, d, "news", key, "reported_figure_differs", text)
    out = io.StringIO()
    wr = csv.writer(out)
    wr.writerow(["election", "level", "state", "party", "metric", "reported_value", "outlets", "hosts", "inec_collated_value", "difference"])
    wr.writerows(rows)
    A.write_public(d, "reported_figures.csv", out.getvalue())
    return n
