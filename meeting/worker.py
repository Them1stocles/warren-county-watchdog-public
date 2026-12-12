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
from zoneinfo import ZoneInfo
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
SEAT_ACTION = re.compile(r"\b(?:(?:re)?appoint(?:ed|ing|ment|ments)?|nominat(?:e|ed|ion|ions)|nominees?|fill(?:ing)? (?:a |the )?vacanc(?:y|ies)|term expir\w*)\b", re.I)
PUBLIC_BODY = re.compile(r"\b(?:planning commission|industrial development board|public utilities board|board of public utilities|utility district|board of zoning appeals|MES board|IDB)\b", re.I)


def appointment_passage(text):
    return bool(SEAT_ACTION.search(text) and PUBLIC_BODY.search(text))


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
        self.link_rows = []
        self.active_row = None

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
        if t == "tr":
            self.active_row = []
        if t in ("iframe", "video", "audio", "track") and d.get("src"):
            pair = (d["src"], d.get("kind") or t)
            self.links.append(pair)
            if self.active_row is not None:
                self.active_row.append(pair)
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
            pair = (self.anchor[0], clean(" ".join(self.anchor[1])))
            self.links.append(pair)
            if self.active_row is not None:
                self.active_row.append(pair)
            self.anchor = None
        if t == "tr" and self.active_row is not None:
            self.link_rows.append(self.active_row)
            self.active_row = None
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


def media_reference(url, label, allowed):
    try:
        p = urlsplit(url)
    except ValueError:
        return None
    if p.scheme != "https" or p.username or p.password:
        return None
    host = p.hostname
    path = p.path
    if host in (
        "www.youtube.com",
        "youtube.com",
        "www.youtube-nocookie.com",
        "youtu.be",
    ):
        video = (
            (parse_qs(p.query).get("v") or [""])[0]
            if path == "/watch"
            else path.split("/")[-1]
        )
        if re.fullmatch(r"[\w-]{11}", video):
            return ("recording", "https://www.youtube.com/watch?v=" + video)
    if not allowed(url):
        return None
    if (
        path.lower().endswith((".vtt", ".srt"))
        or re.search(r"transcript|caption", label, re.I)
        and path.lower().endswith((".txt", ".pdf"))
    ):
        return ("transcript", url)
    if path.lower().endswith((".mp4", ".webm", ".mp3", ".m4a")):
        return ("recording", url)
    return None


def collect_media(parsed, base, allowed):
    out = []
    known = set()
    rows = parsed.link_rows + [(raw,) for raw in parsed.links]
    for row in rows:
        public = []
        media = []
        for raw, label in row:
            target = urljoin(base, raw.strip().replace(" ", "%20")).split("#")[0]
            ref = media_reference(target, label, allowed)
            if ref:
                media.append(ref)
            elif allowed(target) and (
                urlsplit(target).path.lower().endswith((".pdf", ".docx"))
                or "/Public/Agenda/" in target
                or "/Public/Minutes/" in target
            ):
                public.append(digest(urlkey(target)))
        for kind, target in media:
            if target in known:
                continue
            known.add(target)
            out.append(
                {
                    "kind": kind,
                    "url": target,
                    "posted_at": base,
                    "same_row_documents": public[:8],
                }
            )
            if len(out) >= 48:
                return out
    return out


CUE = re.compile(
    r"((?:\d{1,3}:)?\d{2}:\d{2}[.,]\d{3})\s*-->\s*((?:\d{1,3}:)?\d{2}:\d{2}[.,]\d{3})"
)


def transcript_units(body, url, parser):
    if body.startswith(b"%PDF-"):
        return [
            ("Transcript PDF page " + str(i), p)
            for i, p in enumerate(parser.pdf_pages(body), 1)
        ]
    if len(body) > 2 * 1024 * 1024:
        raise Failure("transcript_size")
    text = body.decode("utf-8-sig", "strict")
    if "<html" in text[:512].lower():
        raise Failure("unexpected_transcript")
    rows = []
    for block in re.split(r"\r?\n\s*\n", text):
        cue = CUE.search(block)
        if cue:
            speech = re.sub(
                r"<v(?:\.[^ >]+)?\s+([^>]{1,80})>", r"\1: ", block[cue.end() :]
            )
            speech = clean(re.sub(r"<[^>]{1,100}>", " ", speech))
            rows.append(("Recording " + cue[1] + "–" + cue[2], speech))
    if rows:
        return rows[:4000]
    if urlsplit(url).path.lower().endswith(".txt"):
        return [
            ("Transcript line " + str(i), clean(line))
            for i, line in enumerate(text.splitlines()[:4000], 1)
            if line.strip()
        ]
    raise Failure("no_timestamped_captions")


