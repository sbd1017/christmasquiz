// Shared by every page: API calls, live updates, small DOM helpers.

export const base = document.querySelector('meta[name="quiz-base"]').content;
const csrfMeta = document.querySelector('meta[name="csrf-token"]');
const csrf = csrfMeta ? csrfMeta.content : '';

export class ApiError extends Error {
  constructor(status, message) {
    super(message);
    this.status = status;
  }
}

export async function api(path, { method = 'GET', body, file, signal } = {}) {
  const headers = { Accept: 'application/json' };
  if (body !== undefined) headers['Content-Type'] = 'application/json';
  if (file) {
    headers['Content-Type'] = 'application/octet-stream';
    headers['X-File-Name'] = encodeURIComponent(file.name.slice(0, 120));
  }
  if (method !== 'GET') headers['X-CSRF-Token'] = csrf;
  let res;
  try {
    res = await fetch(base + path, {
      method, headers, signal, credentials: 'same-origin', cache: 'no-store',
      body: file || (body === undefined ? undefined : JSON.stringify(body)),
    });
  } catch (err) {
    if (err.name === 'AbortError') throw err;
    throw new ApiError(0, 'No connection');
  }
  let data = null;
  try { data = await res.json(); } catch { /* not JSON */ }
  if (!res.ok) {
    let message = data && data.error;
    if (Array.isArray(data && data.detail)) message = data.detail.map(d => d.msg).join('; ');
    throw new ApiError(res.status, typeof message === 'string' ? message : `Request failed (${res.status})`);
  }
  return data;
}

export const post = (path, body = {}) => api(path, { method: 'POST', body });
export const upload = (path, file) => api(path, { method: 'POST', file });
export const mediaUrl = name => `${base}/api/media/${name}`;

// el('p', {class: 'x', onclick: fn}, 'text', child) -> element. Text is always set as text, never HTML.
export function el(tag, attrs = {}, ...children) {
  const node = document.createElement(tag);
  for (const [key, value] of Object.entries(attrs || {})) {
    if (value === undefined || value === null || value === false) continue;
    if (key.startsWith('on')) node.addEventListener(key.slice(2), value);
    else if (key === 'class') node.className = value;
    else if (key === 'text') node.textContent = value;
    else if (key in node && typeof value !== 'string') node[key] = value;
    else node.setAttribute(key, value === true ? '' : value);
  }
  for (const child of children.flat()) {
    if (child === null || child === undefined || child === false) continue;
    node.append(child instanceof Node ? child : document.createTextNode(String(child)));
  }
  return node;
}

export function pts(n) {
  if (n === null || n === undefined || n === '') return '–';
  return Number(n).toLocaleString('en-GB', { maximumFractionDigits: 2 });
}

export function time(iso) {
  if (!iso) return '–';
  return new Date(iso).toLocaleTimeString('en-GB', { hour: '2-digit', minute: '2-digit', second: '2-digit' });
}

let toastTimer;
export function toast(message, isError = false) {
  let node = document.querySelector('.toast');
  if (!node) {
    node = el('div', { class: 'toast', role: 'status' });
    document.body.append(node);
  }
  node.textContent = message;
  node.classList.toggle('error', isError);
  node.hidden = false;
  clearTimeout(toastTimer);
  toastTimer = setTimeout(() => { node.hidden = true; }, isError ? 7000 : 3500);
}

export function debounce(fn, ms) {
  let timer;
  return (...args) => { clearTimeout(timer); timer = setTimeout(() => fn(...args), ms); };
}

export function randomId() {
  const bytes = new Uint8Array(12);
  crypto.getRandomValues(bytes);
  return Array.from(bytes, b => b.toString(16).padStart(2, '0')).join('');
}

