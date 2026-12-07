'use strict';
const filter = document.getElementById('activity-filter');
const search = document.getElementById('activity-search');
const count = document.getElementById('activity-count');
const rows = [...document.querySelectorAll('.work-row')];
function filterTasks() {
  const words = search.value.toLowerCase().trim().split(/\s+/).filter(Boolean);
  let found = 0;
  for (const row of rows) {
    row.hidden = !words.every(word => row.textContent.toLowerCase().includes(word));
    if (!row.hidden) found++;
  }
  count.textContent = found ? found + (found === 1 ? ' assignment' : ' assignments') : 'No matches. Try a shorter word.';
}
filter.hidden = false;
search.addEventListener('input', filterTasks);
filterTasks();
const edition = document.getElementById('research-activity').dataset.edition;
async function checkEdition() {
  if (document.hidden || !document.getElementById('fresh-edition').hidden) return;
  try {
    const response = await fetch(location.pathname, {cache: 'no-cache'});
    if (!response.ok) return;
    const incoming = new DOMParser().parseFromString(await response.text(), 'text/html');
    const value = incoming.getElementById('research-activity')?.dataset.edition;
    if (value && value > edition) document.getElementById('fresh-edition').hidden = false;
  } catch { /* The last published edition stays readable while offline. */ }
}
setInterval(checkEdition, 120000);
document.addEventListener('visibilitychange', checkEdition);
