"""Write the private editor index. Only the isolated operations repo receives its output."""
from collections import Counter
from html import escape
import json
import os
import re
from pathlib import Path
import sys
from urllib.parse import urlsplit


def value(text):
    # Government text may contain markup, account mentions or embedded links.
    escaped = escape(' '.join(str(text).split()))
    for character in '@[]*_\x60':
        escaped = escaped.replace(character, f'&#{ord(character)};')
    return '<code>' + escaped + '</code>'


def reference(url):
    parts = urlsplit(url)
    if parts.scheme != 'https' or not parts.hostname or parts.username or parts.password:
        return 'Source in restricted receipt'
    return '<a href="' + escape(url, quote=True) + '">Official record</a>'


def trace_lines(case):
    trace=case.get('decision_review')
    if not trace:return ['Decision and promise review queued.', '']
    entries=['**Decision and promise review** · '+value(trace['checked_at']), '']
    def citation(ident):
        r=trace['citations'][ident]
        return reference(r['url'])+' · '+value(r['locator'])+' · '+value(r['section'].replace('_',' '))
    for stage,signals in trace['stages'].items():
        # Show examples of differing accounts before extra copies of either version.
        unique={s['status']:s for s in signals}
        for status,row in list(unique.items())[:4]:
            entries.append('- '+value(stage.replace('_',' '))+' · '+value(status.replace('_',' '))+' · '+citation(row['evidence']))
    if trace['conflicts']:
        entries+=['','Reconcile conflicting records for '+', '.join(value(k.replace('_',' ')) for k in trace['conflicts'])+'.']
    if trace['promises']:
        entries+=['','**Statements to verify**']
        for promise in trace['promises']:
            entries.append('- '+value(promise['speaker'])+' · '+value(promise['action'])+' · Deadline '+value(promise['deadline_as_stated'])+' · Fulfillment '+value(promise['fulfillment'])+' · '+citation(promise['evidence']))
    else:entries+=['','No attributable commitment has been established in the passages reviewed.']
    entries+=['','**Outstanding records**']
    for step in trace['next_records']:
        entries.append('- '+value(step['stage'].replace('_',' '))+' · '+value(step['likely_custodian'])+' · Check '+value(step['next_due'])+' · '+value(step['reason']))
    entries+=['','Recording and transcript coverage · '+value(trace['transcript_status'].replace('_',' '))]
    for media in trace['media']:
        entries.append('- '+value(media['kind'])+' · '+reference(media['url'])+' · Listed by '+reference(media['linked_by']))
    if not trace['complete'] or trace.get('citation_display_limited'):
        entries.append('Further receipts remain in the private record.')
    return entries+['']


def render(state):
    docs = state['documents']
    cases = state['cases']
    coverage = Counter(entry.get('status', 'queued') for entry in docs.values())
    lines = ['# Private meeting review', '',
             'These are research questions selected by the meeting worker. Verify the source, applicable rule, decision and subsequent records before an editorial disposition.',
             '', 'Last pass ' + value(state['as_of']) + '. Open candidate files ' + str(len(cases)) + '.',
             '', '## Source coverage', '']
    for name, channel in sorted(state['indexes'].items()):
        lines.append('- ' + value(name) + ' · ' + value(channel['status']))
    lines.extend(['', 'Document status counts ' + ', '.join(f'{value(k)} {n}' for k, n in sorted(coverage.items())) + '.', '',
                  '## Possible updates to existing investigations', '',
                  'Check the original passage against the existing assignment. A later mention can refer to another project or a different accounting period.', ''])
    citations = {row['id']: row for row in state.get('evidence', [])}
    matches = sorted(state.get('public_case_matches', {}).values(), key=lambda match: match['observed_at'], reverse=True)
    if not matches:
        lines.append('No recent matches in this pass.')
    for match in matches[:40]:
        receipt = citations.get(match['evidence_id'])
        location = (reference(docs[receipt['document']]['url']) + ' · ' + value(receipt['locator'])
                    if receipt else 'Earlier receipt ' + value(match['evidence_id']))
        lines.append('- ' + value(match['task_id']) + ' · ' + location + ' · ' + value(match['observed_at']))
    lines.extend(['', '## Cases due for review', ''])
    for key, case in sorted(cases.items(), key=lambda row: (row[1]['due'], row[0])):
        doc = docs[case['origin']]
        lines.extend([f"### {value(case['headline'])}", '',
                      f"{value(case['jurisdiction'])} · Due {value(case['due'])} · Checks {int(case['checks'])} · {value(case['status'])}", '',
                      reference(doc['url']) + ' · Case ' + value(key), '',
                      value(case.get('review_question') or case.get('next_record') or
                            'Match the decision to an order, disbursement and signed acceptance, or identify what would disprove the lead.'), ''])
        lines.extend(["**Before resolving this case**", "",
                      "Cite the strongest evidence for the working explanation and any record that challenges it. "
                      "Identify another explanation that fits the facts and the dated record that would distinguish them. "
                      "Keep unverified parts open.", ""])
        lines.extend(trace_lines(case))
    return '\n'.join(lines)


