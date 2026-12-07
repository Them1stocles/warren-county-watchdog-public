"""Read predeclared public meeting channels. Persist all evidence and findings in private state only."""

import gzip
import io
import argparse
import hashlib
import importlib.util
import json
import os
import re
import shutil
import subprocess
import tempfile
import sys
import time
from datetime import datetime, timedelta, timezone
from html.parser import HTMLParser
from pathlib import Path
from urllib.error import HTTPError, URLError
from urllib.parse import parse_qs, quote, unquote, urljoin, urlsplit, urlunsplit
from urllib.request import HTTPRedirectHandler, Request, build_opener

ROOT = Path(__file__).resolve().parent
STATE_LIMIT = 12 * 1024 * 1024
ARCHIVE_LIMIT = 240 * 1024 * 1024
MAX_BYTES = 24 * 1024 * 1024
FETCH_LIMIT = 27
MAX_DOCS = 10
MAX_FOLLOWUPS = 18
YEAR = re.compile(r"\b(20\d\d)\b")
DRIVE_ID = re.compile(r"[A-Za-z0-9_-]{20,80}")
BUSINESS = re.compile(
    r"\b(?:contract|ordinance|resolution|purchase|lease|bid|procurement|appropriat\w*|amendment|change order|payment|invoice|refund|disbursement|sale of|budget transfer|expenditure|agreement|quote|check and ach|audit finding|reconciliation|order form|grant award|recusal|recused|public hearing|appointment|annexation|variance|zoning|ordinance|policy revision|material weakness|schedule of findings|receiving report|acceptance certificate|credit memo|warrant number|ach payment|ledger entry|disbursed|invoice paid|purchase order)s?\b",
    re.I,
)
FORMAL = re.compile(
    r"\b(resolution|ordinance|purchase order|contract|project)\s*(?:no\.?\s*|number\s*|#\s*)?([A-Z]{0,4}\d{2,4}[-–/]\d{1,6})\b",
    re.I,
)
AMOUNT = re.compile(r"\$\s*([\d,]+(?:\.\d{2})?)")
ITEM = re.compile(r"^\s*(?:\d+\.[A-Z]\.?(?:\(\d+\))?|[A-Z][.)]|\d{1,2}[.)])\s+", re.I)
STAGES = {
    "proposal": r"\b(propos\w+|bid|quote|recommend\w*|request for)\b",
    "authorization": r"\b(approved|adopted|authorized|motion carried|passed)\b",
    "execution": r"\b(executed|signed agreement|purchase order issued)\b",
    "payment": r"\b(disbursed|paid|check number|ach payment|warrant number)\b",
    "refund": r"\b(refunded|credit memo|refund received)\b",
    "delivery": r"\b(acceptance certificate|signed receiving|receiving report|delivery receipt|work accepted|delivered)\b",
    "disposition": r"\b(rescinded|withdrawn|tabled|deferred|rejected|terminated|repealed|finding corrected|closed by audit)\b",
    "accounting": r"\b(reclassif\w*|miscod\w*|reconcil\w*|budget transfer|fund transfer|overpayment|duplicate payment)\b",
}
STOP = set(
    "would shall county warren amend amendment board meeting approval agenda resolution committee city public school purchase contract minutes regular motion approving consideration recommendation agreement record council first second reading authorizing service services action item executive change order november december october september january february march april june july august notify approved purchase from into date with amount their department reports proposed adopting adopt miscellaneous aldermen mcminnville tennessee appropriation general purpose authorize budget".split()
)


def sha(b):
    return hashlib.sha256(b).hexdigest()


def digest(s):
    return sha(s.encode())[:28]


def clean(s):
    return " ".join(s.split())


def stamp(t):
    return (
        t.astimezone(timezone.utc).isoformat(timespec="seconds").replace("+00:00", "Z")
    )


def empty():
    return {
        "schema_version": 1,
        "revision": 0,
        "indexes": {},
        "documents": {},
        "cases": {},
        "events": [],
        "evidence": [],
    }


class Failure(Exception):
    """An operational category safe to record without exception text."""


class Allow:
    def __init__(self):
        self.drive_ids = set()

    def __call__(self, url):
        try:
            p = urlsplit(url)
            if (
                p.scheme != "https"
                or p.username
                or p.password
                or p.port not in (None, 443)
                or len(url) > 2000
            ):
                return False
            path = unquote(p.path)
            if (
                "%" in path
                or "\\" in path
                or ".." in path.split("/")
                or any(ord(c) < 32 for c in url)
            ):
                return False
            q = parse_qs(p.query)
            if p.hostname in ("www.mcminnvilletn.gov", "www.warrencountytn.gov") or (
                p.hostname == "cms2.revize.com"
                and path.startswith("/revize/mcminnville/")
            ):
                return not p.query or bool(re.fullmatch(r"t=\d{1,20}", p.query))
            if p.hostname == "meeting.boeconnect.net":
                return (
                    url == "https://meeting.boeconnect.net/Public/Organization/3213"
                    or bool(
                        re.fullmatch(
                            r"/Public/(?:Agenda|Minutes|DownloadAgenda)/3213", path
                        )
                        and re.fullmatch(r"meeting=\d{1,9}", p.query)
                    )
                )
            if p.hostname == "drive.google.com" and path.startswith("/drive/folders/"):
                return not q and path.rsplit("/", 1)[-1] in self.drive_ids
            if (
                p.hostname == "drive.usercontent.google.com"
                and path == "/download"
                and set(q) == {"id", "export"}
            ):
                return (
                    q.get("export") == ["download"]
                    and len(q["id"]) == 1
                    and q["id"][0] in self.drive_ids
                )
        except (ValueError, TypeError):
            pass
        return False


