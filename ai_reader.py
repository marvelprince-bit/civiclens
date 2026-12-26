#!/usr/bin/env python3
"""AI-run reading of result forms: two independent models read every cell, a third breaks ties digit by digit, nothing is guessed.

    py ai_reader.py VAULT read-task TASK --page-image PAGE.png      run the AI readers on a vault transcription task (transcribe.py) and decide it
    py ai_reader.py VAULT benchmark TASK --page-image PAGE.png --reference REF.json [--workspace DIR]
                                                                       measure accuracy against reference figures; writes the gate that switches auto-publishing on

Configuration in the vault's sources.json-style file passed with --config, or the workspace sources.json, under "ai_reader":
    "readers":  [provider, provider]      two providers with DIFFERENT models (see providers.py for the provider fields); required
    "arbiter":  provider                  a third model for disputed digits; optional (without it, disputed digits stay "?")
    "gate":     {"min_cell_accuracy": 0.995, "max_wrong_cell_rate": 0.002, "min_cells": 100}
Provider keys live only in environment variables named by key_env. Images are sent only to providers marked accept_images.

How a cell is decided:
  1. Each reader returns the cell as written: digits, with ? for any digit it cannot read, or ? for the whole cell. Readers never see each other's answer.
  2. Digits both readers agree on are kept. A digit either one marked ? stays ?.
  3. Digits they read differently go to the arbiter, which reads those cells blind. A digit is kept only where two of the three readings agree on it;
     otherwise it becomes ?. Lengths that disagree and cannot be settled the same way leave the whole cell unreadable.
  4. The add-up checks (addup.py) run on the result with ranges, so a column is called "does not add up" only where no value of the unreadable digits could fix it.
Every raw model answer, the prompt fingerprint and the model names are kept (encrypted) in the vault.
The accuracy gate: until a benchmark against reference figures meets the configured thresholds, results are recorded but marked not cleared for publication.
"""
import argparse
import hashlib
import json
import os
import re
import sys

import addup
import providers as PV
import spend
from transcribe import Vault, merge
from evidence_workflow import require, text

PROMPT = """You are reading a photographed or scanned official result form. Read ONLY the table cells listed below, exactly as written on the form.

Rules:
- Write each number as digits only (no commas, no spaces).
- If you cannot read one digit with certainty, write ? in its place and keep the other digits (for example 31?468).
- If you cannot read the number at all, write ?.
- Never guess. Never correct the form's arithmetic. Never fill a cell from other cells or totals.
- If a cell is empty or shows only a dash, write -.

Table: {title}
Rows (in order): {rows}
Columns: {cols}
The row called {total} is the form's own total row.

Answer with JSON only, no other text, in exactly this shape:
{{"cells": {{"ROW|COLUMN": "digits, ? or -", ...}}}}
It must contain every one of these {n} keys: {keys}
"""

# One look instead of two: the cells and what the form says about itself, in the same answer. The picture is most of what a call costs.
SINGLE = """You are reading a photographed or scanned official result form. Copy ONLY what is written or printed on it.

Rules:
- Write each number as digits only (no commas, no spaces).
- If you cannot read one digit with certainty, write ? in its place and keep the other digits (for example 31?468).
- If you cannot read the number at all, write ?.
- Never guess. Never correct the form's arithmetic. Never fill a cell from other cells or totals.
- If a cell is empty or shows only a dash, write -.

Table: {title}
Rows (in order): {rows}
Columns: {cols}
The row called {total} is the form's own total row.

Answer with JSON only, no other text, in exactly this shape:
{{"pu_code": "the polling unit code written or printed on the form (digits and slashes), or empty if you cannot read it",
 "parties_printed": ["every party acronym printed in the party column, top to bottom"],
 "words": {{"ROW": "the number written in WORDS for this row, exactly as written"}},
 "cells": {{"ROW|COLUMN": "digits, ? or -", ...}}}}
"words": only these rows, and only where words are written: {word_rows}
"cells" must contain every one of these {n} keys: {keys}
"""

