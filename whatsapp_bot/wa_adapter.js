// ===========================================================================
// SaudaSetu -- WhatsApp transport on whatsapp-web.js
//
// The bot (bot.js) was written against a small, well-defined socket
// interface: sock.ev.on('connection.update' | 'messages.upsert'),
// sock.sendMessage(jid, content, opts), sock.onWhatsApp(), sock.user,
// sock.end(), poll votes as 'pollUpdateMessage' ... This module provides
// exactly that interface, backed by whatsapp-web.js -- the real WhatsApp
// Web running in a hidden Chrome. WhatsApp's own web code does the
// encryption, key changes and message re-sends.
//
// Addresses: whatsapp-web.js says "91xxx@c.us"; the bot (and the contacts
// sheet / service) say "91xxx@s.whatsapp.net". Converted both ways here.
// "@lid" addresses pass through unchanged. Message ids are the RAW ids
// (as before), so request cards, swipe-replies and polls.json keep working.
// ===========================================================================
import { EventEmitter } from 'events';
import fs from 'fs';
import path from 'path';
import crypto from 'crypto';
import { createRequire } from 'module';
import { fileURLToPath } from 'url';

const require = createRequire(import.meta.url);
const HERE = path.dirname(fileURLToPath(import.meta.url));

// the real library -- or a stand-in for the automated tests
function lib() {
  if (globalThis.__WWEB_MOCK) return globalThis.__WWEB_MOCK;
  patchLibrary();
  return require('whatsapp-web.js');
}

// ---------------------------------------------------- library fix ------
// WhatsApp Web (Sept 2026, 2.3000.10477+) broke EVERY photo / PDF send in
// whatsapp-web.js 1.34.7 with "Data passed to getter must include an id
// property (it's how we memoize) but got undefined": the uploaded file's
// own hidden id (__x_id) is copied over the new message's id. No fixed
// release exists yet, so the one-line fix is put into the library here,
// every start, BEFORE it is loaded -- it survives "npm install" and a
// rebuild, and does nothing once a fixed library is installed.
const PATCH_MARK = 'SAUDASETU-FIX-MEDIA-ID';
function patchLibrary() {
  try {
    const main = require.resolve('whatsapp-web.js');
    const file = path.join(path.dirname(main), 'src', 'util', 'Injected', 'Utils.js');
    const src = fs.readFileSync(file, 'utf8');
    if (src.includes(PATCH_MARK)) return;
    if (/delete\s+message\.__x_id/.test(src)) return;          // library already fixed
    const anchor = "        // Bot's won't reply if canonicalUrl is set (linking)";
    if (!src.includes(anchor)) {
      console.log('[wa] library fix: place not found (newer library?) -- skipped');
      return;
    }
    const fix = `        // ${PATCH_MARK}: the media model's hidden id must not replace\n`
      + '        // the message id (WhatsApp Web 2.3000.10477+)\n'
      + '        delete message.__x_id;\n'
      + '        message.id = newMsgKey;\n\n';
    fs.writeFileSync(file, src.replace(anchor, fix + anchor));
    console.log('[wa] library fix applied: photos / PDFs can be sent again');
  } catch (e) {
    console.log(`[wa] library fix not applied: ${e.message}`);
  }
}

// WhatsApp Web (Nov 2026) renamed an id's "_serialized" to "$1" in places
// (whatsapp-web.js 1.34.8 reads both) -- every id here is read through this.
export function serOf(x) {
  if (!x) return '';
  if (typeof x === 'string') return x;
  return String(x._serialized || x.$1 || (x.user && x.server ? `${x.user}@${x.server}` : '') || '');
}

// ---------------------------------------------------------------- jids ----
export function toBotJid(j) {
  const s = String(j || '').trim();
  if (!s) return '';
  if (s.endsWith('@c.us')) return s.slice(0, -5) + '@s.whatsapp.net';
  return s;
}
export function toWebJid(j) {
  const s = String(j || '').trim();
  if (s.endsWith('@s.whatsapp.net')) return s.slice(0, -15) + '@c.us';
  if (/^\d{8,15}$/.test(s)) return `${s}@c.us`;
  return s;
}
export function jidNormalizedUser(j) {
  const s = toBotJid(j);
  const m = s.match(/^([^:@]+)(?::\d+)?@(.+)$/);
  return m ? `${m[1]}@${m[2]}` : s;
}

// ---------------------------------------------- Baileys-shaped helpers ----
export const DisconnectReason = { loggedOut: 401, connectionClosed: 428,
  connectionReplaced: 440, restartRequired: 515 };
export const Browsers = { ubuntu: (n) => ['Ubuntu', 'Chrome', n || 'SaudaSetu'],
  windows: (n) => ['Windows', 'Chrome', n || 'SaudaSetu'] };
export async function fetchLatestBaileysVersion() {
  return { version: [2, 3000, 0], isLatest: true };      // WhatsApp Web picks its own
}
export async function useMultiFileAuthState() {
  // the login lives in .wwebjs_auth (LocalAuth); nothing to keep here
  return { state: { creds: { me: {} } }, saveCreds: () => {} };
}
// A vote arrives already readable from WhatsApp Web; the bot's decryption
// step just takes it over.
export function decryptPollVote(vote) {
  if (vote && vote.__plain) return { selectedOptions: vote.selectedOptions };
  throw new Error('not a WhatsApp Web vote');
}
export async function downloadMediaMessage(msg) {
  const w = msg && msg.__wweb;
  if (!w || typeof w.downloadMedia !== 'function') throw new Error('no media');
  const media = await w.downloadMedia();
  if (!media || !media.data) throw new Error('media not available');
  return Buffer.from(media.data, 'base64');
}

