// ============================================================================
// PC4_Sauda WhatsApp bot.
//
// Flow: photo of the Sauda Khatta sheet -> OCR + master matching (broker via
// the SAME vendor master as PC1, area via the area/mukam master) -> numbered
// review -> ROW-ADDRESSED corrections -> OK -> Saudas created via SAP OData.
//
// Correction grammar (stateless: every correction is ONE message, no
// menu-diving -- the right approach for a 27-row sheet):
//     price 7150            date 21-07-26
//     3 broker Panna Lal    3 lorries 4     3 qty 120.5    3 area Amtala
//     add Panna Lal, 4, 120.5, Amtala      del 3           show
//     ok        cancel
// Aliases: b/broker, l/lorries/lorry, q/qty/quantity, a/area. "3.broker x"
// and "3 broker x" both work.
//
// Audit trail: summary.audit records photo/ocr/edits/ok/push (same shape
// as PC1 so the PC3 Audit Center timeline renders it unchanged).
// ============================================================================
import makeWASocket, {
  jidNormalizedUser, decryptPollVote,
  useMultiFileAuthState, DisconnectReason, downloadMediaMessage,
  fetchLatestBaileysVersion, Browsers,
} from './wa_adapter.js';        // WhatsApp Web (whatsapp-web.js) behind the same interface
import axios from 'axios';
import qrcode from 'qrcode-terminal'; // ASCII QR in the console
import QRCode from 'qrcode';           // scannable PNG on disk

// Baileys logs a flood of JSON at its default level -- silence it so the
// terminal shows OUR lines (QR, status) clearly. Same as PC1.
const logger = null;   // the WhatsApp Web transport keeps its own log
import { isAllowed, isAllowedNow, allowedCount, rejectionLogString,
         addToAllowlist, removeFromAllowlist, isAdmin, listAllowed,
         primeAllowlist }
  from './allowlist.js';

// Rate-limited notice to unknown senders: once per 6 hours per chat.
//
// The notice CARRIES THE SENDER'S OWN ID. WhatsApp never shows a person
// their own @lid, so without this the exchange is "I cannot use the bot"
// / "send me your id" / "which id?". Putting it in the message means they
// can forward it straight to the administrator, who pastes it into the
// Users sheet -- or picks it up from the LID Extractor window, where the
// same sender has already appeared.
const _noticeAt = new Map();
// Every unknown sender the administrator has ALREADY been told about.
// Kept in a file beside the bot so a restart does not tell them again --
// one alert per number, ever. Delete told_admin.txt to reset.
const _adminTold = new Set();
let _toldFile = '';          // set once __dirname2 exists (see below)

function _rememberTold(key) {
  _adminTold.add(key);
  try {
    if (!_toldFile) return;
    fs.appendFileSync(_toldFile, key + '\n', 'utf8');
    // Append-only files grow forever. One line per unknown number is
    // small, but this app runs for years -- keep the newest 2000 and
    // rewrite when it drifts past that.
    if (_adminTold.size > 2000) {
      const keep = [..._adminTold].slice(-2000);
      _adminTold.clear();
      for (const k of keep) _adminTold.add(k);
      fs.writeFileSync(_toldFile, keep.join('\n') + '\n', 'utf8');
    }
  } catch (e) {
    console.log(`[notify] could not save told_admin.txt: ${e.message}`);
  }
}

async function unauthorizedNotice(sock, msg, ids, bodyPreview) {
  const id = msg.key.remoteJid;
  const now = Date.now();
  const last = _noticeAt.get(id) || 0;
  if (now - last < 6 * 3600 * 1000) return;   // already told them recently
  _noticeAt.set(id, now);
  // Prune the OLDEST entry when full. The previous code called .clear(),
  // which reset every rate limit at once -- so after a burst of 500
  // strangers everyone became eligible for another notice immediately.
  while (_noticeAt.size > 500) {
    const oldest = [..._noticeAt.entries()]
      .reduce((a, b) => (a[1] <= b[1] ? a : b));
    _noticeAt.delete(oldest[0]);
  }

  const list = (ids && ids.length) ? ids : [id];
  const lid = list.find((x) => /@lid$/i.test(x)) || '';
  const phone = (list.find((x) => /@s\.whatsapp\.net$/i.test(x)) || '')
    .split('@')[0];

  // One id per line, in a monospace block: on WhatsApp that is a single
  // long-press to copy, and it survives being forwarded.
  const idLines = [];
  if (lid) idLines.push(lid);
  if (phone) idLines.push(phone);
  if (!idLines.length) idLines.push(String(id));

  const text = '🙏 Not registered. Forward this to Mundhra Ji.\n'
    + `ID: ${lid || id}` + (phone ? `\nPh: ${phone}` : '');

  // Log it prominently too: the administrator may see this before the
  // person gets round to forwarding anything.
  console.log(`  !! NOT REGISTERED — give this to the administrator: `
    + `${idLines.join('  |  ')}`);

  try {
    await sendTo(sock, msg, { text });
  } catch (e) {
    // sendTo already logged each attempt; note that the person was never
    // actually told, so nobody assumes they were.
    console.log(`  !! could not deliver the registration notice to ${id}`);
  }

  // ---- and tell the administrator, without waiting to be forwarded ----
  // Relying on the stranger to forward their id means the request often
  // never arrives. Every Head gets the id the moment someone tries, in a
  // form that can be pasted straight into the Users sheet. Once per
  // unknown id per DAY, so a broker retrying five times does not become
  // five messages.
  // One alert per number, for good -- not per attempt and not per day.
  // The key is every id this person is known by, so the same human coming
  // back on their @lid after we saw their phone is not reported twice.
  const key = (lid || '') + '|' + (phone || '') + '|' + String(id);
  if (!_adminTold.has(key)) {
    _rememberTold(key);
    const name = (msg.pushName || '').trim();
    const _nn = '🔔 New number: ' + (name ? `*${name}* ` : '')
      + (lid ? `${lid}` : '') + (phone ? ` · ${phone}` : '');
    await notifyIssue(sock, _nn).catch(() => {});   // Support (no Support listed -> the Heads)
  }
}

const SERVICE = process.env.SAUDA_SERVICE_URL || 'http://127.0.0.1:5095';

// ------------------------------------------------------------- sessions --
const sessions = new Map();
const getSession = (id) => {
  if (!sessions.has(id)) sessions.set(id, { state: 'IDLE', summary: null });
  return sessions.get(id);
};
const clearSession = (id) => sessions.delete(id);

function auditLog(session, event, extra = {}) {
  try {
    const s = (session.summary = session.summary || {});
    if (!Array.isArray(s.audit)) s.audit = [];
    s.audit.push({ ts: new Date().toISOString(), src: 'whatsapp',
                   event, ...extra });
    if (s.audit.length > 500) {
      s.audit = s.audit.slice(0, 50).concat(s.audit.slice(-450));
    }
  } catch (_) { /* never break the flow */ }
}

// ------------------------------------------------------------ formatters --
import { buildDraftReview, buildCreated, buildEditConfirmation }
  from './formatters.js';

// --------------------------------------------------------------- helpers --
import crypto from 'crypto';
import fs from 'fs';
import path from 'path';
import { fileURLToPath } from 'url';
const __dirname2 = path.dirname(fileURLToPath(import.meta.url));

// Numbers the administrator has already been told about, kept on disk so
// a restart never re-reports the same person. Delete told_admin.txt to
// start again.
_toldFile = path.resolve(__dirname2, 'told_admin.txt');
try {
  for (const line of fs.readFileSync(_toldFile, 'utf8').split(/\r?\n/)) {
    const t = line.trim();
    if (t && !t.startsWith('#')) _adminTold.add(t);
  }
} catch { /* first run */ }

// =============================================================================
// SEEN USERS  (identical behaviour to PC1_Gatepass)
// -----------------------------------------------------------------------------
// Every unique WhatsApp ID that messages the bot is recorded in
// seen_users.txt -- ALLOWED OR NOT. That is the onboarding path: a new
// operator messages the bot once, is refused, then an admin opens
// seen_users.txt, copies the chatId (usually a <digits>@lid) and pastes it
// into the Users sheet of Sauda_Contacts.xlsx. Authorisation itself is
// decided ONLY by that workbook (see allowlist.js) -- this file is a
// log, never a permission.
// RETENTION: entries older than 7 days are pruned on startup and on every
// write, so the file cannot grow without bound. Anyone pruned reappears the
// next time they message.
// =============================================================================
const SEEN_USERS_FILE = path.resolve(__dirname2, 'seen_users.txt');
const SEEN_USERS_MAX_AGE_MS = 7 * 24 * 60 * 60 * 1000;
const _seenUsers = new Map();

// Local (Indian) time in a human format: "11-07-2026 20:17:43" -- not UTC.
function _localStamp(d = new Date()) {
  const p = (n) => String(n).padStart(2, '0');
  return `${p(d.getDate())}-${p(d.getMonth() + 1)}-${d.getFullYear()} `
       + `${p(d.getHours())}:${p(d.getMinutes())}:${p(d.getSeconds())}`;
}

function _stampSortKey(s) {
  const m = String(s || '')
    .match(/^(\d{2})-(\d{2})-(\d{4}) (\d{2}):(\d{2}):(\d{2})$/);
  if (m) return `${m[3]}-${m[2]}-${m[1]}T${m[4]}:${m[5]}:${m[6]}`;
  return String(s || '');
}

function _stampToMs(s) {
  const m = String(s || '')
    .match(/^(\d{2})-(\d{2})-(\d{4}) (\d{2}):(\d{2}):(\d{2})$/);
  if (m) return new Date(+m[3], +m[2] - 1, +m[1], +m[4], +m[5], +m[6]).getTime();
  const t = Date.parse(String(s || ''));      // legacy ISO lines
  return Number.isFinite(t) ? t : 0;
}

function _loadSeenUsersFile() {
  if (!fs.existsSync(SEEN_USERS_FILE)) return;
  try {
    for (const line of fs.readFileSync(SEEN_USERS_FILE, 'utf8')
                         .split(/\r?\n/)) {
      const parts = line.split(' | ');
      if (parts.length < 4) continue;
      const [first, last, count, chatId, ...rest] = parts;
      if (_stampToMs(last) < Date.now() - SEEN_USERS_MAX_AGE_MS) continue;
      _seenUsers.set(chatId, {
        firstSeen: first,
        lastSeen:  last,
        count:     parseInt(count, 10) || 1,
        lastBody:  rest.join(' | '),
      });
    }
  } catch (e) {
    console.warn('Could not read seen_users.txt:', e.message);
  }
}
_loadSeenUsersFile();

function _pruneSeenUsers() {
  const cutoff = Date.now() - SEEN_USERS_MAX_AGE_MS;
  for (const [chatId, info] of _seenUsers) {
    if (_stampToMs(info.lastSeen) < cutoff) _seenUsers.delete(chatId);
  }
}

function _persistSeenUsers() {
  _pruneSeenUsers();
  const lines = [
    '# Auto-generated by the Sauda bot. Lists every WhatsApp ID that has',
    '# messaged the bot, with first-seen / last-seen timestamps.',
    '# Copy a chatId from here into the Users sheet of Sauda_Contacts.xlsx.',
    '# Format: <first seen> | <last seen> | <count> | <chatId> | '
      + '<phone> | <last message>',
    '',
  ];
  const sorted = [..._seenUsers.entries()].sort(
    (a, b) => _stampSortKey(b[1].lastSeen).localeCompare(
              _stampSortKey(a[1].lastSeen)));
  for (const [chatId, info] of sorted) {
    lines.push(`${info.firstSeen} | ${info.lastSeen} | `
      + `${String(info.count).padStart(4)} | ${chatId} | `
      + `${info.phone || '-'} | ${info.lastBody}`);
  }
  try {
    fs.writeFileSync(SEEN_USERS_FILE, lines.join('\n') + '\n');
    // Mirror beside the exe (launcher sets JUTE_SEEN_EXT) so the operator
    // finds seen_users.txt beside the contacts workbook.
    const ext = (process.env.JUTE_SEEN_EXT || '').trim();
    if (ext) fs.copyFileSync(SEEN_USERS_FILE, ext);
  } catch (e) {
    console.warn('Could not write seen_users.txt:', e.message);
  }
}

function recordSeenUser(chatId, body, phone) {
  const now = _localStamp();
  const truncated = (body || '').slice(0, 60).replace(/[\r\n]+/g, ' ');
  const existing = _seenUsers.get(chatId);
  if (existing) {
    existing.lastSeen = now;
    existing.count += 1;
    existing.lastBody = truncated;
    if (phone && !existing.phone) existing.phone = phone;
  } else {
    _seenUsers.set(chatId, {
      firstSeen: now, lastSeen: now, count: 1, lastBody: truncated,
      phone: phone || '',
    });
    // Just record it. Saying "add them to allow" here was WRONG: this
    // fires for every FIRST-TIME sender, including people who are already
    // in the workbook and fully authorised -- which read like a permission
    // failure and sent everyone hunting the wrong problem. Whether the
    // sender is allowed is decided (and logged) a few lines further down.
    console.log(`👤 first message from ${chatId}`);
  }
  _persistSeenUsers();
}

// Write-through day log: extraction, EVERY edit, and OK all upsert the
// sheet into the service's day store, so 'report' at any moment covers
// the whole day's uploads in their latest state.

// report.txt lives in the PC4 ROOT (auto-created by the service on start;
// the user only adds numbers).
const RECIPIENTS_FILE = path.resolve(__dirname2, '..', 'report.txt');
function readRecipients() {
  try {
    const seen = new Set();
    return fs.readFileSync(RECIPIENTS_FILE, 'utf8').split(/\r?\n/)
      .map((l) => l.trim())
      .filter((l) => l && !l.startsWith('#'))
      .map((l) => l.replace(/\D/g, ''))
      .filter((d) => d.length >= 10 && !seen.has(d) && seen.add(d));
  } catch (_) {
    return [];
  }
}

async function fetchReportPdf(by, dateFrom, dateTo, who) {
  let data;
  try {
    ({ data } = await axios.post(`${SERVICE}/report/generate`,
      { by, date: dateFrom, date_to: dateTo,
        by_name: (who && who.name) || '', role: (who && who.role) || '' },
      { timeout: 90000 }));
  } catch (e) {
    throw new Error('report service unreachable — is the Sauda service '
      + 'running on this PC? (' + e.message + ')');
  }
  if (!data.ok) throw new Error(data.error || 'report failed');
  return { buffer: Buffer.from(data.pdf_b64, 'base64'),
           filename: data.filename, stats: data.stats };
}

// ---- audit outbox: an event that cannot reach the service right now
// (restarting, busy) is kept in audit_outbox.jsonl and sent again every
// minute -- with its ORIGINAL time -- so no audit row is ever lost.
const OUTBOX = path.resolve(__dirname2, 'audit_outbox.jsonl');
const stampNow = () => {
  const d = new Date();
  const p = (n) => String(n).padStart(2, '0');
  return `${d.getFullYear()}-${p(d.getMonth() + 1)}-${p(d.getDate())}T`
    + `${p(d.getHours())}:${p(d.getMinutes())}:${p(d.getSeconds())}`;
};
function _toOutbox(route, body) {
  try { fs.appendFileSync(OUTBOX, JSON.stringify({ route, body }) + '\n', 'utf8'); }
  catch (e) { console.log(`[audit] could not keep event: ${e.message}`); }
}
async function _post(route, body) {
  try {
    await axios.post(`${SERVICE}${route}`, body, { timeout: 8000 });
    return true;
  } catch (_) {
    return false;
  }
}
let _flushing = false;
async function flushOutbox() {
  if (_flushing) return;
  _flushing = true;
  try {
    let text = '';
    try { text = fs.readFileSync(OUTBOX, 'utf8'); } catch { return; }
    const lines = text.split('\n').filter((l) => l.trim());
    if (!lines.length) return;
    // take the file over first: new events go to a fresh file meanwhile
    try { fs.unlinkSync(OUTBOX); } catch { return; }
    let sent = 0;
    const keep = [];
    for (const l of lines) {
      let ev = null;
      try { ev = JSON.parse(l); } catch { continue; }          // a torn line: drop it
      if (keep.length || !(await _post(ev.route, ev.body))) keep.push(l);
      else sent += 1;
    }
    if (keep.length) {
      try { fs.appendFileSync(OUTBOX, keep.join('\n') + '\n', 'utf8'); } catch { /* next round */ }
    }
    if (sent) console.log(`[audit] ${sent} kept event(s) sent${keep.length ? `, ${keep.length} still waiting` : ''}`);
  } finally {
    _flushing = false;
  }
}
setInterval(() => { flushOutbox().catch(() => {}); }, 60_000);
setTimeout(() => { flushOutbox().catch(() => {}); }, 20_000);

async function logEvent(kind, payload) {
  const body = { ts: stampNow(), ...(payload || {}), kind };
  if (!(await _post('/event/log', body))) _toOutbox('/event/log', body);
}

// double-tap guard: one report/send at a time per chat
const _inflight = new Set();

// Show exactly what the bot can see in Sauda_Contacts.xlsx -- the fastest
// way to explain a slip or report that did not arrive.
async function handleContactsCheck(msg, sock) {
  try {
    const { data } = await axios.get(`${SERVICE}/contacts/check`,
                                     { timeout: 20000 });
    if (!data.ok) {
      await reply(sock, msg, `❌ ${data.error}`);
      return;
    }
    const L = ['📗 *Sauda_Contacts.xlsx — what I can see*', ''];
    // THE FILE ITSELF. If the operator has been editing a different copy
    // (the source folder rather than the one beside the exe), nothing they
    // change takes effect -- and nothing else in this report would reveal
    // it. Path and last-saved time make that obvious at a glance.
    L.push(`📄 ${data.file}`);
    if (data.modified) L.push(`   last saved: ${data.modified}`);
    L.push('');
    if ((data.missing_sheets || []).length) {
      L.push(`❌ *Missing sheet(s):* ${data.missing_sheets.join(', ')}`);
      L.push('Add them, or delete the workbook and restart so it is '
        + 'recreated from the template.', '');
    }
    if ((data.bad_roles || []).length) {
      L.push('❌ *Unrecognised Role — these people can do NOTHING:*');
      for (const r of data.bad_roles) {
        L.push(`   ${r.name} — Role "${r.role_text || '(blank)'}"`);
      }
      L.push('Use exactly *Head*, *Viewer* or *Broker*.', '');
    }
    L.push(`*Users (${data.users.length})*`);
    for (const u of data.users) {
      const icon = u.role === 'head' ? '👑'
        : u.role === 'viewer' ? '👁' : u.role === 'broker' ? '📦' : '❌';
      L.push(`  ${icon} ${u.name} — ${u.role_text || '(no role)'}`
        + ` → *${u.role}*`);
      for (const id of u.ids || []) L.push(`       ${id}`);
      if (!(u.ids || []).length) L.push('       (no id — cannot be matched)');
    }
    if (!data.users.length) L.push('  (none — nobody can use the bot)');
    L.push('', `*Brokers (${data.brokers.length} rows)* — slip on booking`);
    for (const x of data.brokers) {
      const codes = (x.codes || []).length ? ` [${x.codes.join(', ')}]` : ' [no code — SAP name lookup]';
      L.push(`  ${x.send ? '✅' : '⛔'} ${x.name}${codes}`);
      if ((x.firms || []).length > 1) L.push(`       also: ${x.firms.slice(1).join(' · ')}`);
      for (const id of x.ids || []) L.push(`       ${id}`);
      if (!(x.ids || []).length) L.push('       (NO NUMBER — slip cannot be sent)');
    }
    if (!data.brokers.length) {
      L.push('  (none — no slip can be auto-sent to any broker)');
    }
    if (data.brokers.length && !data.brokers.some((x) => x.send)) {
      L.push('', '❌ *Every broker row has Send Slip = N* — no broker can use the bot '
        + 'and no slip is sent. Set Y for the brokers who should be live.');
    }
    if ((data.shared || []).length) {
      L.push('', '*Numbers shared by several brokers* — reports combined, broker by broker:');
      for (const sh of data.shared) L.push(`  ${sh.id} → ${sh.firms.join(' · ')}`);
    }
    if ((data.warnings || []).length) {
      L.push('', '*Check these:*');
      for (const w of data.warnings.slice(0, 30)) L.push(`  ${w}`);
      if (data.warnings.length > 30) L.push(`  … +${data.warnings.length - 30} more (see logs)`);
    }
    L.push('', `*Management (${data.management.length})* — daily report`);
    for (const m of data.management) {
      L.push(`  ⏰ ${m.time} — ${m.name}`);
      for (const id of m.ids || []) L.push(`       ${id}`);
    }
    if (!data.management.length) {
      L.push('  ❌ (EMPTY — no scheduled report will EVER be sent. Add a '
        + 'row: Name, phone number, and a time like 18:30.)');
    }
    L.push('', 'A broker or manager needs a *phone number* here; a @lid '
      + 'only works if that person has messaged this bot before.');
    await reply(sock, msg, L.join('\n'));
  } catch (e) {
    await reply(sock, msg, `❌ Could not read the workbook: ${e.message}`);
  }
}

// Head-only diagnostics for the daily scheduled report, so the person
// setting it up can confirm it is configured correctly without waiting
// for the clock to reach the scheduled time.
async function handleScheduleStatus(msg, sock) {
  try {
    const { data } = await axios.get(`${SERVICE}/schedule/status`,
                                     { timeout: 15000 });
    const rows = data.recipients || [];
    if (!rows.length) {
      await reply(sock, msg,
        '📭 No Management recipients.\n'
        + 'Add rows to the Management sheet: name, number, time (18:30).');
      return;
    }
    const lines = ['📋 *Scheduled report — today*', ''];
    for (const r of rows) {
      const icon = r.state.startsWith('sent') ? '✅'
        : r.state === 'GAVE UP' ? '❌'
        : r.state.startsWith('retrying') ? '⏳' : '⏰';
      lines.push(`${icon} ${r.name} — ${r.time} — ${r.state}`);
    }
    lines.push('', 'Type `schedule test` to send it to everyone right now.');
    await reply(sock, msg, lines.join('\n'));
  } catch (e) {
    await reply(sock, msg, `❌ Could not check schedule status: ${e.message}`);
  }
}

async function handleScheduleTest(msg, sock, who) {
  const chatId = msg.key.remoteJid;
  let recipients;
  try {
    const { data } = await axios.get(`${SERVICE}/schedule/test`,
                                     { timeout: 15000 });
    recipients = data.recipients || [];
  } catch (e) {
    await reply(sock, msg, `❌ Could not read the Management sheet: ${e.message}`);
    return;
  }
  if (!recipients.length) {
    await reply(sock, msg,
      '📭 No active recipients in the Management sheet.');
    return;
  }
  await reply(sock, msg,
    `🧪 Test: sending today's report to ${recipients.length} `
    + 'recipient(s) now…');
  let pdf;
  const today = localISO(new Date());
  try {
    pdf = await fetchReportPdf(chatId, today, today, who);
  } catch (e) {
    await reply(sock, msg, `❌ Report build failed: ${e.message}`);
    return;
  }
  const label = fmtD(today);
  if (!Number((pdf.stats || {}).sheets || 0)) {
    await reply(sock, msg, `📭 No saudas booked today (${label}), so nothing was sent.\n`
      + 'On such days Management does not get the report.');
    return;
  }
  const ok = [], bad = [];
  for (const r of recipients) {
    try {
      const rt = await resolveSendJid(sock, r.jid);
      if (!rt.jid) throw new Error(rt.error);
      await sock.sendMessage(rt.jid, {
        document: pdf.buffer, fileName: pdf.filename,
        mimetype: 'application/pdf',
        caption: `📊 *Daily sauda report — ${label}* (test send)\n`
          + `${statsLine(pdf.stats, label)}`,
      });
      ok.push(r.name);
    } catch (e) {
      bad.push(`${r.name} (${e.message})`);
    }
  }
  await audit('schedule_test', who, chatId,
    { delivered: ok, failed: bad, outcome: bad.length ? 'partial' : 'ok' });
  await reply(sock, msg,
    `✅ Test sent to ${ok.length} of ${recipients.length}.`
    + (bad.length ? `\n❌ Failed: ${bad.join(', ')}` : ''));
}


function statsLine(st, label) {
  const qtl = Number(st.qty_qtl || 0);
  return `📊 *${label || st.date}* · ${st.sheets} sauda · `
    + `${st.lorries} lorries · ${qtl} Qtl`
    + (st.sql_ok === false
      ? `\n⚠ *Database NOT read* -- this report may be incomplete. Reason: ${String(st.sql_error || '').slice(0, 160)}`
        + '\nType *status* for details.'
      : '');
}

// ------------------------------------------------------- sender identity --
// A WhatsApp @lid is SCOPED TO THE NUMBER IT IS MESSAGING. The same person
// shows a different @lid to a different business number -- so an id
// captured with the LID Extractor (linked to another phone) will NEVER
// match the one this bot sees, no matter how carefully it was pasted into
// the sheet.
//
// WhatsApp does, however, hand us the person's real phone number alongside
// the @lid (remoteJidAlt / senderPn / participantAlt). Matching on BOTH
// means the sheet works whether it holds the @lid or the phone number, and
// an @lid that belongs to a different bot simply does not matter.
function senderIds(msg) {
  const out = [];
  const push = (v) => {
    const s = String(v || '').trim();
    if (s && !out.includes(s)) out.push(s);
  };
  push(msg?.key?.remoteJid);
  push(msg?.key?.remoteJidAlt);
  push(msg?.key?.senderPn);
  push(msg?.key?.participantAlt);
  push(msg?.key?.participantPn);
  push(msg?.senderPn);
  return out;
}

// ---------------------------------------------------------------- roles --
// Who is this sender and what may they do? Asked of the service (which
// reads the Users + Brokers sheets) and cached briefly, so a role change
// in Excel takes effect within seconds without a restart.
const _whoCache = new Map();          // chatId -> { who, at }
async function whoIs(chatId, ids) {
  const c = _whoCache.get(chatId);
  if (c && Date.now() - c.at < 10_000) return c.who;
  const candidates = (ids && ids.length) ? ids : [chatId];
  let last = null;
  for (const id of candidates) {
    try {
      const { data } = await axios.get(`${SERVICE}/contacts/whois`,
        { params: { id }, timeout: 8000 });
      const who = { role: data.role || 'none', name: data.name || '',
                    broker_name: data.broker_name || '',
                    broker_names: Array.isArray(data.broker_names)
                      ? data.broker_names : [],
                    broker_codes: Array.isArray(data.broker_codes)
                      ? data.broker_codes : [],
                    // every broker firm this number belongs to: [{code, name}]
                    firms: Array.isArray(data.firms) ? data.firms : [],
                    support: !!data.support, priority: Number(data.priority) || 1,
                    source: data.source, matched_id: id };
      // Accept the first candidate that yields a real role -- the @lid may
      // be unknown while the phone number behind it is in the sheet.
      if (who.role && who.role !== 'none') {
        _whoCache.set(chatId, { who, at: Date.now() });
        return who;
      }
      last = who;
    } catch {
      /* try the next candidate */
    }
  }
  if (last) {
    _whoCache.set(chatId, { who: last, at: Date.now() });
    return last;
  }
  return c ? c.who : { role: 'none', name: '', broker_name: '', firms: [] };
}

// One audit row per action. Never throws, never blocks the reply.
async function audit(kind, who, chatId, extra = {}) {
  // never throws: the action must not fail because logging did
  const body = { ts: stampNow(), kind, by: chatId, actor_name: (who && who.name) || '',
                 actor_role: (who && who.role) || '', ...extra };
  if (!(await _post('/audit/log', body))) _toOutbox('/audit/log', body);
}

function helpFor(role) {
  if (role === 'broker') {
    return '*menu* — Sauda Confirmation Slip · Sauda Details · Pending POs · Arrival Report · Sauda Format · MR Report\n'
      + '*pending* — pending POs\n'
      + '*mr* — your MRs settled in the last 30 days · *mr 01-10-26 to 07-10-26*\n'
      + '*pending mr* — your MRs not settled yet\n'
      + '*arrival* — latest arrivals · *arrival 24-09-26* · *arrival 01-09-26 to 24-09-26*\n'
      + '*sample* — format (one per broker on this number) · *slip* — latest slip\n'
      + '*prev* / *next* — older / newer · *slip 08-09-26* — by date\n'
      + 'One number for several brokers: every report covers all of them, broker by broker.';
  }
  if (role === 'viewer') {
    return '*menu* — tap menu (asks broker and date)\n'
      + '*requests* — today: waiting / booked / denied\n'
      + '*all* — what still waits for the Head\n'
      + '*pending ram* · *arrival uttam last 10 days* · *mr uttam 1 sep to 30 sep* — any broker\n'
      + '*sauda 2627000065* — a slip\n'
      + '*report today* · *report 01-09-26 to 03-09-26*';
  }
  if (role === 'master_broker') {
    return 'Send the sauda format for ANY broker.\n'
      + 'You get the SAP details first — tap ✅ OK to send to Head.\n'
      + '*sample* — blank format\n'
      + '*menu* — view reports, slips, pending POs, arrivals, MR (like a Viewer)\n'
      + '*delete 2627000019* — delete a booked sauda';
  }
  return HELP_TEXT;
}

// ------------------------------------------------------------ date words --
// "today", "yesterday", "02-09-26", "2 sep", "01-09-26 to 03-09-26",
// "last 7 days", "this week", "this month" -> [YYYY-MM-DD, YYYY-MM-DD]
// LOCAL calendar date as YYYY-MM-DD. Never use toISOString() for a
// date: it converts to UTC first, and in India (UTC+5:30) local midnight
// is 18:30 of the PREVIOUS day in UTC -- which is exactly why
// "report today" was producing yesterday's report.
// A sauda's booking moment in ONE sortable form, whatever way it was
// stored: '2026-10-01T00:23:20' · '01-10-2026 00:23:20' · '01-10-26'.
function bookedKey(x) {
  for (const v of [x && x.booked_at, x && x.created_at, x && x.date]) {
    const t = String(v || '').trim();
    let m = t.match(/^(\d{4})-(\d{2})-(\d{2})[T ]?(\d{2}:\d{2}(:\d{2})?)?/);
    if (m) return `${m[1]}-${m[2]}-${m[3]} ${m[4] || '00:00'}`;
    m = t.match(/^(\d{1,2})[-/.](\d{1,2})[-/.](\d{2,4})(?:\s+(\d{1,2}:\d{2}(:\d{2})?))?/);
    if (m) {
      const y = m[3].length === 2 ? `20${m[3]}` : m[3];
      return `${y}-${m[2].padStart(2, '0')}-${m[1].padStart(2, '0')} ${(m[4] || '00:00').padStart(5, '0')}`;
    }
  }
  return '';
}
const bookedDay = (x) => bookedKey(x).slice(0, 10);

function localISO(d) {
  const x = d || new Date();
  const p = (n) => String(n).padStart(2, '0');
  return `${x.getFullYear()}-${p(x.getMonth() + 1)}-${p(x.getDate())}`;
}

