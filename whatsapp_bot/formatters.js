// SaudaSetu formatters: the draft review and the confirmation lines.
// No emojis on data rows -- ruled separators, like the sauda khatta review.

const SEP = '_____________________________________________';

export function buildDraftReview(s, warnings = []) {
  const L = [];
  L.push('🧾 *SAUDA — draft for your check*');
  L.push(SEP);
  const flag = s.broker_code ? (s.broker_ambiguous ? ' ❓' : '') : ' ⚠';
  L.push(`Broker      :  ${s.broker_name || s.broker_text || '—'}${flag}`);
  if (s.broker_code) L.push(`Code        :  ${s.broker_code}`);
  else L.push(`(written)   :  ${s.broker_text || '—'}`);
  L.push(`Sauda Date  :  ${s.date || '—'}  (today)`);
  if (s.broker_date && s.broker_date !== s.date) {
    L.push(`Broker's date: ${s.broker_date}`);
  }
  L.push(`Basis Price (as per SB TD5) :  Rs. ${s.price ?? '—'}`);
  const q = Number(s.qty_qtl || 0);
  L.push(`Quantity    :  ${s.qty_qtl ?? '—'} Qtl  (${(q / 10).toFixed(2)} MT)`);
  L.push(`Lorries     :  ${s.lorries ?? '—'}`);
  if (s.mukam || s.mukam_text) {
    L.push(`Mukam       :  ${s.mukam || s.mukam_text}`
      + (s.area_code ? `  (${s.area_code})` : '  ⚠ not in master'));
  }
  // Show the SAP material beside the grade. The broker writes "TD5"; SAP
  // knows it as J-SB7-TD5, because the material carries the area too.
  if (s.grade) {
    L.push(`Grade       :  ${s.grade}`
      + (s.material_code ? `  (${s.material_code})` : ''));
  }
  if (s.delivery_date) L.push(`Delivery    :  ${s.delivery_date}`);
  L.push(SEP);
  // Kept deliberately bare: the figures, then one action line. The only
  // thing that still interrupts is a broker the bot could not resolve --
  // OK is refused in that state, so saying nothing would leave the
  // operator typing OK into a dead end.
  if (!s.broker_code) {
    L.push('⚠ Broker not found in the SAP master — correct it with '
      + '`broker <name>` before OK.');
  } else if (s.broker_ambiguous) {
    L.push('❓ Two master names fit equally — check the broker, then OK.');
  }
  // The routine notes are gone from the draft, but a figure that looks
  // WRONG is a different matter: "4 Qtl in 400 lorries" pushed to SAP is
  // an expensive mistake, and OK is one word away. Only these few show,
  // so a normal draft stays clean.
  const SERIOUS = /swapped|too low|too high|in the future|before the sauda|negative|zero/i;
  for (const w of warnings || []) {
    if (SERIOUS.test(w)) L.push(`⚠ ${w}`);
  }
  L.push('👉 *OK* to create the sauda in SAP · *no* to discard');
  return L.join('\n');
}

export function buildCreated(s) {
  const q = Number(s.qty_qtl || 0);
  return [
    `✅ *Sauda created — ${s.sauda_no}*`,
    SEP,
    `Broker      :  ${s.broker_name}`,
    `Booked      :  ${s.created_at || s.date}`,
    `Basis Price (as per SB TD5) :  Rs. ${s.price}`,
    `Quantity    :  ${s.qty_qtl} Qtl (${(q / 10).toFixed(2)} MT)`,
    `Lorries     :  ${s.lorries}`,
    SEP,
    '📄 Slip attached — forward it to the broker.',
  ].join('\n');
}

export function buildEditConfirmation(label, oldV, newV) {
  return `✅ *${label}:* ${oldV ?? '—'} → *${newV}*`;
}