ARBITER = """You are reading a photographed or scanned official result form. Read ONLY these cells, exactly as written:
{keys}
(Each key is ROW|COLUMN of the table "{title}".)

Rules: digits only; ? for any digit you cannot read with certainty (keep the others, e.g. 31?468); ? for a number you cannot read at all. Never guess.
Answer with JSON only: {{"cells": {{"ROW|COLUMN": "digits or ?", ...}}}}
"""


def _keys(task):
    return [r + "|" + c for r in task["rows"] for c in task["cols"]]


def _json(text_):
    t = text_.strip()
    m = re.search(r"\{.*\}", t, re.S)
    require(m is not None, "no JSON in the model's answer")
    j = json.loads(m.group(0))
    require(isinstance(j, dict) and isinstance(j.get("cells"), dict), "answer has no cells object")
    return j["cells"]


def _norm(v):
    if v is None:
        return None
    s = str(v).strip().replace(",", "").replace(" ", "")
    if s in ("", "?", "-", "null", "None"):
        return None
    require(re.fullmatch(r"[0-9?]{1,13}", s) is not None, "bad cell value %r" % (v,))
    return addup.normal(s)


class ReaderUnavailable(RuntimeError):
    """The model could not be asked or did not answer: quota, credit, outage, spending stop, no key."""


def ask(provider, image, mime, prompt, max_tokens, parse, fresh=False):
    """The one way a form image goes to a model. An answer this model already gave to this question about this picture is reused (unless fresh); otherwise the call is
    booked against the model's daily cap, sent, counted and, if it could be parsed, kept. Returns (parsed, raw)."""
    d = getattr(provider, "data_dir", None)
    k = spend.key(provider, image, mime, prompt)
    raw = None if fresh else spend.recall(d, provider, k)
    if raw is not None:
        return parse(raw), raw
    why = provider.usable(0) or ("resting after its quota or credit was refused" if spend.resting(provider) else "")
    if why:
        raise ReaderUnavailable("provider %s cannot be used: %s" % (provider.name, why))
    day = spend.book(d, provider)
    if not day:
        raise ReaderUnavailable("provider %s has reached its spending stop for today (token_cap %d)" % (provider.name, provider.token_cap))
    try:
        raw, ti, to = provider.call(image, mime, prompt, max_tokens=max_tokens)
    except Exception as e:
        spend.settle(d, provider, day, ok=False)
        spend.outcome(provider, False, re.match(r"HTTP (401|402|403|429)\b", str(e)) is not None)
        raise ReaderUnavailable(str(e))
    spend.settle(d, provider, day, ti, to)
    spend.outcome(provider, True)
    out = parse(raw)
    spend.keep(d, k, raw)
    return out, raw


def read_cells(provider, image, mime, task, keys=None, prompt=None, details=None, fresh=False):
    """One provider reads the listed cells. Returns (values {key: normalized}, raw_text, prompt). With details (rows whose words are wanted) the same answer also
    carries the unit code, the printed parties and the words; form_facts() takes them out of raw_text."""
    keys = keys or _keys(task)
    if details and not prompt:
        prompt = SINGLE.format(title=task["title"], rows=", ".join(task["rows"]), cols=", ".join(task["cols"]), total=task["total"], word_rows=", ".join(details), n=len(keys), keys=", ".join(keys))
    prompt = prompt or PROMPT.format(title=task["title"], rows=", ".join(task["rows"]), cols=", ".join(task["cols"]), total=task["total"], n=len(keys), keys=", ".join(keys))

    def parse(raw):
        cells = _json(raw)
        require(any(k in cells for k in keys), "the model returned none of the cells asked for")
        return {k: (_norm(cells[k]) if k in cells else None) for k in keys}          # a cell the model left out is unread, never guessed

    vals, raw = ask(provider, image, mime, prompt, 8000, parse, fresh)
    return vals, raw, prompt