class Redirect(HTTPRedirectHandler):
    max_redirections = 3

    def __init__(self, allow):
        self.allow = allow

    def redirect_request(self, req, fp, code, msg, headers, newurl):
        if not self.allow(newurl):
            raise Failure("restricted_redirect")
        return super().redirect_request(req, fp, code, msg, headers, newurl)


class Fetch:
    def __init__(self):
        self.allow = Allow()
        self.opener = build_opener(Redirect(self.allow))
        self.count = 0
        self.last = 0

    def get(self, url):
        if not self.allow(url):
            raise Failure("outside_registry")
        if self.count >= FETCH_LIMIT:
            raise Failure("run_budget")
        self.count += 1
        time.sleep(max(0, 0.7 + self.last - time.monotonic()))
        try:
            req = Request(
                url,
                headers={
                    "User-Agent": "WarrenCountyWatchdog/1.0 (bounded meeting records review)"
                },
            )
            with self.opener.open(req, timeout=13) as res:
                if int(res.headers.get("Content-Length") or 0) > MAX_BYTES:
                    raise Failure("size_limit")
                b = res.read(MAX_BYTES + 1)
                if len(b) > MAX_BYTES:
                    raise Failure("size_limit")
                if not b:
                    raise Failure("empty")
                return b
        except HTTPError as e:
            if e.code in (401, 403, 429):
                raise Failure("restricted_" + str(e.code)) from e
            raise Failure("http_" + str(e.code)) from e
        except (OSError, URLError, ValueError) as e:
            raise Failure("unavailable") from e
        finally:
            self.last = time.monotonic()


class Markup(HTMLParser):
    def __init__(self):
        super().__init__()
        self.links = []
        self.drive = []
        self.blocks = []
        self.line = []
        self.skip = 0
        self.anchor = None

    def endline(self):
        s = clean(" ".join(self.line))
        if s:
            self.blocks.append(s)
        self.line = []

    def handle_starttag(self, t, attrs):
        d = dict(attrs)
        if t in ("script", "style"):
            self.skip += 1
        if self.skip:
            return
        if t == "a":
            self.anchor = [d.get("href") or "", []]
        if d.get("data-tooltip") and DRIVE_ID.fullmatch(d.get("data-id", "")):
            self.drive.append((d["data-id"], d["data-tooltip"]))
        if t in ("tr", "br", "li", "p", "div", "h1", "h2", "h3"):
            self.endline()

    def handle_endtag(self, t):
        if t in ("script", "style"):
            self.skip = max(0, self.skip - 1)
            return
        if t == "a" and self.anchor:
            self.links.append((self.anchor[0], clean(" ".join(self.anchor[1]))))
            self.anchor = None
        if t in ("tr", "li", "p", "div"):
            self.endline()

    def handle_data(self, d):
        if not self.skip:
            self.line.append(d)
            if self.anchor:
                self.anchor[1].append(d)


def html(b):
    if len(b) > 3 * 1024 * 1024:
        raise Failure("html_size_limit")
    p = Markup()
    p.feed(b.decode("utf-8", "replace"))
    p.endline()
    return p


def urlkey(url):
    p = urlsplit(url)
    return urlunsplit(
        p._replace(
            query="" if re.fullmatch(r"t=\d+", p.query) else p.query, fragment=""
        )
    )


def linktime(u, year):
    q = parse_qs(urlsplit(u).query).get("t", [""])[0]
    if re.match(r"^20\d{6}", q):
        return q[:8]
    school = re.search(r"meeting=(\d+)", u)
    if school:
        return school[1].zfill(10)
    for fmt in (
        r"(20\d\d)[\s.-]?(\d\d)[\s.-]?(\d\d)",
        r"(\d\d)[\s.-](\d\d)[\s.-](20\d\d)",
    ):
        m = re.search(fmt, unquote(urlsplit(u).path))
        if m:
            return "".join(m.groups()) if len(m[1]) == 4 else m[3] + m[1] + m[2]
    return ""


