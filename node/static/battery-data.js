// History uses the node's wall-clock minute labels, just like the shared charts.
(() => {
  const N = 30 * 1440, minute = 60000, valid = Number.isFinite;
  const pct = v => valid(v) && v >= 0 && v <= 100 ? v : null;
  function coverage(a, start, length) {
    const c = [0, 0, 0];
    for (let m = start; m < start + length; m++) c[a[m] ?? 2]++;
    return c;
  }

  // A carried frame can keep a chart continuous. Never integrate it, use it
  // as a baseline, or let it win a minimum.
  function readings(index, pages) {
    const origin = historyTime(index.start);
    const iso = m => valid(m) ? new Date(origin + m * minute).toISOString().slice(0, 19) : '';
    const at = s => Math.floor((historyTime(s) - origin) / minute);
    const frames = new Array(N), packs = [], rs = new Uint8Array(N).fill(2), ble = new Uint8Array(N).fill(2);
    const series = () => Array(N).fill(null);
    const volts = series(), est = series(), amps = series(), hot = series(), load = series(),
      loadMin = series(), loadMax = series(), inW = series(), grid = series(), lows = series();
    for (const page of pages) for (const [ts, source, v, cells, metrics] of page) {
      const m = at(ts);
      if (!(m >= 0 && m < N)) continue;
      if (metrics.load_w) {
        ble[m] = 0;
        [load[m], loadMin[m], loadMax[m]] = metrics.load_w;
        inW[m] = metrics.in_w?.[0] ?? null;
        grid[m] = metrics.grid?.[1] ?? null;
      }
      if (source === 2) continue;
      const names = Object.keys(cells);
      frames[m] = [];
      for (const name of names) {
        let p = packs.indexOf(name);
        if (p < 0) { p = packs.length; packs.push(name); }
        const f = cells[name];
        if (source || !Array.isArray(f) || f.length !== 16 || !f.every(x => valid(x) && x > 0 && x < 10000)) continue;
        frames[m][p] = f;
        for (let c = 0; c < f.length; c++) {
          if (!lows[m] || f[c] < lows[m].v) lows[m] = {p, c, m, v:f[c]};
        }
      }
      rs[m] = source || (lows[m] ? 0 : 2);
      if (rs[m]) continue;
      volts[m] = v?.[0] ?? null;
      est[m] = pct(metrics.est_pct?.[0]);
      const currents = names.map(k => metrics[k + '.a']?.[0]);
      if (currents.length && currents.every(valid)) amps[m] = currents.reduce((t, x) => t + x, 0);
      const peaks = names.map(k => metrics[k + '.t']?.[2]).filter(valid);
      if (peaks.length) hot[m] = Math.max(...peaks);
    }
    return {N, iso, at, packs, rs, ble, volts, est, amps, hot, load, loadMin, loadMax, inW, grid,
      kept:index.kept, cov:coverage, packAt:(m,p) => frames[m]?.[p] ?? null, lowAt:m => lows[m] ?? null};
  }

  function integral(d, start, end, sign) {
    let n = 0, total = 0;
    for (let m = start; m < end; m++) if (valid(d.amps[m])) { total += d.amps[m]; n++; }
    return {ah:n ? sign * total / 60 : null, currentMinutes:n};
  }
  function charges(d, events) {
    const ends = new Map(), result = [];
    for (const e of events) if (e.type === 'charge_end' && e.since) ends.set(e.since, e);
    for (const e of events) {
      if (e.type !== 'charge_start' || e.source !== 'own' || !['float','after_outage'].includes(e.kind)) continue;
      const startTs = e.since || e.ts, start = d.at(startTs), stop = ends.get(startTs);
      if (!(start >= 0 && start < N)) continue;
      const seconds = valid(stop?.seconds) && stop.seconds >= 0 ? stop.seconds : null;
      const endTs = !stop ? null : seconds == null ? stop.ts :
        new Date(historyTime(startTs) + seconds * 1000).toISOString().slice(0, 19);
      const end = stop ? d.at(endTs) : null;
      if (stop && !(end >= start && end <= N)) continue;
      const legacy = !e.since || pct(e.first_est) == null, readingTs = legacy ? e.ts : startTs;
      const until = end ?? N;
      result.push({id:e.id, kind:e.kind, start, end, startTs, endTs, readingTs, reading:d.at(readingTs),
        from:pct(legacy ? e.est : e.first_est), legacy, to:pct(stop?.est), seconds, cut:stop?.grid === false,
        cov:coverage(d.rs, start, end == null ? 0 : until - start),
        ...integral(d, start, end == null ? start : until, -1)});
    }
    return result;
  }
  function outages(d, events) {
    const result = [];
    for (const e of events) {
      if (e.type !== 'grid_back' || !valid(e.seconds) || e.seconds < 0) continue;
      const start = d.at(e.since), end = d.at(e.ts);
      if (!(start >= 0 && end >= start && end <= N)) continue;
      // Minute means cannot resolve the energy of a sub-minute interruption.
      const min = Math.min(end - start, Math.floor(e.seconds / 60));
      let low = null, hot = null, peak = null, watts = 0, whMin = 0;
      for (let m = start; m < start + min; m++) {
        const l = d.lowAt(m);
        if (l && (!low || l.v < low.v)) low = l;
        if (valid(d.hot[m])) hot = Math.max(hot ?? -Infinity, d.hot[m]);
        if (!d.ble[m]) { watts += d.load[m]; peak = Math.max(peak ?? 0, d.loadMax[m]); whMin++; }
      }
      result.push({id:e.id, start, end, min, seconds:e.seconds, ts:e.ts, startTs:e.since,
        note:e.manual ? 'Planned test' : '', cov:coverage(d.rs,start,min), bcov:coverage(d.ble,start,min),
        low, hot, peak, whMin, wh:whMin ? watts / 60 : null, avg:whMin ? watts / whMin : null,
        evMin:valid(e.min_cell) ? e.min_cell : null, minV:e.min_v ?? null,
        from:d.est[start - 1] ?? d.est[start], to:min ? d.est[start + min - 1] : null,
        ...integral(d, start, start + min, 1)});
    }
    // A recharge belongs to the most recent recovery, at most ten minutes earlier.
    let i = -1;
    for (const r of d.recharges) {
      if (r.kind !== 'after_outage') continue;
      const t = historyTime(r.startTs);
      while (i + 1 < result.length && historyTime(result[i + 1].ts) <= t) i++;
      if (i >= 0 && t - historyTime(result[i].ts) <= 10 * minute) result[i].recharge ??= r;
    }
    return result;
  }

  function sag(d, o) {
    function offsets(p, start, count) {
      const sums = Array(16).fill(0);
      let n = 0;
      for (let m = start; m < start + count; m++) {
        const f = d.packAt(m,p);
        if (!f) continue;
        const sorted = f.slice().sort((a,b) => a-b), median = (sorted[7]+sorted[8])/2;
        f.forEach((v,c) => sums[c] += median - v);
        n++;
      }
      return n >= count * .95 ? sums.map(v => v/n) : null;
    }
    const x = d.packs.map((_,p) => {
      const rest = offsets(p,o.start-20,20), loaded = offsets(p,o.start+5,40);
      return rest && loaded ? loaded.map((v,c) => v-rest[c]) : Array(16).fill(null);
    });
    return {o, x, baseline:coverage(d.rs,o.start-20,20), cov:coverage(d.rs,o.start+5,40)};
  }
  function derive(index, pages, events) {
    const d = readings(index, pages);
    d.recharges = charges(d, events);
    d.outages = outages(d, events);
    d.sags = d.outages.filter(o => o.min >= 45).map(o => sag(d,o));
    return d;
  }

  let index, updated = 0, pending, loading, detail, timestamp = 0;
  const cache = new Map();
  async function summary() {
    if (index && Date.now()-updated < 50000) return index;
    if (!pending) pending = get('/battery').then(r => {
      if (r?.sources?.length !== N || !r.days || !valid(historyTime(r.start))) throw Error('Battery history unavailable');
      updated = Date.now();
      return index = r;
    }).finally(() => pending = null);
    return pending;
  }
  async function read() {
    const info = await summary(), days = Object.entries(info.days);
    for (const day of cache.keys()) if (!Object.hasOwn(info.days,day)) cache.delete(day);
    // Bound parallel reads on the Pi. Drain in-flight requests on failure
    // before a retry can replace their cache entries.
    const pages = new Array(days.length);
    let cursor = 0, failure;
    async function worker() {
      while (!failure && cursor < days.length) {
        const i = cursor++, [day, version] = days[i], key = String(version);
        try {
          if (cache.get(day)?.key !== key) {
            const rows = await get('/battery?day=' + encodeURIComponent(day));
            if (!Array.isArray(rows)) throw Error('Battery readings unavailable');
            cache.set(day, {key, rows});
          }
          pages[i] = cache.get(day).rows;
        } catch (err) { failure = err || Error('Battery readings unavailable'); }
      }
    }
    await Promise.all([worker(), worker(), worker()]);
    if (failure) throw failure;
    const events = await get('/battery?events=1');
    if (!Array.isArray(events)) throw Error('Battery events unavailable');
    detail = derive(info, pages, events);
    timestamp = Date.now();
    return detail;
  }
  function invalidate() { index = detail = null; }
  window.batteryData = {summary, derive, invalidate,
    async load() {
      if (detail && Date.now() - timestamp < 50000) return detail;
      if (!loading) loading = read().catch(err => { invalidate(); throw err; }).finally(() => loading = null);
      return loading;
    }};
})();
