#!/usr/bin/env python3
"""CivicLens IReV forms 0.1: which result forms INEC's portal lists for each polling unit, and when each was uploaded. No figures, no call.

    python irev.py ingest DIR FILE_OR_FOLDER [...] [--election NAME]   # ward files you saved from INEC's results portal in your own browser
    python irev.py archive DIR --election NAME --limit 200 --delay 2   # keep a fingerprinted copy of each listed form
    python irev.py scan DIR --election NAME                            # print the neutral checks

Ward files normally arrive by themselves: irev_auto.py opens INEC's public pages in a browser and hands each ward's list to this module. A file a person saved from the portal (Network tab, the
polling-unit list for one ward, Response, Copy response) is accepted the same way. Either is read exactly as received, kept unchanged with its fingerprint, and the
list of units, form links and upload times in it is recorded. Only form links on hosts in DIR/sources.json under results.form_hosts are kept.
The archive step fetches those links one by one (robots.txt honoured, a delay between requests); it never guesses a link.

Checks, the same for every unit and every ward: the same link or the same file listed for more than one unit; a link whose numbers do not
follow the pattern the other units in the ward share; a link whose state number differs from the unit's state. None of these says why.
Open the form and look. No names of voters, officials or candidates are stored.
"""
import argparse
import csv
import hashlib
import io
import json
import os
import re
import shutil
import sys
import urllib.parse
from collections import Counter, defaultdict

import investigator as inv
import results as R

SCHEMA = """
CREATE TABLE IF NOT EXISTS irev_files(sha256 TEXT PRIMARY KEY, election TEXT, saved_at TEXT, name TEXT, units INTEGER, ward TEXT);
CREATE TABLE IF NOT EXISTS irev_forms(election TEXT, pu_code TEXT, version INTEGER, seen_at TEXT, uploaded_at TEXT, form_url TEXT, doc_id TEXT,
  form_sha256 TEXT, pu_id INTEGER, path_ids TEXT, file_sha TEXT, state TEXT, lga TEXT, ward TEXT, pu_name TEXT, PRIMARY KEY(election, pu_code, version));
"""
CODE = re.compile(r"\d{1,2}/\d{1,2}/\d{1,2}/\d{1,4}")


# INEC's own order in unit codes: alphabetical, with the FCT last.
STATES = ["Abia", "Adamawa", "Akwa Ibom", "Anambra", "Bauchi", "Bayelsa", "Benue", "Borno", "Cross River", "Delta", "Ebonyi", "Edo", "Ekiti", "Enugu", "Gombe", "Imo", "Jigawa", "Kaduna", "Kano",
          "Katsina", "Kebbi", "Kogi", "Kwara", "Lagos", "Nasarawa", "Niger", "Ogun", "Ondo", "Osun", "Oyo", "Plateau", "Rivers", "Sokoto", "Taraba", "Yobe", "Zamfara", "FCT"]
STATE_NAMES = {s.upper() for s in STATES} | {"FEDERAL CAPITAL TERRITORY", "NASSARAWA"}


def state_of(code):
    n = code.split("/")[0]
    return STATES[int(n) - 1].upper() if n.isdigit() and 1 <= int(n) <= 37 else n


def open_db(d):
    db = R.open_results_db(d)
    db.executescript(SCHEMA)
    return db


def squash(s, n=120):
    return R.clean(" ".join(str(s or "").split()), n)


def path_ids(url):
    """The whole numbers that come before the file name in the link, for example .../results/2985/13/244/2812/36912/<code>.jpg -> [2985, 13, 244, 2812, 36912]."""
    parts = [p for p in urllib.parse.urlparse(url or "").path.split("/") if p]
    nums = []
    for p in parts:
        if re.fullmatch(r"\d{1,9}", p):
            nums.append(int(p))
    return nums


