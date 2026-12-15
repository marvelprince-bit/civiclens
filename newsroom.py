"""Pages that make the platform useful to a visitor: the live investigation centre for the home page, the promise tracker, a calculator anyone can run, and the charter."""
import json
import os

import alerts
import commitments
import coverage
import track

CHARTER = [
    ("Independent. Transparent. Accountable.", ""),
    ("", "CivicLens exists to make public electoral evidence accessible to everyone."),
    ("", "No political party, public official, government institution, donor or founder is exempt from scrutiny."),
    ("", "Evidence takes precedence over personal interests."),
    ("", "Every published finding must distinguish established facts, preliminary observations and unresolved allegations."),
    ("", "CivicLens will acknowledge its mistakes, protect citizens' private information and preserve its correction history."),
    ("", "Its methodology and public calculations will remain open to independent examination."),
    ("", "The institution serves the public interest, not any individual or political organization."),
]


def centre(d, E, today=""):
    """Numbers for the top of the home page. A dash means none yet, not zero found."""
    s = coverage.snapshot(d) or {}
    al = alerts.collect(d)
    day = str(today)[:10]
    recent = [a for a in al if day and (a["seen_at"] or "")[:10] == day] if day else []

    def t(v, label, href=""):
        txt = "-" if v in (None, 0) and v != 0 else "{:,}".format(v)
        return "<a class=tile href=\"%s\" style=\"text-decoration:none;color:inherit\"><span class=tv>%s</span><br>%s</a> " % (E(href), txt, E(label)) if href else "<span class=tile><span class=tv>%s</span><br>%s</span> " % (txt, E(label))
    dd = s.get("documents_discovered", {})
    da = s.get("documents_analysed", {})
    pn = s.get("pending", {})
    tiles = (t(dd.get("forms_listed", 0) + dd.get("other_documents_kept", 0), "documents discovered", "coverage.html") + t(da.get("forms_read_by_ai", 0), "forms analysed", "coverage.html") +
             t(len(recent), "changes seen today", "alerts.html") + t(len(al), "changes recorded in all", "alerts.html") + t(s.get("unresolved_discrepancies", 0), "unresolved discrepancies", "discrepancies.html") +
             t(len(s.get("unavailable_sources", [])), "sources unavailable", "coverage.html") + t(s.get("corrected_findings", 0), "records corrected", "alerts.html") +
             t((pn.get("forms_waiting_to_be_kept", 0) + pn.get("forms_waiting_to_be_read", 0)), "forms still waiting", "coverage.html"))
    last = (s.get("last_successful_update") or "")[:19].replace("T", " ")
    return ("<h2>Live investigation centre</h2><div class=tiles>%s</div><p class=m>Last successful update: %s. A dash means nothing recorded yet, which is not the same as nothing found. "
            "What CivicLens could not look at is on the <a href=\"coverage.html\">coverage page</a>.</p>") % (tiles, E(last or "none yet"))


def commitments_page(d, base, title, wrap, E):
    rows = commitments.read(d)
    intro = ("<h1>Promises and recommendations</h1><div class=box>Each line is a commitment or recommendation. <b>CivicLens does not judge whether it was met.</b> "
             "The documents collected automatically are searched for ones that talk about the same subject, and those are listed with the date they were first seen and the terms that matched. "
             "A match means a document discusses the subject, not that it shows anything was done or not done. Read the documents and decide. "
             "If a person or an organisation has supplied a status with a named document, it is shown separately and labelled as supplied. File: <a href=\"data/results/commitments.csv\">commitments.csv</a>.</div>")
    if not rows:
        return {"commitments.html": wrap("Promises and recommendations", "Commitments and the documents that bear on them.", intro + "<p>No commitments have been loaded yet.</p>", "", base, "commitments.html", title)}
    m = track.read(d)
    out = ""
    for r in rows:
        docs = m.get((r["body"], r["reference"]), [])
        dl = "".join("<li>%s <small>first seen %s · matched: %s</small></li>" % (
            ("<a href=\"%s\" rel=noopener>%s</a>" % (E(x["url"]), E(x["title"] or x["url"]))) if x["url"].startswith("http") else E(x["title"] or "document kept privately"),
            E(x["first_seen"][:10]), E(", ".join(x["terms"]))) for x in docs[:15])
        supplied = ("<p><small>Status supplied by a source: %s (<a href=\"%s\" rel=noopener>document</a>)</small></p>" % (E(commitments.STATUS[r["status"]]), E(r["evidence_url"]))) if r["status"] != "no_document_found" and r["evidence_url"].startswith("http") else ""
        out += "<article><h2>%s</h2><p>%s%s</p>%s<p><b>%d document%s may bear on this</b> (keyword match, not assessed)</p>%s</article>" % (
            E(r["reference"]), E(r["commitment"]), (" <a href=\"%s\" rel=noopener>where made</a>" % E(r["commitment_url"])) if r["commitment_url"].startswith("http") else "", supplied,
            len(docs), "" if len(docs) == 1 else "s", ("<ul>" + dl + "</ul>") if dl else "<p class=m>None found yet among the documents collected so far. That says nothing about whether it was done.</p>")
    return {"commitments.html": wrap("Promises and recommendations", "Commitments and the documents that bear on them.", intro + out, "", base, "commitments.html", title)}


def calculator_page(d, base, title, wrap, E):
    body = ("<h1>Verify it yourself</h1><div class=box>Type any two figures from a public document and the page does the arithmetic in front of you. "
            "<b>A remainder is a calculation, not confirmation of anything.</b> A share of invalid records is not a share of fictitious people. "
            "Nothing is sent anywhere: the sum runs on your phone. If the operator has loaded published figures, they appear below with their source. You can change every number.</div>"
            "<div id=calc><noscript><p>This page needs its one small script. The sum is: share = flagged divided by total, times 100; remainder = total minus flagged.</p></noscript></div>"
            "<div id=defaults></div>")
    return {"calculate.html": wrap("Verify it yourself", "A calculator for checking published figures.", body, "", base, "calculate.html", title, script="calc.js")}


def charter_page(d, base, title, wrap, E):
    h = "<h1>The CivicLens Charter</h1><div class=box><b>Draft.</b> This is the proposed charter. It becomes binding only when the people who run CivicLens adopt it publicly, with their names. A lawyer and an independent reviewer should read it first.</div>"
    for head, line in CHARTER:
        h += ("<h2>%s</h2>" % E(head)) if head else "<p>%s</p>" % E(line)
    return {"charter.html": wrap("Charter", "The proposed CivicLens charter.", h, "", base, "charter.html", title)}
