"""Pages for: polling unit list changes, INEC declarations, rules text, key dates, incident counts. Called from civiclens_site.build()."""
import json
import os
from datetime import date


def _src(E, safe_url, url, name=""):
    u = safe_url(url)
    return ('<a href="%s" rel="noopener nofollow">%s</a>' % (E(u, quote=True), E(name or u))) if u else E(name or "no link given")


def _fp(sha):
    return (sha or "no document kept")[:16]


def pulist_page(d, base, title, wrap, E, money, safe_url):
    import pulist
    data = pulist.read(d)
    intro = ("<h1>Polling unit list changes</h1><div class=box>Every version of INEC's list of polling units that has been loaded is kept, and each change between one version and the next is listed below: units added, "
             "removed, renamed, moved to another ward, LGA or state, or with a different number of registered voters. <b>A change in the list is not a finding about why it changed.</b> Units are created, wards are redrawn "
             "and names are corrected for ordinary reasons. The point is that anyone can see what changed and when it was first seen here. The list holds no voter-level data.</div>")
    if not data["snapshots"]:
        body = intro + "<p>No polling unit list has been loaded yet.</p>"
    else:
        rows = "".join("<tr><td>%s</td><td>%s</td><td class=n>%s</td><td class=mono>%s</td><td>%s</td></tr>" % (E(s["label"]), E(s["as_of"] or "not stated"), money(s["rows"]), E(s["snap_id"][:16]), _src(E, safe_url, s["source_url"])) for s in data["snapshots"])
        body = intro + "<h2>Versions held</h2><div class=w><table style=\"min-width:620px\"><tr><th>Version</th><th>As of</th><th>Units</th><th>Fingerprint</th><th>Source</th></tr>%s</table></div>" % rows
        ch = data["changes"]
        if ch:
            cnt = {}
            for c in ch:
                cnt[(c["label"], c["change"])] = cnt.get((c["label"], c["change"]), 0) + 1
            body += "<h2>Counts</h2><ul>%s</ul>" % "".join("<li>%s: %s %s</li>" % (E(k[0]), money(v), E(pulist.CHANGES[k[1]].lower())) for k, v in sorted(cnt.items()))
            body += "<h2>Changes</h2><div class=w><table style=\"min-width:620px\"><tr><th>Version</th><th>Unit</th><th>Change</th><th>Before</th><th>After</th></tr>%s</table></div>" % "".join(
                "<tr><td>%s</td><td class=mono>%s</td><td>%s</td><td>%s</td><td>%s</td></tr>" % (E(c["label"]), E(c["pu_code"]), E(pulist.CHANGES[c["change"]]), E(c["before"]), E(c["after"])) for c in ch[:300])
            if len(ch) > 300:
                body += "<p><small>Showing 300 of %s changes. All are in the CSV.</small></p>" % money(len(ch))
        else:
            body += "<p>Only one version has been loaded, so there is nothing to compare yet.</p>"
        body += "<p><a href=\"data/results/pu_list_changes.csv\">All changes as CSV</a> · <a href=\"verify.html#results/pu_list_changes.csv\">check the file fingerprint</a></p>"
    return {"pulist.html": wrap("Polling unit list changes", "Every change in INEC's polling unit list, with before and after.", body, "", base, "pulist.html", title)}


