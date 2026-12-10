"""Publish coverage of the six declared government indexes. Source content stays private."""
import argparse
from datetime import datetime, timedelta, timezone
from zoneinfo import ZoneInfo
import json
import os
from pathlib import Path
import re

DIR = Path(__file__).resolve().parent
REPOSITORY = "Them1stocles/warren-county-watchdog-public"
LABELS = {
    "city-board": "McMinnville Board of Mayor and Aldermen",
    "city-committees": "McMinnville city committees",
    "county-minutes": "Warren County Commission minutes",
    "school-board": "Warren County Board of Education",
    "city-bids": "McMinnville bid notices",
    "city-finance": "McMinnville finance reports",
}
COUNTS = ("listed_records", "newly_listed", "no_longer_listed", "changed_listing_dates")
REASONS = {
    "county_authority_changed": ("limited", "The county page did not confirm the expected docket and minutes folder."),
    "county_minutes_path_changed": ("limited", "The county’s folder did not confirm the current full-court minutes archive."),
    "county_year_unverified": ("limited", "The current year’s full-court minutes folder could not be uniquely identified."),
    "no_documents_listed": ("limited", "The index opened. The reader could not identify any matching documents."),
    "size_limit": ("limited", "The source exceeded the download limit."),
    "html_size_limit": ("limited", "The index exceeded the reading limit."),
    "restricted_redirect": ("limited", "The index redirected outside the approved sources."),
    "outside_registry": ("limited", "The linked location was outside the approved sources."),
    "restricted_429": ("limited", "The source asked the worker to slow down."),
    "run_budget": ("limited", "The run reached its request limit."),
    "empty": ("limited", "The source returned an empty response."),
    "not_verified": ("not_verified", "This run has no verified source receipt."),
    "unavailable": ("unavailable", "The reader could not access the index."),
    "unknown_failure": ("limited", "The reader could not verify the index."),
}


def sources():
    entries = json.loads((DIR / "sources.json").read_text())["sources"]
    return [(s["id"], LABELS[s["id"]], s["url"]) for s in entries if s["id"] in LABELS]


def stamp(dt):
    return dt.astimezone(timezone.utc).isoformat(timespec="seconds").replace("+00:00", "Z")


def parsed(s):
    if not isinstance(s, str) or not re.fullmatch(r"\d{4}-\d\d-\d\dT\d\d:\d\d:\d\dZ", s):
        raise ValueError("Invalid receipt timestamp")
    return datetime.fromisoformat(s.replace("Z", "+00:00"))


def next_slot(checked_at):
    current = parsed(checked_at)
    for offset in (0, 1):
        for hour in (2, 8, 14, 20):
            slot = (current + timedelta(days=offset)).replace(hour=hour, minute=43, second=0)
            if slot > current:
                return stamp(slot)


def clean_reason(status):
    if status in REASONS or status == "checked":
        return status
    if isinstance(status, str) and re.fullmatch(r"(http_[0-9]{3}|restricted_(401|403))", status):
        return "unavailable"
    return "unknown_failure"


def displayed_source(source, reason, counts):
    ident, label, url = source
    if set(counts) != set(COUNTS):
        raise ValueError("Invalid source totals")
    if any(v is not None and (type(v) is not int or not 0 <= v <= 1_000_000) for v in counts.values()):
        raise ValueError("Invalid source total")
    if reason == "checked":
        total = counts["listed_records"]
        if total is None:
            raise ValueError("Missing inventory total")
        summary = f"The reader found {total:,} matching document links."
        if counts["newly_listed"] is None:
            summary += " A comparable earlier inventory is unavailable."
        else:
            if any(value is None for value in counts.values()):
                raise ValueError("Incomplete comparison")
            new, gone, changed = (counts[k] for k in COUNTS[1:])
            if new or gone or changed:
                summary += (f" Compared with the previous successful check, {new:,} appeared, "
                            f"{gone:,} left the index and {changed:,} had a different listing date.")
            else:
                summary += " The links and listing dates matched the previous successful check."
        status = "checked"
    else:
        status, summary = REASONS[reason]
        if any(v is not None for v in counts.values()):
            raise ValueError("An incomplete source cannot report an inventory")
    return {"id": ident, "label": label, "url": url, "status": status, "summary": summary, **counts}


def evidence(state, previous, checked_at):
    """Only prior and current index inventories contribute to the outward projection."""
    if state.get("as_of") != checked_at:
        raise ValueError("Private receipt timestamp differs from the state")
    outcomes = []
    for ident, _, _ in sources():
        current = state["indexes"].get(ident, {})
        old = previous.get("indexes", {}).get(ident, {})
        reason = clean_reason(current.get("status")) if current.get("last_checked") == checked_at else "not_verified"
        counts = dict.fromkeys(COUNTS)
        if reason == "checked" and current.get("last_ok") == checked_at:
            seen = current["seen"]
            visible = set(seen).difference(current.get("unlisted", []))
            counts["listed_records"] = current["published_links"]
            comparable = (ident != "county-minutes" or
                          current.get("county_provenance", {}).get("path") == old.get("county_provenance", {}).get("path"))
            if old.get("last_ok") and comparable:
                before = old["seen"]
                visible_before = set(before).difference(old.get("unlisted", []))
                counts.update(newly_listed=len(visible - visible_before),
                              no_longer_listed=len(visible_before - visible),
                              changed_listing_dates=sum(before[key] != seen[key] for key in visible & visible_before))
        elif reason == "checked":
            reason = "not_verified"
        row = {"id": ident, "reason": reason, **counts}
        if ident == "county-minutes" and reason == "checked":
            trail = current.get("county_provenance", {})
            if trail.get("year") == parsed(checked_at).astimezone(ZoneInfo("America/Chicago")).year and len(trail.get("path", [])) == 4:
                row["verified_year"] = trail["year"]
        outcomes.append(row)
    return outcomes


