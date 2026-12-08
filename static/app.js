/* keep in sync with style.css vars / selectors */
const $ = (id) => document.getElementById(id);

let currentTheme = localStorage.getItem("bind9-theme") || "dark";
function applyTheme() {
  document.documentElement.setAttribute("data-theme", currentTheme);
  const btn = $("theme-btn");
  if (btn) btn.textContent = currentTheme === "dark" ? "\u263E" : "\u263C";
}
function toggleTheme() {
  currentTheme = currentTheme === "dark" ? "light" : "dark";
  localStorage.setItem("bind9-theme", currentTheme);
  applyTheme();
}

function toast(msg, ok = true) {
  // Toasts are one line; multi-line details (named-checkzone output etc.)
  // belong in a persistent output box next to the action.
  const text = String(msg == null ? "" : msg);
  const first = text.split("\n")[0];
  const t = $("toast");
  t.textContent = first + (first !== text.trim() ? " (details below)" : "");
  t.classList.toggle("status-error", !ok);
  t.classList.remove("hidden");
  clearTimeout(t._timer);
  t._timer = setTimeout(() => t.classList.add("hidden"), ok ? 3200 : 6000);
}

// Show a (possibly multi-line) result in an output element; "" clears it.
function showOutput(id, msg, ok = false) {
  const el = $(id);
  if (!el) return;
  el.textContent = msg || "";
  el.classList.toggle("status-error", !!msg && !ok);
  el.classList.toggle("hidden", !msg);
}

// ── modal dialog ▸──────────────────────────────────────────────────────────
function openModal(title, html) {
  $("modal-title").textContent = title;
  $("modal-body").innerHTML = html;
  $("modal-mask").classList.add("open");
  const auto = $("modal-body").querySelector("[autofocus]");
  if (auto) auto.focus();
}
function closeModal() {
  $("modal-mask").classList.remove("open");
  $("modal-body").innerHTML = "";
}
function maskClick(e) {
  if (e.target === $("modal-mask")) closeModal();
}
document.addEventListener("keydown", (e) => { if (e.key === "Escape") closeModal(); });

// Sent on every request; the server rejects state-changing requests without
// it (a cross-site page can't add custom headers, so this blocks CSRF).
const CSRF_HEADERS = { "X-Webui-Request": "1" };

async function api(path, opts = {}) {
  const headers = {
    ...CSRF_HEADERS,
    ...(opts.body ? { "Content-Type": "application/json" } : {}),
    ...(opts.headers || {}),
  };
  const r = await fetch(path, { credentials: "same-origin", ...opts, headers });
  if (r.status === 401) { showLogin(); throw new Error("Unauthorized"); }
  if (r.status === 429) { const d = await r.json().catch(() => ({})); throw new Error(d.error || "Locked"); }
  if (opts.raw) return r;
  const data = await r.json().catch(() => ({}));
  if (!r.ok) throw new Error(data.error || ("HTTP " + r.status));
  return data;
}

// ── session handling ──────────────────────────────────────────────────────
let AUTHD = null;

// The logged-in user ({username, role}); the server enforces roles, the UI
// only hides what a role can't use.
let ME = null;
const ROLE_RANK = { viewer: 0, operator: 1, admin: 2 };
function can(role) { return !!ME && ROLE_RANK[ME.role] >= ROLE_RANK[role]; }

function showLogin() {
  ME = null;
  $("view-login").classList.remove("hidden");
  $("app-main").classList.add("hidden");
  $("logout-btn").classList.add("hidden");
  $("user-chip").classList.add("hidden");
}
function showApp(user) {
  ME = user || ME;
  document.body.dataset.role = ME ? ME.role : "";
  $("view-login").classList.add("hidden");
  $("app-main").classList.remove("hidden");
  $("logout-btn").classList.toggle("hidden", !AUTHD || AUTHD.auth_required === false);
  const chip = $("user-chip");
  chip.textContent = ME ? `${ME.username} · ${ME.role}` : "";
  chip.classList.toggle("hidden", !ME || (AUTHD && AUTHD.auth_required === false));
}

async function init() {
  applyTheme();
  try {
    const r = await api("/api/session");
    AUTHD = r.data;
    if (AUTHD.configured === false) {
      showLogin();
      $("login-error").textContent = "The portal has no password configured. Set WEBUI_PASSWORD and restart it.";
      $("login-error").classList.remove("hidden");
      return;
    }
    if (!AUTHD.auth) { showLogin(); return; }
    showApp(AUTHD.user);
    const saved = restoreView();
    const views = ["dashboard", "services", "nginx", "bind"].concat(can("admin") ? ["users", "audit"] : []);
    const v = saved && views.includes(saved.v) ? saved.v : "dashboard";
    if (v === "bind" && saved.sub) BZ.sub = saved.sub;
    switchView(v);
  } catch (e) { showLogin(); }
}
async function login() {
  try {
    const r = await api("/api/login", {
      method: "POST",
      body: JSON.stringify({
        username: $("login-username").value.trim() || "admin",
        password: $("login-password").value,
        remember: $("login-remember").checked,
      }),
    });
    $("login-error").classList.add("hidden");
    $("login-password").value = "";
    AUTHD = r.data;
    showApp(r.data.user);
    switchView("dashboard");
  } catch (e) {
    $("login-error").textContent = e.message;
    $("login-error").classList.remove("hidden");
  }
}
async function logout() {
  try { await api("/api/logout", { method: "POST", body: "{}" }); } catch (e) {}
  showLogin();
}

// ── service registry state ─────────────────────────────────────────────────
let SERVICES = [];
let SVC = { nginx: "", bind: "" };
let EDIT = { kind: "file", name: "" };   // config editor target
let EDIT_CAN_FORM = false;               // current site editable as a form
let EDIT_SITE_VIEW = "config";           // current view inside edit modal
let NCONF_UNLOCKED = new Set();          // config files explicitly unlocked for editing
let SSL_CERTS = [];                      // saved nginx cert/key pairs

function servicesOf(type) {
  return SERVICES.filter((s) => s.type === type && s.enabled);
}
function currentModule(type) {
  return SVC[type] || (servicesOf(type)[0] && servicesOf(type)[0].name) || "";
}
// Backend API calls, through the portal proxy. Paths are relative to the
// backend's versioned API: NX("sites") -> <nginx backend>/api/v1/sites.
function NX(sub) { return "/api/module/" + currentModule("nginx") + "/proxy/api/v1/" + sub; }
function BD(sub) { return "/api/module/" + currentModule("bind") + "/proxy/api/v1/" + sub; }

function esc(s) {
  return String(s == null ? "" : s).replace(/[&<>"']/g, (c) => (
    { "&": "&amp;", "<": "&lt;", ">": "&gt;", '"': "&quot;", "'": "&#39;" }[c]));
}

// A value as a JavaScript string literal for an inline onclick="fn(...)".
// esc() alone is NOT enough there: the browser decodes &#39; back to ' before
// running the handler, so a name containing a quote could inject script.
// JSON.stringify makes a safe JS literal; esc() then makes it attribute-safe.
function jsArg(v) {
  return esc(JSON.stringify(String(v == null ? "" : v)));
}

// ── views ─────────────────────────────────────────────────────────────────
let CURRENT_VIEW = "dashboard";
const VIEW_KEY = "portal-view";
function saveView() {
  try { localStorage.setItem(VIEW_KEY, JSON.stringify({ v: CURRENT_VIEW, sub: BZ.sub || null })); } catch (e) {}
}
function restoreView() {
  try { return JSON.parse(localStorage.getItem(VIEW_KEY) || "null"); } catch (e) { return null; }
}
function switchView(view) {
  CURRENT_VIEW = view;
  document.querySelectorAll(".view").forEach((v) => v.classList.remove("active"));
  $("view-" + view).classList.add("active");
  document.querySelectorAll(".nav-btn").forEach((b) => b.classList.toggle("active", b.dataset.view === view));
  if (view === "dashboard") loadDashboard();
  if (view === "services") { loadServices(); }
  if (view === "nginx") enterNginx();
  if (view === "bind") enterBind();
  if (view === "users") loadUsers();
  if (view === "audit") loadAudit();
  saveView();
}

function populateInstances() {
  const fill = (sel, type) => {
    const names = servicesOf(type).map((s) => s.name);
    if (!names.includes(SVC[type]) && names.length) SVC[type] = names[0];
    $(sel).innerHTML = names.length
      ? names.map((n) => `<option value="${esc(n)}" ${n === SVC[type] ? "selected" : ""}>${esc(n)}</option>`).join("")
      : `<option value="">none</option>`;
  };
  fill("nginx-instance", "nginx");
  fill("bind-instance", "bind");
}

function switchNginxInstance() { SVC.nginx = $("nginx-instance").value; loadNginx(); }
function switchBindInstance() {
  SVC.bind = $("bind-instance").value;
  BZ.configFile = null;
  bindConfigFiles = [];
  bindSection(BZ.sub || "overview");
}

async function enterNginx() {
  await loadServicesSilently();
  populateInstances();
  await loadNginxFiles();
  await loadSslCerts();
  loadNginx();
}
async function enterBind() {
  await loadServicesSilently();
  populateInstances();
  bindSection(BZ.sub || "overview");
}

function openModule(name, type) {
  if (type === "nginx") { SVC.nginx = name; populateInstances(); switchView("nginx"); }
  else if (type === "bind") { SVC.bind = name; populateInstances(); switchView("bind"); }
  else viewModule(name);
}

// ── formatting ─────────────────────────────────────────────────────────────
function fmtBytes(n) {
  if (n == null || isNaN(n)) return "--";
  const u = ["B", "KB", "MB", "GB", "TB"];
  let i = 0;
  while (n >= 1024 && i < u.length - 1) { n /= 1024; i++; }
  return n.toFixed(i > 1 ? 1 : 0) + " " + u[i];
}
function fmtDur(sec) {
  if (sec == null || isNaN(sec)) return "--";
  if (sec < 60) return sec.toFixed(0) + "s";
  if (sec < 3600) return Math.floor(sec / 60) + "m " + Math.floor(sec % 60) + "s";
  if (sec < 86400) return Math.floor(sec / 3600) + "h " + Math.floor((sec % 3600) / 60) + "m";
  return Math.floor(sec / 86400) + "d " + Math.floor((sec % 86400) / 3600) + "h";
}
function statBox(label, value, cls) {
  return `<div class="stat-box"><div class="label">${label}</div><div class="value ${cls || ""}">${value}</div></div>`;
}

// ── Dashboard ─────────────────────────────────────────────────────────────
async function loadDashboard() {
  try {
    const [modules, sys, portal] = await Promise.all([
      api("/api/modules"),
      api("/api/system"),
      api("/api/metrics/portal"),
    ]);
    SERVICES = modules.data || [];
    renderModules(SERVICES);
    renderSystem(sys.data);
    renderPortal(portal.data);
  } catch (e) {
    $("modules-error").textContent = "Dashboard load failed: " + e.message;
    $("modules-error").classList.remove("hidden");
  }
}

