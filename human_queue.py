"""Waiting for a person: everything the machine was not sure about, in one private list. Nothing on it is ever thrown away.

    python human_queue.py DIR            gather what is waiting and print the counts
    python review.py DIR                 the page where a person reads each item and answers

The rule: when a report, figure, photo or name is not clear, it is not filed, not published and not dropped. It comes here with the reason and the source.
A person answers yes, no or cannot tell. "Cannot tell" keeps it on the list. A "no" is kept too, with who said so and why. Items and answers cannot be edited or deleted.
An answer publishes nothing by itself. Publication still goes through the approver, one item at a time.

Never stored here, as everywhere else: phone, ID and account numbers (cut out of the text), and anything about a minor (the calling code never sends it).
"""
import hashlib
import json
import re
import sys

import investigator as inv

TABLES = (
    "CREATE TABLE IF NOT EXISTS hq_items(key TEXT PRIMARY KEY, found_at TEXT, source TEXT, priority INTEGER, what TEXT, why TEXT, election TEXT, place TEXT, sha256 TEXT, url TEXT)",
    "CREATE TABLE IF NOT EXISTS hq_answers(id INTEGER PRIMARY KEY AUTOINCREMENT, key TEXT, at TEXT, answer TEXT, by TEXT, note TEXT)",
    "CREATE INDEX IF NOT EXISTS hq_answers_key ON hq_answers(key, id)")
ANSWERS = {"yes": "Yes, it is right", "no": "No, it is wrong", "unsure": "Cannot tell"}
MACHINE = "a later machine check"
# Phone, ID and account numbers. Written narrowly, so vote figures in a row ("450 300 120 900") and dates are left alone.
NUMBER = re.compile(r"(?<!\d)(?:\+?234[\s\-]?|0)[789][01]\d[\s\-]?\d{3}[\s\-]?\d{4}(?!\d)|(?<![\d.,])\d{10,}(?!\d)")
SOURCES = {                                                   # source: (what a person sees, order on the page)
    "incident": ("Violence, snatching or other incident", 1), "photo": ("Photo that may be a copy or from another place", 2), "finding": ("Finding held back", 2),
    "announcement": ("Announced result to listen to", 2),
    "form": ("Result form the readers could not settle", 3), "claim": ("Picture sent for checking", 3), "ward_report": ("Reported result that is not clear", 4),
    "partner_row": ("Row in a partner's sheet", 4), "named": ("Name found in a report", 5), "documents": ("Two documents that differ", 5), "news": ("Figure in the news", 6),
    "store": ("Name or place with a doubtful source", 7), "page": ("Page the machine could not read", 7),
    "statement": ("Statement that did not match its document", 8)}
INCIDENT = re.compile(r"\b(violen\w*|snatch\w*|thug\w*|gunm[ae]n|shoot\w*|shot|kill\w*|attack\w*|burn\w*|intimidat\w*|kidnap\w*|abduct\w*|vote.?buying|destroy\w*|disrupt\w*)\b", re.I)


def ensure(db):
    """One statement at a time: executescript would commit whatever the caller has in progress."""
    if db.execute("SELECT 1 FROM sqlite_master WHERE type='trigger' AND name='hq_answers_no_delete'").fetchone():
        return
    for s in TABLES:
        db.execute(s)
    for t in ("hq_items", "hq_answers"):
        for op in ("update", "delete"):
            db.execute("CREATE TRIGGER IF NOT EXISTS %s_no_%s BEFORE %s ON %s BEGIN SELECT RAISE(ABORT,'%s is write-once'); END" % (t, op, op.upper(), t, t))


def tidy(text, n):
    return NUMBER.sub("[number removed]", str(text or "")).strip()[:n]


def send(db, source, what, why, key=None, election="", place="", sha256="", url="", at=None):
    """Puts one unclear item on the list. The same item twice is one entry. Returns True if it is new."""
    ensure(db)
    if source not in SOURCES:
        source = "page"
    # violence and snatching are looked at first, whichever door they came through
    prio = 1 if source in ("ward_report", "named", "news", "photo") and INCIDENT.search(str(what or "")) else SOURCES[source][1]
    key = "%s:%s" % (source, key or hashlib.sha256(json.dumps([str(what), str(why), sha256 or "", url or ""]).encode()).hexdigest()[:24])
    cur = db.execute("INSERT OR IGNORE INTO hq_items VALUES(?,?,?,?,?,?,?,?,?,?)",
                     (key, at or inv.now(), source, prio, tidy(what, 1500), tidy(why, 500), election or "", place or "", sha256 or "", url or ""))
    return cur.rowcount > 0


