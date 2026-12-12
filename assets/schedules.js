// Isolated external observer. All remote reads use the public Actions API.
const repo = 'Them1stocles/warren-county-watchdog-public';
export const actions = 'https://github.com/' + repo + '/actions';
const api = 'https://api.github.com/repos/' + repo + '/actions';
const hour = 3600000;
const day = 24 * hour;
export const schedules = {
  'charity.yml': [37, [1, 7, 13, 19]],
  'electricity-review.yml': [17, [14]],
  'legislature-monitor.yml': [47, [0, 6, 12, 18]],
  'meeting-review.yml': [43, [2, 8, 14, 20]],
  'participation-review.yml': [37, [15], 1],
  'request-inbox.yml': [17, [13]],
  'research.yml': [17, [1, 7, 13, 19]]
};

export function dueSlot(name, now) {
  const [minute, hours, weekday] = schedules[name];
  const cutoff = now - 2 * hour;
  for (let offset = 0; offset < 8; offset++) {
    const date = new Date(cutoff - offset * day);
    if (weekday !== undefined && date.getUTCDay() !== weekday) continue;
    for (let i = hours.length - 1; i >= 0; i--) {
      const slot = date.setUTCHours(hours[i], minute, 0, 0);
      if (slot <= cutoff) return slot;
    }
  }
  throw new Error('Invalid schedule');
}

export function inspect(name, workflow, runs, now) {
  const due = dueSlot(name, now);
  const base = {name, due};
  if (!workflow || !Number.isSafeInteger(workflow.id)) return {...base, status: 'unavailable'};
  if (workflow.state !== 'active') return {...base, status: 'disabled'};
  const run = runs.filter(item => item.event === 'schedule' && !item.display_title?.startsWith('Backup check · ') && item.head_branch === 'main'
    && item.workflow_id === workflow.id && item.repository?.full_name === repo).sort((a,b)=>Date.parse(b.created_at)-Date.parse(a.created_at))[0];
  const enrolled = Date.parse(workflow.created_at);
  if (!Number.isFinite(enrolled) || enrolled > now+60000) return {...base, status:'unavailable'};
  if (!run) {
    const pending = Date.parse(workflow.created_at) > due;
    return {...base, status: pending ? 'pending' : 'overdue'};
  }
  const started = Date.parse(run.created_at);
  if (started < enrolled || !Number.isInteger(run.run_attempt) || run.run_attempt < 1 || !Number.isFinite(started) || !Number.isSafeInteger(run.id) || started > now + 60000) {
    return {...base, status: 'unavailable'};
  }
  const details = {...base, started, run: run.id};
  const completed = run.status === 'completed';
  const failed = completed && run.conclusion !== 'success';
  if (started < due) return {...details, status: failed ? 'failed_and_overdue' : 'overdue'};
  if (run.run_attempt > 1) return {...details, status:"rerun"};
  if (!completed) return {...details, status: now - started > hour ? 'stuck' : 'in_progress'};
  return {...details, status: failed ? 'failed' : 'healthy'};
}

async function read(path, request) {
  const response = await request(api + path, {
    headers: {'User-Agent': 'WatchdogScheduleHealth/1', Accept: 'application/vnd.github+json'},
    redirect: 'error', signal: AbortSignal.timeout(10000)
  });
  if (!response.ok) throw new Error('Public schedule API unavailable');
  return response.json();
}

export async function collect(now, request) {
  let registry;
  try {
    const data = await read('/workflows?per_page=100', request);
    registry = new Map(data.workflows.map(item => [item.path, item]));
  } catch {
    return [{name: 'GitHub schedules', status: 'unavailable'}];
  }

  const checks = [];
  // A single small run record per workflow avoids fetching a large repository history.
  for (const name of Object.keys(schedules)) {
    const workflow = registry.get('.github/workflows/' + name);
    try {
      const data = workflow?.state === 'active'
        ? await read('/workflows/' + name + '/runs?branch=main&event=schedule&per_page=12', request)
        : {workflow_runs: []};
      checks.push(inspect(name, workflow, data.workflow_runs, now));
    } catch {
      checks.push({name, status: 'unavailable'});
    }
  }
  if (checks.every(check => check.status === 'unavailable')) {
    return [{name: 'GitHub schedules', status: 'unavailable'}];
  }
  return [{name: 'GitHub schedules', status: 'healthy'}, ...checks];
}