def declared_page(d, base, title, wrap, E, money, safe_url):
    import declared
    import results as R
    rows = declared.read(d)
    intro = ("<h1>What INEC announced</h1><div class=box>This page records what INEC announced, at which level, on what date, with the document it came from. It is a record of INEC's statement. "
             "<b>CivicLens does not make, confirm or dispute any declaration.</b> The declaration date starts the legal time limits shown on the <a href=\"dates.html\">Key dates</a> page. "
             "Totals that INEC published as figures, and whether they match the forms beneath them, are on the <a href=\"chain.html\">Collation chain</a> page. If INEC changes a record, the earlier version stays here.</div>")
    if not rows:
        return {"announced.html": wrap("INEC announcements", "A record of INEC's declarations with dates and sources.", intro + "<p>No declarations have been recorded yet.</p>", "", base, "announced.html", title)}
    try:
        import live
        import others
        allu = {k: v["units"] for k, v in R.read_all(d).items()}
    except Exception:
        allu = {}
    out = ""
    for el in sorted({r["election"] for r in rows}):
        body = ""
        for r in [x for x in rows if x["election"] == el]:
            place = {"national": "National", "state": r["state"], "lga": "%s, %s" % (r["lga"], r["state"]), "ward": "%s, %s, %s" % (r["ward"], r["lga"], r["state"]), "pu": "%s, %s, %s" % (r["ward"], r["lga"], r["state"])}[r["level"]]
            stated = (E(r["statement"]) or "no statement text") + ((" · %s%s" % (E(r["party"]), (" " + money(r["votes"])) if r["votes"] is not None else "")) if r["party"] or r["votes"] is not None else "")
            forms = ""
            if r["party"] and r["level"] != "pu":
                try:
                    cu = [u for u in allu.get(el, []) if not u["withdrawn"] and (u.get("source") or "inec") in live.CONFIRMED]
                    v, n = others.inec_value(cu, {"level": r["level"], "state": r["state"], "lga": r["lga"], "ward": r["ward"], "pu_code": "", "metric": "party_votes", "party": r["party"]})
                    forms = "Confirmed forms loaded here so far: %s votes for %s from %s units. Not a comparison: forms may be incomplete." % (money(v), E(r["party"]), money(n)) if v is not None else "No confirmed forms loaded here for this place."
                except Exception:
                    forms = ""
            earlier = ("; earlier record: " + ", ".join(E(x["declared_at"]) for x in r["earlier"])) if r["earlier"] else ""
            body += "<tr><td>%s</td><td>%s</td><td>%s</td><td class=n>%s%s</td><td>%s<br><small>%s</small></td><td>%s<br><span class=mono>%s</span></td></tr>" % (
                E(r["office"]), E(r["level"].upper() if r["level"] == "pu" else r["level"].capitalize()), E(place), E(r["declared_at"]), E(earlier), stated, forms, _src(E, safe_url, r["source_url"]), E(_fp(r["doc_sha256"])))
        out += "<h2>%s</h2><div class=w><table style=\"min-width:760px\"><tr><th>Office</th><th>Level</th><th>Place</th><th>Declared</th><th>INEC's statement</th><th>Source and document fingerprint</th></tr>%s</table></div>" % (E(el), body)
    out += "<p><a href=\"data/results/declared.csv\">All records as CSV</a> · <a href=\"verify.html#results/declared.csv\">check the file fingerprint</a></p>"
    return {"announced.html": wrap("INEC announcements", "A record of INEC's declarations with dates and sources.", intro + out, "", base, "announced.html", title)}


