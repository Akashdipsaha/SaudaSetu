import { h, fill, api, query, button, dialog, ask, field, input, head, card, check, pill, empty, when, toast, getFile, n } from '../core.js';
import { restartButton, refreshStatus } from '../main.js';

export async function files(el, ctx) {
  const all = (await api('files', undefined, { signal: ctx.signal })).files;
  const q = input({ type: 'search', placeholder: 'Find a file', 'aria-label': 'Find a file' }), list = h('div', { cls: 'files' }), pane = h('div', { cls: 'card' }, empty('Choose a file', 'Python, JavaScript, page and text files can all be changed here.'));
  let cur = null;
  const dirty = () => cur && cur.ta.value !== cur.text;
  const guard = (go) => (dirty() ? ask('Leave without saving?', `Your changes to ${cur.path} will be lost.`, 'Leave without saving', go, { danger: true }) : go());
  const warn = (e) => { if (dirty()) e.preventDefault(); }; addEventListener('beforeunload', warn); ctx.onLeave(() => removeEventListener('beforeunload', warn));
  const draw = () => {
    const s = q.value.toLowerCase(), g = {};
    for (const f of all) if (f.path.toLowerCase().includes(s)) (g[f.path.includes('/') ? f.path.slice(0, f.path.lastIndexOf('/')) : 'App folder'] ||= []).push(f);
    fill(list, Object.entries(g).map(([d, fs]) => [h('h3', null, d), fs.map((f) => h('button', { type: 'button', 'aria-current': cur?.path === f.path ? 'true' : null, onclick: () => guard(() => open(f.path).catch((e) => toast(e.message, true))) }, f.path.split('/').pop()))]));
  };
  async function open(path, version) {
    const d = await api('file?' + query({ path })), old = version ? await api('file?' + query({ path, version })) : null;
    const ta = h('textarea', { spellcheck: 'false', wrap: 'off', 'aria-label': path }); ta.value = old ? old.text : d.text;
    cur = { path, text: d.text, hash: d.hash, ta };
    const nums = h('pre', { 'aria-hidden': 'true' }), pos = h('span', { cls: 'muted small grow' }), msg = h('div');
    let lines = 0;
    const count = () => { const k = ta.value.split('\n').length; if (k !== lines) { lines = k; nums.textContent = Array.from({ length: k }, (_, i) => i + 1).join('\n'); } nums.scrollTop = ta.scrollTop; };
    const where = () => { const b = ta.value.slice(0, ta.selectionStart).split('\n'); pos.textContent = `Line ${b.length}, column ${b.at(-1).length + 1}${dirty() ? ', not saved' : ''}`; };
    ta.addEventListener('input', () => { count(); where(); }); ta.addEventListener('scroll', () => { nums.scrollTop = ta.scrollTop; }); ['click', 'keyup'].forEach((x) => ta.addEventListener(x, where));
    const save = async () => {
      fill(msg);
      try { const r = await api('file', { path, text: ta.value, hash: cur.hash }); cur.hash = r.hash; cur.text = ta.value; where(); hist = r.history; toast(r.live ? 'Saved. Reload this page to see it.' : 'Saved. Restart to use it.'); refreshStatus(); }
      catch (e) { fill(msg, h('div', { cls: 'note bad pre wrap mono', style: 'margin-top:12px' }, e.message)); const m = /Line (\d+)/.exec(e.message) || /:(\d+)\n/.exec(e.message); if (m) goto(+m[1]); }
    };
    const goto = (k) => { const p = ta.value.split('\n').slice(0, k - 1).join('\n').length + (k > 1 ? 1 : 0); ta.focus(); ta.setSelectionRange(p, p); ta.scrollTop = Math.max(0, (ta.scrollHeight / lines) * (k - 6)); where(); };
    const find = input({ type: 'search', placeholder: 'Find, then Enter', 'aria-label': 'Find in this file', onkeydown: (e) => {
      if (e.key !== 'Enter' || !find.value) return; e.preventDefault(); const t = ta.value.toLowerCase(), s = find.value.toLowerCase(); let i = t.indexOf(s, ta.selectionEnd); if (i < 0) i = t.indexOf(s); if (i < 0) { toast('Not found'); return; }
      ta.focus(); ta.setSelectionRange(i, i + s.length); ta.scrollTop = Math.max(0, (ta.scrollHeight / lines) * (ta.value.slice(0, i).split('\n').length - 6)); where(); find.focus();
    } });
    ta.addEventListener('keydown', (e) => {
      if ((e.ctrlKey || e.metaKey) && e.key === 's') { e.preventDefault(); save(); } else if ((e.ctrlKey || e.metaKey) && e.key === 'f') { e.preventDefault(); find.focus(); }
      else if (e.key === 'Tab' && !e.shiftKey && !esc) { e.preventDefault(); ta.setRangeText(/\.(py|ps1)$/.test(path) ? '    ' : '  ', ta.selectionStart, ta.selectionEnd, 'end'); ta.dispatchEvent(new Event('input')); }
      esc = e.key === 'Escape';                         // Escape, then Tab, leaves the editor
    }); let esc = false, hist = d.history;
    const history = () => { const dl = dialog('Earlier versions', hist.length ? h('ul', { cls: 'list' }, hist.map((v) => h('li', null, h('span', { cls: 'grow' }, when(v.at)), button('Open', () => { dl.close(); return open(path, v.id); })))) : h('p', { cls: 'muted' }, 'None yet. A copy is kept each time you save.')); };
    const del = () => ask(`Delete ${path}?`, 'A copy stays in the backups folder. SaudaSetu may not start without this file.', 'Delete file', async () => { await api('file', { path, delete: true }); all.splice(all.findIndex((f) => f.path === path), 1); cur = null; fill(pane, empty('File deleted', 'Choose another file.')); draw(); }, { danger: true });
    fill(pane, h('header', null, h('h2', { cls: 'wrap' }, path), h('div', { style: 'width:190px' }, find), button('Earlier versions', history), button('', del, { ico: 'trash', cls: 'danger icon', title: 'Delete file' }), button('Save', save, { cls: 'primary', busy: 'Saving…' })),
      old && h('div', { cls: 'note warn', style: 'margin-bottom:12px' }, 'This is an earlier version. Save to bring it back.'), h('div', { cls: 'code' }, nums, ta), h('div', { cls: 'row', style: 'margin-top:8px' }, pos), msg);
    count(); where(); draw();
  }
  const create = () => { const p = input({ placeholder: 'notes/ideas.md' }), dl = dialog('New file', field('Path inside the app folder', p), { actions: [button('Create', async () => { const path = p.value.trim().replaceAll('\\', '/'); await api('file', { path, text: path.endsWith('.json') ? '{}\n' : '\n', create: true }); all.push({ path, size: 1 }); dl.close(); await open(path); }, { cls: 'primary' })] }); };
  q.addEventListener('input', draw); draw();
  fill(el, head('Files', 'Change how SaudaSetu works. Each save is checked for errors first, and the earlier version is kept.', button('New file', () => guard(create), { ico: 'plus' })), h('div', { cls: 'editor' }, h('div', { cls: 'card stack tight' }, q, list), pane));
}

