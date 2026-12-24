#!/usr/bin/env python3
"""Check that a CivicLens history has not been edited.

    python verify_chain.py changelog.jsonl [anchors.txt ...] [known_breaks.json]

Every line of changelog.jsonl carries the hash of the line before it, so changing, removing or reordering any earlier
line breaks every link after it. anchors.txt lists the head hash at the time of each release. Keep a copy of anchors.txt
somewhere the publisher does not control (another host, a public repository, an email to yourself). Later, check the
published history against your copy: any rewrite of history that was already anchored is reported.

Standard library only, about 100 lines, so anyone can read it. The same rule is implemented in the browser on the
website's Verify page. Exit code 0 means the history is intact, 1 means a problem was found.
"""
import hashlib
import json
import sys

GENESIS = "0" * 64


def canonical(o):
    return json.dumps(o, sort_keys=True, separators=(",", ":"), ensure_ascii=False)


def link(prev, entry):
    """Hash of one entry: sha256(previous hash, newline, canonical JSON of the entry without prev and hash)."""
    core = {k: v for k, v in entry.items() if k not in ("prev", "hash")}
    return hashlib.sha256((prev + "\n" + canonical(core)).encode("utf-8")).hexdigest()


def h_alt(entry):
    """The hash an entry should carry if its content is untouched, computed from the entry's own stated previous hash (used to confirm an acknowledged line was not edited afterwards)."""
    return link(entry.get("prev") or "", entry)


def check(changelog_text, anchors_text=None, acknowledged=None):
    """Returns dict: ok, length, head, heads (hash after each line), legacy (lines written before chaining), problems."""
    problems, heads, legacy, breaks, known = [], [], 0, [], []
    ack = {(int(a["line"]), a["prev"], a["hash"]) for a in (acknowledged or []) if isinstance(a, dict) and "line" in a}
    prev = GENESIS
    for i, raw in enumerate(changelog_text.splitlines(), 1):
        if not raw.strip():
            continue
        try:
            entry = json.loads(raw)
            if not isinstance(entry, dict):
                raise ValueError("not an object")
        except ValueError:
            problems.append("line %d is not valid JSON" % i)
            heads.append(prev)
            continue
        h = link(prev, entry)
        if "hash" in entry:
            if entry.get("prev") != prev:
                breaks.append({"line": i, "prev": entry.get("prev"), "hash": entry.get("hash"), "expected_prev": prev})
                if (i, entry.get("prev"), entry.get("hash")) in ack and entry["hash"] == h_alt(entry):
                    known.append(i)     # a break that was openly acknowledged, and this exact line is unchanged since
                else:
                    problems.append("line %d: the link to the previous entry is broken (an earlier line was changed, removed or moved)" % i)
            if entry["hash"] != h and entry.get("prev") == prev:
                problems.append("line %d: the entry's content does not match its hash (it was edited)" % i)
            prev = entry["hash"]
        else:
            legacy += 1
            prev = h
        heads.append(prev)
    if anchors_text is not None:
        last = 0
        for raw in anchors_text.splitlines():
            raw = raw.strip()
            if not raw or raw.startswith("#"):
                continue
            parts = raw.split()
            if len(parts) != 3 or not parts[1].isdigit():
                problems.append("anchor line not understood: %s" % raw[:80])
                continue
            n = int(parts[1])
            if n < last:
                problems.append("anchor at %s goes backwards" % parts[0])
            last = max(last, n)
            if n > len(heads):
                problems.append("anchor at %s refers to %d entries but the history has %d (entries were removed)" % (parts[0], n, len(heads)))
            elif n == 0 or heads[n - 1] != parts[2]:
                problems.append("anchor at %s does not match the history at entry %d (the history was rewritten)" % (parts[0], n))
    return {"ok": not problems, "length": len(heads), "head": prev, "heads": heads, "legacy": legacy, "problems": problems, "breaks": breaks, "acknowledged_lines": known}


def main(argv=None):
    argv = sys.argv[1:] if argv is None else argv
    if not argv:
        print(__doc__)
        return 2
    with open(argv[0], encoding="utf-8") as fh:
        text = fh.read()
    bad = 0
    ack = []
    rest = []
    for a in argv[1:]:
        if a.replace("\\", "/").rsplit("/", 1)[-1] == "known_breaks.json":     # openly acknowledged breaks, published next to the history
            with open(a, encoding="utf-8") as fh:
                ack += (json.load(fh).get("breaks") or [])
        else:
            rest.append(a)
    for ap in (rest or [None]):
        anchors = None
        if ap:
            with open(ap, encoding="utf-8") as fh:
                anchors = fh.read()
        r = check(text, anchors, ack)
        print("%s: %d entries, head %s%s" % (ap or "history only", r["length"], r["head"][:16],
                                              (" (%d older entries had no chain and are included as is)" % r["legacy"]) if r["legacy"] else ""))
        for n in r.get("acknowledged_lines") or []:
            why = next((a.get("reason", "") for a in ack if int(a.get("line", -1)) == n), "")
            print("  ACKNOWLEDGED BREAK: line %d does not link to the line before it. It was found and recorded openly; nothing was edited or removed. Reason given: %s" % (n, why))
        for p in r["problems"]:
            print("  PROBLEM:", p)
        print("  " + ("intact" if r["ok"] else "NOT intact"))
        bad += 0 if r["ok"] else 1
    return 1 if bad else 0


if __name__ == "__main__":
    sys.exit(main())
