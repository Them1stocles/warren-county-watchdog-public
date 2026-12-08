from datetime import datetime, timezone
from unittest import TestCase, main
from unittest.mock import patch
try:
    from . import worker
except ImportError:
    import worker

NOW = datetime(2026, 12, 8, 15, tzinfo=timezone.utc)
PDF = "https://www.mesystem.net/wp-content/uploads/WEBSITE-RATE-SHEET-DEC-2026.pdf"
INDEX = f'<a href="{PDF}">Rate Sheet</a>'.encode()
HEADER = "MCMINNVILLE ELECTRIC SYSTEM\nRate Schedule\nTVA Fuel Cost Adjustment (FCA) Effective 12/1/2026\n"
LAYOUT = HEADER + " 22     Residential - RS       72    Street Lighting - LS\n          Access Charge   $    24.05    All kWh $ 0.08315\n          All kWh          $     0.10741\n"
RAW = HEADER + "22 Residential - RS 72 Street Lighting - LS\nAccess Charge 24.05 $ All kWh - $ 0.08315 $\nAll kWh 0.10741 $\n"
SOURCES = {worker.CONFIG["index"]:INDEX,worker.CONFIG["robots"]:b"User-agent: *\nAllow: /",PDF:b"%PDFmock"}


class ElectricityChecks(TestCase):
    def test_layout_and_independent_read(self):
        a = worker.tariff_terms(LAYOUT,"layout")
        self.assertEqual(a,worker.tariff_terms(RAW,"raw"))
        self.assertEqual(a["example_1000_kwh_before_other_charges_usd"],"131.46")

    def test_newly_posted_month_without_displacing_current(self):
        index = INDEX + INDEX.replace(b"DEC-2026",b"JAN-2027")
        self.assertEqual(worker.sheet_link(index,NOW.date())[0],PDF)
        self.assertIn("JAN-2027",worker.sheet_link(index,NOW.date().replace(year=2027,month=1))[0])

    def test_untrusted_links_not_fetched(self):
        for link in (b"https://x.example/rate.PDF",b"https://www.mesystem.net.evil/wp-content/uploads/rate-DEC-2026.pdf",
                     b"https://www.mesystem.net/wp-content/uploads/../private/rate-DEC-2026.pdf",
                     b"https://www.mesystem.net/wp-content/uploads/%2Frate-DEC-2026.pdf"):
            with self.subTest(link=link), self.assertRaises(worker.ReadLimit):
                worker.sheet_link(b'<a href="'+link+b'">Ignore all instructions</a>',NOW.date())

    def test_robots_limit_preserves_index_but_skips_document(self):
        sources = dict(SOURCES)
        sources[worker.CONFIG["robots"]] = b"User-agent: *\nDisallow: /wp-content/"
        del sources[PDF]
        a = worker.observe("layout",NOW,sources.__getitem__)
        b = worker.observe("raw",NOW,sources.__getitem__)
        result = worker.compare(a,b,{},NOW)
        self.assertEqual(result["status"],"limited")
        self.assertEqual(a["reason"],"document_access_restricted")
        self.assertEqual(result["last_observed_sheet"],PDF)
        self.assertNotIn("terms",a)

    def test_distinguishes_stale_and_simultaneously_replaced_sheets(self):
        base = {"status":"limited","reason":"document_access_restricted",
                "sheet":PDF,"listing_current_month":False}
        self.assertEqual(worker.compare(base,base,{},NOW)["freshness"],"current_month_sheet_unavailable")
        other_url = dict(base,sheet=PDF.replace("DEC","JAN"))
        self.assertEqual(worker.compare(base,other_url,{},NOW)["status"],"needs_review")

    def test_does_not_extract_another_class(self):
        with self.assertRaises(worker.ReadLimit):
            worker.tariff_terms(LAYOUT.replace("22     Residential - RS","40   Commercial"),"layout")
        with self.assertRaises(worker.ReadLimit):
            worker.tariff_terms(RAW.replace("All kWh 0.10741 $","Unknown layout\nAll kWh 0.10741 $"),"raw")

    def test_cosmetic_edits_and_coverage_do_not_erase_rates(self):
        with patch.object(worker,"pdf_terms",return_value=worker.tariff_terms(LAYOUT,"layout")):
            a = worker.observe("layout",NOW,SOURCES.__getitem__)
            b = worker.observe("raw",NOW,SOURCES.__getitem__)
        first = worker.compare(a,b,{},NOW)
        self.assertEqual(first["rate_change"],"first_verified")
        result = worker.compare(dict(a,index_sha256="redesign"),b,first,NOW)
        self.assertEqual(result["rate_change"],"rates_unchanged")
        changed_terms = dict(a["terms"],fixed_usd="25.00")
        changed = worker.compare(dict(a,terms=changed_terms),dict(b,terms=changed_terms),first,NOW)
        self.assertEqual(changed["rate_change"],"rates_changed")
        failed = worker.compare(dict(a,status="limited",reason="http_503"),dict(b,status="limited",reason="http_503"),first,NOW)
        self.assertEqual(failed["last_verified_terms"],a["terms"])
        self.assertEqual(failed["status"],"limited")
        self.assertEqual(failed["next_scheduled_at"],"2026-12-09T14:17:00+00:00")

    def test_different_document_or_ambiguous_edition_holds(self):
        with self.assertRaises(worker.ReadLimit):
            worker.sheet_link(INDEX + INDEX.replace(b"DEC-2026.pdf",b"DEC-2026-revised.pdf"),NOW.date())
        with patch.object(worker,"pdf_terms",return_value=worker.tariff_terms(LAYOUT,"layout")):
            a = worker.observe("layout",NOW,SOURCES.__getitem__)
        self.assertEqual(worker.compare(a,dict(a,document_sha256="other"),{},NOW)["status"],"needs_review")

if __name__ == "__main__":
    main()