export async function logs(el, ctx) {
  const box = h('div', { cls: 'log', tabindex: 0, 'aria-label': 'Log' }), q = input({ type: 'search', placeholder: 'Only lines with…', 'aria-label': 'Filter lines' }); let lines = [], follow = true, last = '', only = false;
  const draw = () => { const s = q.value.toLowerCase(), bad = /error|failed|traceback|unreachable|\[FAIL/i, w = /warn/i; const v = lines.filter((x) => (!s || x.toLowerCase().includes(s)) && (!only || bad.test(x) || w.test(x))); fill(box, v.length ? v.map((x) => h('div', { cls: bad.test(x) ? 'e' : w.test(x) ? 'w' : '' }, x)) : 'No lines to show.'); if (follow) box.scrollTop = box.scrollHeight; };
  const load = async () => { const d = await api('logs', undefined, { signal: ctx.signal }), k = d.lines.length + (d.lines.at(-1) || ''); if (k !== last) { last = k; lines = d.lines; draw(); } };
  q.addEventListener('input', draw);
  fill(el, head('Logs', 'What SaudaSetu is doing right now.', button('Download log file', () => getFile('logs.txt'), { ico: 'down' })), h('div', { cls: 'row', style: 'margin-bottom:12px' }, h('div', { cls: 'grow' }, q), check('Problems only', false, (v) => { only = v; draw(); }), check('Follow new lines', true, (v) => { follow = v; draw(); })), box);
  await load(); ctx.every(2000, load);
}

export async function system(el, ctx) {
  const up = h('div', null, h('p', { cls: 'muted' }, 'Looking for updates…'));
  const cur = input({ type: 'password', autocomplete: 'current-password' }), pw = input({ type: 'password', autocomplete: 'new-password' }), has = ctx.app.hasPassword;
  const setPw = async (v) => { await api('password', { current: cur.value, new: v }); ctx.app.hasPassword = !!v; toast(v ? 'Password set' : 'Password removed'); if (!v) location.reload(); else system(el, ctx); };
  const info = h('dl', { cls: 'facts' });
  ctx.onStatus((s) => fill(info, [['Address', location.origin], ['Running since', when(s.startedAt)], ['SAP system', s.target], ['Copy name', s.instance || 'Live']].filter(([, v]) => v).map(([a, b]) => h('div', null, h('dt', null, a), h('dd', null, b)))));
  const stop = () => ask('Stop SaudaSetu?', 'The bot, scheduled reports and this panel all stop. Start it again with start_web.bat on this PC.', 'Stop SaudaSetu', async () => { await api('shutdown', {}); toast('SaudaSetu is stopping'); }, { danger: true });
  fill(el, head('System'), h('div', { cls: 'grid' }, h('div', { cls: 'c7 stack' }, card('This app', h('div', { cls: 'stack' }, info, h('div', { cls: 'row' }, restartButton(''), button('Stop SaudaSetu', stop, { cls: 'danger' })))), card('Updates', up)),
    h('div', { cls: 'c5 stack' }, h('section', { cls: 'card' }, h('header', null, h('h2', null, 'Panel password'), pill(has ? 'On' : 'Off', has ? 'good' : 'warn')), h('div', { cls: 'stack' }, h('p', { cls: 'muted' }, has ? 'Everyone needs it to open the panel.' : 'Anyone using this PC can open the panel. Set a password to stop that.'), has && field('Current password', cur), field('New password', pw, { help: 'At least 8 characters.' }), h('div', { cls: 'row' }, button(has ? 'Change password' : 'Set password', () => { if (!pw.value) { toast('Enter a new password.', true); return null; } return setPw(pw.value); }, { cls: 'primary' }), has && button('Remove password', () => setPw(''), { cls: 'danger' })))),
      card('Backup', h('div', { cls: 'stack' }, h('p', { cls: 'muted' }, 'Settings, contacts and working data in one file. It contains your SAP and SQL passwords, so keep it private.'), h('div', null, button('Download backup', () => getFile('backup.zip'), { ico: 'down' })))))));
  const look = async () => {
    const d = await api('updates', undefined, { signal: ctx.signal });
    if (!d.git) return fill(up, h('p', { cls: 'muted' }, 'This folder is not connected to GitHub, so updates cannot be fetched.'));
    fill(up, h('div', { cls: 'stack' }, h('p', { cls: 'wrap' }, h('b', null, 'This version: '), d.version), d.error && h('div', { cls: 'note warn wrap' }, 'GitHub could not be reached. ', d.error),
      d.changed.length > 0 && h('div', { cls: 'note' }, `${n(d.changed.length)} file${d.changed.length === 1 ? ' was' : 's were'} changed on this PC: ${d.changed.slice(0, 6).join(', ')}`),
      d.incoming.length ? [h('ul', { cls: 'list' }, d.incoming.slice(0, 10).map((c) => h('li', null, h('span', { cls: 'grow wrap' }, c.text), h('span', { cls: 'muted small' }, c.day)))), h('div', null, button('Install update', async () => { const r = await api('updates', {}); toast(r.note || 'Updated. Restart to use it.', !!r.note); refreshStatus(); await look(); }, { cls: 'primary', busy: 'Installing…' }))] : !d.error && h('p', { cls: 'muted' }, 'You have the latest version.'), h('div', null, button('Check again', look, { busy: 'Checking…' }))));
  };
  try { await look(); } catch (e) { if (e.name !== 'AbortError') fill(up, h('div', { cls: 'note warn' }, e.message)); }
}
