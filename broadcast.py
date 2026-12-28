"""Broadcast listener: records live collation broadcasts, writes down each announced result and files it beside the polling unit sheets. Nobody has to type or send a figure.

    python broadcast.py run DIR                       the service: watches every channel in settings
    python broadcast.py file DIR CHANNEL AUDIO_FILE   put one saved recording through the same steps (for testing on past announcements)
    python broadcast.py status DIR

For each channel: record in short pieces (ffmpeg), reconnect or move to its next address when a stream drops, turn each piece into text, find the stretch where an officer reads one area's result,
and file those figures (reported_totals.py). The ladder agent compares them with the sum of the polling unit sheets. Studio talk is skipped: a stretch counts only when it names an area in INEC's
list and gives at least three parties' votes. Every piece of audio and its text are kept, and the recording of each announcement is one file with its own fingerprint.

Speech tools mishear numbers. A heard figure counts as checked only when the party votes add up to the total valid votes read out with them, or a second channel gave the same figures, or a person
listened and agreed. Until then a mismatch goes to the "Waiting for you" list with its recording and is not shown as a mismatch.

Settings "broadcast": {"enabled": false, "days": [["2027-01-16","2027-01-20"]], "piece_seconds": 60, "max_minutes_per_day": 480,
  "speech": {"url": "https://api.groq.com/openai/v1/audio/transcriptions", "model": "whisper-large-v3-turbo", "key_env": "GROQ_API_KEY"},
  "channels": [{"name": "Benue state collation", "election": "gov2027", "level": "lga", "state": "Benue", "urls": ["https://.../live.m3u8"], "kind": "livestream"}]}
  level: what is being announced there: "lga" at a state collation centre, "state" at the national centre, "ward" at a local government centre.
  urls: the broadcaster's own stream or radio address. Pages of YouTube, Facebook, X, Instagram and TikTok are not taken: their terms do not allow a program to download the video. Ask the station for its
  stream address or its permission, or use radio.
"""
import datetime
import difflib
import hashlib
import json
import os
import re
import shutil
import signal
import subprocess
import sys
import tempfile
import time
from urllib.parse import urlparse

import ag_collation as COL
import agents as A
import figbind as FB
import human_queue as HQ
import investigator as inv
import listener as LS
import livefeed as LF
import parties as P
import reported_totals as RT

SCHEMA = (
    "CREATE TABLE IF NOT EXISTS bl_pieces(id INTEGER PRIMARY KEY AUTOINCREMENT, channel TEXT, started TEXT, sha256 TEXT, seconds REAL, UNIQUE(channel, started))",
    "CREATE TABLE IF NOT EXISTS bl_texts(piece INTEGER PRIMARY KEY, at TEXT, text TEXT)",
    "CREATE TABLE IF NOT EXISTS bl_place(channel TEXT PRIMARY KEY, piece INTEGER, at INTEGER)",
    "CREATE TABLE IF NOT EXISTS bl_found(id INTEGER PRIMARY KEY AUTOINCREMENT, channel TEXT, election TEXT, level TEXT, state TEXT, lga TEXT, ward TEXT, started TEXT, ended TEXT, text_sha256 TEXT, recording_sha256 TEXT, "
    "figures TEXT, outcome TEXT, at TEXT)")
NO_DOWNLOAD = ("youtube.com", "youtu.be", "facebook.com", "fb.watch", "x.com", "twitter.com", "instagram.com", "tiktok.com")
HEAD = {"lga": re.compile(r"\b(?:local\s+government(?:\s+area)?|l\.?\s?g\.?\s?a\b\.?)", re.I), "ward": re.compile(r"\bward\b", re.I), "state": re.compile(r"\bstate\b|\bfederal capital territory\b|\bf\.?c\.?t\b", re.I)}
QUIET, LONGEST = 2, 25                                            # pieces without a figure that end an announcement; pieces one announcement may last


def cfg(d):
    return A.config(d).get("broadcast") or {}


