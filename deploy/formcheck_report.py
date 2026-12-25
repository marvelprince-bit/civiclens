"""Prints ai_autocheck.json in plain language."""
import json
import sys


def report(d):
    m, out = d["measured"], []
    n, bad = m.get("forms_read") or 0, m.get("forms_failed") or 0
    out.append("RESULT: %d of %d forms read. The two readers gave the same number in %s of the boxes." % (
        n, n + bad, "%.0f%%" % (100 * m["cell_agreement"]) if m.get("cell_agreement") is not None else "none"))
    c = m.get("checks") or {}
    out.append("Add-up checks: %d pass, %d fail, %d cannot be decided." % (c.get("passes", 0), c.get("fails", 0), c.get("undetermined", 0)))
    for p in d.get("per_form") or []:
        out.append("")
        out.append("%s: same number in %d of %d boxes" % (p["form"], p["agree"], p["cells"]))
        for model, k in sorted((p.get("unread_by_model") or {}).items()):
            out.append("   %s left %d boxes unread" % (model, k))
        for k, v in (p.get("sample") or {}).items():
            out.append("   %-24s %s" % (k.split("|")[0], "  |  ".join("unread" if x is None else str(x) for x in v)))
    for f in d.get("forms_failed") or []:
        out.append(""); out.append("%s: NOT READ. %s" % (f["form"], f["error"]))
    return "\n".join(out)


if __name__ == "__main__":
    print(report(json.load(open(sys.argv[1]))))
