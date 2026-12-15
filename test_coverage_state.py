import os

import coverage as CV
import intake as N
import results as R
from test_reader import Base, EL, U1, U2, U3, reply
from test_media import photo_with_hidden_data
from test_intake import FIELDS


class ByState(Base):
    def test_state_rows_show_not_examined_and_do_not_infer_independence(self):
        db = R.open_results_db(self.d)
        for c in (U1, U2, U3):
            db.execute("INSERT OR REPLACE INTO pu_units VALUES(?,?,?,?,?,?)", (EL, c, "Ekiti", "Efon", "Efon III", "x"))
        db.commit()
        db.close()
        # a public photo for U1 only, reviewed and published
        N.receive(self.d, dict(FIELDS, election=EL, pu_code=U1), [photo_with_hidden_data()])
        N.decide(self.d, 1, "publish")
        s = CV.snapshot(self.d)
        rows = {r["state"]: r for r in s["by_state"][EL]}
        self.assertEqual(len(rows), 37)
        self.assertEqual(rows["Ekiti"]["units"], 3)
        self.assertEqual(rows["Ekiti"]["citizen_photo"], 1)
        self.assertEqual(rows["Ekiti"]["two_independent_copies"], 0)
        self.assertEqual(rows["Ekiti"]["portal_and_public_photo"], 1)
        self.assertEqual(rows["Kano"]["units"], 0)
        html = CV.page(self.d, "", "T", lambda t, ds, b, r, base, p, st, **k: b, lambda x: str(x))["coverage.html"]
        self.assertIn("not examined", html)
        self.assertIn("Zamfara", html)