def blanks(raw):
    """The cells this answer says are empty on the form (as opposed to unreadable)."""
    try:
        return {k for k, v in _json(raw).items() if v is not None and re.fullmatch(r"\s*[-\u2013\u2014]*\s*", str(v))}
    except Exception:
        return set()


def majority(a, b, c):
    """Digit-by-digit 2-of-3 agreement among three readings of one cell. Unreadable where no two agree."""
    vals = [str(x) for x in (a, b, c) if x is not None]
    if len(vals) < 2:
        return None
    lengths = {}
    for v in vals:
        lengths[len(v)] = lengths.get(len(v), 0) + 1
    n, cnt = max(lengths.items(), key=lambda kv: kv[1])
    if cnt < 2:
        return None
    same = [v for v in vals if len(v) == n]
    out = []
    for i in range(n):
        ds = [v[i] for v in same if v[i] != "?"]
        best = max(set(ds), key=ds.count) if ds else "?"
        out.append(best if ds.count(best) >= 2 else "?")
    return addup.normal("".join(out))


def needs_third(a, b):
    """A cell goes to the third model when the readers conflict, or when one of them read a digit the other could not."""
    v, conflict = merge(a, b)
    if conflict:
        return True
    if v is not None and not isinstance(v, str):
        return False
    return any(x is not None and str(x).strip("?") != "" and str(x) != str(v) for x in (a, b))


def decide_cells(A, B, C=None):
    """Combine two blind readings and, for the cells sent to it, a blind third reading: 2-of-3 agreement per digit, never a guess."""
    final, disputed = {}, []
    for k in A:
        v, conflict = merge(A[k], B.get(k))
        if conflict:
            disputed.append(k)
            final[k] = majority(A[k], B.get(k), (C or {}).get(k)) if C is not None else None
        elif C is not None and k in C and (v is None or isinstance(v, str)):
            m = majority(A[k], B.get(k), C[k])
            final[k] = m if m is not None else v
        else:
            final[k] = v
    return final, disputed


def form_readers(cfg):
    """The readers used for result forms. Paid providers (settings ai_reader.paid_names, default ["openai"]) are left out: forms are read in bulk, so only the free models read them. The paid model is used by the investigator, which caps it."""
    paid = set(cfg.get("paid_names", ["openai"]))
    return [c for c in (cfg.get("readers") or []) if c.get("name") not in paid and not c.get("paid")]


def primary_record(rec, cfg):
    """Fail closed on a substitute, missing provenance or a different reader pipeline."""
    if not isinstance(rec, dict) or rec.get("substituted"):
        return False
    if any("error" in (rec.get(k) or {}) for k in ("form","enhanced_retry")):
        return False
    rows = rec.get("readers")
    pair = form_readers(cfg)
    if not isinstance(rows, list) or len(rows) != 2 or len(pair) != 2 or not all(isinstance(r, dict) for r in rows):
        return False
    expected = {(p.get("name"), p.get("model")) for p in pair}
    if len({p.get("model") for p in pair}) != 2 or any(not a or not b for a,b in expected):
        return False
    if {(r.get("provider"), r.get("model")) for r in rows} != expected:
        return False
    arb = rec.get("arbiter")
    if arb and (not isinstance(arb, dict) or not cfg.get("arbiter") or any(arb.get(k) != cfg["arbiter"].get(v) for k,v in (("model","model"),("provider","name")))):
        return False
    return rec.get("pipeline", "base") == pipeline_name(cfg)


def pipeline_name(cfg):
    """How the pair is used. Part of the certificate: a changed way of reading has to be checked again, like a changed model."""
    s = ("enhanced-v2" if cfg.get("enhanced_retry") else "base") + ("+single" if cfg.get("single_call") else "")
    for c in form_readers(cfg):
        if (c.get("extra") or {}).get("reasoning_effort"):
            s += "+%s:%s" % (c.get("name"), c["extra"]["reasoning_effort"])
    return s


