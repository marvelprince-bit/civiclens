#!/usr/bin/env python3
"""CivicLens languages 0.1: short plain summaries in Hausa, Yoruba, Igbo and Nigerian Pidgin, with a review step so nobody reads an unchecked translation as checked.

    python lang.py export DIR                                      write translations/<code>.csv (id, english, translation) for a speaker to correct
    python lang.py import DIR FILE.csv --lang ha                   load a corrected file; refused if any {placeholder} was changed or an id is unknown
    python lang.py review DIR --lang ha --reviewer "Full Name"     record that a named speaker has checked the CURRENT text
    python lang.py status DIR                                      which languages are checked

What it is. Each language page is a short, plain summary of what the site is, how to read the live numbers, how to check, how to send evidence, how to verify, and where the data is.
It carries the current confirmed-forms figure for each election. It is not a translation of the whole site: the detailed pages stay in English.
Honesty about quality. The first texts were written by CivicLens' author, not by a native speaker. Every language page says so in that language and in English, until a named speaker
records a review. The review applies to the exact text it was given: if one word changes later, the page goes back to 'not checked'. Please have each language read by at least one
speaker, ideally two, before the pages are promoted.
Rules every text follows: no claim about who is right, no word for winning, no forecast, plain sentences, numbers only through {placeholders}.
"""
import argparse
import csv
import hashlib
import json
import os
import re
import sys

import investigator as inv
import results as R

