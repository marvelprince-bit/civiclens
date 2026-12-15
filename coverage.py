"""Coverage monitor: what CivicLens has found, what it has looked at, and what it could not.

Nothing here judges anything. It counts, from the private ledger, documents discovered, analysed, waiting, unreachable, failed, corrected, and how old the last
successful update is, so that the blind spots are measurable and public. Numbers and short reasons only: no form text, no names.
"""
import json
import os
from collections import Counter

import investigator as inv
import results as R

SCHEMA = "CREATE TABLE IF NOT EXISTS fetch_failures(url TEXT PRIMARY KEY, at TEXT, reason TEXT, tries INTEGER);"


def note_fetch(db, url, ok, reason=""):
    """Called by the crawler. A failure is remembered until the address works again."""
    db.executescript(SCHEMA)
    if ok:
        db.execute("DELETE FROM fetch_failures WHERE url=?", (url,))
        return
    cur = db.execute("SELECT tries FROM fetch_failures WHERE url=?", (url,)).fetchone()
    db.execute("INSERT OR REPLACE INTO fetch_failures VALUES(?,?,?,?)", (url[:300], inv.now(), (reason or "")[:120], (cur["tries"] if cur else 0) + 1))


def _one(db, sql, a=()):
    try:
        r = db.execute(sql, a).fetchone()
        return r[0] if r and r[0] is not None else 0
    except Exception:
        return 0


def _rows(db, sql, a=()):
    try:
        return db.execute(sql, a).fetchall()
    except Exception:
        return []


STATES = ["Abia", "Adamawa", "Akwa Ibom", "Anambra", "Bauchi", "Bayelsa", "Benue", "Borno", "Cross River", "Delta", "Ebonyi", "Edo", "Ekiti", "Enugu", "FCT", "Gombe", "Imo", "Jigawa", "Kaduna",
          "Kano", "Katsina", "Kebbi", "Kogi", "Kwara", "Lagos", "Nasarawa", "Niger", "Ogun", "Ondo", "Osun", "Oyo", "Plateau", "Rivers", "Sokoto", "Taraba", "Yobe", "Zamfara"]


def _table(db, name):
    return db.execute("SELECT 1 FROM sqlite_master WHERE name=?", (name,)).fetchone() is not None


def by_state(db):
    """Per election and state: how many polling units are on the list, and how many have been looked at, by how many available copies (independence unverified). Zero means not examined, never 'fine'."""
    units = {}
    for r in _rows(db, "SELECT election, pu_code, state FROM pu_units"):
        units.setdefault(r["election"], {})[r["pu_code"]] = (r["state"] or "").strip()
    listed, kept, read, figs, citizen = {}, {}, {}, {}, {}
    for r in _rows(db, "SELECT election, pu_code, MAX(version) v, MAX(form_sha256 IS NOT NULL) k FROM irev_forms GROUP BY election, pu_code"):
        listed.setdefault(r["election"], set()).add(r["pu_code"])
        if r["k"]:
            kept.setdefault(r["election"], set()).add(r["pu_code"])
    for r in _rows(db, "SELECT DISTINCT election, pu_code FROM form_status WHERE reading IN ('agreed','confirmed')"):
        read.setdefault(r["election"], set()).add(r["pu_code"])
    for r in _rows(db, "SELECT DISTINCT election, pu_code FROM pu_results"):
        figs.setdefault(r["election"], set()).add(r["pu_code"])
    if _table(db, "submissions"):
        import intake
        for r in _rows(db, "SELECT election, pu_code, files FROM submissions WHERE status='published' AND category IN (%s)" % ",".join("?" * len(intake.COPY_CATEGORIES)), intake.COPY_CATEGORIES):
            if '"kind": "image"' in (r["files"] or ""):
                citizen.setdefault(r["election"], set()).add(r["pu_code"])
    out = {}
    for el, us in units.items():
        rows = {}
        for code, st in us.items():
            k = next((n for n in STATES if n.lower() == st.lower()), st or "unknown")
            o = rows.setdefault(k, {"state": k, "units": 0, "form_listed": 0, "form_kept": 0, "read_and_agreed_or_confirmed": 0, "with_figures": 0, "citizen_photo": 0, "two_independent_copies": 0, "portal_and_public_photo": 0, "none": 0})
            o["units"] += 1
            a, c = code in listed.get(el, ()), code in citizen.get(el, ())
            o["form_listed"] += a
            o["form_kept"] += code in kept.get(el, ())
            o["read_and_agreed_or_confirmed"] += code in read.get(el, ())
            o["with_figures"] += code in figs.get(el, ())
            o["citizen_photo"] += c
            o["portal_and_public_photo"] += a and c
            # No authentication of the independent acquisition of either copy.
            o["none"] += not (a or c or code in figs.get(el, ()))
        for n in STATES:
            rows.setdefault(n, {"state": n, "units": 0, "form_listed": 0, "form_kept": 0, "read_and_agreed_or_confirmed": 0, "with_figures": 0, "citizen_photo": 0, "two_independent_copies": 0, "portal_and_public_photo": 0, "none": 0})
        out[el] = sorted(rows.values(), key=lambda x: x["state"])
    return out


