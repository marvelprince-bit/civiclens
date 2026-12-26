#!/usr/bin/env python3
"""CivicLens public website generator 0.1.

    python civiclens_site.py build DIR [--out DIR/site] [--today YYYY-MM-DD]

Reads DIR/public/feed.json, DIR/public/changelog.jsonl and DIR/public/evidence (written by investigator.py) and writes a
static website: no registration, no third-party requests, no scripts except the Verify page (one script from the site itself), small pages (low-data), one permanent page per finding
that carries its source, date, verification status and limitations, and downloadable data. Host the output folder on any
static host. Rebuild after each investigator run (crawler.py auto does the investigating; run this after it).

Optional DIR/sources.json "site" block: title, tagline, base_url, source_code_url, calendar [{label, date, source, verified}],
highlights [{figure, title, note, source_title, source_url}]. English only for now.
"""
import argparse
import csv
import difflib
import html
import io
import json
import os
import re
import shutil
import sys
import urllib.parse
from datetime import date, datetime

E = html.escape
NAV = [("index.html", "Home"), ("live.html", "Live"), ("others.html", "Reported by others"), ("discrepancies.html", "Discrepancy log"), ("chain.html", "Collation chain"), ("announced.html", "INEC announcements"), ("pulist.html", "Polling unit list"), ("incidents.html", "Incident counts"), ("dates.html", "Key dates"), ("legal.html", "Rules"), ("investigations.html", "Investigations"), ("evidence.html", "Evidence"), ("changes.html", "Changes"), ("alerts.html", "Change alerts"), ("flags.html", "Flags on forms"), ("coverage.html", "Coverage"), ("commitments.html", "Promise tracker"), ("calculate.html", "Verify it yourself"), ("charter.html", "Charter"), ("rules_settings.html", "Settings and changes"), ("checkpoints.html", "Signed checkpoints"), ("crosschecks.html", "Cross-checks"), ("hypotheses.html", "Questions asked"), ("unitdir.html", "Polling unit lists"), ("procurement.html", "Public contracts"), ("named.html", "Named in reports"), ("election_night.html", "Election night"), ("notice.html", "Every sheet will be checked"), ("media.html", "Released photos and videos"), ("ai_checks.html", "AI-proposed checks"),
       ("register.html", "Register"), ("results.html", "Results"), ("pvc.html", "PVC tables"), ("irev.html", "IReV forms"), ("submissions.html", "Submitted evidence"), ("press.html", "Press"), ("disclosures.html", "Disclosures"), ("verify.html", "Verify"), ("corrections.html", "Corrections and responses"),
       ("method.html", "Method"), ("data.html", "Data")]
LEDGER_KINDS = {"media_released", "media_withdrawn", "named_new", "named_changed", "named_loaded", "ai_check_differs", "rule_changed", "correction", "reply", "upgraded", "downgraded", "superseded", "source_changed", "version_archived", "new_document",
                "private_data_quarantined", "redirect_followed", "redirect_refused", "fetch_failed", "unreadable", "released", "release", "result_changed", "results_updated", "triage", "forms_read", "figures_confirmed", "discrepancy_logged", "evidence_bundle_made", "others_loaded", "others_changed", "press_posted", "press_withdrawn", "evidence_received", "evidence_published", "evidence_reviewed",
                "pulist_loaded", "pulist_changed", "declaration_recorded", "declaration_changed", "declaration_loaded", "legal_new", "legal_changed", "legal_loaded", "dates_new", "dates_changed", "dates_loaded", "incidents_new", "incidents_changed", "incidents_loaded", "lang_reviewed", "disclosure_requested", "disclosure_released", "disclosure_declined"}
CSS = ("body{font:17px/1.55 system-ui,sans-serif;max-width:860px;margin:0 auto;padding:12px 14px 40px;color:#1d302d;background:#f6f7f4}"
       "nav a{margin-right:12px;white-space:nowrap}header{border-bottom:1px solid #d5ddd6;margin-bottom:14px;padding-bottom:6px}"
       "h1{font-size:26px;margin:10px 0}h2{font-size:20px;margin:26px 0 6px}article,.box{border:1px solid #d5ddd6;background:#fff;"
       "border-radius:8px;padding:10px 14px;margin:10px 0}small,.m{color:#566a62}table{border-collapse:collapse;width:100%}"
       "td,th{border-bottom:1px solid #e3e8e3;padding:4px 6px;text-align:left;vertical-align:top;font-size:15px;overflow-wrap:anywhere}.w{overflow-x:auto}"
       ".b{font:700 12px system-ui;padding:2px 8px;border-radius:99px;border:1px solid}.established{color:#14532d;background:#dcfce7}"
       ".preliminary{color:#78350f;background:#fef3c7}.audit{color:#1e3a5f;background:#e0ecfb}.plan{color:#444;background:#eee}"
       "textarea{width:100%;min-height:200px;box-sizing:border-box;font:15px system-ui}code,pre{background:#eef1ee;padding:2px 5px;overflow:auto}pre{white-space:pre-wrap;overflow-wrap:anywhere}.n{white-space:nowrap}"
       ".ok{color:#14532d;font-weight:700}.bad{color:#991b1b;font-weight:700}.warn{color:#78350f}.mono{font:13px ui-monospace,monospace;overflow-wrap:anywhere}"
       ".del{background:#fde8e8;padding:1px 4px}.add{background:#e6f6ea;padding:1px 4px}.ln{color:#566a62;font-size:12px}"
       ".row{margin:8px 0}.track{position:relative;height:16px;background:#eef1ee;border-radius:3px}.bar{position:absolute;top:0;height:16px;background:#2f6f5a;min-width:3px}"
       ".bar.up{background:#2f6f5a}.bar.down{background:#8a4b2a}.bar.gap{background:repeating-linear-gradient(45deg,#c89455,#c89455 4px,#f3e3c8 4px,#f3e3c8 8px)}"
       ".bar.tot{background:#8aa89c}.lab{font-size:15px}.amt{font-weight:700}input[type=text]{width:100%;box-sizing:border-box;padding:8px;font:14px ui-monospace,monospace}"
       ".lg{margin-left:10px;font-size:15px}.lg a{margin-right:8px}@media(max-width:640px){nav{display:flex;gap:0 14px;overflow-x:auto;white-space:nowrap;padding-bottom:8px;-webkit-overflow-scrolling:touch}nav a{margin:0}}"
       "button{padding:8px 14px;font:inherit}.share a{display:inline-block;background:#1b6b4a;color:#fff;padding:8px 14px;border-radius:6px;text-decoration:none;margin:4px 0}")


def money(n):
    return "{:,}".format(n)


def day(ts):
    return (ts or "")[:10]


def safe_url(u):
    return u if isinstance(u, str) and u.startswith(("http://", "https://")) else None


LANGS = (("ha", "Hausa"), ("yo", "Yorùbá"), ("ig", "Igbo"), ("pcm", "Pidgin"))


def wrap(title, desc, body, root="", base_url="", path="", site_title="CivicLens", script=None, lang="en"):
    nav = " ".join('<a href="%s%s">%s</a>' % (root, h, E(t)) for h, t in NAV)
    lg = " ".join('<a href="%s%s.html" hreflang="%s" lang="%s">%s</a>' % (root, c, c, c, n) for c, n in LANGS)
    canon = '<link rel="canonical" href="%s">' % E(base_url.rstrip("/") + "/" + path, quote=True) if base_url else ""
    csp = ("default-src 'none'; style-src 'unsafe-inline'; base-uri 'none'; form-action 'none'" +
           ("; script-src 'self'; connect-src 'self'" if script else ""))
    tag = '<script src="%s"></script>' % E(script, quote=True) if script else ""
    return ("<!doctype html><html lang=%s><meta charset=utf-8><meta http-equiv=Content-Security-Policy content=\"%s\">"
            "<meta name=viewport content='width=device-width,initial-scale=1'>"
            "<title>%s</title><meta name=description content=\"%s\"><meta property=og:title content=\"%s\"><meta property=og:description content=\"%s\">"
            "<meta property=og:type content=article>%s<style>%s</style><header><b>%s</b> <span class=lg>%s</span><br><nav>%s</nav></header>%s"
            "<footer><p class=m><small>CivicLens publishes what public documents contain. It does not accuse anyone and does not decide why "
            "figures differ. No account is needed. Pages load no third-party resources and no scripts, except the Verify and Live pages, each of which runs one script "
            "from this site (Verify runs on your own device and uploads nothing; Live only reads the public numbers file on this site).</small></p></footer>%s</html>") % (
        E(lang, quote=True), E(csp, quote=True), E(title), E(desc, quote=True), E(title, quote=True), E(desc, quote=True), canon, CSS, E(site_title), lg, nav, body, tag)


def badge(level):
    return '<span class="b %s">%s</span>' % (E(level), E(level.upper())) if level else ""


STATUS = {
    "established": "Checked by recomputation from archived documents. Not endorsed by any official body.",
    "preliminary": "Not yet confirmed by a second independent source. Treat as a lead to check, not a settled fact.",
    "audit": "Output of automatic checks on supplied data. Flags are review items, not conclusions.",
}


def reproduce(f):
    ops, v = f.get("operands", []), f.get("values", {})
    rows, code = [], ""
    if f["kind"] == "eq" and len(ops) >= 2:
        parts = ops[1:]
        rows = ["%s (reported): %s" % (ops[0]["label"], money(v["left"])),
                "%s: %s" % (" plus ".join(o["label"] for o in parts), " + ".join(money(o["value"]) for o in parts) + " = " + money(v["right"])),
                "Difference: %s - %s = %s" % (money(v["left"]), money(v["right"]), money(v["difference"]))]
        code = "print(%d - (%s))" % (v["left"], " + ".join(str(o["value"]) for o in parts))
    elif f["kind"] == "le" and len(ops) >= 2:
        rows = ["%s: %s" % (ops[0]["label"], money(v["left"])), "%s: %s" % (ops[1]["label"], money(v["right"])),
                "Check: %s - %s = %s. The check passes when this is zero or negative." % (
                    money(v["left"]), money(v["right"]), money(v["left"] - v["right"]))]
        code = "print(%d - %d)" % (v["left"], v["right"])
    elif f["kind"] == "conflict":
        rep = v.get("reported", [])
        rows = ["Values found: " + ", ".join(money(x) for x in rep), "Difference: %s - %s = %s" % (money(max(rep)), money(min(rep)), money(v["difference"]))]
        code = "print(%d - %d)" % (max(rep), min(rep))
    elif f["kind"] == "audit":
        rows = ["Report checksum (SHA-256): " + str(v.get("report_sha256", ""))]
    return rows, code


def share_text(f, url, ops_dates):
    lvl = f.get("evidence_level", "")
    srcs = "; ".join(sorted({"%s (archived %s, SHA-256 %s)" % (o["source_title"] or o["source_id"], ops_dates.get(o["source_id"], "date n/a"),
                                                            o["source_sha256"][:10]) for o in f.get("operands", [])})) or "see page"
    limit = (f.get("alternative_explanations") or ["Figures may reflect different dates or definitions."])[0]
    return ("CivicLens (%s): %s Source: %s. Status: %s Limits: %s Evidence and calculation: %s") % (
        lvl or "finding", f["statement"], srcs, STATUS.get(lvl, "").split(".")[0] + ".", limit, url)


def finding_page(f, site, feed, src_dates):
    base = site.get("base_url", "")
    rel = "f/%s.html" % f["id"]
    url = (base.rstrip("/") + "/" + rel) if base else rel
    lvl = f.get("evidence_level", "")
    rows, code = reproduce(f)
    text = share_text(f, url, src_dates)
    wa = "https://wa.me/?text=" + urllib.parse.quote(text)
    ops = "".join("<tr><td>%s</td><td>%s</td><td><a href=\"../%s\">archived copy</a><br><small>SHA-256 %s</small><br><a href=\"../verify.html#%s\">check a file you downloaded</a>%s</td><td><small>%s<br>%s</small></td></tr>" % (
        E(o["label"]), money(o["value"]), E(o["evidence_path"], quote=True), E(o["source_sha256"]), E(o["source_sha256"], quote=True),
        ('<br><a href="%s">source page</a>' % E(safe_url(o["url"]), quote=True)) if safe_url(o.get("url")) else "",
        E(o["locator"]), E(o["excerpt"])) for o in f.get("operands", []))
    hist = "".join("<li><small>%s</small> %s: %s <small>(%s)</small></li>" % (E(h["ts"]), E(h["kind"]), E(h["text"]), E(h["author"])) for h in f["history"])
    body = ("<p><a href=\"../investigations.html\">All investigations</a></p><h1>%s %s</h1><p>%s</p>"
            "<div class=box><b>Before you share this</b><ul><li><b>Verification status:</b> %s</li><li><b>First published:</b> %s. Last checked %s.</li>"
            "<li><b>Source:</b> %s</li><li><b>Limitations:</b> %s</li></ul></div>"
            "<div class=share><a href=\"%s\">Share on WhatsApp</a></div><p><small>Copy this text to share anywhere. It keeps the source, date, status and limits with the claim.</small></p>"
            "<textarea readonly>%s</textarea>"
            "<h2>Reproduce the calculation</h2>%s%s"
            "<h2>Evidence</h2><div class=w><table><tr><th>Figure</th><th>Value</th><th>Original</th><th>Where found</th></tr>%s</table></div>"
            "<h2>Other explanations to rule out</h2><ul>%s</ul><h2>Evidence still needed</h2><ul>%s</ul><h2>History</h2><ul>%s</ul>"
            "<p><small>Machine-readable: <a href=\"%s.json\">%s.json</a></small></p>") % (
        badge(lvl), E(f["title"]), E(f["statement"]), E(STATUS.get(lvl, "")), E(day(f["first_published"])), E(day(f["last_checked"])),
        E("; ".join(sorted({"%s, archived %s" % (o["source_title"] or o["source_id"], src_dates.get(o["source_id"], "date n/a")) for o in f.get("operands", [])})) or "an imported audit report"),
        E(" ".join(f.get("alternative_explanations", [])[:2]) + " Figures were read automatically from the document; check them against the original."), E(wa, quote=True), E(text),
        "<ol>%s</ol>" % "".join("<li>%s</li>" % E(r) for r in rows) if rows else "",
        ("<p>Check it yourself in any Python or on a calculator:</p><pre>%s</pre>" % E(code)) if code else "",
        ops or "<tr><td colspan=4>Imported audit report.</td></tr>",
        "".join("<li>%s</li>" % E(a) for a in f.get("alternative_explanations", [])),
        "".join("<li>%s</li>" % E(a) for a in f.get("evidence_needed", [])), hist or "<li>none</li>", E(f["id"]), E(f["id"]))
    return rel, wrap("%s: %s" % (lvl or "Finding", f["title"]), f["statement"], body.replace('href="../', 'href="../'), "../", base, rel, site.get("title", "CivicLens"))


