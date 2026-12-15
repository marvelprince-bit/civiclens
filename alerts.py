"""Change alerts: every time a recorded value changes, say what it was, what it is now, where it came from and when.

Read-only. It compares each version of a record with the one before it, across polling unit results, collated totals, figures reported by others,
INEC announcements, key dates, rule text, incident counts and polling unit list changes. Nothing is hidden and nothing is judged: a change is
listed, not explained. A change can be a correction, a late upload or a different source, and the page says so.
Outputs: public/results/alerts.csv, public/alerts.json, public/alerts.xml (Atom). The site build copies them.
"""
import csv
import hashlib
import json
import os
import re
import sys
from xml.sax.saxutils import escape as X

import investigator as inv
import results as R

NUM = ("registered", "accredited", "valid", "rejected", "votes_cast")
LABEL = {"registered": "registered voters", "accredited": "accredited", "valid": "valid votes", "rejected": "rejected votes", "votes_cast": "votes cast", "form_sha256": "form image fingerprint", "form_url": "form link", "uploaded_at": "upload time shown by INEC", "doc_id": "INEC document id",
         "source": "source", "status": "check status", "value": "reported value"}
NOTE = "A change is listed, not explained. It can be a correction, a late upload, a different source or a typing fix. Open the source to see which."
COLS = ["alert_id", "seen_at", "area", "election", "what", "where", "field", "previous", "current", "source", "version_from", "version_to"]


def _id(*p):
    return hashlib.sha256("|".join(str(x) for x in p).encode()).hexdigest()[:16]


def _parties(v):
    if isinstance(v, dict):
        return v
    try:
        x = json.loads(v or "{}")
        return x if isinstance(x, dict) else {}
    except Exception:
        return {}


def _fmt(v):
    return "" if v is None else str(v)


def _diff_rows(rows, keyfn, fields, base, parties=False):
    """rows: dicts with version. Yields alert dicts for each field that differs from the previous version of the same key."""
    by = {}
    for r in rows:
        by.setdefault(keyfn(r), []).append(r)
    out = []
    for k, vs in by.items():
        vs.sort(key=lambda r: r["version"])
        for a, b in zip(vs, vs[1:]):
            for f in fields:
                if a.get(f) != b.get(f):
                    out.append(dict(base(b), field=LABEL.get(f, f), previous=_fmt(a.get(f)), current=_fmt(b.get(f)), version_from=a["version"], version_to=b["version"], seen_at=b.get("seen_at") or ""))
            if parties:
                pa, pb = _parties(a.get("parties")), _parties(b.get("parties"))
                for p in sorted(set(pa) | set(pb)):
                    if pa.get(p) != pb.get(p):
                        out.append(dict(base(b), field="votes: " + p, previous=_fmt(pa.get(p)), current=_fmt(pb.get(p)), version_from=a["version"], version_to=b["version"], seen_at=b.get("seen_at") or ""))
    return out


