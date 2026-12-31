import { h, fill, api, button, field, input, select, check, head, icon, toast, dialog, pill } from '../core.js';
import { refreshStatus } from '../main.js';

export default async function settings(el, ctx) {
  const d = await api('settings', undefined, { signal: ctx.signal });
  if (ctx.app.server) d.groups = d.groups.filter((g) => g.id !== 'panel');   // set by Docker
  const changes = {}, removed = new Set(), fields = {};
  const bar = h('div', { cls: 'savebar', hidden: true });
  const count = () => Object.keys(changes).length + removed.size;
  const upd = () => { const k = count(); bar.hidden = !k; label.textContent = `${k} unsaved ${k === 1 ? 'change' : 'changes'}`; };
  const label = h('b', { cls: 'grow' });
  const set = (f, v) => { if (v === f.value && !(f.secret && v)) delete changes[f.key]; else changes[f.key] = v; upd(); };
  const save = async () => {
    Object.values(fields).forEach((f) => f.setError?.(''));
    try { await api('settings', { changes, remove: [...removed] }); }
    catch (e) { const er = e.data?.fields || {}; for (const [k, t] of Object.entries(er)) fields[k]?.setError?.(t); const f = fields[Object.keys(er)[0]]; f?.scrollIntoView({ block: 'center' }); throw e; }
    toast('Settings saved. Restart to use them.'); await settings(el, ctx); refreshStatus();
  };
  fill(bar, label, button('Discard', () => settings(el, ctx)), button('Save settings', save, { cls: 'primary', busy: 'Saving…' }));

  function one(f, other) {
    let ctl;
    if (f.kind === 'bool') {
      const now = (f.value || f.default || '0') === '1';
      ctl = check(f.label, now, (v) => { if (v === now) delete changes[f.key]; else changes[f.key] = v ? '1' : '0'; upd(); });
      ctl.setError = () => {};
    } else if (f.secret) {
      const i = input({ type: 'password', autocomplete: 'new-password', placeholder: f.set ? 'Saved. Type to replace it.' : 'Not set', oninput: () => (i.value ? set(f, i.value) : (delete changes[f.key], upd())) });
      ctl = field(f.label, i, { help: f.help });
      if (f.set && !other) ctl.append(button('Clear the saved value', () => { changes[f.key] = ''; i.placeholder = 'Will be cleared when you save'; upd(); }, { cls: 'small' }));
    } else if (f.kind === 'select') {
      const i = select(f.options, f.value || f.default, { onchange: () => set(f, i.value) }); ctl = field(f.label, i, { help: f.help });
    } else {
      const i = input({ value: f.value, placeholder: f.default ? `Usual value: ${f.default}` : '', inputmode: f.kind === 'number' ? 'numeric' : null, oninput: () => set(f, i.value.trim()) }); ctl = field(f.label, i, { help: f.help });
    }
    fields[f.key] = ctl;
    if (other) ctl.append(h('div', null, button('Remove', (b) => { removed.add(f.key); delete changes[f.key]; ctl.style.opacity = 0.4; b.remove(); upd(); }, { cls: 'danger' })));
    return ctl;
  }
  const test = (what) => button('Test connection', async () => { const r = await api('settings/test/' + what, {}); dialog(r.good ? 'It works' : 'Not connected', h('div', { cls: 'note wrap ' + (r.good ? 'good' : 'bad') }, r.detail)); }, { busy: 'Testing…' });
  const TEST = ctx.app.safe ? {} : { sap: 'sap', database: 'sql', neon: 'neon' };
  const addNew = () => {
    const k = input({ placeholder: 'MY_SETTING' }), v = input({}), kf = field('Name', k);
    const dl = dialog('Add a setting', h('div', { cls: 'stack' }, kf, field('Value', v)), { actions: [button('Add', () => {
      const key = k.value.trim().toUpperCase(); if (!/^[A-Z][A-Z0-9_]+$/.test(key)) { kf.setError('Use letters, digits and _.'); return; }
      if (fields[key]) { kf.setError('This setting already exists.'); return; }
      changes[key] = v.value.trim(); fields[key] = h('p', null, pill('New'), ' ', h('span', { cls: 'mono wrap' }, key)); extra.append(fields[key]); upd(); dl.close();
    }, { cls: 'primary' })] });
  };
  let extra;
  const sections = d.groups.map((g) => {
    const f = h('div', { cls: 'form' }, g.fields.map((x) => one(x, g.id === 'other'))); if (g.id === 'other') extra = f;
    return h('section', { cls: 'card', id: 'set-' + g.id }, h('header', null, h('h2', null, g.title), TEST[g.id] && test(TEST[g.id]), g.id === 'other' && button('Add a setting', addNew, { ico: 'plus' })), h('p', { cls: 'muted', style: 'margin:-8px 0 16px' }, g.help, TEST[g.id] && ' Tests use the settings from the last start.'), f);
  });
  fill(el, head('Settings', 'Everything in the .env file. Passwords are never shown, only replaced.'), !d.exists && h('div', { cls: 'note warn banner' }, 'There is no .env file yet. Fill in what you need and save to create it.'),
    h('div', { cls: 'settings' }, h('nav', { 'aria-label': 'Setting groups' }, d.groups.map((g) => h('a', { href: '#/settings/' + g.id, onclick: (e) => { e.preventDefault(); document.getElementById('set-' + g.id).scrollIntoView({ behavior: 'smooth' }); } }, g.title))), h('div', { cls: 'stack' }, sections, bar)));
  if (ctx.args[0]) document.getElementById('set-' + ctx.args[0])?.scrollIntoView();
}
