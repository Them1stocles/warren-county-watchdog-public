(() => {
  for (const due of document.querySelectorAll('[data-due]')) {
    if (Date.parse(due.dataset.due) < Date.now()) {
      due.textContent = due.textContent.replace('Next check due', 'Check was due');
      due.classList.add('late');
    }
  }

  const note = document.querySelector('#visit-note');
  if (note) {
    try {
      const previous = Number(localStorage.getItem('watchdog.lastVisit'));
      const changed = [...document.querySelectorAll('[data-updated]')].filter(
        item => Date.parse(item.dataset.updated) > previous
      );
      if (previous) {
        note.hidden = false;
        note.textContent = changed.length ? 'New since your last visit' : 'You’ve seen these updates.';
        for (const item of changed) item.classList.add('new-record');
      }
      localStorage.setItem('watchdog.lastVisit', String(Date.now()));
    } catch { /* Reading the site works without storage. */ }
  }

  const household = document.querySelector('#household');
  if (household) {
    const output = household.querySelector('output');
    const empty = output.textContent;
    const inputs = [...household.querySelectorAll('input')];
    const dollars = new Intl.NumberFormat('en-US',{style:'currency',currency:'USD'});
    household.addEventListener('submit', event => event.preventDefault());
    household.addEventListener('input', () => {
      if (!household.checkValidity()) {
        output.textContent = 'Check the amounts. Use positive dollars and cents or zero.';
        return;
      }
      const [power,water,tax] = inputs.map(i => Math.round((i.valueAsNumber || 0)*100));
      output.textContent = inputs.some(i => i.value !== '') ?
        dollars.format(((power+water)*12+tax)/100) + ' per year for the items entered' : empty;
    });
  }

  const feeds = document.querySelector('#feeds');
  if (feeds) {
    for (const topic of ['All','City','County','Schools','Budget','Contracts','Property','Grants']) {
      const link = document.createElement('a');
      link.href = topic.toLowerCase()+'.xml';
      link.textContent = topic === 'All' ? 'All topics' : topic;
      const button = document.createElement('button');
      button.type = 'button';
      button.textContent = 'Copy feed';
      button.setAttribute('aria-label','Copy '+topic+' feed');
      button.onclick = async () => {
        const message = document.querySelector('#feed-message');
        try {
          await navigator.clipboard.writeText(link.href);
          message.textContent = topic+' feed address copied.';
        } catch { message.textContent = link.href; }
      };
      const row = document.createElement('div');
      row.append(link,button);
      feeds.append(row);
    }
  }

  const results = document.getElementById('results');
  if (!results) return;
  const input = document.getElementById('desk-query');
  const count = document.getElementById('matches');
  const normalize = value => value.toLowerCase().normalize('NFKD')
    .replace(/[,.$’']/g,'').replace(/[^a-z0-9]+/g,' ').trim();
  input.value = (new URLSearchParams(location.search).get('q') || '').slice(0,120);
  const show = async () => {
    try {
      const response = await fetch('../research/search.json',{credentials:'omit'});
      if (!response.ok) throw Error();
      const index = (await response.json()).map(([url,title,body]) =>
        ({url,title,body,headline:normalize(title),text:normalize(title+' '+body)}));
      function render() {
        const query = normalize(input.value);
        const terms = query.split(' ');
        results.replaceChildren();
        if (!query) {
          count.textContent = 'Try “Food Bank”, “school insurance” or “914370”.';
          return;
        }
        const matches = index.filter(row => terms.every(word => row.text.includes(word)));
        const score = row => terms.filter(word=>row.headline.includes(word)).length + (row.headline.includes(query)?5:0);
        matches.sort((a,b)=>score(b)-score(a));
        count.textContent = matches.length ? matches.length+' matching records' : 'No results. Try fewer words or a spelling variation.';
        for (const {url,title,body} of matches) {
          const li = document.createElement('li'), a = document.createElement('a');
          a.textContent = title;
          a.href = '../'+url;
          const start = Math.max(0,body.toLowerCase().indexOf(terms[0])-45);
          li.append(a,document.createTextNode((start ? '…' : '')+body.slice(start,start+165)+'…'));
          results.append(li);
        }
      }
      input.addEventListener('input',render);
      render();
    } catch {
      count.textContent = 'Search could not load. Use All pages or try again.';
    }
  };
  show();
})();

(() => {
  const form = document.getElementById('options-model');
  if (!form) return;
  const results = form.querySelector('output');
  const money = new Intl.NumberFormat('en-US',{style:'currency', currency:'USD'});
  const outcome = cents => (cents < 0 ? 'additional cost of ' : 'saving of ') + money.format(Math.abs(cents)/100);
  function update(){
    if(!form.checkValidity()){
      results.textContent='Check the figures. Each field needs a number within the limits shown by your browser.';
      return;
    }
    const read = key => form.elements.namedItem(key).valueAsNumber;
    const insurance = Math.round(93395300*Math.round(read('discount')*100)/10000)-100*read('transition');
    const seats = read('removed')*260*12*100-100*read('staff');
    const register = read('hours')*Math.round(read('rate')*100)*12;
    results.textContent='Insurance · first-year '+outcome(insurance)+'. Commission · annual '+outcome(seats)+
      '. Register · annual staff time worth '+money.format(register/100)+'.';
  }
  form.addEventListener('input',update);
  form.addEventListener('reset',()=>requestAnimationFrame(update));
  form.addEventListener('submit',event=>event.preventDefault());
  update();
})();
