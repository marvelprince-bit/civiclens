#!/usr/bin/env python3
"""CivicLens agents: the work volunteers, transcribers, fact-checkers, statisticians and tribunal clerks did on other election projects, done by AI agents.

    py agents.py run DIR [--every 30] [--once] [--only NAME,NAME]     run every enabled agent in a loop (a service on the server)
    py agents.py status DIR                                          what each agent did last, backlogs, the halt switch
    py agents.py halt DIR --reason TEXT / py agents.py resume DIR     stop or restart all automatic publishing

The agents (each in its own file, each tested):
  integrity   checks the signed public history and its checkpoints every round; if anything does not verify, all publishing stops (the halt switch)
  reuse       finds the same photo, or a near copy, sent for different polling units, and keeps those photos out of every published finding
  crosscheck  compares, cell by cell, two witnesses' photos of one unit, and a witness photo with the figures CivicLens holds from INEC's own form
  tabulate    reads every form INEC uploads (all versions), in parallel: forms that do not add up, replaced uploads whose figures changed, and an independent
              count of every collated total, see tabulate.py
  sheets      collation sheets (EC8B to EC8E) photographed at collation centres, against the unit forms below, INEC's totals and the sheets one level down
  audit       risk-limiting audit of the reported order of parties (SHANGRLA assertions, betting test, public seed), see rla.py
  patterns    identical rows across units and ballots above the register (published); digit and distribution tests (file only), see patterns.py
  forensics   metadata, editing software, compression, repeated regions, two-model visual description and field checks, kept as private leads
  record      keeps the files an independent verifier needs (unit list, collated totals, readings, sample); record.py export builds the signed record
  gaps        what cannot be checked: no comparator, open gaps, grades A to E per area, see gaps.py
  collation   proves where a collated total cannot be right: it is below the sum of the unit forms photographed in that area, or above the most those units could hold
  challenges  re-reads a cell with different AI models when anyone challenges a reading, and publishes the correction or the confirmation
  claims      checks a circulating result-sheet image sent in by the public against the witness photos and INEC's figures for that unit
  news        reads kept news pages with two AI models, keeps a figure only if both agree and the number is printed on the page, and compares it with INEC's
  coverage    counts which units have a witness photo, publishes a random sample of units still needing one, and the rate of failed checks with its margin
  cases       prepares a tribunal pack for every unit with a published finding and the list of certified copies to request, so a person only has to sign
  bulletin    writes a daily public summary; an AI draft is used only if every number in it appears in the records, otherwise a fixed template
  broadcast   posts each new published finding to X, worded from a fixed template (off until the operator switches it on and supplies keys)

Rules every agent follows:
  * Publishing goes through one function: it refuses banned words (winner, winning, declared, leading, ahead, fraud, rigged, ...), never publishes the same finding twice,
    and does nothing while the halt switch is on. Every published line describes arithmetic or a comparison and says it is not a statement about cause.
  * Findings built on AI readings are published only after the accuracy gate (ai_reader.py benchmark) has been passed.
  * Only public records and the photos witnesses chose to send. No voter-level data, no logins, no guessed links; pages are fetched only from listed hosts, robots.txt honoured.
  * Everything an agent decides is kept write-once in the private ledger, with its inputs, so any finding can be traced and re-run.
What stays with people, because the law needs a person: taking the photo at the polling unit, a witness's statement on oath, the certificate for electronic evidence
(Evidence Act s.84), applying to INEC for certified true copies, and filing in court.
"""
import argparse
import importlib
import json
import os
import re
import sys
import time
import traceback

import ai_reader as AI
import autoread as AR
import capture as CP
import investigator as inv
from evidence_workflow import require

