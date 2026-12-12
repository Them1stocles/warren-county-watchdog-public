"""Run editor-defined public records checks. Run from any directory with Python 3.11+ and pdftotext.

To add a task, use a new stable id in tasks.json. Define its owner, evidence
standard, custodian, cadence_days (1–90), and registered source ids/URLs. Put
ALL required literal text fragments in terms. For index pages, link_terms ranks
public documents to inspect. Replacement rules start a new check and preserve
prior attempts. Optional editor_decision = {id, action: "close"|"reopen",
expected_sequence, reviewed_at (UTC ISO 8601), reason, evidence: {url, locator,
sha256}}. The evidence triple must already be in this task's editorial evidence;
the worker itself cannot author or infer a disposition. Keep each decision ID
unique. Use a new id to correct a decision. A closed task requires an explicit
reopen on the current sequence. Requests are never sent by this worker.
"""
import argparse
import hashlib
import io
import importlib.util
import json
import os
import re
import socket
import subprocess
import time
import unicodedata
import zipfile
from datetime import datetime, timedelta, timezone
from functools import lru_cache
from html.parser import HTMLParser
from pathlib import Path
from tempfile import NamedTemporaryFile
from urllib.error import HTTPError, URLError
from urllib.parse import quote, unquote, urljoin, urlsplit, urlunsplit
from urllib.request import HTTPRedirectHandler, Request, build_opener
from xml.etree import ElementTree

ROOT = Path(__file__).resolve().parent
EXTRACTOR_VERSION = "2026-12-07.2"
USER_AGENT = "WarrenCountyWatchdog/1.0 (bounded civic public records checks)"
MAX_BYTES = 24 * 1024 * 1024
MAX_PAGES = 120
MAX_FETCHES = 36
MAX_LINKS = 3
MAX_HTML = 2 * 1024 * 1024
MAX_TEXT = 8 * 1024 * 1024
HOST_PATH = {
    "www.mcminnvilletn.gov": "/",
    "www.warrencountytn.gov": "/",
    "d3n9y02raazwpg.cloudfront.net": "/warrencountytn/",
    "www.warrenschools.com": "/",
    "mcminnvilletn.gov": "/",
    "cms2.revize.com": "/revize/mcminnville/",
    "cms3.revize.com": "/revize/warrencounty/",
    "comptroller.tn.gov": "/",
    "www.comptroller.tn.gov": "/",
    "www.tn.gov": "/",
    "tnecd.com": "/news/",
    "engage.zencity.io": "/mcminnville-tn/en-US/projects/",
    "comptroller.aem.extglb.tn.gov": "/environment/news/",
    "tntrafficsafety.org": "/sites/default/files/",
    "assets.speakcdn.com": "/assets/3042/",
    "news.uthsc.edu": "/",
    "eplan.tn.gov": "/documentlibrary/",
    "capitol.tn.gov": "/Archives/",
    "www.faa.gov": "/",
    "www.locable.com": "/connections/26604-main-street-mcminnville/posts/",
    "about.ascension.org": "/news/",
    "www.mainstreetmcminnville.org": "/downtown-improvement-grant/",
    "uchra.org": "/wp-content/uploads/",
    "tcatmcminnville.edu": "/news",


}
COUNTY_NONPROFIT_FOLDER = "https://drive.google.com/drive/folders/1OJOWXRdosoRWKzR4XBh92w_ceQoY_icn"
KEY = re.compile(r"^[a-z0-9][a-z0-9_-]{0,89}$")


def stamp(now):
    return now.astimezone(timezone.utc).isoformat(timespec="seconds").replace("+00:00", "Z")


def digest(data):
    return hashlib.sha256(data).hexdigest()


def normalized(text):
    return " ".join(unicodedata.normalize("NFKC", text).casefold().split())


def official(url):
    """Allow only explicit public official hosts/tenants, including on every redirect."""
    if len(url) > 2000 or any(ord(c) < 33 for c in url):
        return False
    try:
        parts = urlsplit(url)
        prefix = HOST_PATH.get(parts.hostname)
        port = parts.port
    except ValueError:
        return False
    path = unquote(parts.path)
    if parts.hostname == "meeting.boeconnect.net":
        return bool(re.fullmatch(r"https://meeting\.boeconnect\.net/Public/(?:Organization/3213|(?:Agenda|Minutes)/3213\?meeting=[0-9]{1,9})", url))
    if url.split("#", 1)[0] in {
        COUNTY_NONPROFIT_FOLDER,
        "https://wwvud.nexbillpayonline.com/notices-alerts/",
        "https://wwvudtn.com/news/",
        "https://wcudonline.com/board-of-commissioners/",
        "https://www.mesystem.net/news-releases/mcminnville-electric-system-partners-with-tva-to-award-10000-grant-to-west-elementary-school-through-school-uplift-program/",
        "https://www.mesystem.net/about-us/board/",
        "https://sostngovbuckets.s3.amazonaws.com/tsla/preservation/countymicro/warr.pdf",
        "https://warrencountytn.granicus.com/boards/w/40969574011c34c0/boards/28837",
        "https://webinq.lgccloud.com/webin/sites/42901/dashboard",
        "https://api.agendas.revize.com/api/meetings/files/4870512e-eb9f-4ef7-9a26-42722748d04e",
        "https://warrencountytn.granicus.com/ViewPublisher.php?view_id=1",
        "https://www.mtas.tennessee.edu/system/files/codes/combined/McMinnville-code.pdf",
    }:
        return True
    return bool(parts.scheme == "https" and prefix and port in (None, 443)
                and not parts.username and not parts.password
                and path.startswith(prefix) and "\\" not in path
                and ".." not in path.split("/") and not re.search(r"%[0-9a-fA-F]{2}", path))


class CheckFailure(Exception):
    """Fixed public category and safe message, never echo untrusted payloads."""
    def __init__(self, status, detail):
        self.status = status
        self.detail = detail
        super().__init__(detail)


class ImageOnlyPDF(CheckFailure):
    """Text extraction succeeded but supplied no readable characters."""


class OfficialRedirect(HTTPRedirectHandler):
    max_redirections = 4

    def redirect_request(self, req, fp, code, msg, headers, newurl):
        # County CDN Location headers can contain literal spaces in public PDF names.
        newurl = newurl.replace(" ", "%20")
        if not official(newurl):
            raise CheckFailure("restricted", "The response pointed outside the registered official sources.")
        return super().redirect_request(req, fp, code, msg, headers, newurl)


class Fetcher:
    def __init__(self):
        self.opener = build_opener(OfficialRedirect())
        self.cache = {}
        self.last_finish = 0
        self.pdf_cache = {}
        self.scan_cache = {}

    def get(self, url):
        if not official(url):
            raise CheckFailure("restricted", "Source is outside the approved official URL scope.")
        url = url.split("#", 1)[0]
        if url not in self.cache:
            if len(self.cache) >= MAX_FETCHES:
                raise CheckFailure("deferred", "This run reached its bounded retrieval allowance.")
            time.sleep(max(0, self.last_finish + 0.6 - time.monotonic()))
            try:
                self.cache[url] = self._download(url)
            except CheckFailure as exc:
                self.cache[url] = exc
            finally:
                self.last_finish = time.monotonic()
        value = self.cache[url]
        if isinstance(value, CheckFailure):
            raise value
        return value

    def _download(self, url):
        ext = Path(urlsplit(url).path.lower()).suffix
        accept = {".docx":"application/vnd.openxmlformats-officedocument.wordprocessingml.document",
                  ".xlsx":"application/vnd.openxmlformats-officedocument.spreadsheetml.sheet",
                  ".csv":"text/csv", ".tsv":"text/tab-separated-values"}.get(ext, "application/pdf,text/html;q=0.9")
        req = Request(url, headers={"User-Agent": USER_AGENT, "Accept": accept})
        try:
            with self.opener.open(req, timeout=15) as res:
                if str(res.status) != "200":
                    raise CheckFailure("http_error", "Official server returned HTTP " + str(res.status) + ".")
                size = res.headers.get("Content-Length", "")
                if size.isdigit() and int(size) > MAX_BYTES:
                    raise CheckFailure("limited", "The response exceeded the 24 MiB file limit.")
                body = res.read(MAX_BYTES + 1)
                if len(body) > MAX_BYTES:
                    raise CheckFailure("limited", "The response exceeded the 24 MiB file limit.")
                if not body:
                    raise CheckFailure("unreadable", "The official server returned empty content.")
                return body, res.headers.get_content_type(), res.geturl(), stamp(datetime.now(timezone.utc))
        except HTTPError as exc:
            exc.close()
            if exc.code in (401, 403, 429):
                raise CheckFailure("restricted", f"Official server returned HTTP {exc.code}; access or rate was limited.") from exc
            raise CheckFailure("http_error", f"Official server returned HTTP {exc.code}.") from exc
        except (URLError, OSError, socket.timeout) as exc:
            raise CheckFailure("network_error", "Connection to the official source did not complete.") from exc


