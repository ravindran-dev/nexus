/* NEXUS dashboard — vanilla JS; talks only to this device's local API. No popups: forms are
   inline, confirmations are two-step buttons, feedback goes to the status line in the top bar. */
"use strict";
const $ = (s, el = document) => el.querySelector(s);
const $$ = (s, el = document) => [...el.querySelectorAll(s)];
const esc = (v) => String(v ?? "").replace(/[&<>"']/g, (c) => ({ "&": "&amp;", "<": "&lt;", ">": "&gt;", '"': "&quot;", "'": "&#39;" }[c]));
const S = { view: "map", status: null, overview: null, names: {}, algo: "mincost", token: localStorage.getItem("nexus.token") || "",
  graph: null, P: null, map: { tab: "list", sel: null, road: null, loc: null, vb: null }, detail: null };
const LABELS = { unverified: ["Unverified", "b-amber"], partially_corroborated: ["Partly corroborated", "b-blue"],
  multi_source_corroborated: ["Corroborated", "b-teal"], conflicting: ["Conflicting", "b-red"], resolved: ["Resolved", "b-muted"], stale: ["Stale", "b-amber"] };
const SEV = { 5: "Critical", 4: "High", 3: "Moderate", 2: "Low", 1: "Minimal" };
const SEVCOL = { 5: "#ff5a67", 4: "#ff8a4c", 3: "#ffb547", 2: "#8b97ad", 1: "#8b97ad" };
const ROADST = { blocked: "#ff5a67", flooded: "#5aa9ff", passable: "#3ddc84" };
const CATS = [["stranded_people", "Stranded people"], ["flooding", "Flooding"], ["medical", "Medical"], ["blocked_road", "Blocked road"], ["shelter_need", "Shelter need"],
  ["supply_need", "Supply need"], ["structural_damage", "Structural damage"], ["fire", "Fire"], ["power_outage", "Power outage"], ["other", "Other"]];
const RTYPES = ["boat", "vehicle", "rescue_team", "medical_team", "first_aid_kit", "shelter", "food_water", "generator", "comm_equipment"];
const ROLES = ["civilian_reporter", "rescue_volunteer", "authorized_responder", "incident_coordinator", "observer"];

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
let flashT;
function flash(msg, err = false) { const f = $("#flash"); f.textContent = msg; f.className = "flash on " + (err ? "err" : "ok"); clearTimeout(flashT); flashT = setTimeout(() => f.classList.remove("on"), 4500); }
function age(ms) { if (ms == null) return "—"; const s = Math.max(0, (Date.now() - ms) / 1000); if (s < 60) return "just now"; if (s < 3600) return Math.round(s / 60) + " min ago"; if (s < 86400) return (s / 3600).toFixed(1) + " h ago"; return Math.round(s / 86400) + " d ago"; }
const who = (id) => id === S.status?.node_id ? "this device" : esc(S.names[id] || String(id || "").slice(0, 8));
const pretty = (t) => String(t || "").replaceAll("_", " ");
const sev = (n) => `<span class="sev sev${n}">${n} ${SEV[n] || ""}</span>`;
const label = (l) => { const [t, c] = LABELS[l] || [l || "—", "b-muted"]; return `<span class="badge ${c}">${esc(t)}</span>`; };
const confBar = (c) => { const p = Math.round((c || 0) * 100); return `<div style="min-width:110px"><div class="bar ${p >= 70 ? "" : p >= 40 ? "amber" : "red"}"><i style="width:${p}%"></i></div><span class="small muted">${p}% confidence</span></div>`; };
const role = () => S.status?.role;
const isCoord = () => ["incident_coordinator", "administrator"].includes(role());
const isResponder = () => ["authorized_responder", "incident_coordinator", "administrator"].includes(role());
const typing = () => document.activeElement?.matches("input,textarea,select");
const fmtLoc = (l) => `${(+l.lat).toFixed(5)}, ${(+l.lon).toFixed(5)}`;
function onSubmit(form, fn) {
  form.addEventListener("submit", async (e) => { e.preventDefault(); const err = $(".ferr", form); if (err) err.textContent = "";
    const btn = e.submitter || $("button:not([type=button])", form); if (btn) btn.disabled = true;
    try { await fn(Object.fromEntries(new FormData(form)), e.submitter); } catch (x) { if (err) err.textContent = x.message; else flash(x.message, true); } finally { if (btn && btn.isConnected) btn.disabled = false; } });
}
/* two-step confirm instead of confirm(): first click arms, a second click within 4 s runs */
function arm(btn, fn, armedText = "Click again to confirm") {
  btn.addEventListener("click", async () => {
    if (!btn.classList.contains("armed")) { const t = btn.textContent; btn.classList.add("armed"); btn.textContent = armedText;
      setTimeout(() => { btn.classList.remove("armed"); btn.textContent = t; }, 4000); return; }
    btn.disabled = true; try { await fn(); } catch (x) { flash(x.message, true); } finally { btn.disabled = false; }
  });
}
function locate(cb, errEl) {
  if (!navigator.geolocation) { errEl.textContent = "This browser has no location access. Click the map instead."; return; }
  errEl.textContent = "Getting location…";
  navigator.geolocation.getCurrentPosition((p) => { errEl.textContent = ""; cb({ lat: p.coords.latitude, lon: p.coords.longitude, src: "gps", acc: Math.round(p.coords.accuracy) }); },
    () => { errEl.textContent = "Location unavailable (no GPS fix offline). Click the map instead."; }, { enableHighAccuracy: true, timeout: 8000 });
}

/* ================================================================== shell */
async function refreshStatus() {
  try {
    const [s, o] = await Promise.all([api("/api/status"), api("/api/overview")]);
    S.status = s; S.overview = o;
    const peers = s.connected_peers.length;
    $("#groupName").textContent = s.group?.name || "offline coordination";
    $("#nodeChip").innerHTML = `<span class="pill"><span class="dot ${peers ? "ok" : "warn"}"></span>${peers ? `${peers} device${peers > 1 ? "s" : ""} connected` : "No devices in range"}</span>
      <span class="pill"><b>${esc(s.display_name)}</b><span class="muted">${esc(pretty(s.role || "not enrolled"))}</span></span>`;
    $("#cntInc").textContent = o.open_incidents || "";
    $("#cntConf").textContent = o.conflicts || "";
    $("#cntJoin").textContent = s.pending_joins || "";
    if (S.shownWaiting !== undefined && S.shownWaiting !== (!s.role && !s.is_admin)) render();
  } catch (e) { $("#nodeChip").innerHTML = `<span class="pill"><span class="dot bad"></span>Local node not reachable</span>`; }
}
async function refreshNames() { try { const j = await api("/api/join"); S.names = Object.fromEntries(j.members.map((m) => [m.node_id, m.display_name])); } catch {} }
let pend = null;
function liveUpdate() { clearTimeout(pend); pend = setTimeout(async () => {
  await refreshStatus();
  if (S.shownWaiting) return render();
  if (S.view === "map") return refreshMap();
  if (!typing()) render();
}, 300); }
function connectWS() {
  const ws = new WebSocket((location.protocol === "https:" ? "wss://" : "ws://") + location.host + "/ws" + (S.token ? "?token=" + encodeURIComponent(S.token) : ""));
  ws.onmessage = (m) => { const d = JSON.parse(m.data); if (d.kind === "hello") return;
    if (d.kind === "join" || (d.type || "").startsWith("MEMBERSHIP")) refreshNames();
    liveUpdate(); };
  ws.onclose = () => setTimeout(connectWS, 2000);
}
function go(view, detail = null) {
  $$(".sidenav button").forEach((x) => x.classList.toggle("active", x.dataset.view === view));
  S.view = view; S.detail = detail; render(); $("#main").focus({ preventScroll: true });
}
$$(".sidenav button").forEach((b) => b.addEventListener("click", () => go(b.dataset.view)));
async function render() {
  const main = $("#main");
  S.shownWaiting = !!(S.status && !S.status.role && !S.status.is_admin);
  document.body.classList.toggle("waiting", S.shownWaiting);
  if (S.shownWaiting) return renderWaiting(main);
  main.classList.toggle("full", S.view === "map");
  try { await VIEWS[S.view](main); } catch (e) { main.classList.remove("full"); main.innerHTML = `<div class="note err">Could not load ${esc(S.view)}: ${esc(e.message)}</div>`; }
}
function head(title, sub, right = "") { return `<div class="pagehead"><div><h1>${title}</h1><div class="muted">${sub}</div></div><div class="sp"></div>${right}</div>`; }
function renderWaiting(main) {
  main.classList.remove("full");
  const s = S.status, rejected = s.join_state === "rejected";
  main.innerHTML = `<div class="waiting card">${rejected ? "" : '<div class="spinner"></div>'}
    <h1>${rejected ? "Join request declined" : "Waiting for approval"}</h1>
    <p class="muted">${rejected ? "The administrator declined this device." : s.connected_peers.length ? "Connected to the group administrator. Ask them to approve this device on their Devices screen." : "Looking for the group administrator's device on this network…"}</p>
    <h3 style="margin-top:22px">This device's fingerprint</h3><div class="fp">${esc(s.fingerprint)}</div>
    <p class="small muted" style="margin-top:8px">The administrator should see the same fingerprint before approving.</p></div>`;
}

const VIEWS = {};

/* ================================================================== MAP (home) */
const W = 1000, H = 700;
function projector(nodes) {
  const pts = Object.values(nodes); const lats = pts.map((p) => p[0]), lons = pts.map((p) => p[1]);
  const [a, b, c, d] = [Math.min(...lats), Math.max(...lats), Math.min(...lons), Math.max(...lons)];
  const cosl = Math.cos(((a + b) / 2) * Math.PI / 180);
  const k = Math.min((W - 40) / ((d - c) * cosl), (H - 40) / (b - a));
  const ox = (W - (d - c) * cosl * k) / 2, oy = (H - (b - a) * k) / 2;
  return { x: (lon) => ox + (lon - c) * cosl * k, y: (lat) => H - (oy + (lat - a) * k), inv: (x, y) => [a + (H - y - oy) / k, c + (x - ox) / (cosl * k)], mpu: 111320 / k };
}
const pathOf = (pts, P) => "M" + pts.map((p) => `${P.x(p[1]).toFixed(1)},${P.y(p[0]).toFixed(1)}`).join("L");

VIEWS.map = async (el) => {
  if (!S.graph) { const m = await api("/api/map"); S.graph = m.graph; if (S.graph) S.P = projector(S.graph.nodes); }
  const g = S.graph, P = S.P;
  el.innerHTML = `<div class="workspace"><div class="mapcol"><div class="statstrip" id="strip"></div>
      <div class="mapwrap" id="mapwrap">${g ? `<svg id="mapsvg" role="img" aria-label="Offline map of ${esc(g.name)}">
        <g id="base">${(g.water || []).map((w) => { const closed = w.length > 3 && w[0][0] === w[w.length - 1][0] && w[0][1] === w[w.length - 1][1];
            return `<path class="${closed ? "water" : "wline"}" d="${pathOf(w, P)}${closed ? "Z" : ""}"/>`; }).join("")}
          ${g.segments.map((s) => { const d = pathOf(s.geom || [g.nodes[s.a], g.nodes[s.b]], P);
            return `<path class="hit" data-seg="${s.id}" d="${d}"><title>${esc(s.name)}</title></path><path class="road${s.class === "arterial" ? " art" : ""}${s.flood_prone ? " fp" : ""}" id="r-${s.id}" d="${d}" stroke-width="${s.class === "arterial" ? 3.2 : 1.8}"/>`; }).join("")}</g>
        <g id="routes"></g><g id="marks"></g></svg>
        <div class="hint-top" id="hint"></div>
        <div class="mapctl"><button id="zin" title="Zoom in">+</button><button id="zout" title="Zoom out">−</button><button id="zfit" title="Fit">⤢</button></div>
        <div class="legend"><span><span class="dot" style="background:#ff5a67"></span>incident</span><span><span class="dot" style="background:#2ee6c5;border-radius:3px"></span>resource</span>
          <span><svg width="22" height="6"><line x1="0" y1="3" x2="22" y2="3" stroke="#ff5a67" stroke-width="4"/></svg>blocked</span><span><svg width="22" height="6"><line x1="0" y1="3" x2="22" y2="3" stroke="#5aa9ff" stroke-width="4"/></svg>flooded</span>
          <span><svg width="22" height="6"><line x1="0" y1="3" x2="22" y2="3" stroke="#3ddc84" stroke-width="4"/></svg>passable</span><span><svg width="22" height="6"><line x1="0" y1="3" x2="22" y2="3" stroke="#7d8ba3" stroke-width="2" stroke-dasharray="1 4"/></svg>flood-prone (near water)</span>
          <span><svg width="22" height="6"><line x1="0" y1="3" x2="22" y2="3" stroke="#a78bfa" stroke-width="3" stroke-dasharray="2 5"/></svg>suggested route</span></div>
        <div class="attrib">${esc(g.name)} · ${esc(g.license)}</div>` : '<div class="empty">No offline map on this device. Reporting still works from the panel.</div>'}</div></div>
    <aside class="panel"><div class="tabs"><button data-tab="list">Incidents</button><button data-tab="report">Report</button><button data-tab="resource">Resource</button></div><div class="pbody" id="pbody"></div></aside></div>`;
  $$(".tabs button", el).forEach((b) => b.addEventListener("click", () => setTab(b.dataset.tab)));
  if (g) initMapInteraction();
  setTab(S.map.tab, true);
  await refreshMap();
};
function setTab(tab, keep = false) {
  S.map.tab = tab; if (!keep && tab === "list") { S.map.sel = null; S.map.road = null; }
  $$(".tabs button").forEach((b) => b.classList.toggle("on", b.dataset.tab === (["detail", "road"].includes(tab) ? "list" : tab)));
  const picking = ["report", "resource"].includes(tab), hint = $("#hint");
  $("#mapsvg")?.classList.toggle("picking", picking);
  if (hint) hint.textContent = picking ? "Click the map to set the location · scroll to zoom, drag to pan" : "Click a road to set its status · open Report to place an incident · scroll to zoom, drag to pan";
  renderPanel(); drawMarks();
}
function setVB(vb) { S.map.vb = vb; const svg = $("#mapsvg"); if (svg) svg.setAttribute("viewBox", vb.join(" ")); drawMarks(); }
function initMapInteraction() {
  const svg = $("#mapsvg");
  if (!S.map.vb) S.map.vb = [0, 0, W, H];
  svg.setAttribute("viewBox", S.map.vb.join(" "));
  svg.setAttribute("preserveAspectRatio", "xMidYMid meet");
  const toSvg = (cx, cy) => { const pt = svg.createSVGPoint(); pt.x = cx; pt.y = cy; return pt.matrixTransform(svg.getScreenCTM().inverse()); };
  const zoom = (f, cx, cy) => { const [x, y, w, h] = S.map.vb; const nw = Math.min(W * 1.5, Math.max(W / 40, w * f)), r = nw / w;
    const p = cx == null ? { x: x + w / 2, y: y + h / 2 } : toSvg(cx, cy); setVB([p.x - (p.x - x) * r, p.y - (p.y - y) * r, nw, h * r]); };
  svg.addEventListener("wheel", (e) => { e.preventDefault(); zoom(e.deltaY > 0 ? 1.2 : 1 / 1.2, e.clientX, e.clientY); }, { passive: false });
  $("#zin").onclick = () => zoom(1 / 1.5); $("#zout").onclick = () => zoom(1.5); $("#zfit").onclick = () => setVB([0, 0, W, H]);
  let drag = null;
  svg.addEventListener("pointerdown", (e) => { drag = { x: e.clientX, y: e.clientY, vb: [...S.map.vb], moved: false, target: e.target, ctm: svg.getScreenCTM() }; try { svg.setPointerCapture(e.pointerId); } catch {} });
  svg.addEventListener("pointermove", (e) => { if (!drag) return; const dx = e.clientX - drag.x, dy = e.clientY - drag.y;
    if (!drag.moved && Math.hypot(dx, dy) < 5) return; drag.moved = true; svg.classList.add("dragging");
    const s = 1 / drag.ctm.a; S.map.vb = [drag.vb[0] - dx * s, drag.vb[1] - dy * s, drag.vb[2], drag.vb[3]]; svg.setAttribute("viewBox", S.map.vb.join(" ")); });
  svg.addEventListener("pointerup", (e) => { svg.classList.remove("dragging"); const d = drag; drag = null; if (!d || d.moved) return;
    const picking = ["report", "resource"].includes(S.map.tab);
    const t = d.target.closest(picking ? "[data-inc]" : "[data-inc],[data-res],[data-seg]");
    if (t?.dataset.inc) { S.map.sel = t.dataset.inc; return setTab("detail", true); }
    if (t?.dataset.seg) { S.map.road = t.dataset.seg; return setTab("road", true); }
    const p = toSvg(e.clientX, e.clientY), [lat, lon] = S.P.inv(p.x, p.y);
    S.map.loc = { lat, lon, src: "manual", acc: Math.max(15, Math.round(S.map.vb[2] / W * 60)) };
    setTab(S.map.tab === "resource" ? "resource" : "report", true); });
}
let MAPDATA = null, RECS = null;
async function refreshMap() {
  const [m, rec] = await Promise.all([api("/api/map?graph=false"), isResponder() ? api("/api/recommendations?algorithm=mincost").catch(() => null) : null]);
  MAPDATA = m; RECS = rec;
  const o = S.overview, strip = $("#strip");
  if (strip && o) strip.innerHTML = [[o.open_incidents, "open incidents", o.open_incidents ? "warn" : ""], [o.unassigned, "awaiting a resource", o.unassigned ? "bad" : "ok"],
    [`${o.resources_available}/${o.resources_total}`, "resources available", ""], [o.conflicts, "conflicts", o.conflicts ? "bad" : "ok"],
    [o.connected_peers, "devices connected", o.connected_peers ? "ok" : "warn"]].map(([v, l, c]) => `<div class="${c}"><b>${v}</b><span>${l}</span></div>`).join("");
  $$("#base .road.st").forEach((r) => { r.classList.remove("st"); r.style.stroke = ""; r.style.strokeDasharray = ""; });
  Object.entries(m.roads || {}).forEach(([sid, st]) => { const r = document.getElementById("r-" + sid); if (r && ROADST[st]) { r.classList.add("st"); r.style.stroke = ROADST[st]; r.style.strokeDasharray = st === "flooded" ? "6 4" : "none"; } });
  const rt = $("#routes");
  if (rt && S.graph) { const segs = new Map(S.graph.segments.map((s) => [s.id, s]));
    rt.innerHTML = (rec?.recommendations || []).filter((r) => r.route?.found).flatMap((r) => r.route.segments.map((id) => segs.get(id)).filter(Boolean)
      .map((s) => `<path class="route" d="${pathOf(s.geom || [S.graph.nodes[s.a], S.graph.nodes[s.b]], S.P)}"/>`)).join(""); }
  drawMarks();
  if (["list", "detail", "road"].includes(S.map.tab) && !($("#pbody")?.contains(document.activeElement) && typing())) renderPanel();
}
function drawMarks() {
  const mk = $("#marks"); if (!mk || !MAPDATA || !S.P) return;
  const P = S.P, k = Math.max((S.map.vb ? S.map.vb[2] : W) / W, 0.12), r = 11 * k, sw = 2.5 * k;
  const ICON = { boat: "⛵", medical_team: "✚", first_aid_kit: "+", vehicle: "▣", shelter: "⌂", rescue_team: "R", food_water: "◍", generator: "⚡", comm_equipment: "◉" };
  const res = MAPDATA.resources.map((x) => { const cx = P.x(x.location.lon), cy = P.y(x.location.lat);
    return `<g class="marker" data-res="${esc(x.id)}"><rect x="${cx - r}" y="${cy - r}" width="${2 * r}" height="${2 * r}" rx="${r * .55}" fill="${x.available ? "#2ee6c5" : "#5b6780"}" stroke="#0b1220" stroke-width="${sw}"/>
      <text x="${cx}" y="${cy + r * .38}" text-anchor="middle" font-size="${r * 1.05}" font-weight="800" fill="#04201b">${ICON[x.type] || "•"}</text><title>${esc(x.name)} · ${esc(pretty(x.type))} · ${x.available ? "available" : "unavailable"}</title></g>`; }).join("");
  const inc = MAPDATA.incidents.filter((i) => i.status !== "resolved").map((i) => { const cx = P.x(i.location.lon), cy = P.y(i.location.lat), c = SEVCOL[i.severity], sel = S.map.sel === i.id && S.map.tab === "detail";
    const acc = Math.max(r, (i.location.accuracy_m || 0) / P.mpu);
    return `<g class="marker" data-inc="${i.id}"><circle cx="${cx}" cy="${cy}" r="${acc}" fill="${c}" opacity=".13"/>${sel ? `<circle cx="${cx}" cy="${cy}" r="${r * 1.7}" fill="none" stroke="${c}" stroke-width="${sw}"/>` : ""}
      <circle cx="${cx}" cy="${cy}" r="${r}" fill="${c}" stroke="#0b1220" stroke-width="${sw}"/><text x="${cx}" y="${cy + r * .4}" text-anchor="middle" font-size="${r * 1.1}" font-weight="800" fill="#0b1220">${i.severity}</text>
      <title>${esc(i.title)} · ${esc(SEV[i.severity])} · ${esc(LABELS[i.label]?.[0] || "")}</title></g>`; }).join("");
  const l = S.map.loc && ["report", "resource"].includes(S.map.tab) ? (() => { const cx = P.x(S.map.loc.lon), cy = P.y(S.map.loc.lat);
    return `<g style="pointer-events:none"><circle cx="${cx}" cy="${cy}" r="${r * 1.6}" fill="none" stroke="#2ee6c5" stroke-width="${sw}" stroke-dasharray="${r * .5} ${r * .35}"/><circle cx="${cx}" cy="${cy}" r="${r * .45}" fill="#2ee6c5"/></g>`; })() : "";
  mk.innerHTML = res + inc + l;
  $$("#base .road.sel").forEach((x) => x.classList.remove("sel"));
  if (S.map.tab === "road" && S.map.road) document.getElementById("r-" + S.map.road)?.classList.add("sel");
}
function renderPanel() {
  const pb = $("#pbody"); if (!pb) return;
  const t = S.map.tab;
  if (t === "report") return panelReport(pb);
  if (t === "resource") return panelResource(pb);
  if (t === "road") return panelRoad(pb);
  if (t === "detail" && S.map.sel) return renderIncidentDetail(pb, S.map.sel, true);
  panelList(pb);
}
function panelList(pb) {
  if (!MAPDATA) { pb.innerHTML = '<div class="empty">Loading…</div>'; return; }
  const list = [...MAPDATA.incidents].sort((a, b) => (a.status === "resolved") - (b.status === "resolved") || b.severity - a.severity);
  pb.innerHTML = list.length ? list.map((i) => `<div class="irow" data-inc="${i.id}"><span class="dot" style="background:${i.status === "resolved" ? "#5b6780" : SEVCOL[i.severity]};margin-top:7px"></span>
      <div style="min-width:0;flex:1"><div style="font-weight:600">${esc(i.title)}</div><div class="small muted">${esc(pretty(i.category))} · ${esc(SEV[i.severity])}${i.status === "resolved" ? " · resolved" : ""}</div><div style="margin-top:5px">${label(i.label)}</div></div></div>`).join("")
    : `<div class="empty"><b style="color:var(--text)">No incidents reported yet</b><br><br>Click the map where something is happening, or open <b>Report</b>.<br>Reports from every connected device appear here live.</div>`;
  $$("[data-inc]", pb).forEach((r) => r.addEventListener("click", () => { S.map.sel = r.dataset.inc; setTab("detail", true); }));
}
function locBox(loc) {
  return `<div class="locbox ${loc ? "set" : ""}">${loc ? `<span>📍</span><span style="flex:1">${fmtLoc(loc)} · ±${loc.acc} m · ${loc.src === "gps" ? "GPS" : "picked on map"}</span>` : '<span style="flex:1">Click the map to set the location</span>'}
    <button type="button" class="btn sm ghost" id="gps">Use my location</button></div>`;
}
function panelReport(pb) {
  const loc = S.map.loc, prev = $("#repForm", pb) ? Object.fromEntries(new FormData($("#repForm", pb))) : null;
  pb.innerHTML = `<form class="form" id="repForm" autocomplete="off"><div><h2 style="margin:0">Report an incident</h2><div class="small muted">Signed on this device, saved first, then sent to every device in range.</div></div>
    ${locBox(loc)}
    <label>What is happening?<input name="title" required maxlength="120" placeholder="e.g. Family stranded on first floor"></label>
    <div class="row2"><label>Category<select name="category">${CATS.map(([v, l]) => `<option value="${v}">${l}</option>`).join("")}</select></label>
      <label>People affected<input name="people" type="number" min="0" placeholder="unknown"></label></div>
    <label>Severity<div class="seg">${[1, 2, 3, 4, 5].map((n) => `<label style="--c:${SEVCOL[n]}"><input type="radio" name="severity" value="${n}" ${n === 4 ? "checked" : ""}>${n} ${n === 5 ? "Critical" : n === 1 ? "Low" : ""}</label>`).join("")}</div></label>
    <div class="row2"><label>Needs<select name="need"><option value="">Nothing specific</option>${RTYPES.slice(0, 8).map((t) => `<option value="${t}">${pretty(t)}</option>`).join("")}</select></label>
      <label>Units<input name="units" type="number" min="1" value="1"></label></div>
    <label>Details<textarea name="description" rows="3" maxlength="2000" placeholder="Landmark, access, water level…"></textarea></label>
    <div class="ferr"></div><button class="btn primary block">Sign &amp; send report</button></form>`;
  const form = $("#repForm", pb);
  if (prev) Object.entries(prev).forEach(([k, v]) => { const f = form.elements[k]; if (f && f.type !== "radio" && !(f instanceof RadioNodeList)) f.value = v; else if (f instanceof RadioNodeList) f.value = v; });
  $("#gps", pb).onclick = () => locate((l) => { S.map.loc = l; panelReport(pb); drawMarks(); }, $(".ferr", pb));
  onSubmit(form, async (f) => {
    if (!S.map.loc) throw new Error("Set the location first: click the map or use your location.");
    const r = await post("/api/reports", { title: f.title, category: f.category, description: f.description || "", severity: +f.severity,
      people_affected: f.people ? +f.people : null, lat: S.map.loc.lat, lon: S.map.loc.lon, accuracy_m: S.map.loc.acc, location_source: S.map.loc.src,
      needs: f.need ? [{ resource_type: f.need, units: Math.max(1, +f.units || 1) }] : [] });
    const n = S.status.connected_peers.length;
    flash(n ? `Report signed and sent to ${n} device${n > 1 ? "s" : ""}` : "Report saved on this device · it will send when a device is in range");
    S.map.loc = null; pb.innerHTML = ""; S.map.sel = r.event_id; await refreshMap(); setTab("detail", true);
  });
}
function panelResource(pb) {
  const loc = S.map.loc, prev = $("#resForm", pb) ? Object.fromEntries(new FormData($("#resForm", pb))) : null;
  pb.innerHTML = `<form class="form" id="resForm" autocomplete="off"><div><h2 style="margin:0">Add a resource</h2><div class="small muted">Something your team can send: a boat, a medical team, a shelter. Only this device can update it later.</div></div>
    ${locBox(loc)}
    <div class="row2"><label>Type<select name="type">${RTYPES.map((t) => `<option value="${t}">${pretty(t)}</option>`).join("")}</select></label>
      <label>Capacity<input name="capacity" type="number" min="1" value="1"></label></div>
    <label>Name<input name="name" required maxlength="80" placeholder="e.g. Fishermen's boat, Velachery"></label>
    <div class="ferr"></div><button class="btn primary block">Add resource</button></form>`;
  const form = $("#resForm", pb);
  if (prev) Object.entries(prev).forEach(([k, v]) => { if (form.elements[k]) form.elements[k].value = v; });
  $("#gps", pb).onclick = () => locate((l) => { S.map.loc = l; panelResource(pb); drawMarks(); }, $(".ferr", pb));
  onSubmit(form, async (f) => {
    if (!S.map.loc) throw new Error("Set where the resource is: click the map or use your location.");
    const slug = f.name.toLowerCase().replace(/[^a-z0-9]+/g, "-").replace(/^-|-$/g, "").slice(0, 24) || f.type;
    await post("/api/resources", { resource_id: `${slug}-${Date.now().toString(36).slice(-4)}`, resource_type: f.type, name: f.name, capacity: +f.capacity || 1,
      lat: S.map.loc.lat, lon: S.map.loc.lon, accuracy_m: S.map.loc.acc });
    flash(`${f.name} added and shared`); S.map.loc = null; pb.innerHTML = ""; setTab("list"); refreshMap();
  });
}
function panelRoad(pb) {
  const s = S.graph.segments.find((x) => x.id === S.map.road); if (!s) return setTab("list");
  const st = (MAPDATA?.roads || {})[s.id] || "unknown";
  pb.innerHTML = `<button class="back">← Incidents</button><h2>${esc(s.name)}</h2>
    <div class="chips" style="margin-bottom:14px"><span class="badge ${st === "blocked" ? "b-red" : st === "flooded" ? "b-blue" : st === "passable" ? "b-green" : "b-muted"}">${esc(st)}</span>
      ${s.flood_prone ? '<span class="badge b-amber">near water: flood-prone</span>' : ""}<span class="badge b-muted">${Math.round(s.length_m || 0)} m</span></div>
    <h3>What is this road like now?</h3><div class="grid" style="grid-template-columns:1fr 1fr;gap:8px">
      ${[["blocked", "Blocked"], ["flooded", "Flooded"], ["passable", "Passable"], ["unknown", "Not sure"]].map(([v, l]) => `<button class="btn ${v === st ? "primary" : ""}" data-st="${v}">${l}</button>`).join("")}</div>
    <p class="small muted" style="margin-top:12px">Every device routes boats and vehicles around roads reported blocked or flooded.</p>`;
  $(".back", pb).onclick = () => setTab("list");
  $$("[data-st]", pb).forEach((b) => b.addEventListener("click", async () => { try { await post("/api/roads/" + encodeURIComponent(s.id), { status: b.dataset.st, note: "" });
    flash(`${s.name} marked ${b.dataset.st}`); await refreshMap(); } catch (x) { flash(x.message, true); } }));
}

/* ================================================================== incident detail (map panel + incidents page) */
async function renderIncidentDetail(box, id, inPanel = false) {
  let d; try { d = await api("/api/incidents/" + id); } catch { box.innerHTML = '<div class="empty">This incident is not known to this device.</div>'; return; }
  const i = d.incident, a = d.assessment;
  const dups = (await api("/api/duplicates")).filter((x) => x.a === id || x.b === id);
  const titleOf = (oid) => esc(MAPDATA?.incidents.find((q) => q.id === oid)?.title || "another report");
  const statuses = ["under_review", "corroborated", "disputed", "resolved", "reopened"].filter((s) => isResponder() || !["corroborated", "disputed", "resolved"].includes(s));
  box.innerHTML = `${inPanel ? '<button class="back">← Incidents</button>' : ""}<h2>${esc(i.title)}</h2>
    <div class="chips">${sev(i.severity.value)} ${label(a.label)} <span class="badge b-muted">${esc(pretty(i.category))}</span> <span class="badge b-muted">${esc(pretty(i.status.value))}</span></div>
    ${i.status.conflicted || i.severity.conflicted ? '<div class="note err">Two devices changed this at the same time. Resolve it under Coordination before acting.</div>' : ""}
    <div style="margin:14px 0">${confBar(a.confidence)}</div>
    <dl class="kv">${i.description ? `<dt>Details</dt><dd>${esc(i.description)}</dd>` : ""}
      <dt>Reported</dt><dd>${age(i.created_at)} by <b>${who(i.created_by)}</b></dd>
      <dt>Location</dt><dd>${fmtLoc(i.location)} · ±${i.location.accuracy_m} m · ${esc(i.location.source)}</dd>
      <dt>People</dt><dd>${esc(i.people_affected.value ?? "unknown")}</dd>
      <dt>Needs</dt><dd>${(i.needs.value || []).map((n) => `${n.units} × ${esc(pretty(n.resource_type))}`).join(", ") || "—"}</dd>
      <dt>Assigned</dt><dd>${d.assignments.filter((x) => x.state === "approved").map((x) => esc(x.resource_id)).join(", ") || '<span class="muted">nothing yet</span>'}</dd></dl>
    <h3 style="margin-top:18px">Why this confidence</h3><ul class="small" style="margin:0;padding-left:18px;color:var(--text2)">${a.factors.map((f) => `<li>${esc(f)}</li>`).join("")}</ul>
    ${dups.length ? `<h3 style="margin-top:18px">Possible duplicates</h3>${dups.map((x) => { const other = x.a === id ? x.b : x.a; return `<div class="item small"><b>${titleOf(other)}</b> · ${Math.round(x.score * 100)}% match
      <div class="muted">${x.explanation.map(esc).join(" · ")}</div><div class="chips" style="margin-top:6px"><button class="btn sm" data-link="${other}|DUPLICATE_OF">Same incident</button><button class="btn sm ghost" data-link="${other}|CORROBORATES">Corroborates</button></div></div>`; }).join("")}` : ""}
    <h3 style="margin-top:18px">Observations · ${d.observations.length}</h3>${d.observations.map((o) => `<div class="item small"><span class="badge ${o.stance === "contradicts" ? "b-red" : o.source_type === "model" ? "b-violet" : "b-muted"}">${o.stance === "contradicts" ? "contradicts" : o.source_type === "model" ? "camera" : "supports"}</span> ${esc(o.description)} <span class="muted">· ${who(o.origin)} · ${age(o.created_at)}</span></div>`).join("") || '<p class="small muted">None yet.</p>'}
    <form class="form" id="obsForm" style="margin-top:10px"><textarea name="text" rows="2" required maxlength="500" placeholder="Add what you see here…"></textarea>
      <div class="chips"><button class="btn sm" name="stance" value="supports">Add observation</button><button class="btn sm ghost" name="stance" value="contradicts">Report contradiction</button></div><div class="ferr"></div></form>
    <h3 style="margin-top:18px">Status</h3><div class="chips">${statuses.map((s) => `<button class="btn sm ${s === i.status.value ? "primary" : "ghost"}" data-status="${s}">${pretty(s)}</button>`).join("")}</div>
    <h3 style="margin-top:18px">History</h3><ul class="timeline">${d.timeline.map((t) => `<li><b>${esc(t.summary)}</b><div class="small muted">${age(t.at)} · ${who(t.by)}${t.hops ? ` · relayed ${t.hops} hop${t.hops > 1 ? "s" : ""}` : ""}</div></li>`).join("")}</ul>`;
  $(".back", box)?.addEventListener("click", () => setTab("list"));
  $$("[data-status]", box).forEach((b) => b.addEventListener("click", async () => { try { await post(`/api/incidents/${id}/update`, { status: b.dataset.status, note: "" }); flash(`Marked ${pretty(b.dataset.status)}`); renderIncidentDetail(box, id, inPanel); } catch (x) { flash(x.message, true); } }));
  $$("[data-link]", box).forEach((b) => b.addEventListener("click", async () => { const [other, rel] = b.dataset.link.split("|");
    try { await post("/api/links", { source_id: other, target_id: id, relation: rel, rationale: "confirmed by operator" }); flash("Reports linked · originals kept"); renderIncidentDetail(box, id, inPanel); } catch (x) { flash(x.message, true); } }));
  onSubmit($("#obsForm", box), async (v, sub) => {
    await post("/api/observations", { incident_id: id, category: i.category, description: v.text.trim(), lat: i.location.lat, lon: i.location.lon, accuracy_m: 50, reported_urgency: i.severity.value, stance: sub?.value || "supports" });
    flash("Observation signed and shared"); renderIncidentDetail(box, id, inPanel); });
}

/* ================================================================== INCIDENTS page */
VIEWS.incidents = async (el) => {
  const inc = await api("/api/incidents");
  el.innerHTML = head("Incidents", "Every report known to this device, with evidence and confidence. Corroborated is not proven.") + `
    <div class="split"><div class="card flush" style="overflow-x:auto"><table><thead><tr><th>Severity</th><th>Incident</th><th>Verification</th><th>Confidence</th><th>Status</th></tr></thead><tbody>
      ${inc.map((i) => `<tr class="click ${S.detail === i.id ? "sel" : ""}" data-inc="${i.id}"><td>${sev(i.severity.value)}</td><td><b>${esc(i.title)}</b><div class="small muted">${esc(pretty(i.category))} · ${age(i.created_at)} · ${who(i.created_by)}</div></td>
        <td>${label(i.assessment?.label)}<div class="small muted">${i.assessment?.independent_sources ?? 0} independent source(s)</div></td><td>${confBar(i.assessment?.confidence)}</td>
        <td>${esc(pretty(i.status.value))}<div class="small muted">${i.assignments.filter((a) => a.state === "approved").length} assigned</div></td></tr>`).join("") || '<tr><td colspan="5" class="empty">No incidents reported yet. Report one from the Map.</td></tr>'}</tbody></table></div>
      <div class="card" id="incDetail" style="position:sticky;top:80px">${S.detail ? "Loading…" : '<div class="empty">Select an incident to see its evidence and history.</div>'}</div></div>`;
  $$("[data-inc]", el).forEach((r) => r.addEventListener("click", () => { S.detail = r.dataset.inc; $$("tr.sel", el).forEach((x) => x.classList.remove("sel")); r.classList.add("sel"); renderIncidentDetail($("#incDetail"), S.detail); }));
  if (S.detail) renderIncidentDetail($("#incDetail"), S.detail);
};

/* ================================================================== COORDINATION */
VIEWS.coordination = async (el) => {
  const [rec, cmp, conf, inc] = await Promise.all([api("/api/recommendations?algorithm=" + S.algo), api("/api/allocation/compare"), api("/api/conflicts"), api("/api/incidents")]);
  const num = (v) => typeof v === "number" ? (+v.toFixed(2)).toString() : v;
  const titleOf = (id) => esc(inc.find((q) => q.id === id)?.title || "incident");
  el.innerHTML = head("Coordination", "Recommendations computed on this device. Nothing is dispatched until a coordinator approves it.",
    `<select class="inp" id="algo" style="width:auto"><option value="mincost" ${S.algo === "mincost" ? "selected" : ""}>Optimised (min-cost flow)</option><option value="greedy" ${S.algo === "greedy" ? "selected" : ""}>Greedy baseline</option></select>`) + `
    ${!isCoord() ? `<div class="note warn">Your role (${esc(pretty(role()))}) can see recommendations; a coordinator approves them.</div>` : ""}
    ${conf.length ? `<div class="card" style="margin-bottom:16px;border-color:color-mix(in srgb,var(--red) 40%,transparent)"><h3 style="color:var(--red)">Needs a decision · ${conf.length}</h3>${conf.map((c) => `<div class="item"><b>${esc(pretty(c.kind))}</b> · ${esc(c.title)} ${c.field ? `· ${esc(c.field)}` : ""} ${c.capacity != null ? `· capacity ${c.capacity}, booked ${c.approved_units}` : ""} ${c.concurrent ? '<span class="badge b-amber">made while devices were out of contact</span>' : ""}
      ${c.heads.map((h) => `<div style="display:flex;gap:8px;align-items:center;margin:8px 0;flex-wrap:wrap"><span class="small">${h.value !== undefined ? `value <b>${esc(JSON.stringify(h.value))}</b>` : ""} ${h.assignment_id ? `<b>${esc(h.resource_id || "")}</b> → ${titleOf(h.incident_id)}` : ""} <span class="muted">${h.by ? "by " + who(h.by) : ""}</span></span>
        ${isCoord() ? (h.assignment_id ? `<button class="btn sm danger" data-cancel="${esc(h.assignment_id)}">Cancel this booking</button>` : `<button class="btn sm" data-resolve="${esc(c.key)}" data-chosen="${h.event_id}">Keep this value</button>`) : ""}</div>`).join("")}</div>`).join("")}</div>` : ""}
    <div class="card"><div class="chips" style="margin-bottom:6px"><h3 style="margin:0">Recommendations</h3><span class="badge b-violet">${esc(pretty(rec.solver))}</span><span class="badge b-muted">${rec.compute_ms.toFixed(1)} ms</span></div>
      ${rec.recommendations.map((r) => `<div class="item"><div class="chips"><b>${esc(r.resource_name)}</b><span class="muted">→</span><b>${esc(r.incident_title)}</b> ${label(r.verification)} <span class="badge b-muted">ETA ~${r.eta_min} min · ${r.distance_km} km</span></div>
        <div class="small" style="margin:6px 0;color:var(--text2)">${esc(r.rationale)}</div>${r.warnings.map((w) => `<div class="small" style="color:var(--amber)">⚠ ${esc(w)}</div>`).join("")}
        <details class="small"><summary>Alternatives</summary><ul>${r.alternatives.map((a) => `<li>${esc(a.name)}: ${a.eta_min != null ? "ETA " + a.eta_min + " min · " : ""}${esc(a.why_not)}</li>`).join("") || "<li>No other compatible resource.</li>"}</ul></details>
        ${isCoord() ? `<button class="btn primary sm" style="margin-top:6px" data-approve="${r.incident_id}|${esc(r.resource_id)}|${r.units}">Approve</button>` : ""}</div>`).join("") || '<div class="empty">No open needs, or no resource can reach them. Add resources from the Map.</div>'}</div>
    <div class="grid g2" style="margin-top:16px"><div class="card"><h3>Unmet needs</h3>${rec.unmet.map((u) => `<div class="note warn"><b>${esc(u.incident_title)}</b>: ${u.units_short} × ${esc(pretty(u.resource_type))} short<div class="small muted">${u.reasons.map(esc).join("; ")}</div></div>`).join("") || '<div class="note ok">Every known need has a feasible recommendation.</div>'}</div>
      <div class="card"><h3>Optimised vs greedy, on live data</h3><table><thead><tr><th></th><th>Greedy</th><th>Optimised</th></tr></thead><tbody>${["objective", "weighted_travel_min", "unmet_units", "compute_ms"].map((k) => `<tr><td>${pretty(k)}</td><td>${esc(num(cmp.greedy[k]))}</td><td><b>${esc(num(cmp.mincost[k]))}</b></td></tr>`).join("")}</tbody></table><p class="small muted" style="margin-top:8px">Lower objective = less urgency-weighted delay and unmet need.</p></div></div>`;
  $("#algo").addEventListener("change", (e) => { S.algo = e.target.value; render(); });
  $$("[data-approve]", el).forEach((b) => b.addEventListener("click", async () => { const [i, r, u] = b.dataset.approve.split("|"); b.disabled = true;
    try { await post("/api/assignments/approve", { incident_id: i, resource_id: r, units: +u, note: "" }); flash("Assignment approved, signed and shared"); render(); } catch (x) { flash(x.message, true); b.disabled = false; } }));
  $$("[data-cancel]", el).forEach((b) => arm(b, async () => { await post(`/api/assignments/${encodeURIComponent(b.dataset.cancel)}/cancel`, { reason: "double booking resolved by coordinator" }); flash("Booking cancelled"); render(); }));
  $$("[data-resolve]", el).forEach((b) => arm(b, async () => { await post("/api/conflicts/resolve", { conflict_key: b.dataset.resolve, chosen_event_id: b.dataset.chosen, note: "resolved by coordinator" }); flash("Conflict resolved"); render(); }));
};

/* ================================================================== RESOURCES */
VIEWS.resources = async (el) => {
  const inv = await api("/api/resources"); const me = S.status.node_id;
  el.innerHTML = head("Resources", "What each team can send, as last reported by its owner. Stale or disputed entries are not recommended.",
    `<button class="btn primary" id="addRes">Add on map</button>`) + `
    <div class="card flush"><table><thead><tr><th>Resource</th><th>Type</th><th>Capacity</th><th>Availability</th><th>Updated</th><th>Owner</th><th></th></tr></thead><tbody>
    ${inv.map((r) => `<tr><td><b>${esc(r.name)}</b></td><td>${esc(pretty(r.type))}</td><td>${esc(r.capacity)}</td>
      <td>${r.conflicted ? '<span class="badge b-red">conflicting reports</span>' : r.available ? '<span class="badge b-green">available</span>' : '<span class="badge b-muted">unavailable</span>'}</td>
      <td>${r.age_min > 120 ? `<span class="badge b-amber">${r.age_min} min · stale</span>` : r.age_min < 1 ? "just now" : r.age_min + " min ago"}</td><td>${who(r.owner)}</td>
      <td>${r.owner === me || isCoord() ? `<button class="btn sm ghost" data-toggle="${esc(r.id)}" data-av="${r.available}">${r.available ? "Mark unavailable" : "Mark available"}</button>` : ""}</td></tr>`).join("") || '<tr><td colspan="7" class="empty">No resources yet. Use “Add on map” to place a boat, team or shelter.</td></tr>'}</tbody></table></div>`;
  $("#addRes").onclick = () => { S.map.tab = "resource"; go("map"); };
  $$("[data-toggle]", el).forEach((b) => b.addEventListener("click", async () => { try { await post(`/api/resources/${b.dataset.toggle}/update`, { available: b.dataset.av !== "true" }); flash("Resource updated and shared"); render(); } catch (x) { flash(x.message, true); } }));
};

/* ================================================================== DEVICES */
VIEWS.devices = async (el) => {
  const [j, p] = await Promise.all([api("/api/join"), api("/api/peers")]);
  S.names = Object.fromEntries(j.members.map((m) => [m.node_id, m.display_name]));
  const conn = new Set(p.peers.filter((x) => x.connected).map((x) => x.node_id)); const seen = Object.fromEntries(p.peers.map((x) => [x.node_id, x.last_seen]));
  const admin = j.is_admin;
  el.innerHTML = head("Devices", `Group <b>${esc(j.group.name)}</b> · ${j.members.length} member${j.members.length === 1 ? "" : "s"} · ${conn.size} connected now`) + `
    <div class="grid" style="grid-template-columns:minmax(0,1fr) minmax(0,1.4fr)">
      <div class="card">${admin ? `<h3>Add a device</h3><div style="display:flex;gap:18px;flex-wrap:wrap;align-items:flex-start"><img class="qr" src="/api/join/qr.svg?t=${Date.now()}" alt="Join QR code">
        <ol class="steps" style="flex:1;min-width:180px"><li>Phone and this laptop on the same Wi-Fi or hotspot.</li><li>Open the NEXUS app → <b>Join a group</b> → scan this code.</li><li>Check the fingerprint on the phone matches the request, then approve.</li></ol></div>
        <h3 style="margin-top:16px">Join code · for laptops: <span class="mono" style="text-transform:none">nexus up --join CODE</span></h3><div class="code">${esc(j.code)}</div>
        <div class="chips" style="margin-top:10px"><button class="btn sm" id="copy">Copy code</button><button class="btn sm ghost" id="acc">${j.accept_joins ? "Stop accepting requests" : "Accept join requests"}</button></div>`
      : `<h3>This group</h3><dl class="kv"><dt>Group</dt><dd>${esc(j.group.name)}</dd><dt>Your role</dt><dd>${esc(pretty(role()))}</dd></dl><p class="small muted" style="margin-top:10px">Only the group administrator can add or remove devices.</p>`}
        <h3 style="margin-top:20px">This device's fingerprint</h3><div class="fp">${esc(j.fingerprint)}</div></div>
      <div>${admin ? `<div class="card" style="margin-bottom:16px"><h3>Join requests · ${j.requests.length}</h3>${j.requests.map((r) => `<div class="item"><div class="chips"><b style="font-size:15px">${esc(r.display_name || "Unnamed device")}</b><span class="badge b-muted">${esc(r.platform || "?")}</span>${conn.has(r.node_id) ? '<span class="badge b-green">connected</span>' : '<span class="badge b-muted">offline</span>'}<span class="small muted">${age(r.at)}</span></div>
          <div class="small muted" style="margin:6px 0 2px">fingerprint (must match the phone)</div><div class="fp" style="font-size:14px">${esc(r.fingerprint)}</div>
          <form class="form jform" data-id="${r.node_id}" style="margin-top:10px"><div class="row2"><label>Name<input name="display_name" value="${esc(r.display_name)}" maxlength="80"></label>
            <label>Role<select name="role">${ROLES.map((x) => `<option value="${x}" ${x === r.requested_role ? "selected" : ""}>${pretty(x)}</option>`).join("")}</select></label></div>
            <div class="chips"><button class="btn primary sm">Approve</button><button type="button" class="btn sm danger" data-reject="${r.node_id}">Reject</button></div><div class="ferr"></div></form></div>`).join("") || '<div class="empty">No pending requests. Devices that scan the code appear here.</div>'}</div>` : ""}
        <div class="card flush"><h3>Members</h3><table><tbody>${j.members.map((m) => `<tr><td style="width:24px"><span class="dot ${conn.has(m.node_id) || m.node_id === S.status.node_id ? "ok" : ""}"></span></td><td><b>${esc(m.display_name)}</b>${m.node_id === S.status.node_id ? ' <span class="badge b-teal">this device</span>' : ""}<div class="small muted">${m.node_id === S.status.node_id ? "" : conn.has(m.node_id) ? "connected" : seen[m.node_id] ? "last seen " + age(seen[m.node_id]) : "not seen yet"}</div></td>
          <td>${esc(pretty(m.role))}</td><td>${m.revoked ? '<span class="badge b-red">removed</span>' : admin && m.role !== "administrator" ? `<button class="btn sm danger" data-revoke="${m.node_id}">Remove</button>` : ""}</td></tr>`).join("")}</tbody></table></div>
        <div class="card" style="margin-top:16px"><h3>Connect by address</h3><form class="chips" id="connForm"><input class="inp" name="address" placeholder="192.168.43.12:47800" required style="flex:1;width:auto"><button class="btn">Connect</button></form>
          <p class="small muted" style="margin-top:8px">Devices on the same network find each other automatically. Use this only across subnets.</p></div></div></div>`;
  $("#copy")?.addEventListener("click", async () => { try { await navigator.clipboard.writeText(j.code); flash("Join code copied"); } catch { flash("Copy failed: select the code text instead", true); } });
  $("#acc")?.addEventListener("click", async () => { await post("/api/join/accepting?accept=" + !j.accept_joins); render(); });
  $$(".jform", el).forEach((f) => onSubmit(f, async (v) => { await post(`/api/join/${f.dataset.id}/approve`, v); flash(`${v.display_name || "Device"} approved as ${pretty(v.role)}`); await refreshNames(); render(); }));
  $$("[data-reject]", el).forEach((b) => arm(b, async () => { await post(`/api/join/${b.dataset.reject}/reject`); flash("Request rejected"); render(); }));
  $$("[data-revoke]", el).forEach((b) => arm(b, async () => { await post(`/api/members/${b.dataset.revoke}/revoke`, { reason: "removed by administrator" }); flash("Device removed from the group"); render(); }, "Click again to remove"));
  onSubmit($("#connForm"), async (v) => { const r = await post("/api/peers/connect", v); flash(r.connected ? "Connected" : "Not reachable now · will keep retrying"); render(); });
};

/* ================================================================== SYNC */
VIEWS.sync = async (el) => {
  const [s, ev, del] = await Promise.all([api("/api/sync"), api("/api/events?limit=60"), api("/api/delivery")]);
  const ds = Object.values(del), cnt = (k) => ds.filter((d) => d.state === k).length;
  el.innerHTML = head("Sync", "Store-and-forward state of this device. Equal state digests on two devices mean identical data.") + `
    <div class="grid" style="grid-template-columns:repeat(auto-fit,minmax(170px,1fr))">${[["Waiting to send", cnt("local_only")], ["Acknowledged by a device", cnt("peer_acknowledged")], ["Relayed onward", cnt("relayed")], ["Events received", s.metrics.events_received || 0], ["Duplicates ignored", s.metrics.duplicates_suppressed || 0], ["Rejected", s.metrics.rejected || 0]]
      .map(([l, v]) => `<div class="card stat"><div class="v">${v}</div><div class="l">${l}</div></div>`).join("")}</div>
    <div class="grid g2" style="margin-top:16px"><div class="card"><h3>State digest</h3><div class="fp">${esc(s.digest)}</div>
      <h3 style="margin-top:18px">Per device</h3><table><thead><tr><th>Device</th><th>They lack</th><th>We lack</th><th>Last sync</th></tr></thead><tbody>${Object.entries(s.peers).map(([k, v]) => `<tr><td>${who(k)}</td><td>${v.they_lack}</td><td>${v.we_lack}</td><td>${age(v.last_sync)}</td></tr>`).join("") || '<tr><td colspan="4" class="empty">No device has synced yet.</td></tr>'}</tbody></table></div>
      <div class="card"><h3>Event log</h3><div class="feed" style="max-height:520px;overflow:auto">${ev.map((e) => `<div><span class="t">#${e.seq}</span><span style="flex:1"><b>${esc(pretty(e.type).toLowerCase())}</b> <span class="muted">by ${who(e.origin)}</span></span><span class="small muted">${e.hops ? `${e.hops} hop${e.hops > 1 ? "s" : ""}` : "created here"}</span></div>`).join("") || '<div class="empty">Empty.</div>'}</div></div></div>`;
};

/* ================================================================== SECURITY */
VIEWS.security = async (el) => {
  const s = await api("/api/security");
  el.innerHTML = head("Security", "Every event is signed by its device. Links are encrypted. Only approved devices can join.") + `
    <div class="grid g2"><div class="card"><h3>This device</h3><div class="fp">${esc(s.fingerprint)}</div><dl class="kv" style="margin-top:12px"><dt>Role</dt><dd>${esc(pretty(s.role))}</dd><dt>Group</dt><dd>${esc(s.group.name)}</dd><dt>Device id</dt><dd class="mono">${esc(s.node_id)}</dd></dl>
      <h3 style="margin-top:18px">Incoming events</h3><div class="chips"><span class="badge b-green">accepted ${s.ingest.new}</span><span class="badge b-muted">duplicate ${s.ingest.duplicate}</span><span class="badge b-amber">waiting for author ${s.ingest.pending}</span>${Object.entries(s.ingest.rejected).map(([k, v]) => `<span class="badge b-red">${esc(pretty(k))} ${v}</span>`).join("")}</div></div>
      <div class="card"><h3>Alerts</h3>${s.alerts.map((a) => `<div class="note err small"><b>${esc(pretty(a.kind))}</b> · ${esc(a.detail)} <span class="muted">${age(a.at)}</span></div>`).join("") || '<div class="note ok">No security alerts.</div>'}</div></div>
    <div class="card" style="margin-top:16px"><h3>Audit log</h3><div class="feed" style="max-height:420px;overflow:auto">${s.audit.map((a) => `<div><span class="t">${new Date(a.ts).toLocaleTimeString()}</span><span class="badge ${a.severity === "critical" ? "b-red" : a.severity === "warning" ? "b-amber" : "b-muted"}">${esc(pretty(a.kind))}</span><span class="mono muted" style="overflow:hidden;text-overflow:ellipsis;white-space:nowrap">${esc(JSON.stringify(a.detail).slice(0, 120))}</span></div>`).join("")}</div></div>`;
};

/* ================================================================== VISION */
VIEWS.vision = async (el) => {
  const v = await api("/api/vision");
  el.innerHTML = head("Edge Vision", "Person detection runs on this device. Only counts and boxes are shared, never the photo.") + `
    <div class="grid g2"><div class="card"><h3>Model</h3>${v.available ? `<div class="note ok">${esc(v.model_id)} ${esc(v.model_version)} · ${esc(v.provider)}</div>` : `<div class="note warn">No detection model loaded on this device. Start with <span class="mono">NEXUS_MODEL=/path/model.onnx</span>. Reporting works without it.</div>`}
      <dl class="kv small" style="margin-top:12px"><dt>Classes</dt><dd>${esc((v.classes || []).join(", ") || "—")}</dd><dt>Runs</dt><dd>${esc(v.inferences ?? 0)}</dd><dt>Latency</dt><dd>${esc(v.p50_ms ?? "—")} ms median</dd></dl></div>
      <div class="card"><h3>Analyse a photo</h3><form id="visForm" class="form"><input type="file" name="file" accept="image/*" required ${v.available ? "" : "disabled"}>
        <label style="flex-direction:row;align-items:center;gap:8px"><input type="checkbox" name="publish" value="true" style="width:auto;min-height:0"> Share the detection as a signed observation</label>
        <div class="ferr"></div><button class="btn primary" ${v.available ? "" : "disabled"}>Run on this device</button></form><canvas id="visCanvas" style="max-width:100%;margin-top:12px;border-radius:10px"></canvas><div id="visOut" class="small"></div></div></div>`;
  const form = $("#visForm");
  onSubmit(form, async () => { const fd = new FormData(form); const file = fd.get("file"); if (!fd.get("publish")) fd.set("publish", "false");
    const c = S.map.loc || MAPDATA?.incidents[0]?.location; if (c) { fd.set("lat", c.lat); fd.set("lon", c.lon); }
    const r = await post("/api/vision/detect", fd), res = r.result, img = new Image();
    img.onload = () => { const cv = $("#visCanvas"); cv.width = img.width; cv.height = img.height; const g = cv.getContext("2d"); g.drawImage(img, 0, 0); g.lineWidth = Math.max(2, img.width / 300); g.font = `${Math.max(12, img.width / 50)}px sans-serif`;
      res.detections.forEach((d) => { g.strokeStyle = g.fillStyle = "#2ee6c5"; g.strokeRect(d.box[0], d.box[1], d.box[2] - d.box[0], d.box[3] - d.box[1]); g.fillText(`${d.class} ${(d.confidence * 100).toFixed(0)}%`, d.box[0] + 3, d.box[1] + 16); }); };
    img.src = URL.createObjectURL(file);
    $("#visOut").textContent = `${res.detections.length} detection(s) in ${res.latency_ms} ms${r.published_event_id ? " · shared" : ""}`; });
};

/* ================================================================== SETTINGS */
VIEWS.settings = async (el) => {
  el.innerHTML = head("Settings", "Preferences for this dashboard.") + `
    <div class="grid g2"><div class="card"><h3>Appearance</h3><div class="chips"><button class="btn" data-theme="dark">Dark</button><button class="btn" data-theme="light">Light</button></div>
      <h3 style="margin-top:20px">API token</h3><p class="small muted">Only needed when this node's API is opened beyond this computer (NEXUS_API_TOKEN).</p><form class="chips" id="tokForm"><input class="inp" name="tok" type="password" value="${esc(S.token)}" style="flex:1;width:auto"><button class="btn">Save</button></form></div>
      <div class="card"><h3>Data</h3><p class="small">Download this device's event log with locations rounded to ~1 km and free text removed.</p><button class="btn" id="exp">Download redacted log</button>
      <h3 style="margin-top:20px">About</h3><p class="small" style="color:var(--text2)">NEXUS supports human-supervised coordination when networks fail. It does not replace emergency services, and routes are never guaranteed safe.</p></div></div>`;
  $$("[data-theme]", el).forEach((b) => b.addEventListener("click", () => { setTheme(b.dataset.theme); flash("Theme changed"); }));
  onSubmit($("#tokForm"), async (v) => { S.token = v.tok; localStorage.setItem("nexus.token", S.token); flash("Token saved"); refreshStatus(); });
  $("#exp").addEventListener("click", async () => { const d = await api("/api/export"); const a = document.createElement("a"); a.href = URL.createObjectURL(new Blob([JSON.stringify(d, null, 1)], { type: "application/json" })); a.download = "nexus-log-redacted.json"; a.click(); });
};
function setTheme(t) { localStorage.setItem("nexus.theme", t); document.documentElement.className = t === "light" ? "light" : ""; }

/* ================================================================== boot */
setTheme(localStorage.getItem("nexus.theme") || "dark");
(async () => {
  await refreshStatus(); await refreshNames();
  go("map"); connectWS(); setInterval(refreshStatus, 5000);
})();