ORDER = ["integrity", "reuse", "challenges", "claims", "tabulate", "crosscheck", "collation", "sheets", "ladder", "audit", "patterns", "forensics", "gaps", "news", "coverage", "record", "cases", "bulletin", "broadcast"]
MODULES = {"integrity": "agents", "reuse": "ag_crosscheck", "crosscheck": "ag_crosscheck", "collation": "ag_collation", "challenges": "ag_claims",
           "claims": "ag_claims", "tabulate": "tabulate", "sheets": "ag_sheets", "ladder": "ladder", "audit": "rla", "patterns": "patterns", "forensics": "docforensics", "gaps": "gaps", "record": "record", "news": "ag_news", "coverage": "ag_coverage", "cases": "ag_cases", "bulletin": "ag_bulletin", "broadcast": "ag_broadcast"}
BANNED = ("winner", "winning", "won ", "declared", "leading", "ahead", "fraud", "rigged", "rigging", "manipulat", "stole", "stolen", "cheat", "criminal", "guilty", "illegal")
NOT_CAUSE = "not a statement about cause"
SCHEMA = """
CREATE TABLE IF NOT EXISTS agent_runs(id INTEGER PRIMARY KEY AUTOINCREMENT, agent TEXT, started TEXT, finished TEXT, status TEXT, summary TEXT, error TEXT);
CREATE TABLE IF NOT EXISTS agent_published(key TEXT PRIMARY KEY, agent TEXT, at TEXT, kind TEXT, text TEXT, event_id INTEGER);
CREATE TABLE IF NOT EXISTS agent_held(key TEXT PRIMARY KEY, agent TEXT, at TEXT, kind TEXT, text TEXT, why TEXT);
CREATE TABLE IF NOT EXISTS agent_quarantine(file_sha256 TEXT, submission_id INTEGER, reason TEXT, other_submission INTEGER, distance INTEGER, at TEXT, PRIMARY KEY(file_sha256, submission_id));
CREATE TABLE IF NOT EXISTS agent_challenges(id INTEGER PRIMARY KEY AUTOINCREMENT, received_at TEXT, election TEXT, pu_code TEXT, photo TEXT, row TEXT, note TEXT);
CREATE TABLE IF NOT EXISTS agent_challenge_results(challenge_id INTEGER PRIMARY KEY, at TEXT, outcome TEXT, detail TEXT);
CREATE TABLE IF NOT EXISTS agent_claims(id INTEGER PRIMARY KEY AUTOINCREMENT, received_at TEXT, election TEXT, pu_code TEXT, file_sha256 TEXT, ext TEXT, url TEXT, note TEXT);
CREATE TABLE IF NOT EXISTS agent_claim_results(claim_id INTEGER PRIMARY KEY, at TEXT, verdict TEXT, detail TEXT);
CREATE TABLE IF NOT EXISTS agent_corrections(id INTEGER PRIMARY KEY AUTOINCREMENT, submission_id INTEGER, file_sha256 TEXT, cell TEXT, old TEXT, new TEXT, at TEXT, record TEXT);
"""
SCHEMA += """
CREATE TABLE IF NOT EXISTS confirm_reads(file_sha256 TEXT, row TEXT, model TEXT, value TEXT, at TEXT, PRIMARY KEY(file_sha256, row, model));
"""
WRITE_ONCE = ("agent_runs", "agent_published", "agent_held", "agent_quarantine", "agent_corrections", "agent_challenges", "agent_challenge_results", "agent_claims", "agent_claim_results", "confirm_reads")
HALT = "agents_halt.json"


def open_db(d):
    db = CP.open_db(d)
    db.executescript(AR.SCHEMA + SCHEMA)
    for t in WRITE_ONCE:
        db.executescript("CREATE TRIGGER IF NOT EXISTS %s_no_update BEFORE UPDATE ON %s BEGIN SELECT RAISE(ABORT,'%s is write-once'); END;"
                         "CREATE TRIGGER IF NOT EXISTS %s_no_delete BEFORE DELETE ON %s BEGIN SELECT RAISE(ABORT,'%s is write-once'); END;" % (t, t, t, t, t, t))
    return db


def config(d):
    try:
        return inv.load_config(d)
    except OSError:
        return {}