def discover(source, net, now):
    if source["role"] == "county_years":
        root = source["url"].rsplit("/", 1)[1]
        net.allow.drive_ids.add(root)
        p = html(net.get(source["url"]))
        matches = []
        for did, label in p.drive:
            if str(now.year) in label and "folder" in label.lower():
                net.allow.drive_ids.add(did)
                folder = "https://drive.google.com/drive/folders/" + did
                for fid, name in html(net.get(folder)).drive:
                    if "pdf" in name.lower():
                        net.allow.drive_ids.add(fid)
                        month = next(
                            (
                                i
                                for i in range(1, 13)
                                if datetime(2000, i, 1).strftime("%B").lower()
                                in name.lower()
                            ),
                            0,
                        )
                        matches.append(
                            (
                                f"{now.year}{month:02}01",
                                "https://drive.usercontent.google.com/download?id="
                                + fid
                                + "&export=download",
                                name,
                            )
                        )
        return sorted(matches, reverse=True)
    p = html(net.get(source["url"]))
    result = {}
    for raw, label in p.links:
        if not raw:
            continue
        u = urljoin(source["url"], raw.strip().replace(" ", "%20")).split("#")[0]
        if not net.allow(u):
            continue
        path = urlsplit(u).path.lower()
        if path.endswith((".pdf", ".docx")) or re.fullmatch(
            r"/public/(agenda|minutes)/3213", path
        ):
            if source["role"] == "procurement" and not re.search(
                r"bid|solicit|rf[pq]|engine|hvac|award|contract|tabulation|quote",
                label + " " + unquote(path),
                re.I,
            ):
                continue
            result.setdefault(
                urlkey(u),
                (
                    linktime(u, now.year),
                    u,
                    clean(label + " " + unquote(path).rsplit("/", 1)[-1])[:180],
                ),
            )
    return sorted(result.values(), key=lambda x: x[0], reverse=True)


def archive_original(archive, body, h):
    if archive is None:
        return "unconfigured"
    archive.mkdir(parents=True, exist_ok=True)
    f = archive / h
    if f.exists():
        return "preserved"
    if (
        sum(p.stat().st_size for p in archive.iterdir() if p.is_file()) + len(body)
        > ARCHIVE_LIMIT
    ):
        return "archive_capacity"
    tmp = archive / (h + ".tmp")
    tmp.write_bytes(body)
    os.replace(tmp, f)
    return "preserved"


def evidence_units(b, url, parser):
    if b.startswith(b"%PDF-"):
        return [("PDF page " + str(i), s) for i, s in enumerate(parser.pdf_pages(b), 1)]
    if urlsplit(url).path.lower().endswith(".docx") and b.startswith(b"PK"):
        return [
            ("Word paragraph " + str(i), s)
            for i, s in enumerate(parser.word_paragraphs(b), 1)
        ]
    if urlsplit(url).hostname == "meeting.boeconnect.net":
        p = html(b)
        rows = [s for s in p.blocks if ITEM.match(s)]
        if not rows:
            raise Failure("no_agenda_items")
        return [("Agenda item " + s.split(" ", 1)[0], s) for s in rows]
    raise Failure("unexpected_format")


def words(s):
    return {x for x in re.findall(r"[a-z]{4,}", s.lower()) if x not in STOP}


HOUSEKEEPING = re.compile(
    r"(?:^|[) .])(adjourn(?:ment)?|roll call|pledge of allegiance|call to order|moment of silence|establish a quorum|approval of (?:the )?agenda)\b",
    re.I,
)


def segments(text, meeting=False):
    lines = [clean(x) for x in text.splitlines() if clean(x)]
    for i, line in enumerate(lines):
        if not BUSINESS.search(line):
            if not (
                meeting
                and ITEM.match(line)
                and len(words(line)) >= 2
                and not HOUSEKEEPING.search(line)
            ):
                continue
        end = i + 1
        while (
            end < len(lines)
            and end < i + 3
            and not ITEM.match(lines[end])
            and not FORMAL.search(lines[end])
            and len(line) < 260
        ):
            line += " " + lines[end]
            end += 1
        if len(line) > 22:
            yield line[:480]


def stage_mentions(s):
    return [k for k, p in STAGES.items() if re.search(p, s, re.I)]


def case_identity(doc_id, locator, line, src):
    formal = FORMAL.search(line)
    if formal:
        ref = formal[1].lower() + " " + formal[2].lower().replace("–", "-")
        return ref, [ref]
    if src["role"] == "procurement":
        if re.search(
            r"(?:request for (?:bids|proposal|quotes)|invitation to bid|notice to bidders|bid tabulation|bid opening|award recommendation)",
            line,
            re.I,
        ):
            return doc_id + "|solicitation", []
        return "", []
    # Financial reports also support existing investigations. Generic chart/table
    # headings on their own cannot open a case.
    if src["role"] == "finance":
        if not re.search(
            r"duplicate payment|material weakness|audit finding|reclassif|overpayment",
            line,
            re.I,
        ):
            return "", []
    heading = ITEM.match(line)
    if heading and len(words(line)) >= 2:
        return doc_id + "|" + locator + "|" + heading[0].strip().lower(), []
    if AMOUNT.search(line) and re.search(
        r"\b(purchase order|disbursed|invoice paid|credit memo|award(?:ed)?|acceptance certificate)\b",
        line,
        re.I,
    ):
        name = " ".join(sorted(words(line))[:6])
        if name:
            return doc_id + "|" + name, []
    return "", []


def put_evidence(st, doc_id, h, raw, locator, line, source, now):
    fingerprint = " ".join(re.findall(r"[\w$.,-]+", line.casefold()))
    ev = digest("|".join((doc_id, h, locator, fingerprint)))
    if ev not in raw:
        raw.add(ev)
        st["evidence"].append(
            {
                "id": ev,
                "document": doc_id,
                "digest": h,
                "locator": locator,
                "excerpt": line,
                "possible_stages": stage_mentions(line),
                "amounts_mentioned": AMOUNT.findall(line)[:6],
            }
        )
    anchor, ids = case_identity(doc_id, locator, line, source)
    if not anchor:
        return None
    key = digest(source["jurisdiction"] + "|" + anchor)
    if key not in st["cases"]:
        st["cases"][key] = {
            "jurisdiction": source["jurisdiction"],
            "identifiers": ids,
            "origin": doc_id,
            "headline": line[:200],
            "opened_at": now,
            "due": now,
            "status": "needs_evidence",
            "checks": 0,
            "observations": [],
        }
    obs = st["cases"][key]["observations"]
    if ev not in obs:
        obs.append(ev)
    return key


