"""Recheck the published TVA generation example in EIA's key-free balance file."""
import csv
from datetime import datetime, timezone
from decimal import Decimal
import hashlib
import io
import os
from pathlib import Path
import time
from urllib.error import HTTPError, URLError
from urllib.request import Request, HTTPRedirectHandler, build_opener
from urllib.robotparser import RobotFileParser

ORIGIN = "https://www.eia.gov"
SOURCE = ORIGIN + "/electricity/gridmonitor/sixMonthFiles/EIA930_BALANCE_2025_Jul_Dec.csv"
AGENT = "WarrenCountyWatchdog"
UTC_HOUR = "12/09/2025 9:00:00 AM"
LOCAL_HOUR = "12/09/2025 3:00:00 AM"
COLUMNS = ("Balancing Authority", "UTC Time at End of Hour", "Local Time at End of Hour",
           "Net Generation (MW) from Nuclear", "Net Generation (MW)")
REVIEWED = (8460, 20485)
LIMIT = 52 * 1024 * 1024


class EvidenceError(ValueError):
    pass


class FixedOrigin(HTTPRedirectHandler):
    def redirect_request(self, *args):
        raise EvidenceError("The EIA address changed. Review the new destination.")


def fetch(url, limit):
    request = Request(url, headers={"User-Agent": AGENT + "/1.0"})
    with build_opener(FixedOrigin()).open(request, timeout=25) as response:
        size = response.headers.get("Content-Length")
        if size is not None and int(size) > limit:
            raise EvidenceError("Source file exceeds the check size limit.")
        data = response.read(limit + 1)
    if len(data) > limit or (size is not None and len(data) != int(size)):
        raise EvidenceError("Source size exceeded the limit or the transfer was incomplete.")
    return data


def request_spacing(read):
    try:
        content = read(ORIGIN + "/robots.txt", 65536)
    except HTTPError as error:
        if error.code in (404, 410):
            return 1
        raise
    rules = RobotFileParser()
    rules.parse(content.decode("utf-8").splitlines())
    if not rules.can_fetch(AGENT, SOURCE):
        raise EvidenceError("EIA crawl rules limit access to this file.")
    rate = rules.request_rate(AGENT)
    interval = max(1, rules.crawl_delay(AGENT) or 0, rate.seconds / rate.requests if rate and rate.requests else 0)
    if interval > 15:
        raise EvidenceError("EIA crawl spacing exceeds this job's request budget.")
    return interval


def observation(content):
    with io.TextIOWrapper(io.BytesIO(content), encoding="utf-8-sig", newline="") as stream:
        rows = csv.reader(stream, strict=True)
        header = next(rows, [])
        if any(header.count(name) != 1 for name in COLUMNS):
            raise EvidenceError("The identity, time or generation columns changed.")
        area, utc, local, nuclear, total = (header.index(name) for name in COLUMNS)
        found = None
        for number, row in enumerate(rows, 2):
            if len(row) != len(header):
                raise EvidenceError("An EIA CSV row is incomplete.")
            if row[area] != "TVA" or row[utc] != UTC_HOUR:
                continue
            if found or row[local] != LOCAL_HOUR:
                raise EvidenceError("The reporting hour is duplicated or its time zone changed.")
            values = [row[nuclear], row[total]]
            if any(not value.isascii() or not value.isdecimal() or len(value) > 10 for value in values):
                raise EvidenceError("EIA reported a missing or unexpected generation value.")
            found = number, int(values[0]), int(values[1])
    if found is None:
        raise EvidenceError("The TVA record for the reviewed hour is missing.")
    return found


def check(read=fetch, sleep=time.sleep):
    timestamp = datetime.now(timezone.utc).isoformat(timespec="seconds")
    lines = [f"### Regional power check · {timestamp}",
             f"[EIA-930 balance file, second half of 2025]({SOURCE}), TVA, hour ending December 9 at 09:00 UTC (3 a.m. Central)."]
    try:
        sleep(request_spacing(read))
        content = read(SOURCE, LIMIT)
        lines.append(f"Source SHA-256: `{hashlib.sha256(content).hexdigest()}` ({len(content):,} bytes).")
        number, nuclear, total = observation(content)
        lines.append(f"CSV row {number:,}: {nuclear:,} MW nuclear, {total:,} MW total net generation averaged over the hour.")
        if total <= 0:
            raise EvidenceError("The total is zero; a nuclear share cannot be calculated.")
        percent = Decimal(nuclear) * 100 / total
        lines.append(f"Nuclear supplied {percent:.1f}% of regional net generation. Each hour-average MW corresponds to one MWh for this hour. Imports and exports are outside this comparison.")
        passed = (nuclear, total) == REVIEWED
        lines.append("Both reviewed figures matched." if passed else "The source figures changed. Compare with the reviewed 8,460 and 20,485 before updating the page.")
    except HTTPError as error:
        passed = False
        lines.append(f"Coverage incomplete. EIA returned HTTP {error.code}. Await the next check.")
    except EvidenceError as error:
        passed = False
        lines.append(f"Coverage incomplete. {error}")
    except (URLError, OSError, ValueError, csv.Error) as error:
        passed = False
        lines.append(f"Coverage incomplete. Source unavailable or unreadable ({type(error).__name__}).")
    return "\n".join(lines), passed


if __name__ == "__main__":
    summary, ok = check()
    print(summary)
    if destination := os.environ.get("GITHUB_STEP_SUMMARY"):
        with Path(destination).open("a", encoding="utf-8") as stream:
            print(summary, file=stream)
    raise SystemExit(0 if ok else 1)