def acfg(d, name=None):
    a = config(d).get("agents") or {}
    return (a.get(name) or {}) if name else a


def enabled(d):
    a = acfg(d)
    on = a.get("enabled")
    names = list(ORDER) if on in (None, "all") else [n for n in ORDER if n in on]
    return [n for n in names if n not in (a.get("disabled") or [])]


def _fold(text):
    """The text as a reader would see it: hidden characters removed, full-width and accented letters folded, look-alike digits turned into letters."""
    import unicodedata
    t = unicodedata.normalize("NFKD", text)
    t = "".join(c for c in t if not unicodedata.combining(c) and unicodedata.category(c) not in ("Cf", "Cc") or c in "\n\t ")
    return t.lower().translate(str.maketrans({"4": "a", "3": "e", "1": "i", "0": "o", "5": "s", "7": "t", "@": "a", "$": "s"}))


def guard(text):
    seen = [" " + text.lower() + " ", " " + _fold(text) + " ",
            " " + re.sub(r"(?<=\b[a-z]) (?=[a-z]\b)", "", _fold(text)) + " "]        # the last one joins letters spaced out one by one ("r i g g e d")
    bad = []
    for low in seen:
        bad += [w.strip() for w in BANNED if re.search(r"(?<![a-z])" + re.escape(w), low) and w.strip() not in bad]
    require(not bad, "wording refused (%s): %s" % (", ".join(bad), text[:120]))
    return text


def halted(d):
    p = os.path.join(d, HALT)
    if os.path.exists(p):
        try:
            return json.load(open(p, encoding="utf-8"))
        except ValueError:
            return {"reason": "halt file present"}
    return None


def gate_ok(d):
    return bool(AI.gate_status(d).get("passed"))


def publish(db, d, agent, key, kind, text):
    """The only way an agent publishes. Returns True if a new public line was written."""
    if db.execute("SELECT 1 FROM agent_published WHERE key=?", (key,)).fetchone():
        return False
    try:
        text = guard(text)
    except Exception as e:                                        # never published, never lost: a person sees the line and the word that stopped it
        hold(db, agent, key, kind, text, str(e))
        return False
    h = halted(d)
    if h:
        db.execute("INSERT OR IGNORE INTO agent_held(key,agent,at,kind,text,why) VALUES(?,?,?,?,?,?)", (key, agent, inv.now(), kind, text, "halted: " + str(h.get("reason"))[:200]))
        return False
    inv.event(db, kind, text, author="agent:" + agent)
    eid = db.execute("SELECT last_insert_rowid()").fetchone()[0]
    db.execute("INSERT INTO agent_published(key,agent,at,kind,text,event_id) VALUES(?,?,?,?,?,?)", (key, agent, inv.now(), kind, text, eid))
    return True


def hold(db, agent, key, kind, text, why):
    db.execute("INSERT OR IGNORE INTO agent_held(key,agent,at,kind,text,why) VALUES(?,?,?,?,?,?)", (key, agent, inv.now(), kind, text, why[:300]))


def quarantined(db):
    return {r[0] for r in db.execute("SELECT DISTINCT submission_id FROM agent_quarantine")}


def corrections(db):
    out = {}
    for r in db.execute("SELECT submission_id, file_sha256, cell, new FROM agent_corrections ORDER BY id"):
        out[(r[0], r[1], r[2])] = json.loads(r[3])
    return out


