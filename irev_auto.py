#!/usr/bin/env python3
"""Collects INEC's polling unit result listings by itself. No person has to save anything.

    python irev_auto.py run DIR              run for ever (this is the civiclens-inec service)
    python irev_auto.py once DIR [--wards N] one pass, then stop
    python irev_auto.py find DIR             list the elections on INEC's portal and which ones would be collected
    python irev_auto.py status DIR           what has been collected and what is failing

How it works: an ordinary browser (Playwright, Chromium) opens INEC's public result pages the way any visitor does, and keeps the answer the page itself receives, unchanged. That answer is
handed to irev.ingest, which fingerprints it and records every unit, form link and upload time. The portal's own keys are never read, stored or reused, nothing is logged in to, no address is
guessed beyond the portal's own page links, and an access refusal is respected: the collector stops for an hour, says so in its status, and does not try to get round it.

To stay light on the portal it opens a ward again only when INEC's own count of uploads for that ward has changed, plus a slow turn through the wards seen longest ago, which is how a form replaced
without the count changing is noticed. Form images are then fetched from the links in the listings and fingerprinted (irev.archive).

Settings, sources.json: "results": {"auto": {"enabled": true, "tabs": 8, "every": 300, "watch_days": 45, "rotate": 200, "archive": true, "archive_limit": 3000, "archive_workers": 6, "min_free_gb": 20,
  "rehearse": [{"portal_id": "...", "election": "osun2026-rehearsal", "type": "gov"}]}}
A mock election on the portal is never collected as a real one; it can only be named under "rehearse", with an election id of its own.
"""
import argparse
import asyncio
import json
import os
import re
import shutil
import sqlite3
import sys
import tempfile
import threading
import time
from datetime import date

import contests as CT
import investigator as inv
import irev

SITE = "https://www.inecelectionresults.ng"
TYPES = {"presidential": ("5f129a04df41d910dcdc1d50", "pres"), "governorship": ("5f129a04df41d910dcdc1d51", "gov"), "senate": ("5f129a04df41d910dcdc1d52", "sen"),
         "house": ("5f129a04df41d910dcdc1d53", "rep"), "state_assembly": ("5f129a04df41d910dcdc1d54", "sha")}
SCHEMA = """
CREATE TABLE IF NOT EXISTS ia_pause(id INTEGER PRIMARY KEY, until_at REAL, reason TEXT);
CREATE TABLE IF NOT EXISTS ia_elections(portal_id TEXT PRIMARY KEY, election TEXT, type TEXT, name TEXT, found_at TEXT, rehearsal INTEGER);
CREATE TABLE IF NOT EXISTS ia_lgas(portal_id TEXT, lga_id TEXT, name TEXT, swept_at REAL, fails INTEGER DEFAULT 0, PRIMARY KEY(portal_id, lga_id));
CREATE TABLE IF NOT EXISTS ia_wards(portal_id TEXT, lga_id TEXT, ward_id TEXT, name TEXT, uploads INTEGER, units INTEGER, taken_uploads INTEGER, visited_at REAL, fails INTEGER DEFAULT 0, error TEXT,
  PRIMARY KEY(portal_id, ward_id));
"""
OID = re.compile(r"[0-9a-f]{24}")
DAY = 86400


class Refused(Exception):
    """The portal answered 401, 403 or 429."""


def cfg(d):
    c = {"enabled": True, "tabs": 8, "every": 300, "watch_days": 45, "rotate": 200, "archive": True, "archive_limit": 3000, "archive_workers": 6, "min_free_gb": 20, "timeout": 45, "pause": 0.5,
         "wards_per_pass": 3000, "rehearse": [], "refind_hours": 1}
    c.update((inv.load_config(d).get("results") or {}).get("auto") or {})
    return c


def open_state(d):
    db = sqlite3.connect(os.path.join(d, "inec_auto.sqlite"), timeout=60)
    db.row_factory = sqlite3.Row
    db.executescript(SCHEMA)
    return db


