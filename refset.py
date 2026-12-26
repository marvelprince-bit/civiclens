#!/usr/bin/env python3
"""Reference set of real polling-unit result forms (EC8A) for the AI accuracy gate.

Why: the gate decides whether anything is published automatically. It must measure the AI readers on the forms they will read on election day: handwritten EC8A
sheets photographed or scanned in the field, not a neat state collation sheet. The correct figures can come only from people, once: two people transcribe every
form without seeing each other's work, a third settles the cells where they differ, and the AI is scored against what they agree on.

    py refset.py select DIR OUT --election NAME [--size 300] [--seed TEXT]     a random sample of INEC's archived EC8A forms (irev.py archive), stratified by state
    py refset.py select-folder FOLDER OUT [--size 300] [--seed TEXT]            the same from a folder of EC8A images you collected (name files by unit code if known)
    py refset.py reconcile OUT                                                 merges transcriber_A.csv and transcriber_B.csv (and transcriber_C.csv for disputed cells)
    py refset.py benchmark OUT --config sources.json [--workspace DIR] [--workers 8]   scores the AI readers on every form; with --workspace, records the gate

OUT holds: forms/ (the images, as PNG), manifest.json (where each came from, with fingerprints), INSTRUCTIONS.md for the transcribers, transcriber_A.csv and
transcriber_B.csv (blank sheets, one row per form and form row), then after reconcile: reference.json, disagreements.csv, transcriber_C.csv (only the disputed
cells), agreement.json; after benchmark: benchmark_result.json with every error listed. Images and transcriptions never leave the operator's machine unless the
operator chooses; INEC's forms are public documents.
"""
import argparse
import csv
import hashlib
import json
import os
import sys
import formvision

ROWS_EXTRA = ["REGISTERED", "ACCREDITED", "BALLOTS ISSUED", "UNUSED", "SPOILED", "REJECTED", "TOTAL VALID VOTES", "TOTAL USED"]
INSTRUCTIONS = """# Transcribing the reference forms

Thank you. Your work decides whether CivicLens may publish anything automatically, so accuracy matters far more than speed.

1. Open your own sheet only (transcriber_A.csv or transcriber_B.csv). Never look at the other person's sheet, and do not discuss the forms with them.
2. For each form in forms/, find its row in your sheet (same id) and type the figure written on the form for each column, digits only, no commas.
3. A digit you cannot read: type ? for that digit (for example 31?4). A whole figure you cannot read: type ?. A line that is not on the form: leave it empty.
4. Copy what is written, even if the arithmetic looks wrong. Never correct, never calculate.
5. If the figure in words disagrees with the figure in digits, type the digits and add a note in the notes column.
6. Save the sheet as CSV with the same name and return it.
About 2 to 3 minutes per form. 300 forms is about 12 hours of work per person.
"""


def _parties(cfg_path=None):
    import autoread as AR
    if cfg_path and os.path.exists(cfg_path):
        return (json.load(open(cfg_path)).get("ai_reader") or {}).get("parties") or AR.DEFAULT_PARTIES
    return AR.DEFAULT_PARTIES


def _order(seed, key):
    return hashlib.sha256(("%s|%s" % (seed, key)).encode()).hexdigest()


def _stratified(items, size, seed, stratum):
    by = {}
    for it in items:
        by.setdefault(stratum(it), []).append(it)
    total = len(items)
    size = min(size, total)
    quota = {s: size * len(v) / total for s, v in by.items()}
    alloc = {s: int(q) for s, q in quota.items()}
    for s in sorted(quota, key=lambda s: (-(quota[s] - alloc[s]), s))[: size - sum(alloc.values())]:
        alloc[s] += 1
    out = []
    for s, v in sorted(by.items()):
        v.sort(key=lambda it: _order(seed, it["key"]))
        out += v[: alloc[s]]
    return out


