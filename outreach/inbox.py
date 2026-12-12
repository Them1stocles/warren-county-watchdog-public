"""Prepare a private approval desk and export only verified milestone types and dates."""
import argparse
from datetime import date, datetime, timedelta
import hashlib
import json
from pathlib import Path
from collections import Counter, defaultdict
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
        person, address, directory = t['custodian'], '', contact.get('url', '')
        if t['id'] in ('city-community-payments', 'city-tourism-tax', 'trace-baseline-7'):
            # A mixed city/county case's first contact is the County Clerk.
            directory = t['sources'][0]['url'] if t['id'] != 'trace-baseline-7' else c['contact'][1]['url']
        subject, settles = t['title'], t['evidence_standard']
        request = t.get('request_draft')
        if request:
            body = request if request.startswith('Please ') else 'Could you point me to the following existing records? '+request
        elif t['id'] == 'city-community-payments':
            body = ("Could Finance and the City Recorder share the FY2025–26 ledger for all 15 lines "
                    "in Ordinance 2025-17, including amendments, actual payees, dates, payment or transfer "
                    "references, voids and refunds? Please include any recipient reports, evidence of use, "
                    "and terms and records of unused money returned or carried forward. Please omit account "
                    "numbers and personal beneficiary information.")
        elif t.get('grant_id'):
            body = (f"Could you share any existing award or application record for {c['project']}, "
                    f"listed for {c['recipient']} ({c['period']})? If awarded, please include the "
                    "agreement and scope, project ledger of draws and payments, acceptance or inspection "
                    "records, and any closeout or return of funds. A project or award number would help.")
        else:
            body = (f"My question is about {subject}. {t['question']}\n\n"
                    "Please point me to existing public records addressing the following items. "
                    "I am asking for the underlying records only.\n"+settles)
        refs = (t.get('evidence') or c['evidence'])[:1]
    if route:
        person, address, directory = (route[k] for k in ('name','email','directory'))
    subject = '[WCW '+t['id']+'] '+subject
    if address and not re.fullmatch(r'[a-zA-Z0-9_.+-]+@[a-zA-Z0-9.-]+\.[a-zA-Z]{2,}', address):
        raise ValueError('Invalid destination address')
    sources = '\n'.join(r['title']+' ('+r['locator']+'): '+r['url'] for r in refs)
    body += '\n\nA link or page number is welcome. If another office holds the record, its name will help. Please let me know before incurring any fees.'
    if sources:
        body += '\n\nRecords I checked:\n'+sources
    body += '\n\nThank you,\n'+signature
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

def task_contexts(data, catalog, tasks):
    """Use only editorial registry fields, never document text or unchecked links."""
    contexts = {key: c for c in catalog for key in c['task_ids']}
    grants_file = data/'grants.json'
    grants = {g['task_id']: g for g in read(grants_file)['records']} if grants_file.exists() else {}
    for key, task in tasks.items():
        if key in contexts:
            continue
        context = {'id': key, 'contact': {}, 'evidence': task.get('evidence', []),
                   'page': 'https://wcwatchdog.com/activity/#'+key}
        if task.get('grant_id'):
            grant = grants.get(key)
            if not grant or grant['id'] != task['grant_id']:
                raise ValueError("Missing matching grant entry")
            context.update(project=grant['title'], recipient=grant['recipient'], period=grant['period'],
                           page='https://wcwatchdog.com/grants/#'+grant['id'],
                           evidence=[{'title': ref['label'], 'locator': grant['period'], 'url': ref['url']}
                                     for ref in grant['sources']])
        contexts[key] = context
    return contexts


def funding_groups(log):
    """Preserve individual evidence gaps but contact a custodian once per shared register."""
    grouped = defaultdict(list)
    for key, receipt in log.items():
        scope = receipt.get('funding_scope')
        if not scope or receipt['status'] == 'editor_closed':
            continue
        if scope['jurisdiction'] == 'county':
            grouped['trace-baseline-7'].append(key)
            grouped['county-charity-filings'].append(key)
        elif scope['jurisdiction'] == 'city':
            grouped['city-community-payments'].append(key)
    return grouped


