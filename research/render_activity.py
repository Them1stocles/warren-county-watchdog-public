"""Render the public activity page from the same public receipts used by the dossiers."""
import json
import re
import sys
from datetime import datetime, timedelta, timezone
from html import escape
from pathlib import Path
from urllib.parse import urlsplit
from zoneinfo import ZoneInfo

ZONE = ZoneInfo("America/Chicago")
START, END = "<!-- activity:start -->", "<!-- activity:end -->"
TASK_STATES = {
    "candidate_for_review": "Possible match to review", "waiting_for_record": "Still seeking a record",
    "partial_coverage": "Some records checked", "source_unavailable": "Source unavailable",
    "editor_closed": "Closed with evidence", "editor_reopened": "Reopened",
}
WORKFLOW = "https://github.com/Them1stocles/warren-county-watchdog-public/actions/workflows/meeting-review.yml"


def text(value):
    return escape(str(value), quote=True)


def link(url, label):
    target = urlsplit(url)
    if target.scheme != "https" or not target.netloc or target.username or target.password:
        return text(label)
    return f'<a href="{text(url)}" rel="noreferrer">{text(label)}</a>'


def stamp(value):
    if not value:
        return "Date pending"
    date = datetime.fromisoformat(value.replace("Z", "+00:00")).astimezone(ZONE)
    label = f"{date:%b} {date.day}, {date.year} · {date:%I:%M %p %Z}".replace("· 0", "· ")
    return f'<time datetime="{text(value)}">{label}</time>'


def meeting_run(run):
    origin = "Automatic schedule" if run["event"] == "schedule" else "Manual start"
    if int(run["attempt"]) > 1:
        origin = "Rerun of scheduled check" if run["event"] == "schedule" else "Rerun of manual check"
    complete = run["status"] == "completed"
    label = "Check completed" if complete else "Check failed"
    rows = []
    for source in run["sources"]:
        path = ""
        if source.get("authority_url") and source.get("parent_url"):
            path = '<p>' + link(source["authority_url"], "County Commission page") + ' → ' + link(source["parent_url"], "Docket and minutes folder") + ' → ' + link(source["url"], "Full-court minutes") + '</p>'
        rows.append(f'<li><strong>{link(source["url"], source["label"])}</strong><p>{text(source["summary"])}</p>{path}</li>')
    return (f'<article class="run-card" data-run-id="{text(run["run_id"])}" data-trigger="{text(run["event"])}" data-run-attempt="{text(run["attempt"])}">'
            f'<p class="origin">{origin} · {label}</p><h3>{stamp(run["checked_at"])}</h3>'
            f'<ul class="channels">{"".join(rows)}</ul><p class="run-foot">{link(run["run_url"], "Verify this run on GitHub")}'
            f' · Next scheduled slot {stamp(run["next_scheduled_at"])}</p></article>')


def meeting_section(runs):
    latest = runs[-1] if runs else None
    scheduled = next((run for run in reversed(runs) if run["event"] == "schedule" and int(run["attempt"]) == 1), None)
    if scheduled:
        outcome = 'completed' if scheduled['status'] == 'completed' else 'failed'
        verification = f'Latest automatic run {outcome} · {stamp(scheduled["checked_at"])} · ' + link(scheduled["run_url"], "Open its execution record")
    else:
        verification = "Awaiting the first automatic meeting-check receipt."
    content = meeting_run(latest) if latest else '<p>The first source-by-source receipt will appear here when published.</p>'
    older = "".join(meeting_run(run) for run in reversed(runs[-24:-1]))
    if older:
        content += '<details class="older-runs"><summary>Recent meeting checks</summary>' + older + '</details>'
    return ('<section id="meeting-checks"><h2>Meeting checks</h2><p class="auto-proof">' + verification + '</p>'
            + content + f'<p class="run-foot">GitHub checks the official indexes every six hours. {link(WORKFLOW, "See queued, running and completed checks")} · <a href="../research/meeting-log.json">Download all meeting receipts</a></p></section>')


