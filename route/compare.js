'use strict';
const goalNames={minimal:'Minimal disruption',length:'Shortest routing',vias:'Fewer vias'};
function choiceName(r){
  return r.goals.map(g=>goalNames[g]).join(' · ') || 'Alternative '+r.attempt;
}
function reviewChoice(rid){
  const item=board.choices.find(c=>c.rid===rid);
  if(item)render({...board,...item,layout:{...board.layout,...item.checks}},false);
}

let comparisonObserver;
function compareRepairs(){
  const section=$('comparison'), choices=board.choices;
  const r=choices[0].report, base=r.baseline;
  const winner=choices.find(c=>c.report.recommended);
  const num=n=>n.toFixed(1);
  const metric=(label,value,won=false)=>'<div class="metric'+(won?' won':'')+'"><span>'+label+'</span><b>'+value+'</b></div>';
  const cards=choices.map(({rid,report:c})=>{
    const m=c.metrics, best=c.recommended;
    return `<article class="candidate ${best?'best':''}">
      <div class="candidateTitle"><div><small>${ref(rid)}</small><h2>${esc(choiceName(c))}</h2></div>
      ${best?'<span class="bestLabel">'+icon('check')+' Recommended</span>':''}</div>
      <div class="preview"><canvas aria-label="${ref(rid)} copper comparison"></canvas></div>
      <div class="measurements">
        ${metric('Changed nets',m.nets,c.goals.includes('minimal'))}
        ${metric('Removed track',num(m.removed)+' mm')}
        ${metric('Track length Δ',signed(m.delta)+' mm',c.goals.includes('length'))}
        ${metric('Via count Δ',signed(m.vias,0),c.goals.includes('vias'))}
        <div class="netNames">${Object.keys(c.changes).sort().map(esc).join(' · ')}</div>
        <button class="${best?'primary':''}" data-review="${rid}">Review ${ref(rid)} ${icon('diff')}</button>
      </div></article>`;
  }).join('');
  const passed=choices.length, attempted=r.attempts.length;
  const attempts=r.attempts.map((a,i)=>'<li>Run '+(i+1)+' · '+esc(a.guide)+(a.keep?' keeping unaffected track':'')+(a.poured?' and the pours as connections':'')+(a.spokes?' with pour connections protected':'')+(a.mask?' clear of solder mask openings':'')+' · '+a.scope.map(esc).join(', ')+' · '+esc(a.result==='native'?'rejected by KiCad DRC':a.result==='over_limit'?'over the stated limit':a.result)+'</li>').join('');
  const caption=winner?'Review '+ref(winner.rid)+' first':'Keep '+ref(board.head);
  const m=winner?.report.metrics;
  const reason=winner?
    ({minimal:'Smallest change to existing track.',length:'Shortest routing.',vias:'Fewest vias.'}[r.ranked_by]||'Lowest balanced cost.')+' Changes '+m.nets+(m.nets===1?' net':' nets')+' and '+(m.removed?'removes '+num(m.removed)+' mm of track.':'preserves every existing track.'):
    'The working board passes the checks. No repair improves its balanced cost.';
  section.innerHTML=`<div class="comparisonBody">
    <div class="compareHeader">
      <div><h1>Compare repairs</h1><p>Working board ${ref(board.head)} &nbsp;·&nbsp; ${num(base.length)} mm &nbsp;·&nbsp; ${base.vias} vias &nbsp;·&nbsp; ${base.drc.errors} DRC errors &nbsp;·&nbsp; ${(base.drc.connectivity*100).toFixed(1)}% connected</p></div>
      <div class="compareTools">
        <div class="group">${['before','diff','after'].map(k=>'<button data-view="'+k+'" aria-pressed="'+(k==='diff')+'">'+k[0].toUpperCase()+k.slice(1)+'</button>').join('')}</div>
        <select aria-label="Comparison layer"><option value="">All layers</option>${board.layout.cu_layers.map(([id,n])=>'<option value="'+id+'">'+esc(n)+'</option>').join('')}</select>
        <button id="syncFit" title="Fit all boards" aria-label="Fit all boards">${icon('fit')}</button>
      </div>
    </div>
    <div class="compareSummary"><div>${icon('pass')} ${passed} verified · ${r.carried?'0 new DRC errors · '+r.carried+' carried over':'0 DRC errors'} · 100% connected</div>
      <div class="key"><span>Added</span><span>Removed</span><span>Unchanged</span></div>
    </div>
    <div class="candidates" style="--count:${passed}">${cards}</div>
    <div class="insight"><div>${icon('check')} <b>${caption}</b> <span>${reason}</span></div>
      <button id="explain">How we ranked</button><button data-act="reject">${r.keep?'Keep working board':'Reject all'}</button>
    </div></div>`;
  $('explain').onclick=()=>modal('How we ranked',
    (r.ranked_by&&r.ranked_by!=='balanced'?'<p>The recommendation is the '+({minimal:'smallest change: fewest changed nets, then least removed track',length:'shortest routing',vias:'fewest vias'})[r.ranked_by]+(r.prefer?', as the request asked.':'. This is the default when a broken net can be reconnected from its remaining track.')+' The balanced cost below is for comparison.</p>':'')+
    '<p>Lower is better. The balanced cost adds track length change in mm, 10 points per net increase in via count and 0.25 points per mm of removed track. These weights express a design preference. Check electrical constraints separately.</p>'+
    choices.map(c=>metric(ref(c.rid)+' · '+esc(choiceName(c.report)),num(c.report.metrics.score),c.report.recommended)).join('')+
    '<p>A verified working board scores zero. An input with DRC errors or disconnected pads cannot win.</p>'+
    '<p>Minimal disruption prioritizes fewer changed nets, then less removed copper. Shortest routing and fewer vias use the smallest measured totals. Winners are relative to distinct verified results. One candidate may win several goals.</p>'+
    (r.guided?'<p>'+(r.guided.share===undefined?'This candidate follows the guidance: ':'This candidate follows the guidance in part: ')+esc(guideText(r.guided))+'.</p>':'')+
    '<h3>'+attempted+' search attempts</h3><ul>'+attempts+'</ul>');
  document.querySelector('main').hidden=true;
  section.hidden=false;
  section.scrollTop=0;
  $('hint').textContent='Synced views · Scroll to zoom · Drag to pan';
  $('cursor').textContent='';
  const surfaces=Array.from(section.querySelectorAll('canvas'));
  let cx=bounds.x+bounds.w/2, cy=bounds.y+bounds.h/2, factor=1, view='diff', copper=null, pan=null;
  const mapScale=el=>factor*Math.min((el.clientWidth-36)/bounds.w,(el.clientHeight-28)/bounds.h);
  function redraw(){
    if(section.hidden)return;
    surfaces.forEach((el,i)=>{
      const w=el.clientWidth,h=el.clientHeight,d=devicePixelRatio||1;
      if(w<40||h<40)return;
      if(el.width!==Math.round(w*d)||el.height!==Math.round(h*d)){
        el.width=Math.round(w*d);el.height=Math.round(h*d);
      }
      const context=el.getContext('2d'), s=mapScale(el);
      context.setTransform(d,0,0,d,0,0);
      paint(context,w,h,w/2-cx*s,h/2-cy*s,s,choices[i].report,copper,view,'',null,choices[i].checks?.fills);
    });
  }
  section.querySelectorAll('[data-view]').forEach(b=>b.onclick=()=>{
    view=b.dataset.view;
    section.querySelectorAll('[data-view]').forEach(t=>t.setAttribute('aria-pressed',String(t===b)));
    section.querySelector('.key').dataset.view=view;
    redraw();
  });
  section.querySelector('select').onchange=e=>{copper=e.target.value===''?null:Number(e.target.value);redraw()};
  $('syncFit').onclick=()=>{cx=bounds.x+bounds.w/2;cy=bounds.y+bounds.h/2;factor=1;redraw()};
  comparisonObserver?.disconnect();
  comparisonObserver=new ResizeObserver(redraw);
  for(const el of surfaces){
    comparisonObserver.observe(el);
    el.onwheel=e=>{
      e.preventDefault();
      const prev=mapScale(el);
      factor=Math.min(32,Math.max(.65,factor*Math.exp(-e.deltaY*.002)));
      const shift=1/prev-1/mapScale(el);
      cx+=(e.offsetX-el.clientWidth/2)*shift;
      cy+=(e.offsetY-el.clientHeight/2)*shift;
      redraw();
    };
    el.onpointerdown=e=>{el.setPointerCapture(e.pointerId);pan={x:e.clientX,y:e.clientY,cx,cy}};
    el.onpointermove=e=>{
      if(!pan)return;
      cx=pan.cx-(e.clientX-pan.x)/mapScale(el);cy=pan.cy-(e.clientY-pan.y)/mapScale(el);redraw();
    };
    el.onlostpointercapture=()=>pan=null;
  }
  redraw();
}