def providers_from(cfg, env=None):
    rs = [PV.Provider(c, env) for c in form_readers(cfg)]
    require(len(rs) == 2, "configure exactly two readers")
    require((rs[0].name, rs[0].model) != (rs[1].name, rs[1].model) and rs[0].model != rs[1].model, "the two readers must be different models")
    arb = PV.Provider(cfg["arbiter"], env) if cfg.get("arbiter") else None
    if arb:
        require(arb.model not in (rs[0].model, rs[1].model), "the arbiter must be a third model")
    for p in rs + ([arb] if arb else []):
        p.data_dir, p.no_cap_days = cfg.get("_data"), cfg.get("no_cap_days")
    return rs, arb


# Rows no published check needs: never worth a second paid look on their own.
OPTIONAL_ROWS = ("BALLOTS ISSUED", "UNUSED", "SPOILED")


def _read_or_backup(main, taken, backups, env, read, log):
    """The configured reader reads; if it fails (quota used up, credit finished, outage, bad answer) the next backup model that is not already in use reads instead.
    Returns (provider_used, values, raw, prompt)."""
    try:
        return (main,) + tuple(read(main))
    except Exception as e:
        first, why = e, str(e)[:160]
    for c in backups:
        try:
            b = PV.Provider(c, env)
        except (Exception, SystemExit):
            continue
        b.data_dir, b.no_cap_days = main.data_dir, main.no_cap_days
        if b.model in taken or b.model == main.model:
            continue
        try:
            got = tuple(read(b))
        except Exception as e:
            log.append({"wanted": main.model, "tried": b.model, "failed": str(e)[:120]})
            continue
        log.append({"wanted": main.model, "used": b.model, "because": why})
        return (b,) + got
    kind = ReaderUnavailable if isinstance(first, ReaderUnavailable) else ValueError
    raise kind("%s failed (%s) and no backup model could read it (%s)" % (main.model, why, "; ".join(x.get("failed", "") for x in log)[:200] or "none configured"))


def run(image, mime, task, cfg, env=None, table_checks=True, detail_rows=None):
    """Full AI-run reading of one table. Returns a record with every reading, the decision and the add-up checks. A reader that fails is replaced by a backup (ai_reader.backups).
    With detail_rows and ai_reader.single_call, the unit code, party list and words come from the same two answers (record "form") and form_details() is not needed."""
    import formvision as FV
    original_sha = FV.digest(image)
    if cfg.get("enhanced_retry") or mime not in ("image/png", "image/jpeg"):
        image, mime = FV.prepare(image)
    (r1, r2), arb = providers_from(cfg, env)
    backups, subs = list(cfg.get("backups") or []), []
    single = bool(cfg.get("single_call") and detail_rows)
    read = (lambda p: read_cells(p, image, mime, task, details=detail_rows)) if single else (lambda p: read_cells(p, image, mime, task))
    r1, A, rawA, pA = _read_or_backup(r1, {r2.model}, backups, env, read, subs)
    r2, B, rawB, _ = _read_or_backup(r2, {r1.model}, backups, env, read, subs)
    substituted = [x for x in subs if "used" in x]
    C = rawC = None
    third = [k for k in A if needs_third(A[k], B[k])]
    if third and arb:
        C, rawC, _ = read_cells(arb, image, mime, task, keys=third, prompt=ARBITER.format(keys=", ".join(third), title=task["title"]))
    final, disputed = decide_cells(A, B, C)
    empty = blanks(rawA) & blanks(rawB)                      # both say nothing is written there: a second look has nothing to find
    skip = empty | {k for k in final if k.split("|")[0] in OPTIONAL_ROWS}
    # A reading with a stand-in is not counted, so it gets no second look; the configured pair will read the form again.
    retry = FV.retry(image, task, (r1, r2), (A, B, C), final, read_cells, skip) if cfg.get("enhanced_retry") and not substituted else None
    values = {r: {c: final[r + "|" + c] for c in task["cols"]} for r in task["rows"]}
    checks = addup.check_table({"rows": task["rows"], "cols": task["cols"], "total": task["total"], "values": values}) if table_checks else None
    unread = sum(1 for v in final.values() if v is None or isinstance(v, str))
    return {"readers": [{"provider": r1.name, "model": r1.model, "values": A, "raw": rawA}, {"provider": r2.name, "model": r2.model, "values": B, "raw": rawB}],
            "arbiter": {"provider": arb.name, "model": arb.model, "cells": disputed, "values": C, "raw": rawC} if C is not None else None,
            "prompt_sha256": hashlib.sha256(pA.encode()).hexdigest(), "image_sha256": original_sha,
            "working_sha256": FV.digest(image), "enhanced_retry": retry,
            "pipeline": pipeline_name(cfg), "empty": sorted(empty),
            **({"form": form_facts([(r1.model, rawA), (r2.model, rawB)], detail_rows, pA)} if single else {}),
            "unresolved": [k for k,v in final.items() if type(v) is not int],
            "values": values, "disputed": disputed, "cells": len(final), "not_fully_read": unread, "addup": checks,
            "third_read": third if C is not None else [], "substituted": substituted,
            "method": "two independent models read blind; a third model read the cells where they conflict or where only one read a digit; 2-of-3 agreement per digit; unreadable never guessed"}