def funding_review(attempts):
    """Retain earlier candidate citations when a later source check is blocked."""
    latest = {}
    candidates = {}
    for attempt in attempts:
        if not attempt.get('funding_scope'):
            continue
        key = attempt['task_id']
        latest[key] = attempt
        pending = candidates.setdefault(key, {})
        for source in attempt['sources']:
            if source['status'] == 'candidate':
                identity = (source['url'], source.get('passage_sha256') or source['sha256'], source['locator'])
                pending.setdefault(identity, source)
    if not latest:
        return ''
    lines = ['## Community funding review', '',
             'Each row refers to one authorized line and fiscal year. Check named payments against voids or reversals, recipient receipts, spending evidence and the applicable balance rule before an editor records a conclusion.', '']
    for key, attempt in latest.items():
        scope = attempt['funding_scope']
        lines.append('### '+value(key)+' · '+value(scope['recipient']))
        lines.append('Approved purpose · '+value(scope['purpose'])+' · Fiscal period '+value(scope['period']['start'])+' to '+value(scope['period']['end']))
        lines.append('Last source check '+value(attempt['checked_at'])+' · '+value(attempt['status'])+' · Next due '+value(attempt.get('next_due') or 'see editorial disposition'))
        for source in candidates[key].values():
            lines.append('- Review '+reference(source['url'])+' · '+value(source['locator'])+' · '+value(', '.join(source.get('progress_signals', [])))+' · '+value(source.get('line_identity', 'verify fiscal year, recipient and purpose')))
        if not candidates[key]:
            lines.append('Awaiting attributable records. Use the line-specific custodian and draft on the resident funding card.')
        lines.append('')
    return '\n'.join(lines)


def new_meeting_evidence(state, previous):
    """Private proof when a single run both discovers the listing and opens the case."""
    if state["revision"] != previous.get("revision", 0) + 1:
        raise ValueError("Nonconsecutive meeting snapshots")
    checked = state["as_of"]
    evidence = {e["id"]: e for e in state["evidence"]}
    found = []
    for key in state["cases"].keys() - previous.get("cases", {}).keys():
        case = state["cases"][key]
        did = case["origin"]
        doc = state["documents"][did]
        source = doc["source"]
        if source not in {"city-board", "city-committees", "school-board", "county-minutes"}:
            continue
        old = previous.get("indexes", {}).get(source, {})
        current = state["indexes"][source]
        if (not old.get("last_ok") or did in old["seen"] or did in previous.get("documents", {})
                or current.get("last_ok") != checked or did not in current["seen"]
                or did in current.get("unlisted", []) or case.get("opened_at") != checked
                or not case.get("next_record") or case["due"] <= checked):
            continue
        archived = {v["sha256"] for v in doc["versions"] if v.get("archive") == "preserved" and v["fetched_at"] == checked}
        for rid in case["observations"]:
            r = evidence[rid]
            if r["document"] == did and r.get("locator") and r["digest"] in archived:
                found.append(dict(case_id=key, source_id=source, document_id=did, evidence_id=rid,
                                  sha256=r["digest"], locator=r["locator"], next_due=case["due"]))
                break
    return sorted(found, key=lambda r: r["case_id"])


def record_run(directory, state, env, previous=None):
    event = env.get('GITHUB_EVENT_NAME')
    run = env.get('GITHUB_RUN_ID', '')
    attempt = env.get('GITHUB_RUN_ATTEMPT', '')
    repo = 'Them1stocles/warren-county-watchdog-public'
    if env.get('GITHUB_ACTIONS') != 'true' or env.get('GITHUB_REPOSITORY', '').lower() != repo.lower():
        return
    if event not in {'schedule', 'workflow_dispatch'} or not all(re.fullmatch(r'[0-9]{1,24}', v) for v in (run, attempt)):
        raise ValueError('Unexpected meeting run metadata')
    receipt = {'event': event, 'checked_at': state['as_of'], 'revision': state['revision'],
               'url': f'https://github.com/{repo}/actions/runs/{run}/attempts/{attempt}'}
    runs = directory / 'runs'
    runs.mkdir(exist_ok=True)
    if previous is not None and event == 'schedule' and attempt == '1':
        receipt['new_listing_case_evidence'] = new_meeting_evidence(state, previous)
    data = json.dumps(receipt, indent=2) + '\n'
    (runs / f'{run}-{attempt}.json').write_text(data)
    first = runs / 'first-scheduled.json'
    if event == 'schedule' and attempt == '1' and not first.exists():
        first.write_text(data)


if __name__ == '__main__':
    directory = Path(sys.argv[1])
    state = json.loads((directory / 'state.json').read_text())
    funding_log = Path(__file__).resolve().parents[1] / 'research/log.json'
    funding = funding_review(json.loads(funding_log.read_text())['attempts'])
    (directory / 'REVIEW.md').write_text(render(state) + '\n' + funding + '\n')
    previous = json.loads(Path(sys.argv[2]).read_text()) if len(sys.argv) > 2 else None
    record_run(directory, state, os.environ, previous)
