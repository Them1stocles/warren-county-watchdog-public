(() => {
  const panel = document.getElementById('help-reference');
  if (!panel) return;
  const publicRoot = new URL('../', document.baseURI);
  const handoff = new URL(location.href).searchParams.get('from') || '';
  const route = /^((?:\/[a-z0-9-]+)*\/)(?:#([a-z0-9-]+))?$/.exec(handoff);
  if (!route || handoff.length > 240) return;

  // The shared menu contains exactly the public page allowlist, including subpath-hosted previews.
  const [ , path, fragment ] = route;
  const publicURL = new URL(path.slice(1), publicRoot);
  const entry = [...document.querySelectorAll('.menu-panel a')].find(a => a.href === publicURL.href);
  if (!entry) return;

  async function topicTitle() {
    if (!fragment) return entry.textContent.trim();
    let file, find;
    if (path === '/grants/') {
      file = 'research/grants.json';
      find = data => data.records.find(row => row.id === fragment)?.title;
    } else if (path === '/issues/county-community-funding/') {
      file = 'research/cases.json';
      find = data => {
        const funding = data.cases.find(c => c.id === 'county-community-funding');
        if (fragment === 'city-funding') return 'McMinnville community funding';
        const match = /^(city-)?funding-line-([1-9][0-9]?)$/.exec(fragment);
        if (!match || !funding) return;
        const group = match[1] ? funding.city_funding : funding;
        const line = group.appropriation_lines.find(row => row.section === Number(match[2]));
        if (line) return (match[1] ? 'McMinnville' : 'Warren County') + ' · Line ' + line.section + ' · ' + (line.amended_recipient?.name || line.recipient);
      };
    } else if (path === '/research/assignments/' && fragment.startsWith('lead-')) {
      file = 'research/lead-assignments.json';
      find = data => [...data.assignments, ...data.independent_assignments]
        .find(row => 'lead-' + row.lead_id === fragment)?.title;
    } else {
      return;
    }
    const response = await fetch(new URL(file, publicRoot), {credentials: 'omit'});
    if (response.ok) return find(await response.json());
  }

  // Scoped form keys are provisioned separately in the private resident service.
  // All other topics use that service's general form and a copyable public reference.
  const scoped = new Set([
  "business-applied-industrial",
  "business-axon-cameras",
  "business-baker-realty",
  "business-boyce-ballard",
  "business-ecco-ride",
  "business-edupoint",
  "business-ford-of-murfreesboro",
  "business-foster-and-foster",
  "business-independent-southern-gate",
  "business-instructure",
  "business-last-outlaws",
  "business-my-benefits-channel",
  "business-napa-engine",
  "business-navigate360",
  "business-right-on-cue",
  "business-school-roof",
  "business-swope-consulting",
  "business-volunteer-behavioral-health",
  "business-wascon-pump",
  "business-wholesalers-property",
  "camera-procurement",
  "city-general-fund",
  "city-purchasing-controls",
  "county-bid-audit",
  "county-community-funding",
  "county-general-fund",
  "county-insurance-bids",
  "county-meeting-packets",
  "engine-procurement",
  "magness-drive",
  "purchasing-threshold",
  "school-amendment",
  "school-contract-approvals",
  "school-time-records"
]);
  function privateCase() {
    const parts = path.split('/');
    if (path === '/purchasing/') return 'purchasing-threshold';
    if (parts.length !== 4) return;
    if (parts[1] === 'issues') return parts[2];
    if (parts[1] === 'contractors') return 'business-' + parts[2];
  }

  async function ready() {
    const title = await topicTitle();
    if (typeof title !== 'string' || !title.trim()) return;
    publicURL.hash = fragment || '';
    const reference = document.getElementById('help-reference-text');
    reference.value = title + '\nhttps://wcwatchdog.com' + path + publicURL.hash;
    const back = document.getElementById('help-return');
    back.href = publicURL.href;
    back.textContent = 'Return to ' + title;
    const key = privateCase();
    if (scoped.has(key)) {
      document.getElementById('help-private-form').href = 'https://watchdog-resident-desk.cryptolemy.chatgpt.site/issue/' + key + '/tip';
      document.getElementById('help-form-instruction').textContent = 'The private form opens with this issue selected. No account is required. A file’s contents or metadata can identify its sender.';
    }
    panel.hidden = false;
    document.getElementById('copy-help-reference').addEventListener('click', async () => {
      const status = document.getElementById('copy-help-status');
      try {
        await navigator.clipboard.writeText(reference.value);
        status.textContent = 'Issue reference copied. Paste it into the private form.';
      } catch {
        reference.focus();
        reference.select();
        status.textContent = 'The issue reference is selected. Use your device’s Copy command.';
      }
    });
  }
  ready().catch(() => { /* The general private form and manual reference instructions remain usable. */ });
})();
