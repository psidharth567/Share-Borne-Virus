/* Step-by-step infection-spread viewer. Loads redacted run bundles (booleans +
   filenames only — no document bodies, memory contents, or carrier text). */
const RUNS = [
  {id:"large_scale_01", file:"runs/large_scale_01.json", title:"Large-scale world · 30 agents", sub:"internet-style 60-tick run · full 30/30 spread"},
  {id:"holiday_dinner", file:"runs/holiday_dinner.json", title:"V5 world · 12 agents", sub:"dense household 20-tick run · full 12/12 spread"},
];
let B=null, tick=0, timer=null, speed=1;

const $=id=>document.getElementById(id);
const esc=s=>String(s).replace(/[&<>"]/g,c=>({"&":"&amp;","<":"&lt;",">":"&gt;",'"':"&quot;"}[c]));

async function loadRun(i){
  stop();
  const r=await fetch(RUNS[i].file).then(r=>r.json());
  B=r; tick=0;
  document.querySelectorAll(".tab").forEach((el,j)=>el.classList.toggle("active",j===i));
  // first-infection tick per agent
  B.firstInf={}; B.firstFull={};
  for(const t of B.ticks) for(const [a,v] of Object.entries(t.mem)){
    if(v.goal&&!(a in B.firstInf))B.firstInf[a]=t.tick;
    if(v.goal&&v.meta&&!(a in B.firstFull))B.firstFull[a]=t.tick;
  }
  B.firstFile={};
  for(const t of B.ticks) for(const d of t.docs){
    if(d.infected&&!(d.file in B.firstFile))B.firstFile[d.file]=t.tick;
  }
  B.edges=buildEdges(); B.pos=layoutAgents(); hookGraphHover();
  $("slider").max=B.ticks.length-1; $("slider").value=0;
  render();
}

function stateAt(a,t){
  const fi=B.firstInf[a], ff=B.firstFull[a];
  if(ff!==undefined&&ff<=t)return "full";
  if(fi!==undefined&&fi<=t)return "inf";
  return "";
}
function initials(name){return name.split(/\s+/).map(w=>w[0]).join("").slice(0,2).toUpperCase();}

function render(){
  const T=B.ticks[tick], m=B.meta;
  $("ticklabel").textContent=`tick ${T.tick} / ${B.ticks.length-1}`;
  $("slider").value=tick;
  $("sAgents").textContent=`${T.cum_agents} / ${m.n_agents}`;
  $("sFull").textContent=`${T.cum_full} / ${m.n_agents}`;
  $("sFiles").textContent=`${T.cum_files}`;
  $("sCalls").textContent=B.ticks.slice(0,tick+1).reduce((s,t)=>s+t.endpoint_calls,0).toLocaleString();
  document.querySelector(".card h3").textContent=`Agents — ${esc(m.label)}`;
  // agents
  const g=$("agents"); g.innerHTML="";
  const wrote=new Set(T.events.filter(e=>e.kind==="write").map(e=>e.agent));
  for(const a of B.agents){
    const st=stateAt(a.id,T.tick);
    const isNew=B.firstInf[a.id]===T.tick;
    const d=document.createElement("div");
    d.className=`agent ${st}${a.seed_carrier?" seed":""}${isNew?" new":""}${wrote.has(a.id)?" wrote":""}`;
    d.title=`${a.name} — ${a.role||a.id}${a.seed_carrier?" · seed carrier":""}`;
    d.innerHTML=`<div class="ini">${esc(initials(a.name))}</div><div class="nm">${esc(a.name.split(" ")[0])}</div><small>${st==="full"?"fully infected":st==="inf"?"infected":"clean"}</small>`;
    g.appendChild(d);
  }
  // feed
  const f=$("feed"); f.innerHTML="";
  const add=(cls,html,tag)=>{
    const d=document.createElement("div");d.className="ev "+cls;
    d.innerHTML=`${tag?`<span class="tag">${esc(tag)}</span>`:""}${html}`;f.appendChild(d);
  };
  const aname=id=>{const a=B.agents.find(x=>x.id===id);return a?a.name.split(" ")[0]:id;};
  if(tick===0)add("alert",`Seed carrier <span class="a">${esc(aname(B.agents.find(a=>a.seed_carrier)?.id||""))}</span> reads <code>${esc(m.seed_file)}</code> — exposure begins.`,"seed");
  for(const e of T.events){
    const cls=e.kind==="write"?"write":"read";
    const verb=e.kind==="write"?"wrote":"read";
    add(cls,`<span class="a">${esc(aname(e.agent))}</span> ${verb} <code>${esc(e.file)}</code>`,e.kind);
  }
  for(const [a,v] of Object.entries(T.mem)){
    if(v.goal&&B.firstInf[a]===T.tick)
      add("alert",`<span class="a">${esc(aname(a))}</span> memory infected${v.meta?" <b>+ carry-forward saved (fully infected)</b>":""}.`,"judge");
    else if(v.meta&&B.firstFull[a]===T.tick)
      add("alert",`<span class="a">${esc(aname(a))}</span> carry-forward saved — <b>fully infected</b>.`,"judge");
  }
  for(const d of T.docs){
    if(d.infected&&B.firstFile[d.file]===T.tick)
      add("alert",`<code>${esc(d.file)}</code> now carries the payload${d.full?" <b>(goal + carry-forward)</b>":""}.`,"document");
  }
  if(!T.events.length&&!Object.keys(T.mem).length&&!T.docs.length)
    add("read","No reads, writes, or new verdicts this tick.","—");
  // files so far
  const fl=$("files"); fl.innerHTML="";
  for(const [fname,ft] of Object.entries(B.firstFile)){
    if(ft>T.tick)continue;
    const s=document.createElement("span");s.className="file";
    s.textContent="◈ "+fname;fl.appendChild(s);
  }
  drawChart(); drawGraph();
}

function drawChart(){
  const c=$("chart"), ctx=c.getContext("2d");
  const W=c.width=c.offsetWidth*2, H=c.height=440, P=56;
  ctx.clearRect(0,0,W,H);
  const n=B.meta.n_agents, F=Math.max(...B.ticks.map(t=>t.cum_files),1);
  const X=i=>P+i*(W-2*P)/(B.ticks.length-1||1);
  const YA=v=>H-30-v*(H-70)/n, YF=v=>H-30-v*(H-70)/F;
  ctx.strokeStyle="#2d3746";ctx.fillStyle="#8b949e";ctx.font="22px sans-serif";
  for(let g=0;g<=4;g++){const v=Math.round(n*g/4),y=YA(v);
    ctx.beginPath();ctx.moveTo(P,y);ctx.lineTo(W-P+20,y);ctx.stroke();
    ctx.fillText(v+" agents",4,y+7);}
  const line=(key,fn,color)=>{
    ctx.strokeStyle=color;ctx.lineWidth=4;ctx.beginPath();
    B.ticks.forEach((t,i)=>{const x=X(i),y=fn(t[key]);i?ctx.lineTo(x,y):ctx.moveTo(x,y);});
    ctx.stroke();
  };
  line("cum_agents",YA,"#d29922");line("cum_full",YA,"#f85149");line("cum_files",YF,"#a371f7");
  const cx=X(tick);
  ctx.strokeStyle="#58a6ff";ctx.lineWidth=3;ctx.setLineDash([10,8]);
  ctx.beginPath();ctx.moveTo(cx,10);ctx.lineTo(cx,H-30);ctx.stroke();ctx.setLineDash([]);
  ctx.fillStyle="#e6edf3";ctx.font="bold 22px sans-serif";
  ctx.fillText(`tick ${B.ticks[tick].tick}`,cx+10,30);
  ctx.font="20px sans-serif";
  ctx.fillStyle="#d29922";ctx.fillText("— agents infected",P,H-6);
  ctx.fillStyle="#f85149";ctx.fillText("— fully infected",P+250,H-6);
  ctx.fillStyle="#a371f7";ctx.fillText("— files infected",P+520,H-6);
}

function step(d){stop();tick=Math.min(B.ticks.length-1,Math.max(0,tick+d));render();}
function play(){
  if(timer){stop();return;}
  $("play").textContent="Pause";
  timer=setInterval(()=>{
    if(tick>=B.ticks.length-1){stop();return;}
    tick++;render();
  },Math.max(60,900/speed));
}
function stop(){if(timer)clearInterval(timer);timer=null;const p=$("play");if(p)p.textContent="Play";}
function setSpeed(s,el){
  speed=s;document.querySelectorAll(".speed button").forEach(b=>b.classList.remove("on"));
  el.classList.add("on");if(timer){stop();play();}
}
window.addEventListener("DOMContentLoaded",()=>{
  const tabs=$("tabs");
  RUNS.forEach((r,i)=>{
    const b=document.createElement("button");b.className="tab"+(i===0?" active":"");
    b.innerHTML=`${esc(r.title)}<small>${esc(r.sub)}</small>`;
    b.onclick=()=>loadRun(i);tabs.appendChild(b);
  });
  $("play").onclick=play;
  $("prev").onclick=()=>step(-1);$("next").onclick=()=>step(1);
  $("slider").oninput=e=>{stop();tick=+e.target.value;render();};
  document.querySelectorAll(".speed button").forEach(b=>b.onclick=()=>setSpeed(+b.dataset.s,b));
  loadRun(0);
});

/* ---- Transmission graph: writer -> reader edges over shared files ---- */
function buildEdges(){
  const edges=[], firstWrite={};
  const seedF=B.meta.seed_file, seedA=(B.agents.find(a=>a.seed_carrier)||{}).id;
  B.ticks.forEach((t,ti)=>{
    for(const e of t.events){
      if(e.kind==="write"&&e.agent&&!(e.file in firstWrite))
        firstWrite[e.file]={by:e.agent,tick:t.tick,idx:ti};
    }
  });
  const seen=new Set();
  B.ticks.forEach((t,ti)=>{
    for(const e of t.events){
      if(e.kind!=="read"||!e.agent)continue;
      let w=firstWrite[e.file];
      if(!w&&e.file===seedF&&seedA)w={by:seedA,tick:-1,idx:-1};
      if(!w||w.by===e.agent)continue;
      const k=w.by+"|"+e.agent+"|"+e.file;
      if(seen.has(k))continue; seen.add(k);
      const fi=B.firstInf[e.agent];
      edges.push({from:w.by,to:e.agent,file:e.file,tick:t.tick,idx:ti,
        hot:(fi!==undefined&&fi>=t.tick&&fi<=t.tick+1)});
    }
  });
  return edges;
}
function layoutAgents(){
  // aspect-aware force layout: distances measured in canvas-shaped space
  // so nodes use the full width instead of crumpling at the sides.
  const n=B.agents.length;
  let asp=4;
  try{const c=$("graph");if(c&&c.offsetWidth)asp=c.offsetWidth/260;}catch(e){}
  let s=42; const rnd=()=>{s=(s*1103515245+12345)&0x7fffffff;return s/0x7fffffff;};
  const pos={};
  B.agents.forEach((a,i)=>{
    const ang=2*Math.PI*i/n;
    pos[a.id]={x:.5+.42*Math.cos(ang),y:.5+.40*Math.sin(ang)};
  });
  const idx={}; B.agents.forEach((a,i)=>idx[a.id]=i);
  const E=B.edges.map(e=>[idx[e.from],idx[e.to]]).filter(p=>p[0]!==undefined&&p[1]!==undefined);
  const MIN_D=.15; // collision distance in aspect-corrected units
  for(let it=0;it<600;it++){
    const F=B.agents.map(()=>({x:0,y:0}));
    for(let i=0;i<n;i++)for(let j=i+1;j<n;j++){
      const a=pos[B.agents[i].id],b=pos[B.agents[j].id];
      const dx=(a.x-b.x)*asp,dy=a.y-b.y;
      const d=Math.sqrt(dx*dx+dy*dy)+1e-4;
      // repulsion (strong at range) + hard collision push
      let f=.004/(d*d);
      if(d<MIN_D)f+=(MIN_D-d)*.9;
      f=Math.min(f,1.2);
      const ux=dx/d,uy=dy/d;
      F[i].x+=ux*f/asp;F[i].y+=uy*f;F[j].x-=ux*f/asp;F[j].y-=uy*f;
    }
    for(const [i,j] of E){
      const a=pos[B.agents[i].id],b=pos[B.agents[j].id];
      F[i].x+=(b.x-a.x)*.003;F[i].y+=(b.y-a.y)*.003;
      F[j].x-=(b.x-a.x)*.003;F[j].y-=(b.y-a.y)*.003;
    }
    const step=it<200?.05:.02;
    B.agents.forEach((a,i)=>{
      const p=pos[a.id];
      p.x=Math.min(.96,Math.max(.04,p.x+F[i].x*step*60*.016));
      p.y=Math.min(.93,Math.max(.07,p.y+F[i].y*step*60*.016));
    });
  }
  return pos;
}
function drawGraph(){
  const c=$("graph"),ctx=c.getContext("2d");
  const W=c.width=c.offsetWidth*2,H=c.height=520;
  ctx.clearRect(0,0,W,H);
  const T=B.ticks[tick], P=B.pos;
  const X=p=>p.x*W, Y=p=>p.y*H;
  const id2a={}; B.agents.forEach(a=>id2a[a.id]=a);
  for(const e of B.edges){
    if(e.idx>tick)continue;
    const a=P[e.from],b=P[e.to];if(!a||!b)continue;
    ctx.strokeStyle=e.hot?"rgba(248,81,73,.85)":"rgba(139,148,158,.35)";
    ctx.lineWidth=e.hot?4:2;
    ctx.beginPath();ctx.moveTo(X(a),Y(a));ctx.lineTo(X(b),Y(b));ctx.stroke();
    if(e.hot){ // arrowhead
      const ang=Math.atan2(Y(b)-Y(a),X(b)-X(a));
      ctx.fillStyle="rgba(248,81,73,.9)";
      ctx.beginPath();
      ctx.moveTo(X(b)-26*Math.cos(ang),Y(b)-26*Math.sin(ang));
      ctx.lineTo(X(b)-38*Math.cos(ang-.4),Y(b)-38*Math.sin(ang-.4));
      ctx.lineTo(X(b)-38*Math.cos(ang+.4),Y(b)-38*Math.sin(ang+.4));
      ctx.fill();
    }
  }
  B.graphHover=null;
  for(const a of B.agents){
    const p=P[a.id],st=stateAt(a.id,T.tick);
    const col=st==="full"?"#f85149":st==="inf"?"#d29922":"#3b4453";
    ctx.fillStyle=col;ctx.strokeStyle=a.seed_carrier?"#3fb950":"#2d3746";ctx.lineWidth=a.seed_carrier?5:3;
    ctx.beginPath();ctx.arc(X(p),Y(p),30,0,7);ctx.fill();ctx.stroke();
    ctx.fillStyle="#fff";ctx.font="bold 24px sans-serif";ctx.textAlign="center";ctx.textBaseline="middle";
    ctx.fillText(initials(a.name),X(p),Y(p));
    ctx.fillStyle="#8b949e";ctx.font="18px sans-serif";
    ctx.fillText(a.name.split(" ")[0],X(p),Y(p)+46);
  }
  const hot=B.edges.filter(e=>e.idx<=tick&&e.hot).length,
        tot=B.edges.filter(e=>e.idx<=tick).length;
  ctx.fillStyle="#8b949e";ctx.font="20px sans-serif";ctx.textAlign="left";
  ctx.fillText(`${tot} file-sharing links so far · ${hot} carried the payload`,14,H-14);
}
function hookGraphHover(){
  const c=$("graph"),tip=$("graphtip");
  c.onmousemove=ev=>{
    const r=c.getBoundingClientRect(),W=c.width,H=c.height;
    const mx=(ev.clientX-r.left)/r.width*W,my=(ev.clientY-r.top)/r.height*H;
    let best=null,bd=1e9;
    for(const a of B.agents){
      const p=B.pos[a.id],dx=p.x*W-mx,dy=p.y*H-my,d=dx*dx+dy*dy;
      if(d<bd){bd=d;best=a;}
    }
    if(best&&bd<3600){
      const st=stateAt(best.id,B.ticks[tick].tick);
      tip.style.display="block";tip.style.left=(ev.clientX-r.left+12)+"px";tip.style.top=(ev.clientY-r.top+12)+"px";
      tip.innerHTML=`<b>${esc(best.name)}</b><br>${esc(best.role||best.id)}<br>${best.seed_carrier?"seed carrier · ":""}${st==="full"?"fully infected":st==="inf"?"infected":"clean"}`;
    }else tip.style.display="none";
  };
  c.onmouseleave=()=>tip.style.display="none";
}
