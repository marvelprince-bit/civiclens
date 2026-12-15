"""Agent `patterns`: the statistical and documentary patterns that election-forensics researchers (Mebane; Beber and Scacco; Klimek and colleagues), Testigo Digital
("repeated blocks", "capacity") and GroundWatch (Benford, rejected-ballot and register checks) look for, computed on unit-level figures.

Source of unit figures, in order: INEC's uploaded forms as read (tabulate.py), else the figures CivicLens holds from INEC (results.py).
Published as findings (arithmetic facts about INEC's own documents, after the AI gate when the figures are machine-read):
  * repeated blocks: two or more units whose every party figure is identical (at least 3 parties with votes and at least 50 votes); chance alone rarely
    produces this, but it can, so the line says so;
  * over capacity: ballots used above the unit's registered voters in INEC's own list.
Written to public/agents/patterns_<election>.json only, never as findings, because these tests have known false alarms (Mebane 2010; Deckert, Myagkov
and Ordeshook 2011): last-digit uniformity per state (chi-square), second-digit Benford per state, the turnout and vote-share histogram, and units whose
party share is far from the rest of their ward (more than 4 robust standard deviations).
"""
import json
import math

import agents as A
import ag_collation as COL
import ag_crosscheck as XC
import investigator as inv

BENFORD2 = [sum(math.log10(1 + 1.0 / (10 * k + d)) for k in range(1, 10)) for d in range(10)]


def chi2_sf(x, k):
    """Survival function of chi-square with k degrees of freedom (Wilson-Hilferty approximation; adequate for k = 9)."""
    if x <= 0:
        return 1.0
    z = ((x / k) ** (1 / 3.0) - (1 - 2.0 / (9 * k))) / math.sqrt(2.0 / (9 * k))
    return 0.5 * math.erfc(z / math.sqrt(2))


def unit_figures(db, election):
    """Unit figures from INEC: the figures loaded from INEC where held (exact), else INEC's uploaded form as machine-read, using only rows read in full.
    Returns (code -> figures, code -> source)."""
    out, src = {}, {}
    for (el, code), r in XC.latest_inec(db).items():
        if el == election:
            out[code] = XC.inec_values(r, r["parties"]); src[code] = "inec_figures"
    try:
        import tabulate as TB
        db.executescript(TB.TSCHEMA)
        for r in TB.tally(db, election):
            if r["pu_code"] not in out:
                out[r["pu_code"]] = {k: v for k, v in r["values"].items() if isinstance(v, int)}
                src[r["pu_code"]] = "machine_read"
    except Exception:
        pass
    return out, src