function parseDateRequest(text) {
  const iso = (d) => localISO(d);
  const today = new Date(); today.setHours(0, 0, 0, 0);
  const shift = (n) => { const d = new Date(today); d.setDate(d.getDate() + n); return d; };
  const MON = { jan: 1, feb: 2, mar: 3, apr: 4, may: 5, jun: 6, jul: 7, aug: 8,
                sep: 9, oct: 10, nov: 11, dec: 12 };
  const monOf = (w) => {
    const k = String(w || '').slice(0, 3);
    return /^[a-z]{3,9}$/.test(w || '') && MON[k] ? MON[k] : 0;
  };
  let t = String(text || '').toLowerCase()
    .replace(/^report\s*/, '')
    .replace(/[–—~]/g, ' to ')
    .replace(/(\d+)(st|nd|rd|th)\b/g, '$1')
    .replace(/,/g, ' ')
    .replace(/\bof\b|\bdated\b|\bon\b|\bfor\b|\bthe\b/g, ' ')
    .replace(/\s+/g, ' ').trim();

  // -- relative words ------------------------------------------------------
  if (!t || t === 'today' || t === 'aaj') return [iso(today), iso(today)];
  if (t === 'yesterday' || t === 'prev' || t === 'previous' || t === 'previous day'
      || t === 'kal') return [iso(shift(-1)), iso(shift(-1))];
  if (t === 'day before yesterday') return [iso(shift(-2)), iso(shift(-2))];
  let m = t.match(/^(?:last|past|previous|prev|pichhle)?\s*(\d{1,4})\s*(d|day|days|din)$/);
  if (m) {
    const n = Math.max(1, parseInt(m[1], 10));
    return [iso(shift(-(n - 1))), iso(today)];
  }
  m = t.match(/^(?:last|past|previous|prev)?\s*(\d{1,3})\s*(w|wk|wks|week|weeks)$/);
  if (m) return [iso(shift(-(parseInt(m[1], 10) * 7 - 1))), iso(today)];
  m = t.match(/^(?:last|past|previous|prev)?\s*(\d{1,3})\s*(m|mon|mons|month|months)$/);
  if (m) {
    const d = new Date(today); d.setMonth(d.getMonth() - parseInt(m[1], 10)); d.setDate(d.getDate() + 1);
    return [iso(d), iso(today)];
  }
  if (t === 'this week' || t === 'week') {
    const dow = (today.getDay() + 6) % 7;             // Monday = 0
    return [iso(shift(-dow)), iso(today)];
  }
  if (t === 'last week' || t === 'past week') return [iso(shift(-6)), iso(today)];
  if (t === 'this month' || t === 'month') {
    return [iso(new Date(today.getFullYear(), today.getMonth(), 1)), iso(today)];
  }
  if (t === 'last month' || t === 'previous month') {
    const a = new Date(today.getFullYear(), today.getMonth() - 1, 1);
    const b = new Date(today.getFullYear(), today.getMonth(), 0);
    return [iso(a), iso(b)];
  }
  if (t === 'this year' || t === 'year') return [iso(new Date(today.getFullYear(), 0, 1)), iso(today)];

  // -- one date -> {d, mo, y}; y/mo may be missing (filled from context) ----
  const yr = (y) => { y = +y; if (y < 100) y += 2000; return y; };
  const partial = (s) => {
    s = s.trim();
    let mm;
    if ((mm = s.match(/^(\d{4})[\/\-. ](\d{1,2})[\/\-. ](\d{1,2})$/))) return { d: +mm[3], mo: +mm[2], y: +mm[1] };
    if ((mm = s.match(/^(\d{1,2})[\/\-. ](\d{1,2})[\/\-. ](\d{2}|\d{4})$/))) return { d: +mm[1], mo: +mm[2], y: yr(mm[3]) };
    if ((mm = s.match(/^(\d{1,2})[\/\-.](\d{1,2})$/))) return { d: +mm[1], mo: +mm[2] };
    if ((mm = s.match(/^(\d{2})(\d{2})(\d{4})$/))) return { d: +mm[1], mo: +mm[2], y: +mm[3] };
    if ((mm = s.match(/^(\d{2})(\d{2})(\d{2})$/))) return { d: +mm[1], mo: +mm[2], y: yr(mm[3]) };
    if ((mm = s.match(/^(\d{1,2})[ \-\/.]?([a-z]{3,9})(?:[ \-\/.]?(\d{2}|\d{4}))?$/)) && monOf(mm[2])) {
      return { d: +mm[1], mo: monOf(mm[2]), y: mm[3] ? yr(mm[3]) : undefined };
    }
    if ((mm = s.match(/^([a-z]{3,9})[ \-\/.]?(\d{1,2})(?:[ \-\/.](\d{4}))?$/)) && monOf(mm[1])) {
      return { d: +mm[2], mo: monOf(mm[1]), y: mm[3] ? +mm[3] : undefined };
    }
    if ((mm = s.match(/^(\d{1,2})$/))) return { d: +mm[1] };              // "1" in "1 to 24 sep"
    return null;
  };
  const make = (p) => {
    if (!p || !p.d || !p.mo || !p.y || p.mo > 12 || p.d > 31) return null;
    if (p.y < 2015 || p.y > 2100) return null;
    const dt = new Date(p.y, p.mo - 1, p.d);
    if (dt.getMonth() !== p.mo - 1) return null;                    // 31-02
    return dt;
  };
  // no year given: this year, or last year if that would be in the future
  const withYear = (p) => {
    if (p.y) return p;
    const q = { ...p, y: today.getFullYear() };
    const dt = make(q);
    if (dt && dt > today) q.y -= 1;
    return q;
  };
  // a whole month: "sep", "september 2026", "sep-26"
  const month = (s) => {
    const mm = s.trim().match(/^([a-z]{3,9})(?:[ \-\/.]?(\d{2}|\d{4}))?$/);
    if (!mm || !monOf(mm[1])) return null;
    let y = mm[2] ? yr(mm[2]) : today.getFullYear();
    const mo = monOf(mm[1]);
    if (!mm[2] && new Date(y, mo - 1, 1) > today) y -= 1;
    const a = new Date(y, mo - 1, 1);
    let b = new Date(y, mo, 0);
    if (b > today) b = new Date(today);
    return [iso(a), iso(b)];
  };
  const single = (s) => {
    const p = partial(s);
    if (!p || !p.mo) return null;
    return make(withYear(p));
  };

  // -- "since X" / "from X" (open end) -------------------------------------
  m = t.match(/^(?:since|from|after)\s+(.+)$/);
  if (m && !/\s(to|till|until|upto|up to|through|and|-)\s/.test(' ' + m[1] + ' ')) {
    let a = single(m[1]);
    if (!a && month(m[1])) a = new Date(month(m[1])[0] + 'T00:00:00');
    if (!a && m[1] !== t) {
      const r = parseDateRequest(m[1]);          // "since yesterday", "from last week"
      if (r) a = new Date(r[0] + 'T00:00:00');
    }
    if (a) return [iso(a), iso(today)];
  }
  t = t.replace(/^(?:from|between)\s+/, '');

  // -- ranges ---------------------------------------------------------------
  const range = (a0, b0) => {
    const pb = partial(b0);
    let pa = partial(a0);
    // a side written as a word: "24-9-26 to today", "yesterday to today"
    const rel = (x, first) => {
      if (partial(x)) return null;
      const r = x !== t ? parseDateRequest(x) : null;
      return r ? (first ? r[0] : r[1]) : null;
    };
    const ra = rel(a0, true), rb = rel(b0, false);
    if (ra || rb) {
      const A = ra || (single(a0) ? iso(single(a0)) : null);
      const B = rb || (single(b0) ? iso(single(b0)) : null);
      if (!A || !B) return null;
      return A <= B ? [A, B] : [B, A];
    }
    if (!pa || !pb) {
      // month words on either side: "aug to sep"
      const ma = month(a0), mb = month(b0);
      if (ma && mb) return ma[0] <= mb[1] ? [ma[0], mb[1]] : [mb[0], ma[1]];
      return null;
    }
    const b = withYear(pb.mo ? pb : null || pb);
    if (!b.mo) return null;
    // "1 to 24 sep": the first part borrows month / year from the second
    if (!pa.mo) pa = { ...pa, mo: b.mo, y: b.y };
    else if (!pa.y) pa = { ...pa, y: b.y };
    let A = make(pa); const B = make(b);
    if (!A || !B) return null;
    // "20 dec to 5 jan": the first date is in the previous year. Only when
    // its month is LATER than the second one -- "24 sep to 1 sep" is just
    // written backwards and is swapped below.
    if (A > B && !partial(a0).y && pa.mo > b.mo) { pa.y -= 1; A = make(pa); }
    return A <= B ? [iso(A), iso(B)] : [iso(B), iso(A)];
  };
  m = t.match(/^(.+?)\s+(?:to|till|until|upto|up to|through|and|-)\s+(.+)$/);
  if (m) return range(m[1], m[2]);
  // "01/09/26-24/09/26" or "01-09-26-24-09-26": try every dash as the split
  if (t.includes('-')) {
    const parts = t.split('-');
    for (let i = 1; i < parts.length; i++) {
      const a0 = parts.slice(0, i).join('-'), b0 = parts.slice(i).join('-');
      const pa = partial(a0), pb = partial(b0);
      if (pa && pb && pa.mo && pb.mo && (pa.y || pb.y)) {
        const r = range(a0, b0);
        if (r) return r;
      }
    }
  }
  const one = single(t);
  if (one) return [iso(one), iso(one)];
  return month(t);
}

// Is this dd-mm-yy string earlier than today? Used to stop a delivery
// date in the past reaching SAP. Anything unreadable returns false --
// refusing a booking over a date we could not parse would be worse than
// letting the operator see it on the draft.
function isPastDate(ddmmyy) {
  const m = String(ddmmyy || '').match(/^(\d{1,2})-(\d{1,2})-(\d{2,4})$/);
  if (!m) return false;
  let y = +m[3];
  if (y < 100) y += 2000;
  const d = new Date(y, +m[2] - 1, +m[1]);
  if (d.getMonth() !== +m[2] - 1) return false;      // 31-02 etc.
  const today = new Date();
  today.setHours(0, 0, 0, 0);
  return d < today;
}

const fmtD = (isoDate) => {
  const [y, mo, d] = isoDate.split('-');
  return `${d}-${mo}-${y.slice(2)}`;
};

// ------------------------------------------------------- scheduled reports --
// Every minute, while connected: ask the service who is due today's
// report and deliver it. The SERVICE owns the once-per-day ledger, so
// this loop can run as often as it likes and a restart cannot double-
// send. One PDF is built per tick and reused for every recipient.
let _schedTimer = null;
let _schedBusy = false;

// Housekeeping for a 24/7 run: expire stale drafts and trim the small
// in-memory caches so nothing grows without bound over weeks of uptime.
let _hygieneTimer = null;
function startHygiene() {
  if (_hygieneTimer) return;
  const DRAFT_TTL = 60 * 60 * 1000;         // an abandoned draft after 1h
  _hygieneTimer = setInterval(() => {
    try {
      const now = Date.now();
      // stale REVIEW drafts: the operator walked away mid-draft
      for (const [id, sess] of sessions) {
        if (sess.state === 'REVIEW' && sess.lastUpdated
            && now - sess.lastUpdated > DRAFT_TTL) {
          sess.state = 'IDLE';
          sess.sauda = null;
          _pushing.delete(id);
        }
      }
      // caches keyed by chatId can only be as large as the number of
      // people who ever messaged; still, clear the transient ones that
      // have served their purpose.
      if (_whoCache.size > 500) _whoCache.clear();
      if (sessions.size > 1000) {
        for (const [id, sess] of sessions) {
          if (sess.state === 'IDLE') sessions.delete(id);
        }
      }
      if (_jidCache.size > 2000) _jidCache.clear();
      // _awaitingSend / _lastReport / _inflight are tiny and self-clearing
      // via their own timeouts; nothing to do here beyond the safety cap.
    } catch (e) {
      console.error('[hygiene]', e && e.message);
    }
  }, 10 * 60 * 1000);
}

// The mill's name for outgoing messages, so a broker always knows who
// the confirmation came from.
function config_company() {
  return process.env.COMPANY_NAME || 'Shaktigarh Textile and Industries Ltd';
}

// ---------------------------------------------------------- send targets --
// WhatsApp no longer accepts a hand-built "<number>@s.whatsapp.net" for a
// contact that has never messaged this bot. That is EXACTLY the case for
// brokers and for management: they receive slips and reports but never
// write to the bot, so every send to them was going nowhere.
//
// onWhatsApp() asks the server for the REAL routable jid for a number (and
// tells us whether that number is on WhatsApp at all). Resolved jids are
// cached for an hour -- the answer does not change minute to minute, and a
// lookup per recipient per day is plenty.
const _jidCache = new Map();          // digits -> { jid, at }

async function resolveSendJid(sock, target) {
  const raw = String(target || '').trim();
  if (!raw) return { jid: null, error: 'no number given' };
  // A @lid is already a routable id -- but it only works if that contact
  // has messaged the bot before, which is why the Brokers/Management
  // sheets ask for a phone number in preference.
  if (/@lid$/i.test(raw)) return { jid: raw, error: null };
  if (/@s\.whatsapp\.net$/i.test(raw)) {
    return resolveSendJid(sock, raw.split('@')[0]);
  }
  const digits = raw.replace(/\D+/g, '');
  if (digits.length < 8) {
    return { jid: null, error: `"${raw}" is not a usable phone number` };
  }
  const hit = _jidCache.get(digits);
  if (hit && Date.now() - hit.at < 3600_000) {
    return { jid: hit.jid, error: hit.jid ? null : 'not on WhatsApp' };
  }
  try {
    const res = await sock.onWhatsApp(digits);
    const found = Array.isArray(res)
      ? res.find((r) => r && (r.exists === undefined || r.exists) && r.jid)
      : null;
    const jid = found ? found.jid : null;
    _jidCache.set(digits, { jid, at: Date.now() });
    return {
      jid,
      error: jid ? null
        : `${digits} is not registered on WhatsApp (check the number)`,
    };
  } catch (e) {
    // The lookup itself failed (offline, rate limit). Fall back to the
    // plain jid rather than refusing to send at all.
    console.log(`[jid] onWhatsApp(${digits}) failed: ${e.message}; `
      + 'falling back to the plain address');
    return { jid: `${digits}@s.whatsapp.net`, error: null };
  }
}

// Tell every Head directly -- used for failures that must never go
// unnoticed for a whole day.
async function notifyHeads(sockOrNull, text, skipName = '') {
  if (!sockOrNull) return;
  try {
    const { data } = await axios.get(`${SERVICE}/contacts/allowed`,
                                     { timeout: 10000 });
    // A Head's id is EITHER "<digits>@lid" OR a bare phone number --
    // the workbook's phone column is stored as plain digits. Requiring
    // an "@" therefore silently excluded every phone-based Head, so
    // these alerts (and the scheduled-report failure warnings) reached
    // nobody unless someone happened to be listed by @lid.
    const heads = (data.identities || [])
      .filter((i) => i && i.role === 'head' && String(i.id || '').trim())
      .sort((a, b) => (a.priority || 1) - (b.priority || 1));
    if (!heads.length) {
      console.log('[notify] no Head is listed in the Users sheet — '
        + 'nobody to tell.');
      return;
    }
    // ONE MESSAGE PER PERSON. A Head listed with BOTH a phone number and
    // an @lid appears as two identities with the same name, and those
    // resolve to two different jids -- so deduping on the jid alone still
    // sent them the alert twice. Dedupe on the name first, which is the
    // person; fall back to the jid for a row with no name.
    const done = new Set();
    for (const h of heads) {
      const person = String(h.name || '').trim().toUpperCase();
      if (person && done.has(person)) continue;
      if (skipName && person && person === String(skipName).trim().toUpperCase()) continue;
      const rh = await resolveSendJid(sockOrNull, h.id);
      if (!rh.jid || done.has(rh.jid)) continue;
      done.add(person || rh.jid);
      done.add(rh.jid);
      try {
        await sockOrNull.sendMessage(rh.jid, { text });
      } catch (e) {
        console.log(`[notify] could not reach Head ${h.id}: ${e.message}`);
      }
    }
  } catch (e) {
    console.log(`[notify] could not notify Heads: ${e.message}`);
  }
}

// PROBLEMS / ISSUES (SAP errors, failed reports, failed bookings...): to every
// "Support" person in the Users sheet. Nobody listed as Support -> the Heads,
// as before, so an issue is never lost.
async function hasSupport() {
  try {
    const { data } = await axios.get(`${SERVICE}/contacts/allowed`, { timeout: 10000 });
    return (data.identities || []).some((i) => i && i.support);
  } catch { return false; }
}

// The SAP problem in plain words -- what the broker (and everyone) is told.
function plainSapReason(detail) {
  const d = String(detail || '');
  if (/HTTP 401/i.test(d)) return 'SAP login failed for the report user';
  if (/HTTP 403/i.test(d)) return 'the report user has no SAP authorization';
  if (/HTTP 404/i.test(d)) return 'the report service is not active in SAP';
  if (/timeout|timed out/i.test(d)) return 'SAP is too slow to answer right now';
  if (/ConnectionError|not reachable|Max retries|getaddrinfo|refused/i.test(d)) return 'SAP cannot be reached right now';
  if (/HTTP 5\d\d/i.test(d)) return 'SAP reported an internal error';
  const m = d.match(/HTTP \d+: ([^|<]{3,120})/);
  return m ? m[1].trim() : 'SAP did not give the report';
}

async function notifyIssue(sockOrNull, text, fallbackToHeads = true) {
  if (!sockOrNull) return;
  let sup = [];
  try {
    const { data } = await axios.get(`${SERVICE}/contacts/allowed`, { timeout: 10000 });
    sup = (data.identities || []).filter((i) => i && i.support && String(i.id || '').trim());
  } catch (e) {
    console.log(`[issue] contacts not reachable: ${e.message}`);
  }
  if (!sup.length) { if (fallbackToHeads) await notifyHeads(sockOrNull, text); return; }
  const done = new Set();
  for (const h of sup) {
    const person = String(h.name || '').trim().toUpperCase();
    if (person && done.has(person)) continue;
    const rh = await resolveSendJid(sockOrNull, h.id);
    if (!rh.jid || done.has(rh.jid)) continue;
    done.add(person || rh.jid);
    done.add(rh.jid);
    try {
      await sockOrNull.sendMessage(rh.jid, { text: `🛠 *Issue*\n${text}` });
    } catch (e) {
      console.log(`[issue] could not reach ${h.id}: ${e.message}`);
    }
  }
}

function startScheduler(sockRef) {
  if (_schedTimer) clearInterval(_schedTimer);
  const tick = async () => {
    if (_schedBusy) return;
    if (!sockRef() || sockRef() !== sock) return;      // not the live socket
    _schedBusy = true;
    try {
      const { data } = await axios.get(`${SERVICE}/schedule/due`,
                                       { timeout: 15000 });
      const due = data.due || [];
      if (!due.length) return;
      const today = data.today;
      let pdf = null;
      try {
        pdf = await fetchReportPdf('scheduler', today, today,
          { name: 'Scheduler', role: 'system' });
      } catch (e) {
        for (const r of due) {
          await axios.post(`${SERVICE}/schedule/mark`,
            { jid: r.jid, name: r.name, time: r.time, day: today, ok: false,
              error: `report build failed: ${e.message}` },
            { timeout: 15000 }).catch(() => {});
        }
        console.log(`[schedule] report build failed: ${e.message}`);
        return;
      }
      const label = fmtD(today);
      // No sauda booked today: management gets nothing (an empty report
      // only raises questions). Each recipient is marked done for the day,
      // so it is not tried again every minute.
      if (!Number((pdf.stats || {}).sheets || 0)) {
        for (const r of due) {
          await axios.post(`${SERVICE}/schedule/mark`,
            { jid: r.jid, name: r.name, time: r.time, day: today, ok: true,
              skipped: 'no saudas today', stats: pdf.stats }, { timeout: 15000 }).catch(() => {});
        }
        console.log(`[schedule] no saudas on ${today} -- report not sent to ${due.length} recipient(s)`);
        return;
      }
      let _n = 0;
      for (const r of due) {
        // several people due at the same minute: one by one, 45-75 s apart
        if (_n++ > 0) await new Promise((res) => setTimeout(res, 45000 + Math.floor(Math.random() * 30000)));
        if (!sockRef() || !sockRef().user) {
          // WhatsApp reconnecting: wait up to 5 min for it
          for (let k = 0; k < 60 && !(sockRef() && sockRef().user); k++) {
            await new Promise((res) => setTimeout(res, 5000));
          }
        }
        try {
          // Management recipients never message the bot, so their jid must
          // be resolved with the server before sending.
          const rm = await resolveSendJid(sockRef(), r.jid);
          if (!rm.jid) throw new Error(rm.error);
          await sockRef().sendMessage(rm.jid, {
            document: pdf.buffer, fileName: pdf.filename,
            mimetype: 'application/pdf',
            caption: statsLine(pdf.stats, label),
          });
          await axios.post(`${SERVICE}/schedule/mark`,
            { jid: r.jid, name: r.name, time: r.time, day: today, ok: true,
              stats: pdf.stats }, { timeout: 15000 });
          console.log(`[schedule] report sent to ${r.name} (${r.time})`);
        } catch (e) {
          let markRes = null;
          try {
            const mr = await axios.post(`${SERVICE}/schedule/mark`,
              { jid: r.jid, name: r.name, time: r.time, day: today, ok: false,
                error: e.message }, { timeout: 15000 });
            markRes = mr.data;
          } catch { /* mark failed too; still tell someone below */ }
          console.log(`[schedule] send to ${r.name} failed (attempt `
            + `${r.attempts + 1}): ${e.message}`);
          if (markRes && markRes.gave_up) {
            // Exhausted all retries for the day -- this must NEVER sit
            // silent until someone happens to check the log. Every Head
            // is told directly, once, the moment it happens.
            await notifyIssue(sockRef(),
              `⚠ Scheduled report to ${r.name} failed. Type *send*.`);
          }
        }
      }
    } catch (e) {
      // service unreachable: try again next minute, quietly
    } finally {
      _schedBusy = false;
    }
  };
  _schedTimer = setInterval(tick, 60_000);
  setTimeout(tick, 5_000);
}

// Chats that asked for a report and may now approve it with a bare "OK".
const _awaitingSend = new Set();

const BROKER_TEMPLATE =
  '---MANDATORY---\n'
  + '1. Broker Name:\n2. Basis Price (as per SB TD5):\n'
  + '3. Quantity (in QTL):\n4. No. of Lorries:\n'
  + '---OPTIONAL---\n5. Area/Mukam:\n6. Grade:\n7. Delivery Date:\n8. Premium:';

// The sample sent on `sample`. For a BROKER the first line is already
// filled with their name exactly as the Brokers sheet spells it -- that
// is the spelling the SAP matcher expects, so a broker who has lost the
// format gets back a version they can fill and send without the name
// being mistyped. For the Head it stays blank: they forward messages
// from many different brokers.
//
// A number linked to SEVERAL broker firms gets one filled format PER
// FIRM, one after the other, each as its own message -- so each can be
// copied whole, filled and sent back on its own.
function myFirms(who) {
  if (who && Array.isArray(who.firms) && who.firms.length) return who.firms;
  if (who && Array.isArray(who._firms)) return who._firms;
  const names = (who && Array.isArray(who.broker_names) && who.broker_names.length)
    ? who.broker_names : [String((who && (who.broker_name || who.name)) || '').trim()];
  const out = names.filter(Boolean).map((name) => ({ code: '', name }));
  if (who) who._firms = out;          // same objects every call (firmOf compares them)
  return out;
}
function fillTemplate(name) {
  if (!name) return BROKER_TEMPLATE;
  return '---MANDATORY---\n'
    + `1. Broker Name: ${name}\n`
    + '2. Basis Price (as per SB TD5):\n3. Quantity (in QTL):\n4. No. of Lorries:\n'
    + '---OPTIONAL---\n5. Area/Mukam:\n6. Grade:\n7. Delivery Date:\n8. Premium:';
}
// onlyNames: limit to these firms (e.g. the broker a failed request named)
function sampleBlocks(who, onlyNames = null) {
  if (!who || who.role !== 'broker') return [BROKER_TEMPLATE];
  // only firms the Brokers sheet really lists -- never the person's name
  let firms = (Array.isArray(who.firms) && who.firms.length) ? who.firms
    : (who.broker_names || []).filter(Boolean).map((name) => ({ code: '', name }));
  if (onlyNames && onlyNames.length) {
    const want = new Set(onlyNames.map(_nk));
    const pick = firms.filter((f) => want.has(_nk(f.name)));
    if (pick.length) firms = pick;
  }
  return firms.length ? firms.map((f) => fillTemplate(f.name)) : [BROKER_TEMPLATE];
}
// kept for single-block callers
function sampleFor(who) {
  return sampleBlocks(who)[0];
}
async function sendSamples(sock_, msg, who, onlyNames = null) {
  const blocks = sampleBlocks(who, onlyNames);
  if (blocks.length > 1) {
    await reply(sock_, msg, `📝 ${blocks.length} brokers on this number — one format each 👇`);
  }
  for (const b of blocks) await reply(sock_, msg, b);
}

// Does this look like a forwarded broker message? Two of the four mandatory
// labels is enough -- the service does the real parsing and says exactly
// what is missing.
function looksLikeSauda(text) {
  const t = String(text || '').toLowerCase();
  if (t.length < 20) return false;
  return [/broker/, /\bdate\b/, /basis|price|rate/, /qty|quantity|qtl/,
          /lorr|truck/].filter((re) => re.test(t)).length >= 2;
}

async function handleSaudaMessage(msg, session, chatId, sock, text) {
  const t0 = Date.now();
  let data;
  try {
    ({ data } = await axios.post(`${SERVICE}/sauda/parse`, { text },
                                 { timeout: 30000 }));
  } catch (e) {
    await reply(sock, msg,
      `❌ Could not read that message (${e.message}).\n`
      + 'Is the SaudaSetu window running on the Sauda PC?');
    return;
  }
  if (!data.ok) {
    await audit('message_rejected', session.who, chatId,
      { missing: data.missing, raw: String(text).slice(0, 1500),
        outcome: 'missing_fields' });
    await reply(sock, msg,
      '⚠ *Missing:*\n'
      + (data.missing || []).map((m) => `• ${m}`).join('\n')
      + '\n\nSend again with these lines:\n\n' + BROKER_TEMPLATE);
    return;
  }
  session.sauda = data.sauda;
  session.uid = `${chatId}-${Date.now()}`;
  session.audit = [
    { ts: new Date().toISOString(), src: 'whatsapp', event: 'message_received',
      chars: String(text).length },
    { ts: new Date().toISOString(), src: 'whatsapp', event: 'parsed',
      ms: Date.now() - t0 }];
  await audit('message_forwarded', session.who, chatId, {
    chars: String(text).length, parse_ms: Date.now() - t0,
    broker_text: data.sauda.broker_text, broker_code: data.sauda.broker_code,
    qty_qtl: data.sauda.qty_qtl, lorries: data.sauda.lorries,
    price: data.sauda.price, warnings: data.warnings || [],
    raw: String(text).slice(0, 1500),
    outcome: data.sauda.broker_code ? 'draft' : 'held' });

  const s = session.sauda;
  // FORWARDING IS THE CONFIRMATION: no OK step. The purchaser only
  // forwards messages he has already decided to book, so the bot creates
  // the sauda straight away.
  //
  // ONE exception, and it is not a barrier: if the broker could not be
  // resolved to a code in the SAP master, or two master names fit the
  // written name equally well, the sauda CANNOT be created (SAP requires
  // the code) or would be created against the WRONG party. A sauda,
  // once issued, has a number and cannot be deleted through this
  // service -- so in that single case the bot asks for the broker and
  // pushes the moment it is fixed.
  if (!s.broker_code) {
    session.state = 'REVIEW';
    session.audit.push({ ts: new Date().toISOString(),
                         event: 'held_broker_unmatched',
                         written: s.broker_text });
    await reply(sock, msg,
      `⚠ *${s.broker_text}* is not in SAP.\n`
      + 'Send the SAP name: `broker <name>`\n\n' + buildDraftReview(s));
    return;
  }
  if (s.broker_ambiguous) {
    session.state = 'REVIEW';
    session.audit.push({ ts: new Date().toISOString(),
                         event: 'held_broker_ambiguous',
                         written: s.broker_text,
                         matched: s.broker_name });
    await reply(sock, msg,
      `❓ Two names match. I used *${s.broker_name}* (${s.broker_code}).\n\n`
      + buildDraftReview(s, data.warnings || []));
    return;
  }
  // ---- draft for the purchaser to confirm with OK ----
  session.state = 'REVIEW';
  session.warnings = data.warnings || [];
  await reply(sock, msg, buildDraftReview(s, session.warnings));
}

// 'slip <sauda_no>': re-send the slip image for a sauda created today.
// "sauda 6789" -- the operator remembers the last digits from the slip,
// not the whole 10-digit number. Resolve it; if more than one sauda ends
// in those digits, show the list rather than guessing which was meant.
async function handleSaudaFind(msg, sock, q) {
  try {
    const { data } = await axios.get(`${SERVICE}/sauda/find`,
                                     { params: { q }, timeout: 25000 });
    const hits = (data && data.matches) || [];
    if (!hits.length) {
      await reply(sock, msg, (data && data.deleted && data.deleted.length)
        ? `❌ Sauda *${q}* was cancelled. Contact the purchase desk.`
        : `❌ No sauda ending in *${q}*.`);
      return;
    }
    if (hits.length === 1) {
      await handleSlipCmd(msg, sock, hits[0].sauda_no);
      return;
    }
    const lines = [`*${hits.length} saudas end in ${q}:*`, ''];
    for (const h of hits.slice(0, 10)) {
      lines.push(`*${h.sauda_no}* — ${h.broker_name || '—'}`
        + (bookedDay(h) ? ` · ${fmtD(bookedDay(h))}` : ''));
    }
    lines.push('', 'Send the full number: `sauda 2627006789`');
    await reply(sock, msg, lines.join('\n'));
  } catch (e) {
    await reply(sock, msg, `❌ Could not search: ${e.message}`);
  }
}

async function handleSlipCmd(msg, sock, no) {
  const chatId = msg.key.remoteJid;
  try {
    const { data } = await axios.get(`${SERVICE}/sauda/slip`,
                                     { params: { no }, timeout: 30000 });
    if (!data.ok) {
      await reply(sock, msg, `❌ ${data.error || 'not found'}`);
      return;
    }
    await sendTo(sock, msg, {
      image: Buffer.from(data.png_b64, 'base64'),
      fileName: data.filename,
      caption: `Sauda ${no}`,
    });
  } catch (e) {
    await reply(sock, msg, `❌ Could not fetch that slip: ${e.message}`);
  }
}

// 'report': generate the day PDF and send it back in THIS chat.
// ------------------------------------------------------------ reports --
// `report` asks WHICH DATE (or accepts it inline), builds the PDF for that
// day or range, and sends it into the chat with a one-line caption. The
// Head may then type OK to distribute it to the report lists; a Viewer
// only sees it.
const _lastReport = new Map();     // chatId -> { from, to } of the last PDF

async function handleReportFlow(msg, sock, session, who, text, canSend, rangeIn = null) {
  const chatId = msg.key.remoteJid;
  const t = String(text || '').trim();
  let range = rangeIn;
  if (range) {
    // from the menu: dates already known
  } else if (session.state === 'ASK_DATE') {
    if (/^(cancel|no|stop)$/i.test(t)) {
      session.state = 'IDLE';
      await reply(sock, msg, 'Report cancelled.');
      return;
    }
    range = parseDateRequest(t);
    if (!range) {
      session.state = 'IDLE';          // one miss ends the question
      await reply(sock, msg, '⚠ Try: *report today* · *report 02-09-26*');
      return;
    }
    session.state = 'IDLE';
  } else {
    const rest = t.replace(/^report\s*/i, '').trim();
    if (!rest) {
      session.state = 'ASK_DATE';
      await audit('report_asked_date', who, chatId);
      await reply(sock, msg, '📅 Date? *today* · *02-09-26*');
      return;
    }
    range = parseDateRequest(rest);
    if (!range) {
      await reply(sock, msg, '⚠ Try: *report today*');
      return;
    }
  }
  const [from, to] = range;
  if (_inflight.has(chatId)) {
    await reply(sock, msg, '⏳ Busy.');
    return;
  }
  _inflight.add(chatId);
  const t0 = Date.now();
  try {
    const label = from === to ? fmtD(from) : `${fmtD(from)} to ${fmtD(to)}`;
    await reply(sock, msg, `⏳ Report ${label}…`);
    const { buffer, filename, stats } = await fetchReportPdf(chatId, from, to, who);
    const cap = statsLine(stats, label)
      + (canSend ? `\n*OK* — send to ${readRecipients().length}` : '');
    await sendTo(sock, msg, {
      document: buffer, fileName: filename,
      mimetype: 'application/pdf', caption: cap,
    });
    _lastReport.set(chatId, { from, to });
    if (canSend) {
      _awaitingSend.add(chatId);
      setTimeout(() => _awaitingSend.delete(chatId), 30 * 60 * 1000);
    }
    await audit('report_viewed', who, chatId,
      { from, to, saudas: stats.sheets, qty_qtl: stats.qty_qtl,
        outcome: 'ok', duration_ms: Date.now() - t0 });
  } catch (e) {
    await audit('report_failed', who, chatId,
      { from, to, error: e.message, outcome: 'error' });
    await reply(sock, msg, `❌ Report failed: ${e.message}`);
  } finally {
    _inflight.delete(chatId);
  }
}

// Head only: deliver the LAST report shown (or today's) to the lists.
// the CURRENT WhatsApp connection (handlers get the one of their moment)
function currentSock() { return (sock && sock.user) ? sock : null; }

