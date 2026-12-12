'use strict';

const registryBase = new URL('.', document.currentScript.src);

const taskStates = {
  editor_closed: 'Closed with cited evidence',
  editor_reopened: 'Reopened by the editor',
  candidate_for_review: 'Possible match · needs review',
  waiting_for_record: 'Still seeking the record',
  source_unavailable: 'Source unavailable',
  partial_coverage: 'Part of the search completed'
};
const timeOptions = { month: 'short', day: 'numeric', year: 'numeric', timeZone: 'America/Chicago' };

function element(tag, content, className) {
  const el = document.createElement(tag);
  if (typeof content === 'string') el.textContent = content;
  if (className) el.className = className;
  return el;
}

function formatDate(value, withTime = false) {
  if (!value) return '';
  const dateOnly = /^\d{4}-\d{2}-\d{2}$/.test(value);
  const date = new Date(dateOnly ? value + 'T12:00:00Z' : value);
  if (!Number.isFinite(date.getTime())) return String(value);
  const options = withTime && !dateOnly
    ? { ...timeOptions, hour: 'numeric', minute: '2-digit', timeZoneName: 'short' }
    : timeOptions;
  return new Intl.DateTimeFormat('en-US', options).format(date);
}

function time(value, withTime = false) {
  const result = element('time', formatDate(value, withTime));
  result.dateTime = value;
  return result;
}

function link(label, url) {
  try {
    const target = new URL(url);
    if (target.protocol !== 'https:' || target.username || target.password) return element('span', label);
    const node = element('a', label);
    node.href = target.href;
    node.rel = 'noreferrer';
    return node;
  } catch {
    return element('span', label);
  }
}

function disclosure(label) {
  const details = element('details');
  details.append(element('summary', label));
  return details;
}

function caption(label, value) {
  const pair = element('div');
  pair.append(element('dt', label));
  const description = element('dd');
  if (value instanceof Node) description.append(value);
  else description.textContent = value;
  pair.append(description);
  return pair;
}

function renderEvidence(evidence) {
  const details = disclosure('Read the cited evidence (' + evidence.length + ')');
  const list = element('ul', undefined, 'record-list');
  for (const item of evidence) {
    const row = element('li');
    const heading = element('strong');
    heading.append(link(item.title, item.url));
    row.append(heading);
    const locator = element('div', [item.locator, item.date ? 'Checked ' + formatDate(item.date) : ''].filter(Boolean).join(' · '), 'raw-date');
    row.append(locator, element('p', item.observation));
    if (item.limitation) row.append(element('p', item.limitation, 'muted'));
    if (item.sha256) {
      const fingerprint = disclosure('File fingerprint');
      fingerprint.append(element('code',item.sha256));
      row.append(fingerprint);
    }
    list.append(row);
  }
  details.append(list);
  return details;
}

function renderHistory(attempts, evidence) {
  const details = disclosure('View the agent’s search history (' + attempts.length + ')');
  const list = element('ol', undefined, 'attempts');
  for (const attempt of attempts) {
    const row = element('li');
    const stamp = element('div', undefined, 'attempt-stamp');
    stamp.append(time(attempt.checked_at, true), document.createTextNode(' · ' + attempt.owner));
    row.append(stamp, element('strong', taskStates[attempt.status] || 'Check recorded'), element('p', attempt.summary));
    if (attempt.run_url) row.append(link('Open this cloud run', attempt.run_url));
    const sources = element('ol', undefined, 'source-checks');
    for (const item of attempt.sources) {
      const check = element('li');
      const title = item.title || item.source_id;
      check.append(link(item.url_role === 'parent_index' ? title + ' · find via official index' : title, item.url));
      const cited = item.sha256 && evidence.find(record => record.sha256 === item.sha256);
      if (item.url_role === 'parent_index' && cited) {
        const record = new URL(cited.url);
        const page = /^PDF page (\d+)$/.exec(item.locator || '');
        record.hash = page ? 'page=' + page[1] : '';
        const matched = element('p');
        matched.append(link('Open the matching cited file · ' + cited.title, record.href));
        check.append(matched);
      }
      if (item.locator) check.append(element('span',item.locator,'check-method'));
      if (item.detail) check.append(element('p',item.detail));
      const summary = disclosure('Check receipt');
      if (item.status) summary.append(element('span', 'Result · ' + item.status.replaceAll('_',' '), 'check-method'));
      if (item.method) summary.append(element('span', 'Method · ' + item.method, 'check-method'));
      if (item.checked_at) summary.append(element('span', 'Accessed · ' + formatDate(item.checked_at, true), 'check-method'));
      if (item.sha256) summary.append(element('span','File fingerprint (SHA-256)','check-method'),element('code',item.sha256));
      check.append(summary);
      sources.append(check);
    }
    row.append(sources);
    list.append(row);
  }
  details.append(list);
  return details;
}

