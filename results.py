#!/usr/bin/env python3
"""CivicLens results numbers 0.1: polling unit totals exactly as INEC has published them. Numbers only. No call.

    python results.py import DIR FILE.csv --election presidential-2027
    python results.py import DIR FILE.csv --election presidential-2027 --snapshot   # FILE lists every unit INEC now publishes
    python results.py archive-forms DIR --election presidential-2027 --limit 500    # keep a fingerprinted copy of each form
    python results.py template                      # prints the column layout

FILE is a CSV (or JSON list) of polling unit totals. Every row must carry the link to the result form INEC published for
that unit, on a host listed in DIR/sources.json under results.form_hosts. A row with no such link is refused, so no number
can enter before INEC has published it, and every number can be traced to its form. Only totals per polling unit and per
party code are stored: no names of voters, officials or candidates.

What it does with the numbers: keeps every version of every unit (an update never overwrites), checks each form's own
arithmetic, writes one CSV per state with a fingerprint (SHA-256) recorded in the public history, and lets the site show
totals with coverage. It never ranks parties, never says who is ahead and never projects a result.

Input columns (CSV): state, lga, ward, pu_code, pu_name, registered, accredited, valid, rejected, votes_cast (optional),
votes_<PARTY> for each party (for example votes_APC), form_url, form_sha256 (optional), published_at (optional).
"""
import argparse
import csv
import hashlib
import io
import time
import json
import os
import re
import sys
import urllib.parse
from collections import Counter

import investigator as inv
import privacy

RSCHEMA = """
CREATE TABLE IF NOT EXISTS pu_units(election TEXT, pu_code TEXT, state TEXT, lga TEXT, ward TEXT, name TEXT, PRIMARY KEY(election, pu_code));
CREATE TABLE IF NOT EXISTS pu_results(election TEXT, pu_code TEXT, version INTEGER, seen_at TEXT, published_at TEXT, registered INTEGER,
  accredited INTEGER, valid INTEGER, rejected INTEGER, votes_cast INTEGER, parties TEXT, form_url TEXT, form_sha256 TEXT, source TEXT,
  checks TEXT, status TEXT, PRIMARY KEY(election, pu_code, version));
CREATE TABLE IF NOT EXISTS pu_events(election TEXT, pu_code TEXT, seen_at TEXT, kind TEXT);
CREATE TABLE IF NOT EXISTS agg_totals(election TEXT, level TEXT, state TEXT, lga TEXT, ward TEXT, version INTEGER, seen_at TEXT, registered INTEGER,
  accredited INTEGER, valid INTEGER, rejected INTEGER, votes_cast INTEGER, parties TEXT, form_url TEXT, published_at TEXT,
  PRIMARY KEY(election, level, state, lga, ward, version));
"""
MAXN = 10 ** 9
NUMERIC = ("registered", "accredited", "valid", "rejected", "votes_cast")
CHECK_TEXT = {"ok": "Adds up", "differs": "Does not add up as printed", "n/a": "Not checkable"}


def open_results_db(d):
    db = inv.open_db(d)
    db.executescript(RSCHEMA)
    return db


# ------------------------------------------------------------------ parsing
def to_int(v, field):
    if v is None:
        return None
    if isinstance(v, bool):
        raise ValueError("%s is not a whole number" % field)
    if isinstance(v, int):
        n = v
    else:
        s = str(v).strip().replace(",", "").replace(" ", "")
        if s == "" or s.lower() in ("na", "n/a", "null", "none"):
            return None
        if not re.fullmatch(r"\d+", s):
            raise ValueError("%s is not a whole number: %r" % (field, str(v)[:20]))
        n = int(s)
    if n < 0 or n >= MAXN:
        raise ValueError("%s is out of range" % field)
    return n


def clean(s, maxlen=120):
    s = re.sub(r"[\x00-\x1f\x7f]", " ", str(s or ""))
    return privacy.redact(" ".join(s.split()))[:maxlen]


def host_ok(url, hosts):
    try:
        u = urllib.parse.urlparse(url)
    except ValueError:
        return False
    h = (u.hostname or "").lower()
    return u.scheme in ("https", "http") and any(h == x or h.endswith("." + x) for x in hosts)