async function handleSendCmd(msg, sock, who) {
  const to = readRecipients();
  const chatId = msg.key.remoteJid;
  if (!to.length) {
    await reply(sock, msg, '📭 No recipients set.');
    return;
  }
  if (_inflight.has(chatId)) {
    await reply(sock, msg, '⏳ Busy.');
    return;
  }
  _inflight.add(chatId);
  const t0 = Date.now();
  const last = _lastReport.get(chatId);
  const from = last ? last.from : localISO(new Date());
  const rto = last ? last.to : from;
  const label = from === rto ? fmtD(from) : `${fmtD(from)} to ${fmtD(rto)}`;
  try {
    await reply(sock, msg, `⏳ Sending ${label}…`);
    let pdf;
    try {
      pdf = await fetchReportPdf(chatId, from, rto, who);
    } catch (e) {
      await reply(sock, msg, `❌ Report failed: ${e.message}`);
      return;
    }
    const okTo = [], badTo = [];
    if (to.length > 1) {
      await reply(sock, msg, `⏳ Sending to ${to.length} people, one by one (about `
        + `${Math.max(1, Math.round((to.length - 1) * 0.75))} min).`).catch(() => {});
    }
    let _k = 0;
    for (const num of to) {
      // one by one, 30-60 s apart -- WhatsApp is never rushed
      if (_k++ > 0) await new Promise((res) => setTimeout(res, 30000 + Math.floor(Math.random() * 30000)));
      try {
        const sk = currentSock() || sock;          // the connection may have been renewed
        const rr = await resolveSendJid(sk, num);
        if (!rr.jid) throw new Error(rr.error);
        await sk.sendMessage(rr.jid, {
          document: pdf.buffer, fileName: pdf.filename,
          mimetype: 'application/pdf',
          caption: statsLine(pdf.stats, label),
        });
        okTo.push(num);
      } catch (e) {
        badTo.push(`${num} (${e.message})`);
      }
    }
    await audit('report_sent', who, chatId,
      { from, to: rto, delivered: okTo, failed: badTo,
        outcome: badTo.length ? 'partial' : 'ok',
        duration_ms: Date.now() - t0, stats: pdf.stats,
        file: pdf.filename });
    await reply(sock, msg,
      `✅ Sent to ${okTo.length} of ${to.length}.`
      + (badTo.length ? `\n❌ Failed: ${badTo.join(', ')}` : ''));
  } finally {
    _inflight.delete(chatId);
  }
}

// -------------------------------------------------------------- brokers --
// A broker sees ONLY their own saudas. `slip` = newest, `prev` steps back.
// Every broker firm listed against this number in the Brokers sheet --
// one phone may serve several firms, and each sees all of its saudas.
function myBrokerNames(who) {
  return myFirms(who).map((f) => f.name).filter(Boolean);
}
const _nk = (x) => String(x || '').toUpperCase().replace(/[^A-Z0-9]+/g, ' ').trim();
const _nc = (x) => String(x || '').replace(/\D+/g, '').replace(/^0+/, '');
// Is this sauda one of MY firms'? The SAP code decides when both sides
// have one; the name only for a firm the sheet lists without a code.
function isMine(who, brokerName, brokerCode = '') {
  const k = _nk(brokerName);
  const c = _nc(brokerCode);
  return myFirms(who).some((f) => {
    const fc = _nc(f.code);
    if (fc && c) return fc === c;
    return !!k && _nk(f.name) === k;
  });
}
function firmOf(who, x) {
  const c = _nc(x && x.broker_code);
  const k = _nk(x && x.broker_name);
  return myFirms(who).find((f) => (_nc(f.code) && c ? _nc(f.code) === c : _nk(f.name) === k));
}
async function fetchMine(who, limit) {
  const seen = new Set(), all = [];
  for (const f of myFirms(who)) {
    const { data } = await axios.get(`${SERVICE}/saudas/by_broker`,
      { params: { name: f.name, code: f.code || '', limit }, timeout: 20000 });
    for (const x of (data.saudas || [])) {
      if (!isMine(who, x.broker_name, x.broker_code)) continue;   // belt and braces
      if (!seen.has(String(x.sauda_no))) { seen.add(String(x.sauda_no)); all.push(x); }
    }
  }
  all.sort((a, b) => bookedKey(b).localeCompare(bookedKey(a))
    || String(b.sauda_no).localeCompare(String(a.sauda_no)));
  return all;
}

async function handleBrokerSlip(msg, sock, session, who, idx) {
  const chatId = msg.key.remoteJid;
  let list;
  try {
    list = await fetchMine(who, 50);
  } catch (e) {
    await reply(sock, msg, '⚠ System busy. Try again shortly.');
    return;
  }
  if (!list.length) {
    await audit('broker_slip', who, chatId, { outcome: 'none' });
    await reply(sock, msg, 'ℹ No saudas yet.');
    return;
  }
  if (idx >= list.length) {
    await reply(sock, msg, `ℹ That was the oldest (${list.length}).`);
    session.slipIdx = list.length - 1;
    return;
  }
  const firmsN = myFirms(who);
  if (idx === 0) session.slipShown = [];
  // "prev" after the per-broker view: skip the slips already sent
  while (idx > 0 && idx < list.length && (session.slipShown || []).includes(String(list[idx].sauda_no))) idx++;
  if (idx >= list.length) {
    await reply(sock, msg, `ℹ That was the oldest (${list.length}).`);
    session.slipIdx = list.length - 1;
    return;
  }
  session.slipIdx = idx;
  if (idx === 0 && firmsN.length > 1) {
    // several brokers on one number: the latest slip of EVERY broker
    let sent = 0;
    for (const f of firmsN) {
      const s1 = list.find((x) => firmOf(who, x) === f);
      if (!s1) continue;
      try {
        const { data: sl1 } = await axios.get(`${SERVICE}/sauda/slip`,
          { params: { no: s1.sauda_no }, timeout: 30000 });
        if (!sl1.ok) throw new Error(sl1.error || 'slip not available');
        await sendTo(sock, msg, {
          image: Buffer.from(sl1.png_b64, 'base64'), fileName: sl1.filename,
          caption: `Sauda ${s1.sauda_no} · latest of ${f.name}` });
        session.slipShown.push(String(s1.sauda_no));
        sent++;
      } catch (e) {
        await reply(sock, msg, `⚠ ${f.name}: slip ${s1.sauda_no} not available now.`);
      }
    }
    const none = firmsN.filter((f) => !list.some((x) => firmOf(who, x) === f));
    await reply(sock, msg, (none.length ? `ℹ No saudas yet for: ${none.map((f) => f.name).join(', ')}\n` : '')
      + `👉 *prev* for older slips (all ${firmsN.length} brokers, newest first)`);
    await audit('broker_slip', who, chatId, { outcome: 'ok', per_firm: sent });
    return;
  }
  const s = list[idx];
  try {
    const { data: sl } = await axios.get(`${SERVICE}/sauda/slip`,
      { params: { no: s.sauda_no }, timeout: 30000 });
    if (!sl.ok) throw new Error(sl.error || 'slip not available');
    await sendTo(sock, msg, {
      image: Buffer.from(sl.png_b64, 'base64'), fileName: sl.filename,
      caption: `Sauda ${s.sauda_no} · ${idx + 1}/${list.length}`
        + (myFirms(who).length > 1 && s.broker_name ? ` · ${s.broker_name}` : '')
        + (idx + 1 < list.length ? ' · *prev* for older' : ''),
    });
    await audit('broker_slip', who, chatId,
      { sauda_no: s.sauda_no, index: idx, outcome: 'ok' });
  } catch (e) {
    await audit('broker_slip', who, chatId,
      { sauda_no: s.sauda_no, outcome: 'error', error: e.message });
    await reply(sock, msg, '⚠ Slip not available. Try again shortly.');
  }
}

// `slip <no>` from a broker: allowed only if that sauda is THEIRS.
// A broker asking for a particular day's slips: "slip 08-09-26",
// "slip 8 sep", "slip today", "slip yesterday", "slip last 7 days".
// Only their OWN saudas are ever searched -- the broker name comes from
// their identity, never from the message.
async function handleBrokerSlipByDate(msg, sock, session, who, from, to,
                                      label) {
  const chatId = msg.key.remoteJid;
  let list;
  try {
    list = await fetchMine(who, 500);
  } catch (e) {
    await reply(sock, msg, '⚠ System busy. Try again shortly.');
    return;
  }
  // stored dates come in several forms; compare the real day
  const inRange = list.filter((s) => {
    const d = bookedDay(s);
    return d && d >= from && d <= to;
  });
  await audit('broker_slip_by_date', who, chatId,
    { from, to, found: inRange.length });
  if (!inRange.length) {
    await reply(sock, msg, `ℹ No saudas on ${label}.`);
    return;
  }
  if (inRange.length > 1) {
    const lines = [`*${inRange.length} saudas on ${label}*`];
    const firms = myFirms(who);
    if (firms.length > 1) {
      // several brokers on this number: combined count, listed broker by broker
      for (const f of firms) {
        const g = inRange.filter((s) => firmOf(who, s) === f);
        if (!g.length) continue;
        const q = g.reduce((t, s) => t + (Number(s.total_qty_qtl || s.qty_qtl) || 0), 0);
        lines.push('', `*${f.name}* — ${g.length} · ${q.toLocaleString('en-IN')} Q`);
        g.forEach((s) => lines.push(`${s.sauda_no} · ${s.total_qty_qtl || s.qty_qtl || '—'} Q`));
      }
      lines.push('');
    } else {
      inRange.forEach((s) => {
        lines.push(`${s.sauda_no} · ${s.broker_name || ''} · `
          + `${s.total_qty_qtl || s.qty_qtl || '—'} Q`);
      });
    }
    lines.push('*slip <no>* for one');
    await reply(sock, msg, lines.join('\n'));
    return;
  }
  // exactly one: send the slip straight away
  await handleBrokerSlipByNo(msg, sock, who, inRange[0].sauda_no);
}

async function handleBrokerSlipByNo(msg, sock, who, noRaw) {
  const chatId = msg.key.remoteJid;
  let no = String(noRaw || '');
  try {
    // The broker may quote only the last few digits from their slip.
    // Resolve that to a full number FIRST; the ownership check below is
    // unchanged, so this never exposes another broker's sauda.
    if (no.length < 10) {
      const { data: f } = await axios.get(`${SERVICE}/sauda/find`,
        { params: { q: no }, timeout: 25000 });
      const hits = (f && f.matches) || [];
      const mineHits = hits.filter((h) => isMine(who, h.broker_name, h.broker_code));
      if (!mineHits.length) {
        await reply(sock, msg, `ℹ No sauda ending ${no}.`);
        return;
      }
      if (mineHits.length > 1) {
        const lines = [`*${mineHits.length} end in ${no}*`];
        for (const h of mineHits.slice(0, 10)) lines.push(String(h.sauda_no));
        lines.push('Send the full number.');
        await reply(sock, msg, lines.join('\n'));
        return;
      }
      no = mineHits[0].sauda_no;
    }
    const { data } = await axios.get(`${SERVICE}/sauda/lookup`,
      { params: { no }, timeout: 15000 });
    const mine = data.ok && data.sauda
      && isMine(who, data.sauda.broker_name, data.sauda.broker_code);
    if (!mine) {
      await audit('broker_slip_denied', who, chatId,
        { sauda_no: no, outcome: 'denied' });
      await reply(sock, msg, `ℹ Sauda ${no} not found for you.`);
      return;
    }
    const { data: sl } = await axios.get(`${SERVICE}/sauda/slip`,
      { params: { no }, timeout: 30000 });
    if (!sl.ok) throw new Error(sl.error || 'slip not available');
    await sendTo(sock, msg, {
      image: Buffer.from(sl.png_b64, 'base64'), fileName: sl.filename,
      caption: `Sauda ${no}`,
    });
    await audit('broker_slip', who, chatId, { sauda_no: no, outcome: 'ok' });
  } catch (e) {
    await reply(sock, msg, '⚠ Slip not available. Try again shortly.');
  }
}

// ---------------------------------------------------------------- review --
// Single-sauda corrections. One field per message: "broker Example Traders",
// "price 18000", "qty 200", "lorries 8", "mukam Amtala", "grade TD5",
// "date 05-08-26", "delivery 20-08-26". Every change re-shows the draft.
const FIELD_WORDS = {
  broker: 'broker', name: 'broker', party: 'broker',
  price: 'price', rate: 'price', basis: 'price',
  qty: 'qty', quantity: 'qty',
  lorries: 'lorries', lorry: 'lorries', trucks: 'lorries',
  mukam: 'mukam', area: 'mukam',
  grade: 'grade', quality: 'grade',
  delivery: 'delivery',
};
const FIELD_LABEL = {
  broker: 'Broker', date: 'Date', price: 'Basis Price (as per SB TD5)',
  qty: 'Quantity (Qtl)', lorries: 'Lorries', mukam: 'Mukam',
  grade: 'Grade', delivery: 'Delivery Date',
};

function numOf(v) {
  const m = String(v).replace(/,/g, '').match(/-?\d+(?:\.\d+)?/);
  return m ? parseFloat(m[0]) : null;
}

// Re-run the service parser for one field so broker/mukam corrections go
// through EXACTLY the same master matching as the original message.
async function reparse(s, extra) {
  const lines = [`Broker Name: ${extra.broker ?? (s.broker_text || 'x')}`,
                 `Basis Price (as per SB TD5): ${s.price}`,
                 `Quantity in QTL: ${s.qty_qtl}`,
                 `No. of Lorries: ${s.lorries}`];
  if (extra.mukam !== undefined) lines.push(`Mukam: ${extra.mukam}`);
  const { data } = await axios.post(`${SERVICE}/sauda/parse`,
    { text: lines.join('\n') }, { timeout: 30000 });
  return data.sauda || {};
}

async function handleReview(msg, session, chatId, sock, text) {
  const t = String(text || '').trim();
  const s = session.sauda || {};

  if (/^(cancel|no|nope|discard|stop)$/i.test(t)) {
    await audit('draft_cancelled', session.who, chatId,
      { broker: s.broker_name || s.broker_text, qty_qtl: s.qty_qtl });
    session.state = 'IDLE';
    session.sauda = null;
    await reply(sock, msg,
      '🚫 Discarded. Forward another broker message whenever you like.');
    return;
  }
  if (/^show$/i.test(t)) {
    await reply(sock, msg, buildDraftReview(s, session.warnings));
    return;
  }
  if (/^(ok|okay|yes|confirm)$/i.test(t)) {
    await pushSauda(msg, session, chatId, sock);
    return;
  }

  // Accept "broker Name", "broker: Name" and "Broker - Name" alike. The
  // operator is copying a label off the draft, and a colon after it is
  // the most natural thing in the world to type.
  const m = t.match(/^([a-z]+)\s*[:\-]?\s+(.+)$/i);
  let field = m ? FIELD_WORDS[m[1].toLowerCase()] : null;

  // NOTHING RECOGNISED, AND THE BROKER IS STILL MISSING?
  //
  // We have just told them "Send `broker <SAP name>`". The natural reply
  // is the NAME ON ITS OWN -- and that was falling through to the generic
  // "OK to create / to change..." help, which reads like the bot ignored
  // them. They then press OK and get "Broker not matched", which is where
  // it looks broken. While a broker is outstanding, treat any ordinary
  // line as the name they are trying to give us.
  if (!field && !s.broker_code && t.length >= 3
      && !/^(ok|okay|yes|no|nope|cancel|discard|stop|show|help|status)$/i
        .test(t)
      && !/^\d+$/.test(t)
      // A broker's NAME is one short line. Anything with line breaks, or
      // long enough to be a whole forwarded message, is not a name -- and
      // treating it as one would bury a real sauda inside a stale draft.
      && !/[\r\n]/.test(t) && t.length <= 80
      && !looksLikeSauda(t)) {
    field = 'broker';
    return handleFieldEdit(msg, session, chatId, sock, 'broker', t);
  }
  if (!field) {
    // One short line. The full field list used to be repeated here and
    // again on the draft, which buried the two words that matter.
    await reply(sock, msg,
      '👉 *OK* to create · *no* to discard\n'
      + '_To change: `broker …` `price …` `qty …` `lorries …` '
      + '`mukam …` `grade …` `delivery …`_');
    return;
  }
  return handleFieldEdit(msg, session, chatId, sock, field, m[2].trim());
}

async function handleFieldEdit(msg, session, chatId, sock, field, value) {
  const s = session.sauda || {};
  let oldV;
  try {
    if (field === 'broker') {
      oldV = s.broker_name || s.broker_text || '—';
      const d = await reparse(s, { broker: value });
      Object.assign(s, { broker_text: value, broker_name: d.broker_name,
                         broker_code: d.broker_code,
                         broker_ambiguous: d.broker_ambiguous });
      if (!s.broker_code) {
        await reply(sock, msg,
          `⚠ *${value}* is not in SAP.\n`
        + 'Send the name again as SAP spells it — just the name is '
        + 'enough.\n\n'
        + buildDraftReview(s, session.warnings));
        return;
      }
    } else if (field === 'mukam') {
      oldV = s.mukam || s.mukam_text || '—';
      const d = await reparse(s, { mukam: value });
      s.mukam_text = value;
      s.mukam = d.mukam;
      s.area_code = d.area_code;
      if (!s.area_code) {
        await reply(sock, msg,
          `⚠ *${value}* is not a known mukam. It will be left blank.\n\n`
        + buildDraftReview(s, session.warnings));
        return;
      }
    } else if (['price', 'qty', 'lorries'].includes(field)) {
      const n = numOf(value);
      if (n === null || n <= 0) {
        await reply(sock, msg,
          `❌ "${value}" is not a valid ${FIELD_LABEL[field]}.`);
        return;
      }
      const key = field === 'price' ? 'price'
        : (field === 'qty' ? 'qty_qtl' : 'lorries');
      oldV = s[key];
      s[key] = field === 'lorries' ? Math.round(n) : n;
    } else {                                 // date / grade / delivery
      const key = field === 'delivery' ? 'delivery_date' : field;
      oldV = s[key];
      s[key] = value;
    }
  } catch (e) {
    await reply(sock, msg, `❌ Lookup failed: ${e.message}`);
    return;
  }
  (session.audit = session.audit || []).push({
    ts: new Date().toISOString(), src: 'whatsapp', event: 'edit',
    field, old: String(oldV ?? ''), new: value });
  await audit('draft_corrected', session.who, chatId,
    { field, old: String(oldV ?? ''), new: value });
  // A correction clears the warning that prompted it, then re-shows the
  // whole draft so the operator confirms against a complete picture.
  session.warnings = (session.warnings || []).filter(
    (w) => !w.toLowerCase().includes(field));
  await reply(sock, msg,
    buildEditConfirmation(FIELD_LABEL[field], oldV, value)
    + '\n\n' + buildDraftReview(s, session.warnings));
}

// ------------------------------------------------------------------ push --
const _pushing = new Set();          // chatIds mid-push right now

async function pushSauda(msg, session, chatId, sock) {
  const s = session.sauda || {};
  if (_pushing.has(chatId)) {
    await reply(sock, msg,
      '⏳ This sauda is already being created — one moment. I will send the '
      + 'number as soon as SAP replies.');
    return;
  }
  if (s.sauda_no) {
    // already booked (a re-delivered OK, or OK typed twice) -- never push
    // the same draft twice.
    await reply(sock, msg,
      `✅ This sauda was already created — *${s.sauda_no}*. Forward the next `
      + 'broker message to book another.');
    return;
  }
  if (!s.broker_code) {
    await reply(sock, msg,
      '⚠ Broker not matched in SAP. Nothing sent.\n'
      + 'Send `broker <SAP name>`, then *OK*.');
    return;
  }
  // Delivery date must be today or later. Checked again HERE, not just on
  // the draft: the operator may have typed `delivery <date>` since, and a
  // past delivery date is wrong in SAP whichever way it got there.
  if (isPastDate(s.delivery_date)) {
    await reply(sock, msg,
      `⚠ Delivery date *${s.delivery_date}* is before today.\n`
      + 'Send `delivery <date>`, then *OK*.');
    return;
  }
  // PREFLIGHT: never discover a dead SAP link after the operator says OK.
  try {
    const { data: ping } = await axios.get(`${SERVICE}/push/ping`,
                                           { timeout: 30000 });
    if (!ping.ok) {
      (session.audit = session.audit || []).push({
        ts: new Date().toISOString(), event: 'push_blocked',
        detail: ping.detail });
      await reply(sock, msg,
        '🔌 *SAP not ready. Nothing created.*\n'
        + ping.detail + '\n\nDraft is safe — type *OK* again.');
      return;
    }
  } catch (e) {
    await reply(sock, msg,
      '🔌 *Cannot reach the SaudaSetu app.* Is it running?\n'
        + 'Draft is safe — type *OK* again.');
    return;
  }
  _pushing.add(chatId);
  await reply(sock, msg, '📤 Creating the sauda in SAP…');
  const t0 = Date.now();
  (session.audit = session.audit || []).push({
    ts: new Date().toISOString(), src: 'whatsapp', event: 'ok_confirmed' });
  let data;
  try {
    ({ data } = await axios.post(`${SERVICE}/sauda/push`,
      { sauda: s, by: chatId, by_name: (session.who && session.who.name) || '',
        audit: session.audit }, { timeout: 120000 }));
  } catch (e) {
    await reply(sock, msg,
      `❌ *SAP push failed*\n${e.message}\n\nThe draft is safe — type `
      + '*OK* to retry, or *cancel*.');
    _pushing.delete(chatId);
    return;
  }
  if (!data.ok) {
    (session.audit = session.audit || []).push({
      ts: new Date().toISOString(), event: 'push_failed',
      error: data.error });
    await audit('sauda_push_failed', session.who, chatId,
      { error: data.error, broker: s.broker_name, qty_qtl: s.qty_qtl,
        outcome: 'error', duration_ms: Date.now() - t0 });
    await reply(sock, msg,
      `❌ *SAP refused it*\n${data.error || 'unknown error'}\n\n`
        + 'Nothing created. Type *OK* to retry, or *no*.');
    _pushing.delete(chatId);
    return;
  }
  s.sauda_no = data.sauda_no;
  s.created_at = data.created_at;
  (session.audit = session.audit || []).push({
    ts: new Date().toISOString(), src: 'whatsapp', event: 'sauda_pushed',
    sauda_nos: [data.sauda_no], ms: Date.now() - t0 });
  await audit('sauda_booked', session.who, chatId,
    { sauda_no: data.sauda_no, broker: s.broker_name, broker_code: s.broker_code,
      qty_qtl: s.qty_qtl, lorries: s.lorries, price: s.price,
      mukam: s.mukam, grade: s.grade, delivery_date: s.delivery_date,
      broker_date: s.broker_date, booked_at: data.created_at,
      outcome: 'ok', duration_ms: Date.now() - t0 });
  await reply(sock, msg, buildCreated(s));
  // ---- the slip: to the purchaser, and to the broker if listed ----
  // /sauda/push already rendered it and sent it back in THIS response --
  // no second network round trip, and nothing to race against a storage
  // write. Only if that somehow came back empty do we fall back to a
  // fresh fetch (a small number of retries, since the sauda is already
  // safely in SAP either way).
  let slip = null;
  if (data.slip_b64) {
    slip = { png_b64: data.slip_b64, filename: data.slip_filename };
  } else {
    for (let attempt = 1; attempt <= 3 && !slip; attempt++) {
      try {
        const { data: sl } = await axios.get(`${SERVICE}/sauda/slip`,
          { params: { no: data.sauda_no }, timeout: 30000 });
        if (sl.ok) slip = sl;
        else if (attempt < 3) await new Promise((r) => setTimeout(r, 1500));
      } catch (e) {
        if (attempt === 3) {
          await audit('slip_render_failed', session.who, chatId,
            { sauda_no: data.sauda_no, error: e.message, outcome: 'error' });
          await reply(sock, msg,
            `⚠ Sauda *${data.sauda_no}* is in SAP, but the slip failed.\n`
            + `Type \`slip ${data.sauda_no}\` to get it. `
            + 'No need to book again.');
        } else {
          await new Promise((r) => setTimeout(r, 1500));
        }
      }
    }
  }
  if (slip) {
    // Look the broker up in the Brokers sheet of Sauda_Contacts.xlsx.
    let bc = null;
    try {
      const { data: r } = await axios.get(`${SERVICE}/contacts/broker`,
        { params: { name: s.broker_name, code: s.broker_code },
          timeout: 15000 });
      if (r.ok) bc = r.contact;
    } catch { /* not listed, or no contacts file -> manual forward */ }

    const img = Buffer.from(slip.png_b64, 'base64');
    const sendable = bc && bc.send && bc.jid;
    await sendTo(sock, msg, {
      image: img,
      fileName: slip.filename,
      caption: sendable
        ? `Sauda ${data.sauda_no} — also sent to *${bc.name}* `
          + `(${bc.phone || bc.lid}).`
        : `Sauda ${data.sauda_no} — *forward this to the broker.*`,
    });
    if (sendable) {
      // Up to 3 tries: a WhatsApp send can fail on a transient network
      // blip, and that must not silently cost the broker their slip when
      // a short retry would have gone through.
      // Resolve the broker's REAL jid first -- a hand-built address does
      // not reach someone who has never messaged the bot.
      const rb = await resolveSendJid(sock, bc.phone || bc.lid || bc.jid);
      let sent = false, lastErr = rb.jid ? null : new Error(rb.error);
      for (let attempt = 1; attempt <= 3 && !sent && rb.jid; attempt++) {
        try {
          await sock.sendMessage(rb.jid, {
            image: img,
            fileName: slip.filename,
            // Just the confirmation. Every figure -- number, date,
            // quantity, lorries, price -- is already on the slip image
            // below, so repeating it here only invites a mismatch if one
            // of them is ever corrected.
            caption: `✅ *Your sauda has been booked.*\n\n`
              + `${config_company()} — confirmation slip attached.`,
          });
          sent = true;
        } catch (e) {
          lastErr = e;
          if (attempt < 3) await new Promise((r) => setTimeout(r, 1500));
        }
      }
      if (sent) {
        (session.audit = session.audit || []).push({
          ts: new Date().toISOString(), event: 'slip_sent_to_broker',
          to: rb.jid, broker: bc.name, matched_on: bc.matched_on });
        await audit('slip_sent_to_broker', session.who, chatId,
          { sauda_no: data.sauda_no, to: rb.jid, broker: bc.name,
            matched_on: bc.matched_on, outcome: 'ok' });
      } else {
        // The broker's number may not be on WhatsApp, or may never have
        // messaged this bot (a @lid only works after contact). This
        // reply is UNCONDITIONAL -- the purchaser always learns the
        // outcome, success or failure, never silence.
        await reply(sock, msg,
          `⚠ Slip not delivered to *${bc.name}* `
          + `(${bc.phone || bc.lid}).\n`
          + 'Forward it yourself. Check their number.');
        (session.audit = session.audit || []).push({
          ts: new Date().toISOString(), event: 'slip_send_failed',
          to: bc.phone || bc.lid, error: lastErr.message });
        await audit('slip_send_failed', session.who, chatId,
          { sauda_no: data.sauda_no, to: bc.phone || bc.lid,
            broker: bc.name, error: lastErr.message, outcome: 'error' });
      }
    } else if (bc && !bc.send) {
      await reply(sock, msg,
        `ℹ *${bc.name}* is set to "Send Slip = N" in the Brokers sheet — `
        + 'forward the slip above yourself.');
    } else if (!bc) {
      await audit('slip_not_autosent', session.who, chatId,
        { sauda_no: data.sauda_no, broker: s.broker_name,
          reason: 'broker not in Brokers sheet' });
      await reply(sock, msg,
        `ℹ *${s.broker_name}* is not in the Brokers sheet.\n`
        + 'Slip not sent to them. Add their number there.');
    }
  }
  session.state = 'IDLE';
  session.sauda = null;
  _pushing.delete(chatId);
}

// ================================================================= menu --
// "menu" -> a poll with five choices. A broker gets his own things at once;
// a Head / Viewer is then asked which broker and which date.
const MENU_OPTS = ['1. Sauda Confirmation Slip', '2. Sauda Details', '3. Pending POs',
                   "4. Today's Arrival Report", '5. Range Arrival Report', '6. Sauda Format',
                   '7. MR Report', '8. Pending MR Settlement'];
const MENU_ACTS = ['slip', 'requests', 'pending', 'todayarr', 'arrival', 'sample', 'mr', 'pendmr'];
// broker menus sent before this change still work when tapped
const MENU_OPTS_V2 = ['1. Sauda Confirmation Slip', '2. Sauda Details', '3. Pending POs',
                      '4. Arrival Report', '5. Sauda Format'];
// Head / Viewer menu: short, one job per option
const HEAD_MENU = ['1. Sauda Details', '2. Pending Saudas', '3. Default Pending PO',
                   '4. Range Pending PO', "5. Today's Arrival Report", '6. Range Arrival Report',
                   "7. Today's Sauda Report", '8. Range Sauda Report', '9. Sauda Slip',
                   '10. Sauda Format', '11. MR Report', '12. Pending MR Settlement'];
const HEAD_ACTS = ['details', 'waiting', 'defpo', 'rangepo', 'todayarr', 'rangearr',
                   'todayrep', 'rangerep', 'slip', 'format', 'mr', 'pendmr'];
// Viewer / Management / Master Broker: the Head's menu without Sauda Format
const VIEWER_MENU = [...HEAD_MENU.slice(0, 9), '10. MR Report', '11. Pending MR Settlement'];
// (HEAD_MENU / HEAD_ACTS / VIEWER_MENU above: kept only so taps on menu
//  cards sent before this version still work.)

// CURRENT staff menus, built per role from (label, action) pairs. WhatsApp
// shows at most 12 options on a card, so Default / Range Pending PO became
// one "Pending PO" (it asks: all open POs, or dates).
const STAFF_ITEMS = [
  ['Sauda Details', 'details'], ['Pending Saudas', 'waiting'], ['Pending PO', 'po'],
  ['Arrival Report', 'arr'], ['Sauda Report', 'rep'],
  ['Sauda Slip', 'slip'], ['Sauda Format', 'format'], ['MR Report', 'mr'],
  ['Pending MR Settlement', 'pendmr'], ['Delete Sauda', 'delete'],
];
// Sauda Format: Heads, and Support (to check the format being sent is the current one)
function staffMenu(role, support = false) {
  const items = STAFF_ITEMS.filter(([, a]) =>
    (a === 'format' ? (role === 'head' || !!support) : true)
    && (a === 'delete' ? (role === 'head' || role === 'master_broker') : true));
  return { labels: items.map(([l], i) => `${i + 1}. ${l}`), acts: items.map(([, a]) => a) };
}
// one "Sauda Report" / "Arrival Report" option: the date question takes
// "today" as well as any range
const ASK_REP = '📅 Sauda report for which dates?\ne.g. *today* · yesterday · last 7 days · 01-10-26 to 24-10-26';
const ASK_ARR = '📅 Arrival report for which dates?\ne.g. *today* · yesterday · last 7 days · 01-10-26 to 24-10-26';
const ASK_PO = '📅 Which POs?\nType *all* for every open PO, or dates e.g. 01-04-26 to 24-10-26';
const ASK_DEL_NO = '🗑 *Delete Sauda*\nType the sauda number (e.g. 2627000019). Several? Type them all.\n*cancel* to stop.';
const ASK_PENDMR = '⏳ Pending MR Settlement — which broker?\nType a name, or *all* for every broker.';
const ASK_PENDMR_DATE = '📅 Which gatepass dates? (the day the lorry came in)\ne.g. today · last 7 days · 01-10-26 to 13-10-26';
const ASK_MR_ALL = '📅 Which settlement date? (all brokers)\ne.g. today · 07-10-26 · 01-10-26 to 07-10-26';
const ASK_MR = '📅 Which settlement dates? (the day the MR was settled)\ne.g. today · last 7 days · 01-10-26 to 07-10-26';
// menus sent before the rename still work when tapped
const MENU_OPTS_OLD = ['1. Slip', '2. Pending Requests', '3. Pending POs',
                       '4. Arrival Report', '5. Sample'];
const _menuFlow = new Map();          // chat -> { action, step, broker, options, at }

async function sendMenu(sock_, msg, who) {
  const jid = msg.key.remoteJid;
  const isHead = who.role === 'head' || who.role === 'viewer' || who.role === 'master_broker';
  const sm = isHead ? staffMenu(who.role, !!who.support) : null;
  const opts = isHead ? sm.labels : MENU_OPTS;
  const title = 'MENU · tap one (or type its number)';
  const secret = crypto.randomBytes(32);
  _lastMenu.set(jid, { kind: isHead ? 'menu_head' : 'menu', size: opts.length, at: Date.now(),
                       acts: sm ? sm.acts : null });
  try {
    const res = await sock_.sendMessage(jid, { poll: {
      name: title, values: opts, selectableCount: 1, messageSecret: secret } });
    _rememberSent(res);
    const P = pollsLoad();
    P[res.key.id] = { kind: isHead ? 'menu_head' : 'menu', jid, jid_alt: (msg.key && msg.key.remoteJidAlt) || '', at: Date.now(),
                      secret: secret.toString('base64'),
                      ...(sm ? { labels: sm.labels, acts: sm.acts } : {}) };
    pollsSave();
  } catch (e) {
    console.log(`[menu] poll failed (${e.message}); text menu instead`);
    await reply(sock_, msg, `*MENU* · type the number\n${opts.join('\n')}`);
  }
}

