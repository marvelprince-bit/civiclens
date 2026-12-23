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
# What the Discoveries card shows: findings and updates about documents or forms. Daily records, method changes and other upkeep stay in the public history only.
DISCOVERY_KINDS = ("form_check", "witness_photos_differ", "photo_differs_from_inec_form", "collation_bound", "reported_figure_differs", "claim_check", "finding_withdrawn",
                   "documents_differ", "investigation_update", "structured_difference")
LIVE = ("open", "seeking", "lead", "challenged", "unresolved", "evidence_found")
STATUS_WORDS = {"open": "comparing", "seeking": "looking for evidence", "lead": "lead (not published)", "challenged": "testing ordinary explanations",
                "unresolved": "unresolved", "evidence_found": "new evidence found", "verified": "verified", "published": "published"}
CSS = """
*{box-sizing:border-box}body{font:15px/1.5 system-ui,-apple-system,Segoe UI,sans-serif;margin:0;color:#17302a;background:#f3f5f1}
a{color:#0b5d3b}.top{background:#0b5d3b;color:#fff;position:sticky;top:0;z-index:5}
.top .w{max-width:1320px;margin:0 auto;display:flex;align-items:center;gap:6px;padding:10px 16px;flex-wrap:wrap}
.logo{font-weight:800;font-size:22px;color:#fff;text-decoration:none;margin-right:10px;letter-spacing:-.3px}.logo i{font-style:normal;background:#fff;color:#0b5d3b;border-radius:6px;padding:0 6px;margin-right:4px}
.top nav{display:flex;gap:2px;flex-wrap:wrap;flex:1}.top nav a{color:#e6f2ec;text-decoration:none;padding:7px 12px;border-radius:99px;font-weight:600}
.top nav a:hover,.top nav a.on{background:#fff;color:#0b5d3b}.btn{background:#fbbf24;color:#3b2a00;text-decoration:none;font-weight:700;padding:8px 16px;border-radius:99px;white-space:nowrap}
.strip{background:#0f7a4d;color:#fff}.strip .w{max-width:1320px;margin:0 auto;display:flex;gap:18px;align-items:center;padding:9px 16px;flex-wrap:wrap;font-size:14px}
.strip b{font:700 17px ui-monospace,SFMono-Regular,Menlo,monospace;margin-right:4px}.strip a{color:#fff;text-decoration:none}.strip .t{font-weight:700;margin-right:6px}
.dot{display:inline-block;width:9px;height:9px;border-radius:50%;background:#4ade80;margin-right:6px;box-shadow:0 0 0 3px rgba(74,222,128,.3)}.dot.w8{background:#fbbf24;box-shadow:0 0 0 3px rgba(251,191,36,.3)}
.lay{max-width:1320px;margin:0 auto;padding:16px;display:grid;grid-template-columns:230px minmax(0,1fr) 300px;gap:18px;align-items:start}
.side{background:#fff;border:1px solid #dbe3dc;border-radius:14px;padding:10px;position:sticky;top:120px}
.side h4{margin:10px 8px 4px;font-size:12px;text-transform:uppercase;letter-spacing:.06em;color:#5d746b}.side a{display:block;padding:5px 10px;border-radius:8px;text-decoration:none;color:#17302a}
.side a:hover{background:#e9f3ee}.side a.on{background:#e9f3ee;border:1px solid #bfd8cb;font-weight:600}
.card{background:#fff;border:1px solid #dbe3dc;border-radius:14px;padding:14px 18px;margin-bottom:16px}.card h2{font-size:18px;margin:0 0 8px;display:flex;justify-content:space-between;align-items:baseline}
.card h2 a{font-size:13px;font-weight:600;text-decoration:none}.pin{border-left:5px solid #0b5d3b}.tag{font:700 11px system-ui;background:#e9f3ee;color:#0b5d3b;padding:2px 8px;border-radius:6px;margin-right:6px}
.grid{display:grid;grid-template-columns:repeat(auto-fit,minmax(140px,1fr));gap:8px}.n{background:#f7faf7;border:1px solid #dbe3dc;border-radius:10px;padding:8px 10px}
.n b{display:block;font:700 22px ui-monospace,SFMono-Regular,Menlo,monospace;color:#0b5d3b}.n span{font-size:12.5px;color:#5d746b}
ul.feed{list-style:none;padding:0;margin:0}ul.feed li{padding:10px 0;border-top:1px solid #edf1ec}ul.feed li:first-child{border-top:0}
.m{color:#5d746b;font-size:13px}.s{font:600 11.5px system-ui;padding:1px 8px;border-radius:99px;background:#fef3c7;color:#78350f;white-space:nowrap}.s.published{background:#dcfce7;color:#14532d}
.cta{display:inline-block;background:#0b5d3b;color:#fff;padding:10px 16px;border-radius:10px;text-decoration:none;font-weight:700}
.big{font:800 34px ui-monospace,SFMono-Regular,Menlo,monospace;color:#0b5d3b;line-height:1}.rl li{display:flex;justify-content:space-between;gap:8px;padding:4px 0;font-size:14px}
.rl{list-style:none;padding:0;margin:0}.rl .c{color:#5d746b;font-variant-numeric:tabular-nums}.k{display:inline-block;width:9px;height:9px;border-radius:50%;margin-right:7px;background:#0b5d3b}.k.news{background:#60a5fa}
.foot{max-width:1320px;margin:0 auto;padding:4px 16px 30px;color:#5d746b;font-size:13px}
@media(max-width:1080px){.lay{grid-template-columns:minmax(0,1fr) 280px}.side{order:3;grid-column:1/-1;position:static;columns:3}.side h4{break-after:avoid}}
@media(max-width:760px){.lay{grid-template-columns:1fr}.side{columns:2}.strip .w{gap:12px}.top nav{order:3;flex-basis:100%;overflow-x:auto;flex-wrap:nowrap}}
"""
ROUTES = ("/", "/capture", "/records", "/contests", "/check")
SIDE = [("Investigate", [("#live", "Live investigations"), ("#discoveries", "Discoveries"), ("/investigations.html", "All cases"), ("/hypotheses.html", "Open questions"),
                         ("/flags.html", "Flags"), ("/discrepancies.html", "Discrepancies")]),
        ("Elections", [("#elections", "Election intelligence"), ("/results.html", "Results"), ("/contests", "Contests"), ("/live.html", "Live figures"), ("/irev.html", "INEC result forms"),
                       ("/coverage.html", "Coverage"), ("/register.html", "Voter register totals"), ("/pvc.html", "PVC collection"), ("/unitdir.html", "Polling units"), ("/dates.html", "Key dates")]),
        ("Money", [("#money", "Financial intelligence"), ("/procurement.html", "Procurement"), ("/commitments.html", "Commitments"), ("/announced.html", "Announcements"), ("/disclosures.html", "Disclosures")]),
        ("Evidence", [("#archive", "Evidence archive"), ("/data.html", "Documents"), ("/evidence.html", "Evidence pages"), ("/records", "Public history"), ("/checkpoints.html", "Signed checkpoints"),
                      ("/verify.html", "Verify it yourself"), ("/corrections.html", "Corrections")]),
        ("About", [("/method.html", "Method"), ("/charter.html", "Charter"), ("/legal.html", "Legal basis"), ("/press.html", "Press"), ("/index.html", "All pages")])]
