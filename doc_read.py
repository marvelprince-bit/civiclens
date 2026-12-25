#!/usr/bin/env python3
"""Read official PDFs and observer reports, and use a figure only when two independent readings of the page agree on it.

    py doc_read.py ingest PDF_FOLDER DATA_DIR [--kind official|observer] [--limit N] [--workers 2] [--max-pages N]
    py doc_read.py show DATA_DIR
    py doc_read.py verify DATA_DIR PDF_FOLDER      re-hash the source files and the stored readings

Official result sheets and lists (kind official). Two readings of every page, made independently:
  reader "layer"  the text the PDF itself carries (pdftotext). For a scan this is usually an older OCR pass, so it is a different engine and a different date.
  reader "ocr"    a fresh read of the page picture (pdftoppm at 200 dpi, then tesseract). If the page has no text layer, "layer" is a second OCR of the same picture with
                  different preparation (grey, upscaled, thresholded) and the page is marked weakly_independent.
Every printed number is compared. A number both readings give the same number of times is "agreed". A number only one reading gives is "disputed" and is NOT used.
Nothing is guessed or repaired: a number is either read the same way twice or held. Agreement of two machines is not the same as being right (both can misread a
smudged digit the same way), so agreed numbers are "machine-agreed", and a figure still has to pass the add-up checks in election_data.py before it is used.

Observer reports (kind observer). Long text documents, read from their text layer only. The index records, for each report, page and printed sentence that mentions a count of
voters, polling units, turnout, result transmission or technology failure. The sentences stay private (third-party reports); only counts per topic are exported to
public/observer_index.json. They are leads for a person to read, never findings.

Storage: <DATA_DIR>/documents.db, every table write-once. Third-party files are never copied and never published; only the SHA-256 of each source file is kept.
"""
import argparse
import concurrent.futures as cf
import hashlib
import json
import os
import re
import shutil
import sqlite3
import subprocess
import sys
import tempfile
import time

SCHEMA = """
CREATE TABLE IF NOT EXISTS dr_docs(sha256 TEXT PRIMARY KEY, name TEXT, kind TEXT, pages INTEGER, bytes INTEGER, at TEXT, note TEXT);
CREATE TABLE IF NOT EXISTS dr_pages(sha256 TEXT, page INTEGER, reader TEXT, chars INTEGER, text_sha256 TEXT, text TEXT, weakly_independent INTEGER, PRIMARY KEY(sha256, page, reader));
CREATE TABLE IF NOT EXISTS dr_numbers(id INTEGER PRIMARY KEY AUTOINCREMENT, sha256 TEXT, page INTEGER, value INTEGER, status TEXT, layer_count INTEGER, ocr_count INTEGER, context TEXT);
CREATE TABLE IF NOT EXISTS dr_statements(id INTEGER PRIMARY KEY AUTOINCREMENT, sha256 TEXT, page INTEGER, topic TEXT, sentence TEXT);
"""
WRITE_ONCE = ("dr_docs", "dr_pages", "dr_numbers", "dr_statements")
NUM = re.compile(r"(?<![\d,.])\d{1,3}(?:,\d{3})+(?![\d])|(?<![\d,.])\d+(?!\d|,\d)")
TOPICS = {
    "registered_voters": r"registered voters|voters? register|permanent voter",
    "turnout": r"turn-?out|voter participation",
    "polling_units": r"polling units?|polling stations?",
    "result_transmission": r"transmi\w+|collation|upload\w* (?:of )?results|irev|result sheets?|ec8a",
    "technology": r"bvas|biometric|accreditation|technical (?:failure|problem|glitch)|network",
    "invalid_votes": r"rejected|invalid|spoiled|cancell?ed",
}


def now():
    return time.strftime("%Y-%m-%dT%H:%M:%SZ", time.gmtime())


def sha_bytes(b):
    return hashlib.sha256(b).hexdigest()


def sha_file(p):
    h = hashlib.sha256()
    with open(p, "rb") as fh:
        for blk in iter(lambda: fh.read(1 << 20), b""):
            h.update(blk)
    return h.hexdigest()