class Index(HTMLParser):
    def __init__(self, charity_blocks=False):
        self.charity_blocks = charity_blocks
        super().__init__(convert_charrefs=True)
        self.links = []
        self.file_ids = set()
        self.text = []
        self.anchor = None
        self.hidden = 0
        self.lines = [[]]

    def handle_starttag(self, tag, attrs):
        if tag == "tr":
            values = dict(attrs)
            ident = values.get("data-id") or ""
            if values.get("role") == "row" and re.fullmatch(r"[A-Za-z0-9_-]{10,100}", ident):
                self.file_ids.add(ident)
        if tag in ("br", "p", "h4") or (self.charity_blocks and tag in ("div", "li", "tr", "h1", "h2", "h3", "nav", "section")):
            self.lines.append([])
        if tag in ("script", "style", "noscript"):
            self.hidden += 1
        elif tag == "a" and not self.hidden:
            self.anchor = (dict(attrs).get("href", ""), [])

    def handle_endtag(self, tag):
        if tag in ("script", "style", "noscript"):
            self.hidden = max(0, self.hidden - 1)
        elif tag == "a" and self.anchor is not None:
            self.links.append((self.anchor[0], " ".join(self.anchor[1])))
            self.anchor = None

    def handle_data(self, data):
        if not self.hidden:
            self.text.append(data)
            self.lines[-1].append(data)
            if self.anchor is not None:
                self.anchor[1].append(data)


def timeline_digest(index, origin):
    exhibits = sorted({urljoin(origin, url) for url, _ in index.links
                      if urlsplit(url).path.lower().endswith((".pdf", ".docx", ".xlsx"))})
    return digest(json.dumps([normalized(" ".join(index.text)), exhibits],
                             ensure_ascii=False).encode())


def linked_docs(index, origin, terms, minimum_meeting=None, posted_since=None, suffixes=(".pdf", ".docx")):
    matches = {}
    for href, label in index.links:
        try:
            target = urljoin(origin, href.strip()).split("#", 1)[0]
            target = quote(target, safe=":/?&%=_-+.,;@()!~")
        except (ValueError, UnicodeError):
            continue
        if not official(target):
            continue
        parsed = urlsplit(target)
        if parsed.hostname == "meeting.boeconnect.net":
            if minimum_meeting is None or not parsed.query or int(parsed.query.split("=")[1]) < minimum_meeting:
                continue
        else:
            if not unquote(parsed.path).lower().endswith(suffixes):
                continue
            # Only stable, plainly public identifiers may be persisted or fetched.
            if parsed.query and not re.fullmatch(r"t=\d{1,20}", parsed.query):
                continue
            # Revize's dated cache field helps skip historic packets that have the
            # same month/day in the filename. An absent timestamp remains eligible.
            if posted_since and parsed.query and re.fullmatch(r"t=20\d{10,15}", parsed.query):
                if parsed.query[2:10] < posted_since.replace("-", ""):
                    continue
        scope = normalized(label + " " + unquote(parsed.path).rsplit("/", 1)[-1])
        score = sum(1 for term in terms if normalized(term) in scope)
        if score:
            matches[target] = max(matches.get(target, 0), score)
    return sorted(matches, key=lambda url: -matches[url])


def pdf_pages(body, only_page=None):
    with NamedTemporaryFile(suffix=".pdf") as source, NamedTemporaryFile() as extracted:
        source.write(body)
        source.flush()
        try:
            run = subprocess.run(["pdftotext", "-layout", "-enc", "UTF-8", "-f", str(only_page or 1), "-l",
                                  str(only_page or MAX_PAGES), source.name, extracted.name],
                                 stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL, timeout=18)
        except (FileNotFoundError, subprocess.TimeoutExpired) as exc:
            raise CheckFailure("unreadable", "PDF text extraction was unavailable or timed out.") from exc
        if run.returncode or os.stat(extracted.name).st_size > MAX_TEXT:
            raise CheckFailure("unreadable", "PDF text extraction failed or exceeded the text allowance.")
        text = extracted.read().decode("utf-8", "replace")
    if not text.strip():
        raise ImageOnlyPDF("unreadable", "No readable PDF text was available. An image or OCR check may be needed.")
    pages = text.split("\f")
    return pages[:-1] if pages[-1] == "" else pages


@lru_cache(maxsize=1)
def meeting_reader():
    spec = importlib.util.spec_from_file_location("watchdog_meeting_ocr", ROOT.parent / "meeting/worker.py")
    reader = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(reader)
    return reader


def reviewed_scan(body, page, terms):
    """Read one explicitly assigned image page with the meeting collector's bounded OCR."""
    reader = meeting_reader()
    try:
        units, _ = reader.ocr_pages(body, page, 1)
    except reader.Failure as exc:
        raise CheckFailure("unreadable", "The assigned page could not be read with OCR.") from exc
    if not units or not units[0][1].strip():
        raise CheckFailure("unreadable", "OCR found no readable text at the assigned page.")
    matched = all(normalized(term) in normalized(units[0][1]) for term in terms)
    return dict(method="OCR on one assigned PDF page", locator=f"PDF page {page} (OCR)",
                status="candidate" if matched else "checked",
                detail="OCR matched the registered terms. Verify the original image and the year and column."
                       if matched else "OCR read the assigned page. The required terms did not occur together.")


def scan_lead(fetcher, body, row, source, evidence):
    """Read up to two pages from at most two distinct scans in one worker pass."""
    reader = meeting_reader()
    cache = fetcher.scan_cache
    key = row["sha256"]
    if key not in cache:
        if len(cache) >= 2:
            raise CheckFailure("limited", "The scan needs OCR. This run used its two-document OCR allowance.")
        try:
            cache[key] = reader.ocr_pages(body, 1, 2)
        except reader.Failure:
            cache[key] = None
    if not cache[key]:
        raise CheckFailure("unreadable", "No readable PDF text was available and bounded OCR was unavailable.")
    units, total = cache[key]
    hits = [locator for locator, text in units if passage_matches(normalized(text), source, evidence)]
    row.update(method="Bounded OCR of an image-only PDF", locator=f"First {len(units)} of {total} PDF pages",
               status="limited", detail="OCR did not find a matching passage. Review the images and remaining pages.")
    if hits:
        row.update(status="candidate", locator=", ".join(hits),
                   detail="OCR found a possible match. Verify the original image, amount and period.")
        describe_match(row, evidence, source)


def select_links(targets, sequence):
    if len(targets) <= MAX_LINKS:
        return targets
    # Keep the best-ranked source hot and advance through the remainder so a
    # fourth-ranked attachment can eventually be seen on an unchanged index.
    remaining = targets[1:]
    offset = ((sequence-1)*(MAX_LINKS-1)) % len(remaining)
    return [targets[0]] + [remaining[(offset+i) % len(remaining)] for i in range(MAX_LINKS-1)]