def answer(db, key, verdict, by, note=""):
    ensure(db)
    by = " ".join(str(by or "").split())[:80]
    if verdict not in ANSWERS:
        raise ValueError("the answer must be yes, no or unsure")
    if not by or by == MACHINE:
        raise ValueError("write your name, so it is clear who looked")
    if not db.execute("SELECT 1 FROM hq_items WHERE key=?", (key,)).fetchone():
        raise ValueError("no such item")
    db.execute("INSERT INTO hq_answers(key,at,answer,by,note) VALUES(?,?,?,?,?)", (key, inv.now(), verdict, by, tidy(note, 500)))


LATEST = "(SELECT answer FROM hq_answers a WHERE a.key=i.key ORDER BY a.id DESC LIMIT 1)"
OPEN = "COALESCE(" + LATEST + ",'unsure') IN ('unsure','back')"


def waiting(db, limit=100, offset=0, source=None):
    ensure(db)
    q = "SELECT i.* FROM hq_items i WHERE " + OPEN + (" AND i.source=?" if source else "") + " ORDER BY i.priority, i.found_at, i.key LIMIT ? OFFSET ?"
    return [dict(r) for r in db.execute(q, ((source,) if source else ()) + (limit, offset))]


def item(db, key):
    ensure(db)
    r = db.execute("SELECT * FROM hq_items WHERE key=?", (key,)).fetchone()
    return dict(r, answers=[dict(a) for a in db.execute("SELECT * FROM hq_answers WHERE key=? ORDER BY id", (key,))]) if r else None


def counts(db):
    ensure(db)
    by = {r[0]: r[1] for r in db.execute("SELECT i.source, COUNT(*) FROM hq_items i WHERE " + OPEN + " GROUP BY i.source")}
    total = db.execute("SELECT COUNT(*) FROM hq_items").fetchone()[0]
    return {"waiting": sum(by.values()), "waiting_by_kind": by, "settled_and_kept": total - sum(by.values()), "ever_received": total}


# ------------------------------------------------------------------ what the rest of the system already holds back
MACHINE_WAIT = {"no matching reading", "no reading recorded", "not archived", "no form link"}    # not unclear, only not read yet


