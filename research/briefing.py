"""Build public updates and topic feeds from the allowlisted resident edition only."""
from collections import Counter, defaultdict
from datetime import datetime, timedelta, time
from email.utils import format_datetime
from html import escape
import json
from pathlib import Path
import sys
from xml.etree import ElementTree as ET
from zoneinfo import ZoneInfo

CENTRAL = ZoneInfo("America/Chicago")
BASE = "https://wcwatchdog.com/"
TOPICS = ("All", "City", "County", "Schools", "Budget", "Contracts", "Property", "Grants")
RESULTS = {
    "partial_coverage": "Some records could not be read",
    "waiting_for_record": "Still looking for the record",
    "source_unavailable": "Source unavailable",
    "candidate_for_review": "Possible match awaiting review",
    "editor_closed": "Closed with reviewed evidence",
    "editor_reopened": "Reopened by an editor",
}
OFFICES = {"city-board":"City board", "city-committees":"City committees",
           "county-minutes":"County Commission", "school-board":"School Board",
           "city-bids":"City bids", "city-finance":"City Finance"}


def local(stamp):
    value = datetime.fromisoformat(stamp.replace("Z", "+00:00"))
    if not value.tzinfo:
        raise ValueError("Expected a timestamp with a timezone")
    return value.astimezone(CENTRAL)


def date_text(stamp):
    return local(stamp).strftime("%b %-d, %Y · %-I:%M %p %Z")


def replace_region(path, name, content):
    start, end = f"<!-- {name}:start -->", f"<!-- {name}:end -->"
    page = path.read_text()
    if page.count(start) != 1 or page.count(end) != 1:
        raise ValueError(f"Missing or ambiguous {name} region in {path}")
    path.write_text(page.split(start)[0] + start + content + end + page.split(end)[1])


def edition(day):
    # A Friday issue covers the previous Friday through Thursday, Central time.
    return day + timedelta(days=(3-day.weekday()) % 7 + 1)


LIMITED = {"restricted","http_error","network_error","limited","unreadable","deferred"}


def limited(row):
    return row["status"] in {"source_unavailable","partial_coverage"} or any(
        s["status"] in LIMITED for s in row.get("sources",[]))


def catalog(data):
    entries = {}
    leads = data.get("lead-assignments",{})
    scopes = {r["task_id"]:[r["jurisdiction"]] for r in leads.get("assignments",[])}
    scopes.update({"trace-southern-gate":["City"], "grant-city-ledger":["City"],
                   "grant-county-ledger":["County"], "grant-schools":["Schools"]})
    for task in data.get("tasks",{}).get("tasks",[]):
        ident = task["id"]
        tags = list(scopes.get(ident,[]))
        if ident.startswith("grant-"):
            tags.append("Grants")
        if ident.startswith(("trace-party-","trace-southern-")):
            tags.append("Contracts")
        if ident.startswith("commission-"):
            tags.append("County")
        if ident.startswith(("board-seat-","pay-")):
            seat = ident.rsplit("-",1)[1]
            if seat in ("electric","planning","zoning"):
                tags.append("City")
        if ident.startswith("pay-"):
            tags.append("Budget")
        entries[ident] = (task["title"], "activity/#"+ident, tags)
    for case in data["cases"]["cases"]:
        for ident in case["task_ids"]:
            tags=case["subjects"]
            if case["id"]=="county-community-funding":
                tags=["City" if ident.startswith("city-") else "County","Budget"]
            entries[ident]=(case["title"],"issues/"+case["id"]+"/",tags)
        if "appropriation_lines" in case:
            for prefix,owner,area in [("",case,"County"),("city-",case["city_funding"],"City")]:
                year=owner["funding_period"]["end"][:4]
                for line in owner["appropriation_lines"]:
                    anchor=f'{prefix}funding-line-{line["section"]}'
                    ident=anchor+"-fy"+year
                    entries[ident]=(f'{area} line {line["section"]} · {line["recipient"]}',
                                    "issues/"+case["id"]+"/#"+anchor,[area,"Budget"])
    for item in data["grants"]["records"]:
        group={"City":["City"],"County and authorities":["County"],"Schools and colleges":["Schools"]}
        entries[item["task_id"]]=(item["title"],"grants/#"+item["id"],["Grants"]+group.get(item["group"],[]))
    return entries


