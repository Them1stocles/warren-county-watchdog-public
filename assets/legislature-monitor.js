/* Each resident page reads a small public receipt. Render only recognized fields. */
(() => {
  'use strict';
  const panel = document.querySelector('[data-legislature-monitor]');
  if (!panel) return;
  const result = panel.querySelector('.monitor-result');
  const memberNames = {
    'paul-sherrell': 'Rep. Paul Sherrell',
    'janice-bowling': 'Sen. Janice Bowling',
    'paul-bailey': 'Sen. Paul Bailey'
  };
  const states = {
    pending: 'Waiting for the first check',
    ok: 'Source check completed',
    partial: 'Some records could not be checked',
    failed: 'Source check failed'
  };
  const triggers = {
    schedule: 'Scheduled cloud check',
    workflow_dispatch: 'Manually started cloud check',
    local: 'Local check',
    pending: 'Awaiting a receipt'
  };
  const format = new Intl.DateTimeFormat('en-US', {
    timeZone: 'America/Chicago', timeZoneName: 'short', month: 'short', day: 'numeric',
    year: 'numeric', hour: 'numeric', minute: '2-digit'
  });

  function element(tag, value) {
    const el = document.createElement(tag);
    if (value) el.textContent = value;
    return el;
  }
  function shortText(value, limit = 400) {
    return typeof value === 'string' ? value.trim().slice(0, limit) : '';
  }
  function instant(value) {
    if (typeof value !== 'string' || !/^\d{4}-\d\d-\d\dT\d\d:\d\d:\d\d(?:\.\d+)?(?:Z|[+-]\d\d:\d\d)$/.test(value)) return null;
    const time = new Date(value);
    return Number.isFinite(time.getTime()) ? time : null;
  }
  function dated(label, value) {
    const p = element('p');
    p.append(element('strong', label + ' '));
    const time = element('time', format.format(value));
    time.dateTime = value.toISOString();
    p.append(time);
    return p;
  }
  function link(label, value, run = false) {
    let url;
    try { url = new URL(value); } catch { return element('span', label); }
    if (url.protocol !== 'https:' || url.username || url.password || url.port) return element('span', label);
    const safeRun = url.hostname === 'github.com' &&
      /^\/Them1stocles\/warren-county-watchdog-public\/actions\/runs\/\d+\/?$/i.test(url.pathname) &&
      !url.search && !url.hash;
    const sourceHosts = ['open.pluralpolicy.com', 'data.openstates.org', 'openstates.org',
      'wapp.capitol.tn.gov', 'capitol.tn.gov'];
    const publicMirror = url.hostname === 'github.com' &&
      /^\/(?:govbot-data\/tn-115|openstates\/people)(?:\/|$)/i.test(url.pathname);
    if (run ? !safeRun : !(publicMirror || sourceHosts.includes(url.hostname))) return element('span', label);
    const a = element('a', label);
    a.href = url.href;
    a.rel = 'noreferrer';
    return a;
  }
  function render(receipt) {
    if (!receipt || receipt.schema_version !== 1 ||
        !Object.hasOwn(states, receipt.status) || !Object.hasOwn(triggers, receipt.trigger)) {
      throw Error('Unreadable receipt');
    }
    const checked = instant(receipt.checked_at);
    const next = instant(receipt.next_due);
    if (receipt.status !== 'pending' && (!checked || receipt.trigger === 'pending')) throw Error('Missing check time');
    if (!next || (checked && next <= checked)) throw Error('Missing next check');
    const view = document.createDocumentFragment();
    view.append(element('h3', states[receipt.status]));
    if (checked) {
      const label = receipt.trigger === 'schedule' && receipt.attempt > 1 ? 'Retry of a scheduled cloud check' : triggers[receipt.trigger];
      view.append(dated(label + ' ·', checked));
      if (receipt.run_url) view.append(link('Open this run on GitHub', receipt.run_url, true));
    } else {
      view.append(element('p', 'No completed check has been recorded yet.'));
    }
    view.append(dated('Next planned check ·', next));
    if (Date.now() > next.getTime()) {
      view.append(element('p', 'That check is due. A newer receipt has yet to appear here.'));
    }
    if (receipt.status !== 'pending') {
      view.append(element('h3', 'Sources checked'));
      const list = element('ul');
      for (const source of Array.isArray(receipt.sources) ? receipt.sources.slice(0, 12) : []) {
        if (!source || !shortText(source.label)) continue;
        const li = element('li');
        li.append(link(shortText(source.label, 120), source.url));
        const details = [shortText(source.status, 60).replaceAll('_', ' '), shortText(source.detail)].filter(Boolean);
        if (details.length) li.append(document.createTextNode(' · ' + details.join('. ')));
        list.append(li);
      }
      if (list.children.length) view.append(list);
      else view.append(element('p', 'No individual source result is available for this attempt.'));
      view.append(element('h3', 'What the check found'));
      const people = element('ul');
      const rows = Array.isArray(receipt.members) ? receipt.members : [];
      const slugs = Object.keys(memberNames);
      const focus = panel.dataset.monitorFocus;
      if (Object.hasOwn(memberNames, focus)) {
        slugs.splice(slugs.indexOf(focus), 1);
        slugs.unshift(focus);
      }
      for (const slug of slugs) {
        const row = rows.find(m => m && m.slug === slug);
        const li = element('li');
        li.append(element('strong', memberNames[slug] + '. '));
        li.append(document.createTextNode(shortText(row?.summary) || 'No finding available for this check.'));
        for (const measure of Array.isArray(row?.measures) ? row.measures.slice(0, 8) : []) {
          if (measure && /^(HB|SB|HR|SR|HJR|SJR)\d{1,5}$/.test(measure.bill)) {
            li.append(document.createTextNode(' · '), link('Check ' + measure.bill + ' in the state record', measure.url));
          }
        }
        people.append(li);
      }
      view.append(people);
    }
    const first = receipt.first_scheduled;
    const firstTime = instant(first?.checked_at);
    const proofLink = link('View the scheduled run', first?.run_url, true);
    if (firstTime && proofLink.tagName === 'A') {
      const proof = dated('First scheduled source receipt ·', firstTime);
      proof.append(document.createTextNode(' · '), proofLink);
      view.append(proof);
    } else {
      view.append(element('p', 'Confirmation of the first automatic run is pending.'));
    }
    result.replaceChildren(view);
  }

  // A network failure must never turn an old or missing receipt into a successful check.
  const url = new URL(panel.dataset.legislatureMonitor, document.baseURI);
  if (url.origin !== location.origin) return;
  fetch(url, {credentials: 'omit', cache: 'no-store', redirect: 'error'})
    .then(response => {
      if (!response.ok) throw Error('Receipt unavailable');
      return response.json();
    })
    .then(render)
    .catch(() => result.replaceChildren(element('p',
      'The latest check receipt could not be displayed. Open the receipt below or return later.')));
})();
