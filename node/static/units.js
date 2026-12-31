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
  const hrs = h => {
    if (!Number.isFinite(h) || h < 0) return '–';
    const minutes = Math.round(h * 60), hours = Math.floor(minutes / 60);
    return [hours ? hours + '\u00a0h' : '', !hours || minutes % 60 ? minutes % 60 + '\u00a0min' : ''].filter(Boolean).join(' ');
  };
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
    const plots = [['charge', 'Charge (%)'], ['load', 'Load (W)'], ['hot', 'Hottest pack (°C)'],
      ['temp', 'Pi temperature (°C)'], ['volts', 'Battery voltage (V)']];
    box.innerHTML = `<div class="row"><div class="card statusbar"><div><div class="state"><span class="badge" id="auBadge"></span><span id="auText"></span></div>
        <div class="lastout" id="auNote"></div></div><div class="auTotals" id="auTotals"></div></div></div>
      <div class="row" id="auCards"></div>
      <div class="card hist" id="auCompare">
        <h3><span>Compare units · 24 h</span><span class="histctl" id="auScaleHost"></span></h3>
        <div class="auPlots">${plots.map(([key,title]) => `<div><strong>${title}</strong>
          <div class="chart" data-compare="${key}" ${key === 'volts' ? 'id="auChart"' : ''}></div></div>`).join('')}</div>
        <div class="legend hist-key" id="auLegend"></div><div id="keepAll" class="keepline"></div>
      </div>
      <div class="row auBottom">
        <div class="card"><h3>Side by side <small>Latest readings</small></h3><div class="tscroll" id="auSide"></div></div>
        <div class="card"><h3><span>Recent events · all units</span> <small>errors, warnings, info</small></h3><table id="auEvents"></table></div>
      </div>`;
    ov.prepend(box);
    const scale = document.getElementById('histScale').cloneNode(true);
    scale.id = 'auScale';
    scale.setAttribute('aria-label', 'All units chart scale');
    document.getElementById('auScaleHost').append(scale);
    scaleControl(scale, drawChart);
    // the detailed tabs show the first unit: say so with its button
    document.getElementById('tabs').addEventListener('click', e => {
      const b = e.target.closest('button'); if (!b) return;
      mark(b.dataset.t === 'overview' ? 'all' : first.id);
    });
    const ST = Object.create(null), DAILY = Object.create(null);
    const code = id => C(list.find(u => u.id === id) || { id }, ST[id]);
    const nameOf = id => ST[id]?.unit?.name || list.find(u => u.id === id)?.name || '';
    let labels = '';
    const kept = new Map();
    const HIST = Object.create(null), EVS = Object.create(null);
    const color = i => SER[i % SER.length];
    const fresh = s => s && !s.error && (!s.dash || s.dash.reachable);
    async function read(id, path) {
      const timeout = new AbortController();
      const timer = setTimeout(() => timeout.abort(), path === '/status' ? 4500 : 30000);
      try {
        const res = await fetch(base(id) + path, {cache:'no-store', signal:timeout.signal});
        if (res.ok !== false) return await res.json();
      } catch { /* A failed unit must not take its neighbors down. */ }
      finally { clearTimeout(timer); }
      return null;
    }
    const packFields = new Map(), historySeq = new Map(), historyFailed = new Set();
    let statusSeq = 0;
    async function poll(forceHistory = false) {
      const seq = ++statusSeq;
      const statuses = await Promise.all(list.map(u => read(u.id, '/status')));
      if (seq !== statusSeq) return;
      const changed = [];
      list.forEach(({id}, i) => {
        const s = statuses[i];
        ST[id] = s?.links ? s : null;
        seen(id, ST[id]);
        // Retry the affected history as soon as the first pack list arrives.
        // Keep requesting the known fields during temporary status failures.
        const fields = (ST[id]?.packs || []).map(p => p.name + '.t').sort();
        if (fields.length && fields.join(',') !== packFields.get(id)?.join(',')) {
          packFields.set(id, fields);
          changed.push(list[i]);
        }
      });
      draw();
      if (forceHistory || changed.length) await pollSlow(forceHistory ? list : changed);
    }
    async function pollSlow(targets = list) {
      await Promise.all(targets.map(async ({id}) => {
        const seq = (historySeq.get(id) || 0) + 1;
        historySeq.set(id, seq);
        const fields = ['batt_v','grid','in_w','load_w','inv_t','soc_ble','est_pct', ...PI_ROWS.map(d => d.key),
          ...(packFields.get(id) || [])];
        const [history, events, battery] = await Promise.all([
          read(id, '/history?hours=24&rollup=1&fields=' + fields.map(encodeURIComponent).join(',')),
          read(id, '/events?limit=40'), read(id, '/battery')
        ]);
        if (seq !== historySeq.get(id)) return;
        if (Array.isArray(history)) {
          HIST[id] = history.filter(r => typeof r?.ts === 'string');
          historyFailed.delete(id);
        } else {
          historyFailed.add(id);
          HIST[id] ??= null;
        }
        EVS[id] = Array.isArray(events) ? events.filter(e => typeof e?.ts === 'string') : null;
        if (battery) kept.set(id, battery.kept);
      }));
      draw(true);
      drawEvents();
    }
    function historyNote(id) {
      if (!historyFailed.has(id)) return '';
      const last = HIST[id]?.at(-1)?.ts;
      return last ? 'History refresh failed · showing through ' + E(last.slice(5,16).replace('T',' ')) : 'History is unavailable right now';
    }
    // Integrate recorded minute averages in the unit's local day. A missing
    // meter stays unavailable, even if the other channel is reporting.
    function daily(id) {
      const s = ST[id], day = s?.time?.slice(0, 10);
      if (!fresh(s) || !day || !HIST[id]) return;
      const totals = {};
      for (const r of HIST[id]) {
        if (!r?.ts?.startsWith(day)) continue;
        for (const [key, field] of [['in','in_w'],['out','load_w']]) {
          const watts = r[field]?.[0];
          if (!Number.isFinite(watts)) continue;
          totals[key + '_wh'] = (totals[key + '_wh'] || 0) + watts / 60;
          totals[key + '_minutes'] = (totals[key + '_minutes'] || 0) + 1;
        }
      }
      return totals;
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
    function draw(historyChanged = false) {
      const ss = list.map(u => ST[u.id]);
      const rank = { ok: 0, info: 1, warn: 2, bad: 3 };
      const states = ss.map((s, i) => unitState(s, list[i].id));
      const worst = states.reduce((a, b) => rank[b[0]] > rank[a[0]] ? b : a, states[0]);
      const onb = list.filter(({id}) => fresh(ST[id]) && ST[id].mode === 'on_battery');
      const b = document.getElementById('auBadge');
      b.style.background = worst[2]; b.style.color = worst[0] === 'warn' ? '#0b0b0b' : '#fff';
      b.textContent = worst[0] === 'ok' ? '✓ OK' : worst[0] === 'info' ? '⟳ ' + worst[1] : worst[0] === 'warn' ? '⚠ ' + worst[1] : '✕ ' + worst[1];
      const lost = list.filter((u, i) => states[i][0] === 'bad').map(u => code(u.id));
      const passthru = ss.every(passNow);
      const unsure = list.filter((u, i) => gridNow(ss[i]) == null).map(u => code(u.id)), down = list.filter((u, i) => gridNow(ss[i]) === false).map(u => code(u.id));
      document.getElementById('auText').textContent = onb.length
        ? 'On battery · ' + onb.map(({id}) => {
            const seconds = ST[id].outage?.seconds;
            return code(id) + (Number.isFinite(seconds) ? ' for ' + dur(seconds) : '');
          }).join(', ')
        : lost.length ? `No current data from ${lost.join(', ')}`
        : down.length ? `Grid down at ${down.join(', ')}`
        : worst[0] === 'info' ? `Waiting for the first readings from ${list.filter((u, i) => states[i] === INIT).map(u => code(u.id)).join(', ')}`
        : unsure.length ? `Grid unknown for ${unsure.join(', ')} · waiting for a Bluetooth reading`
        : `Online · grid · ${passthru ? (ss.length === 2 ? 'both units' : 'all units') + ' in passthrough' : 'grid present'}`;
      const pairs = Object.create(null);
      list.forEach(u => { if (u.pair) (pairs[u.pair] = pairs[u.pair] || []).push(code(u.id)); });
      const pn = Object.values(pairs).filter(p => p.length > 1).map(p => `paired: ${p.join(' and ')} power the same gear`);
      const lo = ss.map(s => s && s.last_outage).filter(Boolean).sort((a, c) => (c.ts || '').localeCompare(a.ts || ''))[0];
      document.getElementById('auNote').textContent = [pn.length ? pn.join(' · ') : 'independent units: each powers its own gear',
        lo ? `last outage ${(lo.since || lo.ts).slice(5, 16).replace('T', ' ')} · lasted ${typeof dur === 'function' ? dur(lo.seconds) : lo.seconds + '\u00a0s'}` : 'no outage recorded yet'].join(' · ');
      window.PNUT_SITE_LABEL = `${(ss.find(Boolean)?.site?.name) || ''} · ${list.length} units`;
      const total = field => {
        const valid = list.filter(({id}) => fresh(ST[id]) && ST[id].links?.ble?.ok && Number.isFinite(ST[id].power?.[field]));
        const watts = valid.reduce((sum, {id}) => sum + ST[id].power[field], 0);
        return {value: valid.length ? F(watts) + ' W' : '–',
          scope: valid.length === list.length ? 'all units' : valid.length ? valid.map(u => code(u.id)).join(', ') + ' only' : 'no readings'};
      };
      const load = total('load_w'), grid = total('in_w');
      const reporting = states.filter(([kind]) => kind === 'ok' || kind === 'warn').length;
      $('auTotals').innerHTML = `<div>Total load<b>${load.value}</b><small>${E(load.scope)}</small></div>
        <div>Total grid in<b>${grid.value}</b><small>${E(grid.scope)}</small></div>
        <div>Reporting<b>${reporting} of ${list.length}</b><small>units</small></div>`;
      window.PNUT_SITE_LINE = `${onb.length ? 'On battery' : lost.length ? 'Unit without data' : down.length ? 'Grid down' : worst[0] === 'info' ? 'Initializing' : unsure.length ? 'Grid unknown' : 'Online · grid'} · ${load.value}${load.scope === 'all units' ? '' : ' · ' + load.scope}`;
      const nm = document.getElementById('siteName'), ln = document.getElementById('siteLine'), dt = document.getElementById('siteDot');
      if ($('auSiteLine')) $('auSiteLine').textContent = window.PNUT_SITE_LINE;
      if (nm) nm.textContent = window.PNUT_SITE_LABEL; if (ln) ln.textContent = window.PNUT_SITE_LINE; if (dt) dt.style.background = worst[2];
      list.forEach((u, i) => { const d = document.getElementById('ud-' + u.id); if (d) d.style.background = states[i][2]; relabel(u, ss[i]); });
      const now = JSON.stringify(list.map(({id}) => {
        const s = ST[id];
        return [code(id), nameOf(id), bleOnly(s), s?.plan?.full_wh, s?.plan?.left_src, s?.plan?.groups?.map(g => [g.wh,g.label])];
      }));
      const redraw = historyChanged || labels !== now;
      const cards = $('auCards');
      const template = cards.cloneNode(false);
      template.innerHTML = list.map((u, i) => {
        const day = ss[i]?.time?.slice(0,10);
        if (!fresh(ss[i]) || !day) delete DAILY[u.id];
        else if (historyChanged || DAILY[u.id]?.day !== day) DAILY[u.id] = {day, ...daily(u.id)};
        return card(u, ss[i], states[i], i);
      }).join('');
      // Update live labels every five seconds, keeping expensive SVGs and the
      // active cursor until the next minute of history arrives.
      const plots = () => [...cards.querySelectorAll('[data-plot]')], before = new Set(plots());
      patch(cards, template);
      const side = $('auSide').cloneNode(false);
      side.innerHTML = comparison();
      patch($('auSide'), side);
      if (redraw || plots().some(el => !before.has(el))) drawChart();
      if (labels !== now) drawEvents();
      labels = now;
    }
    // Keep keyboard focus, selection, scroll offsets and the active chart cursor
    // when the status poll only changes readings. Charts own their SVG subtree.
    function patch(old, next) {
      function detach(node) {
        if (node.dataset?.plot) chartRO.unobserve(node);
        for (const el of node.querySelectorAll?.('[data-plot]') || []) chartRO.unobserve(el);
      }
      if (old.nodeName !== next.nodeName || old.dataset?.plot !== next.dataset?.plot) {
        detach(old);
        old.replaceWith(next);
        return;
      }
      if (old.nodeType !== 1) {
        if (old.data !== next.data) old.data = next.data;
        return;
      }
      if (old.dataset.plot) return;
      for (const {name} of [...old.attributes]) if (!next.hasAttribute(name)) old.removeAttribute(name);
      for (const {name,value} of next.attributes) if (old.getAttribute(name) !== value) old.setAttribute(name, value);
      const prev = [...old.childNodes], nodes = [...next.childNodes];
      nodes.forEach((node,i) => prev[i] ? patch(prev[i], node) : old.append(node));
      for (const node of prev.slice(nodes.length)) { detach(node); node.remove(); }
    }
    // ---- One full-width band per unit, then the side-by-side table (design approved 2026-12-30).
    const NB = '\u00a0', OLD = 'last reading';
    const isNum = v => typeof v === 'number' && Number.isFinite(v);
    const Q = (v, unit, d) => isNum(v) ? F(v, d) + NB + unit : '–';
    const kwh = wh => isNum(wh) ? F(wh / 1000, 1) + NB + 'kWh' : '–';
    const agoOf = s => isNum(s) && typeof ago === 'function' ? ago(s) : '';
    const most = a => { const v = a.filter(isNum); return v.length ? v.reduce((x, y) => Math.max(x, y)) : null; };
    const packName = (p, packs) => E(typeof packLabel === 'function' ? packLabel(p, packs) : p?.name ?? p);

    // What may be shown as current. rs/ble: that link answers now. gone: the dashboard can't reach the Pi.
    function facts(u, s) {
      const L = s.links || {}, gone = !!s.dash && !s.dash.reachable, only = bleOnly(s), b = s.battery || {};
      const ble = !gone && L.ble?.ok === true, rs = !gone && !only && L.rs485?.ok === true;
      return { L, gone, only, ble, rs, live: ble || rs, battery: only ? ble : ble || rs, counted: only ? ble : rs,
        pct: only ? b.soc_ble : b.charge?.total_pct, packs: packRows(s, only, only ? ble : rs), first: s.plan?.groups?.[0] };
    }
    // One shape for both sources. cur: + charging, − discharging (RS485 counts the other way round).
    function packRows(s, only, linkOk) {
      const b = s.battery || {};
      if (only) {
        const h = b.ble_host || {}, row = (name, v, a, t, pct) => ({ name, v, cur: a, hot: t, pct, cells: [], ok: linkOk });
        const slot = p => isNum(p.charging_pack_num) ? p.charging_pack_num : Infinity;
        return [row('HOST', h.host_packet_voltage, h.host_packet_current, h.host_packet_temp, h.host_packet_electric_percentage),
          ...(b.ble_packs || []).filter(Boolean).sort((a,b) => slot(a) - slot(b)).map(p =>
            row(isNum(slot(p)) ? 'EB' + NB + slot(p) : 'Pack', p.charging_pack_voltage,
              p.charging_pack_current, p.charging_pack_temp, p.charging_pack_battery))]
          .filter(r => [r.v,r.cur,r.hot,r.pct].some(isNum));
      }
      const packs = s.packs || [], sorted = typeof packSort === 'function' ? packSort(packs, packs) : packs;
      return sorted.map(p => {
        const cells = p.cells || [], v = cells.filter(isNum), low = v.length ? Math.min(...v) : null;
        return { name: packName(p, packs).replace(/ (?=\d+$)/, NB), v: isNum(p.pack_mv) ? p.pack_mv / 1000 : null, cur: isNum(p.cur_a) ? -p.cur_a : null,
          hot: most(p.temps_c || []), pct: p.est_pct, cells, low, at: cells.indexOf(low) + 1, spread: v.length ? Math.max(...v) - low : null,
          ok: linkOk && !(p.age_s > 10) };
      });
    }
    const signed = a => !isNum(a) ? '–' : (Math.round(a * 10) > 0 ? '+' : Math.round(a * 10) < 0 ? '−' : '') + F(Math.abs(a), 1) + NB + 'A';
    const spreadLimit = s => s.thresholds?.spread_warn_mv ?? 20;

    // Automatic shutdown and manual AC control: [look, word, explanation].
    function modes(s, live) {
      const p = s.protection, armed = s.shutdown?.armed, checks = p?.checks || [], passed = checks.filter(c => c.ok === true).length;
      const known = typeof PROTECTION === 'object' && PROTECTION[p?.state];
      const auto = !live ? ['', 'Unknown', 'no current status']
        : known ? [known[1], known[0], p.state !== 'monitoring' && checks.length ? `${passed} of ${checks.length} checks pass` : known[2]]
        : armed?.nut === true ? armed.ac === true ? ['good', 'Active', 'shutdown and AC cut armed'] : ['warn', 'Partly armed', 'shutdown only, no AC cut']
        : armed?.ac === true ? ['warn', 'Partly armed', 'AC reserve cut armed, NUT shutdown off']
        : armed?.nut === false && armed.ac === false ? ['info', 'Practice', 'not armed: steps are only logged'] : ['', 'Unknown', 'not reported'];
      // Describe the unit's capability, never grant permission here. The
      // individual view and Pi recheck role, interlocks and action at use.
      const can = s.capabilities?.manual_ac, ac = s.switches?.ac, sd = s.shutdown || {};
      const plan = s.plan, below = plan && ((isNum(plan.left_wh) && isNum(plan.cut_wh) && plan.left_wh <= plan.cut_wh) ||
        (isNum(s.battery?.cell_min) && isNum(plan.cut_cell_v) && s.battery.cell_min <= 1000 * plan.cut_cell_v));
      // Match idle_for in protection.py. A finished cut and failed restore allow a retry.
      const pending = ac === false
        ? ((sd.cut || sd.cut_due) && !sd.cut?.done) || (sd.restore && !sd.restore.failed)
        : sd.cut || sd.restore || sd.cut_due || Object.keys(sd.told || {}).length;
      const busy = sd.hold || s.ac_job && !s.ac_job.ended || pending;
      const check = prefix => checks.some(c => c.ok === true && c.label?.startsWith(prefix));
      const graceful = plan?.groups?.length && (!p || check('NUT running') && check('Shutdown points allow'));
      const man = !live ? ['', 'Unknown', 'no current status']
        : !p && can === false ? ['', 'Off', 'monitoring only']
        : gridNow(s) !== true || typeof ac !== 'boolean' || s.switches.ac_conflict || busy ||
          ac && below || p?.manual === false || can === false ? ['warn', 'Not now', 'conditions not met']
        : can !== true || (p && p.manual !== true) ? ['', 'Unknown', 'not reported']
        : !ac ? ['info', 'AC off', 'requires steady utility']
        : !graceful ? ['warn', 'Hard cycle only', 'admins only']
        : ['info', 'Available', 'operators and admins'];
      return { auto, man };
    }
    function untilFirst(s, f) {
      const PL = s.plan || {};
      return !f.live ? '–' : isNum(PL.to_first_wh) && PL.to_first_wh <= 0 ? 'now' : hrs(PL.to_first_h);
    }
    function spanOf(id, key, unit, d) {     // lowest to highest stored minute
      let lo = Infinity, hi = -Infinity;
      for (const r of HIST[id] || []) { const t = r?.[key]; if (isNum(t?.[1])) lo = Math.min(lo, t[1]); if (isNum(t?.[2])) hi = Math.max(hi, t[2]); }
      return { hi: isFinite(hi) ? hi : null, text: isFinite(lo) && isFinite(hi) ? `${F(lo, d)}–${F(hi, d)}${NB}${unit} in 24${NB}h` : '' };
    }

    function card(u, s, state, i) {
      const init = state === INIT, id = E(code(u.id)), col = SER[i % SER.length];
      const tag = `<span class="utag" title="Short code">${id}</span>`, h3 = (t, more = '') => `<h3>${tag}<span>${t}</span>${more}</h3>`;
      const chip = `<span class="uchip u-${state[0]}"${init ? ` style="background:${state[2]};color:#fff"` : ''}>${state[1]}</span>`;
      const open = `<a class="ub-open" href="${E(link(u.id))}">Open ${id} →</a>`;
      const shell = (say, right, body) => `<section class="uband" style="--u:${col}" aria-label="${id}, ${E(nameOf(u.id))}">
        <div class="uhead">${tag}<b>${E(nameOf(u.id))}</b>${chip}<span class="muted ub-model">${E(s?.unit?.model || u.model || '')}</span>${say}<span class="ub-right"><span>${right}</span>${open}</span></div>${body}</section>`;
      if (!s || s.error) return shell('', '', `<div class="ub-none">${init ? 'Waiting for the first readings' : 'No data from this unit yet'}${s?.error && !init ? ': ' + E(s.error) : ''}</div>`);

      const f = facts(u, s), { L, only, packs, first } = f, b = s.battery || {}, pw = s.power || {}, T = s.temps || {}, PL = s.plan || {}, sd = s.shutdown || {};
      const old = ok => ok ? '' : ' ub-old', live = (ok, v) => ok ? v : '–';
      const acBad = s.switches?.ac_conflict === true, dcBad = s.switches?.dc_conflict === true;   // switch off, output measured: neither is taken as the state

      // ---- the sentence beside the name: the most important thing first
      const alert = (c, html) => `<span class="ub-say ub-alert" style="--c:var(--${c})">${html}</span>`;
      const partner = s.charging?.source === 'other';
      const mode = s.mode === 'on_battery' && f.live ? 'on battery' : partner && f.live ? 'charging from partner' : passNow(s) ? 'passthrough' : gridNow(s) ? 'grid present' : gridNow(s) === false ? 'no grid' : 'grid unknown';
      const say = init ? '<span class="ub-say">Waiting for the first readings</span>'
        : f.gone ? alert('critical', `<b>✕ No contact with this Pi</b>${isNum(s.dash.age_s) ? ' · last contact ' + agoOf(s.dash.age_s) : ''} · grey values are the last ones received, not current`)
        : !f.live ? alert('critical', `<b>✕ No current readings</b> · ${only ? 'Bluetooth is not answering' : 'neither link is answering'}, grey values are not current`)
        : s.mode === 'on_battery' ? alert('warning', `<b>⚠ On battery${isNum(s.outage?.seconds) && typeof dur === 'function' ? ' for ' + dur(s.outage.seconds) : ''}</b>${isNum(PL.left_wh) ? ` · about ${Q(PL.left_wh, 'Wh')} left` : ''}`)
        : !f.ble ? alert('warning', '<b>⚠ Bluetooth is not answering</b> · load, grid and temperatures are not current')
        : !only && !f.rs ? alert('warning', '<b>⚠ RS485 is not answering</b> · pack readings are not current')
        : `<span class="ub-say">${mode.charAt(0).toUpperCase() + mode.slice(1)}${s.charging && !partner ? ' · charging' : ''}</span>`;
      const lo = s.last_outage, when = lo && String(lo.since || lo.ts || '');
      const right = when ? `Last outage ${E(when.slice(5, 16).replace('T', ' '))}${isNum(lo.seconds) && typeof dur === 'function' ? ', ' + dur(lo.seconds) : ''}` : 'No outage recorded';

      // ---- numbers
      const both = acBad && dcBad;
      const clash = acBad || dcBad ? `<div class="ub-clash"><b>⚠ ${both ? 'AC and DC readings conflict' : acBad ? 'AC readings conflict' : 'DC readings conflict'}</b> · ${both ? 'both switches read off, but output is detected on both' : acBad ? 'the switch reads off, but output is detected' : 'the switch reads off, but DC power is being drawn'}</div>` : '';
      const ac = acBad ? 'AC state not confirmed' : !f.ble ? (isNum(pw.load_w) ? OLD : 'no reading') : s.switches?.ac == null ? 'AC state unknown' : s.switches.ac ? 'AC on' : 'AC OFF';
      const dry = s.protection ? s.protection.armed !== true : sd.armed?.nut !== true;
      const label = g => E(g.label || g.name || 'shutdown'), stages = PL.groups || [], pct = Math.max(0, Math.min(100, isNum(f.pct) ? f.pct : 0));
      const until = first ? `${dry ? 'Practice: until' : 'Until'} ${label(first)}` : dry ? 'Practice shutdown' : 'Until shutdown';
      const basis = !f.live && PL.to_first_h != null ? 'not current' : PL.to_first_h != null ? (s.mode === 'on_battery' ? 'at the current load' : 'at full load') + (only && PL.left_src === 'unit_soc' ? ', low estimate' : '')
        : PL.groups ? (only ? 'waiting for a reading' : 'waiting for the charge') : dry ? 'practice sizing not set' : 'thresholds not set';
      const lowAt = b.low ? `${E(typeof packLabel === 'function' ? packLabel(b.low.pack, s.packs || []) : b.low.pack)} #${E(b.low.cell)}` : 'no pack reading';
      const day = DAILY[u.id] || {}, today = minutes => minutes ? ' · ' + F(minutes) + NB + 'min recorded' : ' · no readings';
      const kpi = (ok, l, v, x) => `<div class="${ok ? '' : 'ub-old'}"><div class="ub-l">${l}</div><div class="ub-v">${v}</div><div class="ub-s">${x}</div></div>`;
      const kpis = kpi(f.ble, 'Load', Q(pw.load_w, 'W'), ac) + kpi(f.ble, 'Grid in', Q(pw.in_w, 'W'), mode)
        + (only ? kpi(f.ble, 'Total output', Q(pw.out_w, 'W'), 'AC and DC') : kpi(f.rs, 'Lowest cell', isNum(b.cell_min) ? F(b.cell_min / 1000, 3) + NB + 'V' : '–', lowAt))
        + kpi(f.live, until, untilFirst(s, f), basis) + kpi(true, 'Energy in today', kwh(day.in_wh), 'input' + today(day.in_minutes)) + kpi(true, 'Energy out today', kwh(day.out_wh), 'AC output' + today(day.out_minutes));
      const note = isNum(f.pct) ? (only ? 'reported' : 'estimated') : only ? 'no charge reading' : 'estimate pending';
      // Only counted charge shares the plan's percentages: the Bluetooth fallback has a safety margin taken off.
      const ticks = PL.left_src === 'counted' && isNum(PL.full_wh) && PL.full_wh > 0 ? stages.map((g, k) => isNum(g.wh) ? `<em data-k="${k + 1}" style="left:${Math.max(0, Math.min(100, g.wh / PL.full_wh * 100))}%"></em>` : '').join('') : '';
      const m = modes(s, f.live), modeRow = (name, [look, word, about]) => `<span>${name} <small>${E(about)}</small></span><span class="pstate ${look}">${word}</span>`;
      const reached = (wh, told, skipped) => !f.live ? '–' : told ? (told.armed ? 'told to shut down' : 'reached, only logged') : skipped ? 'skipped this outage'
        : !isNum(wh) || !isNum(PL.left_wh) ? 'unknown' : PL.left_wh <= wh ? 'reached' : `${Q(PL.left_wh - wh, 'Wh')} to go`;
      const ready = stages.map((g, k) => {
        const told = sd.told?.[g.name], skip = sd.skip?.active === true && sd.skip.group === g.name;
        return `<span class="ub-k">${k + 1}</span><span>${label(g)} <span class="muted">at ${Q(g.wh, 'Wh')}</span></span><span class="ub-when">${!k && !told && !skip && isNum(PL.to_first_h) && !(PL.to_first_wh <= 0) ? untilFirst(s, f) : reached(g.wh, told, skip)}</span>`;
      }).join('') + (isNum(PL.cut_wh) ? `<span class="ub-k">AC</span><span>AC output off <span class="muted">at ${Q(PL.cut_wh, 'Wh')}</span></span><span class="ub-when">${f.ble && sd.cut?.armed && sd.cut.done && s.switches?.ac === false ? 'off' : reached(PL.cut_wh)}</span>` : '');
      const c1 = `<div class="ub-c1">${clash}<div class="${f.counted ? '' : 'ub-old'}"><div class="ub-l">Battery · ${only ? 'reported' : 'estimated'} charge</div>
          <div class="ub-big"><span class="ub-v">${Q(f.pct, '%')}</span><span class="${f.battery ? '' : 'ub-old'}">${Q(b.v, 'V', 1)}</span><span>${isNum(PL.left_wh) && isNum(f.pct) ? Q(PL.left_wh, 'Wh') + ' left' : note}</span></div>
          <div class="ub-res" role="img" aria-label="${isNum(f.pct) ? `Charge ${F(f.pct)}\u00a0% ${note}` : note}"><i style="width:${pct}%"></i>${ticks}</div>
          ${ticks ? `<div class="ub-s">Shutdown points · ${stages.map((g, k) => `<span class="ub-nb">${k + 1} ${label(g)}</span>`).join(' · ')}</div>` : ''}</div>
        <div class="ub-kpis">${kpis}</div>
        ${h3('Shutdown readiness')}<div class="ub-modes">${modeRow('Automatic shutdown', m.auto)}${modeRow('Manual AC control', m.man)}</div>
        ${ready ? `<div class="ub-ready${old(f.live)}">${ready}</div>` : `<div class="ub-s">${dry ? 'Practice sizing is not set' : 'Shutdown points are not set'}</div>`}</div>`;

      // ---- graphs: title, current reading, 24 h range
      const key = (c, t, v) => `<span class="ub-nb"><span class="ub-key" style="background:${c}"></span>${t} <b>${v}</b></span>`;
      const plot = (name, t, v, range) => `<div><div class="ub-ph">${tag}<span class="ub-t">${t}</span>${v}<span class="ub-rng">${range}</span></div><div class="chart" data-plot="${name}"></div></div>`;
      const hot = most(packs.filter(p => p.ok).map(p => p.hot));
      const plots = `<div class="ub-plots">${plot('volts', 'Voltage', `<b>${live(f.battery, Q(b.v, 'V', 1))}</b>`, spanOf(u.id, 'batt_v', 'V', 1).text)}
        ${plot('power', 'Power', key(col, 'Load', live(f.ble, Q(pw.load_w, 'W'))) + key('var(--ink-2)', 'Grid in', live(f.ble, Q(pw.in_w, 'W'))), '')}
        ${plot('charge', only ? 'Reported charge' : 'Charge', `<b>${live(f.counted, Q(f.pct, '%'))}</b>`, spanOf(u.id, only ? 'soc_ble' : 'est_pct', '%', 0).text)}
        ${plot('temps', 'Temperature', (only ? '' : key(col, 'Hottest pack', Q(hot, '°C'))) + key('var(--ink-2)', 'Inverter', live(f.ble, Q(T.inverter, '°C'))), '')}</div>`;

      // ---- packs and cells
      const limit = spreadLimit(s), td = (l, v) => `<td class="r" data-l="${l}">${v}</td>`, count = most(packs.map(p => p.cells.length)) || 0;
      const table = packs.length ? `<table class="ub-packs"><thead><tr><th>Pack</th><th>Charge</th><th class="r">Voltage</th><th class="r">Current</th>${only ? '' : '<th class="r">Lowest cell</th><th class="r">Spread</th>'}<th class="r">Hottest</th></tr></thead><tbody>${packs.map(p =>
        `<tr class="${p.ok ? '' : 'ub-old'}"><td><b class="ub-nb">${p.name}</b></td><td data-l="Charge"><span class="ub-pc">${Q(p.pct, '%')}</span><span class="ub-bar"><i style="width:${Math.max(0, Math.min(100, isNum(p.pct) ? p.pct : 0))}%"></i></span></td>${td('Voltage', Q(p.v, 'V', 2))}${td('Current', signed(p.cur))}${only ? ''
          : td('Lowest cell', isNum(p.low) ? `${F(p.low / 1000, 3)}${NB}V <span class="muted">#${p.at}</span>` : '–') + td('Spread', p.spread != null && p.spread >= limit ? `<b>⚠${NB}${Q(p.spread, 'mV')}</b>` : Q(p.spread, 'mV'))}${td('Hottest', Q(p.hot, '°C'))}</tr>`).join('')}</tbody></table>`
        : `<div class="ub-s">${init ? 'Waiting for the first pack readings' : 'No pack readings'}</div>`;
      const cells = count ? `<div class="ub-s ub-cellnote">Each cell: mV above the lowest cell in its pack <span class="ub-nb">(filled = lowest)</span></div>
        <div class="ub-cells" tabindex="0" role="group" aria-label="Cell differences, ${id}" style="--n:${count}"><b></b>${Array.from({ length: count }, (_, k) => `<span class="ub-n">${k + 1}</span>`).join('')}${packs.map(p => `<b class="ub-nb">${p.name}</b>` + Array.from({ length: count }, (_, k) => {
          const v = p.cells[k], d = isNum(v) ? v - p.low : null;
          return `<span class="${d == null || !p.ok ? 'ub-dim' : d === 0 ? 'ub-lo' : d >= limit ? 'ub-hi' : ''}" title="${p.name} cell ${k + 1}${d == null ? ': no reading' : `: ${F(v / 1000, 3)}${NB}V`}">${d == null ? '–' : F(d)}</span>`;
        }).join('')).join('')}</div>` : '';
      const age = only ? L.ble?.age_s : L.rs485?.age_s;
      const packNote = f.counted ? `${packs.length} ${packs.length === 1 ? 'pack' : 'packs'} · ${only ? 'Bluetooth' : 'RS485'}` : isNum(age) && !f.gone ? OLD + ' ' + agoOf(age) : 'not current';

      // ---- Pi: one row per reading, each beside its own graph
      const pi = s.pi || {}, metrics = piReadings(pi, HIST[u.id] || [], f.gone, init);
      const [look, health] = f.gone ? ['unknown', 'Unknown · no current reading'] : typeof piHealth === 'function' ? piHealth(pi.throttled) : ['unknown', 'Unknown'];
      const [pc, icon] = typeof PI_LOOK === 'object' ? PI_LOOK[look] : ['var(--axis)', ''];
      const up = isNum(pi.uptime_s) && pi.uptime_s >= 0 && !f.gone ? pi.uptime_s : null;
      const upText = up == null ? '–' : up >= 86400 ? `${Math.floor(up / 86400)}${NB}d ${Math.floor(up % 86400 / 3600)}${NB}h` : typeof dur === 'function' ? dur(up) : '–';
      const piRow = (key, name, unit) => `<div class="ub-now">${name} <b>${Q(metrics[key], unit)}</b><small>${E(metrics[key+'Note'])}</small></div><div class="chart" data-plot="${key}"></div>`;
      const c3 = `<div class="ub-c3"><div>${h3('Packs', `<small>${packNote}</small>`)}${table}${cells}</div>
        <div>${h3('Pi', `<span class="ub-health" style="--c:${pc}">${icon}<span>${E(health)}</span></span><small>Up ${upText}</small>`)}
          <div class="ub-pi">${piRow('cpu', 'CPU', '%')}${piRow('ram', 'RAM', '%')}${piRow('temp', 'Temp', '°C')}</div></div></div>`;

      // ---- links. NUT entries come from the configured stages, so they show without sizing; nothing when the server is off
      const nut = L.nut?.enabled === true ? (s.thresholds?.groups || PL.groups || []).filter(g => g?.name) : [];
      const item = (ok, name, text) => `<span${ok === false ? ' class="ub-bad"' : ''}><i class="${ok ? 'ub-iok' : ok === false ? 'ub-ibad' : 'ub-ioff'}">${ok ? '✓' : ok === false ? '✕' : init ? '…' : '?'}</i>${name}${text ? ` <span class="muted">${text}</span>` : ''}</span>`;
      const linkItem = (name, l) => { const a = isNum(l?.age_s) ? l.age_s : null; return f.gone ? item(null, name, 'unknown') : l?.ok ? item(true, name, a == null ? '' : agoOf(a)) : item(init ? null : false, name, a == null ? (init ? 'waiting' : 'no reading') : `${OLD} ${agoOf(a)}`); };
      const links = `<div class="ub-links">${linkItem('Bluetooth', L.ble)}${only ? '' : linkItem('RS485', L.rs485)}${L.nut?.enabled === true ? item(f.gone ? null : L.nut.ok === false || s.safety?.nut_ok === false ? false : true,
        `NUT ${!nut.length ? 'server' : nut.map(g => `<code class="nutid">${E(code(u.id) + '-' + g.name)}</code>`).join(', ')}`, f.gone || typeof nutClientText !== 'function' ? '' : E(nutClientText(L.nut))) : ''}${s.dash ? item(!f.gone, 'Dashboard', f.gone ? 'no contact' : isNum(s.dash.age_s) ? 'synced ' + agoOf(s.dash.age_s) : 'connected') : ''}</div>`;
      const historyWarning = historyNote(u.id);
      return shell(say, right, `<div class="ub-body">${c1}${plots}${c3}</div>${links}${historyWarning ? alert('warning',historyWarning) : ''}`);
    }

    function comparison() {
      const cols = list.map(u => {
        const s = ST[u.id], ok = s && !s.error;
        const f = ok ? facts(u, s) : null;
        if (f) f.pi = piReadings(s.pi || {}, []);
        return {u, s:ok ? s : null, f};
      });
      const labels = new Set(cols.map(c => c.f?.first).filter(Boolean).map(g => g.label || g.name));
      // Values that aren't current stay visible but grey and marked, never mixed in as if they were live.
      const row = (name, current, value) => `<tr><th scope="row">${name}</th>${cols.map(({ u, s, f }) => {
        if (!s) return '<td class="muted">–</td>';
        const v = value(s, f, u), was = !current(f) && v !== '–';
        return `<td${was ? ' class="muted" title="Last known, not current"' : ''}>${v}${was ? '<span class="ub-was">last known</span>' : ''}</td>`;
      }).join('')}</tr>`;
      const ble = f => f.ble, always = () => true, run = f => f.counted;
      return `<table class="ub-side"><thead><tr><th></th>${cols.map(({ u }, i) => `<th style="--u:${SER[i % SER.length]}"><span class="utag">${E(code(u.id))}</span><small>${E(nameOf(u.id))}</small></th>`).join('')}</tr></thead><tbody>
        ${row('Grid', always, s => gridNow(s) === true ? 'Present' : gridNow(s) === false ? '<b>⚠ Lost</b>' : 'Unknown')}
        ${row('Automatic shutdown', always, (s, f) => modes(s, f.live).auto[1])}
        ${row(labels.size === 1 ? 'Until ' + E([...labels][0]) : 'Until first shutdown', always, (s, f) => untilFirst(s, f))}
        ${row('Charge', run, (s, f) => Q(f.pct, '%'))}
        ${row('Voltage', f => f.battery, s => Q(s.battery?.v, 'V', 1))}
        ${row('Load', ble, s => Q(s.power?.load_w, 'W'))}
        ${row('Largest cell spread', run, (s, f) => { const v = most(f.packs.filter(p => p.ok).map(p => p.spread)); return v >= spreadLimit(s) && v != null ? `<b>⚠${NB}${Q(v, 'mV')}</b>` : Q(v, 'mV'); })}
        ${row('Hottest pack', run, (s, f) => Q(most(f.packs.filter(p => p.ok).map(p => p.hot)), '°C'))}
        ${row('Inverter', ble, s => Q(s.temps?.inverter, '°C'))}
        ${row('Pi CPU', f => !f.gone, (s,f) => Q(f.pi.cpu, '%'))}
        ${row('Pi RAM', f => !f.gone, (s,f) => Q(f.pi.ram, '%'))}
        ${row('Pi temperature', f => !f.gone, (s,f) => Q(f.pi.temp, '°C'))}
      </tbody></table>`;
    }
    // Align all plots to the union of wall minutes, including holes. Only the
    // comparison plots shade a grid failure recorded by a different unit.
    function drawChart() {
      const minutes = new Map();
      for (const {id} of list) for (const r of HIST[id] || []) {
        const ts = String(r?.ts || '').slice(0, 16) + ':00';
        if (!Number.isFinite(historyTime(ts))) continue;
        if (!minutes.has(ts)) minutes.set(ts, {ts, samples:new Map()});
        const slot = minutes.get(ts);
        slot.samples.set(id, r);
        if (r.grid?.[1] === 0) slot.grid = r.grid;
      }
      const source = [...minutes.values()].sort((a,b) => a.ts.localeCompare(b.ts));
      const {options} = timeline(source, 1);
      let cursor;
      const onPoint = i => {
        if (i === cursor) return;
        cursor = i;
        // Batch geometry reads and tooltip writes across all linked plots.
        const charts = [...box.querySelectorAll('.chart svg')];
        const widths = charts.map(svg => i == null ? 0 : svg.getBoundingClientRect().width);
        const pending = charts.map((svg,k) => svg.showPoint?.(i,widths[k])).filter(Boolean);
        const sizes = pending.map(p => p.tip.offsetWidth);
        pending.forEach((p,k) => p.place(sizes[k]));
      };
      const full = fullScale('auScale'), bounds = list.map(u => kept.get(u.id));
      const byUnit = list.map(({id}, i) => {
        const s = ST[id], reported = bleOnly(s);
        const {rows, options} = timeline(source.map(({ts,samples}) => ({...samples.get(id), ts})), 1);
        for (const row of rows) {
          row.hot_c = row.hot_c ?? hottestPack(row);
          for (const d of PI_ROWS) row[d.key] = piTriple(row, d);
        }
        const series = (key, label, ink = color(i)) => historySeries(rows, key, label, ink);
        const neutral = 'var(--ink-2)';
        const data = {
          volts:series('batt_v', 'Battery'), load:series('load_w', 'Load'), grid:series('in_w', 'Grid in', neutral),
          hot:series('hot_c', 'Hottest pack'), inverter:series('inv_t', 'Inverter', neutral),
          charge:reported ? series('soc_ble', 'Reported') : series('est_pct', 'Estimated'),
          cpu:series('pi_cpu_pct', 'CPU'), ram:series('pi_ram_pct', 'RAM'), temp:series('pi_temp_c', 'Pi temperature')
        };
        const groups = s?.plan?.groups || [], capacity = s?.plan?.full_wh;
        // Only counted charge shares the plan's percentage basis. A fallback
        // Bluetooth percentage can include a safety margin in the plan.
        const guides = !reported && isNum(capacity) && capacity > 0 && s.plan.left_src === 'counted'
          ? groups.flatMap((g,k) => isNum(g.wh) ? [{value:g.wh / capacity * 100, label:(k+1) + ' ' + (g.label || g.name)}] : []) : [];
        return {id, data, options, guides, reported};
      });
      const units = {volts:'V', power:'W', load:'W', temps:'°C', hot:'°C', charge:'%', cpu:'%', ram:'%', temp:'°C'};
      function plot(el, key, data, opt, extra, ids) {
        if (!data.some(d => d.v.some(Number.isFinite))) {
          el._draw = null;
          el.textContent = !ids.length ? 'Pack temperature history requires RS485'
            : ids.some(id => historyFailed.has(id)) ? 'History is unavailable right now'
            : ids.every(id => HIST[id] === undefined) ? 'Loading history…' : 'No readings in this range';
          return;
        }
        const scale = key === 'volts' ? voltageScale(data, full, ids.map(id => kept.get(id)))
          : key === 'power' || key === 'load' ? powerScale(data, full)
          : key === 'charge' ? {lo:0,hiMin:100,step:25}
          : full ? {lo:0,hiMin:60,minStep:1} : fitScale(data,20,1);
        const dec = key === 'volts' ? 2 : units[key] === '°C' ? 1 : 0;
        lineChart(el, data, {...opt, ...scale, ...extra, bridge:0, onPoint,
          tipFn:i => seriesTip(data, i, units[key], dec)});
      }
      byUnit.forEach(({id,data,options,guides,reported}, i) => {
        for (const el of $('auCards').children[i].querySelectorAll('[data-plot]')) {
          const key = el.dataset.plot;
          const series = key === 'power' ? [data.load,data.grid] : key === 'temps' ? (reported ? [data.inverter] : [data.hot,data.inverter]) : [data[key]];
          const extra = {minWidth:140};
          if (key === 'charge') extra.guides = guides;
          const pi = {cpu:PI_ROWS[0],ram:PI_ROWS[1],temp:PI_ROWS[2]}[key];
          const values = pi && seriesValues(series);
          if (values?.length) {
            const [lo, hi] = pi.scale(values, full);
            Object.assign(extra, {lo,hiMin:hi,step:hi-lo,exact:true,tickDec:0,h:key === 'temp' ? 62 : 46,
              padB:key === 'temp' ? 20 : 7, xlabels:key === 'temp' ? options.xlabels : []});
          }
          plot(el, key, series, options, extra, [id]);
        }
      });
      for (const el of $('auCompare').querySelectorAll('[data-compare]')) {
        const key = el.dataset.compare;
        const included = byUnit.filter(u => key !== 'hot' || !u.reported);
        const series = included.map(({id,data}) => ({...data[key],
          name:code(id) + (key === 'charge' ? ' · ' + data[key].name : '')}));
        plot(el, key, series, options, {h:144, minWidth:140}, included.map(u => u.id));
      }
      voltageCaption($('keepAll'), bounds.every(Boolean) ? bounds : []);
      $('auLegend').innerHTML = list.map(({id}, i) =>
        `<span><span class="sw" style="background:${color(i)}"></span>${E(code(id))} · ${E(nameOf(id))}${bleOnly(ST[id]) ? ' (reported charge, no pack temperature history)' : ''}${historyFailed.has(id) ? ' · ' + historyNote(id) : HIST[id]?.length === 0 ? ' · no history' : ''}</span>`).join('') +
        '<span><span class="sw avg"></span>Average</span><span><span class="sw mm"></span>Minimum to maximum</span><span><span class="sw" style="background:var(--band)"></span>Grid outage</span>';
    }
    function drawEvents() {
      let rows = [];
      list.forEach(u => {
        const evs = typeof levelize === 'function' ? levelize((EVS[u.id] || []).slice()) : (EVS[u.id] || []);
        evs.forEach(e => rows.push({ e, u: u.id }));
      });
      rows = rows.filter(r => ['error', 'warning', 'info'].includes(r.e._lv || 'info'));
      // Only coalesce matching grid transitions in the same minute.
      const seen = {};
      rows.sort((a, c) => c.e.ts.localeCompare(a.e.ts));
      const out = [];
      for (const r of rows) {
        const k = r.e.type === 'grid_lost' || r.e.type === 'grid_back' ? r.e.type + r.e.ts.slice(0, 16) : null;
        if (k && seen[k]) { seen[k].u.push(r.u); continue; }
        const x = { e: r.e, u: [r.u] }; if (k) seen[k] = x; out.push(x);
      }
      const tag = us => [...new Set(us)].map(id =>
        `<span class="utag" style="border-color:${color(list.findIndex(u => u.id === id))}">${E(code(id))}</span>`).join(' ');
      document.getElementById('auEvents').innerHTML = out.slice(0, 12).map(({ e, u }) =>
        `<tr><td style="white-space:nowrap">${typeof lvDot === 'function' ? lvDot(e._lv || 'info') : ''}${E(e.ts.slice(5, 16).replace('T', ' '))}</td><td>${tag(u)}</td><td>${E(typeof evName === 'function' ? evName(e) : e.type)}</td></tr>`).join('')
        || '<tr><td class="muted">No events yet</td></tr>';
    }
    const refresh = () => poll(true);
    refresh();
    setInterval(poll, 5000); setInterval(pollSlow, 60000);
    window.addEventListener('pnut-initializing', refresh);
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
