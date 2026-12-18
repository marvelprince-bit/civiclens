"""The CivicLens homepage: what the autonomous investigator is doing now. Built on each request from the ledger and the public files, no scripts.

Sections, in order: live investigations, discoveries, intelligence activity, election intelligence, financial intelligence, evidence archive,
submit evidence. Every number links to where it comes from. Nothing here is an accusation: cases are questions, published items say what documents show.
"""
import html
import json
import os

import investigator as inv

E = html.escape
MONEY = ("budget_amount", "amount_released", "amount_spent", "contract_value", "contracts_awarded")
LIVE = ("open", "seeking", "lead", "challenged", "unresolved", "evidence_found")
STATUS_WORDS = {"open": "comparing", "seeking": "looking for evidence", "lead": "lead (not published)", "challenged": "testing ordinary explanations",
                "unresolved": "unresolved", "evidence_found": "new evidence found", "verified": "verified", "published": "published"}
CSS = ("body{font:16px/1.5 system-ui,sans-serif;margin:0;color:#1d302d;background:#f5f6f2}main{max-width:1000px;margin:0 auto;padding:10px 14px 40px}"
       "header{background:#0b5d3b;color:#fff;padding:16px 14px}header .w{max-width:1000px;margin:0 auto}header h1{margin:0;font-size:24px}header p{margin:4px 0 0;opacity:.9}"
       "a{color:#0b5d3b}header a{color:#fff}h2{font-size:19px;margin:26px 0 8px;border-bottom:2px solid #d5ddd6;padding-bottom:4px}"
       ".grid{display:grid;grid-template-columns:repeat(auto-fit,minmax(150px,1fr));gap:8px}.n{background:#fff;border:1px solid #d5ddd6;border-radius:8px;padding:8px 10px}"
       ".n b{display:block;font-size:24px}.n span{font-size:13px;color:#566a62}ul{padding-left:18px}li{margin:6px 0}.m{color:#566a62;font-size:13px}"
       ".s{font:600 12px system-ui;padding:1px 7px;border-radius:99px;background:#fef3c7;color:#78350f;white-space:nowrap}.s.published{background:#dcfce7;color:#14532d}"
       ".cta{display:inline-block;background:#0b5d3b;color:#fff;padding:10px 16px;border-radius:8px;text-decoration:none;font-weight:600}"
       ".box{background:#fff;border:1px solid #d5ddd6;border-radius:8px;padding:10px 14px;margin:8px 0}nav a{margin-right:12px;white-space:nowrap}")


def _json(d, *p):
    try:
        return json.load(open(os.path.join(d, "public", *p), encoding="utf-8"))
    except Exception:
        return None


def _q(db, sql, args=(), default=0):
    try:
        r = db.execute(sql, args).fetchone()
        return r[0] if r and r[0] is not None else default
    except Exception:
        return default


def _rows(db, sql, args=()):
    try:
        return [dict(r) for r in db.execute(sql, args).fetchall()]
    except Exception:
        return []


def num(v, label, href=None):
    v = "{:,}".format(v) if isinstance(v, int) else E(str(v))
    inner = "<b>%s</b><span>%s</span>" % (v, E(label))
    return '<div class="n">%s</div>' % ('<a href="%s" style="text-decoration:none;color:inherit">%s</a>' % (E(href), inner) if href else inner)