// The last menu sent to each chat: a typed number ("3") picks that option,
// so a menu works even when a tap does not reach the bot.
const _lastMenu = new Map();          // chat -> { kind, size, at }
async function handleTypedMenuNumber(msg, sock_, who, ids, n) {
  const chatId = msg.key.remoteJid;
  const lm = _lastMenu.get(chatId);
  if (!lm || Date.now() - lm.at > 60 * 60 * 1000 || n < 1 || n > lm.size) return false;
  const idx0 = n - 1;
  console.log(`  -> menu option ${n} typed`);
  if (lm.kind === 'menu_head') {
    if (!['head', 'viewer', 'master_broker'].includes(who.role)) return false;
    const acts = lm.acts || staffMenu(who.role, !!who.support).acts;
    await handleHeadMenu(msg, sock_, who, ids, acts[idx0]);
    return true;
  }
  if (!['broker', 'head', 'viewer'].includes(who.role)) return false;
  await handleMenuChoice(msg, sock_, who, ids, idx0);
  return true;
}

const ASK_BROKER = '👤 Which broker? Type the name.';
const ASK_RANGE = '📅 Which dates?\ne.g. 01-09-26 to 30-09-26 · last 10 days · today';
const ASK_DAY = '📅 Which date?\ne.g. today · 24-09-26';

// Head / Viewer tapped an option of the new menu
// ------------------------------------------------------- Delete Sauda ----
// A Head or the Master Broker deletes a sauda that was already booked:
// number → details → reason → YES. It is a mark in the database (as in the
// Database app): the sauda leaves slips, lookups and every total, and the
// sauda report lists it under "Deleted saudas". The broker and the other
// Heads are told.
const _num = (n) => Number(n || 0).toLocaleString('en-IN', { maximumFractionDigits: 2 });
const _brief = (s) => `*${s.sauda_no}* · ${s.broker_name || '—'}`
  + ` · ${_num(s.qty_qtl)} Qtl @ Rs ${_num(s.price)}`
  + (s.lorries ? ` · ${s.lorries} lorr${Number(s.lorries) === 1 ? 'y' : 'ies'}` : '')
  + (s.day ? ` · booked ${fmtD(s.day)}` : '');

async function handleDeleteFlow(msg, sock_, who, ids, t, fl) {
  // The Head / Master Broker just types the sauda number(s): deleted at once
  // (marked deleted in SQL -- the office can restore it in the Database app).
  const chatId = msg.key.remoteJid;
  const nos = [...new Set(String(t).match(/\d{10}/g) || [])];
  if (!nos.length) return reply(sock_, msg, `⚠ That is not a sauda number.\n${ASK_DEL_NO}`);
  _menuFlow.delete(chatId);
  for (const no of nos) {
    let d;
    try {
      ({ data: d } = await axios.post(`${SERVICE}/sauda/delete`,
        { no, reason: `Deleted on WhatsApp by ${who.name || 'Head'}`, ids }, { timeout: 30000 }));
    } catch (e) {
      await reply(sock_, msg, `⚠ System busy -- sauda ${no} was NOT deleted. Try again.`);
      continue;
    }
    if (!d.ok) { await reply(sock_, msg, d.message || `⚠ Sauda ${no} not deleted.`); continue; }
    const s = d.sauda;
    await reply(sock_, msg, `🗑 Deleted: ${_brief(s)}`
      + (d.sap_note ? `\n${d.sap_note}` : '')
      + '\n(The office can restore it in the Database app if needed.)');
    // (the database logs this deletion itself, with who / why / via WhatsApp)
    await notifyHeads(sock_, `🗑 *Sauda deleted*\n${_brief(s)}\nBy: ${d.by}`, who.name).catch(() => {});
    try {
      const { data: bc } = await axios.get(`${SERVICE}/contacts/broker`,
        { params: { name: s.broker_name, code: s.broker_code }, timeout: 15000 });
      if (bc.ok && bc.contact && bc.contact.send) {
        const rec = (bc.contact.recipients && bc.contact.recipients.length)
          ? bc.contact.recipients : [{ phone: bc.contact.phone, lid: bc.contact.lid, jid: bc.contact.jid }];
        const done = new Set();
        for (const x of rec) {
          const rb = await resolveSendJid(sock_, x.phone || x.lid || x.jid);
          if (!rb.jid || done.has(rb.jid)) continue;
          done.add(rb.jid);
          await sendToIds(sock_, [rb.jid], { text: `❌ Your sauda ${_brief(s)} has been *cancelled* by our purchase desk.` });
        }
      }
    } catch { /* broker not in the sheet: nothing to tell */ }
  }
}

async function handleHeadMenu(msg, sock_, who, ids, act) {
  const chatId = msg.key.remoteJid;
  if (!act) return;
  await audit('menu_choice', who, chatId, { choice: act });
  _menuFlow.delete(chatId);
  if (act === 'delete') {
    if (!['head', 'master_broker'].includes(who.role)) {
      return reply(sock_, msg, '⚠ Only the purchase desk or the Master Broker can delete a sauda.');
    }
    _menuFlow.set(chatId, { action: 'delete', step: 'no', at: Date.now() });
    return reply(sock_, msg, ASK_DEL_NO);
  }
  if (act === 'format' && who.role !== 'head' && !who.support) return;
  if (act === 'rep') {                       // Sauda Report: just the dates
    _menuFlow.set(chatId, { action: 'rangerep', step: 'date', ask: 'rep', at: Date.now() });
    return reply(sock_, msg, ASK_REP);
  }
  if (act === 'arr') act = 'rangearr';       // Arrival Report: broker, then dates (today allowed)
  if (act === 'details') return handleHeadSaudaDetails(msg, sock_);
  if (act === 'waiting') return handleAllOpen(msg, sock_, who.role === 'head', who);
  if (act === 'format') return reply(sock_, msg, BROKER_TEMPLATE);
  if (act === 'todayrep') {
    const t = localISO();
    return handleReportFlow(msg, sock_, getSession(chatId), who, 'report', who.role === 'head', [t, t]);
  }
  if (act === 'rangerep') {
    _menuFlow.set(chatId, { action: 'rangerep', step: 'date', at: Date.now() });
    return reply(sock_, msg, ASK_RANGE);
  }
  if (act === 'pendmr') {
    _menuFlow.set(chatId, { action: 'pendmr', step: 'broker', at: Date.now() });
    return reply(sock_, msg, ASK_PENDMR);
  }
  if (act === 'mr') {
    // MR Report for Heads / Management: ALL brokers -- only the date
    _menuFlow.set(chatId, { action: 'mrall', step: 'date', at: Date.now() });
    return reply(sock_, msg, ASK_MR_ALL);
  }
  // all others: broker first
  _menuFlow.set(chatId, { action: act, step: 'broker', at: Date.now() });
  return reply(sock_, msg, ASK_BROKER);
}

// Sauda Details (Head): what was accepted, rejected and ignored in 24 hours
// sauda numbers deleted since booking (shown as such in Sauda Details)
async function deletedSaudaNos() {
  try {
    const { data } = await axios.get(`${SERVICE}/saudas/deleted`, { timeout: 10000 });
    return new Set((data.nos || []).map(String));
  } catch { return new Set(); }
}

async function handleHeadSaudaDetails(msg, sock_) {
  const DEL = await deletedSaudaNos();
  await reqRollover(sock_);
  await reqExpire(sock_);
  const st = reqLoad();
  const now = Date.now();
  const recent = Object.values(st.items).filter((r) =>
    ['booked', 'denied', 'expired'].includes(r.status)
    && now - Date.parse(r.decided_at || r.received_at) < 24 * 3600000)
    .sort((a, b) => Date.parse(a.decided_at || a.received_at) - Date.parse(b.decided_at || b.received_at));
  const waiting = Object.values(st.items).filter((r) => r.status === 'pending').length;
  const hm = (iso) => { const d = new Date(iso); const p = (n) => String(n).padStart(2, '0');
    return `${p(d.getHours())}:${p(d.getMinutes())}`; };
  // Accepted saudas come from the DATABASE as well: every sauda booked in
  // the last 24 hours, also those entered from slips / reports / by hand,
  // or booked before this app was (re)installed. Never "0" while SQL has them.
  let sqlRows = [], sqlOk = true;
  try {
    const { data } = await axios.get(`${SERVICE}/saudas/recent`, { params: { hours: 24 }, timeout: 30000 });
    sqlOk = !!data.sql_ok;
    sqlRows = data.saudas || [];
  } catch { sqlOk = false; }
  const haveNos = new Set(recent.filter((r) => r.status === 'booked').map((r) => String(r.sauda_no)));
  for (const x of sqlRows) {
    if (haveNos.has(String(x.sauda_no)) || DEL.has(String(x.sauda_no))) continue;
    haveNos.add(String(x.sauda_no));
    recent.push({ status: 'booked', sauda_no: x.sauda_no, decided_at: x.booked_at,
                  decided_by: x.booked_by + (x.source && x.source !== 'bot' ? ` (entered via ${x.source})` : ''),
                  sauda: { broker_name: x.broker_name, qty_qtl: x.qty_qtl, price: x.price } });
  }
  recent.sort((a, b) => Date.parse(a.decided_at || a.received_at) - Date.parse(b.decided_at || b.received_at));
  const L = ['*Sauda Details · last 24 hrs*'];
  if (!sqlOk) L.push('⚠ The database could not be reached -- only this PC\'s records are shown.');
  const G = [['booked', '✅ Accepted'], ['denied', '❌ Rejected'], ['expired', '⌛ Ignored (no answer)']];
  for (const [k, title] of G) {
    const g = recent.filter((r) => r.status === k);
    L.push('', `${title}: ${g.length}`);
    for (const r of g) {
      const s = r.sauda || {};
      L.push(`• ${s.broker_name || '—'} · ${inr(s.qty_qtl)} Qtl @ Rs ${inr(s.price)}`
        + (k === 'booked' ? ` · Sauda ${r.sauda_no || '—'}${DEL.has(String(r.sauda_no)) ? ' · 🗑 DELETED' : ''}` : '')
        + (r.decided_at ? ` · ${hm(r.decided_at)}` : '')
        + (r.decided_by && k !== 'expired' ? ` · ${r.decided_by}` : ''));
    }
  }
  L.push('', waiting ? `⏳ Still waiting: ${waiting} — tap *Pending Saudas*` : '⏳ Nothing waiting.');
  await reply(sock_, msg, L.join('\n'));
}

async function handleMenuChoice(msg, sock_, who, ids, idx) {
  const chatId = msg.key.remoteJid;
  const act = MENU_ACTS[idx];
  await audit('menu_choice', who, chatId, { choice: MENU_OPTS[idx] });
  if (act === 'sample') {
    await sendSamples(sock_, msg, who);
    return;
  }
  if (who.role === 'broker') {
    if (act === 'slip') await handleBrokerSlip(msg, sock_, getSession(chatId), who, 0);
    else if (act === 'requests') await handleMyRequests(msg, sock_, who);
    else if (act === 'todayarr') {
      const t0 = localISO();                       // his own arrivals of today, at once
      await handleBrokerReport(msg, sock_, who, ids, 'arrival', [t0, t0], '');
    } else if (act === 'arrival') {
      // Range Arrival Report: which dates? (his own -- no broker question)
      _menuFlow.set(chatId, { action: 'rangearr', step: 'date', broker: '', own: true, at: Date.now() });
      await reply(sock_, msg, ASK_RANGE);
    } else if (act === 'pendmr') {
      // Pending MR Settlement: which gatepass dates? (his own -- no broker question)
      _menuFlow.set(chatId, { action: 'pendmr', step: 'date', broker: '', own: true, at: Date.now() });
      await reply(sock_, msg, ASK_PENDMR_DATE);
    } else if (act === 'mr') {
      // MR Report: which dates? (his own MRs -- no broker question)
      _menuFlow.set(chatId, { action: 'mr', step: 'date', broker: '', own: true, at: Date.now() });
      await reply(sock_, msg, ASK_MR);
    } else await handleBrokerReport(msg, sock_, who, ids, act, null, '');
    return;
  }
  // Head / Viewer
  if (act === 'requests') {
    const st0 = reqLoad();
    if (Object.values(st0.items).some((r) => r.day === st0.day
        && ['booked', 'denied', 'expired'].includes(r.status))) {
      await handleRequestList(msg, sock_, false, true, who);    // today: booked / denied / expired
    }
    await handleAllOpen(msg, sock_, who.role === 'head', who);   // waiting, with the time left
    return;
  }
  _menuFlow.set(chatId, { action: act, step: 'broker', at: Date.now() });
  await reply(sock_, msg, '👤 Which broker? Type the name (a part is fine) or the vendor code.\n_cancel_ to stop');
}

const DATE_ASK = {
  slip: '📅 Which date? e.g. *today* · *prev* · 24-09-26 · 1 sep to 24 sep',
  pending: '📅 PO dates? *all* for everything · or e.g. since 1 apr 25 · 01-04-25 to 24-09-26',
  arrival: '📅 Which date? *latest* · *today* · *prev* · 24-09-26 · last 10 days',
};

async function handleMenuFlow(msg, sock_, who, ids, text) {
  const chatId = msg.key.remoteJid;
  const fl = _menuFlow.get(chatId);
  const t = String(text || '').trim().replace(/^[*_~\s]+|[*_~\s.!?]+$/g, '');
  if (/^(cancel|stop|exit|quit|no)$/i.test(t)) {
    _menuFlow.delete(chatId);
    await reply(sock_, msg, '✖ Stopped.');
    return;
  }
  fl.at = Date.now();
  if (fl.action === 'delete') return handleDeleteFlow(msg, sock_, who, ids, t, fl);
  if (fl.step === 'broker') {
    if (fl.action === 'pendmr' && /^(all|everyone|every|sab|all brokers)$/i.test(t)) {
      fl.all = true;
      fl.step = 'date';
      await reply(sock_, msg, `✅ All brokers\n${ASK_PENDMR_DATE}`);
      return;
    }
    let q = t;
    if (/^\d$/.test(t) && fl.options && fl.options[+t - 1]) q = fl.options[+t - 1];
    let res = {};
    try {
      ({ data: res } = await axios.get(`${SERVICE}/broker/resolve`, { params: { q }, timeout: 20000 }));
    } catch (e) {
      await reply(sock_, msg, '⚠ Service busy. Try again.');
      return;
    }
    if (res.reason === 'ambiguous') {
      fl.options = res.options;
      await reply(sock_, msg, '❓ Which one? Type the number.\n'
        + res.options.map((n, i) => `${i + 1}. ${n}`).join('\n'));
      return;
    }
    if (!res.ok) {
      await reply(sock_, msg, res.reason === 'master_down'
        ? '⚠ SAP vendor master not reachable. Try again later.'
        : (res.detail || res.why)
          ? `⚠ ${res.detail || res.why}\nType another name, or *cancel*.`
          : `❓ '${q.slice(0, 30)}' not found. Type the name again, or *cancel*.`);
      return;
    }
    fl.broker = res.name;
    fl.code = res.vendor_code || '';
    fl.options = null;
    const brokerQ = fl.code || fl.broker;
    // no date needed: answer at once
    if (fl.action === 'defpo') {
      _menuFlow.delete(chatId);
      await handleBrokerReport(msg, sock_, who, ids, 'pending', null, brokerQ);
      return;
    }
    if (fl.action === 'todayarr') {
      _menuFlow.delete(chatId);
      const t0 = localISO();
      await handleBrokerReport(msg, sock_, who, ids, 'arrival', [t0, t0], brokerQ);
      return;
    }
    fl.step = 'date';
    const ask = { rangepo: ASK_RANGE, rangearr: ASK_ARR, slip: ASK_DAY, mr: ASK_MR,
                  pendmr: ASK_PENDMR_DATE, po: ASK_PO }[fl.action]
      || DATE_ASK[fl.action] || ASK_RANGE;
    await reply(sock_, msg, `✅ ${res.name}\n${ask}`);
    return;
  }
  // step: date
  let range = null;
  const lt = t.toLowerCase();
  const open = (['pending', 'po'].includes(fl.action) && /^(all|everything|default|open|skip|-)$/.test(lt))
    || (fl.action === 'arrival' && /^(latest|last|skip|-)$/.test(lt));
  const ASKS = { rangepo: ASK_RANGE, rangearr: ASK_ARR, rangerep: ASK_REP, slip: ASK_DAY,
                 mr: ASK_MR, mrall: ASK_MR_ALL, pendmr: ASK_PENDMR_DATE, po: ASK_PO };
  if (!open) {
    range = splitNameAndDates(t).range;
    if (!range) {
      await reply(sock_, msg, `⚠ Date not clear.\n${ASKS[fl.action] || DATE_ASK[fl.action] || ASK_RANGE}`);
      return;
    }
  }
  _menuFlow.delete(chatId);
  if (fl.own) {
    // a broker asking for his OWN report: the sheet decides who he is
    const kind = fl.action === 'rangearr' ? 'arrival' : fl.action;
    await handleBrokerReport(msg, sock_, who, ids, kind, range, '');
  } else if (fl.action === 'rangerep') {
    await handleReportFlow(msg, sock_, getSession(chatId), who, 'report', who.role === 'head', range);
  } else if (fl.action === 'mrall') {
    await handleMrAll(msg, sock_, who, ids, range);
  } else if (fl.action === 'pendmr' && fl.all) {
    await handlePendingMrAll(msg, sock_, who, ids, range);
  } else if (fl.action === 'po') {
    await handleBrokerReport(msg, sock_, who, ids, 'pending', range, fl.code || fl.broker);
  } else if (fl.action === 'rangepo' || fl.action === 'rangearr') {
    await handleBrokerReport(msg, sock_, who, ids, fl.action === 'rangepo' ? 'pending' : 'arrival',
      range, fl.code || fl.broker);
  } else if (fl.action === 'slip') {
    await handleHeadSlips(msg, sock_, fl.broker, range[0], range[1], fl.code);
  } else {
    // the vendor code is exact -- also for a broker who is only in SAP
    await handleBrokerReport(msg, sock_, who, ids, fl.action, range, fl.code || fl.broker);
  }
}

// A Head/Viewer: that broker's slips in a date range
async function handleHeadSlips(msg, sock_, broker, from, to, code = '') {
  let list = [];
  try {
    const { data } = await axios.get(`${SERVICE}/saudas/by_broker`,
      { params: { name: broker, code: String(code || '').replace(/^0+/, ''), limit: 500 },
        timeout: 20000 });
    list = data.saudas || [];
  } catch (e) {
    await reply(sock_, msg, '⚠ System busy. Try again shortly.');
    return;
  }
  const inRange = list.filter((x) => {
    const d = bookedDay(x);
    return d && d >= from && d <= to;
  }).sort((a, b) => bookedKey(a).localeCompare(bookedKey(b)));
  const label = from === to ? fmtD(from) : `${fmtD(from)} to ${fmtD(to)}`;
  if (!inRange.length) {
    await reply(sock_, msg, `ℹ No saudas for ${broker} on ${label}.`);
    return;
  }
  if (inRange.length > 5) {
    const L = [`*${inRange.length} saudas · ${broker} · ${label}*`];
    for (const x of inRange.slice(0, 40)) {
      L.push(`${x.sauda_no} · ${x.total_qty_qtl || x.qty_qtl || '—'} Q @ Rs ${x.price_basis || x.price || '—'}`);
    }
    L.push('*sauda <no>* for a slip');
    await reply(sock_, msg, L.join('\n'));
    return;
  }
  for (const x of inRange) await handleSlipCmd(msg, sock_, x.sauda_no);
}

// A broker: his own requests -- still waiting, and today's outcome
async function handleMyRequests(msg, sock_, who) {
  const DEL = await deletedSaudaNos();
  await reqRollover(sock_);
  await reqExpire(sock_);
  const st = reqLoad();
  const chatId = msg.key.remoteJid;
  const now0 = Date.now();
  const mine = Object.values(st.items).filter((r) => (r.chat === chatId
      || (r.ids || []).includes(chatId))
    && r.status !== 'draft' && r.status !== 'cancelled'
    && (r.status === 'pending' || now0 - Date.parse(r.decided_at || r.received_at) < 24 * 3600000))
    .sort((a, b) => Date.parse(a.received_at) - Date.parse(b.received_at));
  if (!mine.length) {
    await reply(sock_, msg, 'ℹ No sauda requests in the last 24 hrs.');
    return;
  }
  const G = [['pending', '⏳ Waiting'], ['booked', '✅ Booked'],
             ['denied', '❌ Denied'], ['expired', '⌛ Expired (24 hrs)']];
  const now = Date.now();
  const left = (r) => {
    const ms = REQ_TTL_MS - (now - Date.parse(r.received_at));
    if (ms <= 0) return '24 hrs over';
    const h = Math.floor(ms / 3600000), m = Math.floor((ms % 3600000) / 60000);
    return `${h ? `${h}h ` : ''}${m}m left of 24 hrs`;
  };
  const at = (iso) => { const d = new Date(iso); const p = (n) => String(n).padStart(2, '0');
    return `${p(d.getDate())}-${p(d.getMonth() + 1)} ${p(d.getHours())}:${p(d.getMinutes())}`; };
  const L = ['*Sauda Details* (last 24 hrs)'];
  // several brokers on one number: everything together, broker by broker
  const firms = myFirms(who);
  const sections = firms.length > 1
    ? firms.map((f) => ({ f, items: mine.filter((r) => firmOf(who, r.sauda || {}) === f) }))
        .concat([{ f: { name: 'Other' }, items: mine.filter((r) => !firmOf(who, r.sauda || {})) }])
        .filter((x) => x.items.length)
    : [{ f: null, items: mine }];
  if (sections.length > 1 || (sections[0] && sections[0].f)) {
    L.push(`${mine.length} request${mine.length === 1 ? '' : 's'} · ${firms.length} brokers`);
  }
  for (const sec of sections) {
  if (sec.f) L.push('', `▸ *${sec.f.name}*`);
  for (const [k, title] of G) {
    const g = sec.items.filter((r) => r.status === k);
    if (!g.length) continue;
    L.push('', `${title} (${g.length})`);
    for (const r of g) {
      let tail = '';
      if (k === 'pending') tail = ` · ⏳ ${left(r)}`;
      else if (k === 'booked') tail = ` · Sauda ${r.sauda_no || '—'}${DEL.has(String(r.sauda_no)) ? ' · 🗑 cancelled' : ''}${r.decided_at ? ` · ${at(r.decided_at)}` : ''}`;
      else if (k === 'denied') tail = r.decided_at ? ` · ${at(r.decided_at)}` : '';
      else if (k === 'expired') tail = ' · no answer in 24 hrs';
      L.push(`• ${reqWhat(r)}${tail}`);
    }
  }
  }
  await reply(sock_, msg, L.join('\n'));
}

// ============================================================ MR LIVE --
// When an MR is settled in SAP, its Performa Report goes to that broker by
// itself: every MR_LIVE_EVERY_MIN minutes (default 60) between
// MR_LIVE_FROM and MR_LIVE_TO the service lists the newly settled MRs per
// broker number, ready as PDFs; they are sent one by one and every one that
// really went out is acknowledged (a failed one is tried again next round).
// After MR_LIVE_TO the Heads get one summary for the day.
let _mrLiveStarted = false;
let _mrLiveBusy = false;
let _mrLiveLast = 0;
let _mrLiveCfg = null;
let _mrLiveCfgAt = 0;
function startMrLive() {
  if (_mrLiveStarted) return;                  // one timer, whatever the reconnects
  _mrLiveStarted = true;
  setInterval(async () => {
    if (_mrLiveBusy) {
      if (Date.now() - _mrLiveLast < 2 * 3600 * 1000) return;
      console.error('[mr-live] previous round stuck for 2 h -- released');
      _mrLiveBusy = false;
    }
    const sk0 = currentSock();
    if (!sk0) return;
    try {
      if (!_mrLiveCfg || Date.now() - _mrLiveCfgAt > 15 * 60 * 1000) {
        ({ data: _mrLiveCfg } = await axios.get(`${SERVICE}/mr/live/config`, { timeout: 15000 }));
        _mrLiveCfgAt = Date.now();
      }
    } catch { return; }
    const cfg = _mrLiveCfg || {};
    if (!cfg.enabled) return;
    const hhmm = new Date().toTimeString().slice(0, 5);
    // after closing time: the day's summary for the Heads (once a day)
    if (hhmm >= cfg.to) {
      try {
        const { data } = await axios.post(`${SERVICE}/mr/live/summary`, {}, { timeout: 30000 });
        if (data && data.message) await notifyHeads(sk0, data.message);
      } catch { /* next minute */ }
      return;
    }
    if (hhmm < cfg.from) return;
    const everyMs = Math.max(15, Number(cfg.every_min) || 60) * 60 * 1000;
    if (Date.now() - _mrLiveLast < everyMs) return;
    _mrLiveBusy = true;
    _mrLiveLast = Date.now();
    try {
      await runMrLive(cfg);
    } catch (e) {
      console.error('[mr-live] stopped:', e && e.message);
    } finally {
      _mrLiveBusy = false;
    }
  }, 60 * 1000);
}

async function runMrLive(cfg) {
  let data;
  try {
    ({ data } = await axios.post(`${SERVICE}/mr/live/run`, {}, { timeout: 15 * 60 * 1000 }));
  } catch (e) {
    console.log(`[mr-live] service: ${e.message}`);
    return;
  }
  if (!data || !data.ok) {
    console.log(`[mr-live] ${data && data.message ? data.message : 'not run'}`);
    return;
  }
  const jobs = data.jobs || [];
  if (!jobs.length) { console.log('[mr-live] no newly settled MRs'); return; }
  const gapMs = Math.max(20, Number(data.gap_sec || cfg.gap_sec) || 90) * 1000;
  console.log(`[mr-live] ${jobs.length} broker number(s) to send`);
  for (let i = 0; i < jobs.length; i++) {
    const j = jobs[i];
    if (i > 0) await _sleep(gapMs * (0.7 + Math.random() * 0.6));
    const sk = await _liveSock(() => currentSock());
    let ok = false, why = '';
    try {
      if (!sk) throw new Error('WhatsApp not connected');
      const r = await _limit(resolveSendJid(sk, j.phone || j.lid), 60000, 'number lookup');
      if (!r.jid) throw new Error(r.error || 'no WhatsApp number');
      ok = await _limit(sendToIds(sk, [r.jid], {
        document: Buffer.from(j.pdf_b64, 'base64'), mimetype: 'application/pdf',
        fileName: j.filename, caption: j.caption }), 180000, 'send');
      if (!ok) why = 'WhatsApp send failed';
    } catch (e) { why = String(e.message || e).slice(0, 80); }
    try {
      await axios.post(`${SERVICE}/mr/live/ack`, ok
        ? { keys: j.keys, mrs: j.mrs, name: j.name, codes: j.codes || [] }
        : { failed: why, mrs: j.mrs, name: j.name, codes: j.codes || [] }, { timeout: 15000 });
    } catch { /* next round re-sends: nothing was marked */ }
    console.log(`[mr-live] ${j.name}: ${ok ? 'sent' : 'NOT sent (' + why + ')'} · ${j.mrs.join(', ')}`);
  }
}

// ============================================ daily arrival report (3 pm) --
// ARRIVAL_SCHEDULE in .env (HH:MM, "none" = off). Once a day, to every
// broker in the Brokers sheet with Send Slip = Y, his OWN arrivals of today.
// Nothing is sent to a broker with no arrivals that day.
const SCHED_FILE = path.resolve(__dirname2, 'arrival_sched.txt');
let _arrSchedBusy = false;
let _arrSchedBusyAt = 0;
let _arrSchedWhy = '';                    // why today's run has not started (logged once)
// any step that talks to WhatsApp Web gets a hard time limit: a hung step
// can never keep the daily job (and every later day) waiting forever
function _limit(p, ms, what) {
  let t;
  return Promise.race([p, new Promise((_, rej) => { t = setTimeout(() => rej(new Error(`${what}: no answer in ${Math.round(ms / 1000)} s`)), ms); })])
    .finally(() => clearTimeout(t));
}
let _arrSchedTimer = null;
// ONE timer for the life of the bot, always using the CURRENT connection.
// (It used to be started again on every WhatsApp reconnect, each copy
// holding the connection of its own day; at 3 pm an OLD copy could take the
// day and send through a dead connection -- so after the first day nothing
// arrived. Now only the live connection is ever used.)
function startArrivalScheduler() {
  if (_arrSchedTimer) return;
  const sockRef = () => currentSock();
  _arrSchedTimer = setInterval(async () => {
    if (_arrSchedBusy) {
      // a run that has not finished in 3 hours is stuck: release it, so
      // TOMORROW's run can never be blocked by today's
      if (Date.now() - _arrSchedBusyAt < 3 * 3600 * 1000) return;
      console.error('[arrival-3pm] previous run stuck for 3 h -- released');
      _arrSchedBusy = false;
    }
    const sk = sockRef();
    if (!sk || !sk.user) return;          // (the run itself waits for a live connection)
    let cfg;
    try {
      ({ data: cfg } = await axios.get(`${SERVICE}/broker/schedule`, { timeout: 15000 }));
    } catch { return; }
    if (!cfg.enabled) return;
    const [hh, mm] = String(cfg.time).split(':').map(Number);
    if (!Number.isFinite(hh) || !Number.isFinite(mm)) return;   // a broken time never fires
    const now = new Date();
    const due = new Date(now); due.setHours(hh, mm, 0, 0);
    const today = localISO();
    let last = '';
    try { last = fs.readFileSync(SCHED_FILE, 'utf8').trim(); } catch { /* first run */ }
    // once a day, at or after the time -- and if the PC / app was off then,
    // as soon as it is back, until 23:00 the same day
    const lateEnd = new Date(now); lateEnd.setHours(23, 0, 0, 0);
    if (last === today || now < due) return;
    if (now > lateEnd) {
      if (_arrSchedWhy !== today) {
        _arrSchedWhy = today;
        console.log(`[arrival-3pm] ${today}: not sent -- the app was not running between ${cfg.time} and 23:00`);
      }
      return;
    }
    _arrSchedBusy = true;
    _arrSchedBusyAt = Date.now();
    try {
      console.log(`[arrival-3pm] ${today}: starting the daily arrival report`);
      fs.writeFileSync(SCHED_FILE, today);         // never twice, even if it crashes
      await runArrivalDelivery(sockRef, cfg, today);
    } catch (e) {
      console.error('[arrival-3pm] stopped:', e && e.message);
    } finally {
      _arrSchedBusy = false;
    }
  }, 60 * 1000);
}

// ---- the 3 pm delivery -------------------------------------------------
// 1. every broker's report is fetched from SAP first (no WhatsApp traffic);
// 2. then sent ONE BY ONE, ARRIVAL_SEND_GAP_SEC apart (+/- 30 % at random) --
//    WhatsApp does not like many documents fired back-to-back;
// 3. what failed is tried once more at the end, 2 minutes later.
// The job can take an hour, so it always uses the CURRENT connection and
// waits (up to 5 min) while WhatsApp reconnects. Plain sends only.
const _sleep = (ms) => new Promise((res) => setTimeout(res, ms));
async function _liveSock(sockRef) {
  for (let k = 0; k < 60; k++) {
    const x = sockRef();
    if (x && x.user) return x;
    await _sleep(5000);
  }
  return null;
}