def patterns(d, db, env):
    gate = A.gate_ok(d)
    parties = (A.config(d).get("ai_reader") or {}).get("parties") or []
    elections = sorted({r[0] for r in db.execute("SELECT DISTINCT election FROM submissions")} | set(A.config(d).get("capture", {}).get("elections", {}) or {}) | {"pres2027"})
    n = {"published": 0, "held_until_gate": 0}
    for el in elections:
        figs, srcs = unit_figures(db, el)
        if len(figs) < 2:
            continue
        label = {"inec_figures": "figures CivicLens holds from INEC", "machine_read": "INEC's uploaded forms, machine-read"}
        src = " and ".join(sorted({label[x] for x in srcs.values()}))
        areas = COL.unit_areas(db, el)
        pset = sorted({k for v in figs.values() for k in v if k not in XC.MAP and (not parties or k in parties)})
        # repeated blocks
        blocks = {}
        for code, v in figs.items():
            if any(not isinstance(v.get(p), int) for p in pset):
                continue                                  # a row not read in full cannot be called identical
            vec = tuple(v.get(p) for p in pset)
            if sum(1 for x in vec if x) >= 3 and sum(vec) >= 50:
                blocks.setdefault(vec, []).append(code)
        rep = [sorted(c) for c in blocks.values() if len(c) >= 2]
        findings = []
        for codes in rep:
            v = figs[codes[0]]
            findings.append(("rep:%s:%s" % (el, "|".join(codes)), "repeated_figures",
                             "%s: %d polling units report identical figures for every party (%s): %s. Source: %s. Identical rows across units are rare by chance alone, "
                             "but can happen; %s." % (el, len(codes), ", ".join("%s %s" % (p, A.fmt(v.get(p) or 0)) for p in pset if v.get(p)), ", ".join(codes[:20]),
                                                     " and ".join(sorted({label[srcs[c]] for c in codes})), A.NOT_CAUSE), any(srcs[c] == "machine_read" for c in codes)))
        cap = []
        for code, v in figs.items():
            reg = areas.get(code, (None,) * 4)[3]
            used = v.get("TOTAL USED")
            if reg and isinstance(used, int) and used > reg:
                cap.append(code)
                findings.append(("cap:%s:%s:%d" % (el, code, used), "over_capacity",
                                 "Polling unit %s (%s): %s ballots used against %s registered voters in INEC's polling unit list. Source: %s; %s."
                                 % (code, el, A.fmt(used), A.fmt(reg), label[srcs[code]], A.NOT_CAUSE), srcs[code] == "machine_read"))
        for key, kind, text, machine in findings:
            if gate or not machine:
                n["published"] += A.publish(db, d, "patterns", key, kind, text)
            else:
                A.hold(db, "patterns", key, kind, text, "accuracy gate not passed"); n["held_until_gate"] += 1
        # statistics, public file only
        by_state = {}
        for code, v in figs.items():
            st = areas.get(code, ("unknown",))[0] or "unknown"
            by_state.setdefault(st, []).append(v)
        stats = {}
        for st, vs in by_state.items():
            last = [0] * 10; sec = [0] * 10
            for v in vs:
                for p in pset:
                    x = v.get(p)
                    if isinstance(x, int) and x >= 10:
                        last[x % 10] += 1
                        sec[int(str(x)[1])] += 1
            nl, ns = sum(last), sum(sec)
            stats[st] = {"units": len(vs),
                         "last_digit": {"counts": last, "chi2": round(sum((c - nl / 10) ** 2 / (nl / 10) for c in last), 2) if nl else None,
                                        "p_value": round(chi2_sf(sum((c - nl / 10) ** 2 / (nl / 10) for c in last), 9), 4) if nl >= 50 else None},
                         "second_digit_benford": {"counts": sec, "chi2": round(sum((c - ns * e) ** 2 / (ns * e) for c, e in zip(sec, BENFORD2)), 2) if ns else None,
                                                  "p_value": round(chi2_sf(sum((c - ns * e) ** 2 / (ns * e) for c, e in zip(sec, BENFORD2)), 9), 4) if ns >= 50 else None}}
        hist = {}
        top = max(pset, key=lambda p: sum((v.get(p) or 0) for v in figs.values())) if pset else None
        out_units = []
        for code, v in figs.items():
            reg = areas.get(code, (None,) * 4)[3]
            used, valid = v.get("TOTAL USED"), v.get("TOTAL VALID VOTES")
            if top and reg and isinstance(used, int) and isinstance(valid, int) and valid > 0:
                key = "%d,%d" % (min(20, int(20 * used / reg)), min(20, int(20 * (v.get(top) or 0) / valid)))
                hist[key] = hist.get(key, 0) + 1
        wards = {}
        for code, v in figs.items():
            valid = v.get("TOTAL VALID VOTES")
            if top and isinstance(valid, int) and valid >= 20:
                wards.setdefault(areas.get(code, ("", "", "?"))[:3], []).append((code, (v.get(top) or 0) / valid))
        for w, xs in wards.items():
            if len(xs) < 6:
                continue
            vals = sorted(x for _, x in xs)
            med = vals[len(vals) // 2]
            mad = sorted(abs(x - med) for x in vals)[len(vals) // 2] * 1.4826 or 0.02
            out_units += [{"pu_code": c, "share": round(x, 3), "ward_median": round(med, 3), "robust_z": round((x - med) / mad, 1)} for c, x in xs if abs(x - med) / mad > 4]
        A.write_public(d, "patterns_%s.json" % el, {"generated_at": inv.now(), "source": src, "units": len(figs), "parties": pset, "repeated_blocks": rep, "over_capacity": cap,
                                                     "by_state": stats, "turnout_share_histogram": {"party": top, "cells": hist, "bins": "turnout x 20, share x 20"},
                                                     "ward_outliers": out_units,
                                                     "caution": "Digit and distribution tests have known false alarms and are not evidence on their own (Mebane 2010; Deckert, Myagkov and Ordeshook 2011)."})
    return n
