#!/usr/bin/env python3
"""Two-reader transcription of signed forms inside the evidence vault (evidence_workflow.py), with add-up checks on the result.

Same vault, keys and accounts as evidence_workflow.py (CIVICLENS_PILOT_KEY, CIVICLENS_PILOT_TOKEN). Actions:

    py transcribe.py VAULT document --input DOC.json --file FORM.pdf      intake/admin: store a reference document (a certified copy, a report) with its provenance
    py transcribe.py VAULT task --input TASK.json                         admin/adjudicator: define which cells of which page two people must read
    py transcribe.py VAULT template --input '{"task":"T"}' --output T.csv  anyone with an account: a blank sheet for a reader
    py transcribe.py VAULT read --input '{"task":"T"}' --file filled.csv   reviewer: record your own reading (one per reviewer; ? for each unreadable digit, ? alone for an unreadable cell)
    py transcribe.py VAULT desk --input '{"task":"T"}'                    reviewer sees only their own reading until two are in; others see all
    py transcribe.py VAULT compare --input '{"task":"T"}'                 adjudicator/auditor/admin: cell-by-cell agreement and add-up checks on agreed cells
    py transcribe.py VAULT decide --input DECIDE.json                     adjudicator (not one of the readers): settle every disagreed cell; add-up checks run on the result
    py transcribe.py VAULT report --input '{"task":"T"}'                  the final table and its add-up results
    py transcribe.py VAULT verify                                         admin/auditor: chain and object inventory, documents included

DOC.json:  {"submission": "EV-001", "source": "who supplied it and how", "provenance": {...free description: certification, dates, FOI reference...}}
TASK.json: {"task": "T", "document": "EV-001", "pages": "2", "title": "...", "rows": [...], "cols": [...], "total": "TOTAL", "instructions": "..."}
DECIDE.json: {"task": "T", "cells": {"ROW|COL": 123 or null}, "note": "why"}

Rules: the two readings must come from two different reviewer accounts, neither sees the other's figures first, an unreadable digit is written ? and the
readable digits around it are kept (never guessed, never zero). Where the readers agree digit by digit the readable digits are kept and any digit either marked ? stays ?;
a digit they read differently goes to the adjudicator. The add-up checks then use ranges, so a column is called "does not add up" only when no value of the unreadable
digits could make it add up. The adjudicator may also settle a cell as partly read ("31?468") or unread (null); the adjudicator cannot be one of the readers, and nothing is overwritten: a later decision needs a recorded challenge.
Distinct accounts do not prove distinct people; choose readers who do not work together on this.
"""
import argparse
import csv
import io
import json
import os
import sys

import addup
from evidence_workflow import Workflow, canon, ident, media, read_file, require, secure_path, sha, text, MAX_BYTES, MAX_JSON


def _cell(v):
    try:
        v = addup.normal(v)
    except ValueError as e:
        raise ValueError(str(e))
    require(v is None or isinstance(v, str) or v <= 10 ** 12, "count out of range")
    return v


def merge(x, y):
    """Agreement of two readings of one cell, digit by digit. Returns (agreed_value, conflict).
    A digit both readers read the same is kept; a digit either reader marked ? stays ?; a digit they read differently is a conflict."""
    if x is None or y is None:
        return None, False
    sx, sy = str(x), str(y)
    if len(sx) != len(sy):
        return None, True
    out = []
    for a, b in zip(sx, sy):
        if a == "?" or b == "?":
            out.append("?")
        elif a == b:
            out.append(a)
        else:
            return None, True
    return addup.normal("".join(out)), False


