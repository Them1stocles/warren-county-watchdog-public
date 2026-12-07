"""Confirm a real completed meeting workflow reached both signed-out Pages surfaces."""
import argparse
import json
import os
import time
from html.parser import HTMLParser
from urllib.request import Request, urlopen

PUBLIC = "https://them1stocles.github.io/warren-county-watchdog-public/"
API = "https://api.github.com/repos/Them1stocles/warren-county-watchdog-public/actions/runs/"


class Receipts(HTMLParser):
    def __init__(self):
        super().__init__()
        self.runs = set()

    def handle_starttag(self, tag, attrs):
        attrs = dict(attrs)
        if tag == "article" and attrs.get("data-run-id"):
            self.runs.add((attrs["data-run-id"], attrs.get("data-trigger"), attrs.get("data-run-attempt")))


def fetch(url, token=None):
    headers = {"User-Agent": "Watchdog-public-receipt-verifier/1", "Cache-Control": "no-cache"}
    if token:
        headers["Authorization"] = "Bearer " + token
    with urlopen(Request(url, headers=headers), timeout=12) as response:
        return response.read()


def verify(run_id, attempt, expected, rounds):
    run = json.loads(fetch(f"{API}{run_id}/attempts/{attempt}", os.getenv("GH_TOKEN")))
    if (run["name"] != "Review new government meetings" or run["id"] != int(run_id)
            or run["event"] != expected or run["status"] != "completed"
            or run["head_branch"] != "main" or run["head_repository"]["full_name"].lower() != "them1stocles/warren-county-watchdog-public"):
        raise ValueError("GitHub execution metadata differs from the expected run")
    for retry in range(rounds):
        try:
            cache_key = f"?receipt={run_id}-{attempt}-{retry}"
            log = json.loads(fetch(PUBLIC + "research/meeting-log.json" + cache_key))
            receipt = next(r for r in log["runs"] if str(r["run_id"]) == run_id and str(r["attempt"]) == attempt)
            page = Receipts()
            page.feed(fetch(PUBLIC + "activity/" + cache_key).decode())
            if receipt["event"] != expected or (run_id, expected, attempt) not in page.runs:
                raise ValueError("Public run receipt has not appeared on the activity page")
            if receipt["status"] == "completed" and run["conclusion"] != "success":
                raise ValueError("Public success differs from the GitHub result")
            return {"run_url": run["html_url"], "trigger": expected, "conclusion": run["conclusion"],
                    "created_at": run["created_at"], "receipt": receipt["status"], "source_count": len(receipt["sources"]),
                    "checked_at": receipt["checked_at"], "next_scheduled_at": receipt["next_scheduled_at"],
                    "verified_page": PUBLIC + "activity/"}
        except (StopIteration, ValueError, OSError):
            if retry + 1 == rounds:
                raise
            time.sleep(8)


if __name__ == "__main__":
    parser = argparse.ArgumentParser()
    parser.add_argument("run_id", type=int)
    parser.add_argument("attempt", type=int)
    parser.add_argument("expected", choices=["schedule", "workflow_dispatch"])
    args = parser.parse_args()
    print(json.dumps(verify(str(args.run_id), str(args.attempt), args.expected, 12), indent=2))