function renderModules(mods) {
  const grid = $("modules-grid");
  grid.innerHTML = "";
  if (!mods.length) {
    grid.innerHTML = `<p class="small-text">No services registered. Add one on the <a href="#" onclick="switchView('services')">Services</a> page.</p>`;
    return;
  }
  for (const m of mods) {
    const online = m.online;
    const cls = online ? "green" : "red";
    const ready = m.ready ? "ready" : "not-ready";
    const typeBadge = m.type && m.type !== "other"
      ? `<span class="badge type-badge">${esc(m.type)}</span>` : "";
    grid.insertAdjacentHTML("beforeend", `
      <div class="module-tile card">
        <div class="module-head">
          <div>
            <h4>${esc(m.name)} ${typeBadge}${m.enabled ? "" : `<span class="badge">disabled</span>`}</h4>
            <span class="small-text">${esc(m.url)}</span>
          </div>
          <span class="badge ${cls}" title="${online ? "online" : (m.error || "offline")}">
            ${online ? "online" : "offline"}
          </span>
        </div>
        <div class="module-meta small-text">
          <span>ready: <b class="${ready === "ready" ? "green" : "red"}">${ready}</b></span>
        </div>
        <div class="module-actions btn-row">
          ${(m.type === "nginx" || m.type === "bind") && m.enabled
            ? `<button class="secondary" onclick="openModule(${jsArg(m.name)}, ${jsArg(m.type)})">Manage</button>` : ""}
          <button class="secondary" onclick="viewModule(${jsArg(m.name)})">Metrics</button>
        </div>
      </div>`);
  }
}

async function viewModule(name) {
  try {
    const r = await api("/api/module/" + name + "/metrics/parsed");
    const g = r.data || {};
    const rows = [
      ["Memory (RSS)", fmtBytes(g.process_resident_memory_bytes)],
      ["Virtual memory", fmtBytes(g.process_virtual_memory_bytes)],
      ["CPU time", g.process_cpu_seconds_total != null ? (+g.process_cpu_seconds_total).toFixed(1) + "s" : "--"],
      ["Uptime", fmtDur(g.process_uptime_seconds)],
      ["I/O read", fmtBytes(g.process_io_read_bytes)],
      ["I/O write", fmtBytes(g.process_io_write_bytes)],
      ["Open fds", g.process_open_fds],
      ["Threads", g.process_threads],
      ["Requests", g.http_requests_total],
    ];
    $("modules-error").classList.add("hidden");
    toast(rows.map(([k, v]) => `${k}: ${v}`).join(" · "));
  } catch (e) {
    toast(e.message, false);
  }
}

function renderSystem(s) {
  const grid = $("sys-grid");
  const memPct = s.memory_total ? Math.round((s.memory_used / s.memory_total) * 100) : 0;
  const swapPct = s.swap_total ? Math.round((s.swap_used / s.swap_total) * 100) : 0;
  const diskPct = s.disk && s.disk.total ? Math.round((s.disk.used / s.disk.total) * 100) : 0;
  grid.innerHTML = [
    statBox("Host", s.host),
    statBox("Platform", s.platform || "--"),
    statBox("Uptime", fmtDur(s.uptime_seconds)),
    statBox("CPU cores", s.cpu_cores),
    statBox("Load (1m)", s.load_1m != null ? s.load_1m.toFixed(2) : "--"),
    statBox("Memory", fmtBytes(s.memory_used) + ` / ${fmtBytes(s.memory_total)} <small>${memPct}%</small>`),
    statBox("Swap", fmtBytes(s.swap_used) + ` / ${fmtBytes(s.swap_total)} <small>${swapPct}%</small>`),
    statBox("Disk /", fmtBytes(s.disk ? s.disk.used : 0) + ` / ${fmtBytes(s.disk ? s.disk.total : 0)} <small>${diskPct}%</small>`),
    statBox("Python", s.python),
  ].join("");
}

function renderPortal(p) {
  const rows = [
    ["Memory (RSS)", fmtBytes(p.process_resident_memory_bytes)],
    ["CPU time", p.process_cpu_seconds_total != null ? (+p.process_cpu_seconds_total).toFixed(1) + "s" : "--"],
    ["Uptime", fmtDur(p.process_uptime_seconds)],
    ["I/O read", fmtBytes(p.process_io_read_bytes)],
    ["I/O write", fmtBytes(p.process_io_write_bytes)],
    ["Requests", p.http_requests_total],
    ["Open fds", p.process_open_fds],
  ];
  $("portal-metrics").innerHTML = rows.map(([k, v]) =>
    `<div class="portal-row"><span>${k}</span><b>${v}</b></div>`).join("");
}

// ── Services registry ──────────────────────────────────────────────────────
async function loadServicesSilently() {
  try { SERVICES = (await api("/api/services")).data || []; } catch (e) {}
}

// Token state from /api/services ("auth" is only set for online services).
const AUTH_LABELS = {
  invalid: ["token rejected", "The backend refused the saved token. Paste its API_TOKEN under Edit."],
  unconfigured: ["backend has no token", "The backend has no API_TOKEN set, so it refuses every request."],
  error: ["token check failed", "Could not check the token (backend error)."],
};

// Compatibility from the backend's /api/v1/info ("compat" is set when the token works).
const COMPAT_LABELS = {
  type_mismatch: ["wrong type", "The backend reports a different type than this service is registered as. Fix the Type under Edit."],
  unsupported_api: ["incompatible version", "This portal does not support the backend's API version. Update the portal or the backend."],
  unknown: ["unknown backend", "The backend did not describe itself (/api/v1/info). It may be too old for this portal."],
};

function authBadge(s) {
  const label = AUTH_LABELS[s.auth] || COMPAT_LABELS[s.compat];
  return label ? ` <span class="badge red" title="${esc(label[1])}">${esc(label[0])}</span>` : "";
}

function backendVersion(s) {
  return s.backend && s.backend.version ? ` <span class="small-text">v${esc(s.backend.version)}</span>` : "";
}

async function loadServices() {
  try {
    SERVICES = (await api("/api/services")).data || [];
    const body = $("services-body");
    body.innerHTML = SERVICES.map((s) => {
      const cls = s.enabled ? (s.online ? "green" : "red") : "";
      const status = s.enabled ? (s.online ? "online" : "offline") : "disabled";
      const manage = (s.type === "nginx" || s.type === "bind") && s.enabled;
      return `
      <tr>
        <td><b>${esc(s.name)}</b></td>
        <td><span class="badge type-badge">${esc(s.type)}</span>${backendVersion(s)}</td>
        <td class="small-text">${esc(s.url)}</td>
        <td><span class="badge ${cls}" title="${esc(s.error || "")}">${status}</span>${authBadge(s)}</td>
        <td class="btn-row" style="margin:0">
          ${manage ? `<button class="secondary" onclick="openModule(${jsArg(s.name)},${jsArg(s.type)})">Manage</button>` : ""}
          <button class="secondary admin-only" onclick="openEditService(${jsArg(s.name)})">Edit</button>
          <button class="secondary" onclick="viewModule(${jsArg(s.name)})">Metrics</button>
          <button class="secondary" onclick="testService(${jsArg(s.name)})">Test</button>
          <button class="secondary admin-only" onclick="toggleService(${jsArg(s.name)})">${s.enabled ? "Disable" : "Enable"}</button>
          <button class="danger admin-only" onclick="deleteService(${jsArg(s.name)})">Delete</button>
        </td>
      </tr>`;
    }).join("") || `<tr><td colspan="5" class="small-text">No services registered.</td></tr>`;
    $("services-note").textContent = SERVICES.filter((s) => s.enabled).length + " enabled · " +
      SERVICES.filter((s) => s.enabled && s.online).length + " online";
  } catch (e) {
    $("services-note").textContent = "Failed to load services: " + e.message;
  }
}

function pickScheme(btn, val) {
  const seg = $("svc-scheme");
  seg.dataset.val = val;
  seg.querySelectorAll(".seg-btn").forEach((b) => b.classList.toggle("active", b === btn));
  svcPreview();
}

function svcPreview() {
  const el = $("svc-preview");
  if (!el) return "";
  const host = $("svc-host").value.trim();
  const port = $("svc-port").value.trim();
  const scheme = ($("svc-scheme").dataset.val || "http");
  let url = host ? scheme + "://" + host : "";
  if (host && port) url += ":" + port;
  el.textContent = url || "enter a host";
  el.classList.toggle("dim", !host);
  return url;
}

function splitUrl(url) {
  const m = /^([a-z]+):\/\/([^:/]+)(?::(\d+))?/i.exec(url || "");
  return m ? { scheme: m[1].toLowerCase(), host: m[2], port: m[3] || "" }
           : { scheme: "http", host: (url || "").split("/")[0] || "", port: "" };
}

function svcForm(svc) {
  const edit = !!svc;
  const hp = splitUrl(edit ? svc.url : "");
  return `
    <div class="modal-form">
      <div class="form-row">
        <div class="field">
          <label>Name</label>
          <input id="svc-name" value="${edit ? esc(svc.name) : ""}" ${edit ? "" : "placeholder=\"e.g. nginx-us-e\" autofocus"}>
          <span class="svc-hint">${edit ? "Renames the service." : "Unique handle shown across the portal."}</span>
        </div>
        <div class="field">
          <label>Type</label>
          <select id="svc-type">
            <option value="nginx" ${edit && svc.type === "nginx" ? "selected" : ""}>nginx</option>
            <option value="bind" ${edit && svc.type === "bind" ? "selected" : ""}>BIND</option>
            <option value="other" ${!edit || svc.type === "other" ? "selected" : ""}>other</option>
          </select>
          <span class="svc-hint">Decides which panel manages it.</span>
        </div>
      </div>
      <div class="field">
        <label>Scheme</label>
        <div class="seg" id="svc-scheme" data-val="${hp.scheme}">
          <button type="button" class="seg-btn ${hp.scheme === "http" ? "active" : ""}" onclick="pickScheme(this,'http')">http</button>
          <button type="button" class="seg-btn ${hp.scheme === "https" ? "active" : ""}" onclick="pickScheme(this,'https')">https</button>
        </div>
      </div>
      <div class="form-row">
        <div class="field">
          <label>Host</label>
          <input id="svc-host" value="${edit ? esc(hp.host) : ""}" placeholder="e.g. 192.168.1.10" oninput="svcPreview()">
          <span class="svc-hint">IP or DNS name of the backend.</span>
        </div>
        <div class="field">
          <label>Port</label>
          <input id="svc-port" type="number" value="${edit ? esc(hp.port) : ""}" placeholder="e.g. 8400" oninput="svcPreview()">
          <span class="svc-hint">Backend port, e.g. 8400.</span>
        </div>
      </div>
      ${edit ? `<label class="svc-check"><input type="checkbox" id="svc-enabled" ${svc.enabled ? "checked" : ""}> Enabled</label>` : ""}
      <div class="field">
        <label>API token</label>
        <input id="svc-token" type="password" autocomplete="off" spellcheck="false"
          placeholder="${edit && svc.has_token ? "saved; leave empty to keep it" : "the backend's API_TOKEN"}">
        <span class="svc-hint">Printed by the backend's installer (API_TOKEN in its .env). Stored here, never shown again.</span>
      </div>
      ${edit && svc.has_token ? `<label class="svc-check"><input type="checkbox" id="svc-token-clear"> Remove the saved token</label>` : ""}
      <div class="url-preview">It will connect to <code id="svc-preview"></code></div>
      <div id="svc-form-error" class="status-error hidden"></div>
      <div class="modal-actions">
        <button class="primary" onclick="${edit ? "updateService(" + jsArg(svc.name) + ")" : "addService()"}">${edit ? "Save changes" : "Register service"}</button>
        <button class="secondary" onclick="closeModal()">Cancel</button>
      </div>
    </div>`;
}

function openAddService() {
  openModal("Register a service", svcForm(null));
  svcPreview();
}

async function openEditService(name) {
  const svc = SERVICES.find((s) => s.name === name);
  if (!svc) { toast("Unknown service", false); return; }
  openModal("Edit service · " + name, svcForm(svc));
  svcPreview();
}