REVIEW_STAGES = {
    "unconfirmed": "No confirmed handoff",
    "assigned": "Assigned to Aristotle · receipt unconfirmed",
    "received": "Aristotle acknowledged receipt",
    "reviewed": "Aristotle returned a review",
    "follow_up": "Follow-up suggested · editor decision pending",
}
REVIEW_VERDICTS = {"needs_evidence", "ready_for_editor", "close_no_support"}


def review_key(item):
    """Keep delivery valid across retries only while the reviewed scope is unchanged."""
    scope = {k: item[k] for k in ("task_id", "question", "custodian", "evidence_standard")}
    scope["closure_id"] = item.get("closure_id")
    if "challenge" in item:
        assessment = item["challenge"]
        scope["case_records"] = assessment["case_records"]
        scope["reconciliation"] = assessment.get("reconciliation")
        scope["competing_explanation"] = assessment["competing_explanation"]
        scope["prior_candidates"] = sorted({(r.get("source_id"),r.get("url","").split("?t=",1)[0],r.get("locator"),
                                              r.get("passage_sha256") or r.get("sha256"))
                                            for r in assessment["candidate_receipts"]},key=str)
    # Report hashes for inaccessible indexes can drift on routine template changes.
    # Only matched evidence and coverage category affect the proposed review.
    matches = [(s.get("source_id"), (s.get("url") or "").split("?t=",1)[0], s.get("locator"),
                s.get("passage_sha256") or s.get("sha256"))
               for s in item["evidence"] if s.get("status") == "candidate"]
    scope["matches"] = sorted(matches, key=str)
    scope["coverage"] = sorted({(s.get("source_id"), s["status"]) for s in item["evidence"]}, key=str)
    return hashlib.sha256(json.dumps(scope, sort_keys=True).encode()).hexdigest()


def review_evidence(desk, today, items):
    """Accept private operator attestations only. No issue reads, remote commands or dispatch."""
    path = desk/"review-evidence.json"
    previous = desk/"REVIEW-QUEUE.json"
    retained = read(previous).get("confirmed_events", []) if previous.exists() else []
    journal = read(path) if path.exists() else {"schema_version": 1, "events": []}
    if set(journal) != {"schema_version", "events"} or journal["schema_version"] != 1 or not isinstance(journal["events"], list):
        raise ValueError("Invalid review evidence register")
    events = journal["events"]
    if events[:len(retained)] != retained:
        raise ValueError("A confirmed reviewer event was removed or changed")
    active = {}
    for item in items:
        key = review_key(item)
        item["review_key"] = key
        active[key] = item
    states = {}
    for position, event in enumerate(events):
        fields = {"review_key", "task_id", "case_id", "case_revision", "reviewer", "stage",
                  "date", "proof", "operator_attested"}
        if not isinstance(event, dict):
            raise ValueError("Invalid reviewer event")
        if event.get("stage") == "reviewed":
            fields.add("verdict")
            if event.get("verdict") not in REVIEW_VERDICTS:
                raise ValueError("Unknown review verdict")
        if set(event) != fields or event["reviewer"] != "Aristotle" or event["operator_attested"] is not True:
            raise ValueError("Review evidence requires a verified operator attestation")
        key = event["review_key"]
        if position >= len(retained) and (key not in active or event["task_id"] != active[key]["task_id"]):
            raise ValueError("Stale review evidence or unknown assignment")
        if (not re.fullmatch(r"[a-z0-9][a-z0-9_-]{0,89}", event["case_id"])
                or type(event["case_revision"]) is not int or event["case_revision"] < 1
                or not re.fullmatch(r"(?:issue|chat|receipt|packet|review|followup)-[a-zA-Z0-9_-]{1,64}", event["proof"])):
            raise ValueError("Invalid case revision or private evidence reference")
        prior = states.get(key, {})
        when = date.fromisoformat(event["date"])
        expected = {"unconfirmed": "assigned", "assigned": "received",
                    "received": "reviewed", "reviewed": "follow_up"}.get(prior.get("stage","unconfirmed"))
        replacement = bool(prior and event["stage"] == "assigned"
                           and event["case_revision"] > prior["case_revision"])
        if (event["stage"] != expected and not replacement) or when > today or when.isoformat() != event["date"]:
            raise ValueError("Invalid review transition or future date")
        if prior and (when < date.fromisoformat(prior["date"])
                      or event["task_id"] != prior["task_id"] or event["case_id"] != prior["case_id"]
                      or (not replacement and event["case_revision"] != prior["case_revision"])):
            raise ValueError("Review evidence must stay on the same dated packet revision")
        states[key] = event
        if key in active:
            item = active[key]
            if replacement:
                item.pop("verdict", None)
            if "verdict" in event:
                item["verdict"] = event["verdict"]
            item["reviewed_case"] = {"id": event["case_id"], "revision": event["case_revision"]}
            item["last_review_event"] = event["date"]
    for key, item in active.items():
        item["review_stage"] = states.get(key, {}).get("stage", "unconfirmed")
    return events


