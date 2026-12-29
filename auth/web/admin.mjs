import { initServers } from "./admin-servers.mjs";

// The admin page: sign-in (access passwords, sessions, settings, log; /admin/api/) and GREAT (its settings and
// stored analyses; GREAT's own admin API under /great/api/, which checks the same session).

const $ = (selector, root = document) => root.querySelector(selector);
const $$ = (selector, root = document) => [...root.querySelectorAll(selector)];
const esc = (value) => String(value ?? "").replace(/[&<>"']/g, (c) => ({ "&": "&amp;", "<": "&lt;", ">": "&gt;", '"': "&quot;", "'": "&#39;" })[c]);
const SERVER = document.documentElement.dataset.server;  // this server's name, put in by the auth server; esc() it in HTML
const when = (seconds) => (seconds ? new Date(seconds * 1000).toLocaleString() : "–");
const day = (seconds) => (seconds ? new Date(seconds * 1000).toLocaleDateString() : "never");
// YYYY-MM-DD in local time (the server stores an expiry as 23:59:59 local time of that day; toISOString is UTC)
const isoDay = (seconds) => {
  const d = new Date(seconds * 1000);
  return `${d.getFullYear()}-${String(d.getMonth() + 1).padStart(2, "0")}-${String(d.getDate()).padStart(2, "0")}`;
};
const number = (value, digits = 3) => (value === null || value === undefined ? "" : Number.isInteger(value) ? value.toLocaleString("en-US")
  : Number(value.toPrecision(digits)).toLocaleString("en-US"));

async function call(url, options = {}) {
  const response = await fetch(url, { ...options, headers: { "Content-Type": "application/json", ...(options.headers || {}) } });
  const payload = await response.json().catch(() => ({}));
  if (!response.ok) throw new Error(payload.error || `${response.status} ${response.statusText}`);
  return payload;
}

function browser(agent) {
  const a = agent || "";
  const name = /Edg\//.test(a) ? "Edge" : /Chrome\//.test(a) ? "Chrome" : /Firefox\//.test(a) ? "Firefox" : /Safari\//.test(a) ? "Safari"
    : /OmicsCanvas|GenomeCanvas|AppleWebKit/.test(a) ? "Mac app" : a.split(" ")[0] || "?";
  const os = /Mac OS X/.test(a) ? "macOS" : /Windows/.test(a) ? "Windows" : /Linux/.test(a) ? "Linux" : "";
  return `${name}${os ? ` · ${os}` : ""}`;
}

// ---------------------------------------------------------------- sign-in

const SIGNIN_HELP = {
  admins: [`Administrators (${SERVER} accounts)`, "they see this page and GREAT's admin settings"],
  rememberDays: ["Keep me signed in (days)", "counted from the last use"],
  idleHours: ["Without “keep me signed in”: idle limit (hours)", "also ends when the browser closes"],
  lockoutAttempts: ["Failed sign-ins before a lockout", "per address and per account"],
  lockoutMinutes: ["Lockout window and length (minutes)", ""],
  minUid: ["Lowest account uid that may sign in", "system accounts are below 1000"],
  allowedAccounts: [`Allowed list: only these ${SERVER} accounts`, `normally empty: use the switches under ${SERVER} accounts. If filled in, no other account can sign in`],
};

async function loadSignin() {
  const data = await call("/admin/api/overview");
  $("#ad-me").textContent = `Signed in as ${data.me.user}`;
  $("#ad-method").innerHTML = data.verifier === "pam"
    ? `${esc(SERVER)} passwords are checked with PAM (the root-owned helper <code>/usr/local/lib/omics-canvas/pam_check</code>).`
    : `${esc(SERVER)} passwords are checked by a local SSH login. For PAM, run once on ${esc(SERVER)}: <code>sudo auth/install-pam-helper.sh</code> (see auth/README.md).`;
  renderPasswords(data.passwords);
  renderSessions(data.sessions, data.me.session);
  renderLog(data.log);
  renderSettings(data.settings);
  await loadAccounts();
}

// THOR accounts: who may sign in. The server lists 1000 at most; when there are more, it does the filtering.
let accounts = { accounts: [], total: 0 };
let accountsPartial = false;
let accountsBy = "user";
let accountsAsked = 0;

async function loadAccounts() {
  const asked = ++accountsAsked;
  const text = accountsPartial ? $("#ad-accounts-filter").value.trim() : "";
  try {
    const data = await call(`/admin/api/accounts?q=${encodeURIComponent(text)}`);
    if (asked !== accountsAsked) return;  // a later question is under way
    accounts = data;
    accountsPartial ||= data.total > data.accounts.length;
    renderAccounts();
  } catch (error) { $("#ad-accounts-message").textContent = error.message; }
}

function renderAccounts() {
  const text = $("#ad-accounts-filter").value.trim().toLowerCase();
  const group = (a) => (a.missing ? 2 : a.login ? 0 : 1);
  const shown = accounts.accounts.filter((a) => `${a.user} ${a.name}`.toLowerCase().includes(text))
    .sort((a, b) => group(a) - group(b) || (accountsBy === "last" ? (b.last || 0) - (a.last || 0) : 0) || a.user.localeCompare(b.user));
  const off = accounts.accounts.filter((a) => a.disabled).length;
  $("#ad-allowed-note").hidden = !accounts.allowedList;
  $("#ad-accounts-count").textContent = accounts.total > accounts.accounts.length
    ? `${number(accounts.accounts.length)} of ${number(accounts.total)} accounts: filter to find the others`
    : `${text ? `${number(shown.length)} of ` : ""}${number(accounts.accounts.length)} account${accounts.accounts.length === 1 ? "" : "s"}${off ? `, ${number(off)} switched off` : ""}`;
  const tag = (label, kind = "tag", title = "") => ` <span class="ad-state ${kind}"${title ? ` title="${title}"` : ""}>${label}</span>`;
  const head = (key, label, order) => `<th aria-sort="${accountsBy === key ? order : "none"}"><button type="button" data-sort="${key}" title="Sort by ${label.toLowerCase()}">${label}</button></th>`;
  const focused = document.activeElement?.dataset?.account;
  $("#ad-accounts").innerHTML = `<thead><tr>${head("user", "Account", "ascending")}${head("last", "Last sign-in", "descending")}<th class="num">Signed in now</th><th>May sign in</th></tr></thead><tbody>
    ${shown.map((a) => `<tr${group(a) ? ' class="ad-dim"' : ""}><td><b>${esc(a.user)}</b> <span class="ad-muted">${esc(a.name)}</span>${a.admin ? tag("administrator", "admin") : ""}${a.disabled ? tag("switched off", "disabled") : ""}
      ${a.allowed ? "" : tag("not on the allowed list")}${a.login ? "" : tag(`login disabled on ${esc(SERVER)}`, "tag", "Its login shell is nologin or false")}${a.missing ? tag(`no longer on ${esc(SERVER)}`) : ""}</td>
      <td>${a.last ? `${day(a.last)} <span class="ad-time">${new Date(a.last * 1000).toLocaleTimeString()}</span>` : '<span class="ad-muted">never</span>'}</td><td class="num">${a.sessions || ""}</td>
      <td><input type="checkbox" role="switch" class="ad-switch" data-account="${esc(a.user)}" aria-label="${esc(a.user)} may sign in" ${a.login && a.allowed && !a.disabled ? "checked" : ""}
        ${!a.login ? `disabled title="Login disabled on ${esc(SERVER)} (its login shell is nologin or false): it cannot sign in here until ${esc(SERVER)} lets it log in again"` : !a.allowed ? 'disabled title="Not on the allowed list (Settings)"' : a.admin ? 'disabled title="An administrator: take the account off the administrators (Settings) first"' : ""}></td></tr>`).join("")
      || `<tr><td colspan="4" class="ad-muted">${text ? "No account matches the filter." : `${esc(SERVER)} lists no accounts.`}</td></tr>`}</tbody>`;
  for (const button of $$("#ad-accounts [data-sort]")) button.addEventListener("click", () => {
    accountsBy = button.dataset.sort;
    renderAccounts();
    $(`#ad-accounts [data-sort="${accountsBy}"]`).focus();
  });
  for (const box of $$("#ad-accounts [data-account]")) {
    box.addEventListener("change", () => switchAccount(box));
    if (box.dataset.account === focused) box.focus();
  }
}

async function switchAccount(box) {
  const user = box.dataset.account;
  const disabled = !box.checked;
  const open = (n) => (n ? `${n} open session${n === 1 ? "" : "s"}` : "no open session");
  const now = accounts.accounts.find((a) => a.user === user)?.sessions;
  if (disabled && !confirm(`Switch off sign-in for ${user}? ${now ? `This ends ${open(now)}.` : "The account has no open session."}`)) { box.checked = true; return; }
  try {
    const result = await call(`/admin/api/accounts/${encodeURIComponent(user)}`, { method: "POST", body: JSON.stringify({ disabled }) });
    $("#ad-accounts-message").textContent = disabled ? `${user} can no longer sign in (${open(result.ended)}${result.ended ? " ended" : ""}).` : `${user} may sign in again.`;
    await loadSignin();
  } catch (error) { box.checked = disabled; alert(error.message); }
}

function renderPasswords(passwords) {
  $("#ad-passwords").innerHTML = `<thead><tr><th>Name</th><th>State</th><th>Valid until</th><th>Created</th><th>Last used</th><th class="num">Uses</th><th class="num">Signed in</th><th>Note</th><th></th></tr></thead><tbody>
    ${passwords.map((p) => `<tr data-id="${p.id}"><td><b>${esc(p.label)}</b></td><td><span class="ad-state ${p.state}">${p.state}</span></td>
      <td><input type="date" data-expires value="${p.expires ? isoDay(p.expires) : ""}" title="Change the expiry (empty: never)"></td>
      <td>${day(p.created)}</td><td>${when(p.last_used)}</td><td class="num">${p.uses}</td><td class="num">${p.sessions}</td><td>${esc(p.note)}</td>
      <td><button class="quiet-button small" data-toggle>${p.disabled ? "Enable" : "Disable"}</button><button class="quiet-button small ad-danger" data-delete>Delete</button></td></tr>`).join("")
      || '<tr><td colspan="9" class="ad-muted">No access passwords yet.</td></tr>'}</tbody>`;
  for (const row of $$("#ad-passwords tr[data-id]")) {
    const id = row.dataset.id;
    const update = (body) => call(`/admin/api/passwords/${id}`, { method: "POST", body: JSON.stringify(body) }).then(loadSignin).catch((e) => alert(e.message));
    $("[data-toggle]", row).addEventListener("click", () => update({ disabled: $("[data-toggle]", row).textContent === "Disable" }));
    $("[data-expires]", row).addEventListener("change", (event) => update({ expires: event.target.value || null }));
    $("[data-delete]", row).addEventListener("click", () => {
      if (!confirm("Delete this access password? Everyone signed in with it is signed out.")) return;
      call(`/admin/api/passwords/${id}`, { method: "DELETE" }).then(loadSignin).catch((e) => alert(e.message));
    });
  }
}

function renderSessions(sessions, own) {
  $("#ad-sessions").innerHTML = `<thead><tr><th>Who</th><th>How</th><th>From</th><th>Browser</th><th>Signed in</th><th>Last used</th><th>Until</th><th></th></tr></thead><tbody>
    ${sessions.map((s) => `<tr><td><b>${esc(s.user)}</b>${s.id === own ? " <small>(you)</small>" : ""}</td>
      <td>${s.method === "password" ? `access password${s.password_label ? ` · ${esc(s.password_label)}` : ""}` : `${esc(SERVER)} account`}${s.remember ? " · kept" : ""}</td>
      <td>${esc(s.ip)}</td><td>${esc(browser(s.agent))}</td><td>${when(s.created)}</td><td>${when(s.last_seen)}</td><td>${day(s.expires)}</td>
      <td>${s.id === own ? "" : `<button class="quiet-button small ad-danger" data-session="${s.id}">Sign out</button>`}</td></tr>`).join("")}</tbody>`;
  for (const button of $$("[data-session]")) button.addEventListener("click", () =>
    call(`/admin/api/sessions/${button.dataset.session}`, { method: "DELETE" }).then(loadSignin).catch((e) => alert(e.message)));
}

function renderLog(log) {
  $("#ad-log").innerHTML = `<thead><tr><th>Time</th><th>From</th><th>Who</th><th>How</th><th>Result</th></tr></thead><tbody>
    ${log.map((l) => `<tr><td>${when(l.time)}</td><td>${esc(l.ip)}</td><td>${esc(l.user || "–")}</td><td>${l.method === "password" ? "access password" : `${esc(SERVER)} account`}</td>
      <td>${l.ok ? '<span class="ad-state active">signed in</span>' : `<span class="ad-state failed">failed</span> <small>${esc(l.detail)}</small>`}</td></tr>`).join("")}</tbody>`;
}

function settingsFields(container, values, help) {
  container.innerHTML = Object.entries(values).map(([key, value]) => {
    const [label, note] = help[key] || [key, ""];
    const control = typeof value === "boolean" ? `<input type="checkbox" name="${key}" ${value ? "checked" : ""}>`
      : Array.isArray(value) ? `<textarea name="${key}" rows="2" spellcheck="false">${esc(value.join("\n"))}</textarea>`
        : `<input type="number" name="${key}" value="${value}" min="0" step="any">`;
    return `<label class="ad-setting"><span>${esc(label)}<small>${esc(note)}</small></span>${control}</label>`;
  }).join("");
}

function settingsValues(container) {
  const changes = {};
  for (const field of $$("[name]", container)) {
    if (field.type === "checkbox") changes[field.name] = field.checked;
    else if (field.tagName === "TEXTAREA") changes[field.name] = field.value.split(/[\s,]+/).filter(Boolean);
    else changes[field.name] = Number(field.value);
  }
  return changes;
}

function renderSettings({ disabledAccounts, ...settings }) {  // the disabled accounts have their own card
  settingsFields($("#ad-settings-fields"), settings, SIGNIN_HELP);
}

// ---------------------------------------------------------------- GREAT

const GREAT_HELP = {
  minIntervalSeconds: ["Minimum interval between analyses from one client (s)", "GREAT asked for 60 s; rGREAT also waits request_interval (60 s) unless told 0"],
  maxJobsPerHour: ["Analyses per client per hour", "0 = no limit"],
  maxConcurrentJobs: ["Analyses running at once", "each runs in its own worker process"],
  maxWaitSeconds: ["Queue wait before refusing (s)", "then HTTP 429 with Retry-After"],
  maxRegions: ["Test regions per analysis", "GREAT: 500,000"],
  maxBackgroundRegions: ["Background regions", "GREAT: 1,000,000"],
  maxUploadMB: ["File size limit (MB, decompressed)", "GREAT: 50 MB"],
  jobRetentionDays: ["Keep results (days)", "older ones are deleted every 10 minutes; GREAT: 1 day"],
  maxStorageMB: ["Storage limit for results (MB)", "above it the oldest analyses go; 0 = no limit"],
  exportTermLimit: ["Terms per ontology in batch exports", "0 = all; GREAT returned the top 500"],
  allowRemoteURLs: ["Fetch requestURL / URL inputs", "public addresses only"],
  apiEnabled: ["GREAT's programming interfaces (rGREAT, greatStart.php)", "open without signing in; they never read server files"],
  exemptClients: ["Clients never rate limited", "IP addresses, one per line"],
  blockedClients: ["Blocked clients", "IP addresses, one per line"],
};
let greatDefaults = {};

const bytes = (b) => (b >= 1073741824 ? `${number(b / 1073741824)} GB` : b >= 1048576 ? `${number(b / 1048576)} MB` : `${number(Math.round(b / 1024))} kB`);

async function loadGreat() {
  try {
    const data = await call("/great/api/settings");
    greatDefaults = data.defaults;
    settingsFields($("#gr-fields"), data.settings, GREAT_HELP);
  } catch (error) {
    $("#gr-fields").innerHTML = `<p class="ad-danger">GREAT is not reachable: ${esc(error.message)}</p>`;
    return;
  }
  await Promise.all([loadStoredJobs(), loadGreatStatus()]);
}

async function loadStoredJobs() {
  const data = await call("/great/api/admin/jobs");
  const limit = data.maxStorageMB ? ` of the ${number(data.maxStorageMB)} MB limit` : " (no storage limit)";
  $("#gr-store-summary").textContent = `${number(data.jobs.length)} analyses, ${bytes(data.totalBytes)}${limit}; results are kept ${data.retentionDays} days. Running analyses are never deleted.`;
  const shown = data.jobs.slice(0, 500);
  $("#gr-store-jobs").innerHTML = `<thead><tr><th><input type="checkbox" id="gr-store-all" aria-label="Select all"></th><th>Analysis</th><th>Workspace</th><th>Assembly</th><th class="num">Regions</th><th class="num">Size</th><th class="num">Age (days)</th><th>From</th></tr></thead><tbody>
    ${shown.map((job) => `<tr><td><input type="checkbox" data-job="${job.id}" ${job.running ? "disabled" : ""}></td>
      <td><a href="/great/#job=${job.id}" target="_blank" rel="noopener">${esc(job.name || job.id)}</a> <small>${job.id}</small></td>
      <td>${esc(job.ownerName || (job.owner ? job.owner : `API · ${job.client}`))}</td><td>${esc(job.assembly)}</td>
      <td class="num">${number(job.regions)}</td><td class="num">${bytes(job.bytes)}</td><td class="num">${number(job.ageDays)}</td>
      <td>${esc(job.running ? "running" : job.source)}</td></tr>`).join("") || '<tr><td colspan="8" class="ad-muted">No stored analyses.</td></tr>'}</tbody>`;
  const update = () => { $("#gr-store-selected").disabled = !$$("[data-job]:checked").length; };
  for (const box of $$("[data-job]")) box.addEventListener("change", update);
  $("#gr-store-all")?.addEventListener("change", (event) => { for (const box of $$("[data-job]:not(:disabled)")) box.checked = event.target.checked; update(); });
  update();
}

async function loadGreatStatus() {
  const s = await call("/great/api/admin");
  const table = (items, columns) => (items.length ? `<div class="ad-table-wrap"><table class="ad-table"><thead><tr>${columns.map(([c]) => `<th>${c}</th>`).join("")}</tr></thead><tbody>${items.map((i) => `<tr>${columns.map(([, get]) => `<td>${esc(get(i))}</td>`).join("")}</tr>`).join("")}</tbody></table></div>` : '<p class="ad-muted">none</p>');
  $("#gr-status").innerHTML = `<p class="ad-muted">${number(s.storedJobs)} stored analyses (${bytes(s.storedBytes)}) in <code>${esc(s.jobsDir)}</code>${s.lastCleanup ? ` · last cleanup ${when(s.lastCleanup.time)} (${esc(s.lastCleanup.reason)}): ${number(s.lastCleanup.removed)} deleted, ${bytes(s.lastCleanup.freedBytes)}` : ""}${s.nextCleanup ? ` · next automatic cleanup ${new Date(s.nextCleanup * 1000).toLocaleTimeString()}` : ""}</p>
    <p class="ad-muted">${s.workers.length} worker process${s.workers.length === 1 ? "" : "es"} (${s.workers.map((w) => `${w.busy ? "busy" : "idle"}${w.assemblies.length ? ` ${w.assemblies.join("/")}` : ""}`).join(", ") || "none yet"}) · data <code>${esc(s.dataDir)}</code></p>
    <h3>Running</h3>${table(s.running, [["Job", (r) => r.id], ["Client", (r) => r.client], ["Assembly", (r) => r.assembly], ["Regions", (r) => number(r.regions)], ["From", (r) => r.source], ["Seconds", (r) => r.seconds]])}
    <h3>Waiting</h3>${table(s.waiting, [["Client", (r) => r.client], ["Waiting (s)", (r) => r.seconds]])}
    <h3>Clients in the last hour</h3>${table(s.clientsLastHour, [["Client", (r) => r.client], ["Analyses", (r) => r.jobs]])}
    <h3>Recent</h3>${table(s.recent.slice(0, 20), [["Job", (r) => r.id], ["Client", (r) => r.client], ["Assembly", (r) => r.assembly], ["Regions", (r) => number(r.regions)], ["From", (r) => r.source], ["Seconds", (r) => r.seconds]])}`;
}

async function cleanup(action) {
  const body = { action };
  let question;
  if (action === "olderThan") { body.days = Number($("#gr-store-days").value); question = `Delete every GREAT analysis older than ${body.days} days?`; }
  if (action === "jobs") { body.jobs = $$("[data-job]:checked").map((b) => b.dataset.job); question = `Delete the ${body.jobs.length} selected analyses?`; }
  if (action === "all") question = "Delete ALL stored GREAT analyses (except running ones)? Their links stop working.";
  if (question && !confirm(question)) return;
  try {
    const result = await call("/great/api/admin/cleanup", { method: "POST", body: JSON.stringify(body) });
    $("#gr-store-message").textContent = `${number(result.removed)} deleted, ${bytes(result.freedBytes)} freed`;
    await Promise.all([loadStoredJobs(), loadGreatStatus()]);
  } catch (error) { $("#gr-store-message").textContent = error.message; }
}

// ---------------------------------------------------------------- logs

const ACTIONS = { clear: "Clear", keep7: "Keep the last 7 days", keep30: "Keep the last 30 days", delete: "Delete", history: "Clear" };
const size = (n) => (n === undefined || n === null ? "" : bytes(n));

async function loadLogs() {
  const { logs } = await call("/admin/api/logs");
  // the servers' load history is kept by Omics Workbench, in memory
  const wb = await call("/workbench/api/servers/details").catch(() => null);
  if (wb) {
    const samples = wb.servers.reduce((n, s) => n + (s.history?.length || 0), 0);
    const first = Math.min(...wb.servers.map((s) => s.history?.[0]?.[0] ?? Infinity));
    logs.splice(logs.length - 1, 0, { id: "monitor", name: "Servers' load history", path: "Omics Workbench (memory)",
      detail: "The load samples behind the Servers tab's graphs: every 20 s per server, two hours at most, never written to disk.",
      entries: samples, oldest: Number.isFinite(first) ? first : null, actions: samples ? ["history"] : [] });
  }
  renderLogs(logs);
}

function renderLogs(logs) {
  $("#lg-table").innerHTML = `<thead><tr><th>Log</th><th>Where</th><th class="num">Size</th><th class="num">Entries</th><th>Since</th><th></th></tr></thead><tbody>
    ${logs.map((l) => `<tr data-id="${esc(l.id)}"><td><b>${esc(l.name)}</b><div class="ad-muted">${esc(l.detail)}</div>
      ${l.command ? `<div class="ad-muted">On ${esc(SERVER)}: <code>${esc(l.command)}</code></div>` : ""}</td>
      <td><code>${esc(l.path)}</code></td><td class="num">${size(l.size)}</td><td class="num">${l.entries === undefined ? "" : number(l.entries)}</td>
      <td>${l.oldest ? day(l.oldest) : "–"}</td>
      <td>${(l.actions || []).map((a) => `<button class="quiet-button small${a.startsWith("keep") ? "" : " ad-danger"}" data-action="${a}">${ACTIONS[a]}</button>`).join("")}</td></tr>`).join("")}</tbody>`;
  for (const button of $$("#lg-table [data-action]")) {
    button.addEventListener("click", async () => {
      const row = button.closest("tr");
      const name = row.querySelector("b").textContent;
      if (!confirm(`${ACTIONS[button.dataset.action]}: ${name}? This cannot be undone.`)) return;
      try {
        const result = row.dataset.id === "monitor"
          ? await call("/workbench/api/servers/history", { method: "POST", body: "{}" })
          : await call(`/admin/api/logs/${row.dataset.id}/${button.dataset.action}`, { method: "POST", body: "{}" });
        $("#lg-message").textContent = `${name}: ${result.freed !== undefined ? `${size(result.freed)} freed` : `${number(result.removed)} entries removed`}.`;
        await loadLogs();
      } catch (error) { $("#lg-message").textContent = error.message; }
    });
  }
}

// ---------------------------------------------------------------- start

// Servers and Workbench (admin-servers.mjs): Omics Workbench's API
const tabLoaders = {};
initServers({ onSelect: (name, load) => { tabLoaders[name] = load; } });

function selectTab(name) {
  for (const tab of $$("[data-tab]")) tab.setAttribute("aria-selected", String(tab.dataset.tab === name));
  for (const panel of $$("[data-panel]")) panel.hidden = panel.dataset.panel !== name;
  if (name === "great") void loadGreat();
  if (name === "logs") void loadLogs().catch((error) => { $("#lg-message").textContent = error.message; });
  tabLoaders[name]?.();
  history.replaceState(null, "", `#${name}`);
}

$("#ad-new-password").addEventListener("submit", async (event) => {
  event.preventDefault();
  const form = new FormData(event.target);
  try {
    const result = await call("/admin/api/passwords", { method: "POST", body: JSON.stringify(Object.fromEntries(form)) });
    $("#ad-created").hidden = false;
    $("#ad-created").innerHTML = `Access password for <b>${esc(form.get("label"))}</b>: <code>${esc(result.password)}</code> — copy it now; it is stored only as a hash.`;
    event.target.reset();
    await loadSignin();
  } catch (error) { alert(error.message); }
});
$("#ad-accounts-filter").addEventListener("input", () => {
  if (accountsPartial) void loadAccounts();
  else renderAccounts();
});
$("#ad-settings").addEventListener("submit", async (event) => {
  event.preventDefault();
  try {
    const result = await call("/admin/api/settings", { method: "POST", body: JSON.stringify(settingsValues($("#ad-settings-fields"))) });
    renderSettings(result.settings);
    await loadAccounts();  // shows the administrators and the allowed list
    $("#ad-settings-message").textContent = `Saved ${new Date().toLocaleTimeString()}`;
  } catch (error) { $("#ad-settings-message").textContent = error.message; }
});
$("#gr-settings").addEventListener("submit", async (event) => {
  event.preventDefault();
  try {
    const result = await call("/great/api/settings", { method: "POST", body: JSON.stringify(settingsValues($("#gr-fields"))) });
    settingsFields($("#gr-fields"), result.settings, GREAT_HELP);
    $("#gr-message").textContent = `Saved ${new Date().toLocaleTimeString()}`;
  } catch (error) { $("#gr-message").textContent = error.message; }
});
$("#gr-defaults").addEventListener("click", () => settingsFields($("#gr-fields"), greatDefaults, GREAT_HELP));
for (const button of $$("[data-cleanup]")) button.addEventListener("click", () => cleanup(button.dataset.cleanup));
for (const tab of $$("[data-tab]")) tab.addEventListener("click", () => selectTab(tab.dataset.tab));
setInterval(() => { if (!$('[data-panel="great"]').hidden) void loadGreatStatus().catch(() => {}); }, 5000);
await loadSignin().catch((error) => { document.querySelector(".ad-main").insertAdjacentHTML("afterbegin", `<p class="ad-danger">${esc(error.message)}</p>`); });
selectTab(["#great", "#servers", "#workbench", "#logs"].includes(location.hash) ? location.hash.slice(1) : "signin");
