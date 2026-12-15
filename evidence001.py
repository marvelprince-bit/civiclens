#!/usr/bin/env python3
"""Evidence 001: the INEC certified true copies of the 2023 presidential collation forms (EC8E, EC8D(A), EC8D), obtained by CCIJ under FOI.
One command per step, so the vault, the two-reader transcription and the public anchor can be run on Windows without writing JSON by hand.

  Before anything: set CIVICLENS_PILOT_KEY (a vault key) once, in its own window:
      py -c "from cryptography.fernet import Fernet; print(Fernet.generate_key().decode())"
      setx CIVICLENS_PILOT_KEY "<the printed key>"         then open a new window. Keep the key somewhere safe: without it the vault cannot be opened.

  py evidence001.py setup PRIVATE                       create PRIVATE\\vault.sqlite and five accounts; their tokens go to PRIVATE\\tokens.json (keep PRIVATE off any shared or public folder)
  py evidence001.py load PRIVATE FORMS.pdf              store the PDF in the vault as EV-001, create the two reading tasks, write blank sheets to PRIVATE\\sheets
  py evidence001.py read PRIVATE TASK reader-a FILE.csv record reader A's filled sheet (then the same for reader-b)
  py evidence001.py compare PRIVATE TASK                which cells the two readers agree on, and add-up checks on the agreed cells
  py evidence001.py decide PRIVATE TASK DECIDE.json     the adjudicator settles every disagreed cell (template written by compare)
  py evidence001.py findings PRIVATE                    the four add-up results (see below), written to PRIVATE\\findings_001.json
  py evidence001.py anchor PRIVATE WORKSPACE            write the vault's state into the public history and sign a checkpoint (needs CIVICLENS_SIGNING_KEY)
  py evidence001.py pack PRIVATE WORKSPACE TASK OUT     court pack for a decided task, with the PDF (it is a certified public record) and an offline verifier

The four add-up results, all from figures two people read separately on the signed forms:
  1. EC8D(A): do the 37 state rows add up to the form's own TOTAL row, per party?
  2. EC8D(A) TOTAL against the declared national figures (INEC 2023 report, Annexure 2; the EC8E APC cell is covered by a stamp in this copy).
  3. EC8D(A) Akwa Ibom row against the TOTAL row of Akwa Ibom's own EC8D.
  4. Akwa Ibom EC8D: do the 31 LGA rows add up to its TOTAL row?
A result that does not add up is an arithmetic fact about the signed forms as read. It is not a statement about why, or about the outcome.
"""
import argparse
import json
import os
import sys

import addup
import vaultlink as VL
from transcribe import Vault

HERE = os.path.dirname(os.path.abspath(__file__))
EV = os.path.join(HERE, "research", "evidence_001")
TASKS = ("EC8DA-2023-PRES", "EC8D-2023-PRES-AKWAIBOM")
ACCOUNTS = (("intake-1", "intake"), ("reader-a", "reviewer"), ("reader-b", "reviewer"), ("adjudicator-1", "adjudicator"), ("auditor-1", "auditor"))
DECLARED = {"source": "INEC 2023 General Election Report, Annexure 2 (printed page 418); EC8E LP, NNPP and PDP cells read the same, APC cell covered by a stamp",
            "values": {"APC": 8794726, "LP": 6101533, "NNPP": 1496687, "PDP": 6984520}}


def _key():
    k = os.environ.get("CIVICLENS_PILOT_KEY", "").encode()
    if not k:
        raise SystemExit("Set CIVICLENS_PILOT_KEY first (see: py evidence001.py -h).")
    return k


def _tokens(p):
    return json.load(open(os.path.join(p, "tokens.json")))


def _v(p, who=None):
    return Vault(os.path.join(p, "vault.sqlite"), _key(), _tokens(p)[who] if who else None)


def _new(path, text):
    if os.path.exists(path):
        raise SystemExit("%s exists; not overwriting" % path)
    open(path, "w", encoding="utf-8", newline="").write(text)


def setup(p):
    os.makedirs(p, exist_ok=True)
    if os.path.exists(os.path.join(p, "tokens.json")):
        raise SystemExit("already set up")
    w = Vault(os.path.join(p, "vault.sqlite"), _key(), bootstrap=True)
    try:
        tok = {"admin": w.token}
        for name, role in ACCOUNTS:
            tok[name] = w.account(name, role)
    finally:
        w.close()
    fd = os.open(os.path.join(p, "tokens.json"), os.O_CREAT | os.O_EXCL | os.O_WRONLY, 0o600)
    with os.fdopen(fd, "w") as fh:
        json.dump(tok, fh, indent=1)
    return {"vault": os.path.join(p, "vault.sqlite"), "accounts": [a for a, _ in ACCOUNTS], "tokens_file": os.path.join(p, "tokens.json")}


def load(p, pdf):
    doc = json.load(open(os.path.join(EV, "EV-001_document.json")))
    b = open(pdf, "rb").read()
    import hashlib
    h = hashlib.sha256(b).hexdigest()
    if h != doc["provenance"]["sha256"]:
        raise SystemExit("This file's SHA-256 is %s, not the one recorded for EV-001 (%s). Use the original file." % (h, doc["provenance"]["sha256"]))
    w = _v(p, "intake-1")
    try:
        r = w.document(doc["submission"], doc["source"], b, doc["provenance"])
        w.token = _tokens(p)["adjudicator-1"]
        _, t = w._tstate()
        for name in TASKS:
            k = json.load(open(os.path.join(EV, "task_%s.json" % name)))
            if name not in t["tasks"]:
                w.task(k["task"], k["document"], k["pages"], k["title"], k["rows"], k["cols"], k["total"], k["instructions"])
        os.makedirs(os.path.join(p, "sheets"), exist_ok=True)
        for name in TASKS:
            k = json.load(open(os.path.join(EV, "task_%s.json" % name)))
            tpl = w.template(name)
            for reader in ("reader-a", "reader-b"):
                f = os.path.join(p, "sheets", "%s_%s.csv" % (name, reader))
                if not os.path.exists(f):
                    _new(f, tpl)
            note = os.path.join(p, "sheets", "%s_INSTRUCTIONS.txt" % name)
            if not os.path.exists(note):
                _new(note, "%s\nPDF pages: %s\n\n%s\n" % (k["title"], k["pages"], k["instructions"]))
    finally:
        w.close()
    return {"document": r, "tasks": list(TASKS), "sheets": os.path.join(p, "sheets")}


