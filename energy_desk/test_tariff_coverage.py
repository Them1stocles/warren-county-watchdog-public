import unittest
from unittest.mock import Mock
from pathlib import Path
from datetime import datetime, timezone
try:
    from . import worker
except ImportError:
    import worker


NOW = datetime(2026, 12, 12, 7, tzinfo=timezone.utc)
RULES = b"User-agent: *\nDisallow: /wp-content/uploads/"
LISTING = b'<a href="/wp-content/uploads/WEBSITE-RATE-SHEET-DEC-2026.pdf">Rate sheet</a>'


class TariffCoverageTests(unittest.TestCase):
    def test_missing_listing_recovers_once_without_fetching_the_restricted_sheet(self):
        reader = Mock(side_effect=[RULES, b'<html>No listing</html>', LISTING])
        sleep = Mock()
        result = worker.observe("layout", NOW, reader, sleep)
        self.assertEqual([row["result"] for row in result["listing_attempts"]],
                         ["dated_rate_link_missing", "dated_link_found"])
        self.assertEqual(result["reason"], "document_access_restricted")
        self.assertNotIn("terms", result)
        sleep.assert_called_once_with(8)
        self.assertEqual(reader.call_count, 3)
        self.assertEqual(worker.coverage_label(worker.compare(result, result, {}, NOW)), "listing_only")

    def test_missing_after_two_attempts_keeps_prior_verified_terms(self):
        reader = Mock(side_effect=[RULES, b'<html></html>', b'<html></html>'])
        result = worker.observe("raw", NOW, reader, Mock())
        old = {"last_verified_terms": {"fixed_usd": "24.05"}}
        report = worker.compare(result, result, old, NOW)
        self.assertEqual(worker.coverage_label(report), "missing_listing")
        self.assertEqual(report["last_verified_terms"], old["last_verified_terms"])
        self.assertEqual(reader.call_count, 3)

    def test_policy_challenge_rate_limit_and_ambiguous_links_stop_without_retry(self):
        for responses in ([b"<html>Access check</html>"], [b""], [b"User-agent: *\nCrawl-delay: 20"],
                          [RULES, b"<title>Just a moment...</title>"],
                          [RULES, worker.ReadLimit("http_429")],
                          [RULES, LISTING + LISTING.replace(b".pdf", b"-revised.pdf")]):
            reader = Mock(side_effect=responses)
            sleep = Mock()
            result = worker.observe("layout", NOW, reader, sleep)
            self.assertEqual(result["status"], "limited")
            self.assertEqual(reader.call_count, len(responses))
            sleep.assert_not_called()

    def test_access_delay_and_invalid_unrelated_link(self):
        reader = Mock(side_effect=[RULES + b"\nCrawl-delay: 4", b'<a href="http://[bad">Bad</a>' + LISTING])
        sleep = Mock()
        result = worker.observe("raw", NOW, reader, sleep)
        self.assertEqual(result["reason"], "document_access_restricted")
        sleep.assert_called_once_with(4)

    def test_public_coverage_markers_match_reader_conditions(self):
        site = Path(__file__).resolve().parents[1] / "deploy/public-site"
        workflow = (site / ".github/workflows/electricity-review.yml").read_text()
        view = (site / "assets/electricity.js").read_text()
        for status in ("verified", "listing_only", "missing_listing", "stale", "disagreement", "unavailable"):
            self.assertEqual(workflow.count("name: Tariff coverage · " + status), 1)
            self.assertIn(f"steps.comparison.outputs.coverage == '{status}'", workflow)
            self.assertIn(status + ":", view)