# ------------------------------------------------------------------ the browser
class Browser:
    """Opens public pages and returns the answer the page itself received. `tabs` pages work side by side."""

    def __init__(self, tabs=8, timeout=45, pause=0.5):
        self.tabs, self.timeout, self.pause, self.used = tabs, timeout, pause, 0

    async def __aenter__(self):
        from playwright.async_api import async_playwright
        self.pw = await async_playwright().start()
        self.b = await self.pw.chromium.launch()
        self.ctx = await self.b.new_context()

        async def light(route):
            if route.request.resource_type in ("image", "font", "media"):
                await route.abort()
            else:
                await route.continue_()
        await self.ctx.route("**/*", light)
        self.free = asyncio.Queue()
        for _ in range(self.tabs):
            self.free.put_nowait(await self.ctx.new_page())
        return self

    async def __aexit__(self, *a):
        await self.b.close()
        await self.pw.stop()

    async def get(self, path, ends):
        """Bytes of the answer whose address ends with `ends`, received by the public page at `path`."""
        pg = await self.free.get()
        try:
            async with pg.expect_response(lambda r: "/api/v1/" in r.url and r.url.endswith(ends) and r.request.method == "GET", timeout=self.timeout * 1000) as got:
                await pg.goto(SITE + path, wait_until="domcontentloaded", timeout=self.timeout * 1000)
            r = await got.value
            if r.status in (401, 403, 429):
                raise Refused("INEC's portal answered %d" % r.status)
            if r.status != 200:
                raise ValueError("INEC's portal answered %d" % r.status)
            return await r.body()
        except Refused:
            raise
        except Exception:
            try:                                                  # a stuck page is replaced so one bad load does not spoil the next
                await pg.close()
            except Exception:
                pass
            pg = await self.ctx.new_page()
            raise
        finally:
            await asyncio.sleep(self.pause)
            self.used += 1
            if self.used % 25 == 0 and not pg.is_closed():        # pages are replaced in turn, so memory does not build up over thousands of wards
                await pg.close()
                pg = await self.ctx.new_page()
            self.free.put_nowait(pg)


def data_of(raw, kind):
    j = json.loads(raw)
    if not isinstance(j, dict) or not isinstance(j.get("data"), kind):
        raise ValueError("the portal's answer does not have the expected shape")
    return j


# ------------------------------------------------------------------ which elections
def name_date(name):
    """The date written in the election's name. The portal's own date field is not used: it has been seen three years out."""
    m = re.search(r"(20\d\d)-(\d\d)-(\d\d)", name or "")
    if m:
        return "-".join(m.groups())
    m = re.search(r"(\d\d)-(\d\d)-(20\d\d)", name or "")
    return "%s-%s-%s" % (m.group(3), m.group(2), m.group(1)) if m else ""


def is_mock(name):
    return bool(re.search(r"\bmock\b|\btest\b|\bdemo\b|simulat", name or "", re.I))


def ours(kind, name, dates=None):
    """The CivicLens election a portal entry belongs to, or None."""
    if is_mock(name) or re.search(r"\b(?:bye?[- ]?election|re-?run|supplementary)\b", name or "", re.I):
        return None
    return CT.ELECTION[kind] if name_date(name) == (dates or CT.DATES)[kind] else None


async def find(br, db, c, dates=None):
    out = {"seen": 0, "added": [], "errors": []}
    for kind, (tid, short) in TYPES.items():
        try:
            j = data_of(await br.get("/elections/types/%s?type=%s" % (tid, short), "/elections?election_type=" + tid), list)
        except Refused:
            raise
        except Exception as e:
            out["errors"].append("%s list: %s" % (kind, str(e).splitlines()[0][:140]))
            continue
        for x in j["data"]:
            pid, name = str(x.get("_id") or ""), irev.squash(x.get("full_name"), 160)
            if not OID.fullmatch(pid):
                continue
            out["seen"] += 1
            el = ours(kind, name, dates)
            if el and not db.execute("SELECT 1 FROM ia_elections WHERE portal_id=?", (pid,)).fetchone():
                db.execute("INSERT INTO ia_elections VALUES(?,?,?,?,?,0)", (pid, el, kind, name, inv.now()))
                out["added"].append(name)
    for r in c["rehearse"]:
        if OID.fullmatch(r.get("portal_id", "")) and r.get("election") and r["election"] not in CT.ELECTION.values():
            kind = next((k for k, v in TYPES.items() if v[1] == r.get("type")), "governorship")
            db.execute("INSERT OR REPLACE INTO ia_elections VALUES(?,?,?,?,?,1)", (r["portal_id"], r["election"], kind, "rehearsal", inv.now()))
        else:
            out["errors"].append("rehearsal entry ignored: it needs a portal id and an election id that is not a real one")
    db.commit()
    return out


