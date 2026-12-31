import { h, fill, icon, api, head, card, pill, select, empty, n, day, when, button } from '../core.js';

const BOT = { connected: ['Connected', 'good'], qr: ['Scan the QR code', 'warn'], starting: ['Starting', 'warn'], paused: ['Stopped by you', 'warn'], error: ['Not running', 'bad'] };
export const botState = (s) => BOT[s] || ['Unknown', ''];
const SRC = { neon: 'SQL Server is down. These figures come from the Neon backup.', local: 'The database is not reachable. These figures come from this PC only and may be incomplete.' };

export default async function dashboard(el, ctx) {
  const w = ctx.app.ui.widgets;
  let days = 14;
  const flow = h('div', { cls: 'card flow', style: 'margin-bottom:18px' });
  const data = h('div', null, h('p', { cls: 'muted' }, 'Loading figures…'));
  const sched = h('div');
  const pick = select([['7', 'Last 7 days'], ['14', 'Last 14 days'], ['30', 'Last 30 days'], ['90', 'Last 90 days']], '14', { 'aria-label': 'Period', style: 'width:auto', onchange: () => { days = +pick.value; load(); } });
  fill(el, head('Dashboard', null, pick, h('a', { cls: 'btn primary', href: '#/book' }, icon('plus'), 'New sauda')), w.health && flow, data, sched);

  ctx.onStatus((s) => {
    if (!s.bot) return;
    const step = (href, ic, t, [label, tone], sub) => h('a', { href }, h('span', { cls: 't' }, icon(ic), t), h('span', null, pill(label, tone)), h('span', { cls: 'muted small wrap' }, sub));
    fill(flow,
      step('#/whatsapp', 'chat', 'WhatsApp', botState(s.bot.state), s.bot.error || `${n(s.contacts?.users || 0)} users, ${n(s.contacts?.brokers || 0)} brokers`),
      step('#/logs', 'server', 'SaudaSetu', s.service.up ? ['Running', 'good'] : s.service.error ? ['Failed', 'bad'] : ['Starting', 'warn'], s.service.error || `${n(s.masters.brokers)} SAP brokers, ${n(s.masters.mukams)} mukams`),
      step('#/settings', 'send', `SAP ${s.target}`, !s.checked ? ['Checking', 'warn'] : s.push.ok ? ['Ready to book', 'good'] : ['Not reachable', 'bad'], s.push.ok ? `Client ${s.push.client}` : s.push.detail),
      step('#/settings', 'database', 'SQL Server', !s.sql.configured ? ['Not set up', 'warn'] : s.sql.ok ? ['Connected', 'good'] : ['Not reachable', 'bad'], s.sql.ok ? 'Records are saved centrally' : s.sql.neon ? 'New records go to Neon' : 'New records stay on this PC'));
  });

  async function load() {
    const d = await api('overview?days=' + days, undefined, { signal: ctx.signal });
    if (!ctx.alive()) return;
    const kpi = (ic, label, v, sub, lead) => h('div', { cls: 'card kpi' + (lead ? ' lead' : '') }, h('span', { cls: 'ic' }, icon(ic)), h('span', { cls: 'muted' }, label), h('b', null, v), h('span', { cls: 'muted small' }, sub));
    const t = d.today;
    fill(data,
      SRC[d.source] && h('div', { cls: 'note warn banner' }, SRC[d.source]),
      w.kpis && h('div', { cls: 'kpis' },
        kpi('pulse', 'Booked today', `${n(t.qty)} Qtl`, `${n(t.qty / 10)} MT`, true), kpi('list', 'Saudas today', n(t.count), `${n(t.lorries)} lorries`),
        kpi('report', 'Average price', t.qty ? `₹${n(Math.round(t.avg))}` : 'None yet', 'Weighted by quantity, today'),
        kpi('inbox', 'Waiting requests', n(t.waiting), h('a', { href: '#/requests' }, 'See requests'))),
      h('div', { cls: 'grid' },
        w.trend && h('section', { cls: 'card ' + (w.brokers ? 'c8' : 'c12') }, h('header', null, h('h2', null, 'Quantity booked per day'), h('span', { cls: 'muted small' }, 'Quintals')), chart(d.days)),
        w.brokers && h('section', { cls: 'card ' + (w.trend ? 'c4' : 'c12') }, h('header', null, h('h2', null, 'Top brokers'), h('span', { cls: 'muted small' }, 'Quintals')),
          d.brokers.length ? h('div', { cls: 'stack tight' }, d.brokers.map((b) => h('div', { cls: 'hbar' }, h('div', { cls: 'row', style: 'flex-wrap:nowrap' }, h('span', { cls: 'grow wrap' }, b.name), h('b', { cls: 'num' }, n(b.qty))), h('div', { cls: 'bar' }, h('i', { style: `width:${(100 * b.qty) / (d.brokers[0].qty || 1)}%` })))))
            : empty('No saudas in this period', 'Choose a longer period above.')),
        h('section', { cls: 'card c12' }, h('header', null, h('h2', null, 'Latest saudas'), h('a', { href: '#/saudas' }, 'See all')),
          d.latest.length ? h('ul', { cls: 'list' }, d.latest.map((r) => h('li', null, h('a', { href: '#/saudas/' + r.no, cls: 'mono' }, r.no), h('span', { cls: 'grow wrap' }, r.broker), h('span', { cls: 'num' }, `${n(r.qty)} Qtl`), h('span', { cls: 'muted small' }, when(r.bookedAt)))))
            : empty('Nothing booked yet', 'Saudas appear here as soon as they are booked.', h('a', { cls: 'btn', href: '#/book' }, 'New sauda')))));
  }
  try { await load(); } catch (e) { if (e.name === 'AbortError') return; fill(data, h('div', { cls: 'note warn banner' }, e.message, button('Try again', load))); }
  ctx.every(60000, load);
  if (w.schedule) {
    try {
      const s = await api('schedule', undefined, { signal: ctx.signal });
      fill(sched, card('Reports going out today', s.rows.length ? h('ul', { cls: 'list' }, s.rows.map((r) => h('li', null, h('b', { cls: 'num' }, r.time), h('span', { cls: 'grow wrap' }, r.name), schedPill(r.state))))
        : h('p', { cls: 'muted' }, 'Nobody is on the Management list. ', h('a', { href: '#/contacts/management' }, 'Add someone'))));
    } catch { /* shown on its own page */ }
  }
}
export const schedPill = (s) => pill(s === 'GAVE UP' ? 'Failed' : s[0].toUpperCase() + s.slice(1), s.startsWith('sent') ? 'good' : s === 'GAVE UP' ? 'bad' : s.startsWith('retry') ? 'warn' : '');