CENTRAL = ZoneInfo("America/Chicago")
INCOMPLETE = {"deferred", "http_error", "network_error", "restricted", "limited", "unreadable"}


def instant(value):
    result = datetime.fromisoformat(value.replace("Z", "+00:00"))
    if result.tzinfo is None:
        raise ValueError("Receipt requires an offset-aware timestamp")
    return result


def fiscal_reconciliation(case):
    """Reproduce the FY25 arithmetic only for the reviewed exhibits and measures."""
    audit = "22beef33ea89bce73ead3ff7743144cb603bf4fab4276581928c2ee7c3619fe6"
    packet = "f0b299acc31950c698eff5e15b4252c7846d54db47c48f4defb4bb617413957b"
    values = {}
    for key, digest, page, phrase in (
        ("audit", audit, 21, "audited General Fund statement shows"),
        ("packet", packet, 79, "FY2025 actual column"),
        ("cash", audit, 30, "FY2025 ending cash was"),
    ):
        matches = [row for row in case["evidence"] if row.get("sha256")==digest
                   and row["locator"]==f"PDF page {page}" and phrase in row["observation"]]
        if len(matches)!=1:
            return {"status":"refresh_required"}
        amounts = [int(s.replace(",","")) for s in re.findall(r"\$([0-9,]+)",matches[0]["observation"])]
        if len(amounts)<3 or (key!="cash" and amounts[1]-amounts[0]!=amounts[2]):
            return {"status":"refresh_required"}
        values[key] = amounts[:3]
    decline,opening,closing = values["audit"]
    other_decline,other_opening,other_closing = values["packet"]
    return {"status":"arithmetic_only", "currency":"USD", "year_end":"2025-06-30",
            "audit_less_packet_opening":opening-other_opening,
            "difference_in_annual_changes":other_decline-decline,
            "audit_less_packet_closing":closing-other_closing,
            "cash_less_packet_closing":values["cash"][0]-other_closing,
            "against":"The opening figures already differ. Audited ending cash is a third measure. "
                      "These schedules alone cannot establish a loss or identify its cause.",
            "settle":"City Finance opening balances, period adjustments and final ledger-to-budget reconciliation.",
            "sources":[[audit,"PDF page 21"],[packet,"PDF page 79"],[audit,"PDF page 30"]]}


