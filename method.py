"""Method manifest and change log: every detector declares what it reads, how it compares, what it writes and its parameters (after Testigo Digital's
"each detector declares input, field, key, comparator, output and scope"), and the exact source code is fingerprinted.

public/agents/method_manifest.json holds, for each detector: its purpose, inputs, comparator, output, the parameters in force (from sources.json) and the SHA-256
of its source file; plus one fingerprint of the whole manifest. When that fingerprint changes, a "method_change" line is published naming what changed, so every
published finding can be tied to the exact method in force when it was made. METHOD_CHANGES.md explains each change in words (what changed, why, the problem it
solves, the date); earlier versions stay in the git history, and the public history keeps every earlier manifest fingerprint.
"""
import hashlib
import json
import os

import agents as A
import investigator as inv

HERE = os.path.dirname(os.path.abspath(__file__))
MSCHEMA = """
CREATE TABLE IF NOT EXISTS method_versions(sha256 TEXT PRIMARY KEY, at TEXT, manifest TEXT);
CREATE TRIGGER IF NOT EXISTS method_versions_no_update BEFORE UPDATE ON method_versions BEGIN SELECT RAISE(ABORT,'method_versions is write-once'); END;
"""
DETECTORS = [
    ("form_arithmetic", "autoread.py", ["witness form photo"], "two AI readers blind, third on disputed digits; digit ranges; party sum, valid+rejected=used, used<=accredited<=registered, issued=unused+spoiled+used", "form_check", ["ai_reader"]),
    ("figures_against_words", "numwords.py", ["form photo, words per row"], "both readers' words converted by fixed rules; kept if equal; proven difference with digit ranges", "form_check", []),
    ("unit_identity", "ai_reader.py", ["unit code printed on the form"], "both readers agree; compared with the unit the photo was sent for", "excluded from all findings", []),
    ("reused_photo", "ag_crosscheck.py", ["form photos"], "same file, or 1,024-bit visual fingerprint within the threshold and the same figures", "finding_withdrawn; private quarantine", ["reuse"]),
    ("photo_against_photo_and_inec", "ag_crosscheck.py", ["witness readings", "INEC figures", "uploaded form readings"], "cell by cell, proven only if intervals cannot meet", "witness_photos_differ, photo_differs_from_inec_form, posted_form_differs_from_upload", []),
    ("collation_bounds", "ag_collation.py", ["unit readings", "INEC's unit list", "collated totals"], "total below the sum of lows, or above highs plus registered voters of units without a form", "collation_bound, tabulation_bound", []),
    ("collation_sheets", "ag_sheets.py", ["collation sheets photographed at collation centres", "unit readings", "INEC's collated totals"], "bounds from unit forms and from lower sheets; cell by cell against INEC; confirmed by models outside the reading", "collation_sheet_vs_units, collation_sheet_vs_inec, collation_sheet_vs_lower_sheets, collation_sheets_differ", ["sheets"]),
    ("full_tabulation", "tabulate.py", ["every form copy from INEC's portal, all versions"], "same reading; versions compared cell by cell", "uploaded_form_check, replaced_upload_differs, tabulation_<election>.csv", ["tabulate"]),
    ("risk_limiting_audit", "rlacore.py", ["frozen INEC unit figures", "certified copies", "witness readings"], "SHANGRLA comparison assorter, PPS draws from a public seed, betting test, worst case for missing evidence", "audit_started, audit_status, rla/*.json", ["audit"]),
    ("challenges", "ag_claims.py", ["public challenge"], "two other models re-read one cell blind", "challenge_outcome, finding_withdrawn", []),
    ("circulating_images", "ag_claims.py", ["image sent by the public"], "exact and visual match to witness photos; figures compared", "claim_check", ["claims"]),
    ("news_figures", "ag_news.py", ["kept news pages"], "two models agree and the number is printed on the page; two outlets needed", "reported_figure_differs, reported_figures.csv", ["news"]),
    ("random_sample", "ag_coverage.py", ["INEC's unit list"], "stratified by state, SHA-256 order from a published seed; Wilson 95% range", "sample_drawn, sample_rate, coverage and needed files", ["coverage"]),
    ("document_forensics", "docforensics.py", ["form photos and form copies"], "metadata, editing software, error-level ratio, repeated regions, two-model visual description, field checks", "private leads; forensics_summary.json", ["forensics"]),
    ("patterns", "patterns.py", ["unit figures"], "identical rows, used above registered; digit and distribution statistics in a file only", "repeated_figures, over_capacity, patterns_<election>.json", []),
    ("auditability_gaps", "gaps.py", ["every link held per unit"], "no comparator, open gaps, grades A to E", "gaps_<election>.json", []),
    ("wording_guard", "agents.py", ["every published line"], "banned words refused; published once; halt switch", "all published lines", []),
]


def manifest(d):
    cfg = A.config(d)
    det = []
    for name, f, inputs, comp, output, keys in DETECTORS:
        p = os.path.join(HERE, f)
        params = {k: (A.acfg(d, k) if k != "ai_reader" else {x: y for x, y in (cfg.get("ai_reader") or {}).items() if x not in ("readers", "arbiter", "rereaders")}) for k in keys}
        det.append({"name": name, "file": f, "inputs": inputs, "comparator": comp, "output": output, "parameters": params,
                    "source_sha256": hashlib.sha256(open(p, "rb").read()).hexdigest() if os.path.exists(p) else None})
    models = {k: [x.get("model") for x in ((cfg.get("ai_reader") or {}).get(k) or [])] for k in ("readers", "rereaders")}
    models["arbiter"] = ((cfg.get("ai_reader") or {}).get("arbiter") or {}).get("model")
    body = {"detectors": det, "ai_models": models}
    body["sha256"] = hashlib.sha256(json.dumps(body, sort_keys=True).encode()).hexdigest()
    return body


def record(d, db):
    db.executescript(MSCHEMA)
    m = manifest(d)
    last = db.execute("SELECT sha256, manifest FROM method_versions ORDER BY rowid DESC LIMIT 1").fetchone()
    if last and last[0] == m["sha256"]:
        return m, False
    db.execute("INSERT OR IGNORE INTO method_versions VALUES(?,?,?)", (m["sha256"], inv.now(), json.dumps(m, sort_keys=True)))
    changed = "first method manifest"
    if last:
        old = {x["name"]: x for x in json.loads(last[1])["detectors"]}
        diff = [x["name"] for x in m["detectors"] if old.get(x["name"], {}).get("source_sha256") != x["source_sha256"] or old.get(x["name"], {}).get("parameters") != x["parameters"]]
        changed = "changed: " + (", ".join(diff) if diff else "AI models")
    A.write_public(d, "method_manifest.json", m)
    A.publish(db, d, "method", "method:" + m["sha256"], "method_change",
              "Method manifest %s in force (%s). Every detector's inputs, comparator, output, parameters and source fingerprint: public/agents/method_manifest.json; "
              "reasons for changes: METHOD_CHANGES.md. %s." % (m["sha256"][:16], changed, A.NOT_CAUSE.capitalize()))
    return m, True
