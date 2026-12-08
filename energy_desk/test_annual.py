import unittest
from unittest.mock import patch

from energy_desk import annual


class AnnualTests(unittest.TestCase):
    def test_source_discovery_rejects_unrelated_bundles(self):
        r = annual.Releases()
        r.feed('<a href="zip/f8612025.zip"></a><a href="https://elsewhere.example/zip/f8612099.zip"></a><a href="zip/f8612026er.zip"></a>')
        self.assertEqual(r.urls, {2025: annual.INDEX+'zip/f8612025.zip'})

    def test_new_edition_needs_editor(self):
        with patch.object(annual, 'check_access', return_value=lambda url: None), patch.object(annual, 'fetch',return_value=b'<a href="archive/zip/f8612025.zip"></a><a href="zip/f8612026.zip"></a>') as fetch:
            message, passed = annual.check()
        self.assertFalse(passed)
        self.assertIn('2026',message)
        self.assertEqual(fetch.call_count,1)

    def test_changed_values_need_review_even_when_rounded_price_matches(self):
        baseline = {k:(10,*row[1:]) for k,row in annual.REVIEWED.items()}
        baseline['12186'] = (747,10379,79976,6702)
        with patch.object(annual,'check_access', return_value=lambda url:None), patch.object(annual,'fetch',side_effect=[b'<a href="zip/f8612025.zip"></a>',b'data']), patch.object(annual,'audit',return_value=baseline):
            summary, passed = annual.check()
        self.assertIn('79,976', summary)
        self.assertFalse(passed)