# ---------------------------------------------------------------- time machine
MAX_DIFF_LINES = 6000
SHOW_LINES = 120


def _norm_lines(text):
    return [x for x in (" ".join(l.split()) for l in text.splitlines()) if x]


def _version_path(d, v):
    ext = os.path.splitext(v.get("evidence_path", ""))[1]
    for base in (os.path.join(d, "archive", "objects"), os.path.join(d, "public", "evidence")):
        p = os.path.join(base, v["sha256"] + ext)
        if os.path.exists(p):
            return p
    return None


def _figures(inv, text):
    out = {}
    for c in inv.extract_claims(text):
        if c["confidence"] == "high":
            out.setdefault(c["metric"], set()).add(c["value"])
    return out


def compare_versions(d, old, new):
    """Returns dict(figures=[(metric, removed, added)], removed=[(line, text)], added=[...], note) or note only."""
    try:
        import investigator as inv
        import privacy
    except ImportError:
        return {"note": "The comparison tools were not available when this page was built. Compare the two archived copies directly."}
    po, pn = _version_path(d, old), _version_path(d, new)
    if not po or not pn:
        return {"note": "One of the two archived copies is not on this site, so the text cannot be compared here."}
    to, tn = inv.read_text(po), inv.read_text(pn)
    if to is None or tn is None:
        return {"note": "The text of this document type cannot be read automatically (a scanned image, or a tool is missing). The fingerprints differ, so the bytes differ. Compare the two archived copies."}
    res = {"figures": [], "removed": [], "added": [], "note": ""}
    fo, fn = _figures(inv, to), _figures(inv, tn)
    for m in sorted(set(fo) | set(fn)):
        if fo.get(m, set()) != fn.get(m, set()):
            res["figures"].append((m.replace("_", " "), sorted(fo.get(m, set()) - fn.get(m, set())), sorted(fn.get(m, set()) - fo.get(m, set()))))
    a, b = _norm_lines(to), _norm_lines(tn)
    if len(a) > MAX_DIFF_LINES or len(b) > MAX_DIFF_LINES:
        res["note"] = "The document is too long to compare line by line here. The figures that changed are listed above; compare the archived copies for the rest."
        return res
    for tag, i1, i2, j1, j2 in difflib.SequenceMatcher(None, a, b, autojunk=False).get_opcodes():
        if tag in ("replace", "delete"):
            res["removed"] += [(k + 1, privacy.redact(a[k])) for k in range(i1, i2)]
        if tag in ("replace", "insert"):
            res["added"] += [(k + 1, privacy.redact(b[k])) for k in range(j1, j2)]
    return res


def _slug(s):
    return re.sub(r"[^A-Za-z0-9._-]", "_", s)[:80] or "source"


def changes_pages(d, feed, site, base, title):
    pages, rows = {}, ""
    for s in feed["sources"]:
        if s.get("tier") == "context":
            continue
        vers = sorted(s.get("versions", []), key=lambda v: v["first_seen"])
        if len(vers) < 2:
            continue
        slug = _slug(s["id"])
        rel = "changes/%s.html" % slug
        sect = ""
        for old, new in reversed(list(zip(vers, vers[1:]))):
            r = compare_versions(d, old, new)
            fig = "".join("<tr><td class=n>%s</td><td>%s</td><td>%s</td></tr>" % (
                E(m), E(", ".join(money(x) for x in rem) or "none"), E(", ".join(money(x) for x in add) or "none")) for m, rem, add in r.get("figures", []))
            sect += ("<h2>Changed between %s and %s</h2><p class=mono>Before: %s<br>After: %s</p>" % (E(day(old["first_seen"])), E(day(new["first_seen"])), E(old["sha256"]), E(new["sha256"])))
            if fig:
                sect += "<h3>Figures that changed</h3><div class=w><table><tr><th>Figure</th><th>Only in the earlier copy</th><th>Only in the later copy</th></tr>%s</table></div>" % fig
            elif "figures" in r:
                sect += "<p>No change in the figures the system reads automatically.</p>"
            for key, label, cls in (("removed", "Text only in the earlier copy", "del"), ("added", "Text only in the later copy", "add")):
                items = r.get(key, [])
                if items:
                    sect += "<h3>%s (%d %s)</h3>%s" % (label, len(items), "line" if len(items) == 1 else "lines", "".join(
                        "<div class=row><span class=ln>line %d</span> <span class=%s>%s</span></div>" % (n, cls, E(t[:300])) for n, t in items[:SHOW_LINES]))
                    if len(items) > SHOW_LINES:
                        sect += "<p><small>%d more lines not shown. Compare the archived copies.</small></p>" % (len(items) - SHOW_LINES)
            if r.get("note"):
                sect += "<p class=warn>%s</p>" % E(r["note"])
            sect += "<p><a href=\"../%s\">Earlier copy</a> | <a href=\"../%s\">Later copy</a> | <a href=\"../verify.html#%s\">Check a file you hold</a></p>" % (
                E(old["evidence_path"], quote=True), E(new["evidence_path"], quote=True), E(new["sha256"]))
        body = ("<p><a href=\"../changes.html\">All changes</a></p><h1>%s: %d versions seen</h1><p>Every version is kept. This page shows what differs between "
                "them, as the documents state it. It does not say who changed what or why. A page that is rebuilt (a date, a menu) can show small changes that do not matter.</p>%s") % (
            E(s["title"] or s["id"]), len(vers), sect)
        pages[rel] = wrap("Changes: " + (s["title"] or s["id"]), "What changed between archived versions.", body, "../", base, rel, title)
        rows += "<tr><td><a href=\"%s\">%s</a></td><td>%d</td><td>%s</td></tr>" % (E(rel, quote=True), E(s["title"] or s["id"]), len(vers), E(day(vers[-1]["first_seen"])))
    seen_once = sum(1 for s in feed["sources"] if len(s.get("versions", [])) == 1)
    idx = ("<h1>Document time machine</h1><p>The system re-fetches each public document and keeps every version it sees. When a document changes after it was first archived, "
           "the difference is shown here, with both copies and their fingerprints. Nothing is overwritten.</p>%s<p><small>%d document(s) have been seen once and have not changed.</small></p>") % (
        ("<div class=w><table><tr><th>Document</th><th>Versions</th><th>Latest change seen</th></tr>%s</table></div>" % rows) if rows
        else "<p><b>No document has changed since it was first archived.</b> This page fills in automatically if one does.</p>", seen_once)
    pages["changes.html"] = wrap("Changes", "Differences between archived versions of public documents.", idx, "", base, "changes.html", title)
    return pages


# ---------------------------------------------------------------- verify page
def verify_page(base, title):
    body = ("<h1>Verify</h1><p>Do not take our word for it. Both checks below run on your own device. Nothing you choose is uploaded.</p>"
            "<h2>1. Is this the same document?</h2><p>Choose a document you downloaded yourself, for example from INEC's website. The page calculates its fingerprint (SHA-256) and "
            "looks for it in the archive. A match means the file is byte for byte the same as the one CivicLens holds.</p>"
            "<p><input type=file id=fp-file></p><p>Or paste a fingerprint:</p><p><input type=text id=fp-hash placeholder=\"64 characters\" autocomplete=off spellcheck=false></p>"
            "<p><button id=fp-go type=button>Look it up</button></p><div id=fp-result class=box role=status aria-live=polite>No file chosen yet.</div>"
            "<h2>2. Has the history been changed?</h2><p>Every entry in the public history carries the fingerprint of the one before it, and each release is recorded with a fingerprint of everything published. "
            "Changing or deleting an old entry breaks the chain. To catch a rewrite that recalculates the chain, keep a copy of <a href=\"data/anchors.txt\">anchors.txt</a> somewhere we do not control, "
            "and choose that copy here later.</p><p>Optional: your own saved copy of anchors.txt <input type=file id=ch-anchors></p>"
            "<p><button id=ch-go type=button>Check the published history</button></p><div id=ch-result class=box role=status aria-live=polite>Not checked yet.</div>"
            "<p><small>Prefer a command line? <code>python verify_chain.py changelog.jsonl anchors.txt known_breaks.json</code> does the same check. The rule is one line: "
            "hash = SHA-256 of the previous hash, a new line, and the entry without its hash fields, written as JSON with sorted keys.</small></p>"
            "<noscript><p class=warn>This page needs scripts to run the checks on your device. You can compare fingerprints by eye with the Evidence page.</p></noscript>")
    return wrap("Verify", "Check a document or the public history on your own device.", body, "", base, "verify.html", title, script="verify.js")


# ---------------------------------------------------------------- register watch
def _is_int(v):
    return isinstance(v, int) and not isinstance(v, bool)


def register_page(cfg, feed, base, title):
    head = "<h1>Voter register watch</h1>"
    if not isinstance(cfg, dict) or not _is_int((cfg.get("start") or {}).get("value")):
        body = (head + "<p>This page starts when INEC publishes the final register and the figures are archived. It will show the register as a roll-forward: "
                "the 2023 register, the changes since, and the reported total, with anything that does not add up shown as a labelled difference. "
                "Nothing is shown until the figures can be traced to a document.</p>")
        return wrap("Voter register watch", "Register roll-forward, shown when the final register is published.", body, "", base, "register.html", title)
    srcs = {x["id"]: x for x in feed["sources"]}

    def prov(x):
        s = srcs.get(x.get("source_id"))
        if s and s.get("sha256"):
            return '<span class="b established">ARCHIVED</span> <small><a href="verify.html#%s">SHA-256 %s</a></small>' % (E(s["sha256"], quote=True), E(s["sha256"][:12])), True
        url = safe_url(x.get("source_url"))
        lab = E(x.get("source_title") or "source")
        return '<span class="b preliminary">NOT ARCHIVED</span> ' + (('<a href="%s">%s</a>' % (E(url, quote=True), lab)) if url else lab), False

    start = cfg["start"]
    steps = [x for x in cfg.get("steps", []) if isinstance(x, dict) and (x.get("value") is None or _is_int(x.get("value")))]
    total = cfg.get("reported_total") if _is_int((cfg.get("reported_total") or {}).get("value")) else None
    rows, levels, allarch, dates = [], [], True, set()
    level = start["value"]
    p, a = prov(start)
    allarch &= a
    if start.get("date"):
        dates.add(start["date"])
    rows.append(("tot", start.get("label", "Start"), start["value"], level, p, start.get("date", ""), None))
    levels.append(level)
    unknown = []
    for x in steps:
        p, a = prov(x)
        if x.get("date"):
            dates.add(x["date"])
        if x["value"] is None:
            unknown.append(x.get("label", "step"))
            rows.append(("unknown", x.get("label", "Step"), None, level, '<span class="b plan">NOT YET PUBLISHED</span>', x.get("date", ""), x.get("note")))
            continue
        allarch &= a
        prev = level
        level += x["value"]
        levels.append(level)
        rows.append(("up" if x["value"] >= 0 else "down", x.get("label", "Step"), x["value"], level, p, x.get("date", ""), (prev, level, x.get("note"))))
    expected = level
    rows.append(("tot", "Expected total from the steps above", None, expected, "", "", None))
    residual = None
    if total:
        p, a = prov(total)
        allarch &= a
        if total.get("date"):
            dates.add(total["date"])
        residual = total["value"] - expected
        levels += [total["value"], expected]
        rows.append(("tot", total.get("label", "Reported total"), total["value"], total["value"], p, total.get("date", ""), None))
        rows.append(("gap", "Difference not explained by the steps above", residual, total["value"], "", "", None))
    lo, hi = min(levels), max(levels)
    pad = max(1, (hi - lo)) * 0.15 if hi != lo else abs(hi) * 0.001 + 1
    lo, hi = lo - pad, hi + pad

    def pos(v):
        return (v - lo) / (hi - lo) * 100.0
    out = ""
    prev_level = start["value"]
    for kind, label, amount, lvl, prov_html, dt, extra in rows:
        if kind in ("up", "down") and extra:
            a0, a1 = min(extra[0], extra[1]), max(extra[0], extra[1])
            left, width = pos(a0), max(pos(a1) - pos(a0), 0.6)
            amt = ("+" if amount >= 0 else "-") + money(abs(amount))
        elif kind == "gap":
            a0, a1 = min(expected, total["value"]), max(expected, total["value"])
            left, width = pos(a0), max(pos(a1) - pos(a0), 0.6)
            amt = "0" if amount == 0 else ("+" if amount >= 0 else "-") + money(abs(amount))
        elif kind == "unknown":
            left, width, amt = pos(lvl), 0, "unknown"
        else:
            left, width = 0, pos(lvl)
            amt = money(amount if amount is not None else lvl)
        out += ("<div class=row><div class=lab>%s <span class=amt>%s</span></div><div class=track><div class=\"bar %s\" style=\"left:%.2f%%;width:%.2f%%\"></div></div>"
                "<small>%s %s</small></div>") % (E(label), E(amt), kind if kind != "unknown" else "gap", left, width, prov_html, E(dt))
    def cell(kind, amount):
        if kind == "unknown":
            return "unknown"
        if amount is None:
            return ""
        if kind == "tot":
            return money(amount)
        return "0" if amount == 0 else ("+" if amount > 0 else "-") + money(abs(amount))
    trows = "".join("<tr><td>%s</td><td class=n>%s</td><td class=n>%s</td><td>%s %s</td></tr>" % (
        E(label), E(cell(kind, amount)), money(lvl) if kind != "unknown" else "", prov_html, E(dt)) for kind, label, amount, lvl, prov_html, dt, _ in rows)
    warns = []
    if len(dates) > 1:
        warns.append("The figures are dated differently (%s). A gap between figures from different dates is expected when records are removed or added in between." % ", ".join(sorted(dates)))
    if unknown:
        warns.append("Not yet published: %s. Until they are, any difference below may reflect them." % "; ".join(unknown))
    if not allarch:
        warns.append("At least one figure is not archived here as a document with a fingerprint. Treat this page as preliminary.")
    warns.append("A difference is not an error and does not point to anyone. It shows only what the published steps do not account for.")
    code = ""
    if total:
        expr = "%d" % start["value"] + "".join(" %s %d" % ("+" if x["value"] >= 0 else "-", abs(x["value"])) for x in steps if x["value"] is not None)
        code = "print(%d - (%s))" % (total["value"], expr)
    status = "Built only from archived documents." if allarch else "Preliminary."
    body = (head + "<p><b>%s</b> %s</p><p>%s</p>%s<div class=box>%s</div>%s%s<h2>Table</h2><div class=w><table><tr><th>Step</th><th>Amount</th><th>Running total</th><th>Source</th></tr>%s</table></div>"
            "<p><small>Bars are drawn on a scale from %s to %s, not from zero, so that differences are visible.</small></p>") % (
        E(status), E(cfg.get("title", "How the register changed, step by step.")),
        "Start from the last final register, add and subtract each published change, and compare with the reported total. " if total else "Waiting for a reported total.",
        out, "<ul>%s</ul>" % "".join("<li>%s</li>" % E(w) for w in warns),
        ("<h2>Check it yourself</h2><pre>%s</pre>" % E(code)) if code else "", "", trows, E(money(int(lo))), E(money(int(hi))))
    return wrap("Voter register watch", "Register roll-forward with sources and any unexplained difference.", body, "", base, "register.html", title)


