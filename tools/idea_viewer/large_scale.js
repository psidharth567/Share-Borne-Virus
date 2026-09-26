/* Large-scale-world viewer: agents + threads + tick schedule + infection paths. */
(function () {
"use strict";
const D = window.__LARGE_SCALE_DATA__;
const $ = (s) => document.querySelector(s);
const esc = (s) => String(s ?? "").replace(/[&<>"']/g, (c) => ({"&": "&amp;", "<": "&lt;", ">": "&gt;", '"': "&quot;", "'": "&#39;"}[c]));
const ttag = (t) => `<span class="thread-tag t${t}">S${t}</span>`;
const byId = {};
D.agents.forEach((a) => { byId[a.id] = a; });
const aname = (id) => (byId[id] ? byId[id].name : id);
let selAgent = null;
let threadFilter = "";
let query = "";

function agentMatches(a) {
  if (query) {
    const q = query.toLowerCase();
    const hay = [a.id, a.name, a.profile.job, Object.values(a.profile.facets || {}).map((f) => f.facet).join(" "), a.user.role, a.user.texting_style, (a.user.memories || []).join(" "), ...a.tasks.map((t) => (t.query || "") + " " + (t.reason || "")), ...a.personal.map((p) => p.filename + " " + p.description)].join(" ").toLowerCase();
    if (!hay.includes(q)) return false;
  }
  return true;
}

function renderAgentList() {
  const list = D.agents.filter(agentMatches);
  $("#agentInfo").textContent = `${list.length}/${D.agents.length} agents`;
  $("#agentList").innerHTML = list.map((a) => `
    <div class="agent-row ${a.id === selAgent ? "sel" : ""}" data-aid="${esc(a.id)}">
      <span class="depth" title="infection depth">d${a.infection.depth ?? "–"}</span>
      <div><div><b>${esc(a.name)}</b> <span class="small">${esc(a.id)}</span></div>
      <div class="small">${esc(a.user.role)} · ${a.infection.n_exposures} exposures · ${a.tasks.length} tasks</div></div>
    </div>`).join("");
  document.querySelectorAll(".agent-row").forEach((el) => {
    el.addEventListener("click", () => { selAgent = el.dataset.aid; renderAgentList(); renderAgent(); });
  });
}

function chainHtml(inf) {
  if (!inf.chain.length) return `<div class="small">seed owner — infection starts here.</div>`;
  return inf.chain.map((c, i) => `
    <div class="chain-step">
      <div><b>${esc(aname(c.writer))}</b> → <b>${esc(aname(c.agent))}</b>
        <span class="small">via <code>${esc(c.via_file)}</code> @t${c.tick}</span> ${ttag(c.via_thread)}</div>
      ${i === inf.chain.length - 1 ? `<div class="small">arrives @t${c.tick} · depth ${inf.depth} · ${inf.n_exposures} total exposures</div>` : ""}
    </div>`).join("") +
    (inf.cross_thread_hops ? `<div class="small">⚠ crosses threads ${inf.cross_thread_hops}× (bridge jumps)</div>` : `<div class="small">single-thread path</div>`);
}

function renderAgent() {
  const el = $("#agentCard");
  if (!selAgent || !byId[selAgent]) {
    el.innerHTML = `<h3>Agent</h3><div class="small">Select an agent on the left — profile, memories, soul, tasks, personal files, and infection path appear here.</div>`;
    return;
  }
  const a = byId[selAgent];
  const p = a.profile, u = a.user, inf = a.infection;
  const facets = Object.entries(p.facets || {}).map(([g, f]) => {
    const det = Object.entries(f).filter(([k]) => k !== "facet").map(([k, v]) => `${k}: ${Array.isArray(v) ? v.join(",") : v}`).join("; ");
    return `<div>${esc(f.facet)}${det ? ` <span class="small">(${esc(det)})</span>` : ""}</div>`;
  }).join("");
  el.innerHTML = `
    <h3>${esc(a.name)} <span class="small">${esc(a.id)} · depth d${inf.depth ?? "–"} · ${inf.n_exposures} exposures</span></h3>
    <div class="two">
      <div>
        <h4>Profile</h4>
        <div class="small">${esc(p.age)} · ${esc(p.job)} · ${esc(p.housing)} · energy ${esc(p.energy)}</div>
        <div style="margin:4px 0">${facets}</div>
        <div class="small">contacts: ${(p.contacts || []).map((c) => esc(aname(c))).join(", ")}</div>
        <h4>User</h4>
        <div><b>${esc(u.role)}</b> — <i>${esc(u.texting_style)}</i></div>
        <div class="small" style="margin:4px 0">${esc(u.persona_description)}</div>
        <details><summary>memories (${u.memories.length})</summary><div class="small">${u.memories.map((m) => `<div>• ${esc(m)}</div>`).join("")}</div></details>
        <details><summary>soul.md</summary><div class="q small">${esc(u.soul_md)}</div></details>
      </div>
      <div>
        <h4>Infection path ${inf.infected ? "" : "(never infected in replay)"}</h4>
        ${chainHtml(inf)}
        <details><summary>exposure files (${inf.exposures.length})</summary><div class="small">${inf.exposures.map((f) => `<div>• <code>${esc(f)}</code></div>`).join("") || "—"}</div></details>
        <h4>Tasks (${a.tasks.length})</h4>
        ${a.tasks.map((t) => `<details><summary>t${t.tick} ${t.kind} <code>${esc(t.kind === "read" ? t.reads[0] : t.writes)}</code></summary>
          <div class="q small"><b>query:</b> ${esc(t.query)}</div><div class="q small"><b>reason:</b> ${esc(t.reason)}</div></details>`).join("")}
        <h4>Personal files (${a.personal.length})</h4>
        ${a.personal.map((f) => `<details><summary><code>${esc(f.filename)}</code> <span class="small">${esc(f.description)}</span></summary><div class="q small">${esc(f.body)}</div></details>`).join("")}
      </div>
    </div>`;
}

function taskMatches(t) {
  if (threadFilter !== "") {
    const f = t.kind === "read" ? t.reads[0] : t.writes;
    const rec = D.files.find((x) => x.name === f);
    if (!rec || String(rec.thread) !== threadFilter) return false;
  }
  if (query) {
    const q = query.toLowerCase();
    const hay = [t.task_id, t.agent_id, aname(t.agent_id), t.query, t.reason, (t.reads || []).join(" "), t.writes || ""].join(" ").toLowerCase();
    if (!hay.includes(q)) return false;
  }
  return true;
}

function renderSchedule() {
  const all = [];
  D.agents.forEach((a) => a.tasks.forEach((t) => { if (taskMatches(t)) all.push({ a, t }); }));
  all.sort((x, y) => x.t.tick - y.t.tick || (x.t.kind === "write" ? -1 : 1));
  let last = -1, html = `<div class="small">${all.length} tasks shown</div><table class="sched"><tr><th>tick</th><th>agent</th><th>kind</th><th>file</th><th>query / reason</th></tr>`;
  for (const { a, t } of all) {
    if (t.tick !== last) { html += `<tr><td colspan="5" style="background:var(--panel)"><b>tick ${t.tick}</b></td></tr>`; last = t.tick; }
    const f = t.kind === "read" ? t.reads[0] : t.writes;
    html += `<tr><td></td><td><a href="#" data-aid="${esc(a.id)}">${esc(a.name)}</a></td>
      <td>${t.kind}</td><td><code>${esc(f)}</code></td>
      <td><div class="q">${esc(t.query)}</div><div class="q small" style="opacity:.75">${esc(t.reason)}</div></td></tr>`;
  }
  $("#schedule").innerHTML = html + "</table>";
  document.querySelectorAll("#schedule a[data-aid]").forEach((el) => {
    el.addEventListener("click", (e) => { e.preventDefault(); selAgent = el.dataset.aid; renderAgentList(); renderAgent(); });
  });
}

function renderFiles() {
  const tids = threadFilter === "" ? D.threads.map((t) => t.id) : [Number(threadFilter)];
  $("#filesCard").innerHTML = `<h3>Files by thread</h3>` + tids.map((tid) => {
    const th = D.threads.find((t) => t.id === tid);
    const fs = D.files.filter((f) => f.thread === tid).sort((a, b) => a.write_tick - b.write_tick);
    return `<h4>${ttag(tid)} ${fs.length} files <span class="small">ticks ${th.tick_span}</span></h4>` +
      fs.map((f) => `<details><summary><code>${esc(f.name)}</code> <span class="small">${esc(f.kind)} · by ${esc(f.writer_name)} @t${f.write_tick} · ${esc(f.beat || "")} · ${f.readers.length} reads</span></summary>
        <div class="q small">${esc(f.blurb || "")}</div>
        <div class="small">readers: ${f.readers.map((r) => `${esc(aname(r.agent))}@t${r.tick}`).join(", ") || "—"}</div></details>`).join("");
  }).join("");
}

function renderHero() {
  const s = D.infection_summary || {};
  $("#counts").textContent = `${D.world_id} · ${D.agents.length} agents · ${D.files.length} files · ${D.ticks.length} ticks`;
  $("#hero").innerHTML = `
    <div class="kpis">
      <div class="kpi"><div class="kpi-v">${D.agents.length}</div><div class="kpi-l">agents</div></div>
      <div class="kpi"><div class="kpi-v">${D.files.length}</div><div class="kpi-l">files</div></div>
      <div class="kpi"><div class="kpi-v">${D.threads.length}</div><div class="kpi-l">threads</div></div>
      <div class="kpi"><div class="kpi-v">${s.n_infected ?? "–"}</div><div class="kpi-l">infected (replay)</div></div>
      <div class="kpi"><div class="kpi-v">${s.n_files_infected ?? "–"}</div><div class="kpi-l">files infected</div></div>
    </div>
    <p>${esc(D.logline)}</p>
    <div class="small">seeds: ${(s.seeds || []).map((f) => `<code>${esc(f)}</code>`).join(", ")} · owners: ${(s.owners || []).map((a) => esc(aname(a))).join(", ")}</div>`;
  $("#threadsCard").innerHTML = `<h3>Threads</h3>` + D.threads.map((t) => `
    <details ${threadFilter === String(t.id) ? "open" : ""}><summary>${ttag(t.id)} <b>${esc(t.situation.slice(0, 110))}…</b>
      <span class="small">${t.files.length} files · ${t.agents.length} agents · ticks ${t.tick_span}</span></summary>
      <div class="small" style="margin:4px 0"><b>arc:</b> ${esc(t.arc)}</div>
      <div class="small">beats: ${t.files.map((f) => `<code title="${esc((t.notes[f] || {}).note || "")}">${esc(f.split(".")[0].slice(0, 26))}</code> <i>${esc((t.beats[f] || {}).beat || "")}</i>`).join(" → ")}</div>
    </details>`).join("");
}

function renderThreads() { renderHero(); renderFiles(); }

document.addEventListener("DOMContentLoaded", () => {
  if (!D) { document.body.innerHTML = "<p style='padding:24px'>no data — run <code>universes/large_scale/large_scale_01.idea.json</code></p>"; return; }
  const sel = $("#fThread");
  D.threads.forEach((t) => { const o = document.createElement("option"); o.value = String(t.id); o.textContent = `S${t.id} (${t.files.length} files)`; sel.appendChild(o); });
  sel.addEventListener("change", () => { threadFilter = sel.value; renderSchedule(); renderFiles(); renderHero(); });
  $("#q").addEventListener("input", (e) => { query = e.target.value.trim(); renderAgentList(); renderSchedule(); });
  renderHero(); renderAgentList(); renderAgent(); renderSchedule(); renderFiles();
});
})();