def open_db(d):
    os.makedirs(d, exist_ok=True)
    db = sqlite3.connect(os.path.join(d, "documents.db"))
    db.row_factory = sqlite3.Row
    db.executescript(SCHEMA)
    for t in WRITE_ONCE:
        db.executescript("CREATE TRIGGER IF NOT EXISTS %s_no_update BEFORE UPDATE ON %s BEGIN SELECT RAISE(ABORT,'%s is write-once'); END;"
                         "CREATE TRIGGER IF NOT EXISTS %s_no_delete BEFORE DELETE ON %s BEGIN SELECT RAISE(ABORT,'%s is write-once'); END;" % (t, t, t, t, t, t))
    return db


def run(cmd, timeout=180, **kw):
    return subprocess.run(cmd, capture_output=True, timeout=timeout, **kw)


def page_count(pdf):
    out = run(["pdfinfo", pdf]).stdout.decode("utf-8", "replace")
    m = re.search(r"^Pages:\s+(\d+)", out, re.M)
    return int(m.group(1)) if m else 0


def layer_text(pdf, page):
    return run(["pdftotext", "-layout", "-f", str(page), "-l", str(page), pdf, "-"]).stdout.decode("utf-8", "replace")


def ocr_text(pdf, page, tmp, variant="plain"):
    """variant plain: the page picture as it is. variant prepared: grey, upscaled and thresholded first (a different preparation, used when there is no text layer)."""
    base = os.path.join(tmp, "p%d" % page)
    run(["pdftoppm", "-r", "200", "-f", str(page), "-l", str(page), "-png", "-singlefile", pdf, base])
    img = base + ".png"
    if not os.path.exists(img):
        return ""
    if variant == "prepared":
        import cv2
        im = cv2.imread(img, cv2.IMREAD_GRAYSCALE)
        im = cv2.resize(im, None, fx=1.5, fy=1.5, interpolation=cv2.INTER_CUBIC)
        im = cv2.threshold(im, 0, 255, cv2.THRESH_BINARY + cv2.THRESH_OTSU)[1]
        img = base + "_prep.png"
        cv2.imwrite(img, im)
    psm = "4" if variant == "plain" else "6"
    return run(["tesseract", img, "-", "--psm", psm, "-c", "preserve_interword_spaces=1"], timeout=240).stdout.decode("utf-8", "replace")


CHAIN = re.compile(r"(?<![\d,.])\d{1,3}(?:[ \t]*,[ \t]*\d{3})+(?!\d)")       # 1,234,567 or any such chain written with stray spaces
CURRENCY_BEFORE = re.compile(r"(?:N|NGN|\u20a6|\$|USD)[ \t]*$", re.I)
SPACE_THOUSAND = re.compile(r"(?<![\d,.])\d{1,3}[ \t]+0{3}(?!\d)")                      # "582 000": a space-grouped number, not safely readable
FRAGMENT = re.compile(r"^0\d+$")                                                  # a bare "000" or "050" is a piece of a number, never a count of its own


def mend(line):
    """A chain of thousands groups is kept when it has no stray spaces. With stray spaces ("N582, 000") it is joined only when that is safe: every spaced group is "000" or the number follows
    a currency mark. Otherwise ("12, 345" may be two numbers or one) the whole chain is blanked: no figure is better than a guessed one."""
    def fix(m):
        t = m.group(0)
        if not re.search(r"\s", t):
            return t
        groups = re.split(r"[ \t]*,[ \t]*", t)
        safe = all(g == "000" for g in groups[1:]) or bool(CURRENCY_BEFORE.search(line[:m.start()]))
        return ",".join(groups) if safe else " " * len(t)
    line = CHAIN.sub(fix, line)
    return SPACE_THOUSAND.sub(lambda m: " " * len(m.group(0)), line)


def numbers(text):
    out = []
    for line in text.splitlines():
        line = mend(line)
        for m in NUM.finditer(line):
            tok = m.group(0)
            if len(tok.replace(",", "")) > 12:
                continue
            if FRAGMENT.match(tok):
                continue
            out.append((int(tok.replace(",", "")), line.strip()[:200]))
    return out


