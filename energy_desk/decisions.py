"""Bounded review of official MES decision records and lower-cost options."""
import argparse
import hashlib
import json
import os
import re
import subprocess
import time
from datetime import datetime, timedelta, timezone
from html.parser import HTMLParser
from pathlib import Path
from urllib.error import HTTPError, URLError
from urllib.parse import urljoin, urlsplit
from urllib.request import Request, build_opener
from zoneinfo import ZoneInfo

try:
    from .worker import AGENT, CONFIG, NoRedirect, ReadLimit, access_policy, request_delay
except ImportError:
    from worker import AGENT, CONFIG, NoRedirect, ReadLimit, access_policy, request_delay

BASE = "https://www.mesystem.net"
BOARD = BASE + "/about-us/board/"
CALENDAR = BASE + "/calendar-events_category/board-meeting/"
GENERATION = BASE + "/customer-service/distributed-generation-interconnection-procedures/"
RATES = CONFIG["index"]
ROBOTS = CONFIG["robots"]
MONTH = r"(?:january|february|march|april|may|june|july|august|september|october|november|december)"
EVENT = re.compile(r"/calendar-events/"+MONTH+r"-20\d{2}-board-meeting(?:-\d+)?/", re.I)
DOCUMENT = re.compile(r"/wp-content/uploads/(?:20\d\d/\d\d/)?Board[-_ ]of[-_ ]Public[-_ ]Utilities[-_ ]+"+MONTH+
                      r"[-_ ]+20\d{2}[-_ ]+(?:Meeting[-_ ]+)?(?:Agenda|Minutes|Packet)"
                      r"(?:[-_ ]+(?:updated?|updates|revised|\d{1,3}))?[-_ ]*\.(?:pdf|doc|docx)",re.I)
RATE_PATH = re.compile(r"/wp-content/uploads/(?:20\d\d/\d\d/)?WEBSITE[-_ ]RATE[-_ ]SHEET[-_ ](?:[A-Z]{3,9})[-_ ]20\d\d(?:-\d+)?\.pdf",re.I)
OPTIONS = {
    "Guidelines-for-Renewable-Energy-Projects.pdf":"Renewable-project guidelines",
    "Interconnection-and-Parallel-Operation-Agreement.pdf":"Interconnection agreement form",
}
TOPICS = {"supplier agreement":r"\b(?:power supply agreement|wholesale power contract|power purchase agreement)\b",
          "rate adjustment":r"\b(?:base rate increase|rate adjustment|fuel cost adjustment|rate increase|rate decrease)\b",
          "invoice or credit":r"\b(?:power bill credit|wholesale invoice|power purchase invoice|partnership credit|wholesale bill)\b",
          "cost alternative":r"\b(?:demand response|avoided cost|competitive solicitation|generation flexibility|peak reduction)\b"}
PLANS = {
    "authorization":{"question":"Who approved any rate or supply change, on what terms?",
        "record":"Adopted minutes with the motion and vote, signed wholesale agreement, effective tariff and amendments.",
        "custodian":"MES board secretary and general manager"},
    "payments":{"question":"What did MES actually pay and what credits did residents receive?",
        "record":"Monthly wholesale invoices, demand and fuel charges, credits, ledger disbursements and the retail rate calculation for the same period.",
        "custodian":"MES finance office"},
    "alternatives":{"question":"Would a lawful supply or demand-reduction option lower the total bill?",
        "record":"Contract limits, supplier bids or study, interconnection cost, peak savings and reliability requirements at the same load.",
        "custodian":"MES general manager and engineering office"}
}


def official(url):
    u = urlsplit(url)
    if u.scheme!="https" or u.netloc!="www.mesystem.net" or u.query or u.fragment:
        return False
    return (url in (BOARD,CALENDAR,GENERATION,RATES,ROBOTS) or EVENT.fullmatch(u.path)
            or DOCUMENT.fullmatch(u.path) or RATE_PATH.fullmatch(u.path)
            or u.path in ("/wp-content/uploads/"+name for name in OPTIONS))


def fetch(url):
    if not official(url):
        raise ReadLimit("outside_registry")
    try:
        req = Request(url, headers={"User-Agent":AGENT,"Accept-Encoding":"identity"})
        with build_opener(NoRedirect).open(req,timeout=8) as response:
            data=response.read(4*1024*1024+1)
    except HTTPError as exc:
        raise ReadLimit(f"http_{exc.code}") from exc
    except (URLError,OSError):
        raise ReadLimit("source_unavailable") from None
    if len(data)>4*1024*1024:
        raise ReadLimit("size_limit")
    return data