def word_paragraphs(body):
    ns = "{http://schemas.openxmlformats.org/wordprocessingml/2006/main}"
    try:
        with zipfile.ZipFile(io.BytesIO(body)) as doc:
            member = doc.getinfo("word/document.xml")
            if member.file_size > MAX_TEXT or len(doc.infolist()) > 2000:
                raise CheckFailure("limited", "The Word document exceeded the extraction allowance.")
            xml = doc.read(member)
        if b"<!DOCTYPE" in xml or b"<!ENTITY" in xml:
            raise CheckFailure("unreadable", "The Word document contains unsupported XML declarations.")
        root = ElementTree.fromstring(xml)
        return ["".join(n.text or "" for n in p.iter(ns+"t")) for p in root.iter(ns+"p")]
    except (zipfile.BadZipFile, KeyError, ElementTree.ParseError, RuntimeError, NotImplementedError) as exc:
        raise CheckFailure("unreadable", "The official Word document could not be read.") from exc


# These are leads for the editor, never automatically established project facts.
GRANT_SIGNALS = {
    "scope": ("scope of work", "service area", "project map", "street list", "linear feet", "project area"),
    "receipt": ("drawdown", "draw request", "reimbursement", "funds received", "grant receipts", "cash received"),
    "spending": ("invoice", "disbursement", "payment application", "pay request", "expenditure", "amount paid"),
    "delivery": ("inspection", "completion", "completed", "acceptance", "installed", "closeout", "close-out"),
    "agreement": ("executed", "award letter", "grant agreement", "grant contract", "contract amendment", "notice to proceed"),
}


# Match the language of a record, not a completed stage. Even a finance office
# asking whether a payment cleared is a lead and still needs the actual record.
CHARITY_SIGNALS = {
    "authorization": re.compile(r"\b(?:appropriat(?:ed|ion|ions)|reallocat(?:ed|ion)|funding resolution|award(?:ed)? amount)\b"),
    "payment": re.compile(r"\b(?:paid|disburs(?:ed|ement|ements)|remittance|warrant|payee|amount paid|check (?:no|number|register)|ach (?:transfer|payment)|refund(?:ed)?|void(?:ed)?|cleared)\b"),
    "filing": re.compile(r"\b(?:certified (?:annual |financial )?report|annual report|filing (?:register|receipt)|report (?:received|filed)|date filed)\b"),
    "use": re.compile(r"\b(?:invoice|expenditures?|expenses?|amount spent|unused balance|unspent funds|program spending|services delivered)\b"),
}
CHARITY_GROUP = re.compile(r"\b(?:non[ -]?profit(?:s| organizations?)?|charitable organizations?|charities|community agencies)\b")
CURRENCY = re.compile(r"\$\s*\d")
SPREADSHEETS = (".csv", ".tsv", ".xls", ".xlsx", ".xlsm", ".ods")


def name_words(name):
    return re.findall(r"[a-z0-9]+", normalized(name).replace("&", " and "))


@lru_cache(maxsize=24)
def charity_names(names):
    # Allow hyphens, punctuation and spacing (e.g. Rock Island/Campaign).
    alternatives = []
    for name in names:
        tokens = name_words(name)
        capitals = {word.casefold() for word in re.findall(r"\b[A-Z]{2,5}\b", name)}
        parts = [r"\.?".join(token) if token in capitals else re.escape(token) for token in tokens]
        alternatives.append(r"[^a-z0-9]+".join(parts))
    return re.compile(r"(?<![a-z0-9])(?:" + "|".join(alternatives) + r")(?![a-z0-9])")


def charity_passage(passage, source, evidence):
    passage = passage.replace("&", " and ")
    matched = False
    anchors = [charity_names(tuple(source["recipient_names"]))]
    if not source.get("funding_line"):
        anchors.append(CHARITY_GROUP)
    for anchor in anchors:
        for hit in anchor.finditer(passage):
            nearby = passage[max(0, hit.start()-125):hit.end()+125]
            signals = {key for key, pattern in CHARITY_SIGNALS.items() if pattern.search(nearby)}
            if anchor is CHARITY_GROUP and not ("authorization" in signals and CURRENCY.search(nearby)):
                continue
            if signals:
                evidence["signals"].update(signals)
                evidence["hashes"].add(digest(nearby.encode()))
                matched = True
    return matched


def passage_matches(passage, source, evidence):
    """Require a project identity and progress language in the same local context."""
    if source.get("charity_followup"):
        return charity_passage(passage, source, evidence)
    if not source.get("grant_followup"):
        terms = [normalized(t) for t in source["terms"]]
        if not all(t in passage for t in terms):
            return False
        # Compare visible evidence content, never publish snippets or personal details.
        anchor = max(terms, key=len)
        # Bound memory on repetitive or malicious content.
        for position, hit in enumerate(re.finditer(re.escape(anchor), passage)):
            if position == 32:
                break
            evidence["hashes"].add(digest(passage[max(0, hit.start()-240):hit.end()+240].encode()))
        return True
    matched = False
    for terms in [source["terms"], *source.get("alternate_terms", [])]:
        terms = [normalized(t) for t in terms]
        anchor = max(terms, key=len)
        for hit in re.finditer(re.escape(anchor), passage):
            nearby = passage[max(0, hit.start() - 300):hit.end() + 300]
            if not all(term in nearby for term in terms):
                continue
            signals = {kind for kind, words in GRANT_SIGNALS.items() if any(word in nearby for word in words)}
            if signals:
                evidence["signals"].update(signals)
                evidence["hashes"].add(digest(nearby.encode()))
                matched = True
    return matched


def describe_match(row, evidence, source):
    if evidence["hashes"]:
        row["passage_sha256"] = digest("".join(sorted(evidence["hashes"])).encode())
    if not evidence["signals"]:
        return
    signals = sorted(evidence["signals"])
    row["progress_signals"] = signals
    if source.get("charity_followup"):
        row["detail"] = ("Possible charity record concerning " + ", ".join(signals) +
                         ". Verify the recipient, period and underlying transaction or filing before drawing conclusions.")
        if len(source.get("shared_sections", [])) > 1:
            sections = ", ".join(str(n) for n in source["shared_sections"])
            row["line_identity"] = "shared_recipient_unresolved"
            row["detail"] += f" The recipient is listed on lines {sections}. The matching passage needs independent evidence of which purpose it covers."
    else:
        row["detail"] = ("Project identifiers occur near language about " + ", ".join(signals) +
                         ". An editor must verify the award ID, period and original record before updating any fact.")


@lru_cache(maxsize=1)
def funding_table_reader():
    spec = importlib.util.spec_from_file_location("funding_tables", ROOT / "funding_tables.py")
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


def check_funding_table(fetcher, body, ext, row, source, evidence):
    reader = funding_table_reader()
    if not hasattr(fetcher, "table_cache"):
        fetcher.table_cache = {}
    cache = fetcher.table_cache
    key = (row["sha256"], ext)
    if key not in cache:
        try:
            cache[key] = reader.read_rows(body, ext)
        except reader.TableLimit as exc:
            cache[key] = str(exc)
    entries = cache[key]
    if isinstance(entries, str):
        raise CheckFailure("limited", entries)
    names = charity_names(tuple(source["recipient_names"]))
    hits = []
    for sheet, num, values, dates, has_amount, parties in entries:
        if parties and not any(names.search(normalized(value).replace("&", " and ")) for value in parties):
            continue
        passage = normalized(values).replace("&", " and ")
        named_amount = has_amount and names.search(passage)
        matched = charity_passage(passage, source, evidence)
        if named_amount:
            evidence["signals"].add("listed amount")
            evidence["hashes"].add(digest(passage.encode()))
        if matched or named_amount:
            where = f"{sheet} row {num}"
            if dates:
                where += " (date field: " + ", ".join(dates[:3]) + ")"
            hits.append(where)
    row.update(method="Compare recipient names and evidence in individual table rows",
               status="checked", locator=f"{len(entries)} data rows checked",
               detail="No row in this table matched the recipient and funding criteria.")
    if hits:
        row.update(status="candidate", locator="; ".join(hits[:8]), matched_rows=len(hits))


