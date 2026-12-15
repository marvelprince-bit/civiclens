#!/usr/bin/env python3
"""DeepDiscovery 0.1: AI-proposed checks on figures CivicLens already holds, verified by arithmetic the AI does not do.

    python deepdiscovery.py run DIR [--max N]
    python deepdiscovery.py show DIR

How it works. The engine builds a dossier of figures taken from kept public documents (source title and link, metric, value, where in the document; no excerpts, no names).
It asks an AI service to propose checks in a fixed shape: "these figures should be equal", "these figures should add up to that one", "these two should be within N percent".
The AI cites figures by number. The ENGINE then checks that every cited figure exists, does the arithmetic itself, and records the result. The AI never writes a figure, so it cannot
invent one. A proposal that cites a figure that is not in the dossier is thrown away and counted. When a check shows a difference, a different AI service (if one is configured)
is asked to list ordinary reasons the figures could differ (different date, different definition, rounding). Its words are kept, labelled as AI text, beside the numbers.
Nothing here says anyone did anything wrong. A difference between two documents is a question, not a finding.
Needs a provider with accept_text set (see providers.py). Questions the AI asks that the checks cannot express are kept as open research questions.
"""
import argparse
import hashlib
import json
import os
import re
import sys

import investigator as inv
import providers as PV
import results as R

SCHEMA = """
CREATE TABLE IF NOT EXISTS ai_checks(id TEXT PRIMARY KEY, created_at TEXT, provider TEXT, question TEXT, why TEXT, check_json TEXT, result TEXT, detail TEXT, other_view TEXT, other_provider TEXT, status TEXT);
CREATE TABLE IF NOT EXISTS ai_runs(id INTEGER PRIMARY KEY AUTOINCREMENT, at TEXT, provider TEXT, proposed INTEGER, verified INTEGER, differs INTEGER, rejected INTEGER, dossier_claims INTEGER);
"""
SYSTEM = ("You help check published election figures. You never state a figure yourself. You only point at figures that are listed with an id, and propose a check that a program will run. "
          "Reply with JSON only.")
SHAPE = ('Reply with {"checks":[{"question":"short question in plain words","why":"one sentence on why these figures should relate","check":{"type":"equals","claims":[id,id]}}, '
         '{"question":"...","why":"...","check":{"type":"sum_equals","claims":[id,id,...],"target":id}}, {"question":"...","why":"...","check":{"type":"within_percent","claims":[id,id],"percent":number}}]}. '
         "Use only ids from the list. Propose at most %d checks. Prefer checks between figures from DIFFERENT sources or different levels. Do not repeat the checks already done.")
TYPES = ("equals", "sum_equals", "within_percent")


def open_db(d):
    db = R.open_results_db(d)
    db.executescript(SCHEMA)
    return db


def dossier(db, limit=300):
    rows = db.execute("SELECT c.id, c.source_id, c.metric, c.value, c.locator, s.title, s.url FROM claims c LEFT JOIN sources s ON s.id=c.source_id ORDER BY c.id DESC LIMIT ?", (limit,)).fetchall()
    return [{"id": r["id"], "metric": r["metric"], "value": r["value"], "where": (r["locator"] or "")[:60], "source": (r["title"] or r["source_id"] or "")[:80], "url": r["url"] or ""} for r in rows]


def check_id(chk):
    c = dict(chk)
    c["claims"] = sorted(c.get("claims") or [])
    return hashlib.sha256(json.dumps(c, sort_keys=True).encode()).hexdigest()[:16]


def verify(chk, vals):
    """vals: {claim_id: value}. Returns (result, detail) or raises ValueError for a malformed or unsupported check. This is the only place numbers are computed."""
    t = chk.get("type")
    if t not in TYPES:
        raise ValueError("unknown check type")
    ids = chk.get("claims")
    if not isinstance(ids, list) or not all(isinstance(i, int) for i in ids):
        raise ValueError("claims must be a list of ids")
    if t == "sum_equals" and (not isinstance(chk.get("target"), int) or isinstance(chk.get("target"), bool)):
        raise ValueError("sum_equals needs a target id")
    need = list(ids) + ([chk["target"]] if t == "sum_equals" else [])
    if any(i not in vals for i in need):
        raise ValueError("cites a figure that is not in the dossier")
    if len(set(need)) != len(need):
        raise ValueError("a figure is used twice")
    if t == "equals":
        if len(ids) != 2:
            raise ValueError("equals needs two figures")
        a, b = vals[ids[0]], vals[ids[1]]
        return ("matches" if a == b else "differs"), {"values": [a, b], "difference": a - b}
    if t == "sum_equals":
        if len(ids) < 2:
            raise ValueError("sum_equals needs at least two parts")
        s, tg = sum(vals[i] for i in ids), vals[chk["target"]]
        return ("matches" if s == tg else "differs"), {"parts": [vals[i] for i in ids], "sum": s, "target": tg, "difference": s - tg}
    if len(ids) != 2:
        raise ValueError("within_percent needs two figures")
    pc = chk.get("percent")
    if not isinstance(pc, (int, float)) or isinstance(pc, bool) or not 0 <= pc <= 100:
        raise ValueError("percent must be a number from 0 to 100")
    a, b = vals[ids[0]], vals[ids[1]]
    base = max(abs(a), abs(b))
    gap = 0.0 if base == 0 else abs(a - b) / base * 100
    return ("matches" if gap <= pc else "differs"), {"values": [a, b], "difference": a - b, "gap_percent": round(gap, 4), "allowed_percent": pc}