def _write_set(out, picked, seed, source, parties):
    import ai_reader as AI
    os.makedirs(os.path.join(out, "forms"), exist_ok=True)
    man = []
    for i, it in enumerate(sorted(picked, key=lambda x: x["key"]), 1):
        data = open(it["path"], "rb").read()
        data, _ = formvision.prepare(data)
        if not data.startswith(b"\x89PNG"):
            from PIL import Image
            import io
            b = io.BytesIO(); Image.open(io.BytesIO(data)).convert("RGB").save(b, "PNG"); data = b.getvalue()
        fid = "F%04d" % i
        open(os.path.join(out, "forms", fid + ".png"), "wb").write(data)
        man.append({"id": fid, "pu_code": it.get("pu_code"), "election": it.get("election"), "version": it.get("version"), "source_sha256": it.get("sha"),
                    "image_sha256": hashlib.sha256(data).hexdigest(), "source": it.get("source")})
    rows = list(parties) + ROWS_EXTRA
    json.dump({"seed": seed, "source": source, "rows": rows, "forms": man, "selection": "stratified by state in proportion, ordered by SHA-256(seed|key)"},
              open(os.path.join(out, "manifest.json"), "w"), indent=1)
    for who in ("A", "B"):
        with open(os.path.join(out, "transcriber_%s.csv" % who), "w", newline="", encoding="utf-8") as fh:
            w = csv.writer(fh); w.writerow(["id", "pu_code"] + rows + ["notes"])
            for m in man:
                w.writerow([m["id"], m["pu_code"] or ""] + [""] * len(rows) + [""])
    open(os.path.join(out, "INSTRUCTIONS.md"), "w").write(INSTRUCTIONS)
    return {"forms": len(man), "out": out}


def select(d, out, election, size=300, seed="civiclens-refset", cfg=None):
    import investigator as inv
    db = inv.open_db(d)
    try:
        rows = db.execute("SELECT election, pu_code, version, form_sha256 FROM irev_forms WHERE election=? AND form_sha256 IS NOT NULL", (election,)).fetchall()
    finally:
        db.close()
    items, od = [], os.path.join(d, "archive", "objects")
    for r in rows:
        p = next((os.path.join(od, r[3] + e) for e in formvision.EXTS + (".bin",) if os.path.exists(os.path.join(od, r[3] + e))), None)
        if p:
            items.append({"key": "%s|%d" % (r[1], r[2]), "pu_code": r[1], "election": r[0], "version": r[2], "sha": r[3], "path": p, "source": "INEC results portal (irev.py archive)"})
    if not items:
        raise SystemExit("no archived EC8A forms for %s: run irev.py ingest and irev.py archive first" % election)
    picked = _stratified(items, size, seed, lambda it: (it["pu_code"] or "").split("/")[0])
    return _write_set(out, picked, seed, "irev archive, election %s" % election, _parties(cfg or os.path.join(d, "sources.json")))


def select_folder(folder, out, size=300, seed="civiclens-refset", cfg=None):
    items = []
    for nm in sorted(os.listdir(folder)):
        p = os.path.join(folder, nm)
        if os.path.splitext(nm)[1].lower() in formvision.EXTS:
            stem = os.path.splitext(nm)[0].replace("_", "/").replace("-", "/")
            code = stem if stem.count("/") == 3 and all(x.isdigit() for x in stem.split("/")) else None
            items.append({"key": nm, "pu_code": code, "sha": hashlib.sha256(open(p, "rb").read()).hexdigest(), "path": p, "source": "folder " + os.path.basename(folder)})
    picked = _stratified(items, size, seed, lambda it: (it["pu_code"] or "?").split("/")[0])
    return _write_set(out, picked, seed, "folder", _parties(cfg))


def _read_sheet(p, rows):
    out = {}
    if not os.path.exists(p):
        return out
    for r in csv.DictReader(open(p, encoding="utf-8-sig")):
        out[r["id"]] = {k: (r.get(k) or "").strip().replace(",", "").replace(" ", "") for k in rows}
    return out


def _norm(v):
    """A transcribed cell: an int, a digit pattern with ?, '?' for wholly unreadable, or None for empty."""
    if v in (None, ""):
        return None
    if v.isdigit():
        return int(v)
    if all(ch.isdigit() or ch == "?" for ch in v):
        return v
    return "INVALID:" + v