def home_page(d):
    import investigate as IV
    try:
        db = IV.open_db(d)
    except Exception:
        db = None
    act = _json(d, "intelligence_activity.json") or {}
    inv_json = _json(d, "investigations.json") or {}
    cases = inv_json.get("cases") or []
    cycles = _json(d, "cycles.json") or []
    acc = _json(d, "acceptance.json")
    last = cycles[-1] if cycles else None
    out = []
    w = out.append
    w('<!doctype html><html lang="en"><head><meta charset="utf-8"><meta name="viewport" content="width=device-width,initial-scale=1">'
      '<meta http-equiv="refresh" content="120"><title>CivicLens: autonomous investigation of Nigerian public election records</title><style>%s</style></head><body>' % CSS)
    w('<header><div class="w"><h1>CivicLens</h1><p>An autonomous investigator of Nigerian public election records. It finds public documents, keeps them, '
      'compares them, tests ordinary explanations, verifies, and publishes what documents show, with its work. It runs whether or not anyone sends anything.</p>'
      '<p style="font-size:14px">%s &middot; <a href="/capture">Submit evidence</a> &middot; <a href="/index.html">All pages</a> &middot; <a href="/records">Public history</a></p></div></header><main>'
      % ("Last investigation cycle: %s" % E(last["finished"]) if last else "The first investigation cycle has not finished yet"))

    # 1 live investigations
    live = [c for c in cases if c.get("status") in LIVE]
    w("<h2>Live investigations</h2>")
    if live:
        w("<ul>")
        for c in live[:10]:
            w('<li>%s <span class="s">%s</span><div class="m">opened %s &middot; %d evidence item(s) &middot; <a href="/public/investigations.json">full record</a></div></li>'
              % (E(c["question"]), E(STATUS_WORDS.get(c["status"], c["status"])), E((c.get("opened") or "")[:16]), len(c.get("evidence") or [])))
        w("</ul><p class='m'>%d cases are open. A case is a question, not a finding.</p>" % len(live))
    else:
        w("<p class='m'>No open cases yet. Cases open by themselves when documents disagree or when a promised figure has no later document.</p>")

    # 2 discoveries
    pub = _rows(db, "SELECT at, agent, kind, text FROM agent_published ORDER BY at DESC LIMIT 8") if db else []
    w("<h2>Discoveries</h2>")
    if pub:
        w("<ul>")
        for p in pub:
            w('<li>%s<div class="m">%s &middot; %s &middot; <a href="/records">in the public history</a></div></li>' % (E(p["text"][:420]), E(p["at"][:16]), E(p["kind"].replace("_", " "))))
        w("</ul>")
    else:
        w("<p class='m'>Nothing has passed verification yet. Only verified differences are published, each with its sources and arithmetic.</p>")

    # 3 intelligence activity
    w("<h2>Intelligence activity</h2><div class='grid'>")
    w(num(act.get("crawler_runs", 0), "crawler passes"))
    w(num(act.get("documents_collected", _q(db, "SELECT COUNT(*) FROM versions") if db else 0), "documents collected", "/data.html"))
    w(num(act.get("documents_analysed", 0), "documents analysed"))
    w(num(act.get("statements_extracted", 0), "measurable statements extracted"))
    w(num(act.get("cases", 0), "investigation cases", "/public/investigations.json"))
    w(num(act.get("published", 0), "verified and published"))
    w("</div>")
    if acc:
        w('<div class="box"><b>72-hour autonomy test: %s</b><ul>' % ("passed" if acc.get("passed") else "not yet passed"))
        for c in acc.get("checks", []):
            w("<li>%s %s: <span class='m'>%s</span></li>" % ("&#10003;" if c["passed"] else "&#9711;", E(c["criterion"]), E(c["evidence"])))
        w("</ul></div>")

    # 4 election intelligence
    w("<h2>Election intelligence</h2><div class='grid'>")
    if db:
        w(num(_q(db, "SELECT COUNT(*) FROM discrepancies WHERE status='open'"), "open discrepancies", "/discrepancies.html"))
        w(num(_q(db, "SELECT COUNT(*) FROM agent_published WHERE agent IN ('crosscheck','collation','sheets','tabulate','audit','news')"), "election checks published", "/records"))
        w(num(_q(db, "SELECT COUNT(*) FROM captures"), "photos received from polling units"))
        w(num(_q(db, "SELECT COUNT(*) FROM irev_forms"), "INEC result forms archived", "/irev.html"))
    w("</div><p class='m'><a href='/contests'>Contests</a> &middot; <a href='/coverage.html'>Coverage</a> &middot; <a href='/live.html'>Live results</a> (numbers only, no call)</p>")

    # 5 financial intelligence
    money = [c for c in cases if c.get("metric") in MONEY]
    w("<h2>Financial intelligence</h2><div class='grid'>")
    w(num(len(money), "money cases (budgets, releases, spending, contracts)"))
    w(num(_q(db, "SELECT COUNT(*) FROM ocds_releases") if db else 0, "procurement records", "/procurement.html"))
    w(num(sum(1 for c in money if c.get("origin") == "missing_evidence"), "budgets or promises with no spending document yet"))
    w("</div>")
    if money:
        w("<ul>")
        for c in money[:5]:
            w('<li>%s <span class="s %s">%s</span></li>' % (E(c["question"]), E(c.get("status", "")), E(STATUS_WORDS.get(c.get("status"), c.get("status", "")))))
        w("</ul>")

    # 6 evidence archive
    try:
        import merkle
        cps = merkle.checkpoints(d)
    except Exception:
        cps = []
    w("<h2>Evidence archive</h2><div class='grid'>")
    w(num(len(os.listdir(os.path.join(d, "archive", "objects"))) if os.path.isdir(os.path.join(d, "archive", "objects")) else 0, "archived files (write-once, by fingerprint)"))
    w(num(len(cps), "signed checkpoints of the history", "/checkpoints.html"))
    w("</div><p class='m'>Every archived document is stored under its SHA-256 fingerprint and never changed. <a href='/records'>Public history</a> &middot; "
      "<a href='/public/changelog.jsonl'>signed history file</a> &middot; <a href='/verify.html'>Verify it yourself</a> &middot; <a href='/method.html'>Method</a></p>")

    # 7 submit evidence
    w('<h2>Submit evidence</h2><p>Saw a result form posted at a polling unit or collation centre? Photograph it. No account, no name needed.</p>'
      '<p><a class="cta" href="/capture">Photograph a result form</a></p>')
    w("<p class='m' style='margin-top:30px'>CivicLens states what public documents show and how it checked them. It does not call results and does not accuse anyone. "
      "Statements are taken only when their sentence and number are printed in an archived document.</p></main></body></html>")
    if db:
        db.close()
    return "".join(out)
