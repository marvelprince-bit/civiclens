#!/usr/bin/env python3
"""Runner: one continuous cycle that chains everything, with no manual step between stages.

    py runner.py once WORKSPACE            run one full cycle now
    py runner.py loop WORKSPACE [--every 600]   repeat forever; a stage that fails is logged and the next stage still runs
    py runner.py status WORKSPACE          the last cycles, stage by stage

One cycle: collect public sources (crawler, robots.txt and delays respected), ingest saved INEC ward responses you listed, archive result forms, read forms with the AI, compare public photos of
posted forms with the portal figures, refresh the discrepancy log, update the flag archive (including coverage gaps), run DeepDiscovery, find names in saved reports, rebuild the site,
and sign a checkpoint of the public history. Every stage is optional and says why it was skipped. A failed stage never stops the cycle and is written to public/cycles.json and shown on the coverage page.

Settings (sources.json), all optional:
  "runner": {"phase": "election", "online": true, "elections": ["pres-2027"], "saved_dirs": [{"path": "C:/civiclens/saved", "election": "pres-2027"}], "archive_limit": 200, "read_limit": 500}
The signing key for checkpoints comes from the environment variable CIVICLENS_SIGNING_KEY. If it is not set the checkpoint stage is skipped and says so. Nothing here logs in to any site.
Only one cycle runs at a time (runner.lock). In `loop`, each cycle is a process of its own: if a stage hangs, crashes or runs out of memory, only that cycle ends, the stage is left out for
a while and everything else goes on. Detection delay is whatever the interval and the sources allow; it is measured and reported, not promised.
"""
import argparse
import json
import os
import subprocess
import sys
import time
import traceback

import investigator as inv

try:
    import fcntl
except ImportError:                                               # Windows
    fcntl = None
    import msvcrt

LOCK, STAGE, TROUBLE = "runner.lock", "runner_stage.json", "runner_trouble.json"
HELD, NOW = {}, {}


def _stage(name, fn, log):
    t0 = time.time()
    d, bad = NOW.get("d"), NOW.get("trouble") or {}
    if (bad.get(name) or {}).get("skip", 0) > 0:
        bad[name]["skip"] -= 1
        _write(os.path.join(d, TROUBLE), bad)
        _skip(name, "left out this time: %s on %s. It is tried again soon." % (bad[name].get("why"), (bad[name].get("at") or "")[:16]), log)
        return
    if d:
        _write(os.path.join(d, STAGE), {"stage": name, "since": t0, "cycle": NOW.get("started")})
    try:
        r = fn()
        log.append({"stage": name, "ok": True, "seconds": round(time.time() - t0, 2), "result": r})
    except (Exception, SystemExit) as e:
        log.append({"stage": name, "ok": False, "seconds": round(time.time() - t0, 2), "error": ("%s: %s" % (type(e).__name__, e))[:300], "trace": traceback.format_exc()[-600:]})
    if name in bad and log[-1]["ok"]:                             # it finished, so it is trusted again
        del bad[name]
        _write(os.path.join(d, TROUBLE), bad)


def _skip(name, why, log):
    log.append({"stage": name, "ok": True, "skipped": why, "seconds": 0})


def _elections(d, conf):
    import results as R
    want = (conf.get("runner") or {}).get("elections")
    if want:
        return list(want)
    if not os.path.exists(os.path.join(d, "ledger.sqlite")):
        return []
    db = R.open_results_db(d)
    try:
        return [r[0] for r in db.execute("SELECT DISTINCT election FROM irev_forms UNION SELECT DISTINCT election FROM pu_units").fetchall()]
    except Exception:
        return []
    finally:
        db.close()


