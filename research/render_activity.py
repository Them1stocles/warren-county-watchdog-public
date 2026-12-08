"""Render the public activity page from the same public receipts used by the dossiers."""
import json
import re
import sys
from datetime import datetime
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
        rows.append(f'<li><strong>{link(source["url"], source["label"])}</strong><p>{text(source["summary"])}</p></li>')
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
    return routes


def task_row(task, latest, route):
    title, ident = text(task["title"]), text(task["id"])
    heading = f'<a href="{text(route)}">{title}</a>' if route else title
    result = TASK_STATES[latest["status"]] if latest and latest["status"] in TASK_STATES else "Awaiting a check"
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
            f'<p class="work-dates">Last checked {last}<br>Next check due {next_check}</p>{detail}</article>')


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
            '<a href="#lead-checks">Follow a lead</a></nav>' + meeting_section(meetings)
            + f'<section id="lead-checks"><h2>Follow a lead</h2><p>{len(tasks)} assignments, ordered by their next check. '
            'All dates use Central time. A due check can wait for the next worker run.</p>'
            '<div id="activity-filter" hidden><label for="activity-search">Find a topic, office or record</label>'
            '<input type="search" id="activity-search" placeholder="For example, insurance"><p id="activity-count" role="status"></p></div>'
            + entries + '</section></div>')


def build(site):
    target = site / "activity/index.html"
    page = target.read_text()
    if page.count(START) != 1 or page.count(END) != 1:
        raise ValueError("Missing activity page template")
    top, rest = page.split(START)
    _, bottom = rest.split(END)
    target.write_text(top + START + render(site) + END + bottom)


if __name__ == "__main__":
    build(Path(sys.argv[1]))
