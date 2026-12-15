#!/usr/bin/env python3
"""Risk-limiting audit of the reported order of parties, run by the `audit` agent (math in rlacore.py; methods of Stark's SHANGRLA and ALPHA).

    py rla.py status DIR                       every audit, its measured risk and the units that still need evidence
    py rla.py run DIR                          what the agent does each round

What is audited: for an election, the order of parties in the SUM OF INEC'S PER-UNIT FIGURES (from INEC's published forms as loaded, results.py).
One assertion per party that is not the party with the most reported votes: "that party's total is below the top party's total". The audit as a whole
is satisfied only when every assertion's measured risk is at or below the risk limit (default 5%).
Evidence for a drawn unit, in order: certified true copy figures entered in public/agents/rla/ctc_<election>.csv (code, party, low, high, used),
then witness photos of the posted form (machine-read, only after the AI accuracy gate). A drawn unit with no evidence counts as the worst case.

How a draw cannot be steered: the list of units and their reported figures is frozen and fingerprinted first; the seed is SHA-256 of that fingerprint and of
the latest signed checkpoint of the public history, which did not exist when the figures were reported. Both are published before any unit is drawn.
Limits (stated in every report): it checks the order in the sum of unit figures, not collation (the collation agent does that), not Nigeria's spread
requirement for the presidency, and it says nothing about cause. A result that is not yet confirmed is not evidence that the order is wrong.
"""
import argparse
import csv
import hashlib
import io
import json
import os
import sys

import addup
import agents as A
import ag_collation as COL
import ag_crosscheck as XC
import investigator as inv
import merkle
import rlacore as RC

ASCHEMA = """
CREATE TABLE IF NOT EXISTS rla_audits(id TEXT PRIMARY KEY, election TEXT, top TEXT, other TEXT, started_at TEXT, units_sha256 TEXT, checkpoint_root TEXT, seed TEXT,
  alpha REAL, v REAL, units INTEGER);
CREATE TRIGGER IF NOT EXISTS rla_audits_no_update BEFORE UPDATE ON rla_audits BEGIN SELECT RAISE(ABORT,'an audit is fixed once started'); END;
"""


def _dir(d):
    p = os.path.join(d, "public", "agents", "rla")
    os.makedirs(p, exist_ok=True)
    return p


def reported_units(db, election):
    """INEC's per-unit figures (latest version per unit) with the card bound N = max(registered, used)."""
    inec = XC.latest_inec(db)
    areas = COL.unit_areas(db, election)
    out = {}
    for (el, code), r in inec.items():
        if el != election:
            continue
        reg = r.get("registered") or (areas.get(code, (None,) * 4)[3]) or 0
        used = r.get("votes_cast") or 0
        N = max(int(reg or 0), int(used or 0))
        if N <= 0:
            continue
        out[code] = {"code": code, "N": N, "parties": {k.upper(): int(v or 0) for k, v in (r["parties"] or {}).items()}, "version": r["version"]}
    return out


def start(d, db, election, alpha):
    units = reported_units(db, election)
    if not units:
        return []
    tot = {}
    for u in units.values():
        for p, v in u["parties"].items():
            tot[p] = tot.get(p, 0) + v
    ranked = sorted(tot.items(), key=lambda x: (-x[1], x[0]))
    if len(ranked) < 2 or ranked[0][1] == ranked[1][1]:
        return []
    top = ranked[0][0]
    cps = merkle.checkpoints(d)
    root = cps[-1]["root"] if cps else "no-checkpoint-yet"
    made = []
    order = sorted(units)
    buf = io.StringIO(); w = csv.writer(buf)
    w.writerow(["code", "N", "version"] + [p for p, _ in ranked])
    for c in order:
        w.writerow([c, units[c]["N"], units[c]["version"]] + [units[c]["parties"].get(p, 0) for p, _ in ranked])
    data = buf.getvalue().encode()
    usha = hashlib.sha256(data).hexdigest()
    path = os.path.join(_dir(d), "units_%s_%s.csv" % (election, usha[:12]))
    if not os.path.exists(path):
        open(path, "wb").write(data)
    for other, ov in ranked[1:]:
        if ov <= 0:
            continue
        aid = "%s:%s:%s:%s" % (election, top, other, usha[:12])
        if db.execute("SELECT 1 FROM rla_audits WHERE id=?", (aid,)).fetchone():
            continue
        seed = hashlib.sha256(("%s|%s|%s|%s" % (usha, root, top, other)).encode()).hexdigest()
        lst = [{"code": c, "N": units[c]["N"], "rep_a": units[c]["parties"].get(top, 0), "rep_b": units[c]["parties"].get(other, 0)} for c in order]
        v, N = RC.margin(lst)
        db.execute("INSERT INTO rla_audits VALUES(?,?,?,?,?,?,?,?,?,?,?)", (aid, election, top, other, inv.now(), usha, root, seed, alpha, v, len(order)))
        made.append(aid)
    if made:
        A.publish(db, d, "audit", "rla-start:%s:%s" % (election, usha[:12]), "audit_started",
                  "Risk-limiting audit started for %s: the order of %d party pair(s) in the sum of INEC's figures for %d polling units, each pair being %s and another party. "
                  "Reported figures frozen in %s (SHA-256 %s); random seed from that fingerprint and the signed checkpoint %s. Risk limit %g%%. Method: SHANGRLA assertions "
                  "with a betting test (Stark; Waudby-Smith and Ramdas). %s." % (election, len(made), len(order), top, os.path.basename(path), usha, root[:16], 100 * alpha,
                                                                          A.NOT_CAUSE.capitalize()))
    return made