// Confirmation dialog. `build` fills the body and returns a function that collects extra values
// (or throws an Error whose message is shown). Resolves to those values, or null if cancelled.
export function confirmDialog({ title, build, confirmText = 'Confirm', danger = true }) {
  const dialog = document.getElementById('confirm-dialog');
  const body = document.getElementById('confirm-body');
  const ok = document.getElementById('confirm-ok');
  const error = document.getElementById('confirm-error');
  document.getElementById('confirm-title').textContent = title;
  body.replaceChildren();
  error.hidden = true;
  ok.textContent = confirmText;
  ok.className = danger ? 'button danger' : 'button primary';
  const collect = build(body) || (() => ({}));
  return new Promise(resolve => {
    const done = value => {
      dialog.close();
      ok.removeEventListener('click', onOk);
      cancel.removeEventListener('click', onCancel);
      dialog.removeEventListener('cancel', onCancel);
      resolve(value);
    };
    const onOk = event => {
      event.preventDefault();
      try { done(collect()); } catch (err) { error.textContent = err.message; error.hidden = false; }
    };
    const onCancel = event => { event.preventDefault(); done(null); };
    const cancel = document.getElementById('confirm-cancel');
    ok.addEventListener('click', onOk);
    cancel.addEventListener('click', onCancel);
    dialog.addEventListener('cancel', onCancel);
    dialog.showModal();
  });
}

export function wireLogout() {
  const button = document.getElementById('logout');
  if (!button) return;
  button.addEventListener('click', async () => {
    try {
      const res = await post(`/api/logout/${button.dataset.role}`);
      location.href = res.url;
    } catch {
      location.href = base;
    }
  });
}

const STATUS_TEXT = {
  connecting: 'Connecting…',
  connected: 'Connected',
  polling: 'Connected',
  reconnecting: 'Reconnecting…',
  offline: 'Offline – reconnecting',
};

export function showConnection(state) {
  const node = document.getElementById('connection');
  if (!node) return;
  node.dataset.state = state;
  if (!node.classList.contains('display-conn')) {
    node.textContent = STATUS_TEXT[state] || state;
    node.title = state === 'polling' ? 'Live updates are using ordinary HTTPS requests' : '';
  }
}

// The page code this page was served with. After a deploy the server hands out newer code, and a page
// left open (the scoreboard, say) reloads itself rather than run the old code against the new server.
const PAGE_VERSION = document.querySelector('meta[name="quiz-version"]')?.content || '';

function reloadIfOutdated(serverVersion) {
  if (serverVersion && PAGE_VERSION && serverVersion !== PAGE_VERSION) {
    location.reload();
    return true;
  }
  return false;
}

// Live updates. Tries a WebSocket first; if that can't connect (some corporate networks block
// them) it falls back to HTTPS long-polling for the rest of the page's life.
export class Live {
  constructor({ role, device = '', onEvents, onReset, onStatus = showConnection }) {
    Object.assign(this, { role, device, onEvents, onReset, onStatus });
    this.boot = '';
    this.after = 0;
    this.mode = 'websocket';
    this.wsFailures = 0;
    this.retry = 0;
    this.stopped = false;
    window.addEventListener('offline', () => this.onStatus('offline'));
    window.addEventListener('online', () => this.kick());
    document.addEventListener('visibilitychange', () => {
      if (document.visibilityState === 'visible') this.kick();
    });
  }

  start(cursor) {
    this.setCursor(cursor);
    this.onStatus('connecting');
    this.connect();
  }

  setCursor(cursor) {
    if (cursor && !reloadIfOutdated(cursor.v)) { this.boot = cursor.boot; this.after = cursor.seq; }
  }

  query() {
    const q = new URLSearchParams({ role: this.role, boot: this.boot, after: String(this.after), device: this.device });
    return q.toString();
  }

  connect() {
    if (this.stopped) return;
    if (this.mode === 'websocket' && 'WebSocket' in window) this.openSocket();
    else this.poll();
  }