def compare(layer, ocr):
    """Per number: how many times each reading printed it. Agreed = the smaller count; the rest of the larger count is disputed."""
    a, b = {}, {}
    ctx = {}
    for v, line in numbers(layer):
        a[v] = a.get(v, 0) + 1
        ctx.setdefault(v, line)
    for v, line in numbers(ocr):
        b[v] = b.get(v, 0) + 1
        ctx.setdefault(v, line)
    rows = []
    for v in sorted(set(a) | set(b)):
        ca, cb = a.get(v, 0), b.get(v, 0)
        agreed = min(ca, cb)
        rows.append((v, "agreed" if agreed == max(ca, cb) else "disputed", ca, cb, ctx[v]))
    return rows


def read_official(pdf, max_pages):
    n = min(page_count(pdf), max_pages or 10 ** 6)
    pages = []
    tmp = tempfile.mkdtemp(prefix="dr_")
    try:
        for p in range(1, n + 1):
            lt = layer_text(pdf, p)
            weak = len(lt.strip()) < 40
            if weak:
                lt = ocr_text(pdf, p, tmp, "prepared")
            ot = ocr_text(pdf, p, tmp, "plain")
            pages.append({"page": p, "layer": lt, "ocr": ot, "weak": weak})
    finally:
        shutil.rmtree(tmp, ignore_errors=True)
    return pages


def read_observer(pdf, max_pages):
    n = min(page_count(pdf), max_pages or 10 ** 6)
    out = run(["pdftotext", "-layout", "-f", "1", "-l", str(n), pdf, "-"], timeout=600).stdout.decode("utf-8", "replace")
    return [{"page": i + 1, "layer": t} for i, t in enumerate(out.split("\f")[:n]) if t.strip()]


def sentences(text):
    flat = re.sub(r"\s+", " ", text)
    return [s.strip() for s in re.split(r"(?<=[.;:])\s+(?=[A-Z0-9])", flat) if 25 <= len(s) <= 400]


def store_official(db, sha, name, pdf, pages):
    db.execute("INSERT OR IGNORE INTO dr_docs VALUES(?,?,?,?,?,?,?)", (sha, name, "official", len(pages), os.path.getsize(pdf), now(), ""))
    tot = {"agreed": 0, "disputed": 0}
    for pg in pages:
        for reader in ("layer", "ocr"):
            t = pg[reader]
            db.execute("INSERT OR IGNORE INTO dr_pages VALUES(?,?,?,?,?,?,?)", (sha, pg["page"], reader, len(t), sha_bytes(t.encode("utf-8")), t, 1 if pg["weak"] else 0))
        for v, status, ca, cb, ctx in compare(pg["layer"], pg["ocr"]):
            db.execute("INSERT INTO dr_numbers(sha256,page,value,status,layer_count,ocr_count,context) VALUES(?,?,?,?,?,?,?)", (sha, pg["page"], v, status, ca, cb, ctx))
            tot[status] += 1
    return tot


def store_observer(db, sha, name, pdf, pages):
    db.execute("INSERT OR IGNORE INTO dr_docs VALUES(?,?,?,?,?,?,?)", (sha, name, "observer", len(pages), os.path.getsize(pdf), now(), ""))
    k = 0
    for pg in pages:
        db.execute("INSERT OR IGNORE INTO dr_pages VALUES(?,?,?,?,?,?,?)", (sha, pg["page"], "layer", len(pg["layer"]), sha_bytes(pg["layer"].encode("utf-8")), "", 0))
        for s in sentences(pg["layer"]):
            if not NUM.search(s):
                continue
            for topic, rx in TOPICS.items():
                if re.search(rx, s, re.I):
                    db.execute("INSERT INTO dr_statements(sha256,page,topic,sentence) VALUES(?,?,?,?)", (sha, pg["page"], topic, s))
                    k += 1
    return k