class AIVault(Vault):
    def ai_decide(self, task, record, cleared):
        """Records an AI-run decision for a vault task. Never overwrites a decision unless it was challenged."""
        with self.tx():
            a = self.auth("extractor", "admin")
            s, t = self._tstate()
            require(task in t["tasks"], "unknown task")
            k = t["tasks"][task]
            require(set(record["values"]) == set(k["rows"]), "rows do not match the task")
            old = t["decisions"].get(task)
            require(old is None or any(c["data"]["decision"] == old["id"] for c in t["challenges"].get(task, [])), "existing decision not challenged")
            e = self._add(a, "tdecision", {"task": task, "values": record["values"], "settled": {}, "machine": True, "cleared_for_publication": bool(cleared),
                                           "note": record["method"], "readings": [], "ai": record, "supersedes": old["id"] if old else None, "addup": record["addup"]})
            return e["id"]


def page_image(path):
    b = open(path, "rb").read()
    mime = "image/png" if b.startswith(b"\x89PNG") else "image/jpeg" if b[:3] == b"\xff\xd8\xff" else None
    return b, mime or "application/octet-stream"


def benchmark(record, reference, total_label="TOTAL"):
    """Compares AI-decided values with reference figures. A cell left unreadable is an abstention, not an error; a wrong digit is an error."""
    right = wrong = abstain = 0
    errors = []
    for r, cols in reference.items():
        for c, ref in cols.items():
            if ref is None:
                continue
            got = record["values"].get(r, {}).get(c)
            if got is None or isinstance(got, str):
                abstain += 1
                if isinstance(got, str):
                    lo, hi = addup.parse(got)
                    if not lo <= int(ref) <= hi:
                        wrong += 1; abstain -= 1; errors.append({"cell": r + "|" + c, "ai": got, "reference": ref})
            elif got == int(ref):
                right += 1
            else:
                wrong += 1
                errors.append({"cell": r + "|" + c, "ai": got, "reference": ref})
    n = right + wrong + abstain
    decided = right + wrong
    return {"cells": n, "right": right, "wrong": wrong, "abstained": abstain,
            "accuracy_when_decided": round(right / decided, 5) if decided else None, "wrong_rate": round(wrong / n, 5) if n else None,
            "coverage": round(decided / n, 5) if n else None, "errors": errors}


