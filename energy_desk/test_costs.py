import hashlib
import unittest
from unittest.mock import patch

from energy_desk import costs


def pages():
    return {
        12: ("June 30, 2025       June 30, 2024\n"
             " Purchased Power   $ 16,315,052  $ 15,181,392\n"
             " Operation and maintenance expense   $ 2,686,860  $ 2,326,008\n"
             " Administration and general expense   $ 1,685,007  $ 1,644,091\n"),
        16: ("McMINNVILLE ELECTRIC SYSTEM\nSTATEMENT OF CASH FLOWS\nYear ended June 30, 2025\n"
             " Payments to Warren County       (121,766)\n"
             " Transfers to primary government - City of McMinnville     (419,416)\n"),
    }


class AuditChecks(unittest.TestCase):
    def test_numeric_locators_and_cash_direction(self):
        self.assertEqual(costs.extract(pages()), {key: row[2] for key, row in costs.ROWS.items()})
        invalid = pages()
        invalid[16] = invalid[16].replace("(121,766)", "121,766")
        with self.assertRaises(ValueError):
            costs.extract(invalid)

    def test_prior_year_and_duplicate_change_require_review(self):
        for change in [lambda p: p.replace("June 30, 2025", "June 30, 2026"),
                       lambda p: p + "Purchased Power  $ 12  $ 42\n"]:
            doc = pages()
            doc[12] = change(doc[12])
            with self.assertRaises(ValueError):
                costs.extract(doc)

    def test_source_bytes_separate_from_numeric_change_and_pdf_text_never_echoed(self):
        raw = b"%PDF-example"
        digest = hashlib.sha256(raw).hexdigest()
        for baseline, power, ok in [(digest, "16,315,052", True), (digest, "16,415,052", False),
                                    ("changed-bytes", "16,315,052", False)]:
            doc = pages()
            doc[12] = doc[12].replace("16,315,052", power) + "::notice::untrusted source prose"
            with patch.object(costs, "REVIEWED_HASH", baseline), patch.object(costs, "delay_for_robots", return_value=0), \
                 patch.object(costs, "fetch", return_value=raw), patch.object(costs, "read_pages", return_value=doc):
                report, passed = costs.check()
            self.assertEqual(passed, ok)
            self.assertIn(power, report)
            self.assertNotIn("untrusted", report)
            if power != "16,315,052":
                self.assertIn("Changed from $16,315,052", report)

    def test_robots_failure_or_redirect_stops_before_pdf(self):
        with patch.object(costs, "fetch", return_value=b"User-agent: *\nDisallow: /content/") as fake:
            report, passed = costs.check()
            self.assertFalse(passed)
            self.assertIn("PermissionError", report)
            fake.assert_called_once_with(costs.ROBOTS)
        with self.assertRaises(ValueError):
            costs.RejectRedirect().redirect_request(None, None, 302, "", {}, "https://example.com")
        with self.assertRaises(KeyError):
            costs.fetch("https://example.com/unknown.pdf")

    def test_malformed_pdf_stops(self):
        with self.assertRaises(ValueError):
            costs.read_pages(b"<html>Document unavailable</html>")


if __name__ == "__main__":
    unittest.main()
