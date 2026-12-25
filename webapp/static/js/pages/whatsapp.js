import { h, fill, api, button, ask, table, head, card, pill, empty, n, copy, getFile, toast, field, input } from '../core.js';
import { botState } from './dashboard.js';
import { editRow } from './contacts.js';

export default async function whatsapp(el, ctx) {
  const top = h('div'), box = h('div'); let last = '';
  const run = (a, msg) => async () => { await api('whatsapp/' + a, {}); toast(msg); };
  const relink = () => ask('Link a different phone?', 'The phone linked now is disconnected. The bot answers nobody until a phone scans the new code. Contacts, requests and saudas are kept.', 'Disconnect and show a new code', run('relink', 'Disconnected. A new QR code appears in a few seconds.'), { danger: true });
  ctx.onStatus((s) => {
    const b = s.bot; if (!b) return;
    const qr = b.state === 'qr';
    if (!qr && last === b.state + b.error) return; last = b.state + b.error;
    const TXT = { connected: 'The bot is linked and answering messages.', starting: 'The first start downloads the bot\'s packages, which takes a few minutes.', paused: 'Nobody gets an answer, and scheduled reports wait.', error: b.error, qr: 'On the phone, open WhatsApp, then Settings, Linked devices, Link a device. Scan this code.' };
    fill(top, h('section', { cls: 'card' }, h('header', null, h('h2', null, 'Bot'), pill(...botState(b.state))), h('div', { cls: 'stack' }, h('p', { cls: 'wrap' }, TXT[b.state]),
      qr && h('img', { cls: 'qr', src: '/api/whatsapp/qr.png?' + Date.now(), alt: 'WhatsApp QR code' }), qr && h('p', { cls: 'muted small' }, 'A new code replaces this one by itself every 20 seconds or so.'),
      h('div', { cls: 'row' }, b.state === 'paused' ? button('Start the bot', run('start', 'Starting the bot'), { cls: 'primary' }) : [button('Restart the bot', run('restart', 'Restarting the bot'), { ico: 'refresh', busy: 'Restarting…' }), button('Stop the bot', () => ask('Stop the bot?', 'Brokers and Heads get no answers until you start it again.', 'Stop the bot', run('stop', 'Bot stopped')))], button('Link a different phone', relink, { cls: 'danger' })))));
  });
  let sig = '', all = []; const q = input({ type: 'search', placeholder: 'Name, number or message' }); const rows = h('div');
  const add = async (r) => { const d = await api('contacts/users'); editRow('users', d, { name: r.name, phone: r.phone, lid: r.id.endsWith('@lid') ? r.id : '', role: '', on: true }, load); };
  const draw = () => {
    const s = q.value.toLowerCase(), v = all.filter((r) => !s || `${r.name} ${r.phone} ${r.id} ${r.message}`.toLowerCase().includes(s));
    fill(rows, v.length ? table([{ t: 'Last seen', cls: 'nowrap', get: (r) => r.last }, { t: 'Who', get: (r) => [r.name && h('div', null, r.name), h('div', { cls: 'mono wrap' }, r.phone || r.id), r.phone && r.phone !== r.id.split('@')[0] && h('div', { cls: 'mono small muted wrap' }, r.id)] }, { t: 'Messages', num: true, get: (r) => n(r.count) }, { t: 'Last message', cls: 'wrap', get: (r) => r.message.slice(0, 90) },
      { t: 'Access', get: (r) => (r.role ? pill(r.role.replace('_', ' ').replace(/^./, (c) => c.toUpperCase()), 'good') : pill('None', 'warn')) }, { sr: 'Actions', cls: 'nowrap num', get: (r) => [button('Copy id', () => copy(r.id, 'Id')), ' ', !r.role && button('Give access', () => add(r), { cls: 'primary' })] }], v) : empty('Nobody yet', 'Ask the person to send any message to the bot. They appear here within seconds.'));
  };
  const load = async () => { const d = await api('senders', undefined, { signal: ctx.signal }), k = JSON.stringify(d.rows); if (k !== sig || !all.length) { sig = k; all = d.rows; draw(); } };
  q.addEventListener('input', draw);
  fill(box, card('People who messaged the bot', h('div', { cls: 'row', style: 'margin-bottom:18px;align-items:end' }, h('div', { cls: 'grow' }, field('Search', q)), button('Copy all ids', () => copy(all.map((r) => r.id).join('\n'), 'Ids')), button('Export to Excel', () => getFile('senders.xlsx'), { ico: 'down' })), rows));
  fill(el, head('WhatsApp', 'Link the phone, control the bot, and give new people access.'), h('div', { cls: 'stack' }, top, box));
  await load(); ctx.every(3000, load);
}