def evidence(d, db, election, a, b, only=None, env=None):
    """code -> (a_low, b_high, used_low or None). Certified copies first; then witness photos, only once the AI accuracy gate is passed.
    Two photos of one unit that give different values count as no evidence (the worst case)."""
    ctc = {}
    p = os.path.join(_dir(d), "ctc_%s.csv" % election)
    if os.path.exists(p):
        rows = {}
        for r in csv.DictReader(open(p, encoding="utf-8-sig")):
            rows.setdefault(r["code"].strip(), {})[r["party"].strip().upper()] = (int(r["low"]), int(r["high"]), int(r["used"]) if (r.get("used") or "").strip() else None)
        for code, x in rows.items():
            if a in x and b in x:
                ctc[code] = (x[a][0], x[b][1], x[a][2] if x[a][2] is not None else x[b][2])
    photo, unconfirmed = {}, set()
    if A.gate_ok(d):
        for r in A.readings(db, election):
            code = r["pu_code"]
            if only is not None and code not in only:
                continue
            va, vb, vu = r["values"].get(a), r["values"].get(b), r["values"].get("TOTAL USED")
            if va is None or vb is None:
                continue
            cur = (addup.parse(va)[0], addup.parse(vb)[1], addup.parse(vu)[0] if vu is not None else None)
            if cur[1] is None:
                continue
            if code not in ctc:
                ok, _ = A.confirm(d, db, env if env is not None else os.environ, r["sha"], {a: va, b: vb, "TOTAL USED": vu}, r["models"])
                if not ok:
                    unconfirmed.add(code); photo[code] = None; continue
            photo[code] = cur if code not in photo or photo[code] == cur else None
    out = {k: v for k, v in photo.items() if v is not None}
    out.update(ctc)
    evidence.unconfirmed = sorted(unconfirmed - set(ctc))
    return out


def run_audit(d, db, row, env=None):
    units_path = [f for f in os.listdir(_dir(d)) if f.startswith("units_%s_%s" % (row["election"], row["units_sha256"][:12]))][0]
    data = open(os.path.join(_dir(d), units_path), "rb").read()
    require_sha = hashlib.sha256(data).hexdigest()
    if require_sha != row["units_sha256"]:
        raise ValueError("frozen unit file changed on disk")
    rd = list(csv.DictReader(io.StringIO(data.decode())))
    lst = [{"code": r["code"], "N": int(r["N"]), "rep_a": int(r[row["top"]]), "rep_b": int(r[row["other"]])} for r in rd]
    cfg = A.acfg(d, "audit")
    n = int(cfg.get("draws") or min(int(cfg.get("max_draws", 2000)), 3 * (RC.expected_draws(row["v"], row["alpha"]) or 2000)))
    drawn = set(RC.pps_draws(row["seed"], [(u["code"], u["N"]) for u in lst], n))
    ev = evidence(d, db, row["election"], row["top"], row["other"], only=drawn, env=env)
    res = RC.audit(lst, ev, row["seed"], n, row["alpha"])
    res["photo_evidence_not_confirmed"] = evidence.unconfirmed
    res.update({"id": row["id"], "election": row["election"], "party_with_most_reported_votes": row["top"], "other_party": row["other"],
                "units_file": units_path, "units_sha256": row["units_sha256"], "checkpoint_root": row["checkpoint_root"], "started_at": row["started_at"],
                "limits": "Order in the sum of INEC's unit figures only; not collation, not the spread requirement; a result not yet confirmed is not evidence the order is wrong; not a statement about cause."})
    # the smallest prefix of draws that reaches the limit, if any
    hit = next((r["i"] + 1 for r in res.get("draws", []) if r["T"] >= 1 / row["alpha"]), None)
    res["draws_to_confirm"] = hit
    return res


