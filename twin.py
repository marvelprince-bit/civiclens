"""The election digital twin: an independent, continuously rebuilt picture of the count, from polling units up to the nation, and an honest label on every part of it.

For every ward, local government, state and the nation, from INEC's polling unit list and the polling unit forms collected so far:
  coverage        units in the list, units with an INEC form, units with only a witness photo, units with nothing
  prediction      what the area's total must be, before anyone announces it: exact when every unit has a form, otherwise a range
                  (lower = what the forms already add up to, upper = that plus the registered voters of each unit still missing; votes are never negative)
  announced       the totals reported for the area (reported_totals.py), their status, and how they compare with the prediction
  uncertainty     one label: complete, partial, or no forms. A missing form is not a finding and a figure outside a range is a lead, not a conclusion.
Also here: the clock of forms still missing, the comparison of a missing unit with the other units of its ward ("network failure" can be tested), a ranked list of where a volunteer
photo would matter most, and a random sample of units whose seed anyone can recompute.

This module only reads and writes the twin file. Findings that a total cannot be reconciled with the forms are published by the collation agent, with its own guard.
"""
import hashlib
import json
import os
import random
import re
import sys
import time

import ag_collation as COL
import agents as A
import investigator as inv
import reported_totals as RT

PARTY_ROWS = ("valid", "rejected", "accredited", "votes_cast")


def now_s(now=None):
    return now if now is not None else time.time()


def iso(t):
    return time.strftime("%Y-%m-%dT%H:%M:%SZ", time.gmtime(t))


def parse_iso(s):
    return time.mktime(time.strptime(s[:19], "%Y-%m-%dT%H:%M:%S")) - time.timezone if s else None


def unit_forms(db, election):
    """pu_code -> latest INEC form as read: dict(valid, rejected, accredited, votes_cast, parties{}, status, seen_at)."""
    out = {}
    try:
        rows = db.execute("SELECT * FROM pu_results r WHERE election=? AND version=(SELECT MAX(version) FROM pu_results x WHERE x.election=r.election AND x.pu_code=r.pu_code)", (election,)).fetchall()
    except Exception:
        return out
    for r in rows:
        try:
            parties = json.loads(r["parties"] or "{}")
        except ValueError:
            parties = {}
        out[r["pu_code"]] = {"valid": r["valid"], "rejected": r["rejected"], "accredited": r["accredited"], "votes_cast": r["votes_cast"], "parties": parties,
                             "status": r["status"], "seen_at": r["seen_at"]}
    return out


def read_forms(d, db, election):
    """INEC figures loaded for the units, plus, once the reading test is passed, the uploads the readers have read (tabulate.py). Only figures read clearly count."""
    out = unit_forms(db, election)
    if not A.gate_ok(d):
        return out
    try:
        import tabulate as TB
        rows = TB.tally(db, election)
    except Exception:
        return out
    n = lambda v: v if type(v) is int else None
    fixed = {"TOTAL VALID VOTES": "valid", "REJECTED": "rejected", "ACCREDITED": "accredited", "TOTAL USED": "votes_cast"}
    skip = set(fixed) | {"REGISTERED", "BALLOTS ISSUED", "UNUSED", "SPOILED"}
    for r in rows:
        f = {v: n(r["values"].get(k)) for k, v in fixed.items()}
        f.update(parties={k: n(v) for k, v in r["values"].items() if k not in skip}, status="ok", seen_at=None)
        out[r["pu_code"]] = f
    return out


def witness_units(db, election):
    try:
        return {r["pu_code"] for r in A.readings(db, election)}
    except Exception:
        return set()