def check_source(fetcher, source, checked, registered, sequence):
    rows = []
    pending = [(source["url"], False)]
    while pending:
        url, linked = pending.pop(0)
        # A discovered filename can contain a private name. Publish signed-off URLs
        # verbatim; for other links expose only the parent URL, rank and document hash.
        reviewed = url.split("#", 1)[0] in registered
        row = {"source_id": source["id"], "title": source["title"],
               "url": url if reviewed else source["url"], "checked_at": checked,
               "status": "", "locator": "Official source", "method": "HTTPS retrieval",
               "sha256": None, "detail": ""}
        if linked:
            public_link = discoverable_public_url(url)
            if public_link:
                row["url"] = public_link
            elif not reviewed:
                row["url_role"] = "parent_index"
                row["locator"] = "Linked document from registered index"
        evidence = {"signals": set(), "hashes": set()}
        try:
            file_ext = Path(urlsplit(url).path.lower()).suffix
            tabular = source.get("funding_line") and file_ext in {".csv", ".tsv", ".xlsx"}
            if source.get("charity_followup") and file_ext in SPREADSHEETS and not tabular:
                raise CheckFailure("limited", "The registered spreadsheet needs separate tabular review.")
            body, mime, final, retrieved = fetcher.get(url)
            row["checked_at"] = retrieved
            row["sha256"] = digest(body)
            if source.get("reviewed_sha256") == row["sha256"] and not linked:
                row.update(status="checked", method="Compare with previously reviewed source bytes",
                           locator=source.get("locator", "Reviewed source"),
                           detail="The source matches the reviewed version. It adds no new evidence of project progress.")
                rows.append(row)
                continue
            # A trusted redirect can still lead to an unrelated index or a login page.
            if tabular:
                check_funding_table(fetcher, body, file_ext, row, source, evidence)
            elif body.startswith(b"%PDF-") or mime == "application/pdf":
                if not body.startswith(b"%PDF-"):
                    raise CheckFailure("unreadable", "The advertised PDF did not contain a PDF header.")
                if not linked and source.get("ocr_page"):
                    row.update(reviewed_scan(body, source["ocr_page"], source["terms"]))
                    rows.append(row)
                    continue
                target_page = source.get("text_page") if not linked else None
                if target_page:
                    # Keep each assigned page separate from the full document cache.
                    key = (row["sha256"], target_page)
                    if key not in fetcher.pdf_cache:
                        fetcher.pdf_cache[key] = pdf_pages(body, target_page)
                    passage = normalized(" ".join(fetcher.pdf_cache[key]))
                    matched_terms = passage_matches(passage, source, evidence)
                    row.update(method="PDF text on the assigned page", locator=f"PDF page {target_page}",
                               status="candidate" if matched_terms else "checked",
                               detail="The assigned page matches the terms. Check the figures and period in the original."
                                      if matched_terms else "The assigned page was read. The terms did not all match.")
                    describe_match(row, evidence, source)
                    rows.append(row)
                    continue
                if row["sha256"] not in fetcher.pdf_cache:
                    try:
                        fetcher.pdf_cache[row["sha256"]] = pdf_pages(body)
                    except ImageOnlyPDF:
                        if not hasattr(fetcher, "scan_cache"):
                            raise
                        fetcher.pdf_cache[row["sha256"]] = None
                pages = fetcher.pdf_cache[row["sha256"]]
                if pages is None:
                    scan_lead(fetcher, body, row, source, evidence)
                    rows.append(row)
                    continue
                normalized_pages = [normalized(page) for page in pages]
                matched = [i for i, page in enumerate(normalized_pages, 1) if passage_matches(page, source, evidence)]
                scope = "PDF pages 1–" + str(len(pages)) if len(pages) != 1 else "PDF page 1"
                row.update(method="PDF text · all search terms on one page", locator=scope,
                           status="checked", detail="The specified terms did not occur together in the checked pages.")
                if matched:
                    row.update(status="candidate", locator="PDF page " + ", ".join(map(str, matched[:8])),
                               detail="The specified terms occur together. An editor must check the period, fund and meaning.")
                elif source.get("charity_followup") and any(len(page) < 24 for page in normalized_pages):
                    row.update(status="limited", detail="Some PDF pages have little extractable text. The scan needs a page-level visual or OCR review.")
                elif len(pages) >= MAX_PAGES:
                    row.update(status="limited", detail="The first 120 PDF pages were checked. Later pages may remain.")
            elif urlsplit(final).path.lower().endswith(".docx"):
                passages = word_paragraphs(body)
                hits = [n for n,p in enumerate(map(normalized,passages),1) if passage_matches(p, source, evidence)]
                row.update(method="Word document · all terms in one paragraph", status="checked",
                           locator=f"Word paragraphs 1–{len(passages)}", detail="The specified terms did not occur together in a paragraph.")
                if source.get("charity_followup") and not any(p.strip() for p in passages):
                    raise CheckFailure("limited", "The Word document has no readable paragraph text. It needs an image or manual review.")
                if hits:
                    row.update(status="candidate", locator="Word paragraph "+", ".join(map(str,hits[:8])),
                               detail="The search terms occur together. A reviewer must verify the record.")
            elif (mime in ("text/html","application/xhtml+xml") or body[:250].lstrip().lower().startswith((b"<!doctype html", b"<html"))):
                if len(body) > MAX_HTML:
                    raise CheckFailure("limited", "The HTML page exceeded the 2 MiB analysis limit.")
                index = Index(charity_blocks=source.get("charity_followup", False))
                index.feed(body.decode("utf-8", "replace"))
                if not linked and source.get("reviewed_timeline_sha256"):
                    fingerprint = timeline_digest(index, final)
                    same = fingerprint == source["reviewed_timeline_sha256"]
                    row.update(status="checked" if same else "candidate", passage_sha256=fingerprint,
                               method="Compare visible timeline text and linked exhibits with the reviewed city page",
                               detail="The reviewed project timeline and exhibit links are unchanged." if same else
                               "The project page or its exhibit links changed. Compare against the reviewed version.")
                    rows.append(row)
                    continue
                suffixes = (".pdf", ".docx", ".html", ".htm") if source.get("charity_followup") else (".pdf", ".docx")
                if source.get("funding_line"):
                    suffixes += SPREADSHEETS
                targets = linked_docs(index, final, source.get("link_terms", []), source.get("minimum_meeting"),
                                      source.get("posted_since"), suffixes) if not linked else []
                charity_hits = []
                spreadsheets = []
                if source.get("charity_followup"):
                    charity_hits = [n for n, block in enumerate(index.lines, 1)
                                    if charity_passage(normalized(" ".join(block)), source, evidence)]
                if source.get("charity_followup") and not source.get("funding_line") and not linked:
                    spreadsheets = linked_docs(index, final, source.get("link_terms", []), posted_since=source.get("posted_since"), suffixes=SPREADSHEETS)
                    if spreadsheets:
                        rows.append(dict(row, status="limited", locator="Links on the registered agency index",
                                         method="Identify spreadsheet links without fetching their contents",
                                         detail=f"{len(spreadsheets)} matching spreadsheet links need separate tabular review."))
                selected = select_links(targets,sequence)
                row.update(method="Official index · inspect registered document links",
                           locator=source.get("locator", "Official web page"),
                           status="checked", detail=f"{len(targets)} eligible document links matched the link terms; {min(MAX_LINKS,len(targets))} selected.")
                if len(targets) > MAX_LINKS:
                    row["status"] = "limited"
                if source.get("reviewed_file_ids") and not linked:
                    row.update(method="Compare visible public folder file IDs", locator=source["locator"])
                    if not index.file_ids:
                        row.update(status="limited", detail="The public folder did not return a readable file listing.")
                    elif index.file_ids != set(source["reviewed_file_ids"]):
                        row.update(status="candidate", detail="The visible committee file list changed. Review the affected entries to establish their period and contents.")
                    else:
                        row["detail"] = f"All {len(index.file_ids)} reviewed file IDs are still listed. This checks the index only. A filing held by an office may be absent from the index."
                elif source.get("county_listing"):
                    lines = [normalized("".join(line)) for line in index.lines]
                    names = [line for line in lines if re.fullmatch(r"\*?\s*warren\s*\*?", line)]
                    legend = any("audit report available for fiscal year ended june 30, 2026" in line for line in lines)
                    row["method"] = "Read Warren County’s listing and the FY2026 publication legend"
                    if len(names) != 1 or not legend:
                        row.update(status="limited", detail="The county entry or FY2026 legend could not be identified. An interactive catalog check is needed.")
                    elif "*" in names[0]:
                        row.update(status="candidate", detail="The catalog marks Warren County’s FY2026 audit as available. Retrieve the report and check the relevant exhibit and period.")
                    else:
                        row["detail"] = "The catalog’s Warren County entry does not carry the FY2026 publication marker. The current report remains the comparison record."
                elif charity_hits:
                    row.update(status="candidate", method="Read the official HTML for charity funding records",
                               locator="HTML content block " + ", ".join(map(str, charity_hits[:8])))
                elif spreadsheets and not targets:
                    row.update(status="limited", detail="Matching links were spreadsheets. Their contents need a separate review.")
                elif not targets and source.get("dynamic_index"):
                    if source.get("index_gap"):
                        row.update(status="limited", detail=source["index_gap"])
                    else:
                        row.update(status="limited",detail="The search interface needs an interactive results check. Reading its landing page did not search the audit catalog.")
                elif (source.get("grant_followup") or source["url"] in ALTERNATE_INDEXES) and source.get("link_terms") and not targets and not linked:
                    row.update(status="limited", detail="The index returned no eligible linked records in this search. The underlying documents were not checked.")
                elif linked or not source.get("link_terms"):
                    text = normalized(" ".join(index.text))
                    row.update(method="Read HTML text · check registered search terms", detail="The required terms did not occur together on the registered web page.")
                    if (source.get("grant_followup") or source.get("charity_followup")) and len(text) < 100:
                        row.update(status="limited", detail="Too little readable text was returned to establish project coverage.")
                    elif not source.get("charity_followup") and passage_matches(text, source, evidence):
                        row.update(status="candidate", detail="The registered terms appear on the web page. A reviewer must verify the supporting record.")
                for target in selected:
                    pending.append((target, True))
            else:
                raise CheckFailure("unreadable", "The response was not a supported HTML page or PDF.")
            describe_match(row, evidence, source)
        except CheckFailure as exc:
            row.update(status=exc.status, detail=exc.detail)
        rows.append(row)
    return rows