def parse_row(raw, hosts):
    """Returns a clean row or raises ValueError with the reason. Aggregates only."""
    g = lambda k: raw.get(k)
    row = {k: clean(g(k)) for k in ("state", "lga", "ward")}
    row["pu_name"] = clean(g("pu_name"))
    for k in ("state", "lga", "ward"):
        if not row[k]:
            raise ValueError("missing %s" % k)
    code = str(g("pu_code") or "").strip()
    if not re.fullmatch(r"[A-Za-z0-9/_.\-]{1,40}", code):
        raise ValueError("pu_code missing or has characters not allowed")
    row["pu_code"] = code
    for k in NUMERIC:
        row[k] = to_int(g(k), k)
    parties = {}
    src = raw.get("parties")
    if isinstance(src, dict):
        items = src.items()
    else:
        items = [(k[6:], v) for k, v in raw.items() if isinstance(k, str) and k.startswith("votes_") and k != "votes_cast"]
    for name, v in items:
        name = str(name).strip().upper()
        if not re.fullmatch(r"[A-Z0-9_]{1,12}", name):
            raise ValueError("party code not allowed: %r" % name[:16])
        n = to_int(v, "votes_" + name)
        if n is not None:
            parties[name] = n
    row["parties"] = parties
    url = str(g("form_url") or "").strip()
    if not url:
        raise ValueError("no link to the form INEC published (numbers are accepted only from published forms)")
    if not host_ok(url, hosts):
        raise ValueError("the form link is not on a host listed in results.form_hosts")
    row["form_url"] = url[:500]
    h = str(g("form_sha256") or "").strip().lower()
    row["form_sha256"] = h if re.fullmatch(r"[0-9a-f]{64}", h) else None
    pa = str(g("published_at") or "").strip()
    row["published_at"] = pa[:40] if re.match(r"\d{4}-\d{2}-\d{2}", pa) else None
    if all(row[k] is None for k in ("accredited", "valid", "rejected")) and not parties:
        raise ValueError("no numbers on this row")
    return row


def load_rows(path, hosts):
    """Returns (rows, rejects). A bad row is reported with its reason and never stops the import."""
    with open(path, "rb") as fh:
        data = fh.read()
    text = data.decode("utf-8-sig", "replace")
    if path.lower().endswith(".json"):
        j = json.loads(text)
        raws = j.get("rows", []) if isinstance(j, dict) else j
    else:
        rd = csv.DictReader(io.StringIO(text))
        raws = [{(k or "").strip().lower().replace(" ", "_"): v for k, v in r.items()} for r in rd]
    rows, rejects, seen = [], [], set()
    for i, raw in enumerate(raws, 1):
        try:
            if not isinstance(raw, dict):
                raise ValueError("row is not an object")
            r = parse_row(raw, hosts)
            if r["pu_code"] in seen:
                raise ValueError("pu_code appears twice in this file")
            seen.add(r["pu_code"])
            rows.append(r)
        except ValueError as e:
            rejects.append({"row": i, "reason": str(e)})
    return rows, rejects


# ------------------------------------------------------------------ arithmetic of one form
def check_unit(r):
    """Deterministic checks of the form's own figures. Returns (checks, status). Status is a description, not a verdict."""
    out = []
    p = r.get("parties") or {}
    if p and r.get("valid") is not None:
        s = sum(p.values())
        out.append({"id": "parties", "label": "Party votes add up to valid votes", "status": "ok" if s == r["valid"] else "differs",
                    "detail": "party votes %d, valid votes %d, difference %d" % (s, r["valid"], s - r["valid"])})
    else:
        out.append({"id": "parties", "label": "Party votes add up to valid votes", "status": "n/a", "detail": "needs party votes and valid votes"})
    if r.get("valid") is not None and r.get("rejected") is not None and r.get("votes_cast") is not None:
        s = r["valid"] + r["rejected"]
        out.append({"id": "cast", "label": "Valid plus rejected equals votes cast", "status": "ok" if s == r["votes_cast"] else "differs",
                    "detail": "valid plus rejected %d, votes cast %d, difference %d" % (s, r["votes_cast"], s - r["votes_cast"])})
    else:
        out.append({"id": "cast", "label": "Valid plus rejected equals votes cast", "status": "n/a", "detail": "needs valid, rejected and votes cast"})
    cast = r.get("votes_cast")
    if cast is None and r.get("valid") is not None and r.get("rejected") is not None:
        cast = r["valid"] + r["rejected"]
    if cast is not None and r.get("accredited") is not None:
        out.append({"id": "accr", "label": "Votes cast do not exceed accredited voters", "status": "ok" if cast <= r["accredited"] else "differs",
                    "detail": "votes cast %d, accredited %d, difference %d" % (cast, r["accredited"], cast - r["accredited"])})
    else:
        out.append({"id": "accr", "label": "Votes cast do not exceed accredited voters", "status": "n/a", "detail": "needs votes cast and accredited"})
    if r.get("accredited") is not None and r.get("registered") is not None:
        out.append({"id": "reg", "label": "Accredited voters do not exceed registered voters", "status": "ok" if r["accredited"] <= r["registered"] else "differs",
                    "detail": "accredited %d, registered %d, difference %d" % (r["accredited"], r["registered"], r["accredited"] - r["registered"])})
    else:
        out.append({"id": "reg", "label": "Accredited voters do not exceed registered voters", "status": "n/a", "detail": "needs accredited and registered"})
    kinds = [c["status"] for c in out]
    status = "differs" if "differs" in kinds else ("ok" if "ok" in kinds else "n/a")
    return out, status


