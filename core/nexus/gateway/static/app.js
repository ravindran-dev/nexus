/* NEXUS operations dashboard — vanilla JS, talks only to local node APIs (no internet). */
"use strict";
const $ = (s, el = document) => el.querySelector(s);
const esc = (v) => String(v ?? "").replace(/[&<>"']/g, (c) => ({ "&": "&amp;", "<": "&lt;", ">": "&gt;", '"': "&quot;", "'": "&#39;" }[c]));
const S = { view: "overview", status: null, feed: [], algo: "mincost", token: localStorage.getItem("nexus.token") || "", detail: null, cluster: [] };
const LABELS = { unverified: ["Unverified", "b-amber"], partially_corroborated: ["Partially corroborated", "b-blue"],
  multi_source_corroborated: ["Corroborated", "b-teal"], conflicting: ["Conflicting", "b-red"], resolved: ["Resolved", "b-muted"], stale: ["Stale", "b-amber"] };
const SEV = { 5: "Critical", 4: "High", 3: "Moderate", 2: "Low", 1: "Minimal" };
const SEVCOL = { 5: "#ff5a67", 4: "#ff8a4c", 3: "#ffb547", 2: "#7d8ba3", 1: "#7d8ba3" };
const ROAD = { blocked: ["#ff5a67", "0", 5], flooded: ["#5aa9ff", "7 5", 5], passable: ["#3ddc84", "0", 3.5] };
const NODECOL = { A: "#2ee6c5", B: "#5aa9ff", C: "#a78bfa", D: "#ffb547" };
const sleep = (ms) => new Promise((r) => setTimeout(r, ms));

async function api(path, opts = {}, base = "") {
  const headers = Object.assign({ "Content-Type": "application/json" }, S.token ? { Authorization: "Bearer " + S.token } : {}, opts.headers || {});
  if (opts.body instanceof FormData) delete headers["Content-Type"];
  const r = await fetch(base + path, Object.assign({}, opts, { headers }));
  const txt = await r.text();
  let data; try { data = txt ? JSON.parse(txt) : null; } catch { data = txt; }
  if (!r.ok) throw new Error((data && data.detail && (typeof data.detail === "string" ? data.detail : JSON.stringify(data.detail))) || r.statusText);
  return data;
}
const post = (p, body, base = "") => api(p, { method: "POST", body: body instanceof FormData ? body : JSON.stringify(body || {}) }, base);
function toast(msg, err) { const d = document.createElement("div"); d.className = err ? "err" : ""; d.textContent = msg; $("#toast").appendChild(d); setTimeout(() => d.remove(), 4500); }
function age(ms) { if (ms == null) return "—"; const s = Math.max(0, (Date.now() - ms) / 1000); if (s < 60) return Math.round(s) + "s ago"; if (s < 3600) return Math.round(s / 60) + " min ago"; if (s < 86400) return (s / 3600).toFixed(1) + " h ago"; return Math.round(s / 86400) + " d ago"; }
const short = (id) => esc(String(id || "").slice(0, 8));
const sev = (n) => `<span class="sev sev${n}" title="severity ${n}">${n} ${SEV[n] || ""}</span>`;
function label(l) { const [t, c] = LABELS[l] || [l || "—", "b-muted"]; return `<span class="badge ${c}">${esc(t)}</span>`; }
function confBar(c) { const p = Math.round((c || 0) * 100); const cls = p >= 70 ? "" : p >= 40 ? "amber" : "red"; return `<div title="confidence ${p}%" style="min-width:110px"><div class="bar ${cls}"><i style="width:${p}%"></i></div><span class="small muted">${p}% confidence</span></div>`; }
const role = () => S.status && S.status.role;
const isCoord = () => ["incident_coordinator", "administrator"].includes(role());
const canPropose = () => ["authorized_responder", "incident_coordinator", "administrator"].includes(role());
const prettyType = (t) => String(t || "").replaceAll("_", " ");
const digestColor = (d) => { const h = parseInt(String(d || "0").slice(0, 6), 16) || 0; return `hsl(${h % 360} 75% 58%)`; };

/* small modal used instead of prompt()/confirm() */
function ask(title, { value = "", placeholder = "", ok = "Confirm", text = "", input = true } = {}) {
  return new Promise((resolve) => {
    const d = document.createElement("dialog");
    d.innerHTML = `<form method="dialog" class="form"><h2>${esc(title)}</h2>${text ? `<p class="muted small">${esc(text)}</p>` : ""}
      ${input ? `<input class="inp" name="v" value="${esc(value)}" placeholder="${esc(placeholder)}" required>` : ""}
      <div class="actions"><button value="cancel" class="btn ghost" formnovalidate>Cancel</button><button value="ok" class="btn primary">${esc(ok)}</button></div></form>`;
    document.body.appendChild(d); d.showModal();
    d.addEventListener("close", () => { const v = d.returnValue === "ok" ? (input ? d.querySelector("input").value.trim() : true) : null; d.remove(); resolve(v || null); });
  });
}
function menu(x, y, title, options) {
  return new Promise((resolve) => {
    document.querySelectorAll(".ctxmenu").forEach((m) => m.remove());
    const m = document.createElement("div"); m.className = "card ctxmenu";
    m.style.cssText = `position:fixed;left:${Math.min(x, innerWidth - 220)}px;top:${Math.min(y, innerHeight - 220)}px;z-index:70;padding:10px;width:210px`;
    m.innerHTML = `<div class="small muted" style="margin:0 4px 8px">${esc(title)}</div>` + options.map(([v, l, c]) => `<button class="btn sm ghost" style="width:100%;justify-content:flex-start;margin-bottom:4px" data-v="${v}"><span class="dot" style="background:${c}"></span>${esc(l)}</button>`).join("");
    document.body.appendChild(m);
    const close = (v) => { m.remove(); document.removeEventListener("mousedown", outside, true); resolve(v); };
    const outside = (e) => { if (!m.contains(e.target)) close(null); };
    setTimeout(() => document.addEventListener("mousedown", outside, true));
    m.querySelectorAll("[data-v]").forEach((b) => b.addEventListener("click", () => close(b.dataset.v)));
  });
}

/* --------------------------------------------------------------------------------- shell */
async function refreshStatus() {
  try {
    S.status = await api("/api/status");
    const s = S.status, peers = s.connected_peers.length;
    $("#nodeChip").innerHTML = `<span class="pill"><span class="dot ${peers ? "ok" : "warn"}"></span>${peers ? `${peers} peer link${peers > 1 ? "s" : ""}` : "No peers · saved locally"}</span>
      ${s.partitioned ? '<span class="pill" style="color:var(--amber)">✂ partition (demo)</span>' : ""}${s.paused ? '<span class="pill" style="color:var(--amber)">paused</span>' : ""}
      <span class="pill"><b>${esc(s.display_name)}</b><span class="muted">${esc(prettyType(s.role || "not enrolled"))}</span></span>
      <span class="pill mono" title="state digest: equal on two nodes = identical state"><i class="dot" style="background:${digestColor(s.digest)}"></i>${esc(String(s.digest).slice(0, 8))}</span>`;
  } catch (e) { $("#nodeChip").innerHTML = `<span class="pill"><span class="dot bad"></span>Local API unreachable</span>`; }
}
let pending = null;
function scheduleRender() { clearTimeout(pending); pending = setTimeout(render, 350); }
function connectWS() {
  const ws = new WebSocket((location.protocol === "https:" ? "wss://" : "ws://") + location.host + "/ws" + (S.token ? "?token=" + encodeURIComponent(S.token) : ""));
  ws.onmessage = (m) => { const d = JSON.parse(m.data); if (d.kind === "hello") return;
    S.feed.unshift(Object.assign({ at: Date.now() }, d)); S.feed = S.feed.slice(0, 80); refreshStatus();
    if (S.view === "demo") return;
    if (!document.querySelector("dialog[open], .ctxmenu") && !document.activeElement?.matches("input,textarea,select")) scheduleRender(); };
  ws.onclose = () => setTimeout(connectWS, 2000);
}
function go(view, detail = null) {
  document.querySelectorAll(".sidenav button").forEach((x) => x.classList.toggle("active", x.dataset.view === view));
  S.view = view; S.detail = detail; render(); $("#main").focus({ preventScroll: true });
}
document.querySelectorAll(".sidenav button").forEach((b) => b.addEventListener("click", () => go(b.dataset.view)));
async function render() {
  if (S.view !== "demo") DEMO.stop();
  try { await VIEWS[S.view]($("#main")); } catch (e) { $("#main").innerHTML = `<div class="errbox">Failed to load ${esc(S.view)}: ${esc(e.message)}</div>`; }
}
function head(title, sub, right = "") { return `<div class="pagehead"><div><h1>${title}</h1><div class="muted">${sub}</div></div><div class="sp"></div>${right}</div>`; }

/* --------------------------------------------------------------------------------- views */
const VIEWS = {};

/* ====================================================================== LIVE DEMO */
const STEPS = [
  ["Report from the field", "Volunteer <b>B</b> reports a family on a rooftop. It relays B→A and B→C→D with no internet."],
  ["Independent observation", "Responder <b>C</b> sees people on a roof nearby. The engine flags a likely duplicate."],
  ["Corroborate", "Coordinator <b>A</b> links the two reports. Confidence rises on every node."],
  ["Recommend & approve", "<b>A</b> runs min-cost-flow allocation locally and approves a boat (human in the loop)."],
  ["Network splits", "Links break into {A,B} | {C,D}. Both halves keep working, and both commit the <b>same boat</b>."],
  ["Heal & converge", "Links come back. All 4 nodes reach an identical state, and the double booking surfaces as a conflict."],
  ["Human resolution", "Coordinator <b>D</b> cancels its assignment. The fix propagates and the conflict clears everywhere."],
];
const DEMO = {
  timer: null, sockets: [], st: {}, ids: {}, labelOf: {}, ctx: {}, state: STEPS.map(() => ""), out: STEPS.map(() => []), kpi: {}, running: false, flash: {},
  url(k) { return S.cluster.find((n) => n.label === k).url; },
  get(k, p) { return api(p, {}, this.url(k)); },
  post(k, p, b) { return post(p, b, this.url(k)); },
  async wait(pred, timeout = 25000) { const t0 = performance.now(); while (performance.now() - t0 < timeout) { try { if (await pred()) return performance.now() - t0; } catch {} await sleep(60); } throw new Error("timed out"); },
  start() {
    if (this.timer) return;
    const tick = async () => {
      await Promise.all(S.cluster.map(async (n) => { try { this.st[n.label] = await this.get(n.label, "/api/overview"); this.ids[n.label] = this.st[n.label].status.node_id; this.labelOf[this.ids[n.label]] = n.label; } catch { this.st[n.label] = null; } }));
      this.drawTopo();
    };
    tick(); this.timer = setInterval(tick, 900);
    this.sockets = S.cluster.map((n) => { const ws = new WebSocket(n.url.replace("http", "ws") + "/ws"); ws.onmessage = (m) => this.onEvent(n.label, JSON.parse(m.data)); return ws; });
  },
  stop() { clearInterval(this.timer); this.timer = null; this.sockets.forEach((w) => { w.onclose = null; w.close(); }); this.sockets = []; },
  onEvent(at, d) {
    if (d.kind !== "event") return;
    const from = this.labelOf[d.origin] || short(d.origin), via = d.source === "local" ? null : (this.labelOf[d.source] || short(d.source));
    this.feed = [{ t: new Date(), at, from, via, type: d.type, hops: d.hops }, ...(this.feed || [])].slice(0, 60);
    this.flash[at] = Date.now(); this.drawFeed(); this.drawTopo();
  },
  drawTopo() {
    const el = $("#topo"); if (!el) return;
    const L = S.cluster.map((n) => n.label);
    const digests = L.map((k) => this.st[k]?.status.digest).filter(Boolean);
    const same = digests.length === L.length && new Set(digests).size === 1;
    const sp = $("#syncpill");
    if (sp) { sp.className = "syncpill " + (same ? "ok" : "div");
      sp.innerHTML = `<div class="ico">${same ? "✓" : "≠"}</div><div><div class="big">${same ? "All devices in sync" : `${new Set(digests).size} different states`}</div><div class="small muted">${same ? `identical state digest <span class="mono">${esc(digests[0].slice(0, 12))}</span>` : "devices diverged · will reconcile when links return"}</div></div>`; }
    el.innerHTML = L.map((k, i) => {
      const o = this.st[k], c = NODECOL[k] || "#2ee6c5"; let link = "";
      if (i < L.length - 1) { const nx = L[i + 1], up = o && this.ids[nx] && o.status.connected_peers.includes(this.ids[nx]);
        link = `<div class="link ${up ? "" : "down"}">${up ? '<span class="ok">⇄</span>' : '<span class="cut">✂</span>'}</div>`; }
      const fl = Date.now() - (this.flash[k] || 0) < 900;
      const card = !o ? `<div class="device down"><div class="hd"><div class="av" style="background:${c}">${k}</div><div><div class="nm">Node ${k}</div><div class="rl">unreachable</div></div></div></div>`
        : `<div class="device ${fl ? "flash" : ""}"><a class="open" href="${esc(this.url(k))}" target="_blank" rel="noopener" title="open this device's dashboard">open ↗</a>
          <div class="hd"><div class="av" style="background:${c}">${k}</div><div style="min-width:0"><div class="nm">${esc(o.status.display_name.replace(/^[A-D] - /, ""))}</div><div class="rl">${esc(prettyType(o.status.role))}</div></div></div>
          <div class="nums"><div><b>${o.events.applied || 0}</b><span>events</span></div><div><b>${o.open_incidents}</b><span>incidents</span></div><div><b style="color:${o.conflicts ? "var(--red)" : "inherit"}">${o.conflicts}</b><span>conflicts</span></div></div>
          <div class="digest"><i style="background:${digestColor(o.status.digest)}"></i>${esc(o.status.digest.slice(0, 12))}<span class="sp" style="flex:1"></span><span class="muted">${o.status.connected_peers.length} link${o.status.connected_peers.length === 1 ? "" : "s"}</span></div></div>`;
      return card + link; }).join("");
  },
  drawFeed() {
    const el = $("#dfeed"); if (!el) return;
    el.innerHTML = (this.feed || []).map((f, i) => `<div class="${i === 0 ? "fresh" : ""}"><span class="t">${f.t.toLocaleTimeString()}</span><span><b style="color:${NODECOL[f.at]}">${f.at}</b> ${f.via ? `received <b>${esc(prettyType(f.type))}</b> from ${esc(f.from)} via ${esc(f.via)} · ${f.hops} hop${f.hops === 1 ? "" : "s"}` : `signed <b>${esc(prettyType(f.type))}</b>`}</span></div>`).join("")
      || '<div class="empty">Waiting for events from the 4 devices…</div>';
  },
  drawSteps() {
    const el = $("#steps"); if (!el) return;
    el.innerHTML = STEPS.map(([t, d], i) => { const s = this.state[i], ready = i === 0 || this.state[i - 1] === "done";
      return `<li class="${s}"><div class="n">${s === "done" ? "✓" : s === "fail" ? "!" : i + 1}</div><div><div class="tt">${t}</div><div class="ds">${d}</div>${this.out[i].length ? `<div class="res">${this.out[i].join("")}</div>` : ""}</div>
        <div><button class="btn sm ${ready && s !== "done" ? "primary" : ""}" data-step="${i}" ${!ready || this.running ? "disabled" : ""}>${s === "done" ? "Re-run" : "Run"}</button></div></li>`; }).join("");
    el.querySelectorAll("[data-step]").forEach((b) => b.addEventListener("click", () => this.run(+b.dataset.step)));
    const k = this.kpi, kp = $("#kpi");
    if (kp) kp.innerHTML = [["relay", "ms to reach 2-hop device"], ["conf", "confidence after corroboration"], ["solver", "ms allocation solve"], ["conv", "s to converge after heal"], ["resolve", "ms conflict cleared everywhere"]]
      .map(([key, l]) => `<div><b>${k[key] ?? "—"}</b><span>${l}</span></div>`).join("");
    const ra = $("#runAll"); if (ra) ra.disabled = this.running;
  },
  log(i, html) { this.out[i].push(`<div>${html}</div>`); this.drawSteps(); },
  async run(i, chained = false) {
    if (this.running && !chained) return;
    this.running = true; this.state[i] = "run"; this.out[i] = []; this.drawSteps();
    try { await this.steps[i].call(this, i); this.state[i] = "done"; }
    catch (e) { this.state[i] = "fail"; this.log(i, `<span class="w">✗ ${esc(e.message)}</span>`); if (chained) throw e; }
    finally { if (!chained) this.running = false; this.drawSteps(); }
  },
  async runAll() {
    if (this.running) return; this.running = true;
    try { for (let i = 0; i < STEPS.length; i++) { await this.run(i, true); await sleep(1300); } toast("Story complete: every step verified live"); }
    catch { toast("Story stopped: see the failed step", true); }
    finally { this.running = false; this.drawSteps(); }
  },
  steps: [
    async function (i) {
      const r = await this.post("B", "/api/reports", { category: "stranded_people", title: "Family stranded on rooftop (SYNTHETIC)", description: "Two adults, three children waving from roof",
        lat: 12.97762, lon: 80.22266, accuracy_m: 15, location_source: "gps", severity: 5, people_affected: 5, needs: [{ resource_type: "boat", units: 1 }, { resource_type: "first_aid_kit", units: 2 }] });
      const iid = this.ctx.iid = r.event_id;
      this.log(i, `B signed report <span class="mono">${short(iid)}</span>`);
      const tD = await this.wait(async () => iid in (await this.get("D", "/api/state")).incidents);
      const ev = await this.get("D", "/api/events/" + iid);
      await this.wait(async () => iid in (await this.get("A", "/api/state")).incidents);
      this.kpi.relay = Math.round(tD);
      this.log(i, `reached <b>D</b> in <b>${Math.round(tD)} ms</b> via ${ev.relay.hops} hops (B→C→D) · reached A ✓`);
    },
    async function (i) {
      const r = await this.post("C", "/api/observations", { category: "stranded_people", description: "People on roof near canal, water at first floor", lat: 12.97781, lon: 80.22281, accuracy_m: 25, reported_urgency: 5 });
      const obs = this.ctx.obs = r.event_id;
      await this.wait(async () => obs in (await this.get("A", "/api/state")).observations);
      let m; await this.wait(async () => { m = (await this.get("A", "/api/duplicates")).find((d) => [d.a, d.b].includes(obs) && [d.a, d.b].includes(this.ctx.iid)); return m; });
      this.log(i, `A's engine suggests a duplicate · score <b>${m.score}</b>`);
      this.log(i, `<span class="muted">${m.explanation.map(esc).join(" · ")}</span>`);
    },
    async function (i) {
      await this.post("A", "/api/links", { source_id: this.ctx.obs, target_id: this.ctx.iid, relation: "DUPLICATE_OF", rationale: "same rooftop, confirmed by coordinator" });
      let a; await this.wait(async () => { a = (await this.get("D", "/api/incidents/" + this.ctx.iid)).assessment; return a.independent_sources >= 2; });
      this.kpi.conf = Math.round(a.confidence * 100) + "%";
      this.log(i, `on D: <b>${esc(LABELS[a.label]?.[0] || a.label)}</b> · confidence <b>${Math.round(a.confidence * 100)}%</b> from ${a.independent_sources} independent sources`);
    },
    async function (i) {
      const rec = await this.get("A", "/api/recommendations?algorithm=mincost");
      const boat = rec.recommendations.find((x) => x.incident_id === this.ctx.iid && x.resource_type === "boat");
      if (!boat) throw new Error("no feasible boat (restart the demo with --reset for a clean run)");
      this.kpi.solver = rec.compute_ms.toFixed(1);
      this.log(i, `${esc(rec.solver)} solved in <b>${rec.compute_ms.toFixed(1)} ms</b>: <b>${esc(boat.resource_name)}</b>, ETA ~${boat.eta_min} min`);
      boat.warnings.slice(0, 1).forEach((w) => this.log(i, `<span class="w">⚠ ${esc(w)}</span>`));
      await this.post("A", "/api/assignments/approve", { incident_id: this.ctx.iid, resource_id: boat.resource_id, units: 1, assignment_id: "asg-roof-" + Date.now().toString(36), note: "approved in live demo" });
      this.log(i, `coordinator A approved (signed, simulated dispatch) ✓`);
    },
    async function (i) {
      const left = ["A", "B"], right = ["C", "D"];
      for (const k of [...left, ...right]) await this.post(k, "/api/demo/partition", { isolate: (left.includes(k) ? right : left).map((o) => this.ids[o]) });
      await this.wait(async () => { const s = await this.get("B", "/api/status"); return !s.connected_peers.includes(this.ids.C); });
      this.log(i, `links B⇄C cut · <b>{A,B} | {C,D}</b>`);
      const r1 = await this.post("C", "/api/reports", { category: "stranded_people", title: "Residents trapped in school (SYNTHETIC)", lat: 12.98521, lon: 80.22271, severity: 5, people_affected: 12, needs: [{ resource_type: "boat", units: 1 }] });
      const r2 = await this.post("A", "/api/reports", { category: "stranded_people", title: "Elderly couple cut off by water (SYNTHETIC)", lat: 12.98756, lon: 80.22501, severity: 4, people_affected: 2, needs: [{ resource_type: "boat", units: 1 }] });
      this.ctx.right = r1.event_id; this.ctx.left = r2.event_id;
      await this.wait(async () => r1.event_id in (await this.get("D", "/api/state")).incidents);
      const rec = await this.get("D", "/api/recommendations?algorithm=mincost");
      const pick = rec.recommendations.find((x) => x.incident_id === r1.event_id && x.resource_type === "boat");
      if (!pick) throw new Error("no boat left to contend for (restart the demo with --reset)");
      const t = Date.now().toString(36); this.ctx.rightAsg = "asg-right-" + t;
      await this.post("A", "/api/assignments/approve", { incident_id: r2.event_id, resource_id: pick.resource_id, units: 1, assignment_id: "asg-left-" + t, note: "partition left" });
      await this.post("D", "/api/assignments/approve", { incident_id: r1.event_id, resource_id: pick.resource_id, units: 1, assignment_id: this.ctx.rightAsg, note: "partition right" });
      this.log(i, `A and D both assigned <b>${esc(pick.resource_name)}</b> without seeing each other`);
      const dA = (await this.get("A", "/api/status")).digest, dD = (await this.get("D", "/api/status")).digest;
      this.log(i, `states diverge: A <span class="mono" style="color:${digestColor(dA)}">${dA.slice(0, 8)}</span> ≠ D <span class="mono" style="color:${digestColor(dD)}">${dD.slice(0, 8)}</span>`);
    },
    async function (i) {
      const t0 = performance.now();
      await Promise.all(S.cluster.map((n) => this.post(n.label, "/api/demo/partition", { isolate: [] })));
      await this.wait(async () => { const ds = await Promise.all(S.cluster.map((n) => this.get(n.label, "/api/status"))); return new Set(ds.map((d) => d.digest)).size === 1; }, 60000);
      const s = (performance.now() - t0) / 1000; this.kpi.conv = s.toFixed(2);
      this.log(i, `all 4 devices identical after <b>${s.toFixed(2)} s</b>`);
      const conf = await this.get("B", "/api/conflicts");
      conf.forEach((c) => this.log(i, `<span class="w">⚠ conflict surfaced: ${esc(prettyType(c.kind))} · ${esc(c.title)}</span>`));
    },
    async function (i) {
      if (!this.ctx.rightAsg) throw new Error("run step 5 first");
      await this.post("D", `/api/assignments/${encodeURIComponent(this.ctx.rightAsg)}/cancel`, { reason: "boat already committed by Control Room" });
      const t = await this.wait(async () => (await Promise.all(S.cluster.map((n) => this.get(n.label, "/api/conflicts")))).every((c) => !c.length));
      this.kpi.resolve = Math.round(t);
      this.log(i, `D cancelled · conflict cleared on all devices in <b>${Math.round(t)} ms</b>`);
      const rec = await this.get("D", "/api/recommendations?algorithm=mincost");
      const alt = rec.recommendations.find((x) => x.incident_id === this.ctx.right);
      this.log(i, alt ? `new recommendation for the school: <b>${esc(alt.resource_name)}</b> (ETA ~${alt.eta_min} min)` : `<span class="w">no other boat feasible: listed as unmet demand for a human decision</span>`);
    },
  ],
};
VIEWS.demo = async (el) => {
  el.innerHTML = `<div class="hero"><div><div class="chips" style="margin-bottom:8px"><span class="badge b-teal">● LIVE</span><span class="badge b-muted">4 real nodes · TCP mesh · no internet</span></div>
      <h1>Operation Chennai Flood</h1><div class="sub">Four devices in a chain <b>A — B — C — D</b>. A and D are never directly connected: every message hops.</div></div>
      <div class="syncpill" id="syncpill"></div></div>
    <div class="topology" id="topo"></div>
    <div class="story">
      <div class="card"><div class="pagehead" style="margin-bottom:6px"><div><h2 style="margin:0">Demo story</h2><div class="small muted">Each step calls the devices' real APIs and verifies the result</div></div><div class="sp"></div>
        <button class="btn primary" id="runAll">▶ Run full story</button></div>
        <ol class="steps" id="steps"></ol>
        <div class="kpi" id="kpi"></div>
        <p class="hint">Measured live on this machine over localhost TCP (not radio range). For a clean re-run restart with <span class="mono">nexus demo --reset --seed-scenario</span>.</p></div>
      <div class="card"><h3>Live mesh traffic · all devices</h3><div class="feed" id="dfeed" style="max-height:640px"></div></div>
    </div>`;
  $("#runAll").addEventListener("click", () => DEMO.runAll());
  DEMO.drawSteps(); DEMO.drawFeed(); DEMO.drawTopo(); DEMO.start();
};

/* ====================================================================== OVERVIEW */
VIEWS.overview = async (el) => {
  const [o, inc, conf, bench, recent] = await Promise.all([api("/api/overview"), api("/api/incidents"), api("/api/conflicts"), api("/api/benchmarks"), api("/api/events?limit=14")]);
  const stat = (v, l, cls = "") => `<div class="card stat ${cls}"><div class="v">${v}</div><div class="l">${l}</div></div>`;
  const sevTotal = Object.values(o.severity).reduce((a, b) => a + b, 0) || 1;
  const local = o.delivery.local_only || 0;
  el.innerHTML = head("Overview", `Live state of this device · ${o.events.applied || 0} signed events · digest <span class="mono">${esc(o.status.digest.slice(0, 12))}</span>`) + `
    <div class="grid stats4">
      ${stat(o.open_incidents, "Open incidents", o.open_incidents ? "warn" : "")}
      ${stat(o.unassigned, "Awaiting a resource", o.unassigned ? "bad" : "ok")}
      ${stat(`${o.resources_available}<span class="muted" style="font-size:18px">/${o.resources_total}</span>`, "Resources available")}
      ${stat(o.connected_peers, `Peer links · ${o.known_peers} known`, o.connected_peers ? "ok" : "warn")}
      ${stat(o.conflicts, "Conflicts to resolve", o.conflicts ? "bad" : "ok")}
      ${stat(local, "My reports not delivered", local ? "warn" : "ok")}
      ${stat(o.alerts, "Security alerts", o.alerts ? "bad" : "ok")}
      ${stat(o.stale_resources, "Stale resource reports", o.stale_resources ? "warn" : "")}
    </div>
    <div class="grid" style="grid-template-columns:minmax(0,1.4fr) minmax(0,1fr);margin-top:16px">
      <div class="card flush"><h3>Priority incidents</h3><table><tbody>${inc.filter((i) => i.status.value !== "resolved").slice(0, 7).map((i) => `<tr class="click" data-inc="${i.id}"><td style="padding-left:20px;width:110px">${sev(i.severity.value)}</td><td><b>${esc(i.title)}</b><div class="small muted">${esc(prettyType(i.category))} · ${age(i.created_at)}</div></td><td>${label(i.assessment?.label)}</td><td style="padding-right:20px">${confBar(i.assessment?.confidence)}</td></tr>`).join("") || '<tr><td class="empty">No incidents yet. Use “Report incident”.</td></tr>'}</tbody></table></div>
      <div class="card"><h3>Severity mix</h3>${[5, 4, 3, 2, 1].map((s) => `<div style="display:grid;grid-template-columns:96px 1fr 24px;gap:10px;align-items:center;margin:9px 0">${sev(s)}<div class="bar ${s >= 5 ? "red" : s >= 3 ? "amber" : ""}"><i style="width:${(o.severity[s] / sevTotal) * 100}%"></i></div><b style="text-align:right">${o.severity[s]}</b></div>`).join("")}
        <h3 style="margin-top:20px">Verification</h3><div class="chips">${Object.entries(o.verification).map(([k, v]) => `${label(k)}<b style="margin-right:8px">${v}</b>`).join("") || '<span class="muted">no incidents</span>'}</div>
        <h3 style="margin-top:20px">Conflicts</h3>${conf.length ? conf.map((c) => `<div class="errbox">⚠ <b>${esc(prettyType(c.kind))}</b> · ${esc(c.title)}</div>`).join("") : '<div class="okbox">No open conflicts.</div>'}</div>
    </div>
    <div class="grid g2" style="margin-top:16px">
      <div class="card"><h3>Live activity on this device</h3><div class="feed">${S.feed.length ? feedHtml() : recent.map((e) => `<div><span class="t">L${e.lamport}</span><span><b>${esc(prettyType(e.type))}</b> <span class="mono muted">${short(e.event_id)}</span> · ${e.hops ? `${e.hops} hop(s)` : "signed here"}</span></div>`).join("") || feedHtml()}</div></div>
      <div class="card"><h3>Why NEXUS</h3>${comparisonHtml(bench)}</div>
    </div>`;
  el.querySelectorAll("[data-inc]").forEach((r) => r.addEventListener("click", () => openIncident(r.dataset.inc)));
};
function feedHtml() { return S.feed.length ? S.feed.slice(0, 30).map((f) => `<div><span class="t">${new Date(f.at).toLocaleTimeString()}</span><span>${f.kind === "event" ? `<b>${esc(prettyType(f.type))}</b> from <span class="mono">${short(f.origin)}</span> ${f.source === "local" ? "· signed here" : `via <span class="mono">${short(f.source)}</span> · ${f.hops ?? "?"} hop(s)`}` : `peer <span class="mono">${short(f.peer)}</span> ${esc(f.state)}`}</span></div>`).join("") : '<div class="empty">Waiting for events (live WebSocket)…</div>'; }
function comparisonHtml() {
  const rows = [["Works with no internet / cellular", "✗", "✓"], ["No central server to fail", "✗", "✓"], ["Multi-hop store-and-forward", "✗", "✓"],
    ["Duplicates linked, originals kept", "manual", "✓ explainable"], ["Confidence from independent sources", "manual", "✓"],
    ["Resource recommendations", "central", "✓ on-device"], ["Split-brain double booking detected", "n/a", "✓ on reconnect"]];
  return `<table class="cmp"><thead><tr><th>Capability</th><th>Centralised</th><th>NEXUS</th></tr></thead><tbody>${rows.map((r) => `<tr>${r.map((c) => `<td>${esc(c)}</td>`).join("")}</tr>`).join("")}</tbody></table>`;
}

/* ====================================================================== MAP */
function projector(graph, w, h, pad = 40) {
  const pts = Object.values(graph.nodes); const lats = pts.map((p) => p[0]), lons = pts.map((p) => p[1]);
  const [a, b, c, d] = [Math.min(...lats) - 0.0008, Math.max(...lats) + 0.0008, Math.min(...lons) - 0.0008, Math.max(...lons) + 0.0008];
  const cosl = Math.cos(((a + b) / 2) * Math.PI / 180);
  const kx = (w - 2 * pad) / ((d - c) * cosl), ky = (h - 2 * pad) / (b - a), k = Math.min(kx, ky);
  const ox = (w - (d - c) * cosl * k) / 2, oy = (h - (b - a) * k) / 2;
  return { x: (lon) => ox + (lon - c) * cosl * k, y: (lat) => h - (oy + (lat - a) * k), inv: (x, y) => [a + (h - y - oy) / k, c + (x - ox) / (cosl * k)], k };
}
VIEWS.map = async (el) => {
  const [m, rec] = await Promise.all([api("/api/map"), api("/api/recommendations?algorithm=" + S.algo)]);
  if (!m.graph) { el.innerHTML = head("Incident Map", "") + '<div class="warnbox">No offline map on this device. Reporting still works: enter coordinates manually.</div>'; return; }
  const W = 1000, H = 640, P = projector(m.graph, W, H);
  const cs = getComputedStyle(document.documentElement), roadCol = cs.getPropertyValue("--map-road").trim(), bg = cs.getPropertyValue("--map-bg").trim();
  const segs = m.graph.segments.map((s) => { const [a, b] = [m.graph.nodes[s.a], m.graph.nodes[s.b]]; const st = ROAD[s.status];
    const fp = !st && s.flood_prone; const col = st ? st[0] : fp ? "#8a6a2e" : roadCol; const w = (st ? st[2] : 3) + (s.class === "arterial" ? 2 : 0);
    return `<line class="seg" data-seg="${s.id}" data-name="${esc(s.name)}" x1="${P.x(a[1])}" y1="${P.y(a[0])}" x2="${P.x(b[1])}" y2="${P.y(b[0])}" stroke="${col}" stroke-width="${w}" stroke-dasharray="${st ? st[1] : fp ? "2 5" : "0"}" stroke-linecap="round"><title>${esc(s.name)} · ${esc(s.status)}${s.flood_prone ? " (flood-prone)" : ""} · click to report</title></line>`; }).join("");
  const routes = (rec.recommendations || []).filter((r) => r.route && r.route.found).map((r) => { const pts = r.route.nodes.map((n) => m.graph.nodes[n]).map((p) => `${P.x(p[1])},${P.y(p[0])}`).join(" ");
    return `<polyline points="${pts}" fill="none" stroke="#a78bfa" stroke-width="3" stroke-dasharray="2 7" stroke-linecap="round"><title>Recommended (not approved): ${esc(r.resource_name)} → ${esc(r.incident_title)} · ETA ${r.eta_min} min · not verified safe</title></polyline>`; }).join("");
  const radius = (acc) => Math.max(5, acc * P.k / 111000);
  const incs = m.incidents.map((i) => { const x = P.x(i.location.lon), y = P.y(i.location.lat); const col = i.status === "resolved" ? "#7d8ba3" : SEVCOL[i.severity];
    return `<g class="inc" data-inc="${i.id}" style="cursor:pointer">${i.severity >= 5 && i.status !== "resolved" ? `<circle class="ping" cx="${x}" cy="${y}" r="10" fill="none" stroke="${col}" stroke-width="2"/>` : ""}
      <circle cx="${x}" cy="${y}" r="${radius(i.location.accuracy_m)}" fill="${col}" opacity=".12"/>
      <circle cx="${x}" cy="${y}" r="12" fill="${col}" stroke="${bg}" stroke-width="3"/><text x="${x}" y="${y + 4.5}" text-anchor="middle" font-size="12" font-weight="800" fill="#0b0f18">${i.severity}</text>
      ${i.label === "conflicting" ? `<text x="${x + 13}" y="${y - 9}" font-size="14" fill="#ff5a67">⚠</text>` : ""}<title>${esc(i.title)} · severity ${i.severity} · ${esc(i.label)} · ±${i.location.accuracy_m} m</title></g>`; }).join("");
  const obs = m.observations.map((o) => `<circle cx="${P.x(o.location.lon)}" cy="${P.y(o.location.lat)}" r="4.5" fill="${o.stance === "contradicts" ? "#ff5a67" : o.source_type === "model" ? "#a78bfa" : "#e8eef8"}" stroke="${bg}" stroke-width="2"><title>${esc(o.source_type)} observation (${esc(o.stance)})</title></circle>`).join("");
  const ICON = { boat: "⛵", medical_team: "✚", first_aid_kit: "+", vehicle: "🚙", shelter: "⌂", rescue_team: "R" };
  const res = m.resources.map((r) => { const x = P.x(r.location.lon), y = P.y(r.location.lat);
    return `<g><rect x="${x - 12}" y="${y - 12}" width="24" height="24" rx="7" fill="${r.available ? "#2ee6c5" : "#4a5670"}" stroke="${bg}" stroke-width="2.5"/><text x="${x}" y="${y + 4.5}" text-anchor="middle" font-size="12" font-weight="800" fill="#04201b">${ICON[r.type] || "•"}</text><title>${esc(r.name)} (${esc(r.type)}) · ${r.available ? "available" : "unavailable"}</title></g>`; }).join("");
  const list = [...m.incidents].sort((a, b) => (a.status === "resolved") - (b.status === "resolved") || b.severity - a.severity);
  el.innerHTML = head("Incident Map", "Click the map to report at that spot · click a road to report its status", `<span class="badge b-amber">Synthetic road grid · not real geometry</span>`) + `
    <div class="maplayout"><div><div class="mapwrap"><svg id="mapsvg" viewBox="0 0 ${W} ${H}" role="img" aria-label="Offline map with incidents, resources and road status">${segs}${routes}${obs}${res}${incs}</svg></div>
      <div class="legend"><span><span class="dot" style="background:#ff5a67"></span>incident (number = severity)</span><span><span class="dot" style="background:#2ee6c5;border-radius:3px"></span>resource</span>
        <span><svg width="26" height="6"><line x1="0" y1="3" x2="26" y2="3" stroke="#ff5a67" stroke-width="4"/></svg>blocked</span><span><svg width="26" height="6"><line x1="0" y1="3" x2="26" y2="3" stroke="#5aa9ff" stroke-width="4" stroke-dasharray="7 5"/></svg>flooded</span>
        <span><svg width="26" height="6"><line x1="0" y1="3" x2="26" y2="3" stroke="#8a6a2e" stroke-width="3" stroke-dasharray="2 5"/></svg>flood-prone</span><span><svg width="26" height="6"><line x1="0" y1="3" x2="26" y2="3" stroke="#a78bfa" stroke-width="3" stroke-dasharray="2 7"/></svg>suggested route (not verified safe)</span></div></div>
      <div class="card flush maplist"><h3>${list.length} incident${list.length === 1 ? "" : "s"}</h3><div style="margin-top:8px">${list.map((i) => `<div class="row" data-inc="${i.id}"><span class="dot" style="background:${SEVCOL[i.severity]};margin-top:7px"></span><div style="min-width:0"><div style="font-weight:600">${esc(i.title)}</div><div class="small muted">${esc(prettyType(i.category))} · sev ${i.severity}</div><div style="margin-top:4px">${label(i.label)}</div></div></div>`).join("") || '<div class="empty">No incidents. Click the map to report one.</div>'}</div></div></div>`;
  const svg = $("#mapsvg");
  el.querySelectorAll("[data-inc]").forEach((g) => g.addEventListener("click", (e) => { e.stopPropagation(); openIncident(g.dataset.inc); }));
  svg.querySelectorAll(".seg").forEach((l) => l.addEventListener("click", async (e) => { e.stopPropagation();
    const st = await menu(e.clientX, e.clientY, `Road status · ${l.dataset.name}`, [["blocked", "Blocked", "#ff5a67"], ["flooded", "Flooded", "#5aa9ff"], ["passable", "Passable", "#3ddc84"], ["unknown", "Unknown", "#7d8ba3"]]);
    if (!st) return;
    try { await post("/api/roads/" + encodeURIComponent(l.dataset.seg), { status: st, note: "dashboard" }); toast(`Road marked ${st}: signed and shared`); render(); } catch (err) { toast(err.message, true); } }));
  svg.addEventListener("click", (e) => { const pt = svg.createSVGPoint(); pt.x = e.clientX; pt.y = e.clientY; const p = pt.matrixTransform(svg.getScreenCTM().inverse());
    const [lat, lon] = P.inv(p.x, p.y); openReport(lat, lon); });
};

/* ====================================================================== INCIDENTS */
function openIncident(id) { go("incidents", id); }
VIEWS.incidents = async (el) => {
  const [inc, dup] = await Promise.all([api("/api/incidents"), api("/api/duplicates")]);
  const rows = inc.map((i) => `<tr class="click ${S.detail === i.id ? "pulse" : ""}" data-inc="${i.id}"><td style="padding-left:20px">${sev(i.severity.value)}${i.severity.conflicted ? ' <span class="badge b-red">⚠</span>' : ""}</td>
    <td><b>${esc(i.title)}</b><div class="small muted">${esc(prettyType(i.category))} · ${age(i.created_at)} · ${esc(prettyType(i.reporter_role))}</div></td>
    <td>${label(i.assessment?.label)}<div class="small muted" style="margin-top:3px">${i.assessment?.independent_sources ?? 0} independent source(s)</div></td><td>${confBar(i.assessment?.confidence)}</td>
    <td style="padding-right:20px">${esc(prettyType(i.status.value))}${i.status.conflicted ? ' <span class="badge b-red">conflict</span>' : ""}<div class="small muted">${i.assignments.filter((a) => a.state === "approved").length} approved</div></td></tr>`).join("");
  el.innerHTML = head("Incidents", "Evidence, corroboration and uncertainty. Corroborated is not proven, and a signature proves who wrote it, not that it is true.") + `
    <div class="split"><div><div class="card flush" style="overflow-x:auto"><table><thead><tr><th style="padding-left:20px">Severity</th><th>Incident</th><th>Verification</th><th>Confidence</th><th>Status</th></tr></thead><tbody>${rows || '<tr><td colspan="5" class="empty">No incidents.</td></tr>'}</tbody></table></div>
      <div class="card" style="margin-top:16px"><h3>Possible duplicates · suggestions, never auto-merged</h3>${dup.length ? dup.map((d) => `<div class="item"><div><b class="mono">${short(d.a)}</b> ↔ <b class="mono">${short(d.b)}</b> <span class="badge b-blue">score ${d.score}</span></div><div class="small muted" style="margin:4px 0 8px">${d.explanation.map(esc).join(" · ")}</div>
        <div class="chips"><button class="btn sm primary" data-link="${d.a}|${d.b}|DUPLICATE_OF">Confirm duplicate</button><button class="btn sm" data-link="${d.a}|${d.b}|CORROBORATES">Corroborates</button></div></div>`).join("") : '<div class="empty">No candidates within the distance/time window.</div>'}</div></div>
      <div id="incDetail" class="card" style="position:sticky;top:80px">${S.detail ? "Loading…" : '<div class="empty">Select an incident to see its evidence, timeline and provenance.</div>'}</div></div>`;
  el.querySelectorAll("[data-inc]").forEach((r) => r.addEventListener("click", () => { S.detail = r.dataset.inc; renderIncidentDetail(); }));
  el.querySelectorAll("[data-link]").forEach((b) => b.addEventListener("click", async () => { const [s, t, rel] = b.dataset.link.split("|");
    try { await post("/api/links", { source_id: t, target_id: s, relation: rel, rationale: "confirmed by operator from engine suggestion" }); toast("Link signed (originals kept)"); render(); } catch (e) { toast(e.message, true); } }));
  if (S.detail) renderIncidentDetail();
};
async function renderIncidentDetail() {
  const box = $("#incDetail"); if (!box) return;
  const d = await api("/api/incidents/" + S.detail); const i = d.incident, a = d.assessment;
  box.innerHTML = `<h2>${esc(i.title)}</h2><div class="chips">${sev(i.severity.value)} ${label(a.label)} <span class="badge b-muted">${esc(prettyType(i.category))}</span> <span class="badge b-muted">${esc(prettyType(i.status.value))}</span></div>
    ${i.status.conflicted || i.severity.conflicted ? '<div class="errbox">⚠ Concurrent conflicting updates. Resolve them in Coordination before acting.</div>' : ""}
    <div style="margin:14px 0">${confBar(a.confidence)}</div>
    <dl class="kv"><dt>Description</dt><dd>${esc(i.description) || '<span class="muted">—</span>'}</dd><dt>Location</dt><dd>${i.location.lat.toFixed(5)}, ${i.location.lon.toFixed(5)} · ±${i.location.accuracy_m} m · ${esc(i.location.source)}</dd>
      <dt>Reported</dt><dd>${age(i.created_at)} by <span class="mono">${short(i.created_by)}</span> (${esc(prettyType(i.reporter_role))})</dd><dt>People</dt><dd>${esc(i.people_affected.value ?? "unknown")}</dd>
      <dt>Needs</dt><dd>${(i.needs.value || []).map((n) => `${n.units} × ${esc(prettyType(n.resource_type))}`).join(", ") || "—"}</dd><dt>Linked reports</dt><dd>${a.cluster_size}</dd></dl>
    <h3 style="margin-top:18px">Why this confidence</h3><ul class="small" style="margin:0;padding-left:18px">${a.factors.map((f) => `<li>${esc(f)}</li>`).join("")}</ul>
    <h3 style="margin-top:18px">Observations · ${d.observations.length}</h3>${d.observations.map((o) => `<div class="item small"><span class="badge ${o.stance === "contradicts" ? "b-red" : o.source_type === "model" ? "b-violet" : "b-muted"}">${esc(o.source_type)} · ${esc(o.stance)}</span> ${esc(o.description)} <span class="muted">· ${age(o.created_at)}</span>${o.detection ? `<div class="muted">model ${esc(o.detection.model_id)} · ${esc(o.detection.detection_class)} × ${o.detection.count} · score ${(o.detection.confidence_permille / 10).toFixed(1)}%</div>` : ""}</div>`).join("") || '<p class="muted small">None.</p>'}
    ${d.links.length ? `<h3 style="margin-top:18px">Links</h3>${d.links.map((l) => `<div class="item small">${esc(prettyType(l.relation))} <span class="mono">${short(l.source)} → ${short(l.target)}</span> ${l.active ? `<button class="btn sm ghost" data-unlink="${l.id}">Split</button>` : '<span class="badge b-muted">removed</span>'}</div>`).join("")}` : ""}
    <h3 style="margin-top:18px">Timeline & provenance</h3><ul class="timeline">${d.timeline.map((t) => `<li><b>${esc(t.summary)}</b><div class="small muted">${age(t.at)} · ${esc(prettyType(t.role))} · ${t.hops ? `arrived via ${t.hops} hop(s)` : "created on this device"}</div></li>`).join("")}</ul>
    <h3 style="margin-top:18px">Actions</h3><div class="chips">
      <button class="btn sm" data-obs="supports">+ Supporting observation</button><button class="btn sm" data-obs="contradicts">Report contradiction</button></div>
    <div class="chips" style="margin-top:8px">${["under_review", "corroborated", "disputed", "resolved", "reopened"].map((s) => `<button class="btn sm ghost" data-status="${s}">${prettyType(s)}</button>`).join("")}</div>`;
  box.querySelectorAll("[data-status]").forEach((b) => b.addEventListener("click", async () => { try { await post(`/api/incidents/${i.id}/update`, { status: b.dataset.status, note: "dashboard" }); toast("Update signed"); render(); } catch (e) { toast(e.message, true); } }));
  box.querySelectorAll("[data-obs]").forEach((b) => b.addEventListener("click", async () => { const txt = await ask(b.dataset.obs === "supports" ? "Supporting observation" : "Contradicting observation", { placeholder: "What did you see?", ok: "Sign & send" }); if (!txt) return;
    try { await post("/api/observations", { incident_id: i.id, category: i.category, description: txt, lat: i.location.lat, lon: i.location.lon, accuracy_m: 50, reported_urgency: i.severity.value, stance: b.dataset.obs }); toast("Observation signed"); render(); } catch (e) { toast(e.message, true); } }));
  box.querySelectorAll("[data-unlink]").forEach((b) => b.addEventListener("click", async () => { try { await post(`/api/links/${b.dataset.unlink}/unlink`, { reason: "manual split by operator" }); toast("Link removed"); render(); } catch (e) { toast(e.message, true); } }));
}

/* ====================================================================== RESOURCES */
VIEWS.resources = async (el) => {
  const inv = await api("/api/resources");
  const me = S.status.node_id;
  el.innerHTML = head("Resources", "Availability as last reported by each owner. Stale or conflicting entries are left out of recommendations.") + `
    <div class="card flush"><table><thead><tr><th style="padding-left:20px">Resource</th><th>Type</th><th>Capacity</th><th>Availability</th><th>Updated</th><th>Owner</th><th></th></tr></thead><tbody>
    ${inv.map((r) => `<tr><td style="padding-left:20px"><b>${esc(r.name)}</b><div class="mono muted">${esc(r.id)}</div></td><td>${esc(prettyType(r.type))}</td><td>${esc(r.capacity)}</td>
      <td>${r.conflicted ? '<span class="badge b-red">⚠ conflicting</span>' : r.available ? '<span class="badge b-green">available</span>' : '<span class="badge b-muted">unavailable</span>'}</td>
      <td>${r.age_min > 120 ? `<span class="badge b-amber">${r.age_min} min · stale</span>` : r.age_min + " min ago"}</td><td class="mono">${r.owner === me ? "this device" : short(r.owner)}</td>
      <td style="padding-right:20px">${r.owner === me || isCoord() ? `<button class="btn sm ghost" data-toggle="${esc(r.id)}" data-av="${r.available}">${r.available ? "Mark unavailable" : "Mark available"}</button>` : ""}</td></tr>`).join("") || '<tr><td colspan="7" class="empty">No resources advertised.</td></tr>'}</tbody></table></div>
    <div class="card" style="margin-top:16px"><h3>Advertise a resource from this device</h3><form id="resForm" style="gap:10px;display:grid;grid-template-columns:repeat(auto-fit,minmax(140px,1fr))">
      <input class="inp" name="resource_id" placeholder="id, e.g. boat-9" required><select class="inp" name="resource_type">${["boat", "vehicle", "rescue_team", "medical_team", "first_aid_kit", "shelter", "comm_equipment", "food_water", "generator"].map((t) => `<option value="${t}">${prettyType(t)}</option>`).join("")}</select>
      <input class="inp" name="name" placeholder="name" required><input class="inp" name="capacity" type="number" value="1" min="1"><input class="inp" name="lat" type="number" step="0.00001" value="12.98" required><input class="inp" name="lon" type="number" step="0.00001" value="80.22" required>
      <button class="btn primary">Advertise</button></form></div>`;
  el.querySelectorAll("[data-toggle]").forEach((b) => b.addEventListener("click", async () => { try { await post(`/api/resources/${b.dataset.toggle}/update`, { available: b.dataset.av !== "true" }); toast("Resource update signed"); render(); } catch (e) { toast(e.message, true); } }));
  $("#resForm").addEventListener("submit", async (e) => { e.preventDefault(); const f = Object.fromEntries(new FormData(e.target));
    try { await post("/api/resources", Object.assign(f, { capacity: +f.capacity, lat: +f.lat, lon: +f.lon })); toast("Resource advertised"); render(); } catch (err) { toast(err.message, true); } });
};

/* ====================================================================== COORDINATION */
VIEWS.coordination = async (el) => {
  const [rec, cmp, conf] = await Promise.all([api("/api/recommendations?algorithm=" + S.algo), api("/api/allocation/compare"), api("/api/conflicts")]);
  const num = (v) => typeof v === "number" ? v.toFixed(2) : v;
  el.innerHTML = head("Coordination", "Explainable, provisional recommendations. Nothing is dispatched until a coordinator approves it.",
    `<select class="inp" id="algo"><option value="mincost" ${S.algo === "mincost" ? "selected" : ""}>Min-cost flow (optimised)</option><option value="greedy" ${S.algo === "greedy" ? "selected" : ""}>Greedy baseline</option></select>`) + `
    ${!isCoord() ? `<div class="warnbox">Your role (${esc(prettyType(role()))}) can review recommendations but not approve them.</div>` : ""}
    ${conf.length ? `<div class="card" style="margin-bottom:16px;border-color:color-mix(in srgb,var(--red) 40%,transparent)"><h3 style="color:var(--red)">Conflicts needing a human · ${conf.length}</h3>${conf.map((c) => `<div class="item"><b>⚠ ${esc(prettyType(c.kind))}</b> · ${esc(c.title)} ${c.field ? `· field <b>${esc(c.field)}</b>` : ""} ${c.capacity != null ? `· capacity ${c.capacity}, approved ${c.approved_units}` : ""} ${c.concurrent ? '<span class="badge b-amber">made during a network split</span>' : ""}
      <div class="small" style="margin-top:6px">${c.heads.map((h) => `<div style="display:flex;gap:8px;align-items:center;margin:6px 0">• ${h.value !== undefined ? `value <b>${esc(JSON.stringify(h.value))}</b>` : ""} ${h.assignment_id ? `<b>${esc(h.assignment_id)}</b> → ${esc(h.resource_id || "")}` : ""} <span class="mono muted">${short(h.event_id)}</span>
        ${isCoord() ? (h.assignment_id ? `<button class="btn sm danger" data-cancel="${esc(h.assignment_id)}">Cancel this one</button>` : `<button class="btn sm" data-resolve="${esc(c.key)}" data-chosen="${h.event_id}">Keep this value</button>`) : ""}</div>`).join("")}</div></div>`).join("")}</div>` : ""}
    <div class="card"><div class="chips" style="margin-bottom:6px"><h3 style="margin:0">Recommendations</h3><span class="badge b-violet">${esc(rec.solver)}</span><span class="badge b-muted">${rec.compute_ms.toFixed(1)} ms</span><span class="badge b-muted">objective ${rec.objective.toFixed(1)}</span></div>
      ${rec.recommendations.map((r) => `<div class="item"><div class="chips"><b>${esc(r.resource_name)}</b><span class="muted">→</span><b>${esc(r.incident_title)}</b> ${label(r.verification)} <span class="badge b-muted">ETA ~${r.eta_min} min · ${r.distance_km} km</span><span class="badge b-muted">urgency ${r.urgency}</span></div>
        <div class="small" style="margin:6px 0;color:var(--text2)">${esc(r.rationale)}</div>${r.warnings.map((w) => `<div class="small" style="color:var(--amber);margin:2px 0">⚠ ${esc(w)}</div>`).join("")}
        <details class="small"><summary>Alternatives & assumptions</summary><ul>${r.alternatives.map((a) => `<li>${esc(a.name)}: ${a.eta_min != null ? "ETA " + a.eta_min + " min · " : ""}${esc(a.why_not)}</li>`).join("") || "<li>No other compatible resource.</li>"}</ul><ul>${r.assumptions.map((a) => `<li>${esc(a)}</li>`).join("")}</ul></details>
        <div class="chips">${isCoord() ? `<button class="btn primary sm" data-approve="${r.incident_id}|${esc(r.resource_id)}|${r.units}">Approve (simulated)</button>` : ""} ${canPropose() ? `<button class="btn sm" data-propose="${r.incident_id}|${esc(r.resource_id)}|${r.units}">Publish as proposal</button>` : ""}</div></div>`).join("") || '<div class="empty">No open needs or no feasible resources.</div>'}</div>
    <div class="grid g2" style="margin-top:16px"><div class="card"><h3>Unmet demand</h3>${rec.unmet.map((u) => `<div class="warnbox"><b>${esc(u.incident_title)}</b>: ${u.units_short} × ${esc(prettyType(u.resource_type))} short<div class="small muted">${u.reasons.map(esc).join("; ")}</div></div>`).join("") || '<div class="okbox">Every known need has a feasible recommendation.</div>'}
      ${rec.excluded_resources.length ? `<h3 style="margin-top:16px">Excluded resources</h3>${rec.excluded_resources.map((x) => `<div class="small">• ${esc(x.name)}: ${esc(x.reason)}</div>`).join("")}` : ""}</div>
      <div class="card"><h3>Greedy vs optimised · live state</h3><table class="cmp"><thead><tr><th></th><th>Greedy</th><th>Min-cost</th></tr></thead><tbody>${["objective", "weighted_travel_min", "unmet_units", "compute_ms", "solver"].map((k) => `<tr><td>${prettyType(k)}</td><td>${esc(num(cmp.greedy[k]))}</td><td>${esc(num(cmp.mincost[k]))}</td></tr>`).join("")}</tbody></table><p class="hint">Lower objective = less urgency-weighted delay and unmet demand.</p></div></div>`;
  $("#algo").addEventListener("change", (e) => { S.algo = e.target.value; render(); });
  el.querySelectorAll("[data-approve]").forEach((b) => b.addEventListener("click", async () => { const [i, r, u] = b.dataset.approve.split("|");
    try { await post("/api/assignments/approve", { incident_id: i, resource_id: r, units: +u, note: "approved in dashboard" }); toast("Assignment approved and signed (simulated)"); render(); } catch (e) { toast(e.message, true); } }));
  el.querySelectorAll("[data-propose]").forEach((b) => b.addEventListener("click", async () => { const [i, r, u] = b.dataset.propose.split("|");
    try { await post("/api/agents/coordination/propose", { incident_id: i, resource_id: r, units: +u, algorithm: S.algo }); toast("Proposal published"); } catch (e) { toast(e.message, true); } }));
  el.querySelectorAll("[data-cancel]").forEach((b) => b.addEventListener("click", async () => { const why = await ask("Cancel assignment", { value: "resource already committed elsewhere", ok: "Cancel assignment" }); if (!why) return;
    try { await post(`/api/assignments/${encodeURIComponent(b.dataset.cancel)}/cancel`, { reason: why }); toast("Cancellation signed"); render(); } catch (e) { toast(e.message, true); } }));
  el.querySelectorAll("[data-resolve]").forEach((b) => b.addEventListener("click", async () => { const note = await ask("Resolve conflict", { value: "verified by radio", ok: "Resolve" }); if (!note) return;
    try { await post("/api/conflicts/resolve", { conflict_key: b.dataset.resolve, chosen_event_id: b.dataset.chosen, note }); toast("Resolution signed"); render(); } catch (e) { toast(e.message, true); } }));
};

/* ====================================================================== VISION */
VIEWS.vision = async (el) => {
  const v = await api("/api/vision");
  el.innerHTML = head("Edge Vision", "On-device ONNX inference. Only detection metadata is shared, never pixels.") + `
    <div class="grid g2"><div class="card"><h3>Model</h3>${v.available ? `<div class="okbox">✓ ${esc(v.model_id)} ${esc(v.model_version)} · ${esc(v.provider)}</div>` : `<div class="warnbox">Model not loaded: ${esc(v.reason)}<br>Start with <span class="mono">NEXUS_MODEL=/path/model.onnx</span>. Manual reporting is unaffected.</div>`}
      <dl class="kv small" style="margin-top:12px"><dt>Classes</dt><dd>${esc((v.classes || []).join(", ") || "—")}</dd><dt>Input</dt><dd>${esc((v.input_size || []).join("×") || "—")}</dd><dt>Threshold</dt><dd>${esc(v.threshold ?? "—")}</dd><dt>Inferences</dt><dd>${esc(v.inferences ?? 0)}</dd><dt>Latency p50 / p95</dt><dd>${esc(v.p50_ms ?? "—")} / ${esc(v.p95_ms ?? "—")} ms</dd></dl>
      <p class="hint">Scores are model confidence, not probability of danger. Detections need human review.</p></div>
      <div class="card"><h3>Analyse an image</h3><form id="visForm" class="form" style="padding:0"><input type="file" name="file" accept="image/*" required ${v.available ? "" : "disabled"}>
        <div class="row2"><label>Lat <input name="lat" type="number" step="0.00001" value="12.9776"></label><label>Lon <input name="lon" type="number" step="0.00001" value="80.2226"></label></div>
        <label style="flex-direction:row;align-items:center;gap:8px"><input type="checkbox" name="publish" value="true" style="min-height:0"> Publish detections as a signed observation</label><button class="btn primary" ${v.available ? "" : "disabled"}>Run local inference</button></form>
        <canvas id="visCanvas" style="max-width:100%;margin-top:12px;border-radius:10px"></canvas><div id="visOut"></div></div></div>`;
  const form = $("#visForm"); if (!form) return;
  form.addEventListener("submit", async (e) => { e.preventDefault(); const fd = new FormData(form); const file = fd.get("file"); if (!fd.get("publish")) fd.set("publish", "false");
    try { const r = await post("/api/vision/detect", fd); const res = r.result; const img = new Image(); img.onload = () => { const c = $("#visCanvas"); c.width = img.width; c.height = img.height; const g = c.getContext("2d"); g.drawImage(img, 0, 0);
        g.lineWidth = Math.max(2, img.width / 300); g.font = `${Math.max(12, img.width / 50)}px sans-serif`; res.detections.forEach((d) => { g.strokeStyle = "#2ee6c5"; g.strokeRect(d.box[0], d.box[1], d.box[2] - d.box[0], d.box[3] - d.box[1]); g.fillStyle = "#2ee6c5"; g.fillText(`${d.class} ${(d.confidence * 100).toFixed(0)}%`, d.box[0] + 3, d.box[1] + 16); }); };
      img.src = URL.createObjectURL(file);
      $("#visOut").innerHTML = `<p class="small">${res.detections.length} detection(s) · ${res.latency_ms} ms · sha256 <span class="mono">${esc(res.image_sha256.slice(0, 16))}…</span> ${r.published_event_id ? `· published <span class="mono">${short(r.published_event_id)}</span>` : ""}</p>${res.warnings.map((w) => `<div class="warnbox small">${esc(w)}</div>`).join("")}`;
    } catch (err) { toast(err.message, true); } });
};

/* ====================================================================== MESH */
VIEWS.mesh = async (el) => {
  const p = await api("/api/peers"); const W = 640, H = 340, cx = W / 2, cy = H / 2;
  const peers = p.peers; const n = Math.max(peers.length, 1);
  const nodesSvg = peers.map((x, k) => { const ang = (2 * Math.PI * k) / n - Math.PI / 2, R = 125; const px = cx + R * Math.cos(ang), py = cy + R * Math.sin(ang);
    return `<line x1="${cx}" y1="${cy}" x2="${px}" y2="${py}" stroke="${x.connected ? "#2ee6c5" : "#4a5670"}" stroke-width="${x.connected ? 3 : 1.5}" stroke-dasharray="${x.connected ? "8 6" : "3 6"}">${x.connected ? '<animate attributeName="stroke-dashoffset" from="28" to="0" dur="1s" repeatCount="indefinite"/>' : ""}</line>
      <circle cx="${px}" cy="${py}" r="24" fill="var(--surface2)" stroke="${x.connected ? "#2ee6c5" : "#4a5670"}" stroke-width="2"/><text x="${px}" y="${py + 4}" text-anchor="middle" font-size="11" font-family="monospace" fill="currentColor">${short(x.node_id).slice(0, 4)}</text>
      <text x="${px}" y="${py + 42}" text-anchor="middle" font-size="12" fill="currentColor">${esc((x.member?.display_name || x.display_name || "").slice(0, 22))}</text>`; }).join("");
  el.innerHTML = head("Mesh", "Direct, authenticated, encrypted links of this device. Messages reach further devices by store-and-forward over these links.") + `
    <div class="grid g2"><div class="card topo"><svg viewBox="0 0 ${W} ${H}" role="img" aria-label="Peer topology" style="color:var(--text)">${nodesSvg}<circle cx="${cx}" cy="${cy}" r="30" fill="#2ee6c5"/><text x="${cx}" y="${cy + 4}" text-anchor="middle" font-size="12" font-weight="800" fill="#04201b">THIS</text></svg>
      <div class="legend"><span><b style="color:#2ee6c5">━</b> connected · Noise-style encrypted</span><span>┅ known, out of range</span></div></div>
      <div class="card"><h3>Connect to a peer</h3><form id="connForm" class="chips"><input class="inp" name="address" placeholder="192.168.43.12:47800" required style="flex:1"><button class="btn primary">Connect</button></form>
        <p class="hint">On a hotspot / shared Wi-Fi, start nodes with <span class="mono">--discovery</span> to find peers automatically.</p>
        <h3 style="margin-top:20px">Fault injection (demo)</h3><p class="small muted">Simulate radio range loss: this device stops talking to the selected peers.</p>
        <div class="chips">${p.members.filter((m) => m.node_id !== p.self).map((m) => `<label class="pill" style="cursor:pointer"><input type="checkbox" class="iso" value="${m.node_id}"> ${esc(m.display_name)}</label>`).join("")}</div>
        <div class="chips" style="margin-top:12px"><button class="btn" id="isoBtn">✂ Apply partition</button><button class="btn" id="healBtn">Heal</button>
        <button class="btn ${S.status.paused ? "primary" : "ghost"}" id="pauseBtn">${S.status.paused ? "Resume participation" : "Pause participation"}</button></div></div></div>
    <div class="card flush" style="margin-top:16px"><table><thead><tr><th style="padding-left:20px">Peer</th><th>Role</th><th>State</th><th>Address</th><th>Last seen</th><th>Traffic</th></tr></thead><tbody>
    ${peers.map((x) => { const s = p.sessions.find((y) => y.peer_id === x.node_id); return `<tr><td style="padding-left:20px"><b>${esc(x.member?.display_name || x.display_name || "")}</b><div class="mono muted">${short(x.node_id)}</div></td><td>${esc(prettyType(x.member?.role || "?"))}${x.member?.revoked ? ' <span class="badge b-red">revoked</span>' : ""}</td>
      <td>${x.connected ? '<span class="badge b-green">connected</span>' : x.blocked ? '<span class="badge b-red">blocked</span>' : '<span class="badge b-muted">out of range</span>'}</td><td class="mono">${esc(x.address || "")} ${esc(x.transport || "")}</td><td>${age(x.last_seen)}</td>
      <td class="small">${s ? `${s.events_in} in / ${s.events_out} out · ${(s.bytes_in / 1024).toFixed(1)} / ${(s.bytes_out / 1024).toFixed(1)} KiB` : `${x.sessions} past session(s)`}</td></tr>`; }).join("") || '<tr><td colspan="6" class="empty">No peers yet. Reports are stored and sync when a peer is in range.</td></tr>'}</tbody></table></div>`;
  $("#connForm").addEventListener("submit", async (e) => { e.preventDefault(); try { const r = await post("/api/peers/connect", Object.fromEntries(new FormData(e.target))); toast(r.connected ? "Connected" : "Not reachable now; will retry automatically"); render(); } catch (err) { toast(err.message, true); } });
  $("#isoBtn").addEventListener("click", async () => { const ids = [...el.querySelectorAll(".iso:checked")].map((c) => c.value); try { await post("/api/demo/partition", { isolate: ids }); toast(`Partition applied (${ids.length} peer(s) cut)`); refreshStatus().then(render); } catch (e) { toast(e.message, true); } });
  $("#healBtn").addEventListener("click", async () => { await post("/api/demo/partition", { isolate: [] }); toast("Partition healed, reconnecting"); refreshStatus().then(render); });
  $("#pauseBtn").addEventListener("click", async () => { await api("/api/participation?paused=" + !S.status.paused, { method: "POST" }); await refreshStatus(); render(); });
};

/* ====================================================================== AGENTS */
VIEWS.agents = async (el) => {
  const a = await api("/api/agents");
  el.innerHTML = head("Agents", "Deterministic on-device agents with typed, validated action contracts.") + `
    <div class="grid g3">${a.agents.map((g) => `<div class="card"><div class="chips" style="margin-bottom:8px"><b style="font-size:15px">${esc(prettyType(g.name))}</b><span class="badge b-muted">v${esc(g.version)}</span>${g.available ? '<span class="badge b-green">ready</span>' : `<span class="badge b-amber">${esc(g.availability_reason)}</span>`}</div>
      <p class="small" style="color:var(--text2)">${esc(g.description)}</p><div class="chips">${g.capabilities.map((c) => `<span class="badge b-muted">${esc(c)}</span>`).join("")}</div>
      <details class="small" style="margin-top:8px"><summary>${g.actions.length} action contract(s)</summary>${g.actions.map((x) => `<div style="margin-top:6px"><b>${esc(x.name)}</b> · ${esc(x.description)}<pre>${esc(JSON.stringify(x.input_schema.properties || {}, null, 1))}</pre></div>`).join("")}</details></div>`).join("")}</div>
    <div class="card flush" style="margin-top:16px"><h3>Recent agent calls</h3><table><thead><tr><th style="padding-left:20px">Time</th><th>Agent.action</th><th>Caller</th><th>ms</th><th>Status</th></tr></thead><tbody>${a.trace.map((t) => `<tr><td style="padding-left:20px">${new Date(t.ts).toLocaleTimeString()}</td><td class="mono">${esc(t.agent)}.${esc(t.action)}</td><td>${esc(t.caller)}</td><td>${t.ms}</td><td>${esc(t.status)}</td></tr>`).join("") || '<tr><td colspan="5" class="empty">No calls yet.</td></tr>'}</tbody></table></div>`;
};

/* ====================================================================== SYNC */
VIEWS.sync = async (el) => {
  const [s, ev, del] = await Promise.all([api("/api/sync"), api("/api/events?limit=60"), api("/api/delivery")]);
  const dstates = Object.values(del); const cnt = (k) => dstates.filter((d) => d.state === k).length;
  el.innerHTML = head("Sync", `Anti-entropy over version vectors. Equal digests on two devices mean identical state · <span class="mono">${esc(s.digest.slice(0, 16))}</span>`) + `
    <div class="grid g4">${[["Local only", cnt("local_only"), "warn"], ["Peer acknowledged", cnt("peer_acknowledged"), "ok"], ["Relayed onward", cnt("relayed"), "ok"], ["Events received", s.metrics.events_received || 0, ""], ["Duplicates suppressed", s.metrics.duplicates_suppressed || 0, ""], ["Pending (author unknown)", s.pending, s.pending ? "warn" : ""], ["Rejected", s.metrics.rejected || 0, s.metrics.rejected ? "bad" : "ok"], ["Expired", cnt("expired"), ""]].map(([l, v, c]) => `<div class="card stat ${c}"><div class="v">${v}</div><div class="l">${l}</div></div>`).join("")}</div>
    <p class="hint" style="margin:10px 0 0">Acknowledged = a peer stored it durably. It never means an emergency service received it.</p>
    <div class="grid g2" style="margin-top:16px"><div class="card"><h3>Per-peer divergence</h3><table><thead><tr><th>Peer</th><th>They lack</th><th>We lack</th><th>Last sync</th></tr></thead><tbody>${Object.entries(s.peers).map(([k, v]) => `<tr><td class="mono">${short(k)}</td><td>${v.they_lack}</td><td>${v.we_lack}</td><td>${age(v.last_sync)}</td></tr>`).join("") || '<tr><td colspan="4" class="empty">No peer inventories yet.</td></tr>'}</tbody></table>
      <h3 style="margin-top:20px">Version vector</h3><table><tbody>${Object.entries(s.summary.vv).map(([o, c]) => `<tr><td class="mono">${short(o)}</td><td>seq ${c}</td><td class="small muted">${(s.summary.extras[o] || []).length ? "gaps: +" + s.summary.extras[o].join(",") : ""}</td></tr>`).join("")}</tbody></table></div>
      <div class="card"><h3>Event log</h3><div class="feed" style="max-height:520px">${ev.map((e) => `<div><span class="t">L${e.lamport}</span><span style="flex:1"><b>${esc(prettyType(e.type))}</b> <span class="mono muted">${short(e.event_id)} · seq ${e.seq}</span></span><span class="small muted">${e.hops ? `${e.hops} hop(s)` : "local"}</span>${e.status === "applied" ? "" : `<span class="badge b-amber">${esc(e.status)}</span>`}</div>`).join("")}</div></div></div>`;
};

/* ====================================================================== SECURITY */
VIEWS.security = async (el) => {
  const s = await api("/api/security");
  el.innerHTML = head("Security", "Ed25519 device identities, admin-signed membership, encrypted links, signed events, replay and equivocation detection.") + `
    <div class="grid g2"><div class="card"><h3>This device</h3><dl class="kv"><dt>Fingerprint</dt><dd class="mono" style="font-size:15px;color:var(--teal)">${esc(s.fingerprint)}</dd><dt>Node id</dt><dd class="mono">${esc(s.node_id)}</dd><dt>Role</dt><dd>${esc(prettyType(s.role))}</dd><dt>Group</dt><dd>${esc(s.group.name)}</dd></dl>
      <p class="hint">Compare fingerprints out of band (read aloud or by QR) when enrolling devices.</p>
      <h3 style="margin-top:20px">Ingest results</h3><div class="chips"><span class="badge b-green">new ${s.ingest.new}</span><span class="badge b-muted">duplicate ${s.ingest.duplicate}</span><span class="badge b-amber">pending ${s.ingest.pending}</span>${Object.entries(s.ingest.rejected).map(([k, v]) => `<span class="badge b-red">${esc(k)} ${v}</span>`).join("")}</div></div>
      <div class="card flush"><h3>Group members</h3><table><tbody>${s.members.map((m) => `<tr><td style="padding-left:20px"><b>${esc(m.display_name)}</b><div class="mono muted">${short(m.node_id)}</div></td><td>${esc(prettyType(m.role))}</td><td style="padding-right:20px">${m.revoked ? `<span class="badge b-red">revoked · seq ≤ ${m.max_valid_seq} valid</span>` : '<span class="badge b-green">active</span>'}</td></tr>`).join("")}</tbody></table></div></div>
    <div class="grid g2" style="margin-top:16px"><div class="card"><h3>Security alerts</h3>${s.alerts.map((a) => `<div class="errbox small"><b>${esc(a.kind)}</b> · ${esc(a.detail)} <span class="muted">${age(a.at)}</span></div>`).join("") || '<div class="okbox">No alerts.</div>'}
      <h3 style="margin-top:20px">Quarantined input</h3>${s.quarantine.slice(0, 15).map((q) => `<div class="small" style="margin:4px 0"><span class="badge b-red">${esc(q.reason)}</span> <span class="mono muted">${short(q.peer_id)} · ${age(q.ts)}</span></div>`).join("") || '<div class="muted small">Empty.</div>'}</div>
      <div class="card"><h3>Audit log</h3><div class="feed" style="max-height:420px">${s.audit.map((a) => `<div><span class="t">${new Date(a.ts).toLocaleTimeString()}</span><span class="badge ${a.severity === "critical" ? "b-red" : a.severity === "warning" ? "b-amber" : "b-muted"}">${esc(a.kind)}</span><span class="mono muted" style="overflow:hidden;text-overflow:ellipsis;white-space:nowrap">${esc(JSON.stringify(a.detail).slice(0, 120))}</span></div>`).join("")}</div></div></div>`;
};

/* ====================================================================== BENCHMARKS */
VIEWS.benchmarks = async (el) => {
  const b = await api("/api/benchmarks");
  const flat = (o, p = "") => Object.entries(o || {}).flatMap(([k, v]) => v && typeof v === "object" && !Array.isArray(v) ? flat(v, p + k + " · ") : [[p + k, Array.isArray(v) ? v.join(", ") : v]]);
  el.innerHTML = head("Benchmarks", "Measured by benchmarks/run_all.py on this machine. Nothing here is typed in by hand.") +
    (b.results.length ? `<div class="grid g2">${b.results.map((r) => { const rows = flat(r.results).slice(0, 14);
      return `<div class="card"><div class="chips" style="margin-bottom:6px"><h2 style="margin:0">${esc(r.title || r.name)}</h2><span class="badge ${r.kind && r.kind.includes("simulat") ? "b-amber" : "b-teal"}">${esc((r.kind || "").split(" - ")[0])}</span></div>
      <p class="small muted">${esc(r.notes || "")}</p><table class="cmp"><tbody>${rows.map(([k, v]) => `<tr><td>${esc(prettyType(k))}</td><td>${esc(typeof v === "number" ? +v.toFixed(3) : v)}</td></tr>`).join("")}</tbody></table>
      <details class="small"><summary>raw JSON</summary><pre>${esc(JSON.stringify(r.results, null, 2))}</pre></details></div>`; }).join("")}</div>`
      : `<div class="warnbox">No benchmark results found. Run <span class="mono">python benchmarks/run_all.py</span>.</div>`);
};

/* ====================================================================== SETTINGS */
VIEWS.settings = async (el) => {
  el.innerHTML = head("Settings", "Preferences for this dashboard and this device.") + `
    <div class="grid g2"><div class="card"><h3>Appearance</h3><div class="chips"><button class="btn" data-theme="dark">Dark</button><button class="btn" data-theme="light">Light</button></div>
      <h3 style="margin-top:20px">API token</h3><p class="small muted">Only needed when the node runs with NEXUS_API_TOKEN.</p><div class="chips"><input class="inp" id="tok" type="password" value="${esc(S.token)}"><button class="btn" id="tokSave">Save</button></div></div>
      <div class="card"><h3>Data</h3><p class="small">Export a redacted log (coordinates rounded to ~1 km, free text removed).</p><button class="btn" id="exp">Download redacted export</button>
      <h3 style="margin-top:20px">Safety</h3><p class="small" style="color:var(--text2)">NEXUS supports human-supervised coordination. It does not replace emergency services, diagnose, rank lives, or guarantee safe routes.</p></div></div>`;
  el.querySelectorAll("[data-theme]").forEach((b) => b.addEventListener("click", () => setTheme(b.dataset.theme)));
  $("#tokSave").addEventListener("click", () => { S.token = $("#tok").value; localStorage.setItem("nexus.token", S.token); toast("Saved"); refreshStatus(); });
  $("#exp").addEventListener("click", async () => { const d = await api("/api/export"); const a = document.createElement("a"); a.href = URL.createObjectURL(new Blob([JSON.stringify(d, null, 1)], { type: "application/json" })); a.download = "nexus-redacted-export.json"; a.click(); });
};
function setTheme(t) { localStorage.setItem("nexus.theme", t); document.documentElement.className = t === "light" ? "light" : ""; if (S.view === "map") render(); }

/* ====================================================================== REPORT DIALOG */
function openReport(lat, lon) {
  const f = $("#reportForm"); f.reset();
  f.lat.value = (lat ?? 12.98).toFixed(5); f.lon.value = (lon ?? 80.22).toFixed(5);
  if (lat != null) f.location_source.value = "manual";
  $("#reportDialog").showModal(); f.title.focus();
}
$("#quickReportBtn").addEventListener("click", () => openReport());
$("#reportForm").addEventListener("submit", async (e) => {
  if (e.submitter && e.submitter.value === "cancel") return;
  e.preventDefault(); const f = Object.fromEntries(new FormData(e.target));
  const body = { category: f.category, title: f.title, description: f.description || "", lat: +f.lat, lon: +f.lon, accuracy_m: +f.accuracy_m || 30, location_source: f.location_source,
    severity: +f.severity, people_affected: f.people_affected ? +f.people_affected : null, needs: f.need ? [{ resource_type: f.need, units: f.need === "first_aid_kit" ? 2 : 1 }] : [] };
  try { const r = await post("/api/reports", body); $("#reportDialog").close();
    toast(S.status.connected_peers.length ? "Signed and sent to peers" : "Saved locally; will send when a peer is in range");
    openIncident(r.event_id); } catch (err) { toast(err.message, true); }
});

/* ====================================================================== boot */
setTheme(localStorage.getItem("nexus.theme") || "dark");
(async () => {
  await refreshStatus();
  try { const c = await api("/api/demo/cluster"); S.cluster = c.nodes || []; } catch { S.cluster = []; }
  const view = S.cluster.length > 1 ? "demo" : "overview";
  if (S.cluster.length > 1) $("#navDemo").hidden = false;
  go(view); connectWS(); setInterval(refreshStatus, 5000);
})();