async function runArrivalDelivery(sockRef, cfg, today) {
  const gapMs = Math.max(20, Number(cfg.gap_sec) || 90) * 1000;
  let none = 0, failed = 0, sapDownRun = 0, stopped = '';
  const failedNames = [];
  const queue = [];
  let sk = await _liveSock(sockRef);
  if (!sk) {
    // not connected for 5 minutes: give the day back, so the next minute
    // (up to 3 hours after the time) tries again
    console.log('[arrival-3pm] WhatsApp not connected -- will try again in a minute');
    try { fs.writeFileSync(SCHED_FILE, ''); } catch { /* next tick */ }
    return;
  }
  // ---- 1. SAP ---------------------------------------------------------------
  for (const b of cfg.brokers || []) {
    if (sapDownRun >= 5) { stopped = 'SAP not answering (5 in a row)'; break; }
    try {
      // one combined PDF per person: every firm on this number
      const { data } = await axios.post(`${SERVICE}/broker/report`,
        { kind: 'arrival', scheduled: true, broker_name: b.name,
          firms: b.firms || [], from: today, to: today },
        { timeout: 120000 });
      if (data.ok || data.reason === 'empty') sapDownRun = 0;
      // only a real outage counts ("not in SAP vendor master" is not one)
      else if (['master_down', 'timeout', 'unreachable'].includes(data.reason)
               || /not reachable|timed? ?out|too slow|unreachable|HTTP 5\d\d/i
                 .test(String(data.message || ''))) sapDownRun++;
      if (!data.ok) {
        if (data.reason === 'empty') none++;
        else {
          failed++;
          const why = { no_code_anywhere: 'not in SAP vendor master', master_down: 'SAP not reachable',
                        sap: String(data.message || 'SAP error').replace(/^⚠\s*/, '') }[data.reason]
            || String(data.message || data.reason || 'error').replace(/^⚠\s*/, '');
          failedNames.push(`${b.name} (${why.slice(0, 60)})`);
        }
        continue;
      }
      if (!data.pdf_b64) { failed++; failedNames.push(`${b.name} (empty PDF)`); continue; }
      sk = (await _liveSock(sockRef)) || sk;
      const r = await _limit(resolveSendJid(sk, b.phone || b.lid), 60000, 'number lookup')
        .catch((e) => ({ jid: null, error: e.message }));
      if (!r.jid) { failed++; failedNames.push(`${b.name} (no WhatsApp number)`); continue; }
      queue.push({ b, jid: r.jid, content: {
        document: Buffer.from(data.pdf_b64, 'base64'), mimetype: 'application/pdf',
        fileName: data.filename || `Arrival_${today}.pdf`,
        caption: `📅 Today's arrivals\n${data.caption || ''}` } });
      await _sleep(1500);                         // gentle on SAP too
    } catch (e) {
      failed++;
      sapDownRun++;
      failedNames.push(`${b.name} (${String(e.message || e).slice(0, 40)})`);
      console.log(`[arrival-3pm] ${b.name}: ${e.message}`);
    }
  }
  if (queue.length > 1) {
    const mins = Math.max(1, Math.round((queue.length - 1) * gapMs / 60000));
    await _limit(notifyHeads(sk, `📤 Sending today's arrival report to ${queue.length} brokers, one by one `
      + `(about ${mins} min).`), 180000, 'heads note').catch(() => {});
  }
  // ---- 2. WhatsApp, one by one ------------------------------------------
  let sent = 0;
  const retry = [];
  for (let i = 0; i < queue.length; i++) {
    const q = queue[i];
    if (i > 0) await _sleep(gapMs * (0.7 + Math.random() * 0.6));
    sk = await _liveSock(sockRef);
    const ok = sk ? await _limit(sendToIds(sk, [q.jid], q.content), 180000, 'send').catch(() => false) : false;
    if (ok) sent++;
    else retry.push(q);
  }
  // ---- 3. once more for what failed --------------------------------------
  for (const q of retry) {
    await _sleep(120000);
    sk = await _liveSock(sockRef);
    const ok = sk ? await _limit(sendToIds(sk, [q.jid], q.content), 180000, 'send').catch(() => false) : false;
    if (ok) sent++;
    else { failed++; failedNames.push(`${q.b.name} (WhatsApp send failed twice)`); }
  }
  console.log(`[arrival-3pm] sent ${sent}, no arrivals ${none}, failed ${failed}`);
  sk = (await _liveSock(sockRef)) || sk;
  await audit('arrival_schedule_run', { name: 'scheduler', role: 'system' }, '',
    { sent, none, failed, gap_sec: Math.round(gapMs / 1000) });
  // Heads hear about the run only when something was sent or something
  // went wrong. "Sent to 0 brokers" on a day without arrivals only confuses.
  const _sup = await hasSupport();
  if (sent || ((failed || stopped) && !_sup)) {
    await _limit(notifyHeads(sk, (sent ? `📤 Arrival report sent to ${sent} broker${sent === 1 ? '' : 's'}` : '📤 Arrival report')
      + (_sup ? '' : (failed ? ` · ${failed} failed` : '')
      + (stopped ? `\n⚠ Stopped early: ${stopped}. The rest were not sent today.` : '')
      + (failedNames.length ? `\nNot sent: ${failedNames.slice(0, 8).join('; ')}`
         + (failedNames.length > 8 ? ` … +${failedNames.length - 8} more` : '') : ''))), 180000, 'heads note')
      .catch(() => {});
  }
  {
    if ((failed || stopped) && _sup) {
      await _limit(notifyIssue(sk, `⚠ 3 pm Arrival report: ${failed} failed`
        + (stopped ? `, stopped early (${stopped})` : '')
        + (failedNames.length ? `\nNot sent: ${failedNames.slice(0, 8).join('; ')}` : ''), false), 180000, 'issue note')
        .catch(() => {});
    }
  }
}

// ====================================================== broker reports --
// "pending" -> all pending POs (optionally PO dates: "pending 01-04-25 to 24-09-26")
// "arrival" -> the latest arrival days; "arrival 24-09-26" or a range.
// Live from SAP every time (the app reuses an identical answer for 90 s).
// The broker's SAP code comes from the Brokers sheet, found by the ids the
// message came from -- a broker can never ask for someone else's report.
const _reportBusy = new Set();
const _reportLast = new Map();          // chat+kind -> time of last answer
const _reportWarned = new Set();        // one heads-alert per problem per day

// "uttam 01-09-26 to 24-09-26" -> { name: 'uttam', range: [..], dated: true }
// The longest ending that reads as a date is the date; the rest is a name.
// words that are never part of a broker name or a date
const _FILLER = new Set(['report', 'reports', 'please', 'pls', 'plz', 'kindly',
  'send', 'show', 'give', 'details', 'detail', 'list', 'all', 'po', 'pos',
  "po's", 'data', 'status', 'info']);
function splitNameAndDates(text) {
  const toks = String(text || '')
    .replace(/[?!"'`*_~]+/g, ' ')                  // "arrival?" / *arrival*
    .replace(/[.,;:]+(\s|$)/g, ' ')                // trailing dots / commas
    .trim().split(/\s+/).filter(Boolean)
    .filter((w) => !_FILLER.has(w.toLowerCase()));
  for (let k = 0; k < toks.length; k++) {
    const r = parseDateRequest(toks.slice(k).join(' '));
    if (r) return { name: toks.slice(0, k).join(' '), range: r, dated: true };
  }
  return { name: toks.join(' '), range: null, dated: false };
}

// kind: 'pending' | 'arrival' · range: [from, to] or null · query: broker
// name typed by a HEAD (empty for a broker asking for himself)
// Pending MR Settlement of ALL brokers -- Heads / Viewers / Master Broker
async function handlePendingMrAll(msg, sock_, who, ids, range = null) {
  const chatId = msg.key.remoteJid;
  try {
    const [from, to] = range || [null, null];
    await reply(sock_, msg, '⏳ Pending MR Settlement · all brokers'
      + (from ? ` · gatepass ${from === to ? fmtD(from) : `${fmtD(from)} to ${fmtD(to)}`}` : '') + '…');
    const { data } = await axios.post(`${SERVICE}/mr/pending/all`, { ids, from, to },
      { timeout: 10 * 60 * 1000 });
    if (!data.ok) { await reply(sock_, msg, data.message || '⚠ Not available.'); return; }
    await sendToIds(sock_, [chatId], {
      document: Buffer.from(data.pdf_b64, 'base64'), mimetype: 'application/pdf',
      fileName: data.filename, caption: data.caption });
    await audit('pending_mr_all_sent', who, chatId, {});
  } catch (e) {
    await reply(sock_, msg, `⚠ Could not make it now (${String(e.message || e).slice(0, 60)}). Try again.`);
  }
}

// All MRs settled on the date(s), every broker -- Heads / Management only
const _mrAllBusy = new Set();
async function handleMrAll(msg, sock_, who, ids, range) {
  const chatId = msg.key.remoteJid;
  if (_mrAllBusy.has(chatId)) { await reply(sock_, msg, '⏳ Already preparing it.'); return; }
  _mrAllBusy.add(chatId);
  const [from, to] = range || [localISO(), localISO()];
  try {
    await reply(sock_, msg, `⏳ Performa Report · all brokers · settled ${from === to
      ? fmtD(from) : `${fmtD(from)} to ${fmtD(to)}`}…`);
    const { data } = await axios.post(`${SERVICE}/mr/all`, { ids, from, to },
      { timeout: 10 * 60 * 1000 });
    if (!data.ok) { await reply(sock_, msg, data.message || '⚠ Not available.'); return; }
    await sendToIds(sock_, [chatId], {
      document: Buffer.from(data.pdf_b64, 'base64'), mimetype: 'application/pdf',
      fileName: data.filename, caption: data.caption });
    await audit('mr_all_sent', who, chatId, { from, to });
  } catch (e) {
    await reply(sock_, msg, `⚠ Could not make it now (${String(e.message || e).slice(0, 60)}). Try again.`);
  } finally {
    _mrAllBusy.delete(chatId);
  }
}

async function handleBrokerReport(msg, sock_, who, ids, kind, range, query = '') {
  const chatId = msg.key.remoteJid;
  const kindName = { mr: 'MR', pending: 'pending PO', arrival: 'arrival',
                     pendmr: 'pending MR settlement' }[kind] || kind;
  const key = `${chatId}|${kind}|${String(query).toLowerCase()}`;
  if (_reportBusy.has(key)) {
    await reply(sock_, msg, '⏳ Already preparing it.');
    return;
  }
  let from = null;
  let to = null;
  if (range) {
    [from, to] = range;
    if (from > localISO()) {
      await reply(sock_, msg, '⚠ That date is in the future.');
      return;
    }
  }
  // the SAME question again within 20 s gets no second PDF
  const same = `${key}|${from}|${to}`;
  const last = _reportLast.get(same) || 0;
  if (Date.now() - last < 20_000) {
    await reply(sock_, msg, '⏳ Just sent. Wait a few seconds.');
    return;
  }
  _reportBusy.add(key);
  const slow = setTimeout(() => {
    reply(sock_, msg, '⏳ Fetching from SAP…').catch(() => {});
  }, 6000);
  try {
    let data;
    try {
      ({ data } = await axios.post(`${SERVICE}/broker/report`,
        { kind, ids, from, to, broker_query: query || '' }, { timeout: 300000 }));
    } catch (e) {
      clearTimeout(slow);
      await reply(sock_, msg, '⚠ Report service busy. Try again later.');
      return;
    }
    clearTimeout(slow);
    if (!data.ok && data.reason === 'empty' && data.warn_heads) {
      const k = `${localISO()}|partial|${data.warn_heads}`;
      if (!_reportWarned.has(k)) {
        _reportWarned.add(k);
        await notifyIssue(sock_, `⚠ ${kindName} report for ${who.name || 'broker'}: ${data.warn_heads}`);
      }
    }
    if (!data.ok) {
      const sapWhy = data.reason === 'sap' && data.detail
        ? `\nIssue: ${plainSapReason(data.detail)}.` : '';
      await reply(sock_, msg, (data.message || '⚠ Report failed.') + sapWhy);
      await audit('broker_report_refused', who, chatId,
        { kind, reason: data.reason, detail: data.detail || '' });
      if (data.reason === 'sap' && data.detail) {
        const ik = `${new Date().toISOString().slice(0, 13)}|sap|${kind}|${String(data.detail).slice(0, 40)}`;
        if (!_reportWarned.has(ik)) {
          _reportWarned.add(ik);
          await notifyIssue(sock_, `⚠ *${kindName}* report for ${who.name || 'someone'} (${who.role || ''}) failed in SAP.\n`
            + `They were told: ${String(data.message || '').replace(/^⚠\s*/, '').slice(0, 120)}\n`
            + `SAP: ${String(data.detail).replace(/<[^>]*>/g, ' ').replace(/\s+/g, ' ').slice(0, 300)}`);
        }
      }
      // things only the desk can fix: tell the Heads once a day
      const day = localISO();
      let alert = null;
      if (data.reason === 'no_code_anywhere' || data.reason === 'no_vendor_code') {
        alert = `⚠ ${data.broker || who.name} asked for *${kindName}*: `
          + (data.detail || 'name not found in SAP vendor master. Write it as in SAP in the Brokers sheet.');
      } else if (data.notify_heads) {
        alert = `⚠ Broker ${kindName} report: ${String(data.message || '').replace(/^⚠\s*/, '')}\n${String(data.detail || '').slice(0, 160)}`;
      }
      if (alert) {
        const k = `${day}|${data.reason}|${data.broker || who.name}|${kind}`;
        if (!_reportWarned.has(k)) {
          _reportWarned.add(k);
          if (_reportWarned.size > 500) _reportWarned.clear();
          await notifyIssue(sock_, alert);
        }
      }
      return;
    }
    const buf = Buffer.from(data.pdf_b64, 'base64');
    try {
      await sendTo(sock_, msg, {
        document: buf, mimetype: 'application/pdf',
        fileName: data.filename, caption: data.caption,
      });
    } catch (e) {
      console.log(`[broker-report] PDF send failed: ${e.message}`);
      await reply(sock_, msg, '⚠ Could not send the PDF. Try again.').catch(() => {});
      return;
    }
    _reportLast.set(same, Date.now());
    if (_reportLast.size > 2000) _reportLast.clear();
    // some of the broker's firms could not be included (bad code in the
    // sheet): the broker got the rest; the desk is told once a day
    if (data.warn_heads) {
      const k = `${localISO()}|partial|${data.warn_heads}`;
      if (!_reportWarned.has(k)) {
        _reportWarned.add(k);
        await notifyIssue(sock_, `⚠ ${kindName} report for ${who.name || 'broker'}: ${data.warn_heads}`);
      }
    }
    await audit('broker_report_sent', who, chatId,
      { kind, from, to, file: data.filename });
  } finally {
    clearTimeout(slow);
    _reportBusy.delete(key);
  }
}

// Shown by 'status' -- tells at a glance which version is really running.
const BOT_BUILD = '2026-12-14c · WhatsApp 1.34.8';

// ============================================================== requests --
// NEW FLOW (brokers message the bot directly):
//   broker sends the format  -> numbered Request (#1, #2 ... per day)
//   every Head gets the card  -> "OK 3" books it in SAP, "NO 3" denies it
//   booked  -> slip to the Head AND to the broker
//   denied  -> short denial to the broker
//   midnight -> numbering restarts at 1 (pending requests stay open);
//   24 hrs after arrival an unapproved request is
//               auto-denied and the broker is told.
// The day's requests live in requests.json (atomic writes) so a restart
// never loses or renumbers anything; finished days are archived under
// requests_history\.
const REQ_FILE = path.resolve(__dirname2, 'requests.json');
const REQ_HIST = path.resolve(__dirname2, 'requests_history');
let _req = null;

const dmy = (iso) => { const [y, m, d] = iso.split('-'); return `${d}-${m}-${y}`; };

function _readStore(f) {
  const j = JSON.parse(fs.readFileSync(f, 'utf8'));
  if (!j || !j.day || typeof j.items !== 'object' || !Number.isFinite(j.seq)) {
    throw new Error('bad shape');
  }
  if (!Array.isArray(j.msgs)) j.msgs = [];
  // items are keyed "YYYY-MM-DD#n": numbers restart every day but a
  // request lives 24 hours, so yesterday's #3 and today's #3 can coexist
  for (const [k, r] of Object.entries(j.items)) {
    if (!k.includes('#') && r && r.day) {
      delete j.items[k];
      j.items[`${r.day}#${r.no}`] = r;
    }
  }
  return j;
}
const reqKey = (r) => `${r.day}#${r.no}`;
const REQ_TTL_MS = (Number(process.env.REQ_TTL_MIN) || 24 * 60) * 60 * 1000;

// Write one day's requests to requests_history\<day>.json (audit copy).
function archiveDay(day) {
  try {
    const st = reqLoad();
    const items = Object.values(st.items).filter((r) => r.day === day);
    let prev = {};
    const f = path.join(REQ_HIST, `${day}.json`);
    try { prev = JSON.parse(fs.readFileSync(f, 'utf8')).items || {}; } catch {}
    for (const r of items) prev[String(r.no)] = r;
    fs.mkdirSync(REQ_HIST, { recursive: true });
    fs.writeFileSync(f, JSON.stringify({ day, items: prev }, null, 1), 'utf8');
    // local copies are kept 7 days only (the audit lives in SQL)
    const cut = Date.now() - 7 * 86400_000;
    for (const n of fs.readdirSync(REQ_HIST)) {
      const fp = path.join(REQ_HIST, n);
      try { if (fs.statSync(fp).mtimeMs < cut) fs.unlinkSync(fp); } catch { /* skip */ }
    }
  } catch (e) { console.log(`[requests] archive failed: ${e.message}`); }
}

// "3" -> the request #3 meant by the Head.
//   { r }            exactly one fits
//   { none: true }   no #3 in the last 24 hours
//   { many: [...] }  yesterday's #3 AND today's #3 both still pending
function reqFind(n) {
  const st = reqLoad();
  const c = Object.values(st.items).filter((r) => r.no === Number(n));
  if (!c.length) return { none: true };
  if (c.length === 1) return { r: c[0] };
  const pend = c.filter((r) => r.status === 'pending');
  if (pend.length === 1) return { r: pend[0] };
  if (pend.length > 1) return { many: pend };
  return { r: c.find((r) => r.day === st.day) || c[c.length - 1] };
}
const reqLabel = (r) => (r.day === reqLoad().day ? `#${r.no}` : `#${r.no} (${dmy(r.day).slice(0, 5)})`);

// Load order: requests.json -> requests.json.bak. A damaged file must
// NEVER silently restart the numbering mid-day (a second "#1" would make
// "OK 1" ambiguous), so it is kept aside for inspection and the backup,
// written on every save, is used instead.
function reqLoad() {
  if (_req) return _req;
  for (const f of [REQ_FILE, REQ_FILE + '.bak']) {
    if (!fs.existsSync(f)) continue;
    try {
      _req = _readStore(f);
      if (f !== REQ_FILE) console.log('[requests] main file unreadable; using backup');
      return _req;
    } catch (e) {
      console.log(`[requests] ${path.basename(f)} unreadable (${e.message})`);
      if (f === REQ_FILE) {
        try { fs.copyFileSync(f, `${f}.corrupt-${Date.now()}`); } catch {}
      }
    }
  }
  _req = { day: localISO(), seq: 0, items: {}, msgs: [] };
  return _req;
}

function reqSave() {
  const body = JSON.stringify(_req, null, 1);
  const tmp = REQ_FILE + '.tmp';
  try {
    fs.writeFileSync(tmp, body, 'utf8');
    try {
      fs.renameSync(tmp, REQ_FILE);
    } catch {
      // Windows: antivirus / indexer can hold the target for a moment
      fs.writeFileSync(REQ_FILE, body, 'utf8');
      try { fs.unlinkSync(tmp); } catch {}
    }
    try { fs.writeFileSync(REQ_FILE + '.bak', body, 'utf8'); } catch {}
  } catch (e) {
    console.log(`[requests] SAVE FAILED: ${e.message}`);
  }
}

// Inbound message ids already acted on, kept WITH the store so a restart
// or a WhatsApp re-delivery can never create a request or a booking twice.
function seenMsg(msg) {
  const id = msg && msg.key && msg.key.id;
  if (!id) return false;
  const st = reqLoad();
  if (st.msgs.includes(id)) return true;
  st.msgs.push(id);
  if (st.msgs.length > 400) st.msgs = st.msgs.slice(-400);
  reqSave();
  return false;
}

// Send to a requester's chat without a message to quote (used for the
// broker's confirmation, denial and midnight expiry).
async function sendToIds(sock_, ids, content) {
  let lastErr = null;
  for (let round = 0; round < 2; round++) {         // one retry after a blip
    for (const jid of ids || []) {
      try {
        const res = await sock_.sendMessage(jid, content);
        _rememberSent(res);
        return true;
      } catch (e) { lastErr = e; }
    }
    if (round === 0) await new Promise((res) => setTimeout(res, 2000));
  }
  if (lastErr) console.log(`[requests] send failed: ${lastErr.message}`);
  return false;
}

// Every Head, one jid per person, in priority order (Head1, Head2, ...).
async function headJids(sock_) {
  return _allHeadJids(sock_);
}

async function _allHeadJids(sock_) {
  const out = [];
  try {
    const { data } = await axios.get(`${SERVICE}/contacts/allowed`,
                                     { timeout: 10000 });
    const done = new Set();
    const _hs = (data.identities || []).filter((h) => h && h.role === 'head')
      .sort((a, b) => (a.priority || 1) - (b.priority || 1));   // Head1, Head2, ...
    for (const h of _hs) {
      if (!h || h.role !== 'head' || !String(h.id || '').trim()) continue;
      const person = String(h.name || '').trim().toUpperCase();
      if (person && done.has(person)) continue;
      const r = await resolveSendJid(sock_, h.id);
      if (!r.jid || done.has(r.jid)) continue;
      done.add(person || r.jid);
      done.add(r.jid);
      out.push({ jid: r.jid, name: person });
    }
  } catch (e) {
    console.log(`[requests] heads lookup failed: ${e.message}`);
  }
  if (!out.length) {
    // no Head in the sheet (or the service is down): the admins get it
    for (const id of String(process.env.ADMIN_IDS || '').split(/[,\s]+/)) {
      if (!id.trim()) continue;
      const r = await resolveSendJid(sock_, id.trim());
      if (r.jid && !out.some((o) => o.jid === r.jid)) {
        out.push({ jid: r.jid, name: '' });
      }
    }
  }
  return out;
}

// Tell every Head except the one who acted.
async function tellOtherHeads(sock_, actorName, text) {
  const me = String(actorName || '').trim().toUpperCase();
  for (const h of await headJids(sock_)) {
    if (me && h.name === me) continue;
    await sendToIds(sock_, [h.jid], { text });
  }
}

// Midnight: numbering restarts at #1. Nothing is denied here -- every
// request lives a full 24 hours from when it arrived (see reqExpire).
// Finished requests of the old day are archived and dropped from the
// working file; pending ones stay, reachable by tap, reply or number.
let _rolling = false;
async function reqRollover(sock_) {
  const st = reqLoad();
  const today = localISO();
  if (st.day === today || _rolling) return;
  _rolling = true;
  try {
    const old = st.day;
    archiveDay(old);
    const keep = {};
    for (const [k, r] of Object.entries(st.items)) {
      if (r.status === 'pending') keep[k] = r;
      else if (Date.now() - Date.parse(r.decided_at || r.received_at || 0) < 2 * 86400_000) keep[k] = r;
    }
    await audit('requests_rollover', null, 'system', { day: old, total: st.seq });
    _req = { day: today, seq: 0, items: keep, msgs: st.msgs.slice(-300) };
    reqSave();
  } finally {
    _rolling = false;
  }
}

// 24 hours after it arrived, a request nobody approved is denied.
async function reqExpire(sock_) {
  if (!sock_) return;
  const st = reqLoad();
  const now = Date.now();
  const gone = Object.values(st.items).filter((r) => r.status === 'pending'
    && now - Date.parse(r.received_at) >= REQ_TTL_MS && !_booking.has(reqKey(r)));
  if (!gone.length) return;
  for (const r of gone) {
    r.status = 'expired';
    r.decided_at = new Date().toISOString();
  }
  reqSave();
  for (const r of gone) {
    archiveDay(r.day);
    if (r.is_broker) {
      await sendToIds(sock_, r.ids,
        { text: `❌ Request (${r.sauda.qty_qtl} Qtl @ Rs ${r.sauda.price}, sent ${reqWhat(r).split(' · ').pop()}) not approved in 24 hrs. Denied.` });
    }
    await audit('request_expired', null, 'system', { request_key: reqKey(r) });
  }
  await notifyHeads(sock_, '⌛ Auto-denied (24 hrs):\n' + gone.map((r) => reqWhat(r)).join('\n'));
}

let _reqTimer = null;
function startRequestClock(sockRef) {
  if (_reqTimer) clearInterval(_reqTimer);
  _reqTimer = setInterval(async () => {
    const sk = sockRef();
    if (!sk || sk !== sock) return;
    try {
      await reqRollover(sk);
      await reqExpire(sk);
      await reqDraftExpire(sk);
      // a card that reached nobody (all Heads unreachable at that moment)
      for (const r of Object.values(reqLoad().items)) {
        if (r.status !== 'pending' || r.card_ok || (r.card_tries || 0) >= 20) continue;
        r.card_tries = (r.card_tries || 0) + 1;
        r.card_ok = await deliverCard(sk, r);
        reqSave();
      }
    } catch (e) {
      console.log(`[requests] clock: ${e.message}`);
    }
  }, 30_000);
  setTimeout(() => reqRollover(sockRef()).catch(() => {}), 3_000);
}

// The card every Head receives.
function requestCard(r) {
  const s = r.sauda || {};
  const v = (x) => (x === undefined || x === null || x === '' ? '—' : x);
  const broker = s.broker_code
    ? `${s.broker_name} (${s.broker_code})`
    : `${s.broker_text || '—'} ⚠ not in SAP`;
  const AREA = { SB: 'South Bengal', SN: 'Semi Northern', LA: 'Lower Assam',
                 BR: 'Bihar', NR: 'Northern' };
  const grp = AREA[String(s.area_code || '').slice(0, 2).toUpperCase()] || '';
  const mukam = s.mukam ? `${s.mukam}${grp ? ` (${grp})` : ''}` : (grp || '—');
  // a place SAP does not know is shown as the broker wrote it, flagged for the Head
  const asw = Array.isArray(s.mukam_as_written) && s.mukam_as_written.length
    ? ` _(as written: ${s.mukam_as_written.join(', ')})_` : '';
  const t = new Date(r.received_at);
  const hm = `${String(t.getHours()).padStart(2, '0')}:${String(t.getMinutes()).padStart(2, '0')}`;
  const L = [
    '*Sauda Request*',
    `Date: ${dmy(r.day)} · ${hm}`,
    '',
    '---MANDATORY---',
    `1. Broker Name: ${broker}`,
    `2. Basis Price (as per SB TD5): ${v(s.price)}`,
    `3. Quantity (in QTL): ${v(s.qty_qtl)}`,
    `4. No. of Lorries: ${v(s.lorries)}`,
    '---OPTIONAL---',
    `5. Area/Mukam: ${mukam}${asw}`,
    `6. Grade: ${v(s.grade)}`,
    `7. Delivery Date: ${v(s.delivery_date)}`,
    `8. Premium: ${s.premium != null && s.premium !== '' ? (Number(s.premium) < 0 ? `${s.premium} (minus)` : s.premium) : '—'}`,
  ];
  const SERIOUS = /swapped|too low|too high|unusually|negative|zero/i;
  const warn = (r.warnings || []).filter((w) => SERIOUS.test(w));
  if (warn.length) L.push('', ...warn.map((w) => `⚠ ${w.split(' — ')[0]}`));
  return L.join('\n');
}

// ------------------------------------------------------ tap-to-answer --
// WhatsApp buttons (like the bank's) exist only on the paid Business API.
// On this account the one tappable control WhatsApp allows is a POLL, so
// the card IS a poll: the request text on top, two options underneath.
// One tap on "✅ OK" books it; "❌ NO" denies it. Typing still works.
const OPT_OK = '✅ OK';
const OPT_NO = '❌ NO';
const POLL_FILE = path.resolve(__dirname2, 'polls.json');
let _polls = null;
function pollsLoad() {
  if (_polls) return _polls;
  try { _polls = JSON.parse(fs.readFileSync(POLL_FILE, 'utf8')) || {}; }
  catch { _polls = {}; }
  return _polls;
}
function pollsSave() {
  const P = pollsLoad();
  const cut = Date.now() - 7 * 86400_000;           // keep 7 days
  for (const [k, v] of Object.entries(P)) if ((v.at || 0) < cut) delete P[k];
  try {
    fs.writeFileSync(POLL_FILE + '.tmp', JSON.stringify(P), 'utf8');
    try { fs.renameSync(POLL_FILE + '.tmp', POLL_FILE); }
    catch { fs.writeFileSync(POLL_FILE, JSON.stringify(P), 'utf8'); }
  } catch (e) { console.log(`[polls] save failed: ${e.message}`); }
}

// The poll question: the card itself, plain text (a poll shows no bold).
// WhatsApp caps a poll question at 255 characters.
// WhatsApp turns dates, long numbers and amounts into blue underlined
// links. An invisible word-joiner between digits stops that; the text
// looks exactly the same.
const nolink = (t) => String(t).replace(/(\d)(?=\d)/g, '$1\u2060');
const MON = ['Jan', 'Feb', 'Mar', 'Apr', 'May', 'Jun', 'Jul', 'Aug', 'Sep', 'Oct', 'Nov', 'Dec'];
function niceDate(v) {                     // "10-10-26" -> "10 Oct 2026"
  const m = String(v || '').match(/^(\d{2})-(\d{2})-(\d{2})$/);
  return m ? `${+m[1]} ${MON[+m[2] - 1]} 20${m[3]}` : String(v || '');
}
const inr = (n) => Number(n || 0).toLocaleString('en-IN', { maximumFractionDigits: 2 });

function pollQuestion(r) {
  // The card above the ✅ OK / ❌ NO options: clean, in points. A poll
  // question holds 255 characters, so it stays compact.
  const s = r.sauda || {};
  const t = new Date(r.received_at);
  let h = t.getHours();
  const ap = h >= 12 ? 'PM' : 'AM';
  h = h % 12 || 12;
  const AREA = { SB: 'South Bengal', SN: 'Semi Northern', LA: 'Lower Assam',
                 BR: 'Bihar', NR: 'Northern' };
  const grp = AREA[String(s.area_code || '').slice(0, 2).toUpperCase()] || '';
  const am = s.mukam ? `${s.mukam}${grp ? ` (${grp})` : ''}` : grp;
  const L = [
    'SAUDA REQUEST',
    nolink(`${t.getDate()} ${MON[t.getMonth()]} ${t.getFullYear()} · ${h}:${String(t.getMinutes()).padStart(2, '0')} ${ap}`),
    '',
    `• Broker: ${s.broker_name || s.broker_text || '—'}`,
    `• Basis Price (as per SB TD5): ₹${nolink(inr(s.price))}`,
    `• Quantity: ${nolink(inr(s.qty_qtl))} QTL`,
    `• Lorries: ${nolink(s.lorries)}`,
  ];
  if (am) L.push(`• Area/Mukam: ${am}`);
  if (s.grade) L.push(`• Grade: ${s.grade}`);
  if (s.delivery_date) L.push(`• Delivery: ${nolink(niceDate(s.delivery_date))}`);
  if (s.premium) L.push(Number(s.premium) < 0
    ? `• Premium: − ₹${nolink(inr(Math.abs(Number(s.premium))))}/Qtl (minus)`
    : `• Premium: ₹${nolink(inr(s.premium))}/Qtl`);
  if (r.master && r.requester) L.push(`• Requested by: ${r.requester}`);
  return L.join('\n');
}

// Send one request to one Head as a tappable card. Returns true if sent.
async function sendCard(sock_, jid, r) {
  const q = pollQuestion(r);
  const secret = crypto.randomBytes(32);
  // every card message is remembered -> a tap OR a swipe-reply on it
  // always finds its exact request
  const remember = (id, withSecret) => {
    const P = pollsLoad();
    P[id] = { day: r.day, no: r.no, jid, at: Date.now(),
              ...(withSecret ? { secret: secret.toString('base64') } : {}) };
    pollsSave();
  };
  const sendText = async (text) => {
    for (let round = 0; round < 2; round++) {
      try {
        const res = await sock_.sendMessage(jid, { text });
        _rememberSent(res);
        remember(res.key.id, false);
        return true;
      } catch (e) {
        if (round) console.log(`[cards] text card to ${jid} failed: ${e.message}`);
        else await new Promise((res) => setTimeout(res, 2000));
      }
    }
    return false;
  };
  const sendPoll = async (name) => {
    const res = await sock_.sendMessage(jid, { poll: {
      name, values: [OPT_OK, OPT_NO], selectableCount: 1,
      messageSecret: secret } });
    _rememberSent(res);
    remember(res.key.id, true);
  };
  try {
    if (q.length <= 255) {
      await sendPoll(q);                            // card + options: one bubble
    } else {
      // too long for a poll question: full card, then the options
      if (!await sendText(pollQuestion(r))) return false;
      await sendPoll(`Sauda Request — ${reqWhat(r)}`.slice(0, 255));
    }
    return true;
  } catch (e) {
    if (e.__card) remember(e.__card, true);     // it may still arrive: its tap must work
    console.log(`[polls] poll to ${jid} failed (${e.message}); sending text card`);
    return sendText(pollQuestion(r) + '\n\nSwipe-reply *ok* or *no* to this message.');
  }
}

// ---- master broker confirmation --------------------------------------
const OPT_CONF_OK = '✅ OK — send to Head';
const OPT_CONF_NO = '❌ NO — cancel';
const DRAFT_TTL_MS = (Number(process.env.DRAFT_TTL_MIN) || 30) * 60 * 1000;   // unconfirmed drafts: 30 min

async function sendConfirmCard(sock_, jid, r) {
  const s = r.sauda || {};
  const q = pollQuestion(r)
    .replace(/^SAUDA REQUEST/, 'CONFIRM · SAP DETAILS')
    .replace(/^• Broker: .*$/m, `• Broker: ${s.broker_name || s.broker_text || '—'}`
      + (s.broker_code ? ` · Code ${nolink(s.broker_code)}` : ''))
    .slice(0, 255);
  const secret = crypto.randomBytes(32);
  try {
    const res = await sock_.sendMessage(jid, { poll: {
      name: q, values: [OPT_CONF_OK, OPT_CONF_NO], selectableCount: 1,
      messageSecret: secret } });
    _rememberSent(res);
    const P = pollsLoad();
    P[res.key.id] = { day: r.day, no: r.no, jid, at: Date.now(), kind: 'confirm',
                      secret: secret.toString('base64') };
    pollsSave();
  } catch (e) {
    if (e.__card) {                             // it may still arrive: its tap must work
      const P0 = pollsLoad();
      P0[e.__card] = { day: r.day, no: r.no, jid, at: Date.now(), kind: 'confirm',
                       secret: secret.toString('base64') };
      pollsSave();
    }
    console.log(`[confirm] poll failed (${e.message}); text instead`);
    const res = await sock_.sendMessage(jid, { text: q
      + '\n\nSwipe-reply *ok* to send to Head, *no* to cancel.' });
    _rememberSent(res);
    const P = pollsLoad();
    P[res.key.id] = { day: r.day, no: r.no, jid, at: Date.now(), kind: 'confirm' };
    pollsSave();
  }
}

// The master broker tapped (or swipe-replied) on his confirm card.
async function handleMasterConfirm(msg, sock_, who, key, action) {
  await reqRollover(sock_);
  if (seenMsg(msg)) return;
  const st = reqLoad();
  const r = st.items[key];
  if (!r || !r.master) { await reply(sock_, msg, '⌛ This request is closed.'); return; }
  if (r.chat !== msg.key.remoteJid && !(r.ids || []).includes(msg.key.remoteJid)) {
    await reply(sock_, msg, '⚠ Only the sender can confirm this.');
    return;
  }
  if (r.status !== 'draft') {
    await reply(sock_, msg, r.status === 'cancelled' ? 'ℹ Already cancelled.'
      : 'ℹ Already sent to Head.');
    return;
  }
  if (action === 'deny') {
    r.status = 'cancelled';
    r.decided_at = new Date().toISOString();
    reqSave();
    await audit('master_request_cancelled', who, msg.key.remoteJid, { request_key: key });
    await reply(sock_, msg, '❌ Cancelled.');
    return;
  }
  // OK: now it becomes a normal request -- the 24 hours start here
  r.status = 'pending';
  r.received_at = new Date().toISOString();
  reqSave();
  await audit('request_received', who, msg.key.remoteJid,
    { request_key: key, via: 'master_broker', broker: r.sauda.broker_name,
      broker_code: r.sauda.broker_code, qty_qtl: r.sauda.qty_qtl, price: r.sauda.price });
  let ok = false;
  for (const h of await headJids(sock_)) {
    if (await sendCard(sock_, h.jid, r)) ok = true;
  }
  r.card_ok = ok;
  reqSave();
  await reply(sock_, msg, ok ? '✅ Sent to Head. Awaiting approval.'
    : '✅ Saved. Head not reachable right now; it will be sent.');
}

// drafts nobody confirmed within 30 minutes are dropped
async function reqDraftExpire(sock_) {
  const st = reqLoad();
  const now = Date.now();
  const old = Object.values(st.items).filter((r) => r.status === 'draft'
    && now - Date.parse(r.received_at) >= DRAFT_TTL_MS);
  if (!old.length) return;
  for (const r of old) {
    r.status = 'cancelled';
    r.decided_at = new Date().toISOString();
  }
  reqSave();
  for (const r of old) {
    await sendToIds(sock_, r.ids, { text: `⌛ Not confirmed in 30 min: ${reqWhat(r)}. Cancelled — send again.` });
  }
}

const _sha = (t) => crypto.createHash('sha256').update(Buffer.from(t)).digest();

// A Head tapped an option. The vote arrives encrypted; decrypting needs
// the poll's secret (kept in polls.json) and the exact jids both phones
// used -- with WhatsApp's @lid addressing either form may be in use, so
// every combination is tried.
// One tap can reach us several times (the person's phone AND their
// WhatsApp Web / desktop each send it). Some copies may not decrypt even
// though another copy did. So:
//   * a vote that decrypted is acted on ONCE (same poll, chat and choice
//     within 15 s = the same tap);
//   * "Tap not read" is said only if NO copy of that tap could be read
//     within 8 s, and at most once per poll per chat in 2 minutes.
const _voteSeen = new Map();     // chat|poll|choice -> time acted on
const _voteOk = new Map();       // chat|poll -> time of the last readable vote
const _voteWarned = new Map();   // chat|poll -> time of the last warning
function _voteGc() {
  const cut = Date.now() - 10 * 60 * 1000;
  for (const m of [_voteSeen, _voteOk, _voteWarned]) {
    for (const [k, t] of m) if (t < cut) m.delete(k);
  }
}

let _botLid = '';           // the bot's own @lid (from the saved login)

async function handleUnmatchedTap(msg, sock_, pu) {
  const k = msg.key || {};
  const chat = k.remoteJid;
  const sel = (pu && pu.vote && pu.vote.__plain && pu.vote.selectedOptions) || [];
  const is = (label) => sel.some((b) => b && b.equals && b.equals(_sha(label)));
  const ids = senderIds(msg);
  const who = await whoIs(chat, ids).catch(() => null);
  console.log(`  -> tap on an unmatched card from ${chat} (${who ? who.role : 'unknown'})`);
  if (seenMsg(msg)) return;
  const shell = { key: { remoteJid: chat, remoteJidAlt: k.remoteJidAlt, id: k.id, fromMe: false } };
  const digits = (x) => String(x || '').split('@')[0].replace(/\D/g, '').slice(-10);
  const mine = new Set([chat, k.remoteJidAlt, ...ids].map(digits).filter(Boolean));
  const st = reqLoad();
  const items = Object.entries(st.items || {});
  // ---- Master Broker: "OK — send to Head" / "NO — cancel"
  if (is(OPT_CONF_OK) || is(OPT_CONF_NO)) {
    const drafts = items.filter(([, r]) => r.master && r.status === 'draft'
      && [r.chat, ...(r.ids || [])].some((x) => mine.has(digits(x))))
      .sort((a, b) => Date.parse(b[1].received_at || b[1].created_at || 0) - Date.parse(a[1].received_at || a[1].created_at || 0));
    if (drafts.length && who && who.role === 'master_broker') {
      await handleMasterConfirm(shell, sock_, who, drafts[0][0], is(OPT_CONF_OK) ? 'accept' : 'deny');
      return;
    }
    await sendToIds(sock_, [chat], { text: 'ℹ Nothing is waiting for your confirmation. '
      + 'If you sent a sauda, it has already gone to the Head (or was cancelled).' });
    return;
  }
  // ---- Head: "OK" / "NO" on a request card
  if ((is(OPT_OK) || is(OPT_NO)) && who && who.role === 'head') {
    const pend = await myPending(sock_, who, items.filter(([, r]) => r.status === 'pending'));
    if (pend.length === 1) {
      await handleDecision(shell, sock_, who, { action: is(OPT_OK) ? 'accept' : 'deny', key: pend[0][0] });
      return;
    }
    if (pend.length > 1) {
      await sendToIds(sock_, [chat], { text: `⚠ ${pend.length} requests are waiting -- which one?\n`
        + pend.slice(0, 10).map(([, r]) => `#${r.no} · ${reqWhat(r)}`).join('\n')
        + `\n\nReply *ok ${pend[0][1].no}* or *no ${pend[0][1].no}* (with the right number), `
        + 'or tap *Pending Saudas* in the menu for fresh cards.' });
      return;
    }
    await sendToIds(sock_, [chat], { text: 'ℹ No request is waiting -- it was already decided.' });
    return;
  }
  // ---- anything else (an old menu card): a fresh menu, no "expired"
  if (who && who.role) {
    await sendMenu(sock_, shell, who);
    return;
  }
  await sendToIds(sock_, [chat], { text: 'Send *menu* to start.' });
}

async function handlePollVote(msg, sock_) {
  const pu = msg.message.pollUpdateMessage
    || msg.message.ephemeralMessage?.message?.pollUpdateMessage;
  const pid = pu?.pollCreationMessageKey?.id;
  const p = pid && pollsLoad()[pid];
  if (!p) {
    // A tap whose card could not be matched: work out what was meant from the
    // BUTTON that was tapped -- never just "expired" while something is open.
    await handleUnmatchedTap(msg, sock_, pu);
    return;
  }
  const norm = (j) => { try { return j ? jidNormalizedUser(j) : ''; } catch { return ''; } };
  const me = sock_.user || {};
  // WhatsApp now talks to many people through hidden "@lid" addresses. A
  // tap in such a chat is locked with the BOT's @lid -- which the socket's
  // user object does not always carry, while the saved login (creds.me.lid)
  // does. Missing it made every tap in an @lid chat unreadable ("Tap not
  // read"). Every address of the bot and of the person is tried.
  const credsMe = (sock_.authState && sock_.authState.creds && sock_.authState.creds.me) || {};
  const creators = [...new Set([me.id, me.lid, credsMe.id, credsMe.lid, _botLid]
    .map(norm).filter(Boolean))];
  const k = msg.key || {};
  const voters = [...new Set([k.participant, k.participantAlt, k.remoteJid, k.remoteJidAlt,
                              k.senderPn, k.senderLid, k.participantPn, k.participantLid,
                              msg.participant, p.jid, p.jid_alt].map(norm).filter(Boolean))];
  if (k.fromMe) voters.unshift(...creators);
  let vote = null;
  for (const c of creators) {
    for (const v of voters) {
      try {
        vote = decryptPollVote(pu.vote, { pollCreatorJid: c, pollMsgId: pid,
          pollEncKey: Buffer.from(p.secret, 'base64'), voterJid: v });
        break;
      } catch { /* wrong pair */ }
    }
    if (vote) break;
  }
  const pk = `${norm(k.remoteJid)}|${pid}`;
  _voteGc();
  if (!vote) {
    console.log(`  -> poll vote could not be decrypted (tried bot ${creators.join(', ')}; `
      + `person ${voters.join(', ')})`);
    setTimeout(async () => {
      try {
        const now = Date.now();
        if (now - (_voteOk.get(pk) || 0) < 20000) return;        // another copy was read
        if (now - (_voteWarned.get(pk) || 0) < 120000) return;   // already told
        _voteWarned.set(pk, now);
        const isMenu = p.kind === 'menu' || p.kind === 'menu_head';
        await sendToIds(sock_, [k.remoteJid], { text: isMenu
          ? '⚠ Tap not read. Please tap again.'
          : '⚠ Tap not read. Swipe-reply *ok* or *no* to the card.' });
      } catch { /* never crash on a warning */ }
    }, 8000);
    return;
  }
  _voteOk.set(pk, Date.now());
  const sel = (vote.selectedOptions || []).map((b) => Buffer.from(b));
  if (!sel.length) {
    console.log('  -> tap removed (untick) -- nothing to do');
    // tap removed (e.g. untick to tap OK again): nothing to do, but the
    // next tap of the same option must count as a NEW tap
    for (const key of [..._voteSeen.keys()]) if (key.startsWith(`${pk}|`)) _voteSeen.delete(key);
    return;
  }
  {
    // the same tap arriving twice (phone + WhatsApp Web) is acted on once
    const sk_ = `${pk}|${sel.map((b) => b.toString('hex').slice(0, 16)).sort().join(',')}`;
    if (Date.now() - (_voteSeen.get(sk_) || 0) < 15000) {
      console.log('  -> same tap again (another device) -- ignored');
      return;
    }
    _voteSeen.set(sk_, Date.now());
  }
  if (p.kind === 'menu_head') {
    let act = null;
    if (Array.isArray(p.labels)) {                   // cards of this version
      const i = p.labels.findIndex((o) => sel.some((b) => b.equals(_sha(o))));
      if (i >= 0) act = p.acts[i];
    } else {                                         // older cards
      const idx = HEAD_MENU.findIndex((o) => sel.some((b) => b.equals(_sha(o))));
      if (idx >= 0) act = HEAD_ACTS[idx];
      else if (sel.some((b) => b.equals(_sha(VIEWER_MENU[9])))) act = 'mr';
      else if (sel.some((b) => b.equals(_sha(VIEWER_MENU[10])))) act = 'pendmr';
    }
    if (!act) { console.log('  -> tap: menu option not recognised'); return; }
    const whoH = await whoIs(k.remoteJid, senderIds(msg));
    if (!whoH || !['head', 'viewer', 'master_broker'].includes(whoH.role)) {
      console.log(`  -> tap on Head menu by role=${whoH && whoH.role}; ignored`);
      return;
    }
    if (seenMsg(msg)) { console.log('  -> tap already handled'); return; }
    console.log(`  -> tap: ${whoH.name} chose ${act}`);
    const shellH = { key: { remoteJid: k.remoteJid, remoteJidAlt: k.remoteJidAlt, id: k.id, fromMe: false } };
    await handleHeadMenu(shellH, sock_, whoH, senderIds(msg), act);
    return;
  }
  if (p.kind === 'menu') {
    let idx = MENU_OPTS.findIndex((o) => sel.some((b) => b.equals(_sha(o))));
    if (idx < 0) {
      // older 5-option menus: slip, details, pending POs, arrival, format
      const OLD5 = ['slip', 'requests', 'pending', 'arrival', 'sample'];
      let j = MENU_OPTS_V2.findIndex((o) => sel.some((b) => b.equals(_sha(o))));
      if (j < 0) j = MENU_OPTS_OLD.findIndex((o) => sel.some((b) => b.equals(_sha(o))));
      if (j >= 0) idx = MENU_ACTS.indexOf(OLD5[j]);
    }
    if (idx < 0) { console.log('  -> tap: menu option not recognised'); return; }
    const who0 = await whoIs(k.remoteJid, senderIds(msg));
    if (!who0 || !['broker', 'head', 'viewer'].includes(who0.role)) {
      console.log(`  -> tap on menu by role=${who0 && who0.role}; ignored`);
      return;
    }
    if (seenMsg(msg)) { console.log('  -> tap already handled'); return; }
    console.log(`  -> tap: ${who0.name} chose ${MENU_OPTS[idx]}`);
    // replies go to the chat; there is no text message to quote
    const shell = { key: { remoteJid: k.remoteJid, remoteJidAlt: k.remoteJidAlt,
                           id: k.id, fromMe: false } };
    await handleMenuChoice(shell, sock_, who0, senderIds(msg), idx);
    return;
  }
  if (p.kind === 'del') {
    const i = (p.labels || []).findIndex((o) => sel.some((b) => b.equals(_sha(o))));
    if (i < 0) { console.log('  -> tap: delete option not recognised'); return; }
    const whoD = await whoIs(k.remoteJid, senderIds(msg));
    if (!whoD || !['head', 'master_broker'].includes(whoD.role)) return;
    if (seenMsg(msg)) return;
    const shellD = { key: { remoteJid: k.remoteJid, remoteJidAlt: k.remoteJidAlt, id: k.id, fromMe: false } };
    const fl = _menuFlow.get(k.remoteJid);
    if (!fl || fl.action !== 'delete' || fl.step !== p.step) {
      await reply(sock_, shellD, 'Type the sauda number to delete (e.g. 2627000019), or *menu*.');
      return;
    }
    fl.at = Date.now();
    console.log(`  -> tap: ${whoD.name} delete card: ${p.vals[i]}`);
    if (/^\d{10}$/.test(String(p.vals[i]))) await handleDeleteFlow(shellD, sock_, whoD, senderIds(msg), p.vals[i], fl);
    return;
  }
  const action = sel.some((b) => b.equals(_sha(OPT_OK)) || b.equals(_sha(OPT_CONF_OK))) ? 'accept'
    : sel.some((b) => b.equals(_sha(OPT_NO)) || b.equals(_sha(OPT_CONF_NO))) ? 'deny' : null;
  if (!action) { console.log('  -> tap: not OK / NO -- ignored'); return; }
  const ids = senderIds(msg);
  const who = await whoIs(k.remoteJid, ids);
  if (p.kind === 'confirm') {
    if (!who || who.role !== 'master_broker') return;
    await handleMasterConfirm(msg, sock_, who, `${p.day}#${p.no}`, action);
    return;
  }
  if (!who || who.role !== 'head') {
    console.log('  -> poll vote from a non-Head; ignored');
    return;
  }
  await reqRollover(sock_);
  console.log(`  -> poll: ${who.name} tapped ${action === 'accept' ? 'OK' : 'NO'} on #${p.no} (${p.day})`);
  await handleDecision(msg, sock_, who, { action, key: `${p.day}#${p.no}` });
}

async function deliverCard(sock_, r) {
  let ok = false;
  for (const h of await headJids(sock_)) {
    if (await sendCard(sock_, h.jid, r)) ok = true;
  }
  return ok;
}

// "10/10/26", "10.10.2026", "10-10-26" -> "10-10-26"; null if unreadable.
function normDate(v) {
  const m = String(v || '').trim().match(/^(\d{1,2})[\/\-. ](\d{1,2})[\/\-. ](\d{2}|\d{4})$/);
  if (!m) return null;
  const d = +m[1], mo = +m[2];
  let y = +m[3]; if (y < 100) y += 2000;
  const dt = new Date(y, mo - 1, d);
  if (dt.getMonth() !== mo - 1 || dt.getDate() !== d) return null;
  const p = (n) => String(n).padStart(2, '0');
  return `${p(d)}-${p(mo)}-${String(y).slice(2)}`;
}

// The card text a Head is replying to, if they used WhatsApp "reply".
function quotedText(msg) {
  const ci = msg?.message?.extendedTextMessage?.contextInfo;
  const q = ci && ci.quotedMessage;
  if (!q) return '';
  return q.conversation || q.extendedTextMessage?.text
    || q.imageMessage?.caption || '';
}

// The request a swipe-reply points at: the quoted message is one of our
// cards (a poll, or a text card when polls fail) -> its request key.
function quotedRequestKey(msg) {
  const ci = msg?.message?.extendedTextMessage?.contextInfo;
  const id = ci && ci.stanzaId;
  if (!id) return null;
  const p = pollsLoad()[id];
  return p ? `${p.day}#${p.no}` : null;
}
function quotedPollKind(msg) {
  const ci = msg?.message?.extendedTextMessage?.contextInfo;
  const p = ci && ci.stanzaId && pollsLoad()[ci.stanzaId];
  return p ? (p.kind || 'card') : null;
}

// "Request No. 3 / Date: 23-09-2026" inside a quoted card.
function quotedRequest(msg) {
  const t = quotedText(msg);
  const m = t.match(/Request No\.?\s*\*?\s*(\d+)[\s\S]*?Date:\s*(\d{2})-(\d{2})-(\d{4})/i);
  return m ? { no: +m[1], day: `${m[4]}-${m[3]}-${m[2]}` } : null;
}

// One message may carry SEVERAL requests (the format pasted two or three
// times). Each block becomes its OWN request -- values are never added
// together. A block starts at "---MANDATORY---" or at a Broker Name line
// once the current block already has one; a repeated Basis Price with no
// new broker line also starts a block, and that block keeps the broker
// line written above it.
function splitRequests(text) {
  const HDR = /^\W*mandatory\W*$/i;
  const BRK = /^\s*\W*(\d+\s*[.)]\s*)?broker(\s*name)?\s*[:\-–]/i;
  const PRC = /^\s*\W*(\d+\s*[.)]\s*)?(basis\s*price|basis|price|rate)\s*[:\-–]/i;
  const blocks = [];
  let cur = [], hasB = false, hasP = false, lastBrokerLine = '';
  const flush = () => { if (cur.join('').trim()) blocks.push(cur.join('\n')); };
  for (const line of String(text).split(/\r?\n/)) {
    const isH = HDR.test(line), isB = BRK.test(line), isP = PRC.test(line);
    if ((isH || isB) && (hasB || hasP)) {
      flush(); cur = []; hasB = false; hasP = false;
    } else if (isP && hasP) {
      flush(); cur = lastBrokerLine ? [lastBrokerLine] : [];
      hasB = !!lastBrokerLine; hasP = false;
    }
    cur.push(line);
    if (isB) { hasB = true; lastBrokerLine = line; }
    if (isP) hasP = true;
  }
  flush();
  // keep only blocks that actually look like a request (drops "hi sir",
  // "thanks" and a lone section header)
  const real = blocks.filter((b) => looksLikeSauda(b));
  return real.length ? real : [String(text)];
}