def discoverable_public_url(url):
    """Conservative safe filenames for procedure records; editor approval releases other URLs."""
    parts = urlsplit(url)
    filename = unquote(parts.path.rsplit("/", 1)[-1])
    # Keep surprising characters, standalone identifiers, phone numbers, and
    # paths masquerading as metadata out of the public link projection.
    if not official(url) or not re.fullmatch(r"[A-Za-z0-9 _-]{1,105}\.[Pp][Dd][Ff]",filename):
        return None
    filename = filename.lower()
    numbers = re.findall(r"[0-9]+",filename)
    if any(len(n)>4 for n in numbers) or sum(map(len,numbers))>8:
        return None
    if not re.search(r"[a-z]",filename[:-4]):
        return None
    words = re.findall(r"[a-z]+", filename)
    public_words = {"fy","fye","year","monthly","month","end","ended","meeting","meetings","board","mayor",
                    "and","of","the","aldermen","boma","council","city","mcminnville","tennessee",
                    "finance","committee","budget","general","fund","report","reports","revised","audit",
                    "financial","statement","statements","quarterly","annual","revenue","expenditures",
                    "agenda","packet","minutes","ordinance","attachment","actual","amendment","amended",
                    "january","february","march","april","may","june","july","august","september","october",
                    "november","december","jan","feb","mar","apr","jun","jul","aug","sep","sept","oct","nov","dec","pdf"}
    if not set(words).issubset(public_words) or not filename.endswith(".pdf"):
        return None
    # Only the public agency root, or known vendor tenant, may precede an unreviewed name.
    if parts.path.rsplit("/", 1)[0] not in ("", "/revize/mcminnville"):
        return None
    return urlunsplit((parts.scheme, parts.netloc, parts.path, "", ""))


def validate_registry(registry):
    if registry.get("schema_version") != 1 or not isinstance(registry.get("tasks"), list):
        raise ValueError("Unrecognized registry")
    ids = set()
    for task in registry["tasks"]:
        if not KEY.fullmatch(task.get("id", "")) or task["id"] in ids:
            raise ValueError("Invalid or repeated task id")
        ids.add(task["id"])
        if not all(isinstance(task.get(k), str) and task[k].strip()
                   for k in ("owner", "title", "question", "custodian", "evidence_standard")):
            raise ValueError("Missing task metadata")
        if not 1 <= task.get("cadence_days", 0) <= 90:
            raise ValueError("Invalid task cadence")
        if "review_at" in task:
            value = task["review_at"]
            if not isinstance(value,str) or not re.fullmatch(r"\d{4}-\d\d-\d\dT\d\d:\d\d:\d\dZ",value):
                raise ValueError("A dated review must specify UTC")
            datetime.fromisoformat(value.replace("Z","+00:00"))
        sources = task.get("sources", [])
        if not 1 <= len(sources) <= 12:
            raise ValueError("Invalid number of sources")
        source_ids = set()
        for s in sources:
            if not KEY.fullmatch(s.get("id", "")) or s["id"] in source_ids or not official(s.get("url","")):
                raise ValueError("Invalid or repeated registered source")
            source_ids.add(s["id"])
            if "text_page" in s and (type(s["text_page"]) is not int or not 1 <= s["text_page"] <= 2500
                    or "ocr_page" in s or not urlsplit(s["url"]).path.lower().endswith(".pdf")):
                raise ValueError("Targeted text extraction requires one registered PDF page")
            if "ocr_page" in s and (type(s["ocr_page"]) is not int or not 1 <= s["ocr_page"] <= MAX_PAGES
                    or not urlsplit(s["url"]).path.lower().endswith(".pdf")):
                raise ValueError("Targeted OCR requires one bounded page in a registered PDF")
            if "reviewed_file_ids" in s:
                ids_to_check = s["reviewed_file_ids"]
                if (s["url"] != COUNTY_NONPROFIT_FOLDER or not s.get("locator") or not isinstance(ids_to_check, list)
                        or not 1 <= len(ids_to_check) <= 100 or not all(isinstance(k,str) and re.fullmatch(r"[A-Za-z0-9_-]{10,100}",k) for k in ids_to_check)
                        or len(set(ids_to_check)) != len(ids_to_check)):
                    raise ValueError("Invalid county committee listing")
            if "minimum_meeting" in s and (s["url"] != "https://meeting.boeconnect.net/Public/Organization/3213"
                    or type(s["minimum_meeting"]) is not int or s["minimum_meeting"] <= 0):
                raise ValueError("Invalid school meeting scope")
            for key in ("terms","link_terms"):
                terms=s.get(key,[])
                if not isinstance(terms,list) or not all(isinstance(t,str) and t.strip() for t in terms):
                    raise ValueError("Invalid search terms")
            if "charity_followup" in s or "recipient_names" in s:
                names = s.get("recipient_names")
                if (s.get("charity_followup") is not True or s.get("grant_followup") or s.get("ocr_page")
                        or not isinstance(names, list) or not 1 <= len(names) <= 100
                        or not all(isinstance(n,str) and 3 <= len(n) <= 160 and name_words(n) for n in names)):
                    raise ValueError("Invalid charity record search")
            if "alternate_terms" in s:
                groups = s["alternate_terms"]
                if (not s.get("grant_followup") or not isinstance(groups, list) or len(groups) > 5 or
                        any(not isinstance(g, list) or not 1 <= len(g) <= 8 or
                            any(not isinstance(t, str) or not t.strip() for t in g) for g in groups)):
                    raise ValueError("Invalid alternate project identifiers")
            if "reviewed_timeline_sha256" in s and (not re.fullmatch(r"[a-f0-9]{64}", s["reviewed_timeline_sha256"]) or s.get("link_terms")):
                raise ValueError("A reviewed timeline must have a valid baseline and a dedicated source")
            if "reviewed_sha256" in s and not re.fullmatch(r"[a-f0-9]{64}", s["reviewed_sha256"]):
                raise ValueError("Invalid reviewed source fingerprint")
            if not s.get("title") or not s.get("terms"):
                raise ValueError("Missing receipt title or search criteria")


