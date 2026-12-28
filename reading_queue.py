"""Private, read-only list of image exceptions. Run: python reading_queue.py DIR"""
import json
import sqlite3
import sys
from pathlib import Path

import ai_reader as AI


def exceptions(db):
    tables = {r[0] for r in db.execute("SELECT name FROM sqlite_master WHERE type IN ('table','view')")}
    import read_recovery as RR
    cfg = RR.config(db)
    if "read_attempts" in tables:
        for stream, sid, sha, reason, retry_at in db.execute("SELECT stream,sid,sha,reason,retry_at FROM read_attempts WHERE id IN (SELECT MAX(id) FROM read_attempts GROUP BY stream,sid,sha)"):
            if stream == "portal":
                row = db.execute("SELECT record FROM machine_tally_latest WHERE form_sha256=?", (sha,)).fetchone()
            elif stream == "capture":
                row = db.execute("SELECT record FROM ai_form_reads_latest WHERE submission_id=? AND file_sha256=?", (sid,sha)).fetchone()
            else:
                if db.execute("SELECT 1 FROM agent_claim_results WHERE claim_id=?", (sid,)).fetchone():
                    continue
                row = None
            if not row or not RR.valid(row[0],cfg):
                yield dict(source=stream, fingerprint=sha, retry_unix=retry_at, reasons=[reason])
    if {"captures", "submissions"} <= tables:
        for sid, files, election, unit in db.execute("SELECT c.submission_id,c.files,s.election,s.pu_code FROM captures c JOIN submissions s ON s.id=c.submission_id"):
            for f in json.loads(files):
                if f.get("role") != "form":
                    continue
                sha = f.get("sha256")
                if "ai_form_reads" not in tables or not db.execute("SELECT 1 FROM ai_form_reads WHERE submission_id=? AND file_sha256=?", (sid, sha)).fetchone():
                    yield dict(source="captures", fingerprint=sha, election=election, unit=unit, reasons=["no reading recorded"])
    for table, col in (("machine_tally", "form_sha256"), ("ai_form_reads", "file_sha256")):
        if table not in tables:
            continue
        if table + "_latest" in tables:
            table += "_latest"
        for sha, election, unit, status, record, checks in db.execute(
                f"SELECT {col}, election, pu_code, status, record, checks FROM {table}"):
            reasons = []
            if status != "read":
                reasons.append(status or "unknown")
            elif not RR.valid(record,cfg):
                reasons.append("not current primary readers")
            try:
                rec = json.loads(record or "{}")
                if status == "read" and not rec.get("values"):
                    reasons.append("no values")
                empty = set(rec.get("empty") or [])
                for row, cols in rec.get("values", {}).items():
                    if row in AI.OPTIONAL_ROWS and row + "|FIGURE" not in (rec.get("disputed") or []):
                        continue                              # the ballot-paper boxes are often left blank and no check needs them
                    if type(cols.get("FIGURE")) is not int and row + "|FIGURE" not in empty:
                        reasons.append("unread: " + row)
                if (rec.get("form") or {}).get("error"):
                    reasons.append("form details failed")
                if (rec.get("enhanced_retry") or {}).get("error"):
                    reasons.append("second pass failed")
                for ch in json.loads(checks or "[]"):
                    if ch.get("status") != "passes":
                        reasons.append(ch.get("check", "check") + ": " + str(ch.get("status")))
            except (ValueError, AttributeError, TypeError):
                reasons.append("unreadable record")
            if reasons:
                yield dict(source=table, fingerprint=sha, election=election, unit=unit, reasons=reasons)
    if "irev_forms" in tables:
        join = "LEFT JOIN machine_tally t ON t.form_sha256=f.form_sha256" if "machine_tally" in tables else ""
        where = "WHERE t.form_sha256 IS NULL OR t.election!=f.election OR t.pu_code!=f.pu_code" if join else ""
        for sha, election, unit, url in db.execute(
                f"SELECT f.form_sha256,f.election,f.pu_code,f.form_url FROM irev_forms f {join} {where}"):
            why = "no matching reading" if sha else "not archived" if url else "no form link"
            yield dict(source="irev_forms", fingerprint=sha, election=election, unit=unit, reasons=[why])


if __name__ == "__main__":
    with sqlite3.connect((Path(sys.argv[1]) / "ledger.sqlite").resolve().as_uri() + "?mode=ro", uri=True) as db:
        for row in exceptions(db):
            print(json.dumps(row, ensure_ascii=True))