def changes_in_receipts(data):
    entries=catalog(data)
    previous={}
    seen=defaultdict(set)
    changes=[]
    for row in sorted(data["log"]["attempts"],key=lambda x:local(x["checked_at"])):
        key=row["task_id"]
        title,route,topics=entries.get(key,("Archived assignment","research/log.json",[]))
        status=row["status"]
        candidates={(s.get("source_id"),s.get("passage_sha256") or s.get("sha256"),s.get("locator"))
                    for s in row.get("sources",[]) if s["status"]=="candidate" and not s.get("previously_flagged")}
        new=bool(candidates-seen[key])
        seen[key].update(candidates)
        prior=previous.get(key)
        current=(status,limited(row))
        previous[key]=current
        if current==prior and not new:
            continue
        message=RESULTS.get(status,"Check recorded")
        if prior and prior[0]!=status:
            message=RESULTS.get(prior[0],"Previous check")+" → "+message
        elif prior and new:
            message="Another possible match needs review"
        if status=="candidate_for_review" and current[1]:
            message+=" · Other sources were incomplete"
        changes.append((row["checked_at"],title,message,route,topics))
    for row in data["log"].get("post_close_reviews",[]):
        if not row["new_candidate"] and not row["coverage_limited"]:
            continue
        title,route,topics=entries.get(row["task_id"],("Archived assignment","research/log.json",[]))
        note="After closure · " + ("New possible match for review" if row["new_candidate"] else "Check incomplete")
        changes.append((row["checked_at"],title,note,route,topics))
    return changes


def updates(data):
    changes=changes_in_receipts(data)
    for run in data["meeting-log"]["runs"]:
        for src in run["sources"]:
            if src["id"] not in OFFICES or src["status"] != "checked":
                continue
            counts = [src.get(k) or 0 for k in ("newly_listed","no_longer_listed","changed_listing_dates")]
            if not any(counts):
                continue
            area = {"county-minutes":"County", "school-board":"Schools"}.get(src["id"], "City")
            message = f"{counts[0]} added, {counts[1]} no longer listed, {counts[2]} listing dates changed. A link change needs review."
            changes.append((run["checked_at"], OFFICES[src["id"]]+" · document index", message,
                            "activity/#meeting-checks", [area]))
    for case in data["cases"]["cases"]:
        for event in data["request-status"]["cases"].get(case["id"], []):
            stamp = datetime.combine(datetime.fromisoformat(event["date"]).date(), time.min, CENTRAL)
            changes.append((stamp.isoformat(),case["title"],"Request update · "+event["stage"].replace("_"," "),
                            "issues/"+case["id"]+"/",case["subjects"]))
    return sorted(changes, key=lambda item: local(item[0]), reverse=True)


def weekly(site, changes, today, events):
    folder = site/"friday"
    weeks = defaultdict(list)
    for record in changes:
        day = edition(local(record[0]).date())
        if day <= today:
            weeks[day].append(record)
    for topic in TOPICS:
        channel = ET.Element("rss",version="2.0")
        info = ET.SubElement(channel,"channel")
        title = "Friday Watchdog Report · " + topic
        ET.SubElement(info,"title").text = title
        ET.SubElement(info,"link").text = BASE+"friday/"
        ET.SubElement(info,"description").text = "Weekly evidence updates from Warren County, Tennessee."
        for day in sorted(weeks, reverse=True)[:26]:
            selected = [r for r in weeks[day] if topic=="All" or topic in r[4]]
            if not selected:
                continue
            entry = ET.SubElement(info,"item")
            ET.SubElement(entry,"title").text = f"{title} · {day:%B %-d, %Y}"
            ET.SubElement(entry,"link").text = BASE+"friday/"
            ET.SubElement(entry,"guid",isPermaLink="false").text = f"wcwatchdog-{topic}-{day}"
            ET.SubElement(entry,"pubDate").text = format_datetime(datetime.combine(day,time.min,CENTRAL))
            rows = []
            seen = set()
            for _,name,message,route,_ in selected:
                if route in seen:
                    continue
                seen.add(route)
                rows.append(f'<li><a href="{BASE}{escape(route)}">{escape(name)}</a> · {escape(message)}</li>')
                if len(rows) == 5:
                    break
            upcoming = [event for event in events if str(day) <= event["date"] < str(day+timedelta(days=7))]
            calendar = "".join(f'<p>{escape(e["date"])} · {escape(e["title"])}</p>' for e in upcoming)
            ET.SubElement(entry,"description").text = (
                "<p>Changes in record checks through Thursday. A match still needs verification.</p><ol>"
                + "".join(rows) + "</ol>" + calendar
                + f'<p>Use the yellow help box on a case to request a missing record. <a href="{BASE}solutions/">Compare proposals</a> · <a href="{BASE}standards/#outcomes">Reviewed outcomes</a></p>')
        ET.ElementTree(channel).write(folder/(topic.lower()+".xml"), encoding="utf-8",xml_declaration=True)
    return max(weeks,default=None)


