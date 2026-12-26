import csv
import json
import os

import investigator as inv
import named as NM
import results as R
from test_reader import Base, EL


def csvf(path, rows):
    cols = ["person", "role", "category", "place", "what_the_report_says", "outlet", "report_date", "source_url", "outcome", "outcome_url", "response", "reviewed"]
    with open(path, "w", newline="", encoding="utf-8") as fh:
        w = csv.DictWriter(fh, fieldnames=cols)
        w.writeheader()
        for r in rows:
            w.writerow({c: r.get(c, "") for c in cols})
    return path


A = {"person": "Ada Obi", "role": "Returning officer", "category": "election_official", "place": "Ward 3, Efon LGA, Ekiti", "what_the_report_says": "The paper reports she announced a total that differed from the forms.",
     "outlet": "Example Daily", "report_date": "2027-01-18", "source_url": "https://example.com/story"}
B = dict(A, person="Bayo Eze", category="other", role="Local youth", place="Ward 1")


class Register(Base):
    def test_validation(self):
        for bad in (dict(A, source_url=""), dict(A, person=""), dict(A, category="king"), dict(A, outcome="charged"), dict(A, what_the_report_says="")):
            with self.assertRaises(ValueError):
                NM.parse_row(bad)

    def test_public_capacity_is_shown_others_wait_for_a_person_or_a_court_document(self):
        NM.load(self.d, csvf(os.path.join(self.d, "n.csv"), [A, B]))
        s = NM.summary(self.d)
        self.assertEqual((s["entries"], s["shown"], s["held_for_review"]), (2, 1, 1))
        html = NM.page(self.d, "", "T", lambda t, ds, b, r, base, p, st, **k: b, lambda x: str(x))["named.html"]
        self.assertIn("Ada Obi", html)
        self.assertNotIn("Bayo Eze", html)
        self.assertIn("does not say that anyone did", html)
        NM.load(self.d, csvf(os.path.join(self.d, "n.csv"), [A, dict(B, outcome="court_finding", outcome_url="https://example.com/judgment")]))
        self.assertEqual(NM.summary(self.d)["shown"], 2)

    def test_a_retraction_is_a_new_version_and_the_old_text_stays(self):
        NM.load(self.d, csvf(os.path.join(self.d, "n.csv"), [A]))
        NM.load(self.d, csvf(os.path.join(self.d, "n.csv"), [dict(A, outcome="retracted", outcome_url="https://example.com/correction")]))
        r = NM.read(self.d)[0]
        self.assertEqual(r["outcome"], "retracted")
        self.assertEqual(len(r["earlier"]), 1)


    def test_approved_cases_and_names_in_reports_share_one_page(self):
        import civiclens_site as CS, runner, inspect
        NM.load(self.d, csvf(os.path.join(self.d, "n.csv"), [A]))
        extra = CS.named_body(os.path.join(self.d, "public"))
        html = NM.page(self.d, "", "T", lambda t, ds, b, r, base, p, st, **k: b, lambda x: str(x), extra=extra)["named.html"]
        self.assertIn("Named in reports", html); self.assertIn("Named cases", html); self.assertIn("Ada Obi", html)
        src = inspect.getsource(runner)
        self.assertLess(src.index("named_cases.export"), src.index("import civiclens_site"))      # exported before the site is built


class Gw:
    def __init__(self, text):
        self.text = text

    def complete(self, prompt, system, avoid=(), max_tokens=0):
        return self.text, "stub"


class Extract(Base):
    def seed(self, body):
        data = ("<html><body><p>" + body + "</p></body></html>").encode()
        h, _ = inv.store_object(self.d, data, ".html")
        db = R.open_results_db(self.d)
        db.executescript(inv.SCHEMA if hasattr(inv, "SCHEMA") else "")
        db.execute("INSERT OR REPLACE INTO sources(id,title,url,status,sha256) VALUES('s1','Story','https://example.com/story','ok','abc')")
        db.execute("INSERT OR REPLACE INTO versions VALUES('s1',?,'.html',?,?)", (h, len(data), inv.now()))
        db.commit()
        db.close()

    def test_only_names_that_appear_in_the_document_are_kept_and_nothing_is_published(self):
        body = "Observers in Efon said the returning officer Ada Obi announced a total that differed from the signed forms in Ward 3. " * 4
        self.seed(body)
        out = json.dumps({"people": [{"name": "Ada Obi", "role": "returning officer", "place": "Ward 3", "what": "announced a total that differed"},
                                     {"name": "Chidi Invented", "role": "x", "place": "y", "what": "z"}, {"name": "Cher", "role": "", "place": "", "what": ""}]})
        st = NM.extract(self.d, gateway=Gw(out))
        self.assertEqual(st["documents_read"], 1)
        self.assertEqual(st["names_found"], 1)
        c = NM.candidates(self.d)
        self.assertEqual([x["person"] for x in c], ["Ada Obi"])
        self.assertEqual(NM.summary(self.d)["entries"], 0)
        self.assertEqual(NM.extract(self.d, gateway=Gw(out))["documents_read"], 0)
        NM.promote(self.d, c[0]["id"], "election_official", "Example Daily", "2027-01-18")
        self.assertEqual(NM.summary(self.d)["shown"], 1)
