(() => {
  const input = document.querySelector('#usage');
  const form = input.form;
  const result = document.querySelector('#bill-result');
  const money = cents => (cents / 100).toLocaleString('en-US', {style:'currency', currency:'USD'});
  function calculate() {
    const usage = input.valueAsNumber;
    if (!input.validity.valid || !Number.isInteger(usage)) {
      result.textContent = 'Enter a whole number from 0 to 20,000 kWh.';
      return;
    }
    const option = form.elements.utility.selectedOptions[0];
    const fixed = Number(option.dataset.accessCents);
    const variable = Math.round(usage * Number(option.dataset.unitPrice) / 1000);
    result.textContent = money(fixed + variable) + ' total · ' + money(fixed) + ' fixed + ' + money(variable) + ' for electricity used';
  }
  form.addEventListener('submit', event => {event.preventDefault(); calculate();});
  input.addEventListener('input', calculate);
  form.elements.utility.addEventListener('change', calculate);
  calculate();
  form.hidden = false;
})();

(async () => {
  const status = document.querySelector('#energy-status');
  const base = 'https://api.github.com/repos/Them1stocles/warren-county-watchdog-public/actions/';
  const listURL = base + 'workflows/electricity-review.yml/runs?branch=main&per_page=1';
  try {
    const response = await fetch(listURL, {credentials:'omit', referrerPolicy:'no-referrer', signal:AbortSignal.timeout(6500)});
    if (!response.ok) throw Error('Run history unavailable');
    const data = await response.json();
    const run = data.workflow_runs[0];
    if (!run) {status.textContent = 'No electricity run is listed yet.'; return;}
    if (!Number.isSafeInteger(run.id) || !Number.isSafeInteger(run.run_attempt)) return;
    const link = document.createElement('a');
    link.href = 'https://github.com/Them1stocles/warren-county-watchdog-public/actions/runs/' + run.id + '/attempts/' + run.run_attempt;
    link.textContent = 'Open the check and its source notes';
    const triggers = {schedule:'Scheduled run', workflow_dispatch:'Manually started run'};
    const date = new Intl.DateTimeFormat('en-US', {dateStyle:'medium', timeStyle:'short',timeZone:'America/Chicago'}).format(new Date(run.created_at));
    const state = run.conclusion || run.status;
    status.replaceChildren(document.createTextNode((triggers[run.event] || 'Workflow run') + ' · ' + date + ' Central · ' + state + ' · attempt ' + run.run_attempt + '. '), link);
    const jobs = await fetch(base + 'runs/' + run.id + '/attempts/' + run.run_attempt + '/jobs', {credentials:'omit', referrerPolicy:'no-referrer',signal:AbortSignal.timeout(6500)});
    if (!jobs.ok) return;
    const names = {
      'annual-sales':'Annual residential prices',
      'audit-costs':'Utility costs and transfers',
      'regional-generation':'Regional nuclear generation',
      'collect-tariff':'Published tariff listing',
      'verify-tariff':'Independent tariff check and access limits',
      'board-records':'Board decisions and supply records'
    };
    const list = document.querySelector('#energy-jobs');
    for (const job of (await jobs.json()).jobs) {
      if (!Object.hasOwn(names,job.name) || !Number.isSafeInteger(job.id)) continue;
      const row = document.createElement('li'), a = document.createElement('a');
      a.href = 'https://github.com/Them1stocles/warren-county-watchdog-public/actions/runs/' + run.id + '/job/' + job.id;
      a.textContent = names[job.name];
      row.append(a, document.createTextNode(' · ' + (job.conclusion || job.status)));
      list.append(row);
    }
    list.hidden = !list.children.length;
  } catch {
    status.textContent = 'Live status could not be loaded. Use the run history below to check the latest receipt.';
  }
})();

const printPlan = document.querySelector('#print-bill-plan');
if (printPlan) {
  printPlan.hidden = false;
  printPlan.addEventListener('click', () => {
    const costDetails = document.querySelector('#savings details');
    const wasOpen = costDetails.open;
    costDetails.open = true;
    document.body.classList.add('print-bill-plan');
    window.addEventListener('afterprint', () => {
      document.body.classList.remove('print-bill-plan');
      costDetails.open = wasOpen;
    }, {once:true});
    window.print();
  });
}