def scorecard(data):
    cases = {c["id"]:c for c in data["cases"]["cases"]}
    categories = ["Agenda or packet","Decision record","Financial report","Competition",
                  "Executed agreement","Request response","Audit follow-up"]
    samples = {
        "McMinnville": ("city-board", [("engine-procurement","7abe045f00e3977572a0a3329f98a39cd8789ea0031c19b81ab0b03154855c6d","PDF page 18"),("camera-procurement","733b127c2321feadf5a460f89537515df76783e026f5e5a1db6dfaf4088c10e8","PDF page 1"),
             ("city-general-fund","22beef33ea89bce73ead3ff7743144cb603bf4fab4276581928c2ee7c3619fe6","PDF page 19"),("engine-procurement","7abe045f00e3977572a0a3329f98a39cd8789ea0031c19b81ab0b03154855c6d","PDF page 19"),"Signed equipment order",None,
             "Test of new charge controls"]),
        "Warren County": ("county-minutes", [("county-meeting-packets","437e68120b153199351135e601bcdb6acc73947813eeebf247bb996e010a6f34","PDF page 2 · department reports and attachments"),
             ("county-community-funding","77d28dedc1bda0d45a1e0fc6399325a427dbb46ec0a92aadaa2c771d6e809cd6","Recording 30:44–31:16 (motion), 32:20–32:30 (amendment passed), 33:23 (resolution passed). Hash covers the exported timestamped captions."),("county-general-fund","af5af5afc58e110dec7299069010ab42d9882abf45d0627f903453aa918c0911","PDF page 29"),
             "Insurance rebid file","Signed replacement policy",None,("county-bid-audit","af5af5afc58e110dec7299069010ab42d9882abf45d0627f903453aa918c0911","PDF page 199, prior-year finding 2024-003")]),
        "County schools": ("school-board", [("school-contract-approvals","f64cd13be27dcb195c1de66579a9047be0116652e436d7ad130e5d720160a186","Items 3.A.(2)–(10) · Board Meeting & Executive Minutes for Approval"),"Adopted contract minutes",
             None,"Roof award file","Signed amendment",None,("school-time-records","af5af5afc58e110dec7299069010ab42d9882abf45d0627f903453aa918c0911","PDF page 199 · Summary Schedule of Prior-year Findings")])
    }
    runs = data["meeting-log"]["runs"]
    latest = max(runs,key=lambda r: local(r["checked_at"]),default=None)
    output = []
    for agency,(source_id,items) in samples.items():
        count = sum(isinstance(item,tuple) for item in items)
        listing = ""
        if latest:
            src = next((s for s in latest["sources"] if s["id"]==source_id),None)
            if src:
                listing = f'<p>Meeting index · {date_text(latest["checked_at"])} · {escape(src["status"])}</p>'
        rows = []
        for category,item in zip(categories,items):
            label = "Untested"
            if isinstance(item,tuple):
                key, digest, locator = item
                records = [r for r in cases[key]["evidence"] if r.get("sha256") == digest and r["locator"] == locator]
                if len({(r["title"],r["url"]) for r in records}) != 1:
                    raise ValueError("Recheck the scorecard reference for " + key)
                ref = records[0]
                if not ref["url"].startswith("https://"):
                    raise ValueError("Invalid source")
                label = (f'<a href="{escape(ref["url"])}">Record linked · {escape(ref["locator"])}</a>'
                         f'<small>{escape(ref["title"])}</small><a href="../issues/{key}/">Read the context</a>')
            elif item:
                label = "Open · " + escape(item)
            rows.append(f'<div><dt>{category}</dt><dd>{label}</dd></div>')
        output.append(f'<section><h2>{agency}</h2><strong>{count} of 7 categories have a linked example</strong>'
                      + listing + '<dl class="sample-grid">'+''.join(rows)+'</dl></section>')
    return ''.join(output)


