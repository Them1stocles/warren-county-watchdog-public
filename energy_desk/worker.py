"""Bounded, read-only MES tariff collector and independent verification pass."""
import argparse
import calendar
import hashlib
import json
import os
import re
import subprocess
import sys
import time
from datetime import date, datetime, timedelta, timezone
from decimal import Decimal
from html.parser import HTMLParser
from pathlib import Path
from urllib.error import HTTPError, URLError
from urllib.parse import urljoin, urlsplit
from urllib.request import HTTPRedirectHandler, Request, build_opener
from urllib.robotparser import RobotFileParser
from zoneinfo import ZoneInfo

CONFIG = json.loads(Path(__file__).with_name("sources.json").read_text())
AGENT = "WarrenCountyWatchdogEnergy/1.0"
DOLLAR = Decimal("0.01")
MAX_BYTES = 4 * 1024 * 1024
TARIFF_PATH = re.compile(r"/wp-content/uploads/(?:[0-9]{4}/[0-9]{2}/)?[a-z0-9_%(). -]*rate[a-z0-9_%(). -]*\.pdf", re.I)
MONTHS = {name.lower(): n for n in range(1, 13) for name in (calendar.month_name[n], calendar.month_abbr[n])}


class ReadLimit(Exception):
    """Only fixed, operator-authored coverage reasons enter public receipts."""


class NoRedirect(HTTPRedirectHandler):
    def redirect_request(self, req, fp, code, msg, headers, newurl):
        raise ReadLimit("redirect_needs_review")


def allowed(url):
    parts = urlsplit(url)
    return (parts.scheme == "https" and parts.netloc == "www.mesystem.net" and not parts.query
            and not parts.fragment and (url in (CONFIG["index"], CONFIG["robots"]) or
            (TARIFF_PATH.fullmatch(parts.path) and "%" not in parts.path.replace("%20", ""))))


def fetch(url):
    if not allowed(url):
        raise ReadLimit("link_outside_registry")
    try:
        request = Request(url, headers={"User-Agent": AGENT, "Accept-Encoding": "identity"})
        with build_opener(NoRedirect).open(request, timeout=10) as response:
            body = response.read(MAX_BYTES + 1)
    except HTTPError as exc:
        raise ReadLimit(f"http_{exc.code}") from exc
    except (URLError, OSError):
        raise ReadLimit("source_unavailable") from None
    if len(body) > MAX_BYTES:
        raise ReadLimit("document_exceeds_size_limit")
    return body


class Links(HTMLParser):
    def __init__(self):
        super().__init__()
        self.urls = []

    def handle_starttag(self, tag, attrs):
        if tag == "a":
            value = dict(attrs).get("href")
            if value:
                try:
                    self.urls.append(urljoin(CONFIG["index"], value))
                except ValueError:
                    # A malformed unrelated link cannot hide a legitimate rate sheet.
                    return


def sheet_link(html, today):
    text = html.decode("utf-8", errors="replace")
    if re.search(r"<title[^>]*>\s*(?:just a moment|access denied|verify you are human|attention required)", text, re.I):
        raise ReadLimit("index_access_restricted")
    parser = Links()
    parser.feed(text)
    periods = {}
    for url in parser.urls:
        if not allowed(url) or not TARIFF_PATH.fullmatch(urlsplit(url).path):
            continue
        name = urlsplit(url).path.rsplit("/", 1)[-1].replace("%20", "-")
        matches = re.findall(r"(?<![A-Za-z])([A-Za-z]{3,9})[-_ ]+(20\d\d)(?!\d)", name)
        for month, year in matches:
            if month.lower() in MONTHS:
                period = date(int(year), MONTHS[month.lower()], 1)
                periods.setdefault(period, set()).add(url)
    if not periods:
        raise ReadLimit("dated_rate_link_missing")
    # A next-month posting may coexist with the currently effective sheet.
    past = [p for p in periods if p <= today]
    period = max(past) if past else min(periods)
    if len(periods[period]) != 1:
        raise ReadLimit("competing_links_for_same_month")
    return next(iter(periods[period])), period


