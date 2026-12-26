import asyncio, json, os, unittest
import irev as I
import irev_auto as IA
import test_irev as TI

E1, L1 = "a" * 24, "b" * 24
W = ["%024x" % i for i in (1, 2)]
PID = IA.TYPES["presidential"][0]


class Portal:
    """Stands in for the browser: the same page addresses, answers from memory."""
    def __init__(self):
        self.count = {W[0]: 10, W[1]: 0}; self.opened = []; self.refuse = False; self.units = TI.UNITS; self.fail = set()
        self.lists = {"presidential": [], "governorship": [{"_id": E1, "full_name": "Governorship election - 2027-02-06 - EKITI"}, {"_id": "c" * 24, "full_name": "MOCK- Governorship election - 2027-02-06 - KANO"},
                                                              {"_id": "d" * 24, "full_name": "Governorship election - 2026-08-15 - OSUN"}]}
    def __call__(self, *a): return self
    async def __aenter__(self): return self
    async def __aexit__(self, *a): pass
    async def get(self, path, ends):
        self.opened.append(path)
        if self.refuse: raise IA.Refused("INEC's portal answered 403")
        if "election_type=" in ends:
            kind = next(k for k, v in IA.TYPES.items() if ends.endswith(v[0]))
            return json.dumps({"data": self.lists.get(kind, [])}).encode()
        if ends.endswith("/lga"): return json.dumps({"data": [{"lga": {"_id": L1, "name": "EFON"}}]}).encode()
        if "/lga/" in ends: return json.dumps({"data": {"wards": [{"_id": w, "name": w[-1]} for w in W]}, "results": [{"_id": w, "count": n} for w, n in self.count.items()], "pus": [{"_id": w, "count": 10} for w in W]}).encode()
        wid = ends.split("=")[1]
        if wid in self.fail: raise ValueError("timed out")
        return TI.ward_file(self.units).encode()


class Auto(TI.Base):
    def test_restart_respects_cooldown(self):
        import time
        self.db.execute("INSERT INTO ia_pause VALUES(1,?,?)", (time.time()+3600, "refused"))
        self.db.commit()
        r = asyncio.run(IA.session(self.d, IA.cfg(self.d), ever=False, browser=self.p))
        self.assertEqual(r["refused"], "refused")
        self.assertFalse(self.p.opened)

    def setUp(self):
        super().setUp(); self.p = Portal(); self.db = IA.open_state(self.d); self.addCleanup(self.db.close)

    def go(self, today="2027-02-06", **kw):
        async def f():
            await IA.find(self.p, self.db, IA.cfg(self.d))
            return await IA.one_pass(self.d, self.p, self.db, dict(IA.cfg(self.d), **kw), today=today)
        self.p.opened = []
        return asyncio.run(f())

    def wards(self): return [x for x in self.p.opened if "/ward/" in x and "/pus/" in x]

    def test_only_the_real_election_of_the_right_day_is_collected_and_never_a_mock(self):
        self.go()
        self.assertEqual([(r["portal_id"], r["election"]) for r in self.db.execute("SELECT * FROM ia_elections")], [(E1, "gov2027")])

    def test_forms_arrive_without_anyone_saving_a_file_and_unchanged_wards_are_left_alone(self):
        r = self.go()
        self.assertEqual((r["units_new"], len(self.wards()), r["errors"]), (10, 1, []))
        self.assertEqual(len(I.read_forms(self.d)["gov2027"]["units"]), 10)
        self.assertEqual(self.go()["units_new"], 0); self.assertEqual(self.wards(), [])
        self.p.count[W[1]] = 3
        self.go(); self.assertEqual(len([x for x in self.wards() if W[1] in x]), 1)

    def test_nothing_is_opened_before_election_day(self):
        r = self.go(today="2027-02-05")
        self.assertEqual((r["elections"], r["lga_pages"]), (0, 0))

    def test_a_replaced_form_is_noticed_on_the_slow_turn_even_if_the_count_is_the_same(self):
        self.go()
        self.db.execute("UPDATE ia_wards SET visited_at=0 WHERE visited_at IS NOT NULL"); self.db.commit()
        u = list(TI.UNITS); u[0] = u[0][:3] + ("f" * 24, u[0][4], "00000000-0000-0000-0000-000000000000", "2027-02-07T00:00:00.000Z"); self.p.units = u
        self.assertEqual(self.go()["units_changed"], 1)

    def test_a_ward_that_fails_is_tried_again(self):
        self.p.fail = {W[0]}
        self.assertEqual(self.go()["units_new"], 0)
        self.p.fail = set()
        self.assertEqual(self.go()["units_new"], 10)

    def test_a_refusal_stops_the_pass_and_is_reported(self):
        self.go(); self.p.refuse = True
        async def f(): return await IA.one_pass(self.d, self.p, self.db, IA.cfg(self.d), today="2027-02-06")
        self.p.opened = []; r = asyncio.run(f())
        self.assertIn("403", r["refused"])

    def test_a_rehearsal_cannot_use_a_real_election_id(self):
        async def f(): return await IA.find(self.p, self.db, dict(IA.cfg(self.d), rehearse=[{"portal_id": "e" * 24, "election": "pres2027", "type": "pres"}]))
        self.assertTrue(asyncio.run(f())["errors"])
        self.assertFalse(self.db.execute("SELECT 1 FROM ia_elections WHERE rehearsal=1").fetchone())

    def test_the_date_comes_from_the_name(self):
        self.assertEqual(IA.name_date("MOCK- ZAMFARA NORTH Senatorial Election 28-11-2026"), "2026-11-28")
        self.assertEqual(IA.ours("presidential", "Presidential election - 2027-01-16 - Presidential"), "pres2027")
        self.assertIsNone(IA.ours("presidential", "MOCK- Presidential election - 2027-01-16 - Presidential"))


class States(unittest.TestCase):
    def test_the_portals_state_numbers_are_translated(self):
        self.assertEqual([I.portal_state(n) for n in (1, 13, 14, 15, 16, 30, 37)], [1, 13, 14, 37, 15, 29, 36])
        self.assertEqual((I.state_of("29/15/05/007"), I.state_of("37/01/01/001")), ("OSUN", "FCT"))


if __name__ == "__main__":
    unittest.main()