def collect(d):
    if not os.path.exists(os.path.join(d, "ledger.sqlite")):
        return []
    db = R.open_results_db(d)
    al = []
    try:
        def q(sql):
            try:
                return [dict(r) for r in db.execute(sql).fetchall()]
            except Exception:
                return []
        names = {(r["election"], r["pu_code"]): r for r in q("SELECT * FROM pu_units")}
        rows = q("SELECT * FROM pu_results")
        al += _diff_rows(rows, lambda r: (r["election"], r["pu_code"]), NUM + ("source", "status", "form_sha256"),
                         lambda r: {"area": "Polling unit result", "election": r["election"], "what": "Polling unit " + r["pu_code"] + ((" (%s, %s)" % (names[(r["election"], r["pu_code"])]["ward"], names[(r["election"], r["pu_code"])]["lga"])) if (r["election"], r["pu_code"]) in names else ""),
                                    "where": r["pu_code"], "source": r.get("form_url") or r.get("source") or ""}, parties=True)
        al += _diff_rows(q("SELECT * FROM agg_totals"), lambda r: (r["election"], r["level"], r["state"], r["lga"], r["ward"]), NUM,
                         lambda r: {"area": "Collated total published by INEC", "election": r["election"], "what": "%s total: %s" % (r["level"], ", ".join(x for x in (r["ward"], r["lga"], r["state"]) if x) or "national"),
                                    "where": "/".join(x for x in (r["state"], r["lga"], r["ward"]) if x), "source": r.get("form_url") or ""}, parties=True)
        al += _diff_rows(q("SELECT * FROM others"), lambda r: tuple(r[k] for k in ("election", "source_name", "level", "state", "lga", "ward", "pu_code", "metric", "party")), ("value",),
                         lambda r: {"area": "Figure reported by another source", "election": r["election"], "what": "%s: %s %s" % (r["source_name"], r["metric"], r["party"] or "").strip(),
                                    "where": "/".join(x for x in (r["state"], r["lga"], r["ward"], r["pu_code"]) if x) or r["level"], "source": r.get("source_url") or ""})
        forms = q("SELECT * FROM irev_forms") if q("SELECT name FROM sqlite_master WHERE name='irev_forms'") else []
        for r in forms:
            if r["version"] == 1:
                al.append({"area": "IReV form (new upload)", "election": r["election"], "what": "Polling unit %s (%s, %s)" % (r["pu_code"], r["ward"], r["lga"]), "where": r["pu_code"], "field": "form listed",
                           "previous": "", "current": r["form_url"] or "", "source": r["form_url"] or "", "version_from": 0, "version_to": 1, "seen_at": r["seen_at"] or ""})
        al += _diff_rows(forms, lambda r: (r["election"], r["pu_code"]), ("form_url", "uploaded_at", "doc_id", "form_sha256"),
                         lambda r: {"area": "IReV form (replaced)", "election": r["election"], "what": "Polling unit %s (%s, %s)" % (r["pu_code"], r["ward"], r["lga"]), "where": r["pu_code"], "source": r["form_url"] or ""})
        for modname, area, labelf in (("declared", "INEC announcement", lambda r: "%s %s" % (r["level"], r.get("party") or r.get("office") or "")),
                                      ("dates", "Key date", lambda r: "%s %s" % (r["kind"], r["area"])),
                                      ("legal", "Rule text", lambda r: "%s %s" % (r["instrument"], r["provision"])),
                                      ("incidents", "Incident count", lambda r: "%s %s" % (r["source_name"], r["category"]))):
            try:
                m = __import__(modname)
                spec = m.SPEC
                vdb = __import__("versioned").open_db(d, spec)
                try:
                    vr = [dict(r) for r in vdb.execute("SELECT * FROM %s" % spec.table).fetchall()]
                finally:
                    vdb.close()
                al += _diff_rows(vr, lambda r, s=spec: tuple(r[k] for k in s.keys), tuple(spec.vals),
                                 lambda r, a=area, lf=labelf, s=spec: {"area": a, "election": r.get("election", ""), "what": lf(r).strip(), "where": r.get("state", "") or r.get("area", ""),
                                                                      "source": r.get("source_url", "")})
            except Exception:
                continue
        for r in q("SELECT c.*, s.loaded_at, s.source_url, s.election FROM pu_changes c JOIN pu_snapshots s ON s.snap_id=c.snap_id"):
            al.append({"area": "Polling unit list", "election": r["election"], "what": "Polling unit " + r["pu_code"], "where": r["pu_code"], "field": r["change"], "previous": r["before"] or "", "current": r["after"] or "",
                       "source": r["source_url"] or "", "version_from": r["prev_snap_id"] or "", "version_to": r["snap_id"], "seen_at": r["loaded_at"] or ""})
        for r in q("SELECT m.*, s.url FROM commitment_matches m LEFT JOIN sources s ON s.id=m.source_id") if q("SELECT name FROM sqlite_master WHERE name='commitment_matches'") else []:
            al.append({"area": "Document bearing on a commitment", "election": "", "what": "%s, %s" % (r["body"], r["reference"]), "where": r["reference"], "field": "new document",
                       "previous": "", "current": ", ".join(json.loads(r["terms"])), "source": r["url"] or "", "version_from": 0, "version_to": 1, "seen_at": r["first_seen"] or ""})
        for r in q("SELECT * FROM rule_changes") if q("SELECT name FROM sqlite_master WHERE name='rule_changes'") else []:
            al.append({"area": "Setting or rule", "election": "", "what": "Setting " + r["key"], "where": r["key"], "field": "setting", "previous": r["old"] or "", "current": r["new"] or "",
                       "source": "", "version_from": r["id"], "version_to": r["id"], "seen_at": r["at"] or ""})
    finally:
        db.close()
    for a in al:
        a["alert_id"] = _id(a["area"], a["election"], a["where"], a["what"], a["field"], a["version_from"], a["version_to"], a["previous"], a["current"])
        for k in ("source", "what", "where", "field", "previous", "current"):
            a[k] = (a.get(k) or "")[:300]
    al.sort(key=lambda a: (a["seen_at"], a["alert_id"]), reverse=True)
    return al