def tariff_terms(pdf_text, mode):
    """Parse the left-hand residential block using two different Poppler layouts."""
    if "MCMINNVILLE ELECTRIC SYSTEM" not in pdf_text or "Rate Schedule" not in pdf_text:
        raise ReadLimit("unexpected_document")
    effective = re.findall(r"TVA Fuel Cost Adjustment \(FCA\) Effective (\d{1,2}/\d{1,2}/\d{4})", pdf_text)
    if len(effective) != 1:
        raise ReadLimit("effective_date_unresolved")
    try:
        day = datetime.strptime(effective[0], "%m/%d/%Y").date()
    except ValueError as exc:
        raise ReadLimit("invalid_effective_date") from exc
    if mode == "layout":
        start = re.findall(r"^\s*22\s+Residential\s*-\s*RS\b[^\n]*\n([^\n]*)\n([^\n]*)", pdf_text, re.M)
        if len(start) != 1:
            raise ReadLimit("residential_class_unresolved")
        charge = re.match(r"\s*Access Charge\s+\$\s*(\d{1,3}\.\d{2})(?=\s|$)", start[0][0])
        rate = re.match(r"\s*All kWh\s+\$\s*(\d\.\d{4,6})(?=\s|$)", start[0][1])
    else:
        rows = [r.strip() for r in pdf_text.splitlines()]
        indexes = [i for i,r in enumerate(rows) if re.match(r"22 Residential - RS\b", r)]
        if len(indexes) != 1 or indexes[0] + 2 >= len(rows):
            raise ReadLimit("raw_class_unresolved")
        i = indexes[0]
        charge = re.match(r"Access Charge (\d{1,3}\.\d{2}) \$", rows[i+1])
        rate = re.fullmatch(r"All kWh (\d\.\d{4,6}) \$", rows[i+2])
    if not charge or not rate:
        raise ReadLimit("residential_table_layout_changed")
    fixed, kwh = Decimal(charge.group(1)), Decimal(rate.group(1))
    return {"effective":day.isoformat(), "fixed_usd":str(fixed), "energy_usd_kwh":str(kwh),
            "example_1000_kwh_before_other_charges_usd":str((fixed + 1000*kwh).quantize(DOLLAR))}


def pdf_terms(body, mode):
    if not body.startswith(b"%PDF"):
        raise ReadLimit("unexpected_document")
    try:
        parsed = subprocess.run(["pdftotext", "-f", "1", "-l", "1", "-"+mode, "-", "-"],
                                input=body, capture_output=True, check=True, timeout=10)
    except (OSError, subprocess.SubprocessError) as exc:
        raise ReadLimit("pdf_extraction_unavailable") from exc
    return tariff_terms(parsed.stdout.decode("utf-8", errors="replace"), mode)


def sha(body):
    return hashlib.sha256(body).hexdigest()


def access_policy(body):
    text = body.decode("utf-8-sig", errors="replace")
    if not re.search(r"(?im)^\s*user-agent\s*:", text):
        raise ReadLimit("access_policy_unrecognized")
    if re.search(r"(?i)<(?:!doctype|html|title|body)\b", text):
        raise ReadLimit("access_policy_unrecognized")
    policy = RobotFileParser()
    policy.parse(text.splitlines())
    return policy


def request_delay(policy):
    delay = policy.crawl_delay(AGENT) or 0
    rate = policy.request_rate(AGENT)
    if rate:
        if rate.requests <= 0:
            raise ReadLimit("access_rate_too_low")
        delay = max(delay, rate.seconds / rate.requests)
    if delay > 12:
        raise ReadLimit("access_rate_too_low")
    return delay