# ------------------------------------------------------------------ files
def slug(s):
    return re.sub(r"[^a-z0-9]+", "-", str(s).lower()).strip("-")[:60] or "x"


def csv_cell(x):
    s = "" if x is None else str(x)
    return "'" + s if s[:1] in ("=", "+", "-", "@") and not s.lstrip("-").isdigit() else s


FIXED_COLS = ["election", "state", "lga", "ward", "pu_code", "pu_name", "version", "is_latest", "listing", "published_at", "seen_at", "registered",
              "accredited", "valid", "rejected", "votes_cast"]


def state_csv(db, election, state):
    rows = db.execute("SELECT r.*, u.state, u.lga, u.ward, u.name AS pu_name FROM pu_results r JOIN pu_units u ON u.election=r.election AND u.pu_code=r.pu_code "
                      "WHERE r.election=? AND u.state=? ORDER BY u.lga, u.ward, r.pu_code, r.version", (election, state)).fetchall()
    latest = {}
    for r in rows:
        latest[r["pu_code"]] = max(latest.get(r["pu_code"], 0), r["version"])
    gone = {c for c in latest if last_event(db, election, c) == "withdrawn"}
    parties = sorted({p for r in rows for p in json.loads(r["parties"])})
    buf = io.StringIO()
    w = csv.writer(buf, lineterminator="\n")
    w.writerow(FIXED_COLS + ["votes_" + p for p in parties] + ["form_url", "form_sha256", "checks_status"])
    for r in rows:
        pv = json.loads(r["parties"])
        d = dict(r)
        d["is_latest"] = 1 if r["version"] == latest[r["pu_code"]] else 0
        d["listing"] = "no longer listed by INEC" if r["pu_code"] in gone else "listed"
        w.writerow([csv_cell(d.get(c)) for c in FIXED_COLS] + [pv.get(p, "") for p in parties] + [csv_cell(r["form_url"]), r["form_sha256"] or "", r["status"]])
    return buf.getvalue().encode("utf-8"), len(rows)


def last_event(db, election, code):
    r = db.execute("SELECT kind FROM pu_events WHERE election=? AND pu_code=? ORDER BY rowid DESC LIMIT 1", (election, code)).fetchone()
    return r[0] if r else None


def write_dataset(db, d, election, state):
    data, n = state_csv(db, election, state)
    h = hashlib.sha256(data).hexdigest()
    rel = "results/%s_%s.csv" % (slug(election), slug(state))
    os.makedirs(os.path.join(d, "public", "results"), exist_ok=True)
    with open(os.path.join(d, "public", rel), "wb") as fh:
        fh.write(data)
    db.execute("INSERT OR REPLACE INTO datasets(name,path,sha256,rows,updated,note) VALUES(?,?,?,?,?,?)",
               ("results:%s:%s" % (election, state), rel, h, n, inv.now(),
                "Every published version of every polling unit form in %s, with an is_latest flag." % state))
    return h


# ------------------------------------------------------------------ import
def same(a, b):
    return all(a[k] == b[k] for k in NUMERIC + ("parties", "form_url", "form_sha256"))