FAILURES = {"restricted","http_error","network_error","limited","unreadable","deferred"}


def execution_context():
    run_id = os.environ.get("GITHUB_RUN_ID", "")
    number = os.environ.get("GITHUB_RUN_ATTEMPT", "")
    repo = "Them1stocles/warren-county-watchdog-public"
    if (os.environ.get("GITHUB_ACTIONS") == "true" and os.environ.get("GITHUB_REPOSITORY","").lower() == repo.lower()
            and re.fullmatch(r"[0-9]{1,24}", run_id) and re.fullmatch(r"[0-9]{1,6}", number)):
        context = {"execution":"github_actions", "run_url":f"https://github.com/{repo}/actions/runs/{run_id}/attempts/{number}"}
        event = os.environ.get("GITHUB_EVENT_NAME", "")
        if event in {"schedule", "workflow_dispatch"}:
            context["event"] = event
        return context
    return {"execution":"local", "run_url":None}


def editorial_event(task, before, history, revision, now):
    decision = task.get("editor_decision")
    if decision is None:
        return None
    if not isinstance(decision, dict) or not KEY.fullmatch(decision.get("id","")):
        raise ValueError("An editorial decision needs a stable id")
    fingerprint = digest(json.dumps(decision, sort_keys=True).encode())
    for event in history:
        if event["task_id"] == task["id"] and event.get("editor_decision_id") == decision["id"]:
            if event["decision_digest"] != fingerprint:
                raise ValueError("Existing editorial decisions are immutable; issue a new decision")
            return None
    if set(decision) != {"id", "action", "expected_sequence", "reviewed_at", "reason", "evidence"}:
        raise ValueError("Unexpected editorial decision fields")
    if type(decision.get("expected_sequence")) is not int:
        raise ValueError("Invalid editorial sequence")
    sequence = before["sequence"] if before else 0
    closed = bool(before and before["status"] == "editor_closed")
    expected = "reopen" if closed else "close"
    if decision.get("action") != expected or decision.get("expected_sequence") != sequence:
        raise ValueError("Stale or invalid editorial transition")
    reference = decision.get("evidence")
    if not isinstance(reference,dict) or set(reference) != {"url","locator","sha256"}:
        raise ValueError("Evidence required for an editorial disposition")
    citation = next((e for e in task.get("evidence",[])
                     if all(reference.get(k) and e.get(k) == reference[k] for k in ("url","locator","sha256"))), None)
    if (not citation or not official(citation["url"]) or not re.fullmatch(r"[a-f0-9]{64}",citation["sha256"])
            or not citation.get("observation") or not citation.get("title")):
        raise ValueError("Disposition must cite verified evidence belonging to this task")
    reason = decision.get("reason")
    if not isinstance(reason,str) or not 8 <= len(reason.strip()) <= 1200:
        raise ValueError("Editor must give a public reason")
    reviewed = datetime.fromisoformat(decision["reviewed_at"].replace("Z","+00:00"))
    if (reviewed.tzinfo is None or reviewed > now or
            (before and reviewed < datetime.fromisoformat(before["checked_at"].replace("Z","+00:00")))):
        raise ValueError("Invalid editorial review timestamp")
    entry = {"id": f"{task['id']}-{sequence+1:04d}", "sequence":sequence+1, "task_id":task["id"],
             "checked_at":stamp(now), "reviewed_at":stamp(reviewed), "owner":"Watchdog editor",
             "registry_digest":revision, "editor_decision_id":decision["id"],"decision_digest":fingerprint,
             "summary":reason.strip(), "status":"editor_reopened" if closed else "editor_closed",
             "request_status":"not_sent","next_due":stamp(now) if closed else None,
             "sources":[{"source_id":"editor-evidence","title":citation["title"],"url":citation["url"],
                         "locator":citation["locator"],"checked_at":stamp(reviewed),
                         "status":"editor_citation","method":"Editor-verified record cited in the disposition",
                         "sha256":citation["sha256"],"detail":citation["observation"]}]}
    return entry


CITY_BOARD = "https://www.mcminnvilletn.gov/city_government/agendas___minutes/board_of_mayor_and_aldermen_agendas_and_minutes.php"
CITY_COMMITTEES = "https://www.mcminnvilletn.gov/city_government/agendas___minutes/agendas_and_minutes.php"
CITY_REPORTS = "https://www.mcminnvilletn.gov/departments/administration/finance/reports.php"
COUNTY_FINANCE = "https://www.warrencountytn.gov/departments/finance_department/index.php"
COUNTY_COMMISSION = "https://www.warrencountytn.gov/government/county_commission/index.php"
# Only reviewed indexes for the same government. Never follow a suggested source
# from downloaded prose, a search hit or a resident submission.
ALTERNATE_INDEXES = {
    CITY_BOARD: (CITY_COMMITTEES, "McMinnville committee agendas, packets and minutes"),
    CITY_COMMITTEES: (CITY_BOARD, "McMinnville Board of Mayor and Aldermen records"),
    CITY_REPORTS: (CITY_BOARD, "McMinnville board financial exhibits"),
    COUNTY_FINANCE: (COUNTY_COMMISSION, "Warren County Commission financial exhibits"),
    COUNTY_COMMISSION: (COUNTY_FINANCE, "Warren County Finance reports"),
}
FISCAL_LINKS = ("ledger", "disbursement", "expenditure", "check register", "accounts payable",
                "payment", "vendor", "reconciliation", "annual report", "appropriation")
MEETING_LINKS = ("minutes", "packet", "exhibit", "resolution", "amendment", "committee")


def research_scope(task, prior_checks):
    """Expand discovery without relaxing the passage, payee or date requirements."""
    sources = []
    indexes = {source["url"] for source in task["sources"]}
    if not prior_checks:
        return task["sources"], "registered"
    alternate = None
    for original in task["sources"]:
        source = original
        url = original["url"]
        if original.get("link_terms"):
            additions = FISCAL_LINKS if url in (CITY_REPORTS, COUNTY_FINANCE) else MEETING_LINKS
            # Only discover links by these identifiers. Keep the original, stricter
            # terms for deciding whether the linked evidence matches the case.
            identifiers = [t for t in original["terms"] if len(t) >= 5 and not t.isnumeric()]
            terms = list(dict.fromkeys([*original["link_terms"], *identifiers, *additions]))
            source = dict(original, link_terms=terms)
            if prior_checks >= 2 and alternate is None and url in ALTERNATE_INDEXES:
                other, title = ALTERNATE_INDEXES[url]
                if other not in indexes:
                    # These parameters belong only to the original index.
                    alternate = {key: value for key, value in source.items()
                                 if key not in {"locator", "reviewed_sha256", "index_gap", "dynamic_index"}}
                    alternate.update(id="alternative-index", title=title, url=other,
                                     link_terms=list(dict.fromkeys([*terms, *MEETING_LINKS, *FISCAL_LINKS])))
        sources.append(source)
    if alternate:
        sources.append(alternate)
        return sources, "alternate_index"
    return sources, "expanded" if sources != task["sources"] else "registered"


