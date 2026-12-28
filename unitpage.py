"""Public pages "My polling unit" (/unit?code=13/02/03/005) and "2027 contests" (/contests). Read-only, plain HTML, everything escaped.

A unit page shows, for every election: where the unit is in INEC's list, how many witness photos CivicLens holds (never the photos or who sent them), whether the unit is
in the random sample and still needs a photo, the figures read from the witness photo (only once the AI accuracy gate is passed; unclear digits shown as ?),
the figures CivicLens holds from INEC's form, and every line published about the unit.
"""
import html
import json

import agents as A
import ag_collation as COL
import ag_crosscheck as XC
import capture as CP
import contests
import intake as IN

E = html.escape
STYLE = ("body{font:15px/1.5 system-ui,sans-serif;max-width:900px;margin:0 auto;padding:14px;color:#17201b}h1{font-size:20px}h2{font-size:17px;margin-top:22px}"
         "table{border-collapse:collapse;margin:8px 0}td,th{border:1px solid #d7ddd9;padding:4px 8px;text-align:left;font-size:14px}th{background:#f1f4f2}"
         ".m{color:#5b665f;font-size:13px}li{margin:0 0 10px}input{font:inherit;padding:8px;border:1px solid #d7ddd9;border-radius:6px}button{font:inherit;padding:8px 12px}")


def _wrap(title, body):
    return ("<!doctype html><html lang=en><head><meta charset=utf-8><meta name=viewport content='width=device-width,initial-scale=1'><title>%s</title><style>%s</style></head>"
            "<body><p class=m><a href='/records'>Public records</a> &middot; <a href='/unit'>My polling unit</a> &middot; <a href='/contests'>2027 contests</a> &middot; <a href='/ladder'>Collation ladder</a> &middot; "
            "<a href='/check'>Check or challenge</a></p>%s<p class=m>Arithmetic and comparisons only, not a statement about cause. Only INEC returns candidates.</p></body></html>"
            % (E(title), STYLE, body))


def _search(code=""):
    return ("<form method=get action='/unit'><label>Polling unit code <input name=code value='%s' placeholder='13/02/03/005'></label> <button>Show</button></form>" % E(code))


def unit_page(d, code):
    code = (code or "").strip()
    if not code:
        return _wrap("My polling unit", "<h1>My polling unit</h1>" + _search())
    if not IN.CODE.fullmatch(code):
        return _wrap("My polling unit", "<h1>My polling unit</h1><p>That does not look like a polling unit code (for example 13/02/03/005).</p>" + _search(code))
    db = A.open_db(d)
    try:
        out = ["<h1>Polling unit %s</h1>" % E(code), _search(code)]
        cfg = CP.cfg(d)
        gate = A.gate_ok(d)
        area = None
        for el in cfg["elections"]:
            area = COL.unit_areas(db, el).get(code) or area
            if area:
                break
        if area:
            out.append("<p>%s, %s LGA, %s ward. Registered voters in INEC's list: %s.</p>" % (E(area[0]), E(area[1]), E(area[2]), E(A.fmt(area[3])) if area[3] is not None else "not listed"))
        else:
            out.append("<p class=m>This code is not in the polling unit list loaded here.</p>")
        inec = XC.latest_inec(db)
        for el, label in cfg["elections"].items():
            n = db.execute("SELECT COUNT(*) FROM captures c JOIN submissions s ON s.id=c.submission_id WHERE s.election=? AND s.pu_code=?", (el, code)).fetchone()[0]
            try:
                insample = db.execute("SELECT 1 FROM coverage_sample WHERE election=? AND pu_code=?", (el, code)).fetchone()
            except Exception:
                insample = None
            reads = [r for r in A.readings(db, el) if r["pu_code"] == code]
            row = inec.get((el, code))
            if not (n or insample or reads or row):
                continue
            out.append("<h2>%s</h2><p>Witness photos held: %d.%s</p>" % (E(label), n, " In the random sample" + ("; a photo is still needed." if not n else ".") if insample else ""))
            rows = sorted({k for r in reads for k in r["values"]} | (set(XC.inec_values(row, row["parties"])) if row else set()))
            if rows and (gate or row):
                head = "".join("<th>Photo %s</th>" % E(r["sha"][:12]) for r in (reads if gate else [])) + ("<th>INEC form (version %d)</th>" % row["version"] if row else "")
                body = ""
                iv = XC.inec_values(row, row["parties"]) if row else {}
                for k in rows:
                    cells = "".join("<td>%s</td>" % E(A.fmt(r["values"].get(k))) for r in (reads if gate else []))
                    if row:
                        cells += "<td>%s</td>" % E(A.fmt(iv.get(k)) if iv.get(k) is not None else "")
                    body += "<tr><th>%s</th>%s</tr>" % (E(k), cells)
                out.append("<table><tr><th></th>%s</tr>%s</table>" % (head, body))
            if reads and not gate:
                out.append("<p class=m>Figures read from witness photos are shown once the AI readers have passed the accuracy test.</p>")
        lines = [r for r in db.execute("SELECT at, kind, text FROM agent_published WHERE text LIKE ? ORDER BY at DESC LIMIT 200", ("%" + code + "%",))]
        out.append("<h2>Published about this unit</h2>")
        out.append("<ul>%s</ul>" % "".join("<li><span class=m>%s, %s</span><br>%s</li>" % (E(r[0]), E(r[1]), E(r[2])) for r in lines) if lines else "<p class=m>Nothing published.</p>")
        return _wrap("Polling unit " + code, "".join(out))
    finally:
        db.close()


def contests_page(d):
    x = contests.directory(d)
    c = x["counts"]
    rows = "".join("<tr><td>%s</td><td>%s</td><td>%d</td><td>%d</td><td>%s</td></tr>" % (E(s["state"]), "yes" if s["governorship"] else "no", s["senate_districts"], s["federal_constituencies"],
                                                                         s["state_constituencies"] if s["state_constituencies"] is not None else "from INEC's list") for s in x["states"])
    body = ("<h1>2027 contests</h1><p>%d contests for President, Governor, Senate and House of Representatives: 1 presidential, %d governorship, %d senatorial districts, %d federal constituencies. "
            "Presidential, Senate and House on 16 January 2027; Governorship and State House of Assembly on 6 February 2027.</p><p class=m>%s</p>"
            "<table><tr><th>State</th><th>Governorship in 2027</th><th>Senatorial districts</th><th>Federal constituencies</th><th>State constituencies</th></tr>%s</table>"
            % (c["total_without_state_assembly"], c["governorship"], c["senate"], c["house"], E(x["note"]), rows))
    return _wrap("2027 contests", body)