def read_listing(reader, today, receipt, delay, sleep):
    """Repeat a missing link or transient server response once. Never guess a PDF."""
    attempts = receipt["listing_attempts"] = []
    for attempt in (1, 2):
        observation = {"attempt": attempt}
        attempts.append(observation)
        try:
            html = reader(CONFIG["index"])
            observation["sha256"] = receipt["index_sha256"] = sha(html)
            observation["bytes"] = len(html)
            listing = sheet_link(html, today)
            observation["result"] = "dated_link_found"
            return listing
        except ReadLimit as exc:
            reason = observation["result"] = str(exc)
            if attempt == 2 or reason not in {
                "dated_rate_link_missing", "source_unavailable", "http_502", "http_503", "http_504"
            }:
                raise
            sleep(max(8, delay))


def observe(mode, now, reader=fetch, sleep=time.sleep):
    today = now.astimezone(ZoneInfo("America/Chicago")).date()
    receipt = {"checked_at":now.isoformat(), "index":CONFIG["index"], "mode":mode,
               "event":os.getenv("GITHUB_EVENT_NAME", "local"), "run_id":os.getenv("GITHUB_RUN_ID"),
               "attempt":os.getenv("GITHUB_RUN_ATTEMPT")}
    try:
        try:
            policy_body = reader(CONFIG["robots"])
            receipt["robots_sha256"] = sha(policy_body)
            policy = access_policy(policy_body)
        except ReadLimit as exc:
            if str(exc) != "http_404":
                raise
            policy = access_policy(b"User-agent: *\nAllow: /")
        if not policy.can_fetch(AGENT, CONFIG["index"]):
            raise ReadLimit("index_access_restricted")
        delay = request_delay(policy)
        if delay:
            sleep(delay)
        url, period = read_listing(reader, today, receipt, delay, sleep)
        receipt.update(sheet=url, listed_month=period.isoformat()[:7],
                       listing_current_month=(period.year,period.month)==(today.year,today.month))
        if not policy.can_fetch(AGENT, url):
            raise ReadLimit("document_access_restricted")
        if delay:
            sleep(delay)
        pdf = reader(url)
        receipt["document_sha256"] = sha(pdf)
        terms = pdf_terms(pdf, mode)
        if terms["effective"][:7] != receipt["listed_month"]:
            raise ReadLimit("listing_and_printed_date_disagree")
        receipt.update(terms=terms, status="read")
    except ReadLimit as exc:
        receipt.update(status="limited", reason=str(exc))
    return receipt


def compare(collector, verifier, previous, now):
    prior_sheet = previous.get("last_observed_sheet")
    prior_terms = previous.get("last_verified_terms")
    result = {"schema_version":1, "collector":collector, "verifier":verifier,
              "last_observed_sheet":prior_sheet,"last_verified_terms":prior_terms,
              "last_verified_at":previous.get("last_verified_at"),
              "next_step":"Rediscover the posted rate sheet and retry within its published access rules."}
    next_run = now.replace(hour=CONFIG["scheduled_hour_utc"],minute=CONFIG["scheduled_minute_utc"],second=0,microsecond=0)
    if next_run <= now:
        next_run += timedelta(days=1)
    result["next_scheduled_at"] = next_run.isoformat()
    if collector.get("sheet") and collector.get("sheet") == verifier.get("sheet"):
        result.update(last_observed_sheet=verifier["sheet"],
                      listing_change="first_observation" if not prior_sheet else
                      ("unchanged" if prior_sheet==verifier["sheet"] else "new_link"))
    result["status"] = "needs_review"
    same_listing = collector.get("sheet") == verifier.get("sheet")
    if (same_listing and collector.get("status") == verifier.get("status") == "limited"
            and collector.get("reason") == verifier.get("reason")):
        result["status"] = "limited"
        if collector.get("reason") == "document_access_restricted":
            result["next_step"] = "Check the index again. An editor can review the published PDF and cite its class, effective date and rates."
    elif collector.get("status") == verifier.get("status") == "read" and all(
        collector.get(field) == verifier.get(field) for field in ("sheet","document_sha256","terms")
    ):
        terms = verifier["terms"]
        different_prices = prior_terms and any(terms[k] != prior_terms[k] for k in ("fixed_usd","energy_usd_kwh"))
        result.update(status="verified",last_verified_terms=terms,last_verified_at=verifier["checked_at"],
                      rate_change="first_verified" if not prior_terms else
                      ("rates_changed" if different_prices else "rates_unchanged"))
    if result["status"] == "verified":
        result["next_step"] = "Compare the next published edition and refer changes to an editor."
    elif result["status"] == "needs_review":
        result["next_step"] = "Resolve the disagreement between readers before updating any figures."
    if same_listing and verifier.get("listing_current_month") is False:
        result["freshness"] = "current_month_sheet_unavailable"
        result["next_step"] = "Find a rate sheet whose printed effective date applies this month. Recheck the index at the next scheduled pass."
    return result


