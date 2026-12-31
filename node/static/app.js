// Read-only live page for one site. Talks only to this node's /api/v1.
const API = window.PNUT_API || '/api/v1';
const $ = id => document.getElementById(id);
const fmt = (v, d = 0) => v == null || Number.isNaN(v) ? '–' : Number(v).toLocaleString('en-US', { minimumFractionDigits: d, maximumFractionDigits: d });
const esc = s => String(s ?? '').replace(/[&<>"]/g, c => ({ '&': '&amp;', '<': '&lt;', '>': '&gt;', '"': '&quot;' }[c]));
const ago = s => s == null ? 'never' : s < 90 ? `${Math.round(s)}\u00a0s ago` : s < 5400 ? `${Math.round(s / 60)}\u00a0m ago` : `${(s / 3600).toFixed(1)}\u00a0h ago`;
const dur = s => { s = Math.round(s || 0); const h = Math.floor(s / 3600), m = Math.floor(s % 3600 / 60), x = s % 60; return h ? `${h}\u00a0h ${m}\u00a0m` : m ? `${m}\u00a0m ${x}\u00a0s` : `${x}\u00a0s`; };
// Optional hardware: only an explicit false means the unit was set up without it. A missing field or a
// failed link still means fitted, so lost and stale readings keep their own wording.
const lacks = part => S?.capabilities?.[part] === false;
const noRs = () => lacks('rs485'), noPanel = () => lacks('epaper');
// Monitoring-only installs (manual_ac explicitly false): sizing is practice until the node says a control is armed.
// With a protection state, manual_ac only says whether AC can be switched right now; practice follows protection.armed.
const monitorOnly = () => !S?.protection && lacks('manual_ac');
const practiceStop = () => S?.protection ? S.protection.armed !== true : monitorOnly() && S.shutdown?.armed?.nut !== true;
const practiceAc = () => S?.protection ? S.protection.armed !== true : monitorOnly() && S.shutdown?.armed?.ac !== true;
// The switch reads off while output is measured (AC) or watts flow (DC). Both facts are shown; neither one is taken as the state.
const acClash = () => S?.switches?.ac_conflict === true, dcClash = () => S?.switches?.dc_conflict === true;
const clashBox = text => `<div style="border-left:4px solid var(--warning);background:var(--surface-2);border-radius:4px;padding:8px 12px;margin-top:8px;font-size:13px">${text}</div>`;
// ---------- battery pack names: display only ----------
// The node's names stay the keys for history, charge, options and exports. A standalone setup names a pack by its
// bus address ('00', 'FF'); a full setup sends 'HOST', 'EB 0'. Addresses are hexadecimal; FF is the host battery.
const busAddr = v => { const s = String(v ?? '').trim(); return /^[0-9a-f]{2}$/i.test(s) ? parseInt(s, 16) : null; };
function busName(v) {
  const s = String(v ?? '').trim(), eb = /^EB (\d{1,3})$/i.exec(s);
  return /^host$/i.test(s) ? 255 : eb ? (+eb[1] < 255 ? +eb[1] : null) : busAddr(s);
}
// A pack is a status entry, or a name looked up in packs (history may hold names that aren't live any more).
const packOf = (p, packs) => p && typeof p === 'object' ? p : (packs || []).find(x => x?.name === p) || { name: p };
// Bus number: 255 = host, 0 and up = expansion, null = unknown. The address decides; only entries without one go by name.
function packBus(p, packs = S?.packs) { p = packOf(p, packs); return p.addr == null || p.addr === '' ? busName(p.name) : busAddr(p.addr); }
function packLabel(p, packs = S?.packs) {
  p = packOf(p, packs);
  const bus = packBus(p), name = String(p.name ?? '').trim();
  if (bus === 255) return 'HOST';
  // The main pack (FF) is always HOST, even with its own name in the config. Any other configured name is shown as
  // written; only a bare address is translated.
  const addr = String(p.addr ?? '').trim(), given = name && (addr ? name.toUpperCase() !== addr.toUpperCase() : busName(name) == null);
  return bus == null || given ? name || 'Pack' : 'EB ' + bus;
}
// HOST, then expansions by address, then unknown names in the order they came. Returns a copy.
function packSort(list, packs = S?.packs) {
  const rank = p => { const b = packBus(p, packs); return b === 255 ? -1 : b ?? 999; };
  return [...list].sort((a, b) => rank(a) - rank(b));
}
// name -> label for a list that may mix old and new names of one pack: the repeat also shows its stored name.
function packLabels(names, packs = S?.packs) {
  const all = names.map(n => packLabel(n, packs));
  return new Map(names.map((n, i) => [n, all[i] !== n && all.filter(x => x === all[i]).length > 1 ? `${all[i]} (${n})` : all[i]]));
}
const packFixed = label => label.replace(/^(HOST|EB \d+)(?= \(|$)/, m => m.replace(' ', '\u00a0'));   // "EB 0" stays on one line
function packPeaks(o) {
  const names = packSort(Object.keys(o || {})), labels = packLabels(names);
  return names.map(n => `${esc(packFixed(labels.get(n)))} ${o[n]}\u00a0mV`).join(', ');
}
// The unit's own Bluetooth reading for the same pack, by pack number (0-based), never by position. No match = no reading.
function packBle(p, bat = S?.battery) {
  const bus = packBus(p), h = bat?.ble_host || {};
  if (bus == null) return {};
  if (bus === 255) return { v: h.host_packet_voltage, soc: h.host_packet_electric_percentage };
  const hit = (bat?.ble_packs || []).filter(x => x?.charging_pack_num === bus);
  return hit.length === 1 ? { v: hit[0].charging_pack_voltage, soc: hit[0].charging_pack_battery } : {};
}
const kv = rows => rows.map(([k, v]) => `<span>${esc(k)}</span><span>${v}</span>`).join('');

// vcgencmd get_throttled reports active conditions in bits 0-3 and
// occurrences since boot in bits 16-19. Keep the original mask in Diagnostics.
function piFlagsOf(raw) {
  if (typeof raw !== 'string' || !/^0x[0-9a-f]{1,8}$/i.test(raw)) return null;
  const flags = Number(raw);
  const labels = ['undervoltage', 'CPU frequency cap', 'throttling', 'soft temperature limit'];
  const describe = mask => labels.filter((_, bit) => mask & (1 << bit)).join(', ');
  return { flags, active: describe(flags), earlier: describe((flags >>> 16) & ~flags), unknown: (flags & ~0x000f000f) >>> 0 };
}
function piPowerText(raw) {
  const known = piFlagsOf(raw);
  if (!known) return 'Power flags unavailable';
  const { flags, active, earlier, unknown } = known;
  if (!flags) return '✓ No power or thermal warnings';
  const lines = [];
  if (active) lines.push('Active at last reading · ' + active);
  else if (!unknown) lines.push('No active warnings');
  if (earlier) lines.push('Earlier this boot · ' + earlier);
  if (unknown) lines.push('Unrecognized flags · 0x' + unknown.toString(16));
  return lines.join('<br>');
}

let SPREAD = null, S = null, HIST = [], EVENTS = [], DAILY = [], CHG, range = 24, tab = 'overview';
const STEPS = ['Normal', 'On battery', 'Shutting down', 'AC off', 'Grid stable', 'AC on'];
const EVTXT = {
  node_start: 'Node started', node_stop: 'Node stopped', rs485_open: 'RS485 port opened', rs485_error: 'RS485 port error',
  rs485_silent: 'RS485 went silent', rs485_resumed: 'RS485 data back', ble_connected: 'Bluetooth connected',
  ble_connect_failed: 'Bluetooth connect failed', ble_stale: 'Bluetooth data stale', ble_resumed: 'Bluetooth data back',
  ble_empty_read: 'Bluetooth empty read', ble_error: 'Bluetooth error', grid_lost: 'Grid lost · on battery', grid_back: 'Grid back', spread_recovered: 'Cell spread settled',
  float_overdue: 'Float recharge overdue',
  ac_cut_ok: 'AC output off (confirmed)', ac_cut_failed: 'AC cut NOT confirmed', ac_restore_ok: 'AC output back on (confirmed)',
  ac_restore_failed: 'AC restore NOT confirmed', shutdown_reset: 'Shutdown sequence finished', ac_write: 'AC switch write sent',
  ac_write_error: 'AC command error · check the next switch reading', nut_error: 'NUT server error',
  control_refused: 'Control request refused', skip_cancelled: 'Shutdown skip cancelled',
  // round 3 (preview D approved 2026-12-21)
  ac_restore_dropped: 'AC restore called off', ac_cut_dropped: 'AC cut called off', ac_cycle_dropped: 'AC cycle called off',
  ac_write_refused: 'AC switch write held back', ac_write_expired: 'AC switch write expired', ac_cut_redecided: 'AC cut worked out again after arming',
  ac_job_force: 'Admin authorized power cycle while NUT unavailable', ac_job_nut_wait: 'Power cycle paused · NUT server down', shutdown_waiting_nut: 'Shutdown wait paused · NUT server down',
  ac_cycle_waiting_nut: 'AC cycle waiting · NUT server down', ac_cut_retry: 'AC cut: trying again', ac_restore_retry: 'AC restore: trying again',
  config_warning: 'Config warning', config_ignored: 'Config setting ignored', shutdown_state_lost: 'Saved state unreadable, kept aside',
  ac_job_save_failed: 'Power action state not saved', ac_job_telemetry_wait: 'Power cycle waiting for readings',
  ac_job_lost: 'Saved power action rejected', shutdown_save_failed: 'Shutdown state not saved', clock_step: 'Clock jumped',
  ble_partial_read: 'Bluetooth partial read', rs485_rejected: 'RS485 record rejected', nut_started: 'NUT server started', https_error: 'HTTPS server error',
};
// manual power actions from the dashboard (acjob.py)
const JOBRES = { ok: 'done', connect_failed: "not started: couldn't connect", off_failed: "AC didn't go off", on_failed: 'AC NOT BACK ON', error: 'stopped with an error' };
function jobName(e) {
  const what = e.action === 'on' ? 'Turn on' : `${e.mode === 'graceful' ? 'Graceful power' : 'Power'} cycle`;
  return e.type === 'ac_job_start' ? `${what} started` : `${what} ${JOBRES[e.result] || esc(e.result)}`;
}
// shutdown steps: unarmed ones read as "would" (the node works them out but sends nothing)
function sdName(e) {
  const w = e.armed === false ? 'Would ' : '';
  if (e.type === 'shutdown_stage') return w ? `Would tell ${esc(e.label || e.group)} to shut down` : `${esc(e.label || e.group)} told to shut down`;
  if (e.type === 'ac_cut') return w ? 'Would cut the AC output' : 'Cutting the AC output';
  if (e.type === 'ac_restore') return w ? 'Would turn the AC output back on' : 'Turning the AC output back on';
  return null;
}
// charging events read by kind: float (on grid, SoC-triggered), after_outage (the full recharge after any power loss),
// unknown (already charging when the node started); source 'other' = packs charging but this unit's own charger idle
const CHGTXT = { float: 'Float recharge', after_outage: 'Recharge after outage', unknown: 'Charging' };
function chgName(e) {
  const k = CHGTXT[e.kind] || 'Charging';
  const end = e.type === 'charge_end';
  return (end ? k + ' ended' : k + ' started') + (e.source === 'other' ? ' · not from its own charger' : '');
}
// event levels (user, 2026-12-15): fixed per type; each view picks which levels to show
const LEVELS = { error: 'Error', warning: 'Warning', info: 'Info', debug: 'Debug' };
const EVLEVEL = {
  rs485_error: 'error', rs485_silent: 'error', ble_error: 'error',
  grid_lost: 'warning', ble_stale: 'warning',
  grid_back: 'info', rs485_resumed: 'info', ble_resumed: 'info', spread_recovered: 'info',
  ac_restore_dropped: 'warning', ac_cut_dropped: 'warning', ac_cycle_dropped: 'warning', ac_write_refused: 'warning',
  ac_job_force: 'warning', ac_cut_redecided: 'warning', ac_job_telemetry_wait: 'warning', ac_job_nut_wait: 'warning', shutdown_waiting_nut: 'warning', ac_cycle_waiting_nut: 'warning',
  ac_cut_retry: 'error', ac_restore_retry: 'error', config_warning: 'warning', config_ignored: 'warning',
  ac_job_save_failed: 'error', shutdown_state_lost: 'error', ac_job_lost: 'error', shutdown_save_failed: 'error', https_error: 'error', ac_write_expired: 'warning',
  clock_step: 'warning', ble_partial_read: 'debug', rs485_rejected: 'debug', nut_started: 'debug',
  node_start: 'debug', node_stop: 'debug', rs485_open: 'debug', ble_connected: 'debug', ble_connect_failed: 'debug', ble_empty_read: 'debug',
};
// newest first; a node start with no stop before it means a crash or power loss, not a planned restart
function levelize(evs) {
  let next = null; // nearest older node_start/node_stop, filled walking from oldest to newest
  for (let i = evs.length - 1; i >= 0; i--) {
    const e = evs[i];
    e._unexpected = e.type === 'node_start' && next === 'node_start';
    if (e.type === 'node_start' || e.type === 'node_stop') next = e.type;
    e._lv = e._unexpected ? 'warning' : (e.type === 'spread_recovered' && !e.recovered) ? 'warning'
      : e.type === 'float_overdue' ? (e.level <= 60 ? 'error' : 'warning')
      : (e.type === 'shutdown_stage' || e.type === 'ac_cut') ? 'warning'
      : (e.type === 'ac_cut_failed' || e.type === 'ac_restore_failed' || e.type === 'ac_write_error' || e.type === 'nut_error') ? 'error'
      : (e.type === 'ac_write') ? 'debug'
      : (e.type === 'ac_job_end') ? (e.result === 'ok' ? 'info' : e.result === 'on_failed' || e.result === 'error' ? 'error' : 'warning')
      : (e.type === 'control_refused' || e.type === 'stage_skipped') ? 'warning'
      : (e.type === 'charge_start' || e.type === 'charge_end') ? (e.kind === 'float' || e.source === 'other' ? 'info' : 'debug')
      : (EVLEVEL[e.type] || 'info');
  }
  return evs;
}
const evName = e => e._unexpected ? 'Node restarted unexpectedly'
  : (e.type === 'ac_job_start' || e.type === 'ac_job_end') ? jobName(e)
  : e.type === 'stage_skipped' ? `${esc(e.label)} shutdown skipped this outage`
  : sdName(e) ? sdName(e)
  : (e.type === 'charge_start' || e.type === 'charge_end') ? chgName(e)
  : e.type === 'float_overdue' ? `Float recharge overdue · ${esc(e.soc)}\u00a0%` : (EVTXT[e.type] || esc(e.type));
const lvDot = l => `<i class="lvdot lv-${l}" title="${LEVELS[l]}"></i>`;
// People and NUT clients see a unit's short code. Its internal id stays in routes, history and event records.
const codeOf = u => u?.short_code || u?.id || '';
const unitCode = id => codeOf([S?.unit, ...(window.PNUT_UNITS?.list || window.PNUT_UNIT_LIST || [])].find(u => u?.id === id) || { id });
const unitCodes = ids => (ids || []).map(id => esc(unitCode(id))).join(' + ');
const nutIds = s => s?.links?.nut?.enabled === true && codeOf(s.unit) ? (s.thresholds?.groups || s.plan?.groups || []).map(g => `${codeOf(s.unit)}-${g.name}`) : [];
function lvGet(view) { try { const v = JSON.parse(localStorage.getItem('pnut.levels.' + view)); if (Array.isArray(v)) return v; } catch (e) { } return ['error', 'warning', 'info']; }
function lvChips(view, counts) {
  const sel = lvGet(view);
  return Object.keys(LEVELS).map(l => `<label class="lvchip${sel.includes(l) ? ' on' : ''}"><input type="checkbox" data-view="${view}" data-lv="${l}"${sel.includes(l) ? ' checked' : ''}>${lvDot(l)}${LEVELS[l]}${counts ? ` <span class="muted">${counts[l] || 0}</span>` : ''}</label>`).join('');
}
document.addEventListener('change', ev => {
  const t = ev.target; if (!t.dataset || !t.dataset.lv) return;
  const sel = new Set(lvGet(t.dataset.view)); t.checked ? sel.add(t.dataset.lv) : sel.delete(t.dataset.lv);
  localStorage.setItem('pnut.levels.' + t.dataset.view, JSON.stringify([...sel])); renderStatus();
});
// standard: cell voltages in V (3 decimals); differences between cells (spread) in mV
const cellV = mv => mv == null ? '–' : fmt(mv / 1000, 3) + '\u00a0V';
const lowCell = mv => noRs() && mv == null ? '' : ` · lowest cell ${cellV(mv)}`;   // no cell readings without RS485
function evDetail(e) {
  if (e.type === 'grid_back') return `after ${dur(e.seconds)} · lowest ${fmt(e.min_v, 2)}\u00a0V${lowCell(e.min_cell)}${e.spread_peak && !(noRs() && !Object.keys(e.spread_peak).length) ? ' · peak spread ' + packPeaks(e.spread_peak) : ''}`;
  if (e.type === 'spread_recovered') return `${e.recovered ? 'back to normal' : 'not back to normal'} ${dur(e.seconds)} after grid returned · peak ${packPeaks(e.peak)}`;
  if (e.type === 'grid_lost') return `battery ${fmt(e.batt_v, 2)}\u00a0V`;
  if (e.type === 'shutdown_stage' || e.type === 'ac_cut') return esc(e.why || '');
  if (e.type === 'ac_restore') return `after ${e.after === 'cut' ? 'our cut' : e.after === 'practice' ? 'a simulated cut' : 'the outage'} · grid steady ${e.grid_stable_min}\u00a0min`;
  if (e.type === 'ac_cut_ok' || e.type === 'ac_restore_ok') return `${e.tries} ${e.tries === 1 ? 'try' : 'tries'} · ${dur(e.seconds)}`;
  if (e.type === 'ac_cut_failed' || e.type === 'ac_restore_failed') return `AC switch still reads ${e.type === 'ac_cut_failed' ? 'ON' : 'OFF'} after ${e.tries} tries`;
  if (e.type === 'ac_write') return `${e.want ? 'on' : 'off'} · ${esc(e.reason || '')}`;
  if (e.type === 'ac_job_start' || e.type === 'ac_job_force') return `by ${esc(e.by)} · ${unitCodes(e.units)}${e.off_s ? ` · off ${e.off_s}\u00a0s` : ''}`;
  if (e.type === 'ac_job_end') return `by ${esc(e.by)} · ${unitCodes(e.units)}${e.detail ? ' · ' + esc(e.detail) : ''}`;
  if (e.type === 'stage_skipped') return `by ${esc(e.by)} · now shut down with ${esc(e.with)}`;
  if (e.type === 'skip_cancelled') return `${esc(e.label)} · by ${esc(e.by)}`;
  if (e.type === 'control_refused') return `${esc(e.why)} · from ${esc(e.from)}`;
  if (e.type === 'charge_start') return `at ${e.soc ?? '–'}\u00a0% reported${e.est != null ? ' · ' + fmt(e.est, 1) + '\u00a0% estimated' : ''}${lowCell(e.cell_min)} · charger ${e.charger_w ?? e.in_w ?? '–'}\u00a0W${e.out_w ? ` (in ${e.in_w}\u00a0W, load ${e.out_w}\u00a0W)` : ''}`;
  if (e.type === 'charge_end') return `after ${dur(e.seconds)} · ${e.start_soc ?? '–'} → ${e.soc ?? '–'}\u00a0% reported${e.grid === false ? ' · grid lost' : ''}`;
  if (e.type === 'float_overdue') return `on grid, not charging · should have started at ${e.start_pct}\u00a0%${lowCell(e.cell_min)}`;
  if (e.type === 'ble_connect_failed') return `${e.count} tries`;
  if (e.type === 'ble_connected' && e.after_failures) return `after ${e.after_failures} failed tries`;
  if (e.type === 'ac_write_refused' || e.type === 'ac_write_expired') return `${e.want ? 'on' : 'off'} · ${esc(e.reason || '')}`;
  if (e.type === 'ac_cut_retry' || e.type === 'ac_restore_retry') return `round ${e.round} · every 15\u00a0min until it works`;
  if (e.err) return esc(e.err).slice(0, 120);
  if (e.why) return esc(e.why).slice(0, 160);
  return '';
}

// ---------- charts (from the approved mockup) ----------
// Charts are drawn at the element's real pixel width with a fixed height, so text and
// lines keep their size on any screen; they redraw when their box changes width.
const chartRO = new ResizeObserver(es => es.forEach(e => {
  const el = e.target, w = Math.round(e.contentRect.width);
  if (el._draw && w && Math.abs(w - (el._w || 0)) > 2) el._draw();
}));
function chartBox(el, fn, args, minWidth = 240) {
  el._draw = () => fn(el, ...args); if (!el._obs) { chartRO.observe(el); el._obs = true; }
  return el._w = Math.max(minWidth, Math.round(el.clientWidth || 400));
}
function seriesValues(data) {
  return data.flatMap(s => s.v.concat(s.min || [], s.max || [])).filter(Number.isFinite);
}
function fitScale(data, span, minStep) {
  const values = seriesValues(data);
  if (!values.length) return {};
  let lo = Infinity, hi = -Infinity;
  for (const v of values) { lo = Math.min(lo, v); hi = Math.max(hi, v); }
  const pad = Math.max(0, span - (hi - lo)) / 2;
  return {lo: lo - pad, hiMin: hi + pad, minStep};
}
function voltageScale(data, full, kept = []) {
  const points = seriesValues(data);
  let low = Infinity, high = -Infinity;
  for (const v of points) { low = Math.min(low,v); high = Math.max(high,v); }
  // 45–57 V is the normal display envelope, never a control threshold.
  let lo = Math.min(45, Math.floor(low)), hi = Math.max(57, Math.ceil(high));
  for (const k of kept) {
    if (Number.isFinite(k?.lo?.v)) lo = Math.min(lo, Math.floor(k.lo.v));
    if (Number.isFinite(k?.hi?.v)) hi = Math.max(hi, Math.ceil(k.hi.v));
  }
  if (!full && points.length) {
    const pad = Math.max(.25, (high-low)*.03, (5-high+low)/2);
    const width = Math.min(hi-lo, Math.ceil(high-low+2*pad-1e-9));
    const left = Math.round((low+high-width)/2);
    lo = Math.max(lo, Math.min(left, Math.floor(low), hi-width));
    hi = Math.max(lo+width, Math.ceil(high));
  }
  const step = [1, 2, 3, 5, 10, 20].find(v => (hi-lo)/v <= 7) || Math.ceil((hi-lo)/7);
  return {lo, hiMin:hi, step, exact:true, tickDec:0};
}
function voltageCaption(el, kept) {
  if (!el) return;
  let low, high;
  for (const k of kept) {
    if (Number.isFinite(k?.lo?.v) && (!low || low.v > k.lo.v)) low = k.lo;
    if (Number.isFinite(k?.hi?.v) && (!high || high.v < k.hi.v)) high = k.hi;
  }
  const value = p => fmt(p.v, 2) + ' V (' + historyDay(historyTime(p.ts)) + ')';
  const note = 'Full range shows 45–57 V and widens for readings outside it. Auto shows at least 5 V.';
  el.textContent = low && high ? '30-day low ' + value(low) + ' · high ' + value(high) + '. ' + note : note;
}
function powerScale(data, full, extra = []) {
  let peak = full ? 3600 : 0;
  for (const v of seriesValues(data)) peak = Math.max(peak, v);
  const hiMin = [50,100,200,400,600,800,1200,1600,2400,3600,...extra].sort((a,b) => a - b).find(v => v >= peak) || Math.ceil(peak / 900) * 900;
  return {lo:0, hiMin, tickDec:0, step: hiMin === 50 ? 10 : hiMin <= 3600 ? hiMin / 4 : 900};
}
// Peak markers: a load dot fits inside the open grid diamond, so both show at the same point.
function peakShape(kind, x, y) {
  return kind === 'grid'
    ? `<path class="peak-grid" d="M${x} ${y - 9}l9 9l-9 9l-9 -9z" fill="var(--card)" stroke="var(--series-2)" stroke-width="2" stroke-linejoin="round"/>`
    : `<circle class="peak-load" cx="${x}" cy="${y}" r="4.75" fill="var(--series-1)" stroke="var(--card)" stroke-width="1"/>`;
}
function historyPeak(rows, key, stampKey) {
  let peak = null;
  for (const r of rows) {
    const w = r[key]?.[2];
    if (Number.isFinite(w) && (!peak || w > peak.w)) peak = {w, r};
  }
  if (!peak) return null;
  const t = historyTime(peak.r[stampKey]), exact = Number.isFinite(t);
  // A grouped row without its peak minute only tells us which window held the peak.
  return {...peak, prefix: !exact && peak.r.step > 1 ? 'in window from' : 'on', when: historyStamp(exact ? t : peak.r.t)};
}
// Overview history charts share one crosshair.
const linkedPoint = i => document.querySelectorAll('#chV svg,#chW svg,#chC svg,#chEst svg,#chPi svg').forEach(svg => svg.showPoint?.(i));
function lineChart(el, data, o) {
  const W = chartBox(el, lineChart, [data, o], o.minWidth), H = o.h || 170, L = 46, R = 10, T = o.padT ?? 8, B = o.padB ?? 20;
  const xs = Math.max(2, data[0].v.length);
  const vals = seriesValues(data);
  if (!vals.length) {
    const message = o.linked && histFailed ? 'History is unavailable right now' :
      o.linked && histHours == null ? 'Loading history…' : 'No readings in this range';
    el.innerHTML = `<div class="muted" style="height:150px;display:flex;align-items:center;justify-content:center">${message}</div>`;
    return;
  }
  if (o.ref != null && !o.zoom) vals.push(o.ref);
  // round axis steps (1, 2, 2.5, 5 x 10^n), so no two labels round to the same value
  let lo = o.lo ?? Infinity, hi = o.hiMin ?? -Infinity;
  for (const v of vals) { lo = Math.min(lo, v); hi = Math.max(hi, v); }
  if (hi - lo < (o.minStep || 1e-9)) hi = lo + (o.minStep || Math.max(Math.abs(hi) * 0.002, 0.001));
  const raw = (hi - lo) / 4, mag = 10 ** Math.floor(Math.log10(raw));
  let step = o.step ?? [1, 2, 2.5, 5, 10].map(m => m * mag).find(st => st >= raw);
  if (o.minStep) step = Math.max(step, o.minStep);
  if (!o.exact) {
    lo = Math.floor(lo / step + 1e-9) * step;
    hi = Math.ceil(hi / step) * step;
  }
  if (hi <= lo) hi = lo + step;
  const tickDec = o.tickDec ?? Math.max(0, -Math.floor(Math.log10(step) + 1e-9) + (step / mag % 1 ? 1 : 0));
  const X = i => L + (W - L - R) * i / (xs - 1), Y = v => T + (H - T - B) * (1 - (v - lo) / (hi - lo));
  let s = `<svg viewBox="0 0 ${W} ${H}" width="${W}" height="${H}">`;
  const firstTick = o.exact && (hi-lo) % step ? Math.ceil(lo / step) * step : lo;
  for (let v = firstTick; v <= hi + (o.exact ? 1e-9 : step / 2); v += step) {
    const y = Y(v);
    s += `<line x1="${L}" x2="${W - R}" y1="${y}" y2="${y}" stroke="var(--grid)"/><text x="${L - (o.yGap ?? 6)}" y="${y + 4}" text-anchor="end" font-size="11" fill="var(--ink-2)">${fmt(v, tickDec)}</text>`;
  }
  (o.bands || []).forEach(([a, b]) => {
    const x = Math.min(W - R - 2, X(a));
    s += `<rect x="${x}" y="${T}" width="${Math.max(2, Math.min(W - R, X(b)) - x)}" height="${H - T - B}" fill="var(--band)"/>`;
  });
  let lastLabelY = -Infinity;
  for (const {value, label} of o.guides || []) {
    if (!Number.isFinite(value) || value < lo || value > hi) continue;
    const y = Y(value);
    s += `<line class="guide" x1="${L}" x2="${W-R}" y1="${y}" y2="${y}" stroke="var(--ink-2)" stroke-dasharray="4 3"><title>${esc(label)}</title></line>`;
    const by = y < T + 15 ? y + 13 : y - 4;
    const right = by - lastLabelY < 15;
    lastLabelY = by;
    s += `<text class="reflabel" text-anchor="${right ? 'end' : 'start'}" x="${right ? W-R-4 : L+4}" y="${by}">${esc(label)}</text>`;
  }
  const inScale = o.ref != null && o.ref >= lo && o.ref <= hi;
  if (inScale) s += `<line x1="${L}" x2="${W - R}" y1="${Y(o.ref)}" y2="${Y(o.ref)}" stroke="${o.refColor || 'var(--critical)'}" stroke-dasharray="4 3" stroke-width="1.5"/>`;
  let refText = '';
  if (o.ref != null && o.refLabel) {
    const below = o.ref < lo;
    const text = inScale ? o.refLabel : (below ? '▼ ' : '▲ ') + o.refLabel + (below ? ' below view' : ' above view');
    const y = !inScale ? (below ? H - B - 5 : T + 13) :
      Y(o.ref) + (Y(o.ref) < T + 20 || (Y(o.ref) < H - B - 20 && vals.some(v => v > o.ref && Y(o.ref) - Y(v) < 20)) ? 15 : -6);
    const right = o.lowIndex != null && o.lowIndex < xs / 2;
    refText = `<text class="reflabel" text-anchor="${right ? 'end' : 'start'}" x="${right ? W - R - 4 : L + 4}" y="${y}">${esc(text)}</text>`;
  }
  (typeof o.xlabels === 'function' ? o.xlabels(W) : o.xlabels || []).forEach(([i, t]) => s += `<text x="${X(i)}" y="${H - 5}" text-anchor="${i === 0 ? 'start' : i >= xs - 1 ? 'end' : 'middle'}" font-size="11" fill="var(--ink-2)">${t}</text>`);
  // A single path per series keeps even an isolated min/max visible on small screens.
  for (const d of data) {
    if (!d.min || !d.max) continue;
    let bars = '';
    d.min.forEach((v, i) => {
      const top = d.max[i];
      if (Number.isFinite(v) && Number.isFinite(top) && top > v)
        bars += `M${X(i).toFixed(2)} ${Y(v).toFixed(2)}V${Y(top).toFixed(2)}`;
    });
    if (bars) s += `<path class="extrema" d="${bars}" stroke="${d.color}" stroke-width="2" fill="none"/>`;
  }
  data.forEach(d => {
    if (d.peak) { d.v.forEach((v, i) => { if (v != null) s += peakShape(d.peak, X(i), Y(v)); }); return; }
    if (d.dots) { d.v.forEach((v, i) => { if (v != null) s += d.ring ? `<circle cx="${X(i)}" cy="${Y(v)}" r="5" fill="var(--card)" stroke="${d.color}" stroke-width="2.5"/>` : `<circle cx="${X(i)}" cy="${Y(v)}" r="4.5" fill="${d.color}" stroke="var(--card)" stroke-width="2"/>`; }); return; }
    if (d.marks) d.v.forEach((v, i) => { if (v != null) s += `<circle cx="${X(i)}" cy="${Y(v)}" r="3" fill="${d.color}"/>`; });
    let seg = [], segs = [];
    // bridge short runs of missing points (e.g. the minute a node restart leaves without
    // Bluetooth values); break the line only for longer gaps
    const bridge = o.bridge ?? 5; let miss = 0;
    d.v.forEach((v, i) => { if (v == null) { miss++; if (miss > bridge && seg.length) { segs.push(seg); seg = []; } } else { seg.push(X(i) + ',' + Y(v)); miss = 0; } });
    if (seg.length) segs.push(seg);
    segs.forEach(p => s += p.length > 1 ? `<polyline fill="none" stroke="${d.color}" stroke-width="${d.w || 2}" opacity="${d.op || 1}" stroke-linejoin="round" points="${p.join(' ')}"/>` : `<circle cx="${p[0].split(',')[0]}" cy="${p[0].split(',')[1]}" r="2" fill="${d.color}"/>`);
  });
  s += refText + `<line class="xh" y1="${T}" y2="${H - B}" stroke="var(--axis)" visibility="hidden"/></svg><div class="tip"></div>`;
  el.innerHTML = s;
  const svg = el.querySelector('svg'), tip = el.querySelector('.tip'), cross = el.querySelector('.xh');
  svg.showPoint = (i, measuredWidth) => {
    if (i == null) { tip.style.display = 'none'; cross.setAttribute('visibility', 'hidden'); return; }
    const width = measuredWidth ?? svg.getBoundingClientRect().width;
    if (!width) return;
    cross.setAttribute('x1', X(i)); cross.setAttribute('x2', X(i)); cross.setAttribute('visibility', 'visible');
    tip.style.display = 'block';
    tip.innerHTML = `<b>${o.xfmt(i)}</b><br>` + (o.tipFn ? o.tipFn(i) : data.map(d => `${data.length > 1 ? esc(d.name) + ': ' : ''}${fmt(d.v[i], o.dec ?? 0)} ${o.unit}`).join('<br>'));
    const x = X(i) / W * width;
    const place = w => {
      tip.style.left = Math.max(0, x + 10 + w <= width ? x + 10 : x - w - 10) + 'px';
      tip.style.top = '4px';
    };
    if (measuredWidth != null) return {tip, place};
    place(tip.offsetWidth);
  };
  const point = i => {
    if (o.onPoint) o.onPoint(i);
    else if (o.linked) linkedPoint(i);
    else svg.showPoint(i);
  };
  svg.onmousemove = e => {
    const r = svg.getBoundingClientRect(), px = (e.clientX - r.left) / r.width * W;
    point(Math.max(0, Math.min(data[0].v.length - 1, Math.round((px - L) / (W - L - R) * (xs - 1)))));
  };
  svg.onmouseleave = () => point(null);
  svg.onpointerdown = svg.onpointermove = e => { if (e.pointerType === 'touch') svg.onmousemove(e); };
  svg.onpointercancel = () => point(null);
}
function barChart(el, cats, data) {
  if (!cats.length) {
    el._draw = null;
    el.innerHTML = '<div class="muted" style="height:170px;display:flex;align-items:center;justify-content:center">No full days recorded yet</div>';
    return;
  }
  const W = chartBox(el, barChart, [cats, data]), H = 190, L = 40, R = 8, T = 8, B = 20, n = cats.length, k = data.length;
  const peak = Math.max(0.3, ...seriesValues(data)), mag = 10 ** Math.floor(Math.log10(peak / 3));
  const hi = 3 * [1,2,2.5,5,10].map(m => m * mag).find(x => x * 3 >= peak);
  const gw = (W - L - R) / n, gap = Math.min(4, gw * .12), slot = (gw - 2 * gap) / k, bw = slot - (gw >= 24 ? 2 : 0);
  const Y = v => T + (H - T - B) * (1 - v / hi);
  let s = `<svg viewBox="0 0 ${W} ${H}" width="${W}" height="${H}">`;
  for (let j = 0; j <= 3; j++) { const v = hi * j / 3; s += `<line x1="${L}" x2="${W - R}" y1="${Y(v)}" y2="${Y(v)}" stroke="var(--grid)"/><text x="${L - 6}" y="${Y(v) + 4}" text-anchor="end" font-size="11" fill="var(--ink-2)">${fmt(v, hi < 3 ? 2 : 1)}</text>`; }
  cats.forEach((c, i) => {
    data.forEach((d, j) => {
      const x = L + i * gw + gap + j * slot, y = Y(d.v[i]), r = Math.min(4, bw / 2, (Y(0) - y) / 2);
      s += `<path d="M${x},${Y(0)} V${y + r} q0,-${r} ${r},-${r} h${Math.max(0, bw - 2 * r)} q${r},0 ${r},${r} V${Y(0)} Z" fill="${d.color}"><title>${c} · ${d.name}: ${fmt(d.v[i], 2)} kWh</title></path>`;
    });
    if (gw >= 34 || i % Math.ceil(34 / gw) === 0) s += `<text x="${L + i * gw + gw / 2}" y="${H - 5}" text-anchor="middle" font-size="11" fill="var(--ink-2)">${c}</text>`;
  });
  el.innerHTML = s + `<line x1="${L}" x2="${W - R}" y1="${Y(0)}" y2="${Y(0)}" stroke="var(--axis)"/></svg>`;
}
// 16 bars per pack on one shared scale, like the e-paper display; lowest cell in red
// Real LFP scale, so bar height means charge state. 3650 mV = the packs' reported charge limit.
// floor = thresholds.cell_floor_v (2.85 V, from the rundown test: cells hit 2.83-2.85 V under load at the unit's cutoff)
let CELL_FLOOR = 2850, CELL_TOP = 3650;  // floor from thresholds.cell_floor_v once the status arrives (2.85\u00a0V decided 2026-12-15)
function cellScale(all) {
  return [Math.min(CELL_FLOOR, Math.floor(Math.min(...all) / 50) * 50), Math.max(CELL_TOP, Math.ceil(Math.max(...all) / 50) * 50)];
}
function cellBars(p, lo, hi, lowCell, big) {
  const h = big ? 150 : 28;
  return `<div class="cbars ${big ? 'big' : ''}" style="height:${h}px">` + p.cells.map((v, i) => {
    const low = i + 1 === lowCell, pct = Math.max(4, Math.min(100, (v - lo) / (hi - lo) * 100));
    return `<div class="cb ${low ? 'low' : ''}" title="${esc(packLabel(p))} cell ${i + 1}: ${cellV(v)}${low ? ' (lowest)' : ''}">${big ? `<span class="cv">${fmt(v / 1000, 3)}</span>` : ''}<i style="height:${pct}%"></i>${big ? `<span class="cn">${low ? '▲' : i + 1}</span>` : ''}</div>`;
  }).join('') + '</div>';
}
// pack charge gauge: average cell on the full LFP scale, tick = lowest cell, chip = balance
// pack gauge: our own estimated charge (counted current since the last full charge);
// balance is the chip beside it. Pecron's SoC is shown only as "reported".
function gauge(p) {
  const avg = p.pack_mv / p.cells.length, mn = Math.min(...p.cells), mx = Math.max(...p.cells), sp = mx - mn;
  const ch = S?.battery?.charge?.packs?.[p.name] || {}, e = p.est_pct;
  const chip = sp <= 3 ? `<span class="pill" style="border-color:var(--good);color:var(--good-text)">✓ Balanced · ${sp}\u00a0mV</span>`
    : `<span class="pill">Spread · ${sp}\u00a0mV</span>`;
  const tip = e == null ? 'Waiting for the first full charge to start counting'
    : `Estimated ${fmt(e, 1)}\u00a0% · ${fmt(ch.ah_used, 2)} of ${fmt(ch.cap_ah)}\u00a0Ah used since full (${ch.full_at ? ch.full_at.replace('T', ' ').slice(0, 16) : '–'}) · average cell ${fmt(avg / 1000, 3)}\u00a0V · lowest cell ${p.cells.indexOf(mn) + 1}: ${cellV(mn)}`;
  return `<div class="gaugerow"><div class="gauge" title="${tip}"><i style="width:${e == null ? 0 : Math.max(0, Math.min(100, e))}%"></i></div><span class="gv">${e == null ? '–' : fmt(e, 0) + '\u00a0%'}</span>${chip}</div>`;
}
// phones (760px and under, app.css): one card per pack with the pack table's readings; the table is hidden there
function packMobile(packs, chg) {
  const list = $('pkm'), note = $('pkmNote');
  if (!list || !note) return;
  const NB = '\u00a0', num = Number.isFinite;
  if (!packs.length) { list.innerHTML = '<div class="muted">Waiting for RS485 data</div>'; note.textContent = ''; return; }
  list.innerHTML = packs.map(p => {
    const cells = p.cells.filter(num);
    const mn = cells.length ? Math.min(...cells) : null, mx = cells.length ? Math.max(...cells) : null;
    const whole = cells.length === 16 && p.cells.length === 16 && mn > 0, sp = whole ? mx - mn : null;   // a balance chip only from a full set of cells
    const e = num(p.est_pct) ? p.est_pct : null, ch = (chg.packs || {})[p.name] || {};
    const bal = sp == null ? '' : sp <= 3 ? `<span class="pkm-bal ok">✓ Balanced · ${sp}${NB}mV</span>` : `<span class="pkm-bal">Spread · ${sp}${NB}mV</span>`;
    const ca = num(p.cur_a) ? p.cur_a : null;
    const cur = ca == null ? '–' : (ca > 0 ? '−' : ca < 0 ? '+' : '') + fmt(Math.abs(ca), 2) + NB + 'A';
    const cap = e == null ? 'Waiting for a full charge'
      : num(ch.ah_used) && num(ch.cap_ah) ? `Estimated · ${fmt(ch.ah_used, 1)} of ${fmt(ch.cap_ah)}${NB}Ah used since full` : 'Estimated';
    const w = e == null ? 0 : Math.max(0, Math.min(100, e));
    const soc = v => num(v) ? fmt(v) : '–';
    return `<article class="pkm">
  <div class="pkm-top"><b class="pkm-name">${esc(packLabel(p))}</b>${bal}</div>
  <div class="pkm-chg">
    <span class="pkm-pct">${e == null ? '–' : fmt(e, 0) + `<small>${NB}%</small>`}</span>
    <div class="pkm-bar"><i style="width:${w}%"></i></div>
    <span class="pkm-cap">${cap}</span>
  </div>
  <dl class="pkm-m">
    <div><dt>Voltage</dt><dd>${num(p.pack_mv) ? fmt(p.pack_mv / 1000, 3) + NB + 'V' : '–'}</dd></div>
    <div><dt>Current</dt><dd>${cur}</dd></div>
    <div><dt>Hottest</dt><dd>${p.hottest}</dd></div>
    <div class="w"><dt>Cell min / max</dt><dd>${mn == null ? '–' : `${fmt(mn / 1000, 3)} / ${fmt(mx / 1000, 3)}${NB}V`}</dd></div>
    <div><dt>RS485 / BLE</dt><dd>${soc(p.soc)} / ${soc(packBle(p).soc)}${NB}%</dd></div>
  </dl>
</article>`;
  }).join('');
  note.textContent = `Charge is estimated from current since each pack’s last full charge. RS485 and BLE show Pecron’s reported charge. − means discharging, + means charging. See Cells for individual readings.`;
}
// ---------- units without the RS485 pack link: Bluetooth readings only, nothing worked out per cell ----------
// Charge here is the unit's own reported figure, never our count, so every label says "reported".
function bleTiles(t, margin) {
  const bat = S.battery, pw = S.power, PL = S.plan, soc = Number.isFinite(bat.soc_ble) ? bat.soc_ble : null;
  const [title, value, sub] = t[4];
  const until = !PL ? (practiceStop() ? sub : 'Thresholds not set') : PL.left_wh == null
    ? (!S.links.ble?.ok ? 'Waiting for a Bluetooth reading' : soc == null ? 'Waiting for the reported charge' : 'Battery capacity not set')
    : sub + (PL.left_src === 'unit_soc' ? ' · kept low on purpose: based on reported charge' : '');
  return [
    ['Reported charge', soc == null ? '–' : fmt(soc) + '\u00a0%', `<div class="meter" title="The unit’s own figure over Bluetooth"><i style="width:${Math.max(0, Math.min(100, soc ?? 0))}%"></i></div>From the unit, not counted${PL?.to_first_wh != null ? ' · ' + margin : ''}`],
    ['Battery voltage', t[0][1], 'Bluetooth reading'],
    t[2], t[3], [title, value, until],
    ['Total output', fmt(pw.out_w) + '\u00a0W', `AC ${fmt(pw.load_w)}\u00a0W · DC ${fmt(pw.dc_out_w)}\u00a0W`],
  ];
}
function blePacks(old, oldSub) {
  const bat = S.battery, h = bat.ble_host || {}, num = Number.isFinite, NB = '\u00a0';
  const num0 = p => num(p.charging_pack_num) ? p.charging_pack_num : 999;
  const rows = [{ name: 'HOST', v: h.host_packet_voltage, a: h.host_packet_current, t: h.host_packet_temp, soc: h.host_packet_electric_percentage },
    ...[...(bat.ble_packs || [])].sort((a, b) => num0(a) - num0(b)).map(p => ({ name: `EB ${p.charging_pack_num ?? '?'}`, v: p.charging_pack_voltage, a: p.charging_pack_current, t: p.charging_pack_temp, soc: p.charging_pack_battery }))]
    .filter(r => [r.v, r.a, r.t, r.soc].some(num));
  // Bluetooth current is already + while charging, the opposite of the RS485 frames
  const cur = a => !num(a) ? '–' : (a > 0 ? '+' : a < 0 ? '−' : '') + fmt(Math.abs(a), 1) + NB + 'A';
  const volt = v => num(v) && v > 0 ? fmt(v, 2) + NB + 'V' : '–', temp = t => num(t) ? fmt(t) + NB + '°C' : '–';
  const pct = r => num(r.soc) ? Math.max(0, Math.min(100, r.soc)) : 0;
  const wait = S.links.ble?.ok ? 'This unit sends no per-pack readings over Bluetooth' : 'Waiting for Bluetooth data';
  $('cellSummary').textContent = !rows.length ? '' : old ? oldSub : `read ${ago(S.links.ble.age_s)}`;
  $('scaleNote').textContent = 'Reported charge is the unit’s own figure for each pack. − means discharging, + means charging.';
  $('packTable').innerHTML = '<tr><th>Pack</th><th class="r">Voltage</th><th class="r">Current</th><th class="r">Temperature</th><th style="width:45%">Reported charge</th></tr>' +
    (rows.map(r => `<tr><td><b>${esc(r.name)}</b></td><td class="r">${volt(r.v)}</td><td class="r">${cur(r.a)}</td><td class="r">${temp(r.t)}</td><td><div class="gaugerow"><div class="gauge"><i style="width:${pct(r)}%"></i></div><span class="gv">${num(r.soc) ? fmt(r.soc) + NB + '%' : '–'}</span></div></td></tr>`).join('')
      || `<tr><td colspan="5" class="muted">${wait}</td></tr>`);
  $('pkm').innerHTML = rows.map(r => `<article class="pkm">
  <div class="pkm-top"><b class="pkm-name">${esc(r.name)}</b></div>
  <div class="pkm-chg">
    <span class="pkm-pct">${num(r.soc) ? fmt(r.soc) + `<small>${NB}%</small>` : '–'}</span>
    <div class="pkm-bar"><i style="width:${pct(r)}%"></i></div>
    <span class="pkm-cap">Reported by the unit</span>
  </div>
  <dl class="pkm-m">
    <div><dt>Voltage</dt><dd>${volt(r.v)}</dd></div>
    <div><dt>Current</dt><dd>${cur(r.a)}</dd></div>
    <div><dt>Temperature</dt><dd>${temp(r.t)}</dd></div>
  </dl>
</article>`).join('') || `<div class="muted">${wait}</div>`;
  $('pkmNote').textContent = rows.length ? $('scaleNote').textContent : '';
}
const PACKCOL = { dark: ['#338ced', '#e76624', '#00a888', '#d28e05', '#e24d8b', '#0aac23', '#9887ef'], light: ['#257de0', '#f47230', '#00b894', '#f2a600', '#ee7fac', '#008a17', '#6a4ce2'] };
const packColor = k => PACKCOL[isLight() ? 'light' : 'dark'][k % 7];
function lerpColor(t) {
  const cs = getComputedStyle(document.documentElement);
  const h = s => [1, 3, 5].map(i => parseInt(s.trim().slice(i, i + 2), 16));
  const [x, y] = [h(cs.getPropertyValue('--seq-lo')), h(cs.getPropertyValue('--seq-hi'))];
  return `rgb(${x.map((v, i) => Math.round(v + (y[i] - v) * t)).join(',')})`;
}
const isLight = () => document.documentElement.dataset.theme === 'light' || (!document.documentElement.dataset.theme && matchMedia('(prefers-color-scheme: light)').matches);

// ---------- shutdown sequence on the status bar (Neon M12, preview D approved 2026-12-21) ----------
// Text added here names no configured stage: only "hosts" and "the next stage" (user, 2026-12-21).
const hhmm = iso => iso ? iso.slice(11, 16) : '–';
const mmss = s => { s = Math.max(0, Math.round(s)); return `${Math.floor(s / 60)}:${String(s % 60).padStart(2, '0')}`; };
const since = iso => iso ? (Date.now() - new Date(iso).getTime()) / 1000 : null;
function seqView() {
  const SD = S.shutdown, PL = S.plan || {};
  if (!SD || !SD.phase || SD.phase === 'normal' || SD.phase === 'on_battery') return {};
  const told = Object.values(SD.told || {}), names = (PL.groups || []).map(x => x.name);
  const firstTold = told.map(t => t.since).filter(Boolean).sort()[0];
  const allTold = names.length && names.every(n => (SD.told || {})[n]);
  const next = (PL.groups || []).find(x => !(SD.told || {})[x.name]);
  // "would" = worked out but not armed: say plainly that nothing was sent, and which control isn't armed
  const would = SD.would;
  const NA_SD = ' · shutdown isn\'t armed: no host was really told, the node only logs what it would do';
  const NA_AC = SD.armed?.ac ? ' · shutdown is disarmed, so this cycle is simulated. The reserve cut remains active' : ' · AC control isn\'t armed: the node didn\'t switch the AC, it only logs what it would do';
  const grey = '#5a5a5a', dark = '#111';
  const onb = S.grid?.present === false && S.outage ? `<b>On battery</b> since ${hhmm(S.outage.since)} · ${dur(S.outage.seconds)} so far`
    : S.grid && S.grid.present === true ? '<b>Grid back</b>' : '<b>Grid unknown</b> (Bluetooth stale)';
  const noAuto = !would && (practiceAc() || (SD.armed && SD.armed.ac === false));   // AC control not armed: nothing turns the AC back on
  const offAt = SD.ac_off_at || (SD.cut && (SD.cut.done || SD.cut.at));
  const need = SD.restore_s || 900, steady = SD.grid_ok_since ? Math.min(need, Math.max(0, since(SD.grid_ok_since))) : 0;
  const untimed = monitorOnly() && !SD.restore_s;   // no restore time given: don't count down to a made-up one
  const restarts = SD.wait_restarts ? ` · ${SD.wait_restarts} dropout${SD.wait_restarts > 1 ? 's' : ''} restarted the wait` : '';
  const dark2 = ' · the rack is without power';
  const told2 = allTold ? 'All stages told' : `Hosts told ${hhmm(firstTold)}`;
  // Turned off on purpose: the stages stay told, but nothing is pending and nothing turns AC back on.
  if (SD.phase === 'shutting_down' && SD.ac_off_reason === 'manual' && S.switches?.ac === false && !acClash()) return { step: 3, cls: 'wait',
    badge: ['AC OUTPUT OFF', 'var(--warning)', dark], text: 'Turned off by hand',
    line: `${S.grid?.present === true ? '<b>Grid present</b>' : onb} · AC stays off until someone turns it on`,
    sub: { 2: told2, 3: SD.ac_off_at ? 'Since ' + hhmm(SD.ac_off_at) : 'By hand', 4: 'Not used', 5: 'By hand, not automatic' } };
  if (SD.phase === 'shutting_down') {
    const grid = S.grid && S.grid.present === true;
    return { step: 2, cls: would ? 'would' : '',
      badge: would ? ['⚠ WOULD SHUT DOWN · NOT ARMED', grey] : ['⚠ SHUTTING DOWN', 'var(--warning)', dark],
      text: would ? `Would have told hosts to shut down at ${hhmm(firstTold)}` : `${allTold ? 'Every stage' : 'Hosts'} told to shut down at ${hhmm(firstTold)}`,
      line: (grid ? (would ? '<b>Grid back</b> · practice cycle' : noAuto ? '<b>Grid back</b> · automatic AC control is disarmed' : '<b>Grid back</b> · the AC cycle waits for every stage') : onb + (next ? ` · next stage at ${fmt(next.wh)}\u00a0Wh` : '') + (PL.cut_wh && !(noAuto && monitorOnly()) ? ` · AC cut at the reserve (${fmt(PL.cut_wh)}\u00a0Wh)` : '')) + (would ? NA_SD : ''),
      sub: { 2: would ? 'Would tell hosts' : told2 } };
  }
  if (SD.phase === 'ac_off' || SD.phase === 'grid_wait') {
    const how = SD.cut ? (SD.cut.kind === 'cycle' ? 'Cut for the AC cycle' : 'Cut at the reserve') : 'Off since';
    const base = { sub: { 2: told.length ? 'All stages told' : 'Not needed', 3: hhmm(offAt) } };
    if (SD.phase === 'ac_off') return { ...base, step: 3, cls: would ? 'would' : 'bad',
      badge: would ? ['⚠ WOULD CUT AC · NOT ARMED', grey] : ['✕ AC OUTPUT OFF', 'var(--critical)'],
      text: SD.cut ? `${would ? 'Would have cut' : how} at ${hhmm(offAt)}`.replace('Would have cut at', 'Would have cut the AC at') : `AC output off since ${hhmm(offAt)}`,
      line: onb + (would ? NA_AC : dark2 + (noAuto ? ' · AC control isn\'t armed: turn the AC on by hand once the grid is back'
        : ` · AC comes back on after ${Math.round(need / 60)}\u00a0min of steady grid`)),
      sub: { ...base.sub, 3: (would ? 'Would cut ' : 'Since ') + hhmm(offAt) } };
    if (monitorOnly() && (noAuto || untimed)) return { ...base, step: 4, cls: would ? 'would' : 'wait',
      badge: would ? ['⚠ WOULD CUT AC · NOT ARMED', grey] : ['⚠ AC OFF · GRID BACK', 'var(--warning)', dark],
      text: noAuto ? 'AC stays off: turn it on by hand' : would ? 'Practice: waiting for steady grid' : 'Waiting for steady grid',
      line: `<b>Grid back</b> · ${would ? 'would have cut the AC at' : 'AC off since'} ${hhmm(offAt)}` + (would ? NA_AC : dark2),
      sub: { ...base.sub, 4: 'Grid present' } };
    return { ...base, step: 4, cls: would ? 'would' : 'wait',
      badge: would ? ['⚠ WOULD CUT AC · NOT ARMED', grey] : ['⚠ AC OFF · GRID BACK', 'var(--warning)', dark],
      text: noAuto ? 'AC stays off: turn it on by hand' : `${would ? 'Would turn the AC back on' : 'AC on'} in ${mmss(need - steady)}`,
      line: (noAuto ? `<b>Grid back</b> · AC control isn't armed, so the node won't turn the AC on · AC off since ${hhmm(offAt)}`
        : `<b>Grid steady</b> ${mmss(steady)} of ${mmss(need)}${restarts} · ${would ? 'would have cut the AC at' : 'AC off since'} ${hhmm(offAt)}`) + (would ? NA_AC : dark2),
      sub: { ...base.sub, 4: `${mmss(steady)} of ${mmss(need)}`, 5: `${would && monitorOnly() ? 'Would be' : 'At'} ${new Date(Date.now() + Math.max(0, need - steady) * 1000).toTimeString().slice(0, 5)}` } };
  }
  if (SD.phase === 'restore_failed') {
    const r = SD.restore || {};
    return { step: 5, cls: 'bad', badge: ['✕ AC NOT BACK ON', 'var(--critical)'],
      text: `AC switch still reads OFF after ${r.tries || 3} tries`,
      line: `<b>Automatic restore</b> tried ${hhmm(r.sent_at || r.at)}${r.next_try ? ` · next tries at ${hhmm(r.next_try)} (every 15\u00a0min)` : ''}${dark2}`,
      sub: { 2: 'All stages told', 3: hhmm(offAt), 4: mmss(need), 5: 'Switch still OFF' } };
  }
  return {};
}
// a sequence step that says the AC is off can't stand while output is measured
function clashView(v) {
  const SD = S.shutdown || {};
  if (!acClash() || SD.would || !['ac_off', 'grid_wait', 'restore_failed'].includes(SD.phase)) return v;
  const g = S.grid?.present;
  return { ...v, cls: 'wait', badge: ['⚠ AC READINGS CONFLICT', 'var(--warning)', '#111'], text: 'AC state not confirmed',
    line: `<b>${g === true ? 'Grid back' : g === false ? 'On battery' : 'Grid unknown'}</b> · the AC switch reads off, but output is detected`,
    sub: { ...v.sub, 3: 'Not confirmed', 5: 'Not confirmed' } };
}
// what the safety logic can't see right now (P1-21, preview D): shown only while something is missing
function protLine() {
  const sf = S.safety;
  if (!sf || sf.ok !== false) return '';
  const miss = [], have = [];
  (sf.grid_known ? have : miss).push(sf.grid_known ? 'grid ✓' : 'grid unknown (Bluetooth stale)');
  (sf.battery_known ? have : miss).push(sf.battery_known ? 'charge ✓' : 'charge left unknown');
  if (sf.storage_ok === false) miss.push('shutdown state cannot be saved');
  if (sf.nut_ok === false) miss.push('NUT server not running'); else if (sf.nut_ok) have.push('NUT server ✓');
  if (firstReadings() && miss.length) return '';   // only first readings are missing
  if (!miss.length) miss.push('safety check stopped');
  else have.push(`safety check ${sf.tick_age_s != null ? Math.round(sf.tick_age_s) + '\u00a0s ago' : '–'}`);
  return `<div class="prot">⚠ <b>${practiceStop() ? 'Monitoring' : 'Shutdown protection'}:</b> ${miss.map(esc).join(' · ')}${have.length ? ' · ' + have.map(esc).join(' · ') : ''}</div>`;
}
// hosts skip in force (Audit P1-24, preview D): the tile counts to the next stage, which takes the hosts with it
function skipTile() {
  const k = S.shutdown && S.shutdown.skip, PL = S.plan;
  if (!k || !k.active || !PL || !PL.groups || PL.groups.length < 2 || PL.left_wh == null) return null;
  const nx = PL.groups[1], wh = PL.left_wh - nx.wh, h = PL.full_cells_w ? Math.max(0, wh) / PL.full_cells_w : null;
  return ['Until next-stage shutdown', wh <= 0 ? 'now' : h == null ? '–' : h >= 1 ? fmt(h, 1) + '\u00a0h' : fmt(h * 60) + '\u00a0min',
    `Hosts shutdown skipped by ${esc(k.by)}: hosts shut down with the next stage · ${fmt(Math.max(0, wh))}\u00a0Wh at ${S.mode === 'on_battery' ? 'the current load' : 'full load'}`];
}

// ---------- optional hardware ----------
// app.css hides .rs-only / .ble-only by these body classes; tabs with nothing to show are hidden here
let fitted = '';
function applyFitted() {
  const key = (noRs() ? 'r' : '') + (noPanel() ? 'e' : '');
  if (key === fitted) return;
  fitted = key;
  document.body.classList.toggle('no-rs485', noRs());
  document.body.classList.toggle('no-epaper', noPanel());
  const gone = { cells: noRs(), display: noPanel() };
  for (const b of document.querySelectorAll('#tabs button')) if (b.dataset.t !== 'piups') b.hidden = !!gone[b.dataset.t];   // Pi UPS: renderPiUps
  $('chEst').setAttribute('aria-label', noRs() ? 'Reported charge history' : 'Estimated charge history');
  if (gone[tab]) document.querySelector('#tabs [data-t="overview"]').click();
  if (tab === 'bhist') window.batteryHistory?.show();
  if (histSeq) { pollHistory(); pollEpaper(); }   // the first status normally arrives before the first history request
}

// ---------- Pi UPS: the battery HAT that keeps the Pi and its display running ----------
// Shown only when the node sends S.pi_ups with installed === true. Nothing is worked out here and no history is kept.
//   ok: strictly true = current reading   charge_pct, input_w, runtime_min: numbers   cells_v: volts per cell
//   state: 'charging', 'charged' or 'on_battery'
// A field the HAT can't report is left out and not shown. A field sent without a usable value reads "Unknown", never 0.
const PIUPS_STATE = { charging: ['Charging', 'var(--good)'], charged: ['Charged', 'var(--good)'], on_battery: ['On battery', 'var(--warning)', '#111'] };
function renderPiUps(unreachable) {
  const u = S.pi_ups, fitted = u?.installed === true;
  document.querySelector('#tabs [data-t="piups"]').hidden = $('piUpsCard').hidden = !fitted;
  if (!fitted) {
    for (const id of ['piUpsMini', 'piUpsState', 'piUpsTiles', 'piUpsCells']) $(id).replaceChildren();
    if (tab === 'piups') document.querySelector('#tabs [data-t="overview"]').click();
    return;
  }
  const live = u.ok === true && !unreachable, NB = '\u00a0';
  const known = live && Object.hasOwn(PIUPS_STATE, u.state) ? PIUPS_STATE[u.state] : null;
  const val = (v, show) => live && Number.isFinite(v) ? show(v) : 'Unknown';
  const time = m => m >= 60 ? `${Math.floor(m / 60)}${NB}h ${Math.floor(m % 60)}${NB}min` : `${Math.floor(m)}${NB}min`;
  const rows = [['charge_pct', 'Charge', v => fmt(v) + NB + '%'], ['input_w', 'Input to the HAT', v => fmt(v, 1) + NB + 'W'], ['runtime_min', 'Runtime left', time]]
    .filter(([k]) => u[k] !== undefined).map(([k, l, show]) => [l, val(u[k], show), k]);
  const [text, color, ink] = !live ? ['? NO CURRENT READING', '#5a5a5a'] : known ? [known[0].toUpperCase(), known[1], known[2]] : ['? UNKNOWN', '#5a5a5a'];
  const badge = `<span class="badge" style="background:${color}${ink ? ';color:' + ink : ''}">${text}</span>`;
  const why = live ? '' : `<span class="muted">${unreachable ? 'The node is unreachable' : 'The Pi UPS is not answering'}</span>`;
  $('piUpsMini').innerHTML = `<div class="outline">${badge}${why}</div>` + (live && rows.length ? `<div class="kv">${kv(rows)}</div>` : '');
  $('piUpsState').innerHTML = `<h3><span>Pi UPS</span> <small>read-only</small></h3><div class="outline">${badge}${why}</div>
    <p class="muted">This battery runs only the Pi and its display. It is separate from the Pecron battery and its shutdown stages.</p>`;
  $('piUpsTiles').innerHTML = rows.map(([l, v, k]) => `<div class="card tile${live ? '' : ' old'}"><div class="label">${l}</div><div class="val">${v}</div><div class="sub">${!live ? 'No current reading'
    : k === 'charge_pct' ? 'Reported by the HAT' : k === 'input_w' ? 'Power reaching the HAT, not the Pecron DC total' : 'Estimate from the HAT'}</div></div>`).join('');
  const cells = Array.isArray(u.cells_v) ? u.cells_v : [];
  $('piUpsCells').hidden = !cells.length;
  $('piUpsCells').innerHTML = cells.length ? `<h3><span>Pi UPS cells <span class="unit">(V)</span></span></h3><div class="piu-cells">${cells.map((v, i) =>
    `<div>Cell ${i + 1}<b>${val(v, x => fmt(x, 3) + NB + 'V')}</b></div>`).join('')}</div>` : '';
}

// ---------- Pi: health, live usage, and one graph beside each reading ----------
const piIcon = (shape, color, mark) => `<svg viewBox="0 0 24 24" aria-hidden="true">${shape === 'disc' ? `<circle cx="12" cy="12" r="11" fill="${color}"/>`
  : `<path d="M12 2.5L23 21.5H1z" fill="${color}" stroke="${color}" stroke-width="1.5" stroke-linejoin="round"/>`}${mark}</svg>`;
const piBang = ink => `<path d="M12 9v6" stroke="${ink}" stroke-width="2.4" stroke-linecap="round"/><circle cx="12" cy="18.4" r="1.4" fill="${ink}"/>`;
const PI_LOOK = {
  ok: ['var(--good)', piIcon('disc', 'var(--good)', '<path d="M6.8 12.4l3.6 3.6 6.8-7.4" fill="none" stroke="#fff" stroke-width="2.6" stroke-linecap="round" stroke-linejoin="round"/>')],
  warn: ['var(--warning)', piIcon('triangle', 'var(--warning)', piBang('#111'))],
  crit: ['var(--critical)', piIcon('triangle', 'var(--critical)', piBang('#fff'))],
  unknown: ['#7a7a7a', piIcon('disc', '#6a6a6a', '<text x="12" y="17" text-anchor="middle" font-size="15" font-weight="700" fill="#fff">?</text>')],
};
// [look, badge text, second line]. Undervoltage or throttling right now is critical. A red badge names only what is
// active: earlier and unrecognized flags stay in Diagnostics. An unrecognized bit never hides a known warning.
function piHealth(raw) {
  const known = piFlagsOf(raw);
  if (!known) return ['unknown', 'Unknown · flags unavailable', ''];
  const { flags, active, earlier, unknown } = known;
  const before = earlier && 'Earlier this boot: ' + earlier, odd = unknown ? 'Unrecognized flags: 0x' + unknown.toString(16) : '';
  if (!flags) return ['ok', 'OK · no issues this boot', ''];
  if (flags & 0b0101) return ['crit', 'Active now: ' + active, ''];
  if (active) return ['warn', 'Active now: ' + active, [before, odd].filter(Boolean).join(' · ')];
  return before ? ['warn', before, odd] : ['unknown', 'Unknown · unrecognized flags 0x' + unknown.toString(16), ''];
}
const PI_ROWS = [
  { key: 'pi_cpu_pct', name: 'CPU', unit: '%', lo: 0, hi: 100, scale: (v, full) => [0, full ? 100 : [10, 20, 50].find(top => Math.max(...v) <= top) || 100] },
  { key: 'pi_ram_pct', name: 'RAM', unit: '%', lo: 0, hi: 100, scale: () => [0, 100] },
  // Auto spans at least 20 °C, so small changes look small. These are display limits, not warning levels.
  { key: 'pi_temp_c', name: 'CPU temp', unit: '°C', lo: -40, hi: 150, scale: (v, full) => {
    const min = Math.min(...v), max = Math.max(...v);
    let lo = Math.floor(min / 5) * 5, hi = Math.ceil(max / 5) * 5;
    if (full) return [Math.min(0, lo), Math.max(100, hi)];
    while (hi - lo < 20) if (min - lo <= hi - max) lo -= 5; else hi += 5;
    return [lo, hi];
  } },
];
// A stored minute counts only as a whole [average, minimum, maximum] inside the possible range.
const piTriple = (row, d) => { const t = row?.[d.key]; return Array.isArray(t) && [0, 1, 2].every(i => Number.isFinite(t[i]) && t[i] >= d.lo && t[i] <= d.hi) ? t : null; };
// Apply the same sensor limits and history requirements in both overviews.
function piReadings(p, history, stale = false, waiting = false) {
  const NB = '\u00a0';
  const inside = (v, d) => Number.isFinite(v) && v >= d.lo && v <= d.hi;
  const why = v => stale ? (waiting ? 'waiting' : 'no current reading') : v === undefined ? 'not reported' : v === null ? 'waiting' : v === '' ? 'unavailable' : 'invalid reading';
  // No peak without stored history. The reading now counts too: its minute may not be stored yet.
  const peak = (d, now) => {
    const highs = history.map(r => piTriple(r, d)?.[2]).filter(Number.isFinite);
    return highs.length ? `peak ${fmt(highs.reduce((a, b) => Math.max(a, b), now))}${NB}${d.unit}` : '';
  };
  const [cpuRow, ramRow, tempRow] = PI_ROWS;
  const cpu = !stale && inside(p.cpu_pct, cpuRow) ? p.cpu_pct : null;
  const heat = typeof p.temp_c === 'string' && p.temp_c.trim() ? Number(p.temp_c) : p.temp_c;
  const temp = !stale && inside(heat, tempRow) ? heat : null;
  const total = Number.isFinite(p.ram_total_mib) && p.ram_total_mib > 0 ? p.ram_total_mib : null;
  const used = Number.isFinite(p.ram_used_mib) && p.ram_used_mib >= 0 ? p.ram_used_mib : null;
  const gib = (total ?? used) >= 1024, size = v => gib ? fmt(v / 1024, 1) : fmt(v), unit = NB + (gib ? 'GiB' : 'MiB');
  const both = used != null && total != null, ram = !stale && both && used <= total ? used / total * 100 : null;
  const ramNote = ram != null ? `${size(used)} of ${size(total)}${unit}` : stale || both || (used == null && total == null) ? why(p.ram_used_mib)
    : used != null ? `${size(used)}${unit} used` : `${size(total)}${unit} total`;
  return {cpu, ram, temp, ramNote,
    cpuNote: cpu == null ? why(p.cpu_pct) : peak(cpuRow, cpu),
    tempNote: temp == null ? why(p.temp_c) : peak(tempRow, temp)};
}
// Live readings, drawn on every status. cpu_pct is null until the node has measured once, temp_c is text and empty when
// the Pi can't read it, and older nodes leave fields out. None of these is ever shown as 0 or as healthy.
function renderPi() {
  const p = S?.pi || {}, NB = '\u00a0', waiting = !S && (starting() || !statusFailed);
  const stale = !S || statusFailed || !!(S.dash && !S.dash.reachable);
  const [look, text, more] = stale ? ['unknown', waiting ? 'Waiting for the first reading' : 'Unknown · no current reading', ''] : piHealth(p.throttled);
  const [color, icon] = PI_LOOK[look];
  $('piHealth').style.setProperty('--c', color);
  $('piHealth').innerHTML = icon + `<span>${text}</span>`;
  $('piMore').textContent = more;
  const up = Number.isFinite(p.uptime_s) && p.uptime_s >= 0 && !stale ? p.uptime_s : null;
  $('piUp').textContent = up == null ? '–' : up >= 86400 ? `${Math.floor(up / 86400)}${NB}d ${Math.floor(up % 86400 / 3600)}${NB}h` : dur(up);

  const row = (d, v, note) => `<div>${d.name} <b>${v == null ? '–' : fmt(v) + NB + d.unit}</b><small>${note}</small></div>`;
  const {cpu, ram, temp, cpuNote, ramNote, tempNote} = piReadings(p, histHours == null ? [] : HIST, stale, waiting);
  $('piUse').innerHTML = row(PI_ROWS[0], cpu, cpuNote) + row(PI_ROWS[1], ram, ramNote)
    + row(PI_ROWS[2], temp, tempNote) + `<div>Last ${range > 48 ? range / 24 + NB + 'd' : range + NB + 'h'}</div>`;
}
// Three graphs in one drawing, on the same minute slots as the History charts, so the time grid runs straight through.
function piTrends(el, rows, options, full) {
  chartBox(el, piTrends, [rows, options, full]);
  const W = el._w = Math.max(140, Math.round(el.clientWidth || 300)), PITCH = 46, PH = 36, L = 42, R = 5, TOP = 4;
  const H = PITCH * PI_ROWS.length + 14, bottom = PITCH * (PI_ROWS.length - 1) + TOP + PH, n = rows.length, plot = W - L - R;
  const X = i => L + plot * i / Math.max(1, n - 1);
  let s = '';
  if (n) {
    const HOUR = 3600e3, t0 = rows[0].t, t1 = rows[n - 1].t, wide = q => plot * q / Math.max(1, t1 - t0);
    const step = [.25, .5, 1, 2, 3, 6, 12, 24, 48, 72, 120, 168, 240, 360].map(h => h * HOUR).find(q => wide(q) >= 36) || 720 * HOUR;
    const sparse = wide(step) < 56;   // a line at every step, a label at every other one
    let labeled = false;
    for (let t = Math.ceil(t0 / step) * step, i = 0; t <= t1; t += step) {
      while (rows[i].t < t) i++;
      const x = X(i);
      s += `<line x1="${x}" x2="${x}" y1="${TOP}" y2="${bottom}" stroke="var(--grid)"/>`;
      if (W - x < 20 || (sparse && t / step % 2)) continue;
      labeled = true;
      s += `<text x="${x}" y="${H - 1}" text-anchor="${x < L + 18 ? 'start' : 'middle'}">${t % (24 * HOUR) === 0 ? historyDay(t) : historyClock(t)}</text>`;
    }
    // A short range can miss every labeled step: say at least when it starts.
    if (!labeled) s += `<text x="${L}" y="${H - 1}" text-anchor="start">${historyClock(t0)}</text>`;
  }
  const k = Math.max(1, Math.round(n / 96));   // about 96 averages across the range: the trend, not every wiggle
  PI_ROWS.forEach((d, r) => {
    const top = TOP + r * PITCH, base = top + PH;
    s += `<line x1="${L}" x2="${W - R}" y1="${top}" y2="${top}" stroke="var(--grid)"/><line x1="${L}" x2="${W - R}" y1="${base}" y2="${base}" stroke="var(--axis)"/>`;
    // Split at the same gaps as the other charts first, so averaging never reaches across one.
    const runs = []; let last = -Infinity;
    rows.forEach((q, i) => {
      const t = piTriple(q, d);
      if (!t) return;
      if (i - last - 1 > options.bridge) runs.push([]);
      last = i;
      const run = runs.at(-1), slot = Math.floor(i / k), weight = q.minutes || 1;
      if (run.at(-1)?.slot !== slot) run.push({ slot, from: i, to: i, sum: 0, weight: 0 });
      const a = run.at(-1);
      a.to = i; a.sum += t[0] * weight; a.weight += weight;
    });
    if (!runs.length) {
      s += `<text class="pi-none" x="${L + plot / 2}" y="${top + PH / 2 + 4}" text-anchor="middle">${histFailed ? 'History unavailable' : histHours == null ? 'Loading…' : 'No readings'}</text>`;
      return;
    }
    const [lo, hi] = d.scale(runs.flat().map(a => a.sum / a.weight), full), Y = v => base - (v - lo) / (hi - lo) * PH;
    s += `<text x="${L - 5}" y="${top + 8}" text-anchor="end">${hi}\u00a0${d.unit}</text><text x="${L - 5}" y="${base}" text-anchor="end">${lo}\u00a0${d.unit}</text>`;
    for (const run of runs) {
      const pts = run.map((a, j) => [X(run.length > 1 && !j ? a.from : run.length > 1 && j === run.length - 1 ? a.to : (a.from + a.to) / 2).toFixed(1), Y(a.sum / a.weight).toFixed(1)]);
      const line = pts.map(p => p.join(' ')).join('L');
      if (pts.length > 1) {
        if (lo === 0) s += `<path d="M${pts[0][0]} ${base}L${line}L${pts.at(-1)[0]} ${base}Z" fill="var(--series-1)" opacity=".16"/>`;
        s += `<path class="pi-line" d="M${line}" fill="none" stroke="var(--series-1)" stroke-width="2" stroke-linejoin="round" stroke-linecap="round"/>`;
      }
      const newest = run === runs.at(-1) && n - 1 - last <= options.bridge;   // no dot when the newest minutes are missing
      if (newest || pts.length === 1) s += `<circle cx="${pts.at(-1)[0]}" cy="${pts.at(-1)[1]}" r="${newest ? 3 : 2}" fill="var(--series-1)"/>`;
    }
  });
  el.innerHTML = `<svg viewBox="0 0 ${W} ${H}" width="${W}" height="${H}" font-size="11" fill="var(--ink-2)">${s}<line class="xh" y1="${TOP}" y2="${bottom}" stroke="var(--axis)" visibility="hidden"/></svg><div class="tip"></div>`;
  const svg = el.querySelector('svg'), tip = el.querySelector('.tip'), cross = el.querySelector('.xh');
  svg.showPoint = i => {
    if (i == null || !rows[i]) { tip.style.display = 'none'; cross.setAttribute('visibility', 'hidden'); return; }
    const x = X(i), dec = v => fmt(v, 1);
    cross.setAttribute('x1', x); cross.setAttribute('x2', x); cross.setAttribute('visibility', 'visible');
    tip.style.display = 'block';
    tip.innerHTML = `<b>${options.xfmt(i)}</b><br>` + PI_ROWS.map(d => {
      const t = piTriple(rows[i], d);
      return `${d.name} · ` + (t ? `${dec(t[0])}${t[1] !== t[2] ? ` (${dec(t[1])}–${dec(t[2])})` : ''}\u00a0${d.unit}` : 'No reading');
    }).join('<br>');
    const w = tip.offsetWidth, room = el.clientWidth;
    tip.style.left = Math.max(0, x + 10 + w <= room ? x + 10 : x - w - 10) + 'px'; tip.style.top = H + 4 + 'px';   // below the graphs, so all three stay readable
  };
  svg.onmousemove = e => {
    if (!n) return;
    const box = svg.getBoundingClientRect();
    linkedPoint(Math.max(0, Math.min(n - 1, Math.round(((e.clientX - box.left) / box.width * W - L) / plot * (n - 1)))));
  };
  svg.onmouseleave = svg.onpointercancel = () => linkedPoint(null);
  svg.onpointerdown = svg.onpointermove = e => { if (e.pointerType === 'touch') svg.onmousemove(e); };
}

// ---------- first readings ----------
// Dashboard only (alerts.js): monitoring just started. The node's own page has no such flag and keeps its wording.
const starting = () => window.PNUT_ALERTS?.initializing?.() === true;
// Never read since the node started. A link that worked and then stopped has an age, so it still shows as a fault.
const neverRead = l => !l?.ok && l?.age_s == null;
// Still waiting for a first reading, the second read that confirms the grid, or the first battery data. An outage, a
// shutdown step, a link that stopped or a fault on the Pi is never covered, even if the flag is a moment behind.
// units.js asks the same about every unit.
function firstReadings(s = S) {
  const sf = s.safety || {}, sd = s.shutdown || {};
  if (!starting() || s.mode === 'on_battery' || s.outage || sd.on_battery_since || s.grid?.present === false || s.grid?.last_known === false
    || (s.dash && !s.dash.reachable) || ![undefined, 'normal'].includes(sd.phase)
    || sf.storage_ok === false || sf.nut_ok === false || sf.tick_age_s >= 30) return false;
  const links = [s.links?.ble, ...(s.capabilities?.rs485 === false ? [] : [s.links?.rs485])];
  if (links.some(l => !l?.ok && !neverRead(l))) return false;
  return links.some(neverRead) || s.grid?.present == null || sf.battery_known === false;
}
const INIT_COLOR = '#2563a8', INIT_TEXT = 'Waiting for the first readings';
function initBadge() { const b = $('stateBadge'); b.textContent = '⟳ INITIALIZING'; b.style.background = INIT_COLOR; b.style.color = '#fff'; }

// ---------- render ----------
// ---------- the Pi's own Admin page, from the central dashboard ----------
// dash.local_admin comes from the server for this site's admins on a paired Pi: the full address, or null when there is
// no current verified one. No field = no row. The address is checked again here and never built from other readings.
const LOCAL_ADMIN = /^https:\/\/(10(\.(25[0-5]|2[0-4]\d|1?\d?\d)){3}|192\.168(\.(25[0-5]|2[0-4]\d|1?\d?\d)){2}|172\.(1[6-9]|2\d|3[01])(\.(25[0-5]|2[0-4]\d|1?\d?\d)){2}):8443\/admin$/;
function renderLocalAdmin() {
  const dash = S?.dash, link = $('localAdminLink'), value = dash?.local_admin;
  const show = window.PNUT_DASH?.role === 'admin' && value !== undefined;
  // A failed poll keeps the last readings on the page, but not this address: another device may have it by now.
  let url = show && !statusFailed && dash.reachable === true && typeof value === 'string' && LOCAL_ADMIN.test(value) ? value : '';
  // Cookies ignore the port, so a Pi on this dashboard's own address would replace this sign-in.
  const shared = !!url && new URL(url).hostname === location.hostname;
  if (shared) url = '';
  $('localAdmin').hidden = !show;
  link.hidden = !url;
  $('localAdminOff').hidden = !!url;
  // The element stays in place, so a refresh keeps keyboard focus on it.
  if (!url) link.removeAttribute('href'); else if (link.getAttribute('href') !== url) link.href = url;
  $('localAdminNote').textContent = !show ? '' : url ? 'Opens in a new tab. Requires access to the Pi\u2019s local network and a separate sign-in.'
    : shared ? 'The Pi and this dashboard share an address. Signing in there would end this session.'
    : 'No current verified address for this Pi. On its local network, use the address saved during setup.';
}

// ---------- shutdown protection: never implied by the monitoring badge ----------
const PROTECTION = {
  monitoring: ['Monitoring only', '', 'nothing is shut down or switched off automatically'],
  practice: ['Practice', 'info', 'shutdown steps are only logged'],
  ready: ['Ready, not armed', 'info', 'checks pass, but nothing is protected yet'],
  active: ['Active', 'good', 'machines are shut down before the battery runs out'],
  degraded: ['Degraded', 'bad', 'armed, but a check is failing'],
  recommission: ['Must be armed again', 'warn', 'protection is off until an admin checks and arms it'],
};
function renderProtection(current) {
  const el = $('protState'), p = S.protection, info = PROTECTION[p?.state];
  el.hidden = !info;
  if (!info) return;
  const D = window.PNUT_DASH, failing = p.state === 'degraded' ? (p.checks || []).filter(c => c.ok !== true).map(c => c.label) : [];
  const about = !current ? `no current status · last known: ${info[0]}` : failing.length ? `armed, but failing: ${failing.join(' · ')}` : info[2];
  const open = current && D?.role === 'admin' && p.state !== 'active';
  const html = `<span>Protection</span><span class="pstate ${current ? info[1] : ''}">${current ? info[0] : 'Unknown'}</span><span class="muted">${esc(about)}</span>${open ? `<a href="/admin#protection">${p.state === 'degraded' ? 'Review checks' : 'Open checklist'}</a>` : ''}`;
  if (el._html !== html) el.innerHTML = el._html = html;
}

// Hybrid reports carry only an aggregate. A missing aggregate on an older
// paired report is explicitly null, never evidence that zero clients logged in.
function nutClientText(nut) {
  const n = Object.hasOwn(nut, 'client_count') ? nut.client_count :
    nut.clients && typeof nut.clients === 'object' ? Object.values(nut.clients).flat().length : null;
  return Number.isSafeInteger(n) && n >= 0 ? n + (n === 1 ? ' client' : ' clients') : 'client count unknown';
}
function render() {
  if (!S) return;
  renderLocalAdmin();
  applyFitted();
  if (cellView.status !== cellStatusKey()) renderCells();
  const site = S.site || {}, bat = S.battery, pw = S.power, L = { ...S.links, rs485: S.links.rs485 || {} }, g = S.grid, bleOnly = noRs();
  const thr = S.thresholds || {}, PL = S.plan;
  if (thr.cell_floor_v) CELL_FLOOR = Math.round(thr.cell_floor_v * 1000);
  const packs = packSort(bleOnly ? [] : S.packs || []).filter(p => Array.isArray(p.cells) && p.cells.length)
    .map(p => {
      const sensors = Array.isArray(p.temps_c) ? p.temps_c : [];
      const valid = sensors.filter(Number.isFinite);
      return { ...p, temps_c: sensors.map(t => Number.isFinite(t) ? t : '–'),
        hottest: valid.length ? Math.max(...valid) + '\u00a0°C' : '–' };
    });
  const D = window.PNUT_DASH, unreachable = S.dash && !S.dash.reachable;
  const stale = ((bleOnly || !L.rs485.ok) && !L.ble.ok) || unreachable;
  // Bluetooth is the only source here: once it stops, every reading left on the page is an old one and says so
  const old = bleOnly && stale, oldAge = unreachable ? S.dash.age_s : L.ble.age_s;
  const first = firstReadings();
  // Load, grid input and both outputs are Bluetooth readings on every unit, so they can be old while RS485 is live
  const bleOld = !L.ble.ok || unreachable;
  const oldSub = oldAge == null ? 'No Bluetooth reading yet' : `Last reading ${ago(oldAge)}`;
  const SQ = unreachable || stale ? {} : clashView(seqView());
  const unitName = S.unit && S.unit.name && S.unit.name !== S.unit.model ? S.unit.name : '';
  const unitLabel = [codeOf(S.unit), unitName].filter(Boolean).join(' · ');
  // with "All units" selected (units.js), the header speaks for the whole site
  const allLabel = window.PNUT_SITE_LABEL;
  document.title = `${allLabel || site.name + (unitLabel ? ' · ' + unitLabel : '')} · Pecron`;
  $('siteName').textContent = allLabel || site.name + (unitLabel ? ' · ' + unitLabel : '');
  if (!allLabel) {
    $('siteDot').style.background = first ? INIT_COLOR : stale ? 'var(--critical)' : S.mode === 'on_battery' ? 'var(--warning)' : 'var(--good)';
    $('siteLine').textContent = first ? 'Initializing' : old ? (unreachable ? 'Node unreachable' : 'No Bluetooth data') : `${S.mode === 'on_battery' ? 'On battery' : g.present ? 'Online · grid' : g.present === false ? 'Grid down' : 'Grid unknown'} · ${bleOld ? 'load not current' : fmt(pw.load_w) + '\u00a0W'}`;
  }
  $('nodeName').textContent = `node ${S.pi.host || ''} · ${S.pi.ip || ''}`;

  // which unit this page shows: its name with the short code beside it
  let ident = $('unitIdent');
  if (!ident) {
    ident = document.createElement('div'); ident.id = 'unitIdent';
    ident.style.cssText = 'display:flex;flex-wrap:wrap;align-items:center;gap:4px 8px;margin-bottom:6px;overflow-wrap:anywhere';
    $('stateBadge').closest('.state').before(ident);
  }
  ident.innerHTML = `<b style="font-size:15px">${esc(S.unit?.name || S.unit?.model || '')}</b>${codeOf(S.unit) ? `<span class="utag" title="Short code">${esc(codeOf(S.unit))}</span>` : ''}`;

  renderProtection(!stale && !statusFailed);

  // status
  const badge = $('stateBadge');
  if (unreachable) { badge.style.background = 'var(--critical)'; badge.textContent = '✕ NODE UNREACHABLE'; }
  else if (first && !SQ.badge) initBadge();
  else if (stale) { badge.style.background = 'var(--critical)'; badge.textContent = '✕ NO DATA'; }
  else if (SQ.badge) { badge.style.background = SQ.badge[1]; badge.style.color = SQ.badge[2] || '#fff'; badge.textContent = SQ.badge[0]; }
  else if (S.mode === 'on_battery') { badge.style.background = 'var(--warning)'; badge.style.color = '#0b0b0b'; badge.textContent = '⚠ ON BATTERY'; }
  else if (g.present == null) { badge.style.background = 'var(--warning)'; badge.style.color = '#111'; badge.textContent = '⚠ GRID UNKNOWN'; }
  else { badge.style.background = 'var(--good)'; badge.style.color = '#fff'; badge.textContent = '✓ OK'; }
  $('stateText').textContent = unreachable ? `Showing the last data, from ${ago(S.dash.age_s)} · the node keeps logging and this fills in when it's back` : first && !SQ.text ? INIT_TEXT : old ? (oldAge == null ? 'Waiting for the first Bluetooth reading' : `Bluetooth is not answering · last reading ${ago(oldAge)}`) : stale ? 'Both data links are down' : SQ.text ? SQ.text : S.mode === 'on_battery' ? `On battery for ${dur(S.outage?.seconds)}` :
    g.present && g.ups_mode ? 'Online · grid · UPS passthrough' : g.present ? 'Online · grid · grid present' : g.present === false ? 'Grid down' : 'Grid unknown · waiting for a Bluetooth reading';
  // last outage (or the live one), always visible on the Overview
  const lo = S.last_outage, ev = lo && EVENTS.find(e => e.type === 'grid_back' && e.ts === lo.ts);
  const when = ts => { const d = new Date(ts); return d.toLocaleDateString('en-US', { month: 'short', day: 'numeric' }) + ' ' + ts.slice(11, 16); };
  $('lastOut').innerHTML = SQ.line ? SQ.line + protLine() : (S.outage
    ? `<b>Outage now:</b> on battery since ${S.outage.since.slice(11, 16)} · ${dur(S.outage.seconds)} so far · lowest ${fmt(S.outage.min_v, 2)}\u00a0V${lowCell(S.outage.min_cell)}`
    : lo ? `<b>Last outage:</b> ${when(lo.since || lo.ts)} · lasted ${dur(lo.seconds)} · lowest ${fmt(lo.min_v, 2)}\u00a0V${lowCell(lo.min_cell)}${ev && ev.manual ? ' · <span class="pill" style="border:1px solid var(--border);color:var(--ink)">manual</span>' : ''}`
    : '<b>Last outage:</b> none recorded yet') + protLine();
  const step = SQ.step != null ? SQ.step : S.mode === 'on_battery' ? 1 : old ? (S.outage ? 1 : -1) : 0;
  // each step shows the condition that moves the unit into it
  const sub = [g.present && g.ups_mode ? 'Grid passthrough' : g.present ? 'Grid present' : g.present === false ? 'Grid down' : 'Grid unknown',
    S.outage ? dur(S.outage.seconds) + ' so far' : 'When the grid drops',
    PL ? { html: PL.groups.map(g => `<span style="white-space:nowrap">${esc(g.label)} at ${fmt(g.wh)}\u00a0Wh</span>`).join('<br>') } : 'Threshold not set yet',
    PL ? `At ${fmt(PL.cut_wh)}\u00a0Wh left` + (PL.cut_cell_v && !bleOnly ? ` or a cell at ${fmt(PL.cut_cell_v, 2)}\u00a0V` : '') : 'Reserve not set yet',
    `${fmt(thr.restore_min)}\u00a0min of steady grid`,
    'Automatic'];   // no minimum charge (ac_on_min_pct isn't supported: Neon QA 2026-12-21)
  if (practiceStop()) sub[2] = PL?.groups?.length ? { html: 'Practice only<br>' + sub[2].html } : 'Not set up';
  if (practiceAc()) {
    sub[3] = PL?.cut_wh != null ? { html: 'Practice only<br>' + esc(sub[3]) } : 'Not controlled here';
    sub[4] = 'When grid power returns';
    sub[5] = 'By hand, not automatic';
  } else if (monitorOnly() && thr.restore_min == null) sub[4] = 'When grid power is steady';
  Object.assign(sub, SQ.sub || {});
  $('steps').innerHTML = STEPS.map((s, i) => `<div class="step ${i === step ? 'cur ' + (SQ.cls || '') : i < step ? 'done' : ''}"><b>${s}</b><small>${sub[i] && sub[i].html ? sub[i].html : esc(sub[i])}</small></div>`).join('');

  // tiles
  const est = bat.charge?.total_pct;
  const frac = est != null ? est / 100 : 0;
  const practice = practiceStop();
  const margin = PL && PL.to_first_wh != null ? `${fmt(Math.max(0, PL.to_first_wh))}\u00a0Wh above ${esc(PL.groups[0]?.label || 'shutdown').toLowerCase()} ${practice ? 'practice point' : 'shutdown'}` : practice ? 'Practice sizing not set' : 'Shutdown threshold not set yet';
  const host = packs.find(p => packBus(p) === 255);
  let tiles = [
    ['Battery voltage', bat.v ? fmt(bat.v, 2) + '\u00a0V' : '–', `<div class="meter" title="Estimated charge, counted from RS485 current since the last full charge"><i style="width:${Math.max(0, Math.min(1, frac)) * 100}%"></i></div>${est != null ? 'Estimated charge ' + fmt(est, 0) + '\u00a0%' : 'Charge estimate waiting for a full charge'} · ${margin}`],
    ['Lowest cell', bat.cell_min ? fmt(bat.cell_min / 1000, 3) + '\u00a0V' : '–', bat.low ? `${esc(packLabel(bat.low.pack))} #${bat.low.cell} · spread ${bat.cell_max - bat.cell_min}\u00a0mV` : 'Waiting for RS485'],
    ['Load', fmt(pw.load_w) + '\u00a0W', `AC out ${fmt(pw.ac_v)}\u00a0V · ${fmt(pw.ac_hz)}\u00a0Hz`],
    ['Grid in', fmt(pw.in_w) + '\u00a0W', g.present ? (pw.in_w ? 'Charging and/or passthrough' : 'Grid present, not drawing') : g.present === false ? 'No grid' : 'Grid unknown'],
    skipTile() || (PL && PL.to_first_h != null
      ? [`${practice ? 'Practice: until' : 'Until'} ${esc(PL.groups[0]?.label || 'shutdown').toLowerCase()} shutdown`, PL.to_first_wh <= 0 ? 'now' : (PL.to_first_h >= 1 ? fmt(PL.to_first_h, 1) + '\u00a0h' : fmt(PL.to_first_h * 60) + '\u00a0min'),
         `${fmt(Math.max(0, PL.to_first_wh))}\u00a0Wh at ${S.mode === 'on_battery' ? 'the current load' : thr.full_load_w == null ? 'full load' : `about ${fmt(thr.full_load_w)}\u00a0W`}${practice ? ' · nothing is shut down' : thr.network_hold_h == null ? '' : ` · then ${fmt(thr.network_hold_h)}\u00a0h of network to the AC cut`}`]
      : practice ? ['Practice shutdown', '–', PL?.groups?.length ? 'Waiting for a charge reading' : 'Practice sizing not set · nothing is shut down']
      : ['Until shutdown threshold', '–', PL ? 'Waiting for a full charge (charge estimate)' : 'Thresholds not set']),
    ['Reported SoC', fmt(bat.soc_ble) + '\u00a0%', `Pecron’s figure, not used for shutdown${host ? ' · host ' + host.soc + '\u00a0%' : ''}`],
  ];
  if (bleOnly) tiles = bleTiles(tiles, margin);
  // without a node every tile is old; without Bluetooth only its own readings are (RS485 keeps the rest current)
  const tileOld = l => old || unreachable || (bleOld && ['Load', 'Grid in', 'Reported SoC'].includes(l));
  for (const t of tiles) if (tileOld(t[0])) t[2] = t[1].startsWith('–') && oldAge != null ? 'No current reading' : oldSub;
  $('tiles').innerHTML = tiles.map(([l, v, s]) => `<div class="card tile${tileOld(l) ? ' old' : ''}"><div class="label">${l}</div><div class="val">${v}</div><div class="sub">${s}</div></div>`).join('');

  // cells
  const all = packs.flatMap(p => p.cells);
  const [clo, chi] = all.length ? cellScale(all) : [0, 1];
  const lowOf = p => p.cells.indexOf(Math.min(...p.cells)) + 1;
  const wait = '<div class="muted">Waiting for RS485 data</div>';
  const chg = bat.charge || {};
  $('scaleNote').textContent = `Estimated charge = current counted since each pack's last full charge. Reported SoC is Pecron's own figure, for reference only.`;
  $('packCards').innerHTML = packs.length ? packs.map(p => { const pmn = Math.min(...p.cells), pmx = Math.max(...p.cells), lc = lowOf(p);
    return `<div class="card"><h3><span>${esc(packLabel(p))} <span class="unit">· ${fmt(p.pack_mv / 1000, 3)}\u00a0V</span></span> <small>${p.est_pct != null ? 'est. ' + fmt(p.est_pct, 0) + '\u00a0% · ' : ''}reported ${p.soc}\u00a0%</small></h3>${cellBars(p, clo, chi, lc, true)}
      <div class="kv" style="margin-top:8px">${kv([['Lowest / highest', `${cellV(pmn)} (cell ${lc}) / ${cellV(pmx)}`], ['Spread', `${pmx - pmn}\u00a0mV`], ['Current', `${p.cur_a > 0 ? 'discharging' : p.cur_a < 0 ? 'charging' : 'idle'} ${fmt(Math.abs(p.cur_a), 2)}\u00a0A`], ['Temps', `${p.temps_c.join(' / ')}\u00a0°C`]])}</div></div>`; }).join('') : `<div class="card">${wait}</div>`;
  $('cellSummary').textContent = !all.length ? '' : !bat.low ? 'Last readings · waiting for fresh RS485 data' : `lowest ${packLabel(bat.low.pack)} #${bat.low.cell} ${cellV(bat.cell_min)} · spread ${bat.cell_max - bat.cell_min}\u00a0mV · ${all.length} cells`;
  $('cellAge').textContent = `RS485 ${ago(L.rs485.age_s)} · bar scale ${fmt(clo / 1000, 2)}–${fmt(chi / 1000, 2)}\u00a0V per cell (floor ${fmt(CELL_FLOOR / 1000, 2)}\u00a0V, from the rundown test)`;
  $('packTable').innerHTML = `<tr><th>Pack</th><th class="r">Voltage</th><th class="r">Current</th><th class="r">Hottest</th><th class="r">Min / max cell</th><th class="r">Reported SoC RS485 / BLE</th><th style="width:40%">Estimated charge · balance</th></tr>` +
    packs.map(p => { const b = packBle(p); return `<tr><td><b>${esc(packFixed(packLabel(p)))}</b></td><td class="r">${fmt(p.pack_mv / 1000, 3)}\u00a0V</td><td class="r" title="raw ${p.cur_raw} · + = discharge">${p.cur_a > 0 ? '−' : '+'}${fmt(Math.abs(p.cur_a), 2)}\u00a0A</td><td class="r" title="sensors ${p.temps_c.join(' / ')}\u00a0°C">${p.hottest}</td><td class="r">${cellV(Math.min(...p.cells))} / ${cellV(Math.max(...p.cells))}</td><td class="r">${p.soc} / ${fmt(b.soc)}\u00a0%</td><td>${gauge(p)}</td></tr>`; }).join('') || `<tr><td colspan="7" class="muted">Waiting for RS485 data</td></tr>`;
  if (bleOnly) blePacks(old, oldSub); else packMobile(packs, chg);

  // output cards: AC (its controls come from control.js) and DC (read-only everywhere)
  const sw = S.switches;
  const acBad = acClash(), dcBad = dcClash();
  // An old reading never gets an ON or OFF badge: the state is unknown and the last reading is named as such.
  const outputLine = (bad, on, last, reading) => {
    const [text, color] = bad ? ['⚠ READINGS CONFLICT', 'var(--warning)'] : bleOld || on == null ? ['? UNKNOWN', '#5a5a5a'] : on ? ['✓ ON', 'var(--good)'] : ['✕ OFF', 'var(--critical)'];
    const note = bleOld ? (oldAge == null ? 'waiting for Bluetooth' : oldSub + (bad || last == null ? ':' : `: switch ${last ? 'on' : 'off'} ·`)) : !bad && on == null ? 'switch reading unavailable ·' : '';
    return `<div class="outline"><span class="badge" style="${bad ? 'color:#111;' : ''}background:${color}">${text}</span><span class="muted">${note}${bleOld && oldAge == null ? '' : ' ' + reading}</span></div>`;
  };
  $('acCard').innerHTML = outputLine(acBad, sw.ac, unreachable ? sw.ac : sw.ac_last, `${fmt(pw.load_w)}\u00a0W · ${fmt(pw.ac_v)}\u00a0V · ${fmt(pw.ac_hz)}\u00a0Hz`)
    + (acBad ? clashBox('<b>The AC switch reads off, but output is detected.</b> The AC state isn\'t confirmed. Treat the outlets as live.') : '')
    + (window.PNUT_AC ? window.PNUT_AC.card(S) : '');
  $('dcCard').innerHTML = outputLine(dcBad, sw.dc, unreachable ? sw.dc : null, pw.dc_out_w == null ? 'power reading unavailable' : `${fmt(pw.dc_out_w)}\u00a0W total`)
    + (dcBad ? clashBox('<b>The DC switch reads off, but DC power is being drawn.</b> The DC state isn\'t confirmed.') : '')
    + `<div class="ro">All connected DC devices together${D ? ' · never changed from here' : ''}</div>`;
  if (!D && monitorOnly()) document.querySelector('#acCard')?.closest('.card')?.querySelector('h3 small')?.replaceChildren(document.createTextNode('monitoring only'));
  if (D) document.querySelector('#acCard')?.closest('.card')?.querySelector('h3 small')?.replaceChildren(document.createTextNode(`you: ${D.role}`));

  const piFlags = piPowerText(S.pi.throttled);
  const piTemp = S.pi.temp_c == null || S.pi.temp_c === '' ? '–' : esc(S.pi.temp_c) + '\u00a0°C';
  $('links').innerHTML = kv([
    ['RS485', bleOnly ? 'not installed' : `${L.rs485.ok ? '✓' : '✕'} ${ago(L.rs485.age_s)} · ${fmt(L.rs485.replies)} replies`],
    ['Bluetooth', `${L.ble.ok ? '✓' : '✕'} ${ago(L.ble.age_s)} · session ${L.ble.session_s ? dur(L.ble.session_s) : '–'}`],
    ['NUT server', L.nut && L.nut.enabled
      ? `✓ port ${L.nut.port} · ${nutClientText(L.nut)}`
        + (S.shutdown ? ` · ${S.shutdown.armed.nut ? 'armed' : 'not armed (logs only)'}` : '')
      : 'not set up yet'],
    ...(nutIds(S).length ? [['NUT IDs', nutIds(S).map(id => `<code class="nutid" style="display:block">${esc(id)}</code>`).join('')]] : []),
    ...(S.shutdown ? [['AC control', S.shutdown.armed.ac ? 'armed' : S.protection ? 'not armed' : monitorOnly() ? 'monitoring only' : 'not armed (logs only)']] : []),
  ]);
  renderPiUps(unreachable);
  renderPi();
  levelize(EVENTS);
  const selR = lvGet('recent'), shown = EVENTS.filter(e => selR.includes(e._lv));
  $('recentChips').innerHTML = lvChips('recent');
  $('recentEvents').innerHTML = shown.slice(0, 6).map(e => `<tr><td class="muted">${e.ts.slice(5, 16).replace('T', ' ')}</td><td class="lvcell">${lvDot(e._lv)}</td><td>${evName(e)} <span class="muted">${evDetail(e)}</span></td></tr>`).join('') || `<tr><td class="muted">${EVENTS.length ? 'No events at the chosen levels' : 'No events yet'}</td></tr>`;

  // events tab
  const selE = lvGet('events'), counts = {}, listed = EVENTS.filter(e => selE.includes(e._lv));
  EVENTS.forEach(e => counts[e._lv] = (counts[e._lv] || 0) + 1);
  $('eventChips').innerHTML = lvChips('events', counts) + `<span class="muted lvnote">${listed.length} of ${EVENTS.length} shown${Object.keys(LEVELS).filter(l => !selE.includes(l)).map(l => ' · ' + LEVELS[l] + ' hidden').join('')}</span>`;
  $('eventTable').innerHTML = `<tr><th>Time</th><th>Level</th><th>Event</th><th>Detail</th></tr>` + (listed.map(e => `<tr><td class="muted">${e.ts.replace('T', ' ')}</td><td class="lvname">${lvDot(e._lv)}${LEVELS[e._lv]}</td><td>${evName(e)}</td><td class="muted">${evDetail(e)}</td></tr>`).join('') || '<tr><td colspan="4" class="muted">No events at the chosen levels</td></tr>');

  // temps
  $('tempTable').innerHTML = `<tr><th>Pack</th><th class="r">Sensor 1</th><th class="r">Sensor 2</th><th class="r">Sensor 3</th></tr>` +
    packs.map(p => `<tr><td><b>${esc(packLabel(p))}</b></td>${p.temps_c.map(t => `<td class="r">${t}\u00a0°C</td>`).join('')}</tr>`).join('') +
    `<tr><td class="muted">Inverter</td><td class="r" colspan="3">${fmt(S.temps.inverter)}\u00a0°C (Bluetooth)</td></tr><tr><td class="muted">Battery</td><td class="r" colspan="3">${fmt(S.temps.battery)}\u00a0°C (Bluetooth)</td></tr>`;

  // power tab
  const today = DAILY[DAILY.length - 1] || {};
  const outs = EVENTS.filter(e => e.type === 'grid_back');
  const real = outs.filter(e => !e.manual);
  const longest = real.reduce((a, e) => Math.max(a, e.seconds || 0), 0);
  const sm = window.PNUT_SUMMARY;
  const perYear = sm && sm.days >= 7 ? `about ${fmt(sm.outages / sm.days * 365, 0)} per year (${sm.days}\u00a0days of data)` : 'Needs at least a week of data';
  $('powerTiles').innerHTML = [['Grid in now', fmt(pw.in_w) + '\u00a0W', bleOld ? oldSub : g.present ? 'Grid present' : g.present === false ? 'No grid' : 'Grid unknown'], ['AC out now', fmt(pw.load_w) + '\u00a0W', bleOld ? oldSub : `Total out ${fmt(pw.out_w)}\u00a0W`],
    ['Grid in today', fmt(today.in_kwh, 2) + '\u00a0kWh', `${fmt(today.minutes)}\u00a0minutes recorded`], ['AC out today', fmt(today.out_kwh, 2) + '\u00a0kWh', 'From 1-minute averages'],
    ['Outages recorded', String(real.length), D ? `${outs.length - real.length} manual, not counted · ${perYear}` : 'Since this node started'],
    ['Longest', real.length ? dur(longest) : '–', D ? 'Excluding manual outages' : 'Manual flags: main dashboard']]
    .map(([l, v, s]) => `<div class="card tile${bleOld && l.endsWith(' now') ? ' old' : ''}"><div class="label">${l}</div><div class="val">${v}</div><div class="sub">${s}</div></div>`).join('');
  $('acAge').classList.toggle('ble-only', !bleOld);   // a unit with RS485 shows the age only when these readings are old
  $('acAge').textContent = bleOld ? oldSub : `read ${ago(L.ble.age_s)}`;
  // Hybrid reports omit raw Bluetooth fields. Zero is an explicit disabled timer.
  const autoOff = S.ble_fields?.noastime_io;
  $('acDetail').innerHTML = kv([['AC output', `${fmt(pw.load_w)}\u00a0W · ${fmt(pw.ac_v)}\u00a0V · ${fmt(pw.ac_hz)}\u00a0Hz · PF ${fmt(pw.ac_pf, 2)}`], ['Grid input', `${fmt(pw.in_w)}\u00a0W`],
    ['Total output', `${fmt(pw.out_w)}\u00a0W`], ['UPS mode', g.ups_mode ? 'On (passthrough)' : 'Off'], ['Device status', fmt(g.device_status)],
    ['AC switch', acBad ? '<b>⚠ Conflict</b><br>Reads off, output detected' : sw.ac == null ? '–' : sw.ac ? 'On' : 'Off'], ['DC switch', dcBad ? '<b>⚠ Conflict</b><br>Reads off, DC power drawn' : sw.dc == null ? '–' : sw.dc ? 'On' : 'Off'], ['Auto-off timer', autoOff === 0 ? 'Disabled (0)' : fmt(autoOff)],
    ['Unit’s own estimate', `${fmt(pw.remain_min)}\u00a0min`], ['Inverter temp', `${fmt(S.temps.inverter)}\u00a0°C`],
    ...(bleOnly ? [['Battery temp', `${fmt(S.temps.battery)}\u00a0°C`]] : [])]);
  const flagCell = e => !D ? '' : `<td><label class="toggle"><input type="checkbox" data-ev="${e.id}" ${e.manual ? 'checked' : ''} ${D.canFlag ? '' : 'disabled'}> ${e.manual ? 'manual · ' + esc(e.manual_by || '') : ''}</label></td>`;
  $('outageTable').innerHTML = `<tr><th>Ended</th><th>Started</th><th class="r">Duration</th><th class="r">Lowest V</th>${bleOnly ? '' : '<th class="r">Lowest cell</th>'}${D ? '<th>Manual</th>' : ''}</tr>` +
    (outs.map(e => `<tr><td>${e.ts.replace('T', ' ').slice(0, 16)}</td><td>${(e.since || '').replace('T', ' ').slice(0, 16)}</td><td class="r">${dur(e.seconds)}</td><td class="r">${fmt(e.min_v, 2)}\u00a0V</td>${bleOnly ? '' : `<td class="r">${cellV(e.min_cell)}</td>`}${flagCell(e)}</tr>`).join('') || '<tr><td colspan="6" class="muted">No outages recorded yet</td></tr>');
  $('outageTable').onchange = async ev => {
    const id = ev.target.dataset.ev; if (!id || !D) return;
    const r = await D.flag(id, ev.target.checked);
    if (r.ok) window.batteryData?.invalidate();
    if (!r.ok) { alert((await r.json()).error || 'Could not save'); }
    pollEvents();
  };

  // diagnostics
  $('busStats').innerHTML = kv([['Port', 'USB adapter · 115200 8N1 · listen only'], ['Replies', fmt(L.rs485.replies)], ['Polls seen', fmt(L.rs485.requests)],
    ['Polled addresses', esc((L.rs485.polled || []).join(', '))], ['Answering', esc((L.rs485.answered || []).join(', '))], ['Bytes skipped', fmt(L.rs485.crc_skipped)], ['Last reply', ago(L.rs485.age_s)]]);
  $('bleStats').innerHTML = kv([['Device', esc(L.ble.name)], ['Connected', L.ble.connected ? 'yes' : 'no'], ['Session', L.ble.session_s ? dur(L.ble.session_s) : '–'],
    ['Reads', fmt(L.ble.reads)], ['Connects', fmt(L.ble.connects)], ['Failed connects', fmt(L.ble.failures)], ['Last read', ago(L.ble.age_s)]]);
  $('piStats').innerHTML = kv([['Host', esc(S.pi.host)], ['IP', esc(S.pi.ip)], ['CPU temp', piTemp], ['Power status', piFlags], ['Power flags', esc(S.pi.throttled || '–')],
    ['Uptime', dur(S.pi.uptime_s)], ['Disk', `${S.pi.disk_used_gb} of ${S.pi.disk_total_gb}\u00a0GB`], ['Node data', `${S.pi.data_mb}\u00a0MB`], ['Node up', dur(S.node.uptime_s)],
    ['Node version', esc(S.node.version || '–')], ...(D ? [['Dashboard version', esc(D.version || '–')]] : [])]);
  // version line: which files each side runs; on the dashboard, flags a page copy that differs from the node's
  const pageDiff = D && D.page && S.node.page && D.page !== S.node.page;
  $('verLine').innerHTML = (D ? `dashboard ${esc(D.version || '–')} · ` : '') + `node ${esc(S.node.version || '–')}` +
    (pageDiff ? ` · <span class="verwarn">page files differ from the node (dashboard ${esc(D.page)}, node ${esc(S.node.page)})</span>` : '');
  $('raw').textContent = (S.packs || []).map(p => `${p.name.padEnd(5)} ${p.raw}`).join('\n') || 'No frames yet';
  $('unknowns').innerHTML = kv(packs.flatMap(p => [[`${p.name} current bytes`, `<code>${p.cur_raw}</code>`], [`${p.name}\u00a0bytes 41-49`, `<code>${p.tail}</code>`]]));
  $('bleAge').textContent = `last read ${ago(L.ble.age_s)}`;
  $('bleFields').textContent = S.ble_fields == null ? '–' : JSON.stringify(S.ble_fields, null, 1);
  window.batteryHistory?.refresh();
}

// Individual pack voltages are minute averages in mV. A step skips records, it doesn't average a bucket.
const cellView = { pack: '', scale: 'reserve' };
// An explicit null plan disables the reserve. Only older payloads omit the plan.
function cellReserve() {
  const v = S?.plan === undefined ? S?.thresholds?.reserve_cell_v : S.plan?.cut_cell_v;
  return Number.isFinite(v) && v > 0 ? v : null;
}
function cellStatusKey() {
  return JSON.stringify([cellReserve(), ...(S?.packs || []).filter(p => p.cells?.length).map(p => [p.addr, p.name])]);
}
function renderCells() {
  cellView.status = cellStatusKey();
  const el = $('chCells'), pack = $('cellPack'), pick = $('cellPick');
  const names = new Set((S?.packs || []).filter(p => p.cells?.length).map(p => p.name));
  for (const row of HIST) for (const key of Object.keys(row.cells || {})) names.add(key);
  const packNames = packSort([...names]), labels = packLabels(packNames);
  if (pack.options.length !== packNames.length || packNames.some((name, i) => pack.options[i].value !== name || pack.options[i].text !== labels.get(name)))
    pack.replaceChildren(...packNames.map(name => new Option(labels.get(name), name)));
  // Keep the selection through a range change, even for a pack present only in history.
  if (names.has(cellView.pack)) pack.value = cellView.pack;
  else if (HIST.length) cellView.pack = pack.value;
  const name = pack.value, cell = pick.value === '' ? null : +pick.value;
  const reserve = cellReserve();
  const zoom = reserve == null || cellView.scale === 'zoom';
  for (const b of $('cellScale').querySelectorAll('button')) {
    const on = (b.dataset.scale === 'zoom') === zoom;
    b.disabled = reserve == null && b.dataset.scale === 'reserve';
    b.classList.toggle('on', on);
    b.setAttribute('aria-pressed', on);
  }
  const label = reserve == null ? 'AC reserve voltage unavailable' : (practiceAc() ? 'Practice AC reserve ' : 'AC reserve ') + fmt(reserve, 3) + '\u00a0V';
  const step = historyStep(range), {rows, options} = timeline(HIST, step);
  const grouped = HIST[0]?.step > 1;
  let low = null, last = null, min = Infinity, max = -Infinity, count = 0, reused = 0;
  for (const [i, row] of rows.entries()) {
    // minute_cells carries readings forward for continuity. Keep drawing them,
    // but only a fresh sample can establish a new low and its timestamp.
    const values = row.cells?.[name], stats = row.cell_stats?.[name];
    row.v = [];
    row.reused = stats ? !stats.fresh : row.n > 0 && !row.cell_min;
    if (!Array.isArray(values)) continue;
    for (let c = 0; c < 16; c++) {
      const raw = values[c];
      // Keep the preceding average through adjacent held windows. A gap or
      // legacy stride breaks continuity, so only the stored fallback applies.
      const v = row.reused && (step === 1 || grouped) ? rows[i - 1]?.v?.[c] ?? raw : raw;
      if (!Number.isFinite(v) || v <= 0 || v >= 10000) continue;
      row.v[c] = v;
      if (row.lo == null || v < row.v[row.lo]) row.lo = c;
      if (row.hi == null || v > row.v[row.hi]) row.hi = c;
      const lower = stats?.lo[c] ?? v, upper = stats?.hi[c] ?? v;
      min = Math.min(min, lower); max = Math.max(max, upper);
      if (!row.reused && (cell == null || c === cell) && (!low || lower < low.v))
        low = {v:lower, c, t:row.t + (stats?.at[c] ?? 0) * 60000, i};
    }
    if (row.lo != null) last = row;
    if (cell == null ? row.lo != null : row.v[cell] != null) {
      count += stats ? stats.fresh + stats.reused : 1;
      reused += stats ? stats.reused : +row.reused;
    }
  }
  const sum = $('cellSum'), legend = $('cellLegend');
  const detail = step === 1 ? 'One-minute averages can hide brief dips.' : grouped
    ? `${step}-minute averages with minimum and maximum. The low uses fresh one-minute averages.`
    : `One minute in every ${step} shown. These averages can miss brief dips.`;
  const note = reserve == null ? 'No AC reserve voltage supplied.' : practiceAc() ?
    'The AC reserve is for practice only: the AC output is not switched there. The bottom of the scale is only a display limit.' :
    'The AC reserve is today’s cutoff setting for the lowest live cell during an outage. The bottom of the scale is only a display limit.';
  const carried = reused ? 'Carried-forward points repeat an earlier reading and never set the low. ' : '';
  $('cellsNote').textContent = carried + detail + ' ' + note;
  if (!count) {
    const message = histFailed ? 'Cell history is unavailable right now' : histSeq && histHours == null
      ? 'Loading cell history…' : 'No cell readings in this range';
    sum.innerHTML = `<div>${label}</div>`;
    legend.replaceChildren();
    el._draw = null;
    el.innerHTML = `<div class="muted" style="height:150px;display:flex;align-items:center;justify-content:center;text-align:center">${message}</div>`;
    return;
  }
  const stamp = t => new Date(t).toISOString().slice(5, 16).replace('T', ' ');
  const voltage = mv => mv == null || Number.isInteger(mv) ? cellV(mv) : fmt(mv / 1000, 4) + '\u00a0V';
  const delta = reserve == null || !low ? null : Math.round((low.v - reserve * 1000) * 10) / 10;
  const margin = delta == null ? label : delta === 0 ? 'At ' + label :
    fmt(Math.abs(delta), Number.isInteger(delta) ? 0 : 1) + '\u00a0mV ' + (delta > 0 ? 'above ' : 'below ') + label;
  const expected = grouped ? range * 60 : Math.ceil(range * 60 / step);
  const fresh = count - reused;
  const coverage = reused || fresh < 0.98 * expected
    ? `<br><span class="muted">${fmt(fresh)} of ~${fmt(expected)} fresh${reused ? ' · ' + fmt(reused) + ' carried forward' : ''}</span>` : '';
  const lowLabel = step === 1 || grouped ? 'Lowest fresh average' : 'Lowest fresh sample';
  sum.innerHTML = low ? `<div><span class="muted">${lowLabel}</span><b>${voltage(low.v)}</b></div>
    <div><strong>Cell ${low.c + 1}</strong> · ${stamp(low.t)}<br>${margin}${coverage}</div>` :
    `<div>Only carried-forward readings in this range<br>${label}${coverage}</div>`;

  const series = Array.from({length:16}, (_, c) => ({c, v: rows.map(r => r.v[c] == null ? null : r.v[c] / 1000)}));
  if (grouped) for (const s of series) {
    for (const [key, stat] of [['min','lo'],['max','hi']]) s[key] = rows.map(r => {
      const value = r.cell_stats?.[name]?.[stat][s.c];
      return value == null ? null : value / 1000;
    });
  }
  const blue = 'var(--series-1)', red = 'var(--critical)', gray = 'var(--ink-2)';
  const key = (color, text) => `<span><span class="sw" style="background:${color}"></span>${text}</span>`;
  const highlight = cell != null ? [{c:cell, color:blue, w:3}] :
    [{c:last.hi, color:blue}, {c:last.lo, color:red}];
  const data = series.filter(s => !highlight.some(h => h.c === s.c))
    .map(s => ({...s, color:gray, w:1, op:0.55}));
  for (const h of highlight) data.push({...series[h.c], ...h});
  if (low) data.push({dots:true, color:'var(--ink)', v:rows.map((_, i) => i === low.i ? low.v / 1000 : null)});
  legend.innerHTML = (cell != null ? key(blue, 'Cell ' + (cell + 1)) :
    key(red, (last.reused ? 'Carried low' : 'Latest low') + ' · cell ' + (last.lo + 1)) +
    key(blue, (last.reused ? 'Carried high' : 'Latest high') + ' · cell ' + (last.hi + 1))) +
    key(gray, 'Other cells') + (low ? `<span><span class="lowdot"></span>${lowLabel}</span>` : '') +
    (reserve == null ? '' : '<span><span class="dash"></span>AC reserve</span>');

  if (options.bands.length) legend.insertAdjacentHTML('beforeend', key('var(--band)', 'Grid outage'));
  const pad = Math.max(0, (20 - (max - min)) / 2);
  lineChart(el, data, {
    ...options, lowIndex: low?.i, tickDec: 3, minStep: 0.001, lo: (min - pad) / 1000, hiMin: (max + pad) / 1000,
    ref: reserve, refColor: 'var(--ink)', refLabel: reserve == null ? '' : label, zoom,
    tipFn: i => {
      const r = rows[i];
      if (r?.lo == null) return 'No reading';
      const source = r.reused ? 'Carried forward<br>' : '';
      const stats = r.cell_stats?.[name];
      if (cell != null) {
        const span = stats?.lo[cell] != null ? `<br>${voltage(stats.lo[cell])} – ${voltage(stats.hi[cell])}` : '';
        return source + `Cell ${cell + 1} · ${voltage(r.v[cell])}` + span;
      }
      if (stats?.fresh) {
        const lo = Math.min(...stats.lo.filter(Number.isFinite)), hi = Math.max(...stats.hi.filter(Number.isFinite));
        return `Window low · cell ${stats.lo.indexOf(lo) + 1} · ${voltage(lo)}<br>Window high · cell ${stats.hi.indexOf(hi) + 1} · ${voltage(hi)}<br>Spread of averages ${fmt(r.v[r.hi] - r.v[r.lo], 1)}\u00a0mV`;
      }
      return source + `Lowest · cell ${r.lo + 1} · ${voltage(r.v[r.lo])}<br>Highest · cell ${r.hi + 1} · ${voltage(r.v[r.hi])}<br>Spread ${fmt(r.v[r.hi] - r.v[r.lo], 1)}\u00a0mV`;
    }
  });
}

// All history panels share the same minute slots, including gaps and outage offsets.
// Interpret node-local wall times without applying the viewer's timezone.
const historyTime = ts => Date.parse(String(ts ?? '').slice(0, 19) + 'Z');
const historyDay = t => new Date(t).toLocaleDateString('en-US', { month: 'short', day: 'numeric', timeZone: 'UTC' }).replace(' ', '\u00a0');
const historyClock = t => new Date(t).toISOString().slice(11, 16);
const historyStamp = t => historyDay(t) + ', ' + historyClock(t);
function timeTicks(rows, W) {
  const n = rows.length; if (!n) return [];
  const H = 3600e3, plot = W - 56, t0 = rows[0].t, t1 = rows[n - 1].t, out = [];
  const max = Math.max(2, Math.min(8, Math.floor(plot / 62)));
  const step = [.25, .5, 1, 2, 3, 6, 12, 24, 48, 72, 120, 168, 240, 360].map(h => h * H).find(s => (t1 - t0) / s <= max) || 720 * H;
  for (let t = Math.ceil(t0 / step) * step, i = 0; t <= t1; t += step) {
    while (rows[i].t < t) i++;
    if (plot * (n - 1 - i) / Math.max(1, n - 1) < 12) break;   // would be cut off at the right edge
    out.push([i, t % (24 * H) === 0 ? historyDay(t) : historyClock(t)]);
  }
  return out.length ? out : [[0, historyClock(t0)]];
}
function timeline(source, minutes) {
  const rows = [], bands = [], step = minutes * 60000;
  for (const r of source) {
    const t = historyTime(r.ts);
    if (!Number.isFinite(t)) continue;
    const prev = rows.at(-1)?.t;
    if (prev != null) {
      const missing = Math.min(1500, Math.round((t - prev) / step) - 1);
      for (let j = 1; j <= missing; j++) rows.push({t: prev + j * step});
    }
    const i = rows.length;
    rows.push({...r, t});
    const outages = r.off ?? (r.grid?.[1] === 0 ? [[0, minutes]] : []);
    for (const [a,b] of outages) {
      const start = i + a / minutes, end = i + b / minutes;
      if (bands.length && bands.at(-1)[1] === start) bands.at(-1)[1] = end;
      else bands.push([start, end]);
    }
  }
  const xlabels = W => timeTicks(rows, W);
  const xfmt = i => rows[i] ? historyStamp(rows[i].t) : '';
  return {rows, step, options:{bands, xlabels, xfmt, bridge:Math.floor(5 / minutes)}};
}

function historySeries(rows, key, name, color) {
  const values = k => rows.map(r => Number.isFinite(r[key]?.[k]) ? r[key][k] : null);
  return {name, color, v:values(0), min:values(1), max:values(2)};
}
function seriesTip(series, i, unit, decimals = 0) {
  return series.map(d => {
    const avg = d.v[i], lo = d.min[i], hi = d.max[i];
    const span = lo != null && hi != null && lo !== hi ? ` (${fmt(lo, decimals)}–${fmt(hi, decimals)})` : '';
    return esc(d.name) + ' · ' + (avg == null ? 'No reading' : fmt(avg, decimals) + span + '\u00a0' + unit);
  }).join('<br>');
}
function scaleControl(group, redraw) {
  group.onclick = e => {
    const button = e.target.closest('button[data-scale]');
    if (!button) return;
    for (const b of group.querySelectorAll('button')) {
      b.classList.toggle('on', b === button);
      b.setAttribute('aria-pressed', b === button);
    }
    redraw();
  };
}
const fullScale = id => $(id).querySelector('.on')?.dataset.scale === 'full';
async function pollBatteryIndex() {
  if (!window.batteryData || !window.batteryHistory) return;
  try { batteryIndex = await window.batteryData.summary(); }
  catch { batteryIndex = null; }
  renderHistory();
}
let batteryIndex;
function renderHistory() {
  const minutes = historyStep(range), {rows, options} = timeline(HIST, minutes);
  const full = fullScale('histScale'), blue = 'var(--series-1)', orange = 'var(--series-2)';
  const chart = (id, series, unit, dec, scale) => lineChart($(id), series, {
    ...options, ...scale, linked:true, tipFn:i => seriesTip(series, i, unit, dec)
  });
  const volts = [historySeries(rows, 'batt_v', 'Battery', blue)];
  const kept = [batteryIndex?.kept];
  chart('chV', volts, 'V', 2, voltageScale(volts, full, kept));
  voltageCaption($('keepV'), kept);
  if (!noRs() && $('hcText') && $('hCov')) {
    const src = batteryIndex?.sources.slice(-range*60);
    $('hcText').textContent = '';
    $('hCov').replaceChildren();
    if (src) {
      const measured = src.split('0').length-1, carried = src.split('1').length-1;
      if (window.batteryHistory) $('hcText').innerHTML = 'Battery readings · ' +
        batteryHistory.covText([measured, carried, src.length-measured-carried]);
      window.batteryHistory?.strip($('hCov'), src, 0, src.length, false);
    } else { $('hCov')._draw = null; $('hcText').textContent = batteryIndex === undefined ? 'Loading coverage…' : 'Coverage unavailable'; }
  }
  const power = [historySeries(rows, 'in_w', 'Grid in', orange), historySeries(rows, 'load_w', 'Load', blue)];
  // Load last: its dot sits on top of the grid diamond when the two meet.
  const peaks = [['grid', 'Peak grid in', historyPeak(rows, 'in_w', 'grid_peak_ts')],
    ['load', 'Peak load', historyPeak(rows, 'load_w', 'peak_ts')]];
  const marks = peaks.map(([kind, , p]) => ({peak:kind, v:rows.map(r => r === p?.r ? p.w : null)}));
  lineChart($('chW'), [...power, ...marks], {...options, ...powerScale(power, full, [1800,2000,2800,3200]), linked:true,
    yGap:12, padT:12, padB:28, // room for a peak diamond on the top or zero line
    tipFn:i => seriesTip([power[1], power[0]], i, 'W')});
  $('loadPeak').innerHTML = !peaks.some(([, , p]) => p) ? '' : [...peaks].reverse().map(([kind, label, p]) =>
    `<div><svg viewBox="0 0 22 22" width="22" height="22" aria-hidden="true">${peakShape(kind, 11, 11)}</svg><div>${label} ` +
    (p ? `<b>${fmt(p.w)}\u00a0W</b> ${p.prefix} <span>${p.when}</span>` : '· <span>No readings</span>') + '</div></div>').join(' ');
  const sensors = rows.map(r => r.hot_c ?? hottestPack(r));
  const temps = [historySeries(sensors.map(hot => ({hot})), 'hot', 'Hottest pack', blue),
    historySeries(rows, 'inv_t', 'Inverter', orange)];
  if (noRs()) temps.shift();
  chart('chC', temps, '°C', 1, full ? {lo:0, hiMin:60, minStep:1} : fitScale(temps, 20, 1));
  piTrends($('chPi'), rows, options, full);
  renderPi();
  const samples = HIST.reduce((sum,r) => sum + (r.minutes || 1), 0);
  const sampled = minutes > 1 && !(HIST[0]?.step > 1);
  $('histNote').textContent = !samples ? '' : sampled
    ? `One minute in every ${minutes} · ${fmt(samples)} of ${fmt(Math.ceil(range * 60 / minutes))} samples shown`
    : `${minutes}-minute averages · ${fmt(samples)} of ${fmt(range * 60)} minutes recorded`;
  renderEst();
  renderSpread();
  renderCells();
  barChart($('chEnergy'), DAILY.map(d => d.day.slice(5).replace('-', '/')), [{ name: 'Grid in', color: blue, v: DAILY.map(d => d.in_kwh) }, { name: 'AC out', color: orange, v: DAILY.map(d => d.out_kwh) }]);
  window.batteryHistory?.charts();
}
function hottestPack(row) {
  const sensors = Object.keys(row).filter(k => k.endsWith('.t')).map(k => row[k]).filter(Array.isArray);
  return sensors.length ? [0,1,2].map(i => Math.max(...sensors.map(s => s[i]))) : null;
}

// Estimated charge (est_pct, counted from RS485 current; never the reported SoC) with a dot where each recharge started.
// CHG = /charge-events for the range shown: undefined while loading, null when the request failed.
// Node times are local with no offset, so they are read and written as UTC: the viewer's own time zone never shifts them.
// Without RS485 the same chart shows the unit's reported charge (soc_ble) instead, and says so.
function renderEst() {
  const bleOnly = noRs(), word = bleOnly ? 'reported' : 'estimated';
  const el = $('chEst'), num = v => typeof v === 'number' && Number.isFinite(v), pct = v => `${fmt(v, bleOnly ? 0 : 1)}\u00a0%`;
  const ms = s => Date.parse(String(s ?? '').slice(0, 19) + 'Z');
  const day = t => new Date(t).toLocaleDateString('en-US', { month: 'short', day: 'numeric', timeZone: 'UTC' }).replace(' ', '\u00a0'), hm = t => new Date(t).toISOString().slice(11, 16);
  const {rows, options, step} = timeline(HIST, historyStep(range));
  const n = rows.length, charge = historySeries(rows, bleOnly ? 'soc_ble' : 'est_pct', bleOnly ? 'Reported' : 'Estimated', 'var(--series-1)');
  const est = charge.v;
  // The API selects by confirmation time. A first detection just before the
  // first sample belongs on the edge. Never extend the tolerance across a data gap.
  const edge = Math.min(step, historyStep(range) * 60000);
  const at = ({ t, first, conf }) => {
    if (!n || t > rows[n - 1].t + step) return -1;
    if (t < rows[0].t) {
      // A cutoff between minutes can also leave confirmation just before the first row.
      const anchor = Math.min(conf, rows[0].t);
      return first && anchor > rows[0].t - 60000 && t >= anchor - edge ? 0 : -1;
    }
    if (HIST[0]?.step > 1) return Math.min(n - 1, Math.floor((t - rows[0].t) / step));
    let b = 0; rows.forEach((r, i) => { if (Math.abs(r.t - t) < Math.abs(rows[b].t - t)) b = i; });
    return b;
  };
  // only this unit's own charger, and only recharges whose reason is known; older events have no estimate from first
  // detection, so those show the confirmation estimate at the confirmation time, labeled as such
  const reading = e => bleOnly ? e.soc : e.est;
  const starts = (CHG || []).filter(e => e && e.type === 'charge_start' && e.source === 'own' && (e.kind === 'float' || e.kind === 'after_outage') && num(ms(e.ts))).map(e => {
    const conf = ms(e.ts), since = num(ms(e.since)) ? ms(e.since) : null, first = !bleOnly && since != null && num(e.first_est);
    return { kind: e.kind, key: e.since, conf, since, first, est: num(reading(e)) ? reading(e) : null, v: first ? e.first_est : num(reading(e)) ? reading(e) : null, t: first ? since : conf };
  });
  const tips = [];
  const dots = (kind, name) => {
    const a = Array(n).fill(null);
    starts.filter(e => e.kind === kind && e.v != null).forEach(e => {
      const i = at(e); if (i < 0) return;
      a[i] = a[i] ?? e.v; tips.push({ i, t: e.t, text: `${name} · ${pct(e.v)} ${e.first ? 'at' : 'at confirmation,'} ` });
    });
    return a;
  };
  const outage = dots('after_outage', 'Recharge after outage'), normal = dots('float', 'Normal top-up');
  const plotted = est.some(v => v != null) || tips.length;
  if (plotted) {
    const row = i => rows[Math.min(i, n - 1)];
    lineChart(el, [charge,
      { v: outage, color: 'var(--ink-2)', dots: true, ring: true },
      { v: normal, color: 'var(--series-2)', dots: true }],
      { ...options, linked:true, yGap:10, lo: fullScale('histScale') ? 0 : 80, hiMin:100, minStep:1,
        tipFn: i => {
          // a dot answers within about a fingertip, not only on its exact sample
          const reach = Math.ceil(n * 14 / (el._w || 400)), near = Math.min(...tips.map(x => Math.abs(x.i - i)));
          const hit = near <= reach ? tips.filter(x => Math.abs(x.i - i) === near) : [], r = row(i);
          return [est[i] == null ? (bleOnly ? 'No reading' : 'No estimate') : seriesTip([charge], i, '%', bleOnly ? 0 : 1), ...hit.map(x => x.text + (day(x.t) === day(r.t) ? '' : day(x.t) + ', ') + hm(x.t))].join('<br>');
        } });
  } else {
    const message = histFailed ? 'Charge history is unavailable right now'
      : histSeq && histHours === null ? 'Loading charge history…' : `No ${word} charge in this range`;
    el._draw = null;
    el.innerHTML = `<div class="muted" style="height:150px;display:flex;align-items:center;justify-content:center;text-align:center">${message}</div>`;
  }
  if (!CHG) { $('estSum').innerHTML = `<div class="muted">${CHG === null ? 'Top-up details are unavailable right now' : 'Loading top-up details…'}</div>`; return; }
  const f = starts.filter(e => e.kind === 'float').sort((a, b) => b.conf - a.conf)[0];
  if (!f) { $('estSum').innerHTML = '<div><strong>No normal top-up in this range</strong><br><span class="muted">A normal top-up must hold for about a minute. Recharges after outages are shown separately.</span></div>'; return; }
  const end = f.key ? CHG.find(e => e && e.type === 'charge_end' && e.since === f.key) : null;
  $('estSum').innerHTML = `<div style="flex:0 1 auto"><span class="muted">Most recent normal top-up</span><br><b>${f.v == null ? (bleOnly ? 'No reading' : 'No estimate') : pct(f.v)}</b><br><span class="muted">${f.v == null ? 'none was recorded' : f.first ? 'estimated at first detection' : word + ' at confirmation'}</span></div>
    <div>${f.since == null ? `Confirmed <strong>${day(f.conf)}, ${hm(f.conf)}</strong>` : `First detected <strong>${day(f.since)}, ${hm(f.since)}</strong><br>Confirmed ${hm(f.conf)}${f.est == null ? '' : ` at ${pct(f.est)}`}`}${f.v != null && !f.first && !bleOnly ? '<br><span class="muted">No estimate was recorded at first detection</span>' : ''}${end && num(reading(end)) ? `<br>Ended at ${pct(reading(end))} ${word}` : ''}${plotted && at(f) < 0 ? '<br><span class="muted">Outside the readings on this chart</span>' : ''}</div>`;
}

// resting spread: one point per pack per day; dots = peak spread during each outage (from grid_back events)
function renderSpread() {
  const el = $('chSpread'); if (!SPREAD) return;
  const names = packSort(SPREAD.packs), labels = packLabels(names), peaks = {};
  EVENTS.filter(e => e.type === 'grid_back' && e.spread_peak && !e.manual).forEach(e => {
    const d = e.ts.slice(0, 10); peaks[d] = peaks[d] || {};
    Object.entries(e.spread_peak).forEach(([n, v]) => peaks[d][n] = Math.max(peaks[d][n] ?? 0, v));
  });
  const days = [...new Set(SPREAD.days.map(d => d.day).concat(Object.keys(peaks)))].sort();
  if (!days.length) {
    el._draw = null;
    $('spreadLegend').replaceChildren();
    $('spreadNote').replaceChildren();
    el.innerHTML = '<div class="muted" style="height:150px;display:flex;align-items:center;justify-content:center">No resting minutes yet</div>';
    return;
  }
  const rest = Object.fromEntries(SPREAD.days.map(d => [d.day, d]));
  const ser = names.flatMap((n, k) => [
    { name: labels.get(n), color: packColor(k), marks: true, v: days.map(d => rest[d]?.rest[n] ?? null) },
    { name: labels.get(n) + ' full', color: packColor(k), dots: true, ring: true, v: days.map(d => rest[d]?.top?.[n] ?? null) },
    { name: labels.get(n) + ' peak', color: packColor(k), dots: true, v: days.map(d => peaks[d]?.[n] ?? null) }]);
  const xl = days.length > 1 ? [[0, days[0].slice(5)], [days.length - 1, days[days.length - 1].slice(5)]] : [[0, days[0].slice(5)]];
  const warn = S?.thresholds?.spread_warn_mv;
  const full = fullScale('spreadScale');
  lineChart(el, ser, { xlabels: xl, xfmt: i => days[i], unit: 'mV', lo: 0, minStep: 1, hiMin: full ? 50 : 10, dec: 1, ref: warn, zoom:!full,
    tipFn: i => names.map(n => { const r = rest[days[i]]; return `${esc(labels.get(n))}: rest ${fmt(r?.rest[n], 1)}\u00a0mV${r?.top?.[n] != null ? ' · full charge ' + fmt(r.top[n], 1) + '\u00a0mV' : ''}${peaks[days[i]]?.[n] != null ? ' · outage peak ' + peaks[days[i]][n] + '\u00a0mV' : ''}`; }).join('<br>') });
  const key = (fill, ring) => `<svg width="12" height="12" style="vertical-align:-1px"><circle cx="6" cy="6" r="4.2" fill="${ring ? 'none' : fill}" stroke="${fill}" stroke-width="${ring ? 2 : 0}"/></svg>`;
  $('spreadLegend').innerHTML = names.map((n, k) => `<span><span class="sw" style="background:${packColor(k)}"></span>${esc(packFixed(labels.get(n)))}</span>`).join('') + `<span>line = resting spread, flat zone (daily median) · ${key('var(--ink-2)', true)} full charge · ${key('var(--ink-2)')} peak during an outage</span>`;
  if (Number.isFinite(warn) && el.querySelector('svg')) $('spreadLegend').insertAdjacentHTML('beforeend', `<span>Warning level ${fmt(warn, 1)}\u00a0mV${el.querySelector('[stroke-dasharray]') ? '' : ' above scale'}</span>`);
  const today = SPREAD.days[SPREAD.days.length - 1];
  $('spreadNote').textContent = `Resting = grid present and pack current under ${SPREAD.rest_max_a}\u00a0A. Flat zone = average cell at or below ${fmt(SPREAD.flat_max_v, 2)}\u00a0V; full charge = ${fmt(SPREAD.top_min_v, 2)}\u00a0V and up, where spread naturally reads higher (watch it for growth from charge to charge). ${today ? 'Today: ' + names.map(n => `${packFixed(labels.get(n))} ${fmt(today.rest[n], 1)}\u00a0mV (${fmt(today.minutes[n])}\u00a0min)`).join(' · ') + '. ' : ''}1\u00a0mV is the smallest step the packs report, so 1–3\u00a0mV is normal in the flat zone.`;
}
async function get(p) { const r = await fetch(API + p, { cache: 'no-store' }); if (!r.ok) throw new Error(r.status); return r.headers.get('content-type')?.includes('json') ? r.json() : r; }
let statusFailed = false;
function noStatus() {
  renderLocalAdmin();
  renderPi();   // its last readings are no longer current
  if (!S && starting()) { initBadge(); $('stateText').textContent = INIT_TEXT; return; }
  const b = $('stateBadge'); b.textContent = '✕ NODE UNREACHABLE'; b.style.background = 'var(--critical)'; b.style.color = '#fff';
  $('stateText').textContent = 'No current status. Retrying…';
}
function renderStatus() {
  // Refreshes from events, theme changes and setup must respect the last poll.
  if (statusFailed) { noStatus(); return; }
  try { render(); } catch (e) {
    // Receiving status and displaying it are separate failure modes.
    if (S?.dash?.reachable === false) { noStatus(); return; }
    const b = $('stateBadge');
    b.textContent = '✕ PAGE ERROR'; b.style.background = 'var(--critical)'; b.style.color = '#fff';
    $('stateText').textContent = 'Status received, but the page could not display all readings. Retrying…';
  }
}
async function pollStatus() {
  const none = !S;
  try {
    const next = await get('/status');
    // A successful HTTP response can still be an HTML sign-in page or invalid JSON.
    if (!next || typeof next !== 'object' || Array.isArray(next) || next instanceof Response || !next.links || !next.grid)
      throw new Error('Invalid status');
    S = next;
    statusFailed = false;
  } catch (e) { statusFailed = true; noStatus(); return; }
  renderStatus();
  if (none && histSeq) { pollHistory(); pollEvents(); pollEpaper(); }   // asked too early the first time: don't wait for the next round
}
window.addEventListener('pnut-initializing', () => {
  renderStatus();
  // History and top-ups may have failed under the old flag: ask again, so their placeholders match the new one.
  // pollHistory drops late answers and keeps a history that did load.
  if (!S && histSeq) pollHistory();
});
async function pollEvents() { try { EVENTS = await get('/events?limit=300'); renderStatus(); renderSpread(); } catch (e) { } }
let histSeq = 0, histHours = null, histFailed = false;
function historyStep(hours) { return hours > 48 ? Math.round(hours / 24) : 1; }

async function pollChargeEvents(seq, hours) {
  let events;
  try { events = await get(`/charge-events?hours=${hours}`); }
  catch { events = null; }
  if (seq !== histSeq) return;
  CHG = Array.isArray(events) ? events : !S && starting() ? undefined : null;
  renderEst();
}

async function pollHistory() {
  pollBatteryIndex();
  // only the newest request may draw: a slow answer for the previous range is dropped
  const seq = ++histSeq, hours = range;
  if (hours !== histHours) { histHours = null; histFailed = false; HIST = []; CHG = undefined; renderHistory(); }
  pollChargeEvents(seq, hours);
  try {
    const step = historyStep(hours);
    const packFields = noRs() ? 'soc_ble,n' : 'est_pct,cells,cell_min,n,' + (S?.packs || []).map(p => encodeURIComponent(p.name) + '.t').join(',');
    const hist = await get(`/history?hours=${hours}&step=${step}&rollup=1&fields=batt_v,load_w,in_w,inv_t,grid,pi_cpu_pct,pi_ram_pct,pi_temp_c,${packFields}`);
    if (seq !== histSeq) return;
    if (!Array.isArray(hist)) throw Error("Invalid history");
    HIST = hist;
    histHours = hours;
    histFailed = false;
    renderHistory();
    if (!noRs()) SPREAD = await get('/spread?days=30');
    DAILY = await get('/daily?days=30');
    if (window.PNUT_DASH) window.PNUT_SUMMARY = await get('/summary');
    if (seq === histSeq) renderHistory();
  } catch (e) {
    if (seq === histSeq && hours !== histHours) { histFailed = !!S || !starting(); renderHistory(); }
  }
}
// What the display service reports about the panel. Three separate facts: the frame the node drew (epInfo), the last
// write the service tried, and whether the panel answered it. Reports without response_verified never claim an answer.
const PANEL_STATES = { starting: 'Initializing · waiting for the first response', restart: 'Restart the Pi to finish enabling SPI',
  not_detected: 'Display not detected · no response. Check that it is installed, or turn it off in the display settings', error: 'Display error' };
function panelRows(P) {
  const known = typeof P.response_verified === 'boolean', count = P.counts;
  const old = !known && !Object.hasOwn(PANEL_STATES, P.state);   // older display service
  const state = P.stale ? 'Display service not updating · panel state unknown'
    : Object.hasOwn(PANEL_STATES, P.state) ? PANEL_STATES[P.state]
    : P.installed ? (P.response_verified === true ? 'Working · responded to the last refresh' : known ? 'Response not confirmed' : 'Display service running · panel response not verified')
    : esc(P.note || 'not connected');
  return [['Panel', state], ...(P.model ? [['Model', esc(P.model)]] : []),
    ...(old ? [['Last refresh sent', esc(P.last_refresh || '–')]]
      : [['Last write attempt', esc(P.last_attempt || 'none yet')], ['Last confirmed refresh', esc(P.last_refresh || 'none yet')]]),
    [old ? 'Refreshes sent' : 'Refreshes', count ? `${fmt(count.full)} full · ${fmt(count.partial)} partial${count.unconfirmed != null ? ` · ${fmt(count.unconfirmed)} unconfirmed` : ''}` : '–'],
    ['Panel errors', count ? `${fmt(count.errors)}${P.last_error ? ' · last ' + esc(P.last_error) : ''}` : P.last_error ? esc(P.last_error) : '–']];
}
function pollEpaper() {
  if (!S || noPanel()) return;   // before the first status it isn't known whether a panel is fitted
  if (tab === 'overview') {
    $('epMini').src = `${API}/epaper.png?t=${Date.now()}`;
    get('/epaper').then(i => $('epInfoMini').textContent = `frame ${i.frame_at.slice(11, 16)}`).catch(() => { });
    // same banner the panel shows in its header (epaper_view.py / dash.py): on battery, else Bluetooth stale, else online
    const ble = S?.links?.ble, bleAge = ble?.age_s;
    $('epChip').textContent = !S ? '–' : S.mode === 'on_battery' ? 'ON BATTERY'
      : ble && !ble.ok ? `NO DATA SINCE ${bleAge == null ? 'start' : new Date(Date.now() - bleAge * 1000).toTimeString().slice(0, 5)}` : S.grid?.present ? 'ONLINE · GRID' : 'NO DATA SINCE start';
  }
  if (tab !== 'display') return;
  $('epImg').src = `${API}/epaper.png?t=${Date.now()}`;
  get('/epaper').then(i => { $('epInfo').textContent = i.frame_at ? `frame generated ${i.frame_at.replace('T', ' ')}` : ''; $('epPanel').innerHTML = kv(panelRows(i.panel || {})); }).catch(() => { });
}

// ---------- tabs, theme ----------
const TABS = [['overview', 'Overview'], ['cells', 'Cells'], ['power', 'Power'], ['bhist', 'Battery History'], ['piups', 'Pi UPS'], ['display', 'Local Display'], ['events', 'Events'], ['diag', 'Diagnostics']];
$('tabs').innerHTML = TABS.map(([id, t]) => `<button data-t="${id}" class="${id === tab ? 'on' : ''}"${id === 'piups' ? ' hidden' : ''}>${t}</button>`).join('');
$('piUpsOpen').onclick = () => document.querySelector('nav button[data-t=piups]').click();
$('epCard').onclick = () => document.querySelector('nav button[data-t=display]').click();
$('tabs').onclick = e => {
  const b = e.target.closest('button'); if (!b) return;
  tab = b.dataset.t;
  document.querySelectorAll('.tab').forEach(s => s.classList.toggle('on', s.id === 't-' + tab));
  document.querySelectorAll('nav button').forEach(x => x.classList.toggle('on', x === b));
  renderStatus(); renderHistory(); pollEpaper();
  window.batteryHistory?.show();
};
scaleControl($('histScale'), renderHistory);
scaleControl($('spreadScale'), renderSpread);
const rangeGroups = [$('ranges'), $('cellRanges')];
function drawRanges() {
  for (const group of rangeGroups) for (const b of group.querySelectorAll('button')) {
    const on = +b.dataset.h === range;
    b.classList.toggle('on', on);
    b.setAttribute('aria-pressed', on);
  }
}
for (const group of rangeGroups) {
  group.innerHTML = [[6, '6\u00a0h'], [24, '24\u00a0h'], [168, '7\u00a0d'], [720, '30\u00a0d']].map(([h, t]) => `<button data-h="${h}">${t}</button>`).join('');
  group.onclick = e => {
    const b = e.target.closest('button'); if (!b) return;
    range = +b.dataset.h;
    drawRanges();
    pollHistory();
  };
}
drawRanges();
$('cellPick').append(...Array.from({length:16}, (_, i) => new Option('Cell ' + (i + 1), String(i))));
$('cellPack').onchange = () => { cellView.pack = $('cellPack').value; renderCells(); };
$('cellPick').onchange = renderCells;
$('cellScale').innerHTML = '<button data-scale="reserve">Show AC reserve</button><button data-scale="zoom">Zoom to cells</button>';
$('cellScale').onclick = e => {
  const b = e.target.closest('button'); if (!b || b.disabled) return;
  cellView.scale = b.dataset.scale;
  renderCells();
};
const modes = ['system', 'dark', 'light']; let mode = modes.indexOf(localStorage.getItem('theme') || 'system');
function applyTheme() { const m = modes[mode]; if (m === 'system') delete document.documentElement.dataset.theme; else document.documentElement.dataset.theme = m; $('themeBtn').textContent = 'Theme: ' + m; localStorage.setItem('theme', m); renderStatus(); renderHistory(); }
$('themeBtn').onclick = () => { mode = (mode + 1) % 3; applyTheme(); };
matchMedia('(prefers-color-scheme: light)').addEventListener('change', () => { renderStatus(); renderHistory(); });
applyTheme();

pollStatus().then(() => { pollHistory(); pollEvents(); pollEpaper(); });
setInterval(pollStatus, 3000);
setInterval(pollEvents, 15000);
setInterval(pollHistory, 60000);
setInterval(pollEpaper, 10000);
