import { h, fill, api, query, button, field, input, tabs, table, head, card, pill, empty, n, day, when, ago, blobUrl, download, toast, select } from '../core.js';
import { schedPill } from './dashboard.js';

const KINDS = [['sauda', 'Sauda report', 'Every sauda booked in the period', 0], ['pending', 'Pending POs', 'One broker, balance to deliver', 1], ['arrival', 'Arrivals', 'One broker, lorries received', 1], ['mr', 'MR report', 'One broker, settled MRs', 1],
  ['pendmr', 'Pending MRs', 'One broker, not settled yet', 1], ['mr_all', 'MR report, all brokers', 'Everything settled in the period', 0], ['pendmr_all', 'Pending MRs, all brokers', 'Everything not settled yet', 0]];

export async function reports(el, ctx) {
  let kind = 'sauda', url;
  const from = input({ type: 'date', value: ago(0) }), to = input({ type: 'date', value: ago(0) }), broker = input({ list: 'dl-rb', placeholder: 'Name or SAP code' }), dl = h('datalist', { id: 'dl-rb' });
  let t; broker.addEventListener('input', () => { clearTimeout(t); t = setTimeout(async () => { if (broker.value.trim().length > 1) try { fill(dl, (await api('brokers/search?' + query({ q: broker.value }))).rows.map((b) => h('option', { value: b.name }, b.code))); } catch { /* typing still works */ } }, 250); });
  const bf = field('Broker', broker), out = h('div', { 'aria-live': 'polite' });
  const choices = h('div', { cls: 'choices' }, KINDS.map(([id, t1, t2, b]) => h('button', { type: 'button', cls: 'choice', 'data-id': id, 'aria-pressed': String(id === kind), onclick: () => {
    kind = id; bf.hidden = !b; [...choices.children].forEach((c) => c.setAttribute('aria-pressed', String(c.dataset.id === id)));
    if (id !== 'sauda' && from.value === ago(0) && to.value === ago(0)) { from.value = ''; to.value = ''; } else if (id === 'sauda' && !from.value) { from.value = ago(0); to.value = ago(0); }
  } }, h('b', null, t1), h('span', { cls: 'muted small' }, t2))));
  bf.hidden = true;
  const quick = (l, a, b) => button(l, () => { from.value = a; to.value = b; });
  const first = ago(0).slice(0, 8) + '01';
  const make = async () => {
    const d = await api('reports', { kind, from: from.value, to: to.value, broker: broker.value }, { signal: ctx.signal });
    if (!ctx.alive()) return;
    if (url) URL.revokeObjectURL(url); url = blobUrl(d.pdf, 'application/pdf');
    fill(out, h('section', { cls: 'card' }, h('header', null, h('h2', null, 'Your report'), button('Download PDF', () => download(url, d.filename), { ico: 'down', cls: 'primary' })),
      d.caption && h('p', { cls: 'pre muted', style: 'margin-bottom:12px' }, d.caption.replaceAll('*', '')), h('iframe', { cls: 'pdf', src: url, title: 'Report preview' })));
    out.scrollIntoView({ behavior: 'smooth' });
  };
  ctx.onLeave(() => url && URL.revokeObjectURL(url));
  const rec = h('div');
  fill(el, head('Reports', 'The same PDFs the bot sends on WhatsApp, made on demand.'), h('div', { cls: 'stack' }, h('div', { cls: 'card stack' }, choices, h('div', { cls: 'form' }, bf, field('From', from), field('To', to)),
    h('div', { cls: 'row' }, quick('Today', ago(0), ago(0)), quick('Yesterday', ago(1), ago(1)), quick('Last 7 days', ago(6), ago(0)), quick('This month', first, ago(0)), quick('No dates', '', ''), h('span', { cls: 'grow' }), button('Make report', make, { cls: 'primary', busy: 'Making the report…' })), h('p', { cls: 'muted small' }, 'Without dates, each report uses its usual period from Settings.'), dl), out, rec));
  const d = await api('recipients', undefined, { signal: ctx.signal });
  const NAMES = { 'report.txt': ['Phone numbers', 'One number per line with country code.'], 'report_send.txt': ['WhatsApp ids', 'One @lid per line. Phone numbers work here too.'] };
  fill(rec, card('Who gets the daily report', h('p', { cls: 'muted', style: 'margin-bottom:14px' }, 'When a Head types "send" on WhatsApp, the day\'s report goes to everyone here. Lines starting with # are notes.'),
    h('div', { cls: 'form' }, d.files.map((f) => { const ta = h('textarea', { rows: 8, cls: 'mono' }, f.text); return h('div', { cls: 'stack tight' }, field(NAMES[f.name][0], ta, { help: NAMES[f.name][1] }), h('div', null, button('Save list', async () => { await api('recipients', { name: f.name, text: ta.value }); toast('List saved'); }))); }))));
}

