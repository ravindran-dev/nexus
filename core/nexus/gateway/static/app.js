/* NEXUS operations dashboard — vanilla JS, no network dependencies beyond this node's local API. */
"use strict";
const $ = (s, el = document) => el.querySelector(s);
const esc = (v) => String(v ?? "").replace(/[&<>"']/g, (c) => ({ "&": "&amp;", "<": "&lt;", ">": "&gt;", '"': "&quot;", "'": "&#39;" }[c]));
const S = { view: "overview", status: null, feed: [], selected: null, algo: "mincost", token: localStorage.getItem("nexus.token") || "", mapClick: null, detail: null };
const LABELS = { unverified: ["Unverified", "b-amber"], partially_corroborated: ["Partially corroborated", "b-blue"],
  multi_source_corroborated: ["Multi-source corroborated", "b-teal"], conflicting: ["Conflicting", "b-red"], resolved: ["Resolved", "b-muted"], stale: ["Stale", "b-amber"] };
const SEV = { 5: "Critical", 4: "High", 3: "Moderate", 2: "Low", 1: "Minimal" };
const ROAD = { blocked: ["#ff5d5d", "8 0", 5], flooded: ["#5fa8ff", "6 4", 5], passable: ["#4ade80", "0", 3], unknown: ["#55657f", "0", 2.5] };

async function api(path, opts = {}) {
  const headers = Object.assign({ "Content-Type": "application/json" }, S.token ? { Authorization: "Bearer " + S.token } : {}, opts.headers || {});
  if (opts.body instanceof FormData) delete headers["Content-Type"];
  const r = await fetch(path, Object.assign({}, opts, { headers }));
  const txt = await r.text();
  let data; try { data = txt ? JSON.parse(txt) : null; } catch { data = txt; }
  if (!r.ok) throw new Error((data && data.detail && (typeof data.detail === "string" ? data.detail : JSON.stringify(data.detail))) || r.statusText);
  return data;
}
const post = (p, body) => api(p, { method: "POST", body: body instanceof FormData ? body : JSON.stringify(body || {}) });
function toast(msg, err) { const d = document.createElement("div"); d.className = err ? "err" : ""; d.textContent = msg; $("#toast").appendChild(d); setTimeout(() => d.remove(), 5000); }
function age(ms) { if (ms == null) return "—"; const s = Math.max(0, (Date.now() - ms) / 1000); if (s < 60) return Math.round(s) + "s ago"; if (s < 3600) return Math.round(s / 60) + " min ago"; if (s < 86400) return (s / 3600).toFixed(1) + " h ago"; return Math.round(s / 86400) + " d ago"; }
const short = (id) => esc(String(id || "").slice(0, 8));
const sev = (n) => `<span class="sev sev${n}" title="severity ${n}">${n} · ${SEV[n] || ""}</span>`;
function label(l) { const [t, c] = LABELS[l] || [l || "—", "b-muted"]; const icon = { conflicting: "⚠", stale: "⏱", resolved: "✓", multi_source_corroborated: "✓✓", partially_corroborated: "✓", unverified: "?" }[l] || ""; return `<span class="badge ${c}">${icon} ${esc(t)}</span>`; }
function confBar(c) { const p = Math.round((c || 0) * 100); const cls = p >= 70 ? "" : p >= 40 ? "amber" : "red"; return `<div title="confidence ${p}%"><div class="bar ${cls}"><i style="width:${p}%"></i></div><span class="small muted">${p}% confidence</span></div>`; }
const role = () => S.status && S.status.role;
const isCoord = () => ["incident_coordinator", "administrator"].includes(role());
const canPropose = () => ["authorized_responder", "incident_coordinator", "administrator"].includes(role());

/* --------------------------------------------------------------------------------- shell */
async function refreshStatus() {
  try {
    S.status = await api("/api/status");
    const s = S.status, peers = s.connected_peers.length;
    $("#nodeChip").innerHTML = `<span><span class="dot ${peers ? "ok" : "warn"}"></span>${peers ? peers + " peer link(s)" : "No peers — reports saved locally"}</span>
      <span>${esc(s.display_name)} · <b>${esc(s.role || "not enrolled")}</b></span><span class="mono">${short(s.node_id)}</span>
      ${s.paused ? '<span class="badge b-amber">paused</span>' : ""}${s.partitioned ? '<span class="badge b-amber">partition (demo)</span>' : ""}
      <span class="badge b-muted" title="internet is not used by NEXUS">offline-first</span>`;
  } catch (e) { $("#nodeChip").innerHTML = `<span><span class="dot bad"></span>Local API unreachable: ${esc(e.message)}</span>`; }
}
let pending = null;
function scheduleRender() { clearTimeout(pending); pending = setTimeout(render, 350); }
function connectWS() {
  const ws = new WebSocket((location.protocol === "https:" ? "wss://" : "ws://") + location.host + "/ws" + (S.token ? "?token=" + encodeURIComponent(S.token) : ""));
  ws.onmessage = (m) => { const d = JSON.parse(m.data); if (d.kind === "hello") return;
    S.feed.unshift(Object.assign({ at: Date.now() }, d)); S.feed = S.feed.slice(0, 80); refreshStatus();
    if (!document.querySelector("dialog[open]") && !document.activeElement?.matches("input,textarea,select")) scheduleRender(); };
  ws.onclose = () => setTimeout(connectWS, 2000);
}
document.querySelectorAll(".sidenav button").forEach((b) => b.addEventListener("click", () => {
  document.querySelectorAll(".sidenav button").forEach((x) => x.classList.toggle("active", x === b));
  S.view = b.dataset.view; S.detail = null; render(); $("#main").focus();
}));
async function render() {
  const fn = VIEWS[S.view];
  try { await fn($("#main")); } catch (e) { $("#main").innerHTML = `<div class="errbox">Failed to load ${esc(S.view)}: ${esc(e.message)}</div>`; }
}
function head(title, sub, right = "") { return `<div class="pagehead"><div><h1>${title}</h1><div class="muted small">${sub}</div></div><div class="sp"></div>${right}</div>`; }

/* --------------------------------------------------------------------------------- views */
const VIEWS = {};

VIEWS.overview = async (el) => {
  const [o, inc, conf, bench] = await Promise.all([api("/api/overview"), api("/api/incidents"), api("/api/conflicts"), api("/api/benchmarks")]);
  const stat = (v, l, cls = "") => `<div class="card stat ${cls}"><div class="v">${v}</div><div class="l">${l}</div></div>`;
  const sevTotal = Object.values(o.severity).reduce((a, b) => a + b, 0) || 1;
  const local = o.delivery.local_only || 0;
  el.innerHTML = head("Overview", `Live local state of this node · state digest <span class="mono">${esc(o.status.digest)}</span> · ${o.events.applied || 0} signed events`) + `
    <div class="grid g4">
      ${stat(o.open_incidents, "Open incidents", o.open_incidents ? "warn" : "")}
      ${stat(o.unassigned, "Without approved resources", o.unassigned ? "bad" : "ok")}
      ${stat(o.conflicts, "Conflicts needing review", o.conflicts ? "bad" : "ok")}
      ${stat(`${o.resources_available}/${o.resources_total}`, "Resources available")}
      ${stat(o.connected_peers, `Connected peers (${o.known_peers} known)`, o.connected_peers ? "ok" : "warn")}
      ${stat(local, "My reports not yet delivered", local ? "warn" : "ok")}
      ${stat(o.alerts, "Security alerts", o.alerts ? "bad" : "")}
      ${stat(o.stale_resources, "Stale resource reports", o.stale_resources ? "warn" : "")}
    </div>
    <div class="grid g2" style="margin-top:14px">
      <div class="card"><h3>Severity of open incidents</h3>${[5, 4, 3, 2, 1].map((s) => `<div style="display:grid;grid-template-columns:110px 1fr 30px;gap:8px;align-items:center;margin:6px 0">${sev(s)}<div class="bar ${s >= 5 ? "red" : s >= 3 ? "amber" : ""}"><i style="width:${(o.severity[s] / sevTotal) * 100}%"></i></div><b>${o.severity[s]}</b></div>`).join("")}
        <h3 style="margin-top:14px">Verification</h3><div class="chips">${Object.entries(o.verification).map(([k, v]) => `${label(k)} <b>${v}</b>`).join(" ") || '<span class="muted">no incidents</span>'}</div></div>
      <div class="card"><h3>Real-time activity (this node)</h3><div class="feed" id="feed">${feedHtml()}</div></div>
    </div>
    <div class="grid g2" style="margin-top:14px">
      <div class="card"><h3>Priority incidents</h3><table><tbody>${inc.filter((i) => i.status.value !== "resolved").slice(0, 7).map((i) => `<tr class="click" data-inc="${i.id}"><td>${sev(i.severity.value)}</td><td><b>${esc(i.title)}</b><div class="small muted">${esc(i.category)} · ${age(i.created_at)}</div></td><td>${label(i.assessment?.label)}</td></tr>`).join("") || '<tr><td class="muted">No incidents yet. Use “+ Report incident”.</td></tr>'}</tbody></table></div>
      <div class="card"><h3>Conflicts (human resolution required)</h3>${conf.length ? conf.map((c) => `<div class="warnbox">⚠ <b>${esc(c.kind.replaceAll("_", " "))}</b> — ${esc(c.title)} ${c.field ? "(" + esc(c.field) + ")" : ""}</div>`).join("") : '<div class="okbox">No open conflicts.</div>'}</div>
    </div>
    <div class="card" style="margin-top:14px"><h3>Centralised coordination vs offline messaging vs NEXUS</h3>${comparisonHtml(bench)}</div>`;
  el.querySelectorAll("[data-inc]").forEach((r) => r.addEventListener("click", () => openIncident(r.dataset.inc)));
};
function feedHtml() { return S.feed.length ? S.feed.map((f) => `<div><span class="muted">${new Date(f.at).toLocaleTimeString()}</span> ${f.kind === "event" ? `<b>${esc(f.type)}</b> from <span class="mono">${short(f.origin)}</span> via ${f.source === "local" ? "this device" : `<span class="mono">${short(f.source)}</span>`}` : `peer <span class="mono">${short(f.peer)}</span> ${esc(f.state)}`}</div>`).join("") : '<div class="muted">Waiting for events… (live via local WebSocket)</div>'; }
function comparisonHtml(bench) {
  const b = (bench.results || []).find((r) => r.name === "baselines");
  const rows = [["Works without internet/cellular", "✗", "✓", "✓"], ["Works with no central server", "✗", "✓", "✓"], ["Multi-hop store-and-forward", "n/a", "varies", "✓ (hop-limited)"],
    ["Duplicate reports linked, originals kept", "manual", "✗", "✓ explainable"], ["Confidence from independent sources", "manual", "✗", "✓"],
    ["Resource recommendations", "central", "✗", "✓ local, human-approved"], ["Partition double-assignment detection", "n/a (single DB)", "✗", "✓ on reconnect"]];
  let measured = '<p class="muted small">No measured baseline comparison found. Run <span class="mono">python benchmarks/run_all.py</span> to generate one (simulated workload, clearly labelled).</p>';
  if (b) {
    const m = b.results; const k = Object.keys(m);
    measured = `<p class="small muted">Measured by <span class="mono">benchmarks/run_all.py</span> on ${esc(b.environment?.platform || "")} — ${esc(b.kind)}. ${esc(b.notes || "")}</p><table class="cmp"><thead><tr><th>Metric</th>${k.map((x) => `<th>${esc(x)}</th>`).join("")}</tr></thead><tbody>${Object.keys(m[k[0]]).map((met) => `<tr><td>${esc(met)}</td>${k.map((x) => `<td>${esc(m[x][met])}</td>`).join("")}</tr>`).join("")}</tbody></table>`;
  }
  return `<table class="cmp"><thead><tr><th>Capability</th><th>Centralised</th><th>Offline messaging</th><th>NEXUS</th></tr></thead><tbody>${rows.map((r) => `<tr>${r.map((c) => `<td>${esc(c)}</td>`).join("")}</tr>`).join("")}</tbody></table>${measured}`;
}

/* -------------------------------------------------------------------- map */
function projector(graph, w, h, pad = 40) {
  const pts = Object.values(graph.nodes); const lats = pts.map((p) => p[0]), lons = pts.map((p) => p[1]);
  const [a, b, c, d] = [Math.min(...lats) - 0.0008, Math.max(...lats) + 0.0008, Math.min(...lons) - 0.0008, Math.max(...lons) + 0.0008];
  const cosl = Math.cos(((a + b) / 2) * Math.PI / 180); // equirectangular: keep metres square
  const kx = (w - 2 * pad) / ((d - c) * cosl), ky = (h - 2 * pad) / (b - a), k = Math.min(kx, ky);
  const ox = (w - (d - c) * cosl * k) / 2, oy = (h - (b - a) * k) / 2;
  return { x: (lon) => ox + (lon - c) * cosl * k, y: (lat) => h - (oy + (lat - a) * k), inv: (x, y) => [a + (h - y - oy) / k, c + (x - ox) / (cosl * k)], k };
}
VIEWS.map = async (el) => {
  const [m, rec] = await Promise.all([api("/api/map"), api("/api/recommendations?algorithm=" + S.algo)]);
  if (!m.graph) { el.innerHTML = head("Incident Map", "") + '<div class="warnbox">No offline map loaded on this device. Incident list and reporting remain fully usable (Incident Intelligence view). Enter coordinates manually.</div>'; return; }
  const W = 1000, H = 620, P = projector(m.graph, W, H);
  const segs = m.graph.segments.map((s) => { const [a, b] = [m.graph.nodes[s.a], m.graph.nodes[s.b]]; const st = ROAD[s.status] || ROAD.unknown;
    const fp = s.status === "unknown" && s.flood_prone; return `<line class="seg" data-seg="${s.id}" x1="${P.x(a[1])}" y1="${P.y(a[0])}" x2="${P.x(b[1])}" y2="${P.y(b[0])}" stroke="${fp ? "#a0742a" : st[0]}" stroke-width="${st[2] + (s.class === "arterial" ? 1.5 : 0)}" stroke-dasharray="${fp ? "2 4" : st[1]}" stroke-linecap="round"><title>${esc(s.name)} — ${esc(s.status)}${s.flood_prone ? " (flood-prone)" : ""}. Click to report status.</title></line>`; }).join("");
  const routes = (rec.recommendations || []).filter((r) => r.route && r.route.found).map((r) => { const pts = r.route.nodes.map((n) => m.graph.nodes[n]).map((p) => `${P.x(p[1])},${P.y(p[0])}`).join(" ");
    return `<polyline points="${pts}" fill="none" stroke="#b39dff" stroke-width="2" stroke-dasharray="1 5" stroke-linecap="round" opacity=".9"><title>Recommended (not approved): ${esc(r.resource_name)} → ${esc(r.incident_title)} · ETA ${r.eta_min} min · not verified safe</title></polyline>`; }).join("");
  const radius = (acc) => Math.max(4, acc * P.k / 111000);
  const incs = m.incidents.map((i) => { const x = P.x(i.location.lon), y = P.y(i.location.lat); const col = i.status === "resolved" ? "#93a4bf" : i.severity >= 5 ? "#ff5d5d" : i.severity >= 4 ? "#ff8a4c" : "#f5b942";
    return `<g class="inc" data-inc="${i.id}" style="cursor:pointer"><circle cx="${x}" cy="${y}" r="${radius(i.location.accuracy_m)}" fill="${col}" opacity=".12" stroke="${col}" stroke-dasharray="3 3"/>
      <path d="M${x} ${y - 13} L${x + 12} ${y + 8} L${x - 12} ${y + 8} Z" fill="${col}" stroke="#0a1220" stroke-width="1.5"/><text x="${x}" y="${y + 5}" text-anchor="middle" font-size="11" font-weight="800" fill="#0a1220">${i.severity}</text>
      ${i.label === "conflicting" ? `<text x="${x + 12}" y="${y - 8}" font-size="14" fill="#ff5d5d">⚠</text>` : ""}<title>${esc(i.title)} · severity ${i.severity} · ${esc(i.label)} · ±${i.location.accuracy_m} m (${esc(i.location.source)})</title></g>`; }).join("");
  const obs = m.observations.map((o) => `<circle cx="${P.x(o.location.lon)}" cy="${P.y(o.location.lat)}" r="4" fill="${o.stance === "contradicts" ? "#ff5d5d" : o.source_type === "model" ? "#b39dff" : "#e6edf7"}" stroke="#0a1220"><title>${esc(o.source_type)} observation (${esc(o.stance)})</title></circle>`).join("");
  const res = m.resources.map((r) => { const x = P.x(r.location.lon), y = P.y(r.location.lat); const L = { boat: "B", medical_team: "M", first_aid_kit: "+", vehicle: "V", shelter: "S", rescue_team: "R" }[r.type] || "•";
    return `<g><rect x="${x - 10}" y="${y - 10}" width="20" height="20" rx="4" fill="${r.available ? "#2dd4bf" : "#55657f"}" stroke="#0a1220" stroke-width="1.5"/><text x="${x}" y="${y + 4.5}" text-anchor="middle" font-size="12" font-weight="800" fill="#032421">${L}</text><title>${esc(r.name)} (${esc(r.type)}) — ${r.available ? "available" : "unavailable"}</title></g>`; }).join("");
  el.innerHTML = head("Incident Map", `${esc(m.graph.name)} · ${esc(m.graph.license)} · click empty map to report here, click a road to report its status`,
    `<span class="badge b-amber">SYNTHETIC map — not real road geometry</span>`) + `
    <div class="mapwrap"><svg id="mapsvg" viewBox="0 0 ${W} ${H}" role="img" aria-label="Offline map with incidents, resources and road status">${segs}${routes}${obs}${res}${incs}</svg></div>
    <div class="legend"><span>▲ incident (number = severity, dashed ring = location uncertainty)</span><span><b style="color:#2dd4bf">■</b> resource</span><span>● human obs · <b style="color:#b39dff">●</b> model obs · <b style="color:#ff5d5d">●</b> contradicting</span>
      <span><svg width="30" height="6"><line x1="0" y1="3" x2="30" y2="3" stroke="#ff5d5d" stroke-width="4"/></svg> blocked</span><span><svg width="30" height="6"><line x1="0" y1="3" x2="30" y2="3" stroke="#5fa8ff" stroke-width="4" stroke-dasharray="6 4"/></svg> flooded</span>
      <span><svg width="30" height="6"><line x1="0" y1="3" x2="30" y2="3" stroke="#a0742a" stroke-width="3" stroke-dasharray="2 4"/></svg> flood-prone, no report</span><span><svg width="30" height="6"><line x1="0" y1="3" x2="30" y2="3" stroke="#b39dff" stroke-width="2" stroke-dasharray="1 5"/></svg> recommended route (unapproved, not verified safe)</span></div>`;
  const svg = $("#mapsvg");
  svg.querySelectorAll("[data-inc]").forEach((g) => g.addEventListener("click", (e) => { e.stopPropagation(); openIncident(g.dataset.inc); }));
  svg.querySelectorAll(".seg").forEach((l) => l.addEventListener("click", async (e) => { e.stopPropagation();
    const st = prompt(`Report status of ${l.dataset.seg}: blocked / flooded / passable / unknown`); if (!st) return;
    try { await post("/api/roads/" + encodeURIComponent(l.dataset.seg), { status: st.trim(), note: "dashboard" }); toast("Road status signed and queued"); render(); } catch (err) { toast(err.message, true); } }));
  svg.addEventListener("click", (e) => { const pt = svg.createSVGPoint(); pt.x = e.clientX; pt.y = e.clientY; const p = pt.matrixTransform(svg.getScreenCTM().inverse());
    const [lat, lon] = P.inv(p.x, p.y); openReport(lat, lon); });
};

/* -------------------------------------------------------------------- incidents */
async function openIncident(id) { S.view = "incidents"; S.detail = id; document.querySelectorAll(".sidenav button").forEach((x) => x.classList.toggle("active", x.dataset.view === "incidents")); render(); }
VIEWS.incidents = async (el) => {
  const [inc, dup] = await Promise.all([api("/api/incidents"), api("/api/duplicates")]);
  const rows = inc.map((i) => `<tr class="click ${S.detail === i.id ? "pulse" : ""}" data-inc="${i.id}"><td>${sev(i.severity.value)}${i.severity.conflicted ? ' <span class="badge b-red">⚠</span>' : ""}</td>
    <td><b>${esc(i.title)}</b><div class="small muted">${esc(i.category)} · ${age(i.created_at)} · by ${esc(i.reporter_role)}${i.synthetic ? " · SYNTHETIC" : ""}</div></td>
    <td>${label(i.assessment?.label)}<div class="small muted">${i.assessment?.independent_sources ?? 0} independent source(s)</div></td><td style="min-width:140px">${confBar(i.assessment?.confidence)}</td>
    <td>${esc(i.status.value)}${i.status.conflicted ? ' <span class="badge b-red">conflict</span>' : ""}<div class="small muted">${i.assignments.filter((a) => a.state === "approved").length} approved</div></td></tr>`).join("");
  el.innerHTML = head("Incident Intelligence", "Evidence, corroboration and uncertainty. Corroborated ≠ proven. Signatures prove authorship, not truth.") + `
    <div class="split"><div><div class="card" style="overflow-x:auto"><table><thead><tr><th>Severity</th><th>Incident</th><th>Verification</th><th>Confidence</th><th>Status</th></tr></thead><tbody>${rows || '<tr><td colspan="5" class="muted">No incidents.</td></tr>'}</tbody></table></div>
      <div class="card" style="margin-top:14px"><h3>Possible duplicates (engine suggestions — never auto-merged)</h3>${dup.length ? dup.map((d) => `<div class="item"><div><b>${short(d.a)}</b> ↔ <b>${short(d.b)}</b> · score ${d.score}</div><div class="small muted">${d.explanation.map(esc).join(" · ")}</div>
        <button class="btn sm" data-link="${d.a}|${d.b}|DUPLICATE_OF">Confirm duplicate</button> <button class="btn sm" data-link="${d.a}|${d.b}|CORROBORATES">Corroborates</button></div>`).join("") : '<div class="muted small">No candidates within the configured distance/time window.</div>'}</div></div>
      <div id="incDetail" class="card">${S.detail ? "Loading…" : '<p class="muted">Select an incident to inspect evidence, timeline and provenance.</p>'}</div></div>`;
  el.querySelectorAll("[data-inc]").forEach((r) => r.addEventListener("click", () => { S.detail = r.dataset.inc; renderIncidentDetail(); }));
  el.querySelectorAll("[data-link]").forEach((b) => b.addEventListener("click", async () => { const [s, t, rel] = b.dataset.link.split("|");
    try { await post("/api/links", { source_id: t, target_id: s, relation: rel, rationale: "confirmed by operator from engine suggestion" }); toast("Link signed (originals retained)"); render(); } catch (e) { toast(e.message, true); } }));
  if (S.detail) renderIncidentDetail();
};
async function renderIncidentDetail() {
  const box = $("#incDetail"); if (!box) return;
  const d = await api("/api/incidents/" + S.detail); const i = d.incident, a = d.assessment;
  box.innerHTML = `<h2>${esc(i.title)}</h2><div class="chips">${sev(i.severity.value)} ${label(a.label)} <span class="badge b-muted">${esc(i.category)}</span> <span class="badge b-muted">status: ${esc(i.status.value)}</span></div>
    ${i.status.conflicted || i.severity.conflicted ? '<div class="errbox">⚠ Concurrent conflicting updates — see Coordination › Conflicts. Do not act on a single value.</div>' : ""}
    ${["unverified", "conflicting", "stale"].includes(a.label) ? `<div class="warnbox">This incident is <b>${esc(a.label)}</b>. Review evidence before committing resources.</div>` : ""}
    <dl class="kv" style="margin-top:10px"><dt>Description</dt><dd>${esc(i.description)}</dd><dt>Location</dt><dd>${i.location.lat.toFixed(5)}, ${i.location.lon.toFixed(5)} · ±${i.location.accuracy_m} m · <b>${esc(i.location.source)}</b></dd>
      <dt>Reported</dt><dd>${age(i.created_at)} by <span class="mono">${short(i.created_by)}</span> (${esc(i.reporter_role)})</dd><dt>People affected</dt><dd>${esc(i.people_affected.value ?? "unknown")}</dd>
      <dt>Needs</dt><dd>${(i.needs.value || []).map((n) => `${n.units} × ${esc(n.resource_type)}`).join(", ") || "—"}</dd><dt>Confidence</dt><dd>${confBar(a.confidence)}</dd>
      <dt>Cluster</dt><dd>${a.cluster_size} linked report(s) · primary <span class="mono">${short(a.cluster_root)}</span></dd><dt>Event id</dt><dd class="mono">${esc(i.id)}</dd></dl>
    <h3 style="margin-top:12px">Why this confidence</h3><ul class="small">${a.factors.map((f) => `<li>${esc(f)}</li>`).join("")}</ul>
    <h3>Observations (${d.observations.length})</h3>${d.observations.map((o) => `<div class="item small"><span class="badge ${o.stance === "contradicts" ? "b-red" : o.source_type === "model" ? "b-violet" : "b-muted"}">${esc(o.source_type)} · ${esc(o.stance)}</span> ${esc(o.description)} <span class="muted">· ${age(o.created_at)} · ${short(o.origin)}</span>${o.detection ? `<div class="muted">model ${esc(o.detection.model_id)} ${esc(o.detection.model_version)} · ${esc(o.detection.detection_class)} × ${o.detection.count} · score ${(o.detection.confidence_permille / 10).toFixed(1)}% (not probability of danger)</div>` : ""}</div>`).join("") || '<p class="muted small">None.</p>'}
    <h3>Links</h3>${d.links.map((l) => `<div class="item small">${esc(l.relation)} ${short(l.source)} → ${short(l.target)} ${l.active ? `<button class="btn sm" data-unlink="${l.id}">Split</button>` : '<span class="badge b-muted">removed</span>'}</div>`).join("") || '<p class="muted small">None.</p>'}
    <h3>Timeline &amp; provenance</h3><ul class="timeline">${d.timeline.map((t) => `<li><b>${esc(t.summary)}</b><div class="small muted">${age(t.at)} · ${esc(t.role)} <span class="mono">${short(t.by)}</span> · logical clock ${t.lamport} · ${t.hops ? `arrived via ${t.hops} hop(s) from <span class="mono">${short(t.received_from)}</span>` : "created on this device"}</div></li>`).join("")}</ul>
    <h3>Actions</h3><div class="chips">
      <button class="btn sm" data-obs="supports">Add supporting observation</button><button class="btn sm" data-obs="contradicts">Report contradiction</button>
      ${["under_review", "corroborated", "disputed", "resolved", "reopened"].map((s) => `<button class="btn sm" data-status="${s}">Mark ${s.replace("_", " ")}</button>`).join("")}</div>
    <p class="hint">Restricted status changes (resolved, corroborated, disputed, assigned) need a responder or coordinator role; peers reject unauthorized changes.</p>`;
  box.querySelectorAll("[data-status]").forEach((b) => b.addEventListener("click", async () => { try { await post(`/api/incidents/${i.id}/update`, { status: b.dataset.status, note: "dashboard" }); toast("Update signed"); render(); } catch (e) { toast(e.message, true); } }));
  box.querySelectorAll("[data-obs]").forEach((b) => b.addEventListener("click", async () => { const txt = prompt("Observation (short):"); if (!txt) return;
    try { await post("/api/observations", { incident_id: i.id, category: i.category, description: txt, lat: i.location.lat, lon: i.location.lon, accuracy_m: 50, reported_urgency: i.severity.value, stance: b.dataset.obs }); toast("Observation signed"); render(); } catch (e) { toast(e.message, true); } }));
  box.querySelectorAll("[data-unlink]").forEach((b) => b.addEventListener("click", async () => { try { await post(`/api/links/${b.dataset.unlink}/unlink`, { reason: "manual split by operator" }); toast("Link removed"); render(); } catch (e) { toast(e.message, true); } }));
}

/* -------------------------------------------------------------------- resources */
VIEWS.resources = async (el) => {
  const [inv, st] = await Promise.all([api("/api/resources"), api("/api/state")]);
  const me = S.status.node_id;
  el.innerHTML = head("Resources", "Availability as last reported by each owner. Stale or conflicting availability is excluded from recommendations.") + `
    <div class="card"><table><thead><tr><th>Resource</th><th>Type</th><th>Capacity</th><th>Availability</th><th>Last update</th><th>Owner</th><th></th></tr></thead><tbody>
    ${inv.map((r) => `<tr><td><b>${esc(r.name)}</b><div class="mono small">${esc(r.id)}</div></td><td>${esc(r.type)}</td><td>${esc(r.capacity)}</td>
      <td>${r.conflicted ? '<span class="badge b-red">⚠ conflicting reports</span>' : r.available ? '<span class="badge b-teal">✓ available</span>' : '<span class="badge b-muted">✗ unavailable</span>'}</td>
      <td>${r.age_min > 120 ? `<span class="badge b-amber">⏱ ${r.age_min} min (stale)</span>` : r.age_min + " min ago"}</td><td class="mono small">${r.owner === me ? "this device" : short(r.owner)}</td>
      <td>${r.owner === me || isCoord() ? `<button class="btn sm" data-toggle="${esc(r.id)}" data-av="${r.available}">${r.available ? "Mark unavailable" : "Mark available"}</button>` : ""}</td></tr>`).join("") || '<tr><td colspan="7" class="muted">No resources advertised.</td></tr>'}</tbody></table></div>
    <div class="card" style="margin-top:14px"><h3>Advertise a resource owned by this device</h3><form id="resForm" class="row2" style="gap:10px;display:grid;grid-template-columns:repeat(auto-fit,minmax(150px,1fr))">
      <input class="inp" name="resource_id" placeholder="id e.g. boat-9" required><select class="inp" name="resource_type">${["boat", "vehicle", "rescue_team", "medical_team", "first_aid_kit", "shelter", "comm_equipment", "food_water", "generator"].map((t) => `<option>${t}</option>`).join("")}</select>
      <input class="inp" name="name" placeholder="name" required><input class="inp" name="capacity" type="number" value="1" min="1"><input class="inp" name="lat" type="number" step="0.00001" value="12.98" required><input class="inp" name="lon" type="number" step="0.00001" value="80.22" required>
      <button class="btn primary">Advertise</button></form></div>`;
  el.querySelectorAll("[data-toggle]").forEach((b) => b.addEventListener("click", async () => { try { await post(`/api/resources/${b.dataset.toggle}/update`, { available: b.dataset.av !== "true" }); toast("Resource update signed"); render(); } catch (e) { toast(e.message, true); } }));
  $("#resForm").addEventListener("submit", async (e) => { e.preventDefault(); const f = Object.fromEntries(new FormData(e.target));
    try { await post("/api/resources", Object.assign(f, { capacity: +f.capacity, lat: +f.lat, lon: +f.lon })); toast("Resource advertised"); render(); } catch (err) { toast(err.message, true); } });
};

/* -------------------------------------------------------------------- coordination */
VIEWS.coordination = async (el) => {
  const [rec, cmp, conf] = await Promise.all([api("/api/recommendations?algorithm=" + S.algo), api("/api/allocation/compare"), api("/api/conflicts")]);
  el.innerHTML = head("Coordination", "Explainable, provisional recommendations. Nothing is dispatched: approval by an authorised coordinator creates a signed (simulated) assignment.",
    `<label class="small muted">Algorithm <select class="inp" id="algo"><option value="mincost" ${S.algo === "mincost" ? "selected" : ""}>Min-cost flow (optimised)</option><option value="greedy" ${S.algo === "greedy" ? "selected" : ""}>Greedy baseline</option></select></label>`) + `
    ${!isCoord() ? `<div class="warnbox">Your role (${esc(role())}) can review but not approve assignments.</div>` : ""}
    <div class="card"><h3>Conflicts requiring human resolution (${conf.length})</h3>${conf.map((c) => `<div class="errbox"><b>⚠ ${esc(c.kind.replaceAll("_", " "))}</b> — ${esc(c.title)} ${c.field ? `· field <b>${esc(c.field)}</b>` : ""} ${c.capacity != null ? `· capacity ${c.capacity}, approved ${c.approved_units}` : ""} ${c.concurrent ? "· made concurrently (network partition)" : ""}
      <div class="small">${c.heads.map((h) => `<div style="margin:4px 0">• ${h.value !== undefined ? `value <b>${esc(JSON.stringify(h.value))}</b>` : ""} ${h.assignment_id ? `assignment <b>${esc(h.assignment_id)}</b> → ${esc(h.resource_id || "")} ${h.incident_id ? "incident " + short(h.incident_id) : ""}` : ""} <span class="mono">${short(h.event_id)}</span>
        ${isCoord() ? (h.assignment_id ? `<button class="btn sm danger" data-cancel="${esc(h.assignment_id)}">Cancel this assignment</button>` : `<button class="btn sm" data-resolve="${esc(c.key)}" data-chosen="${h.event_id}">Keep this value</button>`) : ""}</div>`).join("")}</div></div>`).join("") || '<div class="okbox">No open conflicts.</div>'}</div>
    <div class="card" style="margin-top:14px"><h3>Recommendations · ${esc(rec.solver)} · ${rec.compute_ms.toFixed(1)} ms · objective ${rec.objective.toFixed(1)}</h3>
      ${rec.recommendations.map((r) => `<div class="item"><div class="chips"><b>${esc(r.resource_name)}</b> → <b>${esc(r.incident_title)}</b> <span class="badge b-violet">provisional</span> ${label(r.verification)} <span class="badge b-muted">ETA ~${r.eta_min} min · ${r.distance_km} km</span> <span class="badge b-muted">urgency ${r.urgency}</span></div>
        <div class="small" style="margin:4px 0">${esc(r.rationale)}</div>${r.warnings.map((w) => `<div class="warnbox small">⚠ ${esc(w)}</div>`).join("")}
        <details class="small"><summary>Alternatives &amp; assumptions</summary><ul>${r.alternatives.map((a) => `<li>${esc(a.name)}: ${a.eta_min != null ? "ETA " + a.eta_min + " min — " : ""}${esc(a.why_not)}</li>`).join("") || "<li>No other compatible resource.</li>"}</ul><ul>${r.assumptions.map((a) => `<li>${esc(a)}</li>`).join("")}</ul></details>
        ${isCoord() ? `<button class="btn primary sm" data-approve="${r.incident_id}|${esc(r.resource_id)}|${r.units}">Approve (simulated assignment)</button>` : ""} ${canPropose() ? `<button class="btn sm" data-propose="${r.incident_id}|${esc(r.resource_id)}|${r.units}">Publish as proposal</button>` : ""}</div>`).join("") || '<p class="muted">No open needs or no feasible resources.</p>'}</div>
    <div class="grid g2" style="margin-top:14px"><div class="card"><h3>Unmet demand</h3>${rec.unmet.map((u) => `<div class="warnbox"><b>${esc(u.incident_title)}</b>: ${u.units_short} × ${esc(u.resource_type)} short<div class="small">${u.reasons.map(esc).join("; ")}</div></div>`).join("") || '<div class="okbox">All known needs have a feasible recommendation.</div>'}
      <h3 style="margin-top:12px">Excluded resources</h3>${rec.excluded_resources.map((x) => `<div class="small">• ${esc(x.name)} — ${esc(x.reason)}</div>`).join("") || '<div class="muted small">None.</div>'}</div>
      <div class="card"><h3>Baseline vs optimised (live state)</h3><table class="cmp"><thead><tr><th></th><th>Greedy</th><th>Min-cost</th></tr></thead><tbody>${["objective", "weighted_travel_min", "unmet_units", "unmet_weighted", "compute_ms", "solver"].map((k) => `<tr><td>${k}</td><td>${esc(typeof cmp.greedy[k] === "number" ? cmp.greedy[k].toFixed(2) : cmp.greedy[k])}</td><td>${esc(typeof cmp.mincost[k] === "number" ? cmp.mincost[k].toFixed(2) : cmp.mincost[k])}</td></tr>`).join("")}</tbody></table><p class="small muted">Lower objective = less urgency-weighted delay + unmet demand.</p></div></div>`;
  $("#algo").addEventListener("change", (e) => { S.algo = e.target.value; render(); });
  el.querySelectorAll("[data-approve]").forEach((b) => b.addEventListener("click", async () => { const [i, r, u] = b.dataset.approve.split("|");
    if (!confirm("Approve this SIMULATED assignment? It is signed with your identity and replicated to peers. It is not a real dispatch.")) return;
    try { await post("/api/assignments/approve", { incident_id: i, resource_id: r, units: +u, note: "approved in dashboard" }); toast("Assignment approved (simulated)"); render(); } catch (e) { toast(e.message, true); } }));
  el.querySelectorAll("[data-propose]").forEach((b) => b.addEventListener("click", async () => { const [i, r, u] = b.dataset.propose.split("|");
    try { await post("/api/agents/coordination/propose", { incident_id: i, resource_id: r, units: +u, algorithm: S.algo }); toast("Proposal published"); } catch (e) { toast(e.message, true); } }));
  el.querySelectorAll("[data-cancel]").forEach((b) => b.addEventListener("click", async () => { const why = prompt("Reason for cancelling:", "resource already committed elsewhere"); if (!why) return;
    try { await post(`/api/assignments/${encodeURIComponent(b.dataset.cancel)}/cancel`, { reason: why }); toast("Cancellation signed"); render(); } catch (e) { toast(e.message, true); } }));
  el.querySelectorAll("[data-resolve]").forEach((b) => b.addEventListener("click", async () => { const note = prompt("Resolution note:", "verified by radio"); if (!note) return;
    try { await post("/api/conflicts/resolve", { conflict_key: b.dataset.resolve, chosen_event_id: b.dataset.chosen, note }); toast("Resolution signed"); render(); } catch (e) { toast(e.message, true); } }));
};

/* -------------------------------------------------------------------- vision */
VIEWS.vision = async (el) => {
  const v = await api("/api/vision");
  el.innerHTML = head("Edge Vision", "Local ONNX inference on this device. Only compact detection metadata is shared — never pixels by default.") + `
    <div class="grid g2"><div class="card"><h3>Model</h3>${v.available ? `<div class="okbox">✓ ${esc(v.model_id)} ${esc(v.model_version)} · ${esc(v.provider)}</div>` : `<div class="warnbox">Model unavailable: ${esc(v.reason)}<br>Manual reporting remains fully available.</div>`}
      <dl class="kv small"><dt>Classes</dt><dd>${esc((v.classes || []).join(", ") || "—")}</dd><dt>Input</dt><dd>${esc((v.input_size || []).join("×"))}</dd><dt>Threshold</dt><dd>${esc(v.threshold)}</dd><dt>Inferences</dt><dd>${esc(v.inferences)}</dd><dt>Latency p50 / p95</dt><dd>${esc(v.p50_ms ?? "—")} / ${esc(v.p95_ms ?? "—")} ms</dd></dl>
      <p class="small muted">Scores are model confidence, not probability of danger. No identity, injury or accessibility inference. Detections require human review.</p></div>
      <div class="card"><h3>Analyse an image</h3><form id="visForm" class="form" style="padding:0"><input type="file" name="file" accept="image/*" required ${v.available ? "" : "disabled"}>
        <div class="row2"><label>Lat <input name="lat" type="number" step="0.00001" value="12.9776"></label><label>Lon <input name="lon" type="number" step="0.00001" value="80.2226"></label></div>
        <label><span><input type="checkbox" name="publish" value="true"> Publish detection metadata as a signed observation</span></label><button class="btn primary" ${v.available ? "" : "disabled"}>Run local inference</button></form>
        <canvas id="visCanvas" style="max-width:100%;margin-top:10px"></canvas><div id="visOut"></div></div></div>`;
  const form = $("#visForm"); if (!form) return;
  form.addEventListener("submit", async (e) => { e.preventDefault(); const fd = new FormData(form); const file = fd.get("file"); if (!fd.get("publish")) fd.set("publish", "false");
    try { const r = await post("/api/vision/detect", fd); const res = r.result; const img = new Image(); img.onload = () => { const c = $("#visCanvas"); c.width = img.width; c.height = img.height; const g = c.getContext("2d"); g.drawImage(img, 0, 0);
        g.lineWidth = Math.max(2, img.width / 300); g.font = `${Math.max(12, img.width / 50)}px sans-serif`; res.detections.forEach((d) => { g.strokeStyle = "#2dd4bf"; g.strokeRect(d.box[0], d.box[1], d.box[2] - d.box[0], d.box[3] - d.box[1]); g.fillStyle = "#2dd4bf"; g.fillText(`${d.class} ${(d.confidence * 100).toFixed(0)}%`, d.box[0] + 3, d.box[1] + 16); }); };
      img.src = URL.createObjectURL(file);
      $("#visOut").innerHTML = `<p class="small">${res.detections.length} detection(s) · ${res.latency_ms} ms · image sha256 <span class="mono">${esc(res.image_sha256.slice(0, 16))}…</span> ${r.published_event_id ? `· published <span class="mono">${short(r.published_event_id)}</span>` : ""}</p>${res.warnings.map((w) => `<div class="warnbox small">${esc(w)}</div>`).join("")}`;
    } catch (err) { toast(err.message, true); } });
};

/* -------------------------------------------------------------------- mesh */
VIEWS.mesh = async (el) => {
  const p = await api("/api/peers"); const W = 640, H = 360, cx = W / 2, cy = H / 2;
  const peers = p.peers; const n = Math.max(peers.length, 1);
  const nodesSvg = peers.map((x, k) => { const ang = (2 * Math.PI * k) / n - Math.PI / 2, R = 130; const px = cx + R * Math.cos(ang), py = cy + R * Math.sin(ang);
    return `<line x1="${cx}" y1="${cy}" x2="${px}" y2="${py}" stroke="${x.connected ? "#2dd4bf" : "#55657f"}" stroke-width="${x.connected ? 3 : 1.5}" stroke-dasharray="${x.connected ? "0" : "5 5"}"/>
      <circle cx="${px}" cy="${py}" r="22" fill="var(--surface2)" stroke="${x.connected ? "#2dd4bf" : "#55657f"}" stroke-width="2"/><text x="${px}" y="${py + 4}" text-anchor="middle" font-size="11" fill="currentColor">${short(x.node_id).slice(0, 4)}</text>
      <text x="${px}" y="${py + 38}" text-anchor="middle" font-size="11" fill="currentColor">${esc((x.member?.display_name || x.display_name || "").slice(0, 22))}</text>`; }).join("");
  el.innerHTML = head("Mesh Network", "Direct authenticated links of this node. Multi-hop delivery happens by application-level store-and-forward through these links.") + `
    <div class="grid g2"><div class="card topo"><svg viewBox="0 0 ${W} ${H}" role="img" aria-label="Peer topology" style="color:var(--text)">${nodesSvg}<circle cx="${cx}" cy="${cy}" r="28" fill="#2dd4bf"/><text x="${cx}" y="${cy + 4}" text-anchor="middle" font-size="12" font-weight="800" fill="#032421">THIS</text></svg>
      <div class="legend"><span><b style="color:#2dd4bf">━</b> connected, encrypted</span><span>┅ known, not reachable now</span></div></div>
      <div class="card"><h3>Connect to a peer address</h3><form id="connForm" class="chips"><input class="inp" name="address" placeholder="192.168.43.12:47800" required><button class="btn primary">Connect</button></form>
        <p class="hint">On a phone hotspot / shared Wi-Fi LAN, start nodes with <span class="mono">--discovery</span> for automatic UDP multicast discovery.</p>
        <h3 style="margin-top:12px">Demo fault injection</h3><p class="small muted">Simulate radio range loss: this node stops talking to the selected peers (sessions close, frames dropped). Labelled demo-only.</p>
        <div class="chips">${p.members.filter((m) => m.node_id !== p.self).map((m) => `<label class="badge b-muted"><input type="checkbox" class="iso" value="${m.node_id}" ${S.status.partitioned ? "" : ""}> ${esc(m.display_name)}</label>`).join("")}</div>
        <div class="chips" style="margin-top:8px"><button class="btn" id="isoBtn">Apply partition</button><button class="btn" id="healBtn">Heal (reconnect)</button>
        <button class="btn ${S.status.paused ? "primary" : ""}" id="pauseBtn">${S.status.paused ? "Resume participation" : "Pause participation"}</button></div></div></div>
    <div class="card" style="margin-top:14px"><table><thead><tr><th>Peer</th><th>Role</th><th>State</th><th>Address / transport</th><th>Last seen</th><th>Traffic</th></tr></thead><tbody>
    ${peers.map((x) => { const s = p.sessions.find((y) => y.peer_id === x.node_id); return `<tr><td><b>${esc(x.member?.display_name || x.display_name || "")}</b><div class="mono small">${esc(x.node_id)}</div></td><td>${esc(x.member?.role || "?")}${x.member?.revoked ? ' <span class="badge b-red">revoked</span>' : ""}</td>
      <td>${x.connected ? '<span class="badge b-teal">● connected</span>' : x.blocked ? '<span class="badge b-red">blocked</span>' : '<span class="badge b-muted">○ not connected</span>'}</td><td class="mono small">${esc(x.address || "")} ${esc(x.transport || "")}</td><td>${age(x.last_seen)}</td>
      <td class="small">${s ? `${s.events_in} in / ${s.events_out} out events · ${(s.bytes_in / 1024).toFixed(1)} / ${(s.bytes_out / 1024).toFixed(1)} KiB` : `${x.sessions} past session(s)`}</td></tr>`; }).join("") || '<tr><td colspan="6" class="muted">No peers discovered yet. Reports are stored locally and will sync when a peer is reachable.</td></tr>'}</tbody></table></div>`;
  $("#connForm").addEventListener("submit", async (e) => { e.preventDefault(); try { const r = await post("/api/peers/connect", Object.fromEntries(new FormData(e.target))); toast(r.connected ? "Connected" : "Not reachable now — will retry automatically"); render(); } catch (err) { toast(err.message, true); } });
  $("#isoBtn").addEventListener("click", async () => { const ids = [...el.querySelectorAll(".iso:checked")].map((c) => c.value); try { await post("/api/demo/partition", { isolate: ids }); toast(`Partition applied (${ids.length} peer(s) unreachable)`); refreshStatus().then(render); } catch (e) { toast(e.message, true); } });
  $("#healBtn").addEventListener("click", async () => { await post("/api/demo/partition", { isolate: [] }); toast("Partition healed — reconnecting"); refreshStatus().then(render); });
  $("#pauseBtn").addEventListener("click", async () => { await api("/api/participation?paused=" + !S.status.paused, { method: "POST" }); await refreshStatus(); render(); });
};

/* -------------------------------------------------------------------- agents */
VIEWS.agents = async (el) => {
  const a = await api("/api/agents");
  el.innerHTML = head("Agents", "Deterministic, action-oriented local agents with explicit input/output contracts. No conversational layer.") + `
    <div class="grid g2">${a.agents.map((g) => `<div class="card"><div class="chips"><b>${esc(g.name)}</b> <span class="badge b-muted">v${esc(g.version)}</span> ${g.available ? '<span class="badge b-teal">available</span>' : `<span class="badge b-amber">unavailable: ${esc(g.availability_reason)}</span>`}</div>
      <p class="small">${esc(g.description)}</p><div class="small muted">capabilities: ${g.capabilities.map(esc).join(", ")}<br>emits: ${esc(g.permissions.join(", ") || "—")}<br>resources: ${esc(JSON.stringify(g.resource_requirements))}</div>
      <details class="small"><summary>${g.actions.length} action contract(s)</summary>${g.actions.map((x) => `<div><b>${esc(x.name)}</b> — ${esc(x.description)}<pre>${esc(JSON.stringify(x.input_schema.properties || {}, null, 1))}</pre></div>`).join("")}</details></div>`).join("")}</div>
    <div class="card" style="margin-top:14px"><h3>Recent agent calls</h3><table><thead><tr><th>Time</th><th>Agent.action</th><th>Caller</th><th>ms</th><th>Status</th></tr></thead><tbody>${a.trace.map((t) => `<tr><td>${new Date(t.ts).toLocaleTimeString()}</td><td>${esc(t.agent)}.${esc(t.action)}</td><td>${esc(t.caller)}</td><td>${t.ms}</td><td>${esc(t.status)}</td></tr>`).join("") || '<tr><td colspan="5" class="muted">No calls yet.</td></tr>'}</tbody></table></div>`;
};

/* -------------------------------------------------------------------- sync */
VIEWS.sync = async (el) => {
  const [s, ev, del] = await Promise.all([api("/api/sync"), api("/api/events?limit=60"), api("/api/delivery")]);
  const dstates = Object.values(del); const cnt = (k) => dstates.filter((d) => d.state === k).length;
  el.innerHTML = head("Synchronization", `Anti-entropy over version-vector summaries. State digest <span class="mono">${esc(s.digest)}</span> — equal digests on two nodes mean identical derived state.`) + `
    <div class="grid g4">${[["Local only", cnt("local_only"), "warn"], ["Peer acknowledged", cnt("peer_acknowledged"), "ok"], ["Relayed (seen in peer inventory)", cnt("relayed"), "ok"], ["Expired", cnt("expired"), ""], ["Pending (author unknown)", s.pending, s.pending ? "warn" : ""], ["Duplicates suppressed", s.metrics.duplicates_suppressed || 0, ""], ["Rejected", s.metrics.rejected || 0, s.metrics.rejected ? "bad" : ""], ["Events received", s.metrics.events_received || 0, ""]].map(([l, v, c]) => `<div class="card stat ${c}"><div class="v">${v}</div><div class="l">${l}</div></div>`).join("")}</div>
    <p class="small muted">Peer acknowledgement means a peer stored the event durably. It never means an emergency service received it.</p>
    <div class="grid g2" style="margin-top:14px"><div class="card"><h3>Per-peer divergence (from last inventory)</h3><table><thead><tr><th>Peer</th><th>They lack</th><th>We lack</th><th>Last sync</th></tr></thead><tbody>${Object.entries(s.peers).map(([k, v]) => `<tr><td class="mono">${short(k)}</td><td>${v.they_lack}</td><td>${v.we_lack}</td><td>${age(v.last_sync)}</td></tr>`).join("") || '<tr><td colspan="4" class="muted">No peer inventories yet.</td></tr>'}</tbody></table>
      <h3 style="margin-top:12px">Version vector (origin → highest contiguous seq)</h3><table><tbody>${Object.entries(s.summary.vv).map(([o, c]) => `<tr><td class="mono">${short(o)}</td><td>${c}</td><td class="small muted">${(s.summary.extras[o] || []).length ? "gaps: +" + s.summary.extras[o].join(",") : ""}</td></tr>`).join("")}</tbody></table></div>
      <div class="card"><h3>Recent events in local log</h3><div class="feed" style="max-height:520px"><table><tbody>${ev.map((e) => `<tr><td class="small">${esc(e.type)}<div class="mono muted">${short(e.event_id)} · seq ${e.seq} · L${e.lamport}</div></td><td class="small">${e.hops ? `${e.hops} hop(s) via <span class="mono">${short(e.received_from)}</span>` : "local"}</td><td class="small">${e.status === "applied" ? "" : `<span class="badge b-amber">${esc(e.status)}</span>`}</td></tr>`).join("")}</tbody></table></div></div></div>`;
};

/* -------------------------------------------------------------------- security */
VIEWS.security = async (el) => {
  const s = await api("/api/security");
  el.innerHTML = head("Security", "Ed25519 device identities, admin-signed group membership, authenticated encrypted links, signed events, replay/equivocation detection.") + `
    <div class="grid g2"><div class="card"><h3>This device</h3><dl class="kv"><dt>Node id</dt><dd class="mono">${esc(s.node_id)}</dd><dt>Fingerprint</dt><dd class="mono" style="font-size:16px">${esc(s.fingerprint)}</dd><dt>Role</dt><dd>${esc(s.role)}</dd><dt>Group</dt><dd>${esc(s.group.name)} <span class="mono small">${esc(s.group.group_id)}</span></dd></dl>
      <p class="hint">Compare fingerprints out-of-band (read aloud / QR) when enrolling devices.</p>
      <h3 style="margin-top:12px">Ingest results</h3><div class="chips"><span class="badge b-teal">new ${s.ingest.new}</span><span class="badge b-muted">duplicate ${s.ingest.duplicate}</span><span class="badge b-amber">pending ${s.ingest.pending}</span>${Object.entries(s.ingest.rejected).map(([k, v]) => `<span class="badge b-red">${esc(k)} ${v}</span>`).join("")}</div></div>
      <div class="card"><h3>Group members</h3><table><tbody>${s.members.map((m) => `<tr><td><b>${esc(m.display_name)}</b><div class="mono small">${short(m.node_id)}</div></td><td>${esc(m.role)}</td><td>${m.revoked ? `<span class="badge b-red">revoked (seq ≤ ${m.max_valid_seq} valid)</span>` : '<span class="badge b-teal">active</span>'}</td></tr>`).join("")}</tbody></table></div></div>
    <div class="grid g2" style="margin-top:14px"><div class="card"><h3>Security alerts (replicated)</h3>${s.alerts.map((a) => `<div class="errbox small"><b>${esc(a.kind)}</b> — ${esc(a.detail)} <span class="muted">reported by ${short(a.reported_by)} ${age(a.at)}</span></div>`).join("") || '<div class="okbox">No alerts.</div>'}
      <h3 style="margin-top:12px">Quarantined input</h3><table><tbody>${s.quarantine.slice(0, 15).map((q) => `<tr><td class="small">${age(q.ts)}</td><td><span class="badge b-red">${esc(q.reason)}</span></td><td class="mono small">${short(q.peer_id)}</td></tr>`).join("") || '<tr><td class="muted">Empty.</td></tr>'}</tbody></table></div>
      <div class="card"><h3>Audit log</h3><div class="feed" style="max-height:420px">${s.audit.map((a) => `<div><span class="muted">${new Date(a.ts).toLocaleTimeString()}</span> <span class="badge ${a.severity === "critical" ? "b-red" : a.severity === "warning" ? "b-amber" : "b-muted"}">${esc(a.kind)}</span> <span class="small mono">${esc(JSON.stringify(a.detail).slice(0, 140))}</span></div>`).join("")}</div></div></div>`;
};

/* -------------------------------------------------------------------- benchmarks */
VIEWS.benchmarks = async (el) => {
  const b = await api("/api/benchmarks");
  el.innerHTML = head("Benchmarks", "Measured results produced by benchmarks/run_all.py. Nothing on this page is hand-entered.") +
    (b.results.length ? b.results.map((r) => `<div class="card" style="margin-bottom:14px"><div class="chips"><h2 style="margin:0">${esc(r.title || r.name)}</h2><span class="badge ${r.kind && r.kind.includes("simulat") ? "b-amber" : "b-teal"}">${esc(r.kind || "")}</span><span class="small muted">${esc(r.generated_at || "")}</span></div>
      <p class="small muted">${esc(r.notes || "")}</p><pre>${esc(JSON.stringify(r.results, null, 2))}</pre><div class="small muted">environment: ${esc(JSON.stringify(r.environment || {}))}</div></div>`).join("")
      : `<div class="warnbox">No benchmark results found in <span class="mono">${esc(b.source)}</span>. Run <span class="mono">python benchmarks/run_all.py</span>.</div>`);
};

/* -------------------------------------------------------------------- settings */
VIEWS.settings = async (el) => {
  el.innerHTML = head("Settings", "Local preferences of this dashboard and this node.") + `
    <div class="grid g2"><div class="card"><h3>Appearance</h3><div class="chips"><button class="btn" data-theme="auto">System</button><button class="btn" data-theme="dark">Dark</button><button class="btn" data-theme="light">Light</button></div>
      <h3 style="margin-top:14px">API token</h3><p class="small muted">Only needed when the node runs with NEXUS_API_TOKEN (non-loopback API).</p><div class="chips"><input class="inp" id="tok" type="password" value="${esc(S.token)}"><button class="btn" id="tokSave">Save</button></div></div>
      <div class="card"><h3>Data</h3><p class="small">Export a redacted demo log (coordinates rounded to ~1 km, free text removed).</p><button class="btn" id="exp">Download redacted export</button>
      <h3 style="margin-top:14px">Retention</h3><p class="small muted">Expired, non-critical events are compacted on this device only. Deletion cannot be guaranteed on peers that are disconnected.</p>
      <h3 style="margin-top:14px">Safety</h3><p class="small">NEXUS supports human-supervised coordination. It does not replace emergency services, diagnose, rank lives, or guarantee safe routes.</p></div></div>`;
  el.querySelectorAll("[data-theme]").forEach((b) => b.addEventListener("click", () => setTheme(b.dataset.theme)));
  $("#tokSave").addEventListener("click", () => { S.token = $("#tok").value; localStorage.setItem("nexus.token", S.token); toast("Saved"); refreshStatus(); });
  $("#exp").addEventListener("click", async () => { const d = await api("/api/export"); const a = document.createElement("a"); a.href = URL.createObjectURL(new Blob([JSON.stringify(d, null, 1)], { type: "application/json" })); a.download = "nexus-redacted-export.json"; a.click(); });
};
function setTheme(t) { localStorage.setItem("nexus.theme", t); document.documentElement.className = t === "dark" ? "" : t; }

/* -------------------------------------------------------------------- report dialog */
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
    toast(S.status.connected_peers.length ? "Saved, signed and sent to peers" : "Saved locally — not delivered (no peers reachable). Will retry automatically.");
    openIncident(r.event_id); } catch (err) { toast(err.message, true); }
});

setTheme(localStorage.getItem("nexus.theme") || "dark");
refreshStatus().then(render); connectWS(); setInterval(refreshStatus, 5000);
