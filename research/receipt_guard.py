"""Fail closed on non-public receipt shapes. Never log rejected values."""
from datetime import date, datetime
import json
from pathlib import Path
import re
import sys
from urllib.parse import unquote

import runner
from legislature_monitor import MEMBERS, LEVELS, RUN_PREFIX, source_link

ROOT = Path(__file__).resolve().parents[1]
PRIVATE = re.compile(
    r"[@<>\x00-\x1f\x7f]|github_pat_|gh[pousr]_[A-Za-z0-9]{15}|-----BEGIN |"
    r"\b(?:bearer\s+|password[:=]|token[:=]|sk-[\w-]{20})|"
    r"\b\d{3}-\d{2}-\d{4}\b|(?<!\d)\(?\d{3}\)?[ .-]\d{3}[ .-]\d{4}(?!\d)|"
    r"warren-county-watchdog-(?:operations|review)|/Users/|/home/|\.private/",re.I)
DIGEST = re.compile('[a-f0-9]{64}')
EVENTS = {'schedule','workflow_dispatch'}
HISTORICAL = {
    "https://wwvud.nexbillpayonline.com/notices-alerts/",
    "https://comptroller.tn.gov/advanced-search.html",
    "https://www.warrencountytn.gov/June%2023,%202025%20-%20Agenda.pdf",
    *("https://www.mcminnvilletn.gov/"+name+".pdf" for name in (
        "20260825%20Agenda%20Packet","Agenda%20Packet%2020260922","Agenda%20Packet%2020261013",
        "Agenda%20Packet%2020260908","Committee%20Packet%2020261110","Agenda%20Packet%2020260728"))
}


def require(condition):
    if not condition:
        raise ValueError("Invalid resident receipt")


def unique(pairs):
    result = dict(pairs)
    require(len(pairs) == len(result))
    return result


def load(path):
    require(not path.is_symlink() and path.stat().st_size <= 32*1024*1024)
    return json.loads(path.read_bytes(), object_pairs_hook=unique)


def fields(row, required, optional=''):
    keys = set(required.split())
    require(type(row) is dict and keys <= row.keys() <= keys | set(optional.split()))
    for key, value in row.items():
        if type(value) is str:
            require(0 < len(value) <= 4000 and not PRIVATE.search(unquote(value)))
            if key not in ('url','run_url','parent_url','authority_url'):
                require('://' not in value)
        if key in {'registry_digest','decision_digest','passage_sha256','sha256'} and value is not None:
            require(DIGEST.fullmatch(value))
        if key in {'discovery_version','matched_rows','sequence','attempt','consecutive_failures','unresolved_checks',
                   'section','authorized_cents','listed_records','newly_listed','no_longer_listed','changed_listing_dates'}:
            require(value is None or (type(value) is int and value >= 0))
        elif key in {'new_candidate','coverage_limited','previously_flagged'}:
            require(type(value) is bool)
        elif key in {'sources','progress_signals','runs','members','measures','attempts','post_close_reviews'}:
            require(type(value) is list)
        elif key in {'cases','funding_scope','period','comparisons','first_scheduled'}:
            require(type(value) is dict or (value is None and key=='first_scheduled'))
        elif key=='schema_version':
            require(type(value) is int and value==1)
        else:
            require(type(value) is str or (value is None and key in {'checked_at','next_due','sha256','run_url'}))
        if key in {'date','checked','start','end','next_review'}:
            require(date.fromisoformat(value).isoformat()==value)
        if value and key in {'as_of','checked_at','reviewed_at','started_at','deferred_since','next_due','next_scheduled_at'}:
            require(datetime.fromisoformat(value.replace('Z','+00:00')).tzinfo is not None)
        if key=='run_url' and value:
            require(re.fullmatch(re.escape(RUN_PREFIX)+r'[1-9]\d*(?:/attempts/[1-9]\d*)?',value))
        if key=='event':
            require(value in EVENTS)
        if key=='execution':
            require(value in ('github_actions','local'))
        if key=='search_stage':
            require(value in ('registered','expanded','alternate_index'))


