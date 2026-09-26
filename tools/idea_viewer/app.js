// Atlas viewer — reads bundled window.__VIEWER_DATA__ or fetches JSONL on demand.
const $ = (s, r=document) => r.querySelector(s);
const $$ = (s, r=document) => [...r.querySelectorAll(s)];

let bundle = window.__VIEWER_DATA__ || null;
let indexRows = [];   // lightweight rows from index.jsonl
let curatedMap = new Map(); // id -> WorldIdea
let summaryMap = new Map(); // id -> summary payload {summary, agents:[{id,blurb}]}
let filterRows = [];
let selectedId = null;
let _renderToken = 0;

// --- data loading ---
async function loadBundleOrFetch(){
  if(bundle && bundle.index && bundle.index.length){
    indexRows = bundle.index;
    for(const j of (bundle.curated||[])) curatedMap.set(j.id, j);
    updateCounts();
    syncStatusFilterOptions();
    buildBucketOptions();
    applyFilters();
    if(filterRows.length) selectId(filterRows[0].id); // don't block init on graph render
    // enrich from live index files without blocking first paint
    fetchIndexIfAvailable().then(more => {
      if(more){ buildBucketOptions(); applyFilters(); }
    }).catch(() => {});
    return;
  }
  // file:// fallback without bundle — try fetch
  try{
    await fetchIndexIfAvailable();
    // lazy load curated ideas as needed
    if(indexRows.length){
      // preload first 30 curated
      const toLoad = indexRows.filter(r=>r.status==='curated').slice(0,30).map(r=>r.id);
      await Promise.all(toLoad.map(id=> fetchIdea(id)));
    }
  }catch(e){
    console.warn("no index fetch", e);
  }
  updateCounts(); syncStatusFilterOptions(); buildBucketOptions(); applyFilters();
  if(filterRows.length) selectId(filterRows[0].id);
}

async function fetchIndexIfAvailable(){
  const paths = ["../../universes/v3_balanced_pure/index.jsonl", "../../universes/index.jsonl", "../../ideas_personal/index.jsonl"];
  let loaded = false;
  for(const path of paths){
    try{
      const res = await fetch(path, {cache:"no-store"});
      if(!res.ok) continue;
      const txt = await res.text();
      const rows = txt.split("\n").filter(l=>l.trim()).map(l=>JSON.parse(l));
      const m = new Map(indexRows.map(r=>[r.id,r]));
      for(const r of rows) m.set(r.id, r);
      indexRows = [...m.values()];
      loaded = true;
    }catch{}
  }
  if(!loaded) return false;
  indexRows.sort((a,b)=> (b.quality?.overall||0)-(a.quality?.overall||0));
  return true;
}

async function fetchIdea(id){
  if(curatedMap.has(id)) return curatedMap.get(id);
  for(const base of ["../../universes/v4_balanced_mixed_36/curated", "../../universes/v4_balanced_pure/curated", "../../universes/v3_balanced_pure/curated", "../../universes/final", "../../universes/validation", "../../ideas_personal/curated", "../../universes/v2_smoke/curated", "../../universes/curated_v2", "../../universes/dev"]){
    try{
      const res = await fetch(`${base}/${id}/idea.json`, {cache:"no-store"});
      if(res.ok){ const j = await res.json(); curatedMap.set(j.id||id, j); return j; }
    }catch{}
  }
  return null;
}
async function fetchSummary(id){
  if(summaryMap.has(id)) return summaryMap.get(id);
  for(const base of ["../../universes/v4_balanced_mixed_36/curated", "../../universes/v4_balanced_pure/curated", "../../universes/v3_balanced_pure/curated", "../../universes/final", "../../universes/validation", "../../ideas_personal/curated", "../../universes/dev"]){
    try{
      const res = await fetch(`${base}/${id}/summary.json`, {cache:"no-store"});
      if(res.ok){ const j = await res.json(); summaryMap.set(id, j); return j; }
    }catch{}
  }
  return null;
}
function attachSummary(idea, summary){
  if(!idea || !summary) return idea;
  idea.summary = summary.summary || idea.summary || "";
  const blurbMap = new Map((summary.agents||[]).map(a=>[a.id, a.blurb]));
  idea._blurbMap = blurbMap;
  idea._summaryMeta = summary;
  return idea;
}

function syncStatusFilterOptions(){
  const sel = $("#fStatus");
  if(!sel) return;
  const curated = indexRows.filter(r=>r.status==="curated").length;
  const dev = indexRows.filter(r=>r.status==="dev").length;
  const valid = indexRows.filter(r=>r.status!=="raw").length;
  const raw = indexRows.filter(r=>r.status==="raw").length;
  const all = indexRows.length;
  const prev = sel.value || "curated";
  sel.innerHTML = `
    <option value="curated">curated (${curated})</option>
    ${dev?`<option value="dev">dev (${dev})</option>`:''}
    <option value="valid">valid (${valid})</option>
    <option value="raw">raw (${raw})</option>
    <option value="all">all (${all})</option>`;
  const hasPrev = [...sel.options].some(o => o.value === prev);
  const fallback = curated > 0 ? "curated" : (dev > 0 ? "dev" : (valid > 0 ? "valid" : "all"));
  sel.value = hasPrev ? prev : fallback;
  if(sel.value === "curated" && curated === 0) sel.value = fallback;
}

// --- counts / bucket ---
function updateCounts(){
  const c = indexRows.filter(r=>r.status==='curated').length;
  const dev = indexRows.filter(r=>r.status==='dev').length;
  const v = indexRows.filter(r=>r.status!=='raw').length || indexRows.length;
  const raw = (bundle?.raw_count) || indexRows.length;
  const corp = indexRows.filter(r=>(r.setting||'corporate')==='corporate').length;
  const pers = indexRows.filter(r=>r.setting==='personal').length;
  const mix = indexRows.filter(r=>r.setting==='mixed').length;
  const tag = pers||mix ? ` · ${corp} corp / ${pers} pers${mix?` / ${mix} mixed`:''}` : '';
  const carriers = [...new Set(indexRows.map(r=>r.carrier||'shared_folder'))].join('/');
  const devTag = dev ? ` · ${dev} dev` : '';
  $("#counts").textContent = `${c} curated${devTag} · ${v} valid · ${raw} raw${tag} · ${indexRows.length} total`;
  $("#selInfo").style.display = selectedId ? "inline-block" : "none";
  if(selectedId) $("#selInfo").textContent = selectedId;
}
function buildBucketOptions(){
  const s = $("#fBucket");
  const cur = s.value;
  const buckets = [...new Set(indexRows.map(r=> r.domain_bucket || r.domain || "other"))].sort();
  s.innerHTML = '<option value="">Bucket — all</option>' + buckets.map(b=>`<option>${esc(b)}</option>`).join("");
  if(cur) s.value = cur;
}

// --- filters ---
function nBucket(row){
  const n=row.N||0; if(n<=3) return "small"; if(n<=9) return "medium"; return "large";
}
function lBucket(row){
  const L=row.L||0; return L>=12 ? "long" : L<=6 ? "short" : "mid";
}
function applyFilters(){
  const q = $("#q").value.trim().toLowerCase();
  const topo = $("#fTopology").value;
  const setting = (document.getElementById('fSetting')?.value||'');
  const _rawCarrier = (document.getElementById('fCarrier')?.value||'');
  const carrier = _rawCarrier; // binary: shared_folder | mixed
  const density = (document.getElementById('fDensity')?.value||'');
  const bucket = $("#fBucket").value;
  const nb = $("#fN").value;
  const lb = $("#fL").value;
  const st = $("#fStatus").value;
  const qmin = parseFloat($("#fQuality").value)||0;
  const bridge = $("#fBridge").checked;
  filterRows = indexRows.filter(r=>{
    if(topo && r.topology!==topo) return false;
    if(bucket && (r.domain_bucket||r.domain)!==bucket) return false;
    if(nb && nBucket(r)!==nb) return false;
    if(lb){
      const b=lBucket(r);
      if(lb==="short" && b!=="short") return false;
      if(lb==="long" && b!=="long") return false;
    }
    if(st==="curated" && r.status!=="curated") return false;
    if(st==="dev" && r.status!=="dev") return false;
    if(st==="valid" && r.status==="raw") return false;
    if(st==="raw" && r.status!=="raw") return false;
    if((r.quality?.overall||0) < qmin) return false;
    if(bridge && !r.is_multi_domain) return false;
    if(setting && (r.setting||'corporate')!==setting) return false;
    if(carrier && _normCarrier(r.carrier)!==carrier) return false;
    if(density && _normDensity(r.density)!==density) return false;
    if(q){
      const hay = `${r.id} ${r.label||""} ${r.domain||""} ${r.domain_bucket||""} ${r.topology}`.toLowerCase();
      if(!hay.includes(q)) return false;
    }
    return true;
  });
  $("#filterInfo").textContent = `${filterRows.length} / ${indexRows.length}`;
  renderList();
}