def discover(source, net, now):
    if source["role"] == "county_years":
        root = source["url"].rsplit("/", 1)[1]
        year = now.astimezone(ZoneInfo("America/Chicago")).year
        parent = source["official_folder"]
        base = "https://drive.google.com/drive/folders/"
        authority_bytes = net.get(source["authority"])
        # Confirm the labeled official link, pinned parent and minutes child on
        # every check. An unrelated link elsewhere on the same page is insufficient.
        parents = {
            url.split("?", 1)[0] for url, title in html(authority_bytes).links
            if clean(title).casefold() == "county commission court docket/minutes"
        }
        if parents != {base + parent}:
            raise Failure("county_authority_changed")
        net.allow.drive_ids.add(parent)
        parent_bytes = net.get(base + parent)
        children = {
            did for did, name in html(parent_bytes).drive
            if re.fullmatch(r"full court\s*-\s*commission minutes\s*-\s*july 2024 to present(?: shared)? folder", clean(name), re.I)
        }
        if children != {root}:
            raise Failure("county_minutes_path_changed")
        net.allow.drive_ids.add(root)
        root_bytes = net.get(source["url"])
        years = {did for did, label in html(root_bytes).drive
                 if re.fullmatch(fr"{year} full court(?: shared)? folder", clean(label), re.I)}
        if len(years) != 1:
            raise Failure("county_year_unverified")
        year_id = years.pop()
        net.allow.drive_ids.add(year_id)
        year_bytes = net.get(base + year_id)
        source["county_provenance"] = {
            "year": year,
            "path": [source["authority"], base + parent, source["url"], base + year_id],
            "sha256": [sha(body) for body in (authority_bytes, parent_bytes, root_bytes, year_bytes)],
        }
        matches = []
        for fid, name in html(year_bytes).drive:
            if "pdf" in name.lower():
                net.allow.drive_ids.add(fid)
                month = next((i for i in range(1, 13)
                              if datetime(2000, i, 1).strftime("%B").lower() in name.lower()), 0)
                matches.append((f"{year}{month:02}01",
                                "https://drive.usercontent.google.com/download?id=" + fid + "&export=download",
                                name))
        return sorted(matches, reverse=True)
    p = html(net.get(source["url"]))
    source["official_media"] = collect_media(p, source["url"], net.allow)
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
        if PO.search(line):
            yield line[:480]
            continue
        if not BUSINESS.search(line) and not COMMIT.search(line) and not appointment_passage(line):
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
    commitment = promise(line)
    if (
        src["role"] in ("meeting", "county_years")
        and commitment
        and commitment["speaker"] != "unknown"
        and len(words(commitment["action"])) >= 2
    ):
        return (
            doc_id
            + "|"
            + locator
            + "|commitment|"
            + commitment["speaker"].lower()
            + "|"
            + " ".join(sorted(words(commitment["action"]))[:5]),
            [],
        )
    heading = ITEM.match(line)
    if heading and len(words(line)) >= 2:
        return doc_id + "|" + locator + "|" + heading[0].strip().lower(), []
    if src["role"] in ("meeting", "county_years") and appointment_passage(line):
        description = re.sub(r"\s+", " ", line.casefold()).strip()
        return doc_id + "|" + locator + "|seat|" + digest(description), []
    if AMOUNT.search(line) and re.search(
        r"\b(purchase order|disbursed|invoice paid|credit memo|award(?:ed)?|acceptance certificate)\b",
        line,
        re.I,
    ):
        name = " ".join(sorted(words(line))[:6])
        if name:
            return doc_id + "|" + name, []
    return "", []


