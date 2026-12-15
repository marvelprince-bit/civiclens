#!/usr/bin/env python3
"""CivicLens live numbers 0.1: the counts people watch, as one small file the site page reads every 30 seconds.

    python live.py snapshot DIR                      write public/live.json now
    python live.py watch DIR [--every 60] [--folder SAVED_FILES] [--election NAME] [--build]

What goes in: only numbers that come from documents INEC published and that were loaded here. Nothing is estimated, projected or called.
Party figures are always listed alphabetically and are plain sums of the unit forms loaded so far, next to how many units that is.
Every number carries the time it was taken. 'Live' means as fresh as the last time documents were loaded: the page says how old the file is
and warns when it is old. watch repeats the loading and the snapshot; with --folder it also loads any new files saved there (ward files
saved from your browser) and with --build it rebuilds the site each round.
"""
import argparse
import hashlib
import json
import os
import sys
import time
from collections import Counter

import investigator as inv
import results as R

SUMS = ("registered", "accredited", "valid", "rejected", "votes_cast")
CONFIRMED = ("inec", "inec-form-confirmed")


def _hour(ts):
    return (ts or "")[:13].replace("T", " ") + ":00" if ts else None


def _pct(a, b):
    return round(100.0 * a / b, 2) if b else None


def analyse(us, listed=None, ai_units=0):
    """Plain arithmetic on the confirmed forms loaded so far: each party's share of valid votes, the gap between the two highest, turnout, rejected share, coverage.
    Nothing is projected. Units differ in size and arrive in no set order, so the shares and the gap can move as more forms load. Coverage is always returned beside them."""
    pt = Counter()
    den = 0
    for u in us:
        pv = {p: v for p, v in (u["parties"] or {}).items() if v is not None}
        if pv:
            den += u["valid"] if u.get("valid") is not None else sum(pv.values())
        for p, v in pv.items():
            pt[p] += v
    ranked = sorted(pt.items(), key=lambda x: (-x[1], x[0]))
    shares = [{"party": p, "votes": v, "share_of_valid_percent": _pct(v, den)} for p, v in ranked]
    lead = None
    if len(ranked) >= 2:
        (p1, v1), (p2, v2) = ranked[0], ranked[1]
        lead = {"highest": p1, "second": p2, "votes": v1 - v2, "points": None if not den else round(100.0 * (v1 - v2) / den, 2), "tie": v1 == v2}
    both = [u for u in us if u.get("registered") and u.get("votes_cast") is not None]
    rj = [u for u in us if u.get("votes_cast") and u.get("rejected") is not None]
    cov = {"units_confirmed": len(us), "units_read_by_ai_unconfirmed": ai_units, "units_listed": listed or None,
           "confirmed_percent_of_listed": _pct(len(us), listed) if listed else None}
    return {"valid_votes_behind_shares": den, "shares_ranked": shares, "lead": lead,
            "turnout_percent": _pct(sum(u["votes_cast"] for u in both), sum(u["registered"] for u in both)), "units_behind_turnout": len(both),
            "rejected_percent_of_votes_cast": _pct(sum(u["rejected"] for u in rj), sum(u["votes_cast"] for u in rj)), "coverage": cov}


def by_area(us, key="state"):
    groups = {}
    for u in us:
        groups.setdefault(u[key] or "unknown", []).append(u)
    out = []
    for name in sorted(groups):
        a = analyse(groups[name])
        out.append({"area": name, "units": len(groups[name]), "valid_votes": a["valid_votes_behind_shares"], "highest": (a["shares_ranked"][0] if a["shares_ranked"] else None),
                    "second": (a["shares_ranked"][1] if len(a["shares_ranked"]) > 1 else None), "lead": a["lead"]})
    return out


HISTORY_KEEP = 400


def _history(d, snap):
    """Append-only record of how the totals moved, one line each time the numbers change, so the trend can be drawn and anyone can see how it got here."""
    p = os.path.join(d, "public", "live_history.jsonl")
    last = {}
    if os.path.exists(p):
        with open(p, encoding="utf-8") as fh:
            for line in fh:
                try:
                    x = json.loads(line)
                    last[x["election"]] = x
                except ValueError:
                    pass
    new = []
    for el, e in snap["elections"].items():
        a = (e.get("results") or {}).get("analysis")
        if not a or not a["shares_ranked"]:
            continue
        row = {"t": snap["generated_at"], "election": el, "units": a["coverage"]["units_confirmed"], "valid": a["valid_votes_behind_shares"], "parties": {x["party"]: x["votes"] for x in a["shares_ranked"]}}
        prev = last.get(el)
        if not prev or (prev["units"], prev["valid"], prev["parties"]) != (row["units"], row["valid"], row["parties"]):
            new.append(row)
    if new:
        os.makedirs(os.path.dirname(p), exist_ok=True)
        with open(p, "a", encoding="utf-8", newline="\n") as fh:
            for r in new:
                fh.write(json.dumps(r, sort_keys=True) + "\n")
    rows = []
    if os.path.exists(p):
        with open(p, encoding="utf-8") as fh:
            rows = [json.loads(x) for x in fh if x.strip()]
    out = {}
    for r in rows:
        out.setdefault(r["election"], []).append(r)
    return {k: v[-HISTORY_KEEP:] for k, v in out.items()}


