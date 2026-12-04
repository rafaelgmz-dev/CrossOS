/* CrossOS — interfaz web (JavaScript sin frameworks) */
"use strict";

const state = {
  agents: new Map(),      // id -> agente
  transfers: [],
  current: null,          // id del equipo abierto en detalle
  tab: "info",
  processes: [],
  sort: { key: "cpu_percent", asc: false },
  charts: {},
  ws: null,
};

const $ = (sel, root = document) => root.querySelector(sel);
const $$ = (sel, root = document) => [...root.querySelectorAll(sel)];
const esc = (s) => String(s ?? "").replace(/[&<>"']/g, (c) => ({ "&": "&amp;", "<": "&lt;", ">": "&gt;", '"': "&quot;", "'": "&#39;" }[c]));

// ---------------------------------------------------------------- formatos
function fmtBytes(n) {
  if (n == null) return "—";
  const u = ["B", "KB", "MB", "GB", "TB"];
  let i = 0;
  while (n >= 1024 && i < u.length - 1) { n /= 1024; i++; }
  return `${n.toFixed(n < 10 && i > 0 ? 1 : 0)} ${u[i]}`;
}
const fmtRate = (bps) => (bps == null ? "—" : `${fmtBytes(bps)}/s`);
const fmtPct = (p) => (p == null ? "—" : `${Number(p).toFixed(0)} %`);
const fmtDate = (ts) => (ts ? new Date(ts * 1000).toLocaleString("es-MX") : "—");
function fmtAgo(ts) {
  if (!ts) return "nunca";
  const s = Math.max(0, Date.now() / 1000 - ts);
  if (s < 60) return "hace segundos";
  if (s < 3600) return `hace ${Math.floor(s / 60)} min`;
  if (s < 86400) return `hace ${Math.floor(s / 3600)} h`;
  return `hace ${Math.floor(s / 86400)} d`;
}
function fmtUptime(sec) {
  if (sec == null) return "—";
  const d = Math.floor(sec / 86400), h = Math.floor((sec % 86400) / 3600), m = Math.floor((sec % 3600) / 60);
  return d ? `${d} d ${h} h` : h ? `${h} h ${m} min` : `${m} min`;
}
const meterClass = (p) => (p >= 90 ? "crit" : p >= 70 ? "hi" : "");
const meter = (label, pct, text) => `
  <div class="meter-row"><span class="muted">${label}</span>
    <div class="meter"><span class="${meterClass(pct ?? 0)}" style="width:${Math.min(pct ?? 0, 100)}%"></span></div>
    <span class="val">${text ?? fmtPct(pct)}</span></div>`;
const osBadge = (fam) => `<span class="os-badge os-${esc(fam || "x")}">${esc(fam || "?")}</span>`;
const shortId = (id) => (id || "").slice(0, 6);

function toast(msg, isError = false) {
  const t = $("#toast");
  t.textContent = msg;
  t.className = "toast" + (isError ? " err" : "");
  clearTimeout(toast.timer);
  toast.timer = setTimeout(() => t.classList.add("hidden"), 4000);
}

// ---------------------------------------------------------------- API
async function api(path, opts = {}) {
  const res = await fetch(path, { credentials: "same-origin", ...opts,
    headers: opts.body && !(opts.body instanceof FormData) ? { "Content-Type": "application/json", ...opts.headers } : opts.headers });
  if (res.status === 401 && path !== "/api/login") { showLogin(); throw new Error("Sesión expirada"); }
  const data = res.headers.get("content-type")?.includes("json") ? await res.json() : await res.text();
  if (!res.ok) throw new Error(data?.detail || `Error ${res.status}`);
  return data;
}

// ---------------------------------------------------------------- sesión
function showLogin() {
  $("#app").classList.add("hidden");
  $("#login-view").classList.remove("hidden");
  state.ws?.close();
}

async function startApp(username) {
  $("#login-view").classList.add("hidden");
  $("#app").classList.remove("hidden");
  $("#whoami").textContent = username;
  $("#server-url").textContent = location.origin;
  const agents = await api("/api/agents");
  state.agents = new Map(agents.map((a) => [a.id, a]));
  connectLive();
  route();
}

$("#login-form").addEventListener("submit", async (e) => {
  e.preventDefault();
  const f = new FormData(e.target);
  $("#login-error").textContent = "";
  try {
    const r = await api("/api/login", { method: "POST", body: JSON.stringify(Object.fromEntries(f)) });
    startApp(r.username);
  } catch (err) { $("#login-error").textContent = err.message; }
});

$("#logout").addEventListener("click", async () => {
  await api("/api/logout", { method: "POST" }).catch(() => {});
  showLogin();
});

// ---------------------------------------------------------------- tiempo real
function connectLive() {
  const ws = new WebSocket(`${location.protocol === "https:" ? "wss" : "ws"}://${location.host}/ws/ui`);
  state.ws = ws;
  ws.onopen = () => $("#live-dot").classList.add("on");
  ws.onclose = () => {
    $("#live-dot").classList.remove("on");
    if (!$("#app").classList.contains("hidden")) setTimeout(connectLive, 3000);
  };
  ws.onmessage = (ev) => {
    const { event, data } = JSON.parse(ev.data);
    if (event === "metrics") onMetrics(data.agent_id, data.data);
    else if (event === "agent_online") { state.agents.set(data.id, data); refreshAgentViews(data.id); }
    else if (event === "agent_offline") {
      const a = state.agents.get(data.id);
      if (a) { a.online = false; a.last_seen = Date.now() / 1000; refreshAgentViews(data.id); }
    } else if (event === "agent_removed") {
      state.agents.delete(data.id);
      if (state.current === data.id) location.hash = "#/";
      refreshAgentViews();
    } else if (event === "transfer") onTransfer(data);
  };
}

function onMetrics(id, m) {
  const a = state.agents.get(id);
  if (!a) return;
  a.metrics = m; a.online = true; a.last_seen = m.received_at;
  if (currentView() === "agents") renderCard(a);
  if (state.current === id) { renderHeader(a); if (state.tab === "resources") renderResources(a, m, true); }
}

function refreshAgentViews(id) {
  if (currentView() === "agents") renderAgents();
  if (currentView() === "transfers") fillAgentSelects();
  if (state.current && (!id || id === state.current) && state.agents.get(state.current)) {
    renderHeader(state.agents.get(state.current));
  }
}

// ---------------------------------------------------------------- rutas
const currentView = () => (location.hash.startsWith("#/agent/") ? "agent" : (location.hash.slice(2) || "agents"));
window.addEventListener("hashchange", route);

function route() {
  const view = currentView();
  $$(".view").forEach((v) => v.classList.add("hidden"));
  $$("[data-nav]").forEach((a) => a.classList.toggle("active", a.dataset.nav === view || (view === "agent" && a.dataset.nav === "agents")));
  state.current = null;
  if (view === "agent") {
    $("#view-agent").classList.remove("hidden");
    openAgent(location.hash.split("/")[2]);
  } else if (view === "transfers") {
    $("#view-transfers").classList.remove("hidden");
    loadTransfers();
  } else if (view === "events") {
    $("#view-events").classList.remove("hidden");
    loadEvents();
  } else {
    $("#view-agents").classList.remove("hidden");
    renderAgents();
  }
}

// ---------------------------------------------------------------- lista de equipos
function renderAgents() {
  const list = [...state.agents.values()].sort((a, b) => (b.online - a.online) || a.hostname.localeCompare(b.hostname));
  const grid = $("#agent-grid");
  grid.innerHTML = "";
  list.forEach((a) => grid.appendChild(cardEl(a)));
  $("#agents-empty").classList.toggle("hidden", list.length > 0);
  const on = list.filter((a) => a.online).length;
  const byOs = {};
  list.forEach((a) => (byOs[a.os_family || "?"] = (byOs[a.os_family || "?"] || 0) + 1));
  $("#summary").innerHTML = `<span class="chip"><b>${on}</b> de ${list.length} conectados</span>` +
    Object.entries(byOs).map(([os, n]) => `<span class="chip">${esc(os)}: ${n}</span>`).join("");
}

function cardEl(a) {
  const el = document.createElement("div");
  el.id = `card-${a.id}`;
  el.addEventListener("click", () => (location.hash = `#/agent/${a.id}`));
  fillCard(el, a);
  return el;
}

function renderCard(a) {
  const el = $(`#card-${a.id}`);
  el ? fillCard(el, a) : renderAgents();
}

function fillCard(el, a) {
  const m = a.online ? a.metrics : null;
  el.className = `card os-${a.os_family || "x"}${a.online ? "" : " offline"}`;
  const ip = a.info?.network?.flatMap((n) => n.ipv4.map((x) => x.address)).find((x) => !x.startsWith("127.")) || a.last_ip;
  el.innerHTML = `
    <div class="card-head">
      <div><div class="card-host">${esc(a.hostname)} <span class="muted mono">#${shortId(a.id)}</span></div>
        <div class="card-os">${osBadge(a.os_family)} ${esc(a.os_name || "")}</div></div>
      <span class="status ${a.online ? "on" : "off"}">${a.online ? "Conectado" : "Desconectado"}</span>
    </div>
    <div class="meters">
      ${meter("CPU", m?.cpu_percent)}
      ${meter("RAM", m?.ram?.percent, m ? `${fmtPct(m.ram.percent)}` : "—")}
      ${meter("Disco", m?.disk_main_percent)}
    </div>
    <div class="card-foot"><span class="mono">${esc(ip || "")}</span>
      <span>${a.online ? `${m?.process_count ?? "—"} procesos · ↑${fmtRate(m?.net?.up_bps)} ↓${fmtRate(m?.net?.down_bps)}` : `Visto ${fmtAgo(a.last_seen)}`}</span></div>`;
}

// ---------------------------------------------------------------- detalle
function openAgent(id) {
  const a = state.agents.get(id);
  if (!a) { location.hash = "#/"; return; }
  state.current = id;
  state.processes = [];
  $("#p-table tbody").innerHTML = "";
  $("#p-filter").value = "";
  renderHeader(a);
  setTab("info");
}

function renderHeader(a) {
  $("#d-host").innerHTML = `${esc(a.hostname)} <span class="status ${a.online ? "on" : "off"}">${a.online ? "Conectado" : "Desconectado"}</span>`;
  $("#d-sub").innerHTML = `${osBadge(a.os_family)} ${esc(a.os_name || "")} · id <span class="mono">${esc(a.id)}</span>` +
    (a.online ? "" : ` · visto ${fmtAgo(a.last_seen)}`);
  $("#d-refresh").disabled = !a.online;
}

$("#d-tabs").addEventListener("click", (e) => { if (e.target.dataset.tab) setTab(e.target.dataset.tab); });

function setTab(tab) {
  state.tab = tab;
  $$("#d-tabs button").forEach((b) => b.classList.toggle("active", b.dataset.tab === tab));
  $$("#view-agent .tab").forEach((t) => t.classList.toggle("hidden", t.dataset.tab !== tab));
  const a = state.agents.get(state.current);
  if (tab === "info") renderInfo(a);
  if (tab === "resources") loadResources(a);
  if (tab === "processes" && !state.processes.length) loadProcesses();
  if (tab === "files") loadFiles();
}

function kv(rows) {
  return `<dl class="kv">${rows.filter(([, v]) => v != null && v !== "").map(([k, v]) => `<dt>${k}</dt><dd>${v}</dd>`).join("")}</dl>`;
}

function renderInfo(a) {
  const i = a.info || {}, os = i.os || {}, cpu = i.cpu || {};
  const nets = (i.network || []).filter((n) => n.ipv4.length || n.ipv6.length).map((n) => `
    <div class="iface"><b>${esc(n.name)}</b> <span class="pill ${n.is_up ? "completada" : ""}">${n.is_up ? "activa" : "inactiva"}</span>
      ${n.speed_mbps ? `<span class="muted"> · ${n.speed_mbps} Mbps</span>` : ""}<br>
      <span class="mono">${n.ipv4.map((x) => `${esc(x.address)}/${esc(x.netmask)}`).join(", ")}</span>
      ${n.mac ? `<br><span class="muted">MAC</span> <span class="mono">${esc(n.mac)}</span>` : ""}</div>`).join("");
  $("#d-info").innerHTML = `
    <div class="panel"><h3>Sistema operativo</h3>${kv([
      ["Nombre", esc(os.pretty_name)], ["Familia", osBadge(os.family)], ["Kernel", esc(os.kernel)],
      ["Versión", esc(os.version)], ["Edición", esc(os.edition)], ["Distribución", esc(os.distro_id && `${os.distro_id} ${os.distro_version || ""}`)],
      ["Arquitectura", esc(`${os.arch || ""} (${os.bits || ""})`)], ["Separador de rutas", `<code>${esc(os.path_separator)}</code>`],
      ["Fin de línea", esc(os.line_ending)], ["Detectado con", `<span class="muted">${esc(os.source)}</span>`]])}</div>
    <div class="panel"><h3>Hardware</h3>${kv([
      ["Procesador", esc(cpu.model)], ["Núcleos", `${cpu.physical_cores ?? "?"} físicos · ${cpu.logical_cores ?? "?"} lógicos`],
      ["Frecuencia máx.", cpu.max_mhz ? `${cpu.max_mhz} MHz` : null], ["Memoria RAM", fmtBytes(i.ram?.total)],
      ["Swap / paginación", fmtBytes(i.swap?.total)], ["Discos", (i.disks || []).map((d) => `${esc(d.mountpoint)} (${esc(d.fstype)}, ${fmtBytes(d.total)})`).join("<br>")]])}</div>
    <div class="panel"><h3>Agente</h3>${kv([
      ["Hostname", esc(i.hostname)], ["Usuario", esc(i.user)], ["Versión del agente", esc(i.agent_version)],
      ["Python", esc(os.python)], ["Encendido desde", fmtDate(i.boot_time)], ["Registrado", fmtDate(a.enrolled_at)],
      ["IP de conexión", `<span class="mono">${esc(a.last_ip)}</span>`],
      ["Carpeta compartida", `<code>${esc(i.folders?.shared)}</code>`], ["Carpeta recibidos", `<code>${esc(i.folders?.received)}</code>`]])}</div>
    <div class="panel"><h3>Red</h3>${nets || '<span class="muted">Sin datos</span>'}</div>`;
}

$("#d-refresh").addEventListener("click", async () => {
  try {
    const a = await api(`/api/agents/${state.current}/refresh`, { method: "POST" });
    state.agents.set(a.id, a); renderHeader(a); if (state.tab === "info") renderInfo(a);
    toast("Información actualizada");
  } catch (err) { toast(err.message, true); }
});

$("#d-delete").addEventListener("click", async () => {
  const a = state.agents.get(state.current);
  if (!confirm(`¿Revocar "${a.hostname}"? Su token dejará de funcionar y tendrá que registrarse de nuevo con la clave.`)) return;
  try { await api(`/api/agents/${a.id}`, { method: "DELETE" }); toast("Equipo revocado"); location.hash = "#/"; }
  catch (err) { toast(err.message, true); }
});

// ---------------------------------------------------------------- recursos
function makeChart(canvas, datasets, maxY) {
  return new Chart(canvas, {
    type: "line",
    data: { labels: [], datasets: datasets.map(([label, color]) => ({ label, data: [], borderColor: color,
      backgroundColor: color + "22", fill: true, tension: 0.3, pointRadius: 0, borderWidth: 2 })) },
    options: { animation: false, responsive: true, maintainAspectRatio: false, interaction: { mode: "index", intersect: false },
      scales: { y: { beginAtZero: true, max: maxY, ticks: { maxTicksLimit: 5 } }, x: { ticks: { maxTicksLimit: 6, maxRotation: 0 } } },
      plugins: { legend: { position: "bottom", labels: { boxWidth: 12 } } } },
  });
}

async function loadResources(a) {
  if (!state.charts.usage) {
    state.charts.usage = makeChart($("#chart-usage"), [["CPU", "#0f766e"], ["RAM", "#2563eb"], ["Disco", "#d97706"]], 100);
    state.charts.net = makeChart($("#chart-net"), [["Subida", "#7c3aed"], ["Bajada", "#0891b2"]]);
  }
  Object.values(state.charts).forEach((c) => { c.data.labels = []; c.data.datasets.forEach((d) => (d.data = [])); });
  const rows = await api(`/api/agents/${a.id}/metrics?minutes=15`).catch(() => []);
  rows.forEach((r) => pushPoint(r.ts, r.cpu, r.ram_pct, r.disk_pct, r.net_up, r.net_down));
  Object.values(state.charts).forEach((c) => c.update());
  renderResources(a, a.online ? a.metrics : null, false);
}

function pushPoint(ts, cpu, ram, disk, up, down) {
  const label = new Date(ts * 1000).toLocaleTimeString("es-MX", { hour: "2-digit", minute: "2-digit", second: "2-digit" });
  const { usage, net } = state.charts;
  for (const [chart, values] of [[usage, [cpu, ram, disk]], [net, [(up ?? 0) / 1024, (down ?? 0) / 1024]]]) {
    chart.data.labels.push(label);
    values.forEach((v, i) => chart.data.datasets[i].data.push(v));
    if (chart.data.labels.length > 300) { chart.data.labels.shift(); chart.data.datasets.forEach((d) => d.data.shift()); }
  }
}

function renderResources(a, m, live) {
  if (live && m && state.charts.usage) {
    pushPoint(m.received_at, m.cpu_percent, m.ram?.percent, m.disk_main_percent, m.net?.up_bps, m.net?.down_bps);
    Object.values(state.charts).forEach((c) => c.update());
  }
  if (!m) {
    $("#d-stats").innerHTML = `<div class="stat"><div class="label">Estado</div><div class="value">Sin conexión</div>
      <div class="sub">Se muestran los últimos datos guardados</div></div>`;
    $("#d-cores").innerHTML = ""; $("#d-disks").innerHTML = "";
    return;
  }
  const stat = (label, value, sub) => `<div class="stat"><div class="label">${label}</div><div class="value">${value}</div><div class="sub">${sub || ""}</div></div>`;
  $("#d-stats").innerHTML =
    stat("CPU", fmtPct(m.cpu_percent), m.load_avg ? `carga ${m.load_avg.join(" / ")}` : `${m.cpu_per_core?.length} núcleos lógicos`) +
    stat("Memoria RAM", fmtPct(m.ram?.percent), `${fmtBytes(m.ram?.used)} de ${fmtBytes(m.ram?.total)}`) +
    stat("Swap", fmtPct(m.swap?.percent), `${fmtBytes(m.swap?.used)} de ${fmtBytes(m.swap?.total)}`) +
    stat(`Disco ${esc(m.disk_main)}`, fmtPct(m.disk_main_percent), "unidad del sistema") +
    stat("Red", `↑ ${fmtRate(m.net?.up_bps)}`, `↓ ${fmtRate(m.net?.down_bps)}`) +
    stat("Procesos", m.process_count ?? "—", `encendido ${fmtUptime(m.uptime_seconds)}`);
  $("#d-cores").innerHTML = (m.cpu_per_core || []).map((p, i) => meter(`#${i}`, p)).join("");
  $("#d-disks").innerHTML = (m.disks || []).map((d) => `
    <div class="disk"><div><b class="mono">${esc(d.mountpoint)}</b> <span class="muted">${esc(d.fstype)}</span></div>
      <div class="meter"><span class="${meterClass(d.percent)}" style="width:${d.percent}%"></span></div>
      <div class="num muted">${fmtBytes(d.used)} / ${fmtBytes(d.total)} · ${fmtPct(d.percent)}</div></div>`).join("");
}

// ---------------------------------------------------------------- procesos
async function loadProcesses() {
  const id = state.current;
  $("#p-meta").textContent = "Consultando al equipo…";
  $("#p-refresh").disabled = true;
  try {
    const d = await api(`/api/agents/${id}/processes`);
    if (state.current !== id) return;
    state.processes = d.processes;
    $("#p-meta").textContent = `${d.count} procesos · ${new Date().toLocaleTimeString("es-MX")}` +
      (d.access_denied ? ` · ${d.access_denied} sin permiso para leer usuario` : "");
    renderProcesses();
  } catch (err) {
    $("#p-meta").textContent = err.message;
  } finally { $("#p-refresh").disabled = false; }
}

function renderProcesses() {
  const q = $("#p-filter").value.trim().toLowerCase();
  const { key, asc } = state.sort;
  const rows = state.processes
    .filter((p) => !q || `${p.pid} ${p.name} ${p.username}`.toLowerCase().includes(q))
    .sort((a, b) => {
      const x = a[key] ?? "", y = b[key] ?? "";
      const r = typeof x === "number" && typeof y === "number" ? x - y : String(x).localeCompare(String(y));
      return asc ? r : -r;
    });
  $$("#p-table th").forEach((th) => { th.classList.toggle("sorted", th.dataset.sort === key); th.classList.toggle("asc", asc); });
  $("#p-table tbody").innerHTML = rows.length ? rows.slice(0, 500).map((p) => `<tr>
      <td class="num mono">${p.pid}</td><td>${esc(p.name)}</td>
      <td>${p.username ? esc(p.username) : '<span class="muted">sin permiso</span>'}</td>
      <td class="muted">${esc(p.status)}</td><td class="num">${p.num_threads ?? "—"}</td>
      <td class="num">${fmtBytes(p.memory_rss)}</td><td class="num">${p.cpu_percent?.toFixed(1) ?? "—"}</td></tr>`).join("")
    : `<tr class="empty-row"><td colspan="7">Sin resultados</td></tr>`;
}

$("#p-refresh").addEventListener("click", loadProcesses);
$("#p-filter").addEventListener("input", renderProcesses);
$("#p-table thead").addEventListener("click", (e) => {
  const key = e.target.dataset.sort;
  if (!key) return;
  state.sort = { key, asc: state.sort.key === key ? !state.sort.asc : ["name", "username", "status"].includes(key) };
  renderProcesses();
});

// ---------------------------------------------------------------- archivos de un equipo
function agentOptions(excludeId) {
  return [...state.agents.values()].filter((a) => a.online && a.id !== excludeId)
    .map((a) => `<option value="${a.id}">${esc(a.hostname)} #${shortId(a.id)} (${esc(a.os_family)})</option>`).join("");
}

async function loadFiles() {
  const id = state.current;
  const tbody = $("#f-table tbody");
  tbody.innerHTML = `<tr class="empty-row"><td colspan="4">Consultando…</td></tr>`;
  try {
    const d = await api(`/api/agents/${id}/shared`);
    $("#f-folder").textContent = d.folder;
    const opts = agentOptions(id);
    tbody.innerHTML = d.files.length ? d.files.map((f) => `<tr>
        <td>${esc(f.name)}</td><td class="num">${fmtBytes(f.size)}</td><td class="muted">${fmtDate(f.modified)}</td>
        <td>${opts ? `<div class="send-cell"><select>${opts}</select>
          <button class="btn small" data-send="${esc(f.name)}">Enviar</button></div>` : '<span class="muted">No hay otros equipos conectados</span>'}</td></tr>`).join("")
      : `<tr class="empty-row"><td colspan="4">La carpeta está vacía. Copia archivos en ella para poder enviarlos.</td></tr>`;
  } catch (err) {
    tbody.innerHTML = `<tr class="empty-row"><td colspan="4">${esc(err.message)}</td></tr>`;
  }
}

$("#f-refresh").addEventListener("click", loadFiles);
$("#f-table").addEventListener("click", async (e) => {
  const name = e.target.dataset.send;
  if (name == null) return;
  const dst = e.target.previousElementSibling.value;
  try {
    await api("/api/transfers", { method: "POST", body: JSON.stringify({ src_agent_id: state.current, filename: name, dst_agent_id: dst }) });
    toast(`Enviando "${name}"… revisa el avance en Transferencias`);
  } catch (err) { toast(err.message, true); }
});

// ---------------------------------------------------------------- transferencias
const STATUS_TEXT = { pendiente: "Pendiente", subiendo: "Subiendo al servidor", en_servidor: "En el servidor",
  entregando: "Entregando", completada: "Completada", fallida: "Fallida" };

function fillAgentSelects() {
  const src = $("#t-src"), dst = $("#t-dst");
  const prevSrc = src.value, prevDst = dst.value;
  src.innerHTML = `<option value="__browser">Esta computadora (subir desde el navegador)</option>` + agentOptions();
  if ([...src.options].some((o) => o.value === prevSrc)) src.value = prevSrc;
  dst.innerHTML = agentOptions(src.value === "__browser" ? null : src.value) || `<option value="">No hay equipos conectados</option>`;
  if ([...dst.options].some((o) => o.value === prevDst)) dst.value = prevDst;
}

async function onSourceChange() {
  const v = $("#t-src").value, isBrowser = v === "__browser";
  $("#t-file-browser").classList.toggle("hidden", !isBrowser);
  $("#t-file-agent").classList.toggle("hidden", isBrowser);
  fillAgentSelects();
  if (isBrowser) return;
  const sel = $("#t-file");
  sel.innerHTML = `<option>Cargando…</option>`;
  try {
    const d = await api(`/api/agents/${v}/shared`);
    sel.innerHTML = d.files.length ? d.files.map((f) => `<option value="${esc(f.name)}">${esc(f.name)} (${fmtBytes(f.size)})</option>`).join("")
      : `<option value="">(carpeta "compartido" vacía)</option>`;
  } catch (err) { sel.innerHTML = `<option value="">${esc(err.message)}</option>`; }
}
$("#t-src").addEventListener("change", onSourceChange);

$("#t-form").addEventListener("submit", async (e) => {
  e.preventDefault();
  const msg = $("#t-msg"), src = $("#t-src").value, dst = $("#t-dst").value;
  msg.textContent = ""; msg.className = "t-msg";
  if (!dst) { msg.textContent = "Elige un equipo de destino."; msg.classList.add("error"); return; }
  try {
    if (src === "__browser") {
      const file = $("#t-upload").files[0];
      if (!file) throw new Error("Elige un archivo.");
      const fd = new FormData(); fd.append("dst_agent_id", dst); fd.append("file", file);
      msg.textContent = `Subiendo ${file.name}…`;
      await api("/api/transfers/upload", { method: "POST", body: fd });
      $("#t-upload").value = "";
    } else {
      const filename = $("#t-file").value;
      if (!filename) throw new Error("Elige un archivo de la carpeta compartida.");
      await api("/api/transfers", { method: "POST", body: JSON.stringify({ src_agent_id: src, filename, dst_agent_id: dst }) });
    }
    msg.textContent = "Transferencia iniciada.";
  } catch (err) { msg.textContent = err.message; msg.classList.add("error"); }
});

async function loadTransfers() {
  fillAgentSelects();
  onSourceChange();
  state.transfers = await api("/api/transfers").catch(() => []);
  renderTransfers();
}

function onTransfer(t) {
  const i = state.transfers.findIndex((x) => x.id === t.id);
  i >= 0 ? (state.transfers[i] = t) : state.transfers.unshift(t);
  if (currentView() === "transfers") renderTransfers();
  if (t.status === "completada") toast(`"${t.filename}" llegó a ${t.dst_hostname} · SHA-256 verificado`);
  if (t.status === "fallida") toast(`Falló "${t.filename}": ${t.error}`, true);
}

function renderTransfers() {
  $("#t-table tbody").innerHTML = state.transfers.length ? state.transfers.map((t) => `<tr>
      <td class="muted">${fmtDate(t.created_at)}</td>
      <td>${esc(t.filename)}${t.saved_as ? `<br><span class="muted mono" title="Ruta final">${esc(t.saved_as)}</span>` : ""}</td>
      <td>${esc(t.src_hostname)} → ${esc(t.dst_hostname)}</td>
      <td class="num">${fmtBytes(t.size)}</td>
      <td><span class="pill ${t.status}">${STATUS_TEXT[t.status] || esc(t.status)}</span>
        ${t.error ? `<br><span class="error small-text">${esc(t.error)}</span>` : ""}</td>
      <td class="mono" title="${esc(t.sha256 || "")}">${t.sha256 ? esc(t.sha256.slice(0, 16)) + "…" : "—"}</td></tr>`).join("")
    : `<tr class="empty-row"><td colspan="6">Todavía no hay transferencias</td></tr>`;
}

// ---------------------------------------------------------------- eventos
async function loadEvents() {
  const rows = await api("/api/events?limit=200").catch(() => []);
  $("#e-table tbody").innerHTML = rows.map((e) => `<tr>
      <td class="muted">${fmtDate(e.ts)}</td><td><span class="pill ${e.level}">${esc(e.level)}</span></td>
      <td>${esc(e.hostname || (e.agent_id ? "#" + shortId(e.agent_id) : "—"))}</td><td>${esc(e.message)}</td></tr>`).join("");
}
$("#e-refresh").addEventListener("click", loadEvents);

// Refresca los "hace X min" de las tarjetas
setInterval(() => { if (currentView() === "agents") renderAgents(); }, 30000);

// ---------------------------------------------------------------- inicio
api("/api/me").then((r) => startApp(r.username)).catch(() => showLogin());