class Vault(Workflow):
    def _tstate(self):
        s = self._state()
        t = {"documents": {}, "tasks": {}, "readings": {}, "decisions": {}, "challenges": {}}
        for e in s["events"]:
            k, d = e["kind"], e["data"]
            if k == "document":
                t["documents"][d["submission"]] = d
            elif k == "ttask":
                t["tasks"][d["task"]] = d
            elif k == "treading":
                t["readings"].setdefault(d["task"], {})[e["actor"]] = e
            elif k == "tdecision":
                t["decisions"][d["task"]] = e
            elif k == "tchallenge":
                t["challenges"].setdefault(d["task"], []).append(e)
        return s, t

    # ---- documents
    def document(self, submission, source, b, provenance=None):
        with self.tx():
            a = self.auth("intake", "admin")
            s, t = self._tstate()
            ident(submission); text(source)
            require(submission not in s["docs"], "submission ID already used for a polling-unit capture")
            m = media(b); digest = sha(b)
            d = {"submission": submission, "source": source, "sha256": digest, "mime": m, "bytes": len(b), "provenance": provenance or {}}
            require(len(canon(d)) <= MAX_JSON, "provenance too large")
            if submission in t["documents"]:
                require(t["documents"][submission] == d, "submission ID reused with different content or metadata")
                self._add(a, "duplicate_receipt", {"submission": submission}); return {"submission": submission, "sha256": digest, "new": False}
            ex = self.db.execute("SELECT ciphertext FROM objects WHERE sha=?", (digest,)).fetchone()
            if ex:
                require(self.crypt.decrypt(ex[0]) == b, "object corruption")
            else:
                self.db.execute("INSERT INTO objects VALUES(?,?)", (digest, self.crypt.encrypt(b)))
            e = self._add(a, "document", d)
            return {"submission": submission, "sha256": digest, "event": e["id"], "new": True}

    def document_bytes(self, submission):
        with self.tx():
            a = self.auth("admin", "auditor", "adjudicator", "reviewer", "extractor")
            s, t = self._tstate()
            require(submission in t["documents"], "unknown document")
            d = t["documents"][submission]
            b = self.crypt.decrypt(self.db.execute("SELECT ciphertext FROM objects WHERE sha=?", (d["sha256"],)).fetchone()[0])
            require(sha(b) == d["sha256"], "object corruption")
            self._add(a, "access", {"submission": submission, "operation": "document"})
            return b

    # ---- tasks
    def task(self, task, document, pages, title, rows, cols, total, instructions=""):
        with self.tx():
            a = self.auth("admin", "adjudicator")
            s, t = self._tstate()
            ident(task); text(title); text(str(pages), 50)
            require(document in t["documents"] or document in s["docs"], "unknown document")
            require(task not in t["tasks"], "task exists; tasks are immutable, use a new task ID")
            for lst in (rows, cols):
                require(type(lst) is list and 0 < len(lst) <= 2000 and len(set(lst)) == len(lst), "rows and columns must be unique lists")
                for x in lst:
                    require(type(x) is str and 0 < len(x) <= 100 and "|" not in x and "," not in x, "invalid label %r" % (x,))
            require(total in rows, "total row must be one of the rows")
            d = {"task": task, "document": document, "pages": str(pages), "title": title, "rows": rows, "cols": cols, "total": total, "instructions": instructions or ""}
            return self._add(a, "ttask", d)["id"]

    def template(self, task):
        with self.tx():
            self.auth("admin", "adjudicator", "reviewer", "auditor")
            s, t = self._tstate()
            require(task in t["tasks"], "unknown task")
            k = t["tasks"][task]
            f = io.StringIO()
            w = csv.writer(f, lineterminator="\n")
            w.writerow(["row"] + k["cols"])
            for r in k["rows"]:
                w.writerow([r] + [""] * len(k["cols"]))
            return f.getvalue()

    def _parse(self, k, csv_text):
        r = [x for x in csv.reader(io.StringIO(csv_text)) if any(c.strip() for c in x)]
        require(r and [c.strip() for c in r[0][1:]] == k["cols"], "columns must be exactly: " + ", ".join(k["cols"]))
        got = {}
        for line in r[1:]:
            lab = line[0].strip()
            require(lab in k["rows"] and lab not in got, "unexpected or repeated row %r" % lab)
            cells = [c for c in line[1:]] + [""] * (len(k["cols"]) - len(line) + 1)
            got[lab] = {c: _cell(cells[i]) for i, c in enumerate(k["cols"])}
        require(set(got) == set(k["rows"]), "missing rows: " + ", ".join(x for x in k["rows"] if x not in got))
        return got

    def read(self, task, csv_text):
        with self.tx():
            a = self.auth("reviewer")
            s, t = self._tstate()
            require(task in t["tasks"], "unknown task")
            k = t["tasks"][task]
            have = t["readings"].get(task, {})
            require(a not in have, "you have already recorded a reading for this task; readings are never overwritten")
            require(len(have) < 2 and task not in t["decisions"], "this task already has two readings")
            vals = self._parse(k, csv_text)
            e = self._add(a, "treading", {"task": task, "values": vals, "csv_sha256": sha(csv_text.encode())})
            return {"recorded": e["id"], "unreadable_cells": sum(v is None for r in vals.values() for v in r.values())}

    def desk(self, task):
        with self.tx():
            a = self.auth("reviewer", "adjudicator", "auditor", "admin")
            s, t = self._tstate()
            require(task in t["tasks"], "unknown task")
            role = self.db.execute("SELECT role FROM accounts WHERE id=?", (a,)).fetchone()[0]
            v = t["readings"].get(task, {})
            out = {"task": t["tasks"][task], "reading_count": len(v), "own_reading": v.get(a, {}).get("data")}
            if role != "reviewer" or len(v) >= 2:
                out["readings"] = {r: e["data"] for r, e in v.items()}
            self._add(a, "access", {"task": task, "operation": "tdesk"})
            return out

    def _compare(self, k, v):
        (ra, ea), (rb, eb) = sorted(v.items())[:2]
        A, B = ea["data"]["values"], eb["data"]["values"]
        agreed = {r: {} for r in k["rows"]}
        disagreed, partly = [], []
        for r in k["rows"]:
            for c in k["cols"]:
                x, y = A[r][c], B[r][c]
                v, conflict = merge(x, y)
                agreed[r][c] = v
                if conflict:
                    disagreed.append({"cell": r + "|" + c, ra: x, rb: y})
                elif v is None or isinstance(v, str):
                    partly.append({"cell": r + "|" + c, ra: x, rb: y, "kept_as": v})
        self._partly = partly
        return agreed, disagreed, (ra, rb)

    def compare(self, task):
        with self.tx():
            a = self.auth("adjudicator", "auditor", "admin")
            s, t = self._tstate()
            require(task in t["tasks"], "unknown task")
            k = t["tasks"][task]
            v = t["readings"].get(task, {})
            require(len(v) == 2, "two readings are needed; there are %d" % len(v))
            agreed, dis, readers = self._compare(k, v)
            checks = addup.check_table({"rows": k["rows"], "cols": k["cols"], "total": k["total"], "values": agreed})
            n = len(k["rows"]) * len(k["cols"])
            self._add(a, "access", {"task": task, "operation": "tcompare"})
            return {"task": task, "readers": readers, "cells": n, "agreed": n - len(dis), "disagreed": dis, "not_fully_read": self._partly,
                    "addup_on_agreed_cells": checks}

    def decide(self, task, cells, note):
        with self.tx():
            a = self.auth("adjudicator")
            s, t = self._tstate()
            require(task in t["tasks"], "unknown task")
            k = t["tasks"][task]
            v = t["readings"].get(task, {})
            require(len(v) == 2 and a not in v, "two readings by other accounts are required before an adjudicator decides")
            text(note)
            old = t["decisions"].get(task)
            require(old is None or any(c["data"]["decision"] == old["id"] for c in t["challenges"].get(task, [])), "existing decision not challenged")
            agreed, dis, _ = self._compare(k, v)
            need = {d["cell"] for d in dis}
            require(type(cells) is dict and set(cells) == need, "settle exactly the disagreed cells: " + ", ".join(sorted(need)))
            final = {r: dict(agreed[r]) for r in k["rows"]}
            for key, val in cells.items():
                r, c = key.split("|", 1)
                final[r][c] = _cell(val)
            checks = addup.check_table({"rows": k["rows"], "cols": k["cols"], "total": k["total"], "values": final})
            e = self._add(a, "tdecision", {"task": task, "values": final, "settled": cells, "note": note, "readings": [x["id"] for x in v.values()],
                                           "supersedes": old["id"] if old else None, "addup": checks})
            return {"decision": e["id"], "addup": checks}

    def tchallenge(self, task, note):
        with self.tx():
            a = self.auth("reviewer", "adjudicator", "auditor")
            s, t = self._tstate()
            d = t["decisions"].get(task)
            require(d is not None, "no decision to challenge")
            return self._add(a, "tchallenge", {"task": task, "decision": d["id"], "note": text(note)})["id"]

    def report(self, task):
        with self.tx():
            a = self.auth("adjudicator", "auditor", "admin", "publisher")
            s, t = self._tstate()
            d = t["decisions"].get(task)
            require(d is not None, "no decision yet")
            self._add(a, "access", {"task": task, "operation": "treport"})
            return {"task": t["tasks"][task], "decision_event": d["id"], "decided_at": d["at"], "values": d["data"]["values"], "addup": d["data"]["addup"]}

    def verify(self):
        with self.tx():
            self.auth("admin", "auditor")
            s, t = self._tstate()
            want = {d["sha256"] for d in s["docs"].values()} | {d["sha256"] for d in t["documents"].values()}
            for h in want:
                row = self.db.execute("SELECT ciphertext FROM objects WHERE sha=?", (h,)).fetchone()
                require(row is not None and sha(self.crypt.decrypt(row[0])) == h, "object missing or corrupt")
            actual = {r[0] for r in self.db.execute("SELECT sha FROM objects")}
            require(actual == want, "unexpected object inventory")
            return {"events": len(s["events"]), "objects": len(actual), "documents": len(t["documents"]), "tasks": len(t["tasks"]), "head": s["head"], "valid": True}


