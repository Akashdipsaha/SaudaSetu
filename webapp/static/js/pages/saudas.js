import { h, fill, icon, api, query, button, dialog, ask, field, input, select, tabs, table, head, card, pill, empty, n, day, when, ago, slipView, getFile, toast, copy } from '../core.js';

const name = () => { try { return localStorage.getItem('myName') || ''; } catch { return ''; } };
const keepName = (v) => { try { localStorage.setItem('myName', v); } catch { /* private window */ } };

// ------------------------------------------------------------ New sauda --
export async function book(el, ctx) {
  const F = [['broker', 'Broker name', { list: 'dl-brokers' }], ['price', 'Basis price (as per SB TD5)', { inputmode: 'decimal' }], ['qty', 'Quantity (Qtl)', { inputmode: 'decimal' }], ['lorries', 'No. of lorries', { inputmode: 'numeric' }],
    ['mukam', 'Area or mukam (optional)', { list: 'dl-mukams' }], ['grade', 'Grade (optional)', {}], ['delivery', 'Delivery date (optional)', { type: 'date' }], ['premium', 'Premium (optional)', { inputmode: 'decimal' }]];
  const LABEL = { broker: 'Broker Name', price: 'Basis Price', qty: 'Quantity (in QTL)', lorries: 'No. of Lorries', mukam: 'Area/Mukam', grade: 'Grade', delivery: 'Delivery Date', premium: 'Premium' };
  const inp = Object.fromEntries(F.map(([k, , p]) => [k, input(p)]));
  const dlB = h('datalist', { id: 'dl-brokers' }), dlM = h('datalist', { id: 'dl-mukams' });
  let t; inp.broker.addEventListener('input', () => { clearTimeout(t); t = setTimeout(async () => {
    if (inp.broker.value.trim().length < 2) return;
    try { fill(dlB, (await api('brokers/search?' + query({ q: inp.broker.value }))).rows.map((b) => h('option', { value: b.name }, b.code))); } catch { /* typing still works */ }
  }, 250); });
  api('mukams').then((d) => fill(dlM, d.rows.map((m) => h('option', { value: m })))).catch(() => {});
  const text = h('textarea', { rows: 11, 'aria-label': 'Broker message', placeholder: 'Paste the WhatsApp message here' });
  let mode = 'form';
  const formBox = h('div', { cls: 'form' }, F.map(([k, l]) => field(l, inp[k])), dlB, dlM);
  const textBox = h('div', { cls: 'stack tight', hidden: true }, text, h('div', null, button('Copy the format for brokers', async () => copy((await api('booking/template')).template, 'Format'))));
  const out = h('div', { 'aria-live': 'polite' }, h('div', { cls: 'card' }, empty('No draft yet', 'Fill in the details and press Check details. Nothing goes to SAP until you confirm.')));

  const compose = () => F.map(([k], i) => { let v = inp[k].value.trim(); if (k === 'delivery' && v) v = day(v); return v || i < 4 ? `${i + 1}. ${LABEL[k]}: ${v}` : ''; }).filter(Boolean).join('\n');
  async function checkIt() {
    const d = await api('booking/draft', { text: mode === 'form' ? compose() : text.value });
    if (ctx.alive()) draft(d);
  }
  function draft(d) {
    const s = d.sauda, target = ctx.app.status?.target || 'SAP';
    const facts = [['Broker', s.broker_name || s.broker_text], ['Broker code', s.broker_code], ['Basis price', s.price != null && `₹${n(s.price)}`], ['Quantity', s.qty_qtl != null && `${n(s.qty_qtl)} Qtl`], ['Lorries', n(s.lorries)], ['Area or mukam', s.mukam || s.area_group || s.mukam_text], ['Grade', s.grade], ['Delivery', s.delivery_date], ['Premium', s.premium != null && `₹${n(s.premium)}`]];
    const who = input({ value: name(), autocomplete: 'name' });
    const problems = [d.missing.length && `Missing: ${d.missing.join(', ')}`, ...d.errors].filter(Boolean).map((x) => x.replaceAll('*', ''));
    const confirm = (force) => async () => {
      if (who.value.trim().length < 2) { whoF.setError('Enter your name, so the record shows who booked it.'); who.focus(); return; }
      keepName(who.value.trim());
      const r = await api('booking/confirm', { draft: d.draft, by: who.value.trim(), force });
      if (r.ok) done(r); else if (r.uncertain) uncertain(r); else fill(msg, h('div', { cls: 'note bad' }, h('b', null, 'SAP did not create the sauda. '), r.error));
    };
    const uncertain = (r) => fill(act, h('div', { cls: 'note warn stack tight' }, h('b', null, 'SAP did not answer, so this sauda may or may not exist.'), h('p', null, 'Look for it in SAP first. Book it again only if it is not there.'), h('p', { cls: 'muted small wrap' }, r.error),
      button('It is not in SAP. Book it again', confirm(true), { cls: 'danger', busy: 'Booking…' })));
    const whoF = field('Your name', who), msg = h('div');
    const act = h('div', { cls: 'stack' }, whoF, msg, button(`Create sauda in SAP ${target}`, confirm(false), { cls: 'primary', busy: 'Creating in SAP…' }));
    fill(out, card(d.ready ? 'Check and confirm' : 'Some details need fixing', h('div', { cls: 'stack' },
      problems.length > 0 && h('div', { cls: 'note bad' }, h('ul', { style: 'margin:0' }, problems.map((x) => h('li', null, x)))),
      d.warnings.length > 0 && h('div', { cls: 'note warn' }, h('b', null, 'Please check'), h('ul', null, d.warnings.map((x) => h('li', null, x)))),
      h('dl', { cls: 'facts' }, facts.filter(([, v]) => v).map(([a, b]) => h('div', null, h('dt', null, a), h('dd', null, b)))),
      d.ready && act)));
  }
  function done(r) {
    const slip = r.image && slipView(r.image, r.filename);
    fill(out, card(`Sauda ${r.no} created`, h('div', { cls: 'stack' }, r.duplicate && h('div', { cls: 'note' }, 'This sauda was already booked. No second one was made.'),
      h('div', { cls: 'note' }, 'The slip is not sent on WhatsApp from here. Download it and send it to the broker.'),
      slip || h('div', { cls: 'note warn' }, `The sauda is in SAP, but the slip could not be drawn. ${r.slipError}`), h('div', { cls: 'row' }, h('a', { cls: 'btn', href: '#/saudas' }, 'See all saudas'), button('Book another', () => book(el, ctx))))));
    if (slip) ctx.onLeave(slip.free);
  }
  const act = h('div', { style: 'margin-top:20px' }, button('Check details', checkIt, { cls: 'primary', busy: 'Checking…' }));
  fill(el, head('New sauda', 'Checked against SAP master data exactly like a WhatsApp request.'), h('div', { cls: 'grid' },
    h('div', { cls: 'c7' }, h('div', { cls: 'card' }, tabs([['form', 'Fill in a form'], ['text', 'Paste a message']], mode, (m) => { mode = m; formBox.hidden = m !== 'form'; textBox.hidden = m !== 'text'; }), formBox, textBox, act)), h('div', { cls: 'c5' }, out)));
}

