"""Agent `collation`: where a collated total cannot be right, proven with bounds, even when only some polling units have a witness photo.

For each collated total CivicLens holds from INEC (results.py, table agg_totals: ward, LGA, state or national; every metric and every party):
  lower bound = the sum of the smallest possible value of every witness-photographed unit form in that area (votes are never negative, so the other units can only add);
  upper bound = for photographed units, the largest possible value of their form; for units without a photo, the unit's registered voters from INEC's polling unit list
                (no unit can give a party more votes than it has registered voters). The upper bound exists only when every unit in the area is in the list with a registered number.
A total below the lower bound, or above the upper bound, cannot be reconciled with the photographed forms as read. That is arithmetic, not an opinion: the published line gives the
total, the bound, the number of units and how the bound was built. Units whose witness photos disagree with each other are left out of the bounds (their range is unknown).
Findings are published only after the AI accuracy gate is passed. Every area's bounds are written to public/agents/collation_bounds.json, findings or not.
"""
import json
import os

import addup
import agents as A
import investigator as inv

METRICS = {"registered": "REGISTERED", "accredited": "ACCREDITED", "valid": "TOTAL VALID VOTES", "rejected": "REJECTED", "votes_cast": "TOTAL USED"}
CSCHEMA = "CREATE TABLE IF NOT EXISTS collation_findings(key TEXT PRIMARY KEY, submissions TEXT, at TEXT);"


def unit_areas(db, election):
    """pu_code -> (state, lga, ward, registered) from INEC's latest polling unit list for the election, else from the results' unit table."""
    out = {}
    try:
        snap = db.execute("SELECT snap_id FROM pu_snapshots WHERE election=? ORDER BY loaded_at DESC, rowid DESC LIMIT 1", (election,)).fetchone() \
            or db.execute("SELECT snap_id FROM pu_snapshots ORDER BY loaded_at DESC, rowid DESC LIMIT 1").fetchone()
        if snap:
            for r in db.execute("SELECT pu_code, state, lga, ward, registered FROM pu_list WHERE snap_id=?", (snap[0],)):
                out[r[0]] = (r[1] or "", r[2] or "", r[3] or "", r[4])
    except Exception:
        pass
    try:
        for r in db.execute("SELECT pu_code, state, lga, ward FROM pu_units WHERE election=?", (election,)):
            out.setdefault(r[0], (r[1] or "", r[2] or "", r[3] or "", None))
    except Exception:
        pass
    return out


def _norm(s):
    return " ".join(str(s or "").upper().split())


def in_area(area, level, st, lga, ward):
    if level == "national":
        return True
    if _norm(area[0]) != _norm(st):
        return False
    if level == "state":
        return True
    if _norm(area[1]) != _norm(lga):
        return False
    return level == "lga" or _norm(area[2]) == _norm(ward)


def unit_ranges(readings_for_unit, row):
    """Intersection of the ranges of every witness reading of one cell, or None if they cannot all be true."""
    lo, hi = 0, None
    for r in readings_for_unit:
        v = r["values"].get(row)
        if v is None:
            continue
        l, h = addup.parse(v)
        lo = max(lo, l)
        if h is not None:
            hi = h if hi is None else min(hi, h)
    if hi is not None and lo > hi:
        return None
    return lo, hi


def latest_aggs(db):
    try:
        return db.execute("SELECT * FROM agg_totals a WHERE version=(SELECT MAX(version) FROM agg_totals x WHERE x.election=a.election AND x.level=a.level "
                          "AND x.state=a.state AND x.lga=a.lga AND x.ward=a.ward)").fetchall()
    except Exception:
        return None


WITNESS = {"agent": "collation", "kind": "collation_bound", "key": "col", "forms": "witness-photographed result form(s)", "read": "Photos machine-read by independent AI models",
           "file": "collation_bounds.json"}


def collation(d, db, env):
    db.executescript(CSCHEMA)
    aggs = latest_aggs(db)
    try:
        import reported_totals
        rep = reported_totals.as_aggs(db) if db.execute("SELECT name FROM sqlite_master WHERE name='rt_reports'").fetchone() else []
    except Exception:
        rep = []
    if aggs is None and not rep:
        return {"skipped": "no collated totals loaded"}
    aggs = list(aggs or []) + rep
    byel = {}
    for r in A.readings(db):
        byel.setdefault(r["election"], {}).setdefault(r["pu_code"], []).append(r)
    return check_totals(d, db, aggs, byel, WITNESS, env)


