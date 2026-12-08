"""Recheck selected FY2025 MES expenses and transfers. Read official records only."""
import hashlib
import os
import re
import resource
import subprocess
import tempfile
import time
from datetime import datetime, timezone
from pathlib import Path
from urllib import error, request, robotparser

ORIGIN = "https://comptroller.tn.gov"
AUDIT = ORIGIN + "/content/dam/cot/la/advanced-search/2025/utilities/3037-2025-c-mcminnvilleele-rpt-cpa437-12-23-25.pdf"
INDEX = ORIGIN + "/advanced-search.html"
ROBOTS = ORIGIN + "/robots.txt"
AGENT = "WarrenCountyWatchdogEnergy/1.0"
REVIEWED_HASH = "4ae17846b432e632bd47cd7587cbf4b21bf0e16e2f00fe6cbfc891a36c92de4d"
LIMITS = {ROBOTS: 100_000, AUDIT: 16_000_000}
# Positive expense/payment amounts. Each locator is a physical PDF page.
ROWS = {
    "Purchased power": (12, "Purchased Power", 16_315_052),
    "Operations and maintenance": (12, "Operation and maintenance expense", 2_686_860),
    "Administration and general": (12, "Administration and general expense", 1_685_007),
    "Payment to Warren County": (16, "Payments to Warren County", 121_766),
    "Transfer to the City of McMinnville": (16, "Transfers to primary government - City of McMinnville", 419_416),
}
FOLLOW_UP = ("To trace costs to a recipient, compare wholesale invoices, the rate agreement, demand charges and credits "
             "for the same months. Compare contracts, invoices, disbursements and the work received before assessing a private benefit.")
EDITION_LIMIT = (f"[Find newer audits]({INDEX}). The Comptroller uses a hosted search. "
                 "This check covers the cited FY2025 PDF only.")


class RejectRedirect(request.HTTPRedirectHandler):
    def redirect_request(self, *args):
        raise ValueError("Source address changed")


def fetch(url):
    limit = LIMITS[url]
    req = request.Request(url, headers={"User-Agent": AGENT, "Accept-Encoding": "identity"})
    with request.build_opener(RejectRedirect()).open(req, timeout=10) as response:
        if int(response.headers.get("Content-Length", "0")) > limit:
            raise ValueError("Source exceeds the byte limit")
        data = bytearray()
        deadline = time.monotonic() + 30
        while len(data) <= limit and time.monotonic() < deadline:
            chunk = response.read(min(64 * 1024, limit + 1 - len(data)))
            if not chunk:
                return bytes(data)
            data.extend(chunk)
        raise ValueError("Source exceeds the time or byte limit")


def delay_for_robots():
    try:
        policy = fetch(ROBOTS).decode("utf-8-sig")
    except error.HTTPError as err:
        if err.code == 404:
            return 1
        raise
    rules = robotparser.RobotFileParser()
    rules.parse(policy.splitlines())
    if not rules.can_fetch(AGENT, AUDIT):
        raise PermissionError("The archive does not allow this check")
    rate = rules.request_rate(AGENT)
    delay = max(1, rules.crawl_delay(AGENT) or 0, rate.seconds / rate.requests if rate else 0)
    if delay > 30:
        raise PermissionError("The requested wait exceeds this job's time budget")
    return delay


def cap_extractor():
    # Single read-only Poppler process, no shell. Bounds apply to its output file and CPU time.
    resource.setrlimit(resource.RLIMIT_FSIZE, (256_000, 256_000))
    resource.setrlimit(resource.RLIMIT_CPU, (10, 10))
    if os.uname().sysname == "Linux":
        resource.setrlimit(resource.RLIMIT_AS, (512 * 1024**2, 512 * 1024**2))


def read_pages(pdf):
    if len(pdf) > LIMITS[AUDIT] or not pdf.startswith(b"%PDF-"):
        raise ValueError("Expected a bounded PDF")
    pages = {}
    with tempfile.TemporaryDirectory() as temp:
        source = Path(temp) / "audit.pdf"
        output = Path(temp) / "page.txt"
        source.write_bytes(pdf)
        for page in (12, 16):
            subprocess.run(["pdftotext", "-f", str(page), "-l", str(page), "-layout", str(source), str(output)],
                           timeout=15, check=True, stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL,
                           preexec_fn=cap_extractor)
            pages[page] = output.read_text(encoding="utf-8")
    return pages


def extract(pages):
    if not re.search(r"June 30, 2025\s+June 30, 2024", pages[12], flags=re.I):
        raise ValueError("Financial statement years or columns changed")
    if not all(re.search(pattern, pages[16], flags=re.I) for pattern in
               (r"McMINNVILLE ELECTRIC SYSTEM", r"STATEMENT OF CASH FLOWS", r"Year ended June 30, 2025")):
        raise ValueError("Cash flow statement identity changed")
    values = {}
    for name, (page, label, _) in ROWS.items():
        # First column on page 12 is FY2025. On page 16, parentheses identify cash outflows.
        number = r"(\d{1,3}(?:,\d{3})*|\d+)"
        field = (r"\$[ \t]*" + number + r"(?=[ \t]+\$)" if page == 12
                 else r"\(" + number + r"\)[ \t]*$")
        matches = re.findall(r"^[ \t]*" + re.escape(label) + r"[ \t]+" + field, pages[page], re.M | re.I)
        if len(matches) != 1:
            raise ValueError("Numeric locator changed or duplicated")
        values[name] = int(matches[0].replace(",", ""))
    return values


def check():
    stamp = datetime.now(timezone.utc).isoformat(timespec="seconds")
    lines = [f"### Electric system cost check · {stamp}", f"[FY2025 financial report]({AUDIT}) · PDF pages 12 and 16"]
    try:
        time.sleep(delay_for_robots())
        pdf = fetch(AUDIT)
        digest = hashlib.sha256(pdf).hexdigest()
        lines.append(f"Retrieved SHA-256: `{digest}`.")
        values = extract(read_pages(pdf))
    except (ValueError, OSError, UnicodeError, subprocess.SubprocessError) as exc:
        # Exceptions and PDFs can contain arbitrary text. Only the known type reaches the log.
        lines += [f"Coverage incomplete ({type(exc).__name__}). The reviewed values await a successful check.",
                  EDITION_LIMIT, FOLLOW_UP]
        return "\n\n".join(lines), False
    same = True
    for name, actual in values.items():
        page, _, expected = ROWS[name]
        if actual != expected:
            same = False
        status = "Matched" if actual == expected else f"Changed from ${expected:,} and requires review"
        lines.append(f"{name} (p. {page}): ${actual:,}. {status}.")
    if digest != REVIEWED_HASH:
        lines.append("The PDF bytes changed. Review the rest of the document before using this replacement.")
        same = False
    lines += [EDITION_LIMIT, FOLLOW_UP]
    return "\n\n".join(lines), same


if __name__ == "__main__":
    report, passed = check()
    print(report)
    if os.environ.get("GITHUB_STEP_SUMMARY"):
        with Path(os.environ["GITHUB_STEP_SUMMARY"]).open("a", encoding="utf-8") as file:
            print(report, file=file)
    raise SystemExit(0 if passed else 1)