  // Phone woke up or network came back: re-sync rather than trust a connection that may be dead.
  kick() {
    this.onReset();
    if (this.mode === 'websocket') {
      if (this.ws && this.ws.readyState === WebSocket.OPEN) { this.armWatchdog(); return; }
      if (!this.ws) { clearTimeout(this.retryTimer); this.connect(); }
      return;
    }
    if (this.polling) this.pollController.abort();
    else { clearTimeout(this.retryTimer); this.poll(); }
  }

  handle(data) {
    if (reloadIfOutdated(data.v)) return;
    if (data.reset || data.boot !== this.boot) {
      this.boot = data.boot;
      this.after = data.seq;
      this.onReset();
      return;
    }
    this.after = data.seq;
    if (data.events && data.events.length) this.onEvents(data.events);
  }

  scheduleRetry() {
    if (this.stopped) return;
    this.onStatus(navigator.onLine === false ? 'offline' : 'reconnecting');
    const delay = Math.min(10000, 1000 * 2 ** Math.min(this.retry, 4)) + Math.random() * 500;
    this.retry += 1;
    clearTimeout(this.retryTimer);
    this.retryTimer = setTimeout(() => this.connect(), delay);
  }

  armWatchdog() {
    // The server sends something at least every 25 s; silence means the connection is dead.
    clearTimeout(this.watchdog);
    this.watchdog = setTimeout(() => { if (this.ws) this.ws.close(); }, 40000);
  }

  openSocket() {
    const scheme = location.protocol === 'https:' ? 'wss:' : 'ws:';
    let opened = false;
    let ws;
    try {
      ws = new WebSocket(`${scheme}//${location.host}${base}/api/live/ws?${this.query()}`);
    } catch {
      this.mode = 'polling';
      this.connect();
      return;
    }
    this.ws = ws;
    const openTimer = setTimeout(() => { if (!opened) ws.close(); }, 8000);
    ws.onopen = () => {
      opened = true;
      clearTimeout(openTimer);
      this.wsFailures = 0;
      this.retry = 0;
      this.onStatus('connected');
      this.armWatchdog();
      if (this.reconnecting) this.onReset();   // catch up on anything missed while disconnected
      this.reconnecting = true;
    };
    ws.onmessage = msg => {
      this.armWatchdog();
      try { this.handle(JSON.parse(msg.data)); } catch { /* ignore a bad frame */ }
    };
    ws.onclose = event => {
      clearTimeout(openTimer);
      clearTimeout(this.watchdog);
      if (this.ws !== ws) return;
      this.ws = null;
      if (event.code === 4401) { location.reload(); return; }
      if (!opened) {
        this.wsFailures += 1;
        if (this.wsFailures >= 2) {
          this.mode = 'polling';
          this.retry = 0;
          this.connect();
          return;
        }
      }
      this.scheduleRetry();
    };
  }

  // One request at a time; the next is always scheduled on retryTimer, so there is only ever one loop.
  async poll() {
    if (this.stopped || this.polling) return;
    this.polling = true;
    clearTimeout(this.retryTimer);
    const controller = new AbortController();
    this.pollController = controller;
    const timeout = setTimeout(() => controller.abort(), 40000);
    let again = true;
    try {
      const data = await api(`/api/live/poll?${this.query()}`, { signal: controller.signal });
      this.retry = 0;
      this.onStatus('polling');
      if (this.reconnecting && this.lastFailed) this.onReset();
      this.lastFailed = false;
      this.reconnecting = true;
      this.handle(data);
    } catch (err) {
      if (err.status === 401) { location.reload(); return; }
      // An abort is our own timeout or a kick: ask again straight away unless the device is offline.
      again = err.name === 'AbortError' && navigator.onLine !== false;
      if (!again) this.lastFailed = true;
    } finally {
      clearTimeout(timeout);
      this.polling = false;
    }
    if (again) this.retryTimer = setTimeout(() => this.poll(), 50);
    else this.scheduleRetry();
  }
}
