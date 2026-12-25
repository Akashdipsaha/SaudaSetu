// session.js
// Per-user state machine for the WhatsApp OCR flow.
//
// One user can only be in one challan flow at a time. A session is keyed
// by the WhatsApp chat id (which is the user's phone number for DMs, or
// the group id for groups).
//
// States:
//   IDLE                       -- no challan in progress; bot waits for a photo
//   REVIEW                     -- user is looking at the extracted summary
//                                 and can pick a field number to edit or "ok"
//   AWAITING_BROKER_NAME       -- user has selected broker; waiting for typed name
//   AWAITING_CONSIGNER_NAME    -- ditto for consigner
//   AWAITING_MUKAM_NAME        -- ditto for mukam (asks which item first)
//   AWAITING_ITEM_INDEX        -- multi-item challan: waiting for "1"/"2"/etc.
//
// Each session holds:
//   state       : one of the strings above
//   summary     : the most recent summary object from the Python service
//   imagePath   : where the original image was saved (for export)
//   pendingItemIdx : index of the item being edited (when mukam edit involves
//                    a multi-item challan)
//   lastUpdated : ms since epoch -- old sessions are evicted after 30 min

import fs from 'node:fs';

// Ephemeral mode (default ON): when a session ends, delete the WhatsApp photo
// we saved to disk for it, so no challan images linger locally. Set
// EPHEMERAL_MODE=false in .env to keep them (e.g. for debugging).
function _ephemeralOn() {
  const v = (process.env.EPHEMERAL_MODE || 'true').trim().toLowerCase();
  return v === '1' || v === 'true' || v === 'yes' || v === 'on';
}

function _deleteSessionPhoto(s) {
  try {
    if (_ephemeralOn() && s && s.imagePath) {
      fs.rmSync(s.imagePath, { force: true });
    }
  } catch { /* ignore */ }
}

const SESSION_TTL_MS = 30 * 60 * 1000;            // 30 minutes idle = expire
const sessions = new Map();                       // chatId -> session object

let _lastSweep = 0;

export function getSession(chatId) {
  // Opportunistic sweep: at most once a minute, drop every session that
  // has gone stale -- not just the one asked for. Over months of uptime a
  // busy gate could otherwise accumulate thousands of one-off entries.
  const now = Date.now();
  if (now - _lastSweep > 60_000) {
    _lastSweep = now;
    for (const [id, ss] of sessions) {
      if (now - (ss.lastUpdated || 0) > SESSION_TTL_MS) {
        _deleteSessionPhoto(ss);
        sessions.delete(id);
      }
    }
  }
  let s = sessions.get(chatId);
  if (s && now - s.lastUpdated > SESSION_TTL_MS) {
    _deleteSessionPhoto(s);
    sessions.delete(chatId);
    s = undefined;
  }
  if (!s) {
    s = {
      state: 'IDLE',
      summary: null,
      imagePath: null,
      pendingItemIdx: null,
      lastUpdated: Date.now(),
    };
    sessions.set(chatId, s);
  }
  s.lastUpdated = Date.now();
  return s;
}

export function setState(chatId, patch) {
  const s = getSession(chatId);
  Object.assign(s, patch);
  s.lastUpdated = Date.now();
  return s;
}

export function clearSession(chatId) {
  _deleteSessionPhoto(sessions.get(chatId));
  sessions.delete(chatId);
}

// For diagnostics -- list how many active sessions we have.
export function activeSessionCount() {
  return sessions.size;
}
