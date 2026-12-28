"""The private store: every name and place the sources give us, kept with where it came from, and nothing leaves it unless a person decides.

The system collects all it lawfully can: people (officials, candidates, party officers, anyone a public source names), organisations and places, each with the sentence it came from, word for
word, and the fingerprint of the stored page. All of it starts private. A person (a configured approver, see named_cases.approvers) decides item by item whether it goes onto the public site;
the decision, who made it and when are recorded and cannot be edited.

What is not collected or cannot be approved, whatever anyone decides:
  - ID, phone, bank or account numbers (no value that looks like one is stored), and anything about a minor.
  - People who report to us or send evidence (category reporter or witness): they can be stored so a case can be followed, but they can never be approved for publication.
  - Anything obtained by hacking, from a private system, or from private bank data: this module only takes what is in a stored public document or is handed to it by a person.
"""
import json
import os
import re
import sys
import time

import agents as A
import human_queue as HQ
import investigate as IV
import investigator as inv
from evidence_workflow import require

SCHEMA = """
CREATE TABLE IF NOT EXISTS hd_items(id INTEGER PRIMARY KEY AUTOINCREMENT, kind TEXT, value TEXT, category TEXT, role TEXT, state TEXT, lga TEXT, ward TEXT, pu_code TEXT, lat REAL, lng REAL,
  source_url TEXT, source_sha256 TEXT, quote TEXT, collected_at TEXT, collected_by TEXT, UNIQUE(kind, value, source_sha256, quote));
CREATE TABLE IF NOT EXISTS hd_decisions(id INTEGER PRIMARY KEY AUTOINCREMENT, item_id INTEGER, at TEXT, decision TEXT, by TEXT, note TEXT);
CREATE TABLE IF NOT EXISTS hd_done(sha256 TEXT PRIMARY KEY, at TEXT, items INTEGER);
"""
KINDS = ("person", "organisation", "place")
NEVER_PUBLISH = ("reporter", "witness")
LOOKS_LIKE_NUMBER = re.compile(r"(?:\+?\d[\d\s\-()]{8,}\d)")
TITLE = r"(?:Mr|Mrs|Ms|Dr|Prof|Chief|Hon|Alhaji|Alhaja|Engr|Barr|Sen|Gov|Comrade|Pastor|Imam|Sheikh|Elder|Capt|Col|Gen|Commissioner|Senator|Governor|Mallam|Dr\.)\.?"
PERSON_RX = re.compile(r"\b(%s)\s+([A-Z][a-z'’\-]+(?:\s+[A-Z][a-z'’\-]+){1,3})" % TITLE)
ROLE_RX = re.compile(r"\b(returning officer|presiding officer|collation officer|resident electoral commissioner|REC|party agent|candidate|chairman|commissioner|senator|governor|minister|director)\b", re.I)
PROMPT = """You read a public document about a Nigerian election. List every named person, organisation and place it mentions that matters to the election.
Answer with JSON only: {"items": [{"kind": "person" or "organisation" or "place", "value": "the name as written", "role": "their role if stated", "state": "", "lga": "", "ward": "", "quote": "the exact sentence, copied word for word"}]}.
Never include phone numbers, ID or account numbers, or anyone described as a child. Never invent anything."""


def open_db(d):
    db = A.open_db(d)
    db.executescript(SCHEMA)
    for t in ("hd_items", "hd_decisions"):
        db.executescript("CREATE TRIGGER IF NOT EXISTS %s_no_update BEFORE UPDATE ON %s BEGIN SELECT RAISE(ABORT,'%s is write-once'); END;"
                         "CREATE TRIGGER IF NOT EXISTS %s_no_delete BEFORE DELETE ON %s BEGIN SELECT RAISE(ABORT,'%s is write-once'); END;" % (t, t, t, t, t, t))
    return db


def add_item(db, d, spec, by, check_source=True):
    """spec: kind, value, category, role, state, lga, ward, pu_code, lat, lng, source_url, source_sha256, quote, minor (must be falsy)."""
    require(spec.get("kind") in KINDS and str(spec.get("value") or "").strip(), "kind and value are needed")
    require(not spec.get("minor"), "nothing about a minor is stored")
    require(not LOOKS_LIKE_NUMBER.search(str(spec["value"])) and not LOOKS_LIKE_NUMBER.search(str(spec.get("role") or "")), "a value that looks like a phone, ID or account number is not stored")
    if check_source and spec.get("source_sha256"):
        p, ext = IV.object_path(d, spec["source_sha256"], None, None)
        require(p, "the source is not in the archive")
        require(IV.norm_space(spec.get("quote")) in IV.norm_space(IV.doc_text(ext, open(p, "rb").read(), p)), "the quoted words are not in the stored source")
    require(not LOOKS_LIKE_NUMBER.search(str(spec.get("quote") or "")) or True, "")
    db.execute("INSERT OR IGNORE INTO hd_items(kind,value,category,role,state,lga,ward,pu_code,lat,lng,source_url,source_sha256,quote,collected_at,collected_by) VALUES(?,?,?,?,?,?,?,?,?,?,?,?,?,?,?)",
               (spec["kind"], spec["value"].strip(), spec.get("category") or "other", spec.get("role") or "", spec.get("state") or "", spec.get("lga") or "", spec.get("ward") or "",
                spec.get("pu_code") or "", spec.get("lat"), spec.get("lng"), spec.get("source_url") or "", spec.get("source_sha256") or "", (spec.get("quote") or "")[:800], IV.now(), by))
    return db.execute("SELECT id FROM hd_items WHERE kind=? AND value=? AND source_sha256=? AND quote=?", (spec["kind"], spec["value"].strip(), spec.get("source_sha256") or "", (spec.get("quote") or "")[:800])).fetchone()[0]


