import { h, fill, api, button, field, input, select, check, head, card, toast, ask } from '../core.js';
import { PAGES, ordered, applyUi, drawNav } from '../main.js';

const COLORS = [['#9b1230', 'Maroon'], ['#1d5fa8', 'Blue'], ['#0f766e', 'Teal'], ['#2f7d32', 'Green'], ['#b45309', 'Jute'], ['#6d3bb3', 'Purple'], ['#374151', 'Slate']];
const WIDGETS = { health: 'Connection status', kpis: "Today's figures", trend: 'Quantity per day', brokers: 'Top brokers', schedule: 'Reports going out today' };

export default async function customize(el, ctx) {
  const saved = structuredClone(ctx.app.ui), ui = structuredClone(ctx.app.ui);
  let kept = false;
  const show = () => { applyUi(structuredClone(ui)); drawNav(); };
  ctx.onLeave(() => { if (!kept) { applyUi(saved); drawNav(); } });
  const put = (k) => (e) => { ui[k] = e.target.type === 'range' ? +e.target.value : e.target.value; show(); };
  const save = async () => { const r = await api('ui', ui); kept = true; applyUi(r.ui); toast('Saved'); await customize(el, ctx); drawNav(); };

  const pickC = input({ type: 'color', value: ui.accent, oninput: () => color(pickC.value) });
  const sw = h('div', { cls: 'swatches' }, COLORS.map(([c, t]) => h('button', { type: 'button', style: `background:${c}`, title: t, 'aria-label': t, 'data-c': c, 'aria-pressed': String(c === ui.accent), onclick: () => color(c) })), pickC);
  pickC.setAttribute('aria-label', 'Any other colour');
  function color(c) { ui.accent = c; pickC.value = c; [...sw.children].forEach((b) => b.dataset.c && b.setAttribute('aria-pressed', String(b.dataset.c === c))); show(); }
  const range = (k, min, max) => h('input', { type: 'range', min, max, value: ui[k], oninput: put(k) });

  const menu = h('ul', { cls: 'list' });
  const drawMenu = () => fill(menu, ordered(ui).map((p, i, a) => {
    const move = (by) => () => { const ids = a.map((x) => x.id); [ids[i], ids[i + by]] = [ids[i + by], ids[i]]; ui.nav = ids; drawMenu(); show(); };
    const c = check(p.title, !ui.hidden.includes(p.id), (v) => { ui.hidden = ui.hidden.filter((x) => x !== p.id); if (!v) ui.hidden.push(p.id); show(); });
    if (p.id === 'customize') c.box.disabled = true; c.classList.add('grow');
    const up = button('', move(-1), { ico: 'up', cls: 'icon', title: `Move ${p.title} up` }), dn = button('', move(1), { ico: 'dn', cls: 'icon', title: `Move ${p.title} down` });
    up.disabled = !i; dn.disabled = i === a.length - 1; return h('li', { style: 'padding:4px 0' }, c, up, dn);
  }));
  drawMenu();
  const links = h('div', { cls: 'stack tight' });
  const drawLinks = () => fill(links, ui.links.map((l, i) => h('div', { cls: 'row' }, h('div', { cls: 'grow' }, input({ value: l.label, placeholder: 'Name', 'aria-label': 'Link name', oninput: (e) => { l.label = e.target.value; show(); } })), h('div', { cls: 'grow' }, input({ value: l.url, placeholder: 'https://…', 'aria-label': 'Link address', oninput: (e) => { l.url = e.target.value; } })), button('', () => { ui.links.splice(i, 1); drawLinks(); show(); }, { ico: 'trash', cls: 'danger icon', title: 'Remove link' }))),
    h('div', null, button('Add a link', () => { ui.links.push({ label: '', url: '' }); drawLinks(); }, { ico: 'plus' })));
  drawLinks();
  const logo = (where, title, help) => {
    const img = h('img', { src: '/api/logo?' + Date.now(), alt: 'Current logo' });
    const f = h('input', { type: 'file', accept: 'image/png,image/jpeg', hidden: true, onchange: async () => { if (!f.files[0]) return; const fd = new FormData(); fd.append('file', f.files[0]); try { await api('logo/' + where, fd); img.src = '/api/logo?' + Date.now(); toast('Logo saved'); } catch (e) { toast(e.message, true); } f.value = ''; } });
    return h('div', { cls: 'stack tight' }, h('h3', null, title), h('div', { cls: 'logo-box' }, img), h('p', { cls: 'muted small' }, help), h('div', null, button('Choose an image', () => f.click()), f));
  };
  const reset = () => ask('Reset the look?', 'Colours, menu order, links and custom CSS go back to how they came.', 'Reset', async () => { const r = await api('ui', {}); kept = true; applyUi(r.ui); await customize(el, ctx); drawNav(); }, { danger: true });
  fill(el, head('Customize', 'You see changes at once. They are kept only when you save.', button('Reset', reset), button('Save changes', save, { cls: 'primary', busy: 'Saving…' })),
    h('div', { cls: 'grid' }, h('div', { cls: 'c6 stack' },
      card('Look', h('div', { cls: 'stack' }, h('div', { cls: 'field' }, h('span', { cls: 'lbl' }, 'Main colour'), sw), h('div', { cls: 'form' }, field('Theme', select([['auto', 'Same as Windows'], ['light', 'Light'], ['dark', 'Dark']], ui.theme, { onchange: put('theme') })), field('Spacing', select([['comfortable', 'Comfortable'], ['compact', 'Compact']], ui.density, { onchange: put('density') })), field('Text size', range('fontSize', 13, 19)), field('Corner roundness', range('radius', 0, 24))))),
      card('Name', h('div', { cls: 'form' }, field('App name', input({ value: ui.appName, maxlength: 40, oninput: put('appName') })), field('Line under the name', input({ value: ui.tagline, maxlength: 60, oninput: put('tagline') })))),
      card('Slip logo', logo('slips', 'Printed on every slip and report', 'PNG or JPG. The old one is kept in the backups folder. New slips use it after a restart.')),
      card('Dashboard', h('div', null, Object.entries(WIDGETS).map(([k, t]) => check(t, ui.widgets[k], (v) => { ui.widgets[k] = v; }))))),
    h('div', { cls: 'c6 stack' }, card('Menu', h('p', { cls: 'muted' }, 'Untick a page to hide it. Use the arrows to change the order.'), menu),
      card('Start', h('div', { cls: 'form' }, field('First page', select(PAGES.map((p) => [p.id, p.title]), ui.startPage, { onchange: (e) => { ui.startPage = e.target.value; } })), field('Refresh status every (seconds)', input({ inputmode: 'numeric', value: String(ui.refreshSeconds), onchange: (e) => { ui.refreshSeconds = +e.target.value; } })))),
      card('Your own links', links), card('Custom CSS', field('For anything the options above do not cover', h('textarea', { rows: 8, cls: 'mono', spellcheck: 'false', oninput: put('customCss') }, ui.customCss), { help: 'Example: .kpi.lead { background: #14532d; }' })))));
}