def build_nodes(areas, forms, witness):
    """areas: pu_code -> (state, lga, ward, registered). Returns {('ward',st,lga,ward): node, ('lga',st,lga): node, ('state',st): node, ('national',): node}.

    A form is counted as read only for the figures that were actually read on it. A unit whose valid votes could not be read leaves the area partial and widens the upper limit by that unit's
    registered voters; a party's sum is exact only when that party was read on every form in the area."""
    units_of = {}
    for pu, (st, lg, wd, reg) in areas.items():
        s, l, w = COL._norm(st), COL._norm(lg), COL._norm(wd)
        for key in (("national",), ("state", s), ("lga", s, l), ("ward", s, l, w)):
            units_of.setdefault(key, []).append(pu)
    out = {}
    for key, units in units_of.items():
        have = [u for u in units if u in forms]
        wit_only = [u for u in units if u not in forms and u in witness]
        missing = [u for u in units if u not in forms]
        unread = [u for u in have if forms[u]["valid"] is None]
        sums = {m: sum(int(forms[u][m] or 0) for u in have) for m in PARTY_ROWS}
        party, read_on, reg_read, reg_unknown = {}, {}, {}, {}
        for u in have:
            for p, v in forms[u]["parties"].items():
                if v is None:
                    continue
                p = p.upper()
                party[p] = party.get(p, 0) + int(v)
                read_on[p] = read_on.get(p, 0) + 1
                reg_read[p] = reg_read.get(p, 0) + int(areas[u][3] or 0)
                reg_unknown[p] = reg_unknown.get(p, 0) + (areas[u][3] is None)
        gap = missing + unread
        gap_reg = sum(int(areas[u][3] or 0) for u in gap)
        gap_known = all(areas[u][3] is not None for u in gap)
        missing_reg = sum(int(areas[u][3] or 0) for u in missing)
        missing_known = all(areas[u][3] is not None for u in missing)
        all_reg = sum(int(areas[u][3] or 0) for u in units)
        none_reg = sum(1 for u in units if areas[u][3] is None)
        label = "no forms" if not have else ("complete" if not gap else "partial")
        full = {p: v for p, v in party.items() if read_on[p] == len(units)}
        part = sorted(p for p in party if p not in full)
        # a party's most: what was read, plus every registered voter of each unit where that party was not read (unknown if any such unit has no registered figure)
        upper = {p: (v + all_reg - reg_read[p] if none_reg == reg_unknown[p] else None) for p, v in party.items()}
        node = {"level": key[0], "area": " / ".join(key[1:]) or "Nigeria", "units_in_list": len(units), "units_with_inec_form": len(have), "units_with_witness_photo_only": len(wit_only),
                "units_with_nothing": len(missing) - len(wit_only), "units_with_unread_valid_votes": len(unread), "coverage": round(len(have) / float(len(units)), 4), "uncertainty": label,
                "sums_of_forms": sums, "party_sums_of_forms": party, "parties_not_read_on_every_form": part,
                "registered_in_missing_units": missing_reg if missing_known else None, "units_needing_review": sum(1 for u in have if forms[u]["status"] not in ("ok", None, ""))}
        if label == "complete":
            node["prediction"] = {"kind": "exact", "valid": sums["valid"], "parties": full}
            if part:
                node["prediction"].update({"parties_lower": {p: party[p] for p in part}, "parties_upper": {p: upper[p] for p in part}})
        elif have:
            node["prediction"] = {"kind": "range", "valid_lower": sums["valid"], "valid_upper": sums["valid"] + gap_reg if gap_known else None, "parties_lower": party, "parties_upper": upper}
        out[key] = node
    return out


