// Omics Workbench pages: API calls, password encryption, the folder picker and the "Where to run" panel.

import { esc, fmtBytes } from '../common';

export { esc, fmtBytes };
export const $ = <T extends HTMLElement = HTMLElement>(sel: string, root: ParentNode = document) => root.querySelector<T>(sel)!;
export const $$ = <T extends HTMLElement = HTMLElement>(sel: string, root: ParentNode = document) => [...root.querySelectorAll<T>(sel)];

export async function wb<T = any>(path: string, body?: unknown, method?: string): Promise<T> {
  const res = await fetch(`/workbench/api/${path}`, {
    method: method ?? (body === undefined ? 'GET' : 'POST'),
    headers: body === undefined ? {} : { 'content-type': 'application/json' },
    body: body === undefined ? undefined : JSON.stringify(body),
  });
  const data = await res.json().catch(() => ({}));
  if (res.status === 401) { location.href = `/auth/login?next=${encodeURIComponent(location.pathname)}`; }
  if (!res.ok) throw new Error((data as { error?: string }).error ?? `Request failed (${res.status})`);
  return data as T;
}

export interface Me { user: string; admin: boolean; method: string; serviceUser: string; wrappers: string; setup: string; download: boolean }
let mePromise: Promise<Me> | null = null;
export const me = () => (mePromise ??= wb<Me>('me'));

// ------------------------------------------------------------------ passwords: RSA PKCS#1 v1.5 with BigInt, as the sign-in page
// (the site may be plain HTTP, where browsers offer no Web Crypto)

interface Key { n: string; e: string; bits: number }
let keyPromise: Promise<Key> | null = null;

function modPow(base: bigint, exponent: bigint, modulus: bigint) {
  let result = 1n;
  base %= modulus;
  while (exponent > 0n) {
    if (exponent & 1n) result = (result * base) % modulus;
    exponent >>= 1n;
    base = (base * base) % modulus;
  }
  return result;
}

/** "rsa:<base64>" of a password, for any field named "password" (the server decrypts it). */
export async function seal(text: string): Promise<string> {
  if (!text) return '';
  const key = await (keyPromise ??= wb<Key>('key'));
  const n = BigInt(`0x${key.n}`), e = BigInt(`0x${key.e}`), size = Math.ceil(key.bits / 8);
  const message = new TextEncoder().encode(text);
  if (message.length > size - 11) throw new Error('The password is too long');
  const padding = new Uint8Array(size - message.length - 3);
  crypto.getRandomValues(padding);
  for (let i = 0; i < padding.length; i++) while (padding[i] === 0) padding[i] = crypto.getRandomValues(new Uint8Array(1))[0];
  const block = new Uint8Array(size);
  block[1] = 2;
  block.set(padding, 2);
  block.set(message, padding.length + 3);
  let hex = '';
  for (const b of block) hex += b.toString(16).padStart(2, '0');
  const cipher = modPow(BigInt(`0x${hex}`), e, n).toString(16).padStart(size * 2, '0');
  let binary = '';
  for (let i = 0; i < cipher.length; i += 2) binary += String.fromCharCode(parseInt(cipher.slice(i, i + 2), 16));
  return `rsa:${btoa(binary)}`;
}

// ------------------------------------------------------------------ small things

export function toast(html: string, ms = 4500) {
  let box = document.querySelector<HTMLElement>('.wb-toast');
  if (!box) { box = document.createElement('div'); box.className = 'wb-toast'; document.body.append(box); }
  box.innerHTML = html;
  box.classList.add('show');
  clearTimeout((box as any)._t);
  (box as any)._t = setTimeout(() => box!.classList.remove('show'), ms);
}