def _reads(db, election, include_quarantined, sheets):
    import read_recovery as RR
    cfg = RR.config(db)
    q = quarantined(db)
    cor = corrections(db)
    sql = ("SELECT r.id, r.submission_id, r.file_sha256, r.election, r.pu_code, r.record, r.checks, r.published, COALESCE(m.form_type,'EC8A') AS form_type, "
           "COALESCE(m.capacity,'citizen') AS capacity, m.party, c.how_seen FROM ai_form_reads_latest r LEFT JOIN capture_meta m ON m.submission_id=r.submission_id "
           "LEFT JOIN captures c ON c.submission_id=r.submission_id WHERE r.status='read'")
    args = ()
    if election:
        sql += " AND r.election=?"; args = (election,)
    out = []
    for r in db.execute(sql + " ORDER BY r.id", args):
        if (r["form_type"] != "EC8A") != sheets:
            continue
        if r["submission_id"] in q and not include_quarantined:
            continue
        if not RR.valid(r["record"], cfg):
            continue
        rec = json.loads(r["record"])
        chk = json.loads(r["checks"] or "[]")
        if AR.identity_mismatch(chk):
            continue
        vals = {row: v.get("FIGURE") for row, v in rec["values"].items()}
        for (sid, sha, cell), new in cor.items():
            if sid == r["submission_id"] and sha == r["file_sha256"] and cell.split("|")[0] in vals:
                vals[cell.split("|")[0]] = new
        models = [x["model"] for x in rec["readers"]] + ([rec["arbiter"]["model"]] if rec.get("arbiter") else [])
        out.append({"read_id": r["id"], "submission_id": r["submission_id"], "sha": r["file_sha256"], "election": r["election"], "pu_code": r["pu_code"],
                    "values": vals, "models": models, "checks": chk, "published": r["published"], "form_type": r["form_type"], "capacity": r["capacity"],
                    "party": r["party"], "how_seen": r["how_seen"],
                    "words": (rec.get("form") or {}).get("words") or {}, "parties_printed": (rec.get("form") or {}).get("parties_printed") or []})
    return out


def readings(db, election=None, include_quarantined=False):
    """Machine readings of polling-unit result forms (EC8A) from witnesses and party agents, with every public correction applied."""
    return _reads(db, election, include_quarantined, sheets=False)


def sheet_readings(db, election=None, include_quarantined=False):
    """Machine readings of collation sheets (EC8B to EC8E) photographed at collation centres; pu_code holds the area code (13/02/03, 13/02, 13 or NG)."""
    return _reads(db, election, include_quarantined, sheets=True)


def image_of(d, sha):
    """(bytes, mime) of a kept photo or form copy; PDFs as their first page."""
    od = os.path.join(d, "archive", "objects")
    import formvision
    for ext in formvision.EXTS + (".bin",):
        p = os.path.join(od, sha + ext)
        if os.path.exists(p):
            data = open(p, "rb").read()
            return formvision.prepare(data)
    return None, None


def _confirm_read(d, db, env, prov, sha, rows, parties):
    """One confirming model's blind reading of some rows of one image, cached write-once."""
    import ai_reader as AI
    have = {r[0]: json.loads(r[1]) for r in db.execute("SELECT row, value FROM confirm_reads WHERE file_sha256=? AND model=?", (sha, prov.model))}
    miss = sorted(r for r in rows if r not in have)
    if miss:
        img, mime = image_of(d, sha)
        if img is None:
            raise ValueError("the image is not available")
        task = AR.task_for(parties)
        task = dict(task, rows=sorted(set(task["rows"]) | set(miss)))
        prov.data_dir = d
        vals, _, _ = AI.read_cells(prov, img, mime, task, keys=[r + "|FIGURE" for r in miss])
        for r in miss:
            have[r] = vals.get(r + "|FIGURE")
            db.execute("INSERT OR IGNORE INTO confirm_reads VALUES(?,?,?,?,?)", (sha, r, prov.model, json.dumps(have[r]), inv.now()))
    return have


