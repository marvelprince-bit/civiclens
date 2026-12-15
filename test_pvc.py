import os
import unittest

import pvc
import investigator as inv
import verify_chain
from test_investigator import Workspace

TEXT = """S/N STATE LGA Registration Area Polling Unit Delimitation No of Registered Voters No of Collected PVCs No of Uncollected PVCs
1 IMO ABOH MBAISE ENYIOGUGU ALADINMA UMUELEM HALL 16-01-01-001 905 876 29
2 IMO ABOH MBAISE ENYIOGUGU OKWUAKU HALL 16-01-01-002 852 825 27
3 IMO ABOH MBAISE ENYIOGUGU UMUNKWO VILLAGE HALL 16-01-01-003 704 672 32
4 IMO ABOH MBAISE ENYIOGUGU IBEKU HALL 16-01-01-004 646 636 10
5 IMO ABOH MBAISE ENYIOGUGU COMMUNITY SCHOOL EZIALA 16-01-01-005 750 737 14
6 IMO ABOH MBAISE ENYIOGUGU LONG NAME THAT
WRAPS HALL 16-01-01-006 1,000 900 100
TOTAL NUMBER OF REGISTERED VOTERS AND COLLECTED PVCs FOR THE 2023 GOVERNORSHIP ELECTION: IMO STATE
"""


def make_pdf(lines):
    esc = lambda t: t.replace("\\", "\\\\").replace("(", "\\(").replace(")", "\\)")
    body = "BT /F1 8 Tf 20 780 Td 10 TL " + " ".join("(%s) Tj T*" % esc(l) for l in lines) + " ET"
    objs = ["<</Type/Catalog/Pages 2 0 R>>", "<</Type/Pages/Kids[3 0 R]/Count 1>>",
            "<</Type/Page/Parent 2 0 R/MediaBox[0 0 612 792]/Contents 4 0 R/Resources<</Font<</F1 5 0 R>>>>>>",
            "<</Length %d>>\nstream\n%s\nendstream" % (len(body), body), "<</Type/Font/Subtype/Type1/BaseFont/Courier>>"]
    out, offs = b"%PDF-1.4\n", []
    for i, o in enumerate(objs, 1):
        offs.append(len(out))
        out += ("%d 0 obj\n%s\nendobj\n" % (i, o)).encode()
    x = len(out)
    out += ("xref\n0 %d\n0000000000 65535 f \n" % (len(objs) + 1)).encode() + b"".join(("%010d 00000 n \n" % o).encode() for o in offs)
    return out + ("trailer<</Size %d/Root 1 0 R>>\nstartxref\n%d\n%%%%EOF" % (len(objs) + 1, x)).encode()


class Parse(unittest.TestCase):
    def test_rows_and_arithmetic(self):
        rows, _ = pvc.parse(TEXT)
        self.assertEqual(len(rows), 6)
        self.assertEqual(rows[0]["registered"], 905)
        self.assertEqual(rows[5]["registered"], 1000)
        self.assertIn("WRAPS", rows[5]["location"])
        self.assertEqual([pvc.status(r) for r in rows], ["ok", "ok", "ok", "ok", "differs", "ok"])

    def test_trailing_percentage_column(self):
        rows, _ = pvc.parse("1 OSUN ATAKUMOSA EAST IWARA TOWN HALL IWARA 29-01-01-001 949 777 172 81.88%\n"
                            "2 OSUN ATAKUMOSA EAST IWARA UNITY PRY. SCHOOL, IWARA 29-01-01-002 775 622 153 80.26%\n"
                            "3 OSUN ATAKUMOSA EAST IWARA L.A. SCHOOL, IWIKUN 29-01-01-003 996 866 130 86.00%")
        self.assertEqual([r["code"] for r in rows], ["29-01-01-001", "29-01-01-002", "29-01-01-003"])
        self.assertEqual([pvc.status(r) for r in rows], ["ok", "ok", "differs"])

    def test_rows_seen_in_real_files(self):
        text = "\n".join([
            "398IMO EHIME MBANO AGBAJA COMMUNITY PRIMARY SCHOOL MGBAM/OFA I16-03-01-001 420 418 2",
            "406IMO EHIME MBANO AGBAJA COMMUNITY PRIMARY SCHOOL MGBAM/OFA16-03-01-009 251 246 5",
            "697IMO EZINIHITTE MBAISEOBOAMA/UMUNAMAUMUATUM/UMUOPARAGWU HALL OBOAMA16-04-11-012 675 674 1",
            "ARONDIZUOGU NKWO ACHI MARKET SQUARE NDIAKEME-UNO16-05-06-021 0 0 0",
            "1239IMO IKEDURU IHO AMAUKWU/UMUOKORO VILLAGE SQUARE IHO16-08-03-018 71 67 4",
            "1234 KOGI IJUMU ODO OLOGBO",
            "COMP.EBEGOGO IKARAWORO22-01-09-017 93 72 21",
            "BANK OZIOKUTU KABBA ROAD22-01-10-032 750 745 5"])
        rows, skipped = pvc.parse(text)
        self.assertEqual([r["code"] for r in rows], ["16-03-01-001", "16-03-01-009", "16-04-11-012", "16-05-06-021", "16-08-03-018", "22-01-09-017", "22-01-10-032"])
        self.assertEqual([r["registered"] for r in rows], [420, 251, 675, 0, 71, 93, 750])
        self.assertTrue(rows[0]["location"].startswith("IMO EHIME"))
        self.assertIn("ODO OLOGBO", rows[5]["location"])
        self.assertTrue(all(pvc.status(r) == "ok" for r in rows))

    def test_printed_total_reconciliation(self):
        rows, _ = pvc.parse("1 A B C D 01-01-01-001 10 8 2\n2 A B C D 01-01-01-002 20 15 5\nTOTAL 30 23 7\n")
        self.assertTrue(pvc.reconcile(rows, pvc.printed_total("TOTAL 30 23 7"))["matches"])
        r = pvc.reconcile(rows, pvc.printed_total("TOTAL 2,339,233 1,906,390 432,843 81.50%"))
        self.assertFalse(r["matches"])
        self.assertIsNone(pvc.reconcile(rows, pvc.printed_total("no total here")))
        r2 = pvc.reconcile(rows, (30, 22, 8))
        self.assertEqual(r2["difference"], (0, 1, -1))

    def test_non_table_text_gives_nothing(self):
        self.assertEqual(pvc.parse("Registered voters were 93,469,008 in 2023.\nNothing else.")[0], [])


