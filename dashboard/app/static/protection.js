// Shutdown Protection and Guest View cards on the Admin page.
//   PNUT_PROTECTION.mount(card)   one row per unit at the sites this user administers
//   PNUT_GUEST.mount(card)        local Pi only: stays hidden where /api/guest-settings doesn't answer
// The Pi works out the state and the checks (status.protection). This page only shows them and asks for a change.
window.PNUT_PROTECTION = (() => {
  const esc = s => String(s ?? '').replace(/[&<>"']/g, c => ({ '&': '&amp;', '<': '&lt;', '>': '&gt;', '"': '&quot;', "'": '&#39;' }[c]));
  const post = (u, b) => fetch(u, { method: 'POST', credentials: 'same-origin', headers: { 'Content-Type': 'application/json', 'X-PNUT': '1' }, body: JSON.stringify(b) });
  // state: [label, chip class, what it means now]
  const STATES = {
    monitoring: ['Monitoring only', '', 'Readings and alerts only. Nothing is shut down or switched off automatically.'],
    practice: ['Practice', 'info', 'During an outage the Pi logs each shutdown step it would take. No machine is told to shut down, and AC isn\'t switched off.'],
    ready: ['Ready, not armed', 'info', 'Every check passes, but nothing is protected until you arm it.'],
    active: ['Active', 'good', 'Machines are told to shut down at their points, and the Pi switches AC off at the reserve and back on afterwards.'],
    degraded: ['Degraded', 'bad', 'Protection is armed, but a check is failing. Machines may not shut down in time.'],
    recommission: ['Must be armed again', 'warn', 'Protection is off because this Pi was restored or its settings changed. Go through the checks and arm it again.'],
  };
  const css = `
  .pp-unit { border-top: 1px solid var(--grid); padding-top: 14px; margin-top: 14px; }
  .pp-head { display: flex; flex-wrap: wrap; align-items: center; gap: 6px 10px; }
  .pp-head h4 { margin: 0; font-size: 15px; overflow-wrap: anywhere; }
  .pp-unit > p, #protection > p, #guest p { margin: 6px 0 10px; max-width: 76ch; }
  .pp-checks { list-style: none; margin: 0; padding: 0; max-width: 620px; }
  .pp-checks li { display: grid; grid-template-columns: 22px minmax(0, 1fr) auto; gap: 8px; padding: 7px 0; border-top: 1px solid var(--grid); font-size: 13.5px; overflow-wrap: anywhere; }
  .pp-checks li:first-child { border-top: 0; }
  .pp-checks i { font-style: normal; font-weight: 700; color: var(--good-text); }
  .pp-checks .no i { color: var(--critical); } .pp-checks .no b { font-weight: 600; } .pp-checks b { font-weight: 400; }
  .pp-checks small { color: var(--ink-2); }
  .pp-btns { display: flex; flex-wrap: wrap; align-items: center; gap: 8px; margin-top: 12px; }
  .pp-note { color: var(--ink-2); font-size: 12.5px; }
  .pp-err { color: var(--critical); font-size: 13px; } .pp-err:empty { display: none; }
  .pp-dlg { width: 500px; max-width: calc(100vw - 24px); }
  .pp-dlg h4 { margin: 0 0 10px; font-size: 17px; } .pp-dlg ul { margin: 0 0 12px; padding-left: 18px; } .pp-dlg li + li { margin-top: 5px; }
  .pp-ack { display: flex; gap: 10px; align-items: flex-start; border-top: 1px solid var(--grid); padding-top: 12px; }
  .pp-ack input { margin: 3px 0 0; flex: none; accent-color: var(--accent); }
  .pp-dlg .pp-btns { justify-content: flex-end; }
  .gv-net { display: flex; flex-wrap: wrap; gap: 8px; margin-top: 12px; align-items: center; } .gv-net input { width: 200px; }
  :is(#protection, #guest, .pp-dlg) :is(button, input, a):focus-visible { outline: 2px solid var(--accent); outline-offset: 2px; }
  @media (max-width: 620px) { .pp-btns button { flex: 1 1 100%; } .gv-net input { flex: 1 1 100%; } }
  @media (pointer: coarse) { :is(#protection, #guest, .pp-dlg) button { min-height: 44px; } }`;
  function style() { if (!document.getElementById('ppStyle')) { const s = document.createElement('style'); s.id = 'ppStyle'; s.textContent = css; document.head.append(s); } }

  function mount(host) {
    style();
    let rows = [], busy = false, said = null, dlg = null, first = true;
    const armed = p => p.state === 'active' || p.state === 'degraded';

    async function load() {
      if (busy) return;
      let sites;
      try { const r = await fetch('/api/sites'); if (!r.ok) throw Error(); sites = await r.json(); }
      catch (e) { if (rows.length) draw('Couldn\'t refresh. These states may be old.'); return; }
      const next = [];
      for (const s of sites.filter(x => x.role === 'admin')) for (const u of s.units || []) {
        let st = null;
        try { const r = await fetch(`/api/sites/${encodeURIComponent(s.id)}/units/${encodeURIComponent(u.id)}/v1/status`, { cache: 'no-store' }); if (r.ok) st = await r.json(); } catch (e) { }
        const p = st?.protection;
        next.push({ site: s.id, siteName: s.name, unit: u.id, code: u.short_code || u.id, name: u.name || u.model || u.id,
          live: !!st && st.dash?.reachable !== false, reportOnly: st?.dash?.local_admin !== undefined && !('protection' in st),   // a managed link always sends the field, if only as null
          p: p && STATES[p.state] ? { ...p, checks: Array.isArray(p.checks) ? p.checks : [] } : null });
      }
      if (busy) return;
      rows = next; draw();
      if (first && rows.length && location.hash === '#protection') host.scrollIntoView();
      if (rows.length) first = false;
    }

    function unit(r, i, many) {
      const p = r.p, title = `<h4>${esc(r.name)}</h4><span class="utag" title="Short code">${esc(r.code)}</span>${many ? `<span class="muted">${esc(r.siteName)}</span>` : ''}`;
      if (!p) return `<section class="pp-unit"><div class="pp-head">${title}<span class="pstate">Unknown</span></div><p class="muted">${r.reportOnly && r.live ? 'This link is for reporting only. Update the Pi if needed, then use Upgrade link to manage protection here. Use Replace only for a different Pi.' : r.live ? 'This Pi doesn\'t report a protection state. Update its software to manage protection here.' : 'No current status from this Pi.'}</p></section>`;
      const [label, cls, about] = STATES[p.state], bad = p.checks.filter(c => c.ok !== true);
      const allOk = p.checks.length > 0 && !bad.length;
      let acts = '';
      if (!r.live) acts = '<span class="pp-note">Changes are possible once this Pi reports again.</span>';
      else if (armed(p)) acts = `<button type="button" data-do="disarm" data-i="${i}">Disarm…</button>`;
      else {
        const can = allOk && p.state === 'ready', failing = re => bad.some(c => re.test(c.label));
        acts = (failing(/commissioning record/i) ? `<button type="button" data-do="clear" data-i="${i}">Clear old approval…</button>` : '')
          + (p.state !== 'monitoring' && p.has_plan !== false && failing(/practice review/i) && !failing(/commissioning record/i) ? `<button type="button" class="primary" data-do="practice" data-i="${i}">Confirm practice…</button>` : '')
          + `<button type="button" class="${can ? 'primary' : ''}" data-do="arm" data-i="${i}" ${can ? '' : 'disabled'}>Arm protection…</button>`
          + (can ? '' : `<span class="pp-note">${bad.length ? `${bad.length} ${bad.length === 1 ? 'check' : 'checks'} left before you can arm it.` : p.state === 'monitoring' || p.has_plan === false ? 'Set the shutdown points first.' : 'Waiting for the Pi to finish its checks.'}</span>`);
      }
      const msg = said?.key === r.site + '/' + r.unit ? said : null;
      return `<section class="pp-unit" aria-label="${esc(r.name)}"><div class="pp-head">${title}<span class="pstate ${r.live ? cls : ''}">${r.live ? label : `Unknown · last known ${esc(label)}`}</span></div>
        ${r.live ? `<p class="muted">${about}</p>` : '<p class="muted">No current status from this Pi. The checks below are from its last report.</p>'}
        ${p.checks.length ? `<ul class="pp-checks">${p.checks.map(c => `<li class="${c.ok === true ? '' : 'no'}"><i aria-hidden="true">${c.ok === true ? '✓' : '✕'}</i><b>${esc(c.label)}</b><small>${c.ok === true ? 'OK' : armed(p) ? 'Failing' : 'To do'}</small></li>`).join('')}</ul>` : ''}
        <div class="pp-btns">${acts}</div><div class="${msg?.ok ? 'ok' : 'pp-err'}" role="status" style="margin-top:8px">${esc(msg?.text)}</div></section>`;
    }

    function draw(problem = '') {
      host.style.display = rows.length ? '' : 'none';
      if (!rows.length) return;
      const many = new Set(rows.map(r => r.site)).size > 1;
      const html = `<h3><span>Shutdown Protection</span> <small>separate from monitoring</small></h3>
        <p class="muted">A unit can report normally while its protection is off. Arm each unit once its checks pass.</p>${problem ? `<div class="pp-err" role="alert">${esc(problem)}</div>` : ''}${rows.map((r, i) => unit(r, i, many)).join('')}`;
      if (host._html === html) return;
      const f = host.contains(document.activeElement) ? document.activeElement.dataset : null, at = f?.do && [f.do, f.i];
      host.innerHTML = host._html = html;
      if (at) host.querySelector(`[data-do="${at[0]}"][data-i="${at[1]}"]`)?.focus();
    }

    const ASK = {
      arm: r => ({ title: `Arm protection for ${r.name}?`, go: 'Arm protection', cls: 'danger',
        body: ['During an outage, this unit tells the machines in each shutdown group to shut down when the battery reaches that group\'s point.', 'At the reserve the Pi switches off the AC output. Everything plugged into it loses power.', 'The Pi switches AC back on after the grid has been steady for the set time.'],
        ack: 'I checked the shutdown points and every connected machine. This unit may shut them down and switch off their power.' }),
      disarm: r => ({ title: `Disarm protection for ${r.name}?`, go: 'Disarm', cls: 'danger',
        body: ['In an outage, no machine is told to shut down and the Pi won\'t switch AC off at the reserve.', 'The battery can run empty while machines are still running.', 'Monitoring and alerts continue.'],
        ack: 'I understand that this unit no longer protects its machines.' }),
      practice: r => ({ title: `Confirm the practice test for ${r.name}?`, go: 'Confirm practice', cls: 'primary',
        body: ['Confirm this only if you\'ve already tested these settings on the bench.', 'This records your confirmation. It doesn\'t run a test, switch power or arm protection.', 'If the settings change later, you have to confirm again.'],
        ack: 'I tested these settings on the bench and every group shut down in time.' }),
      clear: r => ({ title: `Clear the old approval for ${r.name}?`, go: 'Clear approval', cls: 'primary',
        body: ['The saved approval doesn\'t match the current settings, so protection is off.', 'Clearing it lets you go through the checks and arm this unit again. You have to confirm practice again too.'],
        ack: 'I understand that this unit stays unprotected until I arm it again.' }),
    };
    function ask(action, r) {
      const a = ASK[action](r), revision = r.p.revision;   // the state this confirmation is about
      dlg?.remove(); dlg = document.createElement('dialog'); dlg.className = 'acdlg pp-dlg'; dlg.setAttribute('aria-labelledby', 'ppTitle');
      dlg.innerHTML = `<h4 id="ppTitle">${esc(a.title)}</h4><ul>${a.body.map(x => `<li>${esc(x)}</li>`).join('')}</ul>
        <label class="pp-ack"><input type="checkbox"><span>${esc(a.ack)}</span></label><div class="pp-err" role="alert" style="margin-top:10px"></div>
        <div class="pp-btns"><button type="button" data-x="no">Cancel</button><button type="button" class="${a.cls}" data-x="go" disabled>${a.go}</button></div>`;
      const d = dlg, q = s => d.querySelector(s), go = q('[data-x=go]'), ok = q('input');
      document.body.append(d); d.addEventListener('close', () => d.remove());
      d.addEventListener('cancel', e => { if (busy) e.preventDefault(); });
      ok.onchange = () => { go.disabled = !ok.checked; };
      q('[data-x=no]').onclick = () => d.close();
      go.onclick = async () => {
        if (!ok.checked || busy) return;
        busy = true; d.querySelectorAll('button, input').forEach(x => { x.disabled = true; });
        let res = null, j = {};
        try { res = await post(`/api/protection/${encodeURIComponent(r.site)}`, { unit: r.unit, revision, action: action === 'clear' ? 'disarm' : action, confirmed: true }); j = await res.json().catch(() => ({})); } catch (e) { }
        busy = false;
        if (res?.status === 401) return location.assign('/login');
        const key = r.site + '/' + r.unit;
        said = res?.ok ? { key, ok: true, text: { arm: 'Armed.', disarm: 'Disarmed.', practice: 'Practice confirmed.', clear: 'Old approval cleared.' }[action] }
          : { key, text: res && res.status < 500 ? `${j.error || `The request failed (${res.status}).`}${res.status === 409 ? ' Check the current state before you try again.' : ''}`
              : res ? `${j.error || 'The change isn\'t confirmed.'} Check the state shown here before you try again.` : 'The server didn\'t answer. Check the state shown here before you try again.' };
        d.close(); await load(); draw();
      };
      d.showModal();
    }
    host.addEventListener('click', e => {
      const b = e.target.closest('button[data-do]'); if (!b || b.disabled || busy) return;
      said = null; const r = rows[+b.dataset.i]; if (r?.p) ask(b.dataset.do, r);
    });
    load(); setInterval(() => { if (!document.hidden && !dlg?.open) load(); }, 10000);
    return { reload: load };
  }
  return { mount, style, STATES };
})();

window.PNUT_GUEST = (() => {
  const esc = s => String(s ?? '').replace(/[&<>"]/g, c => ({ '&': '&amp;', '<': '&lt;', '>': '&gt;', '"': '&quot;' }[c]));
  // A private IPv4 network, written as its first address: 192.168.1.0/24. The server checks it again.
  function privateNet(v) {
    const m = /^(\d{1,3})\.(\d{1,3})\.(\d{1,3})\.(\d{1,3})\/(\d{1,2})$/.exec(v); if (!m) return false;
    const [a, b, c, d, n] = m.slice(1).map(Number); if ([a, b, c, d].some(x => x > 255) || n > 32) return false;
    const ip = ((a << 24) | (b << 16) | (c << 8) | d) >>> 0, mask = n ? (~0 << (32 - n)) >>> 0 : 0;
    return ((ip & mask) >>> 0) === ip && (a === 10 && n >= 8 || a === 172 && b >= 16 && b < 32 && n >= 12 || a === 192 && b === 168 && n >= 16);
  }
  async function mount(host) {
    PNUT_PROTECTION.style();
    let net;
    try { const r = await fetch('/api/guest-settings'); if (!r.ok) return; net = (await r.json()).network || ''; } catch (e) { return; }
    host.style.display = '';
    host.innerHTML = `<h3><span>Guest View</span> <small id="gvState"></small></h3>
      <p class="muted">A small status page that opens without signing in. It shows grid, AC and DC state, load and charge. It has no unit names, history or controls.</p>
      <form id="gvForm" novalidate autocomplete="off"><label class="pp-ack" style="border:0;padding:0"><input type="checkbox" id="gvOn"><span><b>Allow guests from one trusted network</b><br><span class="muted">Everyone on that network can see the page. Off by default.</span></span></label>
      <div class="gv-net" id="gvBox"><label for="gvNet">Trusted network</label><input id="gvNet" placeholder="192.168.1.0/24" autocapitalize="off" spellcheck="false" aria-describedby="gvMsg"></div>
      <div class="pp-btns"><button class="primary">Save guest view</button><a class="lk" href="/guest" target="_blank" rel="noopener" id="gvLink">Open guest page</a><span id="gvMsg" role="status"></span></div></form>`;
    const $ = id => host.querySelector('#' + id), say = (t, ok) => { $('gvMsg').className = ok ? 'ok' : 'err'; $('gvMsg').textContent = t; };
    const draw = () => { $('gvState').textContent = net ? `on for ${net}` : 'off'; $('gvLink').hidden = !net; $('gvLink').style.display = net ? '' : 'none'; };
    const box = () => { $('gvBox').style.display = $('gvOn').checked ? '' : 'none'; };
    $('gvOn').checked = !!net; $('gvNet').value = net; draw(); box();
    $('gvOn').onchange = () => { box(); say(''); if ($('gvOn').checked) $('gvNet').focus(); };
    $('gvForm').onsubmit = async e => {
      e.preventDefault();
      const want = $('gvOn').checked ? $('gvNet').value.trim() : '', b = host.querySelector('button');
      if ($('gvOn').checked && !privateNet(want)) { say('Enter one private IPv4 network, such as 192.168.1.0/24.'); return $('gvNet').focus(); }
      b.disabled = true; say('Saving…', true);
      try {
        const r = await fetch('/api/guest-settings', { method: 'POST', credentials: 'same-origin', headers: { 'Content-Type': 'application/json', 'X-PNUT': '1' }, body: JSON.stringify({ network: want }) });
        const j = await r.json().catch(() => ({}));
        if (r.status === 401) return location.assign('/login');
        if (!r.ok) throw Error(j.error || `The request failed (${r.status}).`);
        net = want; draw(); say(net ? 'Saved. Guests on that network can open the page.' : 'Saved. Guest view is off.', true);
      } catch (x) { say(x instanceof TypeError ? 'The Pi didn\'t answer. Reload to see what was saved.' : x.message); } finally { b.disabled = false; }
    };
  }
  return { mount, privateNet, esc };
})();
