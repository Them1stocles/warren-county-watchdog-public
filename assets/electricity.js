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
  const coverage = document.createElement('p');
  coverage.setAttribute('role', 'status');
  const bill = document.querySelector('#bill');
  const message = document.createElement('span');
  message.textContent = 'The calculator uses the dated rates shown here. Current automated coverage is being checked.';
  const source = document.createElement('a');
  source.href = 'https://www.mesystem.net/customer-service/rates/';
  source.textContent = 'Check the MES rate sheet';
  coverage.append(message, ' ', source);
  bill.querySelector('h2').after(coverage);
  const coverageText = {
    verified: 'Both automatic readings agreed on the printed rate. The calculator uses the dated edition shown below.',
    listing_only: 'The utility lists a rate sheet. Its access rules require a person to check the PDF. The calculator uses the dated edition below.',
    missing_listing: 'The two readers could not find a dated rate link. Today’s price remains unconfirmed.',
    stale: 'The listed sheet covers another month. Today’s price remains unconfirmed.',
    disagreement: 'The two readings disagree. An editor needs to compare the originals.',
    unavailable: 'The last check could not verify a current rate. The dated example remains available.'
  };
  const base = 'https://api.github.com/repos/Them1stocles/warren-county-watchdog-public/actions/';
  const listURL = base + 'workflows/electricity-review.yml/runs?branch=main&event=schedule&per_page=12';
  try {
    const response = await fetch(listURL, {credentials:'omit', referrerPolicy:'no-referrer', signal:AbortSignal.timeout(6500)});
    if (!response.ok) throw Error('Run history unavailable');
    const data = await response.json();
    const run = data.workflow_runs.find(r => !r.display_title?.startsWith('Backup check · '));
    message.textContent = coverageText.unavailable;
    if (!run) {status.textContent = 'No electricity run is listed yet.'; return;}
    if (!Number.isSafeInteger(run.id) || !Number.isSafeInteger(run.run_attempt)) return;
    const link = document.createElement('a');
    link.href = 'https://github.com/Them1stocles/warren-county-watchdog-public/actions/runs/' + run.id + '/attempts/' + run.run_attempt;
    link.textContent = 'Open the check and its source notes';
    const triggers = {schedule:'Scheduled run', workflow_dispatch:'Manually started run'};
    const date = new Intl.DateTimeFormat('en-US', {dateStyle:'medium', timeStyle:'short',timeZone:'America/Chicago'}).format(new Date(run.created_at));
    const state = run.conclusion || run.status;
    const late = Date.now() - Date.parse(run.created_at) > 27 * 3600000;
    const next = new Date(run.created_at);
    next.setUTCHours(14, 17, 0, 0);
    if (next.getTime() <= Date.parse(run.created_at)) next.setUTCDate(next.getUTCDate() + 1);
    const nextLabel = new Intl.DateTimeFormat('en-US', {dateStyle:'medium', timeStyle:'short', timeZone:'America/Chicago'}).format(next);
    const planned = next.getTime() < Date.now() ? 'Last scheduled slot after this check' : 'Next scheduled check';
    status.replaceChildren(document.createTextNode((triggers[run.event] || 'Workflow run') + ' · ' + date + ' Central · ' + state + ' · attempt ' + run.run_attempt + '. '), link, '. ' + planned + ' · ' + nextLabel + ' Central.');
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
      if (job.name === 'verify-tariff') {
        const prefix = 'Tariff coverage · ';
        const markers = (job.steps || []).filter(step =>
          step.conclusion === 'success' && step.name.startsWith(prefix));
        const label = markers.length === 1 ? markers[0].name.slice(prefix.length) : '';
        if (late) {
          message.textContent = 'The most recent automatic check is overdue. Confirm current rates with the utility.';
        } else if (Object.hasOwn(coverageText, label)) {
          message.textContent = coverageText[label];
        }
        row.append(' · ' + message.textContent);
      }
      list.append(row);
    }
    list.hidden = !list.children.length;
  } catch {
    message.textContent = 'Live coverage is unavailable. Confirm current rates with the utility.';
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
