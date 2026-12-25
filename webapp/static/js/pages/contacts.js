import { h, fill, api, button, dialog, ask, field, input, select, tabs, table, head, pill, empty, n, getFile, toast } from '../core.js';

const L = { name: 'Name', phone: 'Phone number', lid: 'WhatsApp @lid', role: 'Role', active: 'Active', time: 'Report time', code: 'Broker code', send: 'Send slip', codes_x: 'More broker codes', lids_x: 'More @lids', phones_x: 'More phone numbers', remarks: 'Remarks' };
const HELP = { phone: 'With country code. Separate several with commas.', lid: 'The full id, ending in @lid.', code: 'The SAP vendor number.', codes_x: 'If this number also books for other brokers.', phones_x: 'The slip goes to every number.', time: 'The daily report is sent at this time.', send: 'Off blocks this broker completely: no slip and no access.' };
const ROLE = { head: 'Approves and books', viewer: 'Sees everything', broker: 'Own saudas only', master_broker: 'Requests for any broker', none: 'No access' };
const INTRO = { users: 'People who may use the bot, and what each may do.', brokers: 'Who may send requests, and where each slip goes.', management: 'People who get the daily report at their own time.' };

export function editRow(which, d, row, done) {
  const ins = {}, fs = {};
  const flag = which === 'brokers' ? 'send' : 'active';
  const form = h('div', { cls: 'form' }, d.fields.filter((k) => k !== flag).map((k) => {
    const v = row?.[k] || '';
    ins[k] = k === 'role' ? select([['', 'Choose a role'], ...new Set([...d.roles, ...(v && !d.roles.includes(v) ? [v] : [])])], v) : input({ value: v, type: k === 'time' ? 'time' : 'text' });
    return (fs[k] = field(k === 'name' && which === 'brokers' ? 'Broker name, as in SAP' : L[k], ins[k], { help: HELP[k], wide: k === 'name' }));
  }));
  let on = row ? row.on !== false : true;
  const box = h('label', { cls: 'check' }, h('input', { type: 'checkbox', checked: on, onchange: (e) => { on = e.target.checked; } }), h('span', null, h('b', null, which === 'brokers' ? 'Allowed, and gets slips' : 'Active'), h('br'), h('span', { cls: 'muted small' }, which === 'brokers' ? HELP.send : 'Off keeps the row but blocks the person.')));
  const dlg = dialog(row?.row ? `Change ${row.name || row.code}` : { users: 'Add a user', brokers: 'Add a broker', management: 'Add to Management' }[which], h('div', { cls: 'stack' }, form, box), { actions: [button('Save', async () => {
    Object.values(fs).forEach((f) => f.setError(''));
    const values = Object.fromEntries(Object.entries(ins).map(([k, i]) => [k, i.value])); values[flag] = on ? 'Y' : 'N';
    try { await api('contacts/' + which, { row: row?.row ?? null, finger: row?.finger, values }); }
    catch (e) { const er = e.data?.fields; if (!er) { if (/reloaded/.test(e.message)) { dlg.close(); done(); } throw e; } Object.entries(er).forEach(([k, t]) => fs[k]?.setError(t)); ins[Object.keys(er)[0]]?.focus(); return; }
    dlg.close(); toast('Saved. The bot uses it within seconds.'); done();
  }, { cls: 'primary', busy: 'Saving…' })] });
}

export default async function contacts(el, ctx) {
  let which = ['users', 'brokers', 'management'].includes(ctx.args[0]) ? ctx.args[0] : 'users', d, seq = 0;
  const list = h('div'), q = input({ type: 'search', placeholder: 'Name, number or code', 'aria-label': 'Search contacts' });
  const load = async () => { const my = ++seq; const r = await api('contacts/' + which, undefined, { signal: ctx.signal }); if (my === seq) { d = r; draw(); } };
  const remove = (r) => ask(`Remove ${r.name || r.code}?`, 'The row is cleared from the workbook. To block someone but keep the record, switch them off instead.', 'Remove', async () => { try { await api('contacts/' + which, { row: r.row, finger: r.finger, delete: true }); toast('Removed'); } finally { load(); } }, { danger: true });
  function draw() {
    const s = q.value.trim().toLowerCase(), rows = d.rows.filter((r) => !s || d.fields.some((k) => r[k].toLowerCase().includes(s)));
    const c = { name: { t: which === 'brokers' ? 'Broker' : 'Name', get: (r) => [r.name || '(no name)', r.remarks && h('div', { cls: 'muted small' }, r.remarks)] }, contact: { t: 'Phone or @lid', cls: 'wrap', get: (r) => [r.phone, r.phones_x, r.lid, r.lids_x].filter(Boolean).map((x) => h('div', { cls: 'mono' }, x)) },
      on: { t: 'Status', get: (r) => pill(r.on ? 'On' : 'Off', r.on ? 'good' : '') }, act: { sr: 'Actions', cls: 'nowrap num', get: (r) => [button('Edit', () => editRow(which, d, r, load)), ' ', button('', () => remove(r), { ico: 'trash', cls: 'danger icon', title: `Remove ${r.name || r.code}` })] } };
    const cols = { users: [c.name, c.contact, { t: 'Role', get: (r) => [r.role || 'No role', h('div', { cls: r.access === 'none' ? 'bad small' : 'muted small' }, ROLE[r.access] || '')] }, c.on, c.act], brokers: [{ t: 'Code', cls: 'mono', get: (r) => [r.code, r.codes_x && h('div', { cls: 'muted small' }, `+ ${r.codes_x}`)] }, c.name, c.contact, c.on, c.act], management: [c.name, c.contact, { t: 'Report time', get: (r) => r.time }, c.on, c.act] }[which];
    fill(list, h('p', { cls: 'muted', style: 'margin-bottom:12px' }, INTRO[which]), h('div', { cls: 'card' }, h('header', null, h('h2', null, `${n(rows.length)} ${rows.length === 1 ? 'row' : 'rows'}`), h('div', { style: 'width:min(280px,100%)' }, q), button('Add', () => editRow(which, d, null, load), { ico: 'plus', cls: 'primary' })),
      rows.length ? table(cols, rows, (r) => ({ cls: r.on ? '' : 'off' })) : empty(s ? 'No match' : 'Nobody here yet', s ? 'Try a shorter search.' : INTRO[which])));
    if (s || focus) { q.focus(); focus = false; }
  }
  let focus = false; q.addEventListener('input', () => { focus = true; draw(); });
  const verify = async () => {
    const r = await api('contacts-check'), all = [...r.missing.map((x) => `The sheet "${x}" is missing.`), ...r.badRoles.map((x) => `${x.name} has the role "${x.role_text || 'blank'}", which gives no access.`), ...r.warnings.map((x) => x.replace(/^[^\w(]+/, ''))];
    dialog('Contacts check', all.length ? h('div', { cls: 'note warn' }, h('ul', { style: 'margin:0' }, all.map((x) => h('li', null, x)))) : h('div', { cls: 'note good' }, 'Everything looks right.'), { big: all.length > 0 });
  };
  fill(el, head('Contacts', 'Saved straight into Sauda_Contacts.xlsx. Close the workbook in Excel before you save here.', button('Check for problems', verify, { busy: 'Checking…' }), button('Download workbook', () => getFile('contacts.xlsx'), { ico: 'down' })),
    tabs([['users', 'Users'], ['brokers', 'Brokers'], ['management', 'Management']], which, (v) => { which = v; q.value = ''; load().catch((e) => toast(e.message, true)); }), list);
  await load();
}
