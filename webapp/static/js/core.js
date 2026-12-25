// Shared helpers. Everything on screen is built with h(), which only ever
// sets text, never HTML -- so a WhatsApp message cannot inject anything.

export function h(tag, props, ...kids) {
  const el = document.createElement(tag);
  for (const [k, v] of Object.entries(props || {})) {
    if (v == null || v === false) continue;
    if (k.startsWith('on')) el.addEventListener(k.slice(2), v);
    else if (k === 'value' || k === 'checked' || k === 'disabled' || k === 'selected') el[k] = v;
    else if (k === 'style') el.style.cssText = v;
    else el.setAttribute(k === 'cls' ? 'class' : k, v === true ? '' : v);
  }
  add(el, kids);
  return el;
}
function add(el, kids) {
  for (const k of kids.flat(Infinity)) if (k != null && k !== false) el.append(k);
}
export function fill(el, ...kids) { el.replaceChildren(); add(el, kids); return el; }

const ICONS = {
  home: 'M4 11l8-7 8 7v8a1 1 0 0 1-1 1h-4v-6H9v6H5a1 1 0 0 1-1-1z', plus: 'M12 5v14M5 12h14',
  list: 'M8 6h12M8 12h12M8 18h12M4 6h.01M4 12h.01M4 18h.01', inbox: 'M4 13l3-8h10l3 8v6H4zM4 13h5l1 3h4l1-3h5',
  report: 'M6 3h8l4 4v14H6zM14 3v4h4M9 12h6M9 16h6', people: 'M9 11a3.5 3.5 0 1 0 0-7 3.5 3.5 0 0 0 0 7zM3 20c0-3.5 2.7-6 6-6s6 2.5 6 6M16 4.5a3.5 3.5 0 0 1 0 6M18 14.5c2 .8 3 2.9 3 5.5',
  chat: 'M4 20l1.4-4.2A8 8 0 1 1 8.6 19z', clock: 'M12 21a9 9 0 1 0 0-18 9 9 0 0 0 0 18zM12 7v5l3 2',
  pulse: 'M3 12h4l3-8 4 16 3-8h4', sliders: 'M4 7h9M17 7h3M4 17h3M11 17h9M15 5v4M9 15v4', brush: 'M20 4L10 14M8 13c-3 0-4 2-4 4 0 1-1 2-2 2 2 2 8 2 9-2 .4-2-1-4-3-4z',
  code: 'M8 7l-5 5 5 5M16 7l5 5-5 5M14 4l-4 16', send: 'M21 3L10 14M21 3l-7 18-4-7-7-4z', server: 'M4 4h16v6H4zM4 14h16v6H4zM8 7h.01M8 17h.01', logs: 'M4 5h16v14H4zM7 9l3 3-3 3M13 15h4',
  database: 'M4 6c0-1.7 3.6-3 8-3s8 1.3 8 3-3.6 3-8 3-8-1.3-8-3zM4 6v12c0 1.7 3.6 3 8 3s8-1.3 8-3V6M4 12c0 1.7 3.6 3 8 3s8-1.3 8-3',
  link: 'M10 14a4 4 0 0 0 6 .5l3-3a4 4 0 0 0-6-6l-1 1M14 10a4 4 0 0 0-6-.5l-3 3a4 4 0 0 0 6 6l1-1', menu: 'M4 6h16M4 12h16M4 18h16',
  down: 'M12 4v11M7 11l5 5 5-5M5 20h14', edit: 'M4 20h4L19 9l-4-4L4 16z', trash: 'M5 7h14M10 7V4h4v3M7 7l1 13h8l1-13', up: 'M12 19V5M6 11l6-6 6 6', dn: 'M12 5v14M6 13l6 6 6-6',
  out: 'M10 4H5v16h5M14 8l4 4-4 4M18 12H9', refresh: 'M20 11a8 8 0 1 0-2 6M20 5v6h-6',
};
export function icon(name) {
  const s = document.createElementNS('http://www.w3.org/2000/svg', 'svg');
  s.setAttribute('viewBox', '0 0 24 24'); s.setAttribute('class', 'i'); s.setAttribute('aria-hidden', 'true');
  const p = document.createElementNS('http://www.w3.org/2000/svg', 'path');
  p.setAttribute('d', ICONS[name] || ICONS.list); s.append(p); return s;
}