LANGS = {"ha": "Hausa", "yo": "Yorùbá", "ig": "Igbo", "pcm": "Pidgin"}
ORDER = ["tagline", "h_what", "what", "h_numbers", "numbers", "stats", "stats_count", "h_check", "check", "h_evidence", "evidence", "h_verify", "verify", "h_data", "data", "note", "draft"]
EN = {
    "tagline": "Public numbers from Nigeria's 2027 elections, shown as they are.",
    "h_what": "What this site is",
    "what": "This site collects the result forms and figures that INEC publishes in public. It shows them, checks that the sums add up, and keeps every change. It does not say who is right and it does not accuse anyone.",
    "h_numbers": "How to read the live numbers",
    "numbers": "The Live page shows the numbers as forms come in: each party's share of the votes counted so far, the gap between the top two, and how much of the country is in. This is not a final result. Read how much is in first.",
    "stats": "So far, confirmed figures are in from {confirmed} of {listed} polling units ({pct} percent). Updated {when}.",
    "h_check": "How to check",
    "check": "Every form links to INEC's own page, so you can open it and compare. If two numbers on a form do not add up, we list it as a difference. A difference can have ordinary causes, such as a writing slip.",
    "h_evidence": "Send what you saw",
    "evidence": "If you saw something at a polling unit, you can send a photo or video on the Submitted evidence page. We keep it private, check it, and publish it only if it is important and safe. Do not send anyone's name, phone number or voter card.",
    "h_verify": "Check that nothing was changed",
    "verify": "You do not have to trust us. The Verify page lets you check on your own phone that nothing was changed after publication.",
    "h_data": "Download the data",
    "data": "You can download all the figures for free.",
    "note": "This is a short summary. The full site is in English.",
    "draft": "Draft translation. A speaker of this language has not checked it yet. If you see a mistake, please tell us.",
}
BUILTIN = {
    "ha": {
        "tagline": "Alkaluman zaben Najeriya na 2027, kamar yadda aka wallafa su a bainar jama'a.",
        "h_what": "Menene wannan shafi",
        "what": "Wannan shafi yana tattara takardun sakamako da alkaluman da INEC ta wallafa a bainar jama'a. Yana nuna su, yana duba ko jimillar ta yi daidai, kuma yana adana kowane canji. Ba ya cewa wane ne daidai, kuma ba ya zargin kowa.",
        "h_numbers": "Yadda ake karanta alkaluman kai tsaye",
        "numbers": "Shafin Live yana nuna alkaluman yayin da takardu ke shigowa: kaso na kowace jam'iyya cikin ƙuri'un da aka ƙirga zuwa yanzu, tazarar da ke tsakanin na farko da na biyu, da kuma yawan ƙasar da sakamakonta ya shigo. Wannan ba sakamako na ƙarshe ba ne. Ka fara duba yawan abin da ya shigo.",
        "stats": "Zuwa yanzu, an tabbatar da alkaluman rumfunan zaɓe {confirmed} cikin {listed} (kashi {pct} cikin ɗari). An sabunta {when}.",
        "h_check": "Yadda ake dubawa",
        "check": "Kowace takarda tana da mahaɗa zuwa shafin INEC na asali, don ka buɗe ka kwatanta. Idan lambobi biyu a takarda ba su yi daidai ba, muna rubuta hakan a matsayin bambanci. Bambanci na iya samuwa saboda dalilai na yau da kullum, misali kuskuren rubutu.",
        "h_evidence": "Aiko da abin da ka gani",
        "evidence": "Idan ka ga wani abu a rumfar zaɓe, za ka iya aiko da hoto ko bidiyo ta shafin Submitted evidence. Muna ajiye shi a ɓoye, mu duba shi, kuma mu wallafa shi ne kawai idan yana da muhimmanci kuma babu haɗari. Kada ka aiko da sunan kowa, lambar wayarsa ko katin zaɓensa.",
        "h_verify": "Tabbatar da cewa ba a canza komai ba",
        "verify": "Ba sai ka amince da mu ba. Shafin Verify yana ba ka damar tabbatar da kanka a wayarka cewa ba a canza komai ba bayan wallafawa.",
        "h_data": "Sauke bayanan",
        "data": "Za ka iya sauke dukkan alkaluman kyauta.",
        "note": "Wannan taƙaitaccen bayani ne. Cikakken shafin yana cikin Turanci.",
        "draft": "Wannan fassara ce ta farko. Wani mai jin yaren bai duba ta ba tukuna. Idan ka ga kuskure, don Allah ka sanar da mu.",
    },
    "yo": {
        "tagline": "Àwọn nọ́ńbà ìdìbò Nàìjíríà ti 2027, bí a ṣe tẹ̀ ẹ́ jáde fún gbogbo ènìyàn.",
        "h_what": "Kí ni ojú-ewé yìí",
        "what": "Ojú-ewé yìí ń kó àwọn fọ́ọ̀mù èsì àti àwọn nọ́ńbà tí INEC tẹ̀ jáde fún gbogbo ènìyàn jọ. Ó ń fi wọ́n hàn, ó ń ṣàyẹ̀wò bóyá àròpọ̀ wọn tọ́, ó sì ń pa gbogbo àyípadà mọ́. Kò sọ pé ta ni ó tọ́, kò sì fi ẹ̀sùn kan ẹnikẹ́ni.",
        "h_numbers": "Bí a ṣe ń ka àwọn nọ́ńbà Live",
        "numbers": "Ojú-ewé Live ń fi àwọn nọ́ńbà hàn bí àwọn fọ́ọ̀mù ṣe ń wọlé: ìpín ìbò ẹgbẹ́ kọ̀ọ̀kan nínú àwọn ìbò tí a ti kà títí di ìsinsìnyí, ìyàtọ̀ láàrin àwọn méjì àkọ́kọ́, àti iye orílẹ̀-èdè tí èsì rẹ̀ ti dé. Èyí kì í ṣe èsì ìkẹyìn. Kọ́kọ́ wo iye tí ó ti dé.",
        "stats": "Títí di ìsinsìnyí, a ti fìdí àwọn nọ́ńbà ibùdó ìdìbò {confirmed} nínú {listed} múlẹ̀ (ìpín {pct} nínú ọgọ́rùn-ún). A ṣàtúnṣe rẹ̀ {when}.",
        "h_check": "Bí a ṣe lè ṣàyẹ̀wò",
        "check": "Fọ́ọ̀mù kọ̀ọ̀kan ní ìsopọ̀ sí ojú-ewé INEC gan-an, kí o lè ṣí i kí o fi wéra. Bí nọ́ńbà méjì lórí fọ́ọ̀mù kò bá ṣe déédé, a máa kọ ọ́ sílẹ̀ gẹ́gẹ́ bí ìyàtọ̀. Ìyàtọ̀ lè wáyé nítorí ìdí lásán, bíi àṣìṣe ìkọ̀wé.",
        "h_evidence": "Fi ohun tí o rí ránṣẹ́",
        "evidence": "Tí o bá rí nǹkan kan ní ibùdó ìdìbò, o lè fi fọ́tò tàbí fídíò ránṣẹ́ lórí ojú-ewé Submitted evidence. A máa pa á mọ́ ní ìkọ̀kọ̀, a máa ṣàyẹ̀wò rẹ̀, a ó sì tẹ̀ ẹ́ jáde nìkan tí ó bá ṣe pàtàkì tí kò sì séwu. Má ṣe fi orúkọ ẹnikẹ́ni, nọ́ńbà fóònù tàbí káàdì ìdìbò ránṣẹ́.",
        "h_verify": "Ṣàyẹ̀wò pé kò sí ohun tí a yí padà",
        "verify": "O kò ní láti gbà wá gbọ́ láìsí ẹ̀rí. Ojú-ewé Verify jẹ́ kí o fúnra rẹ ṣàyẹ̀wò lórí fóònù rẹ pé kò sí ohun tí a yí padà lẹ́yìn títẹ̀jáde.",
        "h_data": "Gba àwọn dátà",
        "data": "O lè gba gbogbo àwọn nọ́ńbà náà sílẹ̀ lọ́fẹ̀ẹ́.",
        "note": "Àkótán kúkúrú ni èyí. Gbogbo ojú-ewé wà ní èdè Gẹ̀ẹ́sì.",
        "draft": "Àtúmọ̀ àkọ́kọ́ ni èyí. Olùsọ èdè yìí kò tíì yẹ̀ ẹ́ wò. Tí o bá rí àṣìṣe, jọ̀wọ́ sọ fún wa.",
    },
    "ig": {
        "tagline": "Ọnụọgụgụ ntuli aka Naịjirịa nke 2027, dị ka e si bipụta ha n'ihu ọha.",
        "h_what": "Ihe ebe a bụ",
        "what": "Ebe a na-achịkọta akwụkwọ nsonaazụ na ọnụọgụgụ INEC bipụtara n'ihu ọha. Ọ na-egosi ha, na-elele ma mkpokọta ha ziri ezi, ma na-edebe mgbanwe ọ bụla. Ọ naghị asị onye ziri ezi, ọ naghịkwa boo onye ọ bụla ebubo.",
        "h_numbers": "Otu esi agụ ọnụọgụgụ Live",
        "numbers": "Ibe Live na-egosi ọnụọgụgụ ka akwụkwọ na-abata: òkè pasent nke otu ọ bụla n'ime votu ndị a gụrụ ruo ugbu a, ọdịiche dị n'etiti abụọ mbụ, na ka ókè nke obodo nsonaazụ ya bịarala. Nke a abụghị nsonaazụ ikpeazụ. Buru ụzọ lelee ihe bịarala.",
        "stats": "Ruo ugbu a, e kwenyela ọnụọgụgụ ọdụ ntuli aka {confirmed} n'ime {listed} (pasent {pct}). E mere ya ọhụrụ {when}.",
        "h_check": "Otu esi elele",
        "check": "Akwụkwọ ọ bụla nwere njikọ gaa na ibe INEC n'onwe ya, ka ị mepee ya tụnyere. Ọ bụrụ na ọnụọgụgụ abụọ dị n'akwụkwọ adịghị ekwekọ, anyị na-edetu ya dị ka ọdịiche. Ọdịiche nwere ike ịbụ n'ihi ihe nkịtị, dị ka njehie mgbe a na-ede.",
        "h_evidence": "Zipu ihe ị hụrụ",
        "evidence": "Ọ bụrụ na ị hụrụ ihe n'ọdụ ntuli aka, ị nwere ike izipu foto ma ọ bụ vidiyo n'ibe Submitted evidence. Anyị na-edebe ya n'nzuzo, nyochaa ya, ma bipụta ya naanị ma ọ dị mkpa ma dịkwa nchebe. Ezipụla aha onye ọ bụla, ọnụọgụgụ ekwentị ma ọ bụ kaadị ntuli aka.",
        "h_verify": "Lelee na ọ nweghị ihe a gbanwere",
        "verify": "Ọ dịghị mkpa ka ị kwere anyị n'ụma. Ibe Verify na-enye gị ohere ịlele n'onwe gị na ekwentị gị na ọ nweghị ihe a gbanwere mgbe e bipụtasịrị.",
        "h_data": "Budata data ahụ",
        "data": "I nwere ike ibudata ọnụọgụgụ niile n'efu.",
        "note": "Nke a bụ nchịkọta dị mkpirikpi. Ibe zuru ezu dị n'asụsụ Bekee.",
        "draft": "Nke a bụ ntụgharị mbụ. Onye na-asụ asụsụ a elebeghị ya anya. Ọ bụrụ na ị hụ njehie, biko gwa anyị.",
    },
    "pcm": {
        "tagline": "Naija 2027 election numbers, as dem put dem for public.",
        "h_what": "Wetin dis site be",
        "what": "Dis site dey gather the result forms and numbers wey INEC put for public. E dey show dem, check say the sums add up, and keep every change. E no dey talk who right, and e no dey accuse anybody.",
        "h_numbers": "How to read the Live numbers",
        "numbers": "The Live page dey show the numbers as the forms dey enter: how much percent each party get for the votes wey dem don count so far, the gap between the first two, and how much of the country don enter. Dis no be final result. Look how much don enter first.",
        "stats": "So far, na {confirmed} out of {listed} polling units numbers don confirm ({pct} percent). We update am {when}.",
        "h_check": "How to check am",
        "check": "Every form get link go INEC own page, so you fit open am compare. If two numbers for one form no add up, we go list am as difference. Difference fit happen for normal reason, like say person write wrong.",
        "h_evidence": "Send wetin you see",
        "evidence": "If you see something for polling unit, you fit send photo or video for the Submitted evidence page. We go keep am private, check am, and only publish am if e important and e safe. No send anybody name, phone number or voter card.",
        "h_verify": "Check say nothing change",
        "verify": "You no need to just believe us. The Verify page go let you check by yourself for your phone say nothing change after we publish.",
        "h_data": "Download the data",
        "data": "You fit download all the numbers free.",
        "note": "Na short summary be dis. The full site na for English.",
        "draft": "Dis na first draft of the translation. Person wey sabi the language never check am. If you see mistake, abeg tell us.",
    },
}
EN["stats_count"] = "So far, confirmed figures are in from {confirmed} polling units. Updated {when}."
for _c, _t in {"ha": "Zuwa yanzu, an tabbatar da alkaluman rumfunan zaɓe {confirmed}. An sabunta {when}.",
               "yo": "Títí di ìsinsìnyí, a ti fìdí àwọn nọ́ńbà ibùdó ìdìbò {confirmed} múlẹ̀. A ṣàtúnṣe rẹ̀ {when}.",
               "ig": "Ruo ugbu a, e kwenyela ọnụọgụgụ ọdụ ntuli aka {confirmed}. E mere ya ọhụrụ {when}.",
               "pcm": "So far, na {confirmed} polling units numbers don confirm. We update am {when}."}.items():
    BUILTIN[_c]["stats_count"] = _t