def challenge(task, scope, prior, context):
    """Private screening prompts. Report source limitations separately from matches."""
    found = {}
    for attempt in prior:
        for source in attempt["sources"]:
            if source["status"] != "candidate":
                continue
            identity = (source.get("url","").split("?t=",1)[0], source.get("locator"),
                        source.get("passage_sha256") or source.get("sha256"))
            found[identity] = dict(receipt=attempt.get("id") or attempt.get("closure_id"),
                checked_at=source.get("checked_at",attempt["checked_at"]),
                reference="locate_original" if source.get("url_role")=="parent_index" else "verify_original",
                **{k: source[k] for k in ("url","locator","sha256","source_id","passage_sha256") if k in source})
    current = prior[-1]
    gaps = Counter(r["status"] for r in current["sources"] if r["status"] in INCOMPLETE)
    if scope:
        alternative = ("A budget line, similarly named recipient or payment for another purpose may match. "
                       "Reconcile the line, recipient, fiscal year, cleared amount, use, refund and carryforward separately.")
    elif task.get("grant_id"):
        alternative = ("An application or funding notice can precede actual receipts. Reconcile the award ID, "
                       "draws, invoices, inspections, acceptance and closeout independently.")
    elif context.get("id") == "city-general-fund":
        alternative = ("Budgetary and audited figures may differ in scope or timing. Check both starting balances, "
                       "reconcile adjusting entries and keep cash, fund balance and estimates separate.")
    elif task.get("id","").startswith(("pay-","board-seat-","commission-","appointment-")):
        alternative = ("An appointment or pay rule may apply to another seat or term. Compare dated appointment "
                       "actions with actual disbursements. A name match cannot establish identity.")
    else:
        alternative = ("The match could refer to an earlier proposal, another period or an amended decision. "
                       "Check for a superseding instrument and independently verify execution, payment and delivery when relevant.")
    return {"screening_only":True, "competing_explanation":alternative,
            **({"reconciliation":fiscal_reconciliation(context)} if task.get("id")=="fy25-reconciliation" else {}),
            "current_coverage_gaps":dict(gaps), "distinct_candidate_count":len(found),
            "candidate_receipts":list(found.values())[-12:],
            "corroboration":"Unverified. Inspect the underlying document and an independent dated source. "
                            "If unavailable, document the gap and leave the question open.",
            "case_records":[{k:r[k] for k in ("url","locator","date","sha256") if k in r}
                            for r in context.get("evidence",[]) if r.get("sha256") and r.get("locator")][:20]}


