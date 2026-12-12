"""Read-only external check of public Watchdog schedules. Requires Python 3.10+."""
import argparse
from datetime import datetime, timedelta, timezone
import json
import os
from pathlib import Path
import sys
import tempfile
from urllib.error import URLError
from urllib.request import Request, urlopen
from zoneinfo import ZoneInfo

REPO = "Them1stocles/warren-county-watchdog-public"
API = f"https://api.github.com/repos/{REPO}/actions"
CENTRAL = ZoneInfo("America/Chicago")
# GitHub schedule windows use UTC. Test these against the checked-in workflows.
SCHEDULES = {
    "charity.yml": (37, (1, 7, 13, 19), None),
    "electricity-review.yml": (17, (14,), None),
    "legislature-monitor.yml": (47, (0, 6, 12, 18), None),
    "meeting-review.yml": (43, (2, 8, 14, 20), None),
    "participation-review.yml": (37, (15,), 0),  # Monday
    "request-inbox.yml": (17, (13,), None),
    "research.yml": (17, (1, 7, 13, 19), None),
}
ADVICE = {
    "rerun": "The last scheduled event was rerun. Await a fresh automatic first attempt.",
    "failed_and_overdue": "Inspect the last job failure and confirm why no newer scheduled job started.",
    "disabled": "Check the workflow status and repository policy with the owner.",
    "overdue": "Inspect the scheduler and latest source receipt. A manual run cannot establish scheduled coverage.",
    "stuck": "Inspect queued or running jobs and their time limits.",
    "failed": "Inspect the failed steps and coverage receipts before relying on the last published edition.",
    "unavailable": "Retry the read-only GitHub API check and verify its rate limit or service status.",
    "recovered": "The scheduled job succeeded. Review its source coverage separately.",
}


def read_api(route):
    request = Request(API + route, headers={"User-Agent": "WatchdogScheduleHealth/1"})
    with urlopen(request, timeout=12) as response:
        content = response.read(2_000_001)
    if len(content) > 2_000_000:
        raise ValueError("Schedule response exceeded the reader limit")
    return json.loads(content)


def timestamp(value):
    result = datetime.fromisoformat(value.replace("Z", "+00:00"))
    if result.tzinfo is None:
        raise ValueError("Schedule time is missing a zone")
    return result.astimezone(timezone.utc)


def due_slot(name, now, grace):
    cutoff = now.astimezone(timezone.utc) - grace
    minute, hours, weekday = SCHEDULES[name]
    for offset in range(8):
        day = cutoff - timedelta(days=offset)
        if weekday is not None and day.weekday() != weekday:
            continue
        for hour in reversed(hours):
            slot = day.replace(hour=hour, minute=minute, second=0, microsecond=0)
            if slot <= cutoff:
                return slot
    raise ValueError("Unrecognized schedule")


def inspect_workflow(name, workflow, runs, now, grace):
    due = due_slot(name, now, grace)
    result = {
        "workflow": name, "slot_after_grace": due.isoformat(),
        "url": f"https://github.com/{REPO}/actions/workflows/{name}?query=event%3Aschedule"
    }
    if workflow["state"] != "active":
        return dict(result, status="disabled")
    eligible = [run for run in runs if run["event"] == "schedule" and not run.get("display_title", "").startswith("Backup check · ")
                and run["head_branch"] == "main" and run["workflow_id"] == workflow["id"]
                and run["repository"]["full_name"] == REPO]
    latest = max(eligible, key=lambda run: timestamp(run["created_at"]), default=None)
    enrolled = timestamp(workflow["created_at"])
    if enrolled > now + timedelta(minutes=1):
        return dict(result, status="unavailable")
    if not latest:
        return dict(result, status="pending" if enrolled > due else "overdue")
    started = timestamp(latest["created_at"])
    if (started > now + timedelta(minutes=1) or started < enrolled or
            type(latest.get('run_attempt')) is not int or latest['run_attempt'] < 1):
        return dict(result, status="unavailable")
    result.update(run_id=int(latest["id"]), started=started.isoformat(),
                  attempt=int(latest["run_attempt"]), conclusion=latest["conclusion"],
                  url=f"https://github.com/{REPO}/actions/runs/{int(latest['id'])}")
    if started < due:
        failed = latest["status"] == "completed" and latest["conclusion"] != "success"
        status = "failed_and_overdue" if failed else "overdue"
    elif latest["run_attempt"] > 1:
        status = "rerun"
    elif latest["status"] != "completed":
        status = "stuck" if now - started > timedelta(minutes=60) else "in_progress"
    elif latest["conclusion"] == "success":
        status = "healthy"
    else:
        status = "failed"
    return dict(result, status=status)


