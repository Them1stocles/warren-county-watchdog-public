"""Review resident participation paths using only the published research and office registers.

Output is a review artifact for editors. This worker never writes to the site or
the tip service. Its only outbound requests are bounded reads of office directories.
"""
import argparse
from datetime import date, datetime, timezone
from html.parser import HTMLParser
import hashlib
import json
import os
from pathlib import Path
import re
import time
from urllib.error import HTTPError, URLError
from urllib.parse import parse_qs, unquote, urljoin, urlsplit
from urllib.request import HTTPRedirectHandler, Request, build_opener

PUBLIC = "https://wcwatchdog.com"
MAX_PROBES = 18
DIRECTORIES = {
    "www.mcminnvilletn.gov", "mcminnvilletn.gov", "www.warrencountytn.gov", "warrencountytn.gov",
    "www.warrenschools.com", "www.warrentn.com", "wcudonline.com", "www.wcudonline.com",
    "www.mesystem.net", "www.caneyforkec.com", "caneyforkec.com", "wwvudtn.com",
    "www.wwvudtn.com", "wwvud.nexbillpayonline.com", "www.tn.gov", "tnecd.com",
    "warrencountytn.granicus.com", "comptroller.tn.gov", "www.comptroller.tn.gov",
    "www.mtas.tennessee.edu", "www.ctas.tennessee.edu", "www.tntech.edu", "warrencountyecd.com",
    "tcatmcminnville.edu", "www.mainstreetmcminnville.org", "tennessee.edu",
    "about.ascension.org", "tntrafficsafety.org", "www.tbr.edu", "tdepublicschools.ondemand.sas.com",
    "cms2.revize.com",
}
CONTACT_TTL_DAYS = 90
VOID = set("area base br col embed hr img input link meta param source track wbr".split())


class Cards(HTMLParser):
    """Read explicit accessibility-independent release markers on the resident pages."""

    def __init__(self):
        super().__init__()
        self.stack = []
        self.cards = {}
        self.duplicates = set()
        self.tasks = []

    def handle_starttag(self, tag, attrs):
        attrs = dict(attrs)
        key = attrs.get("data-help-key")
        if key:
            if key in self.cards:
                self.duplicates.add(key)
            self.cards[key] = {"links": [], "returns": [], "message": [], "collect": []}
        elif self.stack:
            key = self.stack[-1][1]
        message = "data-help-message" in attrs or bool(self.stack and self.stack[-1][2])
        collect = "data-help-collect" in attrs or bool(self.stack and self.stack[-1][3])
        if key and tag == "a":
            if "data-help-contact" in attrs or attrs.get("href", "").startswith("mailto:"):
                self.cards[key]["links"].append(attrs.get("href", ""))
            if "data-help-return" in attrs:
                self.cards[key]["returns"].append(attrs.get("href", ""))
        self.tasks.extend(attrs.get("data-task-ids", "").split())
        if tag not in VOID:
            self.stack.append((tag, key, message, collect))

    def handle_endtag(self, tag):
        for index in range(len(self.stack)-1, -1, -1):
            if self.stack[index][0] == tag:
                del self.stack[index:]
                break

    def handle_data(self, data):
        if self.stack:
            tag, key, message, collect = self.stack[-1]
            if key and message:
                self.cards[key]["message"].append(data)
            if key and collect:
                self.cards[key]["collect"].append(data)


def load(root, name):
    return json.loads((root / "research" / (name + ".json")).read_text())