PH = re.compile(r"\{(\w+)\}")
SCHEMA = "CREATE TABLE IF NOT EXISTS lang_reviews(lang TEXT, reviewer TEXT, reviewed_on TEXT, text_sha256 TEXT);"


def overrides(d, code):
    p = os.path.join(d, "translations", code + ".json")
    if os.path.exists(p):
        with open(p, encoding="utf-8") as fh:
            return {k: v for k, v in json.load(fh).items() if k in ORDER and isinstance(v, str) and v.strip()}
    return {}


def texts(d, code):
    t = dict(BUILTIN[code])
    t.update(overrides(d, code))
    return t


def text_sha(t):
    return hashlib.sha256(json.dumps([t[k] for k in ORDER], ensure_ascii=False).encode()).hexdigest()


def _db(d):
    db = R.open_results_db(d)
    db.executescript(SCHEMA)
    return db


def review(d, code, reviewer, on=None):
    reviewer = " ".join((reviewer or "").split())[:80]
    if code not in LANGS or not reviewer:
        raise ValueError("a language code and the reviewer's full name are needed")
    db = _db(d)
    try:
        sha = text_sha(texts(d, code))
        db.execute("INSERT INTO lang_reviews VALUES(?,?,?,?)", (code, reviewer, on or inv.now()[:10], sha))
        inv.event(db, "lang_reviewed", "The %s summary was checked by %s." % (LANGS[code], reviewer), author="system")
        db.commit()
        inv.publish(db, d, "election", inv.load_config(d).get("publisher", "operator"))
    finally:
        db.close()


