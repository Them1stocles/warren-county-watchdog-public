"""Verify a completed Actions run against the receipt commit and the signed-out Pages copy."""
import argparse
import base64
from datetime import datetime
import hashlib
import json
import os
from pathlib import Path
import subprocess
import time
from urllib.error import URLError
from urllib.request import Request, urlopen

REPO = 'Them1stocles/warren-county-watchdog-public'
WORKFLOW = 'legislature-monitor.yml'
FILE = 'research/legislature-monitor.json'


def api(endpoint):
    return json.loads(subprocess.check_output(['gh','api',f'repos/{REPO}/'+endpoint],timeout=20))


def find_run(run_id=None):
    query=api('actions/workflows/'+WORKFLOW)
    if run_id is not None:
        row=api(f'actions/runs/{run_id}')
        return [row] if row['workflow_id']==query['id'] else []
    records=api(f"actions/workflows/{query['id']}/runs?event=schedule&branch=main&per_page=100")
    return sorted((r for r in records['workflow_runs'] if r['event']=='schedule' and r['run_attempt']==1 and not r.get('display_title','').startswith('Backup check · ')),
                  key=lambda r:r['created_at'])


def verify(run, live):
    attempt=run['run_attempt']
    event=run['event']
    rid=run['id']
    if (run['conclusion']!='success' or event not in ('workflow_dispatch','schedule')
            or run['head_branch']!='main' or run['repository']['full_name']!=REPO):
        return None
    commits=api('commits?path='+FILE+'&per_page=100')
    msg=f'Record state legislative check {rid} attempt {attempt}'
    for commit in commits:
        if commit['commit']['message']!=msg:
            continue
        obj=api('contents/'+FILE+'?ref='+commit['sha'])
        raw=base64.b64decode(obj['content'])
        receipt=json.loads(raw)
        if (receipt['trigger']!=event or receipt['attempt']!=attempt or receipt['run_url']!=run['html_url']
                or receipt['status'] not in ('ok','partial') or not receipt['sources'] or receipt['sources'][0]['status']=='failed'
                or {m['slug'] for m in receipt['members']}!={'paul-sherrell','janice-bowling','paul-bailey'}):
            continue
        if event=='schedule' and attempt==1 and not receipt['first_scheduled']:
            continue
        if live:
            req=Request('https://wcwatchdog.com/'+FILE+'?proof='+str(rid),headers={'User-Agent':'WatchdogReceiptVerifier/1.0'})
            with urlopen(req,timeout=12) as res:
                published=res.read(100001)
            if len(published)>100000:
                return None
            observed=json.loads(published)
            if raw!=published:
                # A later published run may supersede this one. Require the
                # same first scheduled receipt, including its original run ID.
                if (not receipt['first_scheduled'] or observed.get('first_scheduled')!=receipt['first_scheduled']
                        or datetime.fromisoformat(observed['checked_at'])<=datetime.fromisoformat(receipt['checked_at'])):
                    return None
        return dict(verified=True,trigger=event,attempt=attempt,run=run['html_url'],commit=commit['html_url'],
                    checked_at=receipt['checked_at'],next_due=receipt['next_due'],sha256=hashlib.sha256(raw).hexdigest(),
                    sources=receipt['sources'],members=receipt['members'])
    return None


def main():
    parser=argparse.ArgumentParser(description=__doc__)
    parser.add_argument('--id',type=int)
    parser.add_argument('--live',action='store_true')
    parser.add_argument('--retries',type=int,choices=range(1,9),default=1)
    args=parser.parse_args()
    for attempt in range(args.retries):
        runs=find_run(args.id)
        for r in runs:
            try:
                proof=verify(r,args.live)
            except (URLError,TimeoutError,ValueError):
                proof=None
            if proof:
                print(json.dumps(proof,ensure_ascii=False,indent=2))
                if os.environ.get('GITHUB_STEP_SUMMARY'):
                    with open(os.environ['GITHUB_STEP_SUMMARY'],'a') as f:
                        print(f"Matched {r['event']} attempt {r['run_attempt']} [run]({proof['run']}), "
                              f"[receipt commit]({proof['commit']}) and signed-out Pages readback.",file=f)
                return 0
        if attempt+1<args.retries:
            time.sleep(5)
    print(json.dumps({"verified":False,"events":[(r['id'],r['status'],r['conclusion']) for r in runs[:4]]}))
    return 1


if __name__=='__main__':
    raise SystemExit(main())