const _sha = (t) => crypto.createHash('sha256').update(Buffer.from(String(t))).digest();

// ---------------------------------------------------------- cards ------
// Every card (poll) the bot sends is filed by the bot under ONE id for its
// whole life (the id sendMessage returns). WhatsApp Web's own id for it is
// linked to that id as soon as it is known (returned, echoed, or on the
// first tap / swipe-reply, by the card's title in that person's chat).
// Kept on disk: taps and swipe-replies on old cards work after a restart.
const CARD_FILE = path.join(HERE, 'polls_options.json');
const _cards = new Map();                 // botId -> { values, name, to, at }
const _alias = new Map();                 // WhatsApp id -> botId
try {
  const raw = JSON.parse(fs.readFileSync(CARD_FILE, 'utf8'));
  const cards = raw && raw.cards ? raw.cards : raw;          // older file: cards only
  for (const [k, v] of Object.entries(cards || {})) if (v && v.values) _cards.set(k, v);
  for (const [k, v] of Object.entries((raw && raw.alias) || {})) _alias.set(k, v);
} catch { /* first run */ }
let _cardsDirty = false;
function _fileCard(botId, card) {
  _cards.set(botId, { ...card, at: card.at || Date.now() });
  while (_cards.size > 4000) _cards.delete(_cards.keys().next().value);
  _cardsDirty = true;
}
function _link(waId, botId) {
  if (!waId || !botId || waId === botId) return;
  _alias.set(waId, botId);
  while (_alias.size > 4000) _alias.delete(_alias.keys().next().value);
  _cardsDirty = true;
}
setInterval(() => {
  if (!_cardsDirty) return;
  _cardsDirty = false;
  try {
    const cut = Date.now() - 10 * 24 * 3600 * 1000;
    const cards = {};
    for (const [k, v] of _cards) if ((v.at || 0) > cut) cards[k] = v;
    const alias = {};
    for (const [k, v] of _alias) if (cards[v]) alias[k] = v;
    fs.writeFileSync(CARD_FILE + '.tmp', JSON.stringify({ cards, alias }));
    fs.renameSync(CARD_FILE + '.tmp', CARD_FILE);
  } catch (e) { console.log(`[wa] card list not saved: ${e.message}`); }
}, 10_000).unref();
// WhatsApp id (+ the card's title, + who it concerns) -> the bot's id
function _cardFor(waId, title, chats, names) {
  if (!waId) return '';
  if (_cards.has(waId)) return waId;
  if (_alias.has(waId)) return _alias.get(waId);
  const t = String(title || '');
  if (!t) {
    // WhatsApp sometimes sends a tap WITHOUT the card's title: take the
    // newest card sent to this chat that carries the option that was tapped
    const picked = (names || []).filter(Boolean);
    const set0 = new Set((chats || []).filter(Boolean));
    if (!picked.length || !set0.size) return '';
    const cut0 = Date.now() - 10 * 24 * 3600 * 1000;
    const linked0 = new Set(_alias.values());
    const c0 = [..._cards.entries()]
      .filter(([k, v]) => set0.has(v.to) && (v.at || 0) > cut0
        && picked.every((x) => (v.values || []).includes(x)))
      .sort((a, b) => (b[1].at || 0) - (a[1].at || 0));
    const hit0 = c0.find(([k]) => !linked0.has(k)) || c0[0];
    if (!hit0) return '';
    _link(waId, hit0[0]);
    return hit0[0];
  }
  const cut = Date.now() - 10 * 24 * 3600 * 1000;
  const linked = new Set(_alias.values());
  const cand = [..._cards.entries()].filter(([k, v]) => v.name === t && (v.at || 0) > cut)
    .sort((a, b) => (b[1].at || 0) - (a[1].at || 0));
  const set = new Set((chats || []).filter(Boolean));
  const hit = cand.find(([k, v]) => set.has(v.to) && !linked.has(k))
    || cand.find(([k, v]) => set.has(v.to))
    || cand.find(([k]) => !linked.has(k)) || cand[0];
  if (!hit) return '';
  _link(waId, hit[0]);
  return hit[0];
}

// time of the newest message handed to the bot (offline catch-up starts there)
const SEEN_FILE = path.join(HERE, '.last_seen');
let _lastSeenMs = 0;
try { _lastSeenMs = Number(fs.readFileSync(SEEN_FILE, 'utf8')) || 0; } catch { /* none yet */ }
function _lastSeen() { return _lastSeenMs; }
let _seenDirty = false;
function _seen(tsSec) {
  const ms = (Number(tsSec) || 0) * 1000;
  if (ms > _lastSeenMs) { _lastSeenMs = ms; _seenDirty = true; }
}
setInterval(() => {
  if (!_seenDirty) return;
  _seenDirty = false;
  try { fs.writeFileSync(SEEN_FILE, String(_lastSeenMs)); } catch { /* next time */ }
}, 15_000).unref();

// raw message id -> whatsapp-web.js serialized id (for quoting)
const _serial = new Map();
function _keepSerial(raw, ser) {
  if (!raw || !ser) return;
  _serial.set(raw, ser);
  while (_serial.size > 5000) _serial.delete(_serial.keys().next().value);
}