def event(st, now, kind, **data):
    st["events"].append(dict(at=now, kind=kind, **data))


def follow(st, now):
    # Search all prior independent document versions by exact reference or several rare
    # descriptive terms. Fuzzy overlaps are proposed links only, never adjudications.
    horizon = stamp(now)
    ev = {r["id"]: r for r in st["evidence"]}
    candidates = sorted(
        (k for k, c in st["cases"].items() if c["due"] <= horizon),
        key=lambda k: (st["cases"][k]["checks"], st["cases"][k]["opened_at"], k),
    )
    for k in candidates[:MAX_FOLLOWUPS]:
        case = st["cases"][k]
        own = case["origin"]
        anchor = words(case["headline"])
        scoped = [
            r
            for r in ev.values()
            if r["document"] != own
            and st["documents"][r["document"]]["jurisdiction"] == case["jurisdiction"]
        ]
        matched = []
        observed = set()
        for r in scoped:
            text = r["excerpt"]
            formal = FORMAL.search(text)
            ref = (
                formal[1].lower() + " " + formal[2].lower().replace("–", "-")
                if formal
                else ""
            )
            terms = words(text)
            common = anchor & terms
            if (ref and ref in case["identifiers"]) or (
                len(common) >= 4
                and len(common) / max(1, min(len(anchor), len(terms))) >= 0.55
            ):
                if len(matched) < 8:
                    matched.append(r["id"])
                    observed.update(r["possible_stages"])
        case["checks"] += 1
        case["due"] = stamp(now + timedelta(days=2 if case["checks"] <= 3 else 7))
        stages = sorted(observed)
        case["next_record"] = (
            "Match the legal award, signed instrument, ledger disbursement or credit, and receiving or inspection record by identifier, date and scope."
        )
        if matched:
            # The evidence can support an editor revisiting a case, never a machine finding.
            case["status"] = "ready_for_comparison"
            case["review_question"] = (
                "Does the matching disposition apply to this exact item and period?"
                if "disposition" in stages
                else "Do the matching records describe the same transaction and stage?"
            )
        event(
            st,
            horizon,
            "research_check",
            case=k,
            records_examined=len(scoped),
            candidate_evidence=matched,
            possible_stages=stages,
            next_due=case["due"],
            status="editor_review" if matched else "waiting_for_record",
        )


TXDATE = re.compile(r"\b(20\d\d-\d\d-\d\d)\b")
PO = re.compile(
    r"\b(?:PO|purchase order)\s*(?:no\.?|number|#)?\s*[:#]?\s*([A-Z0-9-]*\d[A-Z0-9-]*)\b",
    re.I,
)
PROJECT = re.compile(r"\bproject\s*(?:ID|no\.?|#|code)\s*[:#]?\s*([A-Z0-9_-]+)\b", re.I)
FUND = re.compile(r"\bfund\s*(?:ID|no\.?|#|code)?\s*[:#]?\s*(\d+[A-Z-]*)\b", re.I)
VENDOR = re.compile(r"\bvendor\s*(?:ID|no\.?|#|code)\s*[:#]?\s*([A-Z0-9_-]+)\b", re.I)


def screen_register(st, checked):
    """Screen only distinct identified orders with explicit field labels on one row."""
    from decimal import Decimal

    groups = {}
    for ev in st["evidence"]:
        line = ev["excerpt"]
        if re.search(
            r"\b(?:void|cancelled|estimate|quote|refund|credit|reversed)\b", line, re.I
        ):
            continue
        # Keep source boundaries. A flattened packet can contain unrelated rows.
        if len(PO.findall(line)) != 1 or any(
            len(p.findall(line)) != 1 for p in (TXDATE, PROJECT, FUND, VENDOR, AMOUNT)
        ):
            continue
        order = PO.search(line)[1].upper()
        date = TXDATE.search(line)[1]
        try:
            dt = datetime.strptime(date, "%Y-%m-%d")
        except ValueError:
            continue
        amount = Decimal(AMOUNT.search(line)[1].replace(",", ""))
        if not 0 < amount <= 20000:
            continue
        scope = st["documents"][ev["document"]]["jurisdiction"]
        if scope != "city":
            continue
        key = (
            scope,
            PROJECT.search(line)[1].upper(),
            FUND.search(line)[1],
            VENDOR.search(line)[1].upper(),
        )
        groups.setdefault(key, {}).setdefault(
            order, (dt, amount, ev["id"], ev["document"])
        )
    for fields, orders in groups.items():
        for a, left in orders.items():
            for b, right in orders.items():
                if (
                    b <= a
                    or abs((left[0] - right[0]).days) > 30
                    or left[1] + right[1] <= 20000
                ):
                    continue
                key = digest("purchase-control|" + "|".join(fields + (a, b)))
                if key in st["cases"]:
                    continue
                st["cases"][key] = {
                    "jurisdiction": "city",
                    "identifiers": [],
                    "origin": left[3],
                    "headline": "Compare related purchase orders to original scope, authority and exceptions.",
                    "opened_at": checked,
                    "due": checked,
                    "status": "needs_evidence",
                    "checks": 0,
                    "observations": [left[2], right[2]],
                    "rule": "same_vendor_project_fund_distinct_orders_within_30_days",
                    "test_amount": "20000.00",
                    "operative_threshold_verified": False,
                    "alternative": "Separate requirements, phased delivery, emergency, cooperative agreement, or explicit board approval may explain the records.",
                    "needed": "Obtain the rule effective on both order dates, requisitions and scope, all approvals, bid records, invoices and receiving records.",
                }
                event(
                    st,
                    checked,
                    "private_screen",
                    case=key,
                    rule="related_orders_review",
                )