def import_results(d, path, election, source="inec", publish=True, snapshot=False):
    conf = inv.load_config(d)
    hosts = [h.lower() for h in (conf.get("results") or {}).get("form_hosts", [])]
    if not hosts:
        raise SystemExit("Set results.form_hosts in sources.json (the INEC hosts that publish result forms). Numbers are accepted only from forms published there.")
    election = clean(election, 60)
    rows, rejects = load_rows(path, hosts)
    db = open_results_db(d)
    new = changed = unchanged = flagged = withdrawn = restored = 0
    touched, change_events = set(), []
    try:
        for r in rows:
            checks, status = check_unit(r)
            cur = db.execute("SELECT * FROM pu_results WHERE election=? AND pu_code=? ORDER BY version DESC LIMIT 1", (election, r["pu_code"])).fetchone()
            prev = None
            if cur and last_event(db, election, r["pu_code"]) == "withdrawn":
                db.execute("INSERT INTO pu_events(election,pu_code,seen_at,kind) VALUES(?,?,?,?)", (election, r["pu_code"], inv.now(), "restored"))
                touched.add(r["state"])
                restored += 1
                change_events.append("%s %s: the form is listed by INEC again." % (r["state"], r["pu_code"]))
            if cur:
                prev = dict(cur)
                prev["parties"] = json.loads(cur["parties"])
                if same(prev, r):
                    unchanged += 1
                    continue
            db.execute("INSERT OR REPLACE INTO pu_units(election,pu_code,state,lga,ward,name) VALUES(?,?,?,?,?,?)",
                       (election, r["pu_code"], r["state"], r["lga"], r["ward"], r["pu_name"]))
            v = (cur["version"] + 1) if cur else 1
            db.execute("INSERT INTO pu_results(election,pu_code,version,seen_at,published_at,registered,accredited,valid,rejected,votes_cast,parties,form_url,"
                       "form_sha256,source,checks,status) VALUES(?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?)",
                       (election, r["pu_code"], v, inv.now(), r["published_at"], r["registered"], r["accredited"], r["valid"], r["rejected"], r["votes_cast"],
                        json.dumps(r["parties"], sort_keys=True), r["form_url"], r["form_sha256"], source, json.dumps(checks), status))
            touched.add(r["state"])
            if status == "differs":
                flagged += 1
            if cur:
                changed += 1
                change_events.append("%s %s: figures on the published form changed (version %d to %d)." % (r["state"], r["pu_code"], cur["version"], v))
            else:
                new += 1
        if snapshot:
            present = {r["pu_code"] for r in rows}
            for u in db.execute("SELECT pu_code, state FROM pu_units WHERE election=?", (election,)).fetchall():
                if u["pu_code"] not in present and last_event(db, election, u["pu_code"]) != "withdrawn":
                    db.execute("INSERT INTO pu_events(election,pu_code,seen_at,kind) VALUES(?,?,?,?)", (election, u["pu_code"], inv.now(), "withdrawn"))
                    touched.add(u["state"])
                    withdrawn += 1
                    change_events.append("%s %s: the form is no longer listed by INEC." % (u["state"], u["pu_code"]))
        for t in change_events[:50]:
            inv.event(db, "result_changed", t, author="system")
        if len(change_events) > 50:
            inv.event(db, "result_changed", "%d more units changed in this update. See the data files." % (len(change_events) - 50), author="system")
        if new or changed or withdrawn or restored:
            inv.event(db, "results_updated", "Results update for %s: %d new units, %d changed units, %d no longer listed, %d listed again, %d new forms whose figures do not add up as printed. "
                      "Source: forms published by INEC." % (election, new, changed, withdrawn, restored, flagged), author="system")
        for st in sorted(touched):
            write_dataset(db, d, election, st)
        db.commit()
        if publish and (new or changed or withdrawn or restored):
            inv.publish(db, d, "election", conf.get("publisher", "operator"))
    finally:
        db.close()
    _refresh_log(d, publish and (new or changed or withdrawn or restored))
    return {"new": new, "changed": changed, "unchanged": unchanged, "withdrawn": withdrawn, "restored": restored, "rejected": len(rejects), "reasons": Counter(x["reason"] for x in rejects).most_common(5),
            "states_touched": sorted(touched)}


