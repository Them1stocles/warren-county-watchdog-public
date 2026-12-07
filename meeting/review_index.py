"""Write the private editor index. Only the isolated operations repo receives its output."""
from collections import Counter
from html import escape
import json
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
                  '## Cases due for review', ''])
    for key, case in sorted(cases.items(), key=lambda row: (row[1]['due'], row[0])):
        doc = docs[case['origin']]
        lines.extend([f"### {value(case['headline'])}", '',
                      f"{value(case['jurisdiction'])} · Due {value(case['due'])} · Checks {int(case['checks'])} · {value(case['status'])}", '',
                      reference(doc['url']) + ' · Case ' + value(key), '',
                      value(case.get('review_question') or case.get('next_record') or
                            'Match the decision to an order, disbursement and signed acceptance, or identify what would disprove the lead.'), ''])
    return '\n'.join(lines)


if __name__ == '__main__':
    directory = Path(sys.argv[1])
    state = json.loads((directory / 'state.json').read_text())
    (directory / 'REVIEW.md').write_text(render(state) + '\n')