def review_queue(desk, today, tasks, log, history, cards, events, current, grouped, now, contexts):
    """Build private work queues. No public projection, automatic outreach or verdicts."""
    tasks_by_receipt = defaultdict(list)
    for entry in history['attempts']:
        tasks_by_receipt[entry['task_id']].append(entry)
    post_close = {}
    closed_checks = defaultdict(list)
    for check in history.get('post_close_reviews', []):
        if log.get(check['task_id'], {}).get('id') == check['closure_id']:
            closed_checks[check['task_id']].append(check)
            if check['new_candidate']:
                post_close[check['task_id']] = check
    sent = {cards[key]['task']: rows[-1] for key, rows in events.items()}
    summary = Counter()
    review = []
    groups = defaultdict(list)
    pending = sorted(set(tasks) | set(log))
    for key in pending:
        task = tasks.get(key, {})
        last = log.get(key, {})
        scope = last.get('funding_scope', {})
        if not task and not scope:
            continue
        title = task.get('title') or f"{scope['jurisdiction'].title()} line {scope['section']} · {scope['recipient']}"
        url = 'https://wcwatchdog.com/activity/#'+key
        if scope:
            url = 'https://wcwatchdog.com/issues/county-community-funding/#'+key.rsplit('-fy', 1)[0]
        label = '['+title+']('+url+')'
        state = last.get('status', 'unchecked')
        summary[state] += 1
        count = last.get('unresolved_checks', 0)
        prior = sorted(tasks_by_receipt[key], key=lambda row: row['sequence'])
        progress = [row for row in prior if row['status'] in ('editor_closed','editor_reopened') or
                    any(s['status'] == 'candidate' and not s.get('previously_flagged')
                        for s in row.get('sources', []))]
        last_progress = progress[-1]['checked_at'] if progress else (prior[0]['checked_at'] if prior else None)
        idle = (today - datetime.fromisoformat(last_progress.replace('Z', '+00:00')).astimezone(
            ZoneInfo('America/Chicago')).date()).days if last_progress else None
        due = last.get('next_due')
        if state == 'editor_closed':
            checks = closed_checks[key]
            due = checks[-1]['next_due'] if checks else (instant(last['checked_at'])+timedelta(days=14)).isoformat()
            if checks and checks[-1]['coverage_limited']:
                groups['Incomplete checks after closure'].append(label+' · next check due '+due)
        if due and instant(due) <= now:
            groups['Past research due date'].append(label+' · check due '+due)
        next_check = (' · next check due '+due) if due else ''
        if key in post_close:
            reason = 'New evidence after closure'
            last = post_close[key]

        elif state == 'editor_closed':
            continue
        elif state == 'candidate_for_review':
            reason = 'Evidence requiring editorial review'
        elif progress and progress[-1]['status'] == 'candidate_for_review':
            reason = 'Earlier evidence still requiring review'
        elif last.get('deferred_since'):
            reason = 'Deferred sources'
        elif count >= 4:
            reason = 'Persistent gaps for independent review'
        elif state in ('source_unavailable', 'partial_coverage'):
            reason = 'Incomplete source coverage'
        else:
            reason = 'Open checks'
        if idle is not None and idle >= 7:
            bucket = 30 if idle >= 30 else 14 if idle >= 14 else 7
            groups[f'No new lead or decision for {bucket}+ days'].append(label+' · '+str(idle)+' days')
        deadline = due
        earlier = progress[-1] if reason == 'Earlier evidence still requiring review' else None
        if key in post_close or state == 'candidate_for_review' or count >= 4 or earlier:
            evidence = (earlier or last)['sources']
            screened = closed_checks[key] if key in post_close else prior
            review.append({'task_id': key, 'reason': reason, 'checked_at': screened[-1]['checked_at'],
                           'challenge':challenge(task,scope,screened,contexts.get(key,{})),
                           'next_check': deadline, 'source_check_id': (earlier or last).get('id'),
                           'source_checked_at': (earlier or last)['checked_at'], 'closure_id': last.get('closure_id'),
                           'question': task.get('question') or scope['next_record'],
                           'custodian': task.get('custodian') or (
                               'County Finance and County Clerk' if scope['jurisdiction'] == 'county'
                               else 'City Finance and City Recorder'),
                           'evidence_standard': task.get('evidence_standard') or scope['next_record'],
                           'evidence': [{k: row.get(k) for k in ('source_id','url','locator','sha256','passage_sha256','status')}
                                        for row in evidence]})
        counts = Counter(s['status'] for s in last.get('sources', []))
        detail = ', '.join(f'{n} {name}' for name,n in sorted(counts.items()))
        route = ''
        if key in sent:
            route = ' · '+LABELS[sent[key][0]]
        elif key in current:
            route = ' · [Review draft](INBOX.md#request-'+key+')'
        elif scope:
            route = ' · Shared request tasks '+', '.join(k for k, lines in grouped.items() if key in lines)
        groups[reason].append(label+' · '+detail+next_check+route)
    for key, rows in events.items():
        kind, when, ref, promise = rows[-1]
        if kind == 'verified':
            continue
        due = promise or when + timedelta(days=7)
        title = 'Request follow-up due' if due <= today else 'Awaiting follow-up'
        groups[title].append(cards[key]['subject']+' · '+LABELS[kind]+' · '+due.isoformat())
    confirmed = review_evidence(desk, today, review)
    stages = Counter(item['review_stage'] for item in review)
    for item in review:
        if item['review_stage'] == 'unconfirmed':
            continue
        stage = REVIEW_STAGES[item['review_stage']]
        reviewed = item['reviewed_case']
        verdict = ' · '+item['verdict'].replace('_', ' ') if item.get('verdict') else ''
        groups['Aristotle handoffs'].append(
            f"{item['task_id']} · {stage} · {item['last_review_event']} · "
            f"{reviewed['id']} revision {reviewed['revision']}{verdict}")
    lines = ['# Private operations review', 'As of '+today.isoformat()+' Central · [Request inbox](INBOX.md)',
             'Each task counts once in the totals. A task may need several kinds of follow-up. '
             'A new lead is a screening result. Verify the underlying record before deciding whether to reopen or close.',
             ' · '.join(f'{n} {state.replace("_", " ")}' for state,n in sorted(summary.items())),
             '[Independent review queue](REVIEW-QUEUE.json) · Review locally before sharing any redacted packet. '
             'No reviewer answer or delivery is assumed.',
             '### Aristotle review status',
             ' · '.join(f'{description} ({stages[key]})' for key, description in REVIEW_STAGES.items()),
             'The operator verifies each event against a private receipt. An assignment alone leaves receipt unconfirmed. '
             'A returned verdict or proposed follow-up still requires editorial action.']
    for heading, items in sorted(groups.items()):
        lines.extend(['## '+heading+' ('+str(len(items))+')', '\n'.join('- '+item for item in items)])
    (desk/'OPERATIONS.md').write_text('\n\n'.join(lines)+'\n')
    (desk/'REVIEW-QUEUE.json').write_text(json.dumps(
        {'schema_version':1, 'as_of':today.isoformat(), 'items':review, 'confirmed_events':confirmed}, indent=2, ensure_ascii=False)+'\n')