export const fmtRate = (n?: number) => (n == null ? '–' : `${fmtBytes(Math.round(n))}/s`);
export const fmtTime = (s?: number | null) => (s ? new Date(s * 1000).toLocaleString([], { dateStyle: 'medium', timeStyle: 'short' }) : '–');
export const fmtDuration = (sec: number) => {
  if (!isFinite(sec) || sec < 0) return '–';
  const h = Math.floor(sec / 3600), m = Math.floor((sec % 3600) / 60);
  return h ? `${h} h ${m} min` : m ? `${m} min` : `${Math.round(sec)} s`;
};
export const store = {
  get(key: string, fallback = '') { try { return localStorage.getItem(`workbench:${key}`) ?? fallback; } catch { return fallback; } },
  set(key: string, value: string) { try { localStorage.setItem(`workbench:${key}`, value); } catch { /* storage disabled */ } },
};

export const STATE_CHIP: Record<string, string> = {
  starting: 'chip--accent', running: 'chip--accent', cancelling: 'chip--warn', done: 'chip--ok', failed: 'chip--bad', cancelled: 'chip--warn',
};
export const stateChip = (s: string) => `<span class="chip ${STATE_CHIP[s] ?? ''}">${esc(s === 'done' ? 'finished' : s)}</span>`;

// ------------------------------------------------------------------ folder picker

interface Place { path: string; kind: 'home' | 'nfs' | 'network' | 'disk'; total?: number | null; free?: number | null }
interface Listing {
  path: string; parent: string | null; entries: { name: string; dir: boolean; size: number | null }[]; writable: boolean; truncated: boolean;
  error?: string; places?: Place[]; serverName: string; account: string;
  /** without an account on this server: only folders that are open to everyone, no file names */
  open?: boolean;
}

const placeLabel = (p: Place) => (p.kind === 'home' ? 'Home' : p.kind === 'nfs' ? '/nfs' : p.kind === 'disk' ? p.path : p.path.split('/').pop()!);
const placeTitle = (p: Place) => p.path + (p.kind === 'home' || p.kind === 'nfs' ? '' : p.total ? ` · ${fmtBytes(p.free)} free of ${fmtBytes(p.total)}` : ' · no answer: this storage may be down');
/** Names a text field (or a job's script) cannot hold: line breaks and other control characters, bytes that are not UTF-8. */
const unusable = (path: string) => /[\u0000-\u001f\u007f]/.test(path) || /[\ud800-\udfff]/u.test(path);

/** A dialog to choose a folder (or a file with files: true) on the server chosen in the page's RunPanel (run), as the
 *  account given there; without an account, the folders that are open to everyone. start '': the account's home (or the
 *  open storages). Resolves with the path or null. */
