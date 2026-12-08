const form = document.getElementById('seat-filter');
const search = document.getElementById('seat-search');
function filterSeats() {
  const words = search.value.toLowerCase().trim().split(/\s+/).filter(Boolean);
  let count = 0;
  for (const group of document.querySelectorAll('.relation-group')) {
    let matches = 0;
    for (const row of group.querySelectorAll('.relation-row')) {
      const terms = (group.querySelector('h3').textContent + ' ' + row.textContent + ' ' + row.querySelector('time').dateTime).toLowerCase();
      row.hidden = !words.every(word => terms.includes(word));
      if (!row.hidden) matches++;
    }
    group.hidden = !matches;
    count += matches;
  }
  document.getElementById('seat-count').textContent = count + (count === 1 ? ' dated record entry' : ' dated record entries');
}
form.hidden = false;
search.addEventListener('input', filterSeats);
filterSeats();