async function addService() {
  const name = $("svc-name").value.trim();
  const type = $("svc-type").value;
  const host = $("svc-host").value.trim();
  const port = $("svc-port").value.trim();
  const errEl = $("svc-form-error");
  const fail = (msg) => { errEl.textContent = msg; errEl.classList.remove("hidden"); };
  errEl.classList.add("hidden");
  if (!name || !host) { fail("Name and Host are required."); return; }
  if (!/^[\w-]+$/.test(name)) { fail("Name may only contain letters, digits, '-' or '_'."); return; }
  if (port && !/^\d{1,5}$/.test(port)) { fail("Port must be a number (1-65535)."); return; }
  const scheme = $("svc-scheme").dataset.val || "http";
  let url = scheme + "://" + host;
  if (port) url += ":" + port;
  try {
    const token = $("svc-token").value.trim();
    await api("/api/services", { method: "POST", body: JSON.stringify({ name, type, url, token }) });
    toast("Service registered");
    closeModal();
    loadServices();
  } catch (e) { fail(e.message); }
}

async function updateService(name) {
  const newName = $("svc-name").value.trim();
  const type = $("svc-type").value;
  const host = $("svc-host").value.trim();
  const port = $("svc-port").value.trim();
  const errEl = $("svc-form-error");
  const fail = (msg) => { errEl.textContent = msg; errEl.classList.remove("hidden"); };
  errEl.classList.add("hidden");
  if (!newName || !host) { fail("Name and Host are required."); return; }
  if (!/^[\w-]+$/.test(newName)) { fail("Name may only contain letters, digits, '-' or '_'."); return; }
  if (port && !/^\d{1,5}$/.test(port)) { fail("Port must be a number (1-65535)."); return; }
  const scheme = $("svc-scheme").dataset.val || "http";
  let url = scheme + "://" + host;
  if (port) url += ":" + port;
  const body = { name: newName, type, url, enabled: $("svc-enabled").checked };
  // Omitting token keeps the saved one; "" removes it.
  const token = $("svc-token").value.trim();
  const clear = $("svc-token-clear");
  if (token) body.token = token;
  else if (clear && clear.checked) body.token = "";
  try {
    const res = await api("/api/services/" + encodeURIComponent(name), {
      method: "PUT",
      body: JSON.stringify(body),
    });
    const actual = (res.data && res.data.name) || name;
    toast(actual !== name ? "Renamed to " + actual : "Service updated");
    closeModal();
    loadServices();
  } catch (e) { fail(e.message); }
}

async function toggleService(name) {
  const s = SERVICES.find((x) => x.name === name);
  if (!s) return;
  try {
    await api("/api/services/" + encodeURIComponent(name), {
      method: "PUT",
      body: JSON.stringify({ enabled: !s.enabled }),
    });
    toast((s.enabled ? "Disabled" : "Enabled") + " " + name);
    loadServices();
  } catch (e) { toast(e.message, false); }
}

async function deleteService(name) {
  if (!confirm(`Remove service '${name}'?`)) return;
  try {
    await api("/api/services/" + encodeURIComponent(name), { method: "DELETE", body: "{}" });
    if (SVC.nginx === name) SVC.nginx = "";
    if (SVC.bind === name) SVC.bind = "";
    toast("Service removed");
    loadServices();
  } catch (e) { toast(e.message, false); }
}

async function testService(name) {
  try {
    const d = (await api("/api/services/" + encodeURIComponent(name) + "/test", { method: "POST", body: "{}" })).data;
    const label = AUTH_LABELS[d.auth] || COMPAT_LABELS[d.compat];
    toast(name + " : " + (d.online ? "online" : "offline") + (d.error ? " — " + d.error : "") +
          (label ? " — " + label[0] : ""), d.online && !label);
    loadServices();
  } catch (e) { toast(e.message, false); }
}

// ── Nginx module ───────────────────────────────────────────────────────────
async function loadNginx() {
  try {
    await Promise.all([ngxStatus(), ngxSites(), loadNginxLogs()]);
  } catch (e) { toast("Nginx module: " + e.message, false); }
}

async function ngxStatus() {
  const r = await api(NX("status"));
  const s = r.data || {};
  const src = s.status_source === "agent" ? "host agent" : s.status_source === "http" ? "http probe" : "local /proc";
  $("nstat-grid").innerHTML = [
    statBox("Version", s.version || "--"),
    statBox("Running", s.running ? "running" : "stopped", s.running ? "green" : "red"),
    statBox("Workers", s.workers),
    statBox("Master pid", s.master_pid),
    statBox("Config", s.config_file || "--"),
    statBox("Status via", src),
  ].join("");
}

async function loadNginxFiles() {
  try {
    const r = await api(NX("config/files"));
    const files = r.data || [];
    const sel = $("nconf-files");
    sel.innerHTML = files.map((f) => `<option value="${esc(f)}">${esc(f)}</option>`).join("");
    if (!files.length) {
      sel.innerHTML = `<option value="">no files</option>`;
      $("nconf-content").value = "";
      return;
    }
    loadNginxFile(true);
  } catch (e) {
    $("nconf-action-output").textContent = e.message;
    $("nconf-content").value = "";
  }
}

function isNginxConf(name) { return name === "nginx.conf"; }

async function loadNginxFile(readOnly) {
  const name = $("nconf-files").value;
  if (!name) return;
  try {
    const r = await api(NX("config/file/" + encodeURIComponent(name)));
    EDIT = { kind: "file", name };
    const ro = (readOnly === true) || (isNginxConf(name) && !NCONF_UNLOCKED.has(name));
    const envHint = name === ".env"
      ? "nginx-webui settings (NGINX_STATUS_URL / NGINX_CTL_URL …) — restart the service to apply. "
      : "";
    $("nconf-content").value = r.data.content || "";
    $("nconf-meta").textContent = (isNginxConf(name) ? "⚠ nginx.conf — change with care. " : "")
      + envHint
      + (r.data.path || name)
      + (ro ? " · read-only (click Edit to unlock)" : " · editable");
    $("nconf-content").readOnly = ro;
    $("nconf-action-output").textContent = "";
  } catch (e) {
    $("nconf-action-output").textContent = e.message;
  }
}

// re-edit a file explicitly (unlocks nginx.conf)
async function editNginxFile() {
  const name = $("nconf-files").value;
  if (isNginxConf(name)) NCONF_UNLOCKED.add(name);
  $("nconf-content").readOnly = false;
  await loadNginxFile(false);
  toast("Editing " + name);
}

async function saveNginxFile() {
  const content = $("nconf-content").value;
  if (EDIT.kind === "file" && isNginxConf(EDIT.name) && !NCONF_UNLOCKED.has(EDIT.name)) {
    $("nconf-action-output").textContent = "nginx.conf is read-only — click Edit to unlock it.";
    toast("nginx.conf is read-only — click Edit to unlock", false);
    return;
  }
  try {
    if (EDIT.kind === "site") {
      await api(NX("site/" + encodeURIComponent(EDIT.name)), {
        method: "PUT", body: JSON.stringify({ content }),
      });
    } else {
      await api(NX("config/file/" + encodeURIComponent(EDIT.name)), {
        method: "PUT", body: JSON.stringify({ content }),
      });
    }
    $("nconf-action-output").textContent = "Saved " + EDIT.name;
    toast("Saved " + EDIT.name);
    if (EDIT.kind === "site") ngxSites();
  } catch (e) {
    $("nconf-action-output").textContent = e.message;
    toast(e.message, false);
  }
}

async function saveAndCheck() {
  await saveNginxFile();
  const out = $("nginx-action-output");
  out.textContent = "...";
  try {
    const r = await api(NX("check"), { method: "POST", body: "{}" });
    const d = r.data || {};
    out.textContent = d.output || d.error || "OK";
    toast(d.valid ? "Config OK" : "Config invalid", d.valid !== false);
  } catch (e) { out.textContent = e.message; toast(e.message, false); }
  $("nginx-action-output").scrollIntoView({ block: "nearest" });
}

async function ngxSites() {
  const r = await api(NX("sites"));
  const sites = r.data || [];
  $("sites-body").innerHTML = sites.length
    ? sites.map((s) => `
      <tr>
        <td>${esc(s.name)}</td>
        <td class="small-text">${esc(s.path || "—")}</td>
        <td><span class="badge ${s.enabled ? "green" : ""}">${s.enabled ? "enabled" : "disabled"}</span></td>
        <td class="btn-row" style="margin:0">
          <button class="secondary" onclick="ngxToggleSite(${jsArg(s.name)})">${s.enabled ? "Disable" : "Enable"}</button>
          <button class="primary" onclick="openEditSite(${jsArg(s.name)})">Edit</button>
          <button class="danger" onclick="deleteNginxSite(${jsArg(s.name)})">Delete</button>
        </td>
      </tr>`).join("")
    : `<tr><td colspan="4" class="small-text">No sites found. Use “New reverse-proxy site” to add one.</td></tr>`;
}

async function ngxToggleSite(name) {
  try {
    await api(NX("site/" + encodeURIComponent(name) + "/toggle"), { method: "POST", body: "{}" });
    toast("Site toggled");
    ngxSites();
  } catch (e) { toast(e.message, false); }
}

// ── reverse-proxy create ─────────────────────────────────────────────────────
function proxyTlsToggle(p) {
  const on = $(p + "-tls").checked;
  $(p + "-tls-sec").classList.toggle("hidden", !on);
  if (on) {
    const sslEl = $(p + "-ssl");
    const fields = $(p + "-ssl-fields");
    if (sslEl && sslEl.value === "none") sslEl.value = "manual";
    if (fields) fields.classList.toggle("hidden", !(sslEl && sslEl.value === "manual"));
    const httpsEl = $(p + "-https-port");
    if (httpsEl) {
      const cur = httpsEl.value.trim();
      const n = parseInt(cur, 10);
      if (!cur || isNaN(n) || n <= 0) httpsEl.value = 443;
    }
  }
}

function sslDefault(v, tlsOn) {
  v = v || {};
  const matched = SSL_CERTS.find((c) => c.cert === v.cert && c.key === v.key);
  if (matched) return matched.name;
  if (v.cert || v.key) return "manual";
  return tlsOn ? "manual" : "none";
}

function sslOptions(v, tlsOn) {
  const cur = sslDefault(v, tlsOn);
  const sel = (val) => val === cur ? " selected" : "";
  const list = SSL_CERTS.map((c) =>
    `<option value="${esc(c.name)}"${sel(c.name)}>${esc(c.name)}</option>`).join("");
  return `<option value="none"${sel("none")}>None</option>` +
         `<option value="manual"${sel("manual")}>Manual</option>` + list;
}

function applySslChoice(p) {
  const sel = $(p + "-ssl").value;
  const fields = $(p + "-ssl-fields");
  const info = $(p + "-ssl-info");
  const setInfo = (show, text) => {
    if (!info) return;
    if (show && text) { info.innerHTML = text; info.classList.remove("hidden"); }
    else info.classList.add("hidden");
  };
  if (sel === "none") {
    $(p + "-tls").checked = false;
    $(p + "-cert").value = "";
    $(p + "-key").value = "";
    proxyTlsToggle(p);
    return;
  }
  $(p + "-tls").checked = true;
  proxyTlsToggle(p);
  if (sel === "manual") {
    $(p + "-cert").value = "";
    $(p + "-key").value = "";
    if (fields) fields.classList.remove("hidden");
    setInfo(false);
    $(p + "-cert").focus();
    return;
  }
  const c = SSL_CERTS.find((x) => x.name === sel);
  if (fields) fields.classList.add("hidden");
  if (c) {
    $(p + "-cert").value = c.cert;
    $(p + "-key").value = c.key;
    setInfo(true, esc(c.cert) + "<br>" + esc(c.key));
  }
}