def reconcile(out):
    man = json.load(open(os.path.join(out, "manifest.json")))
    rows = man["rows"]
    A = _read_sheet(os.path.join(out, "transcriber_A.csv"), rows)
    B = _read_sheet(os.path.join(out, "transcriber_B.csv"), rows)
    C = _read_sheet(os.path.join(out, "transcriber_C.csv"), rows)
    ref, dis, invalid = {}, [], []
    agree = differ = both_empty = 0
    for m in man["forms"]:
        fid = m["id"]
        for row in rows:
            a, b = _norm(A.get(fid, {}).get(row)), _norm(B.get(fid, {}).get(row))
            for who, v in (("A", a), ("B", b)):
                if isinstance(v, str) and v.startswith("INVALID:"):
                    invalid.append({"id": fid, "row": row, "transcriber": who, "value": v[8:]})
            if a is None and b is None:
                both_empty += 1; continue
            if a == b and isinstance(a, int):
                ref.setdefault(fid, {})[row] = a; agree += 1; continue
            differ += 1
            c = _norm(C.get(fid, {}).get(row)) if C else None
            vals = [x for x in (a, b, c) if isinstance(x, int)]
            settled = next((v for v in vals if vals.count(v) >= 2), None)
            if settled is not None:
                ref.setdefault(fid, {})[row] = settled
            else:
                dis.append({"id": fid, "row": row, "A": a, "B": b, "C": c})
    json.dump({"values": {fid: {r: {"FIGURE": v} for r, v in cells.items()} for fid, cells in ref.items()}, "rows": rows,
               "note": "Cells two of three transcribers agree on (an unreadable or empty cell is never a reference)."},
              open(os.path.join(out, "reference.json"), "w"), indent=1)
    with open(os.path.join(out, "disagreements.csv"), "w", newline="", encoding="utf-8") as fh:
        w = csv.writer(fh); w.writerow(["id", "row", "A", "B", "C"])
        for x in dis:
            w.writerow([x["id"], x["row"], x["A"], x["B"], x["C"]])
    if dis and not C:
        with open(os.path.join(out, "transcriber_C.csv"), "w", newline="", encoding="utf-8") as fh:
            w = csv.writer(fh); w.writerow(["id"] + rows)
            for fid in sorted({x["id"] for x in dis}):
                w.writerow([fid] + [""] * len(rows))
    stats = {"forms": len(man["forms"]), "cells_agreed_or_settled": sum(len(v) for v in ref.values()), "first_pass_agreement": agree, "first_pass_differ": differ,
             "unsettled": len(dis), "invalid_entries": invalid[:50], "agreement_rate": round(agree / max(1, agree + differ), 4)}
    json.dump(stats, open(os.path.join(out, "agreement.json"), "w"), indent=1)
    return stats


def benchmark(out, cfg_path, workspace=None, workers=8, env=None):
    import ai_reader as AI
    import autoread as AR
    env = env if env is not None else os.environ
    cfg = json.load(open(cfg_path)).get("ai_reader") or {}
    if workspace:
        import investigator
        if cfg != (investigator.load_config(workspace).get("ai_reader") or {}):
            raise ValueError("Benchmark settings must match the workspace reader")
    man = json.load(open(os.path.join(out, "manifest.json")))
    ref = json.load(open(os.path.join(out, "reference.json")))["values"]
    task = AR.task_for(cfg.get("parties") or AR.DEFAULT_PARTIES)
    task = dict(task, rows=man["rows"])
    forms = [m for m in man["forms"] if m["id"] in ref]
    if len(forms) < 50:
        raise SystemExit("only %d forms have reference figures; at least 50 are needed (the gate also needs 100 decided cells)" % len(forms))

    def work(m):
        return AI.run(open(os.path.join(out, "forms", m["id"] + ".png"), "rb").read(), "image/png", task, dict(cfg, backups=[], _data=workspace), env, table_checks=False,
                      detail_rows=AR.DETAIL_ROWS(cfg.get("parties") or AR.DEFAULT_PARTIES) if cfg.get("read_form_details", True) else None)

    tot = {"cells": 0, "right": 0, "wrong": 0, "abstained": 0}
    per, errors, failed, models = [], [], [], set()
    predictions = {}
    for m, rec, err in AI.parallel(forms, work, workers):
        if err is None and not AI.primary_record(rec, cfg):
            err = ValueError("unapproved reader")
        if err is not None:
            k = sum(1 for v in ref[m["id"]].values() if v.get("FIGURE") is not None)
            tot["cells"] += k; tot["abstained"] += k                     # a form the AI could not read counts as unread, never as passed
            failed.append({"id": m["id"], "error": str(err)[:200]}); continue
        models |= set(AR.models_of(rec))
        predictions[m["id"]] = rec["values"]
        res = AI.benchmark(rec, ref[m["id"]])
        for k in tot:
            tot[k] += res[k]
        per.append({"id": m["id"], **{k: res[k] for k in ("cells", "right", "wrong", "abstained")}})
        errors += [dict(e, id=m["id"]) for e in res["errors"]]
    decided = tot["right"] + tot["wrong"]
    res = dict(tot, accuracy_when_decided=round(tot["right"] / decided, 5) if decided else None, wrong_rate=round(tot["wrong"] / tot["cells"], 5) if tot["cells"] else None,
               coverage=round(decided / tot["cells"], 5) if tot["cells"] else None, errors=errors)
    g = AI.gate(res, cfg)
    outd = {"reference": "EC8A reference set (%d forms, %s)" % (len(forms), man["source"]), "benchmark": res, "gate": g, "models": sorted(models),
            "forms_failed": failed, "per_form": per}
    with open(os.path.join(out, "blind_predictions.json"), "w") as fh:
        json.dump({"reference_hash": reference_hash(ref), "values": predictions}, fh)
    json.dump(outd, open(os.path.join(out, "benchmark_result.json"), "w"), indent=1, default=str)
    if workspace:
        AI._record_gate(workspace, outd, res, g)
    return outd