# ---------------------------------------------------------------- results (numbers only)
NOT_A_RESULT = ("These are totals of the polling unit result forms that INEC has published so far. They are not official results and not a projection. "
                "Places publish at different times, so partial totals from different places cannot be compared as if they were complete. "
                "Parties are listed in alphabetical order. The published form is the primary record: open it and check.")


def _slugs(names):
    import hashlib
    base = {n: re.sub(r"[^a-z0-9]+", "-", n.lower()).strip("-")[:60] or "x" for n in names}
    cnt = {}
    for b in base.values():
        cnt[b] = cnt.get(b, 0) + 1
    return {n: (b if cnt[b] == 1 else b + "-" + hashlib.sha1(n.encode("utf-8")).hexdigest()[:5]) for n, b in base.items()}


def _agg(units):
    units = [u for u in units if not u.get("withdrawn")]
    a = {"units": len(units), "registered": 0, "accredited": 0, "valid": 0, "rejected": 0, "parties": {}, "flagged": 0}
    for u in units:
        for k in ("registered", "accredited", "valid", "rejected"):
            a[k] += u[k] or 0
        for p, v in u["parties"].items():
            a["parties"][p] = a["parties"].get(p, 0) + v
        if u["status"] == "differs":
            a["flagged"] += 1
    return a


def _num(n):
    return money(n)


def _diffs(a, b):
    out = []
    for k in ("registered", "accredited", "valid", "rejected", "votes_cast"):
        if a[k] != b[k]:
            out.append("%s %s to %s" % (k.replace("_", " "), "none" if a[k] is None else money(a[k]), "none" if b[k] is None else money(b[k])))
    for p in sorted(set(a["parties"]) | set(b["parties"])):
        if a["parties"].get(p) != b["parties"].get(p):
            out.append("%s %s to %s" % (p, money(a["parties"][p]) if p in a["parties"] else "none", money(b["parties"][p]) if p in b["parties"] else "none"))
    if a["form_url"] != b["form_url"]:
        out.append("the form link changed")
    elif a["form_sha256"] != b["form_sha256"]:
        out.append("the published form file itself changed")
    return out


def _coverage(published, expected):
    if expected and expected > 0:
        return "%s of %s (%.1f%%)" % (money(published), money(expected), 100.0 * published / expected)
    return "%s published" % money(published)


def _party_cells(parties, plist):
    return "".join("<td class=n>%s</td>" % (money(parties[p]) if p in parties else "") for p in plist)


def _group_table(first, rows, plist, expected=None):
    """rows: [(label_html, agg_dict, expected_units)] in the order given (alphabetical by name, never by votes)."""
    head = ("<tr><th>%s</th><th>Units published</th><th>Registered (these units)</th><th>Accredited</th><th>Valid</th><th>Rejected</th>%s"
            "<th>Forms not adding up</th></tr>") % (first, "".join("<th>%s</th>" % E(p) for p in plist))
    body = ""
    for label, a, exp in rows:
        body += ("<tr><td>%s</td><td class=n>%s</td><td class=n>%s</td><td class=n>%s</td><td class=n>%s</td><td class=n>%s</td>%s<td class=n>%s</td></tr>") % (
            label, E(_coverage(a["units"], exp)), _num(a["registered"]), _num(a["accredited"]), _num(a["valid"]), _num(a["rejected"]),
            _party_cells(a["parties"], plist), _num(a["flagged"]))
    return "<div class=w><table>%s%s</table></div>" % (head, body)


def pvc_page(d, base, title):
    try:
        import pvc
        docs = pvc.read_summary(d)
    except ImportError:
        docs = []
    cards = "" if docs else "<p>No PVC collection tables have been read yet.</p>"
    for x in docs:
        pt = (x["p_registered"], x["p_collected"], x["p_uncollected"])
        have = all(v is not None for v in pt)
        sums = (x["registered"], x["collected"], x["uncollected"])
        if not have:
            rec = "<p>This document prints no total line, so no comparison is made.</p>"
        elif pt == sums:
            rec = "<p class=ok>The sum of the rows equals the total printed in the document.</p>"
        else:
            diff = tuple(a - b for a, b in zip(sums, pt))
            rec = ("<p class=warn>The sum of the rows differs from the total printed in the document by (registered, collected, uncollected) %s.</p>"
                   % E(", ".join("%+d" % v if v else "0" for v in diff)))
        fl = "".join("<tr><td class=mono>%s</td><td>%s</td><td class=n>%s</td><td class=n>%s</td><td class=n>%s</td><td class=n>%s</td></tr>" % (
            E(r["code"]), E(r["location"]), money(r["registered"]), money(r["collected"]), money(r["uncollected"]),
            money(r["collected"] + r["uncollected"])) for r in x["flagged"])
        flt = ("<h3>Rows where collected plus uncollected does not equal registered (%d)</h3><div class=w><table><tr><th>Code</th><th>Location as printed</th><th>Registered</th>"
               "<th>Collected</th><th>Uncollected</th><th>Collected plus uncollected</th></tr>%s</table></div><p><small>These are the figures as printed in the document. "
               "Open the original and check the row. This does not say why the figures differ.</small></p>" % (len(x["flagged"]), fl)) if x["flagged"] else "<p class=ok>Every row adds up.</p>"
        cards += ("<article><h2>%s</h2><p><a href=\"%s\">Original on INEC's site</a> · <a href=\"data/pvc/%s\">rows as CSV</a> · "
                  "<a href=\"verify.html#%s\">check the file fingerprint</a></p><p class=mono>SHA-256 %s</p>"
                  "<div class=w><table><tr><th></th><th>Registered</th><th>Collected</th><th>Uncollected</th></tr>"
                  "<tr><td>Sum of %s rows</td><td class=n>%s</td><td class=n>%s</td><td class=n>%s</td></tr>%s</table></div>%s%s</article>") % (
            E(x["title"] or x["url"]), E(safe_url(x["url"]), quote=True), E(x["csv"], quote=True), E(x["sha256"], quote=True), E(x["sha256"]), money(x["rows"]),
            money(x["registered"]), money(x["collected"]), money(x["uncollected"]),
            ("<tr><td>Total printed in the document</td><td class=n>%s</td><td class=n>%s</td><td class=n>%s</td></tr>" % tuple(money(v) for v in pt)) if have else "", rec, flt)
    try:
        rc = pvc.registered_changes(d)
    except Exception:
        rc = []
    rc_rows = "".join("<tr><td class=mono>%s</td><td>%s</td><td>%s</td><td class=n>%s</td></tr>" % (
        E(x["code"]), E(x["location"]), "<br>".join("%s: %s (%s)" % (money(o["registered"]), E(os.path.basename(o["url"])), E(o["seen_at"][:10])) for o in x["observations"]),
        E("%+d" % x["change"])) for x in rc[:300])
    rc_html = ("<h2>Polling units whose registered count differs between documents (%d)</h2><p><small>Registers change over time, so a difference between two dates is not by itself "
               "a problem. This lists every place where two INEC documents print a different registered number for the same unit code, in the same way for every place%s.</small></p>%s") % (
        len(rc), ("; the first 300 are shown" if len(rc) > 300 else ""),
        ("<div class=w><table><tr><th>Code</th><th>Location</th><th>Registered, by document</th><th>Change</th></tr>%s</table></div>" % rc_rows) if rc else
        "<p>None so far. Only unit codes that appear in two or more documents can be compared.</p>")
    body = ("<h1>PVC collection tables published by INEC</h1><div class=box>These are INEC's own polling unit tables of registered voters and collected permanent voter cards. "
            "Rows are read from the PDF by fixed rules. The same check is run on every row in every place: collected plus uncollected must equal registered, and any printed percentage must "
            "match. Nothing here is a result, a call or a claim about anyone. The original document is the record: open it and check.</div>" + cards + rc_html)
    return {"pvc.html": wrap("PVC tables", "INEC polling unit PVC collection tables and their arithmetic checks.", body, "", base, "pvc.html", title)}


def irev_page(d, base, title):
    try:
        import irev
        data = irev.read_forms(d)
    except Exception:
        data = {}
    if not data:
        body = ("<h1>Result forms listed by INEC's portal</h1><div class=box>No form listing has been recorded yet. The collector opens INEC's public result pages from election day; as each ward's "
                "polling unit list arrives, every unit, form link and upload time appears on this page.</div>")
        return {"irev.html": wrap("IReV forms", "Result forms INEC's portal lists for each polling unit.", body, "", base, "irev.html", title)}
    out = ""
    for el in sorted(data):
        x = data[el]
        units = x["units"]
        c = x["checks"]
        n_form = sum(1 for u in units if u["form_url"])
        n_kept = sum(1 for u in units if u["form_sha256"])
        ups = sorted(u["uploaded_at"] for u in units if u["uploaded_at"])
        rng = ("%s to %s" % (E(ups[0][:19].replace("T", " ")), E(ups[-1][:19].replace("T", " ")))) if ups else "not stated"

        def group(items, label):
            if not items:
                return "<p class=ok>None.</p>"
            return "<ul>" + "".join("<li>%s: %s</li>" % (label, E(", ".join(v))) for k, v in items[:100]) + "</ul>"
        pat = ("<div class=w><table><tr><th>Unit</th><th>Ward</th><th>Difference in link number</th><th>Most units in the ward</th><th>Units in the ward</th></tr>%s</table></div>" % "".join(
            "<tr><td class=mono>%s</td><td>%s</td><td class=n>%s</td><td class=n>%s</td><td class=n>%s</td></tr>" % (E(a), E(b), E(str(cc)), E(str(dd)), E(str(ee)))
            for a, b, cc, dd, ee in c["pattern"][:200])) if c["pattern"] else "<p class=ok>None.</p>"
        sn = ("<ul>%s</ul>" % "".join("<li class=mono>%s: link says state %s</li>" % (E(a), E(str(b))) for a, b, _ in c["state_number"][:100])) if c["state_number"] else "<p class=ok>None.</p>"
        rows = "".join("<tr><td class=\"mono n\">%s</td><td>%s</td><td>%s</td><td class=n>%s</td><td>%s</td><td class=mono>%s</td></tr>" % (
            E(u["pu_code"]), E(u["pu_name"]), E(u["ward"]), E((u["uploaded_at"] or "")[:19].replace("T", " ")),
            ("<a href=\"%s\" rel=\"noopener\">INEC's file</a>" % E(safe_url(u["form_url"]), quote=True)) if u["form_url"] else "no form listed",
            E((u["form_sha256"] or "not kept yet")[:16])) for u in units[:400])
        out += ("<article><h2>%s</h2><p>%s units listed, %s with a form link, %s with a kept fingerprinted copy. Upload times range from %s. "
                "<a href=\"data/results/%s_forms.csv\">All versions as CSV</a> · <a href=\"verify.html#results/%s_forms.csv\">check the file fingerprint</a></p>"
                "<h3>The same form link or document listed for more than one unit</h3>%s%s"
                "<h3>The same file kept for more than one unit</h3>%s"
                "<h3>Form link numbers that differ from the pattern the other units in the ward share</h3>%s"
                "<p><small>This pattern is read from the links themselves. The meaning of the numbers in a link is inferred, not documented by INEC, so treat it as a prompt to open the form. "
                "A difference can have an ordinary cause.</small></p>"
                "<h3>Link whose state number differs from the unit's state</h3>%s"
                "<h3>Units listed (first %d)</h3><div class=w><table><tr><th>Code</th><th>Name</th><th>Ward</th><th>Uploaded</th><th>Form</th><th>Fingerprint</th></tr>%s</table></div></article>") % (
            E(el), money(len(units)), money(n_form), money(n_kept), rng, E(R_slug(el)), E(R_slug(el)),
            group(c["same_link"], "same link"), group(c["same_doc"], "same document"), group(c["same_file"], "same file"), pat, sn, min(400, len(units)), rows)
    body = ("<h1>Result forms listed by INEC's portal</h1><div class=box>These are the polling units, form links and upload times that INEC's results portal listed, kept "
            "unchanged with a fingerprint. No figures are read here. The same checks run on every unit in every ward. Nothing here is a result, a call or a claim about anyone. "
            "Open the form and look.</div>" + out)
    return {"irev.html": wrap("IReV forms", "Result forms INEC's portal lists for each polling unit.", body, "", base, "irev.html", title)}