def gate(result, cfg):
    g = {"min_cell_accuracy": 0.995, "max_wrong_cell_rate": 0.002, "min_cells": 100, "min_coverage": 0.90, "min_decided_cells": 100}
    g.update(cfg.get("gate") or {})
    decided = result["right"] + result["wrong"]
    # abstaining is safe for one cell, but a reader that abstains on most cells is not a reader: coverage and the decided count are gated too
    ok = (result["cells"] >= g["min_cells"] and decided >= g["min_decided_cells"] and (result["coverage"] or 0) >= g["min_coverage"]
          and result["accuracy_when_decided"] is not None and result["accuracy_when_decided"] >= g["min_cell_accuracy"] and result["wrong_rate"] <= g["max_wrong_cell_rate"])
    return {"passed": ok, "thresholds": g, "measured": {k: result[k] for k in ("cells", "right", "wrong", "abstained", "accuracy_when_decided", "wrong_rate", "coverage")}}


def configured_models(d):
    """The models the workspace is set to read with right now (readers and arbiter), or None if no ai_reader is configured."""
    try:
        import investigator as inv
        c = inv.load_config(d).get("ai_reader") or {}
    except (OSError, ValueError, SystemExit):
        return None
    ms = {x.get("model") for x in form_readers(c) if x.get("model")}
    if ms and pipeline_name(c) != "base":
        ms.add("pipeline:" + pipeline_name(c))
    if (c.get("arbiter") or {}).get("model"):
        ms.add(c["arbiter"]["model"])
    return ms or None


def gate_status(d):
    """The accuracy certificate belongs to the exact set of models that were benchmarked. If the readers or arbiter are changed, added or removed, it no longer applies."""
    p = os.path.join(d, "ai_gate.json")
    if not os.path.exists(p):
        return _autocheck_gate(d, {"passed": False, "reason": "no benchmark has been run"})
    g = json.load(open(p))
    cur, cert = configured_models(d), set(g.get("configured_models") or g.get("models") or [])
    if g.get("passed") and cur is not None and cur != cert:
        return _autocheck_gate(d, dict(g, passed=False, voided=True, reason="the models changed since the benchmark (certified: %s; now configured: %s). Run the benchmark again." % (", ".join(sorted(cert)) or "none recorded", ", ".join(sorted(cur))),
                    certified_models=sorted(cert), current_models=sorted(cur)))
    return g if g.get("passed") else _autocheck_gate(d, g)


def _autocheck_gate(d, g):
    """Without a passed human benchmark, the gate follows the automatic check only if the owner turned that on (ai_reader.gate_accepts_autocheck). It stays labelled as such."""
    try:
        import investigator as inv
        import autocheck as AC
        if not (inv.load_config(d).get("ai_reader") or {}).get("gate_accepts_autocheck"):
            return g
        a = AC.status(d)
    except (OSError, ValueError, SystemExit, ImportError):
        return g
    if a.get("passed"):
        return {"passed": True, "basis": "automatic check, no human reference (ai_reader.gate_accepts_autocheck is on)", "measured": a.get("measured"), "thresholds": a.get("thresholds")}
    return g


def _record_gate(workspace, out, res, g):
    out = dict(out, configured_models=sorted(configured_models(workspace) or []), passed=bool(g["passed"]), measured_at=__import__("time").strftime("%Y-%m-%dT%H:%M:%SZ", __import__("time").gmtime()))   # gate_status() reads "passed"
    json.dump(out, open(os.path.join(workspace, "ai_gate.json"), "w"), indent=1, default=str)
    import investigator as inv
    db = inv.open_db(workspace)
    try:
        inv.event(db, "ai_benchmark", "AI reading benchmark on %d reference cells: %s right, %s wrong, %s left unreadable; accuracy when decided %s; gate %s. Models: %s." % (
            res["cells"], res["right"], res["wrong"], res["abstained"], res["accuracy_when_decided"], "passed" if g["passed"] else "not passed", ", ".join(out["models"])))
        db.commit()
        inv.publish(db, workspace, "election", inv.load_config(workspace).get("publisher", "operator"))
    finally:
        db.close()


