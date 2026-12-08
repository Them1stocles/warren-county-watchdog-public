import csv
import io
import unittest
from urllib.error import HTTPError

from energy_desk import generation as g


def sample(*rows, header=g.COLUMNS):
    stream = io.StringIO()
    writer = csv.writer(stream)
    writer.writerow(header)
    writer.writerows(rows)
    return stream.getvalue().encode()


ROW = ("TVA", g.UTC_HOUR, g.LOCAL_HOUR, "8460", "20485")


class GenerationCheckTest(unittest.TestCase):
    def run_check(self, content, robots=b"User-agent: *\nAllow: /\n"):
        def read(url, _limit):
            if url.endswith("/robots.txt"):
                if isinstance(robots, Exception):
                    raise robots
                return robots
            self.assertEqual(url, g.SOURCE)
            return content
        return g.check(read, lambda _: None)

    def test_recomputes_reviewed_figures(self):
        summary, ok = self.run_check(sample(ROW))
        self.assertTrue(ok)
        self.assertIn("41.3%", summary)
        self.assertIn("SHA-256", summary)

    def test_difference_and_unusable_data_are_distinct(self):
        summary, ok = self.run_check(sample((*ROW[:3], "8100", "20485")))
        self.assertFalse(ok)
        self.assertIn("source figures changed", summary)
        for data in [sample(ROW, ROW), sample(ROW[:4]), sample(("OTHER", *ROW[1:])),
                     sample((*ROW[:3], "", "0")), sample(ROW, header=(*g.COLUMNS[:4], "capacity"))]:
            summary, ok = self.run_check(data)
            self.assertFalse(ok)
            self.assertIn("Coverage incomplete", summary)

    def test_crawl_limits_and_outage(self):
        for robots in [b"User-agent: *\nDisallow: /electricity/", b"User-agent: *\nCrawl-delay: 20", HTTPError("", 429, "", {}, None)]:
            summary, ok = self.run_check(sample(ROW), robots=robots)
            self.assertFalse(ok)
            self.assertNotIn("SHA-256", summary)

    def test_unpublished_robots_file(self):
        _, ok = self.run_check(sample(ROW), robots=HTTPError("", 404, "", {}, None))
        self.assertTrue(ok)


if __name__ == "__main__":
    unittest.main()