def put_evidence(
    st, doc_id, h, raw, locator, line, source, now, single_order_row=False, section=None
):
    fingerprint = " ".join(re.findall(r"[\w$.,-]+", line.casefold()))
    ev = digest(
        "|".join((doc_id, h, locator, fingerprint))
        + ("|order-row-v1" if single_order_row else "")
        + ("|section:" + section if section else "")
    )
    if ev not in raw:
        raw.add(ev)
        st["evidence"].append(
            {
                "id": ev,
                "document": doc_id,
                "digest": h,
                "locator": locator,
                "excerpt": line,
                **({"section": section} if section else {}),
                **({"single_order_row": True} if single_order_row else {}),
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
        seat_check = appointment_passage(case["headline"])
        if seat_check:
            case["next_record"] = "Identify the seat, dated rule, vacancy notice, nominee list, formal action and term record. Compare the agenda with the adopted minutes."
        if matched:
            # The evidence can support an editor revisiting a case, never a machine finding.
            case["status"] = "ready_for_comparison"
            case["review_question"] = (
                "Does the matching disposition apply to this exact item and period?"
                if "disposition" in stages
                else "Do the matching records describe the same transaction and stage?"
            )
            if seat_check:
                case["review_question"] = "Do these dated records identify the same seat, term, action and appointing authority?"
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


# National, or explicitly citywide, namespaces reduce accidental matches between
# vendor catalog numbers. Broad class/family codes cannot identify like goods.
COMMODITY = re.compile(
    r"\b(UNSPSC|NIGP|(?:city(?:wide)?|municipal)\s+(?:commodity|service|item)\s+code)"
    r"\s*(?:code\s*)?[:#]?\s*([A-Z0-9][A-Z0-9._-]{1,31})\b",
    re.I,
)
REVIEW_AMOUNT = re.compile(
    r"\b(?:void(?:ed)?|cancel(?:ed|led)|credit(?:ed)?|refund(?:ed)?|revers(?:al|ed)|returned|discount|net of)\b|"
    r"(?:[-−(]\s*\$|\$\s*[-−(])",
    re.I,
)
PROVISIONAL = re.compile(
    r"\b(?:quote|estimate|proposed|draft|amended amount pending)\b", re.I
)
ORDER_AMOUNT = re.compile(r"\$\s*((?:\d{1,3}(?:,\d{3})+|\d+)(?:\.\d{2})?)(?![\d,\.])")


def commodity_key(line):
    matches = COMMODITY.findall(line)
    if len(matches) != 1:
        return None
    namespace, value = matches[0]
    namespace = namespace.upper()
    value = value.upper()
    if namespace == "UNSPSC":
        return (
            "UNSPSC:" + value
            if re.fullmatch(r"\d{8}", value) and not value.endswith("00")
            else None
        )
    if namespace == "NIGP":
        normalized = value.replace("-", "")
        return (
            "NIGP:" + normalized
            if re.fullmatch(r"\d{3}-?\d{2}", value) and not normalized.endswith("00")
            else None
        )
    if value in {
        "NONE",
        "OTHER",
        "VARIOUS",
        "MISC",
        "MISCELLANEOUS",
        "UNKNOWN",
        "TBD",
        "NA",
        "GENERAL",
        "SERVICES",
        "SUPPLIES",
        "N/A",
    }:
        return None
    if not re.fullmatch(r"[A-Z0-9]+(?:[-_.][A-Z0-9]+)*", value):
        return None
    # An item number and a service code need not share a municipal namespace.
    return "CITY:" + namespace.split()[-2] + ":" + value


def opening_boundary(end):
    """The trailing window is (the prior year's same calendar date, end]."""
    try:
        return end.replace(year=end.year - 1)
    except ValueError:
        return end.replace(year=end.year - 1, day=28)


def screen_case(st, checked, key, rule, text, observations, details):
    # For repeated overlapping windows, retain one docket and record revisions.
    signature = digest(
        json.dumps(details, sort_keys=True) + "|" + ",".join(sorted(observations))
    )
    case = st["cases"].get(key)
    if case and case.get("screen_digest") == signature:
        return
    if case is None:
        case = {
            "jurisdiction": "city",
            "identifiers": [],
            "origin": observations[next(iter(observations))],
            "opened_at": checked,
            "checks": 0,
            "observations": [],
            "rule": rule,
        }
        st["cases"][key] = case
    previous = set(case.get("current_screen_receipts", []))
    current = set(observations)
    case["current_screen_receipts"] = sorted(current)
    case.update(
        headline=text,
        status="needs_evidence",
        due=checked,
        screen_digest=signature,
        screen_details=details,
    )
    case["observations"] = list(
        dict.fromkeys(case["observations"] + list(observations))
    )
    added = sorted(current - previous)
    removed = sorted(previous - current)
    for offset in range(0, max(1, len(added), len(removed)), 128):
        event(
            st,
            checked,
            "private_screen",
            case=key,
            rule=rule,
            screen_digest=signature,
            details=details,
            added_receipts=added[offset : offset + 128],
            removed_receipts=removed[offset : offset + 128],
        )


def screen_recurring(st, checked):
    """Aggregate attributable source rows in O(n log n); never infer why orders were placed."""
    from decimal import Decimal

    orders = {}
    departments = re.compile(
        r"\bdepartment\s+(?:ID|code|number)\s*[:#]?\s*([A-Z0-9_-]+)\b", re.I
    )
    for ev in st["evidence"]:
        if (
            not ev.get("single_order_row")
            or st["documents"][ev["document"]]["jurisdiction"] != "city"
        ):
            continue
        text = ev["excerpt"]
        ids = PO.findall(text)
        if not ids or PROVISIONAL.search(text):
            continue
        if len(ids) > 1 and not (COMMODITY.search(text) or REVIEW_AMOUNT.search(text)):
            continue
        for number in {token.upper() for token in ids}:
            order = orders.setdefault(
                number,
                {
                    "identities": set(),
                    "receipts": {},
                    "concerns": set(),
                    "departments": set(),
                    "funds": set(),
                },
            )
            if len(ids) > 1:
                order["concerns"].add(
                    "the row refers to multiple orders; allocate the amount before counting"
                )
                order["receipts"][ev["id"]] = ev["document"]
        if len(ids) > 1:
            continue
        if REVIEW_AMOUNT.search(text):
            order["concerns"].add(
                "credit, reversal, correction or negative amount requires ledger reconciliation"
            )
        else:
            code = commodity_key(text)
            if not code:
                if len(COMMODITY.findall(text)) > 1:
                    order["concerns"].add(
                        "multiple commodity identifiers require line-level allocation"
                    )
                    order["receipts"][ev["id"]] = ev["document"]
                continue
            order["departments"].update(departments.findall(text.upper()))
            order["funds"].update(FUND.findall(text.upper()))
            dates = TXDATE.findall(text)
            amounts = ORDER_AMOUNT.findall(text)
            vendors = VENDOR.findall(text)
            if (
                len(dates) != 1
                or len(amounts) != 1
                or text.count("$") != 1
                or len(vendors) != 1
                or vendors[0].upper()
                in {"NA", "N", "UNKNOWN", "TBD", "NONE", "VARIOUS"}
            ):
                order["concerns"].add(
                    "order identity, date, vendor or amount is ambiguous"
                )
            else:
                try:
                    day = datetime.strptime(dates[0], "%Y-%m-%d").date()
                except ValueError:
                    day = None
                if day is None:
                    order["concerns"].add("order date is ambiguous")
                else:
                    cents = int(Decimal(amounts[0].replace(",", "")) * 100)
                    if cents > 0:
                        order["identities"].add((code, day, cents, vendors[0].upper()))
                    else:
                        order["concerns"].add(
                            "a zero order amount requires reconciliation"
                        )
        order["receipts"][ev["id"]] = ev["document"]

    groups = {}
    exclusions = {}
    for number, o in orders.items():
        if len(o["identities"]) > 1:
            o["concerns"].add("the same order number has conflicting line details")
        if len(o["departments"]) > 1 or len(o["funds"]) > 1:
            o["concerns"].add(
                "the order appears in multiple funds or departments; reconcile allocations"
            )
        if o["concerns"]:
            for identity in o["identities"]:
                exclusions.setdefault(identity[0], set()).add(
                    digest("city-order-identity|" + number)
                )
            screen_case(
                st,
                checked,
                digest("city-order-identity|" + number),
                "order_identity_review",
                "Reconcile a purchase order before including it in recurring spending.",
                o["receipts"],
                {"order": number, "reasons": sorted(o["concerns"])},
            )
        elif len(o["identities"]) == 1:
            code, day, cents, _ = next(iter(o["identities"]))
            groups.setdefault(code, []).append((day, number, cents, o["receipts"]))
    # Reassess existing screens when a newly seen credit excludes a previous order.
    for case in list(st["cases"].values()):
        if case.get("rule") == "like_purchases_trailing_12_months":
            groups.setdefault(case["screen_details"]["code"], [])
    for code, rows in groups.items():
        rows.sort(key=lambda r: (r[0], r[1]))
        first = 0
        running = 0
        highest = 0
        peak_end = None
        covered = [0] * (len(rows) + 1)
        for i, (day, _, cents, _) in enumerate(rows):
            running += cents
            cutoff = opening_boundary(day)
            while rows[first][0] <= cutoff:
                running -= rows[first][2]
                first += 1
            if i - first >= 1 and running > 2000000:
                covered[first] += 1
                covered[i + 1] -= 1
                if running > highest:
                    highest = running
                    peak_end = day
        key = digest("city-recurring|" + code)
        if not highest and key not in st["cases"]:
            continue
        receipts = {}
        active = 0
        ids = []
        for i, (_, number, _, citations) in enumerate(rows):
            active += covered[i]
            if active:
                receipts.update(citations)
                ids.append(number)
        details = {
            "code": code,
            "qualifying_orders": len(ids),
            "peak_window_order_total_cents": highest,
            "peak_window_end": peak_end.isoformat() if peak_end else None,
            "excluded_review_count": len(exclusions.get(code, ())),
            "sample_excluded_reviews": sorted(exclusions.get(code, ()))[:8],
            "meaning": "Identified order amounts. Verify commodity scope, effective rule, exemptions, amendments and board authorization; obtain payment and acceptance separately.",
        }
        screen_case(
            st,
            checked,
            key,
            "like_purchases_trailing_12_months",
            (
                "Check board authorization for recurring purchases of like items or services."
                if highest
                else "Earlier recurring-order total needs reconciliation after further records."
            ),
            receipts,
            details,
        )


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
    vision = (sys.platform == "darwin" and not shutil.which("tesseract")
              and Path("/usr/bin/swift").is_file() and (ROOT/"vision.swift").is_file())
    if (not vision and not shutil.which("tesseract")) or not shutil.which("pdftoppm"):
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
                ["/usr/bin/swift", str(ROOT/"vision.swift"), str(out)+".png"] if vision else
                ["tesseract", str(out) + ".png", "stdout", "-l", "eng"], 15
            )
            if not recognized.strip():
                raise Failure("ocr_unavailable")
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
        if (
            urlsplit(url).hostname == "meeting.boeconnect.net"
            and len(b) <= 3 * 1024 * 1024
            and not b.startswith(b"%PDF-")
        ):
            media = collect_media(html(b), url, net.allow)
            if media:
                obj["media"] = media[:6]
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
        if not ver.get("decision_sources_v1"):
            ver.update(
                complete=False, cursor=0, ocr_next_page=1, decision_sources_v1=True
            )
        if not ver.get("physical_rows_v1"):
            ver.update(complete=False, cursor=0, ocr_next_page=1, physical_rows_v1=True)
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
            section = record_section(t, obj)
            exact_rows = {clean(row) for row in t.splitlines() if PO.search(row)}
            for line in segments(t, src["role"] in ("meeting", "county_years")):
                norm = clean(line.casefold())
                if norm in seen_text:
                    continue
                seen_text.add(norm)
                batch.append(
                    (loc, line, line in exact_rows and "OCR" not in loc, section)
                )
        start = ver["cursor"]
        # A large packet is paged across runs without discarding unexamined items.
        for loc, line, exact_row, section in batch[start : start + 20]:
            candidate = put_evidence(
                st, did, h, raw, loc, line, src, checked, exact_row, section
            )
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
            scan = dict(src)
            rows = discover(scan, net, now)
            record["official_media"] = scan.get("official_media", [])
            if "county_provenance" in scan:
                record["county_provenance"] = scan["county_provenance"]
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
                same_meeting = [
                    m
                    for m in record["official_media"]
                    if did in m["same_row_documents"]
                ]
                if did in doc and same_meeting:
                    doc[did]["media"] = same_meeting[:6]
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
    screen_recurring(st, checked)
    follow(st, now)
    decision_review(st, now, net, parser, archive)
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


TRACE_PATTERNS = {
    "solicitation": r"\b(?:request for (?:bids|proposals|quotes)|invitation to bid|solicitation)\b",
    "bids": r"\b(?:bid tabulation|bidder|bids? (?:received|submitted|opened)|submitted a bid)\b",
    "decision": r"\b(?:motion|voted|approved|adopted|tabled|withdrawn|rescinded|rejected|ordinance|resolution)\b",
    "winner": r"\b(?:awarded? to|awarded? the contract to|successful bidder|selected vendor|lowest responsive bidder)\b",
    "purchase_order": r"\b(?:purchase order|PO\s*(?:#|number|no\.)?\s*[A-Z-]*\d)",
    "contract": r"\b(?:contract|executed agreement|signed agreement)\b",
    "change_order": r"\b(?:change order|contract amendment|amendment\s*(?:no|number|#))",
    "invoice": r"\b(?:invoice|billed)\b",
    "payment": r"\b(?:paid|disbursed|payment (?:issued|made)|warrant number|ACH payment|check payable)\b",
    "credits": r"\b(?:refunded|refund|credit memo|credit issued|core return)\b",
    "acceptance": r"\b(?:acceptance certificate|acceptance report|receiving report|signed receiving|delivery receipt|inspected and accepted|delivered|work accepted)\b",
}
TRACE_PATTERNS = {k: re.compile(p, re.I) for k, p in TRACE_PATTERNS.items()}
WITHDRAWN = re.compile(
    r"\b(?:rescinded|withdrawn|tabled|deferred|rejected|terminated|repealed|cancelled|canceled)\b",
    re.I,
)
NEGATIVE = re.compile(
    r"\b(?:not (?:paid|executed|signed|accepted|delivered|approved|awarded)|no (?:payment|award|delivery)|unpaid|denied|outstanding)\b",
    re.I,
)
FUTURE = re.compile(
    r"\b(?:proposed|recommend\w*|consider(?:ation)?|anticipated|will|intend\w*|promis\w*|subject to|if approved|shall|estimated|draft)\b",
    re.I,
)
COMMIT = re.compile(
    r"\b(?:agreed to|committed to|promised to|pledged to|will)\s+([^.!?;\n]{4,180})",
    re.I,
)
OFFICE_ROLE = r"(?:(?:city|county|school|finance|public works|water|procurement|purchasing|project|operations|school board|water and wastewater)\s+){0,3}(?:director|manager|recorder|clerk|mayor|chair|superintendent|engineer|administrator|board|committee)"
ACTOR = re.compile(
    r"\b("
    + OFFICE_ROLE
    + r"(?-i:(?:\s+[A-Z][a-z-]+\s+[A-Z][a-z-]+)?))\s*(?:(?:said|stated|reported|confirmed|explained)\s+(?:that\s+)?(?:she\s+|he\s+|they\s+|the city\s+|the department\s+|we\s+)?|:\s*(?:I|we)\s+)?$",
    re.I,
)
DEADLINE = re.compile(
    r"\b(?:by|before|no later than|due on)\s+((?:20\d\d-\d\d-\d\d)|(?:\d{1,2}/\d{1,2}/(?:20)?\d\d)|(?:(?:January|February|March|April|May|June|July|August|September|October|November|December)\s+\d{1,2}(?:,?\s+20\d\d)?)|(?:(?:the\s+)?next\s+(?:(?:board|council|committee)\s+)?meeting))",
    re.I,
)
PROCUREMENT = re.compile(
    r"\b(?:purchase|contract|bid|award|order|invoice|paid|refund|pump|engine|truck|procurement)\b",
    re.I,
)


def record_section(text, doc):
    # A packet may reproduce minutes, an agenda, a quote and an invoice on
    # separate pages. Classify each exhibit from its own heading first.
    lines = [clean(v).lower() for v in text.splitlines()[:6] if clean(v)]
    for value in lines:
        if len(value) > 100:
            continue
        for name, pattern in (
            ("draft_minutes", r"^(?:draft|unapproved)\s+(?:meeting\s+)?minutes\b"),
            ("adopted_minutes", r"^(?:adopted|approved)\s+(?:meeting\s+)?minutes\b"),
            ("minutes", r"^(?:meeting\s+)?minutes(?:\s+of\b|$)"),
            (
                "invoice",
                r"^(?:vendor\s+)?invoice(?:\s+(?:no\.?|number|#))?(?:\s+\w+){0,2}$",
            ),
            (
                "receiving",
                r"^(?:acceptance certificate|signed receiving report|delivery receipt|receiving report)\b",
            ),
            (
                "financial_register",
                r"^(?:check register|disbursement register|purchase order register|payment register|general ledger)\b",
            ),
            ("executed_contract", r"^(?:executed contract|signed agreement)\b"),
            ("agenda", r"^(?:meeting\s+)?agenda(?:$|\s+for\b)"),
            (
                "solicitation",
                r"^(?:request for (?:bids|proposals|quotations)|invitation to bid)\b",
            ),
            ("purchase_order", r"^purchase order(?:$|\s+(?:number|no\.|#))"),
            ("quote", r"^(?:bid tabulation|vendor quote|quotation)\b"),
        ):
            if re.search(pattern, value):
                return name
    name = doc.get("title", "").lower()
    if "minutes" in name and "packet" not in name:
        return "minutes"
    if "agenda" in name and "packet" not in name:
        return "agenda"
    return "packet_or_exhibit" if "packet" in name else "official_record"


def signal_status(line, section):
    if WITHDRAWN.search(line):
        return "withdrawn_or_deferred"
    if NEGATIVE.search(line):
        return "explicit_negative"
    if section in ("agenda", "draft_minutes", "quote") or FUTURE.search(line):
        return "proposed_or_future"
    if section == "transcript":
        return "spoken_report"
    return "document_reports"


def promise(line, section=None):
    m = COMMIT.search(line)
    if not m:
        return None
    # A deadline in a different sentence cannot be assigned to the speaker.
    prefix = re.split(r"[.!?;]", line[: m.start()])[-1]
    actor = ACTOR.search(prefix[-140:].strip())
    who = clean(actor[1]) if actor else "unknown"
    if section == "transcript" and who == "unknown":
        speaker = re.match(r"^([A-Z][A-Za-z .-]{2,55}):\s*(?:I|we)\s*$", prefix.strip())
        if speaker:
            who = clean(speaker[1])
    deadline = DEADLINE.search(m[0])
    return {
        "speaker": who,
        "action": clean(m[1]),
        "deadline_as_stated": deadline[1] if deadline else "unknown",
        "fulfillment": "unverified",
    }


def custodian(jurisdiction, stage):
    if jurisdiction == "schools":
        return (
            "School board records office"
            if stage == "decision"
            else (
                "School finance office"
                if stage in ("invoice", "payment", "credits")
                else "School purchasing or receiving office"
            )
        )
    agency = "City" if jurisdiction == "city" else "County"
    if stage == "decision":
        return agency + " legislative records office"
    if stage in ("invoice", "payment", "credits"):
        return agency + " finance office"
    if stage == "acceptance":
        return "Requesting department or project inspector"
    return agency + " purchasing office and requesting department"


# A design contract and authority to build are different decisions. Keep the
# handoff open even when every design deliverable has been accepted and paid.
CAPITAL_PROJECT = re.compile(r"\b(?:conceptual design|concept plan|capital project|construction project|park improvements?|redevelopment|streetscape|construction (?:contract|phase)|phase (?:one|1) construction)\b", re.I)
PROJECT_RECORDS = {
    "project_presentation": ("decision", "Identify the first dated proposal, presenting office, public purpose and decision to proceed."),
    "designer_selection": ("solicitation", "Obtain the qualifications request and evaluation or the documented basis for selecting an existing firm."),
    "design_authority": ("contract", "Match the vote to a signed design agreement, fee, scope and amendments."),
    "design_handoff": ("acceptance", "Match the delivered plans and costs to the contracted scope and dated acceptance."),
    "implementation_decision": ("decision", "Find the dated decision to fund, phase, defer or end implementation, including the recorded reason and next milestone."),
    "construction_delivery": ("acceptance", "If construction was authorized, match the award and notice to proceed to inspections and acceptance."),
    "project_closeout": ("payment", "Reconcile invoices, actual payments, reimbursements, remaining funds and final disposition."),
}


# Which original records could advance a phase? Agenda promises, unrelated
# exhibits and negative statements remain candidates for an editor.
PROJECT_MILESTONES = {
    "project_presentation": (r"presented|introduced", {"adopted_minutes", "minutes"}),
    "designer_selection": (r"ranked|qualifications evaluated|existing working relationship|selection memorandum", {"adopted_minutes", "executed_contract"}),
    "design_authority": (r"executed|signed agreement", {"executed_contract"}),
    "design_handoff": (r"design accepted|accepted the (?:concept|design)|approved the final design", {"receiving", "adopted_minutes"}),
    "implementation_decision": (r"construction funding approved|authorized construction|voted to (?:defer|cancel|proceed)|approved phase (?:one|1)", {"adopted_minutes"}),
    "construction_delivery": (r"final inspection|construction accepted|substantial completion", {"receiving"}),
    "project_closeout": (r"final reconciliation|closeout statement", {"financial_register"}),
}


def project_review_steps(case, evidence, due):
    records = [evidence[key] for key in case["observations"] if key in evidence]
    if not any(CAPITAL_PROJECT.search(text) for text in
               [case["headline"]] + [r["excerpt"] for r in records]):
        return []
    rows = []
    for stage, (office_stage, question) in PROJECT_RECORDS.items():
        pattern, sections = PROJECT_MILESTONES[stage]
        refs = []
        for record in records:
            section = record.get("section")
            line = record["excerpt"]
            if section not in sections or not re.search(pattern, line, re.I):
                continue
            if FUTURE.search(line) or NEGATIVE.search(line):
                continue
            refs.append(record["id"])
        rows.append({"stage": stage, "reason": question, "likely_custodian":
                     custodian(case["jurisdiction"], office_stage), "next_due": due,
                     "candidate_evidence": refs[:4],
                     "status": "check original record" if refs else "record sought"})
    return rows


def decision_review(st, now, net, parser, archive):
    by_id = {e["id"]: e for e in st["evidence"]}
    runtime = stamp(now)
    related = {}
    for ev in st["events"]:
        if ev["kind"] == "research_check":
            related[ev["case"]] = ev.get("candidate_evidence", [])
    work = []
    for k, c in st["cases"].items():
        ids = list(dict.fromkeys(c["observations"] + related.get(k, [])))
        media = []
        seen_urls = set()
        docs = dict.fromkeys(
            [c["origin"]] + [by_id[x]["document"] for x in ids if x in by_id]
        )
        for did in docs:
            for ref in st["documents"][did].get("media", []):
                if ref["url"] not in seen_urls and len(media) < 6:
                    media.append(ref)
                    seen_urls.add(ref["url"])
        signature = digest("project-review-v1|" + "|".join(ids) + "|" + ",".join(m["url"] for m in media))
        before = c.get("decision_review", {})
        if (
            signature == before.get("signature")
            and (not before.get("project_review") or before.get("project_due") == c["due"])
            and before.get("complete")
            and before.get("retry_at", "9999") > runtime
        ):
            continue
        priority = (
            0
            if PROCUREMENT.search(c["headline"]) or AMOUNT.search(c["headline"])
            else 1
        )
        work.append((before.get("checked_at", ""), priority, k, ids, media, signature))
    transcript_budget = 1
    transcript_cache = {}
    for _, _, key, ids, media, signature in sorted(work)[:18]:
        case = st["cases"][key]
        trace = case.setdefault("decision_review", {})
        origin = st["documents"][case["origin"]]
        cursor = (
            trace.get("cursor", 0)
            if trace.get("signature") == signature and not trace.get("complete")
            else 0
        )
        if cursor == 0:
            trace.update(
                stages={},
                promises=[],
                citations={},
                conflicts=[],
                status_signals={},
                qualified_stages=[],
                linked_count=0,
            )
        trace.update(
            signature=signature, checked_at=runtime, cursor=min(cursor + 40, len(ids))
        )

        def note(receipt, loc, text, section, url, record_hash, cross_record):
            status = signal_status(text, section)
            commitment = promise(text, section)
            stages = [
                stage for stage, pat in TRACE_PATTERNS.items() if pat.search(text)
            ]
            if not (stages or commitment):
                return
            refs = trace["citations"]
            if receipt not in refs and len(refs) >= 36:
                trace["citation_display_limited"] = True
                return
            refs[receipt] = {
                "url": url,
                "sha256": record_hash,
                "locator": loc,
                "section": section,
                "relationship": cross_record,
            }
            for stage in stages:
                primary = {
                    "winner": ("adopted_minutes", "executed_contract"),
                    "decision": ("adopted_minutes",),
                    "contract": ("executed_contract",),
                    "invoice": ("invoice",),
                    "acceptance": ("receiving",),
                    "payment": ("financial_register",),
                    "credits": ("financial_register",),
                    "bids": ("quote",),
                    "solicitation": ("solicitation",),
                    "change_order": ("executed_contract",),
                    "purchase_order": ("purchase_order", "financial_register"),
                }
                if (
                    status == "document_reports"
                    and section in primary[stage]
                    and cross_record == "case record"
                    and stage not in trace["qualified_stages"]
                ):
                    trace["qualified_stages"].append(stage)
                reported = trace["stages"].setdefault(stage, [])
                signal = {"evidence": receipt, "status": status}
                if signal not in reported and len(reported) < 12:
                    reported.append(signal)
                attitudes = trace["status_signals"].setdefault(stage, [])
                if status not in attitudes:
                    attitudes.append(status)
            if commitment and len(trace["promises"]) < 12:
                item = {**commitment, "evidence": receipt, "context": status}
                if item not in trace["promises"]:
                    trace["promises"].append(item)

        for rid in ids[cursor : cursor + 40]:
            ev = by_id.get(rid)
            if not ev:
                continue
            document = st["documents"][ev["document"]]
            note(
                rid,
                ev["locator"],
                ev["excerpt"],
                ev.get("section", "official_record"),
                document["url"],
                ev["digest"],
                (
                    "case record"
                    if rid in case["observations"]
                    else "possible match; confirm identity"
                ),
            )
        captions = [m for m in media if m["kind"] == "transcript"]
        trace["media"] = [
            {"kind": m["kind"], "url": m["url"], "linked_by": m["posted_at"]}
            for m in media[:6]
        ]
        trace["transcript_status"] = (
            "recording_linked_no_usable_transcript"
            if media
            else "no_meeting_specific_recording_or_transcript_link"
        )
        trace["complete"] = trace["cursor"] == len(ids)
        trace["retry_at"] = stamp(now + timedelta(days=7))
        if captions:
            target = captions[0]["url"]
            cache = st.setdefault("transcripts", {})
            state = cache.get(target, {})
            previous_hash = state.get("sha256")
            can_fetch = (
                transcript_budget
                and net.count < FETCH_LIMIT
                and state.get("due", "") <= runtime
            )
            if can_fetch:
                transcript_budget -= 1
                try:
                    b = net.get(target)
                    h = sha(b)
                    a = archive_original(archive, b, h)
                    units = transcript_units(b, target, parser)
                    if not units:
                        raise Failure("empty_transcript")
                    state = {
                        "sha256": h,
                        "url": target,
                        "archive": a,
                        "status": "read",
                        "due": stamp(now + timedelta(days=7)),
                        "locators": len(units),
                        "checked_at": runtime,
                    }
                except (Failure, parser.CheckFailure, UnicodeError) as exc:
                    state = {
                        "status": (
                            exc.status
                            if isinstance(exc, parser.CheckFailure)
                            else (
                                str(exc)
                                if isinstance(exc, Failure)
                                else "text_unreadable"
                            )
                        ),
                        "due": stamp(now + timedelta(days=1)),
                        "checked_at": runtime,
                    }
                    units = []
                cache[target] = state
                event(
                    st,
                    runtime,
                    "transcript_check",
                    url=target,
                    previous_sha256=previous_hash,
                    sha256=state.get("sha256"),
                    status=state["status"],
                    archive=state.get("archive"),
                    locator_count=state.get("locators", 0),
                )
            elif target in transcript_cache:
                units = transcript_cache[target]
            elif (
                state.get("status") == "read"
                and archive
                and (archive / state["sha256"]).is_file()
            ):
                try:
                    units = transcript_units(
                        (archive / state["sha256"]).read_bytes(), target, parser
                    )
                except (Failure, parser.CheckFailure, UnicodeError):
                    units = []
            else:
                units = []
            if units:
                transcript_cache[target] = units
            trace["transcript_status"] = state.get(
                "status", "queued_for_bounded_transcript_check"
            )
            if not units:
                trace["retry_at"] = state.get("due", stamp(now + timedelta(hours=6)))
                if state.get("status") == "read":
                    trace["transcript_status"] = (
                        "previous_check_recorded_current_text_unavailable"
                    )
            for loc, text in units:
                distinct = words(case["headline"]) & words(text)
                if not (
                    any(ref in text.lower() for ref in case["identifiers"])
                    or len(distinct) >= 3
                ):
                    continue
                note(
                    digest(target + "|" + state["sha256"] + "|" + loc + "|" + text),
                    loc,
                    text,
                    "transcript",
                    target,
                    state["sha256"],
                    "possible spoken match; verify speaker and subject",
                )
        for stage, statuses in trace["status_signals"].items():
            if {"explicit_negative", "withdrawn_or_deferred"}.intersection(
                statuses
            ) and {
                "document_reports",
                "proposed_or_future",
                "spoken_report",
            }.intersection(
                statuses
            ):
                if stage not in trace["conflicts"]:
                    trace["conflicts"].append(stage)
        stages = (
            list(TRACE_PATTERNS)
            if PROCUREMENT.search(case["headline"])
            or set(trace["stages"]) - {"decision"}
            else ["decision"]
        )
        seat_check = appointment_passage(case["headline"])
        if seat_check:
            stages = ["seat_authority", "notice_and_nomination", "decision", "term_and_roster"]
        trace["next_records"] = [
            {
                "stage": stage,
                "likely_custodian": custodian(case["jurisdiction"], "decision" if seat_check else stage),
                "next_due": case["due"],
                "reason": (
                    "verify the underlying record and resolve conflicting descriptions"
                    if stage in trace["conflicts"]
                    else "obtain independently attributable stage record"
                ),
            }
            for stage in stages
            if stage in trace["conflicts"] or stage not in trace["qualified_stages"]
        ]
        # A matching passage opens a research question. Only editorial review
        # can decide that the scope was fulfilled, cancelled, or superseded.
        project_steps = project_review_steps(case, by_id, case["due"])
        if project_steps:
            trace["project_review"] = True
            trace["project_due"] = case["due"]
            trace["next_records"].extend(project_steps)
            pending = next((s for s in project_steps if not s["candidate_evidence"]), None)
            case["next_record"] = pending["reason"] if pending else "Review the underlying project closeout and accounting."
        event(
            st,
            runtime,
            "decision_review",
            case=key,
            stage_count=len(trace["stages"]),
            has_conflicting_signals=bool(trace["conflicts"]),
            transcript_status=trace["transcript_status"],
            complete=trace["complete"],
        )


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