# ------------------------------------------------------------------ walking the portal
async def lgas(br, db, e):
    """Fills the list of local governments of one election. Presidential pages are opened state by state."""
    pages = ([("/elections/%s?state=%d" % (e["portal_id"], n), "/elections/%s/lga/state/%d" % (e["portal_id"], n)) for n in range(1, 38)] if e["type"] == "presidential"
             else [("/elections/%s?type=%s" % (e["portal_id"], TYPES[e["type"]][1]), "/elections/%s/lga" % e["portal_id"])])
    errors = []

    async def one(path, ends):
        try:
            j = data_of(await br.get(path, ends), list)
        except Refused:
            raise
        except Exception as x:
            errors.append("%s: %s" % (path, str(x).splitlines()[0][:140]))
            return
        for it in j["data"]:
            lg = it.get("lga") if isinstance(it.get("lga"), dict) else {}
            if OID.fullmatch(str(lg.get("_id") or "")):
                db.execute("INSERT OR IGNORE INTO ia_lgas(portal_id,lga_id,name) VALUES(?,?,?)", (e["portal_id"], lg["_id"], irev.squash(lg.get("name"), 60)))
    await gather(one(*p) for p in pages)
    db.commit()
    return errors


async def gather(jobs):
    """Runs the jobs together; a refusal by the portal stops them all."""
    tasks = [asyncio.ensure_future(j) for j in jobs]
    try:
        await asyncio.gather(*tasks)
    except BaseException:
        for t in tasks:
            t.cancel()
        await asyncio.gather(*tasks, return_exceptions=True)
        raise


async def sweep(br, db, pid, lga):
    """One local government page: its wards, and INEC's count of uploads in each."""
    try:
        j = data_of(await br.get("/elections/%s/context/ward/lga/%s" % (pid, lga), "/elections/%s/lga/%s" % (pid, lga)), dict)
        up = {str(x.get("_id")): int(x.get("count") or 0) for x in j.get("results") or [] if isinstance(x, dict)}
        n = {str(x.get("_id")): int(x.get("count") or 0) for x in j.get("pus") or [] if isinstance(x, dict)}
        for w in j["data"].get("wards") or []:
            wid = str(w.get("_id") or "")
            if OID.fullmatch(wid):
                db.execute("INSERT INTO ia_wards(portal_id,lga_id,ward_id,name,uploads,units) VALUES(?,?,?,?,?,?) ON CONFLICT(portal_id,ward_id) DO UPDATE SET uploads=excluded.uploads, units=excluded.units",
                           (pid, lga, wid, irev.squash(w.get("name"), 60), up.get(wid, 0), n.get(wid, 0)))
        db.execute("UPDATE ia_lgas SET swept_at=?, fails=0 WHERE portal_id=? AND lga_id=?", (time.time(), pid, lga))
        return None
    except Refused:
        raise
    except Exception as x:
        db.execute("UPDATE ia_lgas SET fails=fails+1 WHERE portal_id=? AND lga_id=?", (pid, lga))
        return "lga %s: %s" % (lga, str(x).splitlines()[0][:140])


def due(db, pid, limit, rotate):
    """Wards to open now: count changed (or never opened) first, the ones that keep failing last; then a turn through those opened longest ago."""
    rows = db.execute("SELECT * FROM ia_wards WHERE portal_id=? AND uploads>0 AND (taken_uploads IS NULL OR taken_uploads!=uploads) ORDER BY fails, COALESCE(visited_at,0) LIMIT ?", (pid, limit)).fetchall()
    left = min(rotate, limit - len(rows))
    if left > 0:
        rows += db.execute("SELECT * FROM ia_wards WHERE portal_id=? AND uploads>0 AND taken_uploads=uploads AND visited_at<? ORDER BY visited_at LIMIT ?", (pid, time.time() - 3600, left)).fetchall()
    return [dict(r) for r in rows]


