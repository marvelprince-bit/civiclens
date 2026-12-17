"""Agent `sheets`: collation sheets (EC8B ward, EC8C local government, EC8D state, EC8E declaration) photographed at collation centres by party agents, observers,
journalists or voters, checked against what lies beneath them. INEC said in November 2026 that it will not publish these forms on its results portal in 2027,
so a photo taken in the collation centre is the only public record of what each sheet said.

For every photographed sheet (machine-read after the accuracy gate; every cell a finding uses confirmed by models outside the reading):
  1  against the polling-unit forms in its area: the sheet's total for a party cannot be below what the unit forms CivicLens holds for that area add up to on
     their own (witness and agent photos, and forms INEC uploaded, as read), nor above the most the area could hold (those forms' highest readings plus the
     registered voters of units without a form);
  2  against INEC's published collated total for the same area and level, cell by cell, proven with digit ranges;
  3  against the sheets one level down (wards inside a local government, local governments inside a state, states for the declaration): their sum bounds it
     the same way; once every lower sheet is photographed the bounds meet;
  4  two photos of the same sheet that show different figures.
Areas are matched by INEC's codes (state/LGA/ward), never by names. Also writes public/agents/agents_by_party.json: how many photos accredited agents of each
party sent, by election and form, so anyone can see the channel is used by every party, and on what terms (the same for all).
"""
import json

import addup
import agents as A
import ag_collation as COL
import ag_crosscheck as XC
import investigator as inv

LEVEL = {"EC8B": "ward", "EC8C": "lga", "EC8D": "state", "EC8E": "national"}
CHILD = {"EC8C": "EC8B", "EC8D": "EC8C", "EC8E": "EC8D"}
PARTS = {"EC8B": 3, "EC8C": 2, "EC8D": 1, "EC8E": 0}
NAME = {"EC8B": "ward", "EC8C": "local government", "EC8D": "state", "EC8E": "national"}


def code(c):
    if c == "NG":
        return ()
    try:
        return tuple(int(x) for x in str(c).split("/"))
    except ValueError:
        return None


def inside(unit, area):
    u, a = code(unit), code(area)
    return u is not None and a is not None and u[:len(a)] == a


def _interval(v):
    return addup.parse(v)


def _contradiction(sheet_v, lo, hi):
    s_lo, s_hi = _interval(sheet_v)
    if s_hi is not None and s_hi < lo:
        return "below", s_hi
    if hi is not None and s_lo > hi:
        return "above", s_lo
    return None, None


def _names(areas, area):
    from collections import Counter
    m = [a for c, a in areas.items() if inside(c, area)]
    if not m:
        return None
    return Counter((a[0], a[1], a[2]) for a in m).most_common(1)[0][0]


def _agg_for(aggs, el, ft, names):
    lvl = LEVEL[ft]
    st, lga, ward = names if names else ("", "", "")
    n = lambda x: " ".join(str(x or "").upper().split())
    for g in aggs or []:
        if g["election"] != el or g["level"] != lvl:
            continue
        if lvl == "national" or (n(g["state"]) == n(st) and (lvl == "state" or (n(g["lga"]) == n(lga) and (lvl == "lga" or n(g["ward"]) == n(ward))))):
            return g
    return None


def _publish(db, d, gate, key, kind, text, n):
    if gate:
        n["published"] += A.publish(db, d, "sheets", key, kind, text)
    else:
        A.hold(db, "sheets", key, kind, text, "accuracy gate not passed"); n["held_until_gate"] += 1