def confirm(d, db, env, sha, cells, exclude=(), partial=None):
    """No AI reading becomes a finding unconfirmed (after Testigo Digital's rule). A model that was not one of the two readers re-reads, blind, every cell the
    finding relies on. A cell is confirmed if that model reads the same value; if it does not (a different digit, or unclear), two further models are asked
    and both must read the same value. Values with an unclear digit need a consistent reading. Returns (ok, explanation); readings are cached write-once."""
    cfg = config(d).get("ai_reader") or {}
    cells = {r: v for r, v in cells.items() if v is not None}
    if not cells:
        return True, "nothing to confirm"
    if cfg.get("confirm_findings", True) is False:
        return True, "confirmation switched off by the operator"
    import providers as PV
    import ag_crosscheck as XC
    readers = {x.get("model") for x in cfg.get("readers") or []} | set(exclude or ())       # a model that helped decide a value never confirms it
    chain, seen = [], set()
    for c in ([cfg["arbiter"]] if cfg.get("arbiter") else []) + list(cfg.get("rereaders") or []):
        if c.get("model") not in readers and c.get("model") not in seen:
            chain.append(PV.Provider(c, env)); seen.add(c.get("model"))
    if not chain:
        return False, "no model that took no part in the reading is configured to confirm it (ai_reader.rereaders)"
    parties = cfg.get("parties") or AR.DEFAULT_PARTIES
    def agrees(got, want):
        return got is not None and (got == want if isinstance(want, int) else not XC.apart(got, want) and got != "?")
    bad = []
    for r, want in sorted(cells.items()):
        try:
            got = _confirm_read(d, db, env, chain[0], sha, [r], parties).get(r)
        except Exception as e:
            return False, "the confirming model could not read it (%s)" % str(e)[:100]
        if agrees(got, want):
            continue
        more = []
        for prov in chain[1:3]:
            try:
                more.append(_confirm_read(d, db, env, prov, sha, [r], parties).get(r))
            except Exception:
                more.append(None)
        if len(more) == 2 and all(agrees(x, want) for x in more):
            continue
        if (partial is not None and isinstance(want, int) and isinstance(got, str)
                and "?" in got and any(c.isdigit() for c in got) and len(got) == len(str(want))
                and not XC.apart(got, want) and more and all(x == want for x in more)):
            partial[r] = got
            continue
        bad.append("%s reads %s to %s%s, against %s" % (r, fmt(got), chain[0].model, (" and %s to the next two" % " / ".join(fmt(x) for x in more)) if more else "", fmt(want)))
    return (not bad), ("; ".join(bad) if bad else "confirmed by models other than the readers")


def fmt(v):
    if v is None:
        return "unreadable"
    return "{:,}".format(v) if isinstance(v, int) else str(v)


def write_public(d, name, obj):
    p = os.path.join(d, "public", "agents")
    os.makedirs(os.path.dirname(os.path.join(p, name)), exist_ok=True)
    tmp = os.path.join(p, name + ".tmp")
    with open(tmp, "w", encoding="utf-8") as fh:
        if isinstance(obj, str):
            fh.write(obj)
        else:
            json.dump(obj, fh, indent=1, sort_keys=True, default=str)
    os.replace(tmp, os.path.join(p, name))
    return os.path.join(p, name)


# ------------------------------------------------------------------ integrity agent (lives here: it guards all the others)
KNOWN = "known_breaks.json"


def known_breaks(d):
    """Breaks in the public history that were openly acknowledged (public/known_breaks.json). Each is accepted only for that exact line with that exact content."""
    try:
        return json.load(open(os.path.join(d, "public", KNOWN), encoding="utf-8")).get("breaks", [])
    except (OSError, ValueError):
        return []