def main(argv=None):
    p = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    p.add_argument("vault")
    p.add_argument("action", choices=["document", "task", "template", "read", "desk", "compare", "decide", "challenge", "report", "verify"])
    p.add_argument("--input"); p.add_argument("--file"); p.add_argument("--output")
    a = p.parse_args(argv)
    key = os.environ.get("CIVICLENS_PILOT_KEY", "").encode()
    require(key, "set CIVICLENS_PILOT_KEY")
    args = {}
    if a.input:
        args = json.loads(open(a.input, encoding="utf-8-sig").read()) if os.path.exists(a.input) else json.loads(a.input)
    w = Vault(a.vault, key, os.environ.get("CIVICLENS_PILOT_TOKEN"))
    try:
        if a.action == "document":
            require(a.file, "--file required")
            r = w.document(args["submission"], args["source"], read_file(a.file, MAX_BYTES), args.get("provenance"))
        elif a.action == "task":
            r = w.task(args["task"], args["document"], args["pages"], args["title"], args["rows"], args["cols"], args["total"], args.get("instructions", ""))
        elif a.action == "template":
            out = w.template(args["task"])
            if a.output:
                require(not os.path.exists(a.output), "output exists; choose a new file")
                open(a.output, "w", encoding="utf-8", newline="").write(out); r = {"written": a.output}
            else:
                print(out, end=""); return 0
        elif a.action == "read":
            require(a.file, "--file required")
            r = w.read(args["task"], open(a.file, encoding="utf-8-sig").read())
        elif a.action == "desk":
            r = w.desk(args["task"])
        elif a.action == "compare":
            r = w.compare(args["task"])
        elif a.action == "decide":
            r = w.decide(args["task"], args["cells"], args["note"])
        elif a.action == "challenge":
            r = w.tchallenge(args["task"], args["note"])
        elif a.action == "report":
            r = w.report(args["task"])
        else:
            r = w.verify()
        print(json.dumps(r, indent=1, sort_keys=True, default=str))
        return 0
    finally:
        w.close()


if __name__ == "__main__":
    sys.exit(main())