def ensure(db):
    db.executescript(RT.SCHEMA if "rt_reports" not in {r[0] for r in db.execute("SELECT name FROM sqlite_master")} else "")
    for s in SCHEMA:
        db.execute(s)
    for t in ("bl_pieces", "bl_texts", "bl_found"):
        for op in ("update", "delete"):
            db.execute("CREATE TRIGGER IF NOT EXISTS %s_no_%s BEFORE %s ON %s BEGIN SELECT RAISE(ABORT,'%s is write-once'); END" % (t, op, op.upper(), t, t))


def allowed(url):
    u = urlparse(url or "")
    h = (u.hostname or "").lower()
    if u.scheme not in ("http", "https") or not h:
        return "an address must start with http:// or https://"
    if any(h == x or h.endswith("." + x) for x in NO_DOWNLOAD):
        return "%s does not allow a program to download its videos; use the station's own stream or radio address" % h
    return ""


# ------------------------------------------------------------------ words into figures
SPOKEN = [(re.compile(r"(?<![A-Za-z])" + r"[\s.\-]{0,2}".join(c for c in code) + r"\b\.?(?![A-Za-z])"), code) for code in sorted(P.NAMES, key=len, reverse=True) if len(code) > 1 and code.isalpha()]


def spoken(text):
    """What was said, as it would be printed: "A P C, twelve thousand four hundred and fifty" becomes "APC, 12450"."""
    t = text or ""
    for rx, code in SPOKEN:
        t = rx.sub(code, t)
    return LS.digits_form(t)


def places(db, election, channel):
    """The names that can be announced on this channel: {normal name: (state, lga, ward)}; a name two places share is left out unless the state is set."""
    lv, st = channel.get("level") or "lga", RT.norm_area(channel.get("state"))
    out = {}
    for s, l, w, _ in COL.unit_areas(db, election).values():
        if st and RT.norm_area(s) != st:
            continue
        if lv == "ward" and channel.get("lga") and RT.norm_area(l) != RT.norm_area(channel["lga"]):
            continue
        a = {"state": (s, "", ""), "lga": (s, l, ""), "ward": (s, l, w)}[lv]
        out.setdefault(RT.norm_area(a[{"state": 0, "lga": 1, "ward": 2}[lv]]), set()).add(a)
    if lv == "state":
        for k in [k for k in out if "federal capital" in k or k == "fct"]:
            out["fct"] = out["federal capital territory"] = out[k]
    return {k: next(iter(v)) for k, v in out.items() if k and len(v) == 1}


def place_at(names, text, m, level):
    """The place a heading names: the words just before it ("Gboko Local Government") or just after it ("Local Government of Gboko")."""
    if level == "state" and "state" not in m.group(0).lower():
        return names.get("fct"), m.start(), "FCT"
    before = re.findall(r"[A-Za-z][\w'’/\-]*", re.split(r"[.;:!?]\s", text[max(0, m.start() - 60):m.start()])[-1])
    after = re.findall(r"[A-Za-z][\w'’/\-]*", re.sub(r"^\s*(?:area)?\s*(?:of|is|,|:)?\s*", "", text[m.end():m.end() + 50], flags=re.I))
    tries = [before[-n:] for n in (4, 3, 2, 1) if len(before) >= n] + [after[:n] for n in (4, 3, 2, 1) if len(after) >= n]
    for w in tries:
        k = RT.norm_area(" ".join(w))
        if k in names:
            return names[k], m.start(), " ".join(w)
    for w in tries:
        k = RT.norm_area(" ".join(w))
        near = difflib.get_close_matches(k, list(names), n=2, cutoff=0.84) if len(k) >= 5 else []
        if len(near) == 1:
            return names[near[0]], m.start(), " ".join(w)
    return None, m.start(), " ".join(before[-3:])


