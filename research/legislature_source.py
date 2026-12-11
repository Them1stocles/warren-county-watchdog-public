"""Bounded, read-only discovery from Chi Hack Night's public GA115 legislative dataset.

GitHub serves the provider's published data API and Git transport. Only the two
enrolled JSON formats are materialized, never PDFs or provider workflow code.
The reader emits discovery signals. A named position needs a primary roll call.
"""
from collections import Counter
from datetime import datetime, timedelta, timezone
import hashlib
import json
import os
from pathlib import Path
import re
import stat
import subprocess
import tempfile
import time
from urllib.error import HTTPError, URLError
from urllib.request import HTTPRedirectHandler, Request, build_opener

REPO = "govbot-data/tn-115"
HOME = "https://github.com/" + REPO
API = "https://api.github.com/repos/" + REPO
PREFIX = "country:us/state:tn/sessions/115/bills/"
FILES = ("metadata.json", "vote_event_logs.jsonl")
PATH = re.compile(re.escape(PREFIX) + r"((?:HB|SB|HR|SR|HJR|SJR)[0-9]{1,5})/(metadata\.json|vote_event_logs\.jsonl)")
SHA = re.compile(r"[0-9a-f]{40}")
MEMBERS = {
    "paul-sherrell": ("lower", "Paul Sherrell", "Sherrell"),
    "janice-bowling": ("upper", "Janice Bowling", "Bowling"),
    "paul-bailey": ("upper", "Paul Bailey", "Bailey"),
}
MAX_FILES = 20000
MAX_BYTES = 128 * 1024 * 1024
MAX_FILE_BYTES = 3 * 1024 * 1024


class Gap(Exception):
    """Only reviewed, fixed descriptions may appear in a resident receipt."""


class NoRedirect(HTTPRedirectHandler):
    def redirect_request(self, req, fp, code, msg, headers, newurl):
        return None


def read_api(path, cap):
    req = Request(API + path, headers={"User-Agent": "Warren-County-Watchdog/1.0", "Accept": "application/vnd.github+json"})
    try:
        with build_opener(NoRedirect).open(req, timeout=15) as resp:
            data = resp.read(cap + 1)
            if len(data) > cap:
                raise Gap("The provider inventory exceeded the reader's byte limit.")
            return json.loads(data)
    except HTTPError as exc:
        status = exc.code
        exc.close()
        raise Gap(f"The public GitHub data endpoint returned HTTP {status}.") from None
    except (OSError, URLError, ValueError):
        raise Gap("The public GitHub data inventory could not be read.") from None


def select_files(tree):
    if tree.get("truncated") is not False:
        raise Gap("GitHub returned an incomplete Tennessee file inventory.")
    selected = {}
    for item in tree["tree"]:
        path = item["path"]
        if not path.startswith(PREFIX) or path.split("/")[-1] not in FILES:
            continue
        if (not PATH.fullmatch(path) or path in selected or item["type"] != "blob"
                or item["mode"] != "100644" or not SHA.fullmatch(item["sha"])):
            raise Gap("The provider's legislation file layout changed and needs review.")
        if not 0 < item["size"] <= MAX_FILE_BYTES:
            raise Gap("A legislative record was empty or exceeded the per-file limit.")
        selected[path] = (item["size"], item["sha"])
    if not selected or len(selected) > MAX_FILES or sum(size for size, _ in selected.values()) > MAX_BYTES:
        raise Gap("The legislative records are empty or outside the configured collection budget.")
    return selected