def _last_cycle(d):
    p = os.path.join(d, "public", "cycles.json")
    try:
        r = json.load(open(p, encoding="utf-8"))[-1]
        return {"started": r["started"], "finished": r["finished"], "failed_stages": r["failed"], "stages": len(r["stages"])}
    except (OSError, ValueError, IndexError, KeyError):
        return None


def snapshot(d):
    if not os.path.exists(os.path.join(d, "ledger.sqlite")):
        return {}
    db = R.open_results_db(d)
    try:
        import providers
        db.executescript(providers.SCHEMA)
        db.executescript(SCHEMA)
        latest = "version=(SELECT MAX(version) FROM irev_forms WHERE election=f.election AND pu_code=f.pu_code)"
        listed = _one(db, "SELECT COUNT(*) FROM irev_forms f WHERE %s" % latest)
        kept = _one(db, "SELECT COUNT(*) FROM irev_forms f WHERE %s AND form_sha256 IS NOT NULL" % latest)
        other_docs = _one(db, "SELECT COUNT(*) FROM versions")
        status = Counter({r["reading"]: r["n"] for r in _rows(db, "SELECT reading, COUNT(*) n FROM form_status GROUP BY reading")})
        confirmed_by_people = _one(db, "SELECT COUNT(DISTINCT pu_code||form_sha256) FROM form_entries")
        analysed = sum(status.values())
        waiting_to_read = _one(db, "SELECT COUNT(*) FROM irev_forms f WHERE %s AND form_sha256 IS NOT NULL AND NOT EXISTS (SELECT 1 FROM form_status s WHERE s.election=f.election AND s.pu_code=f.pu_code AND s.form_sha256=f.form_sha256)" % latest)
        waiting_to_keep = listed - kept
        reasons = Counter()
        for r in _rows(db, "SELECT error FROM form_reads WHERE ok=0 AND error IS NOT NULL"):
            e = (r["error"] or "")
            reasons["unreliable reply" if ("JSON" in e or "no JSON" in e or "Expecting" in e) else e[:60]] += 1
        for r in _rows(db, "SELECT error, COUNT(*) n FROM provider_calls WHERE ok=0 GROUP BY error"):
            reasons["provider: " + (r["error"] or "unknown")] += r["n"]
        unavailable = [{"address": r["url"], "since": r["at"], "tries": r["tries"], "reason": r["reason"]} for r in _rows(db, "SELECT * FROM fetch_failures ORDER BY at DESC LIMIT 50")]
        disc_open = _one(db, "SELECT COUNT(*) FROM discrepancies WHERE status NOT IN ('cleared','closed')")
        disc_cleared = _one(db, "SELECT COUNT(*) FROM discrepancies WHERE status IN ('cleared','closed')")
        corrected = _one(db, "SELECT COUNT(*) FROM events WHERE kind IN ('correction','superseded','downgraded','source_changed')")
        stamps = [x for x in (_one(db, "SELECT MAX(seen_at) FROM irev_forms"), _one(db, "SELECT MAX(read_at) FROM form_reads WHERE ok=1"), _one(db, "SELECT MAX(ts) FROM events"),
                              _one(db, "SELECT MAX(seen_at) FROM pu_results")) if x]
        out = {
            "documents_discovered": {"forms_listed": listed, "forms_kept": kept, "other_documents_kept": other_docs},
            "documents_analysed": {"forms_read_by_ai": analysed, "by_outcome": dict(status), "forms_with_a_person_entry": confirmed_by_people,
                                   "percent_of_kept": round(100.0 * analysed / kept, 1) if kept else None},
            "pending": {"forms_waiting_to_be_kept": waiting_to_keep, "forms_waiting_to_be_read": waiting_to_read},
            "unavailable_sources": unavailable,
            "failed": dict(reasons.most_common(10)),
            "unresolved_discrepancies": disc_open,
            "cleared_discrepancies": disc_cleared,
            "corrected_findings": corrected,
            "last_successful_update": max(stamps) if stamps else "",
            "providers": providers.health(d),
            "by_state": by_state(db),
            "last_cycle": _last_cycle(d),
        }
        return out
    finally:
        db.close()