def announcements(text, names, level):
    """[{"place","heard_as","start","end","figures","clash"}] in order. A new one starts where a different place is named and party votes follow."""
    heads = []
    for m in HEAD[level].finditer(text):
        pl, at, said = place_at(names, text, m, level)
        if pl is None and heads and not re.search(r"\d", text[heads[-1][0]:at]):
            continue                                              # an unknown name right after a known one, before any figure, is chatter
        if not heads or heads[-1][1] != pl:
            heads.append((max(0, at - 40 if pl else at), pl, said, at))
    out = []
    for i, (st, pl, said, at) in enumerate(heads):
        end = heads[i + 1][3] - len(heads[i + 1][2]) - 1 if i + 1 < len(heads) else len(text)
        part = text[at:end]
        figs, clash = {}, []
        for name, vals in FB.bind(part).items():
            if len(vals) == 1:
                figs[name if name in RT.METRICS else "votes for " + name] = next(iter(vals))
            else:
                clash.append("%s was given as %s" % (name, " and ".join(A.fmt(v) for v in sorted(vals))))
        if out and out[-1]["place"] == pl and len(out[-1]["figures"]) < 3:
            out.pop()
        out.append({"place": pl, "heard_as": said, "start": at, "end": end, "figures": figs, "clash": clash})
    return out


def votes(figs):
    return {k: v for k, v in figs.items() if k.startswith("votes for ")}


def adds_up(figs):
    return bool(votes(figs)) and figs.get("valid") is not None and sum(votes(figs).values()) == figs["valid"]


def file_one(db, d, ch, a, started, ended, transcript, recording):
    """Files one announcement as a reported total, or puts it on the list for a person. Returns what happened."""
    lv, el = ch.get("level") or "lga", ch["election"]
    kinds = [k for k in LF.kinds_in(transcript) if LF.ELECTION_OF.get(k, "other") != el]
    s, l, w = a["place"] or ("", "", "")
    why = ("the place could not be matched to INEC's list (heard as \"%s\")" % a["heard_as"] if not a["place"] else
           "; ".join(a["clash"]) if a["clash"] else
           "the recording speaks of another election (%s)" % ", ".join(kinds) if kinds else "")
    where = ", ".join(x for x in (w, l, s) if x) or a["heard_as"]
    line = "%s: %s." % (where, "; ".join("%s %d" % (k.replace("votes for ", "").replace("votes_cast", "votes cast"), v) for k, v in sorted(a["figures"].items())))
    text_sha = LS.store_text(d, line + "\n\nWhat was said, as a machine wrote it down (%s, %s to %s UTC):\n%s\n" % (ch["name"], started, ended, transcript))
    outcome = "filed"
    if not why:
        try:
            if not db.execute("SELECT 1 FROM rt_reports WHERE source_sha256=?", (text_sha,)).fetchone():
                RT.add_report(db, d, {"election": el, "level": lv, "state": s, "lga": l, "ward": w, "totals": a["figures"], "source_kind": ch.get("kind") or "livestream", "url": ch["urls"][0],
                                      "source_sha256": text_sha, "quote": line}, "broadcast")
        except Exception as e:
            why = str(e)
    if why:
        outcome = "waiting for a person: " + why
        HQ.send(db, "announcement", "%s, heard on %s. %s" % (where, ch["name"], line), why, key="bl:" + text_sha, election=el, place=where, sha256=recording, url=ch["urls"][0])
    db.execute("INSERT INTO bl_found(channel,election,level,state,lga,ward,started,ended,text_sha256,recording_sha256,figures,outcome,at) VALUES(?,?,?,?,?,?,?,?,?,?,?,?,?)",
               (ch["name"], el, lv, s, l, w, started, ended, text_sha, recording, json.dumps(a["figures"], sort_keys=True), outcome[:300], inv.now()))
    return outcome


def join_recording(d, shas):
    """The pieces an announcement covers, as one file."""
    od = os.path.join(d, "archive", "objects")
    files = [os.path.join(od, s + ".mp3") for s in shas]
    files = [f for f in files if os.path.exists(f)]
    if len(files) < 2:
        return shas[0] if files else ""
    with tempfile.TemporaryDirectory() as t:
        lst, out = os.path.join(t, "list.txt"), os.path.join(t, "announcement.mp3")
        with open(lst, "w") as fh:
            fh.write("".join("file '%s'\n" % f.replace("'", "'\\''") for f in files))
        r = subprocess.run(["ffmpeg", "-nostdin", "-loglevel", "error", "-f", "concat", "-safe", "0", "-i", lst, "-c", "copy", "-y", out], capture_output=True, timeout=120)
        return LS.store_file(d, out) if r.returncode == 0 and os.path.exists(out) else shas[0]


