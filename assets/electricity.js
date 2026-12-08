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
  } catch {
    status.textContent = 'Live status could not be loaded. Use the run history below to check the latest receipt.';
  }
})();