def research(data, registry, cases, prior=None):
    fields(data,'schema_version attempts as_of','post_close_reviews')
    tasks = registry['tasks'] + runner.funding_line_tasks(registry,cases)['tasks']
    known = {t['id']:t for t in tasks}
    preceding = {}
    if prior is not None:
        require(data['attempts'][:len(prior['attempts'])]==prior['attempts'])
    for index,event in enumerate(data['attempts']):
        key=event['task_id']
        task=known[key]
        sources=event['sources']
        if event['status'] in ('editor_closed','editor_reopened'):
            require(event['owner']=='Watchdog editor' and len(sources)==1 and
                    sources[0]['status']=='editor_citation' and sources[0]['source_id']=='editor-evidence')
            require(any(all(sources[0][k]==ref.get(k) for k in ('url','locator','sha256','title'))
                        and sources[0]['detail']==ref.get('observation') for ref in task.get('evidence',[])))
            if prior is not None and index>=len(prior['attempts']):
                expected=runner.editorial_event(task,preceding.get(key),data['attempts'][:index],
                    event['registry_digest'],datetime.fromisoformat(event['checked_at'].replace('Z','+00:00')))
                require(expected and all(event[k]==v for k,v in expected.items()))
        else:
            require(not any(s['status']=='editor_citation' for s in sources))
            require(not event.keys() & {'editor_decision_id','decision_digest','reviewed_at'})
        preceding[key]=event
    urls = {s['url'] for t in tasks for s in t['sources'] + t.get('evidence',[]) if 'url' in s}
    urls.update(v[0] for v in runner.ALTERNATE_INDEXES.values())
    urls.update(HISTORICAL)
    ids = set()
    closures = {}
    for post, rows in ((False,data['attempts']), (True,data.get('post_close_reviews',[]))):
        for row in rows:
            base = 'task_id checked_at sources next_due '
            extra = 'execution run_url event search_stage '
            if post:
                fields(row,base+'closure_id new_candidate coverage_limited',extra)
                require(closures.get(row['closure_id']) == row['task_id'])
            else:
                fields(row,base+'id sequence owner registry_digest status summary request_status',
                       extra+'consecutive_failures unresolved_checks deferred_since discovery_version extractor_version '
                             'funding_scope next_action editor_decision_id decision_digest reviewed_at')
                require(row['id']==f"{row['task_id']}-{row['sequence']:04d}" and row['id'] not in ids)
                ids.add(row['id'])
                if row['status']=='editor_closed':
                    closures[row['id']]=row['task_id']
                if row['status'] in ('editor_closed','editor_reopened'):
                    require(row.get('decision_digest') and row.get('editor_decision_id') and row.get('reviewed_at'))
                require(row['registry_digest'] and (row['next_due'] or row['status']=='editor_closed'))
                require(row['status'] in ('partial_coverage','waiting_for_record','source_unavailable',
                                          'candidate_for_review','editor_closed','editor_reopened'))
                require(row['request_status'] in ('private_draft_suggested','not_sent'))
                if 'funding_scope' in row:
                    scope=row['funding_scope']
                    fields(scope,'jurisdiction period purpose recipient section authorized_cents next_record')
                    fields(scope['period'],'start end')
                    require(scope['jurisdiction'] in ('city','county'))
            require(row['task_id'] in known and row['sources'] and row['checked_at'])
            for s in row['sources']:
                fields(s,'url source_id checked_at status method locator title sha256 detail',
                       'passage_sha256 progress_signals previously_flagged url_role line_identity matched_rows')
                require(s['status'] in runner.FAILURES | {'checked','candidate','editor_citation'})
                require(runner.official(s['url']) and (s['url'] in urls or runner.discoverable_public_url(s['url'])==s['url']))
                require(set(s.get('progress_signals',[])) <= set(runner.GRANT_SIGNALS)|set(runner.CHARITY_SIGNALS)|{'listed amount'})
                require(s.get('url_role','parent_index')=='parent_index')
                require(s.get('line_identity','shared_recipient_unresolved')=='shared_recipient_unresolved')