def _refresh_log(d, publish):
    """Run the discrepancy rules again after new figures arrive. A failure here never stops an import."""
    try:
        import disc
        disc.refresh(d, publish=bool(publish))
    except Exception:
        pass


# ------------------------------------------------------------------ reading back for the site
LEVELS = ("ward", "lga", "state", "national")


def load_totals(path, hosts):
    """Totals that INEC itself publishes for a ward, LGA, state or the nation. Same rules as unit rows: form link on an INEC host, whole numbers, no individuals."""
    with open(path, "rb") as fh:
        text = fh.read().decode("utf-8-sig", "replace")
    if path.lower().endswith(".json"):
        j = json.loads(text)
        raws = j.get("rows", []) if isinstance(j, dict) else j
    else:
        raws = [{(k or "").strip().lower().replace(" ", "_"): v for k, v in x.items()} for x in csv.DictReader(io.StringIO(text))]
    rows, rejects = [], []
    for i, raw in enumerate(raws, 1):
        try:
            if not isinstance(raw, dict):
                raise ValueError("row is not an object")
            level = str(raw.get("level") or "").strip().lower()
            if level not in LEVELS:
                raise ValueError("level must be one of ward, lga, state, national")
            fill = dict(raw)
            for k in ("state", "lga", "ward"):
                if not str(fill.get(k) or "").strip():
                    fill[k] = "-"
            fill["pu_code"] = "total"
            row = parse_row(fill, hosts)
            row["level"] = level
            need = {"ward": ("state", "lga", "ward"), "lga": ("state", "lga"), "state": ("state",), "national": ()}[level]
            for k in ("state", "lga", "ward"):
                row[k] = row[k] if (k in need and row[k] != "-") else ""
                if k in need and not row[k]:
                    raise ValueError("a %s total needs %s" % (level, k))
            rows.append(row)
        except ValueError as e:
            rejects.append({"row": i, "reason": str(e)})
    return rows, rejects


def _tkey(t):
    return (t["level"], t["state"], t["lga"], t["ward"])


def import_totals(d, path, election, publish=True):
    conf = inv.load_config(d)
    hosts = [h.lower() for h in (conf.get("results") or {}).get("form_hosts", [])]
    if not hosts:
        raise SystemExit("Set results.form_hosts in sources.json first.")
    election = clean(election, 60)
    rows, rejects = load_totals(path, hosts)
    db = open_results_db(d)
    new = changed = 0
    try:
        for t in rows:
            cur = db.execute("SELECT * FROM agg_totals WHERE election=? AND level=? AND state=? AND lga=? AND ward=? ORDER BY version DESC LIMIT 1",
                             (election,) + _tkey(t)).fetchone()
            same = cur and all(cur[k] == t[k] for k in NUMERIC) and json.loads(cur["parties"]) == t["parties"] and cur["form_url"] == t["form_url"]
            if same:
                continue
            v = (cur["version"] + 1) if cur else 1
            db.execute("INSERT INTO agg_totals VALUES(?,?,?,?,?,?,?,?,?,?,?,?,?,?,?)", (election,) + _tkey(t) + (v, inv.now(), t["registered"], t["accredited"], t["valid"],
                       t["rejected"], t["votes_cast"], json.dumps(t["parties"], sort_keys=True), t["form_url"], t["published_at"]))
            if cur:
                changed += 1
                inv.event(db, "result_changed", "%s total for %s changed after first publication (version %d to %d)." % (
                    t["level"], " / ".join(x for x in _tkey(t)[1:] if x) or "the nation", cur["version"], v), author="system")
            else:
                new += 1
        if new or changed:
            _write_totals_csv(db, d, election)
            inv.event(db, "results_updated", "Totals published by INEC for %s: %d new, %d changed." % (election, new, changed), author="system")
        db.commit()
        if publish and (new or changed):
            inv.publish(db, d, "election", conf.get("publisher", "operator"))
            db.commit()
    finally:
        db.close()
    _refresh_log(d, publish and (new or changed))
    return {"new": new, "changed": changed, "rejected": len(rejects), "reasons": rejects[:20]}