function _mimeOf(buf, fallback) {
  if (!buf || buf.length < 4) return fallback;
  if (buf[0] === 0x89 && buf[1] === 0x50) return 'image/png';
  if (buf[0] === 0xff && buf[1] === 0xd8) return 'image/jpeg';
  if (buf[0] === 0x25 && buf[1] === 0x50 && buf[2] === 0x44) return 'application/pdf';
  return fallback;
}

// longest wait for one send (a PDF upload on a slow line included)
const SEND_TIMEOUT_MS = 90_000;

// the single live client (a reconnect replaces it; never two browsers)
let _current = null;
// logged in but not ready: restarted twice by itself, then the user is told
const READY_WAIT_MS = Number(process.env.SAUDA_WA_READY_WAIT_MS) || 180_000;
const _stuck = { n: 0 };

export default function makeWASocket(opts = {}) {
  const W = lib();
  const ev = new EventEmitter();
  ev.setMaxListeners(50);
  const state = { open: false, ended: false };
  const ownSent = new Set();              // ids this socket sent (suppress echoes)
  const ownBodies = [];                   // [{chat, body, at}] -- echo check when no id came back
  const echoes = [];                      // own messages as WhatsApp Web shows them (real ids)
  const sock = {
    ev, user: null, authState: { creds: { me: {} } },
    ws: { get isOpen() { return state.open; } },
  };

  // a previous browser must be closed before a new one starts
  const prev = _current;
  _current = sock;
  const startAfter = prev && prev.__destroy ? prev.__destroy().catch(() => {}) : Promise.resolve();

  const headless = process.env.SAUDA_WA_HEADLESS !== '0';
  const exe = process.env.PUPPETEER_EXECUTABLE_PATH || process.env.CHROME_PATH || undefined;
  const client = new W.Client({
    authStrategy: new W.LocalAuth({ clientId: 'saudasetu',
      dataPath: path.join(HERE, '.wwebjs_auth') }),
    puppeteer: {
      headless,
      ...(exe ? { executablePath: exe } : {}),
      args: ['--no-sandbox', '--disable-setuid-sandbox', '--disable-dev-shm-usage',
             '--disable-gpu', '--no-first-run', '--no-default-browser-check',
             '--disable-extensions', '--disable-background-networking'],
    },
    authTimeoutMs: 120_000,
    qrMaxRetries: 0,                       // keep showing fresh QRs until scanned
    takeoverOnConflict: true,
    takeoverTimeoutMs: 10_000,
  });
  sock.__client = client;

  const close = (code, why) => {
    if (state.ended) return;
    state.ended = true;
    state.open = false;
    ev.emit('connection.update', { connection: 'close',
      lastDisconnect: { error: Object.assign(new Error(why || 'closed'),
        { output: { statusCode: code } }) } });
  };
  sock.__destroy = async () => {
    state.ended = true;
    state.open = false;
    try { await client.destroy(); } catch { /* already gone */ }
  };
  sock.end = (err) => {
    sock.__destroy().finally(() => {
      state.ended = false;                   // let close() emit once
      close(DisconnectReason.connectionClosed, err && err.message);
    });
  };
  sock.logout = async () => { try { await client.logout(); } catch { /* ignore */ } };

  // ---- connection lifecycle
  client.on('qr', (qr) => ev.emit('connection.update', { qr }));
  client.on('authenticated', () => {
    console.log('[wa] login accepted -- loading WhatsApp (can take 1-3 min)');
    // Logged in but never "ready" (seen when WhatsApp Web changes): restart
    // the browser once or twice by itself instead of staying silent forever.
    if (!state.readyTimer) {
      state.readyTimer = setTimeout(() => {
        state.readyTimer = null;
        if (state.open || state.ended || sock !== _current) return;
        _stuck.n += 1;
        if (_stuck.n <= 2) {
          console.log(`[wa] WhatsApp logged in but not ready after ${Math.round(READY_WAIT_MS / 60000)} min `
            + `-- restarting it (try ${_stuck.n} of 2)`);
          sock.end(new Error('not ready'));
        } else {
          console.log('[wa] ⚠ WhatsApp still not ready. Press "Re-link WhatsApp" in the SaudaSetu '
            + 'window and scan the QR again; if that does not help, tell IT (WhatsApp Web changed).');
        }
      }, READY_WAIT_MS);
    }
  });
  client.on('loading_screen', (pct, what) => {
    const p = Number(pct) || 0;
    if (p >= (state.lastPct || 0) + 25 || p === 100) {
      state.lastPct = p;
      console.log(`[wa] loading WhatsApp ${p}%${what ? ` (${what})` : ''}`);
    }
  });
  client.on('auth_failure', (m) => {
    console.error(`[wa] login refused: ${m}`);
    close(DisconnectReason.loggedOut, 'auth failure');
  });
  client.on('ready', async () => {
    if (state.readyTimer) { clearTimeout(state.readyTimer); state.readyTimer = null; }
    _stuck.n = 0;
    try {
      const wid = client.info && client.info.wid;
      const me = wid ? toBotJid(serOf(wid) || `${wid.user}@c.us`) : '';
      let lid = '';
      try {
        const r = await client.getContactLidAndPhone([toWebJid(me)]);
        if (r && r[0] && r[0].lid) lid = String(r[0].lid);
      } catch { /* older WhatsApp Web: no lid */ }
      sock.user = { id: me, lid, name: (client.info && client.info.pushname) || '' };
      sock.authState.creds.me = { id: me, lid };
    } catch { sock.user = sock.user || { id: '' }; }
    state.open = true;
    ev.emit('connection.update', { connection: 'open' });
    setTimeout(() => { _catchUp().catch((e) => console.log(`[wa] catch-up: ${e.message}`)); }, 4000);
    setTimeout(() => { _hookVotes(); }, 2000);
  });
  client.on('change_state', (s) => {
    const open = String(s || '').toUpperCase() === 'CONNECTED';
    if (!open && state.open) console.log(`[wa] state: ${s}`);
    if (open) state.open = true;
  });
  client.on('disconnected', (reason) => {
    console.log(`[wa] disconnected: ${reason}`);
    const r = String(reason || '').toUpperCase();
    close(r === 'LOGOUT' || r === 'UNPAIRED' || r === 'UNPAIRED_IDLE'
      ? DisconnectReason.loggedOut : DisconnectReason.connectionClosed, reason);
  });
  // health: a live page answers getState(); a dead browser does not
  const health = setInterval(async () => {
    if (state.ended || !state.open) return;
    try {
      const s = await Promise.race([client.getState(),
        new Promise((_, rej) => setTimeout(() => rej(new Error('timeout')), 20_000))]);
      state.open = String(s || '').toUpperCase() === 'CONNECTED';
    } catch { state.open = false; }
    if (state.open) _hookVotes();                // put back if WhatsApp Web reloaded
  }, 60_000);
  health.unref();

  // ---- incoming messages -> the bot's message shape
  async function idsOf(webJid) {
    const out = { pn: '', lid: '' };
    const j = String(webJid || '');
    if (j.endsWith('@lid')) out.lid = j; else if (j.endsWith('@c.us')) out.pn = toBotJid(j);
    try {
      const r = await client.getContactLidAndPhone([j]);
      const x = r && r[0];
      if (x) {
        if (x.lid && !out.lid) out.lid = String(x.lid);
        if (x.pn && !out.pn) out.pn = toBotJid(String(x.pn).includes('@') ? x.pn : `${x.pn}@c.us`);
      }
    } catch { /* not resolvable: keep what we have */ }
    return out;
  }

  async function shape(m) {
    const fromMe = !!m.fromMe;
    const chat = fromMe ? m.to : m.from;
    const remoteJid = toBotJid(chat);
    const rawId = (m.id && m.id.id) || '';
    _keepSerial(rawId, m.id && serOf(m.id));
    const ids = fromMe ? { pn: '', lid: '' } : await idsOf(chat);
    const alt = remoteJid.endsWith('@lid') ? ids.pn : ids.lid;
    const body = m.body || '';
    const message = {};
    let ctx = null;
    if (m.hasQuotedMsg) {
      ctx = { stanzaId: (m._data && m._data.quotedStanzaID) || '' };
      try {
        const q = await m.getQuotedMessage();
        if (q) {
          if (!ctx.stanzaId && q.id) ctx.stanzaId = q.id.id;
          ctx.quotedMessage = q.type === 'poll_creation'
            ? { pollCreationMessage: { name: q.pollName || q.body || '' },
                conversation: q.pollName || q.body || '' }
            : { conversation: q.body || '' };
        }
      } catch { /* the quoted message is not loaded: id is enough */ }
      // a swipe-reply to one of the bot's cards: point at the id the bot
      // filed that card under (request cards: "ok" / "no" by reply)
      if (ctx.stanzaId) {
        const q = ctx.quotedMessage || {};
        const title = q.pollCreationMessage ? q.pollCreationMessage.name : '';
        const mapped = _cardFor(ctx.stanzaId, title, [String(chat || ''), toWebJid(ids.pn), ids.lid]);
        if (mapped) ctx.stanzaId = mapped;
      }
    }
    switch (m.type) {
      case 'chat':
        if (ctx) message.extendedTextMessage = { text: body, contextInfo: ctx };
        else message.conversation = body;
        break;
      case 'image':
        message.imageMessage = { caption: body, mimetype: (m._data && m._data.mimetype) || 'image/jpeg',
          ...(ctx ? { contextInfo: ctx } : {}) };
        break;
      case 'document':
        message.documentMessage = { caption: body, fileName: (m._data && m._data.filename) || '',
          mimetype: (m._data && m._data.mimetype) || '' };
        break;
      case 'poll_creation':
        message.pollCreationMessage = { name: m.pollName || body };
        break;
      case 'video': message.videoMessage = { caption: body }; break;
      case 'audio': case 'ptt': message.audioMessage = {}; break;
      case 'sticker': message.stickerMessage = {}; break;
      case 'location': message.locationMessage = {}; break;
      case 'vcard': case 'multi_vcard': message.contactMessage = { displayName: body }; break;
      case 'reaction': message.reactionMessage = {}; break;
      case 'revoked': case 'protocol': case 'e2e_notification': case 'notification':
      case 'notification_template': case 'gp2': case 'call_log': case 'ciphertext':
        message.protocolMessage = {}; break;
      default:
        if (body) message.conversation = body;
        else message.protocolMessage = {};
    }
    return {
      key: { remoteJid, id: rawId, fromMe,
        ...(alt ? { remoteJidAlt: alt } : {}),
        ...(ids.pn ? { senderPn: ids.pn } : {}),
        ...(ids.lid ? { senderLid: ids.lid } : {}) },
      message,
      pushName: (m._data && m._data.notifyName) || '',
      messageTimestamp: Number(m.timestamp || 0),
      __wweb: m,
    };
  }

  // Messages that arrived while the bot was offline. WhatsApp Web shows
  // them as unread but does not raise an event for them; the old library
  // delivered them on reconnect. Fetch them, oldest first, as "append" --
  // the bot's own rule then decides (recent ones and same-day saudas).
  async function _catchUp() {
    if (sock !== _current || !state.open) return;
    const since = Math.max(_lastSeen(), Date.now() - 12 * 3600 * 1000);
    const chats = (await client.getChats()).filter((c) => c && !c.isGroup
      && Number(c.unreadCount) > 0 && !String(c.id && serOf(c.id)).includes('broadcast'))
      .slice(0, 40);
    let n = 0;
    for (const c of chats) {
      let list = [];
      try { list = await c.fetchMessages({ limit: Math.min(Number(c.unreadCount) || 1, 20) }); } catch { continue; }
      for (const m of list) {
        if (!m || m.fromMe || (Number(m.timestamp) || 0) * 1000 <= since) continue;
        try {
          const sh = await shape(m);
          _seen(sh.messageTimestamp);          // never handed over twice
          ev.emit('messages.upsert', { messages: [sh], type: 'append' });
          n++;
        } catch { /* skip one unreadable message */ }
      }
    }
    if (n) console.log(`[wa] ${n} message(s) received while offline handed over`);
  }

  function emitMsg(shaped) {
    if (!shaped.key.fromMe) _seen(shaped.messageTimestamp);
    const ageS = Date.now() / 1000 - (shaped.messageTimestamp || 0);
    ev.emit('messages.upsert', { messages: [shaped], type: ageS > 180 ? 'append' : 'notify' });
  }

  client.on('message', async (m) => {           // from others
    if (sock !== _current || m.fromMe) return;
    try { emitMsg(await shape(m)); } catch (e) { console.log(`[wa] message not read: ${e.message}`); }
  });
  client.on('message_create', (m) => {         // typed on the linked phone (self-chat)
    if (sock !== _current || !m.fromMe) return;
    try {
      echoes.push({ id: m.id && m.id.id, serial: m.id && serOf(m.id), type: m.type,
        text: m.type === 'poll_creation' ? (m.pollName || m.body || '') : (m.body || ''),
        to: String(m.to || ''), at: Date.now() });
      while (echoes.length > 300) echoes.shift();
    } catch { /* never block on bookkeeping */ }
    // the bot's own sends also come back here: wait until sendMessage has
    // returned and its id is known, then drop them
    setTimeout(async () => {
      const raw = m.id && m.id.id;
      if (raw && ownSent.has(raw)) return;
      const b = String(m.body || '');
      const now = Date.now();
      if (b && ownBodies.some((x) => now - x.at < 60_000 && x.body === b)) return;
      try { emitMsg(await shape(m)); } catch (e) { console.log(`[wa] own message not read: ${e.message}`); }
    }, 2000);
  });

  // ---- poll taps -> the bot's pollUpdateMessage
  // A tap reaches us by up to TWO roads: the library's 'vote_update' and a
  // second listener of our own on the same spot inside WhatsApp Web (see
  // _hookVotes). The library's road breaks silently on some WhatsApp Web
  // updates -- then a tap simply never arrived and the bot stayed quiet.
  // Whichever comes first is used; the copy is dropped.
  const _tapSeen = new Map();                      // tap key -> time
  function _jidStr(x) {
    if (!x) return '';
    if (typeof x === 'string') return x;
    return serOf(x);
  }
  async function _onVote({ parentId, title, voter, localIds, names, ts, road }) {
    const pid = String(parentId || '').includes('_') ? String(parentId).split('_').pop() : String(parentId || '');
    voter = _jidStr(voter);
    if (!pid || !voter) {
      console.log(`[wa] tap ignored (${road}): no card id or no voter`);
      return;
    }
    const ids0 = (localIds || []).map(Number).filter(Number.isInteger).sort((a, b) => a - b);
    const tk = `${pid}|${jidNormalizedUser(voter)}|${ids0.join(',')}|${ts || ''}`;
    const now = Date.now();
    for (const [k, t] of _tapSeen) if (now - t > 120_000) _tapSeen.delete(k);
    if (_tapSeen.has(tk)) return;                  // the other road already brought it
    _tapSeen.set(tk, now);
    const vIds = await idsOf(voter);
    const pidUse = _cardFor(pid, title, [voter, toWebJid(vIds.pn), vIds.lid], names) || pid;
    const known = _cards.get(pidUse);
    if (known && now - (known.at || 0) < 8000) await new Promise((r) => setTimeout(r, 1500));
    let picked = (names || []).filter((x) => x !== undefined && x !== null && x !== '');
    if (!picked.length && ids0.length && known && known.values) {
      picked = ids0.map((i) => known.values[i]).filter((x) => x !== undefined);
    }
    if (ids0.length && !picked.length) {
      console.log(`[wa] tap on an unknown card ${pid} from ${voter} -- option not readable`);
    } else {
      console.log(`[wa] tap from ${voter}: ${picked.length ? picked.join(' + ') : '(untick)'} [${road}]`);
    }
    const fromMe = !!(sock.user && jidNormalizedUser(voter) === jidNormalizedUser(sock.user.id));
    const ids = fromMe ? { pn: '', lid: '' } : vIds;
    const remoteJid = toBotJid(voter);
    const alt = remoteJid.endsWith('@lid') ? ids.pn : ids.lid;
    emitMsg({
      key: { remoteJid, fromMe,
        id: `VOTE-${pidUse}-${remoteJid}-${ts || now}`,
        ...(alt ? { remoteJidAlt: alt } : {}),
        ...(ids.pn ? { senderPn: ids.pn } : {}), ...(ids.lid ? { senderLid: ids.lid } : {}) },
      message: { pollUpdateMessage: { pollCreationMessageKey: { id: pidUse },
        vote: { __plain: true, selectedOptions: picked.map(_sha) } } },
      messageTimestamp: Math.floor((Number(ts) || now) / 1000),
    });
  }

  client.on('vote_update', async (v) => {
    if (sock !== _current) return;
    try {
      const pk = v.parentMsgKey || {};
      const sel = v.selectedOptions || [];
      await _onVote({
        parentId: pk.id || serOf(pk) || '',
        title: String((v.parentMessage && (v.parentMessage.pollName || v.parentMessage.body)) || ''),
        voter: v.voter,
        localIds: sel.map((o) => o && o.localId),
        names: sel.map((o) => o && o.name).filter(Boolean),
        ts: v.interractedAtTs, road: 'library' });
    } catch (e) { console.log(`[wa] tap not read: ${e.message}`); }
  });

  // our own listener inside WhatsApp Web. Installed after every start and
  // re-checked every minute (WhatsApp Web can reload itself and drop it).
  let _voteBridge = false;
  let _hookState = '';
  async function _hookVotes() {
    const page = client.pupPage;
    if (!page || state.ended) return;
    try {
      if (!_voteBridge) {
        try {
          await page.exposeFunction('__saudaSetuVote', (list) => {
            if (sock !== _current) return;
            for (const x of list || []) {
              _onVote({ parentId: x.parent, title: '', voter: x.voter, localIds: x.ids,
                names: [], ts: x.ts, road: 'direct' })
                .catch((e) => console.log(`[wa] tap not read: ${e.message}`));
            }
          });
        } catch (e) {
          if (!/already exists/i.test(String(e && e.message))) throw e;
        }
        _voteBridge = true;
      }
      const r = await page.evaluate(() => {
        if (window.__saudaSetuVoteHook) return 'ok';
        let mod;
        try { mod = window.require('WAWebAddonPollVoteTableMode'); } catch (e) { return 'module missing'; }
        const t = mod && mod.pollVoteTableMode;
        if (!t || typeof t.bulkUpsert !== 'function') return 'function missing';
        const orig = t.bulkUpsert;
        t.bulkUpsert = function (...args) {
          try {
            const out = [];
            for (const v of (args[0] || [])) {
              try {
                const s = v.author || v.from;
                const p = v.pollUpdateParentKey;
                let ids = [];
                try { ids = Array.from(new Uint8Array(v.selectedOptionLocalIds || [])); } catch (e) { ids = []; }
                out.push({
                  parent: p ? String(p.id || p._serialized || p.$1 || p) : '',
                  voter: s ? String(s._serialized || s.$1 || s) : '',
                  ids, ts: Number(v.senderTimestampMs || v.t || 0) });
              } catch (e) { /* one unreadable tap */ }
            }
            if (out.length && typeof window.__saudaSetuVote === 'function') window.__saudaSetuVote(out);
          } catch (e) { /* never block WhatsApp Web */ }
          return orig.apply(this, args);
        };
        window.__saudaSetuVoteHook = true;
        return 'ok';
      });
      if (r !== _hookState) {
        _hookState = r;
        console.log(r === 'ok' ? '[wa] tap listener ready'
          : `[wa] tap listener NOT available (${r}) -- taps rely on the library only; typed numbers still work`);
      }
    } catch (e) {
      if (_hookState !== 'error') console.log(`[wa] tap listener: ${e.message}`);
      _hookState = 'error';
    }
  }

  // ---- sending
  sock.sendMessage = async (jid, content = {}, o = {}) => {
    if (state.ended) throw new Error('WhatsApp connection closed');
    const to = toWebJid(jid);
    const options = {};
    const qid = o && o.quoted && o.quoted.key && o.quoted.key.id;
    if (qid && _serial.get(qid)) options.quotedMessageId = _serial.get(qid);
    let payload;
    let shapeOut;
    if (content.poll) {
      const values = content.poll.values || [];
      payload = new W.Poll(content.poll.name, values,
        { allowMultipleAnswers: (content.poll.selectableCount || 1) > 1 });
      shapeOut = { pollCreationMessage: { name: content.poll.name,
        options: values.map((v) => ({ optionName: v })) } };
    } else if (content.image || content.document) {
      const buf = Buffer.from(content.image || content.document);
      const mime = content.mimetype || _mimeOf(buf, content.image ? 'image/png' : 'application/octet-stream');
      const name = content.fileName || (content.image ? 'image.png' : 'document');
      payload = new W.MessageMedia(mime, buf.toString('base64'), name);
      if (content.caption) options.caption = content.caption;
      if (content.document) options.sendMediaAsDocument = true;
      shapeOut = content.document
        ? { documentMessage: { fileName: name, caption: content.caption || '' } }
        : { imageMessage: { caption: content.caption || '' } };
    } else if (typeof content.text === 'string') {
      payload = content.text;
      shapeOut = { conversation: content.text };
    } else {
      throw new Error('unsupported message content');
    }
    // wait until WhatsApp Web has really sent it -- then it hands back the
    // message with its id (without waiting it often came back empty,
    // especially in @lid chats, although the message HAD gone out)
    options.waitUntilMsgSent = true;
    const t0 = Date.now();
    const echo = content.poll ? content.poll.name : (content.caption || content.text || '');
    const localPoll = content.poll ? `CARD-${t0}-${Math.random().toString(36).slice(2, 8)}` : '';
    if (localPoll) _fileCard(localPoll, { values: content.poll.values || [],
      name: content.poll.name, to, at: t0 });
    if (echo) {
      ownBodies.push({ body: String(echo), at: t0 });
      while (ownBodies.length > 200) ownBodies.shift();
    }
    const kindTxt = content.poll ? 'card' : content.document ? 'file' : content.image ? 'photo' : 'text';
    let sent;
    let foundAfterError = '';
    try {
      sent = await _withTimeout(client.sendMessage(to, payload, options), SEND_TIMEOUT_MS);
    } catch (e) {
      // An error can come AFTER WhatsApp already sent it. Look in the chat
      // first: if it is there, it counts as sent -- never send twice.
      foundAfterError = await _inPage(to, content, t0) || await _findSent(to, content, t0);
      // a card (poll) WhatsApp is still processing shows up a few seconds
      // later: look again before calling it failed -- a card reported as
      // failed but actually delivered meant a second card / a text copy,
      // and a tap on the real one said "expired"
      for (let i = 0; !foundAfterError && content.poll && i < 5; i++) {
        await new Promise((r) => setTimeout(r, 2000));
        foundAfterError = await _inPage(to, content, t0) || await _findSent(to, content, t0);
      }
      if (!foundAfterError) {
        if (options.quotedMessageId && !e.__timeout) {   // the quoted message may be gone
          delete options.quotedMessageId;
          try {
            sent = await _withTimeout(client.sendMessage(to, payload, options), SEND_TIMEOUT_MS);
          } catch (e2) { if (localPoll) e2.__card = localPoll; throw e2; }
        } else { if (localPoll) e.__card = localPoll; throw e; }
      }
    }
    // From here on the message IS sent: never report a failure, or the bot
    // would send it again (that was the "same message 4 times").
    let raw = foundAfterError || _idOf(sent);
    if (!raw) raw = await _fromEcho(to, content, t0);
    if (!raw) {
      // Nothing came back and no echo: ask WhatsApp Web itself whether the
      // message exists. If it really does not, the send did NOT happen
      // (e.g. the chat could not be opened) -- say so, so the bot can try
      // the other address or a plain-text fallback instead of going quiet.
      let inPage = await _inPage(to, content, t0);
      for (let i = 0; inPage === null && content.poll && i < 5; i++) {   // a card can be late
        await new Promise((r) => setTimeout(r, 2000));
        inPage = await _inPage(to, content, t0);
      }
      if (inPage === null) {
        console.log(`[wa] ${kindTxt} to ${to} was NOT sent (WhatsApp Web has no such message)`);
        const err = new Error(`${kindTxt} not sent: WhatsApp Web did not create the message`);
        if (localPoll) err.__card = localPoll;   // kept: a late tap on it still finds its card
        throw err;
      }
      raw = inPage || await _findSent(to, content, t0);
    }
    if (localPoll) {
      // a card: the bot files it under ONE id for its whole life. When
      // WhatsApp's own id is known, taps on it are mapped to that id.
      if (raw) _link(raw, localPoll);
      raw = localPoll;
    } else if (!raw) {
      raw = `LOCAL-${t0}-${Math.random().toString(36).slice(2, 8)}`;
      console.log(`[wa] sent to ${to} (no message id from WhatsApp Web)`);
    }
    console.log(`[wa] ${kindTxt} sent to ${to} (${((Date.now() - t0) / 1000).toFixed(1)} s)`);
    ownSent.add(raw);
    if (ownSent.size > 3000) ownSent.delete(ownSent.values().next().value);
    if (sent && sent.id && serOf(sent.id)) _keepSerial(raw, serOf(sent.id));
    return { key: { remoteJid: toBotJid(to), id: raw, fromMe: true }, message: shapeOut };
  };

  // a send that never finishes must not hang the bot (and the reply) forever
  function _withTimeout(p, ms) {
    let t;
    return Promise.race([
      p.finally(() => clearTimeout(t)),
      new Promise((_, rej) => { t = setTimeout(() => rej(Object.assign(
        new Error(`no answer from WhatsApp Web in ${Math.round(ms / 1000)} s`), { __timeout: true })), ms); }),
    ]);
  }
  // The message just sent, looked up in WhatsApp Web's own message list.
  // Returns its id, null if it is certainly NOT there, '' if we cannot tell.
  async function _inPage(to, content, t0) {
    const page = client.pupPage;
    if (!page) return '';
    const kind = content.poll ? 'poll' : (content.image || content.document) ? 'media' : 'chat';
    const want = String(content.poll ? content.poll.name : (content.caption || content.text || ''));
    try {
      const taken = [...ownSent, ..._alias.keys()].slice(-400);
      const r = await _withTimeout(page.evaluate((to_, kind_, want_, t0s, taken_) => {
        const takenSet = new Set(taken_ || []);
        const C = window.require('WAWebCollections');
        const Msg = C && C.Msg;
        if (!Msg) return { ok: false };
        const arr = typeof Msg.getModelsArray === 'function' ? Msg.getModelsArray() : (Msg.models || []);
        const toUser = String(to_).split('@')[0];
        let best = null;
        for (let i = arr.length - 1; i >= 0; i--) {
          const m = arr[i];
          if (!m || !m.id || !m.id.fromMe) continue;
          if ((Number(m.t) || 0) < t0s - 20) continue;
          if (takenSet.has(String(m.id.id || ''))) continue;      // an earlier send of ours
          const type = String(m.type || '');
          let body = '';
          if (kind_ === 'poll') { if (type !== 'poll_creation') continue; body = m.pollName || ''; }
          else if (kind_ === 'media') { if (!['image', 'document', 'video'].includes(type)) continue; body = m.caption || ''; }
          else { if (type !== 'chat') continue; body = m.body || ''; }
          if (want_ && body !== want_) continue;
          const remote = m.id.remote ? String(m.id.remote._serialized || m.id.remote.$1 || m.id.remote) : '';
          const hit = { id: String(m.id.id || ''), serial: String(m.id._serialized || m.id.$1 || ''),
            same: remote === to_ || remote.split('@')[0] === toUser };
          if (hit.same) return { ok: true, hit };
          // another address of the same person (@lid vs number): only a
          // message made after this send started can be ours
          if (!best && (Number(m.t) || 0) >= t0s - 1) best = hit;
        }
        return { ok: true, hit: best };
      }, to, kind, want, Math.floor(t0 / 1000), taken), 15_000);
      if (!r || !r.ok) return '';
      if (!r.hit || !r.hit.id) return null;
      if (r.hit.serial) _keepSerial(r.hit.id, r.hit.serial);
      return r.hit.id;
    } catch { return ''; }
  }

  async function _fromEcho(to, content, t0) {
    const want = String(content.poll ? content.poll.name : (content.caption || content.text || ''));
    const kind = content.poll ? 'poll_creation' : (content.document ? 'document' : content.image ? 'image' : 'chat');
    for (let i = 0; i < (content.poll ? 10 : 25); i++) {   // up to 2 s (cards) / 5 s
      const hit = echoes.slice().reverse().find((e) => e.at >= t0 - 1000 && e.id
        && !ownSent.has(e.id) && (e.type === kind || (kind === 'chat' && !e.type))
        && (!want || e.text === want));
      if (hit) {
        if (hit.serial) _keepSerial(hit.id, hit.serial);
        return hit.id;
      }
      await new Promise((r) => setTimeout(r, 200));
    }
    return '';
  }

  function _idOf(m) {
    if (!m || !m.id) return '';
    if (typeof m.id === 'string') return m.id.split('_').pop();
    return m.id.id || (serOf(m.id) ? serOf(m.id).split('_').pop() : '');
  }
  // the message just sent, found in the chat (when no id came back)
  async function _findSent(to, content, t0) {
    try {
      const chat = await client.getChatById(to);
      const list = await chat.fetchMessages({ limit: 10, fromMe: true });
      const want = content.poll ? content.poll.name : (content.caption || content.text || '');
      const hit = (list || []).slice().reverse().find((m) => {
        if (!m || !m.fromMe) return false;
        if ((Number(m.timestamp) || 0) * 1000 < t0 - 15_000) return false;
        if (content.poll) return m.type === 'poll_creation' && (m.pollName || m.body) === want;
        if (content.image || content.document) return ['image', 'document'].includes(m.type)
          && (!want || m.body === want);
        return m.body === want;
      });
      if (hit && hit.id && serOf(hit.id)) _keepSerial(hit.id.id, serOf(hit.id));
      return hit ? _idOf(hit) : '';
    } catch { return ''; }
  }

  // ---- number lookup
  sock.onWhatsApp = async (digits) => {
    const d = String(digits || '').replace(/\D+/g, '');
    const r = await client.getNumberId(d);
    return r ? [{ exists: true, jid: toBotJid(serOf(r)) }] : [];
  };

  // ---- start (after the previous browser is gone)
  startAfter.then(() => {
    if (sock !== _current) return;              // superseded while waiting
    client.initialize().catch((e) => {
      console.error(`[wa] WhatsApp Web did not start: ${e.message}`);
      close(DisconnectReason.connectionClosed, e.message);
    });
  });
  return sock;
}

// close the browser with the process (no orphan Chrome)
let _closing = false;
async function _shutdown(code) {
  if (_closing) return;
  _closing = true;
  try { if (_current && _current.__destroy) await _current.__destroy(); } catch { /* ignore */ }
  process.exit(code);
}
process.once('SIGINT', () => _shutdown(0));
process.once('SIGTERM', () => _shutdown(0));
// process.exit() anywhere (watchdog restarts): kill Chrome synchronously
process.on('exit', () => {
  try {
    const b = _current && _current.__client && _current.__client.pupBrowser;
    const pr = b && typeof b.process === 'function' ? b.process() : null;
    if (pr && !pr.killed) pr.kill('SIGKILL');
  } catch { /* nothing left to close */ }
});