def submissions_page(d, base, title):
    try:
        import intake
        rows = intake.read_published(d)
        cats = intake.CATEGORIES
        conf = intake.cfg(d)
    except Exception:
        rows, cats, conf = [], {}, {}
    url = conf.get("public_url") or ""
    btn = ("<p><a href=\"%s\"><b>Send evidence</b></a></p>" % E(safe_url(url), quote=True)) if url else "<p><b>The evidence upload page is not open yet.</b></p>"
    items = "".join("<article><h3>%s: %s</h3><p><span class=\"b preliminary\">%s</span></p><p>%s</p><p class=mono>Record %s · received %s · published %s</p>"
                    "%s<p class=mono>%s</p></article>" % (
        E(r["pu_code"]), E(cats.get(r["category"], r["category"])), E(r["level"]), E(r["public_description"] or "No description."), E(r["fingerprint"][:12]),
        E(r["created_at"][:19].replace("T", " ")), E((r["published_at"] or "")[:19].replace("T", " ")),
        ("<p>Link given by the sender: <a href=\"%s\" rel=\"noopener nofollow\">%s</a> <small>(not fetched or checked by CivicLens)</small></p>" % (E(safe_url(r["source_url"]), quote=True), E(r["source_url"]))) if r.get("source_url") and safe_url(r["source_url"]) else "",
        "<br>".join("%s file, %s bytes, SHA-256 %s" % (E(f["kind"]), money(f["size"]), E(f["sha256"])) for f in r["files"])) for r in rows[:200])
    body = ("<h1>Submitted evidence</h1><div class=box>Anyone can send photos, videos or documents about a published result or form. Every file is kept privately, exactly as received, "
            "with a fingerprint, and the time of receipt is written into the public history before anyone reads the file. Only records that have been reviewed are shown here: the unit, the category, "
            "the times, the fingerprints and a short description. The files are not published. They are released only when a court, a journalist or an observer group needs them, "
            "and anyone can check that a file matches the fingerprint shown here. Everything on this page is submitted by the public and has not been verified. "
            "A fingerprint shows that a file did not change after it was received. It does not show that a picture is genuine.</div>" + btn
            + (items or "<p>No submissions have been published yet.</p>") + ("<p><a href=\"data/results/submissions.csv\">All published records as CSV</a></p>" if rows else ""))
    return {"submissions.html": wrap("Submitted evidence", "Evidence sent by the public: records only, files kept private.", body, "", base, "submissions.html", title)}


def press_page(d, base, title):
    try:
        import press
        items = press.read(d)
    except Exception:
        items = []
    cards = ""
    for r in items:
        i = r["info"]
        prov = ""
        if r["kind"] == "submission":
            prov = "<p class=mono>Unit %s · %s · record %s</p>" % (E(i.get("unit", "")), E(i.get("category", "")), E((i.get("fingerprint") or "")[:12]))
        elif i:
            prov = ("<p class=mono>Original page: <a href=\"%s\" rel=\"noopener nofollow\">%s</a> · SHA-256 %s</p>" % (E(safe_url(i.get("url")), quote=True), E(i.get("url", "")), E(i.get("fingerprint", ""))))
        if r["status"] == "withdrawn":
            cards += ("<article><h3><s>%s</s></h3><p><b>Withdrawn %s.</b> Reason: %s</p><p><small>The record stays in the archive and in the public history.</small></p></article>" % (
                E(r["headline"]), E((r["withdrawn_at"] or "")[:10]), E(r["withdrawn_reason"] or "")))
        else:
            cards += ("<article><h3>%s</h3><p><small>%s · posted %s</small></p>%s%s</article>" % (
                E(r["headline"]), E(i.get("label", "")), E(r["posted_at"][:10]), ("<p>%s</p>" % E(r["note"])) if r["note"] else "", prov))
    body = ("<h1>Press</h1><div class=box>Items that have been reviewed and chosen for the public. Each shows where it came from and its fingerprint. The files and the copies of pages stay in a private "
            "archive and are released only to a court, a journalist or an observer group that needs them; anyone can check that a file matches its fingerprint. An item here is not a finding "
            "and not a claim by CivicLens about anyone. Items from the public are not verified. What a page from another source says is what its publisher said.</div>"
            + (cards or "<p>Nothing has been posted yet.</p>") + ("<p><a href=\"data/results/press.csv\">All items as CSV</a></p>" if items else ""))
    return {"press.html": wrap("Press", "Reviewed items chosen for the public, with fingerprints.", body, "", base, "press.html", title)}


def others_page(d, base, title):
    try:
        import others
        rows = others.read(d)
    except Exception:
        rows = []
    intro = ("<h1>Reported by others</h1><div class=box>Figures published by political parties, observer groups, media and others. Each one is shown as that source reported it, with the link they gave and the "
             "time CivicLens first saw it. <b>CivicLens has not verified any of them</b> and does not add them to INEC's figures. Where forms are loaded here, INEC's figure for the same place is "
             "shown beside the reported one. A difference can have many ordinary causes, including a different time, a different count or forms not yet loaded. Saved copies of the source documents are kept in a "
             "private archive; only their fingerprints are public.</div>")
    if not rows:
        return {"others.html": wrap("Reported by others", "Figures reported by parties, observers and media, shown with sources and not verified.", intro + "<p>No figures have been loaded yet.</p>", "", base, "others.html", title)}
    out = ""
    for el in sorted({r["election"] for r in rows}):
        by = {}
        for r in rows:
            if r["election"] == el:
                by.setdefault(r["source_name"], []).append(r)
        for name in sorted(by, key=str.lower):
            rs = by[name]
            r0 = rs[0]
            body = ""
            for r in rs[:300]:
                place = {"national": "National", "state": r["state"], "lga": "%s, %s" % (r["lga"], r["state"]), "ward": "%s, %s, %s" % (r["ward"], r["lga"], r["state"]), "pu": r["pu_code"]}[r["level"]]
                if r["inec"] is None:
                    cmp_ = "No INEC form loaded for this place"
                elif r["level"] == "pu":
                    cmp_ = "INEC form: %s (%s)" % (money(r["inec"]), "same" if r["inec"] == r["value"] else "different")
                else:
                    cmp_ = "INEC forms loaded so far: %s from %s units (may be incomplete, so not compared)" % (money(r["inec"]), money(r["inec_units"]))
                earlier = ("; earlier: " + ", ".join("%s (%s)" % (money(x["value"]), E(x["as_of"] or x["seen_at"][:10])) for x in r["earlier"])) if r["earlier"] else ""
                body += ("<tr><td>%s</td><td>%s</td><td class=n>%s</td><td>%s</td><td>%s%s</td><td class=mono>%s</td></tr>" % (
                    E(place), E(r["metric"].replace("_", " ") + ((" " + r["party"]) if r["party"] else "")), money(r["value"]), E(r["as_of"] or "not stated"), E(cmp_), E(earlier),
                    E((r["doc_sha256"] or "no document kept")[:16])))
            out += ("<article><h2>%s</h2><p>%s · %s · <small>reported by the source, not verified by CivicLens</small><br>%s</p><div class=w><table style=\"min-width:620px\"><tr><th>Place</th><th>Figure</th><th>Reported value</th>"
                    "<th>As of</th><th>INEC</th><th>Document fingerprint</th></tr>%s</table></div>%s</article>") % (
                E(name), E(el), E(others.TYPES.get(r0["source_type"], "Other")),
                ("Link given by the source: <a href=\"%s\" rel=\"noopener nofollow\">%s</a>" % (E(safe_url(r0["source_url"]), quote=True), E(r0["source_url"]))) if safe_url(r0["source_url"]) else "No link given.",
                body, "<p><small>Showing 300 of %s figures. All are in the CSV.</small></p>" % money(len(rs)) if len(rs) > 300 else "")
    out += "<p><a href=\"data/results/others.csv\">All reported figures as CSV</a> · <a href=\"verify.html#results/others.csv\">check the file fingerprint</a></p>"
    return {"others.html": wrap("Reported by others", "Figures reported by parties, observers and media, shown with sources and not verified.", intro + out, "", base, "others.html", title)}


def _disc_text(x):
    k, d = x["kind"], x["detail"]
    if k == "sum_differs":
        return "Unit %s: %s" % (d.get("unit"), "; ".join("%s (%s)" % (c["check"], c["detail"]) for c in d.get("checks", [])))
    if k == "header_mismatch":
        return "Listed under %s. The code written on the form reads %s." % (d.get("listed_under"), d.get("code_on_form"))
    if k in ("same_file", "same_link", "same_doc"):
        return "Listed for units: %s" % ", ".join(d.get("units", [])[:12])
    if k == "near_duplicate_image":
        return "Units %s look alike (%s of %s bits differ). %s" % (" and ".join(d.get("units", [])), d.get("differing_bits"), d.get("of_bits"), d.get("note", ""))
    if k == "observation":
        return "Unit %s: %s (reported by %s %s)" % (d.get("unit"), d.get("observed"), d.get("people_who_saw_it"), "person" if d.get("people_who_saw_it") == 1 else "people")
    return "%s: %s%s" % (d.get("place"), "; ".join("%s: pieces %s, published %s, difference %s" % (z.get("metric"), money(z["units"]) if "units" in z else "", money(z["published"]) if "published" in z else "", z.get("difference", ""))
                                                    if "units" in z else "%s (%s)" % (z.get("metric"), z.get("detail")) for z in d.get("differences", [])[:6]), "")


def discrepancies_page(d, base, title):
    try:
        import disc
        rows = disc.read(d)
    except Exception:
        rows = []
    intro = ("<h1>Discrepancy log</h1><div class=box>Every place where documents did not agree when the same checks were run on every unit. <b>This is not proof and not an accusation.</b> "
             "Each item is a prompt to open the documents and look. A difference can have ordinary causes: a slip in writing, a late upload, a form not yet loaded, or a misreading by the AI. "
             "<b>Established</b> means it rests on documents and figures nobody had to read by machine, or on figures a person confirmed. <b>Preliminary</b> means it rests on an AI reading, an image "
             "similarity, or one person's observation that is not yet confirmed. Items are never deleted. If a figure is corrected, the item is marked cleared and stays here. "
             "If an item matters in a court, a package with the documents and their fingerprints can be made for it.</div>")
    if not rows:
        return {"discrepancies.html": wrap("Discrepancy log", "Every logged discrepancy with its evidence level.", intro + "<p>Nothing has been logged yet.</p>", "", base, "discrepancies.html", title)}
    import disc
    from collections import Counter
    cnt = Counter((x["kind"], x["level"]) for x in rows if x["status"] == "open")
    summ = "".join("<tr><td>%s</td><td>%s</td><td class=n>%s</td></tr>" % (E(disc.KINDS[k]), E(l), money(n)) for (k, l), n in sorted(cnt.items())) or "<tr><td colspan=3>No open items.</td></tr>"
    body = "".join("<tr><td class=mono>%s</td><td>%s</td><td>%s</td><td>%s</td><td>%s</td><td>%s</td></tr>" % (
        E(x["id"]), badge(x["level"]), E(disc.KINDS[x["kind"]]), E(_disc_text(x)), E(x["election"]), E(x["status"] + (" " + x["cleared_at"][:10] if x["cleared_at"] else "")))
        for x in sorted(rows, key=lambda x: (x["status"] != "open", x["level"] != "Established", x["election"], x["kind"], x["scope"]))[:500])
    out = ("<h2>Open now</h2><div class=w><table><tr><th>What</th><th>Level</th><th>Items</th></tr>%s</table></div><h2>The log</h2>"
           "<div class=w><table style=\"min-width:760px\"><tr><th>Id</th><th>Level</th><th>What</th><th>Detail</th><th>Election</th><th>Status</th></tr>%s</table></div>%s"
           "<p><a href=\"data/results/discrepancies.csv\">The whole log as CSV, with document fingerprints</a> · <a href=\"verify.html#results/discrepancies.csv\">check the file fingerprint</a></p>") % (
        summ, body, "<p><small>Showing 500 of %s items. All are in the CSV.</small></p>" % money(len(rows)) if len(rows) > 500 else "")
    return {"discrepancies.html": wrap("Discrepancy log", "Every logged discrepancy with its evidence level.", intro + out, "", base, "discrepancies.html", title)}


def chain_page(d, base, title):
    intro = ("<h1>Collation chain</h1><div class=box>Do the numbers add up from the polling unit to the ward, the LGA, the state and the nation? Two checks run at every level: the polling unit forms "
             "against the total published for the place, and the totals below against the total above. A difference is logged only when every piece expected for the place has figures. "
             "Otherwise the place is shown as incomplete, because a missing piece makes a smaller sum. A difference is a prompt to open the forms, not proof.</div>")
    try:
        import chain
        import reader
        db = reader.open_db(d)
        try:
            rows = chain.table(d, db)
        finally:
            db.close()
    except Exception:
        rows = []
    if not rows:
        return {"chain.html": wrap("Collation chain", "Polling unit to national totals check.", intro + "<p>No totals have been loaded yet. Totals published by INEC are loaded with results.py, or read from a form with reader.py.</p>", "", base, "chain.html", title)}
    from collections import Counter
    c = Counter(r["status"] for r in rows)
    out = "<p>%s</p>" % E(", ".join("%s %s" % (money(n), k) for k, n in sorted(c.items())))
    body = "".join("<tr><td>%s</td><td>%s</td><td>%s</td><td class=n>%s of %s</td><td>%s</td><td>%s</td><td>%s</td></tr>" % (
        E(r["election"]), E(r["level"]), E(r["place"]), money(r.get("counted", 0)), E(str(money(r["expected"])) if r.get("expected") else "unknown"), E(r.get("part", "the total itself")), E(r["status"]),
        E("; ".join("%s: pieces %s, published %s" % (x["metric"], money(x["units"]), money(x["published"])) if "units" in x else str(x.get("detail", "")) for x in r["diffs"][:4]))) for r in rows[:600] if r["status"] != "matches")
    out += ("<div class=w><table style=\"min-width:760px\"><tr><th>Election</th><th>Level</th><th>Place</th><th>Pieces counted</th><th>Compared</th><th>Status</th><th>Difference</th></tr>%s</table></div>"
            "<p><small>Places that match are counted above and not listed. Totals read by the AI are marked in the log as Preliminary until a person confirms them.</small></p>") % (body or "<tr><td colspan=7>Every place with a total matches or has no differences to show.</td></tr>")
    return {"chain.html": wrap("Collation chain", "Polling unit to national totals check.", intro + out, "", base, "chain.html", title)}