def main(argv=None):
    ap = argparse.ArgumentParser(description=__doc__ + """
    py ai_reader.py - benchmark-file TASK.json --page-image PAGE.png --reference REF.json --config sources.json [--workspace DIR]
                                                                       the same benchmark without a vault (for example on the EC8D(A) page of Evidence 001)
""", formatter_class=argparse.RawDescriptionHelpFormatter)
    ap.add_argument("vault"); ap.add_argument("action", choices=["read-task", "benchmark", "benchmark-file"]); ap.add_argument("task")
    ap.add_argument("--page-image", required=True); ap.add_argument("--config", required=True); ap.add_argument("--reference"); ap.add_argument("--workspace")
    a = ap.parse_args(argv)
    cfg = json.load(open(a.config)).get("ai_reader") or {}
    if a.workspace:
        import investigator
        require(cfg == (investigator.load_config(a.workspace).get("ai_reader") or {}),
                "Reader settings must match the workspace before certification or clearance")
    img, mime = page_image(a.page_image)
    if a.action == "benchmark-file":
        task = json.load(open(a.task))
        require(a.reference, "--reference required")
        ref = json.load(open(a.reference)); ref = ref.get("values", ref)
        rec = run(img, mime, task, cfg)
        require(primary_record(rec,cfg), "substituted readers cannot certify the configured pair")
        res = benchmark(rec, ref)
        g = gate(res, cfg)
        out = {"task": task.get("task", a.task), "benchmark": res, "gate": g, "models": [x["model"] for x in rec["readers"]] + ([rec["arbiter"]["model"]] if rec["arbiter"] else []),
               "disputed_cells": len(rec["disputed"]), "addup": rec["addup"]}
        if a.workspace:
            _record_gate(a.workspace, out, res, g)
        print(json.dumps(out, indent=1, default=str))
        return 0
    key = os.environ.get("CIVICLENS_PILOT_KEY", "").encode()
    require(key, "set CIVICLENS_PILOT_KEY")
    w = AIVault(a.vault, key, os.environ.get("CIVICLENS_PILOT_TOKEN"))
    try:
        _, t = w._tstate()
        require(a.task in t["tasks"], "unknown task")
        task = t["tasks"][a.task]
        rec = run(img, mime, task, cfg)
        require(primary_record(rec,cfg), "substituted readers cannot certify or decide this task")
        if a.action == "benchmark":
            require(a.reference, "--reference required")
            ref = json.load(open(a.reference)); ref = ref.get("values", ref)
            res = benchmark(rec, ref)
            g = gate(res, cfg)
            out = {"task": a.task, "benchmark": res, "gate": g, "models": [x["model"] for x in rec["readers"]] + ([rec["arbiter"]["model"]] if rec["arbiter"] else [])}
            if a.workspace:
                _record_gate(a.workspace, out, res, g)
            print(json.dumps(out, indent=1, default=str))
        else:
            eid = w.ai_decide(a.task, rec, gate_status(a.workspace)["passed"] if a.workspace else False)
            print(json.dumps({"decision": eid, "disputed": len(rec["disputed"]), "not_fully_read": rec["not_fully_read"], "addup": rec["addup"]}, indent=1, default=str))
    finally:
        w.close()
    return 0


if __name__ == "__main__":
    sys.exit(main())


# ------------------------------------------------------------------ second pass: what the form says about itself
FORM_PROMPT = """You are reading a photographed Nigerian polling unit result form (EC8A). Copy exactly what is written or printed; never compute, never correct.
Answer with JSON only, in this shape:
{{"pu_code": "the polling unit code written or printed on the form (digits and slashes), or empty if you cannot read it",
  "parties_printed": ["every party acronym printed in the party column, top to bottom"],
  "words": {{"ROW": "the number written in WORDS for this row, exactly as written, or empty"}}}}
Give "words" for these rows (use the row names as keys): {rows}
"""


def _form_json(raw):
    m = re.search(r"\{.*\}", raw, re.S)
    require(m is not None, "no JSON in the model's answer")
    j = json.loads(m.group(0))
    require(isinstance(j, dict), "answer is not an object")
    return j


