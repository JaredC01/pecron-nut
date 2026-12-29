// Battery history: outages, recharges, cell sag, comparison, coverage and CSV export. Read-only.
// Data comes only from window.batteryData.load() (battery-data.js). app.js calls the hooks at the bottom.
// Either script may arrive first.
(() => {
  const NB = '\u00a0', num = Number.isFinite, FRESH = 0;
  const st = {view: 'out', out: null, outTs: null, kind: 'all', band: 0, cell: null, base: null, pick: null,
    metric: 'cell', cov: 24, ds: 'outages', rows: 30, flags: true};
  let D = null, failed = false, seq = 0, drawnLight = null, saved = '';

  // ---- text helpers. Pack names and notes come from the unit: escape them wherever they become HTML.
  const q = (v, u, d = 0) => num(v) ? fmt(v, d) + NB + u : '–';
  const when = x => { const t = x == null ? NaN : historyTime(typeof x === 'number' ? D.iso(x) : x); return num(t) ? t : null; };
  const day = x => { const t = when(x); return t == null ? '–' : historyDay(t); };
  const hm = x => { const t = when(x); return t == null ? '–' : historyClock(t); };
  const mins = n => n >= 60 ? `${Math.floor(n / 60)}${NB}h ${n % 60}${NB}m` : `${n}${NB}min`;
  const span = (seconds, minutes) => {
    const s = num(seconds) ? seconds : num(minutes) ? minutes * 60 : null;
    return s == null ? '–' : s < 60 ? `${Math.round(s)}${NB}s` : mins(Math.round(s / 60));
  };
  const V = mv => num(mv) ? fmt(mv / 1000, 3) + NB + 'V' : '–';
  // Pack labels are for the page only (packLabel in app.js): d.packs keeps the stored names, and so does the CSV.
  const packName = p => packLabels(D.packs).get(D.packs[p]) ?? 'Pack', packOrder = d => packSort(d.packs).map(n => d.packs.indexOf(n));
  const cellName = l => `${packName(l.p)} cell ${l.c + 1}`, cell = l => esc(cellName(l));
  const total = c => c ? c[0] + c[1] + c[2] : 0, pc = c => total(c) ? c[0] / total(c) * 100 : 0;
  const pctText = v => v >= 99.95 ? '100' + NB + '%' : q(Math.min(99.9, v), '%', 1);
  const covText = c => !total(c) ? 'no whole minutes to measure'
    : `<b>${pctText(pc(c))}</b> measured · ${fmt(c[1])}${NB}min carried forward · ${fmt(c[2])}${NB}min missing`;
  const middle = a => { const s = a.filter(num).sort((x, y) => x - y), n = s.length; return n ? (s[(n - 1) >> 1] + s[n >> 1]) / 2 : null; };
  const least = a => a.reduce((x, y) => Math.min(x, y), Infinity), most = a => a.reduce((x, y) => Math.max(x, y), -Infinity);

  const VIEWS = [['out', 'Outages'], ['re', 'Recharges'], ['sag', 'Cell sag'], ['cmp', 'Compare'], ['cov', 'Coverage'], ['csv', 'Export']];
  // Sag and Compare need cell readings: a unit set up without RS485 doesn't get those views
  const views = () => noRs() ? VIEWS.filter(([id]) => id !== 'sag' && id !== 'cmp') : VIEWS;
  const KIND = {float: 'Normal top-up', after_outage: 'After outage', unknown: 'Start not seen'};
  const kind = r => Object.hasOwn(KIND, r.kind) ? r.kind : 'unknown';
  const dot = k => `<i class="kdot ${k}"></i>`;
  const seg = (name, opts, cur) => `<span class="seg" role="group">${opts.map(([v, t]) => `<button type="button" data-set="${name}" data-v="${v}" class="${v === cur ? 'on' : ''}" aria-pressed="${v === cur}">${t}</button>`).join('')}</span>`;
  const sel = (name, opts, cur) => `<select data-sel="${name}">${opts.map(([v, t]) => `<option value="${esc(v)}"${String(v) === String(cur) ? ' selected' : ''}>${esc(t)}</option>`).join('')}</select>`;
  const covKey = '<div class="legend covkey"><span><i class="k-m"></i>Measured</span><span><i class="k-c"></i>Carried forward</span><span><i class="k-x"></i>Missing</span></div>';
  const fact = (l, v, s) => `<div><div class="l">${l}</div><div class="v">${v}</div><div class="s">${s}</div></div>`;
  const empty = (title, text) => `<div class="card cc"><h3>${title}</h3><p class="muted end">${text}</p></div>`;
  const line = (v, name, color, x = {}) => ({name, color, v, min: v, max: v, ...x});
  const put = html => { $('bhView').innerHTML = html; };

  // Coverage strip. inset lines it up with a chart's plot area (46 px left, 10 px right).
  function strip(el, arr, from, n, inset = true) {
    from = Math.max(0, from); n = Math.min(n, arr.length - from);
    if (!(n > 0)) { el._draw = null; el.replaceChildren(); return; }
    const W = chartBox(el, strip, [arr, from, n, inset]), L = inset ? 46 : 0, w = W - L - (inset ? 10 : 0), H = 18;
    const bins = Math.min(n, Math.floor(w / 2)), bw = w / bins, path = ['', ''];
    for (let i = 0; i < bins; i++) {
      const c = [0, 0, 0], a = from + Math.floor(i * n / bins), b = Math.max(a + 1, from + Math.floor((i + 1) * n / bins));
      for (let m = a; m < b; m++) c[arr[m]]++;
      let y = H - 1;
      for (const k of [0, 1]) {
        const h = (H - 2) * c[k] / (b - a);
        if (h) path[k] += `M${(L + i * bw).toFixed(2)} ${(y - h).toFixed(2)}h${bw.toFixed(2)}v${h.toFixed(2)}h-${bw.toFixed(2)}z`;
        y -= h;
      }
    }
    const id = 'hatch-' + el.id;
    el.innerHTML = `<svg viewBox="0 0 ${W} ${H}" height="${H}" aria-hidden="true"><defs><pattern id="${id}" width="4" height="4" patternUnits="userSpaceOnUse" patternTransform="rotate(45)"><rect width="2" height="4" fill="var(--warning)"/></pattern></defs>
      <path d="${path[0]}" fill="var(--series-1)"/><path d="${path[1]}" fill="url(#${id})"/><rect x="${L + .5}" y=".5" width="${w - 1}" height="${H - 1}" fill="none" stroke="var(--ink-2)" opacity=".6"/></svg>`;
  }

  // ---- 1. outages
  function vOut() {
    const d = D, wanted = st.outTs != null ? d.outages.find(o => o.ts === st.outTs) : d.outages.find(o => o.id === st.out);
    const o = wanted || d.outages.at(-1), lost = st.outTs != null && !wanted;
    if (!o) return put(empty('Outages', 'No outages in the last 30 days.'));
    if (wanted) { st.out = o.id; st.outTs = null; }
    const r = o.recharge, p = o.low?.p ?? packOrder(d)[0] ?? 0, w = esc(packName(p)), counted = o.currentMinutes ?? o.cov[0], part = counted < o.min, gapW = o.bcov && o.bcov[0] < o.min;
    const bleOnly = noRs(), load = o.bcov || [0, 0, 0];
    const side = x => bleOnly ? (x.min && pc(x.bcov) < 95 ? '⚠ ' + pctText(pc(x.bcov)) + ' measured' : num(x.minV) ? q(x.minV, 'V', 2) + ' low' : 'no voltage reading') : pc(x.cov) < 95 && x.min ? '⚠ ' + pctText(pc(x.cov)) + ' measured' : x.low ? V(x.low.v) + ' low' : 'no cell reading';
    const full = !r ? 'none recorded' : r.end == null ? `started ${hm(r.startTs ?? r.start)}<br>no end recorded`
      : `${r.cut ? 'stopped by an outage' : num(r.to) ? `ended at ${q(r.to, '%', 1)},` : 'ended'} ${day(r.endTs ?? r.end)}, ${hm(r.endTs ?? r.end)}<br>started ${hm(r.startTs ?? r.start)}`;
    put(`${lost ? '<div class="note" role="status">That outage is not in the 30 days kept here. The latest one is shown.</div>' : ''}
      <div class="split"><div class="card cc"><h3><span>Outages</span><small>last 30 days · ${d.outages.length}</small></h3><div class="picks">${[...d.outages].reverse().map(x => `<button type="button" class="pick${x === o ? ' on' : ''}" data-out="${esc(x.id)}" aria-pressed="${x === o}"><b>${day(x.start)}, ${hm(x.start)}</b><b class="r">${span(x.seconds, x.min)}</b><span>${num(x.avg) ? q(x.avg, 'W') + ' average' : 'No load reading'}${x.note ? ' · ' + esc(x.note) : ''}</span><span class="r">${side(x)}</span></button>`).join('')}</div></div>
      <div class="card cc"><h3><span>${day(o.start)}, ${hm(o.start)}–${hm(o.ts ?? o.end)}</span><small>${span(o.seconds, o.min)} on battery${o.note ? ' · ' + esc(o.note) : ''}</small></h3>
      <div class="facts${bleOnly ? ' trio' : ''}">
        ${bleOnly ? fact('Lowest battery voltage', q(o.minV, 'V', 2), 'Bluetooth reading') : fact('Weakest cell', V(o.low?.v), o.low ? `${cell(o.low)} at ${hm(o.low.m)}<br>lowest fresh 1-minute average` : 'no fresh cell reading')}
        ${fact('Load', q(o.avg, 'W'), num(o.avg) ? `average · peak ${q(o.peak, 'W')}<br>${gapW ? 'at least ' : ''}${q(o.wh, 'Wh')} delivered` : 'no load reading')}
        ${bleOnly ? '' : fact('Charge used', num(o.ah) ? (part ? '≥' + NB : '') + q(o.ah, 'Ah', 1) : '–', !num(o.ah) ? 'no current reading' : part ? `at least: counted in ${counted} of ${o.min}${NB}min<br>gaps are not filled in` : `${fmt(o.from, 1)} → ${q(o.to, '%', 1)} calculated<br>all ${o.min}${NB}min measured`)}
        ${fact('Recharge', r?.end != null ? span(r.seconds, r.end - r.start) : '–', full)}
      </div>
      ${bleOnly ? `<div class="lab">Load (W) · average and range</div><div class="chart" id="oW" role="img" aria-label="Load"></div>
      ${o.min ? `<div class="lab">Power reading coverage during the outage: ${covText(load)}</div><div class="cov" id="oCov"></div>${covKey}` : '<div class="lab">Shorter than a minute, so no full minute of readings falls inside it.</div>'}` : `<div class="lab">${o.low ? `Lowest cell in ${w} and the pack median (V)` : `${w} median cell (V)`}</div><div class="chart" id="oV" role="img" aria-label="Weakest cell and pack median voltage"></div>
      <div class="legend">${o.low ? `<span><span class="sw" style="background:var(--critical)"></span>${cell(o.low)}</span>` : ''}<span><span class="sw" style="background:var(--series-1)"></span>${w} median</span><span><span class="sw" style="background:var(--band)"></span>Grid outage</span></div>
      <div class="half"><div><div class="lab">Load (W) · average and range</div><div class="chart" id="oW" role="img" aria-label="Load"></div></div><div><div class="lab">Calculated charge (%)</div><div class="chart" id="oE" role="img" aria-label="Calculated charge"></div></div></div>
      ${o.min ? `<div class="lab">Battery reading coverage during the outage: ${covText(o.cov)}</div><div class="cov" id="oCov"></div>${covKey}` : '<div class="lab">Shorter than a minute, so no full minute of readings falls inside it.</div>'}
      ${num(o.evMin) ? `<p class="fine end">Event minimum: ${V(o.evMin)}. The grid-back event keeps this brief low without a cell number, so it can sit below the 1-minute average above.</p>` : ''}`}</div></div>`);
    const a = Math.max(0, o.start - 20), b = Math.min(d.N, Math.max(r?.end ?? 0, o.end) + 30), src = [];
    for (let m = a; m < b; m++) src.push({ts: d.iso(m), m, grid: [d.grid[m], d.grid[m]]});
    // timeline() may add filler rows without an index (a clock change): those are gaps
    const {rows, options} = timeline(src, 1), at = (flags, f) => rows.map(x => { const v = x.m == null || flags[x.m] !== FRESH ? null : f(x.m); return num(v) ? v : null; });
    const volt = v => num(v) ? v / 1000 : null;
    const vs = [line(at(d.rs, m => volt(middle(d.packAt(m, p) || []))), `${packName(p)} median`, 'var(--series-1)')];
    if (o.low) vs.push(line(at(d.rs, m => volt(d.packAt(m, p)?.[o.low.c])), cellName(o.low), 'var(--critical)'));
    const lw = [{name: 'Load', color: 'var(--series-1)', v: at(d.ble, m => d.load[m]), min: at(d.ble, m => d.loadMin[m]), max: at(d.ble, m => d.loadMax[m])}];
    const es = [line(at(d.rs, m => d.est[m]), 'Calculated', 'var(--series-1)')], lowest = least(es[0].v.filter(num));
    if (bleOnly) {
      lineChart($('oW'), lw, {...options, ...powerScale(lw), tipFn: i => seriesTip(lw, i, 'W')});
      if (o.min) strip($('oCov'), d.ble, o.start, o.min);
      return;
    }
    lineChart($('oV'), vs, {...options, ...fitScale(vs, .1, .01), tickDec: 2, tipFn: i => seriesTip([...vs].reverse(), i, 'V', 3)});
    lineChart($('oW'), lw, {...options, ...powerScale(lw), h: 140, tipFn: i => seriesTip(lw, i, 'W')});
    lineChart($('oE'), es, {...options, lo: num(lowest) ? Math.max(0, Math.floor((lowest - 2) / 10) * 10) : 0, hiMin: 100, h: 140, tipFn: i => seriesTip(es, i, '%', 1)});
    if (o.min) strip($('oCov'), d.rs, o.start, o.min);
  }

  // ---- 2. recharges
  const startAt = r => r.readingTs ?? r.reading ?? r.startTs ?? r.start;
  const reEnd = (r, newest) => r.end != null ? q(r.to, '%', 1) : newest && S?.charging ? 'charging' : 'no end recorded';
  function vRe() {
    const all = D.recharges;
    if (!all.length) return put(empty('Recharge history', 'No recharges in the last 30 days.'));
    const list = all.filter(r => st.kind === 'all' || kind(r) === st.kind).reverse(), n = k => all.filter(r => kind(r) === k).length, odd = n('unknown');
    if (noRs()) return put(`<div class="card cc"><h3><span>Recharge history</span><small>last 30 days</small></h3>
      <div class="ctl">${seg('kind', [['all', `All ${all.length}`], ['float', `Normal top-ups ${n('float')}`], ['after_outage', `After outage ${n('after_outage')}`]], st.kind)}</div>
      <p class="muted">A normal top-up starts by itself while the grid is on. A recharge after an outage follows a loss of grid power.</p>
      ${!list.length ? '<p class="muted end">None of this type in the last 30 days.</p>' : `<div class="tscroll"><table><tr><th>Started</th><th>Type</th><th class="r">Duration</th></tr>${list.map(r => `<tr><td>${day(r.startTs ?? r.start)}, ${hm(r.startTs ?? r.start)}</td><td>${dot(kind(r))}${KIND[kind(r)]}</td><td class="r">${r.end != null ? span(r.seconds, r.end - r.start) : r === all.at(-1) && S?.charging ? 'charging' : 'no end recorded'}${r.cut ? '<br><span class="fine">stopped by an outage</span>' : ''}</td></tr>`).join('')}</table></div>`}
      <p class="fine end">Reported charge at each start is on the Overview chart. Amp-hours and calculated charge need the RS485 pack link.</p></div>`);
    put(`<div class="card cc"><h3><span>Recharge history</span><small>last 30 days</small></h3>
      <div class="ctl">${seg('kind', [['all', `All ${all.length}`], ['float', `Normal top-ups ${n('float')}`], ['after_outage', `After outage ${n('after_outage')}`]], st.kind)}</div>
      <p class="muted">A normal top-up starts by itself while the grid is on. A recharge after an outage follows a loss of grid power.</p>
      ${!list.length ? '<p class="muted end">None of this type in the last 30 days.</p>' : `<div class="lab">Calculated charge, start to finish (%)</div><div class="chart" id="reC" role="img" aria-label="Start and end charge of each recharge"></div>
      <div class="legend" style="margin:6px 0 12px"><span>${dot('float')}Normal top-up</span><span>${dot('after_outage')}Recharge after outage</span>${odd ? `<span>${dot('unknown')}Start not seen</span>` : ''}<span>Marker = start, line end = finish</span></div>
      <div class="tscroll"><table class="tight"><tr><th>Start reading</th><th>Type</th><th class="r">Start → end</th><th class="r">Duration</th><th class="r opt">Added</th><th class="r opt">Average current</th><th class="opt">Coverage</th></tr>${list.map(r => `<tr><td>${day(startAt(r))}, ${hm(startAt(r))}</td><td title="${KIND[kind(r)]}">${dot(kind(r))}<span class="kname">${KIND[kind(r)]}</span></td><td class="r">${r.legacy ? '<span title="No reading at first detection">~</span>' : ''}${fmt(r.from, 1)} → ${reEnd(r, r === all.at(-1))}${r.cut ? '<br><span class="fine">stopped by an outage</span>' : ''}</td><td class="r">${r.end != null ? span(r.seconds, r.end - r.start) : '–'}</td><td class="r opt">${q(r.ah, 'Ah', 1)}</td><td class="r opt">${r.end != null && num(r.ah) && (r.currentMinutes ?? r.cov?.[0]) ? q(r.ah / ((r.currentMinutes ?? r.cov[0]) / 60), 'A', 1) : '–'}</td><td class="opt">${total(r.cov) ? pctText(pc(r.cov)) + ' measured' : '–'}</td></tr>`).join('')}</table></div>`}
      <p class="fine end">Percentages are calculated from measured current since the last full charge. Duration runs from first detection.${list.some(r => r.legacy) ? ' ~ means the start was recorded at confirmation, about a minute after charging began.' : ''}${odd ? ' Start not seen means charging was already under way when recording began.' : ''}</p></div>`);
    if (list.length) reChart($('reC'), list);
  }
  function reChart(el, list) {
    const W = chartBox(el, reChart, [list]), L = W < 480 ? 58 : 110, R = 14, rh = 24, H = list.length * rh + 24, X = v => L + (W - L - R) * Math.max(0, Math.min(100, v)) / 100;
    let s = `<svg viewBox="0 0 ${W} ${H}" width="${W}" height="${H}">`;
    for (const v of [0, 25, 50, 75, 100]) s += `<line x1="${X(v)}" x2="${X(v)}" y1="2" y2="${H - 20}" stroke="var(--grid)"/><text x="${X(v)}" y="${H - 5}" text-anchor="${v === 100 ? 'end' : 'middle'}" font-size="11" fill="var(--ink-2)">${v}</text>`;
    list.forEach((r, i) => {
      const y = i * rh + 13, k = kind(r), f = k === 'float', c = f ? 'var(--series-2)' : k === 'unknown' ? 'var(--axis)' : 'var(--ink-2)', at = startAt(r);
      s += `<text x="${L - 14}" y="${y + 4}" text-anchor="end" font-size="11" fill="var(--ink-2)">${day(at)}${W < 480 ? '' : ', ' + hm(at)}</text>`;
      if (!num(r.from)) { s += `<text x="${L + 4}" y="${y + 4}" font-size="11" fill="var(--ink-2)">no charge reading</text>`; return; }
      s += `<line x1="${X(r.from)}" x2="${X(num(r.to) ? r.to : r.from)}" y1="${y}" y2="${y}" stroke="${c}" stroke-width="4" stroke-linecap="round"/><circle cx="${X(r.from)}" cy="${y}" r="6" fill="${f ? c : 'var(--surface)'}" stroke="${c}" stroke-width="2.5"/><text x="${X(r.from) - 12}" y="${y + 4}" text-anchor="${r.from < 20 ? 'start' : 'end'}" ${r.from < 20 ? 'dx="26" dy="-9"' : ''} font-size="11" fill="var(--ink)">${fmt(r.from, 1)}</text>`;
    });
    el.innerHTML = s + '</svg>';
  }

  // ---- 3. cell sag at similar loads. Shorter outages never fill the 5-45 minute window.
  const longSags = d => (d.sags || []).filter(s => s.o.min >= 45);
  const eligible = s => s.o.from >= 85 && pc(s.cov) >= 95 && pc(s.baseline) >= 95;
  // Rank by usable observations before total count, including on the Cells tab.
  function bands(d) {
    const groups = [];
    for (const s of longSags(d).filter(s => num(s.o.avg)).sort((a, b) => a.o.avg - b.o.avg)) {
      const w = s.o.avg;
      const g = groups.at(-1);
      if (g && w <= g.lo * 1.4) {
        g.hi = w; g.count++; if (eligible(s)) g.used++;
      } else groups.push({lo:w, hi:w, count:1, used:+eligible(s)});
    }
    return groups.sort((a, b) => b.used-a.used || b.count-a.count).slice(0, 4).map(g => {
      const lo = Math.floor(g.lo / 50) * 50; return [lo, Math.max(lo + 50, Math.ceil(g.hi / 50) * 50)];
    });
  }
  const xAt = (s, p, c) => { const v = s.x?.[p]?.[c]; return num(v) ? v : null; };
  function sagView(d, band) {
    const list = bands(d), at = list[band] ? band : 0, [lo, hi] = list[at] || [0, 0], all = longSags(d);
    const used = all.filter(s => num(s.o.avg) && s.o.avg >= lo && s.o.avg <= hi && eligible(s));
    const cells = packOrder(d).flatMap(p => Array.from({length: 16}, (_, c) => {
      const v = used.map(s => xAt(s, p, c)).filter(num);
      return {p, c, hits: v.filter(x => x >= 5).length, med: middle(v)};
    }));
    const enough = used.length >= 3, rec = enough ? cells.filter(x => x.hits >= 3 && x.hits / used.length >= .75) : [];
    return {list, at, all, used, cells, enough, rec};
  }
  function sagSay(v) {
    return !v.enough ? `<b>Not enough outages to judge.</b> ${v.used.length} of the 3 needed meet the load, length, charge and coverage criteria.`
      : v.rec.length ? v.rec.map(r => `<b>${cell(r)} sagged more than its pack in ${r.hits} of ${v.used.length} similar outages.</b> The typical extra drop was ${q(r.med, 'mV', 1)}.`).join(' ')
      : `<b>No cell sags repeatedly.</b> No cell dropped 5${NB}mV or more below its pack in at least 3 of ${v.used.length} similar outages.`;
  }
  function vSag() {
    const v = sagView(D, st.band), top = [...v.cells].sort((a, b) => (b.med ?? -Infinity) - (a.med ?? -Infinity));
    const c = st.cell && v.cells.find(x => x.p === st.cell[0] && x.c === st.cell[1]) || v.rec[0] || top[0];
    if (!c || !v.all.length) return put(empty('Repeated cell sag', `No outage of 45${NB}min or longer in the last 30 days, so there is nothing to compare yet.`));
    const shade = x => x.med == null ? 'background:var(--surface-2)' : `background:color-mix(in srgb, var(--series-2) ${Math.round(Math.max(0, Math.min(1, x.med / 12)) * 85)}%, var(--surface-2));color:var(--ink)`;
    put(`<div class="card cc"><h3><span>Repeated cell sag</span><small>5–45${NB}min after grid loss</small></h3>
      ${v.list.length ? `<div class="ctl"><span>Similar load</span>${seg('band', v.list.map(([a, b], i) => [i, `${fmt(a)}–${fmt(b)}${NB}W`]), v.at)}</div>` : ''}
      <p>${sagSay(v)}</p>
      <div class="lab" style="margin-bottom:6px">Typical extra drop below the pack median (mV)</div>
      <div class="sagrow sagnum"><span></span><div class="sagcells">${Array.from({length: 16}, (_, i) => `<span class="cellbtn">${i + 1}</span>`).join('')}</div></div>
      ${packOrder(D).map(p => `<div class="sagrow"><b title="${esc(packName(p))}">${esc(packName(p))}</b><div class="sagcells">${v.cells.filter(x => x.p === p).map(x => `<button type="button" class="cellbtn${x === c ? ' on' : ''}${v.rec.includes(x) ? ' rec' : ''}" style="${shade(x)}" data-cell="${p},${x.c}" aria-pressed="${x === c}" aria-label="${cell(x)}: ${x.med == null ? 'no data' : fmt(x.med, 1) + ' mV'}">${x.med == null ? '–' : fmt(Math.max(0, x.med), 0)}</button>`).join('')}</div></div>`).join('')}
      <div class="legend" style="margin-top:8px"><span><span class="sw" style="background:color-mix(in srgb, var(--series-2) 85%, var(--surface-2))"></span>12${NB}mV or more</span><span><span class="sw" style="background:var(--surface-2);box-shadow:inset 0 -3px 0 var(--critical)"></span>Repeated</span><span>Choose a cell to see each outage</span></div></div>
      <div class="split even"><div class="card cc"><h3><span>${cell(c)}</span><small>extra drop in each outage (mV)</small></h3><div class="ctl"><label>Cell ${sel('cell', v.cells.map(x => [`${x.p},${x.c}`, cellName(x)]), `${c.p},${c.c}`)}</label></div>
        <div class="chart" id="sagC" role="img" aria-label="Extra sag in each outage"></div><div class="legend" style="margin-top:6px"><span>${dot('float')}Similar load, counted</span><span>${dot('after_outage')}Excluded</span></div></div>
      <div class="card cc"><h3>How it is worked out</h3><ul class="how"><li>Each cell is compared with its own pack’s median, so the whole pack’s drop does not count.</li><li>The baseline averages the 20${NB}min before grid loss. We subtract it from the average for minutes 5–45 on battery.</li><li>Both periods must have at least 95${NB}% fresh readings. Carried readings are left out.</li><li>Outages must last at least 45${NB}min and start at 85${NB}% or more calculated charge.</li><li>Repeated means 5${NB}mV or more in at least 3 outages and 75${NB}% of them. This is a proposed rule.</li></ul><p class="fine end">Repeated sag is a reason to watch a cell. Connections and temperature can also affect the reading.</p></div></div>`);
    const y = s => xAt(s, c.p, c.c), pad = a => [null, ...a, null], used = new Set(v.used), n = v.all.length;
    const inn = v.all.map(s => used.has(s) ? y(s) : null), out = v.all.map(s => used.has(s) ? null : y(s)), ys = v.all.map(y).filter(num);
    const hi = Math.max(16, most(ys)), lo = Math.min(0, least(ys));
    lineChart($('sagC'), [line(pad(inn), 'In', 'var(--series-2)', {dots: true}), line(pad(out), 'Out', 'var(--ink-2)', {dots: true, ring: true})], {
      lo, hiMin: hi, step: hi - lo > 28 ? undefined : 4, ref: 5, refColor: 'var(--ink-2)', refLabel: '5' + NB + 'mV',
      xlabels: W => { const k = Math.max(1, Math.ceil(n / Math.max(1, Math.floor(W / 62)))); return v.all.map((s, i) => [i + 1, day(s.o.start)]).filter((_, i) => (n - 1 - i) % k === 0); },
      xfmt: i => v.all[i - 1] ? day(v.all[i - 1].o.start) : '',
      tipFn: i => { const s = v.all[i - 1]; return s ? `${q(y(s), 'mV', 1)} extra drop<br>${q(s.o.avg, 'W')} average load` : 'No outage'; }});
  }

  // ---- 4. compare like outages, delivered energy
  const MAXCMP = 7, slot = new Map();          // one color per checked outage, kept while it stays checked
  function match(b, o) {
    if (o === b) return [];
    if (o.min < 5) return [`under 5${NB}min`];
    const bad = [];
    if (!num(o.avg)) bad.push('no load reading');
    else { const dl = (o.avg / b.avg - 1) * 100; if (Math.abs(dl) > 15) bad.push(`load ${fmt(Math.abs(dl))}${NB}% ${dl > 0 ? 'higher' : 'lower'}`); }
    if (!num(o.from) || !num(b.from)) bad.push('starting charge unknown');
    else if (Math.abs(o.from - b.from) > 8) bad.push(`started ${fmt(Math.abs(o.from - b.from))} points apart`);
    if (!num(o.hot) || !num(b.hot)) bad.push('temperature unknown');
    else if (Math.abs(o.hot - b.hot) > 6) bad.push(`${fmt(Math.abs(o.hot - b.hot))}${NB}°C apart`);
    if (pc(o.cov) < 95) bad.push(`only ${pctText(pc(o.cov))} measured`);
    return bad;
  }
  function capacity() {
    const d = D, ran = d.outages.filter(o => o.min && num(o.wh));
    if (!ran.length) return '';
    const big = ran.reduce((a, o) => o.wh > a.wh ? o : a), deep = num(big.to) && big.to < 15, gap = big.bcov && big.bcov[0] < big.min ? '≥' + NB : '';
    const caps = Object.values(S?.battery?.charge?.packs || {}).map(p => p?.cap_ah), cap = caps.length && caps.every(num) ? `the configured ${fmt(caps.reduce((a, b) => a + b, 0))}${NB}Ah` : 'the configured capacity';
    const about = `${day(big.start)} · ${span(big.seconds, big.min)} at ${q(big.avg, 'W')}`;
    return `<div class="card cc"><h3><span>Usable capacity</span><small>${deep ? 'one deep discharge' : 'not established'}</small></h3>
      <div class="half"><div class="facts pair">${deep ? fact('Delivered in the deepest outage', gap + q(big.wh / 1000, 'kWh', 2), `${about}<br>AC energy, measured`) + fact('Lowest cell reached', V(big.low?.v), big.low ? `${cell(big.low)}<br>lowest fresh 1-minute average` : 'no fresh cell reading')
        : fact('Usable capacity', 'Not known', 'no outage ran deep enough') + fact('Most delivered so far', gap + q(big.wh / 1000, 'kWh', 2), `${about}<br>a minimum, not a capacity`)}</div>
      <div class="note"><b>${deep ? 'Read this as one result, not a health score' : 'Short outages cannot show capacity'}</b><ul>${deep ? '<li>It applies to this load and temperature. A lighter load can deliver a different amount.</li><li>A second deep discharge at a similar load is needed to see a change.</li>' : '<li>Capacity shows only when a discharge runs from full to near the cutoff.</li>'}<li>Calculated % depends on ${cap}, so it cannot check that setting.</li><li>Nothing here is projected from partial outages.</li></ul></div></div></div>`;
  }
  function vCmp() {
    const d = D, refs = d.outages.filter(o => o.min >= 5 && num(o.avg) && o.avg > 0 && pc(o.cov) >= 95 && !o.note), b = refs.find(o => o.id === st.base) || refs.at(-1);
    if (!b) return put(empty('Similar outages', `No outage in the last 30 days is complete enough to compare. It needs at least 5${NB}min, a load reading and 95${NB}% of battery readings measured.`) + capacity());
    const rows = d.outages.map(o => ({o, bad: match(b, o)})).reverse(), like = rows.filter(r => !r.bad.length).map(r => r.o);
    if (!st.pick) st.pick = new Set(like.filter(o => o !== b).slice(0, 5).map(o => o.id));
    const on = like.filter(o => o === b || st.pick.has(o.id)).slice(0, MAXCMP), T = least(on.map(o => o.min));
    for (const id of slot.keys()) if (!on.some(o => o.id === id)) slot.delete(id);
    for (const o of on) if (!slot.has(o.id)) { const taken = new Set(slot.values()); let k = 0; while (taken.has(k)) k++; slot.set(o.id, k); }
    const col = o => slot.has(o.id) ? packColor(slot.get(o.id)) : 'var(--grid)';
    const upto = o => { let wh = 0, low = null, n = 0; for (let m = o.start; m < o.start + T; m++) { if (d.ble[m] === FRESH && num(d.load[m])) { wh += d.load[m] / 60; n++; } const l = d.lowAt(m); if (l && (!low || l.v < low.v)) low = l; } return {wh, low, n}; };
    const box = o => `<label class="toggle"><input type="checkbox" data-cmp="${esc(o.id)}" ${on.includes(o) ? 'checked' : ''} ${o === b || !on.includes(o) && on.length >= MAXCMP ? 'disabled' : ''}><span class="sw" style="background:${col(o)}"></span>${day(o.start)}</label>`;
    put(`<div class="split"><div class="card cc"><h3>Similar outages</h3><div class="ctl"><label>Compare with ${sel('base', [...refs].reverse().map(o => [o.id, `${day(o.start)}, ${span(o.seconds, o.min)}`]), b.id)}</label></div>
      <div class="longlist"><table><tr><th>Outage</th><th class="r">Load</th><th>Match</th></tr>${rows.map(({o, bad}) => `<tr class="${bad.length ? 'dim' : ''}"><td>${bad.length ? day(o.start) : box(o)}</td><td class="r">${q(o.avg, 'W')}</td><td>${o === b ? '<span class="tag">Reference</span>' : bad.length ? bad.join(', ') : '<span class="tag good">✓ Similar</span>'}</td></tr>`).join('')}</table></div>
      <p class="fine end">Proposed rule: similar means at least 5${NB}min long, load within 15${NB}%, starting charge within 8 points, hottest sensor within 6${NB}°C and at least 95${NB}% of battery readings measured.${like.length > MAXCMP ? ` Up to ${MAXCMP} can be shown at once.` : ''}</p></div>
      <div class="card cc"><h3><span>Side by side</span>${seg('metric', [['cell', 'Lowest cell'], ['wh', 'Delivered energy'], ['load', 'Load']], st.metric)}</h3>
      <div class="lab" style="margin-top:0">${{cell: 'Lowest fresh cell average (V)', wh: 'AC energy delivered (Wh)', load: 'Load (W)'}[st.metric]} by minutes since the grid was lost</div><div class="chart" id="cmC" role="img" aria-label="Similar outages side by side"></div>
      <div class="lab" style="margin-top:14px">At ${T}${NB}min, the longest time they all reached</div>
      <table><tr><th>Outage</th><th class="r">Delivered</th><th class="r">Lowest cell</th><th class="opt">Cell</th><th class="r opt">Energy minutes measured</th></tr>${on.map(o => { const u = upto(o); return `<tr><td><span class="sw" style="background:${col(o)}"></span>${day(o.start)}</td><td class="r">${u.n ? (u.n < T ? '≥' + NB : '') + q(u.wh, 'Wh') : '–'}</td><td class="r">${V(u.low?.v)}</td><td class="opt">${u.low ? cell(u.low) : '–'}</td><td class="r opt">${u.n} of ${T}</td></tr>`; }).join('')}</table></div></div>${capacity()}`);
    const n = most(on.map(o => o.min)), ser = on.map(o => {
      let wh = 0, hole = false;                // running energy stops at a gap: it would read too low after it
      return line(Array.from({length: n}, (_, i) => {
        const m = o.start + i;
        if (i >= o.min) return null;
        if (st.metric === 'cell') { const l = d.lowAt(m); return l ? l.v / 1000 : null; }
        if (d.ble[m] !== FRESH || !num(d.load[m])) { hole = true; return null; }
        wh += d.load[m] / 60;
        return st.metric === 'load' ? d.load[m] : hole ? null : wh;
      }), day(o.start), col(o));
    });
    const sc = st.metric === 'cell' ? {...fitScale(ser, .06, .01), tickDec: 2} : st.metric === 'load' ? powerScale(ser) : {lo: 0};
    const every = W => { const k = [1, 2, 5, 10, 15, 30, 60, 120, 240].find(s => n / s <= W / 60) || 480, a = []; for (let i = 0; i < n - k / 3; i += k) a.push([i, i ? String(i) : '0' + NB + 'min']); return a; };
    lineChart($('cmC'), ser, {...sc, h: 210, xlabels: every, xfmt: i => i + NB + 'min', tipFn: i => ser.filter(s => s.v[i] != null).map(s => `${s.name} · ${st.metric === 'cell' ? q(s.v[i], 'V', 3) : q(s.v[i], st.metric === 'wh' ? 'Wh' : 'W')}`).join('<br>') || 'No reading'});
  }

  // ---- 5. coverage
  function gaps(d, from) {
    const out = [];
    for (const [src, a] of [['Battery (RS485)', d.rs], ['Power (Bluetooth)', d.ble]].slice(noRs() ? 1 : 0)) for (let m = from; m < d.N;) {
      const k = a[m], s = m;
      while (m < d.N && a[m] === k) m++;
      if (k !== FRESH) out.push({src, k, s, n: m - s, o: d.outages.find(o => o.start < m && o.end > s)});
    }
    return out.sort((a, b) => b.n - a.n);
  }
  function vCov() {
    const d = D, n = Math.min(d.N, st.cov * 60), from = d.N - n, g = gaps(d, from);
    const src = [['rs', 'Battery readings', 'RS485: cells, current, calculated charge', d.rs], ['ble', 'Power readings', 'Bluetooth: load, grid, inverter', d.ble]].slice(noRs() ? 1 : 0);
    put(`<div class="card cc"><h3><span>Reading coverage</span>${seg('cov', [[24, '24' + NB + 'h'], [168, '7' + NB + 'd'], [720, '30' + NB + 'd']], st.cov)}</h3>
      ${src.map(([id, t, s, a]) => `<div class="covline"><span><b>${t}</b> · ${s}</span><span>${covText(d.cov(a, from, n))}</span></div><div class="cov" id="cv-${id}"></div>`).join('')}
      <div class="covline" style="margin-top:4px"><span>${day(from)}, ${hm(from)}</span><span>${day(d.N - 1)}, ${hm(d.N - 1)}</span></div>${covKey}</div>
      <div class="half"><div class="card cc"><h3><span>Longest gaps</span><small>${fmt(g.length)} in this range</small></h3>${g.length ? `<div class="tscroll"><table><tr><th>Started</th><th>Reading</th><th>State</th><th class="r">Length</th></tr>${g.slice(0, 7).map(x => `<tr><td>${day(x.s)}, ${hm(x.s)}</td><td>${x.src}${x.o ? `<br><button type="button" class="linkbtn" data-go="out" data-o="${esc(x.o.id)}">during an outage</button>` : ''}</td><td><i class="${x.k === 1 ? 'k-c' : 'k-x'}"></i>${x.k === 1 ? 'Carried' : 'Missing'}</td><td class="r">${mins(x.n)}</td></tr>`).join('')}</table></div>` : '<p class="muted end">No gaps in this range.</p>'}</div>
      <div class="card cc"><h3>What each state means</h3><table><tr><td><i class="k-m"></i><b>Measured</b></td><td>A new reading arrived in that minute.</td></tr>${noRs() ? '' : '<tr><td><i class="k-c"></i><b>Carried</b></td><td>An earlier reading was repeated to keep the line joined. It never sets a low, sag or charge used.</td></tr>'}<tr><td><i class="k-x"></i><b>Missing</b></td><td>No reading. It stays blank and is never counted as zero.</td></tr></table></div></div>`);
    for (const [id, , , a] of src) strip($('cv-' + id), a, from, n, false);
  }

  // ---- 6. export
  const DS = {outages: 'Outages', recharges: 'Recharges', minutes: 'Minute history', sag: 'Cell sag'};
  const COVCOLS = new Set(['measured_min', 'carried_min', 'missing_min', 'power_measured_min', 'battery_source', 'power_source']);
  // columns that only RS485 readings can fill
  const RSCOLS = new Set(['battery_v', 'lowest_cell_v', 'pct_calc', 'battery_source', 'start_reading_local', 'start_source', 'start_pct_calc', 'end_pct_calc', 'added_ah',
    'charge_used_ah', 'lowest_avg_cell_v', 'lowest_avg_cell', 'event_min_cell_v', 'measured_min', 'carried_min', 'missing_min']);
  const SRC = ['measured', 'carried', 'missing'], TYPE = {float: 'normal_top_up', after_outage: 'after_outage', unknown: 'start_not_seen'};
  // A leading = + - @ or control character in text would run as a formula in a spreadsheet: a quote mark keeps it text.
  function field(v) {
    let s = v == null ? '' : String(v);
    if (/^(?:[\t\r\n]|\s*[=+\-@\uff1d\uff0b\uff0d\uff20])/.test(s) && !/^-?\d+(?:\.\d+)?$/.test(s)) s = "'" + s;
    return /[",\r\n]/.test(s) || s !== s.trim() ? `"${s.replaceAll('"', '""')}"` : s;
  }
  // {head, count, row(i), first}: rows are made on demand, so the sample never builds 43,200 of them
  function table() {
    const d = D, from = Math.max(0, d.N - st.rows * 1440), f = (v, k = 1) => num(v) ? v.toFixed(k) : '', c3 = c => c ? [...c] : ['', '', ''];
    const t = x => x == null ? '' : String((typeof x === 'number' ? d.iso(x) : x) ?? '').slice(0, 19).replace('T', ' ');
    let head, row, count, first = 0, list;
    if (st.ds === 'minutes') {
      head = ['time_local', 'battery_v', 'lowest_cell_v', 'pct_calc', 'load_w', 'grid_in_w', 'battery_source', 'power_source'];
      count = d.N - from;
      row = i => { const m = from + i, b = d.rs[m], p = d.ble[m], low = b === FRESH ? d.lowAt(m) : null;
        return [t(m), b === FRESH ? f(d.volts[m], 2) : '', low ? f(low.v / 1000, 4) : '', b === FRESH ? f(d.est[m]) : '', p === FRESH ? f(d.load[m], 0) : '', p === FRESH ? f(d.inW[m], 0) : '', SRC[b], SRC[p]]; };
      for (let m = d.N - 1; m > from; m--) if (d.rs[m] !== FRESH && d.rs[m - 1] === FRESH) { first = Math.max(0, Math.min(count - 8, m - from - 3)); break; }
    } else if (st.ds === 'recharges') {
      head = ['started_local', 'start_reading_local', 'start_source', 'ended_local', 'type', 'start_pct_calc', 'end_pct_calc', 'minutes', 'added_ah', 'measured_min', 'carried_min', 'missing_min'];
      list = d.recharges.filter(r => (r.end ?? r.start ?? r.reading ?? d.N) >= from);
      row = i => { const r = list[i], done = r.end != null, len = num(r.seconds) ? r.seconds / 60 : r.end - r.start;
        return [t(r.startTs ?? r.start), t(startAt(r)), r.legacy ? 'confirmation' : 'first_detection', t(r.endTs ?? r.end), TYPE[kind(r)], f(r.from), done ? f(r.to) : '', done ? f(len, 0) : '', f(r.ah), ...c3(r.cov)]; };
    } else if (st.ds === 'sag') {
      head = ['outage_local', 'avg_load_w', 'pack', 'cell', 'extra_sag_mv', 'measured_min', 'carried_min', 'missing_min'];
      list = longSags(d).filter(s => s.o.end >= from).flatMap(s => d.packs.flatMap((n, p) => Array.from({length: 16}, (_, c) => [s, n, p, c])));
      row = i => { const [s, n, p, c] = list[i]; return [t(s.o.startTs ?? s.o.start), f(s.o.avg, 0), n, c + 1, f(xAt(s, p, c)), ...c3(s.cov)]; };
    } else {
      head = ['started_local', 'ended_local', 'minutes', 'seconds', 'note', 'avg_load_w', 'delivered_wh', 'charge_used_ah', 'lowest_avg_cell_v', 'lowest_avg_cell', 'event_min_cell_v', 'recharge_min', 'measured_min', 'carried_min', 'missing_min', 'power_measured_min'];
      list = d.outages.filter(o => o.end >= from);
      row = i => { const o = list[i], r = o.recharge;
        return [t(o.startTs ?? o.start), t(o.ts ?? o.end), o.min, num(o.seconds) ? Math.round(o.seconds) : '', o.note, f(o.avg, 0), f(o.wh, 0), f(o.ah), o.low ? f(o.low.v / 1000, 4) : '', o.low ? `${d.packs[o.low.p]} cell ${o.low.c + 1}` : '', num(o.evMin) ? f(o.evMin / 1000, 3) : '',
          r?.end != null ? f(num(r.seconds) ? r.seconds / 60 : r.end - r.start, 0) : '', ...c3(o.cov), o.bcov ? o.bcov[0] : '']; };
    }
    count ??= list.length;
    if (!st.flags || noRs()) { const keep = head.map(h => !(!st.flags && COVCOLS.has(h) || noRs() && RSCOLS.has(h))), all = row; head = head.filter((_, i) => keep[i]); row = i => all(i).filter((_, k) => keep[k]); }
    return {head, count, row, first};
  }
  const csvLine = a => a.map(field).join(',');
  const fileName = () => ['battery', S?.unit?.id, st.ds, st.rows + 'd', D.exportTag].filter(Boolean).map(x => String(x).replace(/[^\w-]+/g, '_')).join('-') + '.csv';
  function vCsv() {
    const c = table(), shown = Math.min(8, c.count), sample = Array.from({length: shown}, (_, i) => c.row(c.first + i));
    put(`<div class="card cc"><h3><span>Export CSV</span><small>${D.exportTag ? esc(D.exportTag) + ' data' : 'last 30 days kept here'}</small></h3><div class="ctl"><span>Data</span>${seg('ds', Object.entries(DS).filter(([id]) => id !== 'sag' || !noRs()), st.ds)}</div>
      <div class="ctl"><label>Range ${sel('rows', [[1, 'Last 24 hours'], [7, 'Last 7 days'], [30, 'Last 30 days']], st.rows)}</label><label class="ck"><input type="checkbox" data-flags ${st.flags ? 'checked' : ''}>Include coverage columns</label></div>
      <div class="covline"><b class="fname">${esc(fileName())}</b><span>${fmt(c.count)} ${c.count === 1 ? 'row' : 'rows'} · ${c.head.length} columns${c.count > 8 ? c.first ? ' · 8 rows shown, around a gap' : ' · first 8 rows shown' : ''}</span></div>
      <div class="csv" tabindex="0" role="region" aria-label="CSV sample">${esc([c.head, ...sample].map(csvLine).join('\n'))}${c.count ? '' : '\nNo rows in this range'}</div>
      <button type="button" class="primary" data-dl ${c.count ? '' : 'disabled'}>Download CSV</button> <span class="fine" id="bhSaved" role="status">${esc(saved)}</span>
      <p class="fine end">Times are in the unit’s local time. Blank means no fresh reading; it is never written as 0.${noRs() ? '' : ' Carried readings are left blank and marked in the coverage columns.'}${st.ds === 'sag' ? ` Outages under 45${NB}min have no sag figure and are left out.` : ''}</p></div>`);
  }
  function download() {
    const c = table(), lines = [csvLine(c.head)], name = fileName();
    for (let i = 0; i < c.count; i++) lines.push(csvLine(c.row(i)));
    const url = URL.createObjectURL(new Blob([lines.join('\r\n') + '\r\n'], {type: 'text/csv;charset=utf-8'})), a = document.createElement('a');
    a.href = url; a.download = name; document.body.append(a); a.click(); a.remove();
    setTimeout(() => URL.revokeObjectURL(url), 60000);
    saved = `${fmt(c.count)} ${c.count === 1 ? 'row' : 'rows'} sent to your downloads.`;
    $('bhSaved').textContent = saved;
  }

  // ---- drawing and loading
  const DRAW = {out: vOut, re: vRe, sag: vSag, cmp: vCmp, cov: vCov, csv: vCsv};
  function draw() {
    if (tab === 'cells') {
      $('sagMini').innerHTML = D ? sagSay(sagView(D, 0)) : 'Open cell sag to compare individual cells across similar outages.';
      return;
    }
    if (tab !== 'bhist') return;
    drawnLight = isLight();
    if (!views().some(([id]) => id === st.view)) st.view = 'out';
    if (noRs() && st.ds === 'sag') st.ds = 'outages';
    $('bhNav').innerHTML = views().map(([id, t]) => `<button type="button" data-go="${id}" class="${id === st.view ? 'on' : ''}" aria-pressed="${id === st.view}">${t}</button>`).join('');
    if (!D) return put(`<div class="card cc" role="status"><p class="muted end">${failed ? 'Battery history is unavailable right now. <button type="button" class="linkbtn" data-retry>Try again</button>' : `Loading 30${NB}days of history…`}</p></div>`);
    const at = $('bhView').querySelector('.picks')?.scrollTop;
    try { DRAW[st.view](); }
    catch (e) { console.error(e); put(empty('Battery history', 'This view could not be drawn from the readings available.')); }
    const list = $('bhView').querySelector('.picks');
    if (list && at) list.scrollTop = at;
  }
  // Live cell readings need no day pages. Fetch details on explicit navigation only.
  async function show() {
    if (tab !== 'bhist' && tab !== 'cells') return;
    const mine = ++seq;
    failed = false;
    draw();
    if (tab === 'cells') return;
    let next = null;
    try { next = await window.batteryData.load(); } catch { /* shown below */ }
    if (mine !== seq) return;
    if (next && next === D) return;
    D = next;
    failed = !next;
    draw();
  }
  function redraw(focus) { draw(); if (focus) $('bhView').querySelector(focus)?.focus({preventScroll: true}); }
  function go(view, o, ts) {
    if (!DRAW[view]) return;
    st.view = view; saved = '';
    if (view === 'out') { st.outTs = ts ?? null; if (o != null) st.out = +o; }
    if (tab !== 'bhist') document.querySelector('#tabs [data-t="bhist"]')?.click(); else draw();
    $('bhNav').querySelector('.on')?.focus({preventScroll: true});
  }

  const quote = v => `"${CSS.escape(v)}"`;
  document.addEventListener('click', e => {
    const link = e.target.closest('[data-go]');
    if (link) return go(link.dataset.go, link.dataset.o, link.dataset.ts);
    const b = e.target.closest('#t-bhist :is([data-set],[data-out],[data-cell],[data-dl],[data-retry])');
    if (!b) return;
    const k = b.dataset;
    if ('retry' in k) return show();
    if ('dl' in k) return download();
    if (k.set) {
      st[k.set] = ['band', 'cov'].includes(k.set) ? +k.v : k.v; saved = '';
      if (k.set === 'band') st.cell = null;
      redraw(`[data-set="${k.set}"][data-v=${quote(k.v)}]`);
    } else if (k.out) { st.out = +k.out; st.outTs = null; redraw(`[data-out=${quote(k.out)}]`); }
    else { st.cell = k.cell.split(',').map(Number); redraw(`button[data-cell=${quote(k.cell)}]`); }
  });
  document.addEventListener('change', e => {
    if (!e.target.closest('#t-bhist')) return;
    const k = e.target.dataset;
    saved = '';
    if (k.sel) {
      st[k.sel] = k.sel === 'cell' ? e.target.value.split(',').map(Number) : +e.target.value;
      if (k.sel === 'base') st.pick = null;
      redraw(`[data-sel="${k.sel}"]`);
    } else if (k.cmp) { st.pick[e.target.checked ? 'add' : 'delete'](+k.cmp); redraw(`[data-cmp=${quote(k.cmp)}]`); }
    else if ('flags' in k) { st.flags = e.target.checked; redraw('[data-flags]'); }
  });

  // render() rewrites the last-outage line and the outage table every few seconds, so their Details links are
  // added again each time. A link that had keyboard focus gets it back, unless the pointer moved on.
  let held = null;
  document.addEventListener('focusin', e => { held = e.target.closest?.('[data-ts]')?.id || null; });
  document.addEventListener('pointerdown', () => { held = null; });
  const details = (id, ts) => `<button type="button" class="linkbtn" id="${id}" data-go="out" data-ts="${esc(ts)}">Details</button>`;
  function refresh() {
    if (!S) return;
    const last = $('lastOut'), lo = S.last_outage;
    if (lo?.ts && !S.outage && !last.querySelector('[data-go]') && last.textContent.startsWith('Last outage')) {
      const html = ' · ' + details('goLast', lo.ts), prot = last.querySelector('.prot');
      if (prot) prot.insertAdjacentHTML('beforebegin', html); else last.insertAdjacentHTML('beforeend', html);
    }
    const outs = EVENTS.filter(e => e.type === 'grid_back');
    if (outs.length) $('outageTable').querySelectorAll('tr').forEach((tr, i) => {
      if (!tr.querySelector('.go')) tr.insertAdjacentHTML('beforeend', i ? `<td class="r go">${outs[i - 1] ? details('goOut' + i, outs[i - 1].ts) : ''}</td>` : '<th class="go"></th>');
    });
    if (held && document.activeElement === document.body) $(held)?.focus({preventScroll: true});
  }
  // Series colors depend on the theme; the charts resize themselves.
  function charts() { if (tab === 'bhist' && D && drawnLight !== isLight()) draw(); }

  window.batteryHistory = {refresh, charts, show, go, strip, covText};
  // app.js may have drawn before this file arrived: draw the links and coverage it had to skip
  if (typeof renderHistory === 'function') {
    refresh(); renderHistory(); show();
    if (typeof pollBatteryIndex === 'function') pollBatteryIndex();
  }
})();