def live_coverage(data):
    entries=catalog(data)
    latest={}
    for check in sorted(data["log"]["attempts"],key=lambda r:local(r["checked_at"])):
        latest[check["task_id"]]=check
    as_of=local(data["log"]["as_of"])
    panels=[]
    for label in ["City","County","Schools","Other and shared"]:
        def category(tags):
            areas=set(tags)&{"City","County","Schools"}
            return next(iter(areas)) if len(areas)==1 else "Other and shared"
        subset=[k for k,v in entries.items() if category(v[2])==label]
        if not subset:
            continue
        records=[latest[k] for k in subset if k in latest]
        incomplete=sum(limited(r) for r in records)
        matches=sum(r["status"]=="candidate_for_review" for r in records)
        due=sum(bool(r.get("next_due")) and local(r["next_due"])<=as_of for r in records)
        rows=[]
        for k in subset:
            title,route,_=entries[k]
            r=latest.get(k)
            result="No receipt yet"
            if r:
                result=RESULTS.get(r["status"],"Other result")
                if limited(r) and r["status"]=="candidate_for_review":
                    result+=" · Incomplete coverage"
                result+=" · "+date_text(r["checked_at"])
            rows.append(f'<li><a href="../{escape(route)}">{escape(title)}</a><br>{escape(result)}</li>')
        panels.append(f'<details class="coverage-body"><summary>{label} · {len(records)} of {len(subset)} checked</summary>'
                      f'<p>{incomplete} incomplete · {matches} possible matches · {due} due by the log date</p>'
                      + '<ol>'+''.join(rows)+'</ol></details>')
    trend=[]
    runs=sorted(data["meeting-log"]["runs"],key=lambda r:local(r["checked_at"]))
    for code,name in OFFICES.items():
        attempts=[(r["checked_at"],s) for r in runs for s in r["sources"] if s["id"]==code]
        if not attempts:
            continue
        stamp,src=attempts[-1]
        success=sum(s["status"]=="checked" for _,s in attempts)
        trend.append(f'<div><dt>{name}</dt><dd>{success} of {len(attempts)} checks read the index'
                     f'<small>Latest · {escape(src["status"])} · {date_text(stamp)}</small></dd></div>')
    return (f'<h2 id="coverage">What we could check</h2><p>Through {date_text(data["log"]["as_of"])} · {len(entries)} assignments. '
            'A possible match can also have incomplete coverage. A late check is our responsibility. '
            'These counts measure Watchdog’s access, not government compliance.</p>'+''.join(panels)+
            '<h2>Index access over time</h2><p>Every recorded attempt, including manual checks. Reading an index tells us '
            'which links appeared. It cannot establish what the attachments say.</p><dl class="sample-grid">'+
            ''.join(trend)+'</dl><p><a href="../activity/#meeting-checks">Inspect the dated runs</a></p>')