def _write_totals_csv(db, d, election):
    rows = db.execute("SELECT * FROM agg_totals WHERE election=? ORDER BY level, state, lga, ward, version", (election,)).fetchall()
    parties = sorted({p for x in rows for p in json.loads(x["parties"])})
    buf = io.StringIO()
    w = csv.writer(buf, lineterminator="\n")
    w.writerow(["election", "level", "state", "lga", "ward", "version", "seen_at", "registered", "accredited", "valid", "rejected", "votes_cast"] + ["votes_" + p for p in parties] + ["form_url"])
    for x in rows:
        pv = json.loads(x["parties"])
        w.writerow([csv_cell(x[k]) for k in ("election", "level", "state", "lga", "ward", "version", "seen_at", "registered", "accredited", "valid", "rejected", "votes_cast")]
                   + [pv.get(p, "") for p in parties] + [csv_cell(x["form_url"])])
    data = buf.getvalue().encode("utf-8")
    name = re.sub(r"[^A-Za-z0-9_.-]+", "-", election)[:60] + "-totals.csv"
    os.makedirs(os.path.join(d, "public", "results"), exist_ok=True)
    with open(os.path.join(d, "public", "results", name), "wb") as fh:
        fh.write(data)
    db.execute("INSERT OR REPLACE INTO datasets(name,path,sha256,rows,updated,note) VALUES(?,?,?,?,?,?)",
               ("totals:" + election, "results/" + name, hashlib.sha256(data).hexdigest(), len(rows), inv.now(), "Totals as published by INEC, every version."))


def read_totals(d):
    p = os.path.join(d, "ledger.sqlite")
    if not os.path.exists(p):
        return {}
    db = open_results_db(d)
    try:
        out = {}
        for x in db.execute("SELECT * FROM agg_totals ORDER BY election, level, state, lga, ward, version").fetchall():
            y = dict(x)
            y["parties"] = json.loads(x["parties"])
            out.setdefault(x["election"], {})[(x["level"], x["state"], x["lga"], x["ward"])] = y
        return {k: list(v.values()) for k, v in out.items()}
    finally:
        db.close()


def compare_totals(units, totals):
    """Sum of the published polling units in an area against the total INEC publishes for it. Same rule for every area.
    A difference is shown as a difference. If units are missing from the area, a total larger than the sum is expected, so the number of units is always shown."""
    live = [u for u in units if not u.get("withdrawn")]
    low = lambda s: (s or "").strip().lower()
    out = []
    for t in totals:
        sel = [u for u in live if (t["level"] == "national") or
               (low(u["state"]) == low(t["state"]) and (t["level"] == "state" or (low(u["lga"]) == low(t["lga"]) and (t["level"] == "lga" or low(u["ward"]) == low(t["ward"])))))]
        diffs, skipped = [], []
        if sel:
            for k in NUMERIC:
                if t[k] is None:
                    continue
                if any(u[k] is None for u in sel):
                    skipped.append(k)
                    continue
                s = sum(u[k] for u in sel)
                diffs.append({"metric": k.replace("_", " "), "units": s, "published": t[k], "difference": s - t[k]})
            for p in sorted(t["parties"]):
                s = sum(u["parties"].get(p, 0) for u in sel)
                diffs.append({"metric": p, "units": s, "published": t["parties"][p], "difference": s - t["parties"][p]})
        out.append({"total": t, "n_units": len(sel), "diffs": diffs, "skipped": skipped,
                    "status": "no units" if not sel else ("matches" if all(x["difference"] == 0 for x in diffs) else "differs")})
    return out


TURNOUT_BINS = [(0, 10), (10, 20), (20, 30), (30, 40), (40, 50), (50, 60), (60, 70), (70, 80), (80, 90), (90, 100)]


def distributions(units):
    """Descriptive only. Turnout = votes cast as a share of registered voters, per unit, in bands of 10 points, plus units above 100. No party figures are used."""
    live = [u for u in units if not u.get("withdrawn") and u.get("registered")]
    def band(pct):
        if pct > 100:
            return len(TURNOUT_BINS) + 1
        for i, (a, b) in enumerate(TURNOUT_BINS):
            if pct <= b and (pct > a or i == 0):
                return i
        return len(TURNOUT_BINS)
    by = {}
    for u in live:
        cast = u["votes_cast"] if u.get("votes_cast") is not None else (u["valid"] + u["rejected"] if u.get("valid") is not None and u.get("rejected") is not None else None)
        if cast is None:
            continue
        pct = 100.0 * cast / u["registered"]
        for key in ("__all__", u["state"]):
            by.setdefault(key, [0] * (len(TURNOUT_BINS) + 2))[band(pct)] += 1
    return by