def candidate_key(row):
    # An official cache timestamp may change without altering a record.
    return (row["url"].split("?t=", 1)[0], row.get("passage_sha256") or row["sha256"],
            row["locator"])


def review_closed_tasks(registry, ledger, now, fetcher):
    """Append separate follow-up receipts. Only an editor can change the disposition."""
    prior = ledger.get("post_close_reviews", [])
    checks = list(prior)
    latest = {a["task_id"]: a for a in ledger["attempts"]}
    registered = {s["url"].split("#", 1)[0] for t in registry["tasks"] for s in t["sources"]}
    for task in registry["tasks"]:
        closed = latest.get(task["id"])
        if not closed or closed["status"] != "editor_closed":
            continue
        history = [r for r in prior if r["closure_id"] == closed["id"]]
        due = history[-1]["next_due"] if history else stamp(
            datetime.fromisoformat(closed["checked_at"].replace("Z", "+00:00")) + timedelta(days=14))
        if due > stamp(now):
            continue
        sources, stage = research_scope(task, 2)
        rows = [row for source in sources for row in check_source(
            fetcher, source, stamp(now), registered, len(history) + 1)]
        seen = {candidate_key(row) for attempt in ledger["attempts"] + history
                if attempt["task_id"] == task["id"] for row in attempt["sources"]
                if row["status"] == "candidate"}
        # One exhibit can include multiple decisions. A new page in the same PDF
        # deserves review, while a previously cited page alone is not new evidence.
        signed_off = {(row["sha256"], row.get("locator")) for row in closed["sources"]}
        fresh = any(row["status"] == "candidate" and candidate_key(row) not in seen
                    and (row["sha256"],row.get("locator")) not in signed_off for row in rows)
        limited = any(row["status"] in FAILURES for row in rows)
        checks.append({"task_id": task["id"], "closure_id": closed["id"], "checked_at": stamp(now),
                       "search_stage": stage, "sources": rows, "new_candidate": fresh,
                       "coverage_limited": limited, "next_due": stamp(now + timedelta(days=3 if limited else 14)),
                       **execution_context()})
    if len(checks) > len(prior):
        ledger["post_close_reviews"] = checks
        ledger["as_of"] = stamp(now)


def next_action(unresolved, candidates, deferred):
    if deferred:
        return "Retry the deferred sources before evaluating coverage."
    if candidates:
        return "Compare the matching passage with the original record and check contrary evidence."
    if unresolved >= 4:
        return "Escalate the persistent gap for independent review and check the request ledger."
    if unresolved >= 3:
        return "Review the custodian and proposed records request. Check for earlier replies."
    if unresolved >= 2:
        return "Check an alternate official index where available and review the evidence gap."
    return "Expand document discovery on the next check while retaining the evidence standard."


def run(registry, previous, now, fetcher):
    validate_registry(registry)
    if previous.get("schema_version") != 1 or not isinstance(previous.get("attempts"), list):
        raise ValueError("Unrecognized ledger; prior attempts must be preserved")
    latest = {a["task_id"]:a for a in previous["attempts"]}
    registered = {s["url"].split("#",1)[0] for t in registry["tasks"] for s in t["sources"]}
    ledger = dict(previous, attempts=list(previous["attempts"]))
    # Retry jobs that actually missed their turn at the network limit, oldest first.
    # Normal completed and unavailable-source checks still observe their own cadence.
    def work_order(task):
        last = latest.get(task["id"], {})
        since = last.get("deferred_since")
        return (0, since) if since else (1, "")

    for task in sorted(registry["tasks"], key=work_order):
        before = latest.get(task["id"])
        policy = {k:v for k,v in task.items() if k != "editor_decision"}
        revision = digest(json.dumps([EXTRACTOR_VERSION,policy], sort_keys=True, separators=(",",":")).encode())
        decision = editorial_event(task,before,ledger["attempts"],revision,now)
        if decision:
            decision.update(execution_context())
            ledger["attempts"].append(decision)
            before = decision
        if before and before["status"] == "editor_closed":
            continue
        if before and before["registry_digest"] == revision and before["next_due"] > stamp(now):
            continue
        sequence = (before["sequence"] + 1) if before else 1
        previous_unresolved = before.get("unresolved_checks", 0) if before and before["registry_digest"] == revision else 0
        sources, stage = research_scope(task, previous_unresolved)
        rows = []
        for source in sources:
            rows.extend(check_source(fetcher, source, stamp(now), registered, sequence))
        if before:
            # Do not report the same source version and passage as a new lead on every tick.
            seen = {candidate_key(s)
                    for attempt in ledger["attempts"] if attempt["task_id"] == task["id"]
                    and attempt["registry_digest"] == revision
                    for s in attempt["sources"] if s["status"] == "candidate"}
            for row in rows:
                identity = candidate_key(row)
                if row["status"] == "candidate" and identity in seen:
                    row.update(previously_flagged=True, detail="This project passage was previously flagged for review. Its checked text is unchanged.")
        candidates = sum(r["status"] == "candidate" for r in rows)
        errors = sum(r["status"] in FAILURES for r in rows)
        prior_failures = before.get("consecutive_failures", 0) if before and before["registry_digest"] == revision else 0
        failures = prior_failures + 1 if errors else 0
        if candidates:
            state = "candidate_for_review"
            summary = "Source text matched the task’s search criteria. The evidence standard still requires editorial verification."
            if candidates == sum(r.get("previously_flagged", False) for r in rows):
                summary = "The previously flagged project passage remains available for editorial review. This check found no new matching passage."
        elif errors == len(rows):
            state = "source_unavailable"
            summary = "The registered checks could not establish an answer. The coverage problem and another check are recorded."
        elif errors:
            state = "partial_coverage"
            summary = "Some material was checked. The retrieval or reading limits below leave part of the question open."
        else:
            state = "waiting_for_record"
            summary = "The scoped checks did not locate a passage satisfying the search criteria. The task stays open for recheck."
        if candidates and errors:
            summary += " Some sources could not be fully checked."
        delay = timedelta(days=task["cadence_days"])
        if errors:
            delay = min(delay,timedelta(hours=min(72, 6 * 2**min(failures-1,4))))
        deferred = any(row["status"] == "deferred" for row in rows)
        if deferred:
            delay = min(delay, timedelta(hours=6))
            if all(r["status"] == "deferred" for r in rows):
                summary = "Queued for retry. The run reached its retrieval allowance before it could check this assignment."
        next_due = stamp(now + delay)
        if task.get("review_at") and stamp(now) < task["review_at"] < next_due:
            next_due = task["review_at"]
        count_unresolved = previous_unresolved + int(any(row["status"] != "deferred" for row in rows))
        repeated = candidates and all(r.get("previously_flagged") for r in rows if r["status"] == "candidate")
        escalate = repeated and count_unresolved >= 3
        action = next_action(count_unresolved, candidates, deferred)
        if escalate:
            action += " Review the request draft for missing stages and check for earlier replies."
        ledger["attempts"].append({
            "id": f"{task['id']}-{sequence:04d}", "sequence": sequence, "task_id": task["id"],
            "checked_at":stamp(now),"owner":task["owner"],"status":state,"summary":summary,
            "registry_digest": revision,"consecutive_failures":failures,"unresolved_checks":count_unresolved,
            "search_stage": stage, "next_action": action, "discovery_version": 2,
            "request_status":"private_draft_suggested" if (count_unresolved >= 2 and not candidates) or escalate else "not_sent",
            "next_due":next_due,"sources":rows,"extractor_version":EXTRACTOR_VERSION,**execution_context(),
            **({"funding_scope": task["funding_scope"]} if task.get("funding_scope") else {}),
            **({"deferred_since": (before or {}).get("deferred_since") or stamp(now)} if deferred else {})
        })
    if len(ledger["attempts"]) != len(previous["attempts"]):
        ledger["as_of"] = stamp(now)
    return ledger


