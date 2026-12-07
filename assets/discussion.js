'use strict';
for (const panel of document.querySelectorAll('[data-resident-discussion]')) {
  const key = panel.dataset.residentDiscussion;
  const service = 'https://watchdog-resident-desk.cryptolemy.chatgpt.site';
  const make = (tag, text) => { const n = document.createElement(tag); n.textContent = text; return n; };
  async function display(){
    const response = await fetch(service + '/issue/' + encodeURIComponent(key) + '/feed', {credentials:'omit', referrerPolicy:'no-referrer'});
    if (!response.ok) throw Error('Discussion unavailable');
    const {comments} = await response.json();
    if (!comments.length) { panel.append(make('p','No comments yet. Be the first to discuss this issue.')); return; }
    const byParent = new Map();
    const known = new Set(comments.map(r => r.id));
    for (const note of comments) {
      const parent = known.has(note.parent) ? note.parent : null;
      if (!byParent.has(parent)) byParent.set(parent, []);
      byParent.get(parent).push(note);
    }
    function add(parent,root){
      for (const note of byParent.get(parent) || []) {
        const a = make('article',''); a.className = 'discussion-entry';
        a.append(make('strong',note.withdrawn ? 'Comment withdrawn' : note.alias), make('small',' · ' + (note.withdrawn || note.created).slice(0,10)));
        if (!note.withdrawn) a.append(make('p',note.body));
        root.append(a); add(note.id,a);
      }
    }
    add(null,panel);
  }
  display().catch(()=>panel.append(make('p','The discussion could not load here. Use the comment link to open it directly.')));
}
