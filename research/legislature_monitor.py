"""Build a bounded resident receipt. The reader has no route to the reviewed edition."""
import argparse
from datetime import datetime, timedelta, timezone
import json
import os
from pathlib import Path
import re
from urllib.parse import urlparse

REPO = "Them1stocles/warren-county-watchdog-public"
RUN_PREFIX = "https://github.com/" + REPO + "/actions/runs/"
SCHEDULE = "47 0,6,12,18 * * *"
MEMBERS = ("paul-sherrell", "janice-bowling", "paul-bailey")
LEVELS = {"ok", "partial", "failed"}


def timestamp(value):
    return value.astimezone(timezone.utc).isoformat(timespec="seconds").replace("+00:00", "Z")


def next_slot(now):
    midnight = now.astimezone(timezone.utc).replace(hour=0, minute=47, second=0, microsecond=0)
    return next(midnight + timedelta(hours=h) for h in (0, 6, 12, 18, 24)
                if midnight + timedelta(hours=h) > now)


def checked_text(text, limit):
    if not isinstance(text, str) or not text.strip() or len(text) > limit or any(ord(c)<32 for c in text):
        raise ValueError("Unexpected public field")
    return text


def source_link(value):
    u = urlparse(checked_text(value, 450))
    if u.scheme == "https" and u.netloc == "github.com" and any(
            u.path == path or u.path.startswith(path+"/") for path in ("/govbot-data/tn-115","/openstates/people")):
        return value
    raise ValueError("Unexpected source URL")


def normalized(data):
    sources, members = [], {}
    for s in data["sources"]:
        if s["status"] not in LEVELS:
            raise ValueError("Unrecognized source status")
        sources.append({"label":checked_text(s["label"],160), "url":source_link(s["url"]),
                        "status":s["status"], "detail":checked_text(s["detail"],1600)})
    if not 1 <= len(sources) <= 5:
        raise ValueError("Unexpected source count")
    for m in data["members"]:
        slug=m["slug"]
        if slug not in MEMBERS or slug in members or m["status"] not in LEVELS:
            raise ValueError("Unrecognized member result")
        fingerprint=m.get("fingerprint") or data.get("fingerprints",{}).get(slug)
        if fingerprint is not None and not re.fullmatch(r"[0-9a-f]{64}",fingerprint):
            raise ValueError("Unexpected comparison digest")
        measures=[]
        for item in m.get("measures",[])[:8]:
            bill=checked_text(item["bill"],20).replace(" ","")
            if not re.fullmatch(r"(?:HB|SB|HR|SR|HJR|SJR)[0-9]{1,5}",bill) or item["kind"] not in ("sponsor_lead","vote_lead"):
                continue
            # Link residents to the chamber; the mirror cannot supply a verified personal attribution.
            official="https://wapp.capitol.tn.gov/apps/BillInfo/Default?BillNumber="+bill+"&GA=115"
            measures.append({"bill":bill,"url":official,"kind":item["kind"]})
        members[slug]={"measures":measures,"status":m["status"],"summary":checked_text(m["summary"],1600),"fingerprint":fingerprint}
    if set(members)!=set(MEMBERS):
        raise ValueError("Incomplete set of member checks")
    return sources,members


def check_source(name,url,adapter):
    try:
        return normalized(adapter())
    except Exception:
        # Source bytes and exception messages may contain upstream HTML or logged contact data.
        detail = "Could not validate this source on this pass. Its last comparable results are retained."
        return ([{"label":name, "url":url, "status":"failed","detail":detail}],
                {s:{"status":"failed","summary":name+" check unavailable.","fingerprint":None} for s in MEMBERS})


def combined(levels):
    return levels[0] if len(set(levels)) == 1 else "partial"