def gather(db):
    """Copies what other parts of CivicLens hold back onto the list. Safe to run any number of times."""
    ensure(db)
    have = {r[0] for r in db.execute("SELECT name FROM sqlite_master WHERE type IN ('table','view')")}
    new = 0
    if "agent_held" in have:
        for r in db.execute("SELECT key, at, text, why FROM agent_held").fetchall():
            new += send(db, "finding", r[2], r[3], key=r[0], at=r[1])
    if "agent_quarantine" in have:
        for r in db.execute("SELECT q.file_sha256, q.submission_id, q.reason, q.other_submission, q.at, s.election, s.pu_code FROM agent_quarantine q LEFT JOIN submissions s ON s.id=q.submission_id").fetchall():
            new += send(db, "photo", "Photo in submission %s, kept out of the counts" % r[1] + (" (compare with submission %s)" % r[3] if r[3] else ""), r[2], key="%s:%s" % (r[0], r[1]),
                        election=r[5], place=r[6], sha256=r[0], at=r[4])
    if "in_items" in have:
        for r in db.execute("SELECT id, flag, election, claimed_state, claimed_lga, claimed_ward, claimed_pu, image_sha256, url, added_at FROM in_items WHERE flag!=''").fetchall():
            new += send(db, "photo", "Public post", r[1], key="post:%d" % r[0], election=r[2], place=", ".join(x for x in r[3:7] if x), sha256=r[7], url=r[8], at=r[9])
    if "lf_held" in have:
        for r in db.execute("SELECT id, sha256, url, state, lga, ward, quote, reason, held_at FROM lf_held").fetchall():
            new += send(db, "ward_report", r[6], r[7], key="held:%d" % r[0], place=", ".join(x for x in (r[5], r[4], r[3]) if x), sha256=r[1], url=r[2], at=r[8])
    if "named_candidates" in have:
        for r in db.execute("SELECT id, person, role, place, what, sha256, source_url, found_at FROM named_candidates WHERE status='pending'").fetchall():
            new += send(db, "named", "%s%s: %s" % (r[1], " (%s)" % r[2] if r[2] else "", r[4]), "A saved report names this person. Read the report before anything is said.", key="cand:%d" % r[0],
                        place=r[3], sha256=r[5], url=r[6], at=r[7])
    if "agent_claim_results" in have:
        for r in db.execute("SELECT c.id, c.election, c.pu_code, c.file_sha256, x.at FROM agent_claim_results x JOIN agent_claims c ON c.id=x.claim_id WHERE x.verdict='nothing_to_compare'").fetchall():
            new += send(db, "claim", "Picture %d sent for checking" % r[0], "There was nothing to compare it with, so the machine reached no answer.", key="claim:%d" % r[0], election=r[1], place=r[2], sha256=r[3], at=r[4])
    if "iv_docs" in have:
        for r in db.execute("SELECT sha256, title, url, error, at FROM iv_docs WHERE status IN ('no_text','missing')").fetchall():
            new += send(db, "page", r[1] or r[2] or "A saved document", r[3], key="doc:" + r[0], sha256=r[0], url=r[2], at=r[4])
    if {"iv_cases", "iv_steps"} <= have:
        for r in db.execute("SELECT c.id, c.question, s.text, s.status FROM iv_cases c JOIN iv_steps s ON s.id=(SELECT MAX(id) FROM iv_steps z WHERE z.case_id=c.id) WHERE s.status IN ('lead','unresolved')").fetchall():
            new += send(db, "documents", r[1], r[2], key="case:" + str(r[0]))
    back, cleared = forms(db)
    return {"new": new + back, "settled_by_a_later_reading": cleared, **counts(db)}


def plain(why):
    """One of the reading queue's reasons in ordinary words."""
    if why.startswith("unread: "):
        return "The %s figure could not be read" % why[8:]
    for end, say in ((": fails", "This does not hold: %s"), (": undetermined", "This could not be checked: %s"), (": undecided", "This could not be checked: %s")):
        if why.endswith(end):
            return say % why[:-len(end)]
    return {"not current primary readers": "It was read by a backup reader, so it does not count yet", "no values": "No figures could be read"}.get(why, why)


def forms(db):
    """Result forms the readers could not settle. When a later reading settles one, that is written down as an answer; if the doubt returns, the form comes back."""
    import reading_queue as RQ
    now, new = {}, 0
    for x in RQ.exceptions(db):
        why = [w for w in x["reasons"] if w not in MACHINE_WAIT]
        if why:
            k = "%s:%s:%s" % (x.get("source"), x.get("fingerprint") or "", x.get("unit") or "")
            now.setdefault(k, (x, []))[1].extend(w for w in why if w not in now[k][1])
    seen = {r[0]: r[1] for r in db.execute("SELECT i.key, " + LATEST + " FROM hq_items i WHERE i.source='form'")}
    for k, (x, why) in now.items():
        if "form:" + k not in seen:
            new += send(db, "form", "Result form for %s" % (x.get("unit") or "a unit not yet known"), ". ".join(plain(w) for w in why), key=k, election=x.get("election"), place=x.get("unit"), sha256=x.get("fingerprint"))
        elif seen["form:" + k] == "settled":
            db.execute("INSERT INTO hq_answers(key,at,answer,by,note) VALUES(?,?,?,?,?)", ("form:" + k, inv.now(), "back", MACHINE, tidy("In doubt again: " + ". ".join(plain(w) for w in why), 500))); new += 1
    cleared = 0
    for k, last in seen.items():
        if k[5:] not in now and last in (None, "unsure", "back"):
            db.execute("INSERT INTO hq_answers(key,at,answer,by,note) VALUES(?,?,?,?,?)", (k, inv.now(), "settled", MACHINE, "A later reading of this form settled it.")); cleared += 1
    return new, cleared


def run(d, db=None):
    own = db is None
    if own:
        import agents as A
        db = A.open_db(d)
    try:
        out = gather(db)
        db.commit()
        return out
    finally:
        if own:
            db.close()


if __name__ == "__main__":
    print(json.dumps(run(sys.argv[1]), indent=1))
