#!/usr/bin/env python3
"""Automatic reading check with no human reference set.

    py autocheck.py WORKSPACE run FOLDER [--size 300] [--workers 8]     read a folder of EC8A images (png, jpg, webp)
    py autocheck.py WORKSPACE run --election pres2023 [--size 300]      read forms from the irev archive

What it measures (all by machine, nothing typed by a person):
  agreement      cells where both readers, reading blind, wrote the same figure, out of all cells
  fully read     forms where every cell was decided with no unreadable digit
  arithmetic     the form's own sums (party votes = total valid, valid + rejected = total used, used <= accredited <= registered), checked on the decided figures
  failing forms  forms where a sum is proven wrong. A misreading usually breaks a sum, so a high rate means the readers are the likelier cause

What it can NOT show: that agreement means correct. Two models can make the same mistake, and a form that really is wrong looks the same as a form that was misread.
So this is a weaker signal than the human reference test (refset.py), and it is recorded separately in ai_autocheck.json.
It switches the accuracy gate on only if the setting ai_reader.gate_accepts_autocheck is true (default false); see ai_reader.gate_status.
Thresholds: ai_reader.autocheck {min_forms 100, min_cell_agreement 0.98, min_fully_read_forms 0.9, max_failing_form_rate 0.1}.
"""
import argparse
import json
import os
import sys
import time

import ai_reader as AI
import autoread as AR

DEFAULTS = {"min_forms": 100, "min_cell_agreement": 0.98, "min_fully_read_forms": 0.9, "max_failing_form_rate": 0.10}
from formvision import EXTS


def thresholds(cfg):
    t = dict(DEFAULTS)
    t.update(cfg.get("autocheck") or {})
    return t


def from_folder(folder, size):
    out = []
    for nm in sorted(os.listdir(folder)):
        if os.path.splitext(nm)[1].lower() in EXTS:
            out.append((nm, os.path.join(folder, nm)))
    return _spread(out, size)


def from_archive(d, election, size):
    import investigator as inv
    db = inv.open_db(d)
    try:
        rows = db.execute("SELECT pu_code, version, form_sha256 FROM irev_forms WHERE election=? AND form_sha256 IS NOT NULL", (election,)).fetchall()
    finally:
        db.close()
    od, out = os.path.join(d, "archive", "objects"), []
    for r in rows:
        p = next((os.path.join(od, r[2] + e) for e in EXTS if os.path.exists(os.path.join(od, r[2] + e))), None)
        if p:
            out.append(("%s|%s" % (r[0], r[1]), p))
    return _spread(out, size)


def _spread(items, size):
    """Even spread over the sorted list, so the sample is fixed by the list and not chosen by anyone."""
    if size and len(items) > size:
        step = len(items) / float(size)
        items = [items[int(i * step)] for i in range(size)]
    return items


def _mime(path):
    return {".jpg": "image/jpeg", ".jpeg": "image/jpeg", ".png": "image/png"}.get(os.path.splitext(path)[1].lower(), "application/octet-stream")


def summarize(per_form, failed, cfg):
    cells = agree = unread = 0
    fully = failing = 0
    chk = {"passes": 0, "fails": 0, "undetermined": 0}
    for f in per_form:
        cells += f["cells"]; agree += f["agree"]; unread += f["unread"]
        fully += 1 if f["unread"] == 0 else 0
        failing += 1 if f["fails"] else 0
        for k in chk:
            chk[k] += f[k]
    n = len(per_form)
    t = thresholds(cfg)
    m = {"forms_read": n, "forms_failed": len(failed), "cells": cells,
         "cell_agreement": round(agree / cells, 5) if cells else None,
         "fully_read_forms": round(fully / n, 5) if n else None,
         "failing_form_rate": round(failing / n, 5) if n else None, "checks": chk}
    ok = (n >= t["min_forms"] and not failed_too_many(failed, n) and m["cell_agreement"] is not None and m["cell_agreement"] >= t["min_cell_agreement"]
          and m["fully_read_forms"] >= t["min_fully_read_forms"] and m["failing_form_rate"] <= t["max_failing_form_rate"])
    return m, ok, t


def failed_too_many(failed, n):
    return len(failed) > 0.1 * max(1, n + len(failed))      # forms the AI could not read at all count against it