def parse(text):
    m = re.search(r"\{.*\}", text or "", re.S)
    if not m:
        raise ValueError("no JSON")
    j = json.loads(m.group(0))
    return [x for x in (j.get("checks") or []) if isinstance(x, dict)]


def run(d, max_checks=None, gateway=None):
    import review_archive as AR
    conf = inv.load_config(d)
    rc = conf.get("reader") or {}
    dc = conf.get("deepdiscovery") or {}
    cap = int(max_checks or dc.get("max_per_run", 20))
    gw = gateway or PV.Gateway(d, rc, lambda p: "", lambda t: None)
    db = open_db(d)
    st = {"proposed": 0, "verified": 0, "differs": 0, "rejected": 0, "provider": ""}
    try:
        doss = dossier(db)
        vals = {x["id"]: x["value"] for x in doss}
        if len(doss) < 2:
            return dict(st, note="fewer than two figures in the dossier")
        done = [json.loads(r["check_json"]) for r in db.execute("SELECT check_json FROM ai_checks").fetchall()]
        prompt = "Figures (id, metric, value, source, where in the document):\n" + "\n".join("%d | %s | %s | %s | %s" % (x["id"], x["metric"], x["value"], x["source"], x["where"]) for x in doss) + \
                 "\nChecks already done: " + json.dumps(done[-50:]) + "\n" + SHAPE % cap
        db.commit()
        text, prov = gw.complete(prompt, SYSTEM, max_tokens=3000)
        aid=AR.record(d,"discovery_response","before_parse",text,provider=prov,context={"dossier_digest":AR.digest(doss)})
        st["provider"] = prov
        try:
            props = parse(text)
        except ValueError:
            props = []
            AR.record(d,"decision","invalid_discovery_response",{},target=aid)
            st["rejected"] += 1
        if props[cap:]: AR.record(d,"decision","deferred_by_cap",props[cap:],target=aid)
        for pr in props[:cap]:
            st["proposed"] += 1
            chk = pr.get("check") or {}
            try:
                res, det = verify(chk, vals)
            except (ValueError, TypeError, KeyError):
                AR.record(d,"decision","failed_deterministic_validation",pr,target=aid)
                st["rejected"] += 1
                continue
            cid = check_id(chk)
            if db.execute("SELECT 1 FROM ai_checks WHERE id=?", (cid,)).fetchone():
                AR.record(d,"decision","duplicate_check",pr,target=aid)
                continue
            other, oprov = "", ""
            if res == "differs":
                try:
                    q = ("Two or more published figures were compared and they differ. List up to four ordinary reasons the figures could differ without any error or wrongdoing (different date, different definition, rounding, "
                         "partial data). Do not state any new figure. Question: %s\nFigures: %s\nMetrics: %s" % (str(pr.get("question", ""))[:200], json.dumps(det), json.dumps([[x["metric"], x["source"]] for x in doss if x["id"] in (chk.get("claims") or []) + ([chk.get("target")] if chk.get("target") else [])])))
                    db.commit()
                    other, oprov = gw.complete(q, "Answer in plain sentences, no figures of your own.", avoid=(prov,), max_tokens=500)
                    other = re.sub(r"\s+", " ", other).strip()[:900]
                except AR.ArchiveError: raise
                except RuntimeError:
                    other, oprov = "", ""
            db.execute("INSERT INTO ai_checks VALUES(?,?,?,?,?,?,?,?,?,?,?)", (cid, inv.now(), prov, str(pr.get("question", ""))[:200], str(pr.get("why", ""))[:240], json.dumps(chk, sort_keys=True), res, json.dumps(det), other, oprov, "preliminary"))
            st["verified"] += 1
            st["differs"] += res == "differs"
            if res == "differs":
                inv.event(db, "ai_check_differs", "A check proposed by an AI service found a difference between published figures: %s Difference: %s. This is a question, not a finding." % (str(pr.get("question", ""))[:160], det.get("difference")), author="system")
        db.execute("INSERT INTO ai_runs(at,provider,proposed,verified,differs,rejected,dossier_claims) VALUES(?,?,?,?,?,?,?)", (inv.now(), prov, st["proposed"], st["verified"], st["differs"], st["rejected"], len(doss)))
        db.commit()
        if st["differs"]:
            inv.publish(db, d, "election", conf.get("publisher", "operator"))
    finally:
        db.close()
    return st