def cycle(d, now=None):
    conf = inv.load_config(d)
    rc = conf.get("runner") or {}
    log, started = [], now or inv.now()
    NOW.update(d=d, started=started, trouble=trouble(d))
    have_ai = bool((conf.get("reader") or {}).get("providers") or (conf.get("reader") or {}).get("backend"))

    phase = rc.get("phase", "election")
    if phase == "auto":                                   # by the calendar: before, during and after the 2027 general elections
        today = (started or inv.now())[:10]
        phase = "before" if today < "2027-01-16" else ("election" if today <= "2027-02-28" else "after")
    if (conf.get("crawl") or {}).get("seeds") and rc.get("online", True):
        import crawler
        _stage("discover and collect (crawler)", lambda: (lambda s: {k: (len(v) if isinstance(v, list) else v) for k, v in s.items() if k != "errors"})(crawler.crawl(d)), log)
    else:
        _skip("discover and collect (crawler)", "no crawl.seeds in settings or runner.online is false", log)
    _stage("collect", lambda: (lambda s, n, f: s)(*inv.run_once(d, phase, bool(rc.get("online", True)))), log)

    import irev
    sd = rc.get("saved_dirs") or []
    if sd:
        for item in sd:
            _stage("ingest saved responses (%s)" % item.get("election"), lambda item=item: irev.ingest(d, [item["path"]], election=item.get("election")), log)
    else:
        _skip("ingest saved responses", "no runner.saved_dirs listed", log)

    els = _elections(d, conf)
    own = ((conf.get("results") or {}).get("auto") or {}).get("enabled") and ((conf.get("results") or {}).get("auto") or {}).get("archive", True)
    if own:
        _skip("archive forms", "the INEC collector (irev_auto.py, its own service) lists and keeps the forms", log)
    for el in els if not own else []:
        _stage("archive forms (%s)" % el, lambda el=el: irev.archive(d, el, limit=int(rc.get("archive_limit", 200))), log)
    if have_ai:
        import reader
        for el in els:
            _stage("read forms (%s)" % el, lambda el=el: reader.run(d, el, limit=int(rc.get("read_limit", 500))), log)
        import citizen
        _stage("compare public photos with portal figures", lambda: citizen.run(d), log)
    else:
        _skip("read forms", "no AI provider configured", log)
        _skip("compare public photos", "no AI provider configured", log)

    import disc
    _stage("refresh discrepancy log", lambda: disc.refresh(d), log)
    import flagarchive
    _stage("update flag archive", lambda: flagarchive.run(d), log)
    if have_ai:
        import deepdiscovery
        _stage("DeepDiscovery", lambda: deepdiscovery.run(d), log)
        import named
        _stage("find names in saved reports (private candidates)", lambda: named.extract(d), log)
    else:
        _skip("DeepDiscovery", "no AI provider configured", log)
        _skip("find names in saved reports", "no AI provider configured", log)
    import investigate
    _stage("investigate (understand, connect, investigate, challenge, verify, publish, remember)", lambda: investigate.run(d), log)
    import livefeed, holdings, twin
    _stage("read saved news and live blogs for ward results (reported, not INEC)", lambda: livefeed.run(d, os.environ), log)
    _stage("collect names and places into the private store (nothing public until approved)", lambda: holdings.collect_new(d, os.environ), log)
    _stage("digital twin: coverage, predictions, missing forms", lambda: twin.run(d), log)
    import rigger, partners
    _stage("red team: attack our own checks in a scratch copy", lambda: rigger.run(d), log)
    _stage("count public posts and partner sheets (copies of one photo count once)", lambda: partners.export(partners.open_db(d), d), log)
    import earlywarning
    _stage("early warning: announcements and spending in archived government pages", lambda: earlywarning.run(d), log)
    import election_data
    _stage("historical election data (five investigations on the structured record)", lambda: election_data.analyse(d), log)
    import ocds
    _stage("import procurement records found in the archive", lambda: ocds.scan(d), log)
    _stage("check procurement records", lambda: ocds.check(d), log)
    import hypotheses
    _stage("re-run standing questions", lambda: hypotheses.run_all(d, only_standing=True), log)
    if rc.get("integrity_proofs") is True:
        import integrity_workspace
        import hashlib
        for el in els:
            target = os.path.join(d,"private_proofs",hashlib.sha256(el.encode()).hexdigest()+".json")
            _stage("private documentary proof (%s)" % el, lambda el=el,target=target: {k:v for k,v in integrity_workspace.run(d,el,target).items() if k != "private_output"}, log)
    else:
        _skip("private documentary proofs", "runner.integrity_proofs is not enabled", log)
    import human_queue
    _stage("put everything that is not clear on the list for a person (private, nothing discarded)", lambda: human_queue.run(d), log)
    import named_cases
    _stage("publish approved named cases and approved private-store items", lambda: {"cases": named_cases.export(named_cases.open_db(d), d), "items": holdings.export(holdings.open_db(d), d)}, log)
    import civiclens_site
    import social
    _stage("daily digest cards (only when due)", lambda: social.prepare(d), log)
    _stage("rebuild site", lambda: (civiclens_site.build(d), "built")[1], log)
    _stage("post the daily digest (X and Instagram; off unless enabled)", lambda: social.run(d), log)
    import merkle
    if os.environ.get(merkle.ENV):
        _stage("sign checkpoint", lambda: (lambda c: c and {"size": c["size"], "root": c["root"]} or "no new entries")(merkle.checkpoint(d)), log)
    else:
        _skip("sign checkpoint", "%s is not set" % merkle.ENV, log)
    import anchor
    _stage("independent timestamp of the newest checkpoint", lambda: anchor.stamp(d), log)

    rec = {"started": started, "finished": inv.now(), "failed": [x["stage"] for x in log if not x["ok"]], "stages": log}
    p = os.path.join(d, "public", "cycles.json")
    _write(p, (_read(p, []) + [rec])[-100:])
    NOW.clear()
    if os.path.exists(os.path.join(d, STAGE)):
        os.remove(os.path.join(d, STAGE))
    return rec