def run_info(env):
    run, attempt, event = (env.get(k, "") for k in ("GITHUB_RUN_ID", "GITHUB_RUN_ATTEMPT", "GITHUB_EVENT_NAME"))
    if (env.get("GITHUB_REPOSITORY", "").lower() != REPOSITORY.lower() or event not in ("workflow_dispatch", "schedule")
            or not re.fullmatch(r"\d{1,23}", run) or not re.fullmatch(r"[1-9]\d{0,5}", attempt)):
        raise ValueError("Unexpected workflow attribution")
    return run, int(attempt), event


def compose(observation, result, env, now):
    run, attempt, event = run_info(env)
    if result == "success":
        if (observation["run_id"] != run or observation["event"] != event
                or type(observation["attempt"]) is not int or not 1 <= observation["attempt"] <= attempt):
            raise ValueError("Unverified source check identity")
        # Rerunning only the publisher can reuse a successful check from an earlier attempt.
        attempt = observation["attempt"]
        checked = observation["checked_at"]
        checks = observation["outcomes"]
    else:
        checked = stamp(now)
        checks = [{"id": s[0], "reason": "not_verified", **dict.fromkeys(COUNTS)} for s in sources()]
    registry = sources()
    if len(checks) != len(registry) or [s["id"] for s in checks] != [s[0] for s in registry]:
        raise ValueError("Unrecognized coverage")
    rows = [displayed_source(s, c["reason"], {k: c[k] for k in COUNTS}) for s, c in zip(registry, checks)]
    for row, check in zip(rows, checks):
        if "verified_year" in check:
            year = check["verified_year"]
            if row["id"] != "county-minutes" or check["reason"] != "checked" or type(year) is not int or year != parsed(checked).astimezone(ZoneInfo("America/Chicago")).year:
                raise ValueError("Unexpected county coverage year")
            county = next(s for s in json.loads((DIR / "sources.json").read_text())["sources"] if s["id"] == "county-minutes")
            row["authority_url"] = county["authority"]
            row["parent_url"] = "https://drive.google.com/drive/folders/" + county["official_folder"]
            row["summary"] += f" Verified the county page, its docket folder and the {year} full-court minutes listing. This count covers listed PDFs for that year."
    return {"run_id": run, "attempt": attempt, "event": event, "status": "completed" if result == "success" else "failed",
            "checked_at": checked, "next_scheduled_at": next_slot(checked),
            "run_url": f"https://github.com/{REPOSITORY}/actions/runs/{run}/attempts/{attempt}", "sources": rows}


def merge(ledger, receipt):
    if ledger.get("schema_version") != 1 or not isinstance(ledger.get("runs"), list):
        raise ValueError("Unknown meeting ledger")
    for old in ledger["runs"]:
        if (old["run_id"], old["attempt"]) == (receipt["run_id"], receipt["attempt"]):
            # A failed attempt's timestamp is the observation of failure; keep the earliest.
            if old != receipt and not (old["status"] == receipt["status"] == "failed"):
                raise ValueError("The public run already has a different result")
            return
    ledger["runs"].append(receipt)
    ledger["runs"].sort(key=lambda r: (r["checked_at"], int(r["run_id"]), r["attempt"]))


def main():
    parser = argparse.ArgumentParser()
    commands = parser.add_subparsers(dest="action", required=True)
    project = commands.add_parser("project")
    project.add_argument("directory", type=Path)
    project.add_argument("previous", type=Path)
    public = commands.add_parser("append")
    public.add_argument("ledger", type=Path)
    args = parser.parse_args()
    env = os.environ
    if args.action == "project":
        run, attempt, event = run_info(env)
        source = json.loads((args.directory / f"runs/{run}-{attempt}.json").read_text())
        expected = f"https://github.com/{REPOSITORY}/actions/runs/{run}/attempts/{attempt}"
        if source["url"] != expected or source["event"] != event:
            raise ValueError("The private run attribution differs")
        state = json.loads((args.directory / "state.json").read_text())
        previous = json.loads(args.previous.read_text())
        if source["revision"] != state["revision"] or state["revision"] != previous.get("revision", 0) + 1:
            raise ValueError("The private snapshots are not consecutive")
        outcomes = evidence(state, previous, source["checked_at"])
        safe = {"run_id": run, "attempt": attempt, "event": event, "checked_at": source["checked_at"], "outcomes": outcomes}
        compose(safe, "success", env, None)  # Validate every outward field before writing any output.
        print(json.dumps(safe, separators=(",", ":")))
    else:
        result = env["MEETING_RESULT"]
        if result not in ("success", "failure", "cancelled"):
            raise ValueError("Unknown worker outcome")
        observation = json.loads(env.get("MEETING_RECEIPT") or "{}")
        row = compose(observation, result, env, datetime.now(timezone.utc))
        ledger = json.loads(args.ledger.read_text())
        merge(ledger, row)
        args.ledger.write_text(json.dumps(ledger, indent=2) + "\n")


if __name__ == "__main__":
    main()