// --------------------------------------------------------------- Saudas --
export async function saudas(el, ctx) {
  const st = { from: ago(30), to: ago(0), q: ctx.args[0] || '', show: 'active' };
  const from = input({ type: 'date', value: st.from }), to = input({ type: 'date', value: st.to }), q = input({ type: 'search', value: st.q, placeholder: 'Number, broker, mukam or grade' });
  const show = select([['active', 'Active'], ['deleted', 'Deleted'], ['all', 'All']], 'active');
  const list = h('div'); let shown = 100, seq = 0;
  const args = () => query({ from: from.value, to: to.value, q: q.value.trim(), show: show.value });
  const load = async () => {
    const my = ++seq; fill(list, h('p', { cls: 'muted' }, 'Loading saudas…'));
    try { const d = await api('saudas?' + args(), undefined, { signal: ctx.signal }); if (my === seq) draw(d); }
    catch (e) { if (e.name !== 'AbortError' && my === seq) fill(list, h('div', { cls: 'note bad' }, e.message)); }
  };
  function draw(d) {
    const live = d.rows.filter((r) => !r.deleted), sum = (k) => live.reduce((a, r) => a + r[k], 0);
    fill(list, d.source !== 'sql' && h('div', { cls: 'note warn banner' }, d.source === 'neon' ? 'SQL Server is down. This list comes from the Neon backup.' : 'The database is not reachable. This list shows only what is stored on this PC.'),
      h('div', { cls: 'card' }, h('header', null, h('h2', null, `${n(live.length)} saudas`), h('span', { cls: 'muted' }, `${n(sum('qty'))} Qtl, ${n(sum('lorries'))} lorries`)),
        d.rows.length ? table([
          { t: 'Sauda no', cls: 'mono nowrap', get: (r) => r.no }, { t: 'Date', cls: 'nowrap', get: (r) => day(r.day) },
          { t: 'Broker', get: (r) => [r.broker, r.deleted && h('div', { cls: 'small muted' }, `Deleted by ${r.deletedBy}: ${r.deleteReason}`)] },
          { t: 'Qty (Qtl)', num: true, get: (r) => n(r.qty) }, { t: 'Lorries', num: true, get: (r) => n(r.lorries) }, { t: 'Price', num: true, get: (r) => n(r.price) },
          { t: 'Mukam', get: (r) => r.mukam || r.area }, { t: 'Grade', get: (r) => r.grade }, { t: 'Booked by', get: (r) => r.bookedBy },
          { sr: 'Actions', cls: 'nowrap num', get: (r) => (r.deleted ? button('Restore', () => change(r, true)) : [button('Slip', () => slip(r)), ' ', button('', () => change(r), { ico: 'trash', cls: 'danger icon', title: `Delete sauda ${r.no}` })]) },
        ], d.rows.slice(0, shown), (r) => ({ cls: r.deleted ? 'off' : '' })) : empty('No saudas found', 'Try a longer period or a different search.'),
        d.rows.length > shown && h('p', { style: 'text-align:center;padding-top:36px' }, button(`Show more (${n(d.rows.length - shown)} left)`, () => { shown += 200; draw(d); }))));
  }
  async function slip(r) { const d = await api(`saudas/${r.no}/slip`); const v = slipView(d.image, d.filename); dialog(`Sauda ${r.no}`, v, { onclose: v.free }); }
  function change(r, back) {
    const who = input({ value: name() }), why = input({});
    ask(back ? `Restore sauda ${r.no}?` : `Delete sauda ${r.no}?`, back ? 'It returns to reports and totals, and SAP is told to clear its Deleted mark.' : `${r.broker}, ${n(r.qty)} Qtl. It leaves reports, totals and slips, and SAP marks it deleted. You can restore it later.`,
      back ? 'Restore sauda' : 'Delete sauda', async () => { await api(`saudas/${r.no}/${back ? 'restore' : 'delete'}`, { by: who.value, reason: why.value }); keepName(who.value); toast(back ? 'Sauda restored' : 'Sauda deleted'); load(); },
      { danger: !back, extra: h('div', { cls: 'stack' }, field('Your name', who), field('Reason', why)) });
  }
  const sync = () => ask('Match SAP with the database?', 'Every deleted and restored sauda is checked in SAP, and any Deleted mark that does not match is corrected there. This may take a few minutes.', 'Check and correct', async () => {
    const { result: r } = await api('sap/sync-deleted', {});
    dialog('SAP check finished', h('dl', { cls: 'facts' }, [['Checked', r.checked], ['Already correct', r.already_ok], ['Marked deleted', r.fixed_deleted], ['Set back to active', r.fixed_restored], ['Not in SAP', r.not_in_sap], ['Could not check', r.errors]].map(([a, b]) => h('div', null, h('dt', null, a), h('dd', null, n(b || 0))))));
  });
  let t; q.addEventListener('input', () => { clearTimeout(t); t = setTimeout(load, 350); });
  [from, to, show].forEach((x) => x.addEventListener('change', load));
  fill(el, head('Saudas', null, button('Match SAP deletions', sync), button('Export to Excel', () => getFile('saudas.xlsx?' + args()), { ico: 'down', busy: 'Exporting…' })),
    h('div', { cls: 'card form', style: 'margin-bottom:18px' }, field('Search', q), field('From', from), field('To', to), field('Show', show)), list);
  await load();
}