// ------------------------------------------------------------------- api --
export class ApiError extends Error { constructor(msg, data) { super(msg); this.data = data || {}; } }
export async function api(path, data, opts = {}) {
  const o = { headers: { 'X-SaudaSetu': '1' }, signal: opts.signal };
  if (data instanceof FormData) { o.method = 'POST'; o.body = data; }
  else if (data !== undefined) { o.method = 'POST'; o.body = JSON.stringify(data); o.headers['Content-Type'] = 'application/json'; }
  let r;
  try { r = await fetch('/api/' + path, o); }
  catch (e) { if (e.name === 'AbortError') throw e; throw new ApiError('SaudaSetu is not answering. Check that it is still running on this PC.', { offline: true }); }
  let d = {};
  try { d = await r.json(); } catch { /* not JSON */ }
  if (r.status === 401 && d.signin) { location.reload(); throw new ApiError(d.error, d); }
  if (!r.ok) throw new ApiError(d.error || `The request failed (${r.status}).`, d);
  return d;
}
export const query = (o) => new URLSearchParams(Object.entries(o).filter(([, v]) => v !== '' && v != null)).toString();

// -------------------------------------------------------------- feedback --
let box;
export function toast(msg, bad) {
  if (!box) document.body.append(box = h('div', { cls: 'toasts', role: 'status', 'aria-live': 'polite' }));
  const t = h('div', { cls: 'toast' + (bad ? ' bad' : '') }, String(msg));
  if (box.children.length > 3) box.firstChild.remove();
  box.append(t); setTimeout(() => t.remove(), bad ? 9000 : 4000);
}
export const fail = (e) => { if (e.name !== 'AbortError') toast(e.message, true); };

// A button that shows it is working and cannot be pressed twice.
export function button(label, run, { cls = '', ico, busy, title } = {}) {
  const b = h('button', { type: 'button', cls: 'btn ' + cls, title, 'aria-label': label ? null : title, onclick: async () => {
    if (b.disabled) return;
    b.disabled = true;
    const old = [...b.childNodes];
    if (busy) fill(b, busy);
    try { await run(b); } catch (e) { fail(e); } finally { b.disabled = false; if (busy) fill(b, old); }
  } }, ico && icon(ico), label);
  return b;
}
export function dialog(title, content, { big, actions = [], onclose } = {}) {
  const d = h('dialog', { cls: big ? 'big' : '', 'aria-label': title }, h('h2', null, title), content,
    h('div', { cls: 'end' }, h('button', { type: 'button', cls: 'btn', onclick: () => d.close() }, actions.length ? 'Cancel' : 'Close'), actions));
  d.addEventListener('close', () => { d.remove(); onclose?.(); });
  document.body.append(d); d.showModal(); return d;
}
export function ask(title, text, label, run, { danger, extra } = {}) {
  const d = dialog(title, h('div', { cls: 'stack' }, h('p', { cls: 'pre' }, text), extra), { actions: [
    button(label, async () => { await run(); d.close(); }, { cls: danger ? 'danger' : 'primary', busy: 'Working…' })] });
  return d;
}