def coverage_label(report):
    """Only these constants may cross into the GitHub job output."""
    if report.get("freshness"):
        return "stale"
    if report["status"] == "verified":
        return "verified"
    if report["status"] == "needs_review":
        return "disagreement"
    reason = report["verifier"].get("reason")
    if reason == "document_access_restricted":
        return "listing_only"
    if reason == "dated_rate_link_missing":
        return "missing_listing"
    return "unavailable"


def print_summary(report, out):
    check = report["verifier"]
    print("## McMinnville electricity tariff check\n",file=out)
    print(f"Result: **{report['status']}**. {check['checked_at']} · {check['event']} · attempt {check['attempt'] or 'local'}.\n",file=out)
    print(f"[MES rates index]({CONFIG['index']}) · [Automated access policy]({CONFIG['robots']})\n",file=out)
    if check.get("sheet"):
        print(f"[Listed {check['listed_month']} sheet]({check['sheet']}) · Link change: {report.get('listing_change','unresolved')}. Current-month listing: {check['listing_current_month']}.\n",file=out)
    if report["status"] == "verified":
        terms = check["terms"]
        print(f"Printed FCA effective {terms['effective']}. Page 1 class 22: ${terms['fixed_usd']} monthly + ${terms['energy_usd_kwh']}/kWh. At 1,000 kWh: ${terms['example_1000_kwh_before_other_charges_usd']} before other charges. {report['rate_change']}.\n", file=out)
    else:
        print("Both passes must retrieve the same permitted edition and agree on the printed terms before recording a rate verification.\n",file=out)
        for key in ("collector","verifier"):
            print(f"- {key}: {report[key].get('reason',report[key].get('status'))}", file=out)
    print(f"\n{report['next_step']} Next scheduled check: {report['next_scheduled_at']}.",file=out)


def main():
    ap = argparse.ArgumentParser(description=__doc__)
    ap.add_argument("action",choices=("collect","verify"))
    ap.add_argument("--out",type=Path,required=True)
    ap.add_argument("--collector",type=Path)
    ap.add_argument("--previous",type=Path)
    args = ap.parse_args()
    now = datetime.now(timezone.utc)
    if args.action == "collect":
        data = observe("layout",now)
    else:
        if not args.collector:
            ap.error("--collector is required for verification")
        previous = json.loads(args.previous.read_text()) if args.previous and args.previous.is_file() else {}
        data = compare(json.loads(args.collector.read_text()),observe("raw",now),previous,now)
        print_summary(data,sys.stdout)
        if os.getenv("GITHUB_OUTPUT"):
            with open(os.environ["GITHUB_OUTPUT"], "a") as out:
                print("coverage=" + coverage_label(data), file=out)
        if os.getenv("GITHUB_STEP_SUMMARY"):
            with open(os.environ["GITHUB_STEP_SUMMARY"],"a") as f:
                print_summary(data,f)
    args.out.write_text(json.dumps(data,indent=2)+"\n")
    if args.action == "verify" and (data.get("freshness") or data["status"]=="needs_review" or
        (data["status"]=="limited" and data["verifier"].get("reason")!="document_access_restricted")):
        return 1
    return 0


if __name__ == "__main__":
    sys.exit(main())