def digest(db, d, ch, final=False):
    """Reads the text gathered so far on a channel and files every announcement that is finished. The one still being read waits for the next pieces."""
    pl = db.execute("SELECT piece, at FROM bl_place WHERE channel=?", (ch["name"],)).fetchone() or (0, 0)
    rows = db.execute("SELECT p.id, p.started, p.sha256, t.text, p.seconds FROM bl_pieces p LEFT JOIN bl_texts t ON t.piece=p.id WHERE p.channel=? AND p.id>=? ORDER BY p.started", (ch["name"], pl[0])).fetchall()
    ready = []
    for r in rows:
        if r[3] is None:
            break                                                 # the pieces are read in order, so an announcement is never put together with a hole in it
        ready.append(r)
    if not ready:
        return {"filed": 0, "to_a_person": 0}
    # The words are joined first and turned into figures after, because a number may be cut in two by the end of a piece ("seven | hundred").
    said, starts = "", []
    for r in ready:
        starts.append(len(spoken(said)) + 1 if said.strip() else 0)
        said += (r[3] or "").strip() + " "
    text = spoken(said)
    if ready[0][0] == pl[0]:
        text = " " * min(pl[1], len(text)) + text[pl[1]:]         # the part already dealt with is blanked, so places in the text stay the same
    spans = [(min(s, len(text)), min(e, len(text)), r) for s, e, r in zip(starts, starts[1:] + [len(text)], ready)]
    lv = ch.get("level") or "lga"
    found = announcements(text, places(db, ch["election"], ch), lv)
    tail = 0
    for s, e, r in reversed(spans):
        if re.search(r"\d", text[s:e]) and FB.bind(text[s:e]):
            break
        tail += 1
    done = final or tail >= QUIET or len(ready) > LONGEST
    n, upto = {"filed": 0, "to_a_person": 0}, None
    for i, a in enumerate(found):
        if i == len(found) - 1 and not done:
            upto = max(0, a["start"] - len(a["heard_as"]) - 6)
            break
        if len(votes(a["figures"])) + len(a["clash"]) < 3:
            if len(votes(a["figures"])) < 2 or not (set(a["figures"]) & {"valid", "registered", "accredited"}):
                continue                                          # talk about a place, not its result
            a["clash"].append("only %d parties' votes were understood, so part of the result may be missing" % len(votes(a["figures"])))
        over = [r for s, e, r in spans if s < a["end"] and e > a["start"]]
        end = datetime.datetime.strptime(over[-1][1], "%Y-%m-%dT%H:%M:%SZ") + datetime.timedelta(seconds=over[-1][4] or 0)
        got = file_one(db, d, ch, a, over[0][1], end.strftime("%Y-%m-%dT%H:%M:%SZ"), " ".join((r[3] or "").strip() for r in over), join_recording(d, [r[2] for r in over]))
        n["filed" if got == "filed" else "to_a_person"] += 1
    if upto is None:
        keep = 0 if done or found else QUIET                      # nothing open: keep the last pieces, a heading may have been cut in two
        upto = len(text) if not keep or len(spans) <= keep else spans[-keep][0]
        if keep and len(spans) <= keep:
            upto = 0
    for s, e, r in spans:
        if upto <= e:
            db.execute("INSERT OR REPLACE INTO bl_place VALUES(?,?,?)", (ch["name"], r[0], max(0, upto - s)))
            break
    else:
        db.execute("INSERT OR REPLACE INTO bl_place VALUES(?,?,0)", (ch["name"], spans[-1][2][0] + 1))
    return n