def build(site, now=None):
    today = (now or datetime.now(CENTRAL)).astimezone(CENTRAL).date()
    data = {name:json.loads((site/"research"/(name+".json")).read_text())
            for name in ("cases","grants","log","tasks","lead-assignments","calendar","meeting-log","request-status")}
    replace_region(site/"scorecard/index.html","scorecard",scorecard(data)+live_coverage(data))
    changes = updates(data)
    last = weekly(site,changes,today,data["calendar"]["events"])
    def rows(prefix, entries):
        return '<ol class="news-list">' + "".join(
            f'<li data-updated="{escape(stamp)}"><time datetime="{escape(stamp)}">{date_text(stamp)}</time>'
            f'<a href="{prefix}{escape(route)}">{escape(title)}</a><span>{escape(state)}</span></li>'
            for stamp,title,state,route,_ in entries) + '</ol>'
    latest = {}
    for row in sorted(data["log"]["attempts"],key=lambda x: local(x["checked_at"])):
        latest[row["task_id"]] = row
    counts = Counter(r["status"] for r in latest.values())
    unique = {s["sha256"] for r in latest.values() for s in r.get("sources",[]) if s.get("sha256")}
    public = data["request-status"]
    metrics = '<div class="results-grid">' + "".join(
        f'<div><strong>{v:,}</strong>{label}</div>' for v,label in [
            (len(latest),"Assignments checked"),(len(unique),"Distinct source files or pages in latest checks"),
            (counts["partial_coverage"],"Partial checks"),(counts["source_unavailable"],"Sources unavailable"),
            (counts["candidate_for_review"],"Possible matches"),(len(public["cases"]),"Cases with request updates")]) + "</div>"
    overlap=sum(limited(r) and r["status"]=="candidate_for_review" for r in latest.values())
    metrics+=f'<p>{overlap} of the possible matches also had incomplete coverage. <a href="../scorecard/">See all assigned checks by government</a>.</p>'
    grants = data["grants"]["records"]
    community = next(c for c in data["cases"]["cases"] if c["id"]=="county-community-funding")
    lines = community["appropriation_lines"] + community["city_funding"]["appropriation_lines"]
    paid = sum(line.get("accounting",{}).get("received",{}).get("cents",0)>0 for line in lines)
    delivered = sum("delivery" in g["proof"] for g in grants)
    verified = sum(g.get("review",{}).get("decision")=="verified" for g in grants)
    metrics += f'<h2>What the records establish</h2><ul><li>{paid} of {len(lines)} <a href="../money/">funding lines</a> have evidence that a recipient received money. An unknown amount is never counted as zero dollars.</li><li>{delivered} of {len(grants)} <a href="../grants/">funding entries</a> have delivery evidence. {verified} have verified closeout. This register also includes applications and loans.</li><li>{counts["editor_closed"]} assignments have an editor’s closure as their latest result. <a href="../standards/#outcomes">See the independent audit outcomes</a>.</li></ul>'
    metrics += f'<p>Latest result per assignment, through {date_text(data["log"]["as_of"])}. A source can serve several assignments. <a href="../research/log.json">Inspect the log</a></p>'
    replace_region(site/"progress/index.html","metrics",metrics+rows("../",changes[:40]))
    distinct = {}
    for item in changes:
        distinct.setdefault(item[3], item)
    replace_region(site/"index.html","news",rows("./", list(distinct.values())[:3]))
    friday = [r for r in changes if edition(local(r[0]).date())==last]
    highlights = {}
    for item in friday:
        highlights.setdefault(item[3],item)
    issue = f"<h2>Friday, {last:%B %-d, %Y}</h2>" + rows("../",list(highlights.values())[:12]) if last else "<p>No completed edition yet.</p>"
    if len(highlights)>12:
        issue+=f'<details><summary>Read {len(highlights)-12} more updates</summary>'+rows("../",list(highlights.values())[12:])+'</details>'
    replace_region(site/"friday/index.html","edition",issue)
    for case in data["cases"]["cases"]:
        history = [latest[key] for key in case["task_ids"] if key in latest]
        if not history:
            continue
        recent = max(history,key=lambda r:local(r["checked_at"]))
        due = min((local(r["next_due"]) for r in history if r.get("next_due")), default=None)
        message = f'<strong>Last research check</strong> · {date_text(recent["checked_at"])} · {escape(RESULTS.get(recent["status"],"Receipt recorded"))}'
        if due:
            message += f' · <span data-due="{due.isoformat()}">Next check due {due:%b %-d, %Y at %-I:%M %p %Z}</span>'
        message += ' · <a href="#roadmap">See the evidence plan</a>'
        replace_region(site/"issues"/case["id"]/"index.html","freshness",message)


if __name__ == "__main__":
    build(Path(sys.argv[1]))