def ingest(folder, d, kind="official", limit=None, workers=2, max_pages=None):
    files = sorted(os.path.join(r, f) for r, _, fs in os.walk(folder) for f in fs if f.lower().endswith(".pdf"))
    db = open_db(d)
    done = {r[0] for r in db.execute("SELECT sha256 FROM dr_docs")}
    todo = []
    for f in files:
        h = sha_file(f)
        if h not in done:
            todo.append((f, h))
    if limit:
        todo = todo[:int(limit)]
    summary = {"files_found": len(files), "already_done": len(files) - len(todo) if not limit else len(done), "processed": 0, "pages": 0, "agreed_numbers": 0, "disputed_numbers": 0,
               "observer_statements": 0, "failed": []}
    reader = read_official if kind == "official" else read_observer
    with cf.ThreadPoolExecutor(max_workers=max(1, int(workers))) as ex:
        futs = {ex.submit(reader, f, max_pages): (f, h) for f, h in todo}
        for fu in cf.as_completed(futs):
            f, h = futs[fu]
            try:
                pages = fu.result()
            except Exception as e:
                summary["failed"].append({"file": os.path.basename(f), "error": type(e).__name__ + ": " + str(e)[:100]})
                continue
            if kind == "official":
                t = store_official(db, h, os.path.basename(f), f, pages)
                summary["agreed_numbers"] += t["agreed"]; summary["disputed_numbers"] += t["disputed"]
            else:
                summary["observer_statements"] += store_observer(db, h, os.path.basename(f), f, pages)
            db.commit()
            summary["processed"] += 1
            summary["pages"] += len(pages)
    export(db, d)
    db.close()
    return summary


def recompute(src, dst):
    """Rebuilds the number table from the stored readings with the current parser, into a new documents.db. Nothing is read from the PDFs again and the old database is left as it was.
    Returns how many agreed values were added, dropped or changed against the old table (the evidence for why the parser changed)."""
    old = open_db(src)
    new = open_db(dst)
    for t in ("dr_docs", "dr_pages", "dr_statements"):
        cols = [r[1] for r in old.execute("PRAGMA table_info(%s)" % t)]
        new.executemany("INSERT OR IGNORE INTO %s(%s) VALUES(%s)" % (t, ",".join(cols), ",".join("?" * len(cols))),
                        (tuple(r[c] for c in cols) for r in old.execute("SELECT * FROM %s" % t)))
    pages = {}
    for r in old.execute("SELECT sha256, page, reader, text FROM dr_pages WHERE reader IN ('layer','ocr')"):
        pages.setdefault((r["sha256"], r["page"]), {})[r["reader"]] = r["text"]
    official = {r[0] for r in old.execute("SELECT sha256 FROM dr_docs WHERE kind='official'")}
    for (sha, page), t in sorted(pages.items()):
        if sha not in official or "layer" not in t or "ocr" not in t:
            continue
        for v, status, ca, cb, ctx in compare(t["layer"], t["ocr"]):
            new.execute("INSERT INTO dr_numbers(sha256,page,value,status,layer_count,ocr_count,context) VALUES(?,?,?,?,?,?,?)", (sha, page, v, status, ca, cb, ctx))
    new.commit()
    q = "SELECT sha256, page, value, status FROM dr_numbers"
    a = {(r[0], r[1], r[2]): r[3] for r in old.execute(q)}
    b = {(r[0], r[1], r[2]): r[3] for r in new.execute(q)}
    out = {"agreed_before": sum(1 for x in a.values() if x == "agreed"), "agreed_after": sum(1 for x in b.values() if x == "agreed"),
           "disputed_before": sum(1 for x in a.values() if x == "disputed"), "disputed_after": sum(1 for x in b.values() if x == "disputed"),
           "agreed_zero_before": sum(1 for k, x in a.items() if x == "agreed" and k[2] == 0), "agreed_zero_after": sum(1 for k, x in b.items() if x == "agreed" and k[2] == 0),
           "agreed_values_dropped": sum(1 for k, x in a.items() if x == "agreed" and b.get(k) != "agreed"),
           "agreed_values_new": sum(1 for k, x in b.items() if x == "agreed" and a.get(k) != "agreed")}
    old.close()
    new.close()
    return out


