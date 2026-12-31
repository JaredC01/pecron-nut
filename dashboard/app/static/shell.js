// Dashboard shell: picks the site, draws the site pills and user menu, then loads the shared page script.
(async () => {
  const post = (u, b) => fetch(u, { method: 'POST', headers: { 'Content-Type': 'application/json', 'X-PNUT': '1' }, body: JSON.stringify(b || {}) });
  const me = await (await fetch('/api/me')).json();
  const answer = await fetch('/api/sites'), sites = await answer.json().catch(() => null);
  const host = document.getElementById('pillsHost');
  if (!Array.isArray(sites)) {   // a failed request, not an account without sites
    if (answer.status === 401) throw Error('signed out');
    document.querySelector('main').innerHTML = '<div class="card">The site list didn\'t load. <a href="" style="color:var(--accent)">Try again</a></div>'; return;
  }
  if (!sites.length) { document.querySelector('main').innerHTML = '<div class="card">Your account has no site access yet. Ask an admin to add a role for you. Your password, two-factor sign-in and sessions are on the <a href="/account" style="color:var(--accent)">Account page</a>.</div>'; return; }
  const want = new URLSearchParams(location.search).get('site') || localStorage.getItem('site');
  const site = sites.find(s => s.id === want) || sites[0];
  localStorage.setItem('site', site.id);
  // several units at a site: ?unit=<id> opens one, "all" (the default) the summary (units.js)
  const units = site.units || [];
  let unit = new URLSearchParams(location.search).get('unit') || localStorage.getItem('pnut.unit.' + site.id) || 'all';
  const pick = units.length > 1 ? units.find(u => u.id.toUpperCase() === unit.toUpperCase()) : null;
  const ubase = id => `/api/sites/${site.id}/units/${encodeURIComponent(id)}/v1`;
  window.PNUT_API = pick ? ubase(pick.id) : `/api/sites/${site.id}/v1`;
  window.PNUT_UNITS = { site: site.id, list: units, base: ubase,
    link: id => `/?site=${encodeURIComponent(site.id)}&unit=${encodeURIComponent(id)}` };
  window.PNUT_DASH = { site: site.id, role: site.role, user: me.username,
    canFlag: ['operator', 'admin'].includes(site.role), version: me.version, page: me.page,
    flag: (id, manual) => post(`/api/sites/${site.id}${pick ? '/units/' + encodeURIComponent(pick.id) : ''}/outages/${id}`, { manual }) };
  const esc = s => String(s ?? '').replace(/[&<>"]/g, c => ({ '&': '&amp;', '<': '&lt;', '>': '&gt;', '"': '&quot;' }[c]));
  const code = u => u ? u.short_code || u.id || '' : '';   // the internal id stays in the links and API paths
  let shown = sites;
  function pills(list) {
    shown = list;
    const starting = window.PNUT_ALERTS?.initializing?.() === true;
    host.innerHTML = list.map(s => {
      // Monitoring just started: a unit that hasn't reported yet isn't a fault, one that reported and stopped is.
      const pending = starting && !(s.units || []).some(u => !u.reachable && (u.reported ?? s.age_s != null)) && ((s.units || []).length > 0 || s.age_s == null);
      const down = !s.reachable && !pending, out = s.mode === 'on_battery' || (pending && s.grid === false);
      const first = pending && !out && (!s.reachable || s.grid == null || !s.links_ok);
      const col = first ? 'var(--accent)' : down || (!s.links_ok && !pending) ? 'var(--critical)' : out ? 'var(--warning)' : 'var(--good)';
      const state = first ? 'initializing' : down ? 'node unreachable' : s.mode === 'on_battery' ? 'on battery' : out ? 'grid down' : s.grid ? 'online · grid' : 'waiting';
      const overview = s.id === site.id && units.length > 1 && !pick;
      const line = overview && window.PNUT_SITE_LINE || `${state} · ${s.load_w ?? '–'}\u00a0W`;
      return `<a class="site-pill ${s.id === site.id ? 'active' : ''}" href="/?site=${encodeURIComponent(s.id)}" style="color:inherit;text-decoration:none"><span class="dot" style="background:${col}"></span><b>${esc(s.name)}</b>${(s.units || []).length > 1 ? ' · ' + s.units.map(u => esc(code(u))).join(' · ') : [code((s.units || [])[0]), s.unit].filter(Boolean).map(x => ' · ' + esc(x)).join('')} <span${overview ? ' id="auSiteLine"' : ''}>${esc(line)}</span></a>`;
    }).join('');
  }
  pills(sites);
  window.addEventListener('pnut-initializing', () => { pills(shown); again(); });   // the units may be listed by now
  setInterval(again, 10000);
  async function again() {
    try {
      const list = await (await fetch('/api/sites')).json();
      pills(list);
      // Opened before the first poll of a new site: no units were known, so the page was set up as a one-unit
      // site. Once several turn up, start over so the unit buttons, API paths and "All units" match them.
      if (!units.length && (list.find(s => s.id === site.id)?.units || []).length > 1) {
        localStorage.setItem('pnut.unit.' + site.id, unit);   // units.js dropped the saved choice
        location.reload();
      }
    } catch (e) { }
  }
  document.getElementById('userBox').innerHTML = `<a href="/account" style="color:var(--accent)" title="Password, two-factor sign-in, sessions">${esc(me.username)}</a> · ${esc(site.role)}${me.is_admin ? ' · <a href="/admin" style="color:var(--accent)">Admin</a>' : ''} · <a href="#" id="signout" style="color:var(--accent)">Sign out</a>`;
  document.getElementById('signout').onclick = async e => { e.preventDefault(); await post('/api/logout'); location.href = '/login'; };
  // control.js (AC power cycle / Turn on) first, so app.js finds it when it draws the AC output card
  const load = (src, then) => { const x = document.createElement('script'); x.src = src; if (then) x.onload = then; document.body.appendChild(x); };
  load('/static/common/control.js', () => load('/static/common/app.js', () => {
    load('/static/common/units.js');
    load('/static/common/battery-data.js', () => load('/static/common/battery.js'));
  }));
})().catch(() => { location.href = '/login'; });
