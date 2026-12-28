"""Public posts and partner sheets, taken in with their source on the label and nothing assumed.

Public social posts (no login, nothing from private accounts): a person or a collector hands in the saved post (its text, and its photo if any). Each is stored with where it came from, the
place and date it claims, and a fingerprint. A photo that has appeared before (same bytes, or a near copy by perceptual hash) is counted as ONE photo however many times it is posted, and if an
earlier copy claimed a different place or date, the item is flagged "recycled?" for a person to look at. A flag is a question, not a finding.

Partner sheets (a party, an observer group, another platform): a table of ward results handed over. Each row is filed as a reported total (reported_totals.py) labelled by kind, with the row's
own text as the word-for-word quote. A party's name is kept in the private record and is never attached to anything published: the public label is only "party-supplied sheet".
Two partners handing over the same row do not count as two independent origins unless they differ in origin; one photo seen many times is one photo.
"""
import csv
import hashlib
import io
import json
import os
import re
import sys

import agents as A
import human_queue as HQ
import imgfp
import investigate as IV
import reported_totals as RT
from evidence_workflow import require

SCHEMA = """
CREATE TABLE IF NOT EXISTS in_items(id INTEGER PRIMARY KEY AUTOINCREMENT, election TEXT, channel TEXT, label TEXT, url TEXT, claimed_state TEXT, claimed_lga TEXT, claimed_ward TEXT, claimed_pu TEXT,
  claimed_date TEXT, text_sha256 TEXT, image_sha256 TEXT, dhash TEXT, flag TEXT, copy_of INTEGER, added_at TEXT, added_by TEXT);
"""
NEAR = 6   # bits out of 1024 that may differ for 'the same photo again' (a re-save or a crop of edge pixels)


def open_db(d):
    db = RT.open_db(d)
    db.executescript(SCHEMA)
    for t in ("in_items",):
        db.executescript("CREATE TRIGGER IF NOT EXISTS %s_no_update BEFORE UPDATE ON %s BEGIN SELECT RAISE(ABORT,'%s is write-once'); END;"
                         "CREATE TRIGGER IF NOT EXISTS %s_no_delete BEFORE DELETE ON %s BEGIN SELECT RAISE(ABORT,'%s is write-once'); END;" % (t, t, t, t, t, t))
    return db


def _store(d, data, ext):
    sha = hashlib.sha256(data).hexdigest()
    od = os.path.join(d, "archive", "objects"); os.makedirs(od, exist_ok=True)
    p = os.path.join(od, sha + ext)
    if not os.path.exists(p):
        open(p, "wb").write(data)
    return sha


def add_post(db, d, spec, by="intake"):
    """spec: election, label (e.g. the account or site), url, text, image_path (optional), state, lga, ward, pu_code, date (all as CLAIMED by the post)."""
    require(spec.get("election") and spec.get("url"), "an election and the post's public address are needed")
    require(not re.search(r"(?i)password|login|sign.?in", spec["url"]) and spec["url"].startswith(("http://", "https://")), "only a public web address is taken, never a login")
    text_sha = _store(d, (spec.get("text") or "").encode("utf-8"), ".txt") if spec.get("text") else ""
    img_sha, dh, flag, copy_of = "", "", "", None
    if spec.get("image_path"):
        data = open(spec["image_path"], "rb").read()
        img_sha = _store(d, data, os.path.splitext(spec["image_path"])[1].lower() or ".jpg")
        try:
            v, w, h = imgfp.dhash(data)
            dh = "%x" % v
        except Exception:
            dh = ""
        prior = db.execute("SELECT id, image_sha256, dhash, claimed_state, claimed_lga, claimed_ward, claimed_pu, claimed_date, COALESCE(copy_of, id) FROM in_items WHERE image_sha256!=''").fetchall()
        for r in prior:
            same = r[1] == img_sha or (dh and r[2] and imgfp.hamming(int(dh, 16), int(r[2], 16)) <= NEAR)
            if same:
                copy_of = r[8]
                diff = []
                for k, a, b in (("place", (spec.get("state"), spec.get("lga"), spec.get("ward"), spec.get("pu_code")), (r[3], r[4], r[5], r[6])), ("date", (spec.get("date"),), (r[7],))):
                    if any(a) and any(b) and tuple(x or "" for x in a) != tuple(x or "" for x in b):
                        diff.append(k)
                if diff:
                    flag = "recycled? the same photo was posted earlier with a different %s" % " and ".join(diff)
                break
    db.execute("INSERT INTO in_items(election,channel,label,url,claimed_state,claimed_lga,claimed_ward,claimed_pu,claimed_date,text_sha256,image_sha256,dhash,flag,copy_of,added_at,added_by) "
               "VALUES(?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?)", (spec["election"], "social_post", spec.get("label") or "", spec["url"], spec.get("state") or "", spec.get("lga") or "", spec.get("ward") or "",
                                                           spec.get("pu_code") or "", spec.get("date") or "", text_sha, img_sha, dh, flag, copy_of, IV.now(), by))
    db.commit()
    return {"flag": flag, "copy_of": copy_of}