async def take(br, db, w, folder):
    """One ward page: the polling unit list, kept exactly as the page received it."""
    path = "/elections/%s/context/pus/lga/%s/ward/%s" % (w["portal_id"], w["lga_id"], w["ward_id"])
    try:
        raw = await br.get(path, "/elections/%s/pus?ward=%s" % (w["portal_id"], w["ward_id"]))
        j = data_of(raw, list)
        eid = (j.get("election") or {}).get("_id") or next((x["election"].get("_id") for x in j["data"] if isinstance(x, dict) and isinstance(x.get("election"), dict)), None)
        if eid and eid != w["portal_id"]:
            raise ValueError("the answer is about another election")
        f = os.path.join(folder, "%s_%s.json" % (w["portal_id"], w["ward_id"]))
        with open(f, "wb") as fh:
            fh.write(raw)
        return f, w, sum(1 for x in j["data"] if isinstance(x, dict) and isinstance(x.get("document"), dict) and x["document"].get("url"))
    except Refused:
        raise
    except Exception as x:
        db.execute("UPDATE ia_wards SET fails=fails+1, error=?, visited_at=? WHERE portal_id=? AND ward_id=?", (str(x).splitlines()[0][:200], time.time(), w["portal_id"], w["ward_id"]))
        return None


def locked_retry(fn, tries=6):
    for i in range(tries):
        try:
            return fn()
        except sqlite3.OperationalError as x:
            if "locked" not in str(x) or i == tries - 1:
                raise
            time.sleep(5 * (i + 1))


async def one_pass(d, br, db, c, today=None, max_wards=None):
    """One pass over every election being watched. Returns counts. Everything taken is filed even if the portal refuses half way."""
    today = today or date.today().isoformat()
    out = {"elections": 0, "lga_pages": 0, "ward_pages": 0, "units_new": 0, "units_changed": 0, "errors": [], "refused": ""}
    limit = max_wards or int(c["wards_per_pass"])
    for e in [dict(r) for r in db.execute("SELECT * FROM ia_elections ORDER BY rehearsal, election, portal_id")]:
        day = CT.DATES.get(e["type"])
        if not e["rehearsal"] and not (0 <= (date.fromisoformat(today) - date.fromisoformat(day)).days <= int(c["watch_days"])):
            continue                                              # listed, but nothing is uploaded before election day
        out["elections"] += 1
        got = []
        with tempfile.TemporaryDirectory(prefix="inec_") as folder:
            try:
                have = db.execute("SELECT COUNT(*) FROM ia_lgas WHERE portal_id=?", (e["portal_id"],)).fetchone()[0]
                if have < (774 if e["type"] == "presidential" else 1):
                    out["errors"] += await lgas(br, db, e)
                ids = [r[0] for r in db.execute("SELECT lga_id FROM ia_lgas WHERE portal_id=? ORDER BY fails, COALESCE(swept_at,0)", (e["portal_id"],))]

                async def sw(i):
                    err = await sweep(br, db, e["portal_id"], i)
                    out["lga_pages"] += 1
                    if err:
                        out["errors"].append(err)

                async def tk(w):
                    r = await take(br, db, w, folder)
                    out["ward_pages"] += 1
                    if r:
                        got.append(r)
                # local governments in groups, their changed wards straight after: early uploads are not kept waiting for a national sweep
                for i in range(0, len(ids), 40):
                    await gather(sw(x) for x in ids[i:i + 40])
                    db.commit()
                    todo = due(db, e["portal_id"], max(0, limit - out["ward_pages"]), 0)
                    await gather(tk(w) for w in todo)
                    file_them(d, db, e, got, out)
                await gather(tk(w) for w in due(db, e["portal_id"], max(0, limit - out["ward_pages"]), int(c["rotate"])))
            except Refused as x:
                out["refused"] = str(x)
            finally:
                file_them(d, db, e, got, out)
        if out["refused"]:
            break
    db.commit()
    return out


