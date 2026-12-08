(async () => {
  const root = document.getElementById('power-replay');
  if (!root) return;
  const select = selector => root.querySelector(selector);
  const status = select('#replay-status');
  const pane = select('#replay-pane');
  const slider = select('#replay-hour');
  const play = select('#replay-play');
  const palette = {nuclear:'#7753a1',gas:'#b46b29',coal:'#50575f',hydro:'#27749b',solar:'#c59d18',wind:'#258067',oil:'#925d52',pumped_storage:'#437878',other:'#788d9b'};
  const shortNames = {nuclear:'Nuclear',gas:'Natural gas',coal:'Coal',hydro:'Hydro',solar:'Solar',wind:'Wind',oil:'Oil',pumped_storage:'Pumped storage',other:'Other'};
  const fmt = new Intl.NumberFormat('en-US',{maximumFractionDigits:0});
  const NS = 'http://www.w3.org/2000/svg';
  const hourText = h => ((h % 12) || 12) + (h < 12 ? ' a.m.' : ' p.m.');
  const interval = h => hourText(h) + ' – ' + hourText((h+1)%24);
  function element(tag, text, className) {
    const el = document.createElement(tag);
    if (text !== undefined) el.textContent = text;
    if (className) el.className = className;
    return el;
  }
  function svgNode(tag, attrs) {
    const el = document.createElementNS(NS,tag);
    for (const [key,value] of Object.entries(attrs)) el.setAttribute(key,value);
    return el;
  }
  function fact(label,value,color) {
    const row = element('div',undefined,'replay-fact');
    const name = element('span',label);
    if (color) { const dot=element('i',undefined,'fuel-dot');dot.style.backgroundColor=color;name.prepend(dot); }
    row.append(name,element('b',value));return row;
  }
  try {
    const evidence = JSON.parse(select('#replay-evidence').textContent);
    const response = await fetch(new URL('day.json', document.baseURI),{credentials:'omit'});
    if (!response.ok) throw Error('Hourly series unavailable');
    const day = await response.json();
    const {hours,fuels}=day;
    if (day.date!==evidence.price.date || hours.length!==24 || !hours.every((h,i)=>h.hour===i && h.total_mw>0)) throw Error('Hourly series incomplete');
    const price=evidence.price, plants=evidence.plants.plants;
    let hour=2, view='mix', chosen=plants[0], timer=null;
    const reduce=matchMedia('(prefers-reduced-motion: reduce)');
    const width=480, height=102, step=width/24;
    function chart(mode) {
      const svg=svgNode('svg',{viewBox:'0 0 '+width+' '+height,'class':'replay-chart',role:'img','aria-label':mode==='mix'?'Regional generation through the day, by fuel. Negative net generation appears below the baseline.':'Florence wholesale energy charge steps up in the morning. The McMinnville residential usage charge stays level.'});
      if (mode==='mix') {
        const positive=h=>Object.values(h.mix_mw).reduce((s,v)=>s+Math.max(v||0,0),0);
        const negative=h=>Object.values(h.mix_mw).reduce((s,v)=>s+Math.min(v||0,0),0);
        const top=Math.max(...hours.map(positive)), bottom=Math.min(...hours.map(negative));
        const scale=92/(top-bottom), baseline=5+top*scale;
        for(const h of hours) {
          let up=baseline, down=baseline;
          for(const fuel of fuels) {
            const v=h.mix_mw[fuel.id];
            if(!v)continue;
            const size=Math.abs(v)*scale;
            if(v>0)up-=size;
            svg.append(svgNode('rect',{x:h.hour*step,y:v>0?up:down,width:step+.15,height:size,fill:palette[fuel.id]||'#879497'}));
            if(v<0)down+=size;
          }
        }
        svg.append(svgNode('path',{d:'M0 '+baseline+'h'+width,stroke:'#52666c','stroke-width':.7}));
      } else {
        const center=v=>height-10-v*.7;
        for (const [values,color] of [[price.wholesale_hourly_usd_mwh,'#aa6226'],[Array(24).fill(price.retail_usd_mwh),'#176858']]) {
          let line='M0 '+center(values[0]);
          values.forEach((v,i)=>{line+=' V'+center(v)+' H'+((i+1)*step);});
          svg.append(svgNode('path',{d:line,stroke:color,'stroke-width':4,fill:'none'}));
        }
      }
      const x=(hour+.5)*step;
      svg.append(svgNode('line',{x1:x,x2:x,y1:0,y2:height,stroke:'white','stroke-width':5}),svgNode('line',{x1:x,x2:x,y1:0,y2:height,stroke:'#142d3a','stroke-width':2}));
      const axes=element('div',undefined,'axis-labels');
      for(const l of ['Midnight','6 a.m.','Noon','6 p.m.','Midnight']) axes.append(element('span',l));
      svg.addEventListener('click',event=>{
        const bounds=svg.getBoundingClientRect();
        stop();hour=Math.min(23,Math.max(0,Math.floor(24*(event.clientX-bounds.left)/bounds.width)));update();
      });
      const container=element('div',undefined,'chart-wrap');container.append(svg,axes);
      return container;
    }
    function share(value,total) {
      if (value===null) return 'Unreported';
      const fraction=100*value/total;
      if (Math.abs(fraction)<0.05 && value!==0) return fraction.toFixed(3)+'%';
      return fraction.toFixed(1)+'%';
    }
    function mix(h) {
      const summary=element('div');
      summary.append(element('p','Regional net generation','readout-kicker'),element('h3',fmt.format(h.total_mw)+' MW'),chart('mix'));
      const items=element('div',undefined,'fuel-list');
      for(const id of ['nuclear','gas','coal','hydro','solar','oil','wind','pumped_storage']) {
        const val=h.mix_mw[id];
        items.append(fact(shortNames[id], share(val,h.total_mw),palette[id]));
      }
      const interchange=h.net_interchange_mw;
      const exchange=element('p',interchange==null?'Interchange unreported.':fmt.format(Math.abs(interchange))+' MW of net '+(interchange<0?'imports':'exports')+' for the TVA area.','exchange');
      const details=element('details');
      details.append(element('summary','All fuel readings in MW'));
      for(const f of fuels)details.append(fact(f.label,h.mix_mw[f.id]==null?'Unreported':fmt.format(h.mix_mw[f.id])+' MW'));
      const wasOpen=!!pane.querySelector('details[open]');details.open=wasOpen;
      details.addEventListener('toggle',()=>{if(details.open && !wasOpen)stop();});
      pane.replaceChildren(summary,items,exchange,details);
    }
    function prices() {
      const wholesale=price.wholesale_hourly_usd_mwh[hour];
      pane.replaceChildren(element('p','Energy charges · dollars per MWh','readout-kicker'),element('h3','Wholesale and residential'),chart('prices'),
        fact('Florence, AL · wholesale energy','$'+wholesale.toFixed(2),'#aa6226'),fact('McMinnville · residential usage','$'+price.retail_usd_mwh.toFixed(2),'#176858'),
        fact('MES · 2025 residential average','$'+price.annual_residential_usd_mwh.toFixed(2)),
        element('p','MES also charged $24.05 per month in December 2025. A 1,000 kWh bill came to $128.63 before other items.','readout-note'),
        element('p','Florence provides a TVA benchmark. It excludes demand and grid charges. The MES wholesale invoice is still needed to establish its actual cost.','exchange'));
      const model=element('details'), original=element('a','Play the original ZIP 37110 estimate');
      original.href='https://headwatts.rmcentush.com/37110';
      model.append(element('summary','Compare the Headwatts estimate'),element('p','The shared model showed $35/MWh at 2:30 a.m. and a $39/MWh daily average for a typical December 9. Checking those estimates against McMinnville’s costs requires dated TVA invoices and load readings.'),original);
      const wasOpen=prices.modelOpen||false;
      model.open=wasOpen;
      model.addEventListener('toggle',()=>{prices.modelOpen=model.open;if(model.open && !wasOpen)stop();});
      pane.append(model);
    }
    function showPlant() {
      const box=select('#plant-info');
      const anchor=element('a','TVA plant record');anchor.href=chosen.source;
      box.replaceChildren(element('h3',chosen.name),element('p',chosen.place+' · '+chosen.fuels.join(', ')),fact('December net generation',fmt.format(chosen.net_mwh)+' MWh'),
        element('p','EIA monthly workbook · plant '+chosen.id+' · rows '+chosen.rows.join(', ')+'. Hourly delivery to Warren County is unknown.','readout-note'),anchor);
      for(const button of root.querySelectorAll('[data-plant-choice]'))button.setAttribute('aria-pressed',String(Number(button.dataset.plantChoice)===chosen.id));
      for(const path of root.querySelectorAll('[data-from]'))path.classList.toggle('picked',view==='plants' && chosen.name.startsWith(path.dataset.from));
      for(const mark of root.querySelectorAll('.plant-pin'))mark.classList.toggle('picked',view==='plants' && chosen.name.startsWith(mark.dataset.plant));
    }
    function plantView() {
      const choices=element('div',undefined,'plant-choices');
      for(const plant of plants) {
        const button=element('button',plant.name);button.type='button';button.dataset.plantChoice=plant.id;
        button.addEventListener('click',()=>{chosen=plant;showPlant();});
        choices.append(button);
      }
      const box=element('div');box.id='plant-info';
      pane.replaceChildren(element('p','Plants generating in December 2025','readout-kicker'),choices,box);
      showPlant();
    }
    function update(changeView=false) {
      const h=hours[hour];
      select('#map-power').textContent=fmt.format(h.total_mw)+' MW';
      select('#replay-time').textContent=interval(hour);slider.value=String(hour);slider.setAttribute('aria-valuetext',interval(hour)+' Central');
      if(view==='mix')mix(h);
      if(view==='prices')prices();
      if(view==='plants' && changeView)plantView();
      select('#replay-status').textContent='TVA region · '+interval(hour)+' Central · EIA source row '+fmt.format(h.source_row)+'.';
    }
    function setView(next) {
      view=next;
      for(const b of root.querySelectorAll('[data-view]'))b.setAttribute('aria-pressed',String(b.dataset.view===view));
      if(view!=='plants')for(const m of root.querySelectorAll('.plant-pin,[data-from]'))m.classList.remove('picked');
      update(true);
    }
    function stop() {
      clearInterval(timer);timer=null;root.classList.remove('running');play.textContent='▶ Play day';play.setAttribute('aria-label','Play day');
    }
    function start() {
      if(timer!==null)return;
      root.classList.add('running');play.textContent='Ⅱ Pause';play.setAttribute('aria-label','Pause playback');
      timer=setInterval(()=>{hour=(hour+1)%24;update();},1500);
    }
    play.addEventListener('click',()=>timer===null?start():stop());
    slider.addEventListener('input',()=>{stop();hour=Number(slider.value);update();});
    for(const b of root.querySelectorAll('[data-view]'))b.addEventListener('click',()=>setView(b.dataset.view));
    for(const m of root.querySelectorAll('.plant-pin'))m.addEventListener('click',()=>{
      chosen=plants.find(p=>p.name.startsWith(m.dataset.plant));setView('plants');
    });
    select('.replay-controls').hidden=false;select('.replay-tabs').hidden=false;
    status.removeAttribute('role'); // The clock has a visible output; avoid announcements at playback speed.
    update();
    let firstArrival=true;
    if('IntersectionObserver' in window)new IntersectionObserver(entries=>{
      const visible=entries[0].isIntersecting;
      if(!visible)stop();
      else if(firstArrival){firstArrival=false;if(!reduce.matches && !document.hidden)start();}
    },{threshold:0.12}).observe(root);
    document.addEventListener('visibilitychange',()=>{if(document.hidden)stop();});
    reduce.addEventListener('change',()=>{if(reduce.matches)stop();});
  } catch {
    status.textContent='The hourly replay could not load. The dated records and calculation notes below remain available.';
  }
})();