def grant_proposal(row):
    title = row["title"]
    proof = row["proof"]
    office_hint = None
    recipient = row["recipient"].lower()
    if "city of mcminnville" in recipient:
        office_hint = "city-records"
    elif "warren county schools" in recipient:
        office_hint = "schools"
    elif recipient == "warren county utility district":
        office_hint = "county-utility"
    elif recipient == "joint idb":
        office_hint = "idb"
    elif recipient == "warren county":
        office_hint = "county-finance"
    if (row.get("review") or {}).get("decision") == "verified":
        request = "If you find an official correction, please share its public link, date and page."
    elif "cancelled" in proof:
        request = "Could you share the final expense statement, any refund or reimbursement, and the grantor’s written disposition?"
    elif row["kind"] in {"Resident proposal", "Application or lead"} or (row["kind"] == "Grant" and "award" not in proof):
        request = "Could you share the application and the grantor’s written decision or award ID, if issued?"
    elif row["kind"] == "Loan package":
        request = "Could you share the executed loan terms and dated statements of draws, repayments and principal forgiveness?"
    elif row["kind"] in {"Capital appropriation","Allocation","Annual spending","Local appropriations","Formula funding","Budget estimate","Settlement payment"}:
        request = "Could you share the existing schedule authorizing the funding and the project ledger identifying actual receipts and payments for this period?"
    elif "delivery" in proof:
        request = "Could you share the final reimbursement, reconciled expenditure statement, and grantor’s closeout for the delivered work?"
    else:
        request = ("Could you share the signed scope and location or service area, the dated draw and deposit "
                   "record, paid invoices, and any inspection or acceptance record for this award?")
    return {"closed": (row.get("review") or {}).get("decision") == "verified",
            "office": row["office"], "office_hint":office_hint, "message": f"Regarding {title} ({row['recipient']}, {row['period']}): {request}",
            "collect": "The award or agreement number, record date and page, and a public link or redacted copy.",
            "basis": next((s["url"] for s in row["sources"] if s.get("url")), ""),
            "task_ids": [row.get("task_id", "grant-" + row["id"])]}


def inventory(root):
    tasks = {t["id"]:t for t in load(root,"tasks")["tasks"]}
    cards = {}
    pages = {}
    expected = {}

    def page(route):
        if not re.fullmatch(r"/(?:[a-z0-9-]+/)+", route) or len(route) > 220:
            raise ValueError("Invalid published topic route")
        if route not in pages:
            parsed = Cards()
            file = root / route.lstrip("/") / "index.html"
            if file.is_file():
                if file.is_symlink() or file.stat().st_size > 4 * 1024 * 1024:
                    raise ValueError("Resident page exceeds review bounds")
                parsed.feed(file.read_text())
            pages[route] = parsed
        return pages[route]

    def add(key, route, proposal, anchor=""):
        if not re.fullmatch(r"[a-z0-9][a-z0-9_-]{0,99}", key):
            raise ValueError("Invalid help topic key")
        if key in expected:
            raise ValueError("Duplicate resident help topic: " + key)
        parsed = page(route)
        expected[key] = dict(proposal, route=route, anchor=anchor, duplicate=key in parsed.duplicates)
        if key in parsed.cards:
            cards[key] = parsed.cards[key]

    for row in load(root,"cases")["cases"]:
        contacts = row.get("contact", [])
        if not isinstance(contacts, list):
            contacts = [contacts]
        person = next(iter(contacts), {})
        assigned = [tasks[t] for t in row["task_ids"] if t in tasks]
        standard = next((t["evidence_standard"] for t in assigned), row["resolution"])
        message = person.get("script") or f"Which existing records can you share for {row['title']}? We are looking for the following: {standard}"
        add(row["id"], f"/issues/{row['id']}/",
            {"office": person.get("role") or next((t["custodian"] for t in assigned), ""),
             "message": message, "collect": standard, "office_url": person.get("url"),
             "basis": next((e["url"] for e in row["evidence"] if e.get("url")), ""), "task_ids": row["task_ids"]})
        if row.get("city_funding"):
            city = tasks["city-community-payments"]
            add(city["id"], f"/issues/{row['id']}/", {"office":city["custodian"],
                "message":city["question"], "collect":city["evidence_standard"],
                "basis":row["city_funding"]["evidence"][0]["url"], "task_ids":[city["id"]]}, "city-funding")
            for group, prefix, default_tasks in [(row, "funding-line-", ["trace-baseline-7","county-charity-filings"]),
                    (row["city_funding"], "city-funding-line-", [city["id"]])]:
                for line in group["appropriation_lines"]:
                    anchor = prefix + str(line["section"])
                    ids = [line["followup"]] if "followup" in line else default_tasks
                    add(line.get("followup", anchor), f"/issues/{row['id']}/", {
                        "office":tasks[ids[0]]["custodian"], "message":"", "collect":"",
                        "basis":group["evidence"][0]["url"], "task_ids":ids}, anchor)
    for row in load(root,"grants")["records"]:
        proposal = grant_proposal(row)
        add(proposal["task_ids"][0], "/grants/", proposal, row["id"])
    for row in load(root,"lead-assignments")["assignments"]:
        if not row["lead_id"].startswith("party-"):
            key = "lead-" + row["lead_id"]
            add(key, "/research/assignments/", {"office":row["office"],"message":row["question"],
                "collect":row["evidence_standard"], "task_ids":[row["task_id"]],
                "basis":next((r["url"] for r in row["receipts"] if r.get("url")), "")}, key)
    for path in (root / "site-files.txt").read_text().splitlines():
        if not path.endswith("index.html"):
            continue
        route = "/" + path.removesuffix("index.html")
        base = route.strip("/").split("/")[0]
        if base not in {"appointments", "contractors", "electricity", "water", "county-commission", "purchasing"}:
            continue
        parsed = page(route)
        assigned = [tasks[t] for t in parsed.tasks if t in tasks]
        proposal = {"office":"", "message":"", "collect":"An existing public record with a date, document title and page.",
                    "basis":"", "task_ids":list(dict.fromkeys(parsed.tasks))}
        if assigned:
            task = assigned[0]
            proposal.update(office=task["custodian"], message=task["question"], collect=task["evidence_standard"],
                            basis=next((s["url"] for s in task.get("sources",[]) if s.get("url")), ""))
        add(route.strip("/").replace("/", "-"), route, proposal)
    return expected, cards


