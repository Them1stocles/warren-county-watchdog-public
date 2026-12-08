const memberInput = document.getElementById('member-search');
const memberStatus = document.getElementById('member-matches');
const rosters = [...document.querySelectorAll('.pay-board')];

function filterMembers() {
  const words = memberInput.value.trim().toLocaleLowerCase().split(/\s+/).filter(Boolean);
  let entries = 0;
  for (const roster of rosters) {
    let visible = 0;
    const board = roster.querySelector('h2').textContent.toLocaleLowerCase();
    for (const row of roster.querySelectorAll('tbody tr')) {
      const terms = (row.querySelector('th').textContent + ' ' + board).toLocaleLowerCase();
      row.hidden = !words.every(word => terms.includes(word));
      if (!row.hidden) visible++;
    }
    roster.hidden = visible === 0;
    entries += visible;
  }
  memberStatus.textContent = entries + (entries === 1 ? ' membership entry shown' : ' membership entries shown');
}
document.getElementById('member-filter').hidden = false;
memberInput.addEventListener('input', filterMembers);
filterMembers();