def file_them(d, db, e, got, out):
    if not got:
        return
    st = locked_retry(lambda: irev.ingest(d, [g[0] for g in got], election=e["election"], publish=False, how="collected automatically from the public pages, kept unchanged with its fingerprint"))
    out["units_new"] += st["units_new"]
    out["units_changed"] += st["units_changed"]
    out["errors"] += st["unreadable_files"][:20]
    bad = {x.split(":")[0] for x in st["unreadable_files"]}
    for f, w, n in got:
        if os.path.basename(f) in bad:
            continue
        # the count is INEC's own; if the page listed fewer forms than the count promised, the ward stays due and is opened again
        db.execute("UPDATE ia_wards SET taken_uploads=?, visited_at=?, fails=CASE WHEN ?<uploads THEN fails+1 ELSE 0 END, error=? WHERE portal_id=? AND ward_id=?",
                   (w["uploads"] if n >= w["uploads"] or w["fails"] >= 3 else n, time.time(), n, "" if n >= w["uploads"] else "page listed %d forms, count said %d" % (n, w["uploads"]), w["portal_id"], w["ward_id"]))
    db.commit()
    got.clear()


# ------------------------------------------------------------------ status
def summary(d, db, last=None):
    els = []
    for e in db.execute("SELECT * FROM ia_elections ORDER BY election, name"):
        w = db.execute("SELECT COUNT(*), SUM(uploads), SUM(units), SUM(CASE WHEN visited_at IS NOT NULL THEN 1 ELSE 0 END), SUM(CASE WHEN uploads>0 AND COALESCE(taken_uploads,-1)!=uploads THEN 1 ELSE 0 END), "
                       "SUM(CASE WHEN fails>2 THEN 1 ELSE 0 END) FROM ia_wards WHERE portal_id=?", (e["portal_id"],)).fetchone()
        els.append({"election": e["election"], "name": e["name"], "portal_id": e["portal_id"], "rehearsal": bool(e["rehearsal"]), "lgas": db.execute("SELECT COUNT(*) FROM ia_lgas WHERE portal_id=?", (e["portal_id"],)).fetchone()[0],
                    "wards": w[0], "uploads_by_inecs_count": w[1] or 0, "units": w[2] or 0, "wards_opened": w[3] or 0, "wards_waiting": w[4] or 0, "wards_failing": w[5] or 0})
    out = {"generated": inv.now(), "elections": els, "last_pass": last, "free_gb": round(shutil.disk_usage(d).free / 1e9, 1),
           "note": "Collected by opening INEC's public result pages. Counts are INEC's own upload counts; nothing here says what a form contains."}
    p = os.path.join(d, "public", "inec_collection.json")
    os.makedirs(os.path.dirname(p), exist_ok=True)
    inv.write_file(p, json.dumps(out, indent=1))
    return out


def keep_while(d, c, stop, res):
    """Runs beside the collecting: images are fetched as soon as their links are filed, so a form that INEC replaces later in the day has already been kept."""
    db = open_state(d)
    try:
        while True:
            last_turn = stop.is_set()                             # one more turn after the pages are done, for the links filed last
            try:
                got = keep_forms(d, db, dict(c, archive_limit=min(200, int(c["archive_limit"]))), recheck=0)
                new = 0
                for el, st in got.items():
                    if isinstance(st, dict):
                        t = res.setdefault(el, {})
                        for k, v in st.items():
                            t[k] = v if k == "skipped" else t.get(k, 0) + v
                        new += st["recorded"]
                    else:
                        res[el] = st
            except Exception as x:
                res["error"], new = ("%s: %s" % (type(x).__name__, x))[:300], 0
            if last_turn:
                return
            if not new:
                stop.wait(20)
    finally:
        db.close()