def run(d, items, cfg, env=None, workers=8):
    import investigator as inv
    if cfg != (inv.load_config(d).get("ai_reader") or {}):
        raise ValueError("Automatic check settings must match the workspace reader")
    parties = cfg.get("parties") or AR.DEFAULT_PARTIES
    task = AR.task_for(parties)
    per, failed, models = [], [], set()

    def work(it):
        data = open(it[1], "rb").read()
        return AI.run(data, _mime(it[1]), task, dict(cfg, backups=[], _data=d), env, table_checks=False, detail_rows=AR.DETAIL_ROWS(parties) if cfg.get("read_form_details", True) else None)       # the same question as in real use

    for it, rec, err in AI.parallel(items, work, workers):
        if err is None and not AI.primary_record(rec, cfg):
            err = ValueError("unapproved reader")
        if err is not None:
            failed.append({"form": it[0], "error": str(err)[:200]}); continue
        models |= set(AR.models_of(rec))
        a, b = rec["readers"][0]["values"], rec["readers"][1]["values"]
        agree = sum(1 for k in a if a[k] is not None and a[k] == b.get(k))
        unread = rec["not_fully_read"]
        ch = AR.checks(rec["values"], parties)
        st = {s: sum(1 for c in ch if c["status"] == s) for s in ("passes", "fails", "undetermined")}
        per.append({"form": it[0], "image_sha256": rec["image_sha256"], "cells": rec["cells"], "agree": agree, "unread": unread, "unread_by_model": {x["model"]: sum(1 for v in x["values"].values() if v is None or isinstance(v, str)) for x in rec["readers"]}, "sample": {k: [a[k], b.get(k)] for k in list(a)[:8]}, **st,
                    "failed_checks": [c["check"] for c in ch if c["status"] == "fails"]})
    m, ok, t = summarize(per, failed, cfg)
    out = {"basis": "agreement between two blind AI readers plus the form's own arithmetic; no human reference", "passed": ok, "thresholds": t, "measured": m,
           "configured_models": sorted(AI.configured_models(d) or models), "models_used": sorted(models), "forms_failed": failed[:50], "per_form": per,
           "measured_at": time.strftime("%Y-%m-%dT%H:%M:%SZ", time.gmtime()),
           "limits": "agreement is not correctness: two models can share a mistake, and a form that is really wrong looks like a misread one"}
    json.dump(out, open(os.path.join(d, "ai_autocheck.json"), "w"), indent=1, default=str)
    return out


def status(d):
    """The autocheck result, void if the configured models are not the ones that were checked."""
    p = os.path.join(d, "ai_autocheck.json")
    if not os.path.exists(p):
        return {"passed": False, "reason": "no automatic check has been run"}
    g = json.load(open(p))
    cur, cert = AI.configured_models(d), set(g.get("configured_models") or [])
    if g.get("passed") and cur is not None and cur != cert:
        return dict(g, passed=False, voided=True, reason="the models changed since the automatic check; run it again")
    return g


def probe(d, env=None):
    """One tiny text request to each configured reader and the arbiter. Says which provider answers and which is refused, and why. Never prints a key."""
    import investigator as inv
    import providers as PV
    cfg = inv.load_config(d).get("ai_reader") or {}
    env = os.environ if env is None else env
    rows, seen = [], set()
    for c in AI.form_readers(cfg) + ([cfg["arbiter"]] if cfg.get("arbiter") else []) + list(cfg.get("backups") or []) + list(cfg.get("rereaders") or []):
        if (c.get("name"), c.get("model")) not in seen:
            seen.add((c.get("name"), c.get("model"))); rows.append(c)
    bad = 0
    for c in rows:
        p = PV.Provider(c, env)
        why = p.usable(0)
        if why:
            print("%-8s %-28s NOT USABLE: %s" % (p.name, p.model, why)); bad += 1; continue
        try:
            t, _, _ = p.call(None, None, "Reply with the single word OK.", max_tokens=20)
            print("%-8s %-28s works (answered %r)" % (p.name, p.model, t.strip()[:20]))
        except Exception as e:
            print("%-8s %-28s FAILED: %s" % (p.name, p.model, str(e)[:260])); bad += 1
    return 1 if bad else 0


def main(argv=None):
    ap = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    ap.add_argument("workspace")
    s = ap.add_subparsers(dest="cmd", required=True)
    r = s.add_parser("run"); r.add_argument("folder", nargs="?"); r.add_argument("--election"); r.add_argument("--size", type=int, default=300); r.add_argument("--workers", type=int, default=8)
    s.add_parser("status")
    s.add_parser("probe")
    x = ap.parse_args(argv)
    if x.cmd == "probe":
        return probe(x.workspace)
    if x.cmd == "status":
        g = status(x.workspace)
        print(json.dumps({k: g.get(k) for k in ("passed", "reason", "measured", "thresholds", "measured_at")}, indent=1, default=str)); return 0
    import investigator as inv
    cfg = inv.load_config(x.workspace).get("ai_reader") or {}
    if not x.folder and not x.election:
        raise SystemExit("give a folder of form images or --election")
    items = from_folder(x.folder, x.size) if x.folder else from_archive(x.workspace, x.election, x.size)
    if not items:
        raise SystemExit("no form images found")
    res = run(x.workspace, items, cfg, os.environ, x.workers)
    print(json.dumps({k: res[k] for k in ("passed", "measured", "thresholds", "models_used")}, indent=1, default=str))
    return 0


if __name__ == "__main__":
    sys.exit(main())