def reference_hash(ref):
    return hashlib.sha256(json.dumps(ref, sort_keys=True).encode()).hexdigest()


def compare_blind(out, human):
    """Use a separate reader, never a transcriber who supplied the reference."""
    for who in "ABC":
        p = os.path.join(out, "transcriber_%s.csv" % who)
        if os.path.exists(p) and os.path.samefile(p, human):
            raise ValueError("use an independent blind reader")
    ref = json.load(open(os.path.join(out, "reference.json")))["values"]
    pred = json.load(open(os.path.join(out, "blind_predictions.json")))
    if pred["reference_hash"] != reference_hash(ref):
        raise ValueError("reference changed since benchmark")
    rows = {}
    with open(human, encoding="utf-8-sig") as fh:
        for r in csv.DictReader(fh):
            if r["id"] in rows or r["id"] not in ref:
                raise ValueError("duplicate or unfamiliar form ID")
            rows[r["id"]] = r
    if set(rows) != set(ref):
        raise ValueError("include every form ID, leaving unreadable cells blank")
    scores = {k: dict(correct=0, wrong=0, unread=0, perfect_forms=0) for k in ("AI", "human")}
    for fid, data in ref.items():
        truth = {k:int(v["FIGURE"]) for k,v in data.items() if v.get("FIGURE") is not None}
        for label, score in scores.items():
            perfect = bool(truth)
            for k, want in truth.items():
                value = pred["values"].get(fid, {}).get(k, {}).get("FIGURE") if label == "AI" else rows[fid][k]
                s = str(value).replace(",", "").strip()
                result = "unread" if not s.isdecimal() else "correct" if int(s) == want else "wrong"
                score[result] += 1
                perfect &= result == "correct"
            score["perfect_forms"] += int(perfect)
    return scores


def main(argv=None):
    args = sys.argv[1:] if argv is None else argv
    if len(args) == 3 and args[0] == "compare":
        print(json.dumps(compare_blind(*args[1:]), indent=2))
        return 0
    ap = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    s = ap.add_subparsers(dest="cmd", required=True)
    a = s.add_parser("select"); a.add_argument("dir"); a.add_argument("out"); a.add_argument("--election", required=True); a.add_argument("--size", type=int, default=300); a.add_argument("--seed", default="civiclens-refset")
    f = s.add_parser("select-folder"); f.add_argument("folder"); f.add_argument("out"); f.add_argument("--size", type=int, default=300); f.add_argument("--seed", default="civiclens-refset"); f.add_argument("--config")
    s.add_parser("reconcile").add_argument("out")
    b = s.add_parser("benchmark"); b.add_argument("out"); b.add_argument("--config", required=True); b.add_argument("--workspace"); b.add_argument("--workers", type=int, default=8)
    x = ap.parse_args(argv)
    if x.cmd == "select":
        r = select(x.dir, x.out, x.election, x.size, x.seed)
    elif x.cmd == "select-folder":
        r = select_folder(x.folder, x.out, x.size, x.seed, x.config)
    elif x.cmd == "reconcile":
        r = reconcile(x.out)
    else:
        r = benchmark(x.out, x.config, x.workspace, x.workers)
        r = {k: r[k] for k in ("reference", "gate", "models")} | {"wrong_cells": len(r["benchmark"]["errors"])}
    print(json.dumps(r, indent=1, default=str))
    return 0


if __name__ == "__main__":
    sys.exit(main())