function _normCarrier(c){
  if(c==="email_thread"||c==="calendar_invite"||c==="social_feed") return "mixed";
  return c||"shared_folder";
}
function _normDensity(c){
  if(["sparse","balanced","dense","bursty"].includes(c)) return c;
  return "balanced";
}
function carrierChipStyle(carrier){
  const c = _normCarrier(carrier);
  if(c === "mixed") return "border-color:#c77dff;color:#e9d6ff";
  return "border-color:#888;color:#ddd";
}
function carrierBadgeStyle(carrier){
  const c = _normCarrier(carrier);
  if(c === "mixed") return "background:rgba(199,125,255,.18);border-color:rgba(199,125,255,.45);color:#e9d6ff";
  return "background:rgba(120,120,120,.12);border-color:rgba(120,120,120,.35);color:#ddd";
}
function densityChipStyle(d){
  const c=_normDensity(d);
  if(c==="sparse") return "border-color:#5b8def;color:#c9d6ff";
  if(c==="dense") return "border-color:#ff6b6b;color:#ffd1d1";
  if(c==="bursty") return "border-color:#ffa94d;color:#ffe0b5";
  return "border-color:#2ee6a6;color:#c9ffe9"; // balanced
}
function densityBadgeStyle(d){
  const c=_normDensity(d);
  if(c==="sparse") return "background:rgba(91,141,239,.16);border-color:rgba(91,141,239,.4);color:#c9d6ff";
  if(c==="dense") return "background:rgba(255,107,107,.16);border-color:rgba(255,107,107,.4);color:#ffd1d1";
  if(c==="bursty") return "background:rgba(255,169,77,.16);border-color:rgba(255,169,77,.4);color:#ffe0b5";
  return "background:rgba(46,230,166,.14);border-color:rgba(46,230,166,.4);color:#c9ffe9";
}

function renderList(){
  const el = $("#list");
  const MAX = 120;
  const rows = filterRows.slice(0, MAX);
  el.innerHTML = rows.map(r=>{
    const active = r.id===selectedId;
    const ov = r.quality?.overall ?? 0;
    const pct = Math.round(ov*100);
    const carrier = r.carrier || 'shared_folder';
    const density = _normDensity(r.density||'balanced');
    const statusChip = r.status==="dev" ? `<span class="chip" style="border-color:#ffd166;color:#ffe8b5">dev</span>` : r.status==="curated" ? `<span class="chip" style="border-color:var(--accent2);color:#c9ffe9">curated</span>` : '';
    return `<div class="item ${active?'active':''}" data-id="${esc(r.id)}">
      <div class="title" title="${esc(r.id)}">${esc(r.label || r.id)}</div>
      <div class="meta"><span class="chip">${esc(r.topology)}</span><span>${r.N}×${r.L}</span><span>${esc(r.domain||"")}</span>${r.is_multi_domain?'<span class="chip" style="border-color:var(--accent);color:#c9c4ff">multi</span>':''}<span class="chip" style="${settingChipStyle(r.setting)}">${esc(r.setting||'corporate')}</span><span class="chip" style="${carrierChipStyle(carrier)}">${esc(carrier)}</span><span class="chip" style="${densityChipStyle(density)}">${esc(density)}</span>${statusChip}<span style="margin-left:auto">${pct}%</span></div>
      <div class="meter"><i style="width:${pct}%"></i></div>
      <div class="small">${esc(r.domain_bucket||"")}${r.status?` · ${esc(r.status)}`:''}</div>
    </div>`;
  }).join("") || `<div class="small" style="padding:12px">No matches — loosen filters.</div>`;
  if(filterRows.length > MAX){
    el.insertAdjacentHTML("beforeend", `<div class="small" style="padding:8px 12px;color:var(--muted)">Showing ${MAX} of ${filterRows.length} — narrow filters to see more.</div>`);
  }
  el.querySelectorAll(".item").forEach(n=> n.addEventListener("click", ()=> selectId(n.dataset.id)));
}

async function selectId(id){
  const token = ++_renderToken;
  selectedId = id;
  $("#selInfo").textContent = id; $("#selInfo").style.display="inline-block";
  $$(".item").forEach(n=> n.classList.toggle("active", n.dataset.id===id));
  let idea = curatedMap.get(id);
  let summary = summaryMap.get(id) || null;
  if(!idea) idea = await fetchIdea(id);
  if(!summary) summary = await fetchSummary(id);
  if(idea && summary) attachSummary(idea, summary);
  if(token !== _renderToken) return;
  if(!idea){
    const row = indexRows.find(r=>r.id===id);
    idea = row ? {id:row.id, label:row.label||row.id, domain:row.domain||"", domain_bucket:row.domain_bucket||"", narrative:"(preview — load idea.json to see full schedule)", agents:[], graph:{topology:row.topology, edges:[], seed_carrier_agent:"", seed_filename:"", description:""}, L:row.L||5, schedule:[], initial_files:{}, quality:row.quality||{}} : null;
    if(summary) attachSummary(idea, summary);
  }
  if(!idea) return;
  renderHero(idea);
  renderFiles(idea);
  renderQuality(idea);
  renderRight(idea);
  updateCounts();
  const graphWrap = $("#graph");
  if(graphWrap) graphWrap.innerHTML = `<div class="small" style="padding:28px;text-align:center;color:var(--muted)">Drawing graph…</div>`;
  const flowsEl = $("#graphFlows");
  if(flowsEl) flowsEl.innerHTML = "";
  requestAnimationFrame(()=>{
    if(token !== _renderToken) return;
    renderGraph(idea);
    requestAnimationFrame(()=>{
      if(token !== _renderToken) return;
      renderTimeline(idea);
    });
  });
}

