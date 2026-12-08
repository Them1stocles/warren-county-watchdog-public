"""Prepare a private approval desk and export only verified milestone types and dates."""
import argparse
from datetime import date, datetime, timedelta
import hashlib
import json
from pathlib import Path
import re
from urllib.parse import urlencode, quote
from zoneinfo import ZoneInfo

PRIVATE = 'https://github.com/Them1stocles/warren-county-watchdog-operations'
LABELS = {
    'sent': 'Request sent', 'acknowledged': 'Receipt acknowledged', 'referred': 'Referred to another office',
    'mail_reply': 'Matching email reply observed; review pending', 'reply': 'Reply reviewed', 'partial': 'Some records received', 'fee': 'Fee estimate received',
    'agenda': 'Listed on a meeting agenda', 'discussed': 'Discussed at a meeting',
    'decision': 'Decision recorded', 'verified': 'Supporting evidence reviewed for this request',
}
HEADER = """# Request approvals and receipts

Use the pencil to edit this file. In one edit, change the space inside the brackets to x for each exact draft you approve. Save to main. Approval only enables composing the message. You choose the sender and press Send in your own mail app.

After sending or receiving a response, add a line below the approved draft. Use this format (remove the example indentation).

    EVENT draft-key | sent | YYYY-MM-DD | private sent-message reference

Use sent first, then acknowledged, referred, reply, partial, fee, agenda, discussed, decision or verified. Enter the date the event happened. A reference can be a sent-folder ID, meeting item, or private exhibit ID. For verified, give an HTTPS link to the reviewed public evidence. A reply alone leaves the research open. For a promised date add a fifth field, YYYY-MM-DD, to a reply or acknowledgment. Keep correspondence, identities of tipsters and attachments out of this file. Private references never appear on the public site.

[Open the inbox](INBOX.md)
"""
def read(path):
    return json.loads(path.read_text())

def render_draft(c, t, custom, signature, route):
    if custom:
        person, address, directory = (custom[k] for k in ('name','email','directory'))
        subject, body, settles = (custom[k] for k in ('subject','body','settles'))
        refs = [c['evidence'][i] for i in custom['source_indices']]
    else:
        contact = c['contact'][0] if isinstance(c['contact'],list) else c['contact']
        person, address, directory = t['custodian'], '', contact['url']
        subject, body, settles = t['title'], 'Could you point me to the following existing records? '+t['request_draft'], t['evidence_standard']
        refs = c['evidence'][:1]
    if route:
        person, address, directory = (route[k] for k in ('name','email','directory'))
    subject = '[WCW '+t['id']+'] '+subject
    if address and not re.fullmatch(r'[a-zA-Z0-9_.+-]+@[a-zA-Z0-9.-]+\.[a-zA-Z]{2,}', address):
        raise ValueError('Invalid destination address')
    sources = '\n'.join(r['title']+' ('+r['locator']+'): '+r['url'] for r in refs)
    body += '\n\nA link or page number is welcome. If another office holds the record, its name will help. Please let me know before incurring any fees.\n\nRecords I checked:\n'+sources+'\n\nThank you,\n'+signature
    return {'case':c['id'],'task':t['id'],'person':person,'email':address,'directory':directory,
            'subject':subject,'body':body,'settles':settles}

def token(draft):
    digest=hashlib.sha256(json.dumps(draft,sort_keys=True,ensure_ascii=False).encode()).hexdigest()[:16]
    return draft['task']+'-'+digest

def mail_subject(draft):
    return draft['subject']+' ('+token(draft)[-16:]+')'

def decisions(text, cards, today):
    approvals=set()
    events={}
    for line in text.splitlines():
        match=re.fullmatch(r'- \[([xX ])\] ([a-z0-9-]+)',line)
        if match and match[1]!=' ' and match[2] in cards:
            approvals.add(match[2])
        if not line.startswith('EVENT '):
            continue
        fields=[v.strip() for v in line[6:].split('|')]
        if len(fields) not in (4,5):
            raise ValueError('Expected four receipt fields and an optional promised date')
        key,kind,day,ref=fields[:4]
        when=date.fromisoformat(day)
        if key not in cards or kind not in LABELS or when>today or not ref or (kind=='verified' and not ref.startswith('https://')):
            raise ValueError('Unknown draft, invalid milestone, future date or missing reference')
        promise=None
        if len(fields)==5:
            promise=date.fromisoformat(fields[4])
            if kind not in ('reply','acknowledged') or promise<when:
                raise ValueError('Invalid promised date')
        prior=events.setdefault(key,[])
        event=(kind,when,ref,promise)
        if event in prior:
            continue
        if (not prior and kind!='sent') or (prior and (when<prior[-1][1] or kind=='sent')):
            raise ValueError('Receipts must start with one send and follow date order')
        if kind=='verified' and not any(p[0] in ('reply','partial','decision','discussed') for p in prior):
            raise ValueError('Record the evidence-producing event before verification')
        prior.append(event)
    if events.keys()-approvals:
        raise ValueError('A recorded send must retain its approval')
    return approvals,events

