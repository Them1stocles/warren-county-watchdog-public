"""Bounded recovery for late public schedule slots. No tokens, dispatch or writes."""
import json
import os
import sys
from datetime import datetime, timedelta, timezone
from urllib.request import Request, urlopen

REPO = "Them1stocles/warren-county-watchdog-public"
PREFIX = "Backup check · "
# UTC primary start hour and minute, frequency in hours and backup cron.
JOBS = {
    'research.yml': (1, 17, 6, '31 3,9,15,21 * * *'),
    'charity.yml': (1, 37, 6, '53 3,9,15,21 * * *'),
    'legislature-monitor.yml': (0, 47, 6, '59 2,8,14,20 * * *'),
    'request-inbox.yml': (13, 17, 24, '42 15 * * *'),
    'electricity-review.yml': (14, 17, 24, '35 16 * * *'),
}


def read(path):
    req = Request(f'https://api.github.com/repos/{REPO}/actions/{path}',
                  headers={'User-Agent': 'WatchdogBackupGate/1'})
    with urlopen(req, timeout=12) as response:
        raw = response.read(2000001)
        if response.url != req.full_url or len(raw) > 2000000:
            raise ValueError('Unexpected API response')
        return json.loads(raw)


def decide(name, now, current_id, rows):
    hour, minute, period, _ = JOBS[name]
    base = now.replace(hour=hour, minute=minute, second=0, microsecond=0)
    interval = timedelta(hours=period)
    due = base + ((now-base)//interval)*interval
    if now < due + timedelta(hours=2) or due+interval-now < timedelta(minutes=40):
        return False, 'Outside the recovery window'
    if not rows:
        raise ValueError('Missing workflow history')
    oldest = now
    for row in rows:
        if (row['repository']['full_name'] != REPO or row['head_branch'] != 'main'
                or row['path'] != '.github/workflows/' + name
                or row['event'] not in ('schedule', 'workflow_dispatch')):
            raise ValueError('Unexpected workflow history')
        created = datetime.fromisoformat(row['created_at'].replace('Z', '+00:00'))
        oldest = min(oldest, created)
        if row['id'] == current_id:
            continue
        if row['status'] != 'completed':
            return False, 'Another run is pending'
        if created < due:
            continue
        if row['display_title'].startswith(PREFIX):
            return False, 'Backup already attempted in this slot'
        if row['conclusion'] == 'success':
            return False, 'Primary or catch-up already succeeded'
    if len(rows) >= 30 and oldest > due:
        raise ValueError('Incomplete run history')
    return True, 'No successful run found since ' + due.isoformat()


def publishable(jobs):
    # A successful eligibility check alone must never authorize publishing.
    return any(job['conclusion'] == 'success' and job['name'].split(' / ')[-1]
               in {'research', 'prepare', 'check'} for job in jobs)


def main():
    if os.environ['GITHUB_REPOSITORY'] != REPO or os.environ['GITHUB_REF'] != 'refs/heads/main':
        raise ValueError('Unexpected execution context')
    if sys.argv[1] == 'publish':
        run = int(os.environ['PARENT_RUN'])
        attempt = int(os.environ['PARENT_ATTEMPT'])
        jobs = read(f'runs/{run}/attempts/{attempt}/jobs?per_page=30')['jobs']
        if not jobs:
            raise ValueError('Missing backup job history')
        allow = publishable(jobs)
        reason = 'Checked source job results'
    else:
        name = sys.argv[1]
        if os.environ['GITHUB_EVENT_NAME'] != 'schedule' or os.environ['BACKUP_CRON'] != JOBS[name][3]:
            raise ValueError('Unexpected trigger')
        rows = read(f'workflows/{name}/runs?branch=main&per_page=30')['workflow_runs']
        allow, reason = decide(name, datetime.now(timezone.utc), int(os.environ['GITHUB_RUN_ID']), rows)
        if os.environ['GITHUB_RUN_ATTEMPT'] != '1':
            allow, reason = False, 'Backup rerun declined'
    print(reason)
    with open(os.environ['GITHUB_OUTPUT'], 'a') as f:
        print('allow=' + str(allow).lower(), file=f)


if __name__ == '__main__':
    main()