# ------------------------------------------------------------------ sound into words
def to_text(path, conf, env, http=LS.http_post):
    sp = conf.get("speech") or {}
    key = env.get(sp.get("key_env") or "GROQ_API_KEY")
    if not key:
        raise RuntimeError("no speech key is set (%s)" % (sp.get("key_env") or "GROQ_API_KEY"))
    with open(path, "rb") as fh:
        body, ctype = LS._multipart({"model": sp.get("model") or "whisper-large-v3-turbo", "response_format": "json", "language": "en", "temperature": "0",
                                     "prompt": "Collation officer reading results in Nigeria. Local Government Area. Registered voters, accredited voters, total valid votes, rejected votes. " + ", ".join(sorted(P.NAMES))},
                                    os.path.basename(path), fh.read())
    j = http(sp.get("url") or "https://api.groq.com/openai/v1/audio/transcriptions", {"Authorization": "Bearer " + key, "Content-Type": ctype, "User-Agent": "CivicLens/1.0"}, body)
    if not isinstance(j, dict) or "text" not in j:
        raise RuntimeError("the speech service gave no text")
    return j["text"]


def transcribe_waiting(db, d, conf, env, http=LS.http_post, limit=20):
    """Oldest pieces first. A failure stops the round; the audio is kept and tried again, so nothing is lost while a service is down."""
    n = {"written_down": 0, "waiting": 0, "problem": ""}
    cap = float(conf.get("max_minutes_per_day", 480))
    todo = db.execute("SELECT p.id, p.sha256, p.seconds FROM bl_pieces p WHERE NOT EXISTS (SELECT 1 FROM bl_texts t WHERE t.piece=p.id) ORDER BY p.started").fetchall()
    for i, (pid, sha, sec) in enumerate(todo[:limit]):
        if LS.minutes_today(d) + (sec or 60) / 60.0 > cap:
            n["problem"] = "today's limit of %d minutes of speech is used up; the rest is recorded and waits" % cap
            break
        try:
            t = to_text(os.path.join(d, "archive", "objects", sha + ".mp3"), conf, env, http)
        except Exception as e:
            n["problem"] = "%s: %s" % (type(e).__name__, str(e)[:160])
            break
        LS.add_minutes(d, (sec or 60) / 60.0)
        db.execute("INSERT OR IGNORE INTO bl_texts VALUES(?,?,?)", (pid, inv.now(), t)); db.commit()
        n["written_down"] += 1
    n["waiting"] = len(todo) - n["written_down"]
    return n


# ------------------------------------------------------------------ recording
class Recorder:
    """One channel's ffmpeg. Restarted when it ends or goes silent, on the next address each time, waiting longer after each failure (5 seconds to 5 minutes)."""
    def __init__(self, ch, folder, seconds):
        self.ch, self.dir, self.sec = ch, folder, seconds
        self.p, self.turn, self.fails, self.next_try, self.began, self.last_audio, self.why = None, 0, 0, 0.0, 0.0, 0.0, ""
        os.makedirs(folder, exist_ok=True)

    def command(self, url):
        c = ["ffmpeg", "-nostdin", "-loglevel", "error", "-protocol_whitelist", "http,https,tcp,tls,crypto", "-rw_timeout", "20000000"]
        if not urlparse(url).path.lower().endswith((".m3u8", ".mpd")):
            c += ["-reconnect", "1", "-reconnect_streamed", "1", "-reconnect_delay_max", "20"]
        return c + ["-i", url, "-vn", "-ac", "1", "-ar", "16000", "-c:a", "libmp3lame", "-b:a", "48k", "-f", "segment", "-segment_time", str(self.sec), "-reset_timestamps", "1", "-strftime", "1",
                    os.path.join(self.dir, "%Y%m%dT%H%M%SZ.mp3")]

    def tick(self, now):
        newest = max([os.path.getmtime(os.path.join(self.dir, f)) for f in os.listdir(self.dir)] or [0])
        self.last_audio = max(self.last_audio, newest)
        if self.p and self.p.poll() is None:
            if now - max(self.began, newest) > max(60, 3 * self.sec):
                self.why = "the stream went silent"
                self.stop()
            else:
                if newest > self.began:
                    self.fails = 0
                return
        if self.p:
            err = (self.p.stderr.read() or b"").decode("utf-8", "replace").strip().splitlines()
            self.p.stderr.close()
            self.why = err[-1][-160:] if err else self.why or "the stream ended"
            self.p = None
            self.fails += 1
            self.turn += 1
            self.next_try = now + min(300, 5 * 2 ** min(self.fails - 1, 6))
        if now >= self.next_try:
            self.p = subprocess.Popen(self.command(self.ch["urls"][self.turn % len(self.ch["urls"])]), stdout=subprocess.DEVNULL, stderr=subprocess.PIPE, env=dict(os.environ, TZ="UTC"))
            os.set_blocking(self.p.stderr.fileno(), False)
            self.began = now

    def finished(self):
        """Pieces ffmpeg has closed: all but the newest while it runs."""
        fs = sorted(f for f in os.listdir(self.dir) if f.endswith(".mp3"))
        return fs[:-1] if self.p and self.p.poll() is None else fs

    def stop(self):
        if self.p and self.p.poll() is None:
            self.p.send_signal(signal.SIGINT)                     # lets ffmpeg close the last piece properly
            try:
                self.p.wait(10)
            except subprocess.TimeoutExpired:
                self.p.kill(); self.p.wait()

    def state(self, now):
        live = self.p is not None and self.p.poll() is None and self.last_audio >= self.began
        return "recording" if live else "no sound yet" if self.p is not None and self.p.poll() is None else "trying again"