class Ingest(unittest.TestCase):
    def setUp(self):
        self.ws = Workspace([], {})
        self.addCleanup(self.ws.tmp.cleanup)
        self.d = self.ws.d
        data = make_pdf(TEXT.splitlines())
        h, _ = inv.store_object(self.d, data, ".pdf")
        db = inv.open_db(self.d)
        db.execute("INSERT INTO sources(id,title,url,origin_group,scope,as_of,path,sha256,fetched_at,status) VALUES(?,?,?,?,?,?,?,?,?,?)",
                   ("auto-x", "Imo PVC", "https://inec.example.org/documents/Imo.pdf", "inec", "national", None, "x", h, inv.now(), "archived"))
        db.execute("INSERT INTO versions VALUES(?,?,?,?,?)", ("auto-x", h, ".pdf", len(data), inv.now()))
        db.commit(); db.close()

    def test_scan_and_ingest(self):
        import io
        out = io.StringIO()
        self.assertEqual(pvc.scan(self.d, out), 1)
        self.assertIn("not adding up 1", out.getvalue())
        s = pvc.ingest(self.d)
        self.assertEqual((s["documents"], s["rows"], s["not_adding_up"]), (1, 6, 1))
        self.assertEqual(pvc.ingest(self.d)["documents"], 0)
        files = os.listdir(os.path.join(self.d, "public", "pvc"))
        self.assertEqual(len(files), 1)
        with open(os.path.join(self.d, "public", "changelog.jsonl"), encoding="utf-8") as fh:
            self.assertTrue(verify_chain.check(fh.read())["ok"])

    def test_page_shows_totals_flagged_rows_and_downloads(self):
        import civiclens_site as site
        pvc.ingest(self.d)
        site.build(self.d, today="2026-12-11")
        with open(os.path.join(self.d, "site", "pvc.html"), encoding="utf-8") as fh:
            html = fh.read()
        self.assertIn("16-01-01-005", html)          # the row that does not add up
        self.assertIn("Original on INEC", html)
        self.assertIn("does not say why", html)
        csvs = os.listdir(os.path.join(self.d, "site", "data", "pvc"))
        self.assertEqual(len(csvs), 1)
        self.assertIn('data/pvc/' + csvs[0], html)
        self.assertNotRegex(html.lower(), r"fraud|rigg|winning|leading|projected")
        with open(os.path.join(self.d, "site", "index.html"), encoding="utf-8") as fh:
            home = fh.read()
        self.assertIn("PVC collection tables were read", home)
        self.assertIn("1 rows do not add up", home)
        # an older ingest without the summary table is filled in on the next run, without a second event
        db = inv.open_db(self.d)
        db.execute("DELETE FROM pvc_docs"); db.commit(); db.close()
        n = sum(1 for _ in open(os.path.join(self.d, "public", "changelog.jsonl"), encoding="utf-8"))
        pvc.ingest(self.d)
        self.assertEqual(len(pvc.read_summary(self.d)), 1)
        self.assertEqual(n, sum(1 for _ in open(os.path.join(self.d, "public", "changelog.jsonl"), encoding="utf-8")))


if __name__ == "__main__":
    unittest.main()


class RegisteredChanges(unittest.TestCase):
    def test_same_unit_code_with_a_different_registered_count_between_documents(self):
        ws = Workspace([], {})
        self.addCleanup(ws.tmp.cleanup)
        d = ws.d
        db = inv.open_db(d)
        for i, (reg, col, unc) in enumerate([(905, 876, 29), (910, 881, 29)]):
            text = TEXT.replace("905 876 29", "%d %d %d" % (reg, col, unc))
            data = make_pdf(text.splitlines())
            h, _ = inv.store_object(d, data, ".pdf")
            sid = "auto-%d" % i
            db.execute("INSERT INTO sources(id,title,url,origin_group,scope,as_of,path,sha256,fetched_at,status) VALUES(?,?,?,?,?,?,?,?,?,?)",
                       (sid, "PVC %d" % i, "https://inec.example.org/documents/Imo-%d.pdf" % i, "inec", "national", None, "x", h, inv.now(), "archived"))
            db.execute("INSERT INTO versions VALUES(?,?,?,?,?)", (sid, h, ".pdf", len(data), "2026-12-0%dT00:00:00+00:00" % (i + 1)))
        db.commit(); db.close()
        pvc.ingest(d)
        ch = pvc.registered_changes(d)
        self.assertEqual([x["code"] for x in ch], ["16-01-01-001"])
        self.assertEqual(ch[0]["change"], 5)
        import civiclens_site as site
        site.build(d, today="2026-12-11")
        with open(os.path.join(d, "site", "pvc.html"), encoding="utf-8") as fh:
            html = fh.read()
        self.assertIn("differs between documents (1)", html)
        self.assertIn("+5", html)
