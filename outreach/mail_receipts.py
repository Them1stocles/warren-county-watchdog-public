"""Optional read-only sync of approved, tagged requests in a dedicated IMAP mailbox."""
from datetime import datetime
from email import policy
from email.parser import BytesParser
from email.utils import getaddresses
import hashlib
import imaplib
import os
from pathlib import Path
import re
import ssl
import sys
from zoneinfo import ZoneInfo

from inbox import decisions, mail_subject, read, token

TZ = ZoneInfo('America/Chicago')
HEADERS = '(INTERNALDATE BODY.PEEK[HEADER.FIELDS (FROM TO SUBJECT MESSAGE-ID IN-REPLY-TO REFERENCES)])'

def addresses(message, field):
    return {addr.casefold() for _,addr in getaddresses(message.get_all(field,[]))}

def message_ids(value):
    return set(re.findall(r'<[^<>\s]{1,245}>',str(value or '')))

def ref(mid):
    return 'mail-'+hashlib.sha256(mid.encode()).hexdigest()

def fetch_headers(client, folder, tag):
    if not re.fullmatch(r'[\w /\[\].-]{1,80}',folder):
        raise ValueError('Invalid mailbox folder')
    status,_=client.select('"'+folder+'"',readonly=True)
    if status!='OK':
        raise ValueError('Cannot open configured folder')
    status,found=client.uid('search',None,'HEADER','Subject','"'+tag+'"')
    if status!='OK':
        raise ValueError('Mailbox search failed')
    rows=[]
    for uid in found[0].split()[-25:]:
        status,parts=client.uid('fetch',uid,HEADERS)
        if status!='OK':
            raise ValueError('Header fetch failed')
        for part in parts:
            if not isinstance(part,tuple):
                continue
            header,body=part
            stamp=re.search(rb'INTERNALDATE "([^"]+)"',header)
            if stamp and len(body)<=65536:
                day=datetime.strptime(stamp[1].decode().strip(),'%d-%b-%Y %H:%M:%S %z').astimezone(TZ).date()
                rows.append((day,BytesParser(policy=policy.default).parsebytes(body)))
    return sorted(rows,key=lambda row:row[0])

def match_sent(rows, draft, mailbox):
    for day,msg in rows:
        ids=message_ids(msg.get('Message-ID'))
        if (str(msg.get('Subject',''))==mail_subject(draft) and addresses(msg,'From')=={mailbox}
                and addresses(msg,'To')=={draft['email'].casefold()} and len(ids)==1):
            return day,ids.pop()
    return None

def match_replies(rows, draft, sent_id):
    for day,msg in rows:
        ids=message_ids(msg.get('Message-ID'))
        parents=message_ids(msg.get('In-Reply-To')) | message_ids(msg.get('References'))
        if sent_id in parents and addresses(msg,'From')=={draft['email'].casefold()} and len(ids)==1:
            yield day,ids.pop()

def sync(desk, client, mailbox, sent_folder, inbox_folder):
    today=datetime.now(TZ).date()
    cards={p.stem:read(p) for p in (desk/'drafts').glob('*.json')}
    ledger=desk/'DECISIONS.md'
    content=ledger.read_text()
    approved,events=decisions(content,cards,today)
    changes=[]
    for k in sorted(approved):
        d=cards[k]
        if k!=token(d) or not d['email']:
            continue
        history=events.get(k,[])
        if history and history[-1][0]=='verified':
            continue
        tag='[WCW '+d['task']+']'
        sent=match_sent(fetch_headers(client,sent_folder,tag),d,mailbox)
        if not sent: continue
        day,mid=sent
        if not history and day<=today:
            changes.append((k,'sent',day,ref(mid)))
        floor=history[-1][1] if history else day
        seen={e[2] for e in history}
        for day,mid in match_replies(fetch_headers(client,inbox_folder,tag),d,mid):
            reference=ref(mid)
            if floor<=day<=today and reference not in seen:
                changes.append((k,'mail_reply',day,reference))
                seen.add(reference)
    if changes:
        new=content+''.join(f'\nEVENT {key} | {kind} | {day} | {reference}\n' for key,kind,day,reference in changes)
        decisions(new,cards,today)
        ledger.write_text(new)

if __name__=='__main__':
    if os.environ.get('WATCHDOG_MAIL_SYNC')=='enabled':
        # Use a dedicated Watchdog mailbox and provider-issued credentials. Never log server responses.
        with imaplib.IMAP4_SSL(os.environ['MAIL_HOST'],ssl_context=ssl.create_default_context(),timeout=20) as client:
            box=os.environ['MAIL_ACCOUNT'].casefold()
            client.login(box,os.environ['MAIL_APP_PASSWORD'])
            sync(Path(sys.argv[1]),client,box,os.environ['MAIL_SENT_FOLDER'],os.getenv('MAIL_INBOX_FOLDER') or 'INBOX')