def seconds_of(path):
    try:
        r = subprocess.run(["ffprobe", "-v", "error", "-show_entries", "format=duration", "-of", "csv=p=0", path], capture_output=True, text=True, timeout=30)
        return round(float(r.stdout.strip()), 1)
    except Exception:
        return None


def take(db, d, channel, folder, names):
    n = 0
    for f in names:
        p = os.path.join(folder, f)
        sec = seconds_of(p) if os.path.getsize(p) > 200 else 0
        if sec is None or sec >= 1:                               # an empty file at a dropped connection holds nothing
            t = datetime.datetime.strptime(f[:16], "%Y%m%dT%H%M%SZ").strftime("%Y-%m-%dT%H:%M:%SZ")
            db.execute("INSERT OR IGNORE INTO bl_pieces(channel,started,sha256,seconds) VALUES(?,?,?,?)", (channel, t, LS.store_file(d, p), sec)); n += 1
            db.commit()
        os.remove(p)                                              # it is in the archive now
    return n


def channels(conf):
    good, bad = [], []
    for c in conf.get("channels") or []:
        us = [u for u in c.get("urls") or [] if not allowed(u)]
        why = ("; ".join(sorted({allowed(u) for u in c.get("urls") or [] if allowed(u)})) or "it has no address") if not us else "it has no name or election" if not c.get("name") or not c.get("election") \
            else "level must be ward, lga or state" if (c.get("level") or "lga") not in HEAD else ""
        (bad if why else good).append((c["name"] if c.get("name") else "?", why) if why else dict(c, urls=us))
    return good, bad


def on_today(conf, today=None):
    t = today or inv.now()[:10]
    return bool(conf.get("enabled")) and (not conf.get("days") or any(a <= t <= b for a, b in conf["days"]))