def snapshot(d, now=None):
    now = now or inv.now()
    out = {"generated_at": now, "elections": {}, "site": {}}
    try:
        import irev
        forms = irev.read_forms(d)
    except Exception:
        forms = {}
    res = R.read_all(d)
    for el in sorted(set(forms) | set(res)):
        e = {}
        f = forms.get(el)
        if f:
            us = f["units"]
            ups = sorted(u["uploaded_at"] for u in us if u["uploaded_at"])
            hrs = Counter(_hour(t) for t in ups)
            e["forms"] = {"units_listed": len(us), "with_form": sum(1 for u in us if u["form_url"]), "copies_kept": sum(1 for u in us if u["form_sha256"]),
                          "first_upload": ups[0] if ups else None, "latest_upload": ups[-1] if ups else None,
                          "uploads_by_hour": [{"hour": h, "forms": n} for h, n in sorted(hrs.items())][-48:],
                          "units_with_new_version": len(f["changed"]), "same_link_groups": len(f["checks"]["same_link"]),
                          "same_file_groups": len(f["checks"]["same_file"]), "same_document_groups": len(f["checks"]["same_doc"]),
                          "link_pattern_differences": len(f["checks"]["pattern"]), "ward_files_loaded": f["files"]}
        r = res.get(el)
        if r:
            live_units = [u for u in r["units"] if not u["withdrawn"]]
            us = [u for u in live_units if (u.get("source") or "inec") in CONFIRMED]
            ai = [u for u in live_units if u.get("source") == "inec-form-ai"]
            skipped = len(r["units"]) - len(us) - len(ai)
            sums = {k: sum(u[k] for u in us if u.get(k) is not None) for k in SUMS}
            cnt = {k: sum(1 for u in us if u.get(k) is not None) for k in SUMS}
            pt = Counter()
            for u in us:
                for p, v in (u["parties"] or {}).items():
                    pt[p] += v
            differs = sum(1 for u in us if u["status"] == "differs")
            e["results"] = {"units_with_figures": len(us), "units_not_counted_here": skipped, "totals": sums, "units_in_each_total": cnt,
                            "parties_alphabetical": [{"party": p, "votes": pt[p]} for p in sorted(pt)],
                            "units_whose_figures_do_not_add_up_as_printed": differs, "units_with_changed_figures": len(r["history"]),
                            "latest_seen": max((u["seen_at"] for u in us), default=None)}
            listed = (f or {}).get("units_listed") if f else None
            e["results"]["analysis"] = analyse(us, listed, len(ai))
            e["results"]["by_state"] = by_area(us, "state")
            if ai:
                apt = Counter()
                for u in ai:
                    for p, v in (u["parties"] or {}).items():
                        apt[p] += v
                e["results"]["read_by_ai_awaiting_confirmation"] = {"units": len(ai), "totals": {k: sum(u[k] for u in ai if u.get(k) is not None) for k in SUMS},
                                                                      "parties_alphabetical": [{"party": p, "votes": apt[p]} for p in sorted(apt)]}
        out["elections"][el] = e
    try:
        import others
        by = {}
        for r in others.read(d):
            by.setdefault(r["election"], []).append(r)
        for el, rs in by.items():
            e = out["elections"].setdefault(el, {})
            srcs = {}
            for r in rs:
                x = srcs.setdefault(r["source_name"], {"name": r["source_name"], "type": others.TYPES.get(r["source_type"], "Other"), "url": r["source_url"], "figures": 0, "latest_as_of": ""})
                x["figures"] += 1
                x["url"] = x["url"] or r["source_url"]
                x["latest_as_of"] = max(x["latest_as_of"], r["as_of"] or "")
            top = [r for r in rs if r["level"] in ("national", "state")][:60]
            e["reported_by_others"] = {"sources": sorted(srcs.values(), key=lambda x: x["name"].lower()), "figures_held": len(rs),
                "headline_figures": [{"source": r["source_name"], "level": r["level"], "place": r["state"] or "national", "metric": r["metric"], "party": r["party"], "value": r["value"],
                                      "as_of": r["as_of"], "inec_loaded": r["inec"], "inec_units": r["inec_units"]} for r in top]}
    except Exception:
        pass
    try:
        import disc
        import reader
        import chain
        ds = disc.read(d)
        for el in set(x["election"] for x in ds):
            xs = [x for x in ds if x["election"] == el]
            e = out["elections"].setdefault(el, {})
            kinds = Counter(x["kind"] for x in xs if x["status"] == "open")
            e["discrepancy_log"] = {"open": sum(kinds.values()), "cleared": sum(1 for x in xs if x["status"] == "cleared"), "established_open": sum(1 for x in xs if x["status"] == "open" and x["level"] == "Established"),
                                    "preliminary_open": sum(1 for x in xs if x["status"] == "open" and x["level"] == "Preliminary"), "open_by_kind": {disc.KINDS[k]: n for k, n in sorted(kinds.items())}}
        db = reader.open_db(d)
        try:
            for el in [r[0] for r in db.execute("SELECT DISTINCT election FROM form_status").fetchall()]:
                e = out["elections"].setdefault(el, {})
                e["form_reading"] = {"states": {r["reading"]: r["n"] for r in db.execute("SELECT reading, COUNT(*) n FROM form_status WHERE election=? GROUP BY reading", (el,)).fetchall()}, **reader.error_rate(db, el)}
            ch = chain.table(d, db)
            for el in set(r["election"] for r in ch):
                rs = [r for r in ch if r["election"] == el]
                out["elections"].setdefault(el, {})["chain"] = dict(sorted(Counter(r["status"] for r in rs).items()))
        finally:
            db.close()
    except Exception:
        pass
    try:
        if (inv.load_config(d).get("suspicions") or {}).get("public_counts", True):
            import suspect
            out["site"]["private_leads_by_status"] = suspect.counts(d)
            out["site"]["flag_numbers"] = suspect.numbers(d)
    except Exception:
        pass
    pub = os.path.join(d, "public")
    lp = os.path.join(pub, "changelog.jsonl")
    if os.path.exists(lp):
        with open(lp, "rb") as fh:
            lines = [x for x in fh.read().splitlines() if x.strip()]
        out["site"]["history_entries"] = len(lines)
        out["site"]["history_head_sha256"] = hashlib.sha256(lines[-1]).hexdigest() if lines else None
    try:
        import intake
        out["site"]["public_evidence_records"] = len(intake.read_published(d))
    except Exception:
        pass
    try:
        import press
        out["site"]["press_items"] = sum(1 for x in press.read(d) if x["status"] == "posted")
    except Exception:
        pass
    try:
        import triage
        s = triage.read_summary(d)
        out["site"]["other_pages_kept"] = sum(1 for x in s["rows"] if x["decision"] == "keep")
        out["site"]["other_pages_left"] = sum(1 for x in s["rows"] if x["decision"] == "left")
    except Exception:
        pass
    return out