function renderTask(task, attempts, logAvailable) {
  const latest = attempts[0];
  const block = element('article', undefined, 'task');
  block.id = task.id;
  const status = latest ? (taskStates[latest.status] || 'Check recorded') : (logAvailable ? 'Queued for first check' : 'Check history unavailable');
  const badge = element('span', status, 'task-tag');
  if (latest) badge.dataset.state = latest.status;
  block.append(badge, element('h3', task.title), element('p', task.question));
  const metadata = element('dl', undefined, 'task-data');
  metadata.append(caption('Assigned to', task.owner));
  if (latest?.checked_at) metadata.append(caption('Last check', time(latest.checked_at, true)));
  const due = latest ? latest.next_due : task.review_at;
  if (due) metadata.append(caption('Next check due', time(due, true)));
  block.append(metadata);
  if (latest?.next_action) block.append(element('h4','Next step'),element('p',latest.next_action));
  if (latest?.summary) block.append(element('h4','Latest search result'),element('p',latest.summary));
  if (task.evidence?.length) {
    block.append(element('h4','What the records establish'),element('p',task.evidence[0].observation));
    if(task.evidence[0].limitation) block.append(element('p',task.evidence[0].limitation,'muted'));
    block.append(renderEvidence(task.evidence));
  }
  if (attempts.length) block.append(renderHistory(attempts, task.evidence || []));
  const plan = disclosure('What would settle this question?');
  plan.append(element('p', task.evidence_standard), element('h4', 'Sources assigned'));
  const scope = element('ul', undefined, 'scope-list');
  for (const source of task.sources) {
    const row = element('li');
    row.append(link(source.title, source.url));
    if (source.terms?.length) row.append(element('span','Record search terms · ' + source.terms.join(' / '),'check-method'));
    if (source.link_terms?.length) row.append(element('span','Document links considered · ' + source.link_terms.join(' / '),'check-method'));
    scope.append(row);
  }
  plan.append(scope);
  block.append(plan);
  if (task.request_draft) {
    const request = disclosure('Suggested records request');
    if (latest?.request_status === 'private_draft_suggested') request.append(element('p', 'The agent has flagged this task for a private request draft after repeated checks. An editor decides whether to send it.'));
    request.append(element('p', 'Likely custodian · ' + task.custodian), element('p',task.request_draft,'request-text'));
    if (navigator.clipboard?.writeText) {
      const controls = element('div', undefined, 'request-controls');
      const copy = element('button', 'Copy request wording');
      copy.type = 'button';
      const result = element('span');
      result.setAttribute('role','status');
      copy.addEventListener('click', async () => {
        try { await navigator.clipboard.writeText(task.request_draft); result.textContent = 'Copied.'; }
        catch { result.textContent = 'Select the wording above to copy it.'; }
      });
      controls.append(copy, result);
      request.append(controls);
    }
    const action = element('a', 'How to request the record');
    action.href = '#request';
    request.append(action);
    block.append(request);
  }
  return block;
}

function calendarDate(value) {
  return new Date(value).toISOString().replace(/[-:]/g, '').replace(/\.\d{3}/, '');
}

function calendarText(value) {
  return String(value).replaceAll('\\', '\\\\').replace(/\r\n|\n|\r/g, '\\n').replaceAll(',', '\\,').replaceAll(';', '\\;');
}

function foldCalendarLine(line) {
  const encoder = new TextEncoder();
  let result = '', size = 0;
  for (const char of line) {
    const length = encoder.encode(char).length;
    if (size + length > 75) { result += '\r\n '; size = 1; }
    result += char;
    size += length;
  }
  return result;
}

function calendarDownload(entries, updated) {
  const lines = ['BEGIN:VCALENDAR','VERSION:2.0','PRODID:-//Warren County Watchdog//Public Research//EN','CALSCALE:GREGORIAN'];
  const stamp = calendarDate(updated || Date.now());
  for (const {task,date} of entries) {
    const anchor = document.querySelector('link[rel="canonical"]').href + '#' + encodeURIComponent(task.id);
    const start = /^\d{4}-\d{2}-\d{2}$/.test(date)
      ? 'DTSTART;VALUE=DATE:' + date.replaceAll('-','')
      : 'DTSTART:' + calendarDate(date);
    lines.push('BEGIN:VEVENT','UID:' + encodeURIComponent(task.id) + '@warren-county-watchdog-public.github.io',
      'DTSTAMP:' + stamp, start, 'SUMMARY:' + calendarText('Watchdog recheck · ' + task.title),
      'DESCRIPTION:' + calendarText(task.question), 'URL:' + anchor, 'END:VEVENT');
  }
  lines.push('END:VCALENDAR');
  const download = element('a', 'Download recheck calendar (.ics)', 'calendar-download');
  download.href = URL.createObjectURL(new Blob([lines.map(foldCalendarLine).join('\r\n') + '\r\n'], {type:'text/calendar;charset=utf-8'}));
  download.download = 'watchdog-rechecks.ics';
  return download;
}

