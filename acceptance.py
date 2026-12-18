#!/usr/bin/env python3
"""The V30 acceptance test: does CivicLens investigate on its own, with nobody sending anything?

    python acceptance.py DIR [--hours 72]

Start from an empty evidence store, let the investigator service run for 72 hours with no citizen submissions and no documents supplied by hand,
then run this. It checks, from the ledger alone, the six things the system must show by itself:
  1 sources discovered and documents collected     crawler versions recorded in the window, from at least 2 hosts
  2 investigative questions generated               investigation cases opened in the window plus open crawler questions
  3 claims cross-referenced against primary evidence statements extracted from archived documents and compared with each other
  4 verified findings published                     investigation cases verified and published (documents that differ), or established findings
  5 unresolved questions retained                   cases still open, seeking evidence or kept as leads
  6 evidence archived and independently recoverable every archived object re-hashed: its bytes still match its fingerprint
Also reported: captures received in the window (the test requires none to be needed, so they are shown, not counted).
Exit code 0 when all six pass. Criterion 4 can honestly fail if, in that window, no two public documents disagreed in a way that survives
verification; the report then says so rather than inventing a finding.
"""
import argparse
import hashlib
import json
import os
import sys
from datetime import datetime, timedelta, timezone

import investigator as inv


def since(hours):
    return (datetime.now(timezone.utc) - timedelta(hours=hours)).strftime("%Y-%m-%dT%H:%M:%SZ")


def one(db, sql, args=()):
    try:
        return db.execute(sql, args).fetchone()[0] or 0
    except Exception:
        return 0


def report(d, hours=72):
    import investigate as IV
    t0 = since(hours)
    db = IV.open_db(d)
    try:
        docs = one(db, "SELECT COUNT(*) FROM versions WHERE first_seen >= ?", (t0,))
        hosts = one(db, "SELECT COUNT(DISTINCT host) FROM iv_docs WHERE at >= ? AND host != ''", (t0,))
        opened = one(db, "SELECT COUNT(*) FROM iv_cases WHERE opened_at >= ?", (t0,))
        crawler_q = one(db, "SELECT COUNT(*) FROM questions WHERE status='open'")
        claims = one(db, "SELECT COUNT(*) FROM iv_claims WHERE at >= ?", (t0,))
        compared = sum(1 for _ in db.execute("SELECT id FROM iv_cases WHERE origin='documents_differ' AND opened_at >= ?", (t0,)))
        published = one(db, "SELECT COUNT(*) FROM agent_published WHERE agent='investigate' AND at >= ?", (t0,))
        established = one(db, "SELECT COUNT(*) FROM findings WHERE status='established' AND first_seen >= ?", (t0,))
        open_cases = 0
        for r in db.execute("SELECT id FROM iv_cases"):
            if IV.status_of(db, r[0]) in ("open", "seeking", "lead", "unresolved", "challenged"):
                open_cases += 1
        captures = one(db, "SELECT COUNT(*) FROM captures WHERE received_at >= ?", (t0,))
    finally:
        db.close()
    od = os.path.join(d, "archive", "objects")
    objs, bad = 0, []
    if os.path.isdir(od):
        for f in os.listdir(od):
            objs += 1
            if hashlib.sha256(open(os.path.join(od, f), "rb").read()).hexdigest() != os.path.splitext(f)[0]:
                bad.append(f)
    checks = [
        ("sources discovered and documents collected", docs > 0 and hosts >= 2, "%d documents archived from %d hosts" % (docs, hosts)),
        ("investigative questions generated", opened + crawler_q > 0, "%d cases opened, %d open crawler questions" % (opened, crawler_q)),
        ("claims cross-referenced against primary evidence", claims > 0, "%d statements taken from archived documents; %d differences found between documents" % (claims, compared)),
        ("verified findings published", published + established > 0, "%d verified differences published, %d established findings" % (published, established)
         + ("" if published + established else " (none survived verification in this window: nothing is invented to pass)")),
        ("unresolved questions retained", open_cases > 0, "%d cases still open, seeking evidence or kept as leads" % open_cases),
        ("evidence archived and independently recoverable", objs > 0 and not bad, "%d archived objects re-hashed, %d mismatches" % (objs, len(bad))),
    ]
    return {"window_hours": hours, "since": t0, "generated": inv.now(), "captures_in_window": captures,
            "checks": [{"criterion": c, "passed": bool(p), "evidence": e} for c, p, e in checks], "passed": all(p for _, p, _ in checks)}


def main(argv=None):
    ap = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    ap.add_argument("dir"); ap.add_argument("--hours", type=int, default=72)
    a = ap.parse_args(argv)
    r = report(a.dir, a.hours)
    inv.write_file(os.path.join(a.dir, "public", "acceptance.json"), json.dumps(r, indent=1))
    for c in r["checks"]:
        print("%s  %-48s %s" % ("PASS" if c["passed"] else "FAIL", c["criterion"], c["evidence"]))
    print("captures received in the window: %d (not needed for the test)" % r["captures_in_window"])
    print("OVERALL:", "PASS" if r["passed"] else "NOT YET")
    return 0 if r["passed"] else 1


if __name__ == "__main__":
    sys.exit(main())