def select_followup_documents(st, available, checked, used):
    """Fetch at most two further officially linked documents for due open questions."""
    chosen = []
    reserved = set(used)
    for case_id, case in sorted(
        st["cases"].items(),
        key=lambda item: (item[1]["checks"], item[1]["opened_at"], item[0]),
    ):
        if case["due"] > checked:
            continue
        origin = st["documents"][case["origin"]]
        terms = words(case["headline"])
        ranked = []
        for src, did, posted, url, label in available:
            if (
                src["jurisdiction"] != case["jurisdiction"]
                or did == case["origin"]
                or did in reserved
            ):
                continue
            if did in st["documents"] and st["documents"][did]["due"] > checked:
                continue
            terms_hit = len(terms & words(label + " " + unquote(urlsplit(url).path)))
            role = src["role"]
            desired = (
                role in ("finance", "procurement") and src["id"] != origin["source"]
            )
            if not (
                desired
                or terms_hit >= 2
                or (src["role"] == "meeting" and "minute" in label.lower())
            ):
                continue
            if (
                posted
                and len(posted) == 8
                and posted[:4].isdigit()
                and int(posted[:4]) < int(checked[:4]) - 1
            ):
                continue
            ranked.append(
                (
                    terms_hit * 4 + (3 if desired else 1),
                    posted,
                    src["id"],
                    did,
                    src,
                    url,
                    label,
                )
            )
        if ranked:
            _, _, _, did, src, url, label = max(ranked, key=lambda r: r[:4])
            reserved.add(did)
            chosen.append((case_id, src, did, url, label))
        if len(chosen) >= 2:
            break
    return chosen


# Specific aliases supplement the editor's search terms. In particular a
# generic reference to an engine or a closing never identifies a public case.
IDENTITY = {
    "engine-award": (
        ("3126e", "engine"),
        ("dump truck", "engine"),
        ("dump-truck", "engine"),
        ("engine", "stowers", "core"),
    ),
    "magness-closing": (
        ("magness", "property"),
        ("magness", "real estate"),
        ("magness", "closing"),
        ("magness", "proceeds"),
    ),
    "school-amendment-outcome": (("my benefits channel", "amendment"),),
    "camera-payment": (("axon", "body camera"), ("2026-32", "axon")),
    "fire-truck-delivery": (
        ("2026-42", "f250"),
        ("2026-42", "ford"),
        ("88762", "ford"),
    ),
}


def relate_published(st, public_cases, public_tasks, checked):
    if not public_cases:
        return
    tasks = {t["id"]: t for t in public_tasks}
    seen = set(st.setdefault("public_case_matches", {}))
    events = st["public_case_matches"]
    for case in public_cases:
        cid = case["id"]
        jurisdiction = (
            "schools"
            if cid.startswith("school-")
            else ("county" if cid.startswith("county-") else "city")
        )
        for tid in case["task_ids"]:
            if tid not in tasks:
                continue
            termsets = IDENTITY.get(tid)
            if termsets is None:
                # Match all registered terms in a single passage. At least one must
                # identify a specific fiscal year, vendor, instrument or amount.
                termsets = [
                    src.get("terms", []) for src in tasks[tid].get("sources", [])
                ]
                termsets = [
                    ts
                    for ts in termsets
                    if len(ts) >= 2
                    and any(re.search(r"20\d\d|\d[,-]\d", term) for term in ts)
                ]
            for r in st["evidence"]:
                obj = st["documents"][r["document"]]
                if obj["jurisdiction"] != jurisdiction:
                    continue
                phrase = r["excerpt"].casefold()
                if not any(
                    all(t.casefold() in phrase for t in group) for group in termsets
                ):
                    continue
                key = digest(cid + "|" + tid + "|" + r["id"])
                if key in seen:
                    continue
                seen.add(key)
                events[key] = {
                    "case_id": cid,
                    "task_id": tid,
                    "evidence_id": r["id"],
                    "observed_at": checked,
                    "status": "private_comparison",
                    "question": "Verify item, period, legal actor and stage against the current case; check for deferred, withdrawn or superseding action.",
                }
                event(
                    st,
                    checked,
                    "possible_public_case_update",
                    case_id=cid,
                    task=tid,
                    evidence=r["id"],
                )