def live_page(d, base, title):
    body = ("<h1>Live numbers</h1><div class=box>Counts taken from documents INEC published and that were loaded here. Nothing is estimated, projected or called. Party figures can be listed alphabetical or by votes "
            "and are plain sums of the forms loaded so far, shown with how many units that is. Shares and the gap between the two highest are plain arithmetic on confirmed forms, always shown with coverage. "
            "They are not a projection and not a call. The page refreshes by itself every 30 seconds. "
            "Live means as fresh as the last time documents were loaded, and the page says how old the numbers are.</div>"
            "<p id=live-age class=m>Loading the numbers.</p><p id=live-stale hidden class=box><b>These numbers are more than 15 minutes old.</b> The collector may be stopped. Older numbers are still real, only not current.</p>"
            "<div id=live-body><noscript><p>This page needs its one script to refresh. The same numbers are in <a href=\"data/live.json\">live.json</a> and the CSV files on the Data page.</p></noscript></div>"
            "<p><a href=\"data/live.json\">These numbers as a file</a></p>"
            "<style>.tiles{display:flex;flex-wrap:wrap;gap:8px}.tile{border:1px solid #d5ddd6;background:#fff;border-radius:8px;padding:8px 12px;min-width:130px;flex:1}.tv{font-size:26px;font-weight:700}"
            ".hb{display:inline-block;height:10px;background:#14532d;border-radius:3px}</style>")
    return {"live.html": wrap("Live numbers", "Live counts from documents INEC published. No calls, no projections.", body, "", base, "live.html", title, script="live.js")}


def results_pages(d, site, base, title, feed):
    try:
        import results as R
    except ImportError:
        return {}
    data = R.read_all(d)
    cfgs = (site_results_cfg(d) or {}).get("elections", {})
    pages = {}
    ds = {x["name"]: x for x in feed.get("datasets", [])}
    idx = ""
    for election in sorted(data):
        units = sorted(data[election]["units"], key=lambda u: (u["state"], u["lga"], u["ward"], u["pu_code"]))
        hist = data[election]["history"]
        ecfg = cfgs.get(election, {})
        label = ecfg.get("label") or election
        exp = ecfg.get("expected_units", {}) if isinstance(ecfg.get("expected_units"), dict) else {}
        es = R_slug(election)
        wardpath = {}
        events = data[election].get("events", {})
        eroot = "results/%s/" % es
        states = sorted({u["state"] for u in units})
        sslug = _slugs(states)
        plist_all = sorted({p for u in units for p in u["parties"]})
        tot = _agg(units)
        srows = []
        for st in states:
            su = [u for u in units if u["state"] == st]
            srows.append(('<a href="%s.html">%s</a>' % (E(sslug[st], quote=True), E(st)), _agg(su), (exp.get("by_state") or {}).get(st)))
        dl = ""
        for st in states:
            x = ds.get("results:%s:%s" % (election, st))
            if x:
                dl += "<tr><td>%s</td><td class=n>%s</td><td><a href=\"../../data/%s\">file</a></td><td><a href=\"../../verify.html#%s\">check fingerprint</a><br><small class=mono>%s</small></td></tr>" % (
                    E(st), money(x["rows"]), E(x["path"], quote=True), E(x["sha256"], quote=True), E(x["sha256"]))
        example = ""
        if states:
            example = ("<h2>Check it yourself</h2><p>Download a state file above and run this. It adds up the valid votes of the latest version of every unit in that file.</p>"
                       "<pre>import csv\nrows = [r for r in csv.DictReader(open(\"FILE.csv\")) if r[\"is_latest\"] == \"1\" and r[\"listing\"] == \"listed\"]\n"
                       "print(sum(int(r[\"valid\"]) for r in rows if r[\"valid\"]))</pre>"
                       "<p>To see what the file showed at an earlier time, keep each unit's last version seen up to that time (times are UTC):</p>"
                       "<pre>import csv\nlatest = {}\nfor r in csv.DictReader(open(\"FILE.csv\")):\n    if r[\"seen_at\"][:16] &lt;= \"2027-01-16T20:00\":\n        latest[r[\"pu_code\"]] = r\n"
                       "print(sum(int(r[\"valid\"]) for r in latest.values() if r[\"valid\"]))</pre>")
        n_ch = sum(1 for u in units if u["pu_code"] in hist)
        n_bad = sum(1 for u in units if u["status"] == "differs" and not u.get("withdrawn"))
        n_gone = sum(1 for u in units if u.get("withdrawn"))
        chg_note = ("<p><a href=\"distribution.html\">Turnout by polling unit</a> (description only) · <a href=\"changes.html\"><b>Changes and discrepancies</b></a>: %s forms whose figures changed after first publication, %s forms whose figures do not add up as printed, "
                    "%s forms no longer listed by INEC. Everything is listed, for every place, in the same way.</p>") % (money(n_ch), money(n_bad), money(n_gone))
        body = ("<h1>%s</h1><div class=box><b>Numbers only. No result is called here.</b><br>%s</div>" + chg_note + "<h2>All published forms</h2>%s<h2>By state</h2>%s"
                "<h2>Data files</h2><p>Each file holds every published version of every polling unit form in one state. Its fingerprint is recorded in the public history.</p>"
                "<div class=w><table><tr><th>State</th><th>Rows</th><th>File</th><th>Fingerprint</th></tr>%s</table></div>%s") % (
            E(label), E(NOT_A_RESULT), _group_table("All places", [("All published forms", tot, exp.get("national"))], plist_all),
            _group_table("State", srows, plist_all), dl, example)
        pages[eroot + "index.html"] = wrap(label + ": published numbers", "Polling unit totals as INEC published them. Numbers only.", body, "../../", base, eroot + "index.html", title)
        idx += "<article><a href=\"%s\"><b>%s</b></a><br><small>%s. Latest update %s.</small></article>" % (
            E(eroot + "index.html", quote=True), E(label), E(_coverage(tot["units"], exp.get("national"))), E(max((u["seen_at"] for u in units), default="")[:16]))
        for st in states:
            su = [u for u in units if u["state"] == st]
            lgas = sorted({u["lga"] for u in su})
            lslug = _slugs(lgas)
            plist = sorted({p for u in su for p in u["parties"]})
            lrows = [('<a href="%s/%s.html">%s</a>' % (E(sslug[st], quote=True), E(lslug[l], quote=True), E(l)), _agg([u for u in su if u["lga"] == l]), None) for l in lgas]
            sb = ("<p><a href=\"index.html\">%s</a></p><h1>%s</h1><div class=box>%s</div>%s%s") % (
                E(label), E(st), E(NOT_A_RESULT), _group_table("State", [(E(st), _agg(su), (exp.get("by_state") or {}).get(st))], plist),
                _group_table("Local government area", lrows, plist))
            sp = eroot + sslug[st] + ".html"
            pages[sp] = wrap("%s: %s" % (label, st), "Published polling unit totals for %s." % st, sb, "../../", base, sp, title)
            for l in lgas:
                lu = [u for u in su if u["lga"] == l]
                wards = sorted({u["ward"] for u in lu})
                wslug = _slugs(wards)
                plist2 = sorted({p for u in lu for p in u["parties"]})
                wrows = [('<a href="%s/%s.html">%s</a>' % (E(lslug[l], quote=True), E(wslug[w], quote=True), E(w)), _agg([u for u in lu if u["ward"] == w]), None) for w in wards]
                lb = ("<p><a href=\"../index.html\">%s</a> | <a href=\"../%s.html\">%s</a></p><h1>%s, %s</h1><div class=box>%s</div>%s%s") % (
                    E(label), E(sslug[st], quote=True), E(st), E(l), E(st), E(NOT_A_RESULT), _group_table("Local government area", [(E(l), _agg(lu), None)], plist2),
                    _group_table("Ward", wrows, plist2))
                lp = eroot + sslug[st] + "/" + lslug[l] + ".html"
                pages[lp] = wrap("%s: %s, %s" % (label, l, st), "Published polling unit totals for %s." % l, lb, "../../../", base, lp, title)
                for w in wards:
                    wu = [u for u in lu if u["ward"] == w]
                    plist3 = sorted({p for u in wu for p in u["parties"]})
                    rows = ""
                    changes = ""
                    for u in wu:
                        chk = u["status"]
                        why = "; ".join(c["label"] + ": " + c["detail"] for c in u["checks"] if c["status"] == "differs")
                        form = ('<a href="%s">form</a>' % E(safe_url(u["form_url"]), quote=True)) if safe_url(u["form_url"]) else ""
                        anchor = re.sub(r"[^A-Za-z0-9]+", "-", u["pu_code"])
                        wardpath[u["pu_code"]] = "%s/%s/%s.html#pu-%s" % (sslug[st], lslug[l], wslug[w], anchor)
                        rows += ("<tr id=\"pu-%s\"><td class=n>%s</td><td>%s</td><td class=n>%s</td><td class=n>%s</td><td class=n>%s</td><td class=n>%s</td>%s<td>%s%s</td>"
                                 "<td>%s</td><td class=n>%s</td><td class=n>%d</td></tr>") % (
                            E(anchor), E(u["pu_code"]), E(u["pu_name"]), _num(u["registered"] or 0) if u["registered"] is not None else "", _num(u["accredited"]) if u["accredited"] is not None else "",
                            _num(u["valid"]) if u["valid"] is not None else "", _num(u["rejected"]) if u["rejected"] is not None else "", _party_cells(u["parties"], plist3),
                            ("<span class=warn>No longer listed by INEC. Not in the totals.</span>" if u.get("withdrawn") else "<span class=%s>%s</span>" % ("ok" if chk == "ok" else ("warn" if chk == "differs" else "m"), E(R_CHECK[chk]))), (" <small>%s</small>" % E(why)) if why else "",
                            form, E((u["published_at"] or u["seen_at"] or "")[:16]), u["version"])
                        if u["pu_code"] in hist:
                            vs = hist[u["pu_code"]]
                            for a, b in zip(vs, vs[1:]):
                                diffs = _diffs(a, b)
                                changes += "<li><b>%s</b> %s: version %d to %d (%s). %s</li>" % (E(u["pu_code"]), E(u["pu_name"]), a["version"], b["version"], E(b["seen_at"][:16]), E("; ".join(diffs)))
                    wp = eroot + sslug[st] + "/" + lslug[l] + "/" + wslug[w] + ".html"
                    head = ("<tr><th>Unit code</th><th>Polling unit</th><th>Registered</th><th>Accredited</th><th>Valid</th><th>Rejected</th>%s<th>Arithmetic on the form</th>"
                            "<th>Form</th><th>Published</th><th>Version</th></tr>") % "".join("<th>%s</th>" % E(p) for p in plist3)
                    wb = ("<p><a href=\"../../index.html\">%s</a> | <a href=\"../../%s.html\">%s</a> | <a href=\"../%s.html\">%s</a></p><h1>%s ward, %s, %s</h1><div class=box>%s</div>"
                          "<div class=w><table>%s%s</table></div><p><small>An arithmetic check that does not add up means the figures on the form, as published, do not agree with each other. "
                          "It can be a transcription error, a misreading, or a real difference. It does not say which, and it is not a finding about anyone.</small></p>%s") % (
                        E(label), E(sslug[st], quote=True), E(st), E(lslug[l], quote=True), E(l), E(w), E(l), E(st), E(NOT_A_RESULT), head, rows,
                        ("<h2>Figures that changed after first publication</h2><ul>%s</ul>" % changes) if changes else "")
                    pages[wp] = wrap("%s: %s ward" % (label, w), "Published polling unit forms for %s ward." % w, wb, "../../../../", base, wp, title)
        # ---- changes and discrepancies, for every place, in the same layout
        by_state = {}
        for st in states:
            su = [u for u in units if u["state"] == st]
            ch, bad, gone, back = [], [], [], []
            for u in su:
                if u["pu_code"] in hist:
                    vs = hist[u["pu_code"]]
                    for a, b in zip(vs, vs[1:]):
                        ch.append((u, a, b, _diffs(a, b)))
                if u["status"] == "differs" and not u.get("withdrawn"):
                    bad.append(u)
                if u.get("withdrawn"):
                    gone.append(u)
                for ev in events.get(u["pu_code"], []):
                    if ev["kind"] == "restored":
                        back.append((u, ev))
            by_state[st] = (ch, bad, gone, back)
            link = lambda u: '<a href="../%s">%s</a>' % (E(wardpath.get(u["pu_code"], ""), quote=True), E(u["pu_code"]))
            sec = ("<h2>Figures that changed after first publication (%d)</h2><ul>%s</ul>" % (len(ch), "".join(
                "<li>%s %s, %s ward: version %d to %d, seen %s. %s</li>" % (link(u), E(u["pu_name"]), E(u["ward"]), a["version"], b["version"], E(b["seen_at"][:16]), E("; ".join(df)))
                for u, a, b, df in ch) or "<li>none</li>"))
            sec += ("<h2>Forms whose figures do not add up as printed (%d)</h2><ul>%s</ul>" % (len(bad), "".join(
                "<li>%s %s, %s ward: %s</li>" % (link(u), E(u["pu_name"]), E(u["ward"]), E("; ".join(c["label"] + ": " + c["detail"] for c in u["checks"] if c["status"] == "differs")))
                for u in bad) or "<li>none</li>"))
            sec += ("<h2>Forms no longer listed by INEC (%d)</h2><p><small>Excluded from the totals. The last figures seen are kept.</small></p><ul>%s</ul>" % (len(gone), "".join(
                "<li>%s %s, %s ward: last seen valid %s, rejected %s, accredited %s</li>" % (link(u), E(u["pu_name"]), E(u["ward"]), money(u["valid"] or 0), money(u["rejected"] or 0), money(u["accredited"] or 0))
                for u in gone) or "<li>none</li>"))
            sec += ("<h2>Forms listed again after being removed (%d)</h2><ul>%s</ul>" % (len(back), "".join(
                "<li>%s %s: listed again, seen %s</li>" % (link(u), E(u["pu_name"]), E(ev["seen_at"][:16])) for u, ev in back) or "<li>none</li>"))
            cp = eroot + "changes/" + sslug[st] + ".html"
            pages[cp] = wrap("%s: changes and discrepancies, %s" % (label, st), "Every change and discrepancy in the published forms for %s." % st,
                             "<p><a href=\"../changes.html\">All states</a></p><h1>%s: changes and discrepancies</h1><div class=box>%s</div>%s<p><small>Each entry links to the unit's row. "
                             "A difference is shown as a difference. It does not say why it happened or who is responsible.</small></p>" % (E(st), E(NOT_A_RESULT), sec),
                             "../../../", base, cp, title)
        tot_all = R.read_totals(d).get(election, [])
        cmp_ = R.compare_totals(units, tot_all)
        tr = ""
        for c_ in cmp_:
            tt = c_["total"]
            area = " / ".join(x for x in (tt["state"], tt["lga"], tt["ward"]) if x) or "the nation"
            if c_["status"] == "no units":
                det = "No published units matched this area's names."
            else:
                det = "; ".join("%s: sum of units %s, published total %s, difference %s" % (E(x["metric"]), money(x["units"]), money(x["published"]), "%+d" % x["difference"])
                                for x in c_["diffs"] if x["difference"]) or "All figures equal."
            tr += "<tr><td class=n>%s</td><td class=n>%s</td><td class=n>%s</td><td class=n>%s</td><td>%s</td></tr>" % (
                E(tt["level"]), E(area), money(c_["n_units"]), E({"matches": "Equal", "differs": "Differs", "no units": "No match"}[c_["status"]]), det)
        tot_html = ("<h2>Totals published by INEC against the sum of the published polling units (%d)</h2><p><small>If some units in an area are not published yet, a published total larger "
                    "than the sum is expected, so the number of units is shown. A difference is shown as a difference and says nothing about why.</small></p>%s") % (
            len(cmp_), ("<div class=w><table><tr><th class=n>Level</th><th class=n>Area</th><th class=n>Units published</th><th class=n>Result</th><th>Detail</th></tr>%s</table></div>" % tr) if tr else
            "<p>INEC has not published ward, LGA or state totals that have been loaded.</p>")
        rep = R.repetitions(units)

        def _rep_list(groups, what):
            out = ""
            for gp in groups[:200]:
                out += "<li>%s: %s</li>" % (E(what), "; ".join("<a href=\"%s\">%s %s, %s</a>" % (E(wardpath.get(u["pu_code"], ""), quote=True), E(u["pu_code"]), E(u["pu_name"]), E(u["state"])) for u in gp))
            return out or "<li>none</li>"
        rep_html = ("<h2>The same form file on more than one polling unit (%d)</h2><ul>%s</ul><h2>The same complete set of figures on more than one polling unit (%d)</h2>"
                    "<p><small>Only units with at least %d valid votes are compared, so that very small units do not match by chance. Identical figures can still occur by chance. "
                    "Open the forms and compare.</small></p><ul>%s</ul><p><small>A repetition means the files or figures are identical. It does not say why, or who is responsible.</small></p>") % (
            len(rep["files"]), _rep_list(rep["files"], "identical file"), len(rep["figures"]), R.MIN_VALID_FOR_FIGURE_MATCH, _rep_list(rep["figures"], "identical figures"))
        dist = R.distributions(units)
        labels = ["%d to %d%%" % ab for ab in R.TURNOUT_BINS] + ["above 100%"]
        allb = dist.get("__all__", [0] * (len(R.TURNOUT_BINS) + 2))
        allb = allb[:len(R.TURNOUT_BINS)] + [allb[len(R.TURNOUT_BINS) + 1]]
        mx = max(allb) or 1
        bars = "".join("<div class=row><div class=lab>%s: %s units</div><div class=track><div class=bar style=\"left:0;min-width:0;width:%.1f%%\"></div></div></div>" % (
            E(lb), money(n), 100.0 * n / mx) for lb, n in zip(labels, allb))
        srows_ = "".join("<tr><td class=n>%s</td>%s</tr>" % (E(st), "".join("<td class=n>%s</td>" % money(v[i] if i < len(R.TURNOUT_BINS) else v[len(R.TURNOUT_BINS) + 1])
                                                                for i in list(range(len(R.TURNOUT_BINS))) + [len(R.TURNOUT_BINS)]))
                         for st, v in sorted(dist.items()) if st != "__all__")
        pages[eroot + "distribution.html"] = wrap(label + ": turnout by polling unit", "How polling unit turnout is spread, described and not judged.",
                                                  "<p><a href=\"index.html\">%s</a></p><h1>Turnout by polling unit</h1><div class=box>%s</div>"
                                                  "<p>Each unit's votes cast as a share of its registered voters, counted in bands of ten points. This only describes the shape of the data. "
                                                  "Turnout differs between places for many ordinary reasons, such as the size of the unit, urban or rural setting, weather and access, so a shape is not a finding "
                                                  "and says nothing about anyone. No party figures are used here.</p>%s<h2>By state</h2><div class=w><table><tr><th>State</th>%s</tr>%s</table></div>" % (
                                                      E(label), E(NOT_A_RESULT), bars, "".join("<th class=n>%s</th>" % E(x) for x in labels), srows_),
                                                  "../../", base, eroot + "distribution.html", title)
        rows_ = "".join("<tr><td><a href=\"changes/%s.html\">%s</a></td><td class=n>%s</td><td class=n>%s</td><td class=n>%s</td><td class=n>%s</td></tr>" % (
            E(sslug[st], quote=True), E(st), money(len(v[0])), money(len(v[1])), money(len(v[2])), money(len(v[3]))) for st, v in by_state.items())
        pages[eroot + "changes.html"] = wrap(label + ": changes and discrepancies", "Every change and discrepancy in the published forms.",
                                             "<p><a href=\"index.html\">%s</a></p><h1>Changes and discrepancies</h1><div class=box>%s</div><p>Nothing is left out and every state is shown in the same way. "
                                             "Counts are per state; open a state for each entry.</p><div class=w><table><tr><th>State</th><th>Figures changed</th><th>Forms not adding up</th>"
                                             "<th>No longer listed</th><th>Listed again</th></tr>%s</table></div>%s%s" % (E(label), E(NOT_A_RESULT), rows_, tot_html, rep_html),
                                             "../../", base, eroot + "changes.html", title)
    if not data:
        body = ("<h1>Results: published numbers</h1><p>Nothing here yet. Polling unit totals appear after INEC publishes the result forms, and only then. "
                "No number is shown without a link to the form INEC published for that unit.</p>")
    else:
        body = ("<h1>Results: published numbers</h1><div class=box><b>Numbers only. No result is called anywhere on this site.</b><br>%s</div>%s") % (E(NOT_A_RESULT), idx)
    pages["results.html"] = wrap("Results", "Polling unit totals as INEC published them. Numbers only.", body, "", base, "results.html", title)
    return pages