def task_routes(site):
    routes = {}
    for directory in ("issues", "contractors", "purchasing", "appointments", "county-commission", "grants", "research/assignments"):
        for page in sorted((site / directory).rglob("index.html")):
            ids = re.search(r'data-task-ids="([a-z0-9 -]+)"', page.read_text())
            if ids:
                for ident in ids.group(1).split():
                    routes.setdefault(ident, "../" + page.parent.relative_to(site).as_posix() + "/")
    grants_path = site / "research/grants.json"
    if grants_path.is_file():
        grants = json.loads(grants_path.read_text())
        for entry in grants["records"]:
            routes[entry["task_id"]] = "../grants/#" + entry["id"]
        for ident in grants.get("inventory_task_ids", []):
            routes[ident] = "../grants/#coverage"
    return routes


def task_row(task, latest, route):
    title, ident = text(task["title"]), text(task["id"])
    heading = f'<a href="{text(route)}">{title}</a>' if route else title
    result = TASK_STATES[latest["status"]] if latest and latest["status"] in TASK_STATES else "Awaiting a check"
    last_label = "Last checked"
    if latest and latest["sources"] and all(source["status"] == "deferred" for source in latest["sources"]):
        result = "Queued for retrieval"
        last_label = "Last attempt"
    last = stamp(latest["checked_at"]) if latest else "No receipt yet"
    due = latest.get("next_due") if latest else task.get("review_at")
    next_check = stamp(due) if due else ("Closed" if latest and latest["status"] == "editor_closed" else "Date pending")
    evidence = task.get("evidence") or []
    finding = ""
    if evidence:
        item = evidence[0]
        finding = (f'<p><strong>What the records show.</strong> {text(item["observation"])} '
                   f'{text(item.get("limitation", ""))} {link(item["url"], item["locator"])}</p>')
    detail = ""
    if latest:
        receipts = "".join(f'<li>{link(s["url"], s["title"])} · {text(s.get("locator") or "Official source")}'
                           f'<p>{text(s["detail"])}</p></li>' for s in latest["sources"])
        detail = f'<details><summary>Records checked ({len(latest["sources"])})</summary><ul>{receipts}</ul></details>'
    summary = text(latest["summary"]) if latest else "The first completed check will appear here."
    return (f'<article class="work-row" id="{ident}"><p class="origin">{text(task["owner"])} · {text(result)}</p>'
            f'<h3>{heading}</h3><p>{summary}</p>{finding}<p><strong>Still to check.</strong> {text(task["evidence_standard"])}</p>'
            f'<p class="work-dates">{last_label} {last}<br>Next check due {next_check}</p>{detail}</article>')


def render(site):
    def load(name):
        return json.loads((site / "research" / name).read_text())
    log = load("log.json")
    meetings = load("meeting-log.json")["runs"]
    tasks = load("tasks.json")["tasks"]
    latest = {}
    for row in log["attempts"]:
        latest[row["task_id"]] = row
    routes = task_routes(site)
    tasks.sort(key=lambda t: (latest.get(t["id"], {}).get("next_due") or "9999", t["title"]))
    observed = max([log.get("as_of") or ""] + [run["checked_at"] for run in meetings])
    entries = "".join(task_row(t, latest.get(t["id"]), routes.get(t["id"])) for t in tasks)
    return (f'<div id="research-activity" data-edition="{text(observed)}"><header class="page-heading">'
            '<p class="eyebrow">Warren County Watchdog</p><h1>Research activity</h1><p class="lead">See which public records we checked, '
            'what they tell us, and when we’ll look again.</p></header><p id="fresh-edition" hidden>'
            '<a href="">New receipts are available. Read the latest checks.</a></p>'
            '<nav class="activity-jumps" aria-label="On this page"><a href="#meeting-checks">Meeting checks</a>'
            '<a href="#lead-checks">Follow a lead</a><a href="../issues/county-community-funding/#recipient-list">City and county funding checks</a><a href="#resident-help-review">Resident participation review</a></nav>'
            + '<section id="resident-help-review"><h2>Resident participation review</h2>'
              '<p>A separate worker checks the public office, draft message and private return link for each topic. '
              'Its dated report flags contact routes and requests that need an editor’s attention. '
              '<a href="https://github.com/Them1stocles/warren-county-watchdog-public/actions/workflows/participation-review.yml">See review runs and results</a>.</p></section>'
            + meeting_section(meetings)
            + f'<section id="lead-checks"><h2>Follow a lead</h2><p>{len(tasks)} assignments, ordered by their next check. '
            'All dates use Central time. A due check can wait for the next worker run.</p>'
            '<div id="activity-filter" hidden><label for="activity-search">Find a topic, office or record</label>'
            '<input type="search" id="activity-search" placeholder="For example, insurance"><p id="activity-count" role="status"></p></div>'
            + entries + '</section></div>')