def ocr_pages(data, first, limit):
    if not shutil.which("tesseract") or not shutil.which("pdftoppm"):
        raise Failure("needs_ocr")
    if limit < 1:
        raise Failure("ocr_budget")
    with tempfile.TemporaryDirectory() as folder:
        pdf = Path(folder) / "record.pdf"
        pdf.write_bytes(data)

        def run(args, deadline):
            try:
                return subprocess.run(
                    args,
                    check=True,
                    stdout=subprocess.PIPE,
                    stderr=subprocess.DEVNULL,
                    timeout=deadline,
                ).stdout
            except (
                subprocess.CalledProcessError,
                subprocess.TimeoutExpired,
                OSError,
            ) as exc:
                raise Failure("ocr_unavailable") from exc

        info = run(["pdfinfo", str(pdf)], 8)
        count = re.search(rb"(?m)^Pages:\s+(\d+)", info)
        if not count:
            raise Failure("ocr_unavailable")
        total = int(count[1])
        stop = min(total, first + limit - 1)
        units = []
        for number in range(first, stop + 1):
            out = Path(folder) / "scan"
            run(
                [
                    "pdftoppm",
                    "-f",
                    str(number),
                    "-l",
                    str(number),
                    "-singlefile",
                    "-scale-to",
                    "1500",
                    "-png",
                    str(pdf),
                    str(out),
                ],
                12,
            )
            recognized = run(
                ["tesseract", str(out) + ".png", "stdout", "-l", "eng"], 15
            )
            if len(recognized) > 512000:
                raise Failure("ocr_size_limit")
            units.append(
                (
                    f"PDF page {number} (OCR; verify against image)",
                    recognized.decode("utf-8", "replace"),
                )
            )
        return units, total


def check_document(st, src, did, net, now, parser, archive, raw, ocr_budget):
    doc = st["documents"]
    obj = doc[did]
    url = obj["url"]
    h = ""
    initial = False
    checked = stamp(now)
    try:
        b = net.get(url)
        h = sha(b)
        versions = obj["versions"]
        if not versions or h != versions[-1]["sha256"]:
            arch = archive_original(archive, b, h)
            if versions and h in [v["sha256"] for v in versions]:
                event(st, checked, "earlier_bytes_reappeared", document=did, digest=h)
            versions.append(
                {
                    "sha256": h,
                    "fetched_at": checked,
                    "bytes": len(b),
                    "archive": arch,
                    "locator_count": 0,
                    "cursor": 0,
                }
            )
            initial = True
        ver = versions[-1]
        if archive is not None and ver["archive"] != "preserved" and not initial:
            ver["archive"] = archive_original(archive, b, h)
        if ver.get("complete"):
            obj.update(
                status="unchanged",
                due=stamp(now + timedelta(days=2)),
                last_checked=checked,
                failures=0,
            )
            event(
                st,
                checked,
                "document_check",
                document=did,
                status="unchanged",
                digest=h,
            )
            return
        ocr = False
        try:
            units = evidence_units(b, url, parser)
            ver["locator_count"] = len(units)
        except parser.CheckFailure as exc:
            if not b.startswith(b"%PDF-") or exc.status != "unreadable":
                raise
            first_page = ver.get("ocr_next_page", 1)
            units, total = ocr_pages(b, first_page, min(2, ocr_budget[0]))
            ocr_budget[0] -= len(units)
            ocr = True
            ver["locator_count"] = total
            if not any(t.strip() for _, t in units):
                ver["image_review_needed"] = True
        observed = set()
        seen_text = set()
        batch = []
        for loc, t in units:
            for line in segments(t, src["role"] in ("meeting", "county_years")):
                norm = clean(line.casefold())
                if norm in seen_text:
                    continue
                seen_text.add(norm)
                batch.append((loc, line))
        start = ver["cursor"]
        # A large packet is paged across runs without discarding unexamined items.
        for loc, line in batch[start : start + 20]:
            candidate = put_evidence(st, did, h, raw, loc, line, src, checked)
            if candidate:
                observed.add(candidate)
        ver["cursor"] = min(len(batch), start + 20)
        ver["complete"] = ver["cursor"] == len(batch)
        if ocr and ver["complete"]:
            ver["ocr_next_page"] = first_page + len(units)
            ver["complete"] = ver["ocr_next_page"] > total
            ver["cursor"] = 0
        meaningful = digest("\n".join(sorted(seen_text)))
        ver["meaningful_digest"] = meaningful
        same = (
            not ocr
            and initial
            and len(versions) > 1
            and meaningful == versions[-2].get("meaningful_digest")
        )
        # A layout or metadata revision preserves the evidence but should not open
        # a lead for an unchanged procurement clause.
        obj.update(
            status=(
                "layout_or_metadata"
                if same
                else ("checked" if ver["complete"] else "more_items")
            ),
            due=stamp(now + timedelta(hours=48 if ver["complete"] else 4)),
            last_checked=checked,
            failures=0,
        )
        event(
            st,
            checked,
            "document_check",
            document=did,
            digest=h,
            status=obj["status"],
            candidate_count=len(observed),
            archive=ver["archive"],
        )
    except (Failure, parser.CheckFailure) as exc:
        reason = exc.status if isinstance(exc, parser.CheckFailure) else str(exc)
        obj.update(status=reason, last_checked=checked, failures=obj["failures"] + 1)
        obj["due"] = stamp(
            now + timedelta(hours=min(7 * 24, 6 * 2 ** min(5, obj["failures"] - 1)))
        )
        event(
            st,
            checked,
            "document_check",
            document=did,
            status=reason,
            digest=h or None,
            next_due=obj["due"],
        )