function proxyTlsFields(p, v) {
  v = v || {};
  const on = !!(v.tls || v.cert || v.key || v.redirect);
  const sval = sslDefault(v, on);
  const saved = SSL_CERTS.find((c) => c.name === sval);
  const infoHtml = saved ? esc(saved.cert) + "<br>" + esc(saved.key) : "";
  return `
    <label class="svc-check"><input type="checkbox" id="${p}-tls" ${on ? "checked" : ""} onchange="proxyTlsToggle('${p}')"> Enable TLS (https)</label>
    <div class="form-row ${on ? "" : "hidden"}" id="${p}-tls-sec">
      <div class="form-row" style="grid-column:1/-1;grid-template-columns:1fr 140px">
        <div class="field">
          <label>Certificate</label>
          <select id="${p}-ssl" onchange="applySslChoice('${p}')">
            ${sslOptions(v, on)}
          </select>
        </div>
        <div class="field">
          <label>HTTPS port</label>
          <input id="${p}-https-port" type="number" value="${esc(v.https_port || "443")}">
        </div>
      </div>
      <div class="form-row ${sval === "manual" ? "" : "hidden"}" id="${p}-ssl-fields" style="grid-column:1/-1">
        <div class="field">
          <label>Certificate path</label>
          <input id="${p}-cert" placeholder="/etc/letsencrypt/live/…/fullchain.pem" value="${esc(v.cert || "")}">
        </div>
        <div class="field">
          <label>Key path</label>
          <input id="${p}-key" placeholder="/etc/letsencrypt/live/…/privkey.pem" value="${esc(v.key || "")}">
        </div>
      </div>
      <div class="small-text ${saved ? "" : "hidden"}" id="${p}-ssl-info" style="grid-column:1/-1">${infoHtml}</div>
      <label class="svc-check" style="grid-column:1/-1">
        <input type="checkbox" id="${p}-redirect" ${v.redirect ? "checked" : ""}> Redirect HTTP → HTTPS
      </label>
    </div>
    <div class="form-row">
      <div class="field">
        <label>Max upload size</label>
        <input id="${p}-body" placeholder="10m" value="${esc(v.body || "")}">
      </div>
      <div class="field">
        <label>Upstream timeout</label>
        <input id="${p}-timeout" placeholder="60s" value="${esc(v.timeout || "")}">
      </div>
    </div>`;
}

async function loadSslCerts() {
  try {
    const r = await api(NX("ssl"));
    SSL_CERTS = r.data || [];
  } catch (e) { SSL_CERTS = []; }
  renderSslCerts();
}

function renderSslCerts() {
  const body = $("ssl-body");
  if (!body) return;
  body.innerHTML = SSL_CERTS.length
    ? SSL_CERTS.map((c) => `
      <tr>
        <td>${esc(c.name)} ${c.mode === "content" ? `<span class="badge" title="PEM content saved to ${esc(c.cert)}">PEM</span>` : ""}</td>
        <td class="small-text">${esc(c.cert)}</td>
        <td class="small-text">${esc(c.key)}</td>
        <td class="btn-row" style="margin:0">
          <button class="primary" onclick="openEditSsl(${jsArg(c.name)})">Edit</button>
          <button class="danger" onclick="deleteSslCert(${jsArg(c.name)})">Delete</button>
        </td>
      </tr>`).join("")
    : `<tr><td colspan="4" class="small-text">No saved certificates. Add one to reuse it in the site forms.</td></tr>`;
}

function sslModal(title, v) {
  v = v || {};
  const mode = v.mode === "content" ? "content" : "path";
  openModal(title, `
    <div class="modal-form">
      <div class="field">
        <label>Name</label>
        <input id="ssl-name" value="${esc(v.name || "")}" ${v.name ? "disabled" : ""} placeholder="e.g. letsencrypt-main" autofocus>
        <span class="svc-hint">Shown in the site form dropdown.</span>
      </div>
      <div>
        <div class="seg">
          <button type="button" class="seg-btn ${mode === "path" ? "active" : ""}" id="ssl-mode-path" onclick="sslMode('path')">File paths</button>
          <button type="button" class="seg-btn ${mode === "content" ? "active" : ""}" id="ssl-mode-content" onclick="sslMode('content')">Paste PEM</button>
        </div>
      </div>
      <div id="ssl-panel-path" class="modal-form ${mode === "path" ? "" : "hidden"}">
        <div class="field">
          <label>Certificate path</label>
          <input id="ssl-cert" value="${esc(v.cert || "")}" placeholder="/etc/letsencrypt/live/…/fullchain.pem">
        </div>
        <div class="field">
          <label>Key path</label>
          <input id="ssl-key" value="${esc(v.key || "")}" placeholder="/etc/letsencrypt/live/…/privkey.pem">
        </div>
      </div>
      <div id="ssl-panel-content" class="modal-form ${mode === "content" ? "" : "hidden"}">
        <div class="field">
          <label>Certificate content (PEM)</label>
          <textarea id="ssl-cert-content" class="pem-textarea" rows="6" spellcheck="false" placeholder="-----BEGIN CERTIFICATE-----…">${esc(v.cert_content || "")}</textarea>
        </div>
        <div class="field">
          <label>Key content (PEM)</label>
          <textarea id="ssl-key-content" class="pem-textarea" rows="6" spellcheck="false" placeholder="${v.mode === "content" ? "Leave empty to keep the current private key" : "-----BEGIN PRIVATE KEY-----…"}"></textarea>
          <span class="svc-hint">The private key is never sent back to the browser.${v.mode === "content" ? " Paste a new one only to replace it." : ""}</span>
        </div>
        <p class="svc-hint">Saved to ${esc("ssl/<name>/")} under the nginx config dir so both nginx and this manager can read them.</p>
      </div>
      <div id="ssl-form-error" class="status-error hidden"></div>
      <div class="modal-actions">
        <button class="primary" onclick="saveSsl(${v.name ? `${jsArg(v.name)}` : "null"})">${v.name ? "Save changes" : "Add certificate"}</button>
        <button class="secondary" onclick="closeModal()">Cancel</button>
      </div>
    </div>`);
}

function sslMode(v) {
  $("ssl-panel-path").classList.toggle("hidden", v !== "path");
  $("ssl-panel-content").classList.toggle("hidden", v !== "content");
  $("ssl-mode-path").classList.toggle("active", v === "path");
  $("ssl-mode-content").classList.toggle("active", v === "content");
}

function openAddSsl() { sslModal("Add SSL certificate", {}); }

function openEditSsl(name) {
  const c = SSL_CERTS.find((x) => x.name === name);
  if (c) sslModal("Edit SSL certificate", c);
}

async function saveSsl(editName) {
  const errEl = $("ssl-form-error");
  const fail = (m) => { errEl.textContent = m; errEl.classList.remove("hidden"); };
  errEl.classList.add("hidden");
  const name = $("ssl-name").value.trim();
  if (!name) { fail("Name is required."); return; }
  const contentMode = !$("ssl-panel-content").classList.contains("hidden");
  const body = { name };
  if (contentMode) {
    body.cert_content = $("ssl-cert-content").value;
    body.key_content = $("ssl-key-content").value;
    // Editing a pasted certificate may leave the key empty: the backend keeps the stored key.
    const existing = editName && (SSL_CERTS.find((c) => c.name === editName) || {}).mode === "content";
    if (!body.cert_content.trim()) { fail("Paste the certificate content."); return; }
    if (!body.key_content.trim() && !existing) { fail("Paste the private key content."); return; }
  } else {
    body.cert = $("ssl-cert").value.trim();
    body.key = $("ssl-key").value.trim();
    if (!body.cert || !body.key) { fail("Certificate and key paths are required."); return; }
  }
  try {
    if (editName) {
      await api(NX("ssl/" + encodeURIComponent(editName)), { method: "PUT", body: JSON.stringify(body) });
      toast("Certificate updated");
    } else {
      await api(NX("ssl"), { method: "POST", body: JSON.stringify(body) });
      toast("Certificate added");
    }
    closeModal();
    await loadSslCerts();
  } catch (e) { fail(e.message); }
}

async function deleteSslCert(name) {
  if (!confirm(`Delete saved certificate '${name}'?`)) return;
  try {
    await api(NX("ssl/" + encodeURIComponent(name)), { method: "DELETE", body: "{}" });
    toast("Certificate deleted");
    await loadSslCerts();
  } catch (e) { toast(e.message, false); }
}

function openNewSite() {
  openModal("New reverse-proxy site", `
    <div class="modal-form">
      <div class="form-row">
        <div class="field">
          <label>Application name</label>
          <input id="nsite-name" placeholder="optional — defaults from domain" autofocus>
        </div>
        <div class="field">
          <label>HTTP port</label>
          <input id="nsite-http-port" type="number" value="80">
        </div>
      </div>
      <div class="form-row">
        <div class="field">
          <label>Domain (server_name)</label>
          <input id="nsite-domain" placeholder="app.example.com">
        </div>
        <div class="field">
          <label>Upstream (proxy_pass)</label>
          <input id="nsite-upstream" placeholder="http://127.0.0.1:3000">
        </div>
      </div>
      <label class="svc-check"><input type="checkbox" id="nsite-ws"> Enable websocket upgrade</label>
      ${proxyTlsFields("nsite")}
      <div id="nsite-form-error" class="status-error hidden"></div>
      <div class="modal-actions">
        <button class="primary" onclick="nginxCreateSite()">Create site</button>
        <button class="secondary" onclick="closeModal()">Cancel</button>
      </div>
    </div>`);
}

async function openEditSite(name) {
  try {
    const r = await api(NX("site/" + encodeURIComponent(name)));
    const d = r.data || {};
    const f = d.fields || {};
    const canForm = !!(f.server_name && f.proxy_pass);
    EDIT = { kind: "site", name };
    EDIT_CAN_FORM = canForm;
    EDIT_SITE_VIEW = canForm ? "form" : "config";
    openModal("Edit site · " + name, `
      <div id="edit-form-sec" class="modal-form ${canForm ? "" : "hidden"}">
        ${canForm ? `
        <div class="form-row">
          <div class="field">
            <label>Application name</label>
            <input id="esite-name" value="${esc(name)}" autofocus>
          </div>
          <div class="field">
            <label>HTTP port</label>
            <input id="esite-http-port" type="number" value="${f.http_listen == null ? (f.listen == null ? 80 : f.listen) : f.http_listen}">
          </div>
        </div>
        <div class="form-row">
          <div class="field">
            <label>Domain (server_name)</label>
            <input id="esite-domain" value="${esc(f.server_name)}">
          </div>
          <div class="field">
            <label>Upstream (proxy_pass)</label>
            <input id="esite-upstream" value="${esc(f.proxy_pass)}">
          </div>
        </div>
        <label class="svc-check"><input type="checkbox" id="esite-ws" ${f.websocket ? "checked" : ""}> Enable websocket upgrade</label>
        ${proxyTlsFields("esite", {
          tls: f.ssl, cert: f.ssl_certificate, key: f.ssl_certificate_key,
          redirect: f.redirect_http, body: f.client_max_body_size, timeout: f.proxy_read_timeout,
          https_port: f.ssl ? (f.listen || "443") : "443",
        })}
        <div id="esite-form-error" class="status-error hidden"></div>
        <div class="modal-actions">
          <button class="primary" onclick="saveEditedSite()">Save changes</button>
          <button class="secondary" onclick="closeModal()">Cancel</button>
        </div>` : `
        <p class="svc-hint">This config has no simple proxy_pass to edit as a form. Use the raw config view.</p>`}
      </div>
      <div id="edit-config-sec" class="modal-form ${canForm ? "hidden" : ""}">
        <p class="svc-hint">Raw nginx config for ${esc(d.path || name)}.</p>
        <textarea id="esite-content" class="editor-textarea" rows="18" spellcheck="false">${esc(d.content || "")}</textarea>
        <div class="modal-actions">
          <button class="primary" onclick="saveSiteConfig()">Save config</button>
          <button class="secondary" onclick="closeModal()">Cancel</button>
        </div>
      </div>
      ${canForm ? `
      <div class="edit-view-seg">
        <div class="seg">
          <button type="button" class="seg-btn active" id="edit-link-form" onclick="editSiteView('form')">Form</button>
          <button type="button" class="seg-btn" id="edit-link-config" onclick="editSiteView('config')">Raw config</button>
        </div>
        <span class="small-text">Form covers the essentials — use the raw config for anything else.</span>
      </div>` : ""}`);
  } catch (e) { toast(e.message, false); }
}