def write_status(db, d, conf, recs, speech, bad, now):
    A.write_public(d, "listener_status.json", {
        "generated_at": inv.now(), "on": on_today(conf), "speech": speech,
        "channels": [{"name": r.ch["name"], "state": r.state(now), "last_sound": datetime.datetime.fromtimestamp(r.last_audio, datetime.timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ") if r.last_audio else None,
                      "problem": r.why if r.state(now) != "recording" else "", "announcements": db.execute("SELECT COUNT(*) FROM bl_found WHERE channel=?", (r.ch["name"],)).fetchone()[0]} for r in recs]
        + [{"name": n, "state": "not used", "problem": w, "announcements": 0, "last_sound": None} for n, w in bad]})


def run(d, env=None, http=LS.http_post, stop=None, pause=5.0):
    env = env if env is not None else os.environ
    recs, db = {}, RT.open_db(d)
    ensure(db); db.commit()
    signal_stop = {"now": False}
    if stop is None:
        for s in (signal.SIGTERM, signal.SIGINT):
            signal.signal(s, lambda *_: signal_stop.update(now=True))
        stop = lambda: signal_stop["now"]
    try:
        while not stop():
            now, conf = time.time(), cfg(d)
            good, bad = channels(conf) if on_today(conf) else ([], [])
            want = {c["name"]: c for c in good}
            for name in [n for n in recs if want.get(n) != recs[n].ch]:   # switched off, or its settings changed
                r = recs.pop(name); r.stop(); take(db, d, name, r.dir, r.finished())
            for name, c in want.items():
                if name not in recs:
                    recs[name] = Recorder(c, os.path.join(d, "recording", hashlib.sha256(name.encode()).hexdigest()[:12]), int(conf.get("piece_seconds", 60)))
            for name, r in recs.items():
                r.tick(now)
                take(db, d, name, r.dir, r.finished())
            speech = transcribe_waiting(db, d, conf, env, http) if recs else {"written_down": 0, "waiting": 0, "problem": ""}
            for r in recs.values():
                digest(db, d, r.ch); db.commit()
            write_status(db, d, conf, list(recs.values()), speech, bad, now)
            db.commit()
            end = time.time() + (pause if recs else max(pause, 60 if pause >= 1 else pause))
            while time.time() < end and not stop():
                time.sleep(min(0.5, max(0.01, end - time.time())))
    finally:
        for r in recs.values():
            r.stop(); take(db, d, r.ch["name"], r.dir, r.finished())
        db.commit(); db.close()


def one_file(d, name, path, env=None, http=LS.http_post):
    """A saved recording through the same steps, so the listener can be tried on past announcements."""
    conf = cfg(d)
    ch = next((c for c in conf.get("channels") or [] if c.get("name") == name), None)
    if not ch:
        raise SystemExit("no channel of that name in settings")
    ch = dict(ch, name="%s (saved recording %s)" % (name, os.path.basename(path)[:40]), urls=ch.get("urls") or ["file://saved"])
    db = RT.open_db(d); ensure(db)
    try:
        with tempfile.TemporaryDirectory() as t:
            r = subprocess.run(["ffmpeg", "-nostdin", "-loglevel", "error", "-i", path, "-vn", "-ac", "1", "-ar", "16000", "-c:a", "libmp3lame", "-b:a", "48k", "-f", "segment", "-segment_time",
                                str(int(conf.get("piece_seconds", 60))), "-reset_timestamps", "1", os.path.join(t, "%05d.mp3")], capture_output=True)
            if r.returncode:
                raise SystemExit("this file could not be read as sound")
            t0 = datetime.datetime.now(datetime.timezone.utc).replace(microsecond=0)
            for i, f in enumerate(sorted(os.listdir(t))):
                stamp = (t0 + datetime.timedelta(seconds=i * int(conf.get("piece_seconds", 60)))).strftime("%Y%m%dT%H%M%SZ")
                os.rename(os.path.join(t, f), os.path.join(t, stamp + ".mp3"))
                take(db, d, ch["name"], t, [stamp + ".mp3"])
        res = transcribe_waiting(db, d, conf, env if env is not None else os.environ, http, limit=100000)
        if not res["problem"]:
            digest(db, d, ch, final=True)
        db.commit()
        return res, [dict(r) for r in db.execute("SELECT level, state, lga, ward, started, figures, outcome FROM bl_found WHERE channel=? ORDER BY id", (ch["name"],))]
    finally:
        db.close()


def main(argv=None):
    a = argv if argv is not None else sys.argv[1:]
    if len(a) == 2 and a[0] == "run":
        run(a[1]); return 0
    if len(a) == 4 and a[0] == "file":
        res, found = one_file(a[1], a[2], a[3])
        print("Pieces written down: %d. %s" % (res["written_down"], res["problem"]))
        for f in found:
            print("%s  %s" % (", ".join(x for x in (f["ward"], f["lga"], f["state"]) if x) or "(place not matched)", f["outcome"]))
            print("   " + ", ".join("%s %s" % (k.replace("votes for ", ""), A.fmt(v)) for k, v in json.loads(f["figures"]).items()))
        return 0
    if len(a) == 2 and a[0] == "status":
        p = os.path.join(a[1], "public", "agents", "listener_status.json")
        print(open(p).read() if os.path.exists(p) else "The listener has not run yet."); return 0
    print(__doc__)
    return 2


if __name__ == "__main__":
    sys.exit(main())