def confirm_area(d, db, env, units, members, row, cap):
    """Re-reads, with models other than the readers, every machine reading this bound uses for the row. Returns (set of units whose reading could not be
    confirmed, or None if there are too many readings to re-read, explanation)."""
    rs = [r for p in members if p in units for r in units[p] if r.get("sha") and r["values"].get(row) is not None]
    if len(rs) > cap:
        return None, "%d readings would have to be re-read to confirm this total (limit %d); see the confirmed findings for smaller areas" % (len(rs), cap)
    out = {}
    for r in rs:
        ok, _ = A.confirm(d, db, env, r["sha"], {row: r["values"][row]}, r.get("models") or ())
        if not ok:
            rg = widest(db, r, row)
            p = r["pu_code"]
            out[p] = None if rg is None or (p in out and out[p] is None) else rg if p not in out else (min(rg[0], out[p][0]), max(rg[1], out[p][1]))
    wide = sum(1 for v in out.values() if v)
    return out, "; ".join(x for x in ("%d unit reading(s) the checking models did not all agree on were given the widest range any model read" % wide if wide else "",
                                      "%d unit reading(s) not confirmed were treated as units without a form" % (len(out) - wide) if len(out) > wide else "") if x)


def widest(db, r, row):
    """The range from the smallest to the largest value any model read in this cell, for a reading the checking models did not all agree on. None (the unit then counts as having no form)
    unless at least one checking model read a value that fits, and no reading is wholly unclear."""
    lo, hi = addup.parse(r["values"][row])
    got = [addup.parse(json.loads(x[0])) for x in db.execute("SELECT value FROM confirm_reads WHERE file_sha256=? AND row=?", (r["sha"], row))]
    if hi is None or any(h is None for _, h in got) or not any(l <= hi and h >= lo for l, h in got):
        return None
    return min([lo] + [l for l, _ in got]), max([hi] + [h for _, h in got])


def bounds(members, units, areas, row, skip=()):
    lo, hi, used, sids, conflict = 0, 0, 0, [], 0
    for p in members:
        over = skip.get(p) if isinstance(skip, dict) else None
        if p in units and (p not in skip or over):
            rg = unit_ranges(units[p], row)
            if rg is not None and over:
                rg = over
            if rg is None:
                conflict += 1
                reg = areas[p][3]
                hi = None if (hi is None or reg is None) else hi + reg
                continue
            lo += rg[0]
            used += 1
            sids += [r["submission_id"] for r in units[p] if r.get("submission_id") is not None]
            cap, reg = rg[1], areas[p][3]
            if reg is not None:
                cap = reg if cap is None else (cap if row == "REGISTERED" else max(rg[0], min(cap, reg)))   # a form that shows more votes than registered voters still counts for what it shows
            hi = None if (hi is None or cap is None) else hi + cap
        else:
            reg = areas[p][3]
            hi = None if (hi is None or reg is None) else hi + reg
    return lo, hi, used, sids, conflict