function editSiteView(v) {
  if (v === "form" && !EDIT_CAN_FORM) return;
  EDIT_SITE_VIEW = v;
  $("edit-form-sec").classList.toggle("hidden", v !== "form");
  $("edit-config-sec").classList.toggle("hidden", v !== "config");
  $("edit-link-form").classList.toggle("active", v === "form");
  $("edit-link-config").classList.toggle("active", v === "config");
}

async function saveEditedSite() {
  const errEl = $("esite-form-error");
  const fail = (m) => { errEl.textContent = m; errEl.classList.remove("hidden"); };
  errEl.classList.add("hidden");
  const name = $("esite-name").value.trim();
  const domain = $("esite-domain").value.trim();
  const upstream = $("esite-upstream").value.trim();
  const tls = $("esite-tls").checked;
  const httpPort = parseInt($("esite-http-port").value || "80", 10);
  const httpsPort = parseInt($("esite-https-port").value || "443", 10);
  const port = tls ? httpsPort : httpPort;
  const badPort = (p) => isNaN(p) || p < 1 || p > 65535;
  if (!name) { fail("Application name is required."); return; }
  if (!/^[\w.-]+$/.test(name)) { fail("Application name may only contain letters, digits, '.' , '-' or '_'."); return; }
  if (!domain) { fail("Domain is required."); return; }
  if (!upstream) { fail("Upstream URL is required."); return; }
  if (badPort(httpPort) || badPort(httpsPort)) { fail("HTTP and HTTPS ports must be between 1 and 65535."); return; }
  try {
    const res = await api(NX("site/" + encodeURIComponent(EDIT.name)), {
      method: "PUT",
      body: JSON.stringify({
        domain, upstream, port, http_port: httpPort, websocket: $("esite-ws").checked, new_name: name,
        tls,
        cert: $("esite-cert").value.trim() || null,
        key: $("esite-key").value.trim() || null,
        redirect_http: $("esite-redirect").checked,
        client_max_body_size: $("esite-body").value.trim() || null,
        proxy_read_timeout: $("esite-timeout").value.trim() || null,
      }),
    });
    const newName = (res.data && res.data.name) || EDIT.name;
    toast(newName !== EDIT.name ? "Renamed to " + newName : "Saved " + EDIT.name);
    closeModal();
    ngxSites();
  } catch (e) { fail(e.message); }
}

async function saveSiteConfig() {
  try {
    const res = await api(NX("site/" + encodeURIComponent(EDIT.name)), {
      method: "PUT", body: JSON.stringify({ content: $("esite-content").value, new_name: EDIT.name }),
    });
    const newName = (res.data && res.data.name) || EDIT.name;
    toast(newName !== EDIT.name ? "Renamed to " + newName : "Saved " + EDIT.name);
    closeModal();
    ngxSites();
  } catch (e) { toast(e.message, false); }
}

async function deleteNginxSite(name) {
  if (!confirm(`Delete site '${name}'?`)) return;
  try {
    await api(NX("site/" + encodeURIComponent(name)), { method: "DELETE", body: "{}" });
    toast("Site deleted");
    ngxSites();
  } catch (e) { toast(e.message, false); }
}