def acknowledge(d, line, reason):
    """Records a break openly: a public entry naming the line, its fingerprints and the reason, plus an event in the history itself. It changes nothing in the history.
    Only a link break can be acknowledged, never an edited entry."""
    import verify_chain
    text = open(os.path.join(d, "public", "changelog.jsonl"), encoding="utf-8").read()
    r = verify_chain.check(text, None, known_breaks(d))
    b = [x for x in r["breaks"] if x["line"] == int(line)]
    require(b, "line %s has no link break to acknowledge" % line)
    require(not any("line %d: the entry" % int(line) in p for p in r["problems"]), "that line's content was edited; it cannot be acknowledged")
    b = b[0]
    cur = known_breaks(d)
    if not any(int(x["line"]) == b["line"] and x["hash"] == b["hash"] for x in cur):
        cur.append({"line": b["line"], "prev": b["prev"], "hash": b["hash"], "expected_prev": b["expected_prev"], "acknowledged_at": inv.now(), "reason": reason})
    write_public_root(d, KNOWN, {"note": "Breaks in the public history that were found and acknowledged openly. Nothing was edited or removed. A break is accepted only for that exact line with that exact content.", "breaks": cur})
    db = open_db(d)
    try:
        inv.event(db, "chain_break_acknowledged", "Public history line %d does not link to line %d (its stated previous fingerprint %s differs from the fingerprint of the line before, %s). Reason recorded: %s. Nothing was edited or removed." % (
            b["line"], b["line"] - 1, (b["prev"] or "")[:12], b["expected_prev"][:12], reason), author="operator")
        db.commit()
    finally:
        db.close()
    return b


def write_public_root(d, name, obj):
    p = os.path.join(d, "public", name)
    os.makedirs(os.path.dirname(p), exist_ok=True)
    inv.write_file(p, json.dumps(obj, indent=1, sort_keys=True))

def integrity(d, db, env):
    import merkle
    problems = []
    import verify_chain
    cl = os.path.join(d, "public", "changelog.jsonl")
    if os.path.exists(cl):
        r = verify_chain.check(open(cl, encoding="utf-8").read(), None, known_breaks(d))
        problems += ["public history: " + p for p in r["problems"]]
    m = merkle.verify(d)
    problems += m.get("problems", [])
    if problems:
        if not halted(d):
            json.dump({"reason": "integrity check failed", "at": inv.now(), "problems": problems[:20]}, open(os.path.join(d, HALT), "w", encoding="utf-8"), indent=1)
            inv.event(db, "agents_halted", "Automatic publishing paused: the integrity check of the public history did not pass (%d problem(s)). Nothing is published until it is resolved." % len(problems), author="agent:integrity")
        return {"ok": False, "problems": problems[:20]}
    return {"ok": True, "checkpoints": m.get("checkpoints"), "log_lines": m.get("log_lines")}


def _agent_fn(name):
    if name == "integrity":
        return integrity
    mod = importlib.import_module(MODULES[name])
    return getattr(mod, name)


LAST_QUIET = {}


def _busy(res):
    return isinstance(res, dict) and any((isinstance(v, int) and not isinstance(v, bool) and v) or v is False for v in res.values())


def run_once(d, env=None, only=None):
    env = env if env is not None else os.environ
    names = [n for n in enabled(d) if not only or n in only]
    out = {}
    db0 = open_db(d)
    try:
        import method
        method.record(d, db0); db0.commit()
    except Exception as e:
        out["method"] = {"error": str(e)[:300]}
    finally:
        db0.close()
    for n in names:
        db = open_db(d)
        started = inv.now()
        try:
            res = _agent_fn(n)(d, db, env)
            db.commit()
            quiet_for = time.time() - LAST_QUIET.get((d, n), 0)
            if _busy(res) or quiet_for >= 3600:
                db.execute("INSERT INTO agent_runs(agent,started,finished,status,summary) VALUES(?,?,?,?,?)", (n, started, inv.now(), "ok", json.dumps(res, default=str)[:4000]))
                if not _busy(res):
                    LAST_QUIET[(d, n)] = time.time()
            out[n] = res
        except Exception as e:
            db.rollback()
            db.execute("INSERT INTO agent_runs(agent,started,finished,status,summary,error) VALUES(?,?,?,?,?,?)",
                       (n, started, inv.now(), "error", None, ("%s: %s" % (type(e).__name__, e))[:600] + "\n" + traceback.format_exc()[-1500:]))
            out[n] = {"error": str(e)[:300]}
        finally:
            db.commit(); db.close()
    write_public(d, "status.json", status(d))
    return out