def check_totals(d, db, aggs, byel, src, env=None):
    env = env if env is not None else os.environ
    """Bounds for every collated total from one source of unit readings (witness photos, or INEC's uploaded forms as read)."""
    gate = A.gate_ok(d)
    n = {"totals_checked": 0, "contradictions": 0, "published": 0, "held_until_gate": 0}
    report = []
    areas_cache, index_cache = {}, {}
    for g in aggs:
        el, level = g["election"], g["level"]
        units = byel.get(el, {})
        if not units:
            continue
        if el not in areas_cache:
            areas_cache[el] = unit_areas(db, el)
        areas = areas_cache[el]
        if el not in index_cache:
            ix = {}
            for p_, a_ in areas.items():
                st, lg, wd = _norm(a_[0]), _norm(a_[1]), _norm(a_[2])
                for k_ in (("national",), ("state", st), ("lga", st, lg), ("ward", st, lg, wd)):
                    ix.setdefault(k_, []).append(p_)
            index_cache[el] = ix
        key_ = {"national": ("national",), "state": ("state", _norm(g["state"])), "lga": ("lga", _norm(g["state"]), _norm(g["lga"])),
                "ward": ("ward", _norm(g["state"]), _norm(g["lga"]), _norm(g["ward"]))}.get(level)
        members = index_cache[el].get(key_, []) if key_ else []
        if not members:
            continue
        photographed = [p for p in members if p in units]
        if not photographed:
            continue
        parties = json.loads(g["parties"] or "{}")
        cols = [(m, METRICS[m], g[m]) for m in METRICS if g[m] is not None] + [("votes for " + p, p.upper(), v) for p, v in parties.items() if v is not None]
        for label, row, total in cols:
            n["totals_checked"] += 1
            lo, hi, used, sids, conflict = bounds(members, units, areas, row)
            area = {"national": "Nigeria", "state": g["state"], "lga": "%s, %s" % (g["lga"], g["state"]), "ward": "%s ward, %s, %s" % (g["ward"], g["lga"], g["state"])}.get(level, level)
            report.append({"election": el, "level": level, "area": area, "metric": label, "total": total, "lower_bound": lo, "upper_bound": hi,
                           "units_in_area": len(members), "units_with_forms_used": used, "units_left_out_readings_disagree": conflict, "version": g["version"]})
            why = None
            if total < lo:
                why = ("is lower than %s, the least that the %d %s in this area add up to on their own (votes are never negative, so the other %d unit(s) can only add)"
                       % (A.fmt(lo), used, src["forms"], len(members) - used))
            elif hi is not None and total > hi:
                why = ("is higher than %s, the most this area could hold: the largest possible readings of the %d %s plus the registered voters of the %d unit(s) without one, "
                       "taken from INEC's polling unit list" % (A.fmt(hi), used, src["forms"], len(members) - used))
            if not why:
                continue
            if gate:
                skip, cwhy = confirm_area(d, db, env, units, members, row, int(A.acfg(d, "collation").get("confirm_limit", 400)))
                hkey = "%s:%s:%s:%s:%s:%s:%s:%d%s" % (src["key"], el, level, g["state"], g["lga"], g["ward"], label, g["version"], ":rep" if "origin" in g.keys() else "")
                if skip is None:
                    A.hold(db, src["agent"], hkey, src["kind"], "collated %s total %s, %s, does not reconcile as read" % (level, area, label), "not confirmed: " + cwhy)
                    n["held_unconfirmed"] = n.get("held_unconfirmed", 0) + 1
                    continue
                if skip:
                    lo, hi, used, sids, conflict = bounds(members, units, areas, row, skip)
                    why = None
                    if total < lo:
                        why = ("is lower than %s, the least that the %d %s in this area add up to on their own (votes are never negative, so the other %d unit(s) can only add; "
                               "%s)" % (A.fmt(lo), used, src["forms"], len(members) - used, cwhy))
                    elif hi is not None and total > hi:
                        why = ("is higher than %s, the most this area could hold: the largest possible readings of the %d %s plus the registered voters of the %d unit(s) without one, "
                               "taken from INEC's polling unit list (%s)" % (A.fmt(hi), used, src["forms"], len(members) - used, cwhy))
                    if not why:
                        A.hold(db, src["agent"], hkey, src["kind"], "collated %s total %s, %s, does not reconcile as read" % (level, area, label),
                               "not confirmed: without the readings that could not be confirmed, the total is within the bounds")
                        n["held_unconfirmed"] = n.get("held_unconfirmed", 0) + 1
                        continue
            n["contradictions"] += 1
            key = "%s:%s:%s:%s:%s:%s:%s:%d%s" % (src["key"], el, level, g["state"], g["lga"], g["ward"], label, g["version"], ":rep" if "origin" in g.keys() else "")
            held_as = ("as %s" % g["origin"]) if "origin" in g.keys() else "as CivicLens holds it from INEC (version %d)" % g["version"]
            text = ("Collated %s total, %s (%s), %s: %s, %s. It %s. The total cannot be reconciled with those forms as read: either the total "
                    "or some of the forms differ from what was recorded. %s; %s."
                    % (level, area, el, label, A.fmt(total), held_as, why, src["read"], A.NOT_CAUSE))
            db.execute("INSERT OR IGNORE INTO collation_findings VALUES(?,?,?)", (key, json.dumps(sorted(set(sids))), inv.now()))
            if gate:
                n["published"] += A.publish(db, d, src["agent"], key, src["kind"], text)
            else:
                A.hold(db, src["agent"], key, src["kind"], text, "accuracy gate not passed"); n["held_until_gate"] += 1
    A.write_public(d, src["file"], {"generated_at": inv.now(), "method": __doc__.strip(), "source": src["forms"], "accuracy_gate_passed": gate, "areas": report})
    return n