// a card forwarded back to the bot: drop the card-only lines so the
// fields read exactly like a broker message
function stripCard(text) {
  return String(text)
    .replace(/^\s*\*?Request No\.?.*$/gim, '')
    .replace(/^\s*\*?Sauda Request\*?.*$/gim, '')
    .replace(/^\s*Date:.*$/gim, '')
    .replace(/\s*⚠ not in SAP/g, '')
    .replace(/\s*⚠\s*$/gm, '')
    .replace(/:\s*—\s*$/gm, ':')
    .replace(/^(\s*1\.\s*Broker Name:.*?)\s*\(\d{3,}\)\s*$/gim, '$1')
    .replace(/^.*(OK \d+|NO \d+|Fix:).*$/gim, '')
    .trim();
}

// A broker (or a Head) sends the format -> one numbered request per block.
// The broker is ALWAYS the name written in the message: one phone may be
// used by several firms, so the sender's number decides only WHO may
// send, never which broker the sauda is for.
async function handleNewRequest(msg, sock_, who, ids, text) {
  await reqRollover(sock_);
  if (seenMsg(msg)) {                     // WhatsApp re-delivered the SAME message
    console.log('  -> request already taken from this message id');
    return;
  }
  const isBroker = who.role === 'broker';
  // a MASTER BROKER may book for any SAP broker; each request is shown to
  // him with the SAP details first and goes to the Head only after his OK
  const isMaster = who.role === 'master_broker';
  const blocks = splitRequests(stripCard(text));
  const made = [], problems = [], failedNames = [];
  let resend = false;
  for (let bi = 0; bi < blocks.length; bi++) {
    const ORD = ['1st', '2nd', '3rd'];
    const tag = blocks.length > 1 ? `${ORD[bi] || `${bi + 1}th`} request: ` : '';
    let data;
    try {
      // strict: every field checked against SAP master data; a broker may
      // book only for the broker their number belongs to in the sheet
      ({ data } = await axios.post(`${SERVICE}/sauda/parse`,
        { text: blocks[bi], strict: true,
          // every firm this number belongs to -- a request for any of them
          // is his own; anything else is refused at his end
          sender_firms: isBroker ? myFirms(who) : [],
          sender_broker: isBroker ? (who.broker_name || '') : '' },
        { timeout: 30000 }));
    } catch (e) {
      if (!made.length) {
        // nothing created -> this message may be resent as it is
        const st0 = reqLoad();
        st0.msgs = st0.msgs.filter((x) => x !== msg.key.id);
        reqSave();
        await reply(sock_, msg, '⚠ System busy. Resend in 5 min.');
        return;
      }
      problems.push(`${tag}not read, resend it`);
      continue;
    }
    if (!data.ok) {
      const why = [];
      const bn = data.sauda && (data.sauda.broker_name || data.sauda.broker_text);
      if (bn) failedNames.push(bn);
      if ((data.missing || []).length) why.push(`Missing: ${data.missing.join(', ')}`);
      why.push(...(data.errors || []));
      problems.push(tag + why.join('\n' + (tag ? '   ' : '')));
      await audit('request_rejected', who, msg.key.remoteJid,
        { missing: data.missing, errors: data.errors, raw: blocks[bi].slice(0, 1500) });
      continue;
    }
    const s = data.sauda;
    const st = reqLoad();
    st.seq += 1;
    const r = {
      no: st.seq, day: st.day, status: isMaster ? 'draft' : 'pending',
      msg_id: `${msg.key.id || ''}.${bi}`,
      chat: msg.key.remoteJid, ids: senderIds(msg),
      is_broker: isBroker || isMaster,
      master: isMaster,
      requester: who.name || '',
      received_at: new Date().toISOString(),
      raw: blocks[bi].trim(), sauda: s, warnings: data.warnings || [],
    };
    st.items[reqKey(r)] = r;
    reqSave();
    made.push(r);
    await audit('request_received', who, msg.key.remoteJid,
      { request_no: r.no, broker: s.broker_name || s.broker_text,
        broker_code: s.broker_code, qty_qtl: s.qty_qtl, lorries: s.lorries,
        price: s.price, raw: r.raw.slice(0, 1500) });
  }

  // ---- master broker: confirm cards to HIM, nothing to the Heads yet ----
  if (isMaster) {
    if (problems.length) {
      const L = problems.map((p) => `⚠ ${p}`);
      if (problems.some((p) => /Missing:/.test(p)) && !made.length) {
        L.push('Resend 👇');
        resend = true;
      }
      await reply(sock_, msg, L.join('\n'));
      if (resend) await sendSamples(sock_, msg, who, failedNames);
    }
    for (const r of made) await sendConfirmCard(sock_, msg.key.remoteJid, r);
    return;
  }

  // ---- ONE reply to the sender ----
  if (isBroker || problems.length) {
    const L = [];
    if (made.length) {
      L.push(made.length === 1
        ? '✅ Request received. Awaiting approval.'
        : `✅ ${made.length} requests received. Awaiting approval.`);
    }
    if (problems.length) {
      L.push(...problems.map((p) => `⚠ ${p}`));
      if (problems.some((p) => /Missing:/.test(p))) { L.push('Resend 👇'); resend = true; }
      else L.push('Fix and resend.');
    }
    if (L.length) await reply(sock_, msg, L.join('\n'));
    // the format(s) again, each as its own message so it can be copied
    // whole -- only the firm(s) the failed request named, when it is mine
    if (resend) await sendSamples(sock_, msg, who, failedNames);
  }
  if (!made.length) return;

  // ---- one card per request to every Head ----
  // is the sender one of the Heads? The same phone can show up as
  // 91xxxxxxxxxx@c.us or as an @lid, so match by name and by the number too
  const _digits = (x) => String(x || '').split('@')[0].replace(/\D/g, '').slice(-10);
  const myNos = new Set([...ids, msg.key.remoteJid, msg.key.remoteJidAlt].map(_digits).filter(Boolean));
  const myName = String((who && who.name) || '').trim().toUpperCase();
  const allHeads = await headJids(sock_);
  const iAmHead = !isBroker && allHeads.some((h) => ids.includes(h.jid) || myNos.has(_digits(h.jid))
    || (myName && who && who.role === 'head' && h.name === myName));
  for (const r of made) {
    const heads = await headJids(sock_);
    const toSelf = iAmHead && heads.some((h) => ids.includes(h.jid) || myNos.has(_digits(h.jid))
      || (myName && h.name === myName));
    for (const h of heads) {
      if (await sendCard(sock_, h.jid, r)) r.card_ok = true;
    }
    // a Head sending from a number not in the list still sees the card
    if (!isBroker && !toSelf && !iAmHead) {
      if (await sendCard(sock_, msg.key.remoteJid, r)) r.card_ok = true;
    }
    if (!r.card_ok) console.log(`[requests] ${reqKey(r)}: no Head reachable; will retry`);
  }
  reqSave();
}