def meetings(data):
    fields(data,'schema_version runs')
    sources={s['id']:s for s in load(ROOT/'meeting/sources.json')['sources']}
    for row in data['runs']:
        fields(row,'event run_id attempt run_url checked_at next_scheduled_at sources status')
        require(row['run_url']==RUN_PREFIX+row['run_id']+'/attempts/'+str(row['attempt']))
        require(row['status'] in ('completed','failed'))
        require(len(row['sources'])==len(sources) and {s['id'] for s in row['sources']}==set(sources))
        for s in row['sources']:
            fields(s,'id url summary status label listed_records newly_listed no_longer_listed changed_listing_dates',
                   'authority_url parent_url')
            origin=sources[s['id']]
            require(s['url']==origin['url'] and s['status'] in ('checked','limited','unavailable','not_verified'))
            if 'authority_url' in s or 'parent_url' in s:
                require(s['authority_url']==origin['authority'] and
                        s['parent_url']=='https://drive.google.com/drive/folders/'+origin['official_folder'])


def legislature(data):
    fields(data,'schema_version trigger status checked_at next_due sources members comparisons first_scheduled run_url',
           'attempt started_at')
    require(data['trigger'] in EVENTS|{'local','pending'} and data['status'] in LEVELS|{'pending'})
    if data['first_scheduled'] is not None:
        fields(data['first_scheduled'],'run_url checked_at status')
        require(data['first_scheduled']['status'] in LEVELS)
    if data['trigger']=='pending':
        require(data['status']=='pending' and not data['sources'] and not data['members'] and not data['run_url'])
    else:
        require(data['status'] in LEVELS and data['checked_at'] and data['sources'])
        require(len(data['members'])==len(MEMBERS) and {m['slug'] for m in data['members']}==set(MEMBERS))
        if data['trigger'] in EVENTS:
            require(data['run_url'] and type(data['attempt']) is int and data['attempt']>0)
    for row in data['sources']:
        fields(row,'label url status detail')
        require(row['status'] in LEVELS and '?' not in source_link(row['url']))
    for member in data['members']:
        fields(member,'slug status summary measures')
        require(member['slug'] in MEMBERS and member['status'] in LEVELS)
        for measure in member['measures']:
            fields(measure,'bill kind url')
            require(re.fullmatch(r'(HB|SB|HR|SR|HJR|SJR)\d{1,5}',measure['bill']))
            require(measure['kind'] in ('sponsor_lead','vote_lead') and measure['url']==
                    'https://wapp.capitol.tn.gov/apps/BillInfo/Default?BillNumber='+measure['bill']+'&GA=115')
    for key, values in data['comparisons'].items():
        require(key in ('activity','roster'))
        for member, digest in values.items():
            require(member in MEMBERS and DIGEST.fullmatch(digest))


def requests(data,known):
    fields(data,'schema_version checked cases')
    for key, events in data['cases'].items():
        require(key in known and type(events) is list)
        for row in events:
            fields(row,'task stage date','next_review')
            require(row['task'] in known[key] and row['stage'] in
                    'sent acknowledged referred mail_reply reply partial fee agenda discussed decision verified'.split())


def validate(root,prior=None):
    folder=root/'research'
    cases=load(folder/'cases.json')
    registry=load(folder/'tasks.json')
    known={c['id']:set(c['task_ids']) for c in cases['cases']}
    assigned=set().union(*known.values())
    for task in registry['tasks']:
        if task['id'] not in assigned:
            known[task['id']]={task['id']}
    research(load(folder/'log.json'),registry,cases,prior)
    meetings(load(folder/'meeting-log.json'))
    requests(load(folder/'request-status.json'),known)
    legislature(load(folder/'legislature-monitor.json'))


if __name__=='__main__':
    try:
        validate(Path(sys.argv[1]),load(Path(sys.argv[2])) if len(sys.argv)==3 else None)
    except Exception:
        raise SystemExit('Receipt validation failed. Inspect privately before publication.') from None