def parse_ward(data, hosts):
    """Returns (election_label, rows, rejects). A bad entry is reported and never stops the rest."""
    try:
        j = json.loads(data.decode("utf-8-sig") if isinstance(data, bytes) else data)
    except ValueError:
        raise ValueError("the file is not the text copied from the portal's polling unit list (it is not valid JSON)")
    if not isinstance(j, dict) or not isinstance(j.get("data"), list):
        raise ValueError("the file has no list of polling units under 'data'")
    el = j.get("election") if isinstance(j.get("election"), dict) else {}
    label = squash(el.get("full_name"), 100)
    if not label:                                                 # the election is named on each unit when the answer comes straight from the page
        label = next((squash(it["election"].get("full_name"), 100) for it in j["data"] if isinstance(it, dict) and isinstance(it.get("election"), dict)), "")
    state = squash(label.split(" - ")[-1], 40) if " - " in label else ""
    if state.upper() not in STATE_NAMES:                          # presidential, senate and house listings are not named after a state: the unit code says which state it is
        state = ""
    rows, rejects = [], []
    for it in j["data"]:
        try:
            if not isinstance(it, dict):
                raise ValueError("entry is not an object")
            pu = it.get("polling_unit") if isinstance(it.get("polling_unit"), dict) else {}
            code = str(it.get("pu_code") or pu.get("pu_code") or "").strip()
            if not CODE.fullmatch(code):
                raise ValueError("polling unit code missing or not in the form NN/NN/NN/NNN")
            lga = squash((pu.get("lga") or {}).get("name") if isinstance(pu.get("lga"), dict) else "", 60)
            wd = it.get("ward") if isinstance(it.get("ward"), dict) else (pu.get("ward") if isinstance(pu.get("ward"), dict) else {})
            ward = squash(wd.get("name"), 60)
            doc = it.get("document") if isinstance(it.get("document"), dict) else {}
            url = str(doc.get("url") or "").strip()
            reason = None
            if not url:
                reason = "no form listed for this unit"
            elif not R.host_ok(url, hosts):
                reason = "form link not on a host in results.form_hosts"
            pid = it.get("polling_unit_id")
            rows.append({"pu_code": code, "pu_name": squash(it.get("name") or pu.get("name"), 120), "state": state or state_of(code), "lga": lga, "ward": ward,
                         "form_url": url[:500] if not reason else "", "uploaded_at": str(doc.get("updated_at") or "")[:40] or None,
                         "doc_id": re.sub(r"[^0-9A-Za-z_-]", "", str(doc.get("_id") or ""))[:40] or None,
                         "pu_id": pid if isinstance(pid, int) and 0 <= pid < 10 ** 9 else None, "note": reason})
        except ValueError as e:
            rejects.append(str(e))
    return label, rows, rejects


def _latest(db, election):
    return db.execute("SELECT * FROM irev_forms f WHERE election=? AND version=(SELECT MAX(version) FROM irev_forms WHERE election=f.election AND pu_code=f.pu_code) "
                      "ORDER BY state, lga, ward, pu_code", (election,)).fetchall()


def write_csv(db, d, election):
    rows = db.execute("SELECT * FROM irev_forms WHERE election=? ORDER BY state, lga, ward, pu_code, version", (election,)).fetchall()
    top = {}
    for r in rows:
        top[r["pu_code"]] = max(top.get(r["pu_code"], 0), r["version"])
    buf = io.StringIO()
    w = csv.writer(buf, lineterminator="\n")
    w.writerow(["election", "state", "lga", "ward", "pu_code", "pu_name", "version", "is_latest", "uploaded_at", "seen_at", "form_url", "form_sha256", "doc_id"])
    for r in rows:
        w.writerow([R.csv_cell(x) for x in (election, r["state"], r["lga"], r["ward"], r["pu_code"], r["pu_name"], r["version"], 1 if r["version"] == top[r["pu_code"]] else 0,
                                           r["uploaded_at"], r["seen_at"], r["form_url"], r["form_sha256"] or "", r["doc_id"] or "")])
    data = buf.getvalue().encode("utf-8")
    h = hashlib.sha256(data).hexdigest()
    rel = "results/%s_forms.csv" % R.slug(election)
    os.makedirs(os.path.join(d, "public", "results"), exist_ok=True)
    with open(os.path.join(d, "public", rel), "wb") as fh:
        fh.write(data)
    db.execute("INSERT OR REPLACE INTO datasets(name,path,sha256,rows,updated,note) VALUES(?,?,?,?,?,?)",
               ("irev:%s" % election, rel, h, len(rows), inv.now(), "Every form link INEC's portal listed for each polling unit in %s, with upload time and file fingerprint." % election))


