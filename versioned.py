"""Shared engine for sourced, versioned records (declarations, legal text, key dates, incident counts).

Every row is kept as a version. A changed row from the same source is a new version and the old one stays. A saved document is stored write-once in the private archive
and only its fingerprint is public. Each module supplies a Spec and a parse function; this file does the loading, the history, the events and the public CSV.
"""
import csv
import hashlib
import io
import os
import re
import urllib.parse
from collections import namedtuple

import investigator as inv
import privacy
import results as R

Spec = namedtuple("Spec", "name table keys vals ints schema csv_name note new_kind changed_kind loaded_kind label describe")
DOC_EXT = {".pdf", ".png", ".jpg", ".jpeg", ".webp", ".html", ".htm", ".txt", ".csv", ".json"}
MAX_DOC = 50 * 1024 * 1024


def txt(s, n):
    return privacy.redact(re.sub(r"\s+", " ", (s or "").strip()))[:n]


def link(u):
    u = (u or "").strip()
    p = urllib.parse.urlparse(u)
    return u[:300] if p.scheme in ("http", "https") and p.netloc and not re.search(r"\s", u) else ""


def schema_for(table, keys, vals, ints=()):
    cols = ["%s %s" % (c, "INTEGER" if c in ints else "TEXT") for c in list(keys) + ["version"] + list(vals) + ["seen_at", "doc_sha256"]]
    cols[len(keys)] = "version INTEGER"
    return "CREATE TABLE IF NOT EXISTS %s(%s, PRIMARY KEY(%s));" % (table, ", ".join(cols), ", ".join(list(keys) + ["version"]))


def open_db(d, spec):
    db = R.open_results_db(d)
    db.executescript(spec.schema)
    return db


def latest(db, spec, where="", args=()):
    q = ("SELECT * FROM %s t WHERE version=(SELECT MAX(version) FROM %s WHERE %s)" % (spec.table, spec.table, " AND ".join("%s=t.%s" % (k, k) for k in spec.keys)))
    return [dict(r) for r in db.execute(q + (" AND " + where if where else "") + " ORDER BY " + ", ".join(spec.keys), args).fetchall()]


def history(db, spec, key):
    return [dict(r) for r in db.execute("SELECT * FROM %s WHERE %s ORDER BY version" % (spec.table, " AND ".join("%s=?" % k for k in spec.keys)), tuple(key)).fetchall()]


def read(d, spec, where="", args=()):
    if not os.path.exists(os.path.join(d, "ledger.sqlite")):
        return []
    db = open_db(d, spec)
    try:
        rows = latest(db, spec, where, args)
        for r in rows:
            r["earlier"] = [x for x in history(db, spec, [r[k] for k in spec.keys]) if x["version"] < r["version"]]
        return rows
    finally:
        db.close()


def load(d, path, spec, parse, election=None, base=None, publish=True):
    base = base or os.path.dirname(os.path.abspath(path))
    with open(path, "r", encoding="utf-8-sig", newline="") as fh:
        rows = list(csv.DictReader(fh))
    db = open_db(d, spec)
    st = {"rows": len(rows), "new": 0, "changed": 0, "unchanged": 0, "documents_kept": 0, "rejected": []}
    try:
        for i, raw in enumerate(rows, 2):
            try:
                r = parse(raw, election)
            except ValueError as e:
                st["rejected"].append("line %d: %s" % (i, e))
                continue
            sha = None
            if r.get("document"):
                p = r["document"] if os.path.isabs(r["document"]) else os.path.join(base, r["document"])
                ext = os.path.splitext(p)[1].lower()
                if ext not in DOC_EXT or not os.path.isfile(p) or os.path.getsize(p) > MAX_DOC:
                    st["rejected"].append("line %d: document missing, too large or of a type not kept" % i)
                    continue
                with open(p, "rb") as fh:
                    sha, _ = inv.store_object(d, fh.read(), ext)
                st["documents_kept"] += 1
            key = [r[k] for k in spec.keys]
            cur = db.execute("SELECT * FROM %s WHERE %s ORDER BY version DESC LIMIT 1" % (spec.table, " AND ".join("%s=?" % k for k in spec.keys)), key).fetchone()
            if cur and all(cur[v] == r[v] for v in spec.vals) and (cur["doc_sha256"] or "") == (sha or cur["doc_sha256"] or ""):
                st["unchanged"] += 1
                continue
            v = cur["version"] + 1 if cur else 1
            cols = list(spec.keys) + ["version"] + list(spec.vals) + ["seen_at", "doc_sha256"]
            db.execute("INSERT INTO %s(%s) VALUES(%s)" % (spec.table, ",".join(cols), ",".join("?" * len(cols))),
                       key + [v] + [r[x] for x in spec.vals] + [inv.now(), sha or (cur["doc_sha256"] if cur else None)])
            if cur:
                st["changed"] += 1
                inv.event(db, spec.changed_kind, spec.describe(r, dict(cur)), author="system")
            else:
                st["new"] += 1
        if st["new"] or st["changed"]:
            inv.event(db, spec.loaded_kind, "%s loaded: %d new, %d changed. %s" % (spec.label, st["new"], st["changed"], spec.note), author="system")
        write_csv(db, d, spec)
        db.commit()
        if publish and (st["new"] or st["changed"]):
            inv.publish(db, d, "election", inv.load_config(d).get("publisher", "operator"))
    finally:
        db.close()
    return st


def write_csv(db, d, spec):
    cols = list(spec.keys) + ["version"] + list(spec.vals) + ["first_seen", "document_sha256"]
    rows = db.execute("SELECT * FROM %s ORDER BY %s, version" % (spec.table, ", ".join(spec.keys))).fetchall()
    buf = io.StringIO()
    w = csv.writer(buf, lineterminator="\n")
    w.writerow(cols)
    for r in rows:
        w.writerow([R.csv_cell(x) for x in [r[k] for k in spec.keys] + [r["version"]] + [r[v] for v in spec.vals] + [r["seen_at"], r["doc_sha256"] or ""]])
    data = buf.getvalue().encode("utf-8")
    os.makedirs(os.path.join(d, "public", "results"), exist_ok=True)
    with open(os.path.join(d, "public", "results", spec.csv_name), "wb") as fh:
        fh.write(data)
    db.execute("INSERT OR REPLACE INTO datasets(name,path,sha256,rows,updated,note) VALUES(?,?,?,?,?,?)",
               (spec.name, "results/" + spec.csv_name, hashlib.sha256(data).hexdigest(), len(rows), inv.now(), spec.note))