def status(d, code):
    """{'reviewed': True/False, 'by': name, 'on': date}. A review counts only for the exact text it was given."""
    if not os.path.exists(os.path.join(d, "ledger.sqlite")):
        return {"reviewed": False, "by": "", "on": ""}
    db = _db(d)
    try:
        r = db.execute("SELECT * FROM lang_reviews WHERE lang=? AND text_sha256=? ORDER BY rowid DESC LIMIT 1", (code, text_sha(texts(d, code)))).fetchone()
    finally:
        db.close()
    return {"reviewed": bool(r), "by": r["reviewer"] if r else "", "on": r["reviewed_on"] if r else ""}


def export(d):
    os.makedirs(os.path.join(d, "translations"), exist_ok=True)
    out = []
    for code in LANGS:
        p = os.path.join(d, "translations", code + ".csv")
        t = texts(d, code)
        with open(p, "w", encoding="utf-8", newline="") as fh:
            w = csv.writer(fh, lineterminator="\n")
            w.writerow(["id", "english", "translation"])
            for k in ORDER:
                w.writerow([k, EN[k], t[k]])
        out.append(p)
    return out


def import_csv(d, code, path):
    if code not in LANGS:
        raise ValueError("language must be one of %s" % ", ".join(LANGS))
    new, problems = {}, []
    with open(path, "r", encoding="utf-8-sig", newline="") as fh:
        for i, row in enumerate(csv.DictReader(fh), 2):
            k, t = (row.get("id") or "").strip(), (row.get("translation") or "").strip()
            if k not in ORDER:
                problems.append("line %d: unknown id '%s'" % (i, k))
            elif t and set(PH.findall(t)) != set(PH.findall(EN[k])):
                problems.append("line %d (%s): placeholders must be exactly %s" % (i, k, sorted(set(PH.findall(EN[k]))) or "none"))
            elif t:
                new[k] = t
    if problems:
        raise ValueError("; ".join(problems[:5]))
    cur = overrides(d, code)
    cur.update(new)
    os.makedirs(os.path.join(d, "translations"), exist_ok=True)
    with open(os.path.join(d, "translations", code + ".json"), "w", encoding="utf-8") as fh:
        json.dump(cur, fh, ensure_ascii=False, indent=1)
    return len(new)