def legal_page(d, base, title, wrap, E, money, safe_url):
    import legal
    rows = legal.read(d)
    intro = ("<h1>Rules</h1><div class=box>What the law and INEC's rules say about result forms, transmission, collation, declaration and petitions, <b>copied exactly from the official source</b> with a link to it. "
             "CivicLens does not write, summarise or interpret the law, and nothing here is legal advice. Text is marked <b>confirmed</b> only when a named lawyer has checked that it is exact, current and correctly cited. "
             "Other pages show a rule beside the numbers only for confirmed text. Where the text has not been copied yet, the provision to read is listed with its link.</div>")
    if not rows:
        return {"legal.html": wrap("Rules", "The text of the law and INEC's rules, copied from the official source.", intro + "<p>No provisions have been loaded yet.</p>", "", base, "legal.html", title)}
    out = ""
    for topic, label in legal.TOPICS.items():
        rs = [r for r in rows if r["topic"] == topic]
        if not rs:
            continue
        out += "<h2>%s</h2>" % E(label)
        for r in sorted(rs, key=lambda x: (x["instrument"], x["provision"])):
            badge = {"confirmed": "<span class=\"b established\">confirmed by %s on %s</span>" % (E(r["confirmed_by"]), E(r["confirmed_on"])), "to be confirmed": "<span class=\"b preliminary\">text copied, not yet confirmed by a lawyer</span>",
                     "to be read": "<span class=\"b plan\">text not yet copied: read it at the source</span>"}[r["state"]]
            out += "<article><b>%s, %s</b> %s<br>%s%s<p><small>Source: %s%s</small></p></article>" % (
                E(r["instrument"]), E(r["provision"]), badge, ("<pre>%s</pre>" % E(r["text"])) if r["text"] else "", ("<p>%s</p>" % E(r["note"])) if r["note"] else "",
                _src(E, safe_url, r["source_url"], r["source_name"]), (" · as of %s" % E(r["as_of"])) if r["as_of"] else "")
    out += "<p><a href=\"data/results/rules.csv\">All provisions as CSV</a></p>"
    return {"legal.html": wrap("Rules", "The text of the law and INEC's rules, copied from the official source.", intro + out, "", base, "legal.html", title)}


def dates_page(d, base, title, wrap, E, money, safe_url, today=None):
    import dates
    today = today or date.today()
    items = dates.timeline(d, today)
    intro = ("<h1>Key dates</h1><div class=box>Election days, the voter register date, declarations, petitions filed and the legal time limits that follow. Dates entered from a source show that source. "
             "Rows marked <b>computed</b> are plain calendar arithmetic by CivicLens from the rule cited beside them, counted from the day after the event. Courts count time in their own ways, so "
             "<b>a lawyer must confirm any computed date before anyone relies on it</b>. Days left are counted from %s, the day this page was built.</div>" % E(today.isoformat()))
    if not items:
        return {"dates.html": wrap("Key dates", "Election days, petition deadlines and other dates, with sources.", intro + "<p>No dates have been loaded yet.</p>", "", base, "dates.html", title)}

    def when(i):
        n = i["days_left"]
        return "today" if n == 0 else ("in %s day%s" % (money(n), "" if n == 1 else "s") if n > 0 else "%s day%s ago" % (money(-n), "" if n == -1 else "s"))

    def row(i):
        basis = ("<b>computed</b>. %s<br><small>%s</small>" % (E(i["note"]), E(i["cite"]))) if i["computed"] else (("confirmed" if i["confirmed"] else "not yet confirmed") + ": " + _src(E, safe_url, i["source_url"], i["source_name"]) + ((" · " + E(i["note"])) if i["note"] else ""))
        return "<tr><td class=n>%s</td><td class=n>%s</td><td>%s</td><td>%s<br><small>%s</small></td><td>%s</td></tr>" % (E(i["on"].isoformat()), E(when(i)), E(i["label"]), E(i["area"]), E(i["election"]), basis)

    head = "<div class=w><table style=\"min-width:700px\"><tr><th class=n>Date</th><th class=n>When</th><th>What</th><th>For</th><th>Basis</th></tr>%s</table></div>"
    up, past = [i for i in items if i["days_left"] >= 0], [i for i in items if i["days_left"] < 0]
    out = "<h2>Coming up</h2>" + (head % "".join(row(i) for i in up) if up else "<p>Nothing ahead.</p>")
    if past:
        out += "<h2>Past</h2>" + head % "".join(row(i) for i in reversed(past))
    out += "<p><a href=\"data/results/key_dates.csv\">Entered dates as CSV</a> · <a href=\"legal.html\">Rules</a> · <a href=\"announced.html\">What INEC announced</a></p>"
    return {"dates.html": wrap("Key dates", "Election days, petition deadlines and other dates, with sources.", intro + out, "", base, "dates.html", title)}