MIN_VALID_FOR_FIGURE_MATCH = 20


def repetitions(units):
    """Neutral repetition checks over the latest figures, the same rules for every unit.
    files: the same form file fingerprint on two or more different polling units.
    figures: the same complete set of figures (registered, accredited, valid, rejected, votes cast and every party count) on two or more different
    polling units, where valid votes are at least MIN_VALID_FOR_FIGURE_MATCH so that tiny units do not match by chance.
    Units no longer listed are left out. A repetition says the files or figures are identical. It does not say why."""
    live = [u for u in units if not u.get("withdrawn")]
    files, figs = {}, {}
    for u in live:
        if u.get("form_sha256"):
            files.setdefault(u["form_sha256"], []).append(u)
        if (u.get("valid") or 0) >= MIN_VALID_FOR_FIGURE_MATCH:
            key = (u["registered"], u["accredited"], u["valid"], u["rejected"], u["votes_cast"], tuple(sorted(u["parties"].items())))
            figs.setdefault(key, []).append(u)
    f = [sorted(v, key=lambda x: x["pu_code"]) for v in files.values() if len({x["pu_code"] for x in v}) > 1]
    g = [sorted(v, key=lambda x: x["pu_code"]) for v in figs.values() if len({x["pu_code"] for x in v}) > 1]
    return {"files": sorted(f, key=lambda v: v[0]["pu_code"]), "figures": sorted(g, key=lambda v: v[0]["pu_code"])}


def read_all(d):
    """{election: {"units": [latest rows], "history": {pu_code: [versions oldest first]}}} ."""
    p = os.path.join(d, "ledger.sqlite")
    if not os.path.exists(p):
        return {}
    db = open_results_db(d)
    try:
        out = {}
        rows = db.execute("SELECT r.*, u.state, u.lga, u.ward, u.name AS pu_name FROM pu_results r JOIN pu_units u ON u.election=r.election AND u.pu_code=r.pu_code "
                          "ORDER BY r.election, r.pu_code, r.version").fetchall()
        for r in rows:
            e = out.setdefault(r["election"], {"units": {}, "history": {}})
            x = dict(r)
            x["parties"] = json.loads(r["parties"])
            x["checks"] = json.loads(r["checks"])
            e["history"].setdefault(r["pu_code"], []).append(x)
            e["units"][r["pu_code"]] = x
        evs = {}
        for ev in db.execute("SELECT election, pu_code, seen_at, kind FROM pu_events ORDER BY rowid").fetchall():
            evs.setdefault(ev["election"], {}).setdefault(ev["pu_code"], []).append(dict(ev))
        for el, v in out.items():
            for c, u in v["units"].items():
                u["withdrawn"] = bool(evs.get(el, {}).get(c)) and evs[el][c][-1]["kind"] == "withdrawn"
        return {k: {"units": list(v["units"].values()), "history": {c: h for c, h in v["history"].items() if len(h) > 1}, "events": evs.get(k, {})} for k, v in out.items()}
    finally:
        db.close()