def read(p, task, reader, f):
    w = _v(p, reader)
    try:
        return w.read(task, open(f, encoding="utf-8-sig").read())
    finally:
        w.close()


def compare(p, task):
    w = _v(p, "adjudicator-1")
    try:
        c = w.compare(task)
    finally:
        w.close()
    tpl = os.path.join(p, "decide_%s.json" % task)
    if c["disagreed"] and not os.path.exists(tpl):
        _new(tpl, json.dumps({"task": task, "cells": {d["cell"]: None for d in c["disagreed"]},
                              "note": "Replace each null with the figure the adjudicator reads on the form, or leave null if it cannot be read. Say how each was settled."}, indent=1))
        c["decide_template"] = tpl
    return c


def decide(p, task, f):
    a = json.load(open(f, encoding="utf-8-sig"))
    w = _v(p, "adjudicator-1")
    try:
        if a["task"] != task:
            raise SystemExit("the file is for task %s" % a["task"])
        return w.decide(task, a["cells"], a["note"])
    finally:
        w.close()


def findings(p):
    w = _v(p, "auditor-1")
    try:
        _, t = w._tstate()
        got = {k: w.report(k) for k in TASKS if k in t["decisions"]}
    finally:
        w.close()
    out = {"note": "Arithmetic on signed forms as read by two people and settled by a third. Not a statement about cause, intent or outcome.", "results": []}
    if TASKS[0] in got:
        A = got[TASKS[0]]
        out["results"].append({"test": "1. EC8D(A): state rows against the form's own TOTAL row", "decision_event": A["decision_event"], "columns": A["addup"]})
        tot = A["values"]["TOTAL"]
        out["results"].append({"test": "2. EC8D(A) TOTAL row against the declared national figures", "declared_source": DECLARED["source"],
                               "columns": addup.check_parent({"parent": DECLARED["values"], "parts": {"EC8D(A) TOTAL": {c: tot.get(c) for c in DECLARED["values"]}}})})
    if TASKS[1] in got:
        B = got[TASKS[1]]
        if TASKS[0] in got:
            out["results"].append({"test": "3. EC8D(A) Akwa Ibom row against Akwa Ibom EC8D TOTAL row",
                                   "columns": addup.check_parent({"parent": {c: B["values"]["TOTAL"].get(c) for c in ("APC", "LP", "NNPP", "PDP")},
                                                                  "parts": {"EC8D(A) AKWA IBOM": got[TASKS[0]]["values"]["AKWA IBOM"]}})})
        out["results"].append({"test": "4. Akwa Ibom EC8D: LGA rows against the form's own TOTAL row", "decision_event": B["decision_event"], "columns": B["addup"]})
    path = os.path.join(p, "findings_001.json")
    json.dump(out, open(path, "w"), indent=1)
    out["written"] = path
    return out


def main(argv=None):
    ap = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    s = ap.add_subparsers(dest="cmd", required=True)
    s.add_parser("setup").add_argument("private")
    x = s.add_parser("load"); x.add_argument("private"); x.add_argument("pdf")
    x = s.add_parser("read"); x.add_argument("private"); x.add_argument("task", choices=TASKS); x.add_argument("reader", choices=("reader-a", "reader-b")); x.add_argument("file")
    x = s.add_parser("compare"); x.add_argument("private"); x.add_argument("task", choices=TASKS)
    x = s.add_parser("decide"); x.add_argument("private"); x.add_argument("task", choices=TASKS); x.add_argument("file")
    s.add_parser("findings").add_argument("private")
    x = s.add_parser("anchor"); x.add_argument("private"); x.add_argument("workspace"); x.add_argument("--stamp", action="store_true")
    x = s.add_parser("pack"); x.add_argument("private"); x.add_argument("workspace"); x.add_argument("task", choices=TASKS); x.add_argument("out")
    a = ap.parse_args(argv)
    if a.cmd == "setup":
        r = setup(a.private)
    elif a.cmd == "load":
        r = load(a.private, a.pdf)
    elif a.cmd == "read":
        r = read(a.private, a.task, a.reader, a.file)
    elif a.cmd == "compare":
        r = compare(a.private, a.task)
    elif a.cmd == "decide":
        r = decide(a.private, a.task, a.file)
    elif a.cmd == "findings":
        r = findings(a.private)
    else:
        env = dict(os.environ, CIVICLENS_PILOT_TOKEN=_tokens(a.private)["auditor-1"])
        vault = os.path.join(a.private, "vault.sqlite")
        r = VL.anchor(a.workspace, vault, env=env, checkpoint=True, stamp=a.stamp) if a.cmd == "anchor" else VL.pack(a.workspace, vault, a.task, a.out, include_files=True, env=env)
    print(json.dumps(r, indent=1, default=str))
    return 0


if __name__ == "__main__":
    sys.exit(main())