def eligible_grant_slot(due, minute=17):
    """First UTC cron slot on or after a receipt's due time (research.yml)."""
    when = datetime.fromisoformat(due.replace("Z", "+00:00")).astimezone(timezone.utc)
    first = when.replace(hour=1, minute=minute, second=0, microsecond=0)
    for hours in (0, 6, 12, 18, 24):
        slot = first + timedelta(hours=hours)
        if slot >= when:
            return slot.isoformat(timespec="seconds").replace("+00:00", "Z")


def grant_check_summary(latest):
    if latest is None:
        return "Queued for a first check. The cloud worker runs roughly every six hours."
    sources = latest["sources"]
    checked = sum(bool(source.get("sha256")) for source in sources)
    waiting = bool(sources) and all(source["status"] == "deferred" for source in sources)
    status = "Queued for another run" if waiting else TASK_STATES.get(latest["status"], "Check recorded")
    origin = {"schedule": "Scheduled run", "workflow_dispatch": "Manually started run"}.get(latest.get("event"), "Worker run")
    origin_link = link(latest["run_url"], origin) if latest.get("run_url") else text(origin)
    last = "Last attempt " + stamp(latest["checked_at"]) + " · " + origin_link
    if latest["status"] == "editor_closed":
        due = "Closed by editorial review."
    elif latest.get("next_due"):
        due = ("Next eligible scheduled run " + stamp(eligible_grant_slot(latest["next_due"]))
               + ". Actual start depends on the cloud queue.")
    else:
        due = "Queued for the next eligible worker run."
    return (f'<p><strong>{text(status)}.</strong> {checked} of {len(sources)} source results returned a document.</p>'
            f'<p>{last}</p><p>{due}</p>')


def update_grant_checks(site):
    target = site / "grants/index.html"
    if not target.is_file():
        return
    latest = {row["task_id"]: row for row in json.loads((site / "research/log.json").read_text())["attempts"]}
    grants = json.loads((site / "research/grants.json").read_text())["records"]
    expected = [row["task_id"] for row in grants]
    pattern = r"(<!-- grant-check:([a-z0-9_-]+) -->).*?(<!-- /grant-check -->)"
    page = target.read_text()
    if sorted(re.findall(r"<!-- grant-check:([a-z0-9_-]+) -->", page)) != sorted(expected):
        raise ValueError("The grants page must have a receipt display for every entry")
    target.write_text(re.sub(pattern, lambda m: m[1] + grant_check_summary(latest.get(m[2])) + m[3], page, flags=re.S))