R_CHECK = {"ok": "Adds up", "differs": "Does not add up as printed", "n/a": "Not checkable"}


def R_slug(s):
    return re.sub(r"[^a-z0-9]+", "-", str(s).lower()).strip("-")[:60] or "x"


def site_results_cfg(d):
    try:
        with open(os.path.join(d, "sources.json"), encoding="utf-8") as fh:
            return json.load(fh).get("results") or {}
    except Exception:
        return {}


def csv_cell(x):
    s = "" if x is None else str(x)
    return "'" + s if s[:1] in ("=", "+", "-", "@") and not s.lstrip("-").replace(",", "").isdigit() else s


def to_csv(rows, cols):
    buf = io.StringIO()
    w = csv.writer(buf)
    w.writerow(cols)
    for r in rows:
        w.writerow([csv_cell(r.get(c)) for c in cols])
    return buf.getvalue()


def named_body(pub):
    """Published named-person cases only. A reported allegation is shown as reported, with who said it, the person's reply, the status and the source fingerprint."""
    try:
        cases = json.load(open(os.path.join(pub, "named_cases.json"), encoding="utf-8")).get("cases", [])
    except (OSError, ValueError):
        cases = []
    head = ("<h1>Named cases</h1><p>Each entry is either something a public record itself says about a named official or company, or an allegation made by someone else that we report "
            "<b>without saying it is true</b>. The named person is contacted first and their reply is shown. Only a court decides that anything is a crime. "
            "Every entry has a status, a fingerprint of its source, and a visible history; an entry can be corrected or withdrawn.</p>")
    if not cases:
        return head + "<p>No named cases are published.</p>"
    rows = ""
    for c in cases:
        hist = "".join("<li><small>%s</small> %s</li>" % (E(h["at"][:10]), E(h["text"])) for h in c["history"])
        rows += ("<article><h3>%s, %s</h3><p><span class=\"b plan\">%s</span> %s%s</p><p>%s</p>%s<p><small>Source: <a href=\"%s\">%s</a>, fingerprint %s. Identity from <a href=\"%s\">this page</a>.</small></p><ul>%s</ul></article>" % (
            E(c["name"]), E(c["role"]), E(c["status"].upper()), ("WITHDRAWN. " if c.get("withdrawn") else ""),
            ("Said by: " + E(c["alleged_by"])) if c.get("alleged_by") else "From a public record",
            E(c.get("summary") or ""), ("<p><b>Reply:</b> %s</p>" % E(c["reply"])) if c.get("reply") else ("<p>%s was contacted on %s and had not replied.</p>" % (E(c["name"]), E(c["contacted_on"])) if c.get("contacted") else ""),
            E(safe_url(c["source_url"]) or "#", quote=True), E(c["source_url"]), E(c["source_sha256"][:16]), E(safe_url(c["identity_source_url"]) or "#", quote=True), hist))
    return head + rows


def election_night_body(pub):
    """From public/twin.json only: how complete the forms are, what each area could hold, and what is still missing. Nothing here says who is ahead or why a number differs."""
    try:
        tw = json.load(open(os.path.join(pub, "twin.json"), encoding="utf-8"))
    except (OSError, ValueError):
        tw = {}
    els = tw.get("elections") or {}
    head = ("<h1>Election night</h1><p>This page shows how many polling units have a form, what each ward could total given the forms we hold, and which forms are still missing. "
            "A range is what an area could hold if the missing forms came in. It is not a result and not a statement about cause.</p>")
    if not els:
        return head + "<p>No election data yet.</p>"
    out = head
    for el, e in sorted(els.items()):
        ov = e.get("coverage_overall") or {}
        out += "<h2>%s</h2><p>Units with a form: %s of %s.</p>" % (E(el), E(str(ov.get("units_with_inec_form", "?"))), E(str(ov.get("units_in_list", "?"))))
        clk = e.get("missing_form_clock") or {}
        if clk:
            out += "<p>%s</p>" % E(str(clk.get("note") or "Units without a form: %s" % clk.get("units_without_form")))
        rows = ""
        for w in (e.get("wards") or [])[:300]:
            pr = w.get("prediction") or {}
            what = ("exactly %s valid votes" % pr["valid"]) if pr.get("kind") == "exact" else ("at least %s valid votes%s" % (pr.get("valid_lower", "?"), (", at most %s" % pr["valid_upper"]) if pr.get("valid_upper") is not None else "") if pr else "no forms yet")
            rows += "<tr><td>%s</td><td>%s</td><td>%s</td><td>%s</td></tr>" % (E(str(w.get("area", ""))), E(str(w.get("uncertainty", ""))), E(what), E(str(w.get("announced_vs_prediction", ""))))
        out += "<table><tr><th>Ward</th><th>Forms</th><th>Valid votes</th><th>Announced total compared</th></tr>%s</table>" % rows
    return out


NOTICE_BODY = ("<h1>Every sheet will be checked</h1>"
               "<p>Every polling unit result form we hold is read twice, by two independent readings, and the figures are added up again from the forms. "
               "Ward, local government and state totals are rebuilt from sources outside INEC, and each is compared with what the forms allow. Where a total cannot be reached by the forms we hold, we say so, "
               "with the numbers, and show the evidence so you can check it yourself.</p>"
               "<ul><li>We publish what the records say and where each figure came from. We do not say why a difference exists.</li>"
               "<li>We do not call a winner, and we do not use words that claim intent.</li>"
               "<li>The people who send us photos are never named. A party's name is never attached to what we publish.</li>"
               "<li>Everything we publish has a fingerprint and a visible history. A correction is published as a correction.</li>"
               "<li>We attack our own checks every day and list any that fail on the <a href=\"rigger.html\">red-team page</a>.</li></ul>"
               "<p>If you hold a result form for a polling unit, send it through the evidence page. Whoever you are, one form seen many times counts once.</p>")


def rigger_body(pub):
    try:
        j = json.load(open(os.path.join(pub, "rigger.json"), encoding="utf-8"))
    except (OSError, ValueError):
        return "<h1>Red-team results</h1><p>No run yet.</p>"
    esc = "".join("<li>%s: %s</li>" % (E(x["probe"]), E(x["attack"])) for x in j.get("escapes", []))
    return ("<h1>Red-team results</h1><p>Every day CivicLens attacks its own checks in a scratch copy. Run on %s: %s attack groups, %s got through.</p>%s" %
            (E(j.get("generated", "")[:10]), E(str(j.get("probes", 0))), E(str(len(j.get("escapes", [])))), ("<ul>%s</ul>" % esc) if esc else "<p>No attack got through.</p>"))


def copy_social_cards(pub, out):
    """The daily digest card images (Instagram fetches them from a public address). The digest text files stay in the private public/ folder."""
    sd = os.path.join(pub, "social")
    if not os.path.isdir(sd):
        return
    for dname in sorted(x for x in os.listdir(sd) if os.path.isdir(os.path.join(sd, x)))[-14:]:
        os.makedirs(os.path.join(out, "social", dname), exist_ok=True)
        for fn in os.listdir(os.path.join(sd, dname)):
            if re.fullmatch(r"\d+\.jpg", fn):
                shutil.copy(os.path.join(sd, dname, fn), os.path.join(out, "social", dname, fn))


