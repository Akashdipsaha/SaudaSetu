// allowlist.js
// =============================================================================
// AUTHORISATION comes from ONE place: the "Users" sheet of
// Sauda_Contacts.xlsx, read by the local service. There is no
// allowed_numbers.txt any more -- a second file could drift out of step
// with the workbook, and on a gate PC that means either a locked-out
// operator or, worse, someone who still has access after being removed.
//
// HOW IT WORKS
// ------------
// The bot asks the service for the id list and keeps it in memory for a
// few seconds, so a normal message costs no HTTP round trip and an edit
// to the workbook takes effect within seconds without a restart.
//
// FAIL-CLOSED, WITH ONE DELIBERATE EXCEPTION
// ------------------------------------------
// If the service has NEVER answered, nobody is allowed -- an unreachable
// permission source must not open the gate. But if it answered before
// and is briefly unavailable (a restart, a slow moment), the LAST GOOD
// list is used rather than locking out every operator mid-shift; that
// window is bounded by STALE_MAX_MS and logged.
// =============================================================================

import fs from 'node:fs';
import path from 'node:path';
import { fileURLToPath } from 'node:url';
import axios from 'axios';

const __dirname = path.dirname(fileURLToPath(import.meta.url));
const SERVICE = (process.env.SAUDA_SERVICE_URL
  || 'http://127.0.0.1:5095').replace(/\/+$/, '');

const FRESH_MS = 8_000;             // re-ask at most this often
const STALE_MAX_MS = 30 * 60_000;   // how long a last-good list may serve

// A tiny on-disk copy of the last good list, so a bot restart while the
// service is still booting does not refuse the first messages. It is a
// CACHE, never an input the operator edits -- hence the dot-file name.
const CACHE_FILE = path.resolve(__dirname, '.allow_cache.json');

let _ids = null;          // Set<string> | null (null = never fetched)
let _fetchedAt = 0;
let _inflight = null;
let _warnedStale = false;

function _loadCache() {
  try {
    const j = JSON.parse(fs.readFileSync(CACHE_FILE, 'utf8'));
    if (Array.isArray(j.ids) && j.at) {
      _ids = new Set(j.ids);
      _fetchedAt = j.at;
      console.log(`[allowlist] ${_ids.size} id(s) from the local cache `
        + '(waiting for the service to confirm)');
    }
  } catch { /* no cache yet */ }
}
_loadCache();

function _saveCache() {
  try {
    fs.writeFileSync(CACHE_FILE,
      JSON.stringify({ at: _fetchedAt, ids: [..._ids] }));
  } catch { /* best effort */ }
}

/** Normalise a WhatsApp id or a sheet entry to one comparable key. */
export function normaliseId(raw) {
  if (!raw) return '';
  const s = String(raw)
    .replace(/[\u200b\u200c\u200d\u200e\u200f\u2060\ufeff\u00ad]/g, '')
    .replace(/\s+/g, '')
    .trim();
  if (!s) return '';
  const lid = s.match(/^(\d+)@lid$/i);
  if (lid) return `${lid[1]}@lid`;
  if (/@lid/i.test(s)) return '';          // mentions @lid but malformed
  const digits = s.split('@')[0].replace(/\D+/g, '');
  return digits.length >= 8 ? digits : '';
}

/** Ask the service for the list; refresh in the background when stale. */
async function _refresh(force = false) {
  const age = Date.now() - _fetchedAt;
  if (!force && _ids !== null && age < FRESH_MS) return;
  if (_inflight) return _inflight;
  _inflight = (async () => {
    try {
      const { data } = await axios.get(`${SERVICE}/contacts/allowed`,
        { timeout: 8000 });
      const next = new Set();
      for (const id of data.ids || []) {
        const n = normaliseId(id);
        if (n) next.add(n);
      }
      const changed = _ids === null || next.size !== _ids.size
        || [...next].some((x) => !_ids.has(x));
      _ids = next;
      _fetchedAt = Date.now();
      _warnedStale = false;
      _saveCache();
      if (changed) {
        console.log(`[allowlist] ${_ids.size} id(s) allowed `
          + `(from ${path.basename(data.file || 'Sauda_Contacts.xlsx')})`);
        if (_ids.size === 0) {
          console.log('[allowlist] WARNING: the Users sheet has no usable '
            + 'entries — the bot will refuse EVERY sender. Add a row with '
            + 'a phone number or an @lid and save the workbook.');
        }
      }
    } catch (e) {
      if (_ids === null) {
        console.log('[allowlist] cannot reach the service for permissions '
          + `(${e.message}) and there is no cached list — refusing all `
          + 'senders until it answers.');
      } else if (!_warnedStale) {
        _warnedStale = true;
        console.log('[allowlist] service unreachable '
          + `(${e.message}); using the last known list of ${_ids.size} `
          + 'id(s) for up to 30 minutes.');
      }
    } finally {
      _inflight = null;
    }
  })();
  return _inflight;
}