async function load(filename) {
  const response = await fetch(new URL(filename, registryBase), {cache:'no-cache'});
  if (!response.ok) throw new Error('Unavailable');
  const data = await response.json();
  if (data.schema_version !== 1) throw new Error('Unsupported edition');
  return data;
}

async function display() {
  const [registry,log] = await Promise.allSettled([load('tasks.json'),load('log.json')]);
  const update = document.getElementById('update');
  if (registry.status !== 'fulfilled' || !Array.isArray(registry.value.tasks)) {
    update.textContent = 'The task register could not be loaded. Refresh the page to try again.';
    return;
  }
  const assigned = new Set((document.getElementById('task-list').dataset.taskIds || '').split(/\s+/));
  const tasks = registry.value.tasks.filter(task => assigned.has(task.id));
  const logAvailable = log.status === 'fulfilled' && Array.isArray(log.value.attempts);
  const attempts = logAvailable ? log.value.attempts : [];
  const taskList = document.getElementById('task-list');
  const calendar = document.getElementById('calendar');
  taskList.replaceChildren();
  const due = [];
  let closed = 0;
  for (const task of tasks) {
    const history = attempts.filter(a => a.task_id === task.id).sort((a,b) => b.sequence - a.sequence);
    if (history[0]?.status === 'editor_closed') closed++;
    taskList.append(renderTask(task, history, logAvailable));
    const next = history.length ? history[0].next_due : task.review_at;
    if (next) due.push({task, date:next});
  }
  due.sort((a,b) => Date.parse(a.date) - Date.parse(b.date));
  for (const entry of due) {
    const item = element('li');
    const taskLink = element('a',entry.task.title);
    taskLink.href = '#' + encodeURIComponent(entry.task.id);
    item.append(time(entry.date, true),taskLink);
    if (Date.parse(entry.date) < Date.now()) item.append(element('small','Recheck due · awaiting the next run'));
    calendar.append(item);
  }
  const requestDue = document.getElementById('request-due');
  if (requestDue && due.length) {
    const next = due[0];
    const nextLink = element('a', next.task.title);
    nextLink.href = '#' + encodeURIComponent(next.task.id);
    requestDue.replaceChildren('Next scheduled record check · ', time(next.date, true), ' · ', nextLink);
  }
  if (due.length) calendar.after(calendarDownload(due, logAvailable ? log.value.as_of : null));
  if (!due.length) {
    const message = tasks.length && closed === tasks.length ? 'All assigned checks are closed with cited evidence.' : 'Recheck dates appear after the first attempt.';
    calendar.append(element('li', logAvailable ? message : 'The published schedule is unavailable.'));
  }
  document.getElementById('task-count').textContent = tasks.length + (tasks.length === 1 ? ' task' : ' tasks');
  if (!logAvailable) update.textContent = 'The task register is available. Its search history could not be loaded; refresh to retry.';
  else if (log.value.as_of) update.textContent = 'Latest published log · ' + formatDate(log.value.as_of, true);
  else update.textContent = 'The first research checks are pending.';
  const target = document.getElementById(location.hash.slice(1));
  if (target?.classList.contains('task')) target.scrollIntoView();
}
display().catch(() => { document.getElementById('update').textContent = 'The research log could not be displayed. Its JSON files can be opened directly.'; });

async function showRequestStatus() {
  const section = document.getElementById('request-progress');
  if (!section) return;
  const target = document.getElementById('request-status');
  const register = await load('request-status.json');
  const labels = {sent:'Request sent', acknowledged:'Receipt acknowledged', referred:'Referred to another office',
    mail_reply:'Matching email reply observed · review pending', reply:'Reply reviewed', partial:'Some records received', fee:'Fee estimate received', agenda:'Listed on a meeting agenda',
    discussed:'Discussed at a meeting', decision:'Decision recorded', verified:'Supporting evidence reviewed for this request'};
  const events = register.cases[section.dataset.case] || [];
  if (!events.length) {
    target.textContent = 'No confirmed Watchdog request on file as of ' + formatDate(register.checked) + '.';
    return;
  }
  const list = element('ul');
  for (const event of [...events].sort((a,b) => a.date.localeCompare(b.date))) {
    if (!Object.hasOwn(labels, event.stage)) continue;
    const row = element('li',formatDate(event.date) + ' · ' + labels[event.stage] + ' · ');
    const link = element('a', 'Research task');
    link.href = '#' + encodeURIComponent(event.task);
    row.append(link);
    if (event.next_review) row.append(' · Follow-up review ' + formatDate(event.next_review));
    list.append(row);
  }
  target.textContent = 'Confirmed Watchdog outreach through ' + formatDate(register.checked);
  target.after(list);
}
showRequestStatus().catch(() => {});
