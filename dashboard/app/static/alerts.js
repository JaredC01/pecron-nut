// Alerts on every page: banner under the header, tab title and icon, browser pop-ups, alarm sound.
// Data comes from /api/alerts every 5 s; the clocks tick every second in between.
(() => {
  const esc = s => String(s ?? '').replace(/[&<>"]/g, c => ({ '&': '&amp;', '<': '&lt;', '>': '&gt;', '"': '&quot;' }[c]));
  const post = (u, b) => fetch(u, { method: 'POST', headers: { 'Content-Type': 'application/json', 'X-PNUT': '1' }, body: JSON.stringify(b || {}) });
  const PREF = { notify: 'pnut_alert_popups', sound: 'pnut_alert_sound' };
  const pref = k => localStorage.getItem(PREF[k]) === '1';
  const setPref = (k, on) => localStorage.setItem(PREF[k], on ? '1' : '0');
  const store = (k, d) => { try { return JSON.parse(localStorage.getItem(k)) ?? d; } catch (e) { return d; } };

  const css = `
  #pnutAlerts { display: flex; flex-direction: column; }
  .pa-b { display: flex; align-items: center; gap: 14px; padding: 10px 20px; font-size: 14px; flex-wrap: wrap; }
  .pa-b .pa-ic { font-size: 20px; line-height: 1; width: 20px; text-align: center; }
  .pa-b .pa-t { flex: 1; min-width: 280px; }
  .pa-b .pa-t b { font-size: 15px; }
  .pa-b .pa-sub { opacity: .92; font-size: 12.5px; margin-top: 2px; }
  .pa-b button { border-radius: 6px; padding: 6px 12px; font-weight: 600; cursor: pointer; border: 1px solid rgba(255,255,255,.55); background: rgba(255,255,255,.12); color: #fff; }
  .pa-b button.pa-solid { background: #fff; color: #b3261e; border-color: #fff; }
  .pa-crit { background: var(--critical); color: #fff; }
  .pa-ack { background: #7a2121; color: #fff; }
  .pa-wait { background: var(--warning); color: #1a1a1a; }
  .pa-wait button { color: #1a1a1a; border-color: rgba(0,0,0,.35); background: rgba(0,0,0,.06); }
  .pa-back { background: var(--good); color: #fff; }
  .pa-info { background: #2563a8; color: #fff; }
  .pa-mute { background: #3a4a63; color: #fff; }
  .pa-warn { background: var(--surface-2); color: var(--ink); border-left: 4px solid var(--warning); padding: 6px 16px; font-size: 13px; }
  .pa-dot { width: 10px; height: 10px; margin: 0 5px; border-radius: 50%; background: #fff; animation: pa-pulse 1.6s infinite; }
  @keyframes pa-pulse { 0% { box-shadow: 0 0 0 0 rgba(255,255,255,.7) } 70% { box-shadow: 0 0 0 10px rgba(255,255,255,0) } 100% { box-shadow: 0 0 0 0 rgba(255,255,255,0) } }
  @media (prefers-reduced-motion: reduce) { .pa-dot { animation: none } }
  .pa-modal { position: fixed; inset: 0; background: rgba(0,0,0,.45); display: flex; align-items: center; justify-content: center; z-index: 1000; }
  .pa-modal .card { width: 380px; max-width: 92vw; }
  .pa-modal label { display: block; margin: 8px 0 4px; font-size: 13px; color: var(--ink-2); }
  .pa-modal select, .pa-modal input { width: 100%; box-sizing: border-box; padding: 6px; }
  .pa-modal .pa-row { display: flex; gap: 8px; margin-top: 14px; justify-content: flex-end; }
  .pa-modal .pa-k { font-size: 12px; color: var(--ink-2); margin-top: 6px; }
  .pa-modal .pa-fp { font: 12px/1.5 ui-monospace, Consolas, monospace; background: var(--surface-2); border-radius: 6px; padding: 6px 8px; word-break: break-all; margin: 4px 0 4px; }
  .pa-modal button.danger { background: var(--critical); color: #fff; border-color: transparent; }
  .pa-modal { padding: 12px; }
  .pa-modal .card { max-height: calc(100dvh - 24px); overflow-y: auto; overscroll-behavior: contain; }
  @media (max-width: 760px) {
    .pa-b { gap: 8px 10px; padding: 10px 12px; }
    .pa-b .pa-t { flex: 1 1 200px; min-width: 0; overflow-wrap: anywhere; }
    .pa-b button { flex: 1 1 auto; }
    .pa-warn { padding: 6px 12px; }
    .pa-modal .card { width: 100% !important; max-width: 100%; }
    .pa-modal .pa-row { flex-wrap: wrap; }
  }
  @media (pointer: coarse) { .pa-b button { min-height: 40px; } }`;
  const st = document.createElement('style'); st.textContent = css; document.head.appendChild(st);

  // The server's optional top-level `initializing`: monitoring just started and first readings are still due.
  // null = no answer yet. Only an explicit true counts, and a failed request ends it, so it can't hide a real problem.
  let init = null;
  function setInit(v) {
    if (v === init) return;
    init = v; window.dispatchEvent(new Event('pnut-initializing'));
  }
  let box = null, data = null, offset = 0, ICON0 = null, TITLE0 = null;
  function mount() {
    if (box) return;
    box = document.createElement('div'); box.id = 'pnutAlerts';
    const h = document.querySelector('header');
    h ? h.after(box) : document.body.prepend(box);
    const l = document.querySelector('link[rel="icon"]'); ICON0 = l ? l.href : '/static/favicon.png';
  }
  const now = () => Date.now() / 1000 + offset;
  function clock(s) {
    s = Math.max(0, Math.floor(s)); const h = Math.floor(s / 3600), m = Math.floor(s % 3600 / 60), x = s % 60;
    return h ? `${h}:${String(m).padStart(2, '0')}:${String(x).padStart(2, '0')}` : `${m}:${String(x).padStart(2, '0')}`;
  }
  function dur(s) {
    s = Math.max(0, Math.floor(s)); if (s < 60) return `${s}\u00a0s`; const m = Math.floor(s / 60);
    return m < 60 ? `${m}\u00a0min` : `${Math.floor(m / 60)}\u00a0h${m % 60 ? ` ${m % 60}\u00a0min` : ''}`;
  }
  const hm = t => new Date(t * 1000).toLocaleTimeString([], { hour: '2-digit', minute: '2-digit', hour12: false });
  const pct = x => x == null ? '–' : `${Math.round(x)}\u00a0%`;
  const watts = x => x == null ? '–' : `${Math.round(x).toLocaleString()}\u00a0W`;
  const cell = mv => mv == null ? '–' : `${(mv / 1000).toFixed(3)}\u00a0V`;
  // What the unit was set up with. Only an explicit false changes the wording; a missing field (older node or
  // dashboard) keeps the original text.
  const bleOnly = x => x?.capabilities?.rs485 === false;        // no pack link: Pecron's reported charge, no cells
  // Watches only: no shutdown or restore promises. With a protection state, manual_ac also drops on a sensor fault,
  // so only "armed" counts there: an armed unit that can't see is blind, never just a monitoring problem.
  const monitorOnly = x => x?.protection ? x.protection.armed !== true : x?.capabilities?.manual_ac === false;
  const charge = (x, lead = '') => !bleOnly(x) ? `${lead}${pct(x?.est)} estimated`
    : x.soc == null ? 'reported charge unavailable' : `${lead}${pct(x.soc)} reported`;
  const cells = x => bleOnly(x) ? '' : ` · lowest cell ${cell(x?.cell_mv)}`;
  // Lowest charge and cell of a whole incident. A mixed site can have both kinds of unit, so the dashboard says
  // where the lowest charge came from and whether any unit has cells.
  const parts = i => i.units && Object.keys(i.units).length ? Object.values(i.units) : [i.live];
  const allBle = i => parts(i).every(bleOnly);
  function lowCharge(i, legacy) {
    if (i.min_charge != null) return `${pct(i.min_charge)}${['reported', 'estimated'].includes(i.min_source) ? ` ${i.min_source}` : ''}`;
    if (allBle(i)) return i.min_soc != null ? `${pct(i.min_soc)} reported` : 'unavailable';
    if (parts(i).some(bleOnly) && i.min_est == null) return 'unavailable';
    return legacy;
  }
  const lowCell = i => i.has_cells === false || (i.has_cells == null && allBle(i)) ? '' : `, lowest cell ${cell(i.min_cell)}`;
  const RANK = { alert: 0, pending: 1, acked: 2, notice: 2.5, mute: 3, back: 4 };
  const hms = t => t ? new Date(t * 1000).toLocaleTimeString([], { hour: '2-digit', minute: '2-digit', second: '2-digit', hour12: false }) : '–';
  const isoHms = s => s ? s.slice(11, 19) : '–';

  // ---- manual power actions (user, 2026-12-16): blue while running, green when done, failures amber / red
  function jobWhat(j) { return j.action === 'on' ? 'turn on' : j.action === 'off' ? 'AC turn-off' : `${j.mode === 'graceful' ? 'graceful ' : ''}power cycle`; }
  function jobLine(x) {
    const j = x.job, t = now(), site = esc(x.name) + (j.units.length ? ' · ' + j.units.map(esc).join(' + ') : ''), btns = [];
    const by = `Started by ${esc(j.by)} at ${hm(j.started_t)}`;
    if (j.ended) {
      btns.push(`<button data-jobdismiss="${esc(j.id)}">Dismiss</button>`);
      if (j.action === 'off') return { cls: 'pa-back', ic: '✓', head: `${site} · AC turned off · stays off until someone turns it on`,
        sub: `Turned off by ${esc(j.by)} · read back OFF at ${isoHms(Object.values(j.per || {}).map(p => p.off_at).filter(Boolean).sort().pop())}`, btns };
      const offs = Object.values(j.per || {}).map(p => p.off_at).filter(Boolean).sort();
      const ons = Object.values(j.per || {}).map(p => p.on_at).filter(Boolean).sort();
      const offFor = offs.length && ons.length ? Math.round((new Date(ons[ons.length - 1]) - new Date(offs[0])) / 1000) : null;
      return { cls: 'pa-back', ic: '✓', head: j.action === 'on' ? `${site} · AC turned on` : `${site} · AC back on${offFor != null ? ` after ${offFor}\u00a0s` : ''}`,
        sub: `${j.action === 'on' ? 'Turn on' : 'Power cycle'} by ${esc(j.by)}${j.mode ? ` (${j.mode})` : ''} · read back ON at ${isoHms(ons[ons.length - 1])}`, btns };
    }
    const left = j.until_t ? clock(j.until_t - t) : '';
    if (j.phase === 'grace') {
      if (x.can_act && !j.nut_paused && !j.waiting_for) btns.push(`<button data-cyclenow="${esc(j.id)}" data-site="${esc(x.site)}" data-units="${esc(j.units.join(','))}">${j.action === 'off' ? 'Turn off now' : 'Cycle now'}</button>`);
      if (x.can_force && j.nut_paused && j.waiting_for === 'nut') btns.push(`<button data-force="${esc(j.id)}" data-site="${esc(x.site)}" data-name="${site}" data-units="${esc(j.units.join(','))}">Force power cycle…</button>`);
      if (j.waiting_for === 'telemetry') return { cls: 'pa-info', ic: '⟳', head: `${site} · ${jobWhat(j)} · waiting for readings`,
        sub: `${by} · AC remains on until the Pi can verify the reserve`, btns };
      if (j.nut_paused) return { cls: 'pa-info', ic: '⟳', head: `${site} · ${jobWhat(j)} · paused: NUT server down`,
        sub: `${by} · ${j.grace_paused ? 'the remaining wait resumes' : 'the full wait restarts'} when NUT can serve the shutdown signal again`, btns };
      return { cls: 'pa-info', ic: '⟳', head: `${site} · ${jobWhat(j)} · AC off in ${left}`,
        sub: `${by} · every NUT stage was told to shut down · ${j.action === 'off' ? 'AC then stays off until someone turns it on' : `AC off for ${j.off_s}\u00a0s, then back on`}`, btns };
    }
    if (j.phase === 'on' && j.recovery_wait?.length) return { cls: 'pa-info', ic: '⟳',
      head: `${site} · waiting for readings before restoring AC`,
      sub: `${esc(j.recovery_wait.join(', '))} · the Pi checks battery and Bluetooth readings for up to 2 min`, btns };
    const head = j.phase === 'connect' ? `${site} · ${jobWhat(j)} · connecting over Bluetooth`
      : j.phase === 'off' ? `${site} · ${j.action === 'off' ? '' : 'power cycle · '}turning AC off`
      : j.phase === 'reconcile' ? `${site} · power cycle · checking the AC after a node restart`
      : j.phase === 'wait' && j.until_t > t ? `${site} · AC off · back on in ${left}`
      : j.phase === 'wait' ? `${site} · turning AC back on`
      : `${site} · turning AC ${j.action === 'on' ? '' : 'back '}on`;
    const offAt = Object.values(j.per || {}).map(p => p.off_at).filter(Boolean).sort()[0];
    return { cls: 'pa-info', ic: '⟳', head, sub: `${jobWhat(j).replace(/^./, c => c.toUpperCase())} · ${by}` + (offAt ? ` · switch read back OFF at ${isoHms(offAt)}` : ''), btns };
  }
  function powerLine(i) {
    const j = i.job || {}, site = esc(i.name), btns = [];
    if (i.kind === 'power' && j.action === 'off') {
      btns.push(`<button data-dismiss="${i.id}">Dismiss</button>`);
      const head = { connect_failed: "AC not turned off: couldn't connect", off_failed: 'AC turn-off not confirmed',
        interrupted: 'AC turn-off interrupted', reserve: 'AC not turned off: reserve protection takes over' }[j.result] || 'AC turn-off stopped with an error';
      return { cls: 'pa-wait', ic: '⚠', head: `${site} · ${head}`, sub: `Started by ${esc(j.by)} at ${hm(j.started_t)} · ${esc(j.detail || '')}`, btns };
    }
    if (i.kind === 'power') {
      btns.push(`<button data-dismiss="${i.id}">Dismiss</button>`);
      const head = j.result === 'connect_failed' ? `${site} · ${jobWhat(j)} not started: couldn't connect` : j.result === 'off_failed' ? `${site} · ${jobWhat(j)}: AC off not confirmed`
        : j.result === 'interrupted' ? `${site} · ${jobWhat(j)} interrupted` : j.result === 'reserve' ? `${site} · ${jobWhat(j)} stopped by reserve protection`
        : j.result === 'left_off' ? `${site} · ${jobWhat(j)}: AC left off for protection` : `${site} · ${jobWhat(j)} stopped with an error`;
      return { cls: 'pa-wait', ic: '⚠', head, sub: `Started by ${esc(j.by)} at ${hm(j.started_t)} · ${esc(j.detail || '')}`, btns };
    }
    const off = (i.off || []).map(esc).join(', ');
    const ok = (j.units || []).filter(u => j.per?.[u]?.on_at);
    const okTxt = ok.map(u => `${esc(u)} back on at ${isoHms((j.per || {})[u]?.on_at)}`).join(' · ');
    if (i.state === 'back') {
      btns.push(`<button data-dismiss="${i.id}">Dismiss</button>`);
      return { cls: 'pa-back', ic: '✓', head: `${site} · ${off} AC back on after ${dur(i.ended_t - i.started_t)}`,
        sub: `${i.acked_by ? `acknowledged by ${esc(i.acked_by)}` : 'nobody acknowledged it'}`, btns };
    }
    if (i.can_ack && i.state === 'alert') btns.push(`<button class="pa-solid" data-ack="${i.id}" data-site="${esc(i.site)}">Acknowledge</button>`);
    if (i.can_act) btns.push(`<button data-tryon="${esc(i.site)}" data-units="${esc((i.off || []).join(','))}">Try again…</button>`);
    const t = now();
    const sub = `${jobWhat(j).replace(/^./, c => c.toUpperCase())} by ${esc(j.by)}${okTxt ? ' · ' + okTxt : ''} · ${esc(j.detail || "AC ON not confirmed")}` +
      (i.state === 'acked' ? ` · acknowledged by ${esc(i.acked_by)} at ${hm(i.acked_t)}` : ` · alerts sent ${dur(t - i.alerted_t)} ago` + (i.next_po_t ? `, next Pushover reminder in ${dur(i.next_po_t - t)}` : ''));
    return { cls: i.state === 'alert' ? 'pa-crit' : 'pa-ack', ic: i.state === 'alert' ? '<span class="pa-dot"></span>' : '⚠',
      head: `${site} · ${off} AC NOT BACK ON · ${clock(t - i.started_t)}` + (i.state === 'acked' ? ' · acknowledged' : ''), sub, btns };
  }

  // float recharge overdue (user, 2026-12-15): amber at the 70 % warning, red emergency at 60 %, green once charging starts
  function floatLine(i) {
    const t = now(), L = i.live || {}, site = esc(i.name), btns = [];
    const muted = (data.mutes || []).find(m => m.site === i.site);
    const lowPack = (L.packs || []).reduce((a, p) => (a && a[1] <= p[1] ? a : p), null);
    const facts = (lowPack ? ` · ${esc(lowPack[0])} ${lowPack[1]}\u00a0%` : '') + cells(L);
    const soc = bleOnly(L) ? charge(L) : pct(L.soc);
    const nowSoc = bleOnly(L) && L.soc == null ? soc : `now ${soc}`;
    if (i.state === 'back') {
      btns.push(`<button data-dismiss="${i.id}">Dismiss</button>`);
      return { cls: 'pa-back', ic: '✓', head: `${site} · Float recharge started${bleOnly(L) && L.soc == null ? '' : ` at ${soc}`}`,
        sub: `Overdue since ${pct(i.first_soc)} (${hm(i.started_t)}) · lowest point ${lowCharge(i, pct(i.min_soc))}${lowCell(i)} · ${i.acked_by ? `acknowledged by ${esc(i.acked_by)}` : 'nobody acknowledged it'}`, btns };
    }
    if (i.can_ack && i.state === 'alert') btns.push(`<button class="pa-solid" data-ack="${i.id}" data-site="${esc(i.site)}">Acknowledge</button>`);
    if (!muted && i.can_mute) btns.push(`<button data-mute="${esc(i.site)}" data-name="${site}">Mute (maintenance)…</button>`);
    const head = `${site} · Float recharge overdue · ${i.level}\u00a0%` + (i.state === 'acked' ? ' · acknowledged' : '');
    let sub;
    if (!i.crit) {
      let last = '';
      if (L.last_charge_ts) { const d = new Date(L.last_charge_ts); last = ` · last recharge ended ${d.toLocaleDateString([], { month: 'short', day: 'numeric' })} ${d.toLocaleTimeString([], { hour: '2-digit', minute: '2-digit', hour12: false })}`; }
      sub = `On grid power, not charging. The unit should have started its float recharge at ${i.start_pct}\u00a0%${bleOnly(L) ? ` · ${nowSoc}` : ''}${facts}${last}` + (muted ? ` · maintenance until ${hm(muted.until)}: alerts held` : '');
    } else if (i.state === 'acked') {
      sub = `by ${esc(i.acked_by)} ${i.ack_via === 'pushover' ? 'in Pushover' : 'on the dashboard'} at ${hm(i.acked_t)} · reminders stopped · ${nowSoc}${facts}`;
    } else {
      sub = `On grid power, still not charging (warned at ${i.warn_pct}\u00a0% at ${hm(i.warned_t)})${bleOnly(L) ? ` · ${nowSoc}` : ''}${facts}` +
        (muted ? ` · maintenance until ${hm(muted.until)}: alerts held` :
          ` · alerts sent ${dur(t - (i.crit_t || i.alerted_t))} ago` + (i.next_po_t ? `, next Pushover reminder in ${dur(i.next_po_t - t)}` : ''));
    }
    return { cls: i.crit && i.state === 'alert' ? 'pa-crit' : i.crit ? 'pa-ack' : 'pa-wait',
      ic: i.crit && i.state === 'alert' ? '<span class="pa-dot"></span>' : '⚠', head, sub, btns };
  }

  // shutdown protection blind (Audit P1-21, preview A approved 2026-12-21). The head clock is the incident's age
  // (started_t); the escalation countdown runs from batt_t, when this incident first saw the site on battery.
  // On a monitoring-only unit nothing shuts down or restores, so the same incident is a monitoring problem.
  const watchWhat = w => String(w).replace(/^shutdown state cannot be saved/, 'node state cannot be saved')
    .replace(/^the node's safety check stopped/, "the node's monitoring check stopped").replace(/^charge left unknown/, 'charge unknown');
  function safetyLine(i) {
    const t = now(), L = i.live || {}, mon = monitorOnly(L), site = esc(i.name), btns = [];
    const muted = (data.mutes || []).find(m => m.site === i.site);
    const what = (i.what || []).map(w => esc(mon ? watchWhat(w) : w)).join(' · ')
      || (mon ? 'a monitoring check is failing' : 'something the shutdown sequence needs is missing');
    // on_batt missing (older dashboard): fall back to the grid flag
    const onb = i.on_batt != null ? i.on_batt === true : i.grid === false;
    const bt = onb && i.batt_t != null ? i.batt_t : null;
    const where = onb ? `on battery${bt != null ? ` for ${dur(t - bt)}` : ''}` : i.grid === true ? 'grid present' : 'grid status unknown';
    const facts = `${where} · ${charge(L, 'charge ')}`;
    const left = bt != null ? bt + (i.after_s || 60) - t : null;
    const escal = muted || left == null || i.crit ? '' : left > 0 ? ` · emergency alerts in ${clock(left)} if it stays` : ' · emergency alerts going out now';
    if (i.state === 'back') {
      btns.push(`<button data-dismiss="${i.id}">Dismiss</button>`);
      return { cls: 'pa-back', ic: '✓', head: `${site} · ${mon ? 'monitoring back to normal' : 'shutdown protection back'} after ${dur(i.ended_t - i.started_t)}`,
        sub: i.acked_by ? `acknowledged by ${esc(i.acked_by)}` : mon ? 'all monitoring checks pass again' : 'everything the shutdown sequence needs is seen again', btns };
    }
    if (i.state === 'pending') return { cls: 'pa-wait', ic: '⚠', head: `${site} · ${onb ? 'on battery · ' : ''}${mon ? 'monitoring problem' : "shutdown protection can't see everything"} · ${clock(t - i.started_t)}`,
      sub: `${what} · ${facts}` + (muted ? ' · maintenance mute active' : onb ? escal : ` · alerts go out at ${clock(i.after_s)} if it stays`), btns };
    if (i.can_ack && i.state === 'alert') btns.push(`<button class="pa-solid" data-ack="${i.id}" data-site="${esc(i.site)}">Acknowledge</button>`);
    if (i.can_mute && !muted) btns.push(`<button data-mute="${esc(i.site)}" data-name="${site}">Mute (maintenance)…</button>`);
    const sent = muted ? ` · maintenance until ${hm(muted.until)}: alerts held`
      : i.state === 'acked' ? ` · acknowledged by ${esc(i.acked_by)} at ${hm(i.acked_t)}`
      : ` · ${i.crit ? 'alerts' : 'push and email'} sent ${dur(t - i.alerted_t)} ago` + (i.next_po_t ? `, next Pushover reminder in ${dur(i.next_po_t - t)}` : '');
    if (!i.crit) return { cls: 'pa-wait', ic: '⚠', head: `${site} · ${mon ? 'MONITORING PROBLEM' : 'SHUTDOWN PROTECTION BLIND'}${onb ? ' · ON BATTERY' : ''} · ${clock(t - i.started_t)}`, sub: `${what} · ${facts}${escal}${sent}`, btns };
    // the emergency stays raised after the grid returns (until the node sees everything again): say so, don't claim battery
    const stillOnb = i.on_batt == null || onb;
    const effect = mon ? 'readings and alerts may be incomplete until this is fixed' : `the node ${stillOnb ? '' : 'still '}can't time the shutdowns`;
    return { cls: i.state === 'alert' ? 'pa-crit' : 'pa-ack', ic: i.state === 'alert' ? '<span class="pa-dot"></span>' : '⚠',
      head: `${site} · ${stillOnb ? `ON BATTERY AND ${mon ? 'MONITORING PROBLEM' : 'PROTECTION BLIND'}` : `${mon ? 'MONITORING PROBLEM' : 'PROTECTION BLIND'} · raised during the outage`} · ${clock(t - i.started_t)}` + (i.state === 'acked' ? ' · acknowledged' : ''),
      sub: stillOnb ? `${what} during an outage · ${bt != null ? `on battery for ${dur(t - bt)} · ` : ''}${charge(L, 'charge ')} · ${effect}${sent}`
        : `${what} · ${facts} · ${effect}${sent}`, btns };
  }
  // automatic AC restore / cut failed (Audit P1-15, preview B + revised D approved 2026-12-21)
  function autoacLine(i) {
    const t = now(), r = i.rec || {}, site = esc(i.name), btns = [];
    const restore = i.kind === 'acrestore', cycle = !restore && r.kind === 'cycle';
    const head = restore ? 'AC NOT BACK ON after the outage' : cycle ? 'AC CYCLE FAILED after grid return' : 'AC CUT FAILED at the reserve';
    if (i.state === 'back') {
      btns.push(`<button data-dismiss="${i.id}">Dismiss</button>`);
      return { cls: 'pa-back', ic: '✓', head: `${site} · AC ${restore ? 'back on' : 'off'} after ${dur(i.ended_t - i.started_t)}`,
        sub: i.acked_by ? `acknowledged by ${esc(i.acked_by)}` : 'nobody acknowledged it', btns };
    }
    if (i.can_ack && i.state === 'alert') btns.push(`<button class="pa-solid" data-ack="${i.id}" data-site="${esc(i.site)}">Acknowledge</button>`);
    if (i.can_act && restore) btns.push(`<button data-tryon="${esc(i.site)}" data-units="${esc(i.ac_unit || '')}">Turn on…</button>`);
    if (i.can_act && cycle) btns.push(`<button data-cycle="${esc(i.site)}">Power cycle…</button>`);
    const next = r.next_try ? ` · next tries at ${r.next_try.slice(11, 16)}${restore ? ' (every 15\u00a0min)' : ''}` : '';
    const steady = i.grid_ok_since ? `Grid steady ${dur(t - new Date(i.grid_ok_since).getTime() / 1000)} · ` : '';
    const sub = restore ? `${steady}automatic restore: AC switch still reads OFF after ${r.tries || 3} tries${next} · everything on the unit is without power`
      : cycle ? `Machines were told to shut down · AC switch still reads ON after ${r.tries || 3} tries, so they won't power back on by themselves${next}`
      : `AC switch still reads ON after ${r.tries || 3} tries${next} · the unit may drain to 0\u00a0% and then needs the AC turned on by hand after the grid returns`;
    const sent = i.state === 'acked' ? ` · acknowledged by ${esc(i.acked_by)} at ${hm(i.acked_t)}` : ` · alerts sent ${dur(t - i.alerted_t)} ago`;
    return { cls: i.state === 'alert' ? 'pa-crit' : 'pa-ack', ic: i.state === 'alert' ? '<span class="pa-dot"></span>' : '⚠',
      head: `${site} · ${head} · ${clock(t - i.started_t)}` + (i.state === 'acked' ? ' · acknowledged' : ''), sub: sub + sent, btns };
  }
  // node certificate changed (Audit P1-26, preview F approved 2026-12-21): nothing is fetched from that Pi until trusted
  function certLine(c) {
    const btns = c.can_trust ? [`<button data-trust="${esc(c.site)}" data-node="${esc(c.node)}">Trust new certificate…</button>`] : [];
    return { cls: 'pa-crit', ic: '⚠', head: `${esc(c.name)} · node certificate changed · not connecting`,
      sub: `${esc(c.node)} shows a different certificate than the one pinned on ${esc(c.pinned_at)} · if the Pi was rebuilt or its SD card replaced, compare fingerprints and trust the new one; if not, something else may be answering at that address`, btns };
  }
  async function forceDialog(d) {
    const url = `/api/sites/${encodeURIComponent(d.site)}/ac`;
    const request = { action: 'force_cycle', job: d.force, units: d.units.split(',') };
    const response = await post(url + '/code', request).catch(() => null);
    const challenge = await response?.json().catch(() => ({}));
    if (!response?.ok || !challenge?.code) return alert(challenge?.error || 'Cannot request confirmation.');
    const m = document.createElement('div');
    m.className = 'pa-modal';
    m.innerHTML = `<div class="card" role="dialog" aria-modal="true" aria-labelledby="forceTitle">
      <h3 id="forceTitle">Force power cycle · ${esc(d.name)} · ${esc(d.units)}</h3>
      <p>NUT server unavailable. The Pi cannot confirm that all hosts received their shutdown instructions. Continuing may cause an unexpected loss of power to running equipment. Only proceed if you have independently verified that it is safe to cycle the AC output.</p>
      <label>Type ${esc(challenge.code)} to confirm within 60 seconds<input maxlength="4" inputmode="numeric" autocomplete="off"></label>
      <div role="alert" class="err"></div>
      <div class="pa-row"><button>Cancel</button><button class="danger" disabled>Force power cycle…</button></div></div>`;
    const [cancel, go] = m.querySelectorAll('button'), input = m.querySelector('input');
    cancel.onclick = () => m.remove();
    input.oninput = () => { go.disabled = input.value !== challenge.code; };
    go.onclick = async () => {
      input.disabled = go.disabled = true;
      const r = await post(url, { ...request, code: input.value }).catch(() => null);
      if (r?.ok) m.remove();
      else m.querySelector('.err').textContent = (await r?.json().catch(() => ({})))?.error || 'Result unknown. Check the job before retrying.';
      refresh(true);
    };
    document.body.appendChild(m);
    input.focus();
  }

  function trustDialog(c) {
    const m = document.createElement('div'); m.className = 'pa-modal';
    m.innerHTML = `<div class="card" style="width:470px"><h3 style="margin-top:0">Trust a new certificate for ${esc(c.name)}?</h3>
      <div class="pa-k">Pinned (${esc(c.pinned_at)})</div><div class="pa-fp">${esc(c.pinned)} (sha256)</div>
      <div class="pa-k">Now presented by ${esc(c.node)}</div><div class="pa-fp">${esc(c.seen)} (sha256)</div>
      <div class="pa-k">Check it on the Pi first (the full fingerprint):<br><code>sudo openssl x509 -in /var/lib/pecron-node/tls/cert.pem -noout -fingerprint -sha256</code></div>
      <label>Type the last 4 characters of the new fingerprint (without colons) to confirm</label><input id="paL4" maxlength="5" autocomplete="off">
      <div id="paErr" class="err" style="margin-top:8px;color:var(--critical)"></div>
      <div class="pa-row"><button id="paCancel">Cancel</button><button class="danger" id="paGo" disabled>Trust new certificate</button></div></div>`;
    document.body.appendChild(m);
    const $ = id => m.querySelector('#' + id), want = c.seen.replace(/:/g, '').slice(-4).toUpperCase();
    $('paL4').oninput = () => { $('paGo').disabled = $('paL4').value.replace(/:/g, '').trim().toUpperCase() !== want; };
    $('paCancel').onclick = () => m.remove();
    m.onclick = e => { if (e.target === m) m.remove(); };
    $('paGo').onclick = async () => {
      $('paGo').disabled = true;
      const r = await post(`/api/sites/${encodeURIComponent(c.site)}/trust-cert`, { node: c.node, last4: $('paL4').value, seen: c.seen });
      if (!r.ok) { $('paErr').textContent = (await r.json().catch(() => ({}))).error || 'Failed.'; return; }
      m.remove(); refresh(true);
    };
    $('paL4').focus();
  }

  function line(i) {
    if (i.kind === 'float') return floatLine(i);
    if (i.kind === 'safety') return safetyLine(i);
    if (i.kind === 'acrestore' || i.kind === 'accut') return autoacLine(i);
    if (i.kind === 'power' || i.kind === 'acon') return powerLine(i);
    const t = now(), on = t - i.started_t, L = i.live || {};
    const labeled = Object.values(i.units || {}).some(x => x?.capabilities);   // then every unit says which charge it shows
    const nums = i.units ? Object.entries(i.units).map(([u, x]) => `${esc(x?.short_code || u)} ${labeled ? charge(x) : pct(x.est)} · ${watts(x.load_w)}${cells(x)}`).join(' &nbsp;|&nbsp; ')
      : `${charge(L)} · load ${watts(L.load_w)}${cells(L)}` +
      (L.remain_min != null ? ` · Pecron estimates ${dur(L.remain_min * 60)} left` : '');
    const node = i.kind === 'node';
    const site = esc(i.name);
    const skips = (i.skips || []).filter(k => !monitorOnly((k.unit && i.units?.[k.unit]) || L)).map(k => ` · <b>${k.unit ? esc(k.unit) + ' ' : ''}${esc((k.label || 'hosts').toLowerCase())} shutdown skipped by ${esc(k.by)}</b>${k.at_wh ? ` (now at ${Math.round(k.at_wh).toLocaleString()}\u00a0Wh)` : ''}`).join('');
    const btns = [];
    if (i.state === 'pending') {
      return { cls: 'pa-wait', ic: '⚠', head: node ? `${site} · no data from the node for ${clock(on)}` : `${site} · grid input lost ${clock(on)} ago`,
        sub: node ? `Alerts go out at ${clock(i.after_s)} if it stays silent` : `Running on battery. Alerts go out at ${clock(i.after_s)} if the grid stays out · ${nums}`, btns };
    }
    if (i.state === 'alert' || i.state === 'acked') {
      if (i.can_ack && i.state === 'alert') btns.push(`<button class="pa-solid" data-ack="${i.id}" data-site="${esc(i.site)}">Acknowledge</button>`);
      // while the site is muted, the maintenance banner below holds End now / Extend: no second mute button here
      const muted = (data.mutes || []).find(m => m.site === i.site);
      if (i.can_ack && !muted) btns.push(`<button data-mute="${esc(i.site)}" data-name="${site}">Mute (maintenance)…</button>`);
      const head = (node ? `${site}: NODE NOT REPORTING · ${clock(on)}` : `${site} is ON BATTERY · ${clock(on)}`) + (i.state === 'acked' ? ' · acknowledged' : '');
      let sub;
      if (i.state === 'acked') sub = `by ${esc(i.acked_by)} ${i.ack_via === 'pushover' ? 'in Pushover' : 'on the dashboard'} at ${hm(i.acked_t)} · reminders stopped` + (node ? '' : ` · ${nums}`);
      else sub = (node ? 'The site may have lost power or its network, or the node stopped' : nums) +
        (muted ? ` · maintenance until ${hm(muted.until)}: alerts held` :
          ` · alerts sent ${dur(t - i.alerted_t)} ago` + (i.next_po_t ? `, next Pushover reminder in ${dur(i.next_po_t - t)}` : ''));
      sub += skips;
      return { cls: i.state === 'alert' ? 'pa-crit' : 'pa-ack', ic: i.state === 'alert' ? '<span class="pa-dot"></span>' : '⚠', head, sub, btns };
    }
    btns.push(`<button data-dismiss="${i.id}">Dismiss</button>`);
    const lasted = dur(i.ended_t - i.started_t);
    return { cls: 'pa-back', ic: '✓', head: node ? `${site} · node reporting again after ${lasted}` : `${site} · grid back after ${lasted}`,
      sub: node ? (i.acked_by ? `acknowledged by ${esc(i.acked_by)}` : 'nobody acknowledged it') :
        `Recharging · lowest point ${lowCharge(i, `${pct(i.min_est)} estimated`)}${lowCell(i)} · ${i.acked_by ? `acknowledged by ${esc(i.acked_by)}` : 'nobody acknowledged it'}`, btns };
  }

  function render(force) {
    if (!data || !box) return;
    const gone = store('pnut_dismissed', []);
    const items = data.incidents.filter(i => !(['back', 'notice'].includes(i.state) && gone.includes(i.id)))
      .map(i => ({ i, rank: RANK[i.state] + ((i.kind === 'float' || i.kind === 'safety') && !i.crit && i.state === 'alert' ? 0.5 : 0) }))  // amber warnings (float 70\u00a0%, protection blind on grid) sit under red alerts
      .sort((a, b) => a.rank - b.rank);
    const bar = b => `<div class="pa-b ${b.cls}"><span class="pa-ic">${b.ic}</span><div class="pa-t"><b>${b.head}</b><div class="pa-sub">${b.sub}</div></div>${b.btns.join('')}</div>`;
    const goneJobs = store('pnut_dismissed_jobs', []);
    const jobs = (data.jobs || []).filter(x => !(x.job.ended && goneJobs.includes(x.job.id)));
    let html = (data.certs || []).map(c => bar(certLine(c))).join('') + jobs.filter(x => !x.job.ended).map(x => bar(jobLine(x))).join('') + items.map(({ i }) => bar(line(i))).join('')
      + jobs.filter(x => x.job.ended).map(x => bar(jobLine(x))).join('');
    html += data.mutes.map(m => `<div class="pa-b pa-mute"><span class="pa-ic">🔧</span><div class="pa-t"><b>${esc(m.name)} · maintenance: alerts muted until ${hm(m.until)}</b>
      <div class="pa-sub">by ${esc(m.by)}${m.note ? ` · "${esc(m.note)}"` : ''} · the page still shows outages; Pushover and email are held</div></div>
      ${m.can_end ? `<button data-unmute="${esc(m.site)}">End now</button><button data-mute="${esc(m.site)}" data-name="${esc(m.name)}">Extend…</button>` : ''}</div>`).join('');
    html += data.warnings.map(w => `<div class="pa-warn">⚠ ${esc(w)}</div>`).join('');
    // information only, always under everything else
    if (init === true) html += bar({ cls: 'pa-info', ic: '⟳', head: 'Initializing monitoring…', sub: 'Waiting for the first readings. This can take about a minute, and any other alert still shows here.', btns: [] });
    // don't swap the buttons out from under a pointer that is about to click one
    // (force: right after one of our own buttons acted, so the clicked button can go away)
    if (box.innerHTML !== html && (force === true || !box.querySelector('button:hover, button:focus'))) box.innerHTML = html;
    tab(items.map(x => x.i));
  }

  // ---- tab title and icon: amber while waiting, red once the alert is out
  function icon(color) {
    return 'data:image/svg+xml,' + encodeURIComponent(`<svg xmlns="http://www.w3.org/2000/svg" viewBox="0 0 16 16"><rect width="16" height="16" rx="3" fill="${color}"/><path d="M8 2.6 14 13.2H2Z" fill="#fff"/><rect x="7.2" y="6.2" width="1.6" height="4" rx=".8" fill="${color}"/><circle cx="8" cy="11.6" r=".9" fill="${color}"/></svg>`);
  }
  function setIcon(href) {
    let l = document.querySelector('link[rel="icon"]');
    if (!l) { l = document.createElement('link'); l.rel = 'icon'; document.head.appendChild(l); }
    if (l.href !== href) l.href = href;
  }
  // the page's own script also sets the title (site name) now and then: remember that as the normal title,
  // and put the alert title straight back while an alert is on
  let OURS = null, LAST = [];
  function setTitle(t) { if (document.title !== t) { OURS = t; document.title = t; } }
  function tab(list) {
    LAST = list;
    if (TITLE0 === null || document.title !== OURS) TITLE0 = document.title;
    const amber = i => (i.kind === 'float' || i.kind === 'safety') && !i.crit;
    const urgent = i => (i.state === 'alert' || i.state === 'acked') && !amber(i);
    const top = list.find(urgent) || list.find(i => i.state === 'pending' || (amber(i) && i.state === 'alert'));
    if (!top) { OURS = null; if (document.title !== TITLE0) document.title = TITLE0; setIcon(ICON0); return; }
    if (top.kind === 'safety') {
      const onb = top.on_batt != null ? top.on_batt === true : top.crit;
      const word = monitorOnly(top.live) ? `${onb ? 'ON BATTERY · ' : ''}MONITORING PROBLEM` : onb ? 'BLIND ON BATTERY' : 'PROTECTION BLIND';
      setTitle(`${word} · ${top.name}`);
      setIcon(icon(top.crit && top.state !== 'pending' ? '#dc3c3d' : '#e8a400'));
      return;
    }
    if (top.kind === 'acrestore' || top.kind === 'accut') {
      setTitle(`${top.kind === 'acrestore' ? 'AC NOT ON' : 'AC CUT FAILED'} · ${top.name}`);
      setIcon(icon(top.state === 'alert' ? '#dc3c3d' : '#e8a400'));
      return;
    }
    if (top.kind === 'acon') {
      setTitle(`AC NOT ON · ${top.name}`);
      setIcon(icon(top.state === 'alert' ? '#dc3c3d' : '#e8a400'));
      return;
    }
    if (top.kind === 'float') {
      setTitle(`FLOAT ${top.level}\u00a0% · ${top.name}`);
      setIcon(icon(top.crit ? '#dc3c3d' : '#e8a400'));
      return;
    }
    const on = clock(now() - top.started_t), node = top.kind === 'node';
    const word = node ? 'NO DATA' : top.state === 'pending' ? 'GRID LOST' : 'ON BATTERY';
    setTitle(`${word} ${on} · ${top.name}`);
    setIcon(icon(top.state === 'pending' ? '#e8a400' : '#dc3c3d'));
  }
  function watchTitle() {
    let el = document.querySelector('title');
    if (!el) { el = document.createElement('title'); document.head.appendChild(el); }
    new MutationObserver(() => { if (OURS && document.title !== OURS) tab(LAST); }).observe(el, { childList: true, characterData: true, subtree: true });
  }

  // ---- pop-ups and sound
  function notify(list) {
    if (!pref('notify') || !('Notification' in window) || Notification.permission !== 'granted') return;
    const done = store('pnut_notified', []);
    for (const i of list) {
      const key = `${i.id}:${i.state === 'back' ? 'back' : 'alert'}`;
      if (!['alert', 'back'].includes(i.state) || done.includes(key) || ((i.kind === 'float' || i.kind === 'safety') && i.state === 'alert' && !i.crit)) continue;
      if (i.kind === 'safety' || i.kind === 'acrestore' || i.kind === 'accut') {
        done.push(key);
        const mon = monitorOnly(i.live);
        const t2 = i.state === 'back' ? `${i.name}: ${i.kind === 'safety' ? (mon ? 'monitoring back to normal' : 'shutdown protection back') : i.kind === 'acrestore' ? 'AC back on' : 'AC off'}`
          : i.kind === 'safety' ? `${i.name}: ${i.on_batt === false ? '' : 'ON BATTERY AND '}${mon ? 'MONITORING PROBLEM' : 'PROTECTION BLIND'}` : i.kind === 'acrestore' ? `${i.name}: AC NOT BACK ON` : `${i.name}: AC ${(i.rec || {}).kind === 'cycle' ? 'CYCLE' : 'CUT'} FAILED`;
        try { const n = new Notification(t2, { body: 'Click to open.', icon: '/static/icon.png', tag: key, requireInteraction: i.state === 'alert' }); n.onclick = () => { window.focus(); location.href = `/?site=${encodeURIComponent(i.site)}`; }; } catch (e) { }
        continue;
      }
      if (i.kind === 'acon') {
        done.push(key);
        const t2 = i.state === 'back' ? `${i.name}: AC back on` : `${i.name}: ${(i.off || []).join(', ')} AC NOT BACK ON`;
        try { const n = new Notification(t2, { body: i.state !== 'back' && i.job?.detail || 'Click to open.', icon: '/static/icon.png', tag: key, requireInteraction: i.state === 'alert' }); n.onclick = () => { window.focus(); location.href = `/?site=${encodeURIComponent(i.site)}`; }; } catch (e) { }
        continue;
      }
      done.push(key);
      const L = i.live || {};
      const fl = i.kind === 'float';
      const soc = bleOnly(L) ? charge(L) : pct(L.soc), noSoc = bleOnly(L) && L.soc == null;
      const title = i.state === 'back' ? (fl ? `${i.name}: Float recharge started` : i.kind === 'node' ? `${i.name}: node reporting again` : `${i.name}: grid back`)
        : fl ? `${i.name}: Float recharge overdue · ${i.level}\u00a0%` : i.kind === 'node' ? `${i.name}: NODE NOT REPORTING` : `${i.name} is ON BATTERY`;
      const body = fl ? (i.state === 'back' ? `${noSoc ? 'After' : `At ${soc}, after`} being overdue since ${pct(i.first_soc)}.` : `Still not charging on grid power${noSoc ? ` · ${soc}` : ` at ${soc}`}. Click to open.`)
        : i.state === 'back' ? `After ${dur(i.ended_t - i.started_t)}.`
        : i.kind === 'node' ? `No data for ${dur(now() - i.started_t)}. Click to open.`
        : `Grid out for ${dur(now() - i.started_t)} · ${charge(L)} · ${watts(L.load_w)}. Click to open.`;
      try { const n = new Notification(title, { body, icon: '/static/icon.png', tag: key, requireInteraction: i.state === 'alert' }); n.onclick = () => { window.focus(); location.href = `/?site=${encodeURIComponent(i.site)}`; }; } catch (e) { }
    }
    localStorage.setItem('pnut_notified', JSON.stringify(done.slice(-200)));
  }
  let actx = null, lastBeep = 0;
  function beep() {
    try {
      actx = actx || new (window.AudioContext || window.webkitAudioContext)();
      const t = actx.currentTime;
      [0, 0.35, 0.7].forEach(d => {
        const o = actx.createOscillator(), g = actx.createGain();
        o.frequency.value = 880; o.type = 'square'; g.gain.setValueAtTime(0.0001, t + d);
        g.gain.exponentialRampToValueAtTime(0.15, t + d + 0.02); g.gain.exponentialRampToValueAtTime(0.0001, t + d + 0.25);
        o.connect(g).connect(actx.destination); o.start(t + d); o.stop(t + d + 0.3);
      });
    } catch (e) { }
  }
  function sound(list) {
    if (!pref('sound') || !list.some(i => i.state === 'alert' && !((i.kind === 'float' || i.kind === 'safety') && !i.crit))) return;
    if (Date.now() - lastBeep > 30000) { lastBeep = Date.now(); beep(); }
  }

  // ---- mute dialog (banner and Admin page)
  function muteDialog(site, name, done) {
    const m = document.createElement('div'); m.className = 'pa-modal';
    m.innerHTML = `<div class="card"><h3 style="margin-top:0">Mute ${esc(name)} for maintenance</h3>
      <div class="muted" style="font-size:13px">Pushover and email are held while muted; the page still shows everything. It ends by itself.</div>
      <label>For</label><select id="paFor"><option value="60">1\u00a0hour</option><option value="120" selected>2\u00a0hours</option><option value="240">4\u00a0hours</option><option value="480">8\u00a0hours</option><option value="until">Until a time…</option></select>
      <div id="paUntilBox" style="display:none"><label>Until</label><input id="paUntil" type="datetime-local"></div>
      <label>Note (shown in the banner and the log)</label><input id="paNote" maxlength="200" placeholder="e.g. Rack rewiring">
      <div id="paErr" class="err" style="margin-top:8px;color:var(--critical)"></div>
      <div class="pa-row"><button id="paCancel">Cancel</button><button class="primary" id="paGo">Mute</button></div></div>`;
    document.body.appendChild(m);
    const $ = id => m.querySelector('#' + id);
    $('paFor').onchange = () => { $('paUntilBox').style.display = $('paFor').value === 'until' ? '' : 'none'; };
    $('paCancel').onclick = () => m.remove();
    m.onclick = e => { if (e.target === m) m.remove(); };
    $('paGo').onclick = async () => {
      let minutes = +$('paFor').value;
      if ($('paFor').value === 'until') {
        const t = new Date($('paUntil').value).getTime();
        if (!t) return ($('paErr').textContent = 'Pick a date and time.');
        minutes = (t - Date.now()) / 60000;
      }
      const r = await post(`/api/alerts/${encodeURIComponent(site)}/mute`, { minutes, note: $('paNote').value });
      if (!r.ok) return ($('paErr').textContent = (await r.json().catch(() => ({}))).error || 'Failed.');
      m.remove(); refresh(true); if (done) done();
    };
    $('paNote').focus();
  }

  async function refresh(force) {
    try {
      const r = await fetch('/api/alerts'); if (!r.ok) { setInit(false); return; }
      data = await r.json(); setInit(data.initializing === true); offset = data.now - Date.now() / 1000;
      mount(); render(force === true); notify(data.incidents); sound(data.incidents);
    } catch (e) { setInit(false); }
  }
  document.addEventListener('click', async e => {
    const b = e.target.closest('#pnutAlerts button'); if (!b) return;
    if (b.dataset.ack) {
      b.disabled = true;
      const r = await post(`/api/alerts/${encodeURIComponent(b.dataset.site)}/ack`, { id: +b.dataset.ack });
      if (!r.ok) alert((await r.json().catch(() => ({}))).error || 'Failed.');
      return refresh(true);
    }
    if (b.dataset.mute) return muteDialog(b.dataset.mute, b.dataset.name);
    if (b.dataset.unmute) { if (!confirm('End the maintenance mute now? Alerts go out again.')) return; await post(`/api/alerts/${encodeURIComponent(b.dataset.unmute)}/unmute`); return refresh(true); }
    if (b.dataset.jobdismiss) { const g = store('pnut_dismissed_jobs', []); g.push(b.dataset.jobdismiss); localStorage.setItem('pnut_dismissed_jobs', JSON.stringify(g.slice(-100))); return render(true); }
    if (b.dataset.force) return forceDialog(b.dataset);
    if (b.dataset.cyclenow) {
      b.disabled = true;
      const r = await post(`/api/sites/${encodeURIComponent(b.dataset.site)}/ac`, { action: 'cycle_now', units: b.dataset.units.split(','), job: b.dataset.cyclenow });
      if (!r.ok) alert((await r.json().catch(() => ({}))).error || 'Failed.');
      return refresh(true);
    }
    if (b.dataset.trust) { const c = (data.certs || []).find(x => x.site === b.dataset.trust && x.node === b.dataset.node); if (c) trustDialog(c); return; }
    if (b.dataset.cycle) {
      if (window.PNUT_AC && window.PNUT_AC.site === b.dataset.cycle && window.PNUT_AC.openCycle) return window.PNUT_AC.openCycle();
      location.href = `/?site=${encodeURIComponent(b.dataset.cycle)}&cycle=1`; return;
    }
    if (b.dataset.tryon) {
      if (window.PNUT_AC && window.PNUT_AC.site === b.dataset.tryon) return window.PNUT_AC.openOn(b.dataset.units.split(','));
      location.href = `/?site=${encodeURIComponent(b.dataset.tryon)}&turnon=${encodeURIComponent(b.dataset.units)}`; return;
    }
    if (b.dataset.dismiss) { const g = store('pnut_dismissed', []); g.push(+b.dataset.dismiss); localStorage.setItem('pnut_dismissed', JSON.stringify(g.slice(-100))); render(true); }
  });
  window.PNUT_ALERTS = { muteDialog, pref, setPref, beep, refresh, initializing: () => init === true };
  const start = () => { mount(); watchTitle(); refresh(); setInterval(refresh, 5000); setInterval(render, 1000); };
  document.readyState === 'loading' ? document.addEventListener('DOMContentLoaded', start) : start();
})();