def prepare(data, desk, today):
    catalog=read(data/'cases.json')['cases']
    tasks={t['id']:t for t in read(data/'tasks.json')['tasks']}
    log={}
    for a in read(data/'log.json')['attempts']:
        if a['sequence']>log.get(a['task_id'],{}).get('sequence',-1):
            log[a['task_id']]=a
    custom=read(desk/'first-review.json')
    settings=read(desk/'sender.json')
    snapshots=desk/'drafts'
    snapshots.mkdir(exist_ok=True)
    cards={p.stem:read(p) for p in snapshots.glob('*.json')}
    if any(k!=token(d) for k,d in cards.items()):
        raise ValueError('Archived draft content has changed')
    current={}
    for c in catalog:
        for task in c['task_ids']:
            a=log.get(task,{})
            if task in current or a.get('status')=='editor_closed': continue
            if task not in custom and a.get('request_status')!='private_draft_suggested': continue
            if not tasks[task].get('request_draft') and task not in custom: continue
            draft=render_draft(c,tasks[task],custom.get(task),settings['signature'],settings.get('routes',{}).get(task))
            key=token(draft)
            current[task]=key
            if key not in cards:
                cards[key]=draft
                (snapshots/(key+'.json')).write_text(json.dumps(draft,indent=2,ensure_ascii=False)+'\n')
    ledger=desk/'DECISIONS.md'
    content=ledger.read_text() if ledger.exists() else HEADER
    for key in current.values():
        if not re.search(r'^- \[[ xX]\] '+re.escape(key)+r'$',content,re.M):
            content+='\n'+cards[key]['subject']+'\n- [ ] '+key+'\n'
    approvals,events=decisions(content,cards,today)
    journal=desk/'confirmed.json'
    retained=read(journal) if journal.exists() else {}
    # A committed receipt may acquire successors. Removing or rewriting one requires editorial correction.
    confirmed={k:[[stage,day.isoformat(),ref,eta.isoformat() if eta else None] for stage,day,ref,eta in v] for k,v in events.items()}
    for key,history in retained.items():
        if confirmed.get(key,[])[:len(history)]!=history:
            raise ValueError('An earlier receipt changed; restore it and append the new evidence')
    journal.write_text(json.dumps(confirmed,indent=2,sort_keys=True)+'\n')
    ledger.write_text(content)
    sent_tasks={cards[k]['task'] for k in events}
    monday=today-timedelta(days=today.weekday())
    lines=['# Weekly request inbox','Week of '+monday.isoformat(),
        '[Review approvals or record a receipt]('+PRIVATE+'/edit/main/outreach/DECISIONS.md) · [View saved decisions](DECISIONS.md)',
        'Review the first three below. You can approve several in one edit. The next refresh opens compose links for approved drafts with a verified address. To refresh immediately, open the [cloud workflow](https://github.com/Them1stocles/warren-county-watchdog-public/actions/workflows/request-inbox.yml) and choose Run workflow.']
    ordered=sorted(current,key=lambda k:(list(custom).index(k) if k in custom else len(custom),k))
    lines.extend(['### Proposed first three',*(f"{i}. [{cards[current[t]]['subject']}](#request-{t})" for i,t in enumerate(ordered[:3],1))])
    if len(ordered)>3:
        lines.append('**Also flagged by scheduled research** · '+', '.join('['+tasks[t]['title']+'](#request-'+t+')' for t in ordered[3:]))
    for task in ordered:
        key=current[task];d=cards[key]
        already_sent=task in sent_tasks
        status='Sent · see receipts below' if already_sent else 'Approved for manual sending' if key in approvals else 'Awaiting your decision'
        lines.extend(['<a name="request-'+task+'"></a>','## '+d['subject'],status+' · '+d['person']+' · '+(d['email'] or 'Verify recipient before sending'),
            '[Office contact source]('+d['directory']+') · [Public case](https://wcwatchdog.com/issues/'+d['case']+'/)',
            '**What would settle this request**  \n'+d['settles'],'**Email draft**\n\n'+d['body'],
            'Approval key: `'+key+'`'])
        if key in approvals and not d['email']:
            lines.append('Verify the office address and add it to routes in [sender settings](sender.json). The revised recipient gets a new approval key.')
        if not already_sent and key in approvals and d['email']:
            uri='mailto:'+d['email']+'?'+urlencode({'subject':mail_subject(d),'body':d['body']},quote_via=quote)
            lines.append('[Open approved email in your mail app]('+uri+')')
    lines.append('## Sent requests and follow-up dates')
    if not events: lines.append('No confirmed sends on file.')
    public={}
    case_ids={c['id'] for c in catalog}
    for key,history in sorted(events.items()):
        d=cards[key];kind,when,ref,promise=history[-1]
        due=promise or when+timedelta(days=7)
        lines.extend(['### '+d['subject'],*(ev[1].isoformat()+' · '+LABELS[ev[0]] for ev in history)])
        if kind!='verified':
            lines.append('Next internal review: '+due.isoformat()+(' · due' if due<=today else '')+'. Check the reply and the next public records. No automatic resend.')
        if d['case'] in case_ids:
            for stage,day,_,_ in history:
                entry={'task':d['task'],'stage':stage,'date':day.isoformat()}
                public.setdefault(d['case'],[]).append(entry)
            if kind!='verified':
                public[d['case']][-1]['next_review']=due.isoformat()
    (desk/'INBOX.md').write_text('\n\n'.join(lines)+'\n')
    return {'schema_version':1,'checked':today.isoformat(),'cases':public}

def main():
    p=argparse.ArgumentParser()
    p.add_argument('registry',type=Path);p.add_argument('desk',type=Path);p.add_argument('output',type=Path)
    a=p.parse_args()
    status=prepare(a.registry,a.desk,datetime.now(ZoneInfo('America/Chicago')).date())
    a.output.write_text(json.dumps(status,sort_keys=True)+'\n')

if __name__=='__main__':
    main()