# Search aliases supplement the printed and amended names; matches always need period
# and purpose verification, including separate dues and program payments to one payee.
FUNDING_ALIASES = {
    ("county", "2027"): {1: ["County Soil Conservation District"],
               3: ["EAA Chapter 1700", "Experimental Aircraft Association", "Warren County Food Bank"],
               8: ["Warren County Senior Center", "Warren County C.A.R.E.S."],
               10: ["Magness Library"], 11: ["A & L Fair"],
               12: ["Warren County Chamber of Commerce"], 13: ["Warren County Chamber of Commerce"],
               20: ["Rock Island Volunteer Fire Department", "Campaign Volunteer Fire Department"]},
    ("city", "2026"): {1: ["Warren County Chamber of Commerce"], 2: ["Warren County Chamber of Commerce"],
             3: ["Families in Crisis"], 4: ["Magness Memorial Library"], 5: ["Main Street McMinnville"],
             6: ["Warren County Senior Center"], 9: ["Upper Cumberland Human Resource Agency"],
             12: ["Tourism Fund", "Fund 153", "Tourism Development Board"],
             13: ["Homeless of McMinnville Effort"], 15: ["Warren County Food Bank"]},
}


def next_funding_record(line):
    if line.get("closeout"):
        return "A later amendment, correction, reversal or supplemental payment that changes the reviewed closeout."
    facts = line.get("accounting", {})
    stages = [
        ("issued", "The dated posting in the city's sending fund." if line.get("internal_transfer")
         else "The dated payment register entry naming the payee, amount and funding line."),
        ("received", "The matching receipt entry in the tourism fund." if line.get("internal_transfer")
         else "The cleared payment or recipient receipt tied to the payment entry."),
        ("spent", line["use_record"]),
        ("returned", "The governing terms and final statement for any refund or unused money."),
        ("held", "The authorized balance still held and its dated reconciliation."),
    ]
    return next((record for stage, record in stages if not facts.get(stage, {}).get("complete")),
                "The final reconciliation of all receipts, uses, refunds and balances for editorial closeout.")


def funding_line_tasks(registry, cases):
    case = next(c for c in cases["cases"] if c["id"] == "county-community-funding")
    tasks = {task["id"]: task for task in registry["tasks"]}
    sources = {key: {s["id"]: s for s in tasks[key]["sources"]} for key in (
        "trace-baseline-7", "county-charity-filings", "city-community-payments", "city-tourism-tax")}
    groups = [
        ("county", case, [sources["trace-baseline-7"]["county-finance"], sources["county-charity-filings"]["county-clerk"]]),
        ("city", case["city_funding"], [sources["city-community-payments"]["city-accounts"], sources["city-tourism-tax"]["city-board"]]),
    ]
    lines = []
    for jurisdiction, group, official_sources in groups:
        period = group["funding_period"]
        sections_by_recipient = {}
        for entry in group["appropriation_lines"]:
            active = entry.get("amended_recipient", {}).get("name", entry["recipient"])
            sections_by_recipient.setdefault(tuple(name_words(active)), []).append(entry["section"])
        for line in group["appropriation_lines"]:
            number = line["section"]
            names = [line["recipient"]]
            if line.get("amended_recipient"):
                names.append(line["amended_recipient"]["name"])
            payee = names[-1]
            aliases = FUNDING_ALIASES.get((jurisdiction, period["end"][:4]), {})
            names.extend(aliases.get(number, []))
            prefix = "city-" if jurisdiction == "city" else ""
            task_id = f"{prefix}funding-line-{number}-fy{period['end'][:4]}"
            purpose = line.get("amended_recipient", line)["purpose"]
            lines.append({
                "id": task_id, "owner": "Community funding records worker",
                "title": f"{jurisdiction.title()} funding line {number} · {payee}",
                "question": f"Trace this {line['authorized_cents'] / 100:,.2f} dollar authorization for {purpose} "
                            f"from {period['start']} through {period['end']}.",
                "custodian": "City Finance and City Recorder" if jurisdiction == "city" else "County Finance and County Clerk",
                "evidence_standard": "Identify the payer, recipient, fiscal period and purpose. Match dated disbursements, "
                                     "receipts, service and spending records, and the disposition of unused money. "
                                     + line["use_record"],
                "funding_reader_version": 1,
                "funding_scope": {"next_record": next_funding_record(line), "jurisdiction": jurisdiction, "period": period, "section": number,
                                  "recipient": payee, "purpose": purpose, "authorized_cents": line["authorized_cents"]},
                "cadence_days": 7,
                "sources": [dict(s, recipient_names=names, funding_line=True,
                                 shared_sections=sections_by_recipient[tuple(name_words(payee))],
                                 link_terms=list(dict.fromkeys([*s.get("link_terms", []), *names])))
                            for s in official_sources],
            })
    return dict(registry, tasks=lines)


def verify_funding_coverage(cases, ledger, checked):
    case = next(c for c in cases["cases"] if c["id"] == "county-community-funding")
    latest = {a["task_id"]: a for a in ledger["attempts"] if a.get("funding_scope")}
    for prefix, group in [("", case), ("city-", case["city_funding"])]:
        for line in group["appropriation_lines"]:
            period = group["funding_period"]
            key = f"{prefix}funding-line-{line['section']}-fy{period['end'][:4]}"
            row = latest.get(key)
            if not row or row["funding_scope"]["period"] != period or not row["sources"]:
                raise ValueError(f"Missing independent source receipt for {key}")
            if row["status"] != "editor_closed" and (row.get("next_due") or "") <= checked:
                raise ValueError(f"Funding line {key} has no future recheck")


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--directory", type=Path, default=ROOT, help="Directory containing tasks.json and log.json")
    focus = parser.add_mutually_exclusive_group()
    focus.add_argument("--funding-lines", action="store_true", help="Check every due city and county funding line in one bounded source pass")
    focus.add_argument("--task", help="Check one registered assignment if due")
    args = parser.parse_args()
    directory = args.directory
    target = directory / "log.json"
    registry = json.loads((directory / "tasks.json").read_text())
    previous = json.loads(target.read_text()) if target.exists() else {"schema_version":1,"attempts":[]}
    if args.funding_lines:
        cases = json.loads((directory / "cases.json").read_text())
        registry = funding_line_tasks(registry, cases)
    if args.task:
        validate_registry(registry)
        selected = [task for task in registry["tasks"] if task["id"] == args.task]
        if not selected:
            parser.error("Unknown research task")
        registry = dict(registry, tasks=selected)
    now = datetime.now(timezone.utc)
    fetcher = Fetcher()
    result = run(registry, previous, now, fetcher)
    review_closed_tasks(registry, result, now, fetcher)
    if args.funding_lines:
        verify_funding_coverage(cases, result, stamp(now))
    if result != previous:
        with NamedTemporaryFile("w", encoding="utf-8", dir=directory, delete=False) as out:
            json.dump(result, out, indent=2, ensure_ascii=False)
            out.write("\n")
            temp = out.name
        os.chmod(temp, 0o644)
        os.replace(temp, target)
    print(f"Recorded {len(result['attempts'])-len(previous['attempts'])} due attempts; {len(result['attempts'])} retained.")


if __name__ == "__main__":
    main()
