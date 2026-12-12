"""Fixed seven-day public run audit for the December 12 release. Read-only."""
from datetime import datetime, timezone
from pathlib import Path
from collections import Counter
import json
import os
import subprocess
import sys

if __package__:
    from .schedule_soak import REPO, check, windows, GRACE
else:
    from schedule_soak import REPO, check, windows, GRACE

RELEASE = 'f47301154e4802bbfd387296c80c04ac34bbcadc'
FINAL = datetime(2026,12,20,8,tzinfo=timezone.utc)


def read(route):
    return json.loads(subprocess.check_output(
        ['gh','api','repos/'+REPO+'/actions'+route],timeout=25))


def report(now, folder):
    def git(*args):
        return subprocess.check_output(['git','-C',str(folder),*args],text=True,timeout=20).strip()
    git('merge-base','--is-ancestor',RELEASE,'origin/main')
    approved = set(git('rev-list','--ancestry-path',RELEASE+'..origin/main').splitlines()) | {RELEASE}
    data = check(now, read, window=windows(FINAL), approved=approved)
    counts = Counter(slot['status'] for item in data['reports'] for slot in item['slots'])
    data.update(as_of=now.isoformat(), release=RELEASE, counts=dict(counts),
                assessment_complete=now>=FINAL)
    if sum(counts.values())!=127:
        raise ValueError('Unexpected schedule count')
    return data


def main():
    data=report(datetime.now(timezone.utc),Path(sys.argv[1]))
    print(json.dumps(data,indent=2))
    if 'GITHUB_STEP_SUMMARY' in os.environ:
        with open(os.environ['GITHUB_STEP_SUMMARY'],'a') as out:
            print('## December 13–19 · Central time\n',file=out)
            print('Only first-attempt primary schedules on the released lineage count. The final check is due December 20 at 2 a.m. Central. This measures timing, not source coverage.\n',file=out)
            for item in data['reports']:
                print('-',item['workflow'],'·',', '.join(f"{n} {key}" for key,n in item['counts'].items()),file=out)
            print('\nResult ·',('passed' if data['schedule_gate'] else 'failed') if data['assessment_complete'] else 'in progress',file=out)
    return int(data['assessment_complete'] and not data['schedule_gate'])


if __name__=='__main__':
    raise SystemExit(main())