def archive_forms(d, election, limit=200, delay=2.0, publish=True):
    """Fetch the form INEC published for each unit (robots.txt honoured, only hosts in results.form_hosts), keep the bytes write-once
    under archive/objects and record the fingerprint. If the file at a unit's link later differs from the fingerprint recorded for
    it, a new version is recorded and the change is reported. Never guesses URLs: only links that came with the numbers."""
    import crawler
    conf = inv.load_config(d)
    rc = conf.get("results") or {}
    hosts = [h.lower() for h in rc.get("form_hosts", [])]
    if not hosts:
        raise SystemExit("Set results.form_hosts in sources.json first.")
    db = open_results_db(d)
    stats = {"fetched": 0, "recorded": 0, "changed": 0, "failed": 0, "skipped": 0}
    try:
        units = db.execute("SELECT r.*, u.state FROM pu_results r JOIN pu_units u ON u.election=r.election AND u.pu_code=r.pu_code WHERE r.election=? "
                           "AND r.version=(SELECT MAX(version) FROM pu_results WHERE election=r.election AND pu_code=r.pu_code) ORDER BY r.pu_code", (election,)).fetchall()
        hs = sorted({urllib.parse.urlparse(u["form_url"]).hostname for u in units if host_ok(u["form_url"], hosts)})
        c = crawler.Crawler({"allowed_hosts": hs, "allow_http_hosts": rc.get("allow_http_hosts", []), "delay": delay})
        touched, done = set(), 0
        for u in units:
            if done >= limit:
                break
            if not host_ok(u["form_url"], hosts):
                stats["skipped"] += 1
                continue
            known = u["form_sha256"]
            if known and os.path.exists(os.path.join(d, "archive", "forms", known)):
                continue
            done += 1
            try:
                if not c.can_fetch(u["form_url"]):
                    stats["skipped"] += 1
                    continue
                code, _, data, _, _ = c.get(u["form_url"], max_bytes=8_000_000)
            except Exception:
                stats["failed"] += 1
                continue
            if code != 200 or not data:
                stats["failed"] += 1
                continue
            stats["fetched"] += 1
            ext = os.path.splitext(urllib.parse.urlparse(u["form_url"]).path)[1][:8] or ".bin"
            h, _ = inv.store_object(d, data, ext)
            os.makedirs(os.path.join(d, "archive", "forms"), exist_ok=True)
            with open(os.path.join(d, "archive", "forms", h), "w", encoding="utf-8") as fh:
                fh.write(ext)
            if known is None:
                db.execute("UPDATE pu_results SET form_sha256=? WHERE election=? AND pu_code=? AND version=?", (h, election, u["pu_code"], u["version"]))
                stats["recorded"] += 1
                touched.add(u["state"])
            elif known != h:
                v = u["version"] + 1
                db.execute("INSERT INTO pu_results(election,pu_code,version,seen_at,published_at,registered,accredited,valid,rejected,votes_cast,parties,form_url,"
                           "form_sha256,source,checks,status) SELECT election,pu_code,?,?,published_at,registered,accredited,valid,rejected,votes_cast,parties,form_url,?,"
                           "source,checks,status FROM pu_results WHERE election=? AND pu_code=? AND version=?", (v, inv.now(), h, election, u["pu_code"], u["version"]))
                inv.event(db, "result_changed", "%s %s: the form file published at the same link changed (version %d to %d). Both copies are kept."
                          % (u["state"], u["pu_code"], u["version"], v), author="system")
                stats["changed"] += 1
                touched.add(u["state"])
        for st in sorted(touched):
            write_dataset(db, d, election, st)
        db.commit()
        if publish and touched:
            inv.publish(db, d, "election", conf.get("publisher", "operator"))
    finally:
        db.close()
    return stats


def main(argv=None):
    ap = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    sub = ap.add_subparsers(dest="cmd", required=True)
    i = sub.add_parser("import")
    i.add_argument("dir"); i.add_argument("file"); i.add_argument("--election", required=True); i.add_argument("--no-publish", action="store_true")
    t = sub.add_parser("import-totals", help="ward, LGA, state or national totals that INEC publishes")
    t.add_argument("dir"); t.add_argument("file"); t.add_argument("--election", required=True)
    i.add_argument("--snapshot", action="store_true", help="the file lists every unit INEC currently publishes; units missing from it are recorded as no longer listed")
    f = sub.add_parser("archive-forms", help="keep a fingerprinted copy of each published form")
    f.add_argument("dir"); f.add_argument("--election", required=True); f.add_argument("--limit", type=int, default=200); f.add_argument("--delay", type=float, default=2.0)
    sub.add_parser("template")
    a = ap.parse_args(argv)
    if a.cmd == "template":
        print(",".join(["state", "lga", "ward", "pu_code", "pu_name", "registered", "accredited", "valid", "rejected", "votes_cast", "votes_APC", "votes_PDP",
                        "votes_LP", "form_url", "form_sha256", "published_at"]))
        return 0
    if a.cmd == "import-totals":
        print(json.dumps(import_totals(a.dir, a.file, a.election)))
        return 0
    if a.cmd == "archive-forms":
        print(json.dumps(archive_forms(a.dir, a.election, a.limit, a.delay)))
        return 0
    s = import_results(a.dir, a.file, a.election, publish=not a.no_publish, snapshot=a.snapshot)
    print(json.dumps(s))
    return 0


if __name__ == "__main__":
    sys.exit(main())
