"""Check three Open States CC0 roster records at one immutable Tennessee roster revision.

The result exposes the reviewed name and seat match only. A missing or changed
file is a records-review lead; directory evidence cannot establish a vote.
"""
from datetime import date, datetime, timezone
import hashlib
import json
import re
from urllib.error import HTTPError, URLError
from urllib.request import HTTPRedirectHandler, Request, build_opener


REPOSITORY = "https://github.com/openstates/people"
ROSTER_PATH = "data/tn/legislature"
LATEST = "https://api.github.com/repos/openstates/people/commits?path=data%2Ftn%2Flegislature&per_page=1"
# Each ID was checked against the legislature profile and the upstream active-member record.
PEOPLE = {
    "paul-sherrell": ("Paul Sherrell", "3c4af105-7b55-4c00-af88-af574ea05493", "lower", "43"),
    "janice-bowling": ("Janice Bowling", "f48dc5f3-1c31-4654-a6be-1b9d20ecb3b2", "upper", "16"),
    "paul-bailey": ("Paul Bailey", "8e49fca4-e0d8-4273-adab-265632163d86", "upper", "15"),
}
MAX_BYTES = 65536
JURISDICTION = "ocd-jurisdiction/country:us/state:tn/government"


class NoRedirect(HTTPRedirectHandler):
    def redirect_request(self, req, fp, code, msg, headers, newurl):
        return None


def fetch(url):
    # All calls originate from fixed strings and validated lowercase git SHAs.
    request = Request(url, headers={"User-Agent": "WarrenCountyWatchdog/1.0 (public roster check)",
                                    "Accept-Encoding": "identity"})
    with build_opener(NoRedirect()).open(request, timeout=10) as response:
        if response.status != 200 or response.geturl() != url:
            raise ValueError("Unexpected roster response")
        data = response.read(MAX_BYTES + 1)
        if not 0 < len(data) <= MAX_BYTES:
            raise ValueError("Roster response size")
        return data


def read_revision(data):
    rows = json.loads(data)
    if not isinstance(rows, list) or len(rows) != 1:
        raise ValueError("Roster revision unavailable")
    sha = rows[0]["sha"]
    stamp = rows[0]["commit"]["committer"]["date"]
    if not re.fullmatch(r"[0-9a-f]{40}", sha) or not re.fullmatch(r"\d{4}-\d{2}-\d{2}T\d{2}:\d{2}:\d{2}Z", stamp):
        raise ValueError("Roster revision malformed")
    return sha, date.fromisoformat(stamp[:10])


def matches(data, person, day):
    """Read the upstream's simple scalar and role-list convention; fail closed on format changes."""
    name, uid, house, district = person
    text = data.decode("utf-8")
    if re.findall(r"^id: (.+)$", text, re.M) != ["ocd-person/"+uid] or re.findall(r"^name: (.+)$", text, re.M) != [name]:
        return False
    sections = re.findall(r"^roles:\n((?:(?:- |  )[^\n]*\n?)+)", text, re.M)
    if len(sections) != 1:
        return False
    role_fields = {}
    roles = []
    for line in sections[0].splitlines():
        field = re.fullmatch(r"(- |  )(start_date|end_date|type|jurisdiction|district): (.+)", line)
        if not field:
            return False
        prefix, key, value = field.groups()
        if prefix == "- ":
            role_fields = {}
            roles.append(role_fields)
        elif not roles:
            return False
        if key in role_fields:
            return False
        role_fields[key] = value
    active = []
    for row in roles:
        if not {"type", "jurisdiction", "district"} <= row.keys():
            return False
        start = date.fromisoformat(row.get("start_date", "0001-01-01"))
        end = date.fromisoformat(row.get("end_date", "9999-12-31"))
        if start > end:
            return False
        if start <= day <= end and row["jurisdiction"] == JURISDICTION:
            active.append(row)
    if len(active) != 1:
        return False
    return active[0]["type"] == house and active[0]["district"] in (district, f"'{district}'", f'"{district}"')


def check(get=fetch, day=None):
    day = day or datetime.now(timezone.utc).date()
    members, sources, fingerprints = [], [], {}
    revision = None
    try:
        revision, changed = read_revision(get(LATEST))
        if changed > day:
            raise ValueError("Future roster revision")
    except HTTPError as exc:
        exc.close()
        revision = None
    except (ValueError, OSError, KeyError, TypeError, IndexError):
        revision = None
    for slug, person in PEOPLE.items():
        name, uid, body, district = person
        house = "House" if body == "lower" else "Senate"
        filename = name.replace(" ", "-") + "-" + uid + ".yml"
        path = ROSTER_PATH + "/" + filename
        public_url = REPOSITORY + "/tree/main/" + ROSTER_PATH
        label = "Open States roster · " + name
        status = "failed"
        summary = "Could not verify the Tennessee roster revision."
        if revision:
            public_url = REPOSITORY + "/blob/" + revision + "/" + path
            raw = "https://raw.githubusercontent.com/openstates/people/" + revision + "/" + path
            try:
                data = get(raw)
                if matches(data, person, day):
                    status = "ok"
                    summary = f"The published roster matches {name} to Tennessee {house} District {district}."
                    fingerprints[slug] = hashlib.sha256(f"{uid}:{body}:{district}".encode()).hexdigest()
                else:
                    status = "partial"
                    summary = "The roster no longer matches the reviewed name, ID and seat. Officeholder verification is open."
            except HTTPError as exc:
                exc.close()
                summary = f"The roster record returned HTTP {exc.code}. The seat needs a separate official check."
            except (ValueError, OSError, URLError, TypeError):
                summary = "The reader could not verify the roster record."
        detail = summary
        if revision:
            detail += f" Tennessee roster revision dated {changed.isoformat()}."
        sources.append({"label": label, "url": public_url, "status": status, "detail": detail})
        members.append({"slug": slug, "status": status, "summary": summary})
    return {"sources": sources, "members": members, "fingerprints": fingerprints}
