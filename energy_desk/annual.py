"""Recheck reviewed EIA residential sales and flag new annual editions for review."""
import hashlib
import io
import os
from datetime import datetime, timezone
from decimal import Decimal
from html.parser import HTMLParser
from pathlib import Path
import re
from urllib.parse import urljoin
from urllib.request import HTTPRedirectHandler, Request, build_opener
from urllib.robotparser import RobotFileParser
from urllib.parse import urlsplit
from urllib.error import HTTPError
import time
from xml.etree import ElementTree as ET
from zipfile import ZipFile

INDEX = "https://www.eia.gov/electricity/data/eia861/"
YEAR = 2025
# Utility ID: (name, revenue in thousands of dollars, MWh, accounts).
REVIEWED = {
    "19266": ("Tullahoma", 15277, 130354, 9324),
    "17740": ("Sparta", 3296, 26374, 2270),
    "12186": ("McMinnville", 10379, 79975, 6702),
    "2960": ("Caney Fork", 58198, 427996, 29863),
}


class Releases(HTMLParser):
    def __init__(self):
        super().__init__()
        self.urls = {}

    def handle_starttag(self, tag, attrs):
        if tag == "a":
            url = urljoin(INDEX, dict(attrs).get("href") or "")
            m = re.fullmatch(re.escape(INDEX) + r"(?:archive/)?zip/f861(20\d\d)\.zip", url)
            if m:
                self.urls[int(m[1])] = url


class FixedOrigin(HTTPRedirectHandler):
    def redirect_request(self, req, fp, code, msg, headers, newurl):
        raise ValueError("Source redirected; review the new official address")


def fetch(url, limit):
    req = Request(url, headers={"User-Agent": "WarrenCountyWatchdogEnergy/1.0"})
    with build_opener(FixedOrigin()).open(req, timeout=25) as response:
        data = response.read(limit + 1)
    if len(data) > limit:
        raise ValueError("Source exceeds check size limit")
    return data


def member(archive, path, limit):
    if archive.getinfo(path).file_size > limit:
        raise ValueError("Workbook member exceeds check size limit")
    return archive.read(path)


def audit(bundle, year):
    with ZipFile(io.BytesIO(bundle)) as z:
        workbook = member(z, f"Sales_Ult_Cust_{year}.xlsx", 16_000_000)
    with ZipFile(io.BytesIO(workbook)) as w:
        def xml(path):
            return ET.fromstring(member(w, path, 16_000_000))
        sheets = xml("xl/workbook.xml").findall(".//{*}sheet")
        if not sheets or sheets[0].get("name") != "States":
            raise ValueError("States worksheet moved")
        relationship = sheets[0].get("{http://schemas.openxmlformats.org/officeDocument/2006/relationships}id")
        if not any(r.get("Id")==relationship and r.get("Target")=="worksheets/sheet1.xml" for r in xml("xl/_rels/workbook.xml.rels")):
            raise ValueError("States worksheet relationship changed")
        strings = ["".join(item.itertext()) for item in xml("xl/sharedStrings.xml")]
        rows = xml("xl/worksheets/sheet1.xml").findall(".//{*}row")
    found = {}
    for row in rows:
        fields = {}
        for cell in row.findall("{*}c"):
            value = cell.findtext("{*}v")
            if value is not None:
                fields[cell.get("r").rstrip("0123456789")] = strings[int(value)] if cell.get("t") == "s" else value
        n = row.get("r")
        if n == "1" and fields.get("J") != "RESIDENTIAL":
            raise ValueError("Residential group changed")
        if n == "3" and [fields.get(k) for k in "BJKL"] != ["Utility Number","Thousand Dollars","Megawatthours","Count"]:
            raise ValueError("Survey units changed")
        ident = fields.get("B")
        if ident in REVIEWED and [fields.get(k) for k in "ADEFG"] == [str(year),"A","Bundled","O","TN"]:
            if ident in found:
                raise ValueError("Duplicate comparable utility row")
            found[ident] = (int(n), *(int(fields[k]) for k in "JKL"))
    if found.keys() != REVIEWED.keys():
        raise ValueError("Comparable utility row missing")
    return found


def check_access():
    policy = RobotFileParser()
    try:
        policy.parse(fetch("https://www.eia.gov/robots.txt", 120_000).decode().splitlines())
    except HTTPError as error:
        if error.code != 404:
            raise
        policy.parse([])
    agent = "WarrenCountyWatchdogEnergy/1.0"
    pace = policy.request_rate(agent)
    delay = max(1, policy.crawl_delay(agent) or 0, pace.seconds / pace.requests if pace else 0)
    def allow(url):
        # The agency explicitly restricts archived directories with a wildcard.
        if "/archive/" in urlsplit(url).path or not policy.can_fetch(agent, url) or delay > 30:
            raise PermissionError("Annual survey access is restricted")
        time.sleep(delay)
    return allow


def check():
    allow = check_access()
    allow(INDEX)
    releases = Releases()
    releases.feed(fetch(INDEX, 600_000).decode())
    if max(releases.urls) > YEAR:
        return f"New EIA {max(releases.urls)} edition listed. Compare the new rows before updating the reviewed {YEAR} figures.", False
    url = releases.urls[YEAR]
    allow(url)
    bundle = fetch(url, 32_000_000)
    found = audit(bundle, YEAR)
    lines = [f"### Residential sales check · {datetime.now(timezone.utc).isoformat(timespec='seconds')}",
             f"[EIA {YEAR} annual workbook]({url}) · States worksheet, columns J–L",
             f"Archive SHA-256: `{hashlib.sha256(bundle).hexdigest()}`", ""]
    ok = True
    for ident, (name, *expected) in REVIEWED.items():
        row, revenue, sales, accounts = found[ident]
        if sales <= 0:
            raise ValueError("Nonpositive sales")
        price = Decimal(revenue) * 1000 / sales
        same = [revenue, sales, accounts] == expected
        lines.append(f"- {name}, row {row}: ${revenue*1000:,} / {sales:,} MWh = ${price:.2f}/MWh. " +
                     ("Reviewed figures matched." if same else "Changed figures require review."))
        ok &= same
    return "\n".join(lines), ok


if __name__ == "__main__":
    try:
        report, passed = check()
    except Exception as error:
        report, passed = f"Energy survey check incomplete ({type(error).__name__}). The published edition awaits review.", False
    print(report)
    if os.environ.get("GITHUB_STEP_SUMMARY"):
        with Path(os.environ["GITHUB_STEP_SUMMARY"]).open("a") as f:
            print(report, file=f)
    raise SystemExit(0 if passed else 1)
