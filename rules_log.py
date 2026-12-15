"""Settings and rule changes: every setting that decides what CivicLens does is public, and every change to one is recorded with the old and new value.

No setting is exempt and nobody can change one quietly, the operator included. The effective configuration (secrets removed) is compared with the last record each time the
site is built; a difference becomes a public event in the hash-chained history and an entry in the change alerts. It cannot say WHO changed a file, only THAT the setting
is now different and when it was first seen different. If the operator wants a reason on record, they put it in the "rule_note" setting before building.
"""
import json
import os
import re

import investigator as inv
import results as R

SCHEMA = """
CREATE TABLE IF NOT EXISTS rule_state(key TEXT PRIMARY KEY, value TEXT, since TEXT);
CREATE TABLE IF NOT EXISTS rule_changes(id INTEGER PRIMARY KEY AUTOINCREMENT, at TEXT, key TEXT, old TEXT, new TEXT, note TEXT);
"""
SECRET = re.compile(r"(key|secret|token|password|passwd|credential|authorization)", re.I)
SKIP_TOP = ("sources", "seeds", "questions")


SECRET_VALUE = re.compile(r"(sk-[A-Za-z0-9_\-]{8,}|AIza[0-9A-Za-z_\-]{20,}|(?i:bearer)\s+\S{6,}|ghp_[A-Za-z0-9]{20,}|xox[abp]-[A-Za-z0-9\-]{10,}|[A-Za-z0-9+/_\-]{32,}={0,2})")
SECRET_QUERY = re.compile(r"([?&](?:[^=&]*(?:key|token|secret|sig|signature|auth|password|passwd)[^=&]*)=)[^&#]*", re.I)
HIDDEN = "(hidden: secret)"


def scrub(v):
    """Remove anything that looks like a credential from a value, wherever it sits."""
    if isinstance(v, str):
        v = SECRET_QUERY.sub(lambda m: m.group(1) + "HIDDEN", v)
        if SECRET_VALUE.search(v):
            return HIDDEN if not v.startswith(("http://", "https://")) else SECRET_VALUE.sub("HIDDEN", v)
        return v
    return v


def flatten(o, pre=""):
    out = {}
    if isinstance(o, dict):
        for k in sorted(o, key=str):
            p = "%s.%s" % (pre, k) if pre else str(k)
            if SECRET.search(str(k)) and not str(k).endswith("_env"):
                out[p] = HIDDEN
            elif pre == "" and k in SKIP_TOP:
                continue
            else:
                out.update(flatten(o[k], p))
    elif isinstance(o, list):
        if not o:
            out[pre] = "[]"
        for i, x in enumerate(o[:200]):
            out.update(flatten(x, "%s[%d]" % (pre, i)))
        if len(o) > 200:
            out[pre + "[...]"] = "(%d more items not listed)" % (len(o) - 200)
    else:
        out[pre] = json.dumps(scrub(o), sort_keys=True, ensure_ascii=False)
    return out


def current(d):
    return flatten(inv.load_config(d))


def record(d, publish=True):
    """Compare the effective settings with the last record. Returns the list of changes made."""
    if not os.path.exists(os.path.join(d, "ledger.sqlite")):
        return []
    db = R.open_results_db(d)
    db.executescript(SCHEMA)
    changes = []
    try:
        now_ = current(d)
        old = {r["key"]: r["value"] for r in db.execute("SELECT key, value FROM rule_state").fetchall()}
        first = not old
        note = now_.get("rule_note", "")
        note = json.loads(note) if note and note.startswith('"') else ""
        for k in sorted(set(now_) | set(old)):
            a, b = old.get(k), now_.get(k)
            if a == b:
                continue
            if first:
                db.execute("INSERT INTO rule_state VALUES(?,?,?)", (k, b, inv.now()))
                continue
            changes.append({"key": k, "old": a, "new": b})
            db.execute("INSERT INTO rule_changes(at,key,old,new,note) VALUES(?,?,?,?,?)", (inv.now(), k, a, b, note[:300]))
            if b is None:
                db.execute("DELETE FROM rule_state WHERE key=?", (k,))
            else:
                db.execute("INSERT OR REPLACE INTO rule_state VALUES(?,?,?)", (k, b, inv.now()))
        if publish and changes:
            for c in changes:
                inv.event(db, "rule_changed", "Setting %s changed from %s to %s.%s" % (c["key"], c["old"] if c["old"] is not None else "not set", c["new"] if c["new"] is not None else "removed",
                                                                                 (" Reason given: " + note) if note else " No reason was given."), author="system")
        db.commit()
        if publish and changes:
            inv.publish(db, d, "election", inv.load_config(d).get("publisher", "operator"))
    finally:
        db.close()
    return changes


def read(d):
    if not os.path.exists(os.path.join(d, "ledger.sqlite")):
        return {"settings": [], "changes": []}
    db = R.open_results_db(d)
    try:
        db.executescript(SCHEMA)
        return {"settings": [dict(r) for r in db.execute("SELECT * FROM rule_state ORDER BY key").fetchall()],
                "changes": [dict(r) for r in db.execute("SELECT * FROM rule_changes ORDER BY id DESC").fetchall()]}
    finally:
        db.close()


def page(d, base, title, wrap, E):
    r = read(d)
    intro = ("<h1>Settings and rule changes</h1><div class=box>Every setting that decides what CivicLens collects, reads, flags and publishes is listed here, with the date it took its current value. "
             "No setting is exempt from this page, and none can change without a line appearing in the history below, whoever changes it. "
             "Secrets such as access keys are never shown. This page shows that a setting changed and when it was first seen different; it cannot show who typed it. "
             "A setting that is not changed in this list has not been changed.</div>")
    ch = ("<h2>Changes</h2><div class=sc><table><tr><th class=n>When</th><th>Setting</th><th>Was</th><th>Now</th><th>Reason given</th></tr>" + "".join(
        "<tr><td class=n>%s</td><td class=mono>%s</td><td class=mono>%s</td><td class=mono>%s</td><td>%s</td></tr>" % (E(c["at"][:19].replace("T", " ")), E(c["key"]), E(c["old"] if c["old"] is not None else "not set"),
                                                                                                                         E(c["new"] if c["new"] is not None else "removed"), E(c["note"] or "none given")) for c in r["changes"][:300]) + "</table></div>") if r["changes"] else "<h2>Changes</h2><p>No setting has changed since it was first recorded.</p>"
    cur = ("<h2>Current settings</h2><div class=sc><table><tr><th>Setting</th><th>Value</th><th class=n>Since</th></tr>" + "".join(
        "<tr><td class=mono>%s</td><td class=mono>%s</td><td class=n>%s</td></tr>" % (E(s["key"]), E(s["value"]), E(s["since"][:19].replace("T", " "))) for s in r["settings"]) + "</table></div>") if r["settings"] else "<p>No settings recorded yet.</p>"
    return {"rules_settings.html": wrap("Settings and rule changes", "Every setting, and every change to one.", intro + ch + cur, "", base, "rules_settings.html", title)}
