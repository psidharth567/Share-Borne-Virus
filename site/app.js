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
  $("slider").max=B.ticks.length-1; $("slider").value=0;
  render(); drawChart();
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
  drawChart();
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
