#!/usr/bin/env python3
"""CivicLens image fingerprints 0.1: finds forms for different units that look almost identical, even when the files differ (re-saved, re-sized, slightly cropped).

    python imgfp.py calibrate DIR [--election NAME] [--sample 400]     how close the closest pairs are; run this on real forms first
    python imgfp.py scan DIR [--election NAME]                         compute fingerprints for kept forms and list near identical pairs

The exact fingerprint (SHA-256) already finds identical files. This adds a visual fingerprint: the page is shrunk to 33 by 32 grey squares and each square is compared with its
neighbour, giving 1,024 bits. Two forms whose visual fingerprints differ in only a few of those bits look nearly the same. Requires Pillow.
Every result form shares the same printed layout, so two different forms can look alike. That is why this check is off until you have run 'calibrate' on real forms and chosen the
threshold, and why every item it logs is Preliminary and says only: open both and look. Switch on with "imagecheck": {"enabled": true, "max_distance_percent": 2} in sources.json.
Not proven on real forms. It cannot say whether two similar images are the same event, a re-upload, or two forms filled in alike.
"""
import argparse
import os
import sys

import investigator as inv
import results as R

BITS = 1024
SCHEMA = "CREATE TABLE IF NOT EXISTS image_fp(sha256 TEXT PRIMARY KEY, dhash TEXT, width INTEGER, height INTEGER);"


def dhash(data):
    import io
    from PIL import Image
    im = Image.open(io.BytesIO(data)).convert("L")
    w, h = im.size
    px = im.resize((33, 32), Image.LANCZOS).load()
    v = 0
    for y in range(32):
        for x in range(32):
            v = (v << 1) | (1 if px[x, y] > px[x + 1, y] else 0)
    return v, w, h


def hamming(a, b):
    return bin(a ^ b).count("1")


def _kept(db, election=None):
    q = ("SELECT f.* FROM irev_forms f WHERE f.form_sha256 IS NOT NULL AND f.version=(SELECT MAX(version) FROM irev_forms WHERE election=f.election AND pu_code=f.pu_code)" +
         (" AND f.election=?" if election else ""))
    return db.execute(q, (election,) if election else ()).fetchall()


def compute(d, db, election=None, limit=None):
    import reader
    db.executescript(SCHEMA)
    n = 0
    for f in _kept(db, election):
        if db.execute("SELECT 1 FROM image_fp WHERE sha256=?", (f["form_sha256"],)).fetchone():
            continue
        p, ext = reader.object_path(d, f["form_sha256"], f["form_url"] or "")
        if ext not in (".jpg", ".jpeg", ".png", ".webp") or not os.path.exists(p):
            continue
        try:
            with open(p, "rb") as fh:
                v, w, h = dhash(fh.read())
        except Exception:
            continue
        db.execute("INSERT OR REPLACE INTO image_fp VALUES(?,?,?,?)", (f["form_sha256"], "%0256x" % v, w, h))
        n += 1
        if limit and n >= limit:
            break
    return n


def pairs(db, election, max_bits):
    """Near identical pairs by banding: two hashes within k bits must share at least one of k+1 equal bands, so only those are compared."""
    rows = []
    for f in _kept(db, election):
        fp = db.execute("SELECT dhash FROM image_fp WHERE sha256=?", (f["form_sha256"],)).fetchone()
        if fp:
            rows.append((f["pu_code"], f["form_sha256"], int(fp["dhash"], 16)))
    bands = max_bits + 1
    size = -(-BITS // bands)
    buckets = {}
    for idx, (_, _, h) in enumerate(rows):
        for b in range(bands):
            buckets.setdefault((b, (h >> (b * size)) & ((1 << size) - 1)), []).append(idx)
    seen, out = set(), []
    for members in buckets.values():
        if len(members) < 2 or len(members) > 400:
            continue
        for i in range(len(members)):
            for j in range(i + 1, len(members)):
                a, b = members[i], members[j]
                if (a, b) in seen or rows[a][1] == rows[b][1] or rows[a][0] == rows[b][0]:
                    continue
                seen.add((a, b))
                dist = hamming(rows[a][2], rows[b][2])
                if dist <= max_bits:
                    out.append((rows[a], rows[b], dist))
    return sorted(out, key=lambda x: (x[0][0], x[1][0]))


def items(d, db):
    import disc
    conf = (inv.load_config(d).get("imagecheck") or {})
    if not conf.get("enabled"):
        return []
    max_bits = int(BITS * float(conf.get("max_distance_percent", 2)) / 100)
    out = []
    compute(d, db, None, int(conf.get("max_new_per_run", 2000)))
    for el in [r[0] for r in db.execute("SELECT DISTINCT election FROM irev_forms").fetchall()]:
        for a, b, dist in pairs(db, el, max_bits):
            out.append(disc.item(el, "near_duplicate_image", "%s|%s" % tuple(sorted((a[0], b[0]))), {"units": sorted((a[0], b[0])), "differing_bits": dist, "of_bits": BITS,
                                                                                                   "note": "visual similarity only; the printed layout is shared by all forms"}, "Preliminary", [a[1], b[1]]))
    return out


def calibrate(d, election=None, sample=400):
    import reader
    db = reader.open_db(d)
    try:
        db.executescript(SCHEMA)
        compute(d, db, election, sample)
        rows = [(f["pu_code"], int(r["dhash"], 16)) for f in _kept(db, election) for r in [db.execute("SELECT dhash FROM image_fp WHERE sha256=?", (f["form_sha256"],)).fetchone()] if r][:sample]
        best = []
        for i, (c, h) in enumerate(rows):
            m = min((hamming(h, h2) for j, (c2, h2) in enumerate(rows) if j != i and c2 != c), default=None)
            if m is not None:
                best.append(m)
        best.sort()
        return {"forms": len(rows), "nearest_other_form_differs_in_bits": {"min": best[0] if best else None, "median": best[len(best) // 2] if best else None, "max": best[-1] if best else None},
                "pairs_at_or_under_percent": {str(p): sum(1 for x in best if x <= BITS * p / 100) for p in (1, 2, 3, 5)}}
    finally:
        db.close()


def main(argv=None):
    ap = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    sub = ap.add_subparsers(dest="cmd", required=True)
    c = sub.add_parser("calibrate"); c.add_argument("dir"); c.add_argument("--election"); c.add_argument("--sample", type=int, default=400)
    s = sub.add_parser("scan"); s.add_argument("dir"); s.add_argument("--election")
    a = ap.parse_args(argv)
    if a.cmd == "calibrate":
        import json
        print(json.dumps(calibrate(a.dir, a.election, a.sample), indent=1))
    else:
        import reader
        db = reader.open_db(a.dir)
        try:
            db.executescript(SCHEMA)
            print("fingerprints computed:", compute(a.dir, db, a.election))
            pct = float((inv.load_config(a.dir).get("imagecheck") or {}).get("max_distance_percent", 2))
            for el in [r[0] for r in db.execute("SELECT DISTINCT election FROM irev_forms").fetchall()]:
                for x, y, dist in pairs(db, el, int(BITS * pct / 100)):
                    print("%s: %s and %s differ in %d of %d bits" % (el, x[0], y[0], dist, BITS))
            db.commit()
        finally:
            db.close()
    return 0


if __name__ == "__main__":
    sys.exit(main())