def keep_forms(d, db, c, recheck=100):
    """Fetch and fingerprint form images from the listed links, stopping while there is still room on the disk."""
    res = {}
    for el in sorted({r[0] for r in db.execute("SELECT DISTINCT election FROM ia_elections")}):
        target = os.path.join(d, "archive", "objects")
        if shutil.disk_usage(target if os.path.isdir(target) else d).free < float(c["min_free_gb"]) * 1e9:
            res["stopped"] = "less than %s GB free: form links are still recorded, images are not kept until there is room" % c["min_free_gb"]
            break
        res[el] = locked_retry(lambda: irev.archive(d, el, limit=int(c["archive_limit"]), delay=0, publish=False, workers=int(c["archive_workers"]), recheck=recheck, reserve=int(float(c["min_free_gb"]) * 1e9)))
    return res


async def session(d, c, ever=True, max_wards=None, browser=None):
    db = open_state(d)
    try:
        found_at, wait = 0.0, 0
        while True:
            last = {"started": inv.now()}
            pause = db.execute("SELECT until_at,reason FROM ia_pause WHERE id=1").fetchone()
            if pause and pause[0] > time.time():
                last.update(refused=pause[1], retry_at=pause[0])
                summary(d, db, last)
                if not ever:
                    return last
                await asyncio.sleep(max(0, pause[0] - time.time()))
                c = cfg(d)
                if not c["enabled"]:
                    return last
                continue
            stop, beside = threading.Event(), {}
            t = threading.Thread(target=keep_while, args=(d, c, stop, beside), daemon=True) if c["archive"] and ever else None
            if t:
                t.start()
            try:
                async with (browser or Browser)(int(c["tabs"]), int(c["timeout"]), float(c["pause"])) as br:   # a fresh browser each pass, so memory never builds up
                    if time.time() - found_at > float(c["refind_hours"]) * 3600:
                        last["find"] = await find(br, db, c)
                        found_at = time.time()
                    last.update(await one_pass(d, br, db, c, max_wards=max_wards))
            except Refused as x:
                last["refused"] = str(x)
            except Exception as x:
                last["error"] = ("%s: %s" % (type(x).__name__, x))[:300]
            stop.set()
            if last.get("refused"):
                last["retry_at"] = time.time() + 3600
                db.execute("INSERT OR REPLACE INTO ia_pause VALUES(1,?,?)", (last["retry_at"], last["refused"]))
                db.commit()
            if t:
                await asyncio.to_thread(t.join)
                last["forms_beside"] = beside
            if c["archive"] and not last.get("refused"):
                try:
                    last["forms"] = keep_forms(d, db, c)
                except Exception as x:
                    last["forms_error"] = ("%s: %s" % (type(x).__name__, x))[:300]
            last["finished"] = inv.now()
            last["errors"] = (last.get("errors") or [])[:30]
            summary(d, db, last)
            print(json.dumps(last), flush=True)
            if not ever:
                return last
            wait = 3600 if last.get("refused") else min(3600, max(int(c["every"]), wait * 2)) if last.get("error") else int(c["every"])
            await asyncio.sleep(wait)
            c = cfg(d)
            if not c["enabled"]:
                return last
    finally:
        db.close()


def main(argv=None):
    ap = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    ap.add_argument("cmd", choices=["run", "once", "find", "status"])
    ap.add_argument("dir")
    ap.add_argument("--wards", type=int, default=None)
    a = ap.parse_args(argv)
    c = cfg(a.dir)
    if a.cmd == "status":
        db = open_state(a.dir)
        p = os.path.join(a.dir, "public", "inec_collection.json")
        last = json.load(open(p)).get("last_pass") if os.path.exists(p) else None
        print(json.dumps(summary(a.dir, db, last), indent=1))
        return 0
    if not c["enabled"]:
        print("switched off in settings (results.auto.enabled)")
        return 0
    if a.cmd == "find":
        async def f():
            db = open_state(a.dir)
            async with Browser(1, int(c["timeout"]), float(c["pause"])) as br:
                r = await find(br, db, c)
            r["collecting"] = [dict(x) for x in db.execute("SELECT * FROM ia_elections")]
            return r
        print(json.dumps(asyncio.run(f()), indent=1))
        return 0
    asyncio.run(session(a.dir, c, ever=a.cmd == "run", max_wards=a.wards))
    return 0


if __name__ == "__main__":
    sys.exit(main())