// "OK 1" / "ok#1" / "1 ok" / "ok 1,2,3" / "ok all" -- and the same for NO.
const _YES = '(?:ok+|okay|okey|yes|y|approve[d]?|accept(?:ed)?|confirm(?:ed)?|book|done|haan|ha)';
const _NO = '(?:not\\s*ok|no|nope|n|reject(?:ed)?|den(?:y|ied)|decline[d]?|cancel(?:led)?|nahi|na)';
function parseDecision(text) {
  const t = String(text || '').trim().toLowerCase()
    .replace(/[*_~`!.]+/g, ' ').replace(/\s+/g, ' ').trim();
  const NUMS = '((?:#?\\s*\\d+\\s*(?:,|&|and|\\s)?\\s*)+|all)';
  const pick = (verb) => {
    let m = t.match(new RegExp(`^${verb}\\s*(?:no\\.?|req(?:uest)?)?\\s*[#:\\-]?\\s*${NUMS}$`));
    if (!m) m = t.match(new RegExp(`^(?:req(?:uest)?\\s*)?${NUMS}\\s*[\\-:]?\\s*${verb}$`));
    if (!m) return null;
    if (m[1].trim() === 'all') return 'all';
    const nums = (m[1].match(/\d+/g) || []).map(Number).filter((n) => n > 0);
    return nums.length ? [...new Set(nums)] : null;
  };
  const no = pick(_NO);                   // checked first: "not ok 3"
  if (no) return { action: 'deny', nums: no };
  // "no 3 rate too high" -> deny with a reason for the broker
  const nr = t.match(new RegExp(`^${_NO}\\s*#?\\s*(\\d+)\\s*[-:,]?\\s+([a-z].{1,80})$`));
  if (nr) {
    const raw = String(text).trim();
    const reason = raw.replace(/^\S+\s*#?\s*\d+\s*[-:,]?\s*/, '').replace(/^(ok\s+)/i, '').trim();
    return { action: 'deny', nums: [+nr[1]], reason };
  }
  const yes = pick(_YES);
  if (yes) return { action: 'accept', nums: yes };
  return null;
}

// Short, number-free description of a request, for every message about it.
function reqWhat(r) {
  const s = r.sauda || {};
  const t = new Date(r.received_at);
  const p = (n) => String(n).padStart(2, '0');
  return `${s.broker_name || s.broker_text || '—'} · ${s.qty_qtl} Qtl @ Rs ${s.price}`
    + ` · ${p(t.getDate())}-${p(t.getMonth() + 1)} ${p(t.getHours())}:${p(t.getMinutes())}`;
}
const EXPIRED_TXT = '⌛ Expired — already denied (24 hrs passed).';

// A tap on a card (or a swipe-reply to it). dec = { action, key, reason? }
// Every Head approves every request (first answer wins).
async function mayDecide() { return true; }

// The requests a Head can act on: all pending ones.
async function myPending(sock_, who, rows) {
  return rows;
}

async function handleDecision(msg, sock_, who, dec) {
  await reqRollover(sock_);
  if (seenMsg(msg)) return;                  // re-delivered tap / reply
  const st = reqLoad();
  const r = dec.key && st.items[dec.key];
  if (!r) { await reply(sock_, msg, EXPIRED_TXT); return; }
  // a tap in the last seconds of the 24 hrs, before the sweep ran
  if (r.status === 'pending' && Date.now() - Date.parse(r.received_at) >= REQ_TTL_MS
      && !_booking.has(reqKey(r))) {
    await reqExpire(sock_);
  }
  if (r.status === 'expired') { await reply(sock_, msg, EXPIRED_TXT); return; }
  const _hhmm = (t) => { const d = new Date(t || ''); return Number.isNaN(d.getTime()) ? ''
    : ` at ${String(d.getHours()).padStart(2, '0')}:${String(d.getMinutes()).padStart(2, '0')}`; };
  if (r.status === 'booked') {
    await reply(sock_, msg, `ℹ Already responded by *${r.decided_by || 'another Head'}*${_hhmm(r.decided_at)}`
      + ` -- ✅ booked · Sauda ${r.sauda_no} · ${reqWhat(r)}`);
    return;
  }
  if (r.status !== 'pending') {
    await reply(sock_, msg, `ℹ Already responded by *${r.decided_by || 'another Head'}*${_hhmm(r.decided_at)}`
      + ` -- ❌ denied · ${reqWhat(r)}`);
    return;
  }
  // FIRST ANSWER WINS: the moment one Head taps, the request is his -- a
  // second Head tapping a split second later is told who is handling it
  const _ck = reqKey(r);
  const _holder = _claimed.get(_ck);
  if (_holder && _holder.name !== (who.name || '') && Date.now() - _holder.at < 5 * 60 * 1000) {
    await reply(sock_, msg, `ℹ Already responded by *${_holder.name || 'another Head'}* -- being handled now.`);
    return;
  }
  _claimed.set(_ck, { name: who.name || '', at: Date.now() });
  try {
    if (dec.action === 'deny') await denyRequest(msg, sock_, who, r, dec.reason);
    else await bookRequest(msg, sock_, who, r, !!r.uncertain);
  } finally {
    // not decided (SAP refused / not reachable...): any Head may try again
    if (r.status === 'pending') _claimed.delete(_ck);
    if (_claimed.size > 500) _claimed.clear();
  }
}

async function denyRequest(msg, sock_, who, r, reason) {
  if (_booking.has(reqKey(r))) {
    await reply(sock_, msg, '⏳ Being booked. Cannot deny.');
    return;
  }
  r.status = 'denied';
  r.reason = reason || '';
  r.decided_by = who.name || '';
  r.decided_at = new Date().toISOString();
  reqSave();
  archiveDay(r.day);
  await audit('request_denied', who, msg.key.remoteJid,
    { request_key: reqKey(r), broker: r.sauda.broker_name || r.sauda.broker_text });
  const s = r.sauda || {};
  let told = true;
  if (r.is_broker) {
    told = await sendToIds(sock_, r.ids,
      { text: `❌ Request denied (${s.qty_qtl} Qtl @ Rs ${s.price}).`
        + (reason ? `\nReason: ${reason}` : '') });
  }
  await reply(sock_, msg, `❌ Denied · ${reqWhat(r)}`
    + (told ? '' : '\n⚠ Broker not reachable.'));
  await tellOtherHeads(sock_, who.name, `❌ Denied by ${who.name || 'Head'} · ${reqWhat(r)}`);
}

const _booking = new Set();
const _claimed = new Map();              // request -> the Head who answered first

async function bookRequest(msg, sock_, who, r, force = false) {
  const s = r.sauda || {};
  const key = reqKey(r);
  if (_booking.has(key)) { await reply(sock_, msg, '⏳ Being booked.'); return; }
  try {
    const { data: ping } = await axios.get(`${SERVICE}/push/ping`, { timeout: 30000 });
    if (!ping.ok) {
      await reply(sock_, msg, '🔌 SAP not ready. Tap ✅ OK again shortly.');
      return;
    }
  } catch {
    await reply(sock_, msg, '🔌 App not reachable. Tap ✅ OK again shortly.');
    return;
  }
  _booking.add(key);
  const t0 = Date.now();
  // "Booking…" only when SAP is slow -- a normal booking is one message
  const slowT = setTimeout(() => {
    reply(sock_, msg, '⏳ Booking…').catch(() => {});
  }, 8000);
  try {
    let data;
    try {
      ({ data } = await axios.post(`${SERVICE}/sauda/push`,
        { sauda: { ...s, request_no: r.no, requested_by: r.requester },
          request_key: `${r.day}#${r.no}#${r.msg_id || r.received_at}`,
          force,
          by: msg.key.remoteJid, by_name: who.name || '',
          audit: [{ ts: r.received_at, src: 'whatsapp', event: 'request_received',
                    request_no: r.no },
                  { ts: new Date().toISOString(), src: 'whatsapp',
                    event: 'ok_confirmed', by: who.name || '' }] },
        { timeout: 180000 }));
      clearTimeout(slowT);
    } catch (e) {
      clearTimeout(slowT);
      // The app may still have created it. A second OK is safe: the app
      // remembers this request and returns the same sauda, never a new one.
      await reply(sock_, msg, '⚠ No reply from app. Tap ✅ OK again — it will not double-book.');
      return;
    }
    if (!data.ok && data.uncertain) {
      await audit('sauda_push_uncertain', who, msg.key.remoteJid,
        { request_no: r.no, error: data.error, outcome: 'error' });
      // the NEXT tap on OK means "I checked SAP, it is not there"
      r.uncertain = true;
      reqSave();
      await reply(sock_, msg, '⚠ SAP did not answer — it may already exist.\n'
        + 'Check SAP. Not there? Tap ✅ OK again.');
      await notifyIssue(sock_, `⚠ Sauda booking: SAP did not answer (request #${r.no} · ${reqWhat(r)}).\n`
        + `By: ${who.name || ''}\n${String(data.error || '').slice(0, 200)}`).catch(() => {});
      return;
    }
    if (!data.ok) {
      await audit('sauda_push_failed', who, msg.key.remoteJid,
        { request_no: r.no, error: data.error, outcome: 'error' });
      await reply(sock_, msg, `❌ SAP refused: ${String(data.error || 'error').slice(0, 120)}\nTap ✅ OK to retry.`);
      await notifyIssue(sock_, `❌ Sauda booking refused by SAP (request #${r.no} · ${reqWhat(r)}).\n`
        + `By: ${who.name || ''}\nSAP: ${String(data.error || '').slice(0, 300)}`).catch(() => {});
      return;
    }
    r.status = 'booked';
    r.uncertain = false;
    r.sauda_no = data.sauda_no;
    r.decided_by = who.name || '';
    r.decided_at = new Date().toISOString();
    reqSave();
    await audit('sauda_booked', who, msg.key.remoteJid,
      { request_key: key, sauda_no: data.sauda_no, broker: s.broker_name,
        broker_code: s.broker_code, qty_qtl: s.qty_qtl, lorries: s.lorries,
        price: s.price, booked_at: data.created_at, outcome: 'ok',
        duration_ms: Date.now() - t0 });

    // ---- the slip ----
    let slip = data.slip_b64
      ? { png_b64: data.slip_b64, filename: data.slip_filename } : null;
    for (let a = 1; a <= 3 && !slip; a++) {
      try {
        const { data: sl } = await axios.get(`${SERVICE}/sauda/slip`,
          { params: { no: data.sauda_no }, timeout: 30000 });
        if (sl.ok) slip = sl;
      } catch { /* retry */ }
      if (!slip) await new Promise((res) => setTimeout(res, 1500));
    }
    archiveDay(r.day);
    const head = `✅ Booked · Sauda *${data.sauda_no}*\n${reqWhat(r)}`;
    const brokerCap = `✅ Sauda booking confirmed · Sauda ${data.sauda_no}`;
    if (!slip) {
      await reply(sock_, msg, `${head}\n⚠ Slip failed. Type *slip ${data.sauda_no}*`);
      if (r.is_broker) await sendToIds(sock_, r.ids, { text: brokerCap });
      await tellOtherHeads(sock_, who.name, `✅ Booked by ${who.name || 'Head'} · Sauda ${data.sauda_no} · ${reqWhat(r)}`);
      return;
    }
    const img = Buffer.from(slip.png_b64, 'base64');
    // Broker targets: the chat the request came from (when a broker sent
    // it) PLUS every number the Brokers sheet lists for this broker's SAP
    // code -- a broker with several numbers gets the slip on each. One
    // send per PERSON: the requester's own number is never sent twice.
    const people = [];                        // [{ ids:[jid...], label }]
    if (r.is_broker && !r.master) people.push({ ids: r.ids || [r.chat], label: r.requester });
    let bcName = r.requester;
    let bcOff = false;
    let bcWhy = '';
    // The broker's numbers come from the Brokers sheet by SAP code -- also
    // when a Head or the Master Broker made the booking. The lookup is
    // retried (the service can be busy right after the SAP push).
    let bc = null;
    for (let a = 1; a <= 3 && !bc; a++) {
      try {
        const { data: d0 } = await axios.get(`${SERVICE}/contacts/broker`,
          { params: { name: s.broker_name, code: s.broker_code }, timeout: 15000 });
        bc = d0;
      } catch (e) {
        if (e.response && e.response.status === 404) { bc = e.response.data || { ok: false }; break; }
        await new Promise((res) => setTimeout(res, 1500));
      }
    }
    if (!bc || !bc.ok) {
      bcWhy = bc ? `${s.broker_name || 'broker'} (${String(s.broker_code || '').replace(/^0+/, '') || 'no code'}) is not in the Brokers sheet`
                 : 'the contacts list could not be read just now';
      console.log(`[slip] sauda ${data.sauda_no}: not sent to broker -- ${bcWhy}`);
    }
    try {
      if (bc && bc.ok && bc.contact) {
        bcName = bc.contact.name || bcName;
        if (!bc.contact.send) bcOff = true;
        const rec = (bc.contact.recipients && bc.contact.recipients.length)
          ? bc.contact.recipients
          : [{ phone: bc.contact.phone, lid: bc.contact.lid, jid: bc.contact.jid }];
        for (const x of (bc.contact.send ? rec : [])) {
          const rb = await resolveSendJid(sock_, x.phone || x.lid || x.jid);
          if (!rb.jid) continue;
          const d10 = (x.phone || '').replace(/\D+/g, '').slice(-10);
          const dup = people.some((pp) => pp.ids.includes(rb.jid)
            || (d10 && pp.ids.some((i) => String(i).replace(/\D+/g, '').slice(-10) === d10)));
          if (!dup) people.push({ ids: [rb.jid], label: x.phone || x.lid });
        }
      }
    } catch { /* not listed */ }
    let sentN = 0;
    for (const pp of people) {
      const ok = await sendToIds(sock_, pp.ids,
        { image: img, fileName: slip.filename, caption: brokerCap });
      if (ok) sentN++;
      await audit(ok ? 'slip_sent_to_broker' : 'slip_send_failed', who,
        msg.key.remoteJid, { request_no: r.no, sauda_no: data.sauda_no,
                             broker: bcName, to: pp.label, outcome: ok ? 'ok' : 'error' });
    }
    try {
      const tail = sentN
        ? `\n📤 Sent to broker${sentN > 1 ? ` (${sentN} numbers)` : ''}.`
        : (bcOff ? '\nℹ Broker set to Send Slip = N. Forward it.'
          : `\n⚠ Not sent to broker${bcWhy ? `: ${bcWhy}` : ''}. Forward it, or add the number and type *slip ${data.sauda_no}*.`);
      await sendTo(sock_, msg, {
        image: img, fileName: slip.filename, caption: head + tail,
      });
    } catch (e) {
      console.log(`[requests] slip to Head failed: ${e.message}`);
    }
    // master-broker request: the master gets his slip too (once -- not
    // again if his number is also one of the broker's numbers)
    if (r.master) {
      const mids = r.ids || [r.chat];
      const already = people.some((pp) => pp.ids.some((i) => mids.includes(i)
        || mids.some((m) => String(m).replace(/\D+/g, '').slice(-10)
                            && String(m).replace(/\D+/g, '').slice(-10) === String(i).replace(/\D+/g, '').slice(-10))));
      if (!already) {
        await sendToIds(sock_, mids, { image: img, fileName: slip.filename,
          caption: `${brokerCap}\nFor: ${s.broker_name || ''}` });
      }
    }
    await tellOtherHeads(sock_, who.name, `✅ Booked by ${who.name || 'Head'} · Sauda ${data.sauda_no} · ${reqWhat(r)}`);
  } finally {
    clearTimeout(slowT);
    _booking.delete(key);
  }
}

// "3 price 7300" -- correct a pending request before OK.
const REQ_EDIT_RE = /^#?\s*(\d+)\s+(broker|name|price|rate|basis|qty|quantity|lorries|lorry|trucks|mukam|area|grade|quality|delivery)\s*[:\-]?\s+(.+)$/i;
async function handleRequestEdit(msg, sock_, who, m) {
  await reqRollover(sock_);
  const f = reqFind(m[1]);
  if (f.many) { await reply(sock_, msg, `⚠ Two pending #${m[1]}. Reply to the card with the change.`); return; }
  const r = f.r;
  if (!r) { await reply(sock_, msg, `❓ No Request #${m[1]}.`); return; }
  if (r.status !== 'pending') { await reply(sock_, msg, `ℹ #${r.no} is closed.`); return; }
  const field = FIELD_WORDS[m[2].toLowerCase()];
  const value = m[3].trim();
  const s = r.sauda;
  // Rebuild the request with the one change and run the SAME strict check
  // a broker's message goes through -- an edit can never slip bad data in.
  const AREA = { SB: 'South Bengal', SN: 'Semi Northern', LA: 'Lower Assam',
                 BR: 'Bihar', NR: 'Northern' };
  const cur = {
    broker: s.broker_name || s.broker_text || '',
    price: s.price, qty: s.qty_qtl, lorries: s.lorries,
    mukam: s.mukam || AREA[String(s.area_code || '').slice(0, 2).toUpperCase()] || s.mukam_text || '',
    grade: s.grade || '', delivery: s.delivery_date || '',
    premium: s.premium_text || (s.premium != null ? s.premium : ''),
  };
  cur[field] = value;
  const text = `Broker Name: ${cur.broker}\nBasis Price (as per SB TD5): ${cur.price}\n`
    + `Quantity (in QTL): ${cur.qty}\nNo. of Lorries: ${cur.lorries}\n`
    + `Area/Mukam: ${cur.mukam}\nGrade: ${cur.grade}\nDelivery Date: ${cur.delivery}\n`
    + `Premium: ${cur.premium}`;
  let data;
  try {
    ({ data } = await axios.post(`${SERVICE}/sauda/parse`,
      { text, strict: true }, { timeout: 30000 }));
  } catch (e) {
    await reply(sock_, msg, '⚠ System busy. Try again.');
    return;
  }
  if (!data.ok) {
    const why = [];
    if ((data.missing || []).length) why.push(`Missing: ${data.missing.join(', ')}`);
    why.push(...(data.errors || []));
    await reply(sock_, msg, `⚠ ${reqLabel(r)} not changed:\n` + why.join('\n'));
    return;
  }
  r.sauda = { ...data.sauda, date: s.date, forwarded_at: s.forwarded_at };
  r.warnings = data.warnings || [];
  reqSave();
  await audit('request_edited', who, msg.key.remoteJid,
    { request_no: r.no, field, value });
  await sendCard(sock_, msg.key.remoteJid, r);
}

// "all" -- every request nobody has answered yet and whose 24 hours are
// not over: a short list with the time left, then each card again so the
// Head can tap right there. Oldest (least time left) first.
async function handleAllOpen(msg, sock_, withCards = true, who = null) {
  await reqRollover(sock_);
  await reqExpire(sock_);                 // anything past 24 h is closed first
  const now = Date.now();
  const open = Object.values(reqLoad().items)
    .filter((r) => r.status === 'pending'
      && now - Date.parse(r.received_at) < REQ_TTL_MS
      && !_booking.has(reqKey(r)))
    .sort((a, b) => Date.parse(a.received_at) - Date.parse(b.received_at));
  if (who && who.role === 'head') {                 // every pending request
    const mine = await myPending(sock_, who, open);
    open.length = 0;
    open.push(...mine);
  }
  if (!open.length) {
    await reply(sock_, msg, '✅ Nothing waiting.');
    return;
  }
  const left = (r) => {
    const ms = REQ_TTL_MS - (now - Date.parse(r.received_at));
    const h = Math.floor(ms / 3600000);
    const m = Math.floor((ms % 3600000) / 60000);
    return h ? `${h}h ${m}m left` : `${m}m left`;
  };
  const MAX = 15;                          // cards per 'all'
  const L = [`⏳ ${open.length} waiting · tap below:`];
  open.forEach((r, i) => L.push(`${i + 1}. ${reqWhat(r)} · ${left(r)}`));
  if (!withCards) {                      // a Viewer sees, but does not decide
    L[0] = `⏳ ${open.length} waiting for the Head:`;
    await reply(sock_, msg, L.join('\n'));
    return;
  }
  if (open.length > MAX) L.push(`Showing first ${MAX}. Send *all* again after tapping.`);
  await reply(sock_, msg, L.join('\n'));
  for (const r of open.slice(0, MAX)) {
    await sendCard(sock_, msg.key.remoteJid, r);
  }
}

// "pending" / "requests"
async function handleRequestList(msg, sock_, onlyPending, skipPending = false, who = null) {
  await reqRollover(sock_);
  await reqExpire(sock_);
  const st = reqLoad();
  const all = Object.values(st.items)
    .filter((r) => r.status !== 'draft' && r.status !== 'cancelled')
    .sort((a, b) => Date.parse(a.received_at) - Date.parse(b.received_at));
  let rows = all.filter((r) => (onlyPending ? r.status === 'pending'
    : (r.day === st.day || r.status === 'pending')));
  if (who && who.role === 'head') {                 // every pending request
    const keep = [];
    for (const r of rows) if (r.status !== 'pending' || await mayDecide(sock_, who, r)) keep.push(r);
    rows = keep;
  }
  if (!rows.length) {
    await reply(sock_, msg, onlyPending ? 'ℹ Nothing pending.' : 'ℹ No requests today.');
    return;
  }
  // today's requests grouped: waiting · booked · denied · expired
  const G = [['pending', '⏳ Waiting'], ['booked', '✅ Booked'],
             ['denied', '❌ Denied'], ['expired', '⌛ Expired (24 hrs)']];
  const L = [onlyPending ? '*Waiting for approval*' : `*Requests ${dmy(st.day)}*`];
  for (const [k, title] of G) {
    if (skipPending && k === 'pending') continue;          // shown next, with cards
    const g = rows.filter((r) => r.status === k);
    if (!g.length) continue;
    L.push('', `${title} (${g.length})`);
    for (const r of g) {
      L.push(`• ${reqWhat(r)}` + (r.sauda_no ? ` · Sauda ${r.sauda_no}` : '')
        + (r.decided_by && k !== 'pending' ? ` · ${r.decided_by}` : ''));
    }
  }
  await reply(sock_, msg, L.join('\n'));
}

// =============================================================================
// ADMIN COMMANDS (same surface as PC1_Gatepass)
// -----------------------------------------------------------------------------
// Admins are set in .env:  ADMIN_IDS=919876543210,10000000000001@lid
// Commands (admins only):
//   seen            -> recent senders from seen_users.txt (to copy an id)
//   list            -> everyone in the Users sheet
//   allow <id>      -> add an id (accepts @lid or plain number)
//   remove <id>     -> remove an id
//   whoami          -> your own chatId (paste into the Users sheet)
// Returns true when the message WAS an admin command (so normal routing
// stops), false otherwise.
// =============================================================================
const HELP_TEXT =
  'Tap ✅ OK / ❌ NO on a request card\n'
  + '*menu* — tap menu (asks broker and date)\n'
  + '*all* — every request still waiting (cards again)\n'
  + '*pending* · *requests* — sauda requests\n'
  + '*pending ram* · *arrival uttam last 10 days* · *mr uttam 1 sep to 30 sep* — any broker from SAP\n'
  + '*mr today* · *mr 07-10-26* — ALL brokers\' MRs settled that day\n'
  + '*pending mr* — MRs not settled yet, all brokers · *pending mr uttam* — one broker\n'
  + '*delete 2627000019* — delete a booked sauda (asks the reason, then YES)\n'
  + '*report today* · *send*\n'
  + '*sauda <no>* — slip again\n'
  + '*sample* · *status*';

// Live status of everything the bot depends on -- the operator can check
// BEFORE sending a sheet whether OK will actually create saudas.
async function handleStatusCmd(msg, sock) {
  let h = {}; let p = {};
  try {
    ({ data: h } = await axios.get(`${SERVICE}/health`, { timeout: 15000 }));
  } catch (e) {
    await reply(sock, msg,
      `❌ *Local service DOWN* (${e.message})\n`
      + 'The SaudaMaster window on the Sauda PC has stopped — restart it.');
    return;
  }
  try {
    ({ data: p } = await axios.get(`${SERVICE}/push/ping`, { timeout: 30000 }));
  } catch (e) {
    p = { ok: false, detail: e.message };
  }
  let q = {};
  try {
    ({ data: q } = await axios.get(`${SERVICE}/sql/status`, { timeout: 60000 }));
  } catch (e) {
    q = { ok: false };
  }
  const mastersLive = String(h.vendor_source || '').includes('live');
  const lines = [
    '🩺 *System status*',
    '',
    `${mastersLive ? '✅' : '⚠️'} *Masters (SAP OData)*`,
    `   ${h.vendors ?? '?'} brokers · ${h.areas ?? '?'} mukams`,
    `   ${h.vendor_source || '?'}`,
    `   client ${h.masters_client ?? '?'}`,
    '',
    `${p.ok ? '✅' : '❌'} *Sauda push (SAP OData)*`,
    `   ${p.detail || 'unknown'}`,
    `   client ${p.client ?? '?'}`,
    p.ok ? '   Saudas will be created when you type OK.'
         : '   ⚠ OK will FAIL until this is fixed — tell IT.',
    '',
    `${q.sql_reachable && !q.waiting && !(q.neon && q.neon.waiting) ? '✅' : '⚠️'} *Database (SQL Server)*`,
    q.ok ? `   ${q.database} on ${q.server} · ${q.sql_reachable ? `reachable · ${q.sql_saudas ?? '?'} active saudas` : 'NOT reachable'}`
      : '   status unknown',
    (q.ok && !q.sql_reachable && q.sql_error) ? `   Reason: ${String(q.sql_error).slice(0, 200)}` : '',
    (q.ok && q.sql_reachable && q.last_error && q.last_error.text)
      ? `   Last SQL note (${String(q.last_error.at).slice(11, 16)}): ${String(q.last_error.text).slice(0, 140)}` : '',
    q.ok ? (q.waiting
      ? `   ⚠ ${q.waiting} record(s) kept on this PC, waiting for SQL (copied automatically)`
      : '   Every sauda and event is in SQL.') : '',
    ...((q.ok && q.neon) ? [(!q.neon.configured ? `   Backup (Neon): ${q.neon.setting || 'not set up (NEON_URL in .env)'}`
      : (q.neon.reachable === false ? `   ⚠ Backup (Neon) NOT reachable: ${String(q.neon.error || '').slice(0, 140)}`
        : (q.neon.waiting ? `   ☁ Backup (Neon) holds ${q.neon.waiting} record(s) -- copied to SQL and removed from Neon as soon as SQL is back`
          : '   ☁ Backup (Neon): ready, empty (used only if SQL goes down)')))] : []),
    ...((q.ok && q.neon && q.neon.queued_here) ? [`   ⏳ ${q.neon.queued_here} record(s) waiting to reach Neon`] : []),
    (q.ok && q.sap_flags && q.sap_flags.at)
      ? (q.sap_flags.error && q.sap_flags.waiting
        ? `   ⚠ SAP 'Deleted' flag: ${q.sap_flags.waiting} waiting -- ${String(q.sap_flags.error).slice(0, 120)}`
        : (q.sap_flags.waiting ? `   ⏳ SAP 'Deleted' flag: ${q.sap_flags.waiting} waiting (sent every 2 min)`
          : "   SAP 'Deleted' flag (ZSAUDA_MASTER) in step with SQL."))
      : '',
    '',
    `✅ *OCR* — ${h.ocr_model || '?'}`,
    '✅ *WhatsApp* — connected (you got this reply)',
    '',
    `🏷 Build ${BOT_BUILD} · Premium to SAP: ${h.push_premium ? 'ON' : 'OFF'}`,
    `🖥 SAP target: ${h.sap_target || '?'} · `
      + Object.entries(h.sap_resolved || {}).map(([k, v]) => `${k.split('.')[0]} ${v}`).join(' · '),
  ];
  await reply(sock, msg, lines.join('\n'));
}

async function handleAdminCommand(body, sock, msg) {
  const t = String(body || '').trim();
  const chatId = msg.key.remoteJid;

  if (/^whoami$/i.test(t)) {
    await reply(sock, msg,
      `🆔 Your id:\n\`${chatId}\``);
    return true;
  }

  if (/^seen$/i.test(t)) {
    const rows = [..._seenUsers.entries()]
      .sort((a, b) => _stampSortKey(b[1].lastSeen)
                        .localeCompare(_stampSortKey(a[1].lastSeen)))
      .slice(0, 15);
    if (!rows.length) {
      await reply(sock, msg, 'No users seen yet.');
      return true;
    }
    const lines = rows.map(([id, i]) =>
      `${isAllowed(id) ? '✅' : '⛔'} \`${id}\`\n   ${i.lastSeen} · `
      + `${i.count} msg${i.count > 1 ? 's' : ''}`);
    await reply(sock, msg,
      `👥 *Recent senders* (✅ = allowed)\n\n${lines.join('\n')}\n\n`
      + 'Authorise one with:  *allow <id>*');
    return true;
  }

  if (/^list$/i.test(t)) {
    const ids = listAllowed();
    await reply(sock, msg, ids.length
      ? `✅ *Allowed (${ids.length}):*\n${ids.map((i) => `\`${i}\``).join('\n')}`
      : '⚠ No users listed yet — nobody can use the bot.');
    return true;
  }

  const mAllow = t.match(/^allow\s+(.+)$/i);
  if (mAllow) {
    // SEVERAL IDS IN ONE COMMAND are accepted ("allow id1, id2 id3") --
    // that is how people naturally paste them, and rejecting the whole
    // command over a comma was pure friction.
    const tokens = mAllow[1].split(/[,;|\s]+/).map((x) => x.trim())
      .filter(Boolean);
    await audit('admin_allow', await whoIs(chatId), chatId, { ids: tokens });
    const added = [];
    const already = [];
    const bad = [];
    for (const tok of tokens) {
      const r = await addToAllowlist(tok);
      if (!r.ok) bad.push(tok);
      else if (r.already) already.push(r.id);
      else added.push(r.id);
    }
    const lines = [];
    if (added.length) {
      lines.push(`✅ *Allowed ${added.length}:*`);
      added.forEach((i) => lines.push(`   \`${i}\``));
    }
    if (already.length) {
      lines.push(`ℹ Already on the list: ${already.length}`);
      already.forEach((i) => lines.push(`   \`${i}\``));
    }
    if (bad.length) {
      lines.push('❌ *Not a valid id* (ignored):');
      bad.forEach((i) => lines.push(`   \`${i}\``));
      lines.push('An @lid looks like `10000000000001@lid`; a phone number '
        + 'like `919748912345`.');
    }
    lines.push('', `👥 ${listAllowed().length} number(s) can now use the bot.`);
    await reply(sock, msg, lines.join('\n'));
    return true;
  }

  const mRemove = t.match(/^remove\s+(.+)$/i);
  if (mRemove) {
    const tokens = mRemove[1].split(/[,;|\s]+/).map((x) => x.trim())
      .filter(Boolean);
    await audit('admin_remove', await whoIs(chatId), chatId, { ids: tokens });
    const out = [];
    for (const tok of tokens) {
      const r = await removeFromAllowlist(tok);
      out.push(r.ok
        ? (r.found ? `✅ Removed \`${r.id}\``
                   : `ℹ \`${r.id}\` was not on the list`)
        : `❌ \`${tok}\`: ${r.error}`);
    }
    out.push('', `👥 ${listAllowed().length} number(s) can use the bot.`);
    await reply(sock, msg, out.join('\n'));
    return true;
  }

  return false;    // not an admin command -> normal routing continues
}

// ---------------------------------------------------------------- helpers --
// These four live at module level because EVERY handler needs them. They
// were lost when the photo/OCR section was removed; without them the bot
// crashed on the first reconnect (reconnectDelay) and on every reply.

// Send a text reply, quoting the message being answered.
// Every outgoing message goes through here. Two things can make a send
// fail even though the message was understood perfectly -- and both look
// identical to the operator: total silence.
//
//   1. The chat id is an @lid. WhatsApp's LID addressing has been rolling
//      out server-side, and a raw "<digits>@lid" target is not always
//      accepted; the phone number behind it (remoteJidAlt / senderPn) is.
//   2. The `quoted` reply-to reference. Quoting can be rejected on its own
//      (the quoted message may have aged out), taking the whole send with
//      it even though a plain message would have gone through.
//
// So: try the most specific form first, then fall back, and LOG every
// failure. Silence is never acceptable -- if all routes fail we say so.
// Ids of messages this bot has sent. WhatsApp echoes our own outgoing
// messages straight back to us as `fromMe` events, and some of them --
// the draft review, the "Sauda created" summary -- legitimately CONTAIN
// the broker-message labels. In self-chat mode (the Head driving the bot
// from the very phone it is linked to) a text-only check would therefore
// re-read the bot's own draft as a fresh sauda and loop forever, booking
// saudas until someone noticed. Matching on the message id is exact and
// cannot be fooled by content.
const _myMsgIds = new Set();
// Inbound message ids already processed (WhatsApp can deliver one message
// more than once).
const _handledIn = new Set();
function _rememberSent(res) {
  const id = res?.key?.id;
  if (!id) return;
  _myMsgIds.add(id);
  if (_myMsgIds.size > 500) {           // bounded: this runs for months
    const first = _myMsgIds.values().next().value;
    _myMsgIds.delete(first);
  }
}

async function sendTo(sock_, msg, content) {
  const targets = [];
  const push = (v) => {
    const s = String(v || '').trim();
    if (s && !targets.includes(s)) targets.push(s);
  };
  // REPLY IN THE SAME CHAT THE MESSAGE CAME FROM -- always remoteJid
  // first. Each address is a SEPARATE end-to-end encryption session: a
  // reply sent to the phone number while the person is chatting from
  // their @lid arrives in a session their client cannot decrypt, and
  // WhatsApp shows "Waiting for this message. This may take a while."
  // The alternate addresses are a FALLBACK for when the original is
  // genuinely rejected, never a preference.
  push(msg?.key?.remoteJid);
  push(msg?.key?.remoteJidAlt);
  push(msg?.key?.senderPn);
  push(msg?.key?.participantAlt);

  let lastErr = null;
  for (const jid of targets) {
    for (const opts of (msg && msg.message ? [{ quoted: msg }, {}] : [{}])) {
      try {
        const res = await sock_.sendMessage(jid, content, opts);
        _rememberSent(res);
        return res;
      } catch (e) {
        lastErr = e;
        console.log(`  !! send to ${jid}`
          + (opts.quoted ? ' (quoted)' : ' (plain)')
          + ` failed: ${e.message}`);
      }
    }
  }
  console.error(`  !! COULD NOT REPLY to ${targets.join(' / ')}: `
    + `${lastErr && lastErr.message}`);
  // a photo / PDF that cannot go out: a short text instead of silence
  if (content && (content.image || content.document) && targets.length) {
    for (const jid of targets) {
      try {
        const res = await sock_.sendMessage(jid,
          { text: '⚠ Could not send the file just now. Please try again in a minute.' });
        _rememberSent(res);
        break;
      } catch { /* next address */ }
    }
  }
  throw lastErr || new Error('no send target');
}

async function reply(sock_, msg, text) {
  return sendTo(sock_, msg, { text });
}

// The message body, whichever envelope WhatsApp used. Forwarded broker
// messages arrive as extendedTextMessage, plain ones as conversation.
function textOf(msg) {
  const m = msg.message || {};
  return m.conversation || m.extendedTextMessage?.text
    || m.imageMessage?.caption || '';
}

// Photos are not part of this bot's flow, but the guard keeps a stray
// image from being parsed as a broker message.
function isImage(msg) {
  const m = msg.message || {};
  return !!(m.imageMessage
    || m.viewOnceMessage?.message?.imageMessage
    || m.viewOnceMessageV2?.message?.imageMessage);
}

// The CURRENT socket. Baileys hands us a new one on every reconnect, and
// handlers bound to an older socket must go quiet -- that is what the
// `sock !== thisSock` guards compare against.
let sock = null;
// Reconnect backoff: 2s -> 4s -> ... capped at 60s, reset on a clean open.
let reconnectDelay = 2000;