def review(
    st, now, net, parser, archive=None, registry=None, public_cases=(), public_tasks=()
):
    ocr_budget = [2]
    checked = stamp(now)
    registry = registry or json.loads((ROOT / "sources.json").read_text())["sources"]
    doc = st["documents"]
    raw = {r["id"] for r in st["evidence"]}
    due = []
    available = []
    for src in registry:
        record = st["indexes"].setdefault(src["id"], {"seen": {}, "url": src["url"]})
        try:
            rows = discover(src, net, now)
            first = "last_ok" not in record
            if not rows:
                raise Failure("no_documents_listed")
            # Baseline inventories are stable document IDs, not evidence that historic
            # files were inspected. Start with the latest three, then ingest new links.
            seen = record["seen"]
            known = {digest(urlkey(u)) for _, u, _ in rows}
            for i, (posted, url, label) in enumerate(rows):
                did = digest(urlkey(url))
                prior = seen.get(did)
                if i < 25:
                    available.append((src, did, posted, url, label))
                if prior is None:
                    if not first or i < 3:
                        doc.setdefault(
                            did,
                            {
                                "url": url,
                                "title": label,
                                "source": src["id"],
                                "jurisdiction": src["jurisdiction"],
                                "due": checked,
                                "failures": 0,
                                "versions": [],
                            },
                        )
                    seen[did] = posted
                elif posted != prior:
                    seen[did] = posted
                    obj = doc.setdefault(
                        did,
                        {
                            "title": label,
                            "source": src["id"],
                            "jurisdiction": src["jurisdiction"],
                            "failures": 0,
                            "versions": [],
                        },
                    )
                    obj.update(url=url, due=checked)
                if did in doc and doc[did]["due"] <= checked:
                    due.append((i, src, did))
            old = set(seen) - known
            if old != set(record.get("unlisted", [])):
                event(
                    st,
                    checked,
                    "index_listing_change",
                    source=src["id"],
                    previously_listed_count=len(old),
                )
            record.update(
                unlisted=sorted(old),
                last_ok=checked,
                status="checked",
                published_links=len(rows),
            )
        except Failure as exc:
            record["status"] = str(exc)
        record["last_checked"] = checked
        event(st, checked, "source_check", source=src["id"], status=record["status"])
    # Retain prior official URLs through index redesigns and transient link removals.
    queued = {v[2] for v in due}
    srcs = {s["id"]: s for s in registry}
    for did, obj in doc.items():
        if did not in queued and obj["due"] <= checked and obj["source"] in srcs:
            due.append((999, srcs[obj["source"]], did))
    due.sort(
        key=lambda entry: (
            0 if not doc[entry[2]].get("last_checked") else 1,
            doc[entry[2]].get("last_checked", ""),
            entry[0],
            entry[1]["id"],
        )
    )
    used = set()
    for _, src, did in due:
        if len(used) >= MAX_DOCS or net.count >= FETCH_LIMIT:
            break
        if did in used:
            continue
        used.add(did)
        check_document(st, src, did, net, now, parser, archive, raw, ocr_budget)
    for case_id, src, did, url, label in select_followup_documents(
        st, available, checked, used
    ):
        if net.count >= FETCH_LIMIT:
            break
        used.add(did)
        doc.setdefault(
            did,
            {
                "url": url,
                "title": label,
                "source": src["id"],
                "jurisdiction": src["jurisdiction"],
                "due": checked,
                "failures": 0,
                "versions": [],
            },
        )
        check_document(st, src, did, net, now, parser, archive, raw, ocr_budget)
        event(
            st,
            checked,
            "followup_retrieval",
            case=case_id,
            document=did,
            status=doc[did]["status"],
        )
    relate_published(st, public_cases, public_tasks, checked)
    screen_register(st, checked)
    follow(st, now)
    st["revision"] += 1
    st["as_of"] = checked
    return st


HISTORY_LIMIT = 128 * 1024 * 1024
SEGMENT_LIMIT = 256 * 1024
ROLL_ROWS = 420
TAIL_ROWS = 120
HISTORY_KINDS = ("events", "evidence", "public_case_matches")


def encoded(value):
    return json.dumps(value, separators=(",", ":"), ensure_ascii=False).encode()


def history_path(state_path, signature):
    if not re.fullmatch("[0-9a-f]{64}", signature):
        raise Failure("history_reference")
    return state_path.parent / "history" / (signature + ".json.gz")