def ingest(d, paths, election=None, publish=True, how="saved by a person and kept unchanged with its fingerprint"):
    conf = inv.load_config(d)
    hosts = [h.lower() for h in (conf.get("results") or {}).get("form_hosts", [])]
    if not hosts:
        raise SystemExit("Set results.form_hosts in sources.json first (the hosts that serve INEC's result forms).")
    files = []
    for p in paths:
        if os.path.isdir(p):
            files += [os.path.join(p, n) for n in sorted(os.listdir(p)) if os.path.isfile(os.path.join(p, n))]
        else:
            files.append(p)
    db = open_db(d)
    stats = {"files": 0, "already_stored": 0, "units_new": 0, "units_changed": 0, "units_unchanged": 0, "no_form_or_host_refused": 0, "entries_rejected": 0, "unreadable_files": []}
    events = []
    try:
        for p in files:
            with open(p, "rb") as fh:
                data = fh.read()
            try:
                label, rows, rejects = parse_ward(data, hosts)
            except ValueError as e:
                stats["unreadable_files"].append("%s: %s" % (os.path.basename(p), e))
                continue
            el = R.clean(election, 60) if election else R.slug(label or "irev")
            fsha, _ = inv.store_object(d, data, ".json")
            if db.execute("SELECT 1 FROM irev_files WHERE sha256=?", (fsha,)).fetchone():
                stats["already_stored"] += 1
                continue
            stats["files"] += 1
            wards = sorted({"%s / %s" % (r["lga"], r["ward"]) for r in rows})
            db.execute("INSERT INTO irev_files(sha256,election,saved_at,name,units,ward) VALUES(?,?,?,?,?,?)", (fsha, el, inv.now(), os.path.basename(p)[:80], len(rows), "; ".join(wards)[:200]))
            stats["entries_rejected"] += len(rejects)
            for r in rows:
                if r["note"]:
                    stats["no_form_or_host_refused"] += 1
                cur = db.execute("SELECT * FROM irev_forms WHERE election=? AND pu_code=? ORDER BY version DESC LIMIT 1", (el, r["pu_code"])).fetchone()
                if cur and (cur["form_url"], cur["doc_id"], cur["uploaded_at"]) == (r["form_url"], r["doc_id"], r["uploaded_at"]):
                    stats["units_unchanged"] += 1
                    continue
                v = (cur["version"] + 1) if cur else 1
                db.execute("INSERT INTO irev_forms(election,pu_code,version,seen_at,uploaded_at,form_url,doc_id,form_sha256,pu_id,path_ids,file_sha,state,lga,ward,pu_name) "
                           "VALUES(?,?,?,?,?,?,?,?,?,?,?,?,?,?,?)",
                           (el, r["pu_code"], v, inv.now(), r["uploaded_at"], r["form_url"], r["doc_id"], None, r["pu_id"], json.dumps(path_ids(r["form_url"])), fsha,
                            r["state"], r["lga"], r["ward"], r["pu_name"]))
                if cur:
                    stats["units_changed"] += 1
                    what = "the form listed for this unit changed" if cur["form_url"] != r["form_url"] else "the form was uploaded again"
                    events.append((el, "%s %s: %s (version %d to %d)." % (r["state"], r["pu_code"], what, cur["version"], v)))
                else:
                    stats["units_new"] += 1
            events.append((el, None))
        for el, t in events:
            if t:
                inv.event(db, "result_changed", t, author="system")
        elections = sorted({el for el, _ in events})
        for el in elections:
            if stats["units_new"] or stats["units_changed"]:
                inv.event(db, "results_updated", "Form listing update for %s: %d new units, %d changed units. Source: INEC's results portal, %s."
                          % (el, stats["units_new"], stats["units_changed"], how), author="system")
            write_csv(db, d, el)
        db.commit()
        if publish and (stats["units_new"] or stats["units_changed"]):
            inv.publish(db, d, "election", conf.get("publisher", "operator"))
    finally:
        db.close()
    return stats


