// Dashboard mode, central links, backups and planned tests. Global admins only.
//   PNUT_FLEET.mount(card, { onChange, channels, recipients })   fills the Admin card; it stays hidden if this server has no /api/fleet
//     recipients: an element under Alert Channels, Email. On a Hybrid Pi the fallback email addresses are drawn there
// Every call is POST /api/fleet { action, … }. Keys, backups and invitations stay in memory: never in a URL or browser storage.
window.PNUT_FLEET = (() => {
  const esc = s => String(s ?? '').replace(/[&<>"']/g, c => ({ '&': '&amp;', '<': '&lt;', '>': '&gt;', '"': '&quot;', "'": '&#39;' }[c]));
  const OWN = `https://${window.location.hostname}${window.location.port ? `:${window.location.port}` : ''}`, SAMPLE = `https://192.168.1.20${window.location.port ? `:${window.location.port}` : ''}`;   // the port people use for this dashboard is the likely one there too
  const NB = '\u00a0', MODE = { standalone: 'Standalone', hybrid: 'Hybrid' };
  const modeOf = m => m === 'managed' ? 'hybrid' : m;   // Managed was folded into Hybrid; older links and addresses still say it
  const ABOUT = { standalone: "Use this Pi's own dashboard.", hybrid: "Use this Pi's dashboard and a central one. The Pi keeps working if the link drops." };
  const ADDRESS = /^https:\/\/(10(\.\d{1,3}){3}|192\.168(\.\d{1,3}){2}|172\.(1[6-9]|2\d|3[01])(\.\d{1,3}){2})(:\d{1,5})?$/;
  const CENTRAL = /^[A-Za-z0-9_]{1,16}$/, FEED = /^[A-Za-z0-9 _]{1,24}$/, DAY = 86400;
  const when = t => t ? new Date(t * 1000).toLocaleString([], { month: 'short', day: 'numeric', hour: '2-digit', minute: '2-digit' }) : 'Never';
  const iso = s => { const t = s ? Date.parse(s) : NaN; return Number.isFinite(t) ? when(t / 1000) : 'Nothing yet'; };
  const ago = t => { const s = Date.now() / 1000 - t; return !t ? 'Never' : s < 90 ? `${Math.max(0, Math.round(s))}${NB}s ago` : s < 5400 ? `${Math.round(s / 60)}${NB}min ago` : when(t); };
  const span = s => s >= DAY ? `${Math.floor(s / DAY)}${NB}d` : s >= 3600 ? `${Math.floor(s / 3600)}${NB}h` : `${Math.floor(s / 60)}${NB}min`;
  const local = t => { const d = new Date(t * 1000); return new Date(d - d.getTimezoneOffset() * 60000).toISOString().slice(0, 16); };
  const facts = rows => `<dl class="fl-facts">${rows.map(([k, v, small]) => `<dt>${k}</dt><dd>${v}${small ? `<small>${small}</small>` : ''}</dd>`).join('')}</dl>`;
  const btn = (text, act, cls = '', data = '') => `<button type="button" class="${cls}" data-act="${act}" ${data}>${text}</button>`;
  // What an ordinary (not read-only) link lets people in the central dashboard do. Said the same way at both ends.
  const CONTROL = "Operators and admins of the location there can turn AC on or off and power cycle it, with machines shut down first. Its admins can also cycle AC without a shutdown, arm or disarm protection, and change shutdown points.";
  const CONTROL_HERE = CONTROL.replace('the location there', 'this location').replace('Its admins', 'Admins');
  const count = n => `${n}${NB}${n === 1 ? 'address' : 'addresses'}`;
  const msg = '<div class="fl-msg" role="alert"></div>';

  const css = `
  #fleet { --fl-bad: #ff7b7b; overflow-wrap: anywhere; scroll-margin-top: 12px; }
  @media (prefers-color-scheme: light) { :root:where(:not([data-theme="dark"])) #fleet { --fl-bad: #b3191b; } }
  :root[data-theme="light"] #fleet { --fl-bad: #b3191b; }
  #fleet [hidden] { display: none !important; }
  #fleet fieldset { border: 0; margin: 0; padding: 0; min-width: 0; }
  #fleet h3 button { text-transform: none; letter-spacing: 0; font-weight: 400; } #fleet h3 { flex-wrap: wrap; gap: 4px 12px; align-items: center; }
  #fleet h4 { font-size: 15px; margin: 0; } #fleet h5 { font-size: 14px; margin: 0 0 6px; }
  #fleet p { margin: 0 0 12px; max-width: 76ch; }
  .fl-mail { --fl-bad: var(--pn-bad); overflow-wrap: anywhere; } .fl-mail fieldset { margin: 14px 0 0; min-width: 0; }
  .fl-mail h5 { font-size: 14px; margin: 0; } .fl-mail p { margin: 0; max-width: 76ch; font-size: 13px; } .fl-mail input { margin: 3px 0 0; flex: none; accent-color: var(--accent); }
  .fl-top { display: inline-flex; flex-wrap: wrap; align-items: center; gap: 6px 10px; }
  .fl-part { border-top: 1px solid var(--grid); padding-top: 14px; margin-top: 16px; }
  .fl-head { display: flex; flex-wrap: wrap; align-items: center; gap: 8px 12px; margin-bottom: 8px; } .fl-head :is(h4, h5) { flex: 1 1 auto; min-width: 0; }
  .fl-modes { display: grid; grid-template-columns: repeat(2, minmax(0, 1fr)); gap: 8px; }
  .fl-modes label { display: flex; gap: 10px; align-items: flex-start; border: 1px solid var(--border); border-radius: 8px; padding: 10px 12px; cursor: pointer; }
  .fl-modes label:has(:checked) { border-color: var(--accent); background: var(--surface-2); }
  .fl-modes b { font-weight: 600; } .fl-modes em { font-style: normal; color: var(--ink-2); font-size: 12px; } .fl-modes small { display: block; color: var(--ink-2); font-size: 12px; }
  #fleet input:is([type=radio], [type=checkbox]) { margin: 3px 0 0; flex: none; accent-color: var(--accent); }
  .fl-facts { display: grid; grid-template-columns: max-content minmax(0, 1fr); gap: 8px 18px; margin: 12px 0 0; font-size: 13px; }
  .fl-facts dt { color: var(--ink-2); } .fl-facts dd { margin: 0; } .fl-facts small { display: block; color: var(--ink-2); font-size: 12px; }
  .fl-box { border-left: 4px solid var(--accent); background: var(--surface-2); border-radius: 4px; padding: 10px 12px; margin: 12px 0; font-size: 13px; }
  .fl-box b { display: block; font-size: 14px; } .fl-box p { margin: 4px 0 0 !important; }
  .fl-todo { margin: 6px 0 0; padding-left: 18px; max-width: 76ch; } .fl-todo li + li { margin-top: 6px; }
  .fl-box.warn { border-left-color: var(--warning); } .fl-box.bad { border-left-color: var(--critical); } .fl-box.ok { border-left-color: var(--good); }
  .fl-panel { border: 1px solid var(--accent); border-radius: 8px; padding: 14px; margin-top: 12px; }
  .fl-link { border: 1px solid var(--border); border-radius: 8px; padding: 12px 14px; margin-top: 10px; }
  .fl-grid { display: grid; grid-template-columns: repeat(2, minmax(0, 1fr)); gap: 12px 16px; margin-top: 12px; }
  .fl-f { min-width: 0; } .fl-f > label { display: block; font-weight: 600; margin-bottom: 4px; } .fl-f > label small { font-weight: 400; color: var(--ink-2); font-size: 12px; }
  .fl-f > input { width: 100%; padding: 8px 10px; }
  .fl-hint { font-size: 12px; color: var(--ink-2); margin-top: 4px; }
  .fl-err, .fl-msg { color: var(--fl-bad); font-size: 13px; margin-top: 4px; } .fl-msg { margin-top: 10px; } .fl-msg:empty { display: none; } .fl-msg.ok { color: var(--good-text); } .fl-msg.wait { color: var(--ink-2); }
  #fleet [aria-invalid=true] { border-color: var(--fl-bad); }
  #fleet :is(input, button, summary):focus-visible { outline: 2px solid var(--accent); outline-offset: 2px; }
  .fl-ack { display: flex; gap: 10px; align-items: flex-start; margin-top: 14px; } .fl-ack small { display: block; color: var(--ink-2); font-size: 12px; }
  .fl-btns { display: flex; flex-wrap: wrap; gap: 8px; margin-top: 14px; }
  .fl-code { font-size: 30px; font-weight: 700; letter-spacing: .1em; text-align: center; padding: 10px; background: var(--surface-2); border-radius: 8px; margin: 12px 0; font-variant-numeric: tabular-nums; }
  .fl-invite { display: flex; gap: 8px; align-items: center; background: var(--surface-2); border-radius: 8px; padding: 10px 12px; margin: 12px 0; } .fl-invite code { flex: 1; min-width: 0; font: 600 16px/1.4 ui-monospace, Consolas, "DejaVu Sans Mono", monospace; user-select: all; }
  .fl-pill { display: inline-block; padding: 1px 9px; border-radius: 999px; font-size: 12px; font-weight: 600; border: 1px solid var(--border); color: var(--ink-2); white-space: nowrap; }
  .fl-pill.ok { border-color: var(--good); color: var(--good-text); } .fl-pill.warn { border-color: var(--warning); color: var(--ink); }
  #fleet table { width: 100%; border-collapse: collapse; font-size: 13px; margin-top: 10px; }
  #fleet :is(th, td) { text-align: left; padding: 6px 10px 6px 0; border-bottom: 1px solid var(--grid); vertical-align: top; } #fleet th { color: var(--ink-2); font-size: 12px; font-weight: 600; }
  #fleet code { font: 600 12.5px/1.4 ui-monospace, Consolas, "DejaVu Sans Mono", monospace; }
  .fl-list { list-style: none; margin: 12px 0 0; padding: 0; font-size: 13px; } .fl-list li { padding: 5px 0; border-bottom: 1px solid var(--grid); }
  #fleet summary { cursor: pointer; } #fleet details { margin-top: 12px; }
  @media (max-width: 760px) { .fl-modes { grid-template-columns: minmax(0, 1fr); } }
  @media (max-width: 620px) {
    .fl-grid, .fl-facts { grid-template-columns: minmax(0, 1fr); } .fl-facts { gap: 0; } .fl-facts dd { margin-bottom: 10px; }
    .fl-btns button { flex: 1 1 100%; min-height: 40px; }
    #fleet tr:first-child { position: absolute; width: 1px; height: 1px; overflow: hidden; clip-path: inset(50%); }
    #fleet tr { display: block; padding: 8px 0; border-bottom: 1px solid var(--grid); }
    #fleet td { display: grid; grid-template-columns: 112px minmax(0, 1fr); gap: 0 10px; border: 0; padding: 2px 0; } #fleet td::before { content: attr(data-l); color: var(--ink-2); font-size: 12px; }
  }
  @media (pointer: coarse) { #fleet button { min-height: 40px; } }`;
  const table = (heads, rows) => `<table><tr>${heads.map(h => `<th>${h}</th>`).join('')}</tr>${rows.map(r => `<tr>${r.map((c, i) => `<td data-l="${heads[i]}"><span>${c}</span></td>`).join('')}</tr>`).join('')}</table>`;

  function mount(host, { onChange = () => {}, channels = () => null, recipients: mail = null } = {}) {
    if (!document.getElementById('flStyle')) { const s = document.createElement('style'); s.id = 'flStyle'; s.textContent = css; document.head.append(s); }
    const q = new URLSearchParams(window.location.search), wanted = modeOf(q.get('mode')), restored = ['1', 'quiet', 'legacy'].find(x => x === q.get('restored'));   // setup says what the backup had: alerts on, alerts off, or an older backup without accounts and alerts
    const withHistory = q.get('history') === '1';   // setup adds this when the backup had local history
    let D = null, seen = 0, failed = '', busy = false, flash = '', timer = 0, first = true;
    let pick = null;                     // the mode chosen on screen, if it isn't the current one
    let panel = null;                    // the one open form: { type, id | site }
    let invite = null;                   // { site, text, until, replace, upgrade }: upgrade is the id of the read-only link it is for
    let joined = null;                   // { code, mode, upgrade }: shown until a refresh says where the request stands
    let compare = '';                    // the number on screen now, on the Pi
    let owed = false;                    // a change came in but wasn't drawn, because someone was using the card
    let keyStep = 0;                     // 1: a new key file was downloaded and still has to be checked

    async function call(body) {
      let r, d;
      try { r = await fetch('/api/fleet', { method: 'POST', credentials: 'same-origin', headers: { 'Content-Type': 'application/json', 'X-PNUT': '1' }, body: JSON.stringify(body) }); d = await r.json().catch(() => ({})); }
      catch (x) { throw Error("The server didn't answer. Refresh to see whether the change was made."); }
      if (r.status === 401) { window.location.href = '/login'; throw Error('Sign in again.'); }
      if (!r.ok) throw Object.assign(Error(d.error || `The request failed (${r.status}).`), { status: r.status });
      return d;
    }
    // Redrawing keeps what was typed: every input has a name that says what it is for
    const typed = () => new Map([...host.querySelectorAll('input[data-k]:not([type=file])')].map(i => [i.dataset.k, i.type === 'checkbox' ? i.checked : i.value]));
    const field = k => host.querySelector(`[data-k="${CSS.escape(k)}"]`), val = k => field(k)?.value.trim() ?? '', on = k => !!field(k)?.checked;
    const row = id => D.links.find(l => l.id === id), who = l => l.units.map(u => u.name).join(', ') || 'Pi without units';
    const site = id => D.sites.find(s => s.id === id)?.name || id;

    async function refresh(quiet, soft) {   // soft: asked for by another card, so it draws unless a form is open here
      if (busy) return later();             // a redraw now would detach the control and message the request reports to
      const mine = ++seen; let ended = false;   // ended: the number is out of date, but can't be cleared yet
      try {
        const d = await call({ action: 'view' }); if (mine !== seen) return;
        const next = { ...d, mode: modeOf(d.mode), sites: d.sites || [], links: (d.links || []).map(l => ({ ...l, units: l.units || [], health: l.health || [] })), schedules: d.schedules || [], changes: d.changes || [] };
        const same = D && !failed && JSON.stringify({ ...next, at: 0 }) === JSON.stringify({ ...D, at: 0 });
        failed = ''; D = { ...next, at: Date.now() / 1000 };
        const active = D.links.filter(l => l.status !== 'revoked').map(l => l.id);
        if (panel?.id && !D.links.some(l => l.id === panel.id)) panel = null;
        if (invite && (invite.until < D.at || (invite.upgrade && !D.links.some(l => l.id === invite.upgrade && l.status === 'active')) || active.some(id => !invite.known.includes(id)))) invite = null;
        if (first && D.local && MODE[wanted] && wanted !== D.mode) pick = wanted;
        // A number whose request was accepted, rejected or ended must not stay on screen. Only a chosen key file delays that: a redraw would drop it.
        const over = D.local && !!compare && !D.links.some(l => l.status === 'pending' && l.code === compare);
        const hold = (soft && draft()) || (quiet && (over ? field('keyfile')?.files.length > 0 : (same && !owed) || filling() || (D.local && draft())));
        ended = over && hold; if (!ended) joined = null;
        if (hold) { owed = owed || !same; drawMail(); } else draw();
      } catch (e) {
        if (mine !== seen) return;
        if (!D && (e.status === 403 || e.status === 404)) return;   // not for this server or this admin: the card stays hidden
        failed = e.message; if (!(D && ((quiet && host.contains(document.activeElement)) || ((soft || D.local && quiet) && draft())))) draw(); else drawMail();
      }
      if (first) { first = false; if (window.location.hash === '#fleet') host.scrollIntoView(); }
      watch(ended);
    }
    // While someone is waiting for the other end, look again by itself
    function watch(ended) {
      clearTimeout(timer);
      if (D && (invite || joined || firstSync() || owed || ended || (D.local && D.links.some(l => l.status === 'pending')))) timer = setTimeout(() => document.hidden ? later() : refresh(true), 5000);
    }
    const filling = () => field('keyfile')?.files.length > 0 || (document.activeElement?.matches('input') && host.contains(document.activeElement));   // never redraw under someone's hands
    const draft = () => !!(panel || pick) || field('keyfile')?.files.length > 0;   // a form is open, or a file is chosen that a redraw would drop
    // Only a full Hybrid link that isn't a bench Pi keeps a copy of the central dashboard's alert addresses
    const syncing = l => l.status === 'active' && !!l.management && !l.bench && !!l.recipient_sync;
    const firstSync = () => D.local && D.links.some(l => syncing(l) && !l.recipient_sync.last);
    const later = () => { clearTimeout(timer); timer = setTimeout(() => document.hidden ? later() : refresh(true), 5000); };

    function draw() {
      const at = host.contains(document.activeElement) ? document.activeElement : null, focus = !at ? '' : at.dataset.k ? `[data-k="${CSS.escape(at.dataset.k)}"]` : at.name === 'flMode' ? '[name=flMode]:checked' : '';
      const keep = typed(), open = new Set([...host.querySelectorAll('details[open]')].map(x => x.dataset.d));
      host.style.display = ''; owed = false; drawMail();
      const stale = failed ? `<div class="fl-box bad" role="alert"><b>Couldn't refresh</b>${esc(failed)}${D ? ` This is from ${esc(when(D.at))}.` : ''}</div>` : '';
      host.innerHTML = `<h3><span>${!D ? 'Dashboard Mode' : D.local ? 'Dashboard Mode' : 'Locations'}</span> <span class="fl-top"><small role="status">${D ? `Updated ${esc(new Date(D.at * 1000).toLocaleTimeString([], { hour: '2-digit', minute: '2-digit', second: '2-digit' }))}` : ''}</small>${btn('Refresh', 'refresh')}</span></h3>${stale}${flash ? `<div class="fl-box ok" role="status">${esc(flash)}</div>` : ''}<fieldset ${busy ? 'disabled' : ''}>${D ? D.local ? piView() : centralView() : ''}</fieldset>`;
      for (const [k, v] of keep) { const i = field(k); if (i) { if (i.type === 'checkbox') i.checked = v; else i.value = v; } }
      for (const x of host.querySelectorAll('details')) if (open.has(x.dataset.d)) x.open = true;
      if (focus) host.querySelector(focus)?.focus();
    }
    // The address list, in the Alert Channels card. It is drawn even while a form is open here: its checkbox saves at once, so nothing typed can be lost.
    let mailShown = '';
    mail?.classList.add('fl-mail');
    const mailLink = () => D?.local && D.links.find(syncing);
    const sayMail = (text, ok) => { const out = mail?.querySelector('.fl-msg'); if (out) { out.className = `fl-msg${ok ? ' ok' : ''}`; out.textContent = text; } };
    function drawMail() {
      const l = mailLink(), key = l ? JSON.stringify([l.id, l.recipient_sync, syncLost(l), channels()?.email?.enabled, failed]) : ''; if (!mail || key === mailShown) return;
      const at = mail.contains(document.activeElement) ? document.activeElement : null, said = mail.querySelector('.fl-msg'), old = said && [said.className, said.textContent];
      mail.innerHTML = l ? `<fieldset class="fl-link" aria-labelledby="flMail" ${busy ? 'disabled' : ''}>${recipients(l)}</fieldset>` : ''; mailShown = key;
      const out = mail.querySelector('.fl-msg'); if (out && old) [out.className, out.textContent] = old;
      if (at) mail.querySelector(at.dataset.admin ? '[data-admin]' : `a[href="${CSS.escape(at.getAttribute('href') || '')}"]`)?.focus({ preventScroll: true });
    }

    // ---- shared parts
    const health = l => l.health.length ? l.health.map(h => {
      const t = Number(h.throttled) || 0, u = l.units.find(x => x.id === h.id);
      return `${esc(u?.name || h.id)}: Bluetooth ${h.ble ? 'OK' : 'not OK'}, ${h.rs485 === null || h.rs485 === undefined ? 'no RS485' : `RS485 ${h.rs485 ? 'OK' : 'not OK'}`}`
        + (h === l.health[0] ? `<small>${Number.isFinite(h.uptime) ? `Pi software up ${span(h.uptime)}` : 'Uptime unknown'}${Number.isFinite(h.free_mb) ? ` · ${(h.free_mb / 1000).toFixed(1)}${NB}GB disk free` : ''}${t & 1 ? ' · under-voltage now' : t & 0x10000 ? ' · under-voltage since it started' : ''}${t & 0xE ? ' · running slower because of heat or power' : ''}</small>` : '');
    }).join('<br>') : 'Not reported';
    function schedules() {
      const now = Date.now() / 1000, sites = D.local ? D.sites.slice(0, 1) : D.sites;
      return sites.map(s => {
        const x = D.schedules.find(y => y.site === s.id && y.until > now), form = panel?.type === 'schedule' && panel.site === s.id;
        return `<div class="fl-part"><div class="fl-head"><h4>Planned work${D.local ? '' : ` at ${esc(s.name)}`}</h4>${x ? btn(x.start > now ? 'Cancel it' : 'End now', 'unschedule', '', `data-site="${esc(s.id)}"`) : form ? '' : btn('Hold alerts…', 'open', '', `data-type="schedule" data-site="${esc(s.id)}"`)}</div>
          ${x ? `<div class="fl-box warn"><b>${x.test ? 'Test' : 'Maintenance'}: alerts ${x.start > now ? 'will be' : 'are'} held</b>${esc(when(x.start))} to ${esc(when(x.until))}. ${x.test ? 'Outages in this time count as tests. ' : ''}Shutdown isn't held.</div>` : form ? '' : `<p class="muted">Hold alerts for up to 24 hours while you test or work on the power.</p>`}
          ${form ? `<div class="fl-panel"><div class="fl-grid"><div class="fl-f"><label for="flStart">From</label><input type="datetime-local" id="flStart" data-k="start" value="${local(now)}"></div><div class="fl-f"><label for="flUntil">Until</label><input type="datetime-local" id="flUntil" data-k="until" value="${local(now + 3600)}"></div></div>
            <label class="fl-ack"><input type="checkbox" data-k="test" checked><span>This is a test<small>Leaves outages in this time out of the counts.</small></span></label>
            <div class="fl-box warn"><b>Only alerts are held</b><p>Shutdown isn't held back, and AC emergencies still alert. ${D.local ? 'This holds alerts from this Pi. Set the same time on the central dashboard if it sends alerts too.' : 'This holds alerts from this dashboard. Set the same time on each Pi that can send its own.'}</p></div>
            <div class="fl-btns">${btn('Hold alerts', 'schedule', 'primary', `data-site="${esc(s.id)}"`)}${btn('Cancel', 'close')}</div>${msg}</div>` : ''}</div>`;
      }).join('');
    }
    const DID = { fleet_key: 'Key file downloaded', fleet_enable: 'Backups turned on', fleet_backup: 'Backup downloaded', fleet_restore: 'Backup restored', fleet_review: 'Backup opened for restore', fleet_invite: 'Invitation created', fleet_join: 'Connection requested', fleet_approve: 'Pi accepted', fleet_revoke: 'Pi removed or rejected', fleet_preferences: 'Feed or bench changed', fleet_mode: 'Mode changed', fleet_unlink: 'Disconnected', fleet_include_admin: 'Own fallback email changed', fleet_schedule: 'Alerts held', fleet_unschedule: 'Alert hold ended' };
    const changes = () => `<details data-d="changes"><summary>Recent changes</summary>${D.changes.length ? table(['Time', 'Change'], D.changes.map(c => [esc(when(c.ts)), esc(DID[c.action] || String(c.action || '').replace(/_/g, ' '))])) : '<p class="fl-hint">None yet.</p>'}</details><div class="fl-hint" style="margin-top:12px">Version ${esc(D.version || 'unknown')}</div>`;

    // ---- on the Pi
    const afterRestore = (link, code) => `<div class="fl-box warn"><b>${withHistory ? 'Settings and history restored' : 'Settings restored'}. Finish these steps</b><ul class="fl-todo">
      <li>Check on the <a class="lk" href="/">Overview</a> that every unit is reporting. </li>
      <li>Protection is off. Go through the checks under <a class="lk" href="#protection">Shutdown Protection</a> and arm each unit again.</li>
      ${restored === 'legacy' ? `<li>This older backup had no accounts or alerts. Add users under Users, and set up <a class="lk" href="#channels">alert channels</a>. No alerts go out until you do.</li>`
        : `<li>Under Users, choose Reset Password for each other user and give them the new one. Operators, admins and any viewer who had two-factor sign-in before must set it up again when they next sign in.</li>
      <li>${restored === 'quiet' ? `All <a class="lk" href="#channels">alert channels</a> are off, as in the backup. No alerts go out until you turn one on.` : `Send a test from each <a class="lk" href="#channels">alert channel</a>. Their settings and credentials were restored.`}</li>`}
      ${link || code ? '' : '<li>If the old Pi was linked to a central dashboard, choose Hybrid below and enter the replace invitation from there.</li>'}</ul></div>`;
    function piView() {
      const link = D.links.find(l => l.status === 'active'), wait = D.links.find(l => l.status === 'pending'), now = MODE[D.mode] ? D.mode : 'standalone', sel = pick || now;
      const code = compare = joined?.code || wait?.code || '', form = !code && (sel !== now && !link || panel?.type === 'join');
      return `${restored ? afterRestore(link, code) : ''}
        <div class="fl-modes" role="radiogroup" aria-label="Dashboard mode">${Object.keys(MODE).map(m => `<label><input type="radio" name="flMode" value="${m}" ${m === sel ? 'checked' : ''} ${code ? 'disabled' : ''}><span><b>${MODE[m]}</b>${m === now ? ' <em>· Current</em>' : ''}<small>${ABOUT[m]}</small></span></label>`).join('')}</div>
        ${code ? waiting(code, link, joined ? joined.upgrade : wait.upgrade === true) : form ? joinForm(link ? now : sel, link) : sel !== now ? modeChange(sel) : ''}
        ${link && !form && !code ? piLink(link) : ''}
        ${!link && !form && !code ? `<p class="muted" style="margin-top:12px">Outages show on this dashboard. Alerts go out only if a channel is set up and working.</p>` : ''}
        ${backup(link)}${schedules()}${changes()}`;
    }
    const joinForm = (mode, link) => `<div class="fl-panel"><h5>${link ? 'Connect to a different central dashboard' : `Connect as ${MODE[mode]}`}</h5><p class="muted">In the central dashboard, open Admin, find the location and choose Add Pi. If this Pi takes over from another one, choose Replace there instead.</p>
      <div class="fl-grid"><div class="fl-f"><label for="flAddr">Central dashboard address</label><input id="flAddr" data-k="address" placeholder="${esc(SAMPLE)}" autocomplete="off" autocapitalize="off" spellcheck="false"></div>
      <div class="fl-f"><label for="flInv">Invitation</label><input id="flInv" data-k="invitation" autocomplete="off" autocapitalize="off" spellcheck="false"><div class="fl-hint">Works once, for 10${NB}minutes.</div></div></div>
      <div class="fl-box"><b>What you agree to share</b><p>Status, history, events and encrypted backups. The backups include accounts, alert credentials and local history, and only your recovery key file opens them. The link itself doesn't open them.</p><p><b>What they can control</b>${CONTROL}</p></div>
      ${link ? `<div class="fl-hint">The current link stays until the new dashboard accepts this Pi. Then remove this Pi in the old dashboard.</div>` : `<div class="fl-hint">This Pi stays Standalone until the central dashboard accepts it.</div>`}
      <div class="fl-btns">${btn('Connect', 'join', 'primary', `data-mode="${mode}"`)}${btn('Not now', 'undo')}</div>${msg}</div>`;
    const waiting = (code, link, upgrade) => `<div class="fl-panel" role="status"><h5>Compare this number</h5><p class="muted">The central dashboard shows a number for this Pi. It must be the same before anyone there accepts it.</p><div class="fl-code">${esc(code)}</div>
      <p class="muted">Waiting for the central dashboard. ${upgrade ? 'The read-only link keeps working until then.' : link ? 'Your current link keeps working.' : 'Monitoring and NUT keep running, and this Pi stays Standalone until then.'}</p>
      ${upgrade ? `<p><b>If the numbers differ, reject the request there.</b> A request nobody accepts ends after 10${NB}minutes.</p>` : link ? "<p><b>If the numbers differ, don't accept it there.</b> Remove the request in that dashboard.</p>" : `<div class="fl-btns">${btn("They don't match, or cancel", 'unlink')}</div>`}${msg}</div>`;
    const modeChange = to => to === 'standalone' ? `<div class="fl-panel"><h5>Disconnect from the central dashboard?</h5><p>This Pi becomes the only one to send alerts, and only if a channel is set up here. The central dashboard keeps the history and backups it already has, and is told that this Pi left. If it can't be reached now, remove this Pi there too. To connect again you need a new invitation.</p>
        <div class="fl-btns">${btn('Change to Standalone', 'unlink', 'danger')}${btn('Keep the link', 'undo')}</div>${msg}</div>`
      : `<div class="fl-panel"><h5>Change to ${MODE[to]}</h5><p>The link, sign-ins, units and NUT IDs stay the same.</p><div class="fl-btns">${btn(`Change to ${MODE[to]}`, 'mode', 'primary', `data-mode="${to}"`)}${btn('Undo', 'undo')}</div>${msg}</div>`;
    // Whether this Pi could alert anyone by itself once contact is lost
    function fallback(l) {
      const c = channels(), on = c ? [['email', 'Email'], ['pushover', 'Pushover'], ['webhook', 'Webhook']].filter(([k]) => c[k]?.enabled) : [];
      if (!c) return ['Local fallback alerts', 'Checking…'];
      if (!on.length) return ['Local fallback alerts', '<span class="fl-pill warn">Not ready</span>', `If contact is lost, nobody is alerted. <a class="lk" href="#channels">Set up a channel on this Pi</a>.`];
      const bad = on.filter(([k]) => c[k].error), sent = on.filter(([k]) => c[k].last_ok && !c[k].error), names = on.map(x => x[1]).join(', ');
      if (sent.length) return ['Local fallback alerts', '<span class="fl-pill ok">Ready</span>', `${names}. ${bad.length ? `Last attempt failed: ${bad.map(x => x[1]).join(', ')}.` : 'A message was sent successfully.'}${syncing(l) && c.email?.enabled ? ' See who gets the emails under <a class="lk" href="#channels">Alert Channels</a>.' : ''}`];
      return ['Local fallback alerts', `<span class="fl-pill warn">${bad.length ? 'Failing' : 'Not tested'}</span>`, `${names} ${bad.length ? 'could not send' : 'set up, but nothing sent yet'}. <a class="lk" href="#channels">Send a test</a>.`];
    }
    const piLink = l => `${l.problem ? `<div class="fl-box warn" role="alert"><b>There's a problem with the link</b>${esc(l.problem)}</div>` : ''}${facts([
      ['Last contact', esc(ago(l.last))], ['Central dashboard gets', 'Status, history, events and encrypted backups', l.management ? 'Its operators and admins can use AC controls. Its admins can also arm or disarm protection.' : "It can't switch power or change settings through this link."],
      fallback(l),
      l.alerts ? ['Alerts', 'Sent by the central dashboard', `After 60${NB}seconds without contact this Pi uses its own channels, unless they're held on this Pi. You may get some twice. Delivery is never certain.`]
        : ['Alerts', 'Sent by this Pi', `${l.bench ? 'The central dashboard has this as a bench Pi, so it sends no alerts for it.' : "The central dashboard can't send alerts for this Pi right now."} This Pi uses its own alert channels unless alerts are held here. Without a <a class="lk" href="#channels">working channel</a>, nobody is alerted.`]])}
      ${l.management ? '' : panel?.type === 'upgrade' ? upgradeForm(l) : `<div class="fl-box"><b>This link is read-only</b><p>Upgrade it to use this Pi's AC controls and protection settings from the central dashboard. This Pi, its units and its history stay the same.</p></div>`}
      ${!l.management && panel?.type === 'upgrade' ? '' : `<div class="fl-btns">${l.management ? '' : btn('Upgrade link…', 'open', 'primary', `data-type="upgrade" data-id="${esc(l.id)}"`)}${btn('Change central dashboard…', 'open', '', 'data-type="join"')}</div>`}`;
    const upgradeForm = l => `<div class="fl-panel"><h5>Upgrade this link</h5><p class="muted">In the central dashboard, open Admin, find this Pi and choose Upgrade link. Enter the invitation from there.</p>
      <div class="fl-f"><label for="flInv">Upgrade invitation</label><input id="flInv" data-k="invitation" autocomplete="off" autocapitalize="off" spellcheck="false"><div class="fl-hint">Works once, for 10${NB}minutes. This Pi already knows the central dashboard's address.</div></div>
      <div class="fl-box"><b>What changes</b><p>${CONTROL}</p><p>Upgrading doesn't arm protection or switch AC.</p></div>
      <div class="fl-hint">The read-only link keeps working until the central dashboard accepts the upgrade.</div>
      <div class="fl-btns">${btn('Upgrade link', 'joinUpgrade', 'primary', `data-id="${esc(l.id)}"`)}${btn('Not now', 'close')}</div>${msg}</div>`;
    // Who this Pi's own alert emails go to: a read-only copy of the central list, and this admin if they choose to
    const syncLost = l => !!l.recipient_sync.problem || !l.last || Date.now() / 1000 - l.last > 60;
    function recipients(l) {
      const x = l.recipient_sync, list = Array.isArray(x.addresses) ? x.addresses : [], c = channels(), lost = syncLost(l), off = !x.admin_has_email || x.admin_bell === false;
      return `<div data-recipients><div class="fl-head"><h5 id="flMail">Fallback email addresses</h5><span class="fl-pill ${!x.last || lost ? 'warn' : 'ok'}">${!x.last ? 'Waiting for the first sync' : lost ? 'Using the last copy' : 'Synced'}</span></div>
        <p class="muted">This Pi's own alert emails go to the same people as the central dashboard's. The list syncs automatically. To change it, use Site Access there. If contact is lost, this Pi keeps the last copy.</p>
        ${failed ? `<div class="fl-box bad"><b>Couldn't refresh</b>This is from ${esc(when(D.at))}.</div>` : ''}
        ${x.problem ? `<div class="fl-box warn" role="alert"><b>The list couldn't be synced</b>${x.last ? `This Pi keeps using the copy from ${esc(when(x.last))}` : "This Pi doesn't have a copy yet"}. It tries again by itself.</div>` : ''}
        ${c && !c.email?.enabled ? `<div class="fl-box warn"><b>Email isn't on here</b><p>This Pi can't email anyone until you turn on email above.</p></div>` : ''}
        ${list.length ? `<ul class="fl-list" aria-label="Addresses from the central dashboard">${list.map(a => `<li>${esc(a)}</li>`).join('')}</ul>` : x.last ? `<div class="fl-box warn"><b>No addresses</b>Nobody has alert emails on for this location in the central dashboard.</div>` : ''}
        ${x.last ? `<div class="fl-hint">Last synced ${esc(ago(x.last))}</div>` : ''}
        <label class="fl-ack"><input type="checkbox" data-admin="${esc(l.id)}" ${x.include_admin ? 'checked' : ''} ${off && !x.include_admin ? 'disabled' : ''}><span>Also email me<small>${!x.admin_has_email ? `Your account on this Pi has no email address. <a class="lk" href="/account">Add one under Account</a>${x.include_admin ? ', or nothing is sent to you' : ' first'}.` : off ? `Your alert emails are off on this Pi. Turn on your bell under Site Access${x.include_admin ? ', or nothing is sent to you' : ' first'}.` : "Adds the address from your account on this Pi. It isn't sent to the central dashboard, and your account isn't changed."}</small></span></label>${msg}</div>`;
    }
    function backup(link) {
      if (D.protected) return `<div class="fl-part"><div class="fl-head"><h4>Settings and history backup</h4><span class="fl-pill ok">On</span></div>${link ? '' : `<div class="fl-box warn"><b>Keep a copy somewhere else</b><p>Without a central dashboard, a backup only helps if you've downloaded it. Download a new one after you change settings, and regularly to keep recent history.</p></div>`}
        ${facts([...(link ? [['Copy in the central dashboard', esc(when(link.backup)), 'Sent again after settings change and once a day, in parts.']] : []), ['To restore', 'The backup and your recovery key file', 'This Pi keeps no copy of the key file.'], ['Included', 'Units and their keys, NUT settings and password, shutdown points, accounts and roles, alert settings and credentials, display settings, and the history kept on this Pi: minute readings with cells, events, daily totals and outage flags', 'Backups you downloaded earlier may not have all of this. Download a new one.'], ['History ends', 'When the backup is made', link ? "The central dashboard keeps later history it receives, but doesn't copy it back to a Pi." : 'Later readings are only on this Pi.'], ['Left out', 'User passwords, two-factor sign-in, sessions, the central link and anything about power control']])}
        <div class="fl-box warn"><b>Keep the backup and key file apart</b><p>Anyone with both can read the unit keys, the NUT password and the alert credentials.</p></div>
        <div class="fl-btns">${btn('Download encrypted backup', 'backup', link ? '' : 'primary')}</div>${msg}</div>`;
      return `<div class="fl-part"><div class="fl-head"><h4>Settings and history backup</h4><span class="fl-pill warn">Off</span></div><p class="muted">Recommended in every mode. An encrypted backup and its key file let a replacement Pi take over without entering everything again. It includes unit keys, accounts, alert credentials and this Pi's history, but no user passwords.</p>
        <h5>1. Save the recovery key file</h5><p class="muted">Keep it apart from the backups, such as in a password manager. Not on this Pi.</p>${btn(keyStep ? 'Download a new key file' : 'Download key file', 'key', keyStep ? '' : 'primary')}
        <h5 style="margin-top:16px">2. Check the saved file</h5><p class="muted">Choose the file from where you saved it. Backups turn on once it works.</p>
        <div class="fl-f"><label for="flKey">Saved key file</label><input type="file" id="flKey" data-k="keyfile" ${keyStep ? '' : 'disabled'}></div>
        <label class="fl-ack"><input type="checkbox" data-k="keyack" ${keyStep ? '' : 'disabled'}><span>I keep this file apart from the backups.<small>Anyone with both can read the keys and credentials inside. Nobody can replace a lost key file. The central dashboard never gets it.</small></span></label>
        <div class="fl-btns">${btn('Check file and turn on backups', 'enable', keyStep ? 'primary' : '', keyStep ? '' : 'disabled')}</div>${msg}</div>`;
    }

    // ---- in the central dashboard
    function centralView() {
      return `<p class="muted">Pis linked by invitation, and the units they read. Unless a Pi is marked Read-only, site operators and admins can use its AC controls, and admins can arm its protection. Pis set up another way aren't listed here and keep the access they have.</p>` + D.sites.map(s => {
        const mine = D.links.filter(l => l.site === s.id), gone = mine.filter(l => l.status === 'revoked');
        return `<div class="fl-part"><div class="fl-head"><h4>${esc(s.name)}</h4>${btn('Add Pi', 'invite', 'primary', `data-site="${esc(s.id)}"`)}</div>
          ${invite?.site === s.id && !invite.upgrade ? inviteView() : ''}${mine.filter(l => l.status === 'pending').map(pending).join('')}${mine.filter(l => l.status === 'active').map(active).join('')}
          ${mine.length > gone.length || invite?.site === s.id ? '' : '<p class="muted">No linked Pi yet.</p>'}
          ${gone.length ? `<details data-d="gone-${esc(s.id)}"><summary>Earlier links (${gone.length})</summary>${gone.map(l => `<div class="fl-link"><div class="fl-head"><h4>${esc(who(l))}</h4><span class="fl-pill">${l.replaceable ? 'Removed' : l.last ? 'Replaced link' : 'Rejected'}</span></div>${synced(l)}${facts([['Last contact', esc(when(l.last))], ['Backup', l.backup ? esc(when(l.backup)) : 'None received', l.backup ? "Kept here, encrypted. This dashboard can't open it." : '']])}
            ${panel?.type === 'replace' && panel.id === l.id ? replaceForm(l, true) : l.backup || l.replaceable === true ? `<div class="fl-btns">${l.backup ? btn('Download encrypted backup', 'backup', '', `data-id="${esc(l.id)}"`) : ''}${l.replaceable === true ? btn('Replace…', 'open', '', `data-type="replace" data-id="${esc(l.id)}"`) : ''}</div>${msg}` : ''}</div>`).join('')}</details>` : ''}</div>`;
      }).join('') + (D.sites.length ? '' : '<p class="muted">No locations yet.</p>') + `<div class="fl-msg" role="alert" data-main></div>${schedules()}${changes()}`;
    }
    // Said before a Pi is accepted. Hidden when the server doesn't report how many addresses there are.
    const syncBox = l => l.management && Number.isInteger(l.recipient_count) && !(locked(l) && l.bench) ? `<div class="fl-box"><b>Alert email addresses sync automatically</b><p>${l.recipient_count ? `This Pi gets the ${count(l.recipient_count)} with alert emails on for this location` : 'Nobody has alert emails on for this location yet. This Pi gets their addresses once someone does'}, and every later change, for its own alert emails. It keeps the last copy if contact is lost. No accounts, passwords or roles are copied. The Pi needs its own email set up.${locked(l) ? '' : " A bench Pi doesn't get the addresses."}</p></div>` : '';
    const synced = l => table(['Unit', 'Central ID', 'Minutes synced to', 'Events synced to'], l.units.map(u => [`<b>${esc(u.name)}</b>`, `<code>${esc(u.central || '–')}</code>`, esc(iso(u.minutes)), esc(iso(u.events))]));
    function inviteView() {
      if (invite.upgrade) return `<div class="fl-panel"><h5>Upgrade invitation for ${esc(who(row(invite.upgrade)))}</h5><p class="muted">On this same Pi, open Admin, choose Upgrade link under Dashboard Mode, and enter this.</p>
        <div class="fl-invite"><code>${esc(invite.text)}</code>${btn('Copy', 'copy')}</div><p class="muted" role="status">Works once, until ${esc(when(invite.until))}. Waiting for the Pi…</p><div class="fl-btns">${btn('Close', 'forget')}</div><div class="fl-hint">Closing hides the invitation. It still works until it expires.</div></div>`;
      return `<div class="fl-panel"><h5>${invite.replace ? `Replace invitation for ${esc(invite.replace)}` : 'Invitation for a new Pi'}</h5><p class="muted">On the Pi, open Admin, choose Hybrid, and enter both of these.${invite.replace ? ' If you restore a backup on the new Pi, do that first.' : ''}</p>
        ${facts([['Address', ADDRESS.test(OWN) ? `<code>${esc(OWN)}</code>` : "This dashboard's private IPv4 address", ADDRESS.test(OWN) ? '' : `Written like ${esc(SAMPLE)}, with this dashboard's port. A name won't work.`]])}
        <div class="fl-invite"><code>${esc(invite.text)}</code>${btn('Copy', 'copy')}</div><p class="muted" role="status">Works once, until ${esc(when(invite.until))}. Waiting for the Pi…</p><div class="fl-btns">${btn('Close', 'forget')}</div><div class="fl-hint">Closing hides the invitation. It still works until it expires.</div></div>`;
    }
    const used = (siteId, but) => new Set(D.links.filter(l => l.site === siteId && l.id !== but && l.status !== 'pending' && !(l.status === 'revoked' && l.replaceable === false)).flatMap(l => l.units.map(u => (u.central || '').toUpperCase())).filter(Boolean));
    function freeId(id, taken) { let s = id, n = 2; while (taken.has(s.toUpperCase())) { const end = `_${n++}`; s = id.slice(0, 16 - end.length) + end; } return s; }
    // An upgrade or a replacement takes over an existing link: its IDs, feed and bench setting are fixed, so they are shown, not asked
    const locked = l => l.upgrade === true || l.replacement === true;
    const upgrading = l => D.links.some(p => p.status === 'pending' && p.upgrade === true && p.site === l.site && p.units.some(u => u.central && l.units.some(v => v.central === u.central)));
    function takeover(l) {
      const up = l.upgrade === true, name = esc(who(l));
      return `<div class="fl-panel"><div class="fl-head"><h4>${up ? 'Upgrade link' : 'Replacement Pi'}: ${name}</h4><span class="fl-pill warn">Waiting for you</span></div>${l.problem ? `<div class="fl-box warn" role="alert"><b>Check this first</b>${esc(l.problem)}</div>` : ''}
        <p class="muted">Compare this number with the one on the ${up ? '' : 'new '}Pi.</p><div class="fl-code">${esc(l.code)}</div>
        <h5>${up ? 'Stays the same' : "Kept from the old Pi"}</h5>${facts([...l.units.map(u => [esc(u.name), `<code>${esc(u.central || '–')}</code>`, `Central ID. ${esc(u.id)} on the Pi.`]), ['Power feed', esc(l.feed || 'None')], ['Bench Pi', l.bench ? 'Yes' : 'No', l.bench ? "Its AC and protection can't be controlled from here while it's a bench Pi." : ''], ['History here', 'Kept, and continues under the same IDs']])}
        ${l.management ? `<div class="fl-box"><b>${up ? 'What changes' : 'What people here can control'}</b><p>${CONTROL_HERE}</p><p>${up ? "Upgrading doesn't arm protection or switch AC." : "Protection starts disarmed on the new Pi until an admin arms it."}</p></div>` : ''}
        ${syncBox(l)}
        <label class="fl-ack"><input type="checkbox" data-k="${esc(`ack-${l.id}`)}"><span>${up ? 'The numbers match.' : 'The numbers match and this is the new Pi.'}<small>${up ? 'The read-only link keeps working until you accept.' : `${l.management ? '' : 'This Pi gets a read-only link. '}The old Pi must stay off.`} Access to other Pis doesn't change.</small></span></label>
        <div class="fl-btns">${btn(up ? 'Accept upgrade' : 'Accept replacement', 'approve', 'primary', `data-id="${esc(l.id)}"`)}${btn('Reject', 'revoke', '', `data-id="${esc(l.id)}" data-pending="1"`)}</div>${msg}</div>`;
    }
    const upgradePanel = (l, quiet) => `<div class="fl-panel"><h5>Upgrade this link</h5><p class="muted">For the same Pi. It keeps its units, central IDs, history, feed and bench setting. If new hardware takes over, choose Replace instead.</p>
          <div class="fl-box"><b>What changes</b><p>${CONTROL_HERE}</p><p>Upgrading doesn't arm protection or switch AC.${l.bench ? " This is a bench Pi, so its AC and protection still can't be controlled from here." : ''}</p></div>
          ${quiet ? '<div class="fl-box warn"><b>This Pi isn\'t reporting</b><p>It has to be running and able to reach this dashboard to upgrade.</p></div>' : ''}
          <div class="fl-hint">The read-only link keeps working until you accept the upgrade here.</div>
          <div class="fl-btns">${btn('Create upgrade invitation', 'inviteUpgrade', 'primary', `data-id="${esc(l.id)}"`)}${btn('Cancel', 'close')}</div>${msg}</div>`;
    function pending(l) {
      if (locked(l)) return takeover(l);
      const k = n => `${n}-${l.id}`, taken = used(l.site, l.id);
      const ids = l.units.map(u => { const s = u.central || u.id, clash = taken.has(s.toUpperCase()), free = clash ? freeId(s, taken) : ''; taken.add(s.toUpperCase()); return [u, s, free]; });
      return `<div class="fl-panel"><div class="fl-head"><h4>New Pi: ${esc(who(l))}</h4><span class="fl-pill warn">Waiting for you</span></div>${l.problem ? `<div class="fl-box warn" role="alert"><b>Check this first</b>${esc(l.problem)}</div>` : ''}
        <p class="muted">Compare this number with the one on the Pi.</p><div class="fl-code">${esc(l.code)}</div>
        <h5>Central IDs</h5><p class="muted">Each keeps one unit's history apart in this dashboard. Changing one here changes nothing on the Pi: its codes, history and NUT IDs stay.</p>
        <div class="fl-grid">${ids.map(([u, s, free]) => `<div class="fl-f"><label for="${esc(k('map-' + u.id))}">${esc(u.name)} <small>${esc(u.id)} on the Pi</small></label><input id="${esc(k('map-' + u.id))}" data-k="${esc(k('map-' + u.id))}" maxlength="16" value="${esc(s)}" autocomplete="off" autocapitalize="off" spellcheck="false">${free ? `<div class="fl-hint">${esc(s)} is already used at this location. Keep it only if this Pi replaces the one that used it. Otherwise use another, such as <b>${esc(free)}</b>.</div>` : ''}</div>`).join('')}</div>
        <div class="fl-box"><b>Is one of these units already on another Pi here?</b><p>Don't give it a new ID. Reject this request, then choose Replace on the old Pi, so the unit keeps one history.</p></div>
        ${feedForm(l, k)}
        ${syncBox(l)}
        <label class="fl-ack"><input type="checkbox" data-k="${esc(k('ack'))}"><span>The numbers match and these are the right units.<small>${l.management ? 'Site operators and admins here can use its AC controls. Admins can also arm its protection.' : 'This Pi gets a read-only link.'} Access to other Pis doesn't change.</small></span></label>
        <div class="fl-btns">${btn('Accept this Pi', 'approve', 'primary', `data-id="${esc(l.id)}"`)}${btn('Reject', 'revoke', '', `data-id="${esc(l.id)}" data-pending="1"`)}</div>${msg}</div>`;
    }
    const feedForm = (l, k) => `<div class="fl-grid"><div class="fl-f"><label for="${esc(k('feed'))}">Power feed <small>optional</small></label><input id="${esc(k('feed'))}" data-k="${esc(k('feed'))}" maxlength="24" value="${esc(l.feed || '')}" placeholder="Feed A" autocomplete="off"><div class="fl-hint">One feed for all units on this Pi. Pis on different feeds get separate outages and alerts. </div></div></div>
      <label class="fl-ack"><input type="checkbox" data-k="${esc(k('bench'))}" ${l.bench ? 'checked' : ''}><span>Bench Pi, for testing<small>This dashboard shows it in Admin only and sends no alerts for it. The Pi's own alert channels still work unless alerts are held on the Pi.</small></span></label>`;
    const replaceForm = (l, quiet) => `<div class="fl-panel"><h5>Replace this Pi</h5>${facts([['History here', 'Kept up to the times above', l.status === 'revoked' ? "Anything later isn't here." : quiet ? "Anything later is lost unless this Pi connects again." : 'Turn this Pi off just after a refresh, so little is missing.'], ['Backup', l.backup ? esc(when(l.backup)) : 'None', l.backup ? "Later changes and history aren't in it. You also need the recovery key file, which isn't stored here." : 'The settings have to be entered again on the new Pi.'], ['Until the new Pi runs', 'NUT clients get no status and these units have no outage alerts', 'The new Pi needs the same units. Its central IDs, feed and bench setting stay the same.'], ['On the new Pi', 'First restore the backup in setup. Then enter the invitation in Admin.', 'Protection starts disarmed until an admin arms it. The new Pi gets history only from the backup, not from this dashboard.']])}
          ${l.backup ? `<div class="fl-btns">${btn('Download encrypted backup', 'backup', '', `data-id="${esc(l.id)}"`)}</div>` : ''}
          <label class="fl-ack"><input type="checkbox" data-k="${esc(`off-${l.id}`)}"><span>The old Pi is off and will stay off.</span></label><div class="fl-btns">${btn('Create replace invitation', 'replace', 'primary', `data-id="${esc(l.id)}"`)}${btn('Cancel', 'close')}</div>${msg}</div>`;
    function active(l) {
      const open = panel?.id === l.id ? panel.type : '', upgrade = !l.management && !upgrading(l) && invite?.upgrade !== l.id, k = n => `${n}-${l.id}`, id = `data-id="${esc(l.id)}"`, fresh = !l.last, quiet = !fresh && Date.now() / 1000 - l.last > 60;
      return `<div class="fl-link"><div class="fl-head"><h4>${esc(who(l))}</h4><span class="fl-pill ${fresh || quiet ? 'warn' : 'ok'}">${fresh ? 'Waiting for its first report' : quiet ? 'Not reporting' : 'Reporting'}</span>${l.management ? '' : '<span class="fl-pill">Read-only</span>'}${l.bench ? '<span class="fl-pill warn">Bench</span>' : ''}${l.feed ? `<span class="fl-pill">${esc(l.feed)}</span>` : ''}</div>
        ${l.problem && !fresh ? `<div class="fl-box warn" role="alert"><b>Needs attention</b>${esc(l.problem)}</div>` : ''}${synced(l)}
        ${facts([['Last contact', esc(ago(l.last))], ['Backup', l.backup ? esc(when(l.backup)) : 'None received', l.backup ? "Encrypted. This dashboard can't open it." : 'Turn on backups in Admin on the Pi.'], ['Alerts from the Pi itself', l.alerts ? 'Its own channels are ready' : "No channel there, so it can't send any", !l.alerts ? '' : l.bench ? "They stay on for a bench Pi unless alerts are held on the Pi." : `Used after 60${NB}seconds without contact, unless alerts are held on the Pi.`], ...(l.management && !l.bench && Number.isInteger(l.recipient_count) ? [['Fallback email addresses', l.recipient_count ? `${count(l.recipient_count)}, synced automatically` : 'None yet', l.recipient_count ? 'Everyone with alert emails on for this location. Only addresses are copied, not accounts. The Pi keeps the last copy if contact is lost.' : 'Nobody has alert emails on for this location. Turn them on under Site Access.']] : []), ['Health', health(l)], ['Version', esc(l.version || 'unknown')]])}
        ${upgrade && !open ? `<div class="fl-box"><b>This link is read-only</b><p>Upgrade it to use this Pi's AC controls and protection settings from here. The Pi and its history stay the same.</p></div>` : ''}
        ${open ? '' : `<div class="fl-btns">${upgrade ? btn('Upgrade link…', 'open', 'primary', `data-type="upgrade" ${id}`) : ''}${btn('Feed and bench…', 'open', '', `data-type="prefs" ${id}`)}${l.backup ? btn('Download encrypted backup', 'backup', '', id) : ''}${btn('Replace…', 'open', '', `data-type="replace" ${id}`)}${btn('Remove…', 'open', '', `data-type="remove" ${id}`)}</div>${msg}`}
        ${invite?.upgrade === l.id && !open ? inviteView() : ''}${open === 'upgrade' ? upgradePanel(l, quiet) : ''}
        ${open === 'prefs' ? `<div class="fl-panel"><h5>Feed and bench</h5>${feedForm(l, k)}<div class="fl-btns">${btn('Save', 'preferences', 'primary', id)}${btn('Cancel', 'close')}</div>${msg}</div>` : ''}
        ${open === 'replace' ? replaceForm(l, quiet) : ''}
        ${open === 'remove' ? `<div class="fl-panel"><h5>Remove this Pi?</h5>${facts([['Here', 'Its access ends right away', 'History and backups already received are kept.'], ['On the Pi', 'Monitoring, history and NUT keep running'], ['Alerts', 'This dashboard stops alerting for these units', l.alerts ? 'The Pi sends its own alerts unless they\'re held there.' : "The Pi has no channel, so nobody will be alerted."]])}
          <label class="fl-ack"><input type="checkbox" data-k="${esc(k('gone'))}"><span>Stop watching ${esc(who(l))} from this dashboard.</span></label><div class="fl-btns">${btn('Remove Pi', 'revoke', 'danger', id)}${btn('Cancel', 'close')}</div>${msg}</div>` : ''}</div>`;
    }

    // ---- actions
    function downloadName(host, kind, extension) {
      const prefix = typeof host === 'string' && /^[a-z0-9](?:[a-z0-9-]{0,61}[a-z0-9])?$/i.test(host) ? host : 'pecron';
      return `${prefix}-${kind}-${day()}.${extension}`;
    }
    class Check extends Error {}          // a problem in the form itself: [field, text]
    const need = (ok, k, text) => { if (!ok) throw Object.assign(new Check(text), { k }); };
    function save(name, text) {
      const a = document.createElement('a'), url = URL.createObjectURL(new Blob([text], { type: 'application/octet-stream' }));
      a.href = url; a.download = name; document.body.append(a); a.click(); a.remove(); setTimeout(() => URL.revokeObjectURL(url), 10000);
    }
    const day = () => { const d = new Date(), p = n => String(n).padStart(2, '0'); return `${d.getFullYear()}${p(d.getMonth() + 1)}${p(d.getDate())}`; };
    function prefs(id) {
      const feed = val(`feed-${id}`); need(!feed || FEED.test(feed), `feed-${id}`, 'Use up to 24 letters, digits, spaces or underscores.');
      return { feed, bench: on(`bench-${id}`) };
    }
    const newInvite = (siteId, text, replace, upgrade) => { invite = { site: siteId, text, replace, upgrade, until: Date.now() / 1000 + 600, known: D.links.filter(l => l.status !== 'revoked').map(l => l.id) }; panel = null; };
    const ACTIONS = {                    // each checks its form, sends, and returns what to say
      async join(b) {
        const address = val('address').replace(/\/+$/, ''), invitation = val('invitation'), mode = b.dataset.mode;
        need(ADDRESS.test(address), 'address', `Enter it like ${SAMPLE}, with a private IPv4 address and the port that dashboard uses.`); need(invitation, 'invitation', 'Enter the invitation.');
        const d = await call({ action: 'join', address, invitation, mode }); joined = { code: d.code, mode }; panel = pick = null; field('invitation').value = '';
      },
      async joinUpgrade(b) {
        const invitation = val('invitation'); need(invitation, 'invitation', 'Enter the invitation.');
        const d = await call({ action: 'join', mode: 'hybrid', upgrade: b.dataset.id, invitation }); joined = { code: d.code, mode: 'hybrid', upgrade: true }; panel = pick = null; field('invitation').value = '';
      },
      async mode(b) { await call({ action: 'mode', mode: b.dataset.mode }); pick = null; return `This Pi is now ${MODE[b.dataset.mode]}.`; },
      async unlink() { const had = D.links.some(l => l.status === 'active'); await call({ action: 'unlink' }); pick = joined = panel = null; return had ? 'Disconnected. This Pi is Standalone. Check that an alert channel is set up here.' : 'Canceled. This Pi is Standalone.'; },
      async key() { const d = await call({ action: 'key' }); save(downloadName(d.download_host, 'recovery-key', 'json'), d.key); keyStep = 1; return `Key file downloaded. Check it below within 10${NB}minutes.`; },
      async enable() {
        const f = field('keyfile').files[0]; need(f, 'keyfile', 'Choose the key file you saved.'); need(f.size && f.size <= 16000, 'keyfile', "This isn't a recovery key file."); need(on('keyack'), 'keyack', 'Confirm where you keep the file.');
        const key = await f.text();
        try { await call({ action: 'enable', key }); } catch (e) { keyStep = 0; field('keyack').checked = false; throw Error(`${e.message} Download a new key file and try again. Delete the earlier one.`); }   // a key can be checked once
        keyStep = 0; return 'The key file works. Backups are on.';
      },
      async backup(b) {
        const id = b.dataset.id, l = id && row(id); let d;
        try { d = await call(id ? { action: 'backup', id } : { action: 'backup' }); } catch (e) { throw e.status ? e : Error("The download didn't finish. Nothing was changed. Try again."); }
        if (typeof d.backup !== 'string' || !d.backup) throw Error("The download didn't finish. Nothing was changed. Try again.");   // a cut-off answer must not be saved as a backup
        save(downloadName(d.download_host, 'backup', 'pnut'), d.backup);
        return `${l ? `Encrypted backup downloaded, as received ${when(l.backup)}.` : 'New encrypted backup downloaded.'} Keep it apart from the key file: together they unlock your saved credentials.`;
      },
      async invite(b) { const d = await call({ action: 'invite', site: b.dataset.site }); newInvite(b.dataset.site, d.invitation); },
      async replace(b) { const l = row(b.dataset.id); need(on(`off-${l.id}`), `off-${l.id}`, 'Turn the old Pi off first.'); const d = await call({ action: 'invite', site: l.site, replace: l.id, offline: true }); newInvite(l.site, d.invitation, who(l)); },
      async inviteUpgrade(b) { const l = row(b.dataset.id), d = await call({ action: 'invite', site: l.site, upgrade: l.id }); newInvite(l.site, d.invitation, null, l.id); },
      async approve(b) {
        const kept = row(b.dataset.id);
        if (locked(kept)) {
          need(on(`ack-${kept.id}`), `ack-${kept.id}`, 'Compare the number on the Pi first.');
          await call({ action: 'approve', id: kept.id, mapping: Object.fromEntries(kept.units.map(u => [u.id, u.central])), feed: kept.feed || '', bench: !!kept.bench, code: kept.code });
          return kept.upgrade ? `Link upgraded for ${who(kept)}. This didn't arm protection.` : `Replacement accepted for ${who(kept)}.`;
        }
        const l = kept, mapping = {}, mine = new Set(), taken = used(l.site, l.id);
        for (const u of l.units) {
          const k = `map-${u.id}-${l.id}`, v = val(k); need(CENTRAL.test(v), k, 'Use 1 to 16 letters, digits or underscores.'); need(v.toUpperCase() !== 'ALL', k, 'ALL is reserved.');
          need(!mine.has(v.toUpperCase()), k, 'Two units here have the same ID.'); need(!taken.has(v.toUpperCase()) || v === u.central, k, 'This ID is already used at this location.'); mine.add(v.toUpperCase()); mapping[u.id] = v;
        }
        const more = prefs(l.id); need(on(`ack-${l.id}`), `ack-${l.id}`, 'Compare the number on the Pi first.');
        await call({ action: 'approve', id: l.id, mapping, ...more, code: l.code }); return `${who(l)} accepted. Earlier history is copied over the next minutes.`;
      },
      async preferences(b) { const id = b.dataset.id; await call({ action: 'preferences', id, ...prefs(id) }); panel = null; return 'Saved.'; },
      async revoke(b) { const l = row(b.dataset.id); if (!b.dataset.pending) need(on(`gone-${l.id}`), `gone-${l.id}`, 'Confirm this first.'); await call({ action: 'revoke', id: l.id }); panel = null; return b.dataset.pending ? 'Request rejected.' : `${who(l)} removed.`; },
      async schedule(b) {
        const at = k => Math.floor(new Date(field(k).value).getTime() / 1000), from = at('start'), until = at('until'), start = Math.max(from, Math.floor(Date.now() / 1000));   // the form was filled in a while ago, and only shows whole minutes
        need(from > 0, 'start', 'Enter a start time.'); need(until > start && until > Date.now() / 1000, 'until', 'Choose an end time after the start and after now.'); need(until - start <= DAY, 'until', 'Choose 24 hours or less.');
        await call({ action: 'schedule', site: b.dataset.site, start, until, test: on('test') }); panel = null; return 'Alerts will be held for that time. Shutdown isn\'t held.';
      },
      async unschedule(b) { await call({ action: 'unschedule', site: b.dataset.site }); return 'Alerts are no longer held.'; },
    };
    const clearErrors = () => { sayMail(''); host.querySelectorAll('[aria-invalid]').forEach(i => i.removeAttribute('aria-invalid')); host.querySelectorAll('.fl-err').forEach(x => x.remove()); host.querySelectorAll('.fl-msg').forEach(x => { x.className = 'fl-msg'; x.textContent = ''; }); };
    // One request at a time, so both places lock together. These are the ones on screen now
    const lock = on => { busy = on; for (const f of [host.querySelector('fieldset'), mail?.querySelector('fieldset')]) if (f) f.disabled = on; };
    async function includeAdmin(i) {
      const id = i.dataset.admin, enabled = i.checked, box = () => mail.querySelector('[data-admin]');
      const back = () => { if (document.activeElement === document.body || mail.contains(document.activeElement)) box()?.focus({ preventScroll: true }); };   // locking the form drops focus; don't take it from another card
      if (busy) { i.checked = !enabled; return; }
      clearErrors(); flash = ''; seen++; lock(true);
      try { await call({ action: 'include_admin', id, enabled }); }
      catch (x) { lock(false); if (box()) box().checked = !!row(id)?.recipient_sync?.include_admin; sayMail(x.message); back(); return watch(); }
      lock(false);
      const l = row(id), text = enabled ? "This Pi's own alert emails also go to you." : "This Pi's own alert emails no longer go to you as its admin.";
      if (l?.recipient_sync) l.recipient_sync.include_admin = enabled;
      drawMail(); sayMail(text, true); back(); await refresh(false, true);   // soft: keeps an open form and any chosen file in the other card
      onChange();
    }
    mail?.addEventListener('change', e => { if (e.target.dataset.admin) includeAdmin(e.target); });
    host.addEventListener('change', e => {
      if (e.target.name !== 'flMode') return;
      if (busy) { const r = host.querySelector(`[name=flMode][value="${pick || D.mode}"]`); if (r) r.checked = true; return; }
      pick = e.target.value === D.mode ? null : e.target.value; panel = null; flash = ''; draw(); host.querySelector('[name=flMode]:checked').focus();
    });
    host.addEventListener('click', async e => {
      const b = e.target.closest('button[data-act]'); if (!b || busy) return;
      const act = b.dataset.act; flash = ''; sayMail('');
      if (act === 'refresh') { b.disabled = true; b.textContent = 'Refreshing…'; await refresh(); if (b.isConnected) { b.disabled = false; b.textContent = 'Refresh'; } return; }
      if (act === 'open') { if (b.dataset.type === 'upgrade' || b.dataset.type === 'join') pick = null; panel = { type: b.dataset.type, id: b.dataset.id, site: b.dataset.site }; draw(); (host.querySelector('.fl-panel input') || host.querySelector('.fl-panel .primary'))?.focus(); return; }
      if (act === 'close' || act === 'undo') { panel = pick = null; return draw(); }
      if (act === 'forget') { invite = null; return draw(); }
      if (act === 'copy') { try { await navigator.clipboard.writeText(invite.text); b.textContent = 'Copied'; } catch (x) { b.textContent = 'Select and copy it'; } return; }
      const run = ACTIONS[act]; if (!run) return;
      clearErrors();
      const out = b.closest('.fl-panel, .fl-link, .fl-part')?.querySelector(':scope > .fl-msg') || host.querySelector('[data-main]') || host.querySelector('.fl-msg');
      const promise = run(b); seen++; lock(true);   // the form is read before it is locked
      const label = b.textContent;
      if (act === 'backup') {
        b.textContent = b.dataset.id ? 'Downloading…' : 'Making backup…';
        if (out) { out.className = 'fl-msg wait'; out.textContent = `${b.dataset.id ? 'Downloading the saved copy.' : "Making a new backup with this Pi's settings and history."} This can take a few minutes. Keep this page open.`; }
      }
      try { flash = await promise || ''; busy = false; await refresh(); lock(false); onChange(); }   // the old form stays locked until it is redrawn
      catch (x) {
        lock(false); watch(); if (act === 'backup') { b.textContent = label; if (out) out.className = 'fl-msg'; }
        const i = x.k && field(x.k);
        if (i) { const m = document.createElement('div'); m.className = 'fl-err'; m.id = 'flErr'; m.setAttribute('role', 'alert'); m.textContent = x.message; i.setAttribute('aria-invalid', 'true'); i.setAttribute('aria-describedby', m.id); (i.closest('.fl-ack') || i).after(m); i.focus(); }
        else if (act === 'enable') { draw(); const part = host.querySelector('#flKey')?.closest('.fl-part'); if (part) part.querySelector('.fl-msg').textContent = x.message; }
        else if (out) out.textContent = x.message;
      }
    });
    addEventListener('pagehide', () => { invite = joined = null; clearTimeout(timer); for (const k of ['invitation', 'keyfile']) if (field(k)) field(k).value = ''; });
    refresh();
    return { reload: () => refresh(false, true) };
  }
  return { mount };
})();
