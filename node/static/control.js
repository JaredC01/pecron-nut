// Dashboard AC power cycle and Turn on. Site operators and admins confirm with a number.
// A hard cycle past the shutdown groups is for site admins only. The dashboard signs the request to
// the Pi. DC is never touched.
(() => {
  const D = window.PNUT_DASH, UN = window.PNUT_UNITS;
  if (!D) return;
  const esc = s => String(s ?? '').replace(/[&<>"]/g, c => ({ '&': '&amp;', '<': '&lt;', '>': '&gt;', '"': '&quot;' }[c]));
  const post = (u, b) => fetch(u, { method: 'POST', headers: { 'Content-Type': 'application/json', 'X-PNUT': '1' }, body: JSON.stringify(b || {}) });
  const canAct = ['operator', 'admin'].includes(D.role);
  const css = `
  .acdlg { width: 460px; max-width: 94vw; }
  .acdlg h4 { margin: 0 0 12px; font-size: 17px; }
  .acdlg .field { display: flex; align-items: center; gap: 10px; margin: 10px 0; flex-wrap: wrap; }
  .acdlg .field > span:first-child, .acdlg .field > label { min-width: 70px; color: var(--ink-2); font-size: 13px; }
  .acdlg .seg { display: inline-flex; border: 1px solid var(--border); border-radius: 7px; overflow: hidden; }
  .acdlg .seg button { border: none; border-radius: 0; padding: 5px 12px; background: var(--surface-2); }
  .acdlg .seg button.sel { background: var(--accent); color: #fff; }
  .acdlg .warnbox, .acdlg .infobox { border-radius: 8px; padding: 9px 11px; font-size: 13px; margin: 8px 0; }
  .acdlg .warnbox { background: color-mix(in srgb, var(--critical) 14%, transparent); border: 1px solid color-mix(in srgb, var(--critical) 45%, transparent); }
  .acdlg .infobox { background: color-mix(in srgb, var(--accent) 12%, transparent); border: 1px solid color-mix(in srgb, var(--accent) 40%, transparent); }
  .acdlg .typein { width: 100%; box-sizing: border-box; font-size: 20px; text-align: center; letter-spacing: .15em; }
  .acdlg .btns { display: flex; justify-content: flex-end; gap: 8px; margin-top: 14px; }
  .acdlg .err { color: var(--critical); font-size: 13px; min-height: 1em; }
  .acdlg .toggle { display: flex; align-items: center; gap: 8px; margin: 6px 0 10px; cursor: pointer; }
  .acdlg ol { margin: 6px 0 0; padding-left: 18px; font-size: 13px; color: var(--ink-2); }
  .acbtns { margin-top: 10px; display: flex; gap: 8px; align-items: center; flex-wrap: wrap; }
  .acerr { color: var(--critical); font-size: 12.5px; margin-top: 6px; }
  .stg { display: grid; grid-template-columns: 120px 1fr auto; gap: 10px; align-items: center; padding: 8px 0; border-top: 1px solid var(--border); font-size: 13.5px; }
  .stg:first-of-type { border-top: none; }
  .stg .s2 { color: var(--ink-2); font-size: 12px; }
  .stg .chip { display: inline-block; padding: 1px 8px; border-radius: 10px; font-size: 12px; font-weight: 600; background: var(--warning); color: #1a1a1a; }
  .stg > span { min-width: 0; overflow-wrap: anywhere; }
  @media (max-width: 760px) {
    .acdlg { max-width: calc(100vw - 24px); }
    .acdlg .btns { flex-wrap: wrap; }
    .acdlg .btns button { flex: 1 1 auto; }
    .acdlg .seg { flex-wrap: wrap; }
    .stg { grid-template-columns: 84px minmax(0, 1fr); }
    .stg > :nth-child(3) { grid-column: 1 / -1; justify-self: end; }
    .stg > span:nth-child(3):empty { display: none; }
  }
  @media (pointer: coarse) { .acdlg .typein { min-height: 48px; } }`;
  const st = document.createElement('style'); st.textContent = css; document.head.appendChild(st);

  let S = null;
  const units = () => (UN && UN.list && UN.list.length) ? UN.list : [{ id: (S && S.unit && S.unit.id) || '1', name: S && S.unit && S.unit.name, paired_with: [] }];
  const unitById = id => units().find(u => u.id === id);
  // Monitoring-only installs say so explicitly; a missing field keeps every control. On a Pi that reports a
  // protection state the same flag only means "not right now" (a reading is missing), so it isn't used for that.
  const monitorOnly = s => !s?.protection && s?.capabilities?.manual_ac === false;
  const unavailable = s => !!s?.protection && (s.protection.manual === false || s.capabilities?.manual_ac === false);
  const practising = s => s?.protection ? s.protection.armed !== true : monitorOnly(s);
  // A Pi that reports a protection state takes one unit per action, and can turn AC off for good
  const managed = () => !!S?.protection;
  const label = u => u ? `${esc(u.id)}${u.name ? ' · ' + esc(u.name) : ''}` : '';
  function atReserve(s) {
    const p = s && s.plan; if (!p) return null;
    if (p.left_wh != null && p.left_wh <= p.cut_wh) return `${p.left_wh.toLocaleString()}\u00a0Wh left, at or below the ${p.cut_wh.toLocaleString()}\u00a0Wh reserve`;
    const c = s.battery && s.battery.cell_min;
    if (c && p.cut_cell_v && c / 1000 <= p.cut_cell_v) return `lowest cell ${(c / 1000).toFixed(3)}\u00a0V, at or below the ${p.cut_cell_v}\u00a0V reserve`;
    return null;
  }

  // ---- hosts bypass (user, 2026-12-16): a "Shutdown stages" card while on battery; Skip for admins only
  const isAdmin = D.role === 'admin';
  const wh = x => x == null ? '–' : Math.round(x).toLocaleString() + '\u00a0Wh';
  const hmIso = x => x ? x.slice(11, 16) : '–';
  const hdur = h => h == null || !isFinite(h) ? '–' : h < 1 ? `${Math.round(h * 60)}\u00a0min` : `${Math.floor(h)}\u00a0h ${Math.round(h % 1 * 60)}\u00a0min`;
  function stages(s) {
    const host = document.getElementById('acCard')?.closest('.card');
    if (!host) return;
    let el = document.getElementById('stgCard');
    const p = s.plan || {}, gs = p.groups || [], sd = s.shutdown || {};
    if (s.mode !== 'on_battery' || !gs.length) { if (el) el.remove(); return; }
    if (!el) { el = document.createElement('div'); el.className = 'card'; el.id = 'stgCard'; host.before(el); }
    const sk = sd.skip, active = sk && sk.active, told = sd.told || {};
    const mon = monitorOnly(s), prot = !!s.protection, noSkip = mon || prot;
    const dryStop = practising(s) && (prot || sd.armed?.nut !== true), dryAc = practising(s) && (prot || sd.armed?.ac !== true);
    const need = g => mon && g.shutdown_min == null ? '' : `${g.shutdown_min}\u00a0min to shut down`;
    const rows = gs.map((g, i) => {
      let mid = `at ${wh(g.wh)}`, btn = '';
      if (told[g.name]) mid = `<b>${told[g.name].armed !== true && dryStop ? 'Would be told to shut down' : 'Told to shut down'}</b> at ${hmIso(told[g.name].since)}${i === 0 && !active && !noSkip ? '<br><span class="s2">skipping no longer possible</span>' : ''}`;
      else if (i === 0 && active) {
        mid = `<span class="chip">Skipped</span> by ${esc(sk.by)} at ${hmIso(sk.at)}<br><span class="s2">now shut down with ${esc(gs[1].label || gs[1].name)} at ${wh(gs[1].wh)}</span>`;
        if (isAdmin && !noSkip) btn = '<button data-unskip="1">Cancel skip…</button>';
      } else if (i === 0) {
        const left = p.left_wh != null && p.full_cells_w ? (p.left_wh - g.wh) / p.full_cells_w : null;
        mid += left != null && left > 0 ? ` · in about ${hdur(left)}` : '';
        mid += `<br><span class="s2">${need(g)}${g.backup_cell_v ? `${need(g) ? ' · ' : ''}backup trigger lowest cell ${(+g.backup_cell_v).toFixed(2)}\u00a0V` : ''}</span>`;
        if (sk && !sk.active) mid += `<br><span class="s2">Skip used this outage (cancelled by ${esc(sk.cancelled_by)} at ${hmIso(sk.cancelled_at)})</span>`;
        else if (isAdmin && !noSkip && gs.length > 1) btn = '<button data-skip="1">Skip this outage…</button>';
      } else {
        mid += i === 1 && active ? ` · <b>${esc(gs[0].label || gs[0].name)} too</b>` : '';
        mid += `<br><span class="s2">${need(g)}</span>`;
      }
      return `<div class="stg"><b>${esc(g.label || g.name)}</b><span>${mid}</span>${btn || '<span></span>'}</div>`;
    }).join('') + `<div class="stg"><b>AC off</b><span>${dryAc ? 'practice point ' : ''}at ${wh(p.cut_wh)}${p.cut_cell_v && !(mon && s.capabilities.rs485 === false) ? ` or a cell at ${(+p.cut_cell_v).toFixed(2)}\u00a0V` : ''}</span><span></span></div>`
      + (prot && dryStop ? '<div class="muted" style="font-size:12.5px;margin-top:8px">Practice only: protection isn\'t armed, so an outage doesn\'t shut anything down or switch AC off.</div>'
        : mon ? `<div class="muted" style="font-size:12.5px;margin-top:8px">${dryStop && dryAc ? 'Monitoring only. These points are for practice: nothing is shut down or switched off.' : 'Monitoring only. Stages can\'t be skipped from here.'}</div>` : '');
    const html = `<h3><span>${dryStop ? 'Practice shutdown stages' : 'Shutdown stages'}</span> <small>on battery · ${wh(p.left_wh)} left</small></h3>${rows}`;
    if (el.innerHTML !== html && !el.querySelector('button:hover, button:focus')) el.innerHTML = html;
  }
  async function openSkip() {
    if (monitorOnly(S) || managed()) return;
    const p = S.plan || {}, gs = p.groups || [], a = gs[0], b = gs[1];
    const hostsH = (a.wh - b.wh) / (p.full_cells_w || 1), netH = (b.wh - p.cut_wh) / (p.net_cells_w || 1);
    const q = shell(`<h4>Skip the ${esc((a.label || a.name).toLowerCase())} shutdown for this outage${units().length > 1 ? ' · ' + esc(S.unit.id) : ''}?</h4>
      <div class="warnbox">${esc(a.label || a.name)} keep running past ${wh(a.wh)} and shut down <b>with ${esc(b.label || b.name)} at ${wh(b.wh)}</b> instead. They then use the ${wh(a.wh - b.wh)} between the two points (about ${hdur(hostsH)} at ${Math.round(p.full_cells_w).toLocaleString()}\u00a0W), so the network's planned time after them shrinks to <b>about ${hdur(netH)}</b> before the AC cut.</div>
      <p class="muted" style="font-size:12.5px">Only this outage, only once. You or another admin can cancel it; ${esc((a.label || a.name).toLowerCase())} then follow the normal schedule again.</p>
      <p>To confirm, type this number:</p>
      <div class="code" id="acCode">…</div>
      <input type="text" class="typein" id="acIn" inputmode="numeric" autocomplete="off" placeholder="Type the number">
      <p class="muted" style="font-size:12px">Logged as <b>${esc(D.user)}</b>, with push and email to the site's alert list.</p>
      <div class="err"></div>
      <div class="btns"><button type="button" id="acCancel">Cancel</button><button type="button" class="danger" id="acGo" disabled>Skip ${esc((a.label || a.name).toLowerCase())} shutdown</button></div>`);
    let code = null;
    const chk = () => { q('#acGo').disabled = !(code && q('#acIn').value.trim() === code); };
    dlg._code = c => { code = c; chk(); };
    q('#acIn').addEventListener('input', chk);
    q('#acCancel').onclick = () => dlg.close();
    q('#acGo').onclick = () => submit(q, { action: 'skip_hosts', units: [S.unit.id], code: q('#acIn').value.trim() }, q('#acGo'));
    try { code = await newCode('skip_hosts', [S.unit.id]); q('#acCode').textContent = code; } catch (e) { q('.err').textContent = e.message; }
    q('#acIn').focus();
  }
  function openUnskip() {
    if (monitorOnly(S) || managed()) return;
    const p = S.plan || {}, a = (p.groups || [])[0];
    if (!a) return;
    const below = p.left_wh != null && p.left_wh <= a.wh;
    const q = shell(`<h4>Cancel the skip?</h4>
      <div class="warnbox">${below ? `The battery is already <b>below the ${esc((a.label || a.name).toLowerCase())} point</b> (${wh(p.left_wh)} left, point ${wh(a.wh)}): ${esc((a.label || a.name).toLowerCase())} are told to shut down <b>at once</b>.`
        : `${esc(a.label || a.name)} go back to the normal schedule: shutdown at ${wh(a.wh)}.`}</div>
      <div class="err"></div>
      <div class="btns"><button type="button" id="acCancel">Keep skipping</button><button type="button" class="danger" id="acGo">${below ? `Cancel skip and shut ${esc((a.label || a.name).toLowerCase())} down` : 'Cancel skip'}</button></div>`);
    dlg._code = () => {};
    q('#acCancel').onclick = () => dlg.close();
    q('#acGo').onclick = () => submit(q, { action: 'cancel_skip', units: [S.unit.id] }, q('#acGo'));
  }
  document.addEventListener('click', e => {
    const b = e.target.closest('#stgCard button'); if (!b) return;
    if (b.dataset.skip) openSkip();
    if (b.dataset.unskip) openUnskip();
  });

  // Switch off but output measured: the state isn't known, so no manual action until the readings agree again.
  const clash = s => s?.switches?.ac_conflict === true;
  const CLASH = "Power actions aren't available while this unit's AC readings conflict.";
  const refuseClash = () => refuse('The AC switch reads off, but output is detected. Manual actions are available again when the readings agree.');
  // Why a power action can't be asked for right now, on units that report a protection state
  const WAITING = 'Waiting for the readings the Pi needs before it can switch AC.';
  const NO_POINTS = 'Shutdown points have to be set by an admin first.';
  const hasGroups = s => !!s?.plan?.groups?.length;
  function refuse(why) {
    const q = shell(`<h4>AC control isn't available</h4><div class="infobox">${esc(why)}</div><div class="btns"><button type="button" id="acCancel">Close</button></div>`);
    q('#acCancel').onclick = () => dlg.close();
  }
  async function clashing(ids) {         // looked up again at confirm: a partner unit, or a reading that changed since
    const st = await Promise.all(ids.map(async id => {
      if (!UN?.base) return id === S?.unit?.id ? S : null;
      try { return await (await fetch(UN.base(id) + '/status', { cache: 'no-store', signal: AbortSignal.timeout(8000) })).json(); } catch (e) { return id === S?.unit?.id ? S : null; }
    }));
    return ids.filter((id, i) => clash(st[i]));
  }

  // ---- the AC output card's controls (app.js draws the state above them)
  function card(s) {
    S = s;
    setTimeout(() => stages(s), 0);   // after app.js has put the AC card in place
    if (monitorOnly(s)) return `<div class="muted" style="font-size:12.5px;margin-top:8px">Monitoring only. AC power can't be switched from this dashboard.</div>`;
    if (!canAct) return `<div class="muted" style="font-size:12.5px;margin-top:8px">Controls are for operators and admins of this site.</div>`;
    const j = s.ac_job;
    if (j && !j.ended) return `<div class="muted" style="font-size:12.5px;margin-top:8px">A power action is running (see the banner above).</div>`;
    if (clash(s)) return `<div class="muted" style="font-size:12.5px;margin-top:8px">${CLASH}</div>`;
    const ac = s.switches && s.switches.ac;
    if (ac == null) return `<div class="acbtns"><button disabled>Power cycle…</button><span class="muted" style="font-size:12.5px">${s.links?.ble?.ok && s.dash?.reachable !== false ? 'switch reading unavailable' : 'waiting for a Bluetooth reading'}</span></div>`;
    if (unavailable(s)) return `<div class="acbtns"><button disabled>${ac === false ? 'Turn on…' : 'Power cycle…'}</button></div><div class="muted" style="font-size:12.5px;margin-top:6px">Unavailable for now. ${WAITING}</div>`;
    if (ac === false && s.grid?.present !== true) return `<div class="acbtns"><button disabled>Turn on…</button><span class="muted" style="font-size:12.5px">needs steady grid power</span></div>`;
    if (ac === false) return `<div class="acbtns"><button class="primary" data-acon="1">Turn on…</button></div>`;
    if (!isAdmin && !hasGroups(s)) return `<div class="acbtns"><button disabled>Power cycle…</button>${s.protection ? '<button disabled>Turn off…</button>' : ''}<span class="muted" style="font-size:12.5px">needs shutdown points, set by an admin</span></div>`;
    const r = atReserve(s);
    const off = !s.protection ? '' : r || !hasGroups(s) ? `<button disabled title="${r ? 'Not allowed at or below the reserve' : 'Needs shutdown points'}">Turn off…</button>` : '<button data-acoff="1">Turn off…</button>';
    if (r) return `<div class="acbtns"><button disabled title="Not allowed at or below the reserve">Power cycle…</button>${off}</div><div class="acerr">Not available: ${esc(r)}.</div>`;
    return `<div class="acbtns"><button data-accycle="1">Power cycle…</button>${off}${s.protection && !hasGroups(s) ? '<span class="muted" style="font-size:12.5px">Turn off needs shutdown points</span>' : ''}</div>`;
  }

  // ---- dialogs
  let dlg = null;
  function shell(html) {
    if (dlg) dlg.remove();
    dlg = document.createElement('dialog'); dlg.className = 'acdlg'; dlg.innerHTML = html;
    document.body.appendChild(dlg);
    const current = dlg;
    current.addEventListener('close', () => { current.remove(); if (dlg === current) dlg = null; });
    current.showModal();
    return sel => current.querySelector(sel);
  }
  // The number only confirms the action and units it was asked for
  async function newCode(action, ids) {
    const r = await post(`/api/sites/${encodeURIComponent(D.site)}/ac/code`, { action, units: ids });
    const j = await r.json().catch(() => ({}));
    if (!r.ok) throw new Error(j.error || 'Failed.');
    return j.code;
  }
  async function submit(q, body, btn) {
    const current = btn.closest('dialog');
    if (!current?.open || current !== dlg) return;
    btn.disabled = true; q('.err').textContent = '';
    if (['cycle', 'on', 'off'].includes(body.action)) {
      // Any edit, cancellation or replacement invalidates the in-flight check.
      const attempt = current._check = {};
      const invalidate = e => {
        if (current._check === attempt && (e.type === 'input' || e.target.closest('[data-u],[data-m]'))) current._check = null;
      };
      current.addEventListener('input', invalidate);
      current.addEventListener('click', invalidate);
      const bad = await clashing(body.units);
      current.removeEventListener('input', invalidate);
      current.removeEventListener('click', invalidate);
      if (!current.open || current !== dlg || current._check !== attempt) return;
      if (bad.length) { q('.err').textContent = `Nothing was sent. The AC readings conflict on ${bad.map(id => unitById(id)?.short_code || unitById(id)?.name || id).join(' and ')}.`; btn.disabled = false; return; }
    }
    const r = await post(`/api/sites/${encodeURIComponent(D.site)}/ac`, body);
    const j = await r.json().catch(() => ({}));
    if (!current.open || current !== dlg) return;
    if (!r.ok) {   // the number is used up either way: show a new one
      q('.err').textContent = j.error || 'Failed.';
      try { const c = await newCode(body.action, body.units); q('#acCode').textContent = c; q('#acIn').value = ''; q('#acIn').dispatchEvent(new Event('input')); dlg._code(c); } catch (e) { }
      return;
    }
    dlg.close();
    // the dashboard reads the Pi every 5 s: look again shortly so the banner shows up quickly
    if (window.PNUT_ALERTS) [0, 2500, 6000].forEach(ms => setTimeout(() => window.PNUT_ALERTS.refresh(true), ms));
    if (typeof window.pollStatus === 'function') [200, 3000].forEach(ms => setTimeout(window.pollStatus, ms));
  }

  async function openCycle() {
    if (!canAct || monitorOnly(S)) return;
    if (clash(S)) return refuseClash();
    if (unavailable(S)) return refuse(WAITING);
    if (!isAdmin && !hasGroups(S)) return refuse(NO_POINTS);
    const shown = (S && S.unit && S.unit.id) || units()[0].id;
    const me = unitById(shown) || units()[0];
    const multi = units().length > 1;
    const mates = managed() ? [] : me.paired_with || [];
    const pairOn = mates.filter(id => unitById(id) && unitById(id).node === me.node);
    const pairOff = mates.filter(id => !pairOn.includes(id));
    const groups = (S.plan && S.plan.groups) || [];
    const waitMin = groups.length ? Math.max(...groups.map(g => g.shutdown_min || 0)) + 1 : 0;
    const q = shell(`<h4>Power cycle ${esc(window.PNUT_SITE_NAME || S.site.name)}?</h4>
      ${pairOn.length ? `<label class="toggle"><input type="checkbox" id="acBoth" checked><span><b>Both units together</b> (${[me.id, ...pairOn].map(esc).join(' and ')})</span></label>` : ''}
      ${multi ? `<div class="field" id="acPick"${pairOn.length ? ' style="display:none"' : ''}><span>Unit</span><span class="seg" id="acUnit">${units().map(u => `<button type="button" data-u="${esc(u.id)}" class="${u.id === me.id ? 'sel' : ''}">${label(u)}</button>`).join('')}</span></div>` : ''}
      ${pairOff.length ? `<div class="muted" style="font-size:12.5px">${pairOff.map(esc).join(', ')} ${pairOff.length > 1 ? 'are' : 'is'} on another Pi, so each unit is cycled on its own.</div>` : ''}
      ${groups.length ? `<div class="field"><span>Mode</span>${isAdmin ? '<span class="seg" id="acMode"><button type="button" class="sel" data-m="graceful">Graceful</button><button type="button" data-m="hard">Hard</button></span>' : '<b>Graceful</b><span class="muted">Only site admins can skip the shutdown.</span>'}</div>` : ''}
      <div id="acHard" class="warnbox"></div>
      <div id="acGrace" class="infobox" style="display:none"><b>Graceful:</b> even with automation disarmed, every NUT stage (${groups.map(g => esc(g.label || g.name)).join(', ')}) is told to shut down now. The Pi waits the longest shutdown time plus 60\u00a0s (<b>${waitMin}\u00a0min</b>), with a countdown and a "Cycle now" button, then cycles the AC. There's no cancel once the stages were told.</div>
      <div class="field"><label for="acOff">Off time</label><input type="number" id="acOff" value="15" min="15" max="300" step="1" style="width:90px"><span class="muted">seconds (15 to 300)</span></div>
      <ol id="acSteps"></ol>
      <p>To confirm, type this number:</p>
      <div class="code" id="acCode">…</div>
      <input type="text" class="typein" id="acIn" inputmode="numeric" autocomplete="off" placeholder="Type the number">
      <p class="muted" style="font-size:12px">Logged as <b>${esc(D.user)}</b> in the audit log. Push and email go out only if something goes wrong. The Pi reads the switch back after each step.</p>
      <div class="err"></div>
      <div class="btns"><button type="button" id="acCancel">Cancel</button><button type="button" class="danger" id="acGo" disabled>Power cycle</button></div>`);
    let mode = groups.length ? 'graceful' : 'hard', pick = me.id, code = null, asked = 0;
    async function number() {            // again whenever the chosen units change
      const mine = ++asked; code = null; q('#acCode').textContent = '…'; q('#acIn').value = ''; q('.err').textContent = ''; upd();
      try { const c = await newCode('cycle', chosen()); if (mine === asked) { code = c; q('#acCode').textContent = c; upd(); } }
      catch (e) { if (mine === asked) q('.err').textContent = e.message; }
    }
    dlg._code = c => { code = c; upd(); };
    const both = () => !!(q('#acBoth') && q('#acBoth').checked);
    const chosen = () => both() ? [me.id, ...pairOn] : [pick];
    function upd() {
      const us = chosen(), two = us.length > 1;
      q('#acHard').style.display = mode === 'hard' ? '' : 'none';
      q('#acGrace').style.display = mode === 'graceful' ? '' : 'none';
      q('#acHard').innerHTML = `<b>Hard:</b> AC output goes off at once for <b>everything</b> on ${two ? '<b>both</b> units, so gear with two power supplies loses both' : us.map(esc).join('') + (groups.length ? '. Hosts are <b>not</b> shut down first' : '')}. This switches real power even when automation is disarmed. Restart depends on the reserve check.`;
      q('#acSteps').innerHTML = two ? `<li>Connect to both units first. If either fails, nothing is cut.</li><li>AC off on both, one right after the other.</li><li>Wait the off time.</li><li>AC on on both, read back, retried until both confirm.</li>` : '';
      const off = +q('#acOff').value;
      q('#acGo').textContent = two ? 'Power cycle both' : 'Power cycle';
      q('#acGo').disabled = !(code && q('#acIn').value.trim() === code && Number.isInteger(off) && off >= 15 && off <= 300);
    }
    q('#acMode')?.addEventListener('click', e => { const b = e.target.closest('button'); if (!b) return; mode = b.dataset.m; q('#acMode').querySelectorAll('button').forEach(x => x.classList.toggle('sel', x === b)); upd(); });
    q('#acUnit')?.addEventListener('click', e => { const b = e.target.closest('button'); if (!b) return; pick = b.dataset.u; q('#acUnit').querySelectorAll('button').forEach(x => x.classList.toggle('sel', x === b)); number(); });
    q('#acBoth')?.addEventListener('change', () => { q('#acPick').style.display = both() ? 'none' : ''; number(); });
    q('#acOff').addEventListener('input', upd); q('#acIn').addEventListener('input', upd);
    q('#acCancel').onclick = () => dlg.close();
    q('#acGo').onclick = () => submit(q, { action: 'cycle', units: chosen(), mode, off_s: +q('#acOff').value, code: q('#acIn').value.trim() }, q('#acGo'));
    upd();
    await number();
    q('#acIn').focus();
  }

  // Sustained off, after the shutdown groups. No timer turns it back on.
  async function openOff() {
    if (!canAct || !managed()) return;
    if (clash(S)) return refuseClash();
    if (unavailable(S)) return refuse(WAITING);
    if (!hasGroups(S)) return refuse(NO_POINTS);
    const low = atReserve(S);
    if (low) return refuse(`AC can't be turned off from here: ${low}.`);
    const me = S.unit?.id || units()[0].id, groups = S.plan.groups, wait = Math.max(...groups.map(g => g.shutdown_min || 0)) + 1;
    const q = shell(`<h4>Turn AC output off at ${esc(window.PNUT_SITE_NAME || S.site.name)}${units().length > 1 ? ' · ' + esc(me) : ''}?</h4>
      <div class="warnbox"><b>AC goes off and stays off until someone turns it on.</b> It doesn't come back by itself, even after an outage.</div>
      <div class="infobox">${groups.map(g => esc(g.label || g.name)).join(' and ')} ${groups.length > 1 ? 'are' : 'is'} told to shut down first. The Pi waits about <b>${wait}\u00a0min</b>, then turns AC off. You can't cancel once they've been told.</div>
      <p style="font-size:13px">If this dashboard or your network runs on this unit, you'll lose access too. You would then have to turn AC on at the unit itself.</p>
      <label class="toggle"><input type="checkbox" id="acSure"><span>Everything on this AC output can lose power.</span></label>
      <p>To confirm, type this number:</p>
      <div class="code" id="acCode">…</div>
      <input type="text" class="typein" id="acIn" inputmode="numeric" autocomplete="off" placeholder="Type the number" aria-label="Confirmation number">
      <p class="muted" style="font-size:12px">Logged as <b>${esc(D.user)}</b>. The Pi reads the switch back to confirm.</p>
      <div class="err"></div>
      <div class="btns"><button type="button" id="acCancel">Cancel</button><button type="button" class="danger" id="acGo" disabled>Turn off</button></div>`);
    let code = null;
    const chk = () => { q('#acGo').disabled = !(code && q('#acSure').checked && q('#acIn').value.trim() === code); };
    dlg._code = c => { code = c; chk(); };
    q('#acIn').addEventListener('input', chk); q('#acSure').addEventListener('change', chk);
    q('#acCancel').onclick = () => dlg.close();
    q('#acGo').onclick = () => submit(q, { action: 'off', units: [me], confirmed: true, code: q('#acIn').value.trim() }, q('#acGo'));
    try { code = await newCode('off', [me]); q('#acCode').textContent = code; } catch (e) { q('.err').textContent = e.message; }
    q('#acIn').focus();
  }

  async function openOn(list) {
    const ids = list && list.length ? list : [(S && S.unit && S.unit.id) || units()[0].id];
    if (monitorOnly(S) && (!S.unit?.id || ids.includes(S.unit.id))) return;
    if (clash(S) && (!S.unit?.id || ids.includes(S.unit.id))) return refuseClash();
    if (unavailable(S) && (!S.unit?.id || ids.includes(S.unit.id))) return refuse(WAITING);
    const q = shell(`<h4>Turn AC output on at ${esc(window.PNUT_SITE_NAME || (S && S.site.name) || D.site)}${units().length > 1 ? ' · ' + ids.map(esc).join(' + ') : ''}?</h4>
      <div class="infobox">This switches real power even when automation is disarmed. Everything plugged into ${ids.length > 1 ? 'these units\'' : 'this unit\'s'} AC output gets power again. The Pi refuses if grid power isn't steady.</div>
      <p>To confirm, type this number:</p>
      <div class="code" id="acCode">…</div>
      <input type="text" class="typein" id="acIn" inputmode="numeric" autocomplete="off" placeholder="Type the number">
      <p class="muted" style="font-size:12px">Logged as <b>${esc(D.user)}</b>. The Pi reads the switch back to confirm.</p>
      <div class="err"></div>
      <div class="btns"><button type="button" id="acCancel">Cancel</button><button type="button" class="primary" id="acGo" disabled>Turn on</button></div>`);
    let code = null;
    const chk = () => { q('#acGo').disabled = !(code && q('#acIn').value.trim() === code); };
    dlg._code = c => { code = c; chk(); };
    q('#acIn').addEventListener('input', chk);
    q('#acCancel').onclick = () => dlg.close();
    q('#acGo').onclick = () => submit(q, { action: 'on', units: ids, code: q('#acIn').value.trim() }, q('#acGo'));
    try { code = await newCode('on', ids); q('#acCode').textContent = code; } catch (e) { q('.err').textContent = e.message; }
    q('#acIn').focus();
  }

  document.addEventListener('click', e => {
    const b = e.target.closest('#acCard button'); if (!b || b.disabled) return;
    if (b.dataset.accycle) openCycle();
    if (b.dataset.acon) openOn();
    if (b.dataset.acoff) openOff();
  });
  window.PNUT_AC = { site: D.site, card, openOn, openCycle, openOff };
  // "Try again…" from a banner on another site's page lands here with ?turnon=<units>
  const t = new URLSearchParams(location.search).get('turnon');
  if (t && canAct) {
    history.replaceState(null, '', location.pathname + location.search.replace(/[?&]turnon=[^&]*/, '').replace(/^&/, '?'));
    const wait = setInterval(() => { if (S) { clearInterval(wait); openOn(t.split(',')); } }, 300);
  }
  // "Power cycle…" from an AC-cycle-failed banner (preview B) lands here with ?cycle=1
  if (new URLSearchParams(location.search).get('cycle') && canAct) {
    history.replaceState(null, '', location.pathname + location.search.replace(/[?&]cycle=[^&]*/, '').replace(/^&/, '?'));
    const wait = setInterval(() => { if (S) { clearInterval(wait); openCycle(); } }, 300);
  }
})();
