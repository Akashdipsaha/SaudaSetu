// The frame: sign-in, navigation, live status, theme. Pages live in pages/.
// To add a page: write pages/<name>.js, then add one line to PAGES.
import { h, fill, icon, api, button, input, field, fail, toast, ask } from './core.js';
import dashboard from './pages/dashboard.js';
import { book, saudas, requests } from './pages/saudas.js';
import { reports, schedule, activity } from './pages/reports.js';
import contacts from './pages/contacts.js';
import whatsapp from './pages/whatsapp.js';
import settings from './pages/settings.js';
import customize from './pages/customize.js';
import { files, system, logs } from './pages/system.js';

export const PAGES = [
  { id: 'dashboard', title: 'Dashboard', icon: 'home', view: dashboard },
  { id: 'book', title: 'New sauda', icon: 'plus', view: book },
  { id: 'saudas', title: 'Saudas', icon: 'list', view: saudas },
  { id: 'requests', title: 'Requests', icon: 'inbox', view: requests },
  { id: 'reports', title: 'Reports', icon: 'report', view: reports },
  { id: 'contacts', title: 'Contacts', icon: 'people', view: contacts },
  { id: 'whatsapp', title: 'WhatsApp', icon: 'chat', view: whatsapp },
  { id: 'schedule', title: 'Schedule', icon: 'clock', view: schedule },
  { id: 'activity', title: 'Activity', icon: 'pulse', view: activity },
  { id: 'settings', title: 'Settings', icon: 'sliders', view: settings, safe: true, line: true },
  { id: 'customize', title: 'Customize', icon: 'brush', view: customize, safe: true },
  { id: 'files', title: 'Files', icon: 'code', view: files, safe: true },
  { id: 'logs', title: 'Logs', icon: 'logs', view: logs, safe: true },
  { id: 'system', title: 'System', icon: 'server', view: system, safe: true },
];

export const app = { ui: {}, status: null, safe: '', hasPassword: false, listeners: new Set() };
const root = document.getElementById('app');
const dark = matchMedia('(prefers-color-scheme: dark)');

export function applyUi(ui) {
  app.ui = ui;
  const r = document.documentElement;
  r.dataset.theme = ui.theme === 'auto' ? (dark.matches ? 'dark' : 'light') : ui.theme;
  r.dataset.density = ui.density || 'comfortable';
  r.style.setProperty('--accent', ui.accent);
  const [R, G, B] = [1, 3, 5].map((i) => parseInt(ui.accent.slice(i, i + 2), 16) / 255).map((c) => (c <= 0.04045 ? c / 12.92 : ((c + 0.055) / 1.055) ** 2.4));
  const lum = 0.2126 * R + 0.7152 * G + 0.0722 * B;
  r.style.setProperty('--on-accent', lum > 0.24 ? '#1b1216' : '#ffffff');       // readable on any accent
  if (lum > 0.24 && r.dataset.theme === 'light') r.style.setProperty('--accent-ink', 'color-mix(in oklab, var(--accent), #000 45%)');
  else r.style.removeProperty('--accent-ink');
  r.style.setProperty('--radius', ui.radius + 'px');
  r.style.setProperty('--font-size', ui.fontSize + 'px');
  let s = document.getElementById('custom-css');
  if (!s) document.head.append(s = h('style', { id: 'custom-css' }));
  s.textContent = ui.customCss || '';
}
dark.addEventListener('change', () => applyUi(app.ui));

export function ordered(ui = app.ui) {
  const at = (p) => { const i = (ui.nav || []).indexOf(p.id); return i < 0 ? 100 + PAGES.indexOf(p) : i; };
  return [...PAGES].sort((a, b) => at(a) - at(b));
}