def load_private_state(path):
    if not path.exists():
        return empty()
    if path.stat().st_size > STATE_LIMIT:
        raise Failure("state_capacity")
    st = json.loads(path.read_bytes())
    if st.get("schema_version") != 1:
        raise Failure("schema")
    groups = {k: [] for k in HISTORY_KINDS}
    history_used = 0
    for entry in st.get("history_segments", []):
        kind = entry["kind"]
        size = entry["raw_bytes"]
        signature = entry["sha256"]
        if kind not in groups or not 0 < size <= SEGMENT_LIMIT:
            raise Failure("history_header")
        history_used += size
        if history_used > HISTORY_LIMIT:
            raise Failure("history_capacity")
        chunk = history_path(path, signature)
        if chunk.is_symlink() or chunk.stat().st_size > SEGMENT_LIMIT + 2048:
            raise Failure("history_size")
        packed = chunk.read_bytes()
        if sha(packed) != signature:
            raise Failure("history_digest")
        with gzip.GzipFile(fileobj=io.BytesIO(packed)) as handle:
            raw = handle.read(size + 1)
        if len(raw) != size:
            raise Failure("history_size")
        rows = json.loads(raw)
        if not isinstance(rows, list) or len(rows) != entry["rows"]:
            raise Failure("history_count")
        groups[kind].extend(rows)
    for kind, rows in groups.items():
        if kind == "public_case_matches":
            archived = dict(rows)
            tail = st.get(kind, {})
            if len(archived) != len(rows) or any(k in tail for k in archived):
                raise Failure("history_overlap")
            archived.update(tail)
            st[kind] = archived
        else:
            st[kind] = rows + st[kind]
    return st


def save_private_state(path, st, archive=None):
    path.parent.mkdir(parents=True, exist_ok=True)
    out = dict(st)
    entries = list(st.get("history_segments", []))
    historic = {
        k: sum(e["rows"] for e in entries if e["kind"] == k) for k in HISTORY_KINDS
    }
    raw_bytes = sum(e["raw_bytes"] for e in entries)
    for kind in HISTORY_KINDS:
        all_rows = (
            list(st.get(kind, {}).items())
            if kind == "public_case_matches"
            else st[kind]
        )
        start = historic[kind]
        if start > len(all_rows):
            raise Failure("history_prefix")
        if len(all_rows) - start >= ROLL_ROWS:
            end = len(all_rows) - TAIL_ROWS
            while start < end:
                count = min(128, end - start)
                raw = encoded(all_rows[start : start + count])
                while len(raw) > SEGMENT_LIMIT and count > 1:
                    count //= 2
                    raw = encoded(all_rows[start : start + count])
                if len(raw) > SEGMENT_LIMIT or raw_bytes + len(raw) > HISTORY_LIMIT:
                    raise Failure("history_capacity")
                packed = gzip.compress(raw, mtime=0)
                signature = sha(packed)
                target = history_path(path, signature)
                target.parent.mkdir(parents=True, exist_ok=True)
                if target.exists():
                    if sha(target.read_bytes()) != signature:
                        raise Failure("history_digest")
                else:
                    temp = target.with_suffix(".tmp")
                    temp.write_bytes(packed)
                    os.replace(temp, target)
                entries.append(
                    {
                        "kind": kind,
                        "rows": count,
                        "raw_bytes": len(raw),
                        "packed_bytes": len(packed),
                        "sha256": signature,
                    }
                )
                raw_bytes += len(raw)
                start += count
        out[kind] = (
            dict(all_rows[start:])
            if kind == "public_case_matches"
            else all_rows[start:]
        )
    out["history_segments"] = entries
    archive_used = (
        sum(p.stat().st_size for p in archive.iterdir() if p.is_file())
        if archive and archive.exists()
        else 0
    )
    active_bytes = len(encoded(out)) + 1024
    capacity = {
        "active_remaining_at_least": max(0, STATE_LIMIT - active_bytes),
        "history_remaining_raw_bytes": HISTORY_LIMIT - raw_bytes,
        "original_remaining_bytes": max(0, ARCHIVE_LIMIT - archive_used),
        "active_limit_bytes": STATE_LIMIT,
        "history_limit_raw_bytes": HISTORY_LIMIT,
        "original_limit_bytes": ARCHIVE_LIMIT,
    }
    pressure = (
        active_bytes >= 0.8 * STATE_LIMIT
        or raw_bytes >= 0.8 * HISTORY_LIMIT
        or archive_used >= 0.8 * ARCHIVE_LIMIT
    )
    capacity["action"] = (
        "extend_or_migrate_private_storage" if pressure else "within_limits"
    )
    out["capacity"] = capacity
    data = encoded(out)
    if len(data) > STATE_LIMIT:
        raise Failure("state_capacity")
    tmp = path.with_suffix(".tmp")
    tmp.write_bytes(data)
    os.replace(tmp, path)
    return pressure


def main():
    os.umask(0o077)
    ap = argparse.ArgumentParser()
    ap.add_argument("--reader", type=Path, required=True)
    ap.add_argument("--state", type=Path, required=True)
    ap.add_argument("--archive", type=Path)
    args = ap.parse_args()
    st = load_private_state(args.state)
    loader = importlib.util.spec_from_file_location(
        "bounded_records_reader", args.reader
    )
    parser = importlib.util.module_from_spec(loader)
    loader.loader.exec_module(parser)
    records_root = args.reader.parent
    public_cases = json.loads((records_root / "cases.json").read_text())["cases"]
    public_tasks = json.loads((records_root / "tasks.json").read_text())["tasks"]
    review(
        st,
        datetime.now(timezone.utc),
        Fetch(),
        parser,
        args.archive,
        public_cases=public_cases,
        public_tasks=public_tasks,
    )
    pressure = save_private_state(args.state, st, args.archive)
    if pressure:
        print("::warning::Private source storage needs operator attention.")
    print("Scheduled source review completed.")


if __name__ == "__main__":
    try:
        main()
    except Exception:
        print("Scheduled source review requires operator attention.", file=sys.stderr)
        sys.exit(1)