def write(d, limit=5000):
    al = collect(d)
    pub = os.path.join(d, "public")
    os.makedirs(os.path.join(pub, "results"), exist_ok=True)
    with open(os.path.join(pub, "results", "alerts.csv"), "w", encoding="utf-8", newline="") as fh:
        w = csv.DictWriter(fh, COLS, extrasaction="ignore")
        w.writeheader()
        w.writerows(al)
    shown = al[:limit]
    with open(os.path.join(pub, "alerts.json"), "w", encoding="utf-8") as fh:
        json.dump({"note": NOTE, "total": len(al), "alerts": shown}, fh, indent=1, ensure_ascii=False)
    ent = "".join("<entry><id>urn:civiclens:alert:%s</id><title>%s</title><updated>%s</updated><summary>%s</summary></entry>" % (
        a["alert_id"], X("%s: %s changed" % (a["what"], a["field"])), X(a["seen_at"] or "1970-01-01T00:00:00Z"),
        X("Previous: %s. Current: %s. Source: %s. %s" % (a["previous"] or "none", a["current"] or "none", a["source"] or "not recorded", NOTE))) for a in shown[:200])
    upd = X(shown[0]["seen_at"]) if shown and shown[0]["seen_at"] else "1970-01-01T00:00:00Z"
    with open(os.path.join(pub, "alerts.xml"), "w", encoding="utf-8") as fh:
        fh.write('<?xml version="1.0" encoding="UTF-8"?><feed xmlns="http://www.w3.org/2005/Atom"><title>CivicLens change alerts</title><id>urn:civiclens:alerts</id><updated>%s</updated>%s</feed>' % (upd, ent))
    return {"total": len(al), "areas": sorted({a["area"] for a in al})}


def page(d, base, title, wrap, E):
    al = collect(d)
    intro = ("<h1>Change alerts</h1><div class=box>Every recorded value that changed, with what it was before, what it is now, where it came from and when we saw it. " + E(NOTE) +
             " Nothing is removed: the earlier value stays in the record. Subscribe with the <a href=\"data/alerts.xml\">Atom feed</a> or take the <a href=\"data/results/alerts.csv\">CSV</a> or <a href=\"data/alerts.json\">JSON</a>.</div>")
    if not al:
        return {"alerts.html": wrap("Change alerts", "Every recorded change, with previous and current values.", intro + "<p>No value has changed since it was first recorded.</p>", "", base, "alerts.html", title)}
    cnt = {}
    for a in al:
        cnt[a["area"]] = cnt.get(a["area"], 0) + 1
    tiles = "".join("<span class=tile><span class=tv>%d</span><br>%s</span> " % (n, E(k)) for k, n in sorted(cnt.items()))
    rows = "".join("<tr><td class=n>%s</td><td>%s<br><small>%s</small></td><td>%s</td><td class=n>%s</td><td class=n>%s</td><td>%s</td></tr>" % (
        E(a["seen_at"][:19].replace("T", " ")), E(a["what"]), E(a["area"]), E(a["field"]), E(a["previous"] or "none"), E(a["current"] or "none"),
        ("<a href=\"%s\" rel=noopener>source</a>" % E(a["source"])) if a["source"].startswith("http") else E(a["source"] or "not recorded")) for a in al[:300])
    more = ("<p class=m>Showing the latest 300 of %d. All of them are in the files above.</p>" % len(al)) if len(al) > 300 else ""
    body = intro + "<div class=tiles>" + tiles + "</div><div class=sc><table><tr><th class=n>When seen</th><th>What</th><th>Field</th><th class=n>Previous</th><th class=n>Current</th><th>Source</th></tr>" + rows + "</table></div>" + more
    return {"alerts.html": wrap("Change alerts", "Every recorded change, with previous and current values.", body, "", base, "alerts.html", title)}


if __name__ == "__main__":
    d = sys.argv[1] if len(sys.argv) > 1 else "."
    print(json.dumps(write(d)))