def status(d):
    db = open_db(d)
    try:
        last = {}
        for r in db.execute("SELECT agent, MAX(id) FROM agent_runs GROUP BY agent"):
            x = db.execute("SELECT * FROM agent_runs WHERE id=?", (r[1],)).fetchone()
            last[r[0]] = {"finished": x["finished"], "status": x["status"], "summary": json.loads(x["summary"]) if x["summary"] else None, "error": (x["error"] or "").split("\n")[0] or None}
        caps = db.execute("SELECT COUNT(*) FROM captures").fetchone()[0]
        reads = db.execute("SELECT COUNT(*) FROM ai_form_reads_latest WHERE status='read'").fetchone()[0]
        pub = {r[0]: r[1] for r in db.execute("SELECT agent, COUNT(*) FROM agent_published GROUP BY agent")}
        held = db.execute("SELECT COUNT(*) FROM agent_held").fetchone()[0]
        q = db.execute("SELECT COUNT(DISTINCT submission_id) FROM agent_quarantine").fetchone()[0]
        cor = db.execute("SELECT COUNT(*) FROM agent_corrections").fetchone()[0]
    finally:
        db.close()
    return {"generated_at": inv.now(), "enabled": enabled(d), "halted": halted(d), "accuracy_gate_passed": gate_ok(d), "captures": caps, "photos_read_by_ai": reads,
            "published_by_agent": pub, "held": held, "photos_kept_out_as_reused": q, "corrections_after_challenge": cor, "agents": last,
            "people_needed_for": ["taking the photo at the polling unit", "a witness's statement on oath", "the certificate for electronic evidence (Evidence Act s.84)",
                                  "applying to INEC for certified true copies", "filing in court"]}


def main(argv=None):
    ap = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    s = ap.add_subparsers(dest="cmd", required=True)
    r = s.add_parser("run"); r.add_argument("dir"); r.add_argument("--every", type=int, default=30); r.add_argument("--once", action="store_true"); r.add_argument("--only")
    s.add_parser("status").add_argument("dir")
    h = s.add_parser("halt"); h.add_argument("dir"); h.add_argument("--reason", required=True)
    s.add_parser("resume").add_argument("dir")
    k = s.add_parser("acknowledge"); k.add_argument("dir"); k.add_argument("--line", required=True, type=int); k.add_argument("--reason", required=True)
    a = ap.parse_args(argv)
    if a.cmd == "status":
        print(json.dumps(status(a.dir), indent=1, default=str)); return 0
    if a.cmd == "halt":
        json.dump({"reason": a.reason, "at": inv.now(), "by": "operator"}, open(os.path.join(a.dir, HALT), "w", encoding="utf-8"))
        print("halted"); return 0
    if a.cmd == "acknowledge":
        b = acknowledge(a.dir, a.line, a.reason)
        print("acknowledged line %d; now run: agents resume %s" % (b["line"], a.dir)); return 0
    if a.cmd == "resume":
        db = open_db(a.dir)
        try:
            r_ = integrity(a.dir, db, os.environ)
        finally:
            db.commit(); db.close()
        if not r_["ok"]:
            print("integrity check still fails; not resuming:\n  " + "\n  ".join(r_["problems"])); return 1
        if os.path.exists(os.path.join(a.dir, HALT)):
            os.remove(os.path.join(a.dir, HALT))
        print("resumed"); return 0
    only = set(a.only.split(",")) if a.only else None
    while True:
        try:
            res = run_once(a.dir, only=only)
            busy = {k: v for k, v in res.items() if v and any(isinstance(x, int) and x for x in (v.values() if isinstance(v, dict) else []))}
            if busy:
                print(json.dumps(busy, default=str), flush=True)
        except Exception as e:
            print("agents: %s" % e, file=sys.stderr, flush=True)
        if a.once:
            return 0
        time.sleep(a.every)


if __name__ == "__main__":
    sys.exit(main())
