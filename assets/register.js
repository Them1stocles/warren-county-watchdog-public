(() => {
  const desk = document.querySelector('[data-register]');
  if (!desk) return;
  const search = desk.querySelector('input[name=q]');
  const scope = desk.querySelector('select[name=group]');
  const counter = desk.querySelector('[data-reg-count]');
  const clear = desk.querySelector('[data-reg-clear]');
  const rows = [...desk.querySelectorAll('[data-reg-group]')];

  const normalize = value => value.toLowerCase().normalize('NFKD')
    .replace(/[,$]/g, '').replace(/[^a-z0-9]+/g, ' ').trim();
  const terms = rows.map(row => normalize(
    [...row.querySelectorAll('summary span,summary small,summary strong')]
      .map(node => node.textContent).join(' ') + ' ' + row.dataset.regTerms
  ));

  function filter(updateURL) {
    const words = normalize(search.value).split(' ').filter(Boolean);
    let matches = 0;
    rows.forEach((row, index) => {
      const inScope = !scope.value || row.dataset.regGroup === scope.value;
      row.hidden = !inScope || !words.every(word => terms[index].includes(word));
      if (!row.hidden) matches++;
    });
    if (map) {
      desk.querySelector('.reg-votes').hidden = !rows.some(r => !r.hidden && r.dataset.regGroup === 'votes');
      desk.querySelector('.reg-people-heading').hidden = !rows.some(r => !r.hidden && r.dataset.regGroup !== 'votes');
      const linked = seats.find(r => !r.hidden && r.id === person.value) || seats.find(r => !r.hidden);
      map.hidden = !linked;
      if (linked && person.value !== linked.id) {
        board.value = linked.dataset.regGroup;
        selectBoard(linked.id, false);
      }
    }
    counter.textContent = matches ? matches + (matches === 1 ? ' record' : ' records') + ' shown'
      : 'No match here. Try a shorter name or clear the filters.';
    if (updateURL) {
      const url = new URL(location.href);
      url.hash = '';
      for (const input of [search, scope]) {
        if (input.value) url.searchParams.set(input.name, input.value);
        else url.searchParams.delete(input.name);
      }
      history.replaceState(null, '', url);
    }
  }

  const map = desk.querySelector('.reg-map');
  const board = map?.querySelector('[data-reg-board]');
  const person = map?.querySelector('[data-reg-person]');
  const graph = map?.querySelector('[data-reg-network]');
  const seats = rows.filter(row => map && row.dataset.regGroup !== 'votes' && row.querySelector('.reg-path'));

  function drawSeat(changeURL) {
    const row = seats.find(item => item.id === person.value);
    if (!row) return;
    const seat = document.createElement('a');
    seat.href = '#' + row.id;
    seat.className = 'reg-seat';
    const name = document.createElement('strong');
    name.textContent = row.querySelector('summary strong').textContent;
    const role = document.createElement('span');
    role.textContent = row.querySelector('.reg-summary').textContent;
    const when = document.createElement('small');
    when.textContent = row.querySelector('.reg-path dd').firstChild.textContent;
    seat.append(name, role, when);
    const office = document.createElement('div');
    office.className = 'reg-board';
    office.textContent = row.querySelector('summary small').textContent;
    const source = row.querySelector('.reg-path dd a').cloneNode(true);
    source.textContent = 'Open seat record';
    office.append(source);
    const actions = document.createElement('ol');
    for (const link of row.querySelectorAll('[data-reg-event]')) {
      const item = document.createElement('li');
      item.append(link.cloneNode(true));
      actions.append(item);
    }
    if (!actions.children.length) {
      const empty = document.createElement('li');
      empty.textContent = 'No dated action linked here. Open the seat for records to request.';
      actions.append(empty);
    }
    graph.replaceChildren(seat, office, actions);
    if (changeURL) {
      const url = new URL(location.href);
      url.searchParams.set('seat', row.id);
      url.hash = '';
      history.replaceState(null, '', url);
    }
  }

  function selectBoard(seatId, changeURL) {
    const options = seats.filter(row => row.dataset.regGroup === board.value);
    person.replaceChildren(...options.map(row => new Option(
      row.querySelector('summary strong').textContent + ' · ' + row.querySelector('.reg-summary').textContent,
      row.id
    )));
    if (options.some(row => row.id === seatId)) person.value = seatId;
    drawSeat(changeURL);
  }

  if (map) {
    const offices = new Map(seats.map(row => [row.dataset.regGroup, row.querySelector('summary small').textContent]));
    for (const [key, label] of offices) board.add(new Option(label, key));
    board.addEventListener('change', () => selectBoard('', true));
    person.addEventListener('change', () => drawSeat(true));
    map.hidden = false;
  }

  function restore() {
    const params = new URLSearchParams(location.search);
    search.value = (params.get('q') || '').slice(0, 140);
    scope.value = params.get('group') || '';
    if (!scope.value) scope.selectedIndex = 0;
    filter(false);
    const selected = rows.find(row => row.id === location.hash.slice(1));
    if (selected?.hidden) {
      search.value = scope.value = '';
      filter(false);
    }
    if (map && !map.hidden) {
      const target = seats.find(row => row === selected)
        || seats.find(row => !row.hidden && row.id === params.get('seat'))
        || seats.find(row => (search.value || scope.value) && !row.hidden)
        || seats.find(row => row.id === 'idb-terry-hines') || seats[0];
      board.value = target.dataset.regGroup;
      selectBoard(target.id, false);
    }
    if (selected) {
      selected.open = true;
      selected.scrollIntoView({block: 'start'});
    }
  }

  clear.addEventListener('click', () => {
    search.value = scope.value = '';
    filter(true);
    search.focus();
  });
  search.addEventListener('input', () => filter(true));
  scope.addEventListener('change', () => filter(true));
  window.addEventListener('popstate', restore);
  window.addEventListener('hashchange', restore);
  desk.querySelector('.reg-controls').hidden = false;
  restore();
})();