class NoRedirect(HTTPRedirectHandler):
    def redirect_request(self, *args):
        return None


class ContactParagraphs(HTMLParser):
    """Collect the visible text from paragraphs in a bounded official notice."""

    def __init__(self):
        super().__init__()
        self.parts = None
        self.paragraphs = []

    def handle_starttag(self, tag, attrs):
        if tag == "p":
            self.parts = []

    def handle_endtag(self, tag):
        if tag == "p" and self.parts is not None:
            self.paragraphs.append(" ".join(self.parts))
            self.parts = None

    def handle_data(self, text):
        if self.parts is not None:
            self.parts.append(text)


def matches_contact(html, office):
    content = ContactParagraphs()
    content.feed(html)
    numbers = office["phone"].split("-")
    phone = re.compile(r"(?<!\d)\(?" + r"\)?[\s.\-]*".join(map(re.escape, numbers)) + r"(?!\d)")
    email = re.compile(r"(?<![\w.+-])" + re.escape(office["email"]) + r"(?![\w-]|\.\w)", re.I)
    return any(email.search(row) and phone.search(row) for row in content.paragraphs)


def probe(url, contact=None):
    """Only exact URLs from the editorial directory are ever passed here."""
    url = url.split("#", 1)[0]
    parsed = urlsplit(url)
    if (parsed.scheme != "https" or parsed.hostname not in DIRECTORIES or
            parsed.netloc != parsed.hostname):
        return "outside probe allowlist"
    opener = build_opener(NoRedirect())
    redirected = False
    retried = False
    while True:
        headers = {"User-Agent": "WarrenCountyWatchdog/1.0 (official contact route check)"}
        if urlsplit(url).path.lower().endswith(".pdf"):
            headers["Range"] = "bytes=0-1023"
        request = Request(url, headers=headers)
        try:
            with opener.open(request, timeout=10 if contact else 5) as response:
                if contact:
                    body = response.read(128 * 1024).decode("utf-8", errors="replace")
                    if matches_contact(body, contact):
                        return f"HTTP {response.status} · published email and phone matched"
                    return "contact details not confirmed in source"
                response.read(1024)
                return f"HTTP {response.status}"
        except HTTPError as exc:
            target = urljoin(url, exc.headers.get("Location", ""))
            dest = urlsplit(target)
            if (not redirected and exc.code in {301,302,303,307,308} and target != url
                    and dest.scheme == "https" and dest.netloc == parsed.netloc):
                redirected = True
                url = target
                continue
            return f"HTTP {exc.code}"
        except (OSError, URLError):
            if contact and not retried:
                retried = True
                time.sleep(2)
                continue
            return "connection unavailable"