class Index(HTMLParser):
    """Keep links and meeting-table dates together. Discard all source prose."""
    def __init__(self, url, data):
        super().__init__()
        self.url=url
        self.links=[]
        self.rows=[]
        self.row=None
        self.cell=""
        self.text=[]
        self.feed(data.decode("utf-8",errors="replace"))

    def handle_starttag(self,tag,attrs):
        attrs=dict(attrs)
        if tag=="tr":
            self.row={"links":[],"date":None}
        if tag=="td":
            self.cell=attrs.get("data-label","")
            self.text=[]
        if tag=="a" and attrs.get("href"):
            url=urljoin(self.url,attrs["href"])
            if official(url):
                self.links.append(url)
                if self.row is not None and DOCUMENT.fullmatch(urlsplit(url).path):
                    kind=self.cell.lower()
                    if kind in ("agenda","minutes","packet"):
                        self.row["links"].append((kind,url))

    def handle_data(self,data):
        if self.cell=="Date":
            self.text.append(data)

    def handle_endtag(self,tag):
        if tag=="td":
            if self.cell=="Date" and self.row is not None:
                try: self.row["date"]=datetime.strptime("".join(self.text).strip(),"%m/%d/%Y").date().isoformat()
                except ValueError: pass
            self.cell=""
        if tag=="tr" and self.row is not None:
            if self.row["date"] and self.row["links"]:
                self.rows.append(self.row)
            self.row=None


def pdf_hits(data):
    if not data.startswith(b"%PDF"):
        raise ReadLimit("invalid_pdf")
    try:
        p=subprocess.run(["pdftotext","-f","1","-l","12","-layout","-","-"],input=data,
                         capture_output=True,check=True,timeout=8)
    except (OSError,subprocess.SubprocessError):
        raise ReadLimit("pdf_reader_unavailable") from None
    pages=p.stdout.decode("utf-8",errors="replace").split("\f")[:12]
    if not any(re.search(r"[A-Za-z]{3}",page) for page in pages):
        raise ReadLimit("searchable_text_unavailable")
    return [{"topic":label,"page":n} for n,page in enumerate(pages,1) for label,pattern in TOPICS.items()
            if re.search(pattern," ".join(page.split()),re.I)][:12]