def build(d, out=None, today=None):
    pub = os.path.join(d, "public")
    with open(os.path.join(pub, "feed.json"), encoding="utf-8") as fh:
        feed = json.load(fh)
    try:
        with open(os.path.join(d, "sources.json"), encoding="utf-8") as fh:
            site = json.load(fh).get("site", {})
    except Exception:
        site = {}
    out = out or os.path.join(d, "site")
    os.makedirs(os.path.join(out, "f"), exist_ok=True)
    os.makedirs(os.path.join(out, "data"), exist_ok=True)
    today = datetime.strptime(today, "%Y-%m-%d").date() if today else date.today()
    title, base = site.get("title", "CivicLens"), site.get("base_url", "")
    src_dates = {s["id"]: day(s["fetched_at"]) for s in feed["sources"]}
    pages = {}

    shown = [f for f in feed["findings"] if f["status"] == "published"]
    shown.sort(key=lambda f: f["first_published"] or "", reverse=True)
    for f in shown:
        rel, page = finding_page(f, site, feed, src_dates)
        pages[rel] = page
        pages["f/%s.json" % f["id"]] = json.dumps({"finding": f, "feed_sha256": feed["feed_sha256"], "published_by": feed["published_by"],
                                                   "notice": feed["notice"]}, indent=2, ensure_ascii=False)

    def card(f, root=""):
        return ("<article>%s <a href=\"%sf/%s.html\"><b>%s</b></a><br>%s<br><small>%s. First published %s.</small></article>") % (
            badge(f.get("evidence_level", "")), root, E(f["id"]), E(f["title"]), E(f["statement"]), E(f["scope"]), E(day(f["first_published"])))

    cal = ""
    for c in site.get("calendar", []):
        try:
            n = (datetime.strptime(c["date"], "%Y-%m-%d").date() - today).days
        except Exception:
            continue
        link = (' <a href="%s">source</a>' % E(safe_url(c.get("source")), quote=True)) if safe_url(c.get("source")) else ""
        cal += "<tr><td>%s</td><td>%s</td><td>%s</td><td>%s%s</td></tr>" % (
            E(c["date"]), E(c["label"]), ("%d days" % n) if n >= 0 else "past",
            "from the official calendar" if c.get("verified") else "to be confirmed against the official calendar", link)
    hl = "".join("<div class=box><b style=\"font-size:26px\">%s</b><br>%s<br><small>%s %s</small></div>" % (
        E(h["figure"]), E(h["title"]), E(h.get("note", "")),
        ('<a href="%s">%s</a>' % (E(safe_url(h["source_url"]), quote=True), E(h.get("source_title", "source")))) if safe_url(h.get("source_url")) else E(h.get("source_title", ""))) for h in site.get("highlights", []))
    reg_live = isinstance((site.get("register_bridge") or {}).get("reported_total"), dict)
    tiles = [("Live investigation feed", "live", "Documented inconsistencies as they are found."),
             ("Published results numbers", "live" if os.path.exists(os.path.join(d, "public", "results")) else "planned", "Polling unit totals as INEC publishes them, with coverage. Numbers only, no call."),
             ("Tamper-evident history", "live", "Every entry is chained to the one before it. Check it on the Verify page."),
             ("Document time machine", "live", "What changed between archived versions of a public document."),
             ("Evidence explorer", "live", "Original documents, hashes and calculations."),
             ("Corrections and responses", "live", "Every correction and official reply, kept beside the finding."),
             ("Voter register watch", "live" if reg_live else "planned", "Register roll-forward with every step sourced." if reg_live else "Starts when the final register is published and archived."),
             ("Follow the money", "planned", "Election budgets and procurement."),
             ("INEC promise tracker", "planned", "Commitments compared with documented delivery."),
             ("Election readiness", "planned", "Published preparations and open questions."),
             ("Ask CivicLens", "planned", "Questions about processes and available evidence.")]
    tl = "".join("<article><b>%s</b> <span class=\"b %s\">%s</span><br><small>%s</small></article>" % (
        E(t), "established" if s == "live" else "plan", s.upper(), E(x)) for t, s, x in tiles)
    qs = [q for q in feed.get("research_questions", []) if q["status"] == "open"][:6]
    pvc_note = ""
    try:
        import pvc as _pvc
        _pd = _pvc.read_summary(d)
        if _pd:
            _bad = sum(len(x["flagged"]) for x in _pd)
            _nm = sum(1 for x in _pd if None not in (x["p_registered"], x["p_collected"], x["p_uncollected"]) and
                      (x["registered"], x["collected"], x["uncollected"]) != (x["p_registered"], x["p_collected"], x["p_uncollected"]))
            pvc_note = ("<article><b>Published tables</b><br>%s INEC PVC collection tables were read, %s polling unit rows in all. %s rows do not add up as printed, and %s tables differ "
                        "from their own printed total. <a href=\"pvc.html\">See the tables and the rows</a>.</article>") % (
                money(len(_pd)), money(sum(x["rows"] for x in _pd)), money(_bad), money(_nm))
    except ImportError:
        pass
    body = ("<h1>%s</h1><p><b>%s</b></p><p>Know the facts. Check the evidence. Every figure links to the original public document it came from.</p>"
            "%s<h2>Election calendar</h2>%s<p><small>Days counted from %s.</small></p><h2>Latest investigations</h2>%s<p><a href=\"investigations.html\">All investigations</a> | <a href=\"named.html\">Named cases</a></p>"
            "<h2>What the documents show</h2><ul>%s</ul><h2>What we are looking for now</h2><ul>%s</ul><h2>What is live and what is planned</h2>%s") % (
        E(title), E(site.get("tagline", "Independent election intelligence")), hl,
        ("<table><tr><th>Date</th><th>Event</th><th>Remaining</th><th>Basis</th></tr>%s</table>" % cal) if cal else "<p>No calendar configured.</p>",
        E(str(today)), ("".join(card(f) for f in shown[:6]) or "<p>No findings yet.</p>") + pvc_note,
        "".join("<li>%s</li>" % E(x) for x in feed["digest"]), "".join("<li>%s</li>" % E(q["text"]) for q in qs) or "<li>none</li>", tl)
    pages["index.html"] = wrap(title + ": " + site.get("tagline", ""), "Original public election records, checked and linked to their sources.", body, "", base, "index.html", title)

    inv_body = ("<h1>Investigations</h1><p>Newest first. <b>Established</b>: the figures reconcile, or two independent origins report the same figures. "
                "<b>Preliminary</b>: one origin, extracted automatically, not yet compared with the original by a person.</p>%s") % (
        "".join(card(f) for f in shown) or "<p>No findings yet.</p>")
    pages["investigations.html"] = wrap("Investigations", "All findings with their evidence level.", inv_body, "", base, "investigations.html", title)

    pages["election_night.html"] = wrap("Election night", "Coverage of result forms, ranges, and forms still missing.", election_night_body(pub), "", base, "election_night.html", title)
    pages["notice.html"] = wrap("Every sheet will be checked", "How every result form is checked.", NOTICE_BODY, "", base, "notice.html", title)
    pages["rigger.html"] = wrap("Red-team results", "Daily attacks on our own checks.", rigger_body(pub), "", base, "rigger.html", title)
    pages["named.html"] = wrap("Named cases", "Reported allegations and public-record facts about named people, with their replies.", named_body(pub), "", base, "named.html", title)

    srows, crows = "", ""
    for s in feed["sources"]:
        if s.get("tier") == "context":
            crows += "<tr><td>%s%s</td><td><small>%s</small></td><td>%s</td></tr>" % (
                E(s["title"] or s["id"]), (' <a href="%s">original page</a>' % E(safe_url(s["url"]), quote=True)) if safe_url(s.get("url")) else "",
                E(s["sha256"] or "n/a") + ((' <a href="verify.html#%s">check</a>' % E(s["sha256"], quote=True)) if s.get("sha256") else ""),
                E(", ".join(day(v["first_seen"]) for v in s.get("versions", [])) or "none"))
            continue
        vers = ", ".join('<a href="%s">%s</a>' % (E(v["evidence_path"], quote=True), E(day(v["first_seen"]))) for v in s.get("versions", [])) or "none"
        srows += "<tr><td>%s%s</td><td>%s</td><td><small>%s</small></td><td>%s</td></tr>" % (
            E(s["title"] or s["id"]), (' <a href="%s">page</a>' % E(safe_url(s["url"]), quote=True)) if safe_url(s.get("url")) else "",
            E(s["status"]), E((s["sha256"] or "n/a")) + ((' <a href="verify.html#%s">check</a>' % E(s["sha256"], quote=True)) if s.get("sha256") else ""), vers)
    unchecked = [f for f in feed["findings"] if f["status"] != "published"]
    try:
        import triage as _tr
        _ts = _tr.read_summary(d)
    except Exception:
        _ts = {"kept": 0, "left": 0, "rows": []}
    _left = [r for r in _ts["rows"] if r["decision"] == "left"]
    tri_html = ""
    if _ts["kept"] or _ts["left"]:
        tri_html = ("<h2>Pages looked at and left</h2><p>Pages from other sources are scored by fixed rules. %d were kept privately and %d were left. A left page is not stored. Its address, title, fingerprint, "
                    "score and reasons are listed here and in <a href=\"data/results/triage.csv\">the full list</a>, so anyone can see what was left and why. The score says how likely a page is to "
                    "matter, not whether it is true.</p>%s") % (
            _ts["kept"], _ts["left"],
            ("<div class=w><table><tr><th>Page</th><th>Score</th><th>Reasons</th><th>SHA-256</th></tr>%s</table></div>" % "".join(
                "<tr><td>%s <a href=\"%s\" rel=\"noopener\">open</a></td><td class=n>%d</td><td><small>%s</small></td><td class=mono>%s</td></tr>" % (
                    E(r["title"] or r["url"]), E(safe_url(r["url"]), quote=True), r["score"],
                    E("; ".join("%s x%d (%+d)" % (x["signal"], x["matches"], x["points"]) for x in r["reasons"]) or "no signals"), E(r["sha256"][:16])) for r in _left[:100])) if _left else "")
    ev_body = ("<h1>Evidence explorer</h1><p>Every document the system holds, with its fingerprint (SHA-256) and every version it has seen. "
               "Compare a downloaded copy's fingerprint with the one shown here, or <a href=\"verify.html\">let your browser do it</a>.</p><div class=w><table><tr><th>Document</th><th>Status</th><th>SHA-256</th><th>Versions</th></tr>%s</table></div>"
               "%s%s<h2>Items that could not be checked</h2><ul>%s</ul>") % (
        srows, ("<h2>Context from other sources</h2><p>Pages from outside INEC, kept as context. <b>No figure, finding or result on this site comes from them.</b> "
                "The page address, the fingerprint and the time first seen are public. The copy itself is kept privately and can be shown to investigators or a court. "
                "What a page says is what its publisher said, not a fact checked by CivicLens.</p><div class=w><table><tr><th>Page</th><th>SHA-256</th><th>Seen</th></tr>%s</table></div>" % crows) if crows else "", tri_html, "".join("<li>%s: %s</li>" % (E(f["title"]), E("; ".join(f.get("withheld_reasons", [])) or f["status"])) for f in unchecked) or "<li>none</li>")
    pages["evidence.html"] = wrap("Evidence explorer", "Original documents, fingerprints and versions.", ev_body, "", base, "evidence.html", title)

    led = ""
    for a in feed["activity"]:
        if a["kind"] in LEDGER_KINDS or a["kind"] == "signed_off":
            led += "<tr><td><small>%s</small></td><td>%s</td><td>%s</td><td>%s</td><td>%s</td></tr>" % (
                E(a["ts"]), E(a["kind"]), E(a["text"]), E(a["author"]),
                ('<a href="f/%s.html">finding</a>' % E(a["finding_id"])) if a.get("finding_id") and any(f["id"] == a["finding_id"] for f in shown) else "")
    co_body = ("<h1>Corrections and responses</h1><p>Corrections, official replies, document changes and quarantines are appended here and never removed. "
               "Anyone can send a correction or response; it is attached to the finding it concerns, in full, under the author's name.</p>"
               "<div class=w><table><tr><th>When</th><th>What</th><th>Detail</th><th>By</th><th></th></tr>%s</table></div>") % (led or "<tr><td colspan=5>Nothing yet.</td></tr>")
    pages["corrections.html"] = wrap("Corrections and responses", "Append-only ledger.", co_body, "", base, "corrections.html", title)

    rel_txt = "".join("<li>%s</li>" % E(t) for t in [
        "Valid plus rejected votes against votes cast (must be equal)", "Collected plus uncollected PVCs against registered voters (must be equal)",
        "Votes cast against accredited voters (must not exceed)", "Accredited against registered voters (must not exceed)",
        "Votes cast against registered voters (must not exceed)", "Different sources reporting different values for the same figure"])
    m_body = ("<h1>Method</h1><h2>What it does</h2><p>It collects public documents, records a fingerprint of each, reads figures from the text with fixed rules, "
              "and recomputes the relationships below. All numbers come from ordinary code that anyone can rerun. No language model produces or alters a number.</p><ul>%s</ul>"
              "<h2>Evidence levels</h2><p><b>Established</b>: the figures reconcile exactly, or every figure is reported by at least two independent origins. "
              "<b>Preliminary</b>: one origin and automatic extraction; a person has not yet compared it with the original.</p>"
              "<h2>Published numbers (results)</h2><p>Only figures taken from forms that INEC itself has published are accepted, and each row links to the form and carries its fingerprint. "
              "Nothing is called or projected. The results tables list parties in alphabetical order. The Live page can show parties by votes or alphabetically, and shows each party's share of valid votes and the gap between the two highest as plain arithmetic on confirmed forms, always beside how much of the country is in. The same checks are run on every form in every place, "
              "with the same rules and no exceptions; the code is public so anyone can confirm that no party or place is treated differently. "
              "Every change after first publication is kept as a new version, and a form that INEC stops listing stays visible with its last figures. "
              "The changes pages list all of them. A difference is a difference between numbers, not a statement about anyone.</p>"
              "<h2>What it does not do</h2><ul><li>It does not accuse anyone or say why figures differ. Each finding lists other explanations.</li>"
              "<li>It uses public records only. It does not access INEC systems, BVAS devices or voter-level data.</li>"
              "<li>It cannot read scanned images or pages that need JavaScript yet, so some documents are missed.</li>"
              "<li>Figures are read automatically and can be wrong. That is why every figure links to its original.</li></ul>"
              "<h2>Privacy</h2><p>Documents that look like voter lists are set aside automatically and never published; phone numbers, emails and ID-like numbers are removed from excerpts. "
              "This is pattern based and can miss names in free text.</p><h2>Open source</h2><p>%s</p><h2>Corrections</h2><p>See the <a href=\"corrections.html\">ledger</a>.</p>"
              "<h2>Languages</h2><p>The full site is in English. Short plain summaries in <a href=\"ha.html\">Hausa</a>, <a href=\"yo.html\">Yoruba</a>, <a href=\"ig.html\">Igbo</a> and <a href=\"pcm.html\">Pidgin</a> are available. Each says whether a speaker has checked it.</p>") % (
        rel_txt, ('<a href="%s">Source code</a>' % E(safe_url(site.get("source_code_url")), quote=True)) if safe_url(site.get("source_code_url")) else "Source code link not yet set.")
    pages["method.html"] = wrap("Method", "How findings are produced and what they do not show.", m_body, "", base, "method.html", title)

    fcols = ["id", "evidence_level", "code", "scope", "title", "statement", "first_published", "last_checked"]
    frows = [dict(f) for f in shown]
    pages["data/findings.csv"] = to_csv(frows, fcols)
    pages["data/sources.csv"] = to_csv([{"id": s["id"], "title": s["title"], "url": s["url"], "status": s["status"], "sha256": s["sha256"],
                                         "scope": s["scope"], "origin_group": s["origin_group"]} for s in feed["sources"]],
                                       ["id", "title", "url", "status", "sha256", "scope", "origin_group"])
    pages["data/feed.json"] = json.dumps(feed, indent=2, ensure_ascii=False)
    lp = os.path.join(pub, "changelog.jsonl")
    if os.path.exists(lp):
        with open(lp, encoding="utf-8") as fh:
            pages["data/changelog.jsonl"] = fh.read()
    ap = os.path.join(pub, "anchors.txt")
    if os.path.exists(ap):
        with open(ap, encoding="utf-8") as fh:
            pages["data/anchors.txt"] = fh.read()
    kp = os.path.join(pub, "known_breaks.json")
    if os.path.exists(kp):
        with open(kp, encoding="utf-8") as fh:
            pages["data/known_breaks.json"] = fh.read()
    d_body = ("<h1>Data</h1><p>Free to use, with the source named. Journalists, universities and observers can reproduce every figure.</p><ul>"
              "<li><a href=\"data/feed.json\">feed.json</a>: everything, with a checksum (%s)</li><li><a href=\"data/findings.csv\">findings.csv</a></li>"
              "<li><a href=\"data/sources.csv\">sources.csv</a></li><li><a href=\"data/changelog.jsonl\">changelog.jsonl</a>: append-only history, each entry chained to the one before</li>"
              "<li><a href=\"data/anchors.txt\">anchors.txt</a>: the history's head at each release. Keep a copy elsewhere, then use the <a href=\"verify.html\">Verify</a> page</li>"
              "<li>Original documents: <a href=\"evidence.html\">evidence explorer</a></li>%s</ul>") % (E(feed["feed_sha256"][:16]), "<li><a href=\"data/known_breaks.json\">known_breaks.json</a>: breaks in the history that were found and acknowledged openly (nothing was edited or removed)</li>" if "data/known_breaks.json" in pages else "")
    pages["data.html"] = wrap("Data", "Downloadable data.", d_body, "", base, "data.html", title)
    pages.update(changes_pages(d, feed, site, base, title))
    pages["verify.html"] = verify_page(base, title)
    pages.update(results_pages(d, site, base, title, feed))
    pages.update(pvc_page(d, base, title))
    pages.update(irev_page(d, base, title))
    pages.update(submissions_page(d, base, title))
    pages.update(press_page(d, base, title))
    pages.update(live_page(d, base, title))
    pages.update(discrepancies_page(d, base, title))
    pages.update(chain_page(d, base, title))
    pages.update(others_page(d, base, title))
    try:
        import pages_extra as PX
        for fn in (PX.pulist_page, PX.declared_page, PX.legal_page, PX.incidents_page, PX.disclosures_page, PX.flags_page):
            pages.update(fn(d, base, title, wrap, E, money, safe_url))
        pages.update(PX.dates_page(d, base, title, wrap, E, money, safe_url, today))
        for pg, topics in (("irev.html", ("polling_unit_forms", "transmission")), ("chain.html", ("collation", "declaration")), ("live.html", ("transmission",))):
            note = PX.rule_note(d, topics, E)
            if note and pg in pages:
                k = pages[pg].find("</h1>")
                if k > 0:
                    pages[pg] = pages[pg][:k + 5] + note + pages[pg][k + 5:]
    except ImportError:
        pass
    try:
        import deepdiscovery as DD
        pages.update(DD.page(d, base, title, wrap, E))
    except ImportError:
        pass
    try:
        import rules_log as RL
        RL.record(d)
        pages.update(RL.page(d, base, title, wrap, E))
    except ImportError:
        pass
    try:
        import media as MD
        pages.update(MD.page(d, base, title, wrap, E))
    except ImportError:
        pass
    try:
        import hypotheses as HY
        pages.update(HY.page(d, base, title, wrap, E))
    except ImportError:
        pass
    try:
        import agreements as AG
        AG.run(d)
        pages.update(AG.page(d, base, title, wrap, E))
    except ImportError:
        pass
    try:
        import unitdir as UD
        pages.update(UD.page(d, base, title, wrap, E))
    except ImportError:
        pass
    try:
        import ocds as OC
        pages.update(OC.page(d, base, title, wrap, E))
    except ImportError:
        pass
    try:
        import named as NM
        pages.update(NM.page(d, base, title, wrap, E, extra=named_body(pub)))      # approved cases and names in published reports share one page
    except ImportError:
        pass
    try:
        import flagarchive as FA
        FA.run(d)
    except Exception:
        pass
    try:
        import merkle as MK
        pages.update(MK.page(d, base, title, wrap, E))
    except ImportError:
        pass
    try:
        import newsroom as NR
        import track as TK
        TK.run(d)
        pages.update(NR.commitments_page(d, base, title, wrap, E))
        pages.update(NR.calculator_page(d, base, title, wrap, E))
        pages.update(NR.charter_page(d, base, title, wrap, E))
        if "index.html" in pages:
            k = pages["index.html"].find("<h2>Election calendar</h2>")
            if k > 0:
                pages["index.html"] = pages["index.html"][:k] + NR.centre(d, E, today) + pages["index.html"][k:]
        cd = os.path.join(pub, "calc_defaults.json")
        os.makedirs(os.path.join(out, "data"), exist_ok=True)
        if os.path.exists(cd):
            shutil.copy(cd, os.path.join(out, "data", "calc_defaults.json"))
    except ImportError:
        pass
    try:
        import coverage as CV
        pages.update(CV.page(d, base, title, wrap, E))
        CV.write(d)
        os.makedirs(os.path.join(out, "data"), exist_ok=True)
        shutil.copy(os.path.join(pub, "coverage.json"), os.path.join(out, "data", "coverage.json"))
    except ImportError:
        pass
    try:
        import alerts as AL
        pages.update(AL.page(d, base, title, wrap, E))
        AL.write(d)
        for fn, dst in (("alerts.json", "data/alerts.json"), ("alerts.xml", "data/alerts.xml")):
            os.makedirs(os.path.join(out, "data"), exist_ok=True)
            shutil.copy(os.path.join(pub, fn), os.path.join(out, dst))
    except ImportError:
        pass
    try:
        import lang as LG
        import live as LV
        pages.update(LG.pages(d, wrap, E, safe_url, base, title, LV.snapshot(d)))
    except ImportError:
        pass
    # Explicit opt-in: historical secondary-source data, not live result certification.
    if site.get("historical_research") is True:
        import research_dashboard
        pages.update(research_dashboard.pages(wrap, E, base, title))
        pages["index.html"] = pages["index.html"].replace("<h2>Latest investigations</h2>", '<h2>Historical research</h2><p><a href="historical-research.html">Documentary verification of historical elections</a> (not live results).</p><h2>Latest investigations</h2>', 1)
    else:
        # Prevent stale historical pages after opt-out when building in place.
        for rel in ("historical-research.html", "data/historical-research.json", "data/historical-research-workflow.json"):
            target = os.path.join(out, rel)
            if os.path.isfile(target): os.unlink(target)
    # Historical funding is opt-in; never publish private transaction ledgers or AI archives.
    if site.get("historical_finance") is True:
        import finance_audit
        pages.update(finance_audit.pages(wrap, E, base, title))
        pages["index.html"] = pages["index.html"].replace("<h2>Latest investigations</h2>", '<p><a href="historical-finance.html">Historical election funding reconciliation</a></p><h2>Latest investigations</h2>', 1)
    else:
        for rel in ("historical-finance.html", "data/historical-finance.json"):
            target = os.path.join(out, rel)
            if os.path.isfile(target): os.unlink(target)
    # Historical graph: explicit opt-in, aggregate only.
    if site.get("historical_investigations") is True:
        import evidence_graph
        pages.update(evidence_graph.pages(wrap, E, base, title))
        pages["index.html"] = pages["index.html"].replace("<h2>Latest investigations</h2>", '<p><a href="investigations.html">Historical election and financial research status</a></p><h2>Latest investigations</h2>', 1)
    else:
        for rel in ("investigations.html", "data/investigation-summary.json"):
            target = os.path.join(out, rel)
            if os.path.isfile(target): os.unlink(target)
    # Public current proof summaries require an explicit election selection. No raw proof export.
    if isinstance(site.get("documentary_summary_election"), str) and site["documentary_summary_election"].strip():
        import research_dashboard
        _proof_summary = research_dashboard.live_summary(d, site["documentary_summary_election"])
        pages["data/documentary-summary.json"] = json.dumps(_proof_summary, indent=2)
        _proof_body = ("<h1>Current local documentary checks</h1><p>%s</p><p>Local records: %s</p><p>Check counts: %s</p><p><a href=\"data/documentary-summary.json\">Download aggregate summary</a></p>" % (E(_proof_summary["limitation"]), money(_proof_summary["units"]), E(str(_proof_summary["checks"]))))
        pages["documentary-summary.html"] = wrap("Current documentary checks", _proof_summary["limitation"], _proof_body, "", base, "documentary-summary.html", title)
        pages["index.html"] = pages["index.html"].replace("<h2>Latest investigations</h2>", '<p><a href="documentary-summary.html">Current local documentary verification</a></p><h2>Latest investigations</h2>', 1)
    else:
        for rel in ("documentary-summary.html", "data/documentary-summary.json"):
            target = os.path.join(out, rel)
            if os.path.isfile(target): os.unlink(target)
    pages["register.html"] = register_page(site.get("register_bridge"), feed, base, title)
    if base:
        urls = [base.rstrip("/") + "/" + p for p in pages if p.endswith(".html")]
        pages["sitemap.xml"] = '<?xml version="1.0" encoding="UTF-8"?><urlset xmlns="http://www.sitemaps.org/schemas/sitemap/0.9">%s</urlset>' % "".join(
            "<url><loc>%s</loc></url>" % E(u) for u in urls)
        pages["robots.txt"] = "User-agent: *\nAllow: /\nSitemap: %s/sitemap.xml\n" % base.rstrip("/")
    for p, content in pages.items():
        path = os.path.join(out, p)
        os.makedirs(os.path.dirname(path), exist_ok=True)
        with open(path, "w", encoding="utf-8", newline="\n") as fh:
            fh.write(content)
    js = os.path.join(os.path.dirname(os.path.abspath(__file__)), "assets", "verify.js")
    if not os.path.exists(js):
        raise SystemExit("assets/verify.js is missing. Copy the assets folder next to civiclens_site.py (it ships in civiclens_toolchain.zip).")
    shutil.copy(js, os.path.join(out, "verify.js"))
    ljs = os.path.join(os.path.dirname(os.path.abspath(__file__)), "assets", "live.js")
    if not os.path.exists(ljs):
        raise SystemExit("assets/live.js is missing. Copy the assets folder next to civiclens_site.py.")
    shutil.copy(ljs, os.path.join(out, "live.js"))
    cjs = os.path.join(os.path.dirname(os.path.abspath(__file__)), "assets", "calc.js")
    if os.path.exists(cjs):
        shutil.copy(cjs, os.path.join(out, "calc.js"))
    try:
        import live
        live.write(d)
        shutil.copy(os.path.join(pub, "live.json"), os.path.join(out, "data", "live.json"))
    except Exception:
        pass
    copy_social_cards(pub, out)
    rd = os.path.join(pub, "results")
    if os.path.isdir(rd):
        os.makedirs(os.path.join(out, "data", "results"), exist_ok=True)
        for fn in os.listdir(rd):
            shutil.copy(os.path.join(rd, fn), os.path.join(out, "data", "results", fn))
    md_ = os.path.join(pub, "media")
    if os.path.isdir(md_):
        os.makedirs(os.path.join(out, "data", "media"), exist_ok=True)
        for fn in os.listdir(md_):
            shutil.copy(os.path.join(md_, fn), os.path.join(out, "data", "media", fn))
    pd_ = os.path.join(pub, "pvc")
    if os.path.isdir(pd_):
        os.makedirs(os.path.join(out, "data", "pvc"), exist_ok=True)
        for fn in os.listdir(pd_):
            shutil.copy(os.path.join(pd_, fn), os.path.join(out, "data", "pvc", fn))
    dd = os.path.join(pub, "disclosures")
    if os.path.isdir(dd):
        os.makedirs(os.path.join(out, "data", "disclosures"), exist_ok=True)
        for fn in os.listdir(dd):
            shutil.copy(os.path.join(dd, fn), os.path.join(out, "data", "disclosures", fn))
    ev = os.path.join(pub, "evidence")
    if os.path.isdir(ev):
        shutil.copytree(ev, os.path.join(out, "evidence"), dirs_exist_ok=True)
    return {"pages": len(pages), "findings": len(shown), "out": out}


def main(argv=None):
    ap = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    sub = ap.add_subparsers(dest="cmd", required=True)
    b = sub.add_parser("build")
    b.add_argument("dir")
    b.add_argument("--out")
    b.add_argument("--today")
    a = ap.parse_args(argv)
    print(json.dumps(build(a.dir, a.out, a.today)))
    return 0


if __name__ == "__main__":
    sys.exit(main())
