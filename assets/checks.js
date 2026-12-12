import {actions, collect, schedules} from './schedules.js';

const titles = {
  'charity.yml':'Community funding', 'electricity-review.yml':'Electricity rates',
  'legislature-monitor.yml':'Tennessee representatives', 'meeting-review.yml':'Meetings',
  'participation-review.yml':'Resident help links', 'request-inbox.yml':'Request status',
  'research.yml':'Research desk'
};
const states = {
  rerun:'Rerun only. Awaiting a new automatic check.', healthy:'Ran successfully', overdue:'Overdue', failed_and_overdue:'Failed and overdue',
  disabled:'Disabled', stuck:'Delayed over an hour', pending:'Awaiting first scheduled run',
  failed:'Unsuccessful run', in_progress:'In progress', unavailable:'Cannot verify'
};
const when = new Intl.DateTimeFormat('en-US', {
  month:'short',day:'numeric',year:'numeric',hour:'numeric',minute:'2-digit',
  timeZone:'America/Chicago',timeZoneName:'short'
});
function nextSlot(name, now) {
  const [minute,hours,weekday] = schedules[name];
  for (let offset=0; offset<=7; offset++) {
    const day = new Date(now + offset*86400000);
    if (weekday!==undefined && day.getUTCDay()!==weekday) continue;
    for (const hour of hours) {
      const slot = day.setUTCHours(hour,minute,0,0);
      if (slot>now) return slot;
    }
  }
}
const button = document.getElementById('check-runs');
const list = document.getElementById('run-list');
const message = document.getElementById('check-result');
button.hidden = false;
button.addEventListener('click', async () => {
  button.disabled = true;
  list.replaceChildren();
  message.textContent = 'Reading public schedules…';
  const now = Date.now();
  try {
    const results = await collect(now, (url,options) => fetch(url,{
      ...options, credentials:'omit', referrerPolicy:'no-referrer', cache:'no-store',
      headers:{Accept:'application/vnd.github+json'}
    }));
    for (const name of Object.keys(schedules)) {
      const result = results.find(r=>r.name===name);
      const row = document.createElement('div');
      const title = document.createElement('dt');
      const detail = document.createElement('dd');
      const link = document.createElement('a');
      title.textContent = titles[name];
      link.rel = 'noreferrer';
      link.href = actions+(result?.run ? '/runs/'+result.run : '/workflows/'+name+'?query=event%3Aschedule');
      link.textContent = states[result?.status] || states.unavailable;
      detail.append(link);
      if (result?.started) detail.append(' · Started '+when.format(result.started));
      if (result?.status!=='disabled') {
        const next = document.createElement('small');
        next.textContent = 'Next planned slot · '+when.format(nextSlot(name,now));
        detail.append(next);
      }
      row.append(title,detail);
      list.append(row);
    }
    message.textContent = 'Schedule comparison · '+when.format(now)+' · Times use your device clock.';
  } catch {
    message.textContent = 'Could not check schedules. See the GitHub run history below.';
  } finally {
    button.disabled = false;
  }
});