def run(now, previous=None, reader=fetch):
    previous=previous or {}
    next_at=now.replace(hour=CONFIG["scheduled_hour_utc"],minute=CONFIG["scheduled_minute_utc"],second=0,microsecond=0)
    if next_at<=now: next_at+=timedelta(days=1)
    report={"schema_version":1,"checked_at":now.isoformat(),"run_id":os.getenv("GITHUB_RUN_ID"),
            "event":os.getenv("GITHUB_EVENT_NAME","local"),"attempt":os.getenv("GITHUB_RUN_ATTEMPT"),
            "next_scheduled_at":next_at.isoformat(),"checks":[],"records":[],"follow_up":PLANS,
            "current_keys":dict(previous.get("current_keys",{}))}
    def read(url):
        if not policy.can_fetch(AGENT,url):
            raise ReadLimit("document_access_restricted")
        if delay:
            time.sleep(delay)
        return reader(url)
    def emit(kind,url,locator,**fields):
        record={"kind":kind,"url":url,"locator":locator,**fields}
        token=hashlib.sha256(json.dumps(record,sort_keys=True).encode()).hexdigest()
        key=kind+"|"+url
        if key not in old:
            record["change"]="new_to_this_watch"
        elif old[key]==token:
            record["change"]="unchanged"
        else:
            record["change"]="record_changed"
        report["current_keys"][key]=token
        report["records"].append(record)
    old=previous.get("current_keys",{})
    try:
        try: raw=reader(ROBOTS)
        except ReadLimit as exc:
            if str(exc)!="http_404": raise
            raw=b"User-agent: *\nAllow: /"
        policy = access_policy(raw)
        delay = request_delay(policy)
    except ReadLimit as exc:
        report["checks"].append({"url":ROBOTS,"status":str(exc)})
        return report
    for page in (BOARD,CALENDAR,GENERATION,RATES):
        check={"url":page}
        report["checks"].append(check)
        try:
            data=read(page)
            index=Index(page,data)
            check.update(status="checked",sha256=hashlib.sha256(data).hexdigest())
            if page==BOARD:
                rows=sorted(index.rows,key=lambda x:x["date"],reverse=True)
                check["dated_rows_with_recognized_documents"]=len(rows)
                if not rows: raise ReadLimit("meeting_table_unrecognized")
                processed=set()
                for row in rows[:3]:
                    for kind,url in row["links"][:2]:
                        if url in processed: continue
                        processed.add(url)
                        fields={"meeting_date":row["date"]}
                        try:
                            if not policy.can_fetch(AGENT,url): raise ReadLimit("document_access_restricted")
                            if not url.lower().endswith(".pdf"): raise ReadLimit("format_needs_manual_read")
                            content=read(url)
                            fields.update(content="searched_first_12_pages",topics=pdf_hits(content))
                        except ReadLimit as exc:
                            fields.update(content=str(exc))
                        emit("board_"+kind,url,row["date"]+" board table · "+kind,**fields)
            elif page==CALENDAR:
                months={u for u in index.links if EVENT.fullmatch(urlsplit(u).path)}
                today=now.astimezone(ZoneInfo("America/Chicago")).date()
                def period(u):
                    parts=urlsplit(u).path.rstrip("/").split("/")[-1].split("-")
                    return datetime.strptime(" ".join(parts[:2]),"%B %Y").date()
                candidates=sorted((u for u in months if period(u)>=today.replace(day=1)),key=lambda u:(period(u),u))
                if not candidates: raise ReadLimit("upcoming_meeting_link_missing")
                for candidate in candidates[:2]:
                    html=read(candidate).decode("utf-8",errors="replace")
                    when=set(re.findall(r"(?i)(?:Monday|Tuesday|Wednesday|Thursday|Friday|Saturday|Sunday),\s+("+MONTH+
                                        r"\s+[0-9]{1,2},\s+20\d{2})\s+at\s+(\d{1,2}:\d{2})\s+([ap])\.m\.",html))
                    if len(when)!=1: raise ReadLimit("event_time_unresolved")
                    d,hh,ap=next(iter(when))
                    dt=datetime.strptime(d+" "+hh+" "+ap+"m","%B %d, %Y %I:%M %p")
                    if dt.date()>=today:
                        emit("meeting_notice",candidate,"Event Date",scheduled_local=dt.isoformat(timespec="minutes"))
                        break
                else: raise ReadLimit("upcoming_meeting_unresolved")
            elif page==GENERATION:
                found=0
                for url in sorted(set(index.links)):
                    name=urlsplit(url).path.rsplit("/",1)[-1]
                    if name in OPTIONS:
                        found+=1
                        emit("option_record",url,OPTIONS[name],content="listed_form_only")
                if not found: raise ReadLimit("option_documents_unresolved")
            else:
                found=sorted({u for u in index.links if RATE_PATH.fullmatch(urlsplit(u).path)})
                if not found: raise ReadLimit("rate_sheet_link_missing")
                for url in found[:3]: emit("tariff_listing",url,"MES rates index · linked rate sheet",content="listed_only")
        except (ReadLimit, ValueError) as exc:
            check["status"]=str(exc) if isinstance(exc,ReadLimit) else "source_format_changed"
    # Keep only bounded deduplication history; future runs can rediscover older material.
    report["current_keys"]=dict(list(report["current_keys"].items())[-250:])
    return report


def summary(r,out):
    print("## Electricity decisions and lower-cost options\n",file=out)
    print(f"{r['checked_at']} · {r['event']} · attempt {r['attempt'] or 'local'}. Next scheduled check {r['next_scheduled_at']}.\n",file=out)
    for check in r["checks"]:
        print(f"- [Official index]({check['url']}) · {check['status']}",file=out)
    print("",file=out)
    for row in r["records"]:
        print(f"- [{row['locator']}]({row['url']}) · {row.get('scheduled_local',row.get('content',''))} · {row['change']}",file=out)
        for hit in row.get("topics",[]):
            print(f"  - {hit['topic']} appears on PDF page {hit['page']}. The decision and amount need review.",file=out)
    print("\nA listed agenda establishes a posting. A linked form establishes an available procedure. An adopted vote, supplier payment, credit or least-cost result still needs the corresponding record.\n",file=out)
    for item in PLANS.values():
        print(f"- {item['question']} Check with {item['custodian']} for {item['record']}",file=out)


def main():
    parser=argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--out",type=Path,default=Path("decisions.json"))
    parser.add_argument("--previous",type=Path)
    args=parser.parse_args()
    prior=json.loads(args.previous.read_text()) if args.previous and args.previous.is_file() else {}
    report=run(datetime.now(timezone.utc),prior)
    args.out.write_text(json.dumps(report,indent=2)+"\n")
    import sys
    summary(report,sys.stdout)
    if os.getenv("GITHUB_STEP_SUMMARY"):
        with open(os.environ["GITHUB_STEP_SUMMARY"],"a") as out: summary(report,out)
    return int(any(c["status"]!="checked" for c in report["checks"]))


if __name__=="__main__":
    raise SystemExit(main())