ELECTIONS = (("2027-01-16", "Presidential and National Assembly"), ("2027-02-06", "Governorship and State Assembly"))


def have(d, href):
    """Show a link only when its page exists, so no link on the homepage is dead."""
    if href.startswith("#") or href in ROUTES:
        return True
    if href.startswith("/public/"):
        return os.path.isfile(os.path.join(d, "public", href[len("/public/"):]))
    return href.endswith(".html") and os.path.isfile(os.path.join(d, "site", href.lstrip("/")))


def links(d, items):
    return " &middot; ".join('<a href="%s">%s</a>' % (E(h), E(t)) for h, t in items if have(d, h))


def when(ts):
    t = str(ts or "")
    return (t[:10] + " " + t[11:16] + " UTC") if len(t) >= 16 and t[10] in "T " else t


def _age_minutes(ts):
    import datetime as dt
    try:
        t = dt.datetime.fromisoformat(str(ts).replace("Z", "+00:00"))
        if t.tzinfo is None:
            t = t.replace(tzinfo=dt.timezone.utc)
        return int((dt.datetime.now(dt.timezone.utc) - t).total_seconds() // 60)
    except Exception:
        return None


def _days_to(day):
    import datetime as dt
    lagos = dt.datetime.now(dt.timezone(dt.timedelta(hours=1))).date()
    return (dt.date.fromisoformat(day) - lagos).days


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
    nd = lambda v, label, href=None: num(v, label, href if href and have(d, href) else None)
    w('<!doctype html><html lang="en"><head><meta charset="utf-8"><meta name="viewport" content="width=device-width,initial-scale=1">'
      '<meta http-equiv="refresh" content="120"><title>CivicLens: autonomous investigation of Nigerian public election records</title><style>%s</style></head><body>' % CSS)
    topnav = [("/", "Home"), ("#live", "Investigations"), ("#discoveries", "Discoveries"), ("#elections", "Elections"), ("#money", "Money"), ("#archive", "Archive"),
              ("/method.html", "Method"), ("/verify.html", "Verify")]
    w('<div class="top"><div class="w"><a class="logo" href="/"><i>CL</i>CivicLens</a><nav>%s</nav><a class="btn" href="/capture">+ Submit evidence</a></div></div>'
      % "".join('<a href="%s"%s>%s</a>' % (h, ' class="on"' if h == "/" else "", t) for h, t in topnav if have(d, h)))
    # live metrics strip
    age = _age_minutes(last["finished"]) if last else None
    if age is None:
        pulse = '<span class="dot w8"></span>first pass running'
    elif age <= 25:
        pulse = '<span class="dot"></span>investigator live &middot; last pass %d min ago' % max(age, 0)
    else:
        pulse = '<span class="dot w8"></span>last pass %d min ago' % age
    hosts = _rows(db, "SELECT origin_group AS g, COUNT(*) AS n FROM sources WHERE origin_group IS NOT NULL AND origin_group<>'' GROUP BY origin_group ORDER BY n DESC") if db else []
    docs = act.get("documents_collected", _q(db, "SELECT COUNT(*) FROM versions") if db else 0)
    live_n = len([c for c in cases if c.get("status") in LIVE])
    pl = lambda n, one, many: one if n == 1 else many
    pub_n, runs = act.get("published", 0), act.get("crawler_runs", 0)
    stats = [(docs, pl(docs, "document", "documents"), "#archive"), (len(hosts), pl(len(hosts), "source watched", "sources watched"), "#sources"),
             (live_n, pl(live_n, "open case", "open cases"), "#live"), (pub_n, pl(pub_n, "published finding", "published findings"), "#discoveries"),
             (runs, pl(runs, "crawler pass", "crawler passes"), None)]
    w('<div class="strip"><div class="w"><span class="t">Nigeria 2027</span><span>%s</span>%s<span style="margin-left:auto"><b>%d</b>days to 16 Jan</span></div></div>'
      % (pulse, "".join('<a href="%s"><b>%s</b>%s</a>' % (h, "{:,}".format(v) if isinstance(v, int) else E(str(v)), t) if h else '<span><b>%s</b>%s</span>' % ("{:,}".format(v) if isinstance(v, int) else E(str(v)), t)
                        for v, t, h in stats), max(_days_to(ELECTIONS[0][0]), 0)))
    # three columns: menu, feed, panels
    w('<div class="lay"><aside class="side">')
    for group, items in SIDE:
        shown = [(h, t) for h, t in items if have(d, h)]
        if shown:
            w("<h4>%s</h4>%s" % (E(group), "".join('<a href="%s">%s</a>' % (E(h), E(t)) for h, t in shown)))
    w('</aside><main>')
    w('<div class="card pin"><span class="tag">How it works</span><b>An autonomous investigator of Nigerian public election records.</b> '
      '<p style="margin:6px 0 0">It finds public documents, keeps them, compares them, tests ordinary explanations, verifies, and publishes what documents show, with its work. '
      'It runs whether or not anyone sends anything. %s</p></div>' % ("Last investigation cycle: %s." % E(when(last["finished"])) if last else "The first investigation cycle has not finished yet."))
    # 1 live investigations
    live = [c for c in cases if c.get("status") in LIVE]
    w('<section class="card" id="live"><h2>Live investigations %s</h2>' % ('<a href="/investigations.html">all cases</a>' if have(d, "/investigations.html") else ""))
    if live:
        w("<ul class='feed'>")
        for c in live[:10]:
            w('<li>%s <span class="s">%s</span><div class="m">opened %s &middot; %d evidence item(s) &middot; <a href="/public/investigations.json">full record</a></div></li>'
              % (E(c["question"]), E(STATUS_WORDS.get(c["status"], c["status"])), E(when(c.get("opened"))), len(c.get("evidence") or [])))
        w("</ul><p class='m'>%d %s open. A case is a question, not a finding.</p>" % (len(live), "case is" if len(live) == 1 else "cases are"))
    else:
        w("<p class='m'>No open cases yet. Cases open by themselves when documents disagree or when a promised figure has no later document.</p>")

    # 2 discoveries
    pub = _rows(db, "SELECT at, agent, kind, text FROM agent_published WHERE kind IN (%s) ORDER BY at DESC LIMIT 8" % ",".join("?" * len(DISCOVERY_KINDS)), DISCOVERY_KINDS) if db else []
    w('</section><section class="card" id="discoveries"><h2>Discoveries <a href="/records">public history</a></h2>')
    if pub:
        w("<ul class='feed'>")
        for p in pub:
            w('<li>%s<div class="m">%s &middot; %s &middot; <a href="/records">in the public history</a></div></li>' % (E(p["text"]), E(when(p["at"])), E(p["kind"].replace("_", " "))))
        w("</ul>")
    else:
        w("<p class='m'>Nothing has passed verification yet. Only verified differences are published, each with its sources and arithmetic.</p>")

    # 3 intelligence activity
    w('</section><section class="card" id="activity"><h2>Intelligence activity</h2><div class="grid">')
    w(nd(act.get("crawler_runs", 0), "crawler passes"))
    w(nd(act.get("documents_collected", _q(db, "SELECT COUNT(*) FROM versions") if db else 0), "documents collected", "/data.html"))
    w(nd(act.get("documents_analysed", 0), "documents analysed"))
    w(nd(act.get("statements_extracted", 0), "measurable statements extracted"))
    w(nd(act.get("cases", 0), "investigation cases", "/public/investigations.json"))
    w(nd(act.get("published", 0), "verified and published"))
    w("</div>")

    # 4 election intelligence
    w('</section><section class="card" id="elections"><h2>Election intelligence</h2><div class="grid">')
    if db:
        w(nd(_q(db, "SELECT COUNT(*) FROM discrepancies WHERE status='open'"), "open discrepancies", "/discrepancies.html"))
        w(nd(_q(db, "SELECT COUNT(*) FROM agent_published WHERE agent IN ('crosscheck','collation','sheets','tabulate','audit','news')"), "election checks published", "/records"))
        w(nd(_q(db, "SELECT COUNT(*) FROM captures"), "photos received from polling units"))
        w(nd(_q(db, "SELECT COUNT(*) FROM irev_forms"), "INEC result forms archived", "/irev.html"))
    w("</div><p class='m'>%s (figures only, no call)</p>" % links(d, [("/contests", "Contests"), ("/coverage.html", "Coverage"), ("/live.html", "Live figures"), ("/results.html", "Results")]))

    # 5 financial intelligence
    money = [c for c in cases if c.get("metric") in MONEY]
    w('</section><section class="card" id="money"><h2>Financial intelligence</h2><div class="grid">')
    w(nd(len(money), "money cases (budgets, releases, spending, contracts)"))
    w(nd(_q(db, "SELECT COUNT(*) FROM ocds_releases") if db else 0, "procurement records", "/procurement.html"))
    w(nd(sum(1 for c in money if c.get("origin") == "missing_evidence"), "budgets or promises with no spending document yet"))
    w("</div>")
    if money:
        w("<ul class='feed'>")
        for c in money[:5]:
            w('<li>%s <span class="s %s">%s</span></li>' % (E(c["question"]), E(c.get("status", "")), E(STATUS_WORDS.get(c.get("status"), c.get("status", "")))))
        w("</ul>")

    # 6 evidence archive
    try:
        import merkle
        cps = merkle.checkpoints(d)
    except Exception:
        cps = []
    w('</section><section class="card" id="archive"><h2>Evidence archive</h2><div class="grid">')
    w(nd(len(os.listdir(os.path.join(d, "archive", "objects"))) if os.path.isdir(os.path.join(d, "archive", "objects")) else 0, "archived files (write-once, by fingerprint)"))
    w(nd(len(cps), "signed checkpoints of the history", "/checkpoints.html"))
    w("</div><p class='m'>Every archived document is stored under its SHA-256 fingerprint and never changed. %s</p>"
      % links(d, [("/records", "Public history"), ("/public/changelog.jsonl", "signed history file"), ("/verify.html", "Verify it yourself"), ("/method.html", "Method")]))

    # 7 submit evidence
    w('</section><section class="card" id="submit"><h2>Submit evidence</h2><p>Saw a result form posted at a polling unit or collation centre? Photograph it. No account, no name needed.</p>'
      '<p><a class="cta" href="/capture">Photograph a result form</a></p></section>')
    w("<p class='m'>CivicLens states what public documents show and how it checked them. It does not call results and does not accuse anyone. "
      "Statements are taken only when their sentence and number are printed in an archived document.</p></main>")

    # right column: countdown, sources, latest documents, autonomy test
    w('<aside>')
    w('<div class="card"><h2>Election countdown</h2>')
    for day, name in ELECTIONS:
        n = _days_to(day)
        w('<div style="margin:6px 0 10px"><span class="big">%s</span> <span class="m">%s</span><div>%s &middot; %s</div></div>'
          % (max(n, 0), "days" if n != 1 else "day", E(name), E(day)))
    w('</div>')
    w('<div class="card" id="sources"><h2>Sources watched</h2>')
    if hosts:
        w('<ul class="rl">%s</ul><p class="m" style="margin-bottom:0"><span class="k"></span>official &nbsp; <span class="k news"></span>news and observers (context only, never a source of figures)</p>'
          % "".join('<li><span><span class="k%s"></span>%s</span><span class="c">%s</span></li>'
                    % (" news" if (h["g"] or "").startswith("context:") else "", E((h["g"] or "").replace("context:", "")), "{:,}".format(h["n"])) for h in hosts[:14]))
    else:
        w('<p class="m">The crawler has not archived a document yet.</p>')
    w('</div>')
    latest = _rows(db, "SELECT s.title AS title, s.url AS url, s.origin_group AS g, v.first_seen AS at FROM versions v JOIN sources s ON s.id=v.source_id "
                       "ORDER BY v.first_seen DESC LIMIT 6") if db else []
    w('<div class="card"><h2>Latest documents %s</h2>' % ('<a href="/data.html">all</a>' if have(d, "/data.html") else ""))
    if latest:
        w('<ul class="feed">%s</ul>' % "".join('<li><a href="%s" rel="nofollow noopener">%s</a><div class="m">%s &middot; %s</div></li>'
                                              % (E(x["url"] or "#"), E((x["title"] or x["url"] or "document")[:90]), E((x["g"] or "").replace("context:", "")), E(when(x["at"])))
                                              for x in latest))
    else:
        w('<p class="m">None yet.</p>')
    w('</div>')
    if acc:
        w('<div class="card"><h2>72-hour autonomy test: %s</h2><ul class="rl" style="display:block">' % ("passed" if acc.get("passed") else "not yet passed"))
        for c in acc.get("checks", []):
            w("<li style='display:block'>%s %s<div class='m'>%s</div></li>" % ("&#10003;" if c["passed"] else "&#9711;", E(c["criterion"]), E(c["evidence"])))
        w("</ul></div>")
    w('</aside></div><div class="foot">CivicLens &middot; public records only &middot; every figure links to its archived source &middot; this page refreshes every 2 minutes</div></body></html>')
    if db:
        db.close()
    return "".join(out)