export function pickPath(start: string, options: { files?: boolean; title?: string; filter?: RegExp; run?: RunPanel } = {}): Promise<string | null> {
  return new Promise((resolve) => {
    const what = options.files ? 'file' : 'folder', { run } = options;
    const dlg = document.createElement('dialog');
    dlg.className = 'wb-dialog wb-picker';
    dlg.innerHTML = `<form method="dialog" class="wb-picker__body">
      <header><h3>${esc(options.title ?? `Choose a ${what}`)}<span data-on></span></h3><button class="icon-btn ghost sm" value="cancel" aria-label="Close">✕</button></header>
      <div class="wb-picker__places" data-places hidden></div>
      <div class="wb-picker__bar"><button type="button" class="icon-btn sm" data-up title="Parent folder"><svg class="icon"><use href="#i-up"/></svg></button>
        <input class="input mono" data-path spellcheck="false" aria-label="Path" /><button type="button" class="btn btn--light btn--sm" data-go>Go</button></div>
      <ul class="files" data-list aria-live="polite"></ul>
      <footer><span class="muted small" data-note></span><span class="spacer"></span>
        <button class="btn btn--quiet" value="cancel">Cancel</button>
        <button type="button" class="btn btn--primary" data-choose disabled>Choose ${options.files ? 'file' : 'this folder'}</button></footer>
    </form>`;
    document.body.append(dlg);
    let listing: Listing | null = null, picked = '', entries: Listing['entries'] = [], places: Place[] | null = null;
    let shown = '', asked = 0, up: string | null = null;
    const pathInput = $<HTMLInputElement>('[data-path]', dlg), list = $('[data-list]', dlg), note = $('[data-note]', dlg);
    const choose = $<HTMLButtonElement>('[data-choose]', dlg);

    function problem(text: string, login = false) {
      list.innerHTML = `<li class="wb-picker__problem"><span class="err">${esc(text)}</span>${login && run ? '<button type="button" class="btn btn--light btn--sm" data-login>Account and password…</button>' : ''}</li>`;
    }
    function renderPlaces() {
      const box = $('[data-places]', dlg);
      box.hidden = !places?.length;
      box.innerHTML = (places ?? []).map((p, i) => `<button type="button" class="chip ${p.kind !== 'home' && p.kind !== 'nfs' && !p.total ? 'chip--warn' : ''}" data-place="${i}" title="${esc(placeTitle(p))}">${esc(placeLabel(p))}</button>`).join('');
    }
    /** Show a folder; false when it could not be read. Only the answer to the last request is shown. */
    async function go(path: string): Promise<boolean> {
      const mine = ++asked;
      listing = null; picked = ''; up = path.replace(/\/+[^/]*\/*$/, '') || '/';
      choose.disabled = true;
      note.textContent = '';
      pathInput.value = shown = path;
      list.innerHTML = '<li class="muted pad">Loading…</li>';
      try {
        const where = run ? await run.where() : null;
        if (mine !== asked) return false;
        if (where) $('[data-on]', dlg).innerHTML = ` on ${esc(where.name)}${where.account ? ` <small class="muted">as ${esc(where.account)}</small>` : ''}`;
        if (where?.problem) { problem(where.problem, true); return false; }
        if (where?.open && options.files) { problem(`Files on ${where.name} are shown as your account there: give its name and password first`, true); return false; }
        const r = await wb<Listing>('browse', { path, files: !!options.files, places: !places, server: where?.server, account: where?.account, password: where?.password });
        if (mine !== asked) return false;
        if (r.places) { places = r.places; renderPlaces(); }
        $('[data-on]', dlg).innerHTML = ` on ${esc(r.serverName)} <small class="muted">${r.open ? 'folders open to everyone' : `as ${esc(r.account)}`}</small>`;
        if (r.error) { problem(r.error, r.open); return false; }
        listing = r;
      } catch (err) {
        if (mine === asked) problem((err as Error).message, true);
        return false;
      }
      up = listing.parent;
      pathInput.value = listing.path;
      shown = pathInput.value;  // a text field drops line breaks
      choose.disabled = !!options.files || !listing.path;  // no path: the list of the open storages
      note.textContent = [listing.truncated ? `Only the first ${listing.entries.length.toLocaleString()} entries are shown: type the path to go further` : '',
        !listing.path ? `Without an account: ${listing.serverName}'s shared storages` : options.files ? '' : listing.writable ? (listing.open ? 'Everyone can write here' : `${listing.account} can probably write here`) : listing.open ? 'Not writable by everyone' : ''].filter(Boolean).join(' · ');
      entries = listing.entries.filter((e) => e.dir || !options.filter || options.filter.test(e.name));
      list.innerHTML = entries.map((e, i) => `<li class="file ${e.dir ? 'file--dir' : ''}" data-i="${i}">
        <svg class="icon file__icon"><use href="#i-${e.dir ? 'folder' : 'file'}"/></svg><span class="file__name">${esc(e.name)}</span>
        <span class="file__meta">${e.dir || e.size == null ? '' : fmtBytes(e.size)}</span></li>`).join('') || `<li class="muted pad">${listing.entries.length ? 'No matching files here' : options.files ? 'Empty folder' : 'No folders in here'}</li>`;
      list.scrollTop = 0;
      return true;
    }
    list.addEventListener('click', (ev) => {
      const t = ev.target as HTMLElement;
      if (t.closest('[data-login]')) { dlg.close('cancel'); run?.askLogin(); return; }
      const li = t.closest<HTMLElement>('li[data-i]');
      if (!li || !listing) return;
      const e = entries[+li.dataset.i!], full = `${listing.path.replace(/\/$/, '')}/${e.name}`;
      if (e.dir) { go(full); return; }
      picked = full;
      choose.disabled = false;
      $$('li', list).forEach((x) => x.classList.toggle('sel', x === li));
    });
    $('[data-places]', dlg).addEventListener('click', (ev) => {
      const b = (ev.target as HTMLElement).closest<HTMLElement>('[data-place]');
      if (b) go(places![+b.dataset.place!].path);
    });
    $('[data-up]', dlg).onclick = () => { if (up != null) go(up); };
    $('[data-go]', dlg).onclick = () => go(pathInput.value.trim());
    pathInput.onkeydown = (ev) => { if (ev.key === 'Enter') { ev.preventDefault(); go(pathInput.value.trim()); } };
    choose.onclick = async () => {
      if (!options.files && pathInput.value !== shown && !await go(pathInput.value.trim())) return;  // typed, not opened yet
      const value = options.files ? picked : listing?.path;
      if (!value) return;
      if (unusable(value)) { note.textContent = `This ${what}'s name has a line break or characters that are not UTF-8: rename it, or choose another`; return; }
      dlg.close('ok');
      resolve(value);
    };
    dlg.addEventListener('close', () => { asked++; if (dlg.returnValue !== 'ok') resolve(null); dlg.remove(); });
    dlg.showModal();
    go(start);
  });
}

/** A text field with a Browse button. */
export function pathField(name: string, label: string, value = '', options: { files?: boolean; placeholder?: string; hint?: string; filter?: RegExp } = {}) {
  return `<label class="wb-field wb-field--path"><span>${esc(label)}</span>
    <span class="wb-path"><input class="input mono" name="${esc(name)}" value="${esc(value)}" placeholder="${esc(options.placeholder ?? '/nfs/…')}" spellcheck="false" />
    <button type="button" class="btn btn--light btn--sm" data-browse="${esc(name)}" data-files="${options.files ? 1 : 0}">Browse…</button></span>
    ${options.hint ? `<small class="muted">${options.hint}</small>` : ''}</label>`;
}

/** The Browse buttons of the page's path fields. run: the page's RunPanel, whose server's folders are shown (the last
 *  folder is remembered per server); without it, THOR's. */
export function bindBrowse(root: HTMLElement, filters: Record<string, RegExp> = {}, run?: RunPanel) {
  root.addEventListener('click', async (ev) => {
    const b = (ev.target as HTMLElement).closest<HTMLElement>('[data-browse]');
    if (!b) return;
    const input = root.querySelector<HTMLInputElement>(`[name="${b.dataset.browse}"]`)!;
    const files = b.dataset.files === '1';
    await run?.ready;
    const server = run?.selected ?? '', here = !run || run.isDefault;
    const key = here ? 'lastFolder' : `lastFolder:${server}`;
    const start = input.value.trim() ? (files ? input.value.replace(/\/[^/]*$/, '') : input.value.trim()) : store.get(key, here ? '/nfs' : '');
    const value = await pickPath(start, { files, filter: filters[b.dataset.browse!], run });
    if (value) {
      input.value = value;
      store.set(key, files ? value.replace(/\/[^/]*$/, '') : value);
      input.dispatchEvent(new Event('change', { bubbles: true }));
    }
  });
}

// ------------------------------------------------------------------ servers

export interface ServerRow {
  id: string; name: string; host: string; state: string; default: boolean; enabled: boolean; ncpu?: number; cpu?: number; iowait?: number;
  load?: number[]; mem_total?: number; mem_available?: number; disk_read?: number; disk_write?: number; net_rx?: number; net_tx?: number;
  users?: number; gpus?: number; gpu?: number | null; free_cores?: number; error?: string; time?: number;
}

export const loadServers = () => wb<{ servers: ServerRow[]; interval: number }>('servers');

const bar = (pct: number, label: string) => {
  const p = Math.max(0, Math.min(100, pct || 0));
  return `<span class="wb-bar ${p > 85 ? 'hot' : p > 60 ? 'warm' : ''}" title="${esc(label)}"><i style="width:${p}%"></i></span>`;
};

export function serverCard(s: ServerRow, selected = false) {
  const mem = s.mem_total ? 100 * (1 - (s.mem_available ?? 0) / s.mem_total) : 0;
  const online = s.state === 'online';
  return `<button type="button" class="wb-server ${selected ? 'sel' : ''} ${online ? '' : 'off'}" data-server="${esc(s.id)}" ${s.enabled ? '' : 'disabled'}>
    <span class="wb-server__head"><b>${esc(s.name)}</b><span class="chip ${online ? 'chip--ok' : s.state === 'offline' ? 'chip--bad' : ''}">${esc(s.state)}</span></span>
    ${online ? `<span class="wb-server__row"><span>CPU</span>${bar(s.cpu!, `${s.cpu}% busy`)}<span class="mono">${Math.round(s.cpu!)}%</span></span>
      <span class="wb-server__row"><span>Memory</span>${bar(mem, `${fmtBytes(s.mem_available)} free`)}<span class="mono">${Math.round(mem)}%</span></span>
      <span class="wb-server__facts muted small">${s.ncpu} cores · load ${s.load![0].toFixed(1)} · ~${s.free_cores} free · ${fmtBytes(s.mem_available)} free${s.gpus ? ` · ${s.gpus} GPU${s.gpu != null ? ` ${s.gpu.toFixed(0)}% busy` : ''}` : ''} · ${s.users} logged in</span>`
      : `<span class="muted small">${esc(s.error ?? (s.state === 'unknown' ? 'checking…' : 'not monitored'))}</span>`}
  </button>`;
}

export interface RunChoice { server: string; account: string; password: string; email: string; setup: string }

/** Where the folder picker looks, and as whom (password sealed); open: without an account, only what is open to
 *  everyone there; problem: why it cannot yet. */
export interface Where { server: string; name: string; account: string; password: string; open: boolean; problem?: string }

/** title, intro (HTML): the panel's head. key: where the choice of the server is remembered (default: shared by the
 *  pipelines). shared: a shared folder needs no account (downloads). */
export interface RunOptions { title?: string; intro?: string; key?: string; shared?: boolean }

/** "Where to run": server cards with their load, the account and its password, environment lines, e-mail. */
export class RunPanel {
  el: HTMLElement;
  /** where showChecks writes: the page may move it */
  checks: HTMLElement;
  selected = '';
  /** resolves once the servers have been loaded and one is selected (or loading failed) */
  ready: Promise<void>;
  /** called with the first selection and with every change of the server */
  onServer?: (server: ServerRow) => void;
  /** called when it is known whether the person may need no account (downloads into shared folders) */
  onGuest?: (guest: boolean) => void;
  private timer = 0;
  private shown = '';
  private servers: ServerRow[] = [];
  private admin = false;
  constructor(container: HTMLElement, private what = 'job', private options: RunOptions = {}) {
    this.el = container;
    container.classList.add('wb-run');
    container.innerHTML = `<h3>${options.title ?? 'Where to run'}</h3>
      <p class="muted small">${options.intro ?? 'Most paths under <span class="mono">/nfs</span> are the same on every server, but not every server reaches every storage: Browse shows the chosen server\'s folders, and the check below verifies the paths from it.'}</p>
      <div class="wb-servers" data-servers><span class="muted">Loading servers…</span></div>
      <p class="small" data-accountnote hidden></p>
      <div class="wb-grid3">
        <label class="wb-field"><span>Account on <b data-sname>the server</b></span><input class="input" name="account" autocomplete="off" spellcheck="false" placeholder="your account" /></label>
        <label class="wb-field"><span>Password</span><input class="input" name="password" type="password" autocomplete="new-password" placeholder="kept in memory while the ${esc(what)} runs" /></label>
        <label class="wb-field"><span>E-mail when it ends <small class="muted">(optional)</small></span><input class="input" name="email" type="email" placeholder="you@stanford.edu" /></label>
      </div>
      <p class="muted small" data-keynote hidden></p>
      <details class="wb-adv"><summary>Environment lines</summary>
        <p class="muted small">Run before the ${esc(what)}, after the account's own <span class="mono">~/.bashrc</span> (e.g. <span class="mono">conda activate atac</span>, <span class="mono">module load …</span>).</p>
        <textarea class="input mono" name="setup" rows="3" spellcheck="false"></textarea></details>
      <div class="wb-checks" data-checks hidden></div>`;
    this.checks = $('[data-checks]', container);
    const email = $<HTMLInputElement>('[name=email]', container);
    email.value = store.get('email');
    email.onchange = () => store.set('email', email.value.trim());
    $<HTMLTextAreaElement>('[name=setup]', container).value = store.get('setup');
    $<HTMLTextAreaElement>('[name=setup]', container).onchange = (e) => store.set('setup', (e.target as HTMLTextAreaElement).value);
    const account = $<HTMLInputElement>('[name=account]', container);
    account.onchange = () => store.set(`account:${this.selected}`, account.value.trim());
    $('[data-servers]', container).addEventListener('click', (ev) => {
      const b = (ev.target as HTMLElement).closest<HTMLElement>('[data-server]');
      if (b) this.select(b.dataset.server!);
    });
    const who = me().then((m) => {
      this.admin = m.admin;
      const note = $('[data-keynote]', container);
      note.hidden = !m.admin;
      note.innerHTML = `As an administrator you may leave account and password empty: the ${esc(what)} then runs in the server's own account (Admin → Servers) with this service's SSH key.`;
      this.accountNote();
    }).catch(() => undefined);
    this.ready = Promise.all([this.refresh(), who]).then(() => undefined);
    this.timer = window.setInterval(() => this.refresh(), 20000);
  }
  private get row() { return this.servers.find((s) => s.id === this.selected); }
  /** Whether the default server (THOR) is chosen. */
  get isDefault() { return !!this.row?.default; }
  get serverName() { return this.row?.name ?? this.selected; }
  async refresh() {
    try {
      const { servers } = await loadServers();
      this.servers = servers;
      const fallback = servers.find((s) => s.default)?.id || servers[0]?.id || '';
      const known = (id: string) => servers.some((s) => s.id === id);
      const last = store.get(this.options.key ?? 'server');
      // the server chosen last time, unless it has left the list (Admin → Servers)
      if (!known(this.selected)) this.selected = known(last) ? last : fallback;
      $('[data-servers]', this.el).innerHTML = servers.map((s) => serverCard(s, s.id === this.selected)).join('');
      this.select(this.selected, false);
    } catch (err) { $('[data-servers]', this.el).innerHTML = `<span class="err">${esc((err as Error).message)}</span>`; }
  }
  select(id: string, remember = true) {
    this.selected = id;
    if (remember) store.set(this.options.key ?? 'server', id);
    $$('[data-server]', this.el).forEach((b) => b.classList.toggle('sel', b.dataset.server === id));
    if (id === this.shown || !this.row) return;
    const account = $<HTMLInputElement>('[name=account]', this.el), password = $<HTMLInputElement>('[name=password]', this.el);
    if (this.shown || !account.value) account.value = store.get(`account:${id}`);
    if (this.shown) password.value = '';
    this.shown = id;
    $('[data-sname]', this.el).textContent = this.serverName;
    this.checks.hidden = true;  // the last check was another server's
    this.accountNote();
    this.onServer?.(this.row);
  }
  /** Who the job runs as, for people who are not administrators. */
  private accountNote() {
    const note = $('[data-accountnote]', this.el), name = esc(this.serverName);
    note.hidden = this.admin || !this.row || (this.isDefault && !this.options.shared);
    this.onGuest?.(!this.admin && !!this.row);
    note.innerHTML = this.isDefault ? `Into a shared folder under <span class="mono">/nfs</span> (writable by everyone) ${name} needs no account: Omics Studio
      downloads there itself and the files are writable by everyone, like the folder. Into your home folder, give your ${name} account and password (environment lines run only then).`
      : this.options.shared ? `Into a new folder on one of ${name}'s shared storages (writable by everyone) it needs no account: leave both fields empty. The server's own
        account downloads, and the files are writable by everyone. For any other folder, give your ${name} account and password (environment lines run only then).`
      : `On ${name} the ${esc(this.what)} runs in your account, and Browse shows what it can see: give its name and password.`;
  }
  async where(): Promise<Where> {
    await this.ready;
    const { server, account, password } = await this.choice();
    const guest = !password && !this.admin;
    const problem = password && !account ? `Give the account name for the password on ${this.serverName}`
      : guest && account && !this.isDefault ? `Give the password of ${account} on ${this.serverName}, or clear the account to see the folders that are open to everyone` : undefined;
    return { server, name: this.serverName, account, password, open: guest && (!account || this.isDefault), problem };
  }
  /** Bring the person to the account and password fields. */
  askLogin() {
    const account = $<HTMLInputElement>('[name=account]', this.el);
    const field = account.value.trim() ? $<HTMLInputElement>('[name=password]', this.el) : account;
    field.scrollIntoView({ block: 'center' });
    field.focus();
  }
  async choice(): Promise<RunChoice> {
    const v = (n: string) => $<HTMLInputElement>(`[name=${n}]`, this.el).value.trim();
    if (!this.selected) throw new Error('Choose a server');
    return { server: this.selected, account: v('account'), password: await seal($<HTMLInputElement>('[name=password]', this.el).value),
      email: v('email'), setup: $<HTMLTextAreaElement>('[name=setup]', this.el).value };
  }
  showChecks(r: { as: string; results: { what: string; path: string; ok: boolean; detail: string }[]; ok: boolean }) {
    const box = this.checks;
    box.hidden = false;
    const bad = r.results.filter((x) => !x.ok);
    box.innerHTML = `<p><b>${r.ok ? '✓ Ready' : '✕ Problems'}</b> — checked as <span class="mono">${esc(r.as)}</span>${bad.length ? `: ${bad.length} of ${r.results.length} did not pass` : `: ${r.results.length} paths and programs found`}</p>
      <ul class="wb-checklist">${[...bad, ...r.results.filter((x) => x.ok)].map((x) => `<li class="${x.ok ? 'ok' : 'bad'}"><span>${x.ok ? '✓' : '✕'}</span><b>${esc(x.what)}</b>
        <span class="mono">${esc(x.path)}</span><span class="muted">${esc(x.detail)}</span></li>`).join('')}</ul>`;
    box.classList.toggle('bad', !r.ok);
  }
  destroy() { clearInterval(this.timer); }
}

/** A dialog showing a script. */
export function showScript(text: string, title = 'Job script') {
  const dlg = document.createElement('dialog');
  dlg.className = 'wb-dialog';
  dlg.innerHTML = `<form method="dialog"><header><h3>${esc(title)}</h3><button class="icon-btn ghost sm" aria-label="Close">✕</button></header>
    <pre class="wb-log wb-script">${esc(text)}</pre><footer><span class="muted small">Runs under <span class="mono">bash -Eeuo pipefail</span> in the job's folder wrapper.</span><span class="spacer"></span><button class="btn btn--light">Close</button></footer></form>`;
  document.body.append(dlg);
  dlg.addEventListener('close', () => dlg.remove());
  dlg.showModal();
}