def _code(s):
    parts = re.findall(r"\d+", str(s or ""))
    return tuple(int(p) for p in parts) if len(parts) == 4 else None


def form_details(cfg, env, image, mime, rows):
    """Both readers, blind, read the unit code, the printed party list and the figures in words, in a call of their own (when single_call is off)."""
    if cfg.get("enhanced_retry") or mime not in ("image/png", "image/jpeg"):
        import formvision
        image, mime = formvision.prepare(image)
    (r1, r2), _ = providers_from(cfg, env)
    prompt = FORM_PROMPT.format(rows=", ".join(rows))
    return form_facts([(p.model, ask(p, image, mime, prompt, 4000, _form_json)[1]) for p in (r1, r2)], rows, prompt)


def form_facts(answers, rows, prompt):
    """What two blind answers say about the form itself. Words are turned into numbers here (numwords), not by a model.
    Kept: the unit code if both read the same; a word value if both readings convert to the same number. Parties: the union of both lists (to detect a party the
    configuration does not know, which would otherwise make the party sum look short)."""
    import numwords
    got = []
    for model, raw in answers:
        j = _form_json(raw)
        ps, ws = j.get("parties_printed"), j.get("words")
        got.append({"model": model, "raw": raw, "pu_code": _code(j.get("pu_code")), "parties": [str(x).strip().upper() for x in (ps if isinstance(ps, list) else []) if str(x).strip()],
                    "words": {str(k).strip().upper(): str(v) for k, v in (ws if isinstance(ws, dict) else {}).items() if v not in (None, "")}})
    a, b = got
    words = {}
    for row in rows:
        wa, wb = numwords.to_int(a["words"].get(row)), numwords.to_int(b["words"].get(row))
        if wa is not None and wa == wb:
            words[row] = wa
    return {"pu_code": "/".join(str(x) for x in a["pu_code"]) if a["pu_code"] and a["pu_code"] == b["pu_code"] else None,
            "parties_printed": sorted(set(a["parties"]) | set(b["parties"])), "party_order": a["parties"] if a["parties"] == b["parties"] else None, "words": words,
            "prompt_sha256": hashlib.sha256(prompt.encode()).hexdigest(), "readers": [{"model": x["model"], "raw": x["raw"]} for x in got]}


def parallel(items, fn, workers=8):
    """Runs fn over items on a pool of threads (AI calls wait on the network, so threads give real concurrency); yields (item, result, error) as each finishes.
    Database writes stay with the caller, in one thread."""
    from concurrent.futures import ThreadPoolExecutor, as_completed
    with ThreadPoolExecutor(max_workers=max(1, int(workers))) as ex:
        futs = {ex.submit(fn, it): it for it in items}
        for fu in as_completed(futs):
            try:
                yield futs[fu], fu.result(), None
            except Exception as e:
                yield futs[fu], None, e


def pdf_first_page_png(data, dpi=200):
    """INEC's portal often serves PDFs: the first page as PNG (poppler's pdftoppm), for the AI readers."""
    import subprocess, tempfile
    with tempfile.TemporaryDirectory() as t:
        p = os.path.join(t, "f.pdf")
        open(p, "wb").write(data)
        info = subprocess.run(["pdfinfo", p], env=dict(os.environ, LC_ALL="C"), check=True, timeout=20, capture_output=True)
        require(re.search(rb"(?m)^Pages:\s+1\s*$", info.stdout), "PDF must contain one page; separate all pages for review")
        subprocess.run(["pdftoppm", "-scale-to", "3600", "-f", "1", "-l", "1", "-png", p, os.path.join(t, "page")], check=True, timeout=120, capture_output=True)
        out = [x for x in os.listdir(t) if x.startswith("page") and x.endswith(".png")]
        require(out, "the PDF has no page")
        return open(os.path.join(t, out[0]), "rb").read()