def prepare(data, desk, today, *, now=None):
    now = now or datetime.combine(today,datetime.min.time(),CENTRAL)
    if now.tzinfo is None or now.astimezone(CENTRAL).date() != today:
        raise ValueError("Check time must match the Central reporting day")
    catalog=read(data/'cases.json')['cases']
    tasks={t['id']:t for t in read(data/'tasks.json')['tasks']}
    log={}
    history_log = read(data/'log.json')
    for a in history_log['attempts']:
        if a['sequence']>log.get(a['task_id'],{}).get('sequence',-1):
            log[a['task_id']]=a
    custom=read(desk/'first-review.json')
    settings=read(desk/'sender.json')
    snapshots=desk/'drafts'
    snapshots.mkdir(exist_ok=True)
    cards={p.stem:read(p) for p in snapshots.glob('*.json')}
    if any(k!=token(d) for k,d in cards.items()):
        raise ValueError('Archived draft content has changed')
    contexts = task_contexts(data, catalog, tasks)
    grouped = funding_groups(log)
    current = {}
    journal = desk/'confirmed.json'
    retained = read(journal) if journal.exists() else {}
    already_sent_tasks = {cards[key]['task'] for key in retained}
    seen_requests = {(cards[k]['person'], cards[k]['email'], cards[k]['body']) for k in retained}
    for task, c in contexts.items():
        a = log.get(task, {})
        if task in already_sent_tasks or a.get('status') == 'editor_closed':
            continue
        line_gap = any(log[key].get('unresolved_checks', 0) >= 3 for key in grouped.get(task, []))
        if task not in custom and not line_gap:
            if a.get('request_status') != 'private_draft_suggested':
                continue
            if not tasks[task].get('request_draft') and a.get('unresolved_checks', 0) < 3:
                continue
        draft = render_draft(c, tasks[task], custom.get(task), settings['signature'], settings.get('routes', {}).get(task))
        identity = (draft['person'], draft['email'], draft['body'])
        if identity in seen_requests:
            continue
        seen_requests.add(identity)
        key = token(draft)
        current[task] = key
        if key not in cards:
            cards[key] = draft
            (snapshots/(key+'.json')).write_text(json.dumps(draft,indent=2,ensure_ascii=False)+'\n')
    ledger=desk/'DECISIONS.md'
    content=ledger.read_text() if ledger.exists() else HEADER
    for key in current.values():
        if not re.search(r'^- \[[ xX]\] '+re.escape(key)+r'$',content,re.M):
            content+='\n'+cards[key]['subject']+'\n- [ ] '+key+'\n'
    approvals,events=decisions(content,cards,today)
    # A committed receipt may acquire successors. Removing or rewriting one requires editorial correction.
    confirmed={k:[[stage,day.isoformat(),ref,eta.isoformat() if eta else None] for stage,day,ref,eta in v] for k,v in events.items()}
    for key,history in retained.items():
        if confirmed.get(key,[])[:len(history)]!=history:
            raise ValueError('An earlier receipt changed; restore it and append the new evidence')
    journal.write_text(json.dumps(confirmed,indent=2,sort_keys=True)+'\n')
    ledger.write_text(content)
    sent_tasks={cards[k]['task'] for k in events}
    current = {t: key for t, key in current.items() if t not in sent_tasks}
    monday=today-timedelta(days=today.weekday())
    lines=['# Weekly request inbox','Week of '+monday.isoformat()+' · [Private operations and stalled checks](OPERATIONS.md)',
        '[Review approvals or record a receipt]('+PRIVATE+'/edit/main/outreach/DECISIONS.md) · [View saved decisions](DECISIONS.md)',
        'Review the first three below. You can approve several in one edit. The next refresh opens compose links for approved drafts with a verified address. To refresh immediately, open the [cloud workflow](https://github.com/Them1stocles/warren-county-watchdog-public/actions/workflows/request-inbox.yml) and choose Run workflow.']
    ordered=sorted(current,key=lambda k:(list(custom).index(k) if k in custom else len(custom),k))
    lines.extend(['### Proposed first three',*(f"{i}. [{cards[current[t]]['subject']}](#request-{t})" for i,t in enumerate(ordered[:3],1))])
    if len(ordered)>3:
        lines.append('**Also flagged by scheduled research** · '+', '.join('['+tasks[t]['title']+'](#request-'+t+')' for t in ordered[3:]))
    for task in ordered:
        key=current[task];d=cards[key]
        status='Approved for manual sending' if key in approvals else 'Awaiting your decision'
        page = contexts[task].get('page') or 'https://wcwatchdog.com/issues/'+d['case']+'/'
        directory = '[Office contact source]('+d['directory']+') · ' if d['directory'] else ''
        receipt = log.get(task, {})
        reason = receipt.get('next_action') or receipt.get('summary') or 'Editor-selected request.'
        if grouped.get(task):
            reason += f" One request covers {len(grouped[task])} open funding lines for this office."
        if receipt.get('checked_at'):
            reason += " Last check "+receipt['checked_at']+"."
        if receipt.get('next_due'):
            reason += " Next check due "+receipt['next_due']+"."
        lines.extend(['<a name="request-'+task+'"></a>','## '+d['subject'],status+' · '+d['person']+' · '+(d['email'] or 'Verify recipient before sending'),
            directory+'[Public research]('+page+')', reason,
            '**What would settle this request**  \n'+d['settles'],'**Email draft**\n\n'+d['body'],
            'Approval key: `'+key+'`'])
        if key in approvals and not d['email']:
            lines.append('Verify the office address and add it to routes in [sender settings](sender.json). The revised recipient gets a new approval key.')
        if key in approvals and d['email']:
            uri='mailto:'+d['email']+'?'+urlencode({'subject':mail_subject(d),'body':d['body']},quote_via=quote)
            lines.append('[Open approved email in your mail app]('+uri+')')
    lines.append('## Sent requests and follow-up dates')
    if not events: lines.append('No confirmed sends on file.')
    public={}
    case_ids={c['id'] for c in contexts.values()}
    for key,history in sorted(events.items()):
        d=cards[key];kind,when,ref,promise=history[-1]
        due=promise or when+timedelta(days=7)
        lines.extend(['### '+d['subject'],*(ev[1].isoformat()+' · '+LABELS[ev[0]] for ev in history)])
        if kind!='verified':
            lines.append('Next internal review: '+due.isoformat()+(' · due' if due<=today else '')+'. Check the reply and the next public records. No automatic resend.')
        if d['case'] in case_ids and d['task'] in tasks and d['case'] == contexts[d['task']]['id']:
            for stage,day,_,_ in history:
                entry={'task':d['task'],'stage':stage,'date':day.isoformat()}
                public.setdefault(d['case'],[]).append(entry)
            if kind!='verified':
                public[d['case']][-1]['next_review']=due.isoformat()
    review_queue(desk, today, tasks, log, history_log, cards, events, current, grouped, now, contexts)
    (desk/'INBOX.md').write_text('\n\n'.join(lines)+'\n')
    return {'schema_version':1,'checked':today.isoformat(),'cases':public}

def main():
    p=argparse.ArgumentParser()
    p.add_argument('registry',type=Path);p.add_argument('desk',type=Path);p.add_argument('output',type=Path)
    a=p.parse_args()
    now = datetime.now(CENTRAL)
    status=prepare(a.registry,a.desk,now.date(),now=now)
    a.output.write_text(json.dumps(status,sort_keys=True)+'\n')

if __name__=='__main__':
    main()