def archive(d, election, limit=200, delay=2.0, publish=True, workers=1, recheck=0, reserve=0):
    """Keeps a fingerprinted copy of each listed form. `workers` files are fetched side by side. `recheck` forms already kept, the ones checked longest ago, are fetched again: if the file behind
    an unchanged link is now different, both files are kept and the unit gets a new version, so a quiet swap leaves a trace."""
    import crawler
    from concurrent.futures import ThreadPoolExecutor
    conf = inv.load_config(d)
    rc = conf.get("results") or {}
    hosts = [h.lower() for h in rc.get("form_hosts", [])]
    if not hosts:
        raise SystemExit("Set results.form_hosts in sources.json first.")
    db = open_db(d)
    db.execute("CREATE TABLE IF NOT EXISTS irev_rechecks(election TEXT, pu_code TEXT, at TEXT, PRIMARY KEY(election, pu_code))")
    st = {"fetched": 0, "recorded": 0, "changed": 0, "failed": 0, "skipped": 0, "rechecked": 0}
    try:
        units = [dict(u) for u in _latest(db, election) if u["form_url"]]
        hs = sorted({urllib.parse.urlparse(u["form_url"]).hostname for u in units if R.host_ok(u["form_url"], hosts)})
        opts = {"allowed_hosts": hs, "allow_http_hosts": rc.get("allow_http_hosts", []), "delay": delay}
        gate = crawler.Crawler(opts)
        todo = []
        for u in units:
            if u["form_sha256"]:
                continue
            if len(todo) >= limit:
                break
            if not R.host_ok(u["form_url"], hosts) or not gate.can_fetch(u["form_url"]):
                st["skipped"] += 1
                continue
            todo.append(u)
        if recheck:
            when = dict(db.execute("SELECT pu_code, at FROM irev_rechecks WHERE election=?", (election,)).fetchall())
            kept = sorted((u for u in units if u["form_sha256"] and R.host_ok(u["form_url"], hosts) and gate.can_fetch(u["form_url"])), key=lambda u: (when.get(u["pu_code"], ""), u["pu_code"]))
            todo += kept[:recheck]
        db.commit()

        def fetch(u):
            c = gate if workers == 1 else crawler.Crawler(opts)
            c.robots, c.host_delay = gate.robots, gate.host_delay  # read once, not again for every image
            try:
                code, _, data, _, _ = c.get(u["form_url"], max_bytes=20_000_000)
                return u, data if code == 200 and data else None
            except Exception:
                return u, None

        def results():
            if workers == 1:
                for u in todo:
                    yield fetch(u)
                return
            with ThreadPoolExecutor(workers) as ex:
                for i in range(0, len(todo), workers * 4):        # small groups, so only a few images are in memory at once
                    yield from ex.map(fetch, todo[i:i + workers * 4])
        for u, data in results():
            if data and reserve and shutil.disk_usage(os.path.join(d, "archive", "objects")).free < reserve + len(data):
                st["paused_low_disk"] = 1
                break
            if data is None:
                st["failed"] += 1
                continue
            st["fetched"] += 1
            ext = os.path.splitext(urllib.parse.urlparse(u["form_url"]).path)[1][:8] or ".bin"
            h, _ = inv.store_object(d, data, ext)
            if not u["form_sha256"]:
                db.execute("UPDATE irev_forms SET form_sha256=? WHERE election=? AND pu_code=? AND version=?", (h, election, u["pu_code"], u["version"]))
                st["recorded"] += 1
            else:
                st["rechecked"] += 1
                if h != u["form_sha256"] and _latest_version(db, election, u["pu_code"]) == u["version"]:
                    n = dict(u, version=u["version"] + 1, seen_at=inv.now(), form_sha256=h)
                    db.execute("INSERT INTO irev_forms(%s) VALUES(%s)" % (",".join(n), ",".join("?" * len(n))), list(n.values()))
                    inv.event(db, "result_changed", "%s %s: the file behind the same form link changed (version %d to %d). Both files are kept." % (u["state"], u["pu_code"], u["version"], n["version"]), author="system")
                    st["changed"] += 1
            db.execute("INSERT OR REPLACE INTO irev_rechecks VALUES(?,?,?)", (election, u["pu_code"], inv.now()))
            db.commit()                                           # one form at a time: no other service waits on the database while files download
        write_csv(db, d, election)
        db.commit()
        if publish and (st["recorded"] or st["changed"]):
            inv.event(db, "results_updated", "Kept %d fingerprinted copies of forms listed for %s." % (st["recorded"] + st["changed"], election), author="system")
            db.commit()
            inv.publish(db, d, "election", conf.get("publisher", "operator"))
    finally:
        db.close()
    return st


def _latest_version(db, election, pu):
    return db.execute("SELECT MAX(version) FROM irev_forms WHERE election=? AND pu_code=?", (election, pu)).fetchone()[0]