def write(d, now=None):
    snap = snapshot(d, now)
    os.makedirs(os.path.join(d, "public"), exist_ok=True)
    snap["history"] = _history(d, snap)
    p = os.path.join(d, "public", "live.json")
    tmp = p + ".tmp"
    with open(tmp, "w", encoding="utf-8", newline="\n") as fh:
        json.dump(snap, fh, indent=1, ensure_ascii=False)
    os.replace(tmp, p)
    return snap


def watch(d, every=60, folder=None, election=None, build=False, rounds=None):
    n = 0
    while rounds is None or n < rounds:
        n += 1
        try:
            if folder and os.path.isdir(folder):
                import irev
                irev.ingest(d, [folder], election=election)
            try:
                import disc
                disc.refresh(d)
            except Exception as e:
                print("discrepancy rules not run: %s" % e, flush=True)
            write(d)
            if build:
                import civiclens_site
                civiclens_site.build(d)
                write(d)
            print("%s snapshot written" % inv.now(), flush=True)
        except SystemExit as e:
            print("not done: %s" % e, flush=True)
        except Exception as e:
            print("not done: %s" % e, flush=True)
        if rounds is None or n < rounds:
            time.sleep(every)


def main(argv=None):
    ap = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    sub = ap.add_subparsers(dest="cmd", required=True)
    s = sub.add_parser("snapshot"); s.add_argument("dir")
    w = sub.add_parser("watch"); w.add_argument("dir"); w.add_argument("--every", type=int, default=60)
    w.add_argument("--folder"); w.add_argument("--election"); w.add_argument("--build", action="store_true")
    a = ap.parse_args(argv)
    if a.cmd == "snapshot":
        print(json.dumps(write(a.dir), indent=1)[:2000])
    else:
        try:
            watch(a.dir, max(10, a.every), a.folder, a.election, a.build)
        except KeyboardInterrupt:
            pass
    return 0


if __name__ == "__main__":
    sys.exit(main())