// ---------------------------------------------------------------- pieces --
let uid = 0;
export function field(label, input, { help, wide } = {}) {
  const id = input.id || (input.id = 'f' + ++uid);
  const err = h('span', { cls: 'err', id: id + 'e' });
  input.setAttribute('aria-describedby', id + 'e');
  const el = h('div', { cls: 'field' + (wide ? ' wide' : '') }, h('label', { for: id }, label), input, help && h('span', { cls: 'help' }, help), err);
  el.setError = (t) => { err.textContent = t || ''; input.setAttribute('aria-invalid', t ? 'true' : 'false'); };
  return el;
}
export const input = (props) => h('input', { type: 'text', autocomplete: 'off', ...props });
export const select = (opts, value, props) => h('select', props, opts.map((o) => {
  const [v, t] = Array.isArray(o) ? o : [o, o]; return h('option', { value: v, selected: v === value }, t);
}));
export const check = (label, checked, onchange) => {
  const i = h('input', { type: 'checkbox', checked, onchange: () => onchange?.(i.checked) });
  const el = h('label', { cls: 'check' }, i, label); el.box = i; return el;
};
export const pill = (text, tone = '') => h('span', { cls: 'pill ' + tone }, text);
export const empty = (title, text, action) => h('div', { cls: 'empty' }, h('b', null, title), text, action && h('p', { style: 'margin-top:14px' }, action));
export const head = (title, text, ...actions) => h('div', { cls: 'page-head' }, h('div', { cls: 'grow' }, h('h1', null, title), text && h('p', null, text)), actions.length ? h('div', { cls: 'row' }, actions) : null);
export const card = (title, ...kids) => h('section', { cls: 'card' }, title && h('header', null, h('h2', null, title)), kids);
export function table(cols, rows, rowProps) {
  return h('div', { cls: 'table' }, h('table', null,
    h('thead', null, h('tr', null, cols.map((c) => h('th', { cls: c.num ? 'num' : '', scope: 'col' }, c.sr ? h('span', { cls: 'sr' }, c.sr) : c.t)))),
    h('tbody', null, rows.map((r) => h('tr', rowProps?.(r), cols.map((c) => h('td', { cls: (c.num ? 'num ' : '') + (c.cls || '') }, c.get(r))))))));
}
export function tabs(items, value, onpick) {
  const el = h('div', { cls: 'tabs', role: 'tablist' }, items.map(([id, t]) => h('button', { type: 'button', role: 'tab', 'data-id': id, 'aria-selected': String(id === value), onclick: () => {
    for (const b of el.children) b.setAttribute('aria-selected', String(b.dataset.id === id)); onpick(id);
  } }, t)));
  return el;
}

// --------------------------------------------------------------- formats --
const nf = new Intl.NumberFormat('en-IN', { maximumFractionDigits: 2 });
export const n = (v) => (v === '' || v == null || Number.isNaN(Number(v)) ? '' : nf.format(Number(v)));
export const iso = (d) => `${d.getFullYear()}-${String(d.getMonth() + 1).padStart(2, '0')}-${String(d.getDate()).padStart(2, '0')}`;
export const ago = (k) => { const d = new Date(); d.setDate(d.getDate() - k); return iso(d); };
export function day(v) { const m = /^(\d{4})-(\d\d)-(\d\d)/.exec(v || ''); return m ? `${m[3]}-${m[2]}-${m[1]}` : v || ''; }
export function when(v) {
  if (!v) return '';
  const d = new Date(String(v).replace(' ', 'T'));
  return Number.isNaN(+d) ? String(v) : `${day(iso(d))} ${String(d.getHours()).padStart(2, '0')}:${String(d.getMinutes()).padStart(2, '0')}`;
}

// ----------------------------------------------------------------- files --
export function blobUrl(b64, type) { return URL.createObjectURL(new Blob([Uint8Array.from(atob(b64), (c) => c.charCodeAt(0))], { type })); }
export function download(url, name) { const a = h('a', { href: url, download: name || '' }); document.body.append(a); a.click(); a.remove(); }
export async function getFile(path, name) {              // a download that can report its error
  const r = await fetch('/api/' + path);
  if (!r.ok) { let m = 'The download failed.'; try { m = (await r.json()).error || m; } catch { /* keep */ } throw new ApiError(m); }
  const cd = /filename="?([^";]+)/.exec(r.headers.get('Content-Disposition') || '');
  const u = URL.createObjectURL(await r.blob()); download(u, name || (cd && cd[1])); setTimeout(() => URL.revokeObjectURL(u), 10000);
}
export async function copy(text, what) { await navigator.clipboard.writeText(text); toast(`${what} copied`); }
export function slipView(b64, filename) {
  const u = blobUrl(b64, 'image/png');
  const el = h('div', { cls: 'stack' }, h('img', { cls: 'slip', src: u, alt: 'Sauda slip' }),
    h('div', { cls: 'row' }, h('button', { type: 'button', cls: 'btn primary', onclick: () => download(u, filename) }, icon('down'), 'Download slip')));
  el.free = () => URL.revokeObjectURL(u); return el;
}