def sheets(d, db, env):
    gate = A.gate_ok(d)
    S = A.sheet_readings(db)
    n = {"sheets": len(S), "published": 0, "held_until_gate": 0, "held_unconfirmed": 0}
    agents_by_party(d, db)
    if not S:
        return n
    units = {}
    for r in A.readings(db):
        units.setdefault(r["election"], {}).setdefault(r["pu_code"], []).append(r)
    try:
        import tabulate as TB
        db.executescript(TB.TSCHEMA)
        for r in TB.tally(db):
            units.setdefault(r["election"], {}).setdefault(r["pu_code"], []).append(r)
    except Exception:
        pass
    aggs = COL.latest_aggs(db)
    cache = {}
    cap = int(A.acfg(d, "sheets").get("confirm_limit", 400))
    for r in S:
        el, ft, area, sha = r["election"], r["form_type"], r["pu_code"], r["sha"]
        if el not in cache:
            cache[el] = COL.unit_areas(db, el)
        areas = dict(cache[el])
        U = units.get(el, {})
        for c in U:
            areas.setdefault(c, ("", "", "", None))
        members = [c for c in areas if inside(c, area)]
        doc = __import__("autoread").describe(ft, area, el, sha, r.get("capacity"), r.get("how_seen"))
        rows = [k for k, v in r["values"].items() if v is not None]
        # 1 against the polling-unit forms
        for row in rows:
            lo, hi, used, sids, _ = COL.bounds(members, U, areas, row)
            if not used:
                continue
            side, sv = _contradiction(r["values"][row], lo, hi)
            if not side:
                continue
            key = "cs:units:%d:%s:%s" % (r["submission_id"], sha[:16], row)
            if gate:
                ok, why = A.confirm(d, db, env, sha, {row: r["values"][row]}, r["models"])
                skip, cwhy = COL.confirm_area(d, db, env, U, members, row, cap) if ok else (None, why)
                if skip is None:
                    A.hold(db, "sheets", key, "collation_sheet_vs_units", doc, "not confirmed: " + cwhy); n["held_unconfirmed"] += 1; continue
                lo, hi, used, sids, _ = COL.bounds(members, U, areas, row, skip)
                side, sv = _contradiction(r["values"][row], lo, hi)
                if not side or not used:
                    A.hold(db, "sheets", key, "collation_sheet_vs_units", doc, "not confirmed once unconfirmed readings are left out"); n["held_unconfirmed"] += 1; continue
            what = (("shows at most %s for %s, but the %d polling-unit result form(s) CivicLens holds for this area add up to at least %s on their own (votes are never negative, "
                     "so the area's other units can only add)") % (A.fmt(sv), row, used, A.fmt(lo)) if side == "below" else
                    ("shows at least %s for %s, more than the most this area could hold: %s (the highest readings of the %d polling-unit forms held plus the registered voters "
                     "of the area's units without one, from INEC's list)") % (A.fmt(sv), row, A.fmt(hi), used))
            _publish(db, d, gate, key, "collation_sheet_vs_units",
                     "%s %s. Unit forms include witness and party agents' photos and forms INEC uploaded, as read by independent AI models; %s." % (doc, what, A.NOT_CAUSE), n)
        # 2 against INEC's published total
        g = _agg_for(aggs, el, ft, _names(areas, area) if ft != "EC8E" else None)
        if g:
            iv = {COL.METRICS[m]: g[m] for m in COL.METRICS if g[m] is not None}
            iv.update({p.upper(): v for p, v in json.loads(g["parties"] or "{}").items()})
            ds, total = XC.diffs(r["values"], iv)
            if ds and gate:
                ds, why = XC.confirm_diffs(d, db, env, ds, [(sha, 0, r["models"])])
                if not ds:
                    A.hold(db, "sheets", "cs:inec:%d:%d" % (r["submission_id"], g["version"]), "collation_sheet_vs_inec", doc, "not confirmed: " + why)
                    n["held_unconfirmed"] += 1
            if ds:
                _publish(db, d, gate, "cs:inec:%d:%d" % (r["submission_id"], g["version"]), "collation_sheet_vs_inec",
                         "%s and the collated total CivicLens holds from INEC for the same area (version %d) differ in %d place(s): %s (sheet against INEC's figure). Each difference "
                         "holds for every possible value of any unclear digit; the sheet was machine-read by independent AI models (%s); %s."
                         % (doc, g["version"], len(ds), "; ".join("%s %s against %s" % (k, A.fmt(x), A.fmt(y)) for k, x, y in ds), ", ".join(r["models"]), A.NOT_CAUSE), n)
        # 3 against the sheets one level down
        if ft in CHILD:
            kids = [k for k in S if k["form_type"] == CHILD[ft] and k["election"] == el and inside(k["pu_code"], area)]
            expected = {tuple(code(c)[:PARTS[CHILD[ft]]]) for c in members if code(c) is not None and len(code(c)) >= PARTS[CHILD[ft]]}
            byarea = {}
            for k in kids:
                byarea.setdefault(code(k["pu_code"]), []).append(k)
            for row in rows:
                lo, hi, have = 0, 0, 0
                for ca, ks in byarea.items():
                    rg = COL.unit_ranges(ks, row)
                    if rg is None:
                        hi = None; continue
                    lo += rg[0]; have += 1
                    hi = None if (hi is None or rg[1] is None) else hi + rg[1]
                if not have:
                    continue
                if not expected or set(byarea) < expected:
                    hi = None
                side, sv = _contradiction(r["values"][row], lo, hi)
                if not side:
                    continue
                key = "cs:child:%d:%s:%s" % (r["submission_id"], sha[:16], row)
                if gate:
                    ok, why = A.confirm(d, db, env, sha, {row: r["values"][row]}, r["models"])
                    for ks in byarea.values():
                        for k in ks:
                            if ok:
                                ok, why = A.confirm(d, db, env, k["sha"], {row: k["values"].get(row)}, k["models"])
                    if not ok:
                        A.hold(db, "sheets", key, "collation_sheet_vs_lower_sheets", doc, "not confirmed: " + why); n["held_unconfirmed"] += 1; continue
                lower = {"EC8B": "ward", "EC8C": "local government", "EC8D": "state"}[CHILD[ft]]
                what = ("shows at most %s for %s, but the %d %s collation sheet(s) photographed inside this area add up to at least %s" % (A.fmt(sv), row, have, lower, A.fmt(lo))
                        if side == "below" else "shows at least %s for %s, more than the %s that all %d %s collation sheets inside this area add up to" % (A.fmt(sv), row, A.fmt(hi), have, lower))
                _publish(db, d, gate, key, "collation_sheet_vs_lower_sheets", "%s %s. All sheets machine-read by independent AI models; %s." % (doc, what, A.NOT_CAUSE), n)
    # 4 two photos of the same sheet
    by = {}
    for r in S:
        by.setdefault((r["election"], r["form_type"], code(r["pu_code"])), []).append(r)
    for rs in by.values():
        rs = sorted(rs, key=lambda x: x["submission_id"])
        for i in range(len(rs)):
            for j in range(i + 1, len(rs)):
                a, b = rs[i], rs[j]
                if a["sha"] == b["sha"]:
                    continue
                ds, _ = XC.diffs(a["values"], b["values"])
                if ds and gate:
                    ds, why = XC.confirm_diffs(d, db, env, ds, [(a["sha"], 0, a["models"]), (b["sha"], 1, b["models"])])
                if not ds:
                    continue
                _publish(db, d, gate, "cs:pair:%d:%d" % (a["submission_id"], b["submission_id"]), "collation_sheets_differ",
                         "Two photos of the %s collation sheet (%s) for %s (%s), fingerprints %s and %s, show different figures in %d place(s): %s. Each difference holds for every "
                         "possible value of any unclear digit; machine-read by independent AI models. Two different sheets, or a correction at the centre, can explain it; %s."
                         % (NAME[a["form_type"]], a["form_type"], a["pu_code"], a["election"], a["sha"][:16], b["sha"][:16], len(ds),
                            "; ".join("%s %s against %s" % (k, A.fmt(x), A.fmt(y)) for k, x, y in ds), A.NOT_CAUSE), n)
    return n


def agents_by_party(d, db):
    rows = db.execute("SELECT s.election, m.form_type, m.party, COUNT(*) FROM capture_meta m JOIN submissions s ON s.id=m.submission_id "
                      "WHERE m.capacity='party_agent' GROUP BY s.election, m.form_type, m.party").fetchall()
    out = {}
    for el, ft, party, k in rows:
        out.setdefault(el, {}).setdefault(ft, {})[party] = k
    other = {cap: k for cap, k in db.execute("SELECT capacity, COUNT(*) FROM capture_meta GROUP BY capacity")}
    A.write_public(d, "agents_by_party.json", {"generated_at": inv.now(), "terms": "Accredited agents of every registered party may send photos on the same terms; "
                   "their photos are read and checked exactly like everyone else's. A party's name is never attached to a published finding.",
                   "party_agent_photos": out, "all_photos_by_capacity": other})