def compare_announced(db, election, nodes):
    """Attach the reported totals for each area and say how they sit against the prediction. Neutral wording: a range miss is a lead, not a conclusion."""
    flags = 0
    index = RT.by_area(db, election)
    for key, n in nodes.items():
        level = key[0]
        st = lg = wd = ""
        if level != "national":
            st = key[1]
        if level in ("lga", "ward"):
            lg = key[2]
        if level == "ward":
            wd = key[3]
        s = RT.status(db, election, level, st, lg, wd, index)
        n["announced"] = {"status": s["status"], "origins": s["origins"], "figure_sets": [{"totals": x["totals"], "sources": sorted({r["url"] for r in x["rows"]})} for x in s["sets"]]}
        n["announced_vs_prediction"] = "nothing announced or reported"
        pred = n.get("prediction")
        if not s["sets"]:
            continue
        if not pred:
            n["announced_vs_prediction"] = "no forms yet to compare with"
            continue
        verdicts = []
        for x in s["sets"]:
            v = x["totals"].get("valid")
            if v is None:
                continue
            if pred["kind"] == "exact":
                verdicts.append("equal to the sum of the forms" if v == pred["valid"] else "differs from the sum of the forms by %d" % abs(v - pred["valid"]))
            else:
                lo, hi = pred["valid_lower"], pred["valid_upper"]
                verdicts.append("below the least the forms already add up to (%d)" % lo if v < lo else "above the most the area could hold (%d)" % hi if hi is not None and v > hi else "inside the range the forms allow")
        if verdicts:
            n["announced_vs_prediction"] = "; ".join(verdicts)
            flags += sum(1 for t in verdicts if t.startswith(("differs", "below", "above")))
    return flags


def missing_clock(areas, forms, close_iso, now):
    """How long each missing unit has been without a form, in buckets, and per ward the oldest ones. Needs the time polls closed (settings twin.polls_close_utc[election])."""
    if not close_iso:
        return {"note": "polls_close_utc is not set, so no clock is kept"}
    closed = parse_iso(close_iso)
    if closed is None or now < closed:
        return {"note": "voting has not closed yet"}
    hrs = (now - closed) / 3600.0
    missing = [u for u in areas if u not in forms]
    b = {"under_6h": 0, "6_to_12h": 0, "12_to_24h": 0, "over_24h": 0}
    k = "under_6h" if hrs < 6 else "6_to_12h" if hrs < 12 else "12_to_24h" if hrs < 24 else "over_24h"
    b[k] = len(missing)
    return {"polls_closed": close_iso, "hours_since_close": round(hrs, 2), "units_without_form": len(missing), "bucket_of_all_missing_units": k, "buckets": b,
            "note": "Every missing unit has been without a form for the hours shown. A missing form is not proof of anything; it is the gap that stays open until a form appears."}


def neighbour_check(areas, forms, threshold=0.8):
    """For each missing unit: how many of the other units in its ward have a form. If most do, no ward-wide outage is evident; stated without drawing a conclusion."""
    by_ward = {}
    for u, (st, lg, wd, reg) in areas.items():
        by_ward.setdefault((COL._norm(st), COL._norm(lg), COL._norm(wd)), []).append(u)
    out = []
    for key, units in by_ward.items():
        have = [u for u in units if u in forms]
        for u in units:
            if u in forms or len(units) < 3:
                continue
            rate = len(have) / float(len(units) - 1) if len(units) > 1 else 0.0
            if rate >= threshold:
                out.append({"pu_code": u, "ward": " / ".join(key), "other_units_in_ward_with_form": len(have), "other_units_in_ward": len(units) - 1,
                            "note": "Most other units in this ward have a form; no ward-wide outage is evident from the forms. This is not a statement about cause."})
    return out


def priorities(nodes, limit=200):
    """Where a photo or a visit would matter most: many registered voters in units still missing, and a lead small enough for them to change it."""
    out = []
    for key, n in nodes.items():
        if key[0] != "ward" or n["units_with_inec_form"] == n["units_in_list"]:
            continue
        reg = n["registered_in_missing_units"] or 0
        ps = sorted(n["party_sums_of_forms"].items(), key=lambda kv: -kv[1])
        margin = (ps[0][1] - ps[1][1]) if len(ps) >= 2 else None
        sensitive = bool(margin is not None and reg > margin)
        score = reg * (2 if sensitive else 1) * (1.5 if n["units_with_inec_form"] == 0 else 1)
        out.append({"ward": n["area"], "units_missing": n["units_in_list"] - n["units_with_inec_form"], "registered_in_missing_units": reg, "lead_among_forms_so_far": margin,
                    "missing_units_could_change_the_order": sensitive, "score": score})
    out.sort(key=lambda r: -r["score"])
    return out[:limit]


