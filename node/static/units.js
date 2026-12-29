// Several units per site (user, 2026-12-16): unit buttons in the header and the "All units" Overview.
// Node page: loaded BEFORE app.js (it picks app.js's API from ?unit=), then reads /api/v1/units.
// Dashboard: shell.js sets PNUT_API and PNUT_UNITS, then loads app.js and this file.
// One unit: nothing changes. Several: "All units" (summary) is the default; a unit button opens that unit's
// full page. The detailed tabs always show one unit (with All units selected, the first one).
(() => {
  const q = new URLSearchParams(location.search);
  const D0 = window.PNUT_UNITS;
  const site0 = D0 ? D0.site : 'node';
  let want = q.get('unit') || localStorage.getItem('pnut.unit.' + site0) || 'all';
  if (!D0 && want !== 'all' && !window.PNUT_API) window.PNUT_API = `/api/v1/units/${encodeURIComponent(want)}`;

  const E = s => String(s ?? '').replace(/[&<>"]/g, c => ({ '&': '&amp;', '<': '&lt;', '>': '&gt;', '"': '&quot;' }[c]));
  const F = (v, d = 0) => v == null || Number.isNaN(v) ? '–' : Number(v).toLocaleString('en-US', { minimumFractionDigits: d, maximumFractionDigits: d });
  const hrs = h => h == null ? '–' : h >= 1 ? F(h, h >= 10 ? 0 : 1) + '\u00a0h' : F(h * 60) + '\u00a0min';
  const bleOnly = s => s?.capabilities?.rs485 === false;   // set up without the pack link: Bluetooth is its only source
  // Grid and passthrough are the last values read over Bluetooth: only a fresh reading may claim them.
  const gridNow = s => s?.links?.ble?.ok && !(s.dash && !s.dash.reachable) ? s.grid?.present ?? null : null;
  const passNow = s => gridNow(s) === true && s.grid.ups_mode === true;
  // The short code is what people see and what NUT IDs start with. u.id stays the key for routes, history and saved choices.
  const C = (u, s) => s?.unit?.short_code || u?.short_code || u?.id || '';
  const SER = ['var(--series-1)', 'var(--series-2)', '#00a888', '#d28e05'];

  // Dashboard only, right after setup: a unit that still owes its first readings isn't a fault yet. app.js has the rule.
  // A unit that answered once and then stopped is a fault, so remember which ones did.
  const INIT = ['info', 'INITIALIZING', '#2563a8'], answered = new Set();
  const starting = () => window.PNUT_ALERTS?.initializing?.() === true;
  const seen = (id, s) => { if (s && !s.error) answered.add(id); };
  const waiting = (id, s) => starting() && (s && !s.error ? typeof firstReadings === 'function' && firstReadings(s) : !answered.has(id));

  async function start() {
    let list, base, link;
    if (D0) { list = D0.list; base = D0.base; link = D0.link; }
    else {
      try { list = await (await fetch('/api/v1/units', { cache: 'no-store' })).json(); } catch (e) { return; }
      base = id => `/api/v1/units/${encodeURIComponent(id)}`;
      link = id => { const u = new URL(location.href); u.searchParams.set('unit', id); return u.pathname + u.search; };
    }
    if (!Array.isArray(list) || list.length < 2) { localStorage.removeItem('pnut.unit.' + site0); return; }
    if (want !== 'all' && !list.some(u => u.id.toUpperCase() === want.toUpperCase())) want = 'all';
    localStorage.setItem('pnut.unit.' + site0, want);
    const all = want === 'all', first = list[0];
    const sel = all ? null : list.find(u => u.id.toUpperCase() === want.toUpperCase());

    // header buttons
    const seg = document.createElement('div');
    seg.className = 'useg';
    seg.innerHTML = `<a data-u="all" href="${link('all')}">All units</a>` +
      list.map(u => `<a data-u="${E(u.id)}" href="${link(u.id)}"><span class="dot" id="ud-${E(u.id)}"></span><span id="ul-${E(u.id)}">${E(C(u))} · ${E(u.name || '')}</span></a>`).join('');
    const sites = document.querySelector('header .sites');
    sites.after(seg);
    const mark = id => seg.querySelectorAll('a').forEach(a => a.classList.toggle('on', a.dataset.u.toUpperCase() === id.toUpperCase()));
    mark(want);
    // a selected unit: say which unit it's paired with
    if (sel) {
      const pw = (sel.paired_with || []).map(id => list.find(u => u.id === id)).filter(Boolean);
      const el = document.getElementById('pairNote');
      if (el && pw.length) el.textContent = `Paired with ${pw.map(u => `${C(u)} · ${u.name || ''}`).join(', ')}: they power the same gear`;
    }
    if (!all) { window.PNUT_UNIT_LIST = list; pollDots(list, base); setInterval(() => pollDots(list, base), 5000); window.addEventListener('pnut-initializing', () => pollDots(list, base)); return; }

    // ---- All units view
    document.body.classList.add('all-units');
    const ov = document.getElementById('t-overview');
    const box = document.createElement('div');
    box.id = 'allUnits';
    box.innerHTML = `<div class="row"><div class="card statusbar"><div><div class="state"><span class="badge" id="auBadge"></span><span id="auText"></span></div>
        <div class="lastout" id="auNote"></div></div></div></div>
      <div class="row ucards" id="auCards"></div>
      <div class="row two">
        <div class="card hist"><h3><span>Battery voltage · all units</span><span class="histctl" id="auScaleHost"></span></h3><div class="hist-cap muted">24\u00a0h · one shared scale · averages and min–max</div><div class="chart" id="auChart"></div><div class="legend hist-key" id="auLegend" style="margin-top:6px;flex-wrap:wrap"></div></div>
        <div class="card"><h3><span>Recent events · all units</span> <small>errors, warnings, info</small></h3><table id="auEvents"></table></div>
      </div>`;
    ov.prepend(box);
    const scale = document.getElementById('histScale').cloneNode(true);
    scale.id = 'auScale';
    scale.setAttribute('aria-label', 'All units voltage scale');
    document.getElementById('auScaleHost').append(scale);
    scaleControl(scale, drawChart);
    // the detailed tabs show the first unit: say so with its button
    document.getElementById('tabs').addEventListener('click', e => {
      const b = e.target.closest('button'); if (!b) return;
      mark(b.dataset.t === 'overview' ? 'all' : first.id);
    });
    const ST = {};
    const code = id => C(list.find(u => u.id === id) || { id }, ST[id]);
    const nameOf = id => ST[id]?.unit?.name || list.find(u => u.id === id)?.name || '';
    let labels = '';
    const kept = new Map();
    document.getElementById('auChart').insertAdjacentHTML('afterend','<div id="keepAll" class="keepline"></div>');
    let HIST = {}, EVS = {};
    async function poll() {
      await Promise.all(list.map(async u => { try { ST[u.id] = await (await fetch(base(u.id) + '/status', { cache: 'no-store' })).json(); } catch (e) { ST[u.id] = null; } seen(u.id, ST[u.id]); }));
      draw();
    }
    async function pollSlow() {
      Promise.all(list.map(async u => {
        try {
          const res = await fetch(base(u.id) + '/battery', {cache:'no-store'});
          kept.set(u.id, (await res.json()).kept);
        } catch { kept.delete(u.id); }
      })).then(drawChart);
      await Promise.all(list.map(async u => {
        try { HIST[u.id] = await (await fetch(base(u.id) + '/history?hours=24&fields=batt_v,grid&rollup=1', { cache: 'no-store' })).json(); } catch (e) { }
        try { EVS[u.id] = await (await fetch(base(u.id) + '/events?limit=40', { cache: 'no-store' })).json(); } catch (e) { }
      }));
      drawChart(); drawEvents();
    }
    function unitState(s, id) {
      if (waiting(id, s)) return INIT;
      if (!s || s.error) return ['bad', 'NO DATA', 'var(--critical)'];
      if (s.dash && !s.dash.reachable) return ['bad', 'UNREACHABLE', 'var(--critical)'];
      const L = s.links || {};
      if ((bleOnly(s) || !(L.rs485 || {}).ok) && !(L.ble || {}).ok) return ['bad', 'NO DATA', 'var(--critical)'];
      if (s.mode === 'on_battery') return ['warn', 'ON BATTERY', 'var(--warning)'];
      if ((!bleOnly(s) && !(L.rs485 || {}).ok) || !(L.ble || {}).ok) return ['warn', 'ONE LINK DOWN', 'var(--warning)'];
      return ['ok', 'OK', 'var(--good)'];
    }
    function draw() {
      const ss = list.map(u => ST[u.id]);
      const rank = { ok: 0, info: 1, warn: 2, bad: 3 };
      const states = ss.map((s, i) => unitState(s, list[i].id));
      const worst = states.reduce((a, b) => rank[b[0]] > rank[a[0]] ? b : a, states[0]);
      const onb = ss.filter(s => s && s.mode === 'on_battery');
      const b = document.getElementById('auBadge');
      b.style.background = worst[2]; b.style.color = worst[0] === 'warn' ? '#0b0b0b' : '#fff';
      b.textContent = worst[0] === 'ok' ? '✓ OK' : worst[0] === 'info' ? '⟳ ' + worst[1] : worst[0] === 'warn' ? '⚠ ' + worst[1] : '✕ ' + worst[1];
      const lost = list.filter((u, i) => bleOnly(ss[i]) && states[i][0] === 'bad').map(u => code(u.id));
      const passthru = ss.every(passNow);
      const unsure = list.filter((u, i) => gridNow(ss[i]) == null).map(u => code(u.id)), down = list.filter((u, i) => gridNow(ss[i]) === false).map(u => code(u.id));
      document.getElementById('auText').textContent = onb.length
        ? `On battery for ${typeof dur === 'function' ? dur(Math.max(...onb.map(s => s.outage?.seconds || 0))) : ''} · ${onb.length === ss.length ? 'all units' : onb.map(s => code(s.unit.id)).join(', ')}`
        : lost.length ? `No current data from ${lost.join(', ')}`
        : down.length ? `Grid down at ${down.join(', ')}`
        : worst[0] === 'info' ? `Waiting for the first readings from ${list.filter((u, i) => states[i] === INIT).map(u => code(u.id)).join(', ')}`
        : unsure.length ? `Grid unknown for ${unsure.join(', ')} · waiting for a Bluetooth reading`
        : `Online · grid · ${passthru ? (ss.length === 2 ? 'both units' : 'all units') + ' in passthrough' : 'grid present'}`;
      const pairs = {};
      list.forEach(u => { if (u.pair) (pairs[u.pair] = pairs[u.pair] || []).push(code(u.id)); });
      const pn = Object.values(pairs).filter(p => p.length > 1).map(p => `paired: ${p.join(' and ')} power the same gear`);
      const lo = ss.map(s => s && s.last_outage).filter(Boolean).sort((a, c) => (c.ts || '').localeCompare(a.ts || ''))[0];
      document.getElementById('auNote').textContent = [pn.length ? pn.join(' · ') : 'independent units: each powers its own gear',
        lo ? `last outage ${(lo.since || lo.ts).slice(5, 16).replace('T', ' ')} · lasted ${typeof dur === 'function' ? dur(lo.seconds) : lo.seconds + '\u00a0s'}` : 'no outage recorded yet'].join(' · ');
      window.PNUT_SITE_LABEL = `${(ss.find(Boolean)?.site?.name) || ''} · ${list.length} units`;
      const loads = ss.map(s => s?.power?.load_w).filter(v => typeof v === 'number');
      window.PNUT_SITE_LINE = `${onb.length ? 'On battery' : lost.length ? 'Unit without data' : down.length ? 'Grid down' : worst[0] === 'info' ? 'Initializing' : unsure.length ? 'Grid unknown' : 'Online · grid'} · ${F(loads.reduce((a, c) => a + c, 0))}\u00a0W`;
      const nm = document.getElementById('siteName'), ln = document.getElementById('siteLine'), dt = document.getElementById('siteDot');
      if (nm) nm.textContent = window.PNUT_SITE_LABEL; if (ln) ln.textContent = window.PNUT_SITE_LINE; if (dt) dt.style.background = worst[2];
      list.forEach((u, i) => { const d = document.getElementById('ud-' + u.id); if (d) d.style.background = states[i][2]; relabel(u, ss[i]); });
      document.getElementById('auCards').innerHTML = list.map((u, i) => card(u, ss[i], states[i])).join('');
      const now = JSON.stringify(list.map(u => [code(u.id), nameOf(u.id)]));
      if (labels && labels !== now) { drawChart(); drawEvents(); }   // renamed: the legend and tags follow at once
      labels = now;
    }
    function card(u, s, stt) {
      const init = stt === INIT, chip = `<span class="uchip u-${stt[0]}"${init ? ` style="background:${stt[2]};color:#fff"` : ''}>${stt[1]}</span>`;
      const head = `<div class="uhead">${chip}<b>${E(s?.unit?.name || u.name || '')}</b><span class="utag" title="Short code">${E(code(u.id))}</span><span class="muted">${E(s?.unit?.model || u.model || '')}${s?.pi?.host ? ' · Pi ' + E(s.pi.host) : ''}</span></div>`;
      if (!s || s.error) return `<a class="card ucard" href="${link(u.id)}">${head}<div class="muted">${init ? 'Waiting for the first readings' : 'No data from this unit yet'}${s?.error && !init ? ': ' + E(s.error) : ''}</div></a>`;
      const b = s.battery || {}, pw = s.power || {}, PL = s.plan || {}, L = s.links || {};
      const ble = bleOnly(s), est = ble ? b.soc_ble : b.charge?.total_pct;
      const low = b.low ? `${E(typeof packLabel === 'function' ? packLabel(b.low.pack, s.packs || []) : b.low.pack)} #${b.low.cell}` : '';
      const partner = s.charging && s.charging.source === 'other';
      const mode = s.mode === 'on_battery' ? 'on battery' : partner ? 'charging from partner' : passNow(s) ? 'passthrough' : gridNow(s) ? 'grid present' : gridNow(s) === false ? 'no grid' : 'grid unknown';
      const acBad = s.switches?.ac_conflict === true, dcBad = s.switches?.dc_conflict === true;   // switch off, output measured: neither is taken as the state
      const ac = acBad ? 'AC state not confirmed' : s.switches?.ac == null ? '' : s.switches.ac ? 'AC on' : 'AC OFF';
      const first = PL.groups?.[0];
      const dry = s.capabilities?.manual_ac === false && s.shutdown?.armed?.nut !== true;   // monitoring only: sizing is practice
      const kp = [['Battery', `${F(b.v, 1)}\u00a0V`, `<div class="ubar"><i style="width:${Math.max(0, Math.min(100, est ?? 0))}%"></i></div>${est != null ? F(est) + (ble ? '\u00a0% reported' : '\u00a0% estimated') : ble ? 'no charge reading' : 'estimate pending'}`],
        ble ? ['Total output', `${F(pw.out_w)}\u00a0W`, 'AC and DC'] : ['Lowest cell', b.cell_min != null ? F(b.cell_min / 1000, 3) + '\u00a0V' : '–', low],
        ['Load', `${F(pw.load_w)}\u00a0W`, ac],
        ['Grid in', `${F(pw.in_w)}\u00a0W`, mode],
        [dry ? (first ? `Practice: until ${E((first.label || 'shutdown').toLowerCase())}` : 'Practice shutdown') : first ? `Until ${E((first.label || 'shutdown').toLowerCase())}` : 'Until shutdown', PL.to_first_wh != null && PL.to_first_wh <= 0 ? 'now' : hrs(PL.to_first_h), PL.to_first_h != null ? (s.mode === 'on_battery' ? 'at the current load' : 'at full load') + (ble && PL.left_src === 'unit_soc' ? ', low estimate' : '') : ble && PL.groups ? 'waiting for a reading' : dry ? 'practice sizing not set' : 'thresholds not set']];
      // NUT entries come from the configured stages, so they show without sizing; nothing when the server is off
      const nut = L.nut?.enabled === true ? s.thresholds?.groups || PL.groups || [] : [];
      const sign = l => l?.ok ? '✓' : init ? '…' : '✕';
      const links = (ble ? '' : `RS485 ${sign(L.rs485)} · `) + `Bluetooth ${sign(L.ble)}` + (ble && !L.ble?.ok && L.ble?.age_s != null && typeof ago === 'function' ? ` last reading ${ago(L.ble.age_s)}` : '') + (nut.length ? ` · NUT ${nut.map(g => `<code class="nutid">${E(code(u.id) + '-' + g.name)}</code>`).join(', ')}` : '');
      const clash = acBad || dcBad ? `<div style="border-left:4px solid var(--warning);background:var(--surface-2);border-radius:4px;padding:6px 10px;margin:8px 0;font-size:13px"><b>⚠ ${acBad && dcBad ? 'AC and DC readings conflict' : acBad ? 'AC readings conflict' : 'DC readings conflict'}</b> · ${acBad && dcBad ? 'both switches read off, but output is detected on both' : acBad ? 'the switch reads off, but output is detected' : 'the switch reads off, but DC power is being drawn'}</div>` : '';
      return `<a class="card ucard" href="${link(u.id)}">${head}${clash}<div class="ukpis">${kp.map(([l, v, x]) => `<div><div class="l">${l}</div><div class="v">${v}</div><div class="s">${x}</div></div>`).join('')}</div>
        <div class="muted" style="font-size:12px">${links} · open this unit →</div></a>`;
    }
    function drawChart() {
      const el = document.getElementById('auChart');
      const ids = list.map(u => u.id).filter(id => (HIST[id] || []).length);
      if (!ids.length) {
        el._draw = null;
        el.textContent = starting() ? 'Waiting for the first readings' : 'No voltage history available';
        document.getElementById('auLegend').replaceChildren();
        return;
      }
      // Use the union so staggered gaps never discard another unit's readings.
      const byTime = new Map();
      for (const id of ids) for (const r of HIST[id]) {
        const minute = String(r?.ts ?? '').slice(0, 16);
        if (minute.length !== 16) continue;
        if (!byTime.has(minute)) byTime.set(minute, {ts:minute + ':00', values:new Map()});
        const slot = byTime.get(minute);
        slot.values.set(id, r.batt_v);
        if (r.grid?.[1] === 0) slot.grid = r.grid;
      }
      const {rows, options} = timeline([...byTime.values()].sort((a,b) => a.ts.localeCompare(b.ts)), 1);
      const data = ids.map((id,k) => historySeries(rows.map(r => ({volts:r.values?.get(id)})), 'volts', code(id), SER[k % SER.length]));
      const bounds = list.map(u => kept.get(u.id));
      const scale = voltageScale(data, fullScale('auScale'), bounds);
      voltageCaption(document.getElementById('keepAll'), bounds.every(x => x) ? bounds : []);
      lineChart(el, data, {...options, ...scale, tipFn:i => seriesTip(data, i, 'V', 2)});
      document.getElementById('auLegend').innerHTML = ids.map((id, k) => `<span><span class="sw" style="background:${SER[k % SER.length]}"></span>${E(code(id))} · ${E(nameOf(id))}</span>`).join('') +
        '<span><span class="sw avg"></span>Average</span><span><span class="sw mm"></span>Minimum to maximum</span><span><span class="sw" style="background:var(--band)"></span>Grid outage</span>';
    }
    function drawEvents() {
      let rows = [];
      list.forEach(u => {
        const evs = typeof levelize === 'function' ? levelize((EVS[u.id] || []).slice()) : (EVS[u.id] || []);
        evs.forEach(e => rows.push({ e, u: u.id }));
      });
      rows = rows.filter(r => ['error', 'warning', 'info'].includes(r.e._lv || 'info'));
      // the same grid outage seen by several units shows once, tagged "both" / "all"
      const seen = {};
      rows.sort((a, c) => c.e.ts.localeCompare(a.e.ts));
      const out = [];
      for (const r of rows) {
        const k = r.e.type === 'grid_lost' || r.e.type === 'grid_back' ? r.e.type + r.e.ts.slice(0, 15) : null;
        if (k && seen[k]) { seen[k].u.push(r.u); continue; }
        const x = { e: r.e, u: [r.u] }; if (k) seen[k] = x; out.push(x);
      }
      const tag = us => us.length === list.length && us.length > 1 ? (list.length === 2 ? 'both' : 'all') : us.map(code).join(', ');
      document.getElementById('auEvents').innerHTML = out.slice(0, 12).map(({ e, u }) =>
        `<tr><td style="white-space:nowrap">${typeof lvDot === 'function' ? lvDot(e._lv || 'info') : ''}${e.ts.slice(5, 16).replace('T', ' ')}</td><td><span class="utag">${E(tag(u))}</span></td><td>${E(typeof evName === 'function' ? evName(e) : e.type)}</td></tr>`).join('')
        || '<tr><td class="muted">No events yet</td></tr>';
    }
    poll(); pollSlow();
    setInterval(poll, 5000); setInterval(pollSlow, 60000);
    window.addEventListener('pnut-initializing', () => { poll(); pollSlow(); });   // don't keep the startup wording, or an empty chart, until the next round
  }
  function relabel(u, s) {               // a new name or code shows without reloading the page
    const el = document.getElementById('ul-' + u.id), text = `${C(u, s)} · ${s?.unit?.name || u.name || ''}`;
    if (el && el.textContent !== text) el.textContent = text;
  }
  async function pollDots(list, base) {
    for (const u of list) {
      try {
        const s = await (await fetch(base(u.id) + '/status', { cache: 'no-store' })).json();
        const L = s.links || {}, rs = bleOnly(s) ? L.ble : L.rs485, d = document.getElementById('ud-' + u.id);
        relabel(u, s); seen(u.id, s);
        if (d) d.style.background = waiting(u.id, s) ? INIT[2] : s.dash && !s.dash.reachable || (!rs?.ok && !L.ble?.ok) ? 'var(--critical)' : s.mode === 'on_battery' || !rs?.ok || !L.ble?.ok ? 'var(--warning)' : 'var(--good)';
      } catch (e) { }
    }
  }
  if (D0 || document.readyState !== 'loading') start(); else document.addEventListener('DOMContentLoaded', start);
})();
