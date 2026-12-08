(() => {
  const form = document.querySelector('.grant-filter');
  if (!form) return;
  form.hidden = false;
  const rows = [...document.querySelectorAll('.grant-row')];
  const index = rows.map(row => row.textContent.toLocaleLowerCase());
  function filter() {
    const query = form.querySelector('input').value.trim().toLocaleLowerCase();
    const group = document.getElementById('grant-group').value;
    const stage = document.getElementById('grant-stage').value;
    let shown = 0;
    rows.forEach((row, i) => {
      row.hidden = !(index[i].includes(query) && (!group || row.dataset.group === group) &&
        (!stage || row.dataset.stage.split(' ').includes(stage)));
      if (!row.hidden) shown++;
    });
    document.getElementById('grant-count').textContent = shown ? shown + ' of ' + rows.length + ' entries shown.' : 'No entries match these filters.';
  }
  function reveal() {
    const target = document.getElementById(location.hash.slice(1));
    if (target?.classList.contains('grant-row')) {
      if (target.hidden) { form.reset(); filter(); }
      target.open = true;
      target.scrollIntoView({block:'start'});
    }
  }
  form.addEventListener('input', filter);
  form.addEventListener('submit', event => event.preventDefault());
  form.addEventListener('reset', () => setTimeout(filter, 0));
  window.addEventListener('hashchange', reveal);
  document.querySelector('.grant-featured').addEventListener('click', event => {
    if (event.target.closest('a')?.hash === location.hash) reveal();
  });
  filter();
  reveal();
})();