# ------------------------------------------------------------------ checks (same for every unit, no verdicts)
def portal_state(n):
    """The state number INEC writes in a unit code, from the number its results portal writes in a form link. The portal counts the 37 names in alphabetical order with the FCT among them (15th);
    unit codes put the FCT last (37). So 1-14 agree, 15 is 37, and 16-37 are one higher in the link. Seen on Osun (30 in the link, 29 in the code), Zamfara (37, 36) and Ekiti (13, 13)."""
    return n if n < 15 else 37 if n == 15 else n - 1


def checks(rows):
    """rows: latest irev_forms rows as dicts. Returns neutral lists."""
    out = {"same_link": [], "same_file": [], "same_doc": [], "pattern": [], "state_number": []}
    for key, field in (("same_link", "form_url"), ("same_file", "form_sha256"), ("same_doc", "doc_id")):
        g = defaultdict(list)
        for r in rows:
            if r[field]:
                g[r[field]].append(r["pu_code"])
        out[key] = sorted((k, sorted(v)) for k, v in g.items() if len(v) > 1)
    wards = defaultdict(list)
    for r in rows:
        ids = json.loads(r["path_ids"] or "[]")
        if r["pu_id"] is not None and len(ids) >= 5:
            wards[(r["state"], r["lga"], r["ward"])].append((r, r["pu_id"] - ids[4]))
        if len(ids) >= 2 and r["state"] and r["pu_code"].split("/")[0].isdigit() and int(r["pu_code"].split("/")[0]) != portal_state(ids[1]):
            out["state_number"].append((r["pu_code"], ids[1], r["pu_code"].split("/")[0]))
    for k, items in wards.items():
        if len(items) < 5:
            continue
        top, n = Counter(o for _, o in items).most_common(1)[0]
        if n * 3 < len(items) * 2:
            continue
        for r, o in items:
            if o != top:
                out["pattern"].append((r["pu_code"], k[2], o, top, len(items)))
    out["pattern"].sort()
    return out


def read_forms(d):
    db = open_db(d)
    try:
        els = [r[0] for r in db.execute("SELECT DISTINCT election FROM irev_forms ORDER BY election")]
        res = {}
        for el in els:
            rows = [dict(r) for r in _latest(db, el)]
            allv = db.execute("SELECT pu_code, COUNT(*) c FROM irev_forms WHERE election=? GROUP BY pu_code HAVING c>1", (el,)).fetchall()
            files = db.execute("SELECT COUNT(*) FROM irev_files WHERE election=?", (el,)).fetchone()[0]
            res[el] = {"units": rows, "checks": checks(rows), "changed": [x["pu_code"] for x in allv], "files": files}
        return res
    finally:
        db.close()


def main(argv=None):
    ap = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    sub = ap.add_subparsers(dest="cmd", required=True)
    i = sub.add_parser("ingest")
    i.add_argument("dir"); i.add_argument("files", nargs="+"); i.add_argument("--election"); i.add_argument("--no-publish", action="store_true")
    a_ = sub.add_parser("archive")
    a_.add_argument("dir"); a_.add_argument("--election", required=True); a_.add_argument("--limit", type=int, default=200); a_.add_argument("--delay", type=float, default=2.0)
    s = sub.add_parser("scan")
    s.add_argument("dir"); s.add_argument("--election", required=True)
    a = ap.parse_args(argv)
    if a.cmd == "ingest":
        print(json.dumps(ingest(a.dir, a.files, a.election, publish=not a.no_publish), indent=1))
    elif a.cmd == "archive":
        print(json.dumps(archive(a.dir, a.election, a.limit, a.delay)))
    else:
        data = read_forms(a.dir).get(a.election)
        if not data:
            print("No forms recorded for %s." % a.election)
            return 1
        c = data["checks"]
        print("%d units listed, %d with a form link, %d with a kept copy" % (len(data["units"]), sum(1 for u in data["units"] if u["form_url"]), sum(1 for u in data["units"] if u["form_sha256"])))
        print("same link on more than one unit:", c["same_link"] or "none")
        print("same file on more than one unit:", c["same_file"] or "none")
        print("link numbers differ from the ward pattern:", c["pattern"] or "none")
        print("state number in the link differs from the unit's state:", c["state_number"] or "none")
    return 0


if __name__ == "__main__":
    sys.exit(main())