def check(now, grace, reader=read_api):
    workflows = reader("/workflows?per_page=100")["workflows"]
    by_path = {w["path"]: w for w in workflows}
    # One bounded feed generally covers all daily and six-hour monitors.
    # The weekly monitor may need one extra lookup.
    runs = reader("/runs?branch=main&event=schedule&per_page=100")["workflow_runs"]
    results = []
    for name in SCHEDULES:
        workflow = by_path.get(".github/workflows/" + name)
        if not workflow:
            results.append({"workflow": name, "status": "unavailable"})
            continue
        try:
            selected = runs
            if len(runs) == 100 and not any(run["workflow_id"] == workflow["id"] and not run.get("display_title", "").startswith("Backup check · ") for run in runs):
                selected = reader(f"/workflows/{name}/runs?event=schedule&branch=main&per_page=12")["workflow_runs"]
            results.append(inspect_workflow(name, workflow, selected, now, grace))
        except (OSError, URLError, ValueError, KeyError, TypeError, AttributeError):
            results.append({"workflow": name, "status": "unavailable"})
    return results


def transitions(results, previous):
    current = dict(previous)
    changes = []
    for result in results:
        name, status = result["workflow"], result["status"]
        before = previous.get(name)
        if status in ("pending", "in_progress"):
            continue
        if status == "healthy":
            current.pop(name, None)
            if before:
                changes.append(dict(result, status="recovered", action=ADVICE["recovered"]))
        elif status != before:
            current[name] = status
            changes.append(dict(result, action=ADVICE[status]))
    return current, changes


def save(path, current):
    path.parent.mkdir(parents=True, exist_ok=True, mode=0o700)
    with tempfile.NamedTemporaryFile(mode="w", dir=path.parent, delete=False) as output:
        json.dump(current, output, sort_keys=True)
        output.write("\n")
    os.replace(output.name, path)


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--state", type=Path, help="Private local file used to silence unchanged alerts.")
    parser.add_argument("--json", action="store_true", help="Print every schedule and alert transition.")
    parser.add_argument("--grace-minutes", type=int, default=120, choices=range(0, 361), metavar="0..360")
    args = parser.parse_args()
    now = datetime.now(timezone.utc)
    try:
        previous = json.loads(args.state.read_text()) if args.state and args.state.exists() else {}
        if not isinstance(previous, dict):
            raise ValueError("Invalid state file")
        results = check(now, timedelta(minutes=args.grace_minutes))
        current, changes = transitions(results, previous)
        if args.state:
            save(args.state, current)
    except (OSError, URLError, ValueError, KeyError, TypeError, AttributeError):
        print("Unable to verify schedule health. Check GitHub access, API limits and private state storage.", file=sys.stderr)
        return 2
    if args.json:
        print(json.dumps({"checked_at": now.isoformat(), "checks": results, "changes": changes}, indent=2))
    else:
        for change in changes:
            print(now.astimezone(CENTRAL).strftime("%Y-%m-%d %H:%M %Z"), change["workflow"],
                  change["status"], change["action"], change.get("url", ""))
    return int(any(change["status"] != "recovered" for change in changes))


if __name__ == "__main__":
    sys.exit(main())