// ------------------------------------------------------------- Requests --
const ST = { pending: ['Waiting', 'warn'], booked: ['Booked', 'good'], denied: ['Denied', 'bad'], expired: ['Expired', ''], cancelled: ['Cancelled', ''], draft: ['Broker is confirming', ''] };
export async function requests(el, ctx) {
  let rows = [], want = 'all', last = '';
  const list = h('div');
  const draw = () => {
    const r = rows.filter((x) => want === 'all' || x.status === want);
    fill(list, h('div', { cls: 'card' }, r.length ? table([
      { t: 'No', cls: 'nowrap', get: (x) => `#${x.no}` }, { t: 'Received', cls: 'nowrap', get: (x) => when(x.receivedAt) }, { t: 'Broker', get: (x) => [x.broker, x.requester && x.requester !== x.broker && h('div', { cls: 'muted small' }, `Sent by ${x.requester}`)] },
      { t: 'Qty (Qtl)', num: true, get: (x) => n(x.qty) }, { t: 'Lorries', num: true, get: (x) => n(x.lorries) }, { t: 'Price', num: true, get: (x) => n(x.price) },
      { t: 'Status', get: (x) => [pill(...(ST[x.status] || [x.status || 'Unknown', ''])), x.by && h('div', { cls: 'muted small' }, x.by), x.reason && h('div', { cls: 'muted small wrap' }, x.reason)] },
      { t: 'Sauda no', cls: 'mono', get: (x) => x.saudaNo && h('a', { href: '#/saudas/' + x.saudaNo }, x.saudaNo) },
      { sr: 'Message', cls: 'num', get: (x) => button('Message', () => dialog(`Request #${x.no}`, h('div', { cls: 'note pre wrap' }, x.raw || 'No text was kept.'))) },
    ], r) : empty('No requests here', 'Requests from brokers on WhatsApp appear here by themselves.')));
  };
  const load = async () => { const d = await api('requests', undefined, { signal: ctx.signal }); const s = JSON.stringify(d.rows); if (s !== last) { last = s; rows = d.rows; draw(); } };
  fill(el, head('Requests', 'What brokers have sent in the last two days. Heads approve or deny them on WhatsApp.'), tabs([['all', 'All'], ['pending', 'Waiting'], ['booked', 'Booked'], ['denied', 'Denied'], ['expired', 'Expired']], want, (v) => { want = v; draw(); }), list);
  await load(); ctx.every(5000, load);
}