function mark() {                                  // two banks and the bridge between them (setu)
  const s = document.createElementNS('http://www.w3.org/2000/svg', 'svg');
  s.setAttribute('viewBox', '0 0 38 38'); s.setAttribute('class', 'bridge'); s.setAttribute('aria-hidden', 'true');
  for (const [d, stroke, w] of [['M4 25h30', '#dcae45', 3], ['M4 25C10 9 28 9 34 25', '#f3e9ed', 3], ['M12 25v-8M19 25V13M26 25v-8', '#f3e9ed', 2]]) {
    const p = document.createElementNS(s.namespaceURI, 'path');
    p.setAttribute('d', d); p.setAttribute('stroke', stroke); p.setAttribute('stroke-width', w); p.setAttribute('fill', 'none'); p.setAttribute('stroke-linecap', 'round'); s.append(p);
  }
  return s;
}

let leave = null, turn = 0, side, main, nav, banner, waitTag, updBtn, updTag;
export function drawNav() {
  const cur = location.hash.slice(2).split('/')[0];
  waitTag = h('span', { cls: 'tag', hidden: true });
  fill(side.querySelector('.brand'), mark(), h('span', null, h('b', null, app.ui.appName), h('span', null, app.ui.tagline)));
  fill(nav, ordered().filter((p) => !(app.ui.hidden || []).includes(p.id) && (!app.safe || p.safe)).map((p) => [
    p.line && h('hr'), h('a', { href: '#/' + p.id, 'aria-current': p.id === cur ? 'page' : null }, icon(p.icon), p.title, p.id === 'requests' && waitTag)]),
  (app.ui.links || []).length ? h('hr') : null,
  (app.ui.links || []).map((l) => h('a', { href: l.url, target: '_blank', rel: 'noopener noreferrer' }, icon('link'), l.label)));
  document.title = `${PAGES.find((p) => p.id === cur)?.title || 'Panel'} – ${app.ui.appName}`;
}

async function go() {
  const [id, ...rest] = location.hash.slice(2).split('/');
  const start = app.safe ? 'system' : app.ui.startPage;
  const page = PAGES.find((p) => p.id === id && (!app.safe || p.safe));
  if (!page) { location.replace('#/' + (PAGES.some((p) => p.id === start) ? start : 'dashboard')); return; }
  leave?.();
  const my = ++turn, stops = [], ac = new AbortController();
  leave = () => { ac.abort(); stops.forEach((f) => f()); };
  const ctx = {
    app, args: rest.map(decodeURIComponent), signal: ac.signal, alive: () => my === turn,
    every(ms, fn) { let t; const loop = async () => { if (!document.hidden) { try { await fn(); } catch { /* next round */ } } if (my === turn) t = setTimeout(loop, ms); }; t = setTimeout(loop, ms); stops.push(() => clearTimeout(t)); },
    onStatus(fn) { app.listeners.add(fn); stops.push(() => app.listeners.delete(fn)); if (app.status) fn(app.status); },
    onLeave(fn) { stops.push(fn); },
  };
  side.classList.remove('open'); drawNav(); scrollTo(0, 0);
  const el = h('div'); fill(main, el);
  try { await page.view(el, ctx); }
  catch (e) { if (my === turn && e.name !== 'AbortError') fill(el, h('div', { cls: 'note bad' }, h('b', null, 'This page could not be opened. '), e.message, h('p', { style: 'margin-top:10px' }, button('Try again', go)))); }
}