def funding_check_summary(history):
    if not history:
        return '<p>Queued for a first line-specific check. Earlier desk checks covered groups of recipients.</p>'
    latest = history[-1]
    origin = {"schedule": "Scheduled cloud run", "workflow_dispatch": "Manually started cloud run"}.get(
        latest.get("event"), "Local check" if latest.get("execution") == "local" else "Worker run")
    origin_link = link(latest["run_url"], origin) if latest.get("run_url") else text(origin)
    result = TASK_STATES.get(latest["status"], "Check recorded")
    if latest["status"] == "source_unavailable":
        result = "No conclusive source coverage"
    parts = [f'<p><strong>{text(result)}.</strong> {text(latest["summary"])}</p>',
             f'<p>{origin_link} · {stamp(latest["checked_at"])}</p>']
    if latest.get("funding_scope", {}).get("next_record"):
        parts.append("<p><strong>Next record sought.</strong> " + text(latest["funding_scope"]["next_record"]) + "</p>")
    if latest.get("request_status") == "private_draft_suggested":
        parts.append("<p>Repeated checks left this entry open. The yellow box below has the records request and the office to contact.</p>")
    if latest.get("next_due") and latest["status"] != "editor_closed":
        parts.append('<p>Next eligible cloud check ' + stamp(eligible_grant_slot(latest["next_due"], minute=37))
                     + '. Actual start depends on the cloud queue.</p>')
    if any(s["status"] == "candidate" for s in latest["sources"]):
        parts.append('<p>A reviewer must match the fiscal year, recipient and purpose. One recipient may have multiple funding lines.</p>')
    items = []
    for source in latest["sources"]:
        label = source["title"] + (" (index link)" if source.get("url_role") == "parent_index" else "")
        items.append(f'<li>{link(source["url"], label)} · {text(source["locator"])}. {text(source["detail"])}</li>')
    parts.append('<details><summary>Sources and limits of this check</summary><ul>'
                 + "".join(items) + '</ul></details>')
    if len(history) > 1:
        earlier = []
        for entry in reversed(history[:-1]):
            state = TASK_STATES.get(entry["status"], "Check recorded")
            trigger = {"schedule": "Scheduled cloud run", "workflow_dispatch": "Manually started cloud run"}.get(entry.get("event"), "Worker run")
            origin = link(entry["run_url"], trigger) if entry.get("run_url") else text(trigger)
            earlier.append(f'<li>{stamp(entry["checked_at"])} · {origin} · {text(state)}. {text(entry["summary"])}</li>')
        parts.append('<details><summary>Earlier checks for this line (' + str(len(earlier)) +
                     ')</summary><ol>' + ''.join(earlier) + '</ol></details>')
    return "".join(parts)


def update_funding_checks(site):
    target = site / "issues/county-community-funding/index.html"
    if not target.is_file():
        return
    case = next(c for c in json.loads((site / "research/cases.json").read_text())["cases"]
                if c["id"] == "county-community-funding")
    expected = {f"{prefix}funding-line-{line['section']}-fy{group['funding_period']['end'][:4]}"
                for prefix, group in [("", case), ("city-", case["city_funding"])]
                for line in group["appropriation_lines"]}
    page = target.read_text()
    markers = re.findall(r"<!-- funding-check:([a-z0-9_-]+) -->", page)
    if len(markers) != len(expected) or set(markers) != expected:
        raise ValueError("Each community funding line must have its own check display")
    history = {key: [] for key in expected}
    for row in json.loads((site / "research/log.json").read_text())["attempts"]:
        if row["task_id"] in history:
            history[row["task_id"]].append(row)
    pattern = r"(<!-- funding-check:([a-z0-9_-]+) -->).*?(<!-- /funding-check -->)"
    page = re.sub(pattern, lambda m: m[1] + funding_check_summary(history[m[2]]) + m[3], page, flags=re.S)
    recorded = sum(bool(rows) for rows in history.values())
    scheduled = sum(any(row.get("event") == "schedule" for row in rows) for rows in history.values())
    counts = f'<p><strong>{recorded} of {len(expected)} city and county lines have an individual check receipt.</strong> '
    counts += f'{scheduled} have a receipt from an automatic scheduled run. Open any entry for its sources, limits and next check.</p>'
    target.write_text(re.sub(r"(<!-- funding-coverage -->).*?(<!-- /funding-coverage -->)",
                             lambda m: m[1] + counts + m[2], page, flags=re.S))


def build(site):
    target = site / "activity/index.html"
    page = target.read_text()
    if page.count(START) != 1 or page.count(END) != 1:
        raise ValueError("Missing activity page template")
    top, rest = page.split(START)
    _, bottom = rest.split(END)
    target.write_text(top + START + render(site) + END + bottom)
    update_grant_checks(site)
    update_funding_checks(site)


if __name__ == "__main__":
    build(Path(sys.argv[1]))