async function nginxCreateSite() {
  const errEl = $("nsite-form-error");
  const name = $("nsite-name").value.trim();
  const domain = $("nsite-domain").value.trim();
  const up = $("nsite-upstream").value.trim();
  const tls = $("nsite-tls").checked;
  const httpPort = parseInt($("nsite-http-port").value || "80", 10);
  const httpsPort = parseInt($("nsite-https-port").value || "443", 10);
  const port = tls ? httpsPort : httpPort;
  const badPort = (p) => isNaN(p) || p < 1 || p > 65535;
  const fail = (msg) => {
    errEl.textContent = msg;
    errEl.classList.remove("hidden");
  };
  errEl.classList.add("hidden");
  if (!domain) { fail("Domain is required."); return; }
  if (!up) { fail("Upstream URL is required."); return; }
  if (name && !/^[\w.-]+$/.test(name)) { fail("Site name may only contain letters, digits, '.' , '-' or '_'."); return; }
  if (badPort(httpPort) || badPort(httpsPort)) { fail("HTTP and HTTPS ports must be between 1 and 65535."); return; }
  if (!/^https?:\/\//.test(up)) { fail("Upstream must start with http:// or https://"); return; }
  try {
    await api(NX("site"), {
      method: "POST",
      body: JSON.stringify({
        name, domain, upstream: up, port, http_port: httpPort, websocket: $("nsite-ws").checked,
        tls,
        cert: $("nsite-cert").value.trim() || null,
        key: $("nsite-key").value.trim() || null,
        redirect_http: $("nsite-redirect").checked,
        client_max_body_size: $("nsite-body").value.trim() || null,
        proxy_read_timeout: $("nsite-timeout").value.trim() || null,
      }),
    });
    toast("Site created");
    closeModal();
    ngxSites();
  } catch (e) { toast(e.message, false); }
}

async function nginxAction(action) {
  const out = $("nginx-action-output");
  out.textContent = "..." ;
  try {
    const r = await api(NX("control/" + action), { method: "POST", body: "{}" });
    const d = r.data || {};
    if (action === "check") out.textContent = d.output || d.error || "OK";
    else out.textContent = d.output || r.message || "OK";
    toast(action === "check" ? (d.valid ? "Config OK" : "Config invalid") : "Done", action === "check" ? d.valid !== false : true);
    ngxStatus();
  } catch (e) {
    out.textContent = e.message;
    toast(e.message, false);
  }
}

async function loadNginxLogs() {
  const lines = $("nlog-lines").value;
  const q = $("nlog-filter").value.trim();
  try {
    const r = await api(NX("logs?lines=" + lines + "&query=" + encodeURIComponent(q)));
    $("nlog-output").textContent = r.data || "No logs.";
  } catch (e) {
    $("nlog-output").textContent = e.message;
  }
}

async function downloadFromProxy(url, filename) {
  const r = await fetch(url, { credentials: "same-origin" });
  if (!r.ok) throw new Error("HTTP " + r.status);
  const blob = await r.blob();
  const a = document.createElement("a");
  a.href = URL.createObjectURL(blob);
  a.download = filename;
  a.click();
  setTimeout(() => URL.revokeObjectURL(a.href), 5000);
}

async function nginxBackup() {
  try {
    await downloadFromProxy(NX("backup"), "nginx-backup.tar.gz");
    toast("Backup downloaded");
  } catch (e) { toast(e.message, false); }
}

async function fileToBase64(f) {
  const buf = new Uint8Array(await f.arrayBuffer());
  let bin = "";
  const CHUNK = 0x8000;
  for (let i = 0; i < buf.length; i += CHUNK) {
    bin += String.fromCharCode.apply(null, buf.subarray(i, i + CHUNK));
  }
  return btoa(bin);
}

async function restoreFrom(fileInput, url, statusId, jsonB64) {
  const f = fileInput.files[0];
  if (!f) { toast("Choose a backup file", false); return; }
  let body;
  const headers = { ...CSRF_HEADERS };
  if (jsonB64) {
    body = JSON.stringify({ data: await fileToBase64(f) });
    headers["Content-Type"] = "application/json";
  } else {
    body = new FormData();
    body.append("file", f);
  }
  fileInput.value = "";  // allow picking the same file again
  try {
    const r = await fetch(url, { method: "POST", body, headers, credentials: "same-origin" });
    if (r.status === 401) { showLogin(); return; }
    const d = await r.json().catch(() => ({}));
    if (r.ok) {
      const warnings = (d.data && d.data.warnings) || [];
      const msg = (d.message || "Restored") + (warnings.length ? "\nWarnings:\n" + warnings.join("\n") : "");
      showOutput(statusId, msg, true);
      toast(d.message || "Restored", true);
    } else {
      // The backend's error says what failed and whether files were rolled back.
      const msg = d.error || ("Restore failed (HTTP " + r.status + ")");
      showOutput(statusId, msg, false);
      toast(msg, false);
    }
  } catch (e) { showOutput(statusId, e.message, false); toast(e.message, false); }
}

// ── BIND module ────────────────────────────────────────────────────────────
const BZ = { zone: null, doc: null, mode: "records", configFile: null, sub: "overview" };
let bindZoneFilter = "all";

function bindSection(sub) {
  BZ.sub = sub;
  document.querySelectorAll(".bind-subnav-btn").forEach((b) => b.classList.toggle("active", b.dataset.bsub === sub));
  document.querySelectorAll(".bind-sub").forEach((s) => s.classList.add("hidden"));
  const el = $("bsub-" + sub);
  if (el) el.classList.remove("hidden");
  if (sub === "overview") bindStatus();
  if (sub === "zones") loadBindZones();
  if (sub === "config") initBindConfig(false);
  if (sub === "logs") loadBindLogs();
  saveView();
}

async function loadBind() {
  try {
    await Promise.all([bindStatus(), loadBindZones()]);
    if (BZ.sub === "config") initBindConfig(true);
    if (BZ.sub === "logs") loadBindLogs();
  } catch (e) { toast("BIND module: " + e.message, false); }
}

async function bindStatus() {
  let st = {};
  try {
    const r = await api(BD("status/structured"));
    st = r.data || {};
  } catch (e) { /* keep empty */ }
  $("bstat-grid").innerHTML = [
    statBox("Status", st.running ? "Running" : "--", st.running ? "green" : ""),
    statBox("Version", st.version || "--"),
    statBox("Zones", st.zones || "--"),
    statBox("Workers", st.workers || "--"),
    statBox("Boot time", st.boot_time || "--"),
    statBox("Query log", st.query_logging || "--"),
  ].join("");
  $("bind-action-output").textContent = "";
}

async function bindAction(action) {
  const out = $("bind-action-output");
  out.textContent = "...";
  try {
    const r = await api(BD("control/" + action), { method: "POST", body: "{}" });
    out.textContent = r.data || r.message || "OK";
    bindStatus();
  } catch (e) { out.textContent = e.message; toast(e.message, false); }
}

async function bindCheckConfig() {
  try {
    const r = await api(BD("config/check"));
    const d = r.data || {};
    $("bind-action-output").textContent = (d.valid ? "OK" : "INVALID") + "\n" + (d.error || "");
    toast(d.valid ? "Config OK" : "Config invalid", d.valid);
  } catch (e) { toast(e.message, false); }
}

async function bindBackup() {
  try {
    await downloadFromProxy(BD("backup"), "bind9-backup.tar.gz");
    toast("Backup downloaded");
  } catch (e) { toast(e.message, false); }
}

// ── BIND zones: master/detail ─────────────────────────────────────────────
function bindZonesDetail(mode) {
  BZ.mode = mode;
  $("bsw-records").classList.toggle("active", mode === "records");
  $("bsw-mapper").classList.toggle("active", mode === "mapper");
  $("bmapper-panel").classList.toggle("hidden", mode !== "mapper");
  if (mode === "mapper") {
    $("bzone-detail").classList.add("hidden");
  } else {
    const has = !!(BZ.zone && BZ.doc);
    $("bzone-detail").classList.toggle("hidden", !has);
  }
}

function toggleBindZoneFilter() {
  $("bzone-filter-menu").classList.toggle("hidden");
}

function setBindZoneFilter(v) {
  bindZoneFilter = v;
  $("bzone-filter-btn").textContent = v === "default" ? "default-zones" : v;
  $("bzone-filter-menu").classList.add("hidden");
  loadBindZones();
}

async function loadBindZones() {
  try {
    const r = await api(BD("zones"));
    const all = r.data || [];
    const q = ($("bzone-search").value || "").trim().toLowerCase();
    const f = bindZoneFilter;
    const filtered = all.filter((z) => (f === "all" || z.source === f) && (!q || z.name.toLowerCase().includes(q)));
    $("bcount").textContent = "· " + filtered.length + (filtered.length === 1 ? " zone" : " zones");
    $("bzone-empty").classList.toggle("hidden", filtered.length > 0);
    const list = $("bzone-list");
    list.innerHTML = "";
    filtered.forEach((z) => {
      const item = document.createElement("button");
      item.type = "button";
      item.className = "zone-item" + (z.name === BZ.zone ? " active" : "");
      const srcCls = z.source === "default" ? "default" : "local";
      item.innerHTML = `<span class="zone-item-name">${esc(z.name)}</span>
        <span class="zone-item-tags">
          <span class="zone-item-type">${esc(z.type)}</span>
          <span class="zone-item-src ${srcCls}">${esc(z.source)}</span>
        </span>`;
      item.dataset.zone = z.name;
      item.onclick = () => viewBindZone(z.name);
      list.appendChild(item);
    });
    if (BZ.zone && !all.some((z) => z.name === BZ.zone)) {
      BZ.zone = null;
      BZ.doc = null;
    }
    bindZonesDetail(BZ.mode);
  } catch (e) {
    $("bzone-empty").classList.remove("hidden");
    $("bzone-empty").textContent = "Zones unavailable: " + e.message;
  }
}

// ── BIND add-zone wizard ──────────────────────────────────────────────────
let bindWizardMode = "simple";
let _bindWzPreviewTimer = null;

function showBindAddZone() {
  bindWizardMode = "simple";
  $("bwz-status").classList.add("hidden");
  $("bind-addzone-mask").classList.add("open");
  $("bwizard-simple").classList.remove("hidden");
  $("bwizard-advanced").classList.add("hidden");
  $("btab-simple").classList.add("active");
  $("btab-advanced").classList.remove("active");
  updateBindWizardPreview();
  $("bwz-name").focus();
}

function hideBindAddZone() { $("bind-addzone-mask").classList.remove("open"); }

function bindWizardTab(mode) {
  bindWizardMode = mode;
  $("bwizard-simple").classList.toggle("hidden", mode !== "simple");
  $("bwizard-advanced").classList.toggle("hidden", mode !== "advanced");
  $("btab-simple").classList.toggle("active", mode === "simple");
  $("btab-advanced").classList.toggle("active", mode === "advanced");
  if (mode === "advanced") $("bwz-name-adv").focus();
  else updateBindWizardPreview();
}

function bindWizardZoneName() {
  return (bindWizardMode === "simple" ? $("bwz-name").value : $("bwz-name-adv").value).trim();
}

function bindWizardRecords(name) {
  const ttl = parseInt($("bwz-ttl").value, 10) || 3600;
  const ip = ($("bwz-ip").value || "").trim() || "127.0.0.1";
  const recs = [];
  if ($("bp-ns").checked) {
    recs.push({ name: "@", type: "NS", value: "ns1." + name + "." });
    recs.push({ name: "ns1", type: "A", value: ip });
  }
  if ($("bp-ns2").checked) recs.push({ name: "ns2", type: "A", value: ip });
  if ($("bp-www").checked) recs.push({ name: "www", type: "A", value: ip });
  if ($("bp-mail").checked) {
    recs.push({ name: "mail", type: "A", value: ip });
    recs.push({ name: "@", type: "MX", value: "10 mail." + name + "." });
  }
  if ($("bp-txt").checked) recs.push({ name: "@", type: "TXT", value: "v=spf1 ip4:" + ip + " -all" });
  return recs;
}

function updateBindWizardPreview() {
  const name = $("bwz-name").value.trim();
  const el = $("bwz-preview");
  if (!name) { el.textContent = "Enter a zone name to see it live."; return; }
  if (!/^[a-zA-Z0-9-]+(\.[a-zA-Z0-9-]+)+\.?$/.test(name)) {
    el.textContent = "Zone names look like example.com (letters, numbers, hyphens, dots).";
    return;
  }
  clearTimeout(_bindWzPreviewTimer);
  _bindWzPreviewTimer = setTimeout(() => {
    api(BD("zone/preview"), {
      method: "POST",
      body: JSON.stringify({
        name,
        ttl: parseInt($("bwz-ttl").value, 10) || 3600,
        records: bindWizardRecords(name),
      }),
    }).then((r) => {
      el.textContent = r.data && r.data.body ? r.data.body : "Preview error: " + (r.error || "");
    }).catch((e) => { el.textContent = "Preview error: " + e.message; });
  }, 150);
}

function showBindWzError(msg) {
  const el = $("bwz-status");
  el.textContent = msg;
  el.classList.remove("hidden");
}

async function createBindZone() {
  const name = bindWizardZoneName();
  if (!name) return showBindWzError("Enter a zone name");
  $("bwz-status").classList.add("hidden");
  const payload = { name, type: bindWizardMode === "simple" ? $("bwz-type").value : "master" };
  if (bindWizardMode === "simple") {
    payload.records = bindWizardRecords(name);
    payload.ttl = parseInt($("bwz-ttl").value, 10) || 3600;
  } else {
    payload.body = $("bwz-raw").value;
    if (!payload.body.trim()) return showBindWzError("Paste a zone file first, or use the Simple tab");
  }
  try {
    await api(BD("zone"), { method: "POST", body: JSON.stringify(payload) });
    toast("Zone created");
    hideBindAddZone();
    $("bzone-search").value = "";
    bindZoneFilter = "all";
    $("bzone-filter-btn").textContent = "All";
    $("bzone-filter-menu").classList.add("hidden");
    await loadBindZones();
    await viewBindZone(name);
  } catch (e) { showBindWzError(e.message); }
}

// ── BIND zone detail ──────────────────────────────────────────────────────
async function viewBindZone(name) {
  BZ.zone = name;
  bindZonesDetail("records");
  document.querySelectorAll(".zone-item").forEach((el) => el.classList.toggle("active", el.dataset.zone === name));
  try {
    const r = await api(BD("zone/" + encodeURIComponent(name)));
    BZ.doc = r.data;
    $("bzone-detail").classList.remove("hidden");
    $("bzone-detail-name").textContent = name;
    $("bzone-info").innerHTML = `<span class="zone-info-path">File: <code>${esc(r.data.path)}</code></span>`;
    renderBindZoneSource(r.data.source);
    $("bzone-raw-editor").value = r.data.raw;
    $("bzone-raw-wrap").classList.add("hidden");
    showOutput("bzone-raw-status", "");
    showOutput("brec-status", "");
    $("bzone-check-output").textContent = "";

    // The backend refuses structured edits for zones it can't rewrite safely
    // ($INCLUDE, $GENERATE, several $ORIGINs...). Older backends don't send
    // the flag, so treat a missing flag as editable.
    const editable = r.data.structured_edit !== false;
    $("brec-form").classList.toggle("hidden", !editable);
    const note = $("bzone-edit-note");
    note.textContent = editable ? "" :
      "The record editor can't safely change this zone (" +
      (r.data.structured_edit_problem || "unsupported zone file features") +
      "). Use Edit Raw File below instead.";
    note.classList.toggle("hidden", editable);

    const body = $("brecords-body");
    body.innerHTML = "";
    (r.data.records || []).forEach((rec, i) => {
      const tr = document.createElement("tr");
      const del = editable
        ? `<button class="danger" style="padding:2px 8px" title="Delete record" onclick="deleteBindRecord(${i})">x</button>`
        : "";
      tr.innerHTML = `<td>${esc(rec.name)}</td><td>${esc(rec.ttl)}</td><td>${esc(rec.type)}</td>
        <td>${esc(rec.value)}</td><td>${del}</td>`;
      body.appendChild(tr);
    });
  } catch (e) { toast(e.message, false); }
}

function renderBindZoneSource(source) {
  const el = $("bzone-source");
  if (BZ.doc.protected) {
    el.innerHTML = `<span class="zone-source-tag default">Protected system zone in named.conf.default-zones</span>
      <span class="small-text">Cannot be moved or deleted</span>`;
  } else if (source === "default") {
    el.innerHTML = `<span class="zone-source-tag default">In named.conf.default-zones</span>
      <button class="secondary" style="margin-left:8px" onclick="moveBindZoneSource('local')">Move back to local</button>
      <span class="small-text">Zone block lives in named.conf.default-zones</span>`;
  } else {
    el.innerHTML = `<span class="zone-source-tag local">In named.conf.local</span>
      <button class="secondary" style="margin-left:8px" onclick="moveBindZoneSource('default')">Move to default-zones</button>
      <span class="small-text">Automatically adds the zone block to named.conf.default-zones</span>`;
  }
}

async function moveBindZoneSource(target) {
  if (!BZ.zone) return;
  try {
    const r = await api(BD("zone/" + encodeURIComponent(BZ.zone) + "/source"), {
      method: "POST", body: JSON.stringify({ target }),
    });
    toast(r.message || "Moved");
    viewBindZone(BZ.zone);
  } catch (e) { toast(e.message, false); }
}

async function addBindRecord() {
  if (!BZ.zone) return;
  const data = {
    name: $("brec-name").value.trim() || "@",
    type: $("brec-type").value,
    value: $("brec-value").value.trim(),
    ttl: parseInt($("brec-ttl").value, 10) || 3600,
  };
  if (!data.value) return toast("Value required", false);
  showOutput("brec-status", "");
  try {
    await api(BD("zone/" + encodeURIComponent(BZ.zone) + "/record"), {
      method: "POST", body: JSON.stringify(data),
    });
    toast("Record added");
    $("brec-name").value = "";
    $("brec-value").value = "";
    viewBindZone(BZ.zone);
  } catch (e) {
    // Validation errors (named-checkzone) span several lines: keep them visible.
    showOutput("brec-status", e.message);
    toast(e.message, false);
  }
}

async function deleteBindRecord(idx) {
  const rec = BZ.doc && BZ.doc.records && BZ.doc.records[idx];
  if (!BZ.zone || !rec) return;
  if (!confirm(`Delete this record from ${BZ.zone}?\n\n${rec.name}  ${rec.ttl}  ${rec.type}  ${rec.value}`)) return;
  showOutput("brec-status", "");
  try {
    // Send what we expect at this position, so the backend refuses the delete
    // if the zone changed since it was loaded (instead of deleting another record).
    await api(BD("zone/" + encodeURIComponent(BZ.zone) + "/record/" + idx), {
      method: "DELETE",
      body: JSON.stringify({ expect: { name: rec.name, type: rec.type, value: rec.value } }),
    });
    toast("Record removed");
    viewBindZone(BZ.zone);
  } catch (e) {
    showOutput("brec-status", e.message);
    toast(e.message, false);
  }
}

async function deleteBindZone() {
  if (!BZ.zone) return;
  if (!confirm("Delete zone " + BZ.zone + "?")) return;
  try {
    await api(BD("zone/" + encodeURIComponent(BZ.zone)), { method: "DELETE", body: "{}" });
    toast("Zone deleted");
    BZ.zone = null;
    BZ.doc = null;
    bindZonesDetail("records");
    loadBindZones();
  } catch (e) { toast(e.message, false); }
}

function toggleBindRaw() {
  const wrap = $("bzone-raw-wrap");
  const hidden = wrap.classList.contains("hidden");
  wrap.classList.toggle("hidden");
  if (hidden) {
    $("bzone-raw-editor").value = (BZ.doc && BZ.doc.raw) || "";
    showOutput("bzone-raw-status", "");
  }
}

async function saveBindRawZone() {
  if (!BZ.zone) return;
  try {
    await api(BD("zone/" + encodeURIComponent(BZ.zone) + "/file"), {
      method: "PUT", body: JSON.stringify({ content: $("bzone-raw-editor").value }),
    });
    // Reload so the editor shows what was saved (the backend may have bumped the SOA serial).
    toast("Zone file saved and BIND reloaded");
    viewBindZone(BZ.zone);
  } catch (e) {
    // Nothing was saved; keep the editor open with the full checker output.
    toast(e.message, false);
    showOutput("bzone-raw-status", e.message);
  }
}

async function revertBindRawZone() {
  if (!BZ.zone) return;
  try {
    const r = await api(BD("zone/" + encodeURIComponent(BZ.zone)));
    BZ.doc = r.data;
    $("bzone-raw-editor").value = r.data.raw;
    showOutput("bzone-raw-status", "Reverted to saved version.", true);
  } catch (e) { toast(e.message, false); }
}

async function checkBindZone() {
  if (!BZ.zone) return;
  const el = $("bzone-check-output");
  try {
    const r = await api(BD("zone/" + encodeURIComponent(BZ.zone) + "/check"));
    const d = r.data || {};
    el.textContent = d.output || (d.valid ? "Zone is valid" : "Error: " + (d.error || ""));
    el.style.color = d.valid ? "var(--green)" : "var(--red)";
  } catch (e) {
    el.textContent = e.message;
    el.style.color = "var(--red)";
  }
}

// ── BIND host mapper ──────────────────────────────────────────────────────
function clearBindMapper() {
  $("bmapper-input").value = "";
  $("bmapper-output").classList.add("hidden");
  $("bmapper-output").textContent = "";
}

async function runBindMapper() {
  const text = $("bmapper-input").value;
  if (!text.trim()) return toast("Enter host lines first", false);
  const out = $("bmapper-output");
  out.classList.remove("hidden");
  out.textContent = "Mapping...";
  try {
    const r = await api(BD("map-hosts"), { method: "POST", body: JSON.stringify({ text }) });
    const s = r.data.summary;
    const lines = [];
    lines.push(`=== Summary: ${s.created} added, ${s.duplicates_skipped} duplicates skipped, ${s.missing_zones} missing zone(s), ${s.bad_lines} bad line(s) ===`);
    if ((s.missing_zone_names || []).length) {
      lines.push("Missing zones (create them first or skip): " + s.missing_zone_names.join(", "));
    }
    lines.push("");
    (r.data.results || []).forEach((res) => lines.push(`[${res.type}] ${res.message}`));
    out.textContent = lines.join("\n");
    toast(s.created + " records added");
    loadBindZones();
  } catch (e) {
    out.textContent = "Error: " + e.message;
  }
}

// ── BIND dig ──────────────────────────────────────────────────────────────
async function runBindDig() {
  const q = $("bdig-q").value.trim();
  if (!q) return toast("Enter a name to look up", false);
  const type = $("bdig-type").value;
  const server = $("bdig-server").value.trim();
  const el = $("bdig-output");
  el.textContent = "Querying...";
  try {
    const r = await api(BD("dig"), { method: "POST", body: JSON.stringify({ q, type, server }) });
    const d = r.data;
    const at = d.server ? " @" + d.server : "";
    el.textContent = `> dig${at} ${d.query} ${d.type}\n\n` + d.output;
  } catch (e) { el.textContent = "Error: " + e.message; }
}

// ── BIND config editor ────────────────────────────────────────────────────
let bindConfigFiles = [];

async function initBindConfig(force) {
  if (force) { $("bconfig-tabs").innerHTML = ""; bindConfigFiles = []; }
  if (bindConfigFiles.length) return;
  try {
    const r = await api(BD("config/files"));
    bindConfigFiles = r.data || [];
    const tabs = $("bconfig-tabs");
    tabs.innerHTML = "";
    bindConfigFiles.forEach((f, i) => {
      const btn = document.createElement("button");
      btn.type = "button";
      btn.className = "tab" + (i === 0 ? " active" : "");
      btn.textContent = f;
      btn.onclick = () => switchBindConfigTab(f, btn);
      tabs.appendChild(btn);
    });
    if (bindConfigFiles.length) {
      BZ.configFile = bindConfigFiles[0];
      await loadBindConfig(false);
    }
  } catch (e) {
    $("bconfig-output").textContent = e.message;
  }
}

function switchBindConfigTab(name, btn) {
  document.querySelectorAll("#bconfig-tabs .tab").forEach((b) => b.classList.remove("active"));
  btn.classList.add("active");
  BZ.configFile = name;
  loadBindConfig(false);
}

async function loadBindConfig() {
  if (!BZ.configFile) return;
  $("bconfig-output").textContent = "";
  try {
    const r = await api(BD("config/file/" + encodeURIComponent(BZ.configFile)));
    $("bconfig-editor").value = r.data && typeof r.data === "string" ? r.data
      : (r.data && r.data.content != null ? r.data.content : (r.data || ""));
  } catch (e) {
    $("bconfig-output").textContent = e.message;
  }
}

async function saveBindConfig() {
  if (!BZ.configFile) return;
  try {
    const r = await api(BD("config/file/" + encodeURIComponent(BZ.configFile)), {
      method: "PUT", body: JSON.stringify({ content: $("bconfig-editor").value }),
    });
    toast(r.message || "Saved");
    $("bconfig-output").textContent = (r.message || "Saved") + ". Reload to apply.";
  } catch (e) {
    toast(e.message, false);
    $("bconfig-output").textContent = e.message;
  }
}

async function checkBindConfig() {
  try {
    const r = await api(BD("config/check"));
    const d = r.data || {};
    const output = $("bconfig-output");
    output.textContent = d.valid ? "Config is valid" : "Error: " + (d.error || "");
    output.style.color = d.valid ? "var(--green)" : "var(--red)";
  } catch (e) { $("bconfig-output").textContent = e.message; }
}

// ── BIND logs ─────────────────────────────────────────────────────────────
async function loadBindLogs() {
  const lines = $("blog-lines").value;
  const query = $("blog-filter").value;
  const el = $("blog-output");
  el.textContent = "Loading...";
  try {
    const r = await api(BD("logs?lines=" + lines + "&query=" + encodeURIComponent(query)));
    const text = r.data || "No logs.";
    el.innerHTML = "";
    String(text).split("\n").forEach((line) => {
      let cls = "log-info";
      if (/error|fail|denied|fatal/i.test(line)) cls = "log-error";
      else if (/warn|warning/i.test(line)) cls = "log-warn";
      const span = document.createElement("span");
      span.className = cls;
      span.textContent = line + "\n";
      el.appendChild(span);
    });
  } catch (e) {
    el.textContent = "Error: " + e.message;
  }
}

// ── wire up file inputs ──────────────────────────────────────────────────
$("nrestore-file").addEventListener("change", () => restoreFrom($("nrestore-file"), NX("restore"), "nbackup-status", true));
$("brestore-file").addEventListener("change", () => restoreFrom($("brestore-file"), BD("restore"), "bbackup-status", false));
$("login-remember").addEventListener("keydown", (e) => { if (e.key === "Enter") login(); });
$("login-password").addEventListener("keydown", (e) => { if (e.key === "Enter") login(); });

// ── BIND zone list + wizard + dig wiring ─────────────────────────────────
$("bzone-search").addEventListener("input", loadBindZones);
document.addEventListener("click", (e) => {
  const menu = $("bzone-filter-menu");
  if (!menu.classList.contains("hidden") && !e.target.closest(".zones-filter")) menu.classList.add("hidden");
});
$("bwz-raw").addEventListener("input", () => {
  if (($("bwz-name-adv").value || "").trim()) return;
  const m = /^\$ORIGIN\s+([A-Za-z0-9.-]+?)\.?\s*$/m.exec($("bwz-raw").value);
  if (m) $("bwz-name-adv").value = m[1];
});
["bwz-name", "bwz-ttl", "bwz-ip"].forEach((id) => $(id).addEventListener("input", updateBindWizardPreview));
["bp-ns", "bp-www", "bp-mail", "bp-txt", "bp-ns2"].forEach((id) => $(id).addEventListener("change", updateBindWizardPreview));
["bwz-name", "bwz-name-adv"].forEach((id) => $(id).addEventListener("keydown", (e) => {
  if (e.key === "Enter") { e.preventDefault(); createBindZone(); }
}));
$("bind-addzone-mask").addEventListener("keydown", (e) => { if (e.key === "Escape") hideBindAddZone(); });
$("bdig-q").addEventListener("keydown", (e) => { if (e.key === "Enter") runBindDig(); });
$("blog-filter").addEventListener("keydown", (e) => { if (e.key === "Enter") loadBindLogs(); });
$("bmapper-file").addEventListener("change", function () {
  const file = this.files[0];
  if (!file) return;
  const reader = new FileReader();
  reader.onload = (e) => {
    $("bmapper-input").value = e.target.result;
    toast("File loaded. Click Map Hosts.");
  };
  reader.readAsText(file);
  this.value = "";
});

init();

// ── my account ──────────────────────────────────────────────────────────────
function openAccount() {
  if (!ME) return;
  openModal("Your account · " + ME.username, `
    <div class="modal-form">
      <p class="small-text">Role: <b>${esc(ME.role)}</b>. Changing your password logs out your other sessions.</p>
      <div class="field"><label>Current password</label>
        <input type="password" id="acct-current" autocomplete="current-password" autofocus></div>
      <div class="form-row">
        <div class="field"><label>New password</label>
          <input type="password" id="acct-new" autocomplete="new-password" placeholder="at least 10 characters"></div>
        <div class="field"><label>Repeat new password</label>
          <input type="password" id="acct-new2" autocomplete="new-password"></div>
      </div>
      <div id="acct-error" class="status-error hidden"></div>
      <div class="modal-actions">
        <button class="secondary" onclick="closeModal()">Cancel</button>
        <button class="primary" onclick="changeMyPassword()">Change password</button>
      </div>
    </div>`);
}
async function changeMyPassword() {
  const err = $("acct-error");
  const fail = (m) => { err.textContent = m; err.classList.remove("hidden"); };
  if ($("acct-new").value !== $("acct-new2").value) { fail("The new passwords don't match."); return; }
  try {
    const r = await api("/api/me/password", {
      method: "POST", body: JSON.stringify({ current: $("acct-current").value, new: $("acct-new").value }),
    });
    closeModal();
    toast(r.message || "Password changed");
  } catch (e) { fail(e.message); }
}

// ── users (admin) ───────────────────────────────────────────────────────────
let USERS = [];
const ROLES = ["viewer", "operator", "admin"];

function fmtTime(ts) {
  if (!ts) return "never";
  return new Date(ts * 1000).toLocaleString();
}
function roleOptions(selected) {
  return ROLES.map((r) => `<option value="${r}" ${r === selected ? "selected" : ""}>${r}</option>`).join("");
}

async function loadUsers() {
  try {
    USERS = (await api("/api/users")).data.users;
  } catch (e) { toast(e.message, false); return; }
  $("users-body").innerHTML = USERS.map((u) => {
    const me = ME && u.username === ME.username;
    return `<tr>
      <td>${esc(u.username)}${me ? ' <span class="small-text">(you)</span>' : ""}</td>
      <td><span class="badge type-badge">${esc(u.role)}</span></td>
      <td><span class="badge ${u.disabled ? "red" : "green"}">${u.disabled ? "disabled" : "active"}</span></td>
      <td class="small-text">${esc(fmtTime(u.last_login))}</td>
      <td class="btn-row" style="margin:0">
        <button class="secondary" onclick="openEditUser(${u.id})">Edit</button>
        ${me ? "" : `<button class="secondary" onclick="toggleUser(${u.id})">${u.disabled ? "Enable" : "Disable"}</button>
        <button class="danger" onclick="deleteUser(${u.id})">Delete</button>`}
      </td></tr>`;
  }).join("") || `<tr><td colspan="5" class="small-text">No users.</td></tr>`;
}

function userForm(u) {
  return `
    <div class="modal-form">
      <div class="form-row">
        <div class="field"><label>Username</label>
          <input id="user-name" value="${u ? esc(u.username) : ""}" ${u ? "disabled" : 'autofocus placeholder="e.g. alice"'} autocapitalize="none" spellcheck="false">
          <span class="svc-hint">Lowercase letters, digits, '.', '_' or '-'.</span></div>
        <div class="field"><label>Role</label>
          <select id="user-role">${roleOptions(u ? u.role : "viewer")}</select></div>
      </div>
      <div class="field"><label>${u ? "New password (leave empty to keep)" : "Password"}</label>
        <input type="password" id="user-password" autocomplete="new-password" placeholder="at least 10 characters">
        ${u ? '<span class="svc-hint">Changing the role or password logs the user out.</span>' : ""}</div>
      <div id="user-error" class="status-error hidden"></div>
      <div class="modal-actions">
        <button class="secondary" onclick="closeModal()">Cancel</button>
        <button class="primary" onclick="${u ? `saveUser(${u.id})` : "addUser()"}">${u ? "Save" : "Add user"}</button>
      </div>
    </div>`;
}
function userFail(m) { const e = $("user-error"); e.textContent = m; e.classList.remove("hidden"); }

function openAddUser() { openModal("Add user", userForm(null)); }
function openEditUser(id) {
  const u = USERS.find((x) => x.id === id);
  if (u) openModal("Edit user · " + u.username, userForm(u));
}
async function addUser() {
  try {
    await api("/api/users", { method: "POST", body: JSON.stringify({
      username: $("user-name").value.trim(), role: $("user-role").value, password: $("user-password").value,
    }) });
    closeModal(); toast("User added"); loadUsers();
  } catch (e) { userFail(e.message); }
}
async function saveUser(id) {
  const body = { role: $("user-role").value };
  if ($("user-password").value) body.password = $("user-password").value;
  try {
    await api(`/api/users/${id}`, { method: "PUT", body: JSON.stringify(body) });
    closeModal(); toast("User saved");
    const u = USERS.find((x) => x.id === id);
    if (u && ME && u.username === ME.username && body.role !== ME.role) { init(); return; }
    loadUsers();
  } catch (e) { userFail(e.message); }
}
async function toggleUser(id) {
  const u = USERS.find((x) => x.id === id);
  if (!u) return;
  try {
    await api(`/api/users/${id}`, { method: "PUT", body: JSON.stringify({ disabled: !u.disabled }) });
    toast(u.disabled ? "User enabled" : "User disabled; their sessions ended"); loadUsers();
  } catch (e) { toast(e.message, false); }
}
async function deleteUser(id) {
  const u = USERS.find((x) => x.id === id);
  if (!u || !confirm(`Delete user ${u.username}? This can't be undone.`)) return;
  try {
    await api(`/api/users/${id}`, { method: "DELETE" });
    toast("User deleted"); loadUsers();
  } catch (e) { toast(e.message, false); }
}

// ── audit log (admin) ───────────────────────────────────────────────────────
let AUDIT_OLDEST = null;
const AUDIT_PAGE = 100;

async function loadAudit(more = false) {
  const params = new URLSearchParams({ limit: AUDIT_PAGE });
  const user = $("audit-user").value.trim();
  const q = $("audit-q").value.trim();
  if (user) params.set("user", user);
  if (q) params.set("q", q);
  if (more && AUDIT_OLDEST) params.set("before", AUDIT_OLDEST);
  let rows;
  try { rows = (await api("/api/audit?" + params)).data; } catch (e) { toast(e.message, false); return; }
  const html = rows.map((e) => {
    const ok = e.status >= 200 && e.status < 400;
    return `<tr>
      <td class="small-text" style="white-space:nowrap">${esc(new Date(e.ts * 1000).toLocaleString())}</td>
      <td>${esc(e.username)}</td>
      <td class="small-text">${esc(e.ip)}</td>
      <td><code>${esc(e.action)}</code></td>
      <td>${esc(e.target)}</td>
      <td><span class="badge ${ok ? "green" : "red"}">${esc(e.status)}</span></td>
      <td class="small-text">${esc(e.detail)}</td></tr>`;
  }).join("");
  if (more) $("audit-body").insertAdjacentHTML("beforeend", html);
  else $("audit-body").innerHTML = html || `<tr><td colspan="7" class="small-text">No entries.</td></tr>`;
  if (rows.length) AUDIT_OLDEST = rows[rows.length - 1].id;
  $("audit-more").classList.toggle("hidden", rows.length < AUDIT_PAGE);
}


// ── new site flow: nginx site + DNS record in one go ────────────────────────
// The portal runs the steps (POST /api/flows/new-site) and undoes the ones
// already done if a later one fails.
async function openFlowSite() {
  await loadServicesSilently();
  const ngx = servicesOf("nginx"), bnd = servicesOf("bind");
  if (!ngx.length || !bnd.length) {
    toast("Register an nginx and a BIND service first (Services page).", false);
    return;
  }
  const opts = (list, cur) => list.map((s) => `<option value="${esc(s.name)}" ${s.name === cur ? "selected" : ""}>${esc(s.name)}</option>`).join("");
  openModal("New site · DNS + nginx", `
    <div class="modal-form">
      <p class="small-text">Creates the nginx reverse-proxy site, checks and reloads nginx, then adds the DNS record.
        If any step fails, the earlier ones are undone.</p>
      <div class="form-row">
        <div class="field"><label>Hostname</label>
          <input id="flow-host" placeholder="app.example.com" autofocus oninput="flowPickZone()" autocapitalize="none" spellcheck="false"></div>
        <div class="field"><label>Upstream</label>
          <input id="flow-upstream" placeholder="http://10.0.0.5:3000"></div>
      </div>
      <div class="form-row">
        <div class="field"><label>nginx service</label>
          <select id="flow-nginx" onchange="flowLoadCerts()">${opts(ngx, currentModule("nginx"))}</select></div>
        <div class="field"><label>BIND service</label>
          <select id="flow-bind" onchange="flowLoadZones()">${opts(bnd, currentModule("bind"))}</select></div>
      </div>
      <div class="form-row">
        <div class="field"><label>Zone</label>
          <select id="flow-zone"></select>
          <span class="svc-hint">Picked from the hostname; change it if needed.</span></div>
        <div class="field"><label>DNS record</label>
          <div style="display:flex;gap:6px">
            <select id="flow-rtype" style="width:6.5em"><option>A</option><option>AAAA</option><option>CNAME</option></select>
            <input id="flow-rvalue" placeholder="IP of the nginx server">
          </div></div>
      </div>
      <div class="form-row">
        <div class="field"><label>Certificate (optional)</label>
          <select id="flow-cert"><option value="">none (HTTP only)</option></select>
          <span class="svc-hint">From nginx's saved certificates. Let's Encrypt is coming later.</span></div>
        <div class="field"><label>&nbsp;</label>
          <label class="svc-check"><input type="checkbox" id="flow-ws"> WebSocket support</label>
          <label class="svc-check"><input type="checkbox" id="flow-redirect" checked> Redirect HTTP to HTTPS (with a certificate)</label></div>
      </div>
      <div id="flow-steps" class="hidden"></div>
      <div id="flow-error" class="status-error hidden"></div>
      <div class="modal-actions">
        <button class="secondary" onclick="closeModal()">Close</button>
        <button class="secondary" onclick="flowSubmit(true)">Check first</button>
        <button class="primary" id="flow-go" onclick="flowSubmit(false)">Create site</button>
      </div>
    </div>`);
  flowLoadZones();
  flowLoadCerts();
}

let FLOW_ZONES = [];
async function flowLoadZones() {
  const svc = $("flow-bind").value;
  try {
    const r = await api(`/api/module/${encodeURIComponent(svc)}/proxy/api/v1/zones`);
    FLOW_ZONES = (r.data || []).map((z) => z.name).filter((n) => n && !/\.(arpa)$/.test(n) && n !== ".");
  } catch (e) { FLOW_ZONES = []; }
  $("flow-zone").innerHTML = FLOW_ZONES.map((z) => `<option value="${esc(z)}">${esc(z)}</option>`).join("")
    || `<option value="">no zones</option>`;
  flowPickZone();
}
function flowPickZone() {
  const host = $("flow-host").value.trim().toLowerCase().replace(/\.$/, "");
  // The longest zone the hostname is inside.
  const best = FLOW_ZONES.filter((z) => host === z || host.endsWith("." + z)).sort((x, y) => y.length - x.length)[0];
  if (best) $("flow-zone").value = best;
}
async function flowLoadCerts() {
  const svc = $("flow-nginx").value;
  let certs = [];
  try { certs = (await api(`/api/module/${encodeURIComponent(svc)}/proxy/api/v1/ssl`)).data || []; } catch (e) {}
  $("flow-cert").innerHTML = `<option value="">none (HTTP only)</option>`
    + certs.map((c) => `<option value="${esc(c.name)}">${esc(c.name)}</option>`).join("");
}

function flowShowSteps(steps) {
  const el = $("flow-steps");
  el.innerHTML = `<table><tbody>${steps.map((s) => `<tr>
      <td style="width:1.5em">${s.ok ? '<span style="color:var(--green)">&#10003;</span>' : '<span style="color:var(--red)">&#10007;</span>'}</td>
      <td>${esc(s.step)}${s.detail ? `<div class="small-text">${esc(s.detail)}</div>` : ""}</td></tr>`).join("")}</tbody></table>`;
  el.classList.remove("hidden");
}

async function flowSubmit(planOnly) {
  const err = $("flow-error");
  err.classList.add("hidden");
  const body = {
    hostname: $("flow-host").value.trim(),
    upstream: $("flow-upstream").value.trim(),
    nginx: $("flow-nginx").value,
    bind: $("flow-bind").value,
    zone: $("flow-zone").value,
    record_type: $("flow-rtype").value,
    record_value: $("flow-rvalue").value.trim(),
    certificate: $("flow-cert").value,
    websocket: $("flow-ws").checked,
    redirect_http: $("flow-redirect").checked,
  };
  const go = $("flow-go");
  go.disabled = true;
  try {
    const r = await fetch(planOnly ? "/api/flows/new-site/plan" : "/api/flows/new-site", {
      method: "POST", credentials: "same-origin",
      headers: { ...CSRF_HEADERS, "Content-Type": "application/json" }, body: JSON.stringify(body),
    });
    if (r.status === 401) { closeModal(); showLogin(); return; }
    const d = await r.json().catch(() => ({}));
    if (planOnly) {
      if (!r.ok) throw new Error(d.error || "HTTP " + r.status);
      flowShowSteps(d.data.checks.map((c) => ({ step: c.check, ok: c.ok, detail: c.detail })));
      toast(d.data.ready ? "All checks pass; ready to create" : "Some checks fail; see the list", d.data.ready);
      return;
    }
    if (d.data && d.data.steps) flowShowSteps(d.data.steps);
    if (!r.ok) throw new Error(d.error || "HTTP " + r.status);
    toast(`${body.hostname} created`);
    go.textContent = "Done";
    if (CURRENT_VIEW === "nginx") ngxSites();
    return;
  } catch (e) {
    err.textContent = e.message;
    err.classList.remove("hidden");
  } finally {
    if (go.textContent !== "Done") go.disabled = false;
  }
}