let wasDown = false;
export async function refreshStatus() {
  try {
    const s = await api('status'); app.status = s; updBtn.hidden = s.updates == null; updTag.hidden = !s.updates; updTag.textContent = s.updates ? 'New' : ''; app.listeners.forEach((f) => f(s));
    if (wasDown) { wasDown = false; location.reload(); return; }
    fill(banner,
      s.safe && h('div', { cls: 'note bad banner' }, h('div', { cls: 'grow' }, h('b', null, 'Safe mode. '), 'SaudaSetu could not start. Fix the cause in Settings or Files, then restart.', h('details', null, h('summary', null, 'Show the error'), h('pre', { cls: 'log', style: 'height:auto;max-height:260px' }, s.safe))), restartButton()),
      s.restartNeeded && !s.safe && h('div', { cls: 'note warn banner' }, h('div', { cls: 'grow' }, h('b', null, 'Restart to use your changes. '), 'It takes a few seconds. The WhatsApp login is kept.'), restartButton()));
  } catch (e) {
    if (e.data?.offline) { wasDown = true; fill(banner, h('div', { cls: 'note bad banner' }, h('b', null, 'SaudaSetu is not running. '), 'This page reconnects by itself when it is back.')); }
  }
}
export function updateNow() {
  const run = async (replace) => {
    let r;
    try { r = await api('updates', { replace }); } catch (e) {
      if (!e.data?.clash) throw e;
      ask('Replace your changes?', `${e.message}. The update puts the GitHub version in their place. Yours stay in Files, under Earlier versions.`, 'Replace and update', () => run(true), { danger: true });
      return;
    }
    if (r.restarting) { wasDown = true; toast('Updated. SaudaSetu is restarting…'); return; }
    toast(r.note || 'You have the latest version.', !!r.note);
    refreshStatus();
  };
  ask('Update SaudaSetu?', 'This takes the newest version from GitHub and restarts SaudaSetu. It usually takes under a minute. Settings, contacts and the WhatsApp login stay.', 'Update now', () => run(false));
}
export function restartButton(cls = 'primary') {
  return button('Restart now', async () => { await api('restart', {}); wasDown = true; toast('Restarting…'); }, { cls, ico: 'refresh', busy: 'Restarting…' });
}

function signIn(s) {
  const pw = input({ type: 'password', autocomplete: 'current-password', required: true });
  const f = field('Password', pw);
  fill(root, h('div', { cls: 'signin' }, h('form', { cls: 'card', onsubmit: async (e) => {
    e.preventDefault();
    try { await api('login', { password: pw.value }); location.reload(); } catch (x) { f.setError(x.message); pw.select(); }
  } }, h('div', null, h('h1', null, s.ui.appName), h('p', { cls: 'muted' }, s.ui.tagline)), f, h('button', { cls: 'btn primary' }, 'Sign in'))));
  pw.focus();
}

async function boot() {
  const s = await api('session');
  applyUi(s.ui); app.safe = s.safe; app.hasPassword = s.hasPassword; app.server = s.server; app.minPassword = s.minPassword;
  if (!s.signedIn) return signIn(s);
  nav = h('nav', { 'aria-label': 'Pages' });
  updTag = h('span', { cls: 'tag', hidden: true });
  updBtn = h('button', { type: 'button', hidden: true, onclick: updateNow }, icon('down'), 'Update', updTag);
  side = h('aside', { cls: 'side' }, h('a', { cls: 'brand', href: '#/' }), nav,
    h('div', { cls: 'foot' }, updBtn, s.hasPassword && h('button', { type: 'button', onclick: async () => { await api('logout', {}); location.reload(); } }, icon('out'), 'Sign out')));
  main = h('div'); banner = h('div');
  fill(root, h('div', { cls: 'shell' }, side, h('main', null, h('button', { type: 'button', cls: 'btn menu', onclick: (e) => { e.stopPropagation(); side.classList.add('open'); } }, icon('menu'), 'Menu'), banner, main)));
  document.addEventListener('click', (e) => { if (!side.contains(e.target)) side.classList.remove('open'); });
  document.addEventListener('keydown', (e) => { if (e.key === 'Escape') side.classList.remove('open'); });
  addEventListener('hashchange', go);
  await go();
  const loop = async () => {
    if (!document.hidden) {
      await refreshStatus();
      if (!app.safe && !wasDown) try { const k = (await api('requests')).rows.filter((r) => r.status === 'pending').length; waitTag.hidden = !k; waitTag.textContent = k; } catch { /* next round */ }
    }
    setTimeout(loop, (wasDown ? 2 : app.ui.refreshSeconds) * 1000);
  };
  loop();
}
boot().catch((e) => { fill(root, h('p', { cls: 'boot' }, e.message)); fail(e); });