def check_directories(offices, day, fetch=None, focus=()):
    urls = sorted({o[k] for o in offices.values() for k in ("url","form_url","email_source") if o.get(k)})
    receipts = dict.fromkeys(urls, "not probed this run")
    if set(focus) - offices.keys():
        raise ValueError("Unrecognized office ID in contact recheck")
    if urls and fetch:
        documents = sorted({u.split("#", 1)[0] for u in urls})
        first = ((day.toordinal() // 7) * MAX_PROBES) % len(documents)
        selection = (documents[first:] + documents[:first])[:MAX_PROBES]
        if focus:
            selection = sorted({offices[key][field].split("#", 1)[0] for key in focus
                                for field in ("url", "form_url", "email_source") if offices[key].get(field)})
            if len(selection) > MAX_PROBES:
                raise ValueError("Requested offices exceed one bounded contact recheck")
        checked = {}
        for i, url in enumerate(selection):
            if i:
                time.sleep(.65)
            checked[url] = fetch(url)
        for url in urls:
            receipts[url] = checked.get(url.split("#", 1)[0], receipts[url])
    return receipts


def addresses(office):
    return {str(office[k]).lower().strip() for k in ("email",) if office.get(k)}


def linked_offices(links, offices):
    matches = set()
    unknown = []
    for url in links:
        parsed = urlsplit(url)
        hits = {key for key, row in offices.items()
                if (parsed.scheme == "mailto" and unquote(parsed.path).lower() in addresses(row))
                or url in [row.get(k) for k in ("url","form_url","email_source")]}
        if parsed.scheme == "mailto" and (set(parse_qs(parsed.query)) - {"subject","body"}
                or any(c in unquote(parsed.path) for c in "\r\n")
                or any(c in subject for subject in parse_qs(parsed.query).get("subject", []) for c in "\r\n")):
            hits = set()
        matches.update(hits)
        if not hits:
            unknown.append(url)
    return matches, unknown


def valid_return(href, proposal):
    url = urlsplit(urljoin(PUBLIC + proposal["route"], href))
    if (url.scheme, url.netloc, url.path) != ("https", "wcwatchdog.com", "/participate/"):
        return False
    params = parse_qs(url.query)
    if set(params) != {"from"} or len(params["from"]) != 1:
        return False
    origin = urlsplit(params["from"][0])
    return (not origin.scheme and not origin.netloc and not origin.query and origin.path == proposal["route"]
            and origin.fragment == proposal["anchor"])


def review(root, now, fetch=None, focus=()):
    expected, cards = inventory(root)
    directory = load(root, "help-contacts")
    offices = directory["offices"]
    probes = check_directories(offices, now.date(), fetch, focus)
    attempts = {a["task_id"]:a for a in load(root, "log")["attempts"]}
    request_records = load(root, "request-status")["cases"]
    latest_request = {r["task"]:r for events in request_records.values() for r in events}
    results = []
    for key, topic in expected.items():
        card = cards.get(key, {})
        reasons = []
        links = card.get("links", [])
        if not card:
            reasons.append("Add the resident help card.")
        if topic["duplicate"]:
            reasons.append("Use one card for this topic on its page.")
        if not links:
            reasons.append("Identify the office and an official contact route.")
        linked, unknown = linked_offices(links, offices)
        if unknown:
            reasons.append("Verify the displayed contact against the office directory.")
        for office_id in sorted(linked):
            office = offices[office_id]
            try:
                checked = date.fromisoformat(office.get("checked_on") or directory["checked_on"])
                if not 0 <= (now.date() - checked).days <= CONTACT_TTL_DAYS:
                    reasons.append("Reverify the dated contact for " + office["name"] + ".")
            except (KeyError, TypeError, ValueError):
                reasons.append("Record when the office contact was verified.")
        if not " ".join(card.get("collect", [])).strip():
            reasons.append("Tell the resident which document, date and source to return.")
        if not " ".join(card.get("message", [])).strip():
            reasons.append("Write a message residents can send asking for an existing record.")
        if not any(valid_return(href, topic) for href in card.get("returns", [])):
            reasons.append("Add a private return path with this topic attached.")
        candidates = []
        overdue = []
        for task in topic["task_ids"]:
            attempt = attempts.get(task, {})
            due = attempt.get("next_due")
            if due and attempt.get("status") != "editor_closed":
                if (now - datetime.fromisoformat(due.replace("Z","+00:00"))).total_seconds() > 24*60*60:
                    overdue.append(task)
            if any(s.get("status") == "candidate" and not s.get("previously_flagged") for s in attempt.get("sources", [])):
                candidates.append({"task_id":task, "receipt_id":attempt["id"], "checked_at":attempt["checked_at"]})
        proposal = {k: topic[k] for k in ("office","message","collect","basis")}
        if not proposal["office"] and linked:
            proposal["office"] = offices[sorted(linked)[0]]["name"]
        if not proposal["message"]:
            proposal["message"] = " ".join(card.get("message", [])).strip()
        hints = set(linked)
        if not hints and topic.get("office_hint") in offices:
            hints.add(topic["office_hint"])
        if not hints and topic.get("office_url"):
            hints, _ = linked_offices([topic["office_url"]], offices)
        proposal["contacts"] = [{"office_id":k,"official_page":offices[k]["url"]} for k in sorted(hints)]
        if not hints:
            reasons.append("Verify a direct route to the records holder using the cited source.")
        for k in sorted(hints):
            official = offices[k]
            for field in ("url", "form_url", "email_source"):
                if field not in official or official[field] not in probes:
                    continue
                status = probes[official[field]]
                if status != "not probed this run" and not status.startswith("HTTP 2"):
                    reasons.append("Reopen the official contact source for " + official["name"] + " (" + status + ").")
        if card.get("collect") and (not proposal["collect"] or (not topic["task_ids"] and not topic["basis"])):
            proposal["collect"] = " ".join(card["collect"]).strip()
        topic_tasks = topic["task_ids"]
        recorded_requests = [latest_request[t] for t in topic_tasks if t in latest_request]
        if topic.get("closed") or (topic_tasks and all(attempts.get(t, {}).get("status") == "editor_closed" for t in topic_tasks)):
            action = "Submit a dated correction or new exhibit if you have one."
        elif recorded_requests:
            action = "Check the recorded request milestones first. Contribute a public record already in hand or help locate the remaining exhibit."
        elif key == "county-commission":
            action = "Ask for a public discussion and a comparable map, cost estimate and representation analysis."
        elif candidates:
            action = "Help match the possible record to the right date and award, resolution or purchase ID."
        else:
            action = "Ask the identified office for the missing public record or contribute an existing copy."
        proposal["resident_action"] = action
        proposal["return_through"] = "/participate/"
        proposal["topic_reference"] = topic["route"] + ("#" + topic["anchor"] if topic["anchor"] else "")
        result = {"key":key, "page":topic["route"], "review_notes":list(dict.fromkeys(reasons)), "recent_candidate_receipts":candidates,
                  "office_ids":sorted(linked), "overdue_evidence_checks":overdue, "request_milestones":recorded_requests,
                  "proposal_for_editor":proposal}
        result["revision"] = hashlib.sha256(json.dumps([topic, card, candidates, recorded_requests], sort_keys=True).encode()).hexdigest()
        results.append(result)
    return {"schema_version":1, "checked_at":now.isoformat(), "trigger":os.getenv("GITHUB_EVENT_NAME", "local"),
            "topics":len(results), "topics_with_cards":len(cards), "needs_card_review":sum(bool(r["review_notes"]) for r in results),
            "directory_checks":probes, "reviews":results}


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--site", type=Path, default=Path(__file__).resolve().parents[1])
    parser.add_argument("--output", type=Path, required=True)
    parser.add_argument("--check-links", action="store_true")
    parser.add_argument("--offices", default="", help="Limit an on-demand link check to comma-separated directory IDs")
    args = parser.parse_args()
    focus = [s.strip() for s in args.offices.split(",") if s.strip()]
    expected = {office["url"]: office for office in load(args.site, "help-contacts")["offices"].values()
                if office.get("verify_contact_text")}
    def fetch(url):
        return probe(url, expected.get(url))
    report = review(args.site, datetime.now(timezone.utc), fetch if args.check_links else None, focus)
    args.output.write_text(json.dumps(report, indent=2, ensure_ascii=False) + "\n")
    summary = (f"Reviewed **{report['topics']}** participation pathways. Found **{report['topics_with_cards']}** topic cards. "
               f"**{report['needs_card_review']}** pathways have editorial action items. "
               f"**{sum(bool(r['recent_candidate_receipts']) for r in report['reviews'])}** topics have a possible new record in their latest receipt.\n\n"
               "The artifact lists the proposed request, record to collect, contact checks and topic-specific private return checks. "
               "A directory response confirms reachability only. Office ownership and material findings require editorial verification.")
    print(summary)
    for url, status in report["directory_checks"].items():
        if focus and status != "not probed this run":
            print(f"{status}  {url}")
    if os.getenv("GITHUB_STEP_SUMMARY"):
        with open(os.environ["GITHUB_STEP_SUMMARY"], "a") as out:
            print(summary, file=out)


if __name__ == "__main__":
    main()
