function showRecord() {
  const record = document.getElementById(location.hash.slice(1));
  const container = record?.closest('details');
  if (container && !container.open) {
    container.open = true;
    record.scrollIntoView();
  }
}
window.addEventListener('hashchange',showRecord);
showRecord();
for(const button of document.querySelectorAll('[data-copy]')){
  button.hidden = false;
  button.addEventListener('click',async()=>{
    const status = button.closest('.share-area').querySelector('[role="status"]');
    try {
      await navigator.clipboard.writeText(document.querySelector('link[rel="canonical"]').href);
      status.textContent='Link copied.';
    } catch { status.textContent='Copy the page address from your browser.'; }
  });
}

const filters = document.getElementById('topics');
if (filters) {
  const budgetAnchors = new Set(['tasks','next','request','fy26-final','fy27-ytd','budget-amendments','purchase-to-delivery','fy25-reconciliation','opening-title']);
  if (budgetAnchors.has(location.hash.slice(1))) {
    const anchor = location.hash === '#next' ? '#roadmap' : location.hash === '#opening-title' ? '#balances-heading' : location.hash;
    location.replace('../issues/city-general-fund/' + anchor);
  }
  filters.hidden = false;
  const buttons = [...filters.querySelectorAll('button[data-filter]')];
  const items = [...document.querySelectorAll('#issues [data-subjects]')];
  function selectTopic(topic) {
    const selection = buttons.some(button => button.dataset.filter === topic) ? topic : 'all topics';
    for (const button of buttons) button.setAttribute('aria-pressed', String(button.dataset.filter === selection));
    let count = 0;
    for (const item of items) {
      item.hidden = selection !== 'all topics' && !item.dataset.subjects.split(' ').includes(selection);
      if (!item.hidden) count++;
    }
    document.getElementById('filter-status').textContent = count + (count === 1 ? ' issue' : ' issues') + ' in priority order';
  }
  const fromUrl = () => selectTopic(new URL(location.href).searchParams.get('subject'));
  fromUrl();
  window.addEventListener('popstate',fromUrl);
  for (const button of buttons) button.addEventListener('click', () => {
    const url = new URL(location.href);
    if (button.dataset.filter === 'all topics') url.searchParams.delete('subject');
    else url.searchParams.set('subject',button.dataset.filter);
    history.pushState(null, '', url);
    fromUrl();
  });
}

const meetings = document.querySelector('.meetings');
if (meetings) {
  const dateParts = new Intl.DateTimeFormat('en-US',{timeZone:'America/Chicago',year:'numeric',month:'2-digit',day:'2-digit'}).formatToParts(new Date());
  const dateValue = type => dateParts.find(part => part.type === type).value;
  const today = [dateValue('year'),dateValue('month'),dateValue('day')].join('-');
  const past = [...meetings.children].filter(row=>row.dataset.eventDate < today);
  if (past.length) {
    const details = document.createElement('details'), summary = document.createElement('summary'), list = document.createElement('ul');
    list.className='meetings'; summary.textContent='Earlier meetings';
    list.append(...past); details.append(summary,list); meetings.parentElement.append(details);
  }
  const empty = document.querySelector('[data-no-meeting]');
  if (empty) empty.hidden = meetings.children.length > 0;
}

const firmSearch = document.getElementById('contractor-search');
if (firmSearch) {
  const input = document.getElementById('firm-name');
  const count = document.getElementById('firm-count');
  const groups = [...document.querySelectorAll('.firm-group')];
  function showMatches() {
    const words = input.value.toLocaleLowerCase().trim().split(/\s+/).filter(Boolean);
    let found = 0;
    for (const group of groups) {
      let inGroup = 0;
      for (const card of group.querySelectorAll('.firm-card')) {
        const terms = card.textContent.toLocaleLowerCase();
        card.hidden = !words.every(word => terms.includes(word));
        if (!card.hidden) inGroup++;
      }
      group.hidden = inGroup === 0;
      found += inGroup;
    }
    count.textContent = found ? found + (found === 1 ? ' record' : ' records') : 'No matching records. Try a shorter name or clear the search.';
  }
  firmSearch.hidden = false;
  input.addEventListener('input', showMatches);
  // A jurisdiction jump should open its full list, even after a name search.
  for (const link of document.querySelectorAll('[aria-label="Browse contractor records"] a')) {
    link.addEventListener('click', () => { input.value = ''; showMatches(); });
  }
  showMatches();
}

const siteMenu = document.querySelector('.site-menu');
if (siteMenu) {
  siteMenu.addEventListener('keydown', event => {
    if (event.key === 'Escape' && siteMenu.open) {
      siteMenu.open = false;
      siteMenu.querySelector('summary').focus();
      event.preventDefault();
    }
  });
  document.addEventListener('click', event => {
    if (siteMenu.open && !siteMenu.contains(event.target)) siteMenu.open = false;
  });
  siteMenu.addEventListener('focusout', event => {
    if (event.relatedTarget && !siteMenu.contains(event.relatedTarget)) siteMenu.open = false;
  });
}

for (const button of document.querySelectorAll('.help-copy')) {
  button.hidden = false;
  button.addEventListener('click', async () => {
    const card = button.closest('[data-help-key]');
    const message = card.querySelector('[data-help-message]');
    const status = card.querySelector('.help-status');
    try {
      await navigator.clipboard.writeText(card.querySelector('.help-subject').textContent + '\n\n' + message.textContent);
      status.textContent = 'Message copied.';
    } catch {
      const selection = window.getSelection();
      const range = document.createRange();
      range.selectNodeContents(message);
      selection.removeAllRanges();
      selection.addRange(range);
      status.textContent = 'Message selected. Use your device’s Copy command.';
    }
  });
}