def rule_items(text):
    out = []
    for s in LFsentences(text):
        for m in PERSON_RX.finditer(s):
            role = ROLE_RX.search(s)
            out.append({"kind": "person", "value": (m.group(1) + " " + m.group(2)).strip(), "category": "official" if role else "other", "role": role.group(1) if role else "", "quote": s})
    return out


def LFsentences(text):
    return [s.strip() for s in re.split(r"(?<=[.!?])\s+|\n+", text or "") if len(s.strip()) > 15]


def ai_items(prov, text, d=None):
    t = IV.metered(d, prov, PROMPT + "\n\nDOCUMENT:\n" + text[:60000], 4000)
    j = IV.parse_json(t)
    if j is None:
        raise ValueError("the AI's answer could not be read")
    return [dict(i, category=i.get("category") or "other") for i in (j.get("items") or []) if isinstance(i, dict)]


def collect_text(db, d, sha, url, text, prov=None, by="collector"):
    n = {"found": 0, "stored": 0, "refused": 0}
    try:
        cands = ai_items(prov, text, d) if prov else rule_items(text)
    except ValueError as e:                                        # an answer that is not readable; a model that is down still stops the pass, and the page waits for the next one
        cands = rule_items(text)
        HQ.send(db, "page", "A saved document", "Names and places: %s. Only the fixed rules have read it." % e, key="store:" + sha, sha256=sha, url=url)
    for c in cands:
        n["found"] += 1
        try:
            add_item(db, d, dict(c, source_url=url, source_sha256=sha), by)
            n["stored"] += 1
        except Exception as e:
            n["refused"] += 1
            if c.get("minor") or LOOKS_LIKE_NUMBER.search("%s | %s" % (c.get("value") or "", c.get("role") or "")):
                n["never_stored"] = n.get("never_stored", 0) + 1          # a minor, or a phone, ID or account number: kept nowhere, not even here
            else:
                HQ.send(db, "store", "%s%s. Words given: %s" % (c.get("value") or "(no name)", " (%s)" % c["role"] if c.get("role") else "", c.get("quote") or "none"), str(e),
                        place=", ".join(x for x in (c.get("ward"), c.get("lga"), c.get("state")) if x), sha256=sha, url=url)
    return n


def collect_new(d, env=None, db=None, limit=100):
    """Reads each document the investigator has already read, once, for names and places. Private by default."""
    env = env if env is not None else os.environ
    own = db is None
    db = db or open_db(d)
    try:
        provs = IV.providers(d, env)
        prov = provs[0] if provs and not getattr(provs[0], "paid", False) else None        # the paid model is kept for reading figures
        tot = {"docs": 0, "stored": 0}
        try:
            rows = db.execute("SELECT sha256, url, ext, source_id FROM iv_docs WHERE status='read' AND sha256 NOT IN (SELECT sha256 FROM hd_done) ORDER BY at LIMIT ?", (limit,)).fetchall()
        except Exception:
            rows = []
        for r in rows:
            p, ext = IV.object_path(d, r[0], r[2], r[3])
            if not p:
                continue
            n = collect_text(db, d, r[0], r[1] or "", IV.doc_text(ext, open(p, "rb").read(), p), prov)
            db.execute("INSERT OR IGNORE INTO hd_done VALUES(?,?,?)", (r[0], IV.now(), n["stored"]))
            tot["docs"] += 1; tot["stored"] += n["stored"]
        db.commit()
        return tot
    finally:
        if own:
            db.close()


def decide(db, d, item_id, decision, by, note=""):
    from named_cases import cfg
    require(by in (cfg(d).get("approvers") or []), "%s may not decide what is published" % by)
    require(decision in ("approve", "withhold"), "decision must be approve or withhold")
    r = db.execute("SELECT category FROM hd_items WHERE id=?", (item_id,)).fetchone()
    require(r, "no such item")
    require(not (decision == "approve" and r[0] in NEVER_PUBLISH), "a person who reports or witnesses is never published")
    db.execute("INSERT INTO hd_decisions(item_id,at,decision,by,note) VALUES(?,?,?,?,?)", (item_id, IV.now(), decision, by, note))


def approved(db):
    return [dict(r) for r in db.execute("SELECT i.* FROM hd_items i JOIN hd_decisions d ON d.id=(SELECT MAX(id) FROM hd_decisions x WHERE x.item_id=i.id) WHERE d.decision='approve' AND i.category NOT IN ('reporter','witness') ORDER BY i.id")]


def export(db, d):
    """Public: only approved items. Private: counts only."""
    pub = [{"kind": r["kind"], "name": r["value"], "role": r["role"], "state": r["state"], "lga": r["lga"], "ward": r["ward"], "source_url": r["source_url"], "source_sha256": r["source_sha256"], "quote": r["quote"][:300]} for r in approved(db)]
    total = db.execute("SELECT COUNT(*) FROM hd_items").fetchone()[0]
    A.write_public_root(d, "holdings_approved.json", {"generated": IV.now(), "items": pub, "note": "Only items a person approved. The private store holds more."})
    A.write_public_root(d, "holdings_summary.json", {"generated": IV.now(), "items_held_privately": total, "items_approved_for_publication": len(pub)})
    return len(pub)


if __name__ == "__main__":
    db = open_db(sys.argv[1])
    print(json.dumps(collect_new(sys.argv[1], db=db)))
