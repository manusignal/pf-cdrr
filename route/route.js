'use strict';
const $=id=>document.getElementById(id);
const iconPaths={
  board:'M4 3h16v18H4z M8 3v4m4-4v4m4-4v4M8 21v-4m4 4v-4m4 4v-4M8 12h8',
  chevron:'m6 9 6 6 6-6',history:'M3 11a9 9 0 1 1 2 7M3 5v6h6m3-4v6l3 2',
  folder:'M3 19V5h7l2 3h9v3H6L3 19h16l3-8',download:'M12 3v12m-5-5 5 5 5-5M4 16v4h16v-4',
  layers:'m2 8 10-5 10 5-10 5zM2 12l10 5 10-5M2 16l10 5 10-5',
  fit:'M4 9V4h5m6 0h5v5m0 6v5h-5m-6 0H4v-5',
  plus:'M5 12h14M12 5v14',minus:'M5 12h14',diff:'M3 5h18v14H3zM12 5v14M6 12h3m6 0h3m-1.5-1.5v3',
  keyboard:'M2 5h20v14H2zM6 9h.1M10 9h.1M14 9h.1M18 9h.1M6 12h.1M10 12h.1M14 12h.1M18 12h.1M8 15h8',
  net:'M6 15v-3l8-7h2M3 18a3 3 0 1 0 6 0 3 3 0 1 0-6 0M16 5a3 3 0 1 0 6 0 3 3 0 1 0-6 0',
  pass:'M21 12a9 9 0 1 1-18 0 9 9 0 1 1 18 0M8 12l3 3 5-6',warn:'M12 8v5m0 3h.1M12 2 2 21h20z',
  area:'M4 4h4M12 4h4M20 4v4M20 12v4M20 20h-4M12 20H8M4 20v-4M4 12V8M9 9l6 6M15 9l-6 6',
  check:'M4 13l5 5L20 6',close:'M6 6l12 12M6 18 18 6',back:'M4 11h10a6 6 0 0 1 0 12M4 11l6-6M4 11l6 6',
  lock:'M6 10h12v11H6zM8 10V7a4 4 0 1 1 8 0v3m-4 5v2',
  focus:'M12 3v4m0 10v4M3 12h4m10 0h4M19 12a7 7 0 1 1-14 0 7 7 0 1 1 14 0',
  file:'M5 2h9l5 5v15H5zM14 2v6h5M9 12h6M9 16h6'
};
const icon=n=>'<svg class="icon" aria-hidden="true" viewBox="0 0 24 24" stroke="currentColor" stroke-width="1.7" fill="none" stroke-linejoin="round" stroke-linecap="round"><path d="'+iconPaths[n]+'"/></svg>';
document.querySelectorAll('[data-icon]').forEach(i=>i.outerHTML=icon(i.dataset.icon));
const esc=v=>String(v).replace(/[&<>"']/g,c=>({'&':'&amp;','<':'&lt;','>':'&gt;','"':'&quot;',"'":'&#39;'}[c]));
const button=(text,act,cls='')=>'<button data-act="'+act+'" class="'+cls+'">'+text+'</button>';
const actionLabel={apply:'Written to KiCad project',import:'Original imported',propose:'Repair proposed',approve:'Repair approved',reject:'Proposal rejected',not_selected:'Not selected',rollback:'Repair rolled back'};
const palette={added:'#46f5cc',removed:'#ff8468',same:'#72849c'};
const canvas=$('pcb'),ctx=canvas.getContext('2d'),dialog=$('dialog'),pop=$('popover');
let board=null,projects=[],mode='diff',layer=null,selected='',nets=[],busy=false,timer,draftToken=null,marks=[],marking=false,corner=null;
let W=0,H=0,scale=1,base=1,ox=0,oy=0,drag=null,hits=[],bounds;
const mm=n=>n/1e6, length=n=>n.toFixed(1), signed=(n,d=1)=>(n>0?'+':n<0?'−':'')+Math.abs(n).toFixed(d);
function toast(text) {
  clearTimeout(timer);$('toast').textContent=text;$('toast').hidden=false;
  timer=setTimeout(()=>$('toast').hidden=true,4300);
}
async function api(path,data) {
  const resp=await fetch('/api/'+path,data?{method:'POST',headers:{'Content-Type':'application/json'},body:JSON.stringify(data)}:{});
  const result=await resp.json();
  if(!resp.ok)throw Object.assign(new Error(result.error||'Could not complete this action.'),{code:resp.status});
  return result;
}
function rect(points){
  let x=Infinity,y=Infinity,u=-Infinity,v=-Infinity;
  for(const [a,b] of points){x=Math.min(a,x);y=Math.min(b,y);u=Math.max(a,u);v=Math.max(b,v)}
  return {x,y,w:u-x,h:v-y};
}
function fit(focus=false) {
  if(!board)return;
  const {x,y,w,h}=bounds, mobile=W<570;
  base=Math.min((W-(mobile?34:92))/w,(H-(mobile?146:162))/h);
  scale=base;
  let cx=x+w/2,cy=y+h/2;
  if(focus){
    const points=[];
    for(const group of ['added','removed']){
      const g=board.report.geometry[group];
      for(const [net,l,_,x,y,u,v] of g.tracks) if((!selected||selected===net)&&(layer===null||layer===l))points.push([x,y],[u,v]);
      for(const [net,x,y] of g.vias)if(!selected||net===selected)points.push([x,y]);
    }
    if(points.length){
      const b=rect(points);cx=b.x+b.w/2;cy=b.y+b.h/2;
      scale=Math.min(base*10,(W-85)/(b.w+5e6),(H-155)/(b.h+5e6));
    }
  }
  ox=W/2-cx*scale;oy=H/2+(mobile?-13:4)-cy*scale;draw();
}
function zoom(factor,x=W/2,y=H/2){
  const next=Math.min(base*32,Math.max(base*.42,scale*factor));
  ox=x-(x-ox)*next/scale;oy=y-(y-oy)*next/scale;scale=next;draw();
}
function resize(){
  const d=window.devicePixelRatio||1;
  W=canvas.clientWidth;H=canvas.clientHeight;
  canvas.width=Math.round(W*d);canvas.height=Math.round(H*d);
  ctx.setTransform(d,0,0,d,0,0);fit(!!selected);
}
function draw(){
  if(!board||!W||!H)return;
  $('pct').textContent=Math.round(scale/base*100)+'%';
  hits=[];
  paint(ctx,W,H,ox,oy,scale,board.report,layer,mode,selected,hits,board.layout.fills);
}
function paint(ctx,W,H,ox,oy,scale,report,layer,mode,selected,hits,fills){
function line(x,y,u,v,color,w,dash=[]){
  ctx.beginPath();ctx.moveTo(x,y);ctx.lineTo(u,v);ctx.strokeStyle=color;ctx.lineWidth=w;
  ctx.setLineDash(dash);ctx.stroke();ctx.setLineDash([]);
}
function circle(x,y,r,color){
  ctx.beginPath();ctx.arc(x,y,r,0,Math.PI*2);ctx.fillStyle=color;ctx.fill();
}
  ctx.clearRect(0,0,W,H);
  const X=x=>ox+x*scale,Y=y=>oy+y*scale;
  const px=scale*1e6;
  ctx.save();ctx.lineCap='round';ctx.lineJoin='round';
  // Use KiCad's actual Edge.Cuts polygons, including interior cutouts.
  ctx.beginPath();
  for(const path of board.layout.outlines){
    path.forEach(([x,y],i)=>i?ctx.lineTo(X(x),Y(y)):ctx.moveTo(X(x),Y(y)));
    ctx.closePath();
  }
  ctx.shadowColor='#0008';ctx.shadowBlur=22;ctx.fillStyle='#171f27';ctx.fill('evenodd');
  ctx.shadowBlur=0;ctx.lineWidth=1.3;ctx.strokeStyle='#70818b';ctx.stroke();
  // Pours come from the checked file. Before shows outlines only, since the fill is recomputed.
  const trace=rings=>{ctx.beginPath();for(const ring of rings){ring.forEach(([x,y],i)=>i?ctx.lineTo(X(x),Y(y)):ctx.moveTo(X(x),Y(y)));ctx.closePath()}};
  if(mode!=='before'||board.status==='original')for(const [,l,,,islands] of fills||[]){
    if(layer!==null&&l!==layer)continue;
    ctx.globalAlpha=layer===null?.13:.24;ctx.fillStyle='#5fa992';
    for(const rings of islands){trace(rings);ctx.fill('evenodd')}
  }
  ctx.globalAlpha=1;
  // Areas new tracks should avoid. Marked by hand before a repair, or used in the one on screen.
  for(const [x,y,u,v] of report.guided?.boxes||(hits?marks:[])){
    ctx.setLineDash([6,4]);ctx.lineWidth=1.6;ctx.strokeStyle='#f6c376';ctx.fillStyle='#f6c37622';
    ctx.fillRect(X(x),Y(y),(u-x)*scale,(v-y)*scale);ctx.strokeRect(X(x),Y(y),(u-x)*scale,(v-y)*scale);ctx.setLineDash([]);
  }
  for(const [,name,,ids,keepout,,,,rings] of board.layout.zones||[]){
    if(layer!==null&&!ids.includes(layer))continue;
    trace(rings.flat());ctx.setLineDash(keepout?[3,4]:[9,5]);ctx.lineWidth=1;
    ctx.strokeStyle=keepout?'#f6c376aa':'#5fa99299';ctx.stroke();ctx.setLineDash([]);
  }
  const groups=report.geometry;
  const show=mode==='diff'?['same','removed','added']:['same',mode==='before'?'removed':'added'];
  for(const kind of show){
    const changed=kind!=='same';
    const tracks=groups[kind].tracks;
    for(const [net,l,w,x,y,u,v] of tracks){
      if(layer!==null&&l!==layer)continue;
      const mute=selected&&net!==selected;
      const width=Math.max(changed?2.45:1,w*scale);
      const color=changed?palette[kind]:net===selected?'#b6c7d8':l===0?'#72859a':'#536980';
      ctx.globalAlpha=mute?.17:changed?1:l===0?.68:.52;
      const a=X(x),b=Y(y),c=X(u),d=Y(v);
      if(changed&&!mute) {
        if(kind==='removed'&&mode==='diff')line(a,b,c,d,color,width+4.5,[7,5]);
        line(a,b,c,d,'#0a141abb',width+2.6);
        ctx.shadowBlur=5;ctx.shadowColor=color+'76';
      }
      line(a,b,c,d,color,width,kind==='removed'&&mode==='diff'?[7,5]:[]);
      ctx.shadowBlur=0;
      if(hits&&changed&&!mute) hits.push({net,l,a,b,c,d,label:(kind==='added'?'Added':'Removed')+' · '+board.layout.cu_layers.find(z=>z[0]===l)[1]+' · '+mm(w).toFixed(2)+' mm'});
    }
  }
  for(const kind of show){
    for(const [net,x,y,d,h] of groups[kind].vias){
      ctx.globalAlpha=selected&&selected!==net?.25:1;
      const a=X(x),b=Y(y);
      if(kind==='removed'&&mode==='diff')circle(a,b,Math.max(2,d*scale/2)+2.5,palette.removed);
      circle(a,b,Math.max(2,d*scale/2)+1,'#0d1318');
      circle(a,b,Math.max(2,d*scale/2),kind==='same'?'#98a9b7':palette[kind]);
      circle(a,b,Math.max(1,h*scale/2),'#090e11');
      if(hits&&kind!=='same')hits.push({net,a,b,c:a,d:b,label:'Through via · '+mm(h).toFixed(2)+' mm drill'});
    }
  }
  ctx.globalAlpha=1;
  const parts=new Map();
  for(const [ref,num,net,x,y,w,h,angle,r,dx,dy,hx,hy,ids] of board.layout.pads){
    if(layer!==null&&!ids.includes(layer))continue;
    const a=X(x),b=Y(y);
    if(!parts.has(ref))parts.set(ref,[]);
    parts.get(ref).push([a,b]);
    const active=selected===net&&!!selected;
    ctx.save();ctx.globalAlpha=selected&&!active?.36:1;
    ctx.translate(a,b);ctx.rotate(-angle*Math.PI/180);
    ctx.beginPath();ctx.roundRect(-w*scale/2,-h*scale/2,w*scale,h*scale,Math.max(0,r*scale));
    ctx.fillStyle=active?'#fcf4ca':dx?'#ceb481':'#bdab87';ctx.fill();
    ctx.lineWidth=.75;ctx.strokeStyle='#f4d5a796';ctx.stroke();
    ctx.restore();
    if(dx){ctx.beginPath();ctx.ellipse(X(hx),Y(hy),dx*scale/2,dy*scale/2,-angle*Math.PI/180,0,Math.PI*2);ctx.fillStyle='#0b1116';ctx.fill()}
    if(hits&&net)hits.unshift({net,a,b,c:a,d:b,label:ref+' · Pad '+num});
  }
  ctx.textAlign='center';ctx.textBaseline='middle';ctx.globalAlpha=selected?.46:.95;
  if(hits)for(const [ref,ps] of parts){
    if(!ref||ref.includes('*')||ps.length<3&&px<19)continue;
    const r=rect(ps);
    const cx=r.x+r.w/2,cy=r.y+r.h/2;
    const between=ps.length>=8&&Math.min(r.w,r.h)>30;
    if(ps.length<=3&&px<24)continue;
    const x=between?cx:r.h>r.w?r.x-17:cx;
    const y=between?cy:r.h>r.w?cy:r.y-14;
    ctx.font='500 '+(between?12:10)+'px '+getComputedStyle(document.body).getPropertyValue('--mono');
    ctx.strokeStyle='#12191f';ctx.lineWidth=3;
    ctx.strokeText(ref,x,y);ctx.fillStyle='#c5cdd6';ctx.fillText(ref,x,y);
  }
  ctx.restore();
}
function nearest(x,y){
  let best=8,hit=null;
  for(const item of hits){
    const {a,b,c,d}=item,dx=c-a,dy=d-b;
    const t=Math.min(1,Math.max(0,((x-a)*dx+(y-b)*dy)/(dx*dx+dy*dy||1)));
    const distance=Math.hypot(x-a-t*dx,y-b-t*dy);
    if(distance<=best){best=distance;hit=item}
  }
  return hit;
}
canvas.onwheel=e=>{if(!board)return;e.preventDefault();$('hover').hidden=true;zoom(Math.exp(-e.deltaY*.002),e.offsetX,e.offsetY)};
canvas.onpointerdown=e=>{
  if(!board)return;canvas.setPointerCapture(e.pointerId);$('hover').hidden=true;
  if(marking){corner=[Math.round((e.offsetX-ox)/scale),Math.round((e.offsetY-oy)/scale)];marks.push([...corner,...corner]);return}
  drag={x:e.offsetX,y:e.offsetY,ox,oy};
};
canvas.onpointermove=e=>{
  if(!board)return;
  const x=e.offsetX,y=e.offsetY;
  $('cursor').textContent='X '+mm((x-ox)/scale).toFixed(2)+'   Y '+mm((y-oy)/scale).toFixed(2)+' mm';
  if(corner){
    const u=Math.round((x-ox)/scale),v=Math.round((y-oy)/scale);
    marks[marks.length-1]=[Math.min(corner[0],u),Math.min(corner[1],v),Math.max(corner[0],u),Math.max(corner[1],v)];draw();return;
  }
  if(drag){ox=drag.ox+x-drag.x;oy=drag.oy+y-drag.y;draw();return}
  const h=nearest(x,y);
  const t=$('hover');t.hidden=!h;
  if(h){t.textContent=h.net+'\n'+h.label;t.style.left=Math.max(4,Math.min(W-t.offsetWidth-6,x+15))+'px';t.style.top=Math.max(4,y-t.offsetHeight-10)+'px'}
};
canvas.onpointerup=e=>{
  if(corner){
    corner=null;const [x,y,u,v]=marks[marks.length-1];
    if(u-x<2e5||v-y<2e5)marks.pop();else toast('Area marked. New tracks will stay out of it.');
    setMarking(false);draw();return;
  }
  if(drag&&Math.hypot(e.offsetX-drag.x,e.offsetY-drag.y)<4){
    const h=nearest(e.offsetX,e.offsetY);
    if(h&&nets.includes(h.net))isolate(h.net);else if(selected)isolate('');
  }
  drag=null;
};
canvas.onlostpointercapture=()=>{drag=null;if(corner){corner=null;marks.pop();setMarking(false);draw()}};
function setMarking(on){marking=on;$('mark').setAttribute('aria-pressed',on);canvas.style.cursor=on?'crosshair':''}
$('mark').onclick=()=>setMarking(!marking);
canvas.onpointerleave=()=>{$('hover').hidden=true;$('cursor').textContent=''};
$('plus').onclick=()=>zoom(1.3);$('minus').onclick=()=>zoom(1/1.3);
$('fit').onclick=$('pct').onclick=()=>fit();
function isolate(n){
  selected=selected===n?'':n;
  $('isolate').hidden=!selected;
  $('isolate').innerHTML=esc(selected)+'<button class="quiet" data-act="clear" aria-label="Clear net selection">'+icon('close')+'</button>';
  document.querySelectorAll('[data-net]').forEach(r=>r.classList.toggle('chosen',nets[r.dataset.net]===selected));
  fit(!!selected);
}
function setMode(m){
  mode=board?.status==='original'?'before':m;
  for(const btn of document.querySelectorAll('[data-mode]')){
    btn.disabled=!board||board.status==='original'&&btn.dataset.mode!=='before';
    btn.setAttribute('aria-pressed',btn.dataset.mode===mode);
  }
  $('legend').innerHTML=['added','removed','same'].filter(k=>!(mode==='before'&&k==='added'||mode==='after'&&k==='removed'||board?.status==='original'&&k!=='same')).map(k=>
    '<span><b class="'+(mode==='diff'&&k==='removed'?'dash':'')+'" style="--color:'+palette[k]+'"></b>'+
    ({added:'Added',removed:'Removed',same:board?.status==='original'?'Copper':'Unchanged'})[k]+'</span>').join('');
  draw();
}
document.querySelectorAll('[data-mode]').forEach(btn=>btn.onclick=()=>setMode(btn.dataset.mode));

function check(text,desc,pass=true){
  return '<div class="checks '+(pass?'':'warn')+'">'+icon(pass?'pass':'warn')+text+'<strong>'+esc(desc)+'</strong></div>';
}
const total=k=>Object.values(board.report.changes).reduce((sum,v)=>sum+v[k],0);
const ref=id=>'R'+String(id).padStart(2,'0');
function render(next,overview=true){
  $('comparison').hidden=true;
  document.querySelector('main').hidden=false;
  $('hint').textContent='Scroll to zoom · Drag to pan';
  $('cursor').textContent='';
  if(next?.id!==board?.id)marks=[];
  setMarking(false);board=next;pop.hidden=true;$('empty').hidden=!!board;
  for(const id of ['history','export','layers','plus','minus','fit','pct'])$(id).disabled=!board;
  if(!board){$('boardInfo').textContent='No board open';$('panel').innerHTML='';$('actions').innerHTML='';setMode('before');return}
  const {name,layout,report,status,parent,rid,head}=board;
  localStorage.setItem('route.last',board.id);
  bounds=rect(layout.outlines.flat());
  layer=null;selected='';$('isolate').hidden=true;$('hover').hidden=true;
  $('layers').querySelector('span').textContent='All layers';
  $('filename').textContent=name;
  document.title=name+' · ManuRouter';
  $('boardInfo').textContent=mm(bounds.w).toFixed(2)+' × '+mm(bounds.h).toFixed(2)+' mm  ·  '+layout.cu_layers.length+' layers  ·  '+layout.pads.length+' pads';
  const pending=status==='pending', original=status==='original';
  nets=Object.keys(report.changes).sort();
  const delta=total('added')-total('removed');
  const drc=layout.drc;
  let html='<div class="block"><div class="heading"><h1>'+(original?'Working board':'Repair review')+'</h1><span class="status '+(pending?'':original?'idle':'yes')+'">'+(pending?'Pending':original?'Original':'Approved')+'</span></div>';
  html+='<div class="line">'+(original?ref(head)+' · Imported board':ref(parent)+' → '+ref(rid)+' <span class="dot">/</span> '+report.seconds.toFixed(1)+' s repair')+'</div>';
  if(!original){
    html+='<div class="stats"><div class="stat"><label>Track length</label><strong>'+signed(delta)+' <small>mm</small></strong></div><div class="stat"><label>Via count</label><strong>'+signed(total('vias'),0)+' <small>'+(Math.abs(total('vias'))===1?'via':'vias')+'</small></strong></div></div>';
    html+='</div><div class="block"><div class="heading"><h2>Changed nets <span class="count">'+nets.length+'</span></h2>'+button(icon('focus')+' Focus','focus','quiet mini')+'</div>';
    html+='<div class="netlist"><div class="row labels"><span>Net</span><span>+ mm</span><span>− mm</span><span>Vias</span></div>';
    nets.forEach((n,i)=>{
      const c=report.changes[n];
      const count=k=>report.geometry[k].vias.filter(v=>v[0]===n).length;
      const viaInfo=' · Vias added '+count('added')+' · Vias removed '+count('removed');
      html+='<button class="row" data-net="'+i+'" title="Isolate '+esc(n)+viaInfo+'"><span>'+icon('net')+'<b>'+esc(n)+'</b></span><span class="add">+'+length(c.added)+'</span><span class="remove">−'+length(c.removed)+'</span><span>'+(c.vias?signed(c.vias,0):'·')+'</span></button>';
    });
    html+='</div>';
  }else{
    html+='<p class="sub">Select the nets you want to reroute. Review every change before updating the working board.</p>';
  }
  html+='</div><div class="block"><div class="heading"><h2>Verification</h2>'+button('Details','details','quiet mini')+'</div><div class="checklist">';
  const percent=v=>v<1 && v>.9999?'<100%':(v*100).toFixed(v===1?0:2)+'%';
  const change=(a,b)=>original?String(b):a+' → '+b;
  const kicad=layout.native,was=board.prior.native;
  if(kicad){
    html+=check('KiCad DRC errors',change(was?was.errors:'·',kicad.errors)+(kicad.errors&&!original?' · all carried over':''),!kicad.errors);
    html+=check('Open connections',change(was?was.unconnected:'·',kicad.unconnected),!kicad.unconnected);
    html+=check('Custom rules',kicad.rules?kicad.rules.rules.length+' loaded by KiCad':'No rule file');
  }
  html+=check(kicad?'Router DRC errors':'KiCad DRC errors',change(board.prior.errors,drc.errors),!drc.errors);
  html+=check('Connectivity',change(percent(board.prior.connectivity),percent(drc.connectivity)),drc.connectivity===1);
  if(report.guided)html+=check('Guidance',guideText(report.guided));
  for(const p of report.pairs||[])html+=check('Pair '+p.nets.join(' / '),pairText(p),!p.damaged);
  if(!original)html+=check('Protected nets',report.protected.length+' unchanged')+check('Component placement','Unchanged');
  if(layout.zones){
    const pours=layout.zones.filter(z=>!z[4]).length,keep=layout.zones.length-pours;
    html+=check('Zones',(original?pours+' filled':pours+' refilled')+(keep?' · '+keep+' keepout':'')+(original?'':' · outlines unchanged'));
  }
  html+='</div></div>';
  if(pending&&board.choices?.length){
    html='<div class="reviewSwitch">'+button(icon('back')+' Compare repairs','compare','quiet')+
      '<strong>'+esc(choiceName(report))+'</strong></div>'+html;
  }
  $('panel').innerHTML=html;
  $('panel').scrollTop=0;
  const src=board.source;
  let project='';
  if(src&&!pending){
    // The project file holds whatever ManuRouter last wrote, or the original it read.
    const onDisk=src.written||board.original;
    project=src.changed?'<p class="caution">'+icon('warn')+' '+esc(src.changed)+' changed on disk. Open the project again before writing.</p>':
      (onDisk!==head?button(icon('file')+' Write '+ref(head)+' to KiCad project','write','wide'):'<p>KiCad project holds '+ref(head)+'.</p>')+
      (onDisk!==board.original&&head!==board.original?button('Restore original '+ref(board.original)+' in project','restore','wide quiet'):'');
  }
  $('actions').innerHTML=pending?
    '<p>Approval updates only the local working copy.</p><div class="inline">'+button(board.choices?.length>1?'Reject all':'Reject','reject')+button(icon('check')+' Approve '+ref(rid),'approve','primary')+'</div>':
    '<div class="inline">'+button(icon('plus')+' New repair','new','primary')+'</div>'+(original?'':button(icon('back')+' Roll back to '+ref(parent),'rollback','wide'))+project;
  $('mark').hidden=pending;
  setMode(original?'before':pending?'diff':'after');fit();
  if(overview&&pending&&board.choices?.length)compareRepairs();
}
function modal(title,content,foot=''){
  pop.hidden=true;
  dialog.innerHTML='<div class="heading"><h1 id="dialogTitle">'+title+'</h1><button class="quiet" data-act="close" aria-label="Close">'+icon('close')+'</button></div>'+content+'<p class="error" hidden></p>'+(foot?'<div class="modalFoot">'+button('Cancel','close','quiet')+foot+'</div>':'');
  if(!dialog.open)dialog.showModal();
}
function menu(el,content){
  if(!pop.hidden&&pop.dataset.id===el.id){pop.hidden=true;return}
  pop.innerHTML=content;pop.dataset.id=el.id;pop.hidden=false;
  const r=el.getBoundingClientRect();
  pop.style.left=Math.max(6,Math.min(innerWidth-pop.offsetWidth-8,el.id==='files'?r.left:r.right-pop.offsetWidth))+'px';
  pop.style.top=(r.bottom+7)+'px';
}
function exportLink(rid,type,label){
  return '<a class="button" download href="/api/board/'+board.id+'/'+rid+'/'+type+'">'+icon('download')+label+'</a>';
}
$('export').onclick=()=>{
  const {head,original,rid,status}=board;
  let html='<h3>Working copy · '+ref(head)+'</h3>'+exportLink(head,'board','KiCad board')+exportLink(head,'project','Matching project');
  if(board.rules)html+=exportLink(head,'rules','Custom rules');
  if(original!==head)html+='<h3>Original · '+ref(original)+'</h3>'+exportLink(original,'board','Original board')+exportLink(original,'project','Original project');
  if(status!=='original')html+='<h3>Review · '+ref(rid)+'</h3>'+exportLink(rid,'audit','Repair report (JSON)');
  menu($('export'),html);
};
$('files').onclick=async()=>{
  try{
    projects=await api('projects');
    menu($('files'),'<h3>Local boards</h3>'+projects.map(p=>'<button class="'+(p.id===board?.id?'selected':'')+'" data-pid="'+p.id+'">'+icon('board')+esc(p.name)+' · #'+p.id+'</button>').join('')+button(icon('folder')+' Open board','open'));
  }catch(e){toast(e.message)}
};
$('layers').onclick=()=>menu($('layers'),[[null,'All layers'],...board.layout.cu_layers].map(([id,label])=>'<button data-layer="'+id+'" class="'+(layer===id?'selected':'')+'">'+icon(layer===id?'check':'layers')+esc(label)+'</button>').join(''));
function history(){
  modal('Revision history','<p>'+esc(board.name)+' · Working copy '+ref(board.head)+'</p>'+board.history.map(e=>
    '<div class="file">'+icon({apply:'file',approve:'check',reject:'close',not_selected:'minus',rollback:'back',import:'folder',propose:'diff'}[e.action])+
    '<div>'+actionLabel[e.action]+' · '+ref(e.rid)+'<br><small>'+new Date(e.at).toLocaleString()+'</small></div><span class="spacer"></span>'+
    (e.action==='propose'?exportLink(e.rid,'audit','Report'):'')+'</div>').join('')+
    (board.status==='approved'?'<div class="modalFoot">'+button('Roll back to '+ref(board.parent),'rollback')+'</div>':''));
}
$('history').onclick=history;
function details(){
  const {report:r,prior,layout:l}=board;
  let html='<p>KiCad 9 checks on the proposed or current native file. The count includes promoted violations.</p>'+
    check('Before',prior.errors+' errors',!prior.errors)+check(board.status==='pending'?'Proposed':'Working board',l.drc.errors+' errors',!l.drc.errors);
  const k=l.native;
  if(k){
    html+='<h3>KiCad '+esc(k.kicad)+' command line DRC</h3>'+check('Errors',String(k.errors),!k.errors)+check('Open connections',String(k.unconnected),!k.unconnected)+
      (k.rules?'<p>Custom rules loaded: '+k.rules.rules.map(esc).join(' · ')+'. A probe rule confirmed that KiCad accepted the file. A condition that never matches is not detected.</p>':'<p>The project has no custom rule file.</p>');
    if(r.rules)html+='<p>The router honored '+(r.rules.solver.map(esc).join(' · ')||'no custom rule')+'.'+(r.rules.verifier_only.length?' Checked after routing only: '+r.rules.verifier_only.map(esc).join(' · ')+'.':'')+'</p>';
    if(r.carried)html+='<p>'+r.carried+' violations were already present on the same items before this repair and are carried over unchanged. No violation involves new copper, and no open connection or short remains.</p>';
    if(k.shown.length)html+='<ul class="violations">'+k.shown.map(v=>'<li>'+esc(v.text)+'<br><small>'+v.items.map(esc).join(' · ')+'</small></li>').join('')+'</ul>'+
      (k.errors+k.unconnected>k.shown.length?'<p>Showing the first '+k.shown.length+'.</p>':'');
  }
  if(r.guided)html+='<h3>Guidance</h3><p>'+esc(guideText(r.guided))+(r.guided.share===undefined?'. KiCad found no new track or via that breaks it.</p>':'.</p>');
  if(r.kept)html+='<p>This repair removed only the tracks and vias that took part in a violation or were left unused, and reconnected the nets from the track that remained.</p>';
  if(r.spokes)html+='<p>An earlier search on this board was rejected by KiCad after the refill. This one kept the router clear of '+r.spokes+' thermal spokes.</p>';
  if(r.zones?.length)html+='<h3>Refilled zones</h3>'+r.zones.map(z=>{
    const name=l.cu_layers.find(c=>c[0]===z.layer)?.[1]||z.layer;
    return '<div class="file">'+esc(z.name)+' · '+esc(z.net)+' · '+esc(name)+'<span class="spacer"></span><code>'+z.before.toFixed(1)+' → '+z.after.toFixed(1)+' mm² · '+z.islands[0]+' → '+z.islands[1]+' islands</code></div>';
  }).join('')+'<p>Zone outlines, nets and settings are unchanged. '+(r.keepouts?r.keepouts+' keepout areas are unchanged and enforced by KiCad DRC.':'')+'</p>';
  if(r.request){
    const q=r.request;
    html+='<h3>Written request</h3><p>“'+esc(q.text)+'”</p>'+q.editable.map(e=>'<div class="file">'+esc(e.net)+'<span class="spacer"></span><small>'+esc(e.because)+'</small></div>').join('')+
      '<p>Drafted by '+esc(q.model)+' and checked against the board.'+(q.protected.length?' Protected: '+q.protected.map(esc).join(' · ')+'.':'')+
      (q.added_by_reviewer.length?' Added by the reviewer: '+q.added_by_reviewer.map(esc).join(' · ')+'.':'')+
      (q.removed_by_reviewer.length?' Removed by the reviewer: '+q.removed_by_reviewer.map(esc).join(' · ')+'.':'')+
      (r.limits?' Limits: '+esc(JSON.stringify(r.limits))+'.':'')+'</p>';
  }
  if(r.audit){
    html+=check('Session reimport','Passed')+check('Native geometry','1 nm comparison')+check('Session geometry','100 nm grid')+
      '<p>Protected copper includes '+r.audit.locked_tracks_preserved+' tracks and '+r.audit.locked_vias_preserved+' through vias. Selected nets may be unchanged.</p><h3>Editable scope</h3><p>'+r.selected.map(esc).join(' · ')+'</p><h3>Protected routed nets</h3><p>'+r.protected.map(esc).join(' · ')+'</p>';
  }
  modal('Verification details',html+'<p>Check return paths, length constraints and fabrication requirements in your native project before use.</p>'+exportLink(board.rid,'audit','Download report'));
}
function openBoard(){
  modal('Open a KiCad project','<p>ManuRouter copies the board, its project settings and the custom rule file into this workspace. Use a two- or four-layer board with straight tracks and through vias.</p>'+
    '<label>Board path on this computer<input type="text" id="pathInput" spellcheck="false" placeholder="/full/path/to/board.kicad_pcb"></label>'+
    '<small>Opening by path lets you write an approved revision back to the project. ManuRouter refuses if any project file changed in the meantime.</small>'+
    '<h3>Or upload a copy</h3><label>Board<input type="file" id="pcbInput" accept=".kicad_pcb"></label><label>Matching project<input type="file" id="proInput" accept=".kicad_pro"></label>'+
    '<label>Custom rules, if the project has them<input type="file" id="druInput" accept=".kicad_dru"></label>',button('Open local copy','import','primary'));
}
$('open').onclick=openBoard;
const file64=f=>new Promise((resolve,reject)=>{
  const reader=new FileReader();
  reader.onload=()=>resolve(reader.result.split(',')[1]);reader.onerror=()=>reject(new Error('Could not read file.'));
  reader.readAsDataURL(f);
});
function chooseNets(){
  const locked=board.layout.locked;
  const names=board.layout.nets;
  const needed=[...(board.layout.open_nets||[]),...(board.layout.native?.nets||[]),...(board.layout.native?.suggested||[])];
  draftToken=null;
  const ask=board.assistant?'<label>Describe the change<textarea id="ask" rows="3" maxlength="2000" placeholder="Example: I moved D1. Reroute its nets, keep GND as it is and add no more than two vias."></textarea></label>'+
    '<div class="draftRow">'+button('Draft the scope','draft')+'<small>A language model reads the request with the net and component names. You confirm the nets below.</small></div><div id="drafted"></div>':'';
  const coppers=board.layout.cu_layers.map(l=>l[1]);
  const steer='<details class="guide"'+(marks.length?' open':'')+'><summary>Guide the routing</summary><div class="layerPick"><span>New tracks on</span>'+coppers.map(n=>'<label><input type="checkbox" class="onLayer" value="'+esc(n)+'" checked>'+esc(n)+'</label>').join('')+'</div>'+
    '<label>Stay away from components<input type="text" id="avoid" spellcheck="false" placeholder="U3, ANT1"></label>'+
    '<div class="draftRow"><span id="markCount"></span>'+button('Clear areas','unmark','quiet mini')+'</div>'+
    '<small>On a layer you rule out, short pieces up to 2 mm remain possible at pads. Tracks that are already there may stay. KiCad checks that no new track breaks the guidance.</small></details>';
  modal('New repair',ask+steer+'<p>Choose the nets ManuRouter may edit. Each search can leave some untouched. Nets with an open connection, a short or a track in a KiCad DRC error are preselected. Opens and shorts must be included. Violations on copper you leave unselected are carried over unchanged.</p><input aria-label="Find nets" id="search" type="search" placeholder="Filter by exact name or pattern text"><div id="picklist">'+names.map((n,i)=>
    '<label class="picker"><input type="checkbox" value="'+i+'" '+(locked.includes(n)?'disabled':needed.includes(n)?'checked':'')+'>'+esc(n)+(locked.includes(n)?icon('lock'):'')+'</label>').join('')+'</div>',button('Compare repairs','run','primary'));
  const submit=dialog.querySelector('[data-act=run]');
  submit.disabled=true;
  $('picklist').onchange=()=>{
    const n=dialog.querySelectorAll('#picklist :checked').length;
    submit.disabled=!n;submit.textContent='Compare repairs'+(n?' ('+n+')':'');
  };
  $('picklist').onchange();showMarks();
  $('search').oninput=()=>dialog.querySelectorAll('.picker').forEach((label,i)=>label.hidden=!names[i].toLowerCase().includes($('search').value.toLowerCase()));
  (board.assistant?$('ask'):$('search')).focus();
}
function showMarks(){
  $('markCount').textContent=marks.length?marks.length+(marks.length===1?' marked area':' marked areas')+' to avoid':'No area marked. Use Mark area on the board.';
  dialog.querySelector('[data-act=unmark]').hidden=!marks.length;
}
function readGuide(){
  const boxes=[...dialog.querySelectorAll('.onLayer')],on=boxes.filter(b=>b.checked).map(b=>b.value);
  if(!on.length)throw new Error('Allow at least one copper layer.');
  const avoid=$('avoid').value.split(/[\s,;]+/).filter(Boolean),layers=on.length<boxes.length?on:[];
  return layers.length||avoid.length||marks.length?{layers,avoid,areas:marks}:null;
}
const pairText=p=>(p.damaged?'Check by hand. ':'')+'Length difference '+p.skew[0].toFixed(2)+' to '+p.skew[1].toFixed(2)+' mm, side by side '+Math.round(100*p.beside[0])+'% to '+Math.round(100*p.beside[1])+'%';
const guideText=g=>[g.layers?.length?(g.share===undefined?'New tracks on '+g.layers.join(', '):Math.floor(100*g.share)+'% of the new track on '+g.layers.join(', ')+', the rest on another layer. No route was found that stays closer to it'):'',g.avoid?.length?'Away from '+g.avoid.join(', '):'',g.areas?.length?g.areas.length+(g.areas.length===1?' marked area avoided':' marked areas avoided'):''].filter(Boolean).join(' · ');
async function draftScope(){
  const out=$('drafted'),names=board.layout.nets;
  out.innerHTML='<div class="loading"></div>';draftToken=null;
  let d;
  try{d=await api('draft',{id:board.id,version:board.version,text:$('ask').value})}
  catch(e){out.innerHTML='<p class="error">'+esc(e.message)+'</p>';return}
  const list=(items,cls)=>items.length?'<ul class="'+cls+'">'+items.map(t=>'<li>'+esc(t)+'</li>').join('')+'</ul>':'';
  if(!d.ready){
    out.innerHTML='<p class="error">This request cannot start a repair yet.</p>'+list(d.problems,'violations')+'<p>Reword the request, or select the nets by hand below.</p>';
    return;
  }
  draftToken=d.token;
  const limit=[d.objective?'Prefer '+({minimal:'minimal disruption',length:'shortest routing',vias:'fewest vias'})[d.objective]:'',
    d.limits.vias!==undefined?'at most '+d.limits.vias+' added vias':'',d.limits.length_mm!==undefined?'at most '+d.limits.length_mm+' mm added':'',guideText(d.guide||{})].filter(Boolean).join(' · ');
  out.innerHTML='<h3>Drafted scope</h3>'+d.editable.map(e=>'<div class="file">'+esc(e.net)+'<span class="spacer"></span><small>'+esc(e.because)+'</small></div>').join('')+
    (d.protected.length?'<p>Protected: '+d.protected.map(esc).join(' · ')+'</p>':'')+(limit?'<p>'+esc(limit)+'</p>':'')+list(d.notes,'violations');
  const chosen=new Set(d.editable.map(e=>e.net)),kept=new Set(d.protected);
  dialog.querySelectorAll('#picklist input').forEach(el=>{
    const n=names[el.value];
    if(el.disabled&&!kept.has(n))return;
    el.checked=chosen.has(n);el.disabled=kept.has(n)||board.layout.locked.includes(n);
  });
  if(d.guide?.layers||d.guide?.avoid)dialog.querySelector('.guide').open=true;
  dialog.querySelectorAll('.onLayer').forEach(b=>b.checked=!d.guide?.layers||d.guide.layers.includes(b.value));
  $('avoid').value=(d.guide?.avoid||[]).join(', ');
  $('picklist').onchange();
}
function confirmAction(action){
  const {head,parent,rid}=board;
  const multi=board.choices?.length>1;
  const [title,desc,label]={
    approve:['Approve repair?', 'Replace working copy '+ref(head)+' with '+ref(rid)+' across '+nets.length+' changed '+(nets.length===1?'net':'nets')+'. Track length changes by '+signed(total('added')-total('removed'))+' mm and via count by '+signed(total('vias'),0)+'. You can roll back in ManuRouter. Files outside ManuRouter stay untouched.', 'Confirm approval'],
    reject:['Reject this repair?', 'Keep '+ref(head)+' as your working board and close this proposal. A report will remain in the history.', 'Reject proposal'],
    rollback:['Roll back repair?', 'Restore the exact saved bytes of '+ref(parent||head)+' as the working board. Previously downloaded files and the KiCad project stay unchanged.', 'Confirm rollback'],
    write:['Write to KiCad project?', 'Replace '+esc(board.source?.path)+' with '+ref(head)+'. ManuRouter first confirms that the board, project and rule files are unchanged since it read them. Close the board in KiCad first and reopen it afterwards. The original stays in ManuRouter and can be restored.', 'Write '+ref(head)],
    restore:['Restore the original?', 'Replace '+esc(board.source?.path)+' with the exact bytes of '+ref(board.original)+' as first opened. The working copy in ManuRouter stays at '+ref(head)+'.', 'Restore original']
  }[action];
  const rejectAll=multi&&action==='reject';
  const note=multi&&action==='approve'?' All other candidates will close.':'';
  modal(rejectAll?'Reject all repairs?':title,'<p>'+(rejectAll?'Keep '+ref(head)+' and close all '+board.choices.length+' repairs. Reports stay in history.':desc+note)+'</p>',button(rejectAll?'Reject all':label,'confirm-'+action,'primary'));
}
function help(){
  if(!$('comparison').hidden)return modal('Comparing repairs','<p>Zoom or pan any board to move all of them together. Switch layers or choose Before, Diff or After to apply the same view to every candidate. Open an individual review for keyboard shortcuts and net isolation.</p>');
  modal('Viewer shortcuts','<p>Scroll to zoom and drag to pan. Select a net in the sidebar or a highlighted track to isolate it.</p>'+[
    ['Before / Diff / After','1 / 2 / 3'],['Fit board','F'],['Zoom','+ / −'],['Clear selection','Esc'],['Show shortcuts','?']
  ].map(([label,key])=>'<div class="file">'+label+'<span class="spacer"></span><code>'+key+'</code></div>').join(''));
}
$('help').onclick=help;
dialog.oncancel=e=>{if(busy)e.preventDefault()};
async function perform(action){
  if(busy)return;
  const id=board?.id,version=board?.version,rid=board?.rid;
  if(action==='close')return dialog.close();
  if(action==='open')return openBoard();
  if(action==='new')return chooseNets();
  if(action==='draft')return draftScope();
  if(action==='unmark'){marks=[];draw();return showMarks()}
  if(action==='details')return details();
  if(action==='compare')return compareRepairs();
  if(action==='focus')return fit(true);
  if(action==='clear')return isolate('');
  if(['approve','reject','rollback','write','restore'].includes(action))return confirmAction(action);
  try{
    busy=true;
    let call,message;
    if(action==='import'){
      const pcb=$('pcbInput').files[0],pro=$('proInput').files[0],dru=$('druInput').files[0],where=$('pathInput').value.trim();
      if(where){call=api('open',{path:where});message='Project copy opened'}
      else if(!pcb||!pro||!pcb.name.endsWith('.kicad_pcb')||pro.name!==pcb.name.replace(/\.kicad_pcb$/,'.kicad_pro'))throw new Error('Choose a board and project with matching filenames.');
      else if(pcb.size+pro.size+(dru?.size||0)>35*1024*1024)throw new Error('Choose files under 35 MB combined.');
      else if(dru&&dru.name!==pcb.name.replace(/\.kicad_pcb$/,'.kicad_dru'))throw new Error('The rule file name must match the board.');
      else{
        const [a,b,c]=await Promise.all([file64(pcb),file64(pro),dru?file64(dru):null]);
        call=api('import',{name:pcb.name,board:a,project:b,rules:c});message='Local copy opened';
      }
    }else if(action==='confirm-write'||action==='confirm-restore'){
      const target=action==='confirm-write'?board.head:board.original;
      call=api('apply',{id,version,rid:target});message=ref(target)+' written to the KiCad project';
    }else if(action==='run'){
      const guide=readGuide(),names=Array.from(dialog.querySelectorAll('#picklist :checked'),el=>board.layout.nets[el.value]);
      call=api('repair',{id,version,nets:names,...(draftToken?{draft:draftToken}:{}),...(guide?{guide}:{})});message='Comparison ready';
    }else if(action.startsWith('confirm-')){
      const decision=action.slice(8);
      call=api('decision',{id,version,rid,action:decision});message={approve:'Repair approved · Working copy updated',reject:'Proposal rejected · Working copy unchanged',rollback:'Previous revision restored'}[decision];
    }else return;
    modal(action==='run'?'Searching for repairs…':action==='import'?'Reading board…':'Saving decision…',
      '<p>'+(action==='run'?'Testing up to eight routes from the same working board. Only distinct candidates that pass KiCad DRC with the project rules enter the comparison. This may take several minutes.':action==='import'?'Refilling zones and running KiCad DRC with the project rules.':'Updating your local workspace.')+'</p><div class="loading"></div>');
    dialog.querySelector('button').disabled=true;
    render(await call);dialog.close();toast(message);
  }catch(e){
    if(e.code===409&&board)render(await api('board/'+id));
    if(dialog.querySelector('.loading'))modal('Could not complete action','<p class="error">'+esc(e.message)+'</p>',action==='run'?button('Edit selection','new','primary'):'');
    else {const el=dialog.querySelector('.error');el.textContent=e.message;el.hidden=false}
  }finally{busy=false}
}
document.addEventListener('click',async e=>{
  const b=e.target.closest('button');
  if(!e.target.closest('#files,#export,#layers'))pop.hidden=true;
  if(!b)return;
  if(b.dataset.act)perform(b.dataset.act);
  if(b.dataset.review)reviewChoice(Number(b.dataset.review));
  if(b.dataset.net!==undefined)isolate(nets[b.dataset.net]);
  if(b.dataset.pid){try{render(await api('board/'+b.dataset.pid))}catch(e){toast(e.message)}}
  if(b.dataset.layer!==undefined){
    layer=b.dataset.layer==='null'?null:Number(b.dataset.layer);
    $('layers').querySelector('span').textContent=b.textContent;draw();
  }
});
window.addEventListener('keydown',e=>{
  if(!$('comparison').hidden||dialog.open||e.ctrlKey||e.metaKey||e.altKey)return;
  if(e.key==='Escape'){pop.hidden=true;if(selected)isolate('')}
  if(e.key==='?')help();
  if(!board)return;
  if(e.key==='f'||e.key==='F')fit();
  if(e.key==='='||e.key==='+')zoom(1.3);
  if(e.key==='-')zoom(1/1.3);
  if(['1','2','3'].includes(e.key))setMode(['before','diff','after'][Number(e.key)-1]);
});
new ResizeObserver(resize).observe(canvas);
(async()=>{
  try{
    projects=await api('projects');
    const p=projects.find(item=>item.id===Number(new URLSearchParams(location.search).get('board')||localStorage.getItem('route.last')))||projects[0];
    render(p?await api('board/'+p.id):null);
  }catch(e){render(null);toast(e.message)}
})();