def write(d):
    s = snapshot(d)
    p = os.path.join(d, "public", "coverage.json")
    os.makedirs(os.path.dirname(p), exist_ok=True)
    with open(p, "w", encoding="utf-8") as fh:
        json.dump(s, fh, indent=1, ensure_ascii=False)
    return s


def page(d, base, title, wrap, E):
    s = snapshot(d)
    intro = ("<h1>Coverage: what has and has not been looked at</h1><div class=box>No system can promise it missed nothing. This page makes the blind spots measurable. "
             "It counts the documents found, the ones analysed, the ones still waiting, the sources that could not be reached, the analyses that failed and why, and the corrections made to earlier findings. "
             "Numbers are from the private working record. File: <a href=\"data/coverage.json\">coverage.json</a>.</div>")
    if not s:
        return {"coverage.html": wrap("Coverage", "What has and has not been looked at.", intro + "<p>Nothing has been collected yet.</p>", "", base, "coverage.html", title)}

    def tile(v, t):
        return "<span class=tile><span class=tv>%s</span><br>%s</span> " % (E("-" if v is None else "{:,}".format(v) if isinstance(v, int) else str(v)), E(t))
    dd, da, pn = s["documents_discovered"], s["documents_analysed"], s["pending"]
    h = "<h2>Found</h2><div class=tiles>" + tile(dd["forms_listed"], "result forms listed by INEC") + tile(dd["forms_kept"], "forms kept as unchanged copies") + tile(dd["other_documents_kept"], "other documents kept") + "</div>"
    h += "<h2>Analysed</h2><div class=tiles>" + tile(da["forms_read_by_ai"], "forms read by the AI") + tile(da["percent_of_kept"], "percent of kept forms read") + tile(da["forms_with_a_person_entry"], "forms with a person's entry") + "</div>"
    if da["by_outcome"]:
        h += "<div class=sc><table><tr><th>Reading outcome</th><th class=n>Forms</th></tr>" + "".join("<tr><td>%s</td><td class=n>%s</td></tr>" % (E(k.replace("_", " ")), "{:,}".format(v)) for k, v in sorted(da["by_outcome"].items())) + "</table></div>"
    h += "<h2>Still waiting</h2><div class=tiles>" + tile(pn["forms_waiting_to_be_kept"], "forms listed but not yet kept") + tile(pn["forms_waiting_to_be_read"], "kept forms not yet read") + "</div>"
    h += "<h2>Could not be reached</h2>"
    h += ("<div class=sc><table><tr><th>Address</th><th>Since</th><th class=n>Tries</th><th>Reason</th></tr>" + "".join("<tr><td class=mono>%s</td><td class=n>%s</td><td class=n>%d</td><td>%s</td></tr>" % (E(u["address"]), E(u["since"][:19].replace("T", " ")), u["tries"], E(u["reason"])) for u in s["unavailable_sources"]) + "</table></div>") if s["unavailable_sources"] else "<p>No source is currently marked unreachable. That means none failed, not that every source was tried.</p>"
    h += "<h2>Failed analyses</h2>"
    h += ("<div class=sc><table><tr><th>Reason</th><th class=n>Times</th></tr>" + "".join("<tr><td>%s</td><td class=n>%d</td></tr>" % (E(k), v) for k, v in s["failed"].items()) + "</table></div>") if s["failed"] else "<p>No failed analyses recorded.</p>"
    h += "<h2>Findings</h2><div class=tiles>" + tile(s["unresolved_discrepancies"], "unresolved discrepancies") + tile(s["cleared_discrepancies"], "cleared discrepancies") + tile(s["corrected_findings"], "corrections to earlier records") + "</div>"
    h += "<p>Last successful update: <b>%s</b>. Corrections are never deleted; see the <a href=\"alerts.html\">change alerts</a> and the <a href=\"changes.html\">history</a>.</p>" % E((s["last_successful_update"] or "none yet")[:19].replace("T", " "))
    lc = s.get("last_cycle")
    h += "<h2>Continuous run</h2><p>%s</p>" % (E("Last full cycle started %s and finished %s; %d stages; failed stages: %s." % (lc["started"][:19], lc["finished"][:19], lc["stages"], ", ".join(lc["failed_stages"]) or "none")) if lc else "No automatic cycle has run yet.")
    for el, rows in (s.get("by_state") or {}).items():
        h += ("<h2>Polling units examined, by state: %s</h2><p>A row of zeros means this state has <b>not been examined</b>. It does not mean nothing was found. "
              "Portal + public photo means both are available or listed; independence, authenticity and agreement have not been established.</p>" % E(el))
        h += ("<div class=sc><table><tr><th>State</th><th class=n>Units listed</th><th class=n>Portal form listed</th><th class=n>Form kept</th><th class=n>Read and agreed or confirmed</th>"
              "<th class=n>Public photo</th><th class=n>Portal + public photo</th><th class=n>No copy at all</th></tr>" + "".join(
                  "<tr><td>%s</td><td class=n>%s</td><td class=n>%s</td><td class=n>%s</td><td class=n>%s</td><td class=n>%s</td><td class=n>%s</td><td class=n>%s</td></tr>" % (
                      E(r["state"]), "{:,}".format(r["units"]) if r["units"] else "not examined", "{:,}".format(r["form_listed"]), "{:,}".format(r["form_kept"]), "{:,}".format(r["read_and_agreed_or_confirmed"]),
                      "{:,}".format(r["citizen_photo"]), "{:,}".format(r["portal_and_public_photo"]), "{:,}".format(r["none"])) for r in rows) + "</table></div>")
    if s["providers"]:
        h += "<h2>AI services used</h2><div class=sc><table><tr><th>Service</th><th>Model</th><th class=n>Calls</th><th class=n>Failed</th><th>Last success</th></tr>" + "".join(
            "<tr><td>%s</td><td>%s</td><td class=n>%d</td><td class=n>%d</td><td class=n>%s</td></tr>" % (E(p["provider"]), E(p["model"]), p["calls"], p["failed"], E(p["last_ok"][:19].replace("T", " "))) for p in s["providers"]) + "</table></div>"
    return {"coverage.html": wrap("Coverage", "What has and has not been looked at.", intro + h, "", base, "coverage.html", title)}