def build(now, trigger, run_id, attempt, previous, adapters):
    if trigger not in ("schedule", "workflow_dispatch", "local"):
        raise ValueError("Unknown check trigger")
    run_url = None
    if trigger != "local":
        if not re.fullmatch(r"[1-9][0-9]*",run_id) or not re.fullmatch(r"[1-9][0-9]*",attempt):
            raise ValueError("Invalid cloud run identity")
        run_url = RUN_PREFIX+run_id
    prior = previous.get("comparisons", {})
    evidence, readings, comparisons = [], {s:[] for s in MEMBERS}, {}
    for key, name, url, adapter in adapters:
        sources, rows = check_source(name,url,adapter)
        evidence.extend(sources)
        comparisons[key] = {}
        for slug in MEMBERS:
            row = rows[slug].copy()
            digest = row.pop("fingerprint")
            old = prior.get(key,{}).get(slug)
            if not old or not re.fullmatch(r"[0-9a-f]{64}",str(old)):
                old = None
            if row["status"] == "failed":
                digest = None
            if digest:
                if old:
                    row["summary"] += (" Checked fields changed since the prior comparable snapshot."
                                       if old != digest else " Checked fields match the prior snapshot.")
                else:
                    row["summary"] += " First comparable snapshot."
            if digest or old:
                comparisons[key][slug] = digest or old
            readings[slug].append(row)
    members=[{"slug":s,"status":combined([r["status"] for r in readings[s]]),
              "summary":" ".join(r["summary"] for r in readings[s]),
              "measures":[m for row in readings[s] for m in row.get("measures",[])]} for s in MEMBERS]
    state = combined([r["status"] for r in evidence]+[m["status"] for m in members])
    first=previous.get("first_scheduled")
    if not (isinstance(first,dict) and re.fullmatch(re.escape(RUN_PREFIX)+r"[1-9][0-9]*",str(first.get("run_url"))) and first.get("checked_at")):
        first=None
    if not first and trigger=="schedule" and attempt=="1" and run_url and evidence[0]["status"]!="failed":
        first={"run_url":run_url,"checked_at":timestamp(now),"status":state}
    return dict(schema_version=1,checked_at=timestamp(now),next_due=timestamp(next_slot(now)),trigger=trigger,
                run_url=run_url,attempt=int(attempt) if run_url else None,status=state,first_scheduled=first,
                sources=evidence,members=members,comparisons=comparisons)


def main():
    import legislature_current
    import legislature_source
    cli=argparse.ArgumentParser(description=__doc__)
    cli.add_argument("receipt",type=Path)
    cli.add_argument("--cloud",action="store_true")
    args=cli.parse_args()
    trigger="local"
    if args.cloud:
        if (os.environ.get("GITHUB_REPOSITORY")!=REPO or os.environ.get("GITHUB_REF")!="refs/heads/main"
                or os.environ.get("GITHUB_WORKFLOW")!="Check Tennessee representatives"
                or os.environ.get("GITHUB_ACTIONS")!="true"):
            raise ValueError("Wrong runner context")
        trigger=os.environ["GITHUB_EVENT_NAME"]
        if trigger not in ("schedule","workflow_dispatch") or (trigger=="schedule" and os.environ.get("MONITOR_CRON") not in (SCHEDULE, "59 2,8,14,20 * * *")):
            raise ValueError("Wrong trigger")
    previous=json.loads(args.receipt.read_text()) if args.receipt.exists() else {}
    if trigger=="local" and previous.get("run_url"):
        raise ValueError("Use a separate path for a local check")
    data=build(datetime.now(timezone.utc),trigger,os.getenv("GITHUB_RUN_ID",""),os.getenv("GITHUB_RUN_ATTEMPT",""),
               previous,[("activity","Tennessee bill and vote data","https://github.com/govbot-data/tn-115",legislature_source.check),
                         ("roster","Open States member directory","https://github.com/openstates/people",legislature_current.check)])
    finished=datetime.now(timezone.utc)
    data["started_at"]=data["checked_at"]
    data["checked_at"]=timestamp(finished)
    data["next_due"]=timestamp(next_slot(finished))
    if data["first_scheduled"] and not previous.get("first_scheduled"):
        data["first_scheduled"]["checked_at"]=data["checked_at"]
    temp=args.receipt.with_suffix(".tmp")
    temp.write_text(json.dumps(data,ensure_ascii=False,indent=2)+"\n")
    temp.replace(args.receipt)
    print(f"{trigger}: {data['status']}; {len(data['sources'])} source results; next slot {data['next_due']}")


if __name__=="__main__":
    main()