def audit(d, db, env):
    db.executescript(ASCHEMA)
    cfg = A.acfg(d, "audit")
    alpha = float(cfg.get("risk_limit", 0.05))
    elections = cfg.get("elections") or sorted({r[0] for r in db.execute("SELECT DISTINCT election FROM pu_results")} if _has(db, "pu_results") else set())
    started = []
    min_units = int(cfg.get("min_units", 30))
    for el in elections:
        if not db.execute("SELECT 1 FROM rla_audits WHERE election=?", (el,)).fetchone() and len(reported_units(db, el)) >= min_units:
            started += start(d, db, el, alpha)
    n = {"started": len(started), "audits": 0, "confirmed": 0}
    for row in db.execute("SELECT * FROM rla_audits ORDER BY id").fetchall():
        res = run_audit(d, db, row, env)
        if "error" in res:
            continue
        n["audits"] += 1
        safe = row["id"].replace(":", "_")
        A.write_public(d, "rla/%s.json" % safe, res)
        need = io.StringIO(); w = csv.writer(need); w.writerow(["code", "times_drawn"])
        cnt = {}
        for r_ in res["draws"]:
            if r_["evidence"] is None:
                cnt[r_["code"]] = cnt.get(r_["code"], 0) + 1
        for c in sorted(cnt):
            w.writerow([c, cnt[c]])
        A.write_public(d, "rla/%s_needs_evidence.csv" % safe, need.getvalue())
        if res["confirmed"]:
            n["confirmed"] += 1
        status = "confirmed" if res["confirmed"] else "open"
        text = ("Risk-limiting audit, %s: the order of %s and %s in the sum of INEC's unit figures (reported margin %s votes). %d draws of %d distinct units; "
                "measured risk %.4f against a risk limit of %g. %s %d drawn unit(s) have no evidence yet and count as the worst case. Details: public/agents/rla/%s.json. %s."
                % (row["election"], row["top"], row["other"], A.fmt(int(round(row["v"] * res["cards"]))), len(res["draws"]), res["distinct_units"], res["measured_risk"], row["alpha"],
                   "The sample supports the reported order at this risk limit." if res["confirmed"] else "Not yet supported at this risk limit; this is not evidence that the order is wrong.",
                   len(res["missing_evidence"]), safe, A.NOT_CAUSE.capitalize()))
        key = "rla:%s:%s:%s" % (row["id"], status, inv.now()[:10])
        A.publish(db, d, "audit", key, "audit_status", text)     # photo evidence is used only after the accuracy gate, so every input here is already cleared
    return n


def _has(db, t):
    return bool(db.execute("SELECT 1 FROM sqlite_master WHERE name=?", (t,)).fetchone())


def main(argv=None):
    ap = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    s = ap.add_subparsers(dest="cmd", required=True)
    s.add_parser("status").add_argument("dir")
    s.add_parser("run").add_argument("dir")
    a = ap.parse_args(argv)
    db = A.open_db(a.dir)
    try:
        if a.cmd == "run":
            print(json.dumps(audit(a.dir, db, os.environ), indent=1)); db.commit()
        else:
            db.executescript(ASCHEMA)
            for r in db.execute("SELECT * FROM rla_audits"):
                p = os.path.join(_dir(a.dir), r["id"].replace(":", "_") + ".json")
                j = json.load(open(p)) if os.path.exists(p) else {}
                print(r["id"], "risk", j.get("measured_risk"), "missing", len(j.get("missing_evidence", [])))
    finally:
        db.close()
    return 0


if __name__ == "__main__":
    sys.exit(main())
