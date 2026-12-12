"""Read-only evidence for seven complete Central dates, outside of the scheduler.

A start is attributed only to its nearest earlier planned slot within two hours.
This conservative matching cannot prove which cron occurrence GitHub delivered.
No workflow dispatch, communication or write access is used.
"""
from datetime import datetime, time, timedelta, timezone
from collections import Counter
import json

if __package__:
    from .schedule_health import CENTRAL, SCHEDULES, REPO, timestamp, read_api, due_slot
else:
    from schedule_health import CENTRAL, SCHEDULES, REPO, timestamp, read_api, due_slot

UTC=timezone.utc
GRACE=timedelta(hours=2)


def windows(now):
    # Allow even the final minute of the previous date its full grace period.
    end=(now-GRACE).astimezone(CENTRAL).date()
    start=end-timedelta(days=7)
    return tuple(datetime.combine(day,time.min,CENTRAL).astimezone(UTC) for day in (start,end))


def audit(name,workflow,runs,now,*,window=None,approved=None):
    start,end=window or windows(now)
    slots={}
    cursor=end-timedelta(seconds=1)
    while (slot:=due_slot(name,cursor,timedelta()))>=start:
        slots[slot]=[]
        cursor=slot-timedelta(seconds=1)
    for row in runs:
        if (row.get('display_title','').startswith('Backup check · ') or row['event']!='schedule' or row['head_branch']!='main' or row['workflow_id']!=workflow['id']
                or row['repository']['full_name']!=REPO):
            continue
        created=timestamp(row['created_at'])
        slot=due_slot(name,created,timedelta())
        if slot in slots and created-slot<=GRACE and created<=now:
            slots[slot].append(row)
    report=[]
    for slot,events in sorted(slots.items()):
        status='unobserved'
        if slot>now or (not events and now < slot+GRACE):
            status='pending'
        elif slot<timestamp(workflow['created_at']):
            status='before_enrollment'
        elif len(events)>1:
            status='ambiguous'
        elif events:
            run=events[0]
            if run['run_attempt']!=1:
                status='rerun'
            elif approved is not None and run.get('head_sha') not in approved:
                status='unverified_release'
            elif run['status']!='completed' and now-timestamp(run['created_at'])<timedelta(hours=1):
                status='running'
            elif run['status']!='completed' or run['conclusion']!='success':
                status='unsuccessful'
            else:
                if approved is not None and (not run.get('run_started_at') or not
                        slot <= timestamp(run['run_started_at']) <= min(slot+GRACE,now)):
                    status='late_or_unknown_start'
                else:
                    status='observed'
        report.append(dict(slot=slot.isoformat(),status=status,runs=[int(e['id']) for e in events]))
    counts=Counter(r['status'] for r in report)
    return dict(workflow=name,slots=report,counts=dict(counts),
                passed=bool(slots) and workflow['state']=='active' and counts['observed']==len(slots))


def check(now,reader=read_api,*,window=None,approved=None):
    start,end=window or windows(now)
    registry={row['path']:row for row in reader('/workflows?per_page=100')['workflows']}
    reports=[]
    for name in SCHEDULES:
        work=registry['.github/workflows/'+name]
        route=('/workflows/'+name+'/runs?branch=main&event=schedule&per_page=40'
               +'&created='+start.strftime('%Y-%m-%d')+'..'+(end+GRACE).strftime('%Y-%m-%d'))
        data=reader(route)
        runs=data['workflow_runs']
        if data['total_count']>len(runs):
            runs+=reader(route+'&page=2')['workflow_runs']
        if data['total_count']!=len(runs) or len({r['id'] for r in runs})!=len(runs):
            raise ValueError('Unable to establish full time coverage')
        reports.append(audit(name,work,runs,now,window=window,approved=approved))
    return dict(start=start.isoformat(),until_exclusive=end.isoformat(),reports=reports,
                schedule_gate=now>=end+GRACE and all(item['passed'] for item in reports))


if __name__=='__main__':
    report=check(datetime.now(UTC))
    print(json.dumps(report,indent=2))
    raise SystemExit(0 if report['schedule_gate'] else 1)