def obtain(root):
    meta = read_api("/commits/main", 3 * 1024 * 1024)
    sha, stamp = meta["sha"], meta["commit"]["committer"]["date"]
    if not SHA.fullmatch(sha):
        raise Gap("GitHub returned an invalid version identifier.")
    date = datetime.fromisoformat(stamp.replace("Z", "+00:00"))
    if date.tzinfo is None:
        raise Gap("The snapshot does not identify its time zone.")
    tree_sha = meta["commit"]["tree"]["sha"]
    if not SHA.fullmatch(tree_sha):
        raise Gap("The repository inventory has an invalid tree identifier.")
    tree = read_api("/git/trees/" + tree_sha + "?recursive=1", 24 * 1024 * 1024)
    if tree.get("sha") != meta["commit"]["tree"]["sha"]:
        raise Gap("The file inventory and commit identify different snapshots.")
    selected = select_files(tree)
    deadline = time.monotonic() + 100
    # Configure a fresh data-only Git directory with no credentials or user hooks.
    env = {"PATH": os.environ["PATH"], "HOME": str(root), "LC_ALL": "C",
           "GIT_CONFIG_NOSYSTEM": "1", "GIT_CONFIG_GLOBAL": os.devnull,
           "GIT_TERMINAL_PROMPT": "0", "GIT_LFS_SKIP_SMUDGE": "1"}
    def git(*args, stdin=None):
        remaining = deadline - time.monotonic()
        if remaining < 1:
            raise Gap("The public dataset exceeded the collection time budget.")
        try:
            subprocess.run(["git", "-c", "core.hooksPath=" + os.devnull, "-c", "maintenance.auto=false",
                            "-c", "protocol.allow=never", "-c", "protocol.https.allow=always", *args],
                           cwd=root, env=env, input=stdin, stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL,
                           timeout=min(remaining, 55), check=True)
        except (subprocess.SubprocessError, OSError):
            raise Gap("The pinned public Git dataset could not be acquired within the budget.") from None
    git("init", "--quiet", ".")
    git("remote", "add", "origin", HOME + ".git")
    git("config", "remote.origin.promisor", "true")
    git("config", "remote.origin.partialclonefilter", "blob:none")
    git("sparse-checkout", "set", "--no-cone", *("/" + PREFIX + "*/" + name for name in FILES))
    git("fetch", "--quiet", "--no-tags", "--depth=1", "--filter=blob:none", "origin", sha)
    git("checkout", "--quiet", "--detach", sha)
    return sha, date, selected


def digest(obj):
    return hashlib.sha256(json.dumps(obj, ensure_ascii=True, separators=(",", ":"), sort_keys=True).encode()).hexdigest()


def normalized(value):
    if not isinstance(value, str) or len(value) > 20000:
        raise Gap("A legislative field requires a format review.")
    return " ".join(value.split())


def chamber_of(bill):
    return "lower" if bill.startswith("H") else "upper"


def compact(value):
    return re.sub(r"\s", "", value)


def member_for(chamber, source_name):
    return next((slug for slug, (house, name, surname) in MEMBERS.items()
                 if house == chamber and source_name in (name, surname)), None)


def validate_source(rows, bill):
    # The provider dataset must explicitly point back to this session and measure.
    return any(isinstance(row, dict) and isinstance(row.get("url"), str) and re.fullmatch(
        r"https://wapp\.capitol\.tn\.gov/apps/BillInfo/Default\?BillNumber="+bill+r"&ga=115",
        row["url"], re.I) for row in rows)


def read_bill(row, bill, signals):
    if (str(row["legislative_session"]) != "115" or compact(row["identifier"]) != bill
            or row["jurisdiction"]["id"] != "ocd-jurisdiction/country:us/state:tn/government"
            or not validate_source(row["sources"], bill)):
        raise Gap("A bill could not be tied to its Tennessee session and original bill page.")
    if not isinstance(row["sponsorships"], list) or not isinstance(row["actions"], list):
        raise Gap("A bill no longer exposes the expected sponsorship or action lists.")
    chamber = chamber_of(bill)
    org = row["from_organization"]
    if not isinstance(org, str) or not org.startswith("~") or json.loads(org[1:]).get("classification") != chamber:
        raise Gap("The originating chamber differs from the registered bill identifier.")
    for sponsor in row["sponsorships"]:
        if sponsor.get("entity_type") != "person":
            continue
        slug = member_for(chamber, sponsor["name"])
        if not slug:
            continue
        # Hash only the legislative meaning, excluding process timestamps and menus.
        actions = sorted((normalized(a["date"]), normalized(a["description"]), sorted(a["classification"] or []))
                         for a in row["actions"])
        facts = [normalized(row["title"]), sponsor.get("primary"), sponsor.get("classification"), actions]
        signals[slug].append((bill, "sponsor_lead", digest(facts)))