async function main() {
  const { state, saveCreds } =
    await useMultiFileAuthState('.baileys_auth');
  try { if (state && state.creds && state.creds.me && state.creds.me.lid) _botLid = state.creds.me.lid; } catch { /* ignore */ }

  // Fetch the CURRENT WhatsApp Web protocol version -- registering with a
  // stale default version is exactly what causes the endless
  // "attempting registration ... connection errored" loop. If the fetch
  // itself fails (no internet yet), fall back to the library default.
  let version = null;
  try {
    ({ version } = await fetchLatestBaileysVersion());
    console.log(`[saudasetu] WhatsApp Web protocol ${version.join('.')}`);
  } catch (e) {
    console.warn(`[saudasetu] could not fetch WA protocol version `
      + `(${e.message}); using library default`);
  }

  // Fetch the permission list once before messages start flowing, so the
  // first sender is never refused merely because the list was not loaded.
  await primeAllowlist().catch(() => {});

  const thisSock = makeWASocket({
    ...(version ? { version } : {}),
    auth: state,
    logger,
    browser: Browsers.ubuntu('Sauda Bot'),
    syncFullHistory: false,
    connectTimeoutMs: 30_000,
    keepAliveIntervalMs: 25_000,
    markOnlineOnConnect: true,
  });
  sock = thisSock;
  thisSock.ev.on('creds.update', saveCreds);

  thisSock.ev.on('connection.update', (u) => {
    // SUPERSEDED-SOCKET GUARD (from PC1): once a newer socket exists, a
    // dying socket's events -- especially 'close' -- must be ignored, or
    // its reconnect would race the live one (440 conflicts).
    if (sock !== thisSock) return;
    if (u.qr) {
      _qrAt = Date.now();
      console.log('\n[saudasetu] Scan this QR from WhatsApp -> '
        + 'Linked devices:\n');
      qrcode.generate(u.qr, { small: true });
      // Save a crisp PNG next to bot.js -- the app window renders it.
      // Errors are LOGGED, never swallowed: a missing 'qrcode' package
      // used to mean no QR appeared and no reason was given anywhere.
      const pngPath = path.resolve(__dirname2, 'whatsapp_qr.png');
      QRCode.toFile(pngPath, u.qr, { width: 520, margin: 2 })
        .then(() => console.log('[saudasetu] QR ready — click '
          + '"Show WhatsApp QR" in the SaudaSetu window'))
        .catch((e) => console.log('[saudasetu] COULD NOT SAVE QR IMAGE: '
          + `${e.message}. Run "npm install qrcode" in whatsapp_bot.`));
    }
    if (u.connection === 'open') {
      // paired -> the QR image is stale; remove it
      try { fs.unlinkSync(path.resolve(__dirname2, 'whatsapp_qr.png')); }
      catch {}
    }
    if (u.connection === 'open') {
      _connOpen = true;
      _lastOpenAt = Date.now();
      _qrAt = 0;
      reconnectDelay = 2000;
      console.log('[saudasetu] ✅ connected to WhatsApp');
      startScheduler(() => thisSock);        // daily reports to Management
      startRequestClock(() => thisSock);     // midnight reset + auto-deny
      startArrivalScheduler();               // daily arrival report to brokers (one timer)
      startMrLive();                         // settled MR -> Performa Report to the broker
      startHygiene();                        // trim caches / expire drafts
    }
    if (u.connection === 'close') {
      _connOpen = false;
      const code = u.lastDisconnect?.error?.output?.statusCode;
      if (code === DisconnectReason.loggedOut) {
        // The phone removed this linked device. Park the dead session and
        // start fresh so a NEW QR appears in the app -- never sit silent.
        console.error('[saudasetu] logged out by the phone -- showing a new '
          + 'QR. Scan it from WhatsApp > Linked devices.');
        try {
          fs.renameSync(path.resolve(__dirname2, '.wwebjs_auth'),
                        path.resolve(__dirname2, `.wwebjs_auth.loggedout-${Date.now()}`));
        } catch { /* already gone */ }
        scheduleMain(3000);
        return;
      }
      // 440 = this session was opened elsewhere; back off harder so two
      // copies never fight over the account.
      const wait = code === 440 ? Math.max(reconnectDelay, 30_000)
                                : reconnectDelay;
      console.log(`[saudasetu] connection closed (${code ?? 'unknown'}); `
        + `reconnecting in ${wait / 1000}s`);
      scheduleMain(wait);
      reconnectDelay = Math.min(reconnectDelay * 2, 60_000);
    }
  });

  thisSock.ev.on('messages.upsert', async ({ messages, type }) => {
    if (sock !== thisSock) return;
    // EVERY batch is logged before any filtering. Three filters below can
    // drop a message, and when they did so silently there was no way to
    // tell the bot had even seen it -- the operator sent a perfectly good
    // sauda and the log stayed empty.
    console.log(`envelope: type=${type} count=${messages.length}`);
    for (const msg of messages) {
      try {
        const chatId = msg.key.remoteJid || '';
        const bodyText = textOf(msg).trim();
        const own = jidNormalizedUser(thisSock.user?.id || '');
        const selfChat = !!own && jidNormalizedUser(chatId) === own;
        console.log(`  from=${chatId} fromMe=${!!msg.key.fromMe} `
          + `self=${selfChat} len=${bodyText.length} `
          + `"${bodyText.slice(0, 60).replace(/\n/g, ' ')}"`);

        if (!msg.message) {
          console.log('  -> skipped: empty envelope');
          continue;
        }
        if (chatId.endsWith('@g.us') || chatId.endsWith('@broadcast')) {
          console.log('  -> skipped: group/broadcast (direct messages only)');
          continue;
        }

        // Messages the LINKED phone sends arrive with fromMe = true. That
        // includes the bot's own replies -- which must never be reprocessed
        // -- but ALSO the case where the Head drives the bot from the very
        // phone it is linked to, by messaging themselves ("Message
        // yourself"). Support that, but only for text that is genuinely an
        // instruction, so the bot can never react to its own output.
        // One inbound message must be handled ONCE, even if WhatsApp
        // delivers it in several events. Without this a re-delivered
        // "ok" could reach the booking path twice.
        if (msg.key.id) {
          if (_handledIn.has(msg.key.id)) {
            console.log('  -> skipped: already handled this message');
            continue;
          }
          _handledIn.add(msg.key.id);
          if (_handledIn.size > 600) {
            _handledIn.delete(_handledIn.values().next().value);
          }
        }
        if (msg.key.fromMe && _myMsgIds.has(msg.key.id)) {
          console.log('  -> skipped: this is my own outgoing message');
          continue;
        }
        // a tap on a request card (poll vote)
        if (msg.message.pollUpdateMessage
            || msg.message.ephemeralMessage?.message?.pollUpdateMessage) {
          await handlePollVote(msg, thisSock);
          continue;
        }
        // a 👍 reaction, a deleted / edited-message notice, a pin: nothing to answer
        {
          const mm = msg.message.ephemeralMessage?.message || msg.message;
          const kinds = Object.keys(mm || {}).filter((k) => k !== 'messageContextInfo');
          const silent = ['reactionMessage', 'protocolMessage', 'senderKeyDistributionMessage',
                          'keepInChatMessage', 'pinInChatMessage', 'encReactionMessage',
                          'editedMessage'];
          if (!kinds.length || kinds.every((k) => silent.includes(k))) {
            console.log(`  -> skipped: ${kinds.join(',') || 'no content'} (nothing to answer)`);
            continue;
          }
        }
        if (msg.key.fromMe) {
          const isInput = looksLikeSauda(bodyText)
            || !!parseDecision(bodyText) || !!quotedRequestKey(msg)
            || /^(ok|okay|yes|confirm|cancel|show|send|sample|template|format|status|health|help|menu|pending|requests|report\b|slip\b|sauda\s|prev|previous|next|schedule\s+(status|test)|contacts?\s+check)/i
              .test(bodyText);
          if (!(selfChat && isInput)) {
            console.log('  -> skipped: sent by me'
              + (selfChat ? ' (not an instruction)' : ''));
            continue;
          }
          console.log('  -> accepted: instruction in my own chat');
        }

        // A batch of type "append" is usually history sync on reconnect --
        // replaying it would re-run old commands. But a message typed on
        // the linked phone itself also arrives as "append", so accept a
        // recent one and reject only genuinely old traffic.
        if (type !== 'notify') {
          const ts = Number(msg.messageTimestamp || 0) * 1000;
          const ageMin = ts ? (Date.now() - ts) / 60000 : 9999;
          const sameDay = ts && localISO(new Date(ts)) === localISO();
          if (ageMin > 3 && !(sameDay && ageMin < 12 * 60
                              && !msg.key.fromMe && looksLikeSauda(bodyText))) {
            console.log(`  -> skipped: ${type} batch, message is `
              + `${ageMin.toFixed(0)} min old (history sync)`);
            continue;
          }
          console.log(`  -> accepted: ${type} batch but only `
            + `${ageMin.toFixed(1)} min old`);
        }
        // Log EVERY sender first -- allowed or not. This is the onboarding
        // path: a refused user still lands in seen_users.txt so an admin
        // can copy their chatId into the Users sheet.
        // Every id this person can be known by: the @lid AND the phone
        // number WhatsApp exposes behind it.
        const ids = senderIds(msg);
        if (ids.length > 1) console.log(`  ids: ${ids.join(' | ')}`);
        const _phone = (ids.find((x) => /@s\.whatsapp\.net$/i.test(x)) || '')
          .split('@')[0];
        recordSeenUser(chatId, bodyText || (isImage(msg) ? '<photo>' : ''),
                       _phone);
        // Ask the service for a FRESH list before refusing anyone: the
        // workbook may have been edited seconds ago, and refusing a
        // brand-new user on their very first message is exactly the
        // wrong moment to be working from a cache.
        let _permitted = false;
        for (const id of ids) {
          if (await isAllowedNow(id)) { _permitted = true; break; }
        }
        if (!_permitted) {
          console.log(`  -> REFUSED: none of [${ids.join(', ')}] is in `
            + `the workbook (${allowedCount()} id(s) loaded). Known ids: `
            + `${listAllowed().join(', ') || '(none)'}`);
          await audit('sender_refused', null, chatId,
            { text: bodyText.slice(0, 120), outcome: 'denied' });
          await unauthorizedNotice(thisSock, msg, ids, bodyText);
          continue;
        }
        // ---- admin commands (ADMIN_IDS in .env) ----
        if (ids.some((id) => isAdmin(id))) {
          const adminReply = await handleAdminCommand(bodyText, thisSock, msg);
          if (adminReply) continue;
        }
        const session = getSession(chatId);
        const who = await whoIs(chatId, ids);   // role + name, cached
        session.who = who;
        const role = who.role || 'none';
        const T = bodyText;
        // Identity is the last thing that can quietly stop a message: an
        // allowed sender whose ROLE does not resolve gets no commands at
        // all. Log what was decided, and on failure show the id that was
        // looked up so it can be compared with the sheet.
        console.log(`  -> allowed; identified as `
          + `${who.name || '(no name)'} role=${role}`
          + (who.matched_id && who.matched_id !== chatId
             ? ` (matched on ${who.matched_id})` : '')
          + (role === 'none' ? `  <-- NO ROLE: none of [${ids.join(', ')}] `
            + 'has a usable Role in the Users sheet' : ''));

        // ---- everyone: status / help ----
        if (/^(status|health)$/i.test(T)) {
          await audit('status_checked', who, chatId);
          await handleStatusCmd(msg, thisSock);
          continue;
        }
        // "menu", "MENU", "send menu please", "menu?" -> the menu (never a sauda format)
        if (/\bmenu\b/i.test(T) && !looksLikeSauda(T)
            && ['broker', 'head', 'viewer', 'master_broker'].includes(role)) {
          _menuFlow.delete(chatId);
          await sendMenu(thisSock, msg, who);
          continue;
        }
        // "3" (or "3." / "3)") just after a menu: that option, same as a tap
        {
          const nm = T.trim().match(/^(\d{1,2})[.)]?$/);
          if (nm && !_menuFlow.has(chatId)
              && await handleTypedMenuNumber(msg, thisSock, who, ids, Number(nm[1]))) {
            continue;
          }
        }
        if (/^(help|\?)$/i.test(T)) {
          await reply(thisSock, msg, helpFor(role));
          continue;
        }
        // "delete" / "delete sauda" / "delete 2627000019" (Head, Master Broker)
        {
          const dm = T.trim().replace(/^[*_~\s]+|[*_~\s.!?]+$/g, '').match(/^delete(?:\s+sauda)?(?:\s+(?:no\.?\s*)?(\d{10}))?$/i);
          if (dm && ['head', 'master_broker'].includes(role)) {
            const fl = { action: 'delete', step: 'no', at: Date.now() };
            _menuFlow.set(chatId, fl);
            if (dm[1]) await handleDeleteFlow(msg, thisSock, who, ids, dm[1], fl);
            else await reply(thisSock, msg, ASK_DEL_NO);
            continue;
          }
        }
        // "pending mr" / "pending mr settlement" [broker | all]
        {
          const pm = T.trim().replace(/^[*_~\s]+|[*_~\s.!?]+$/g, '')
            .match(/^pending\s*mrs?(?:\s*settlements?)?\b[\s:,-]*(.*)$/i);
          if (pm && ['broker', 'head', 'viewer', 'master_broker'].includes(role)) {
            _menuFlow.delete(chatId);
            const sp = splitNameAndDates((pm[1] || '').trim());
            const nm = String(sp.name || '').trim();
            if (!sp.range) {
              // no date written: ask for the gatepass dates, as in the menu
              if (role === 'broker') {
                _menuFlow.set(chatId, { action: 'pendmr', step: 'date', broker: '', own: true, at: Date.now() });
                await reply(thisSock, msg, ASK_PENDMR_DATE);
              } else if (!nm || /^(all|everyone|every|sab|all brokers)$/i.test(nm)) {
                _menuFlow.set(chatId, { action: 'pendmr', step: 'date', all: true, at: Date.now() });
                await reply(thisSock, msg, `✅ All brokers\n${ASK_PENDMR_DATE}`);
              } else {
                _menuFlow.set(chatId, { action: 'pendmr', step: 'broker', at: Date.now() });
                await handleMenuFlow(msg, thisSock, who, ids, nm);
              }
            } else if (role === 'broker') {
              await handleBrokerReport(msg, thisSock, who, ids, 'pendmr', sp.range, '');
            } else if (!nm || /^(all|everyone|every|sab|all brokers)$/i.test(nm)) {
              await handlePendingMrAll(msg, thisSock, who, ids, sp.range);
            } else {
              await handleBrokerReport(msg, thisSock, who, ids, 'pendmr', sp.range, nm);
            }
            continue;
          }
        }
        // a Head/Viewer answering the menu's "which broker?" / "which date?"
        if (_menuFlow.has(chatId) && ['head', 'viewer', 'broker', 'master_broker'].includes(role)) {
          const fl = _menuFlow.get(chatId);
          const Tc = T.trim().toLowerCase();
          // an answer to "which date?" is never a command ("all", "today"...)
          const isAnswer = fl.action === 'delete'
            || (fl.step === 'date' && (/^(all|everything|default|skip|-|latest|last)$/.test(Tc)
            || !!splitNameAndDates(T).range))
            // "all" answers "which broker?" for Pending MR Settlement
            || (fl.step === 'broker' && fl.action === 'pendmr'
                && /^(all|everyone|every|sab|all brokers)$/.test(Tc));
          const isCmd = !isAnswer && (
            /^(all|all pending|show all|open|requests?|list|status|health|help|menu)$/.test(Tc)
            || /^(report|sauda|pending|arrivals?|slip|schedule|contacts|mr)(\s|$)/.test(Tc));
          if (Date.now() - fl.at > 10 * 60 * 1000 || looksLikeSauda(T) || isCmd) {
            _menuFlow.delete(chatId);                // stale, a new sauda, or a command
          } else {
            await handleMenuFlow(msg, thisSock, who, ids, T);
            continue;
          }
        }

        // ---- no role set: explain, do nothing else ----
        if (role === 'none') {
          await audit('no_role', who, chatId, { text: T.slice(0, 80) });
          await reply(thisSock, msg,
            '⚠ Not registered. Contact Mundhra Ji.\nID: '
            + ids.map((i) => '`' + i + '`').join(' · '));
          continue;
        }

        // ---- BROKER: their own slips, nothing else ----
        if (role === 'broker') {
          // the booking request itself
          if (looksLikeSauda(T)) {
            await handleNewRequest(msg, thisSock, who, ids, T);
            continue;
          }
          // A broker who has lost the format gets it back with their own
          // name already on line 1, spelled as the Brokers sheet spells
          // it -- the spelling the SAP matcher expects.
          // live SAP reports: "pending [dates]" / "arrival [dates]"
          const rm = T.trim().replace(/^[*_~\s]+|[*_~\s.!?]+$/g, '')
            .match(/^(pending(?:\s*po'?s?)?|pendings|arrivals?|mr(?:\s*report)?)\b[\s:,-]*(.*)$/i);
          if (rm) {
            const kind = /^arriv/i.test(rm[1]) ? 'arrival' : (/^mr/i.test(rm[1]) ? 'mr' : 'pending');
            const sp = splitNameAndDates(rm[2] || '');
            if (sp.name && !sp.dated) {
              await reply(thisSock, msg, kind === 'arrival'
                ? '⚠ Try: *arrival* · *arrival 24-09-26* · *arrival last 15 days* · *arrival 1 sep to 24 sep*'
                : kind === 'mr'
                  ? '👉 Type *MENU* and send it here.'      // "Mr. Sharma here" is not a request
                  : '⚠ Try: *pending* · *pending since 1 apr 25* · *pending 01-04-25 to 24-09-26*');
              continue;
            }
            // a broker only ever gets HIS report: any name he types is ignored
            await handleBrokerReport(msg, thisSock, who, ids, kind, sp.range, '');
            continue;
          }
          if (/^(sample|template|format|broker)$/i.test(T)) {
            await sendSamples(thisSock, msg, who);
          } else if (/^(slip|latest|last|mine)$/i.test(T)) {
            await handleBrokerSlip(msg, thisSock, session, who, 0);
          } else if (/^(prev|previous|older|back)$/i.test(T)) {
            await handleBrokerSlip(msg, thisSock, session, who,
                                   (session.slipIdx || 0) + 1);
          } else if (/^(next|newer)$/i.test(T)) {
            await handleBrokerSlip(msg, thisSock, session, who,
                                   Math.max(0, (session.slipIdx || 0) - 1));
          } else if (/^slip\s+\d{3,}$/i.test(T)
                     && !/^slip\s+\d{1,2}[-/]/i.test(T)) {
            // digits only (and not the start of a date) -> a sauda number.
            // 3+ digits so the last few from the slip are enough.
            await handleBrokerSlipByNo(msg, thisSock, who, T.split(/\s+/)[1]);
          } else if (/^(slip|slips|show)\s+.+/i.test(T)) {
            // anything else after "slip" is treated as a date or a range
            const rest = T.replace(/^(slip|slips|show)\s+/i, '');
            // parseDateRequest returns [from, to] or null
            const dr = parseDateRequest(rest);
            if (dr) {
              const label = dr[0] === dr[1] ? fmtD(dr[0])
                : `${fmtD(dr[0])} to ${fmtD(dr[1])}`;
              await handleBrokerSlipByDate(msg, thisSock, session, who,
                                           dr[0], dr[1], label);
            } else {
              await reply(thisSock, msg, '⚠ Try: *slip 08-09-26*');
            }
          } else if (/\bmenu\b/i.test(T)) {
            _menuFlow.delete(chatId);                 // "menu please" -> the menu
            await sendMenu(thisSock, msg, who);
          } else {
            await audit('broker_denied', who, chatId, { text: T.slice(0, 80) });
            await reply(thisSock, msg, '👉 Type *MENU* and send it here.');
          }
          continue;
        }

        // ---- MASTER BROKER: requests for ANY SAP broker, confirmed first ----
        if (role === 'master_broker') {
          const qk = quotedPollKind(msg) === 'confirm' ? quotedRequestKey(msg) : null;
          if (qk) {
            const tt = T.trim();
            if (new RegExp(`^${_YES}[.!]*$`, 'i').test(tt)) {
              await handleMasterConfirm(msg, thisSock, who, qk, 'accept');
              continue;
            }
            if (new RegExp(`^${_NO}\\b`, 'i').test(tt)) {
              await handleMasterConfirm(msg, thisSock, who, qk, 'deny');
              continue;
            }
          }
          if (looksLikeSauda(T)) {
            await handleNewRequest(msg, thisSock, who, ids, T);
          } else if (/^(sample|template|format)$/i.test(T.trim())) {
            await sendSamples(thisSock, msg, who);
          } else if (/^(ok|okay|yes|no)$/i.test(T.trim())) {
            await reply(thisSock, msg, '👆 Tap ✅ OK or ❌ NO on the confirm card.');
          } else {
            await reply(thisSock, msg, helpFor('master_broker'));
          }
          continue;
        }

        // ---- VIEWER: sees everything, decides nothing ----
        if (role === 'viewer') {
          const Tv = T.trim().replace(/^[*_~\s]+|[*_~\s.!?]+$/g, '');
          const vr = Tv.match(/^(pending(?:\s*po'?s?)?|pendings|arrivals?|mr(?:\s*report)?)\b[\s:,-]*(.*)$/i);
          if (/^report\b/i.test(T) || session.state === 'ASK_DATE') {
            await handleReportFlow(msg, thisSock, session, who, T, false);
          } else if (/^(ok|okay|yes)$/i.test(T) && _awaitingSend.has(chatId)) {
            await reply(thisSock, msg, '⚠ Only the Head can send reports.');
          } else if (/^(requests?|list|today)$/i.test(Tv)) {
            await handleRequestList(msg, thisSock, false);
          } else if (/^(all|all pending|pending all|show all|open|pending|waiting)$/i.test(Tv)) {
            await handleAllOpen(msg, thisSock, false);
          } else if (vr) {
            const kind = /^arriv/i.test(vr[1]) ? 'arrival' : (/^mr/i.test(vr[1]) ? 'mr' : 'pending');
            const sp = splitNameAndDates(vr[2] || '');
            if (kind === 'mr' && !sp.name) {
              await handleMrAll(msg, thisSock, who, ids, sp.range || null);   // all brokers
            } else if (!sp.name) {
              await reply(thisSock, msg, `👉 Add the broker: *${kind} uttam* · *${kind} uttam last 10 days*`);
            } else {
              await handleBrokerReport(msg, thisSock, who, ids, kind, sp.range, sp.name);
            }
          } else if (/^slip\s+\d+$/i.test(Tv)) {
            await handleSlipCmd(msg, thisSock, Tv.split(/\s+/)[1]);
          } else if (/^sauda\s+\d{3,}$/i.test(Tv)) {
            await handleSaudaFind(msg, thisSock, Tv.split(/\s+/)[1]);
          } else if (who.support && /^(sample|template|format|sauda\s*format)$/i.test(Tv)) {
            await reply(thisSock, msg, BROKER_TEMPLATE);   // Support: the format brokers get now
          } else if (/\bmenu\b/i.test(Tv)) {
            _menuFlow.delete(chatId);                 // "menu please" -> the menu
            await sendMenu(thisSock, msg, who);
          } else {
            await reply(thisSock, msg, '👉 Type *MENU* and send it here.');
          }
          continue;
        }

        // ---- HEAD: everything ----
        if (isAdmin(chatId)) {
          const adminReply = await handleAdminCommand(T, thisSock, msg);
          if (adminReply) continue;
        }
        // a pending "which date?" never swallows a request command
        const isReqCmd = looksLikeSauda(T) || !!quotedRequestKey(msg);
        if (session.state === 'ASK_DATE' && isReqCmd) session.state = 'IDLE';
        if (/^report\b/i.test(T) || session.state === 'ASK_DATE') {
          await handleReportFlow(msg, thisSock, session, who, T, true);
          continue;
        }
        if (/^contacts?\s+check$/i.test(T)) {
          await handleContactsCheck(msg, thisSock);
          continue;
        }
        if (/^schedule\s+status$/i.test(T)) {
          await handleScheduleStatus(msg, thisSock);
          continue;
        }
        if (/^schedule\s+test$/i.test(T)) {
          await handleScheduleTest(msg, thisSock, who);
          continue;
        }
        if (/^send$/i.test(T)) {
          await handleSendCmd(msg, thisSock, who);
          continue;
        }
        // ---- requests: decided by TAPPING the card. A swipe-reply
        // "ok" / "no <reason>" on the card is the only typed backup; typed
        // numbers are not used any more.
        const rk = quotedPollKind(msg) === 'confirm' ? null : quotedRequestKey(msg);
        if (rk) {
          const tt = T.trim();
          const bareYes = new RegExp(`^${_YES}[.!]*$`, 'i').test(tt);
          const noM = tt.match(new RegExp(`^${_NO}\\b[.!,:\\-]*\\s*(.*)$`, 'i'));
          const casual = /^no\s+(problem|issue|tension|worries)/i.test(tt);
          if ((bareYes || noM) && !casual) {
            await handleDecision(msg, thisSock, who, bareYes
              ? { action: 'accept', key: rk }
              : { action: 'deny', key: rk, reason: (noM[1] || '').slice(0, 80) });
            continue;
          }
        }
        // ---- "all": every request still waiting for an answer (within 24 h)
        if (/^(all|all pending|pending all|show all|open)$/i.test(T.trim())) {
          await handleAllOpen(msg, thisSock, true, who);
          continue;
        }
        // ---- any broker's SAP report: "pending ram" / "arrival panna 1 sep to 24 sep"
        const hr_ = T.trim().replace(/^[*_~\s]+|[*_~\s.!?]+$/g, '')
          .match(/^(pending(?:\s*po'?s?)?|pendings|arrivals?|mr(?:\s*report)?)\b[\s:,-]*(.*)$/i);
        if (hr_ && (hr_[2] || '').trim()) {
          const kind = /^arriv/i.test(hr_[1]) ? 'arrival' : (/^mr/i.test(hr_[1]) ? 'mr' : 'pending');
          const sp = splitNameAndDates(hr_[2]);
          if (kind === 'mr' && !sp.name && sp.dated) {
            await handleMrAll(msg, thisSock, who, ids, sp.range);   // all brokers
            continue;
          }
          if (!sp.name && !sp.dated) {
            // "pending report" / "arrival please": for a Head a name is needed
            await reply(thisSock, msg, `👉 Add the broker: *${kind} uttam* · *${kind} uttam last 10 days*`);
            continue;
          }
          if (!sp.name) {
            await reply(thisSock, msg, `👉 Add the broker: *${kind} uttam* · *${kind} uttam 1 sep to 24 sep*`);
            continue;
          }
          await handleBrokerReport(msg, thisSock, who, ids, kind, sp.range, sp.name);
          continue;
        }
        if (/^arrivals?$/i.test(T.trim().replace(/^[*_~\s]+|[*_~\s.!?]+$/g, ''))) {
          await reply(thisSock, msg, '👉 Add the broker: *arrival uttam* · *arrival uttam last 10 days*');
          continue;
        }
        {
          // Head: "mr" / "mr today" / "mr 07-10-26" (no broker) -> ALL brokers
          const ma = T.trim().replace(/^[*_~\s]+|[*_~\s.!?]+$/g, '').match(/^mr(?:\s*report)?\b[\s:,-]*(.*)$/i);
          if (ma) {
            const sp = splitNameAndDates(ma[1] || '');
            if (!sp.name) {
              await handleMrAll(msg, thisSock, who, ids, sp.range || null);
              continue;
            }
          }
        }
        if (/^(pending|pend)$/i.test(T)) {
          await handleRequestList(msg, thisSock, true, false, who);
          continue;
        }
        if (/^(requests?|list)$/i.test(T)) {
          await handleRequestList(msg, thisSock, false, false, who);
          continue;
        }
        if (/^(ok|okay|yes)$/i.test(T)
            && session.state !== 'REVIEW' && _awaitingSend.has(chatId)) {
          // a bare OK is ambiguous while requests wait -- ask, never guess
          const pend = Object.values(reqLoad().items)
            .filter((r) => r.status === 'pending');
          if (pend.length) {
            await reply(thisSock, msg,
              '👆 Tap ✅ OK on the card for a request · *send* for the report');
            continue;
          }
          _awaitingSend.delete(chatId);
          await handleSendCmd(msg, thisSock, who);
          continue;
        }
        if (/^(sample|template|format)$/i.test(T)) {
          await sendSamples(thisSock, msg, who);
          continue;
        }
        if (/^slip\s+\d+$/i.test(T)) {
          await handleSlipCmd(msg, thisSock, T.split(/\s+/)[1]);
          continue;
        }
        // `sauda 6789` or the full number -- send that slip again
        if (/^sauda\s+\d{3,}$/i.test(T)) {
          await handleSaudaFind(msg, thisSock, T.split(/\s+/)[1]);
          continue;
        }
        // A message in the format from the Head = a request entered on
        // the broker's behalf; same numbering, same OK / NO.
        if (looksLikeSauda(T)) {
          await handleNewRequest(msg, thisSock, who, ids, T);
        } else if (/^(ok|okay|yes|no|confirm)$/i.test(T) || parseDecision(T)) {
          const pend = Object.values(reqLoad().items)
            .filter((r) => r.status === 'pending');
          await reply(thisSock, msg, pend.length
            ? '👆 Tap ✅ OK or ❌ NO on the card.'
            : 'ℹ Nothing pending.');
        } else {
          await reply(thisSock, msg, '👉 Type *MENU* and send it here.');
        }
      } catch (e) {
        console.error('[saudasetu]', e);
      }
    }
  });
}

// A 24/7 process must survive a stray async error. Log and continue; if
// something is truly fatal the connection.close handler + the Python
// supervisor still restart us. Without this, ONE unhandled promise
// rejection anywhere would take the whole bot down overnight.
// ---------------------------------------------------------- log hygiene --
// libsignal (inside Baileys) prints raw session objects with console.log --
// "Closing session: SessionEntry { ... }" followed by 20 lines of key
// buffers. It is routine key-ratchet housekeeping, not an error, and it
// buries the lines that actually matter in View Logs. Drop those, keep
// everything else.
const _rawLog = console.log;
console.log = (...args) => {
  const first = String(args[0] ?? '');
  if (/^Closing (open )?session|^SessionEntry|^Session closed|^Removing old closed session/.test(first)) return;
  // the multi-line object dump that follows is passed as an object arg
  if (args.length === 1 && typeof args[0] === 'object' && args[0]
      && args[0].constructor && args[0].constructor.name === 'SessionEntry') return;
  _rawLog(...args);
};

process.on('unhandledRejection', (reason) => {
  console.error('[saudasetu] unhandledRejection:',
    (reason && reason.stack) || reason);
});
process.on('uncaughtException', (err) => {
  console.error('[saudasetu] uncaughtException:', err && err.stack);
  // do NOT exit: a single bad message must not end the day
});

// ------------------------------------------------------------ 24 x 7 --
// Three layers keep the bot alive:
//   1. scheduleMain -- any failure to (re)connect is retried, forever,
//      with backoff. Before, one failed reconnect ended the bot silently.
//   2. the watchdog below -- a connection stuck half-open, a socket that
//      died without a close event, or runaway memory ends the process
//      cleanly so the SaudaSetu app starts a fresh one.
//   3. the heartbeat file -- the app restarts the bot if it stops being
//      written (a hung event loop cannot report itself).
let _connOpen = false;
let _lastOpenAt = Date.now();
let _qrAt = 0;
let _mainPending = false;
function scheduleMain(delay) {
  if (_mainPending) return;
  _mainPending = true;
  setTimeout(async () => {
    _mainPending = false;
    try {
      await main();
    } catch (e) {
      console.error(`[saudasetu] start failed: ${e && e.message}; retrying`);
      reconnectDelay = Math.min(reconnectDelay * 2, 60_000);
      scheduleMain(reconnectDelay);
    }
  }, delay);
}

const HEARTBEAT_FILE = path.resolve(__dirname2, '.heartbeat');
let _wsDeadChecks = 0;
function startWatchdog() {
  const beat = () => {
    try {
      fs.writeFileSync(HEARTBEAT_FILE, JSON.stringify({
        ts: Date.now(), open: _connOpen, qr: !!_qrAt,
        rss_mb: Math.round(process.memoryUsage().rss / 1048576) }));
    } catch { /* disk hiccup: next beat */ }
  };
  beat();
  setInterval(() => {
    beat();
    const now = Date.now();
    // waiting for a QR scan is a legitimate "not connected" state
    const waitingQr = _qrAt && now - _qrAt < 10 * 60_000;
    if (!_connOpen && !waitingQr && now - _lastOpenAt > 15 * 60_000) {
      console.error('[watchdog] not connected for 15 min -- restarting');
      process.exit(3);
    }
    // "open" but the socket underneath is gone: force the reconnect path
    try {
      const ws = sock && sock.ws;
      const dead = _connOpen && ws && ws.isOpen === false;
      _wsDeadChecks = dead ? _wsDeadChecks + 1 : 0;
      if (_wsDeadChecks >= 2) {
        console.error('[watchdog] socket dead while marked open -- reconnecting');
        _wsDeadChecks = 0;
        _connOpen = false;
        try { sock.end(new Error('watchdog')); } catch { process.exit(4); }
      }
    } catch { /* never let the watchdog itself throw */ }
    if (_connOpen) _lastOpenAt = now;
    if (process.memoryUsage().rss > 1500 * 1048576) {
      console.error('[watchdog] memory above 1.5 GB -- restarting clean');
      process.exit(5);
    }
  }, 60_000);
}

const isMain = process.argv[1] && import.meta.url.endsWith(
  process.argv[1].split(/[\\/]/).pop());
if (isMain) {
  startWatchdog();
  scheduleMain(0);
}