def pages(d, wrap, E, safe_url, base, title, snap=None):
    """Four pages, ha.html yo.html ig.html pcm.html. wrap and E come from the site module."""
    snap = snap or {}
    stats = []
    for el, e in sorted((snap.get("elections") or {}).items()):
        cov = ((e.get("results") or {}).get("analysis") or {}).get("coverage") or (e.get("analysis") or {}).get("coverage") or {}
        if cov.get("units_listed") or cov.get("units_confirmed"):
            stats.append((el, cov))
    out = {}
    for code, name in LANGS.items():
        t = texts(d, code)
        st = status(d, code)
        if st["reviewed"]:
            banner = "<div class=box lang=en>Checked by %s on %s.</div>" % (E(st["by"]), E(st["on"]))
        else:
            banner = "<div class=box><b lang=%s>%s</b><br><small lang=en>Draft translation. A speaker of this language has not checked it yet. If you see a mistake, please tell us. See the Corrections page.</small></div>" % (code, E(t["draft"]))
        body = "<div lang=%s><h1>CivicLens</h1><p>%s</p>%s" % (code, E(t["tagline"]), banner)
        body += "<h2>%s</h2><p>%s</p>" % (E(t["h_what"]), E(t["what"]))
        body += "<h2>%s</h2><p>%s</p>" % (E(t["h_numbers"]), E(t["numbers"]))
        when = (snap.get("generated_at") or "")[:10]
        for el, cov in stats:
            if cov.get("units_listed"):
                line = t["stats"].format(confirmed=format(cov.get("units_confirmed") or 0, ","), listed=format(cov["units_listed"], ","), pct=cov.get("confirmed_percent_of_listed") if cov.get("confirmed_percent_of_listed") is not None else 0, when=when)
            else:
                line = t["stats_count"].format(confirmed=format(cov.get("units_confirmed") or 0, ","), when=when)
            body += "<p><b>%s</b>: %s</p>" % (E(el), E(line))
        body += "<p><a href=\"live.html\">Live</a></p>"
        body += "<h2>%s</h2><p>%s</p>" % (E(t["h_check"]), E(t["check"]))
        body += "<h2>%s</h2><p>%s</p><p><a href=\"submissions.html\">Submitted evidence</a></p>" % (E(t["h_evidence"]), E(t["evidence"]))
        body += "<h2>%s</h2><p>%s</p><p><a href=\"verify.html\">Verify</a></p>" % (E(t["h_verify"]), E(t["verify"]))
        body += "<h2>%s</h2><p>%s</p><p><a href=\"data.html\">Data</a></p><p><small>%s</small></p></div>" % (E(t["h_data"]), E(t["data"]), E(t["note"]))
        out["%s.html" % code] = wrap("CivicLens (%s)" % name, t["tagline"], body, "", base, "%s.html" % code, title, lang=code)
    return out


def main(argv=None):
    ap = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    sub = ap.add_subparsers(dest="cmd", required=True)
    e = sub.add_parser("export"); e.add_argument("dir")
    i = sub.add_parser("import"); i.add_argument("dir"); i.add_argument("file"); i.add_argument("--lang", required=True)
    r = sub.add_parser("review"); r.add_argument("dir"); r.add_argument("--lang", required=True); r.add_argument("--reviewer", required=True)
    s = sub.add_parser("status"); s.add_argument("dir")
    a = ap.parse_args(argv)
    if a.cmd == "export":
        print("\n".join(export(a.dir)))
    elif a.cmd == "import":
        print("loaded", import_csv(a.dir, a.lang, a.file), "lines")
    elif a.cmd == "review":
        review(a.dir, a.lang, a.reviewer)
        print("recorded")
    else:
        for c, n in LANGS.items():
            s_ = status(a.dir, c)
            print("%s: %s" % (n, ("checked by %s on %s" % (s_["by"], s_["on"])) if s_["reviewed"] else "not checked by a speaker"))
    return 0


if __name__ == "__main__":
    sys.exit(main())