/** Warm the cache at startup so the first message is not delayed. */
export function primeAllowlist() {
  return _refresh(true);
}

/**
 * May this chatId use the bot?
 *
 * Synchronous by design (the message loop calls it on every message); it
 * answers from the in-memory list and kicks off a background refresh when
 * that list is stale.
 */
// The workbook is edited while the bot runs -- someone is added and
// messages immediately. isAllowed() below is SYNCHRONOUS: it kicks off a
// refresh but cannot wait for it, so a brand-new id was judged against
// the cached list and refused, and only worked from the SECOND message on
// ("it says not authorised the first time"). Before refusing anyone, ask
// the service once, for real. A hit still costs nothing.
export async function isAllowedNow(chatId) {
  if (isAllowed(chatId)) return true;
  const key = normaliseId(chatId);
  if (!key) return false;
  try {
    await _refresh(true);            // force: read the workbook again
  } catch {
    return false;
  }
  return isAllowed(chatId);
}

export function isAllowed(chatId) {
  _refresh().catch(() => {});
  if (_ids === null) return false;                 // never fetched -> deny
  if (Date.now() - _fetchedAt > STALE_MAX_MS) {
    console.log('[allowlist] the cached list is over 30 minutes old and '
      + 'the service is still unreachable — refusing until it recovers.');
    return false;
  }
  const key = normaliseId(chatId);
  if (!key) return false;
  if (_ids.has(key)) return true;
  // last-10-digit tolerance: WhatsApp sometimes presents a number with a
  // different country-code prefix than the sheet was written with.
  if (/^\d{10,}$/.test(key)) {
    const tail = key.slice(-10);
    for (const v of _ids) {
      if (/^\d{10,}$/.test(v) && v.slice(-10) === tail) return true;
    }
  }
  return false;
}

export function allowedCount() {
  return _ids === null ? 0 : _ids.size;
}

export function listAllowed() {
  return _ids === null ? [] : [..._ids];
}

/** Privacy-safe log form: never write a full number to the log. */
export function rejectionLogString(chatId) {
  const k = normaliseId(chatId) || String(chatId || '');
  return k.length > 4 ? `***${k.slice(-4)}` : '***';
}

/** `allow <id>` -> a row in the Users sheet of the workbook. */
export async function addToAllowlist(raw, label) {
  const id = normaliseId(raw);
  if (!id) {
    return { ok: false, already: false, id: String(raw || ''),
             error: 'not a valid @lid or phone number' };
  }
  try {
    const { data } = await axios.post(`${SERVICE}/contacts/allow`,
      { id, name: label || '' }, { timeout: 20000 });
    await _refresh(true);
    return data;
  } catch (e) {
    return { ok: false, already: false, id,
             error: `could not write to the workbook: ${e.message}` };
  }
}

/** `remove <id>` -> Active = N on that row (the row is kept). */
export async function removeFromAllowlist(raw) {
  const id = normaliseId(raw);
  if (!id) {
    return { ok: false, found: false, id: String(raw || ''),
             error: 'not a valid @lid or phone number' };
  }
  try {
    const { data } = await axios.post(`${SERVICE}/contacts/remove`,
      { id }, { timeout: 20000 });
    await _refresh(true);
    return data;
  } catch (e) {
    return { ok: false, found: false, id,
             error: `could not write to the workbook: ${e.message}` };
  }
}

/** Admins may run seen/list/allow/remove. Set ADMIN_IDS in .env. */
export function isAdmin(chatId) {
  const key = normaliseId(chatId);
  if (!key) return false;
  const raw = process.env.ADMIN_IDS || '';
  for (const part of raw.split(/[,;|\s]+/)) {
    const a = normaliseId(part);
    if (!a) continue;
    if (a === key) return true;
    if (/^\d{10,}$/.test(a) && /^\d{10,}$/.test(key)
        && a.slice(-10) === key.slice(-10)) return true;
  }
  return false;
}