def incidents_page(d, base, title, wrap, E, money, safe_url):
    import incidents
    rows = incidents.read(d)
    intro = ("<h1>Incident counts</h1><div class=box>Counts of incidents reported by observer groups, media, parties and others, shown <b>one source at a time as that source reported it, not verified by CivicLens</b>. "
             "Counts from different sources are never added together, because two groups may have seen the same incident. Only counts are kept here: no names, no descriptions of individuals. "
             "Saved copies of source documents are held in a private archive and only their fingerprints are public.</div>")
    if not rows:
        return {"incidents.html": wrap("Incident counts", "Incident counts reported by observers and others, by source, not verified.", intro + "<p>No counts have been loaded yet.</p>", "", base, "incidents.html", title)}
    out = ""
    for el in sorted({r["election"] for r in rows}):
        by = {}
        for r in rows:
            if r["election"] == el:
                by.setdefault(r["source_name"], []).append(r)
        for name in sorted(by, key=str.lower):
            rs = by[name]
            body = "".join("<tr><td>%s</td><td>%s</td><td class=n>%s</td><td>%s</td><td class=mono>%s</td></tr>" % (
                E(((r["lga"] + ", ") if r["lga"] else "") + (r["state"] or "National")), E(incidents.CATEGORIES[r["category"]]), money(r["count"]),
                E(r["as_of"] or "not stated") + ((" · earlier: " + ", ".join(money(x["count"]) for x in r["earlier"])) if r["earlier"] else ""), E(_fp(r["doc_sha256"]))) for r in rs[:300])
            out += "<article><h2>%s</h2><p>%s · %s · <small>reported by the source, not verified by CivicLens</small><br>%s</p><div class=w><table style=\"min-width:620px\"><tr><th>Place</th><th>Kind</th><th>Count reported</th><th>As of</th><th>Document fingerprint</th></tr>%s</table></div>%s</article>" % (
                E(name), E(el), E(incidents.TYPES.get(rs[0]["source_type"], "Other")), ("Link given by the source: " + _src(E, safe_url, rs[0]["source_url"])) if safe_url(rs[0]["source_url"]) else "No link given.",
                body, ("<p><small>Showing 300 of %s rows. All are in the CSV.</small></p>" % money(len(rs))) if len(rs) > 300 else "")
    out += "<p><a href=\"data/results/incidents.csv\">All counts as CSV</a> · <a href=\"verify.html#results/incidents.csv\">check the file fingerprint</a></p>"
    return {"incidents.html": wrap("Incident counts", "Incident counts reported by observers and others, by source, not verified.", intro + out, "", base, "incidents.html", title)}


def rule_note(d, topics, E):
    """A small box of confirmed rule text for a page, or ''."""
    try:
        import legal
        rs = []
        for t in topics:
            rs += legal.rule_box(d, t)
    except Exception:
        return ""
    if not rs:
        return ""
    return "<div class=box><b>What the rules say</b> (copied from the official text, confirmed by a lawyer; see <a href=\"legal.html\">Rules</a>)" + "".join(
        "<p><small>%s, %s</small><br>%s</p>" % (E(r["instrument"]), E(r["provision"]), E(r["text"][:700] + ("..." if len(r["text"]) > 700 else ""))) for r in rs[:4]) + "</div>"