def seed_from_history(d):
    """A seed anyone can recompute: the hash of the newest public history line plus the date. The history is public and write-once."""
    p = os.path.join(d, "public", "changelog.jsonl")
    last = ""
    if os.path.exists(p):
        with open(p, "rb") as fh:
            lines = [l for l in fh.read().splitlines() if l.strip()]
        last = lines[-1].decode("utf-8", "replace") if lines else ""
    return hashlib.sha256((last + "|" + time.strftime("%Y-%m-%d", time.gmtime())).encode()).hexdigest()


def sample_units(areas, k, seed_hex):
    """A random sample of units, stratified by state, drawn with a seed that is published with the sample. Sorted codes in, same seed, same sample."""
    rng = random.Random(int(seed_hex, 16))
    by_state = {}
    for u, (st, lg, wd, reg) in sorted(areas.items()):
        by_state.setdefault(COL._norm(st), []).append(u)
    total = sum(len(v) for v in by_state.values()) or 1
    out = []
    for st, units in sorted(by_state.items()):
        n = max(1, round(k * len(units) / total)) if units else 0
        out += rng.sample(units, min(n, len(units)))
    return sorted(out)


def run(d, db=None, election=None, now=None, cfg=None):
    own = db is None
    db = db or RT.open_db(d)
    try:
        conf = cfg if cfg is not None else (A.config(d).get("twin") or {})
        res = {}
        elections = [election] if election else [r[0] for r in db.execute("SELECT DISTINCT election FROM pu_snapshots")] if _has(db, "pu_snapshots") else []
        t = now_s(now)
        out = {"generated_at": iso(t), "elections": {}}
        for el in elections:
            areas = COL.unit_areas(db, el)
            if not areas:
                continue
            forms = read_forms(d, db, el)
            nodes = build_nodes(areas, forms, witness_units(db, el))
            flags = compare_announced(db, el, nodes)
            clock = missing_clock(areas, forms, (conf.get("polls_close_utc") or {}).get(el), t)
            seed = seed_from_history(d)
            wards = [{k: v for k, v in n.items() if k != "key"} for key, n in sorted(nodes.items()) if key[0] == "ward"]
            upper = [{k: v for k, v in n.items() if k != "key"} for key, n in sorted(nodes.items()) if key[0] != "ward"]
            out["elections"][el] = {"coverage_overall": {k: v for k, v in nodes[("national",)].items() if k != "key"}, "levels_above_ward": upper, "wards": wards,
                                    "announced_totals_outside_what_the_forms_allow": flags, "missing_form_clock": clock, "neighbour_check": neighbour_check(areas, forms)[:2000],
                                    "volunteer_priorities": priorities(nodes), "sample": {"seed": seed, "units": sample_units(areas, int(conf.get("sample_size", 1500)), seed)},
                                    "note": "Complete means every unit in INEC's list has a form. A range is what the area could hold. Neither is a finding. Findings are published by the collation agent."}
            res[el] = {"wards": len(wards), "flags": flags}
        A.write_public_root(d, "twin.json", out)
        db.commit()
        return res
    finally:
        if own:
            db.close()


def _has(db, name):
    return bool(db.execute("SELECT 1 FROM sqlite_master WHERE name=?", (name,)).fetchone())


def main(argv=None):
    import argparse
    ap = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    ap.add_argument("data")
    ap.add_argument("--election")
    a = ap.parse_args(argv)
    print(json.dumps(run(a.data, election=a.election), indent=1))
    return 0


if __name__ == "__main__":
    sys.exit(main())