def read(d):
    if not os.path.exists(os.path.join(d, "ledger.sqlite")):
        return {"checks": [], "runs": []}
    db = open_db(d)
    try:
        cl = {r["id"]: dict(r) for r in db.execute("SELECT c.id, c.metric, c.value, c.locator, s.title, s.url FROM claims c LEFT JOIN sources s ON s.id=c.source_id").fetchall()}
        out = []
        for r in db.execute("SELECT * FROM ai_checks ORDER BY created_at DESC").fetchall():
            x = dict(r)
            x["check"] = json.loads(r["check_json"])
            x["detail"] = json.loads(r["detail"])
            ids = list(x["check"].get("claims") or []) + ([x["check"]["target"]] if x["check"].get("target") else [])
            x["figures"] = [cl[i] for i in ids if i in cl]
            out.append(x)
        return {"checks": out, "runs": [dict(r) for r in db.execute("SELECT * FROM ai_runs ORDER BY id DESC LIMIT 50").fetchall()]}
    finally:
        db.close()


def page(d, base, title, wrap, E):
    r = read(d)
    intro = ("<h1>Checks proposed by AI, run by arithmetic</h1><div class=box><b>Preliminary.</b> An AI service proposes which published figures to compare. A program, not the AI, does every calculation, and the AI never supplies a figure. "
             "A proposal that points at a figure that does not exist is thrown away and counted below. "
             "<b>A difference between two documents is a question, not a finding.</b> The documents may use different dates or definitions, and the page shows ordinary reasons suggested by a second AI service where one was available. "
             "Open the documents and decide.</div>")
    if not r["checks"]:
        return {"ai_checks.html": wrap("AI-proposed checks", "Checks proposed by AI and verified by arithmetic.", intro + "<p>No checks have been run yet.</p>", "", base, "ai_checks.html", title)}
    n_d = sum(1 for c in r["checks"] if c["result"] == "differs")
    rej = sum(x["rejected"] for x in r["runs"])
    h = "<div class=tiles><span class=tile><span class=tv>%d</span><br>checks run</span> <span class=tile><span class=tv>%d</span><br>match</span> <span class=tile><span class=tv>%d</span><br>differ</span> <span class=tile><span class=tv>%d</span><br>proposals thrown away</span></div>" % (
        len(r["checks"]), len(r["checks"]) - n_d, n_d, rej)
    for c in r["checks"][:200]:
        fig = "".join("<tr><td>%s</td><td class=n>%s</td><td>%s</td></tr>" % (E(f["metric"]), "{:,}".format(f["value"]), ("<a href=\"%s\" rel=noopener>%s</a>" % (E(f["url"]), E(f["title"] or f["url"]))) if (f["url"] or "").startswith("http") else E(f["title"] or "")) for f in c["figures"])
        calc = {"equals": "Equal?", "sum_equals": "Do the parts add up to the target?", "within_percent": "Within %s%%?" % c["check"].get("percent")}[c["check"]["type"]]
        h += "<article><h2>%s</h2><p><small>Why: %s · proposed by %s · %s · Preliminary</small></p><div class=sc><table><tr><th>Figure</th><th class=n>Value</th><th>Source</th></tr>%s</table></div><p><b>%s</b> %s. Difference: %s.</p>%s</article>" % (
            E(c["question"]), E(c["why"]), E(c["provider"]), E(c["created_at"][:10]), fig, E(calc), "Yes" if c["result"] == "matches" else "No", E("{:,}".format(c["detail"].get("difference", 0))),
            ("<p><small>Ordinary reasons suggested by a second AI service (%s), AI text, not verified: %s</small></p>" % (E(c["other_provider"]), E(c["other_view"]))) if c["other_view"] else "")
    return {"ai_checks.html": wrap("AI-proposed checks", "Checks proposed by AI and verified by arithmetic.", intro + h, "", base, "ai_checks.html", title)}


def main(argv=None):
    ap = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    sub = ap.add_subparsers(dest="cmd", required=True)
    r = sub.add_parser("run"); r.add_argument("dir"); r.add_argument("--max", type=int)
    s = sub.add_parser("show"); s.add_argument("dir")
    a = ap.parse_args(argv)
    if a.cmd == "run":
        print(json.dumps(run(a.dir, a.max), indent=1))
    else:
        for c in read(a.dir)["checks"]:
            print("%s | %s | %s" % (c["result"], c["question"], c["provider"]))
    return 0


if __name__ == "__main__":
    sys.exit(main())