def _lock(d):
    """Only one cycle at a time. The lock belongs to the running process and the system lets go of it when that process ends, however it ends, so a crash, a restart or a reused process
    number can never leave the investigator locked out."""
    p = os.path.join(d, LOCK)
    fh = open(p, "a+")
    try:
        if fcntl:
            fcntl.flock(fh, fcntl.LOCK_EX | fcntl.LOCK_NB)
        else:
            fh.seek(0); msvcrt.locking(fh.fileno(), msvcrt.LK_NBLCK, 1)
    except OSError:
        fh.close()
        return False
    HELD[d] = fh
    return True


def _unlock(d):
    fh = HELD.pop(d, None)
    if fh:
        fh.close()


def once(d):
    if not _lock(d):
        return {"skipped": "another cycle is running (runner.lock)"}
    try:
        return cycle(d)
    finally:
        _unlock(d)


# ------------------------------------------------------------------ the loop looks after itself
def _read(p, default):
    try:
        with open(p, encoding="utf-8") as fh:
            return json.load(fh)
    except (OSError, ValueError):
        return default


def _write(p, obj):
    os.makedirs(os.path.dirname(p), exist_ok=True)
    with open(p + ".tmp", "w", encoding="utf-8") as fh:
        json.dump(obj, fh, indent=1, ensure_ascii=False, default=str)
    os.replace(p + ".tmp", p)


def trouble(d):
    return _read(os.path.join(d, TROUBLE), {})


def _blame(d, why, certain=True):
    """Called when a cycle ended without finishing. The stage it was in is written down and left out of the next cycles (1, then 2, 4 ... at most 24), so one bad document or
    website cannot stop everything else. A plain restart counts only when it hits the same stage twice in a row."""
    p = os.path.join(d, STAGE)
    st = _read(p, {})
    if not st.get("stage"):
        return None
    t = trouble(d)
    x = t.setdefault(st["stage"], {"times": 0, "skip": 0, "suspect": 0})
    x["suspect"] += 1
    if certain or x["suspect"] >= 2:
        x.update(times=x["times"] + 1, suspect=0)
        x["skip"] = min(24, 2 ** (x["times"] - 1))
    x.update(why=why, at=inv.now())
    _write(os.path.join(d, TROUBLE), t)
    os.remove(p)
    old = _read(os.path.join(d, "public", "cycles.json"), [])
    _write(os.path.join(d, "public", "cycles.json"), (old + [{"started": st.get("cycle"), "finished": inv.now(), "stopped": True, "failed": ["%s (stopped: %s)" % (st["stage"], why)], "stages": []}])[-100:])
    return st["stage"]


def watch(d, stage_minutes=90, argv=None, poll=2.0):
    """Runs one cycle in a process of its own and stops it if one stage takes too long. Returns what happened."""
    _blame(d, "the service was restarted while this was running", certain=False)
    p = subprocess.Popen(argv or [sys.executable, os.path.abspath(__file__), "once", d], start_new_session=True)
    why = None
    try:
        while p.poll() is None:
            st = _read(os.path.join(d, STAGE), {})
            if st.get("since") and time.time() - st["since"] > stage_minutes * 60:
                why = "it took more than %g minutes" % stage_minutes
                _end(p)
                break
            time.sleep(poll)
    except BaseException:
        _end(p)
        raise
    if why is None and p.returncode:
        why = "it ran out of memory or was killed" if p.returncode in (-9, 137) else "it crashed (%s)" % p.returncode
    stage = _blame(d, why) if why else None
    return {"stopped": stage or "before the first stage", "why": why} if why else {"ok": True}


def _end(p):
    if os.name == "nt":
        p.kill()
    else:
        try:
            os.killpg(p.pid, 9)                                    # its helpers (PDF tools, ffmpeg) go with it
        except ProcessLookupError:
            pass
    p.wait()


def status(d):
    p = os.path.join(d, "public", "cycles.json")
    return json.load(open(p, encoding="utf-8")) if os.path.exists(p) else []


def main(argv=None):
    ap = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    sub = ap.add_subparsers(dest="cmd", required=True)
    a = sub.add_parser("once"); a.add_argument("dir")
    b = sub.add_parser("loop"); b.add_argument("dir"); b.add_argument("--every", type=int, default=600)
    c = sub.add_parser("status"); c.add_argument("dir")
    x = ap.parse_args(argv)
    if x.cmd == "once":
        r = once(x.dir)
        print(json.dumps({k: r[k] for k in r if k != "stages"} if "stages" in r else r, indent=1))
        for s in r.get("stages", []):
            print("%-60s %s" % (s["stage"], "ok" if s["ok"] and not s.get("skipped") else ("skipped: " + s["skipped"] if s.get("skipped") else "FAILED: " + s["error"])))
    elif x.cmd == "loop":
        while True:
            limit = float((inv.load_config(x.dir).get("runner") or {}).get("stage_minutes", 90))
            print(inv.now(), watch(x.dir, limit), flush=True)
            time.sleep(x.every)
    else:
        for r in status(x.dir)[-5:]:
            print(r["started"], "failed:", r["failed"] or "none")
    return 0


if __name__ == "__main__":
    sys.exit(main())