export async function schedule(el, ctx) {
  const box = h('div');
  const load = async () => {
    const d = await api('schedule', undefined, { signal: ctx.signal }), off = d.arrival === 'none';
    fill(box, h('div', { cls: 'grid' }, h('section', { cls: 'card c7 top' }, h('header', null, h('h2', null, 'Daily sauda report'), h('a', { cls: 'btn', href: '#/contacts/management' }, 'Change people and times')),
      d.rows.length ? table([{ t: 'Time', get: (r) => r.time }, { t: 'Name', get: (r) => r.name }, { t: 'Today', get: (r) => schedPill(r.state) }], d.rows) : empty('Nobody is scheduled', 'Add people with a report time to the Management list.')),
    h('div', { cls: 'c5 stack' }, h('section', { cls: 'card' }, h('header', null, h('h2', null, 'Arrival report to brokers'), pill(off ? 'Off' : 'On', off ? '' : 'good')), h('p', null, off ? 'Brokers do not get a daily arrival report.' : `Every broker with Send slip on gets their own arrivals at ${d.arrival}.`)),
      h('section', { cls: 'card' }, h('header', null, h('h2', null, 'Settled MRs to brokers'), pill(d.mrLive.on ? 'On' : 'Off', d.mrLive.on ? 'good' : '')), h('p', null, d.mrLive.on ? `Checked every ${d.mrLive.every} minutes, from ${d.mrLive.from} to ${d.mrLive.to}.` : 'Settled MRs are not sent by themselves.')),
      h('a', { cls: 'btn', href: '#/settings/reports' }, 'Change these times'))));
  };
  fill(el, head('Schedule', 'What SaudaSetu sends by itself. The bot must be connected at that time, or it catches up the same day.'), box);
  await load(); ctx.every(15000, load);
}

const words = (k) => { const s = String(k).replaceAll('_', ' '); return s[0]?.toUpperCase() + s.slice(1); };
export async function activity(el, ctx) {
  const from = input({ type: 'date', value: ago(1) }), to = input({ type: 'date', value: ago(0) }), who = input({ type: 'search', placeholder: 'Name or number' }), kind = select([['', 'Everything']], '');
  const list = h('div'); let rows = [];
  const draw = () => {
    const r = rows.filter((x) => !kind.value || x.kind === kind.value).slice(0, 300);
    fill(list, h('div', { cls: 'card' }, r.length ? table([{ t: 'Time', cls: 'nowrap', get: (x) => when(x.ts) }, { t: 'What', get: (x) => words(x.kind) }, { t: 'Who', get: (x) => x.who }, { t: 'Sauda no', cls: 'mono', get: (x) => x.no }, { t: 'Result', get: (x) => x.outcome },
      { t: 'Details', get: (x) => Object.keys(x.detail).length > 0 && h('details', null, h('summary', { cls: 'muted' }, 'Show'), h('div', { cls: 'mono pre wrap' }, JSON.stringify(x.detail, null, 1))) }], r) : empty('Nothing recorded', 'Try a longer period or a different name.')));
  };
  const load = async () => {
    fill(list, h('p', { cls: 'muted' }, 'Loading activity…'));
    try { rows = (await api('activity?' + query({ from: from.value, to: to.value, actor: who.value }), undefined, { signal: ctx.signal })).rows; } catch (e) { if (e.name !== 'AbortError') fill(list, h('div', { cls: 'note warn' }, e.message)); return; }
    const v = kind.value, ks = [...new Set(rows.map((r) => r.kind))].sort(); fill(kind, h('option', { value: '' }, 'Everything'), ks.map((k) => h('option', { value: k, selected: k === v }, words(k)))); draw();
  };
  kind.addEventListener('change', draw); [from, to, who].forEach((x) => x.addEventListener('change', load));
  fill(el, head('Activity', 'Who did what: requests, bookings, slips, reports and changes.'), h('div', { cls: 'card form', style: 'margin-bottom:18px' }, field('From', from), field('To', to), field('Person', who), field('Kind', kind)), list);
  await load();
}