def read_rolls(data, bill, signals):
    latest = {}
    for raw in data.splitlines():
        if not raw.strip():
            continue
        record = json.loads(raw)
        event = record["vote_event"]
        house = record["chamber"]
        if (house not in {"upper","lower"} or compact(record["bill_id"]) != bill
                or compact(event["bill_identifier"]) != bill or str(event["legislative_session"]) != "115"
                or not validate_source(event["sources"],bill) or not isinstance(event["votes"],list)):
            raise Gap("A roll-call row could not be tied to its chamber, bill and session.")
        # The provider appends corrected records with the same ID. Distinct questions
        # using one provider ID remain review leads. No individual's vote is projected.
        latest[(normalized(record["id"]),house,normalized(event["motion_text"]))] = event
    gap = 0
    for (_,house,question), event in latest.items():
        gap += int(not event["votes"])
        for vote in event["votes"]:
            slug = member_for(house,vote["voter_name"])
            if slug:
                fact = [normalized(event["start_date"]), house, question, normalized(event["result"]),
                        normalized(vote["option"])]
                signals[slug].append((bill,"vote_lead",digest(fact)))
    return len(latest), gap


def summarize(root, sha, snapshot_time, selected, observed):
    signals = {k: [] for k in MEMBERS}
    bills, rolls, logs, unnamed = set(), 0, set(), 0
    for path,(size,blob) in selected.items():
        bill,kind = PATH.fullmatch(path).groups()
        f = root / path
        attrs = f.lstat()
        if not stat.S_ISREG(attrs.st_mode) or attrs.st_size != size:
            raise Gap("A pinned file did not match its inventory.")
        data = f.read_bytes()
        if hashlib.sha1(f"blob {size}\0".encode()+data).hexdigest() != blob:
            raise Gap("A record did not match the pinned Git object identifier.")
        if kind=="metadata.json":
            read_bill(json.loads(data),bill,signals)
            bills.add(bill)
        else:
            count,missing=read_rolls(data,bill,signals)
            rolls += count
            unnamed += missing
            logs.add(bill)
    if not bills or logs-bills:
        raise Gap("The pinned session lacks bill metadata for its vote records.")
    stale = observed-snapshot_time > timedelta(days=7)
    if snapshot_time > observed+timedelta(minutes=15):
        raise Gap("The source version is dated in the future.")
    status = "partial" if stale or unnamed else "ok"
    detail = (f"GA 115 snapshot dated {snapshot_time.date()}: {len(bills)} bills and resolutions, "
              f"{rolls} vote records, {unnamed} without named ballots. Same-chamber sponsor and voter "
              "labels are screened for each member. Primary-record review is required for attribution.")
    if stale:
        detail += " The provider snapshot is over seven days old."
    members = []
    for slug,facts in signals.items():
        facts = sorted(set(facts))
        matches = sorted({(b,k) for b,k,_ in facts})
        counts = Counter(k for _,k in matches)
        measures = [{"bill": b, "kind": k, "url": f"https://wapp.capitol.tn.gov/apps/BillInfo/Default?BillNumber={b}&GA=115"}
                    for b,k in matches[:8]]
        summary = (f"Measures with a matching sponsor label: {counts['sponsor_lead']}. "
                   f"Measures with a matching voter label: {counts['vote_lead']}.")
        if measures:
            summary += " For primary-record review: " + ", ".join(sorted({r["bill"] for r in measures})) + "."
        if stale or unnamed:
            summary += " Source coverage is incomplete."
        members.append({"slug":slug,"status":status,"summary":summary,"measures":measures,
                        "fingerprint":digest(facts) if status=="ok" else None})
    return {"sources":[{"label":"GovBot · Tennessee 115th General Assembly","url":HOME+"/tree/"+sha,
                        "status":status,"detail":detail}], "members":members,"revision":sha,
            "observed_at":observed.isoformat(timespec="seconds"), "snapshot_at":snapshot_time.isoformat(timespec="seconds")}


def check():
    """Run once. Failure receipts explain the gap without producing zero-activity findings."""
    observed=datetime.now(timezone.utc)
    try:
        with tempfile.TemporaryDirectory(prefix="watchdog-tn115-") as tmp:
            root=Path(tmp)
            sha,stamp,selected=obtain(root)
            return summarize(root,sha,stamp,selected,observed)
    except Gap as exc:
        reason=str(exc)
    except (OSError, KeyError, ValueError, TypeError, AttributeError, RecursionError):
        reason="The provider records could not be validated against the expected session schema."
    return {"sources":[{"label":"GovBot · Tennessee 115th General Assembly","url":HOME,
                        "status":"failed","detail":reason}],
            "members":[{"slug":slug,"status":"failed","summary":"The source check did not establish member activity.",
                        "fingerprint":None,"measures":[]} for slug in MEMBERS],
            "revision":None,"observed_at":observed.isoformat(timespec="seconds"),"snapshot_at":None}
