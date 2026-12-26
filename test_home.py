import hashlib, json, os, shutil, tempfile, unittest
import investigator as inv
import home
import acceptance
import capture as CP
import test_investigate as TI


class Home(TI.Base):
    def test_homepage_sections_and_acceptance(self):
        self.add("inecnigeria.org", [TI.S1], [TI.C(TI.S1, 355000000000)])
        self.add("budgetoffice.gov.ng", [TI.S2], [TI.C(TI.S2, 318000000000)])
        p1 = "INEC plans to deploy 176,846 BVAS devices for the 2027 elections."
        self.add("inecnigeria.org", [p1], [{"actor": "INEC", "subject": "BVAS devices for the 2027 elections", "metric": "devices", "value": 176846, "unit": "units", "period": "2027", "kind": "plan", "quote": p1}])
        self.run_iv()
        r = acceptance.report(self.d, 72)
        inv.write_file(os.path.join(self.d, "public", "acceptance.json"), json.dumps(r))
        got = {c["criterion"]: c["passed"] for c in r["checks"]}
        self.assertTrue(all(got.values()), r)
        page = home.home_page(self.d)
        for h in ("Live investigations", "Discoveries", "Intelligence activity", "Election intelligence", "Financial intelligence", "Evidence archive", "Submit evidence", "72-hour autonomy test: passed"):
            self.assertIn(h, page)
        self.assertIn("/capture", page); self.assertNotIn("<script", page)
        for w in (" fraud", "rigged", "winner"):
            self.assertNotIn(w, page.lower())

    def test_empty_workspace_renders_and_acceptance_says_not_yet(self):
        page = home.home_page(self.d)
        self.assertIn("first investigation cycle has not finished", page)
        r = acceptance.report(self.d, 72)
        self.assertFalse(r["passed"])

    def test_tampered_archive_fails_recoverability(self):
        h = self.add("a.ng", [TI.S1], [TI.C(TI.S1, 355000000000)])
        p = os.path.join(self.d, "archive", "objects", h + ".html"); os.chmod(p, 0o644); open(p, "ab").write(b"!")
        r = acceptance.report(self.d, 72)
        self.assertFalse([c for c in r["checks"] if c["criterion"].startswith("evidence archived")][0]["passed"])

    def test_site_file_guard(self):
        os.makedirs(os.path.join(self.d, "site", "f"))
        open(os.path.join(self.d, "site", "live.html"), "w").write("x")
        open(os.path.join(self.d, "site", ".secret.html"), "w").write("x")
        self.assertTrue(CP.site_file(self.d, "live.html"))
        for bad in ("../ledger.sqlite", ".secret.html", "f/../../ledger.sqlite", "live.py", "%2e%2e/x.html"):
            self.assertIsNone(CP.site_file(self.d, bad))


if __name__ == "__main__":
    unittest.main()


class ElectionFirst(TI.Base):
    def at(self, *left):
        real = home._days_to; self.addCleanup(setattr, home, "_days_to", real)
        home._days_to = lambda day: dict(zip([x[0] for x in home.ELECTIONS], left))[day]
        return home.home_page(self.d)

    def test_the_election_comes_before_everything_else(self):
        self.add("budgetoffice.gov.ng", [TI.S2], [TI.C(TI.S2, 318000000000)]); self.run_iv()
        page = self.at(21, 42); main = page[page.index("<main>"):]
        self.assertTrue(main.startswith('<main><section class="card pin" id="elections"><h2>Nigeria votes in 21 days</h2>'))
        for later in ("How it works", "Live investigations", "Discoveries", "Financial intelligence"):
            self.assertGreater(main.index(later), main.index("Photograph a result form"))
        self.assertLess(page.index("#elections"), page.index("#live"))
        self.assertNotIn("units with an INEC form saved", page)                                   # no row of zeros before the vote

    def test_polling_day_after_it_and_the_newest_form_findings(self):
        import agents as A
        page = self.at(0, 21); self.assertIn("Presidential and National Assembly: polling day", page); self.assertIn("units with an INEC form saved", page)
        after = self.at(-1, 20); self.assertIn("results coming in", after); self.assertIn("<b>20</b>days to 6 Feb", after); self.assertIn("16 January 2027", after)
        self.assertIn("Nigeria votes in 1 day<", self.at(-20, 1))
        self.assertIn("The 2027 elections", self.at(-90, -69))
        db = A.open_db(self.d)
        db.execute("INSERT INTO agent_published VALUES('tf:x','tabulate','2027-01-16T20:00:00+00:00','uploaded_form_check','Polling unit 13/02/03/001: the party votes add up to 240, the form states 250.',1)"); db.commit(); db.close()
        page = self.at(0, 21)
        main = page[page.index("<main>"):]; self.assertLess(main.index("the form states 250"), main.index("Live investigations"))


class Layout(TI.Base):
    def test_nav_bar_live_strip_and_no_dead_links(self):
        import re
        self.add("inecnigeria.org", [TI.S1], [TI.C(TI.S1, 355000000000)])
        self.run_iv()
        os.makedirs(os.path.join(self.d, "site"), exist_ok=True)
        open(os.path.join(self.d, "site", "method.html"), "w").write("x")
        page = home.home_page(self.d)
        for t in ('class="top"', 'class="strip"', "Nigeria 2027", 'id="elections"', "Sources watched", "Latest documents", "+ Submit evidence"):
            self.assertIn(t, page)
        self.assertIn('href="/method.html"', page)
        self.assertNotIn('href="/verify.html"', page)          # page not built: no link
        for h in re.findall(r'href="(/[^"#]*)"', page):
            ok = h in home.ROUTES or home.have(self.d, h)
            self.assertTrue(ok, "dead link on homepage: " + h)
        self.assertNotIn("<script", page)