def disclosures_page(d, base, title, wrap, E, money, safe_url):
    import disclosure
    rows = disclosure.read(d)
    intro = ("<h1>Disclosures</h1><div class=box>When a tribunal, a court or anyone else asks for the documents behind a number, CivicLens hands over everything it holds about the places named, in one package that "
             "can be checked without trusting us, with nothing personal in it. <b>Every request and every release is listed here.</b> Who asked is shown only as a type and a case reference. "
             "Each package carries a fingerprint, so anyone can check that what was handed over is what is listed. Files that members of the public sent us are never included, only their published, redacted records. "
             "Package contents, in plain words: INEC's own forms as archived, every machine reading and every person's entry about them, every discrepancy and its history, the private suspicion leads and who checked them, "
             "the figures, and the public history.</div>")
    if not rows:
        return {"disclosures.html": wrap("Disclosures", "Every request for documents and every release, listed in public.", intro + "<p>No requests yet.</p>", "", base, "disclosures.html", title)}
    body = ""
    for r in rows:
        units = json.loads(r["units"])
        link = ("<a href=\"data/disclosures/%s.zip\">download</a>" % E(r["id"], quote=True)) if os.path.exists(os.path.join(d, "public", "disclosures", r["id"] + ".zip")) else "handed to the requester"
        body += "<tr><td class=n>%s</td><td>%s</td><td>%s</td><td>%s</td><td>%s</td><td>%s%s</td></tr>" % (
            E(r["received_at"][:10]), E(disclosure.TYPES[r["requester_type"]]), E(r["ref"]), E(r["election"] + ((": %d units" % len(units)) if units else ": whole election")), E(r["status"].capitalize()),
            E(r["reason"] or ""), ("<br><span class=mono>%s</span><br>%s" % (E(r["package_sha256"] or ""), link)) if r["status"] == "released" else "")
    out = "<div class=w><table style=\"min-width:700px\"><tr><th>Received</th><th>From</th><th>Reference</th><th>Covers</th><th>Status</th><th>Package</th></tr>%s</table></div>" % body
    return {"disclosures.html": wrap("Disclosures", "Every request for documents and every release, listed in public.", intro + out, "", base, "disclosures.html", title)}


def inv_cfg(d):
    import investigator as inv
    try:
        return inv.load_config(d)
    except Exception:
        return {}


STATUS_WORDS = {"unchecked": "Not yet checked by a person", "seen_by_one": "Checked: one person saw it", "confirmed": "Checked: a person saw it", "not_seen_by_one": "Checked: one person did not see it",
                "disputed": "Checked: people disagree", "unclear": "Checked: unclear"}


def flags_page(d, base, title, wrap, E, money, safe_url):
    import suspect
    rows = suspect.public_rows(d)
    on = bool((inv_cfg(d).get("suspicions") or {}).get("public_flags"))
    if not rows:
        msg = ("No flags to list yet." if on else "Flags on individual forms are not published. Only the numbers are public, on the <a href=\"live.html\">Live</a> page. A person checks flags before any detail goes out.")
        return {"flags.html": wrap("Flags on forms", "Preliminary flags on result forms, with INEC links.", "<h1>Flags on forms (preliminary)</h1><div class=box>" + msg + "</div>", "", base, "flags.html", title)}
    intro = ("<h1>Flags on forms (preliminary)</h1><div class=box><b>Preliminary.</b> The AI reader noticed something on these forms that is worth a second look, such as overwriting or an empty signature box. "
             "A flag is not a finding. It says nothing about why, or who. The AI can be wrong, and the form link is there so that you can look yourself. Each flag says whether a person has checked it. "
             "Flags a person has dismissed are not listed. The numbers are also on the <a href=\"live.html\">Live</a> page.</div>")
    body = "".join("<tr><td>%s<br><small>%s, %s, %s</small></td><td>%s</td><td>%s</td><td>%s</td></tr>" % (
        E(r["pu_code"]), E(r["ward"]), E(r["lga"]), E(r["state"]), E(r["flag"]), E(STATUS_WORDS.get(r["status"], r["status"])),
        ("<a href=\"%s\" rel=noopener>INEC form</a>" % E(r["form_url"])) if safe_url(r["form_url"]) else "no link") for r in rows[:500])
    more = ("<p class=m>Showing 500 of %d. The rest are in <a href=\"data/results/flags.csv\">flags.csv</a>.</p>" % len(rows)) if len(rows) > 500 else ""
    return {"flags.html": wrap("Flags on forms", "Preliminary flags on result forms, with INEC links.", intro + "<div class=sc><table><tr><th>Polling unit</th><th>Flag</th><th>Status</th><th>Form</th></tr>" + body + "</table></div>" + more, "", base, "flags.html", title)}