def add_partner_sheet(db, d, election, label, kind, csv_text, by="intake"):
    """Columns: state, lga, ward, valid, and one column per party (APC, LP, PDP...). Rows that cannot be filed are never guessed: they go to a person (human_queue.py)."""
    require(kind in ("party", "observer", "social"), "a partner sheet is a party, an observer or a social-platform sheet")
    _store(d, csv_text.encode("utf-8"), ".csv")                                  # the sheet exactly as handed over
    rows = list(csv.reader(io.StringIO(csv_text)))
    require(rows, "the sheet is empty")
    head = [h.strip().lower() for h in rows[0]]
    def sentence(line):                                                             # a plain-words rendering of one row, so each figure stands alone in its quote
        r = dict(zip(head, [c.strip() for c in line]))
        fig = "; ".join("%s %s" % ("valid" if k.replace("_", " ") in ("valid", "total valid") else k.upper(), v) for k, v in r.items() if k not in ("state", "lga", "ward") and v)
        return "%s, %s, %s: %s" % (r.get("ward", ""), r.get("lga", ""), r.get("state", ""), fig)
    text = "\n".join(sentence(l) for l in rows[1:] if any(c.strip() for c in l)) + "\n"
    sha = _store(d, text.encode("utf-8"), ".txt")
    public_url = "partner://%s-sheet/%s" % (kind, sha[:10])        # a party's name is never attached to a published line
    n = {"rows": 0, "filed": 0, "refused": [], "duplicate_of_earlier_row": 0}
    for line in rows[1:]:
        if not any(c.strip() for c in line):
            continue
        n["rows"] += 1
        r = dict(zip(head, [c.strip() for c in line]))
        quote = sentence(line)
        try:
            totals = {}
            for k, v in r.items():
                if k in ("state", "lga", "ward") or not v:
                    continue
                require(re.fullmatch(r"\d+", v), "%s is not a whole number" % k)
                totals["valid" if k in ("valid", "total valid", "total_valid") else "votes for " + k.upper()] = int(v)
            require(totals and r.get("ward"), "a ward and figures are needed")
            RT.add_report(db, d, {"election": election, "level": "ward", "state": r.get("state", ""), "lga": r.get("lga", ""), "ward": r["ward"], "totals": totals,
                                  "source_kind": kind, "url": public_url, "source_sha256": sha, "quote": quote}, by)
            n["filed"] += 1
        except Exception as e:
            n["refused"].append({"row": quote[:80], "why": str(e)[:100]})
            HQ.send(db, "partner_row", quote, str(e), election=election, place=", ".join(x for x in (r.get("ward"), r.get("lga"), r.get("state")) if x), sha256=sha)
    db.execute("INSERT INTO in_items(election,channel,label,url,text_sha256,added_at,added_by) VALUES(?,?,?,?,?,?,?)", (election, "partner_sheet:" + kind, label, public_url, sha, IV.now(), by))
    db.commit()
    return n


def export(db, d):
    """Public counts only: the channel, the public label (never a party's name) and how many flags there are."""
    rows = db.execute("SELECT channel, COUNT(*), SUM(flag!=''), COUNT(DISTINCT COALESCE(copy_of,id)) FROM in_items GROUP BY channel").fetchall()
    A.write_public_root(d, "intake_summary.json", {"generated": IV.now(), "channels": [{"channel": r[0].split(":")[0] if r[0].startswith("partner") else r[0], "items": r[1], "flagged_for_a_person_to_look_at": r[2] or 0,
                                                                                    "distinct_after_removing_copies": r[3]} for r in rows],
                                                  "note": "A flag is a question for a person, not a finding. Copies of one photo count once."})
    return len(rows)


if __name__ == "__main__":
    print(export(open_db(sys.argv[1]), sys.argv[1]))