function chart(rows) {
  const max = Math.max(...rows.map((r) => r.qty));
  if (!max) return empty('No saudas in this period', 'Choose a longer period above.');
  const p = 10 ** Math.floor(Math.log10(max)), top = [1, 2, 2.5, 5, 10].map((k) => k * p).find((v) => v >= max);
  const every = Math.ceil(rows.length / 8), tip = h('div', { cls: 'tip', hidden: true });
  const wrap = h('div', { cls: 'chart' }, [0, 0.5, 1].map((f) => h('div', { cls: 'gl', style: `bottom:calc(26px + (100% - 34px) * ${f})` }, h('span', null, n(top * f)))));
  wrap.append(h('div', { cls: 'bars' }, rows.map((r, i) => {
    const show = () => {
      fill(tip, h('b', null, `${n(r.qty)} Qtl`), h('br'), `${day(r.day)}, ${r.count} sauda${r.count === 1 ? '' : 's'}`);
      tip.hidden = false;
      const x = b.offsetLeft + 48 + b.offsetWidth / 2, half = tip.offsetWidth / 2;
      tip.style.left = Math.max(half, Math.min(wrap.offsetWidth - half, x)) + 'px';
      tip.style.top = Math.max(tip.offsetHeight, 8 + (wrap.offsetHeight - 34) * (1 - r.qty / top) - 6) + 'px';
    };
    const hide = () => { tip.hidden = true; };
    const b = h('button', { type: 'button', 'aria-label': `${day(r.day)}: ${n(r.qty)} quintals`, onmouseenter: show, onfocus: show, onmouseleave: hide, onblur: hide },
      r.qty > 0 && h('i', { style: `height:${(100 * r.qty) / top}%` }), (rows.length - 1 - i) % every === 0 && h('em', null, day(r.day).slice(0, 5)));
    return b;
  })), tip);
  return h('div', null, wrap, h('details', { cls: 'small', style: 'margin-top:10px' }, h('summary', { cls: 'muted' }, 'Show as a table'),
    h('table', null, h('thead', null, h('tr', null, ['Date', 'Saudas', 'Lorries', 'Quintals'].map((t, i) => h('th', { cls: i ? 'num' : '' }, t)))),
      h('tbody', null, rows.map((r) => h('tr', null, h('td', null, day(r.day)), h('td', { cls: 'num' }, r.count), h('td', { cls: 'num' }, n(r.lorries)), h('td', { cls: 'num' }, n(r.qty))))))));
}