def export(db, d):
    """Counts only. No third-party text leaves the private data directory."""
    docs = [dict(r) for r in db.execute("SELECT sha256, name, kind, pages FROM dr_docs ORDER BY name")]
    off = db.execute("SELECT COUNT(*) FROM dr_docs WHERE kind='official'").fetchone()[0]
    nums = {r[0]: r[1] for r in db.execute("SELECT status, COUNT(*) FROM dr_numbers GROUP BY status")}
    weak = db.execute("SELECT COUNT(DISTINCT sha256||'|'||page) FROM dr_pages WHERE weakly_independent=1").fetchone()[0]
    obs = {}
    for r in db.execute("SELECT d.name, s.topic, COUNT(*) FROM dr_statements s JOIN dr_docs d ON d.sha256=s.sha256 GROUP BY d.name, s.topic"):
        obs.setdefault(r[0], {})[r[1]] = r[2]
    out = {"generated": now(), "official_documents_read": off, "observer_reports_read": sum(1 for x in docs if x["kind"] == "observer"),
           "numbers_machine_agreed": nums.get("agreed", 0), "numbers_held_because_the_two_readings_differ": nums.get("disputed", 0), "pages_with_only_weakly_independent_readings": weak,
           "observer_statements_by_report_and_topic": obs,
           "note": "Machine agreement is not accuracy. Agreed numbers still have to pass the add-up checks; held numbers are not used. Observer sentences are leads for a person to read, not findings, and are not published."}
    os.makedirs(os.path.join(d, "public"), exist_ok=True)
    with open(os.path.join(d, "public", "documents_summary.json"), "w", encoding="utf-8") as fh:
        json.dump(out, fh, indent=1, sort_keys=True)
    return out


def verify(d, folder):
    """Re-hash every source file and every stored reading. Returns a list of problems (empty = intact)."""
    db = open_db(d)
    bad = []
    by_sha = {}
    for r, _, fs in os.walk(folder):
        for f in fs:
            if f.lower().endswith(".pdf"):
                p = os.path.join(r, f)
                by_sha[sha_file(p)] = p
    for r in db.execute("SELECT sha256, name FROM dr_docs"):
        if r["sha256"] not in by_sha:
            bad.append("source file for %s is missing or changed" % r["name"])
    for r in db.execute("SELECT sha256, page, reader, text, text_sha256 FROM dr_pages WHERE text != ''"):
        if sha_bytes(r["text"].encode("utf-8")) != r["text_sha256"]:
            bad.append("stored reading changed: %s page %d %s" % (r["sha256"][:12], r["page"], r["reader"]))
    db.close()
    return bad


def main(argv=None):
    ap = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    s = ap.add_subparsers(dest="cmd", required=True)
    i = s.add_parser("ingest"); i.add_argument("folder"); i.add_argument("data"); i.add_argument("--kind", default="official", choices=["official", "observer"])
    i.add_argument("--limit", type=int); i.add_argument("--workers", type=int, default=2); i.add_argument("--max-pages", type=int)
    s.add_parser("show").add_argument("data")
    rc = s.add_parser("recompute"); rc.add_argument("src"); rc.add_argument("dst")
    v = s.add_parser("verify"); v.add_argument("data"); v.add_argument("folder")
    a = ap.parse_args(argv)
    if a.cmd == "ingest":
        print(json.dumps(ingest(a.folder, a.data, a.kind, a.limit, a.workers, a.max_pages), indent=1))
    elif a.cmd == "recompute":
        print(json.dumps(recompute(a.src, a.dst), indent=1))
    elif a.cmd == "show":
        db = open_db(a.data); print(json.dumps(export(db, a.data), indent=1)); db.close()
    else:
        bad = verify(a.data, a.folder)
        print("\n".join(bad) or "intact")
        return 1 if bad else 0
    return 0


if __name__ == "__main__":
    sys.exit(main())
