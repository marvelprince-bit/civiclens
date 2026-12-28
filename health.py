"""Is every part of CivicLens still working? /status shows it in plain words; /health answers 200 when all is well and 503 when something has stopped, so any free uptime monitor can send an email.

    python health.py DIR

Each part leaves a trace when it finishes a round (a file it rewrites). A part whose trace is too old has stopped, whatever the server says about its service being "active".
"""
import html
import json
import os
import shutil
import sys
import time

import investigator as inv

E = html.escape


def _json(d, *p):
    try:
        with open(os.path.join(d, "public", *p), encoding="utf-8") as fh:
            return json.load(fh)
    except (OSError, ValueError):
        return None


def _age(d, *p):
    try:
        return time.time() - os.path.getmtime(os.path.join(d, "public", *p))
    except OSError:
        return None


def _ago(s):
    m = int(s // 60)
    return "just now" if m < 1 else "%d min ago" % m if m < 120 else "%d hours ago" % (m // 60) if m < 2880 else "%d days ago" % (m // 1440)


def election_time(conf, today=None):
    """On polling day and the days after it, the INEC collector must be working too."""
    t = today or inv.now()[:10]
    return any(a <= t <= b for a, b in (conf.get("ai_reader") or {}).get("no_cap_days") or [["2027-01-16", "2027-01-19"], ["2027-02-06", "2027-02-09"]])


def check(d, today=None):
    try:
        conf = inv.load_config(d)
    except (OSError, ValueError):
        conf = {}
    out = []

    def part(name, age, hours, what):
        ok = age is not None and age < hours * 3600
        out.append({"part": name, "ok": ok, "says": "Working. %s %s." % (what, _ago(age)) if ok else "Stopped. %s %s." % (what, _ago(age)) if age is not None else "Has not finished a round yet."})

    done = [c for c in _json(d, "cycles.json") or [] if not c.get("stopped")]
    age = max(0, time.time() - time.mktime(time.strptime(done[-1]["finished"][:19], "%Y-%m-%dT%H:%M:%S")) + time.timezone) if done and done[-1].get("finished") else None
    part("Investigator", age, 3, "Last full round")
    left = inv_trouble(d)
    if left:
        names = ["%s (%s)" % (k, v.get("why")) for k, v in left.items() if v.get("times")]
        out[-1]["says"] += " Left out for now: %s." % "; ".join(names) if names else ""
    part("Checks on result forms", _age(d, "agents", "status.json"), 2, "Last round")
    if election_time(conf, today):
        part("INEC form collector", _age(d, "inec_collection.json"), 2, "Last pass")
    import broadcast
    if broadcast.on_today(conf.get("broadcast") or {}, today):
        j, a = _json(d, "agents", "listener_status.json"), _age(d, "agents", "listener_status.json")
        part("Broadcast listener", a, .25, "Last look")
        if out[-1]["ok"]:
            ch = (j or {}).get("channels") or []
            rec = sum(1 for c in ch if c["state"] == "recording")
            out[-1].update(ok=rec > 0, says="%d of %d channels recording." % (rec, len(ch)) + "".join(" %s: %s%s." % (c["name"], c["state"], " (%s)" % c["problem"] if c.get("problem") else "") for c in ch if c["state"] != "recording"))
            if (j.get("speech") or {}).get("problem"):
                out[-1].update(ok=False, says=out[-1]["says"] + " Turning speech into words has a problem: %s." % j["speech"]["problem"])
    free = shutil.disk_usage(d).free / 1e9
    out.append({"part": "Disk space", "ok": free >= 5, "says": "%.0f GB free." % free if free >= 5 else "Nearly full: %.1f GB free." % free})
    return {"ok": all(x["ok"] for x in out), "at": inv.now(), "parts": out}


def inv_trouble(d):
    try:
        with open(os.path.join(d, "runner_trouble.json"), encoding="utf-8") as fh:
            return json.load(fh)
    except (OSError, ValueError):
        return {}


def page(d):
    import unitpage as UP
    c = check(d)
    return UP._wrap("Is CivicLens working?", "<meta http-equiv='refresh' content='60'><h1>%s</h1><table><tr><th>Part</th><th></th><th>What it says</th></tr>%s</table><p class=m>Checked %s UTC. This page looks again every minute.</p>" % (
        "Everything is working" if c["ok"] else "Something has stopped", "".join("<tr><td>%s</td><td><b style='color:%s'>%s</b></td><td>%s</td></tr>" % (E(p["part"]), "#14532d" if p["ok"] else "#b42318", "Working" if p["ok"] else "Needs a look", E(p["says"])) for p in c["parts"]), E(c["at"][:16].replace("T", " "))))


if __name__ == "__main__":
    c = check(sys.argv[1])
    for p in c["parts"]:
        print("%-24s %s" % (p["part"], p["says"]))
    sys.exit(0 if c["ok"] else 1)