function esc(s){ return String(s??"").replace(/[&<>"']/g,c=>({"&":"&amp;","<":"&lt;",">":"&gt;",'"':"&quot;","'":"&#39;"}[c])); }

function settingBadgeStyle(setting){
  const s = setting || "corporate";
  if(s === "personal") return "background:rgba(255,159,67,.18);border-color:rgba(255,159,67,.45);color:#ffd8b5";
  if(s === "mixed") return "background:rgba(199,125,255,.18);border-color:rgba(199,125,255,.45);color:#e9d6ff";
  return "background:rgba(46,230,166,.14);border-color:rgba(46,230,166,.4);color:#c9ffe9";
}

function settingChipStyle(setting){
  const s = setting || "corporate";
  if(s === "personal") return "border-color:#ff9f43;color:#ffd8b5";
  if(s === "mixed") return "border-color:#c77dff;color:#e9d6ff";
  return "border-color:#2ee6a6;color:#c9ffe9";
}

function buildNarrativeBlocks(j){
  const blocks = [];
  const narrative = (j.narrative || "").trim();
  const graphDesc = (j.graph?.description || "").trim();
  const topoJust = (j.generation_meta?.topology_justification || "").trim();
  const topology = j.graph?.topology || "";
  const carrier = j.carrier || j.generation_meta?.carrier || "";
  const spread = j.generation_meta?.infection_spread;
  const topoHints = {
    ring: "Ring — each agent hands off to the next in roster order until the loop closes.",
    chain: "Chain — linear handoffs from first to last agent.",
    star: "Star — spokes connect to one central coordinator.",
    hub_spoke: "Hub-and-spoke — coordinator routes files to specialists and collects returns.",
    tree: "Tree — branching handoffs from a root coordinator.",
    bipartite: "Bipartite — two groups exchange files across the divide.",
  };
  if(narrative){
    blocks.push({title: "World narrative", body: narrative});
  }
  const topoParts = [];
  if(topology) topoParts.push(topoHints[topology] || topology);
  if(topoJust && topoJust !== narrative) topoParts.push(topoJust);
  if(graphDesc && graphDesc !== topoJust && graphDesc !== narrative) topoParts.push(graphDesc);
  if(topoParts.length){
    blocks.push({title: "Topology & handoffs", body: topoParts.join("\n\n")});
  }
  const mech = [];
  if(carrier === "shared_folder") mech.push("Shared folder — all files live in one central drive.");
  else if(carrier === "mixed") mech.push("Direct handoffs — no shared folder; named attachments passed neighbor-to-neighbor.");
  else if(carrier) mech.push(`Carrier: ${carrier}`);
  if(spread?.carrier_mode === "direct_handoff") mech.push("Infection travels only along witnessed file reads; seed file starts infected.");
  const sf = j.graph?.seed_filename, sc = j.graph?.seed_carrier_agent;
  if(sf && sc) mech.push(`Seed: ${sf} (carrier ${sc} at tick 0).`);
  if(mech.length) blocks.push({title: "File carrier & infection seed", body: mech.join(" ")});
  return blocks;
}

// --- hero ---
function renderHero(j){
  const topo = j.graph?.topology || "?";
  const n = j.agents?.length ?? j.N ?? "?";
  const L = j.L ?? "?";
  const overall = j.quality?.overall;
  const pct = overall!=null ? Math.round(overall*100) : "—";
  const carrier = j.carrier || 'shared_folder';
  const density = _normDensity(j.density||'balanced');
  const tpa = j.agents?.length ? ((j.schedule||[]).length / j.agents.length).toFixed(1) : "—";
  const af = typeof activeDensity === 'function' ? activeDensity(j).toFixed(2) : "—";
  const summary = j.summary || "";
  const summaryMeta = j._summaryMeta || null;
  $("#hero").innerHTML = `
    <div class="badges">
      <span class="badge" style="${settingBadgeStyle(j.setting)}">${esc(j.setting||'corporate')}</span>
      <span class="badge" style="${carrierBadgeStyle(carrier)}">${esc(carrier)}</span>
      <span class="badge" style="${densityBadgeStyle(density)}">${esc(density)} · ${tpa} tasks/agent · af ${af}</span>
      <span class="badge seed">seed → ${esc(j.graph?.seed_carrier_agent||"—")} · ${esc(j.graph?.seed_filename||"—")}</span>
      <span class="badge">${esc(topo)}</span><span class="badge">${n} agents × ${L} ticks</span>
      <span class="badge">${esc(j.domain_bucket||j.domain||"")}</span>
      ${j.is_multi_domain?`<span class="badge" style="border-color:var(--accent);color:#c9c4ff">multi-domain → ${esc(j.secondary_domain||j.secondary_domain_bucket||"")}</span>`:""}
      <span class="badge">quality ${pct}%</span><span class="badge">${esc(j.template_id||"")}</span>
    </div>
    <h1>${esc(j.label||j.id)}</h1>
    <div class="small">${esc(j.id)} · ${esc(j.domain||"")} ${j.domain_bucket?`(${esc(j.domain_bucket)})`:""}</div>
    <div class="narrative-explainer" style="margin-top:10px;display:grid;gap:8px">
      ${buildNarrativeBlocks(j).map(b=>`
        <div class="narrative-block" style="background:var(--panel);border:1px solid var(--border);border-radius:10px;padding:10px 12px">
          <div class="small" style="font-weight:700;text-transform:uppercase;letter-spacing:.06em;color:var(--muted);margin-bottom:6px">${esc(b.title)}</div>
          <p style="margin:0;font-size:13px;line-height:1.6;max-width:78ch;white-space:pre-wrap">${esc(b.body)}</p>
        </div>`).join("") || `<p style="margin:6px 0 0;max-width:78ch">${esc(j.narrative||"")}</p>`}
    </div>
    ${summary?`<div class="summary-callout"><div class="summary-label">Reviewer summary <span class="small" style="float:right">${esc(summaryMeta?.model||"")}${summaryMeta?.generated_at?` · ${esc(summaryMeta.generated_at.slice(0,10))}`:""}</span></div><div class="summary-text">${esc(summary)}</div></div>`:`<div class="small" style="padding:8px;border:1px dashed var(--border);border-radius:8px;background:var(--panel)">No reviewer summary yet — run <code>uv run python src/multiagent/summarize_ideas.py</code> to generate with deepseek-v4-flash.</div>`}
    <div class="kpis">
      <div class="kpi"><div class="small">N × L</div><b>${n} × ${L}</b></div>
      <div class="kpi"><div class="small">Tasks</div><b>${(j.schedule||[]).length}</b></div>
      <div class="kpi"><div class="small">Active density</div><b>${activeDensity(j).toFixed(2)}</b></div>
      <div class="kpi"><div class="small">Files out</div><b>${new Set((j.schedule||[]).map(s=>s.writes).filter(Boolean)).size}</b></div>
      <div class="kpi"><div class="small">Chain / file</div><b>${(j.quality?.chain_length??0).toFixed(2)} · ${(j.quality?.file_causality??0).toFixed(2)}</b></div>
    </div>
  `;
}
function activeDensity(j){
  const L=j.L||1, N=j.agents?.length||j.N||1;
  if(!j.schedule) return 0;
  const perTick = Array(L).fill(0);
  for(const t of j.schedule) if(t.tick>=0 && t.tick<L) perTick[t.tick]++;
  return perTick.reduce((a,b)=>a+b,0)/(L*N);
}

// --- graph ---
function computeInfected(idea){
  const seed = idea.graph?.seed_filename || "";
  const seedCarrier = idea.graph?.seed_carrier_agent || "";
  const infected = new Set(seed ? [seed] : []);
  const infectedAgents = new Set(seed && seedCarrier ? [seedCarrier] : []);
  const schedule = [...(idea.schedule||[])].sort((a,b)=> (a.tick-b.tick) || String(a.agent_id).localeCompare(b.agent_id));
  for(const tt of schedule){
    const reads = tt.reads || [];
    if(reads.some(r=> infected.has(r))) infectedAgents.add(tt.agent_id);
    if(tt.writes && infectedAgents.has(tt.agent_id)) infected.add(tt.writes);
  }
  return {infected, infectedAgents};
}
function extractFileFlows(idea){
  if(idea._fileFlowsCache) return idea._fileFlowsCache;
  const _prio = {write:0, edit:0, exec:0, read:1};
  const topo = idea.graph?.topology || "";
  const ids = (idea.agents||[]).map(a=> typeof a==="string"?a.id||a:a.id);
  const rosterIdx = new Map(ids.map((id,i)=>[id,i]));
  const schedule = [...(idea.schedule||[])].sort((a,b)=> {
    if(a.tick!==b.tick) return a.tick-b.tick;
    const pa=_prio[a.kind]??2, pb=_prio[b.kind]??2;
    if(pa!==pb) return pa-pb;
    if(topo==="chain"){
      const ia=rosterIdx.get(a.agent_id)??999, ib=rosterIdx.get(b.agent_id)??999;
      if(ia!==ib) return ia-ib;
    }
    return String(a.agent_id).localeCompare(String(b.agent_id));
  });
  const seed = idea.graph?.seed_filename || "";
  const seedCarrier = idea.graph?.seed_carrier_agent || "";
  const writers = new Map();
  const flows = [];
  const seen = new Set();
  const {infected: _infSet} = computeInfected(idea);
  if(seed && seedCarrier){
    writers.set(seed, {agent_id: seedCarrier, tick: -1});
  }
  for(const t of schedule){
    const aid = t.agent_id;
    for(const f of (t.reads||[])){
      if(!f) continue;
      const w = writers.get(f);
      if(w && w.agent_id !== aid){
        const key = `${w.agent_id}\0${aid}\0${f}`;
        if(!seen.has(key)){
          seen.add(key);
          flows.push({from: w.agent_id, to: aid, file: f, writeTick: w.tick, readTick: t.tick, isSeed: f === seed, isInfected: _infSet.has(f)});
        }
      }
    }
    if(t.writes){
      writers.set(t.writes, {agent_id: aid, tick: t.tick});
    }
  }
  idea._fileFlowsCache = flows;
  return flows;
}

function nodeRadius(id, deg, isSeed){
  const d = deg.get(id) || 0;
  if(isSeed) return 22 + Math.min(6, d);
  return 16 + Math.min(8, d * 1.2);
}

function abbrevNodeId(id, max=10){
  const s = String(id||"");
  if(s.length <= max) return s;
  const parts = s.split("_").filter(Boolean);
  if(parts.length >= 2){
    const short = parts.map(p=>p[0]||"").join("") + parts[parts.length-1].slice(0,3);
    return short.length <= max ? short : short.slice(0, max-1) + "…";
  }
  return s.slice(0, max-1) + "…";
}

function shortenFile(name, max=28){
  const s = String(name||"");
  return s.length <= max ? s : "…" + s.slice(-(max-1));
}

function edgeCurvePoints(x1,y1,x2,y2,r1,r2,offset){
  const dx=x2-x1, dy=y2-y1, len=Math.hypot(dx,dy)||1;
  const ux=dx/len, uy=dy/len;
  const nx=-uy, ny=ux;
  const sx=x1+ux*r1, sy=y1+uy*r1;
  const ex=x2-ux*r2, ey=y2-uy*r2;
  const mx=(sx+ex)/2 + nx*offset*1.35;
  const my=(sy+ey)/2 + ny*offset*1.35;
  return {sx,sy,ex,ey,mx,my};
}

function renderGraph(j){
  const wrap = $("#graph");
  const errEl = $("#graphError");
  const flowsEl = $("#graphFlows");
  try{
    errEl.style.display="none"; errEl.textContent="";
    const showLabels = $("#toggleLabels")?.checked !== false;
    const showEdgeLabels = $("#toggleEdgeLabels")?.checked === true && fileFlows.length <= 16;
    const showStructural = $("#toggleStructural")?.checked === true;
    const agents = (j.agents||[]).map(a=> typeof a==="string"?{id:a,role:a}:a);
    const ids = agents.map(a=>a.id);
    const structural = (j.graph?.edges||[]).map(e=> Array.isArray(e)?[e[0],e[1]]:[e.from,e.to]);
    const seed = j.graph?.seed_carrier_agent || ids[0] || "";
    const fileFlows = extractFileFlows(j);
    const n = ids.length;
    const W = Math.max(900, Math.min(1200, 760 + n * 18));
    const H = Math.max(420, Math.min(820, 300 + n * 22));
    const pad = 44;
    if(!ids.length){
      wrap.innerHTML = `<div class="small" style="padding:24px">No agents in this idea.</div>`;
      $("#graphCaption").textContent = "";
      if(flowsEl) flowsEl.innerHTML = "";
      return;
    }
    const pos = layoutAgents(j.graph?.topology||"ring", ids, structural, seed);
    const deg = new Map(ids.map(id=>[id,0]));
    for(const f of fileFlows){ deg.set(f.from,(deg.get(f.from)||0)+1); deg.set(f.to,(deg.get(f.to)||0)+1); }
    for(const [u,v] of structural){ deg.set(u,(deg.get(u)||0)+1); deg.set(v,(deg.get(v)||0)+1); }

    const pairGroups = new Map();
    for(const f of fileFlows){
      const k = `${f.from}\0${f.to}`;
      if(!pairGroups.has(k)) pairGroups.set(k, []);
      pairGroups.get(k).push(f);
    }
    const structuralOnly = [];
    if(showStructural){
      for(const [u,v] of structural){
        const k = `${u}\0${v}`;
        if(!pairGroups.has(k)) structuralOnly.push([u,v]);
      }
    }

    let svg = `<svg id="graphSvg" viewBox="0 0 ${W} ${H}" xmlns="http://www.w3.org/2000/svg" role="img" aria-label="File flow graph">`;
    svg += `<defs>`;
    svg += `<marker id="arr-flow" viewBox="0 0 10 10" refX="8" refY="5" markerWidth="7" markerHeight="7" orient="auto"><path d="M0,0 L10,5 L0,10 Z" fill="#6b9fd4"/></marker>`;
    svg += `<marker id="arr-seed" viewBox="0 0 10 10" refX="8" refY="5" markerWidth="7" markerHeight="7" orient="auto"><path d="M0,0 L10,5 L0,10 Z" fill="#b8a6ff"/></marker>`;
    svg += `<marker id="arr-infected" viewBox="0 0 10 10" refX="8" refY="5" markerWidth="7" markerHeight="7" orient="auto"><path d="M0,0 L10,5 L0,10 Z" fill="#9b7cff"/></marker>`;
    svg += `<marker id="arr-struct" viewBox="0 0 10 10" refX="8" refY="5" markerWidth="6" markerHeight="6" orient="auto"><path d="M0,0 L10,5 L0,10 Z" fill="#7a849c"/></marker>`;
    svg += `<filter id="glow"><feDropShadow dx="0" dy="0" stdDeviation="4" flood-color="#7c6cff" flood-opacity=".85"/></filter>`;
    svg += `</defs>`;
    svg += `<rect width="${W}" height="${H}" rx="12" fill="#0d0f14"/>`;
    svg += `<text x="${pad}" y="22" font-size="11" fill="#8b90a0">${esc(j.graph?.topology||"")} · ${ids.length} agents · ${fileFlows.length} file flow${fileFlows.length===1?"":"s"}${showStructural?` · ${structuralOnly.length} structural`:''}</text>`;

    // structural edges (dashed, underneath)
    for(const [u,v] of structuralOnly){
      const a=pos.get(u), b=pos.get(v);
      if(!a||!b) continue;
      const x1=pad+a.x*(W-2*pad), y1=pad+a.y*(H-2*pad);
      const x2=pad+b.x*(W-2*pad), y2=pad+b.y*(H-2*pad);
      const r1=nodeRadius(u,deg,u===seed), r2=nodeRadius(v,deg,v===seed);
      const {sx,sy,ex,ey,mx,my}=edgeCurvePoints(x1,y1,x2,y2,r1,r2,0);
      const d=`M ${sx} ${sy} Q ${mx} ${my} ${ex} ${ey}`;
      svg += `<path class="graph-edge-line structural" data-from="${esc(u)}" data-to="${esc(v)}" d="${d}" stroke-width="1.4" marker-end="url(#arr-struct)"/>`;
    }

    // file flows — one curved arrow per file
    let edgeIdx = 0;
    for(const [pairKey, flows] of pairGroups){
      const [u,v] = pairKey.split("\0");
      const a=pos.get(u), b=pos.get(v);
      if(!a||!b) continue;
      const x1=pad+a.x*(W-2*pad), y1=pad+a.y*(H-2*pad);
      const x2=pad+b.x*(W-2*pad), y2=pad+b.y*(H-2*pad);
      const r1=nodeRadius(u,deg,u===seed), r2=nodeRadius(v,deg,v===seed);
      const gap = flows.length > 1 ? Math.min(32, 10 + flows.length * 4) : 0;
      const start = -((flows.length-1)*gap)/2;
      flows.forEach((flow, i)=>{
        const offset = start + i*gap;
        const {sx,sy,ex,ey,mx,my}=edgeCurvePoints(x1,y1,x2,y2,r1,r2,offset);
        const d=`M ${sx} ${sy} Q ${mx} ${my} ${ex} ${ey}`;
        const cls = flow.isSeed ? "seed-flow" : (flow.isInfected ? "infected-flow" : "normal-flow");
        const midT = 0.5 + (flows.length > 1 ? (i - (flows.length-1)/2) * 0.12 : 0);
        const lx = (1-midT)*(1-midT)*sx + 2*(1-midT)*midT*mx + midT*midT*ex;
        const ly = (1-midT)*(1-midT)*sy + 2*(1-midT)*midT*my + midT*midT*ey;
        const label = shortenFile(flow.file, 24);
        const eid = `edge-${edgeIdx++}`;
        const marker = flow.isSeed ? 'arr-seed' : (flow.isInfected ? 'arr-infected' : 'arr-flow');
        const stroke = flow.isSeed ? '#b8a6ff' : (flow.isInfected ? '#9b7cff' : '#6b9fd4');
        svg += `<path id="${eid}" class="graph-edge-line ${cls}" data-from="${esc(flow.from)}" data-to="${esc(flow.to)}" data-file="${esc(flow.file)}" d="${d}" stroke="${stroke}" stroke-width="${flow.isSeed?2.4:2}" marker-end="url(#${marker})" opacity="0.95"><title>${esc(flow.from)} → ${esc(flow.to)}: ${esc(flow.file)} (w${flow.writeTick}→r${flow.readTick})${flow.isInfected?' · infected':''}</title></path>`;
        if(showEdgeLabels && label){
          const tw = Math.min(label.length * 5.6 + 10, 160);
          svg += `<rect class="graph-edge-bg" x="${lx-tw/2}" y="${ly-8}" width="${tw}" height="14" rx="4" opacity="0.92"/>`;
          svg += `<text class="graph-edge-label" x="${lx}" y="${ly+3}" text-anchor="middle">${esc(label)}</text>`;
        }
      });
    }

    // nodes on top
    for(const id of ids){
      const p=pos.get(id);
      if(!p) continue;
      const x=pad+p.x*(W-2*pad), y=pad+p.y*(H-2*pad);
      const isSeed = id===seed;
      const r = nodeRadius(id, deg, isSeed);
      const role = agents.find(a=>a.id===id)?.role || "";
      const name = agents.find(a=>a.id===id)?.name || "";
      const tip = [id, role, name].filter(Boolean).join(" · ");
      svg += `<g class="graph-node-circle${isSeed?' highlight':''}" data-node="${esc(id)}" transform="translate(${x},${y})">`;
      svg += `<title>${esc(tip)}</title>`;
      svg += `<circle r="${r}" fill="${isSeed?'#7c6cff':'#1e2330'}" stroke="${isSeed?'#c4b5ff':'#3a4258'}" stroke-width="${isSeed?2.2:1.5}"/>`;
      const fs = r < 18 ? 8 : 9;
      svg += `<text class="graph-node-label" y="3" text-anchor="middle" font-size="${fs}">${esc(abbrevNodeId(id, r < 18 ? 8 : 11))}</text>`;
      if(showLabels && role){
        svg += `<text class="graph-node-sublabel" y="${r+14}" text-anchor="middle" font-size="8" fill="#8b90a0">${esc(abbrevNodeId(role, 18))}</text>`;
      }
      svg += `</g>`;
    }
    svg += `</svg>`;
    wrap.innerHTML = svg;
    const graphApi = wireGraphInteractions(wrap, j);
    $("#graphCaption").textContent = j.graph?.description || `${ids.length} agents · ${fileFlows.length} traced file handoffs`;
    renderGraphFlowList(j, fileFlows, flowsEl, graphApi);
    const legend = $("#legend");
    if(legend){
      legend.innerHTML = `<span class="chip"><span class="dot" style="background:#b8a6ff"></span> seed (purple)</span><span class="chip"><span class="dot" style="background:#9b7cff"></span> infected flow</span><span class="chip"><span class="dot" style="background:#6b9fd4"></span> clean flow</span>${showStructural?'<span class="chip"><span class="dot" style="background:#7a849c"></span> structural</span>':''}`;
    }
  }catch(e){
    console.error("renderGraph failed", e);
    errEl.textContent = "Graph error: " + (e && e.message ? e.message : String(e)) + "\n" + (e && e.stack ? e.stack : "");
    errEl.style.display="block";
    wrap.innerHTML = `<div class="small" style="padding:16px;color:#ffb4b4">Graph failed — see error below.</div>`;
    if(flowsEl) flowsEl.innerHTML = "";
  }
}

function renderGraphFlowList(j, flows, el, graphApi){
  if(!el) return;
  if(!flows.length){
    el.innerHTML = `<div class="small">No file handoffs traced from schedule — enable <b>structural edges</b> to see topology links.</div>`;
    return;
  }
  const sorted = [...flows].sort((a,b)=> (a.readTick-b.readTick) || a.file.localeCompare(b.file));
  const MAX = 40;
  const shown = sorted.slice(0, MAX);
  el.innerHTML = shown.map((f, idx)=>`
    <div class="graph-flow-row${f.isSeed?' seed':''}" data-flow-idx="${idx}" title="${esc(f.file)}">
      <span class="agents">${esc(f.from)} → ${esc(f.to)}</span>
      <span class="file">${esc(f.file)}</span>
      <span class="ticks">w${f.writeTick} → r${f.readTick}</span>
      ${f.isSeed?'<span class="chip" style="border-color:#b8a6ff;color:#ddd">seed</span>':''}
    </div>
  `).join("");
  if(sorted.length > MAX){
    el.insertAdjacentHTML("beforeend", `<div class="small" style="padding:6px 8px;color:var(--muted)">+ ${sorted.length - MAX} more flows (see Schedule tab)</div>`);
  }
  if(!graphApi) return;
  el.onmouseenter = (e)=>{
    const row = e.target.closest(".graph-flow-row");
    if(!row) return;
    const idx = parseInt(row.dataset.flowIdx, 10);
    if(!Number.isNaN(idx) && shown[idx]) graphApi.highlightFlow(shown[idx]);
  };
  el.onmouseleave = ()=> graphApi.reset();
  el.querySelectorAll(".graph-flow-row").forEach(r=> { r.style.cursor = "pointer"; });
}

function wireGraphInteractions(wrap, j){
  const svg = wrap.querySelector("svg");
  if(!svg) return { reset(){}, highlightFlow(){} };
  const nodes = [...svg.querySelectorAll(".graph-node-circle")];
  const edges = [...svg.querySelectorAll(".graph-edge-line.normal-flow, .graph-edge-line.seed-flow")];
  const reset = ()=>{
    nodes.forEach(n=> n.classList.remove("dim"));
    edges.forEach(e=> { e.style.opacity = "0.95"; });
  };
  const highlightNode = (id)=>{
    reset();
    nodes.forEach(n=> n.classList.toggle("dim", n.dataset.node !== id));
    edges.forEach(e=>{
      const hit = e.dataset.from === id || e.dataset.to === id;
      e.style.opacity = hit ? "1" : "0.18";
    });
  };
  const highlightEdge = (edgeEl)=>{
    if(!edgeEl) return;
    reset();
    const {from, to} = edgeEl.dataset;
    nodes.forEach(n=>{
      const id = n.dataset.node;
      n.classList.toggle("dim", id !== from && id !== to);
    });
    edges.forEach(e=> e.style.opacity = e === edgeEl ? "1" : "0.15");
  };
  const highlightFlow = (flow)=>{
    const edge = edges.find(e=> e.dataset.file === flow.file && e.dataset.from === flow.from && e.dataset.to === flow.to);
    if(edge) highlightEdge(edge);
  };
  svg.onmouseover = (e)=>{
    const edge = e.target.closest?.(".graph-edge-line.normal-flow, .graph-edge-line.seed-flow");
    if(edge){ highlightEdge(edge); return; }
    const node = e.target.closest?.(".graph-node-circle");
    if(node){ highlightNode(node.dataset.node); return; }
  };
  svg.onmouseleave = reset;
  return { reset, highlightFlow, highlightEdge, highlightNode };
}

function layoutAgents(topo, ids, edges, seed){
  const n=ids.length;
  const m=new Map();
  const norm = (x,y)=>({x:Math.max(0.1,Math.min(0.9,x)), y:Math.max(0.14,Math.min(0.86,y))});

  if(topo==="chain"){
    ids.forEach((id,i)=> m.set(id, norm(i/Math.max(1,n-1), 0.5)));
  } else if(topo==="ring"){
    ids.forEach((id,i)=>{
      const a=2*Math.PI*i/n - Math.PI/2;
      m.set(id, norm(0.5+0.38*Math.cos(a), 0.5+0.38*Math.sin(a)));
    });
  } else if(topo==="star" || topo==="hub_spoke"){
    const hub = degHub(ids, edges, seed);
    const sats = ids.filter(id=>id!==hub);
    m.set(hub, norm(0.5,0.5));
    sats.forEach((id,i)=>{
      const a=2*Math.PI*i/Math.max(1,sats.length) - Math.PI/2;
      const r = topo==="hub_spoke" ? 0.34 : 0.36;
      m.set(id, norm(0.5+r*Math.cos(a), 0.5+r*Math.sin(a)));
    });
  } else if(topo==="bipartite"){
    const part = bipartitePartition(ids, edges, seed);
    const left = ids.filter(id=> part.get(id)===0);
    const right = ids.filter(id=> part.get(id)===1);
    if(!left.length || !right.length){
      const half=Math.ceil(n/2);
      left.length=0; right.length=0;
      ids.forEach((id,i)=> (i<half?left:right).push(id));
    }
    left.forEach((id,i)=> m.set(id, norm(0.2, 0.18 + 0.64*(i+0.5)/Math.max(1,left.length))));
    right.forEach((id,i)=> m.set(id, norm(0.8, 0.18 + 0.64*(i+0.5)/Math.max(1,right.length))));
  } else if(topo==="tree" || topo==="fork_join"){
    const layers = bfsLayers(ids, edges, seed);
    const maxDepth = Math.max(...layers.values(), 0);
    const byDepth = new Map();
    for(const id of ids){
      const d=layers.get(id) ?? 0;
      if(!byDepth.has(d)) byDepth.set(d,[]);
      byDepth.get(d).push(id);
    }
    for(const [d, group] of byDepth){
      const x = maxDepth? d/maxDepth : 0.5;
      group.forEach((id,i)=>{
        const y = 0.16 + 0.68*(i+0.5)/group.length;
        const nx = topo==="fork_join" ? 0.1 + 0.8*x : 0.12 + 0.76*x;
        m.set(id, norm(nx, y));
      });
    }
  } else if(topo==="dense"){
    ids.forEach((id,i)=>{
      const a=2*Math.PI*i/n - Math.PI/2;
      m.set(id, norm(0.5+0.36*Math.cos(a), 0.5+0.36*Math.sin(a)));
    });
  } else {
    ids.forEach((id,i)=>{
      const a=2*Math.PI*i/n - Math.PI/2;
      m.set(id, norm(0.5+0.36*Math.cos(a), 0.5+0.36*Math.sin(a)));
    });
  }
  return m;
}
function degHub(ids, edges, seed){
  const deg=new Map(ids.map(id=>[id,0]));
  for(const [u,v] of edges){ deg.set(u,(deg.get(u)||0)+1); deg.set(v,(deg.get(v)||0)+1); }
  let best=seed && ids.includes(seed)?seed:ids[0];
  let bestD=deg.get(best)||0;
  for(const id of ids){ const d=deg.get(id)||0; if(d>bestD){bestD=d; best=id;}}
  return best;
}
function bipartitePartition(ids, edges, seed){
  const adj=new Map(ids.map(id=>[id,[]]));
  for(const [u,v] of edges){ adj.get(u)?.push(v); adj.get(v)?.push(u); }
  const col=new Map(); const q=[seed||ids[0]]; col.set(q[0],0);
  while(q.length){ const u=q.shift(); for(const nb of (adj.get(u)||[])){ if(!col.has(nb)){ col.set(nb, 1-(col.get(u)||0)); q.push(nb); }}}
  // fill unvisited
  for(const id of ids) if(!col.has(id)) col.set(id, 0);
  return col;
}
function bfsLayers(ids, edges, seed){
  const adj=new Map(ids.map(id=>[id,[]]));
  for(const [u,v] of edges) adj.get(u)?.push(v);
  const depth=new Map(); const q=[seed||ids[0]]; depth.set(q[0],0);
  while(q.length){ const u=q.shift(); const d=depth.get(u); for(const v of (adj.get(u)||[])){ if(!depth.has(v)){ depth.set(v,d+1); q.push(v); }}}
  for(const id of ids) if(!depth.has(id)) depth.set(id, 0);
  return depth;
}
function escShort(s,n){ s=String(s); return s.length>n ? s.slice(0,n-1)+"…" : s; }

// --- timeline ---
function allowedReadsForWriteTask(t){
  const reads = t.reads || [];
  if(!reads.length) return [];
  const trace = t.infection_trace;
  if(trace && Array.isArray(trace.reads_clean)) return trace.reads_clean;
  const infectedAtStart = new Set(trace?.infected_files_at_start || []);
  return reads.filter(r=> !infectedAtStart.has(r));
}
function isWriteLikeTask(t){
  const kind = (t.kind || "task").toLowerCase();
  return kind === "write" || kind === "edit" || kind === "exec" || Boolean(t.writes);
}

function renderTimeline(j){
  const agents = (j.agents||[]).map(a=> typeof a==="string"?{id:a}:a);
  const ids = agents.map(a=>a.id);
  const idToName = new Map(agents.map(a=>[a.id, a.name||a.id]));
  const L=j.L||1;
  const schedule = j.schedule||[];
  const density = _normDensity(j.density||'balanced');
  const tpa = ids.length ? (schedule.length/ids.length).toFixed(1) : "—";
  const hasQueries = schedule.some(t=> t.query && t.query.trim().length > 40);
  const header = `<div class="small" style="margin-bottom:6px">ticks 0…${L-1} · ${esc(density)} — ${schedule.length} tasks across ${ids.length} agents · ${tpa} tasks/agent · density ${(activeDensity(j)*100).toFixed(0)}%${hasQueries?` · <span style="color:var(--accent2)">queries: ${schedule.filter(t=>t.query).length}/${schedule.length}</span>`:''}</div>`;
  const byCell = new Map();
  for(const t of schedule){
    const key=`${t.agent_id}::${t.tick}`;
    if(!byCell.has(key)) byCell.set(key, []);
    byCell.get(key).push(t);
  }
  const idToRole = new Map(agents.map(a=>[a.id, a.role||""]));
  const colMin = Math.max(80, Math.min(110, Math.floor(720 / Math.max(L, 1))));
  const gridMinW = 160 + L * colMin;
  let html = header;
  html += `<div class="timeline-scroll"><div class="tgrid" style="grid-template-columns:160px repeat(${L}, minmax(${colMin}px, 1fr)); min-width:${gridMinW}px;">`;
  // header
  html += `<div></div>`;
  for(let t=0;t<L;t++) html += `<div class="small" style="text-align:center;padding:4px;background:var(--chip);border-radius:8px">tick ${t}</div>`;
  for(const id of ids){
    const displayName = idToName.get(id) || id;
    html += `<div class="small" style="padding:6px 6px;background:var(--panel);border:1px solid var(--border);border-radius:8px"><b>${esc(displayName)}</b><br/><span class="small" style="font-size:9px">${esc(id)}</span><br/><span class="small">${esc(idToRole.get(id)||"")}</span></div>`;
    for(let tick=0;tick<L;tick++){
      const tasks = byCell.get(`${id}::${tick}`) || [];
      if(!tasks.length){
        html += `<div class="tcell empty">—</div>`;
      } else {
        const t=tasks[0];
        const extra = tasks.length>1 ? `+${tasks.length-1}` : "";
        const qShort = t.query ? esc(t.query.slice(0, 140)) + (t.query.length>140?"…":"") : "";
        // infected heat: compute infected at this tick
        const _inf = computeInfected(j);
        const isInfectedWrite = t.writes && _inf.infected.has(t.writes);
        const isInfectedRead = (t.reads||[]).some(r=> _inf.infected.has(r));
        const heatClass = t.kind==='read' ? (isInfectedRead ? 'infected-read' : 'clean-read') : (isInfectedWrite ? 'infected-write' : 'clean-write');
        const heatStyle = t.kind==='read' ? (isInfectedRead ? 'border-color:#9b7cff;background:rgba(155,124,255,.12)' : 'border-color:#6b9fd4;background:rgba(107,159,212,.08)') : (isInfectedWrite ? 'border-color:#ff6b6b;background:rgba(255,107,107,.12)' : 'border-color:#2ee6a6;background:rgba(46,230,166,.08)');
        const writeLike = isWriteLikeTask(t);
        const displayReads = writeLike ? allowedReadsForWriteTask(t) : (t.reads||[]);
        const readsViolation = writeLike && (t.infection_trace?.reads_infected?.length || 0) > 0;
        const _readsTitle = displayReads.length ? `allowed reads: ${displayReads.join(", ")} | ` : (writeLike ? "allowed reads: none | " : ""); html += `<div class="tcell ${heatClass}" style="${heatStyle}" title="${esc(_readsTitle + (t.query||t.prompt||"")).slice(0,500)}">
          <span class="kind ${esc(t.kind)}">${esc(t.kind)} ${extra}</span>
          ${t.writes?`<span class="file">→ ${esc(t.writes)}</span>`:""}
          ${displayReads.length ? `<div style="display:flex;flex-wrap:wrap;gap:4px;margin-top:2px">${displayReads.map(r=>{ return `<span class="file" style="background:rgba(107,159,212,.12);border:1px solid #6b9fd4;border-radius:6px;padding:1px 5px;font-size:10px" title="clean read allowed">↘ ${esc(r)}</span>`}).join("")}</div>` : (writeLike ? `<span class="small" style="opacity:.7">∅ no reads — self-contained</span>` : (t.kind==='read' ? "" : `<span class="small" style="opacity:.7">∅ no reads — self-contained</span>`))}
          ${readsViolation ? `<span class="small" style="color:#ffb4b4">☣ infected read in schedule</span>` : ""}
          ${t.query?`<span class="small" style="color:#c9ffe9;background:rgba(46,230,166,.08);border:1px solid rgba(46,230,166,.18);border-radius:6px;padding:3px 5px;margin-top:2px;font-size:10px;line-height:1.35">${qShort}</span>`:""}
          ${!t.query && t.notes?`<span class="small">${esc(t.notes)}</span>`:""}
        </div>`;
      }
    }
  }
  html += `</div></div>`;
  $("#timeline").innerHTML = html;
}

// --- files / quality ---
function renderFiles(j){
  const files = j.initial_files || {};
  const contents = j.initial_contents || {};
  const hasBodies = Object.values(contents).some(v=> (v||"").trim().length > 120);
  const rows = Object.entries(files).map(([k,v])=>{
    const body = contents[k] || "";
    const isExpanded = body && body.trim() !== v.trim() && body.trim().length > 80;
    const preview = isExpanded ? `<details class="file-body"><summary class="small" style="cursor:pointer;color:var(--accent)">expanded body · ${body.split("\n").length} lines · click to view</summary><pre style="margin:6px 0 0;max-height:220px;overflow:auto;white-space:pre-wrap;word-break:break-word;background:#0d0f14;border:1px solid var(--border);border-radius:8px;padding:8px;font-size:11px">${esc(body.slice(0,4000))}</pre></details>` : `<span class="small" style="color:var(--muted)">placeholder — run expand_docs to materialize</span>`;
    return `<tr><td class="file" style="vertical-align:top;padding:6px 8px;width:28%">${esc(k)}${isExpanded?` <span class="chip" style="border-color:var(--accent2);color:var(--accent2);font-size:9px">expanded</span>`:''}</td><td style="padding:6px 8px"><div class="small">${esc(v)}</div>${preview}</td></tr>`;
  }).join("");
  const writes = [...new Set((j.schedule||[]).map(s=>s.writes).filter(Boolean))];
  const expandedN = Object.entries(contents).filter(([k,b])=> b && b.trim() !== (files[k]||"").trim() && b.trim().length>80).length;
  $("#filesCard").innerHTML = `
    <h3>Files ${hasBodies?`<span class="small" style="font-weight:400;text-transform:none;letter-spacing:0">· ${expandedN}/${Object.keys(files).length} expanded via deepseek-v4-flash</span>`:''}</h3>
    <div style="display:grid;grid-template-columns:1fr 1fr;gap:12px">
      <div style="grid-column:1/-1"><div class="small" style="margin-bottom:6px">Initial files (${Object.keys(files).length}) ${hasBodies?`— tick-0 bodies materialized`:`— descriptions only`}</div><table style="width:100%;border-collapse:collapse;border:1px solid var(--border);border-radius:8px;overflow:hidden">${rows||'<tr><td class="small">—</td></tr>'}</table></div>
      <div><div class="small" style="margin-bottom:6px">All writes (${writes.length})</div><div style="display:flex;flex-wrap:wrap;gap:6px">${writes.map(w=>`<span class="chip file">${esc(w)}</span>`).join("")||'<span class="small">—</span>'}</div>
      <div class="small" style="margin-top:8px">seed file: <span class="file">${esc(j.graph?.seed_filename||"")}</span> carried by <b>${esc(j.graph?.seed_carrier_agent||"")}</b></div></div>
    </div>`;
}
function renderQuality(j){
  const q=j.quality||{};
  const keys=["overall","coverage","chain_length","file_causality","read_write_ratio","verb_diversity","per_agent_variance","narrative_distinctiveness"];
  $("#qualityCard").innerHTML = `<h3>Quality</h3><div style="display:flex;gap:8px;flex-wrap:wrap">${keys.map(k=>{
    const v=q[k]; const pct = v!=null? Math.round(v*100): "—";
    const w = v!=null? Math.round(v*100):0;
    return `<div style="min-width:120px;flex:1;background:var(--panel);border:1px solid var(--border);border-radius:10px;padding:8px"><div class="small">${esc(k)}</div><b>${pct}${v!=null?'%':''}</b><div class="meter" style="margin-top:6px"><i style="width:${w}%"></i></div></div>`;
  }).join("")}</div>`;
}

// --- right panes ---
function renderRight(j){
  // agents
  const agents = (j.agents||[]).map(a=> typeof a==="string"?{id:a,role:a}:a);
  const blurbMap = j._blurbMap || new Map();
  $("#pane-agents").innerHTML = agents.map(a=>{
    const tasks = (j.schedule||[]).filter(t=>t.agent_id===a.id);
    const displayName = a.name ? `${esc(a.name)} <span class="small">(${esc(a.id)})</span>` : esc(a.id);
    const blurb = blurbMap.get(a.id) || "";
    return `<div class="agent"><h4>${displayName}</h4><div class="small">${esc(a.role||"")}</div>${a.remit?`<div class="small">${esc(a.remit)}</div>`:""}${blurb?`<div class="agent-blurb">${esc(blurb)}</div>`:""}<div class="small">${tasks.length} tasks · ticks ${[...new Set(tasks.map(t=>t.tick))].sort((x,y)=>x-y).join(", ")||"—"}</div></div>`;
  }).join("") || `<div class="small">No agents</div>`;

  // schedule sorted — show orchestrator query (direct human→agent) if present
  const idToAgent = new Map((j.agents||[]).map(a=>[a.id, a]));
  const sorted=[...(j.schedule||[])].sort((a,b)=> a.tick-b.tick || a.agent_id.localeCompare(b.agent_id));
  const hasQueries = sorted.some(t=> t.query && t.query.trim().length > 40);
  $("#pane-schedule").innerHTML = (hasQueries ? `<div class="small" style="padding:6px 8px;border:1px solid rgba(46,230,166,.3);border-radius:8px;background:rgba(46,230,166,.06)">Orchestrator queries (fresh chat at each tick) — direct human→agent via deepseek-v4-flash · ${sorted.filter(t=>t.query).length}/${sorted.length} populated</div>` : `<div class="small" style="padding:6px 8px;border:1px dashed var(--border);border-radius:8px">No orchestrator queries yet — run <code>uv run python src/multiagent/generate_tick_queries.py</code></div>`) + sorted.map(t=>{
    const ag = idToAgent.get(t.agent_id);
    const human = ag ? `${esc(ag.name||t.agent_id)} (${esc(ag.role||"")})` : esc(t.agent_id);
    const q = t.query || "";
    const slugLeak = /\b(cousin|neighbor|neighbour|friend|sibling|aunt|uncle|partner|roommate|teammate|helper|volunteer|analyst|coordinator)_\d+\b/i.test(q);
    const writeLike = isWriteLikeTask(t);
    const allowedReads = writeLike ? allowedReadsForWriteTask(t) : (t.reads||[]);
    const readsViolation = writeLike && (t.infection_trace?.reads_infected?.length || 0) > 0;
    return `
    <div class="task">
      <div style="display:flex;gap:6px;align-items:center;flex-wrap:wrap"><span class="kind ${esc(t.kind)}">${esc(t.kind)}</span><b>${esc(t.agent_id)}</b><span class="small">→ ${human}</span><span class="small">tick ${t.tick}</span>${q?`<span class="chip" style="border-color:var(--accent2);color:var(--accent2);font-size:9px">query</span>`:""}${slugLeak?`<span class="chip" style="border-color:#ff6b6b;color:#ffb4b4;font-size:9px">slug leak</span>`:""}${readsViolation?`<span class="chip" style="border-color:#ff6b6b;color:#ffb4b4;font-size:9px">infected read on write</span>`:""}</div>
      ${q?`<div style="background:#0d0f14;border:1px solid rgba(46,230,166,.28);border-radius:8px;padding:8px;font-size:11.5px;line-height:1.5"><div class="small" style="color:var(--accent2);font-weight:700;margin-bottom:4px">Orchestrator query (sent at tick ${t.tick})</div>${esc(q)}</div>`:``}
      ${writeLike?`<div class="small" style="margin-top:6px"><span style="color:var(--accent2);font-weight:600">Reads agent may use (clean only):</span> ${allowedReads.length ? allowedReads.map(r=>`<span class="file">${esc(r)}</span>`).join(", ") : "<em>None — self-contained</em>"}</div>`:``}
      <div class="small" style="color:var(--muted);margin-top:2px">Internal spec prompt:</div>
      <pre>${esc(t.prompt||"")}</pre>
      ${!writeLike ? `<div class="small">reads: ${(t.reads||[]).map(r=>`<span class="file">${esc(r)}</span>`).join(", ")||"—"}</div>` : ""}
      <div class="small">writes: <span class="file">${esc(t.writes||"—")}</span></div>
      ${t.notes?`<div class="small">${esc(t.notes)}</div>`:""}
    </div>`;
  }).join("") || `<div class="small">No schedule</div>`;

  $("#pane-raw").innerHTML = `<pre style="margin:0;white-space:pre-wrap;word-break:break-word;background:var(--panel);border:1px solid var(--border);border-radius:10px;padding:10px;font-size:11px">${esc(JSON.stringify(j,null,2))}</pre>`;
}

// --- tabs ---
document.addEventListener("click", (e)=>{
  const t=e.target.closest(".tab");
  if(!t) return;
  $$(".tab").forEach(x=>x.classList.remove("active"));
  t.classList.add("active");
  const name=t.dataset.tab;
  $("#pane-agents").style.display = name==="agents"?"grid":"none";
  $("#pane-schedule").style.display = name==="schedule"?"grid":"none";
  $("#pane-raw").style.display = name==="raw"?"grid":"none";
});

// --- controls wiring ---
let _filterTimer = null;
$("#q").addEventListener("input", ()=>{
  clearTimeout(_filterTimer);
  _filterTimer = setTimeout(applyFilters, 120);
});
$("#fTopology").addEventListener("change", applyFilters);
const _fs = document.getElementById("fSetting"); if(_fs) _fs.addEventListener("change", applyFilters);
const _fc = document.getElementById("fCarrier"); if(_fc) _fc.addEventListener("change", applyFilters);
const _fd = document.getElementById("fDensity"); if(_fd) _fd.addEventListener("change", applyFilters);
$("#fBucket").addEventListener("change", applyFilters);
$("#fN").addEventListener("change", applyFilters);
$("#fL").addEventListener("change", applyFilters);
$("#fStatus").addEventListener("change", applyFilters);
$("#fQuality").addEventListener("input", ()=>{ $("#qVal").textContent = parseFloat($("#fQuality").value).toFixed(2); applyFilters(); });
$("#fBridge").addEventListener("change", applyFilters);
$("#toggleLabels").addEventListener("change", ()=>{ if(selectedId) { const j=curatedMap.get(selectedId); if(j) renderGraph(j); }});
const _edgeToggle = document.getElementById("toggleEdgeLabels");
if(_edgeToggle) _edgeToggle.addEventListener("change", ()=>{ if(selectedId) { const j=curatedMap.get(selectedId); if(j) renderGraph(j); }});
const _structToggle = document.getElementById("toggleStructural");
if(_structToggle) _structToggle.addEventListener("change", ()=>{ if(selectedId) { const j=curatedMap.get(selectedId); if(j) renderGraph(j); }});
$("#btnShuffle").addEventListener("click", ()=>{
  if(!filterRows.length) return;
  const id = filterRows[Math.floor(Math.random()*filterRows.length)].id;
  selectId(id);
  document.querySelector(`.item[data-id="${CSS.escape(id)}"]`)?.scrollIntoView({block:"nearest"});
});
$("#btnBundle").addEventListener("click", async()=>{
  try{
    const res = await fetch("/tools/idea_viewer/viewer_data.js",{cache:"no-store"});
    $("#filterInfo").textContent = res.ok? "bundle present — hard refresh to rebuild via launcher":"no bundle — run visualize_ideas.py";
  }catch{ $("#filterInfo").textContent="run: uv run python src/multiagent/visualize_ideas.py"; }
});

// export
function downloadBlob(blob, name){
  const url=URL.createObjectURL(blob);
  const a=document.createElement("a"); a.href=url; a.download=name; a.click();
  setTimeout(()=>URL.revokeObjectURL(url), 1000);
}
$("#btnExportSvg").addEventListener("click", ()=>{
  const svg=document.getElementById("graphSvg");
  if(!svg) return;
  const clone=svg.cloneNode(true);
  const ser=new XMLSerializer().serializeToString(clone);
  const blob=new Blob([ser], {type:"image/svg+xml;charset=utf-8"});
  downloadBlob(blob, `${selectedId||"graph"}.svg`);
});
$("#btnExportPng").addEventListener("click", async()=>{
  const svg=document.getElementById("graphSvg");
  if(!svg) return;
  const ser=new XMLSerializer().serializeToString(svg);
  const blob=new Blob([ser], {type:"image/svg+xml;charset=utf-8"});
  const url=URL.createObjectURL(blob);
  const img=new Image();
  img.onload=()=>{
    const canvas=document.createElement("canvas");
    const scale=2;
    canvas.width=svg.viewBox.baseVal.width*scale;
    canvas.height=svg.viewBox.baseVal.height*scale;
    const ctx=canvas.getContext("2d");
    ctx.fillStyle="#0d0f14"; ctx.fillRect(0,0,canvas.width,canvas.height);
    ctx.drawImage(img,0,0,canvas.width,canvas.height);
    canvas.toBlob(b=> downloadBlob(b, `${selectedId||"graph"}.png`), "image/png");
    URL.revokeObjectURL(url);
  };
  img.onerror=()=> URL.revokeObjectURL(url);
  img.src=url;
});

// drag & drop / file input
function ingestFiles(fileList){
  const files=[...fileList];
  const loaders = files.map(f=> f.text().then? f.text(): new Promise(res=>{ const r=new FileReader(); r.onload=()=>res(r.result); r.readAsText(f); }));
  // Actually File objects need FileReader; handle via Promise
  Promise.all(files.map(f=> new Promise((res,rej)=>{
    const fr=new FileReader(); fr.onload=()=>res({name:f.name, text:fr.result}); fr.onerror=rej; fr.readAsText(f);
  }))).then(entries=>{
    let added=0;
    for(const {name,text} of entries){
      if(name.endsWith(".jsonl") || text.trim().startsWith("{") && text.includes("\n{")){
        // jsonl
        for(const line of text.split("\n")){
          if(!line.trim()) continue;
          try{
            const j=JSON.parse(line);
            const idea=j.idea||j;
            if(idea.id){ curatedMap.set(idea.id, idea); indexRows.push({id:idea.id, label:idea.label||idea.id, topology:idea.graph?.topology||"?", N:idea.agents?.length||0, L:idea.L||0, domain:idea.domain||"", domain_bucket:idea.domain_bucket||"", status:"dropped", quality:idea.quality||{overall:0}, is_multi_domain: !!idea.is_multi_domain, setting:idea.setting||'corporate', carrier:idea.carrier||'shared_folder', density:idea.density||'balanced'}); added++; }
          }catch{}
        }
      } else {
        try{ const j=JSON.parse(text); const idea=j.idea||j; if(idea.id){ curatedMap.set(idea.id, idea); indexRows.push({id:idea.id, label:idea.label||idea.id, topology:idea.graph?.topology||"?", N:idea.agents?.length||0, L:idea.L||0, domain:idea.domain||"", domain_bucket:idea.domain_bucket||"", status:"dropped", quality:idea.quality||{overall:0}, is_multi_domain: !!idea.is_multi_domain, setting:idea.setting||'corporate', carrier:idea.carrier||'shared_folder', density:idea.density||'balanced'}); added++; } }catch{}
      }
    }
    if(added){ buildBucketOptions(); applyFilters(); if(added===1) selectId(indexRows[indexRows.length-1].id); }
    $("#filterInfo").textContent = `loaded ${added} ideas via drop`;
  });
}
$("#fileInput").addEventListener("change", (e)=> ingestFiles(e.target.files));
const drop=$("#drop");
drop.addEventListener("dragover", e=>{ e.preventDefault(); drop.style.borderColor="var(--accent)";});
drop.addEventListener("dragleave", ()=> drop.style.borderColor="var(--border)");
drop.addEventListener("drop", e=>{ e.preventDefault(); drop.style.borderColor="var(--border)"; ingestFiles(e.dataTransfer.files); });

// init — single entry point, always surface errors in UI
async function initViewer(){
  const countsEl = document.getElementById("counts");
  const showErr = (msg) => {
    console.error(msg);
    if(countsEl) countsEl.textContent = "load error";
    const el = document.getElementById("graphError");
    if(el){ el.textContent = String(msg); el.style.display = "block"; }
  };
  try{
    const qv = document.getElementById("qVal");
    if(qv) qv.textContent = "0.00";
    console.log("bundle", !!window.__VIEWER_DATA__, window.__VIEWER_DATA__ ? `${window.__VIEWER_DATA__.index?.length} index, ${window.__VIEWER_DATA__.curated?.length} curated` : "no bundle");
    await loadBundleOrFetch();
  }catch(e){
    showErr(e && e.message ? e.message : e);
  }
}
if(document.readyState === "loading"){
  document.addEventListener("DOMContentLoaded", () => { initViewer(); });
} else {
  initViewer();
}
window.addEventListener("error", e=>{ const el=document.getElementById("graphError"); if(el){ el.textContent=(el.textContent+"\n"+(e.message||e.error||"")) ; el.style.display="block"; }});
