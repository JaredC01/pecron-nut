// Notification settings, shared by the Admin page and first-run setup.
//   const n = PNUT_NOTIFY.mount(host, { setup, onChange })
//   n.data     last answer from /api/notifications (null until it loads)
//   n.pending  '' or why leaving now would lose something
//   n.reload() reads the saved settings again; open forms keep what was typed
//   n.clear()  empties every secret field
//   n.recipients  an empty place under Email, for the address list fleet.js draws on a Hybrid Pi (null in setup)
// Secrets are write-only: the server never returns them, and each save attempt empties the fields.
window.PNUT_NOTIFY = (() => {
  const URL_ = '/api/notifications';
  const esc = s => String(s ?? '').replace(/[&<>"]/g, c => ({ '&': '&amp;', '<': '&lt;', '>': '&gt;', '"': '&quot;' }[c]));
  const EMAIL = /^[^\s@]+@[^\s@]+\.[^\s@]+$/, GUID = /^[0-9a-f]{8}(-[0-9a-f]{4}){3}-[0-9a-f]{12}$/i, KEY = /^[A-Za-z0-9]{30}$/;
  const NAME = { email: 'Email', pushover: 'Pushover', webhook: 'Webhook' };
  const LOWER = { email: 'email', pushover: 'Pushover', webhook: 'webhook', links: 'dashboard link' };   // mid-sentence
  const PROVIDER = { graph: 'Microsoft Graph', smtp: 'SMTP' };
  const SECRETS = { email: ['secret'], pushover: ['token', 'group'], webhook: ['url'], links: [] };   // every form on the card; links has nothing secret
  const BOUND = { graph: ['tenant_id', 'client_id'], smtp: ['host', 'port', 'tls', 'username'] };   // a saved secret only stays valid while these do
  // The origin of an HTTPS address (server name, optional port), or '' if it is anything else
  const origin = t => { try { const u = new URL(t); return /^https:\/\/[^\s\/?#@\\]+\/?$/i.test(t) && u.port !== '0' ? u.origin : ''; } catch (x) { return ''; } };
  const when = t => new Date(t * 1000).toLocaleString([], { year: 'numeric', month: 'short', day: 'numeric', hour: '2-digit', minute: '2-digit', hour12: false });

  const css = `
  .pn { --pn-bad: #ff7b7b; border: 0; margin: 0; padding: 0; min-width: 0; font-size: 14px; }
  @media (prefers-color-scheme: light) { :root:where(:not([data-theme="dark"])) .pn { --pn-bad: #b3191b; } }
  :root[data-theme="light"] .pn { --pn-bad: #b3191b; }
  .pn [hidden] { display: none !important; }
  .pn-cover { border-left: 4px solid var(--good); background: var(--surface-2); border-radius: 4px; padding: 8px 12px; }
  .pn-cover.warn { border-color: var(--warning); }
  .pn-cover b { display: block; }
  .pn-about { color: var(--ink-2); font-size: 13px; margin: 10px 0 14px; max-width: 76ch; }
  .pn-ch { border-top: 1px solid var(--grid); padding: 12px 0; }
  .pn-ch:last-of-type { padding-bottom: 0; }
  .pn-head { display: flex; flex-wrap: wrap; align-items: center; gap: 8px 10px; min-height: 34px; }
  .pn-head h4 { margin: 0; font-size: 15px; }
  .pn-pill { padding: 1px 9px; border-radius: 999px; font-size: 12px; font-weight: 600; border: 1px solid var(--border); color: var(--ink-2); white-space: nowrap; }
  .pn-pill.on { border-color: var(--good); color: var(--good-text); }
  .pn-pill.bad { border-color: var(--pn-bad); color: var(--pn-bad); }
  .pn-acts { display: flex; gap: 8px; margin-left: auto; }
  .pn-line { color: var(--ink-2); font-size: 13px; overflow-wrap: anywhere; margin-top: 2px; }
  .pn-line[data-p=what]::first-letter { text-transform: uppercase; }
  .pn-line.warn { color: var(--ink); border-left: 3px solid var(--warning); padding-left: 8px; margin-top: 8px; }
  .pn-bad { color: var(--pn-bad); } .pn-ok { color: var(--good-text); }
  .pn-msg { font-size: 13px; overflow-wrap: anywhere; } .pn-msg:not(:empty) { margin-top: 8px; }
  .pn-to { display: flex; flex-wrap: wrap; gap: 6px 8px; align-items: center; margin-top: 10px; }
  .pn-to label { font-size: 13px; font-weight: 600; }
  .pn-to input { flex: 0 1 280px; min-width: 0; padding: 6px 10px; }
  .pn-to .pn-err { flex-basis: 100%; margin: 0; }
  .pn-form { margin-top: 12px; padding: 14px; background: color-mix(in srgb, var(--surface-2) 45%, transparent); border: 1px solid var(--border); border-radius: 8px; }
  .pn-grid { display: grid; grid-template-columns: repeat(2, minmax(0, 1fr)); gap: 14px 16px; }
  .pn-wide { grid-column: 1 / -1; }
  .pn-f { min-width: 0; }
  .pn-f > label { display: block; font-weight: 600; margin-bottom: 4px; }
  .pn-f > label small { font-weight: 400; color: var(--ink-2); font-size: 12px; }
  .pn-f input:not([type=checkbox]), .pn-f select { width: 100%; padding: 8px 10px; }
  .pn-f label.pn-check { display: flex; gap: 10px; align-items: center; margin: 0; }
  .pn-f input[type=checkbox] { margin: 0; flex: none; accent-color: var(--accent); }
  .pn-with { display: flex; gap: 6px; } .pn-with input { flex: 1; min-width: 0; }
  .pn-hint { font-size: 12px; color: var(--ink-2); margin-top: 4px; } .pn-hint:empty { display: none; }
  .pn-err { font-size: 13px; color: var(--pn-bad); margin-top: 4px; } .pn-err:empty { display: none; }
  .pn [aria-invalid=true] { border-color: var(--pn-bad); }
  .pn :is(input, select, button):focus-visible { outline: 2px solid var(--accent); outline-offset: 2px; }
  .pn-head h4 small { font-weight: 400; font-size: 12px; color: var(--ink-2); }
  .pn-url { font-weight: 600; font-size: 14px; color: var(--ink); overflow-wrap: anywhere; margin-top: 4px; }
  .pn-opts { display: grid; gap: 8px; }
  .pn-opt { display: flex; gap: 10px; align-items: flex-start; border: 1px solid var(--border); border-radius: 8px; padding: 10px 12px; cursor: pointer; background: var(--surface); }
  .pn-opt:has(:checked) { border-color: var(--accent); }
  .pn-opt input { margin: 3px 0 0; padding: 0; flex: none; accent-color: var(--accent); }
  .pn-opt span { min-width: 0; font-weight: 600; } .pn-opt small { display: block; font-weight: 400; font-size: 12px; color: var(--ink-2); overflow-wrap: anywhere; }
  .pn-custom { margin-top: 14px; }
  .pn-btns { display: flex; flex-wrap: wrap; gap: 8px; margin-top: 14px; }
  @media (max-width: 620px) {
    .pn-grid { grid-template-columns: minmax(0, 1fr); }
    .pn-form { padding: 12px; }
    .pn-custom .pn-with { flex-wrap: wrap; } .pn-custom .pn-with > * { flex: 1 1 100%; }
    .pn-to input { flex: 1 1 180px; } .pn-to label { flex-basis: 100%; }
  }
  @media (pointer: coarse) { .pn button { min-height: 40px; } }`;

  // ---- form markup
  const field = (ch, k, label, o = {}) => {
    const id = `pn-${ch}-${k}`, attrs = `id="${id}" name="${k}" aria-describedby="${id}-h ${id}-e" autocapitalize="off" spellcheck="false" autocomplete="${o.secret ? 'new-password' : 'off'}" ${o.attrs || ''}`;
    const input = o.options ? `<select ${attrs}>${o.options.map(([v, t]) => `<option value="${v}">${t}</option>`).join('')}</select>`
      : `<input type="${o.secret ? 'password' : o.type || 'text'}" ${attrs}>`;
    return `<div class="pn-f${o.wide ? ' pn-wide' : ''}"${o.only ? ` data-only="${o.only}"` : ''}><label for="${id}">${label}${o.opt ? ' <small>optional</small>' : ''}</label>` +
      (o.secret ? `<div class="pn-with">${input}<button type="button" data-show="${id}" aria-label="Show ${label.toLowerCase()}" aria-pressed="false">Show</button></div>` : input) +
      `<div class="pn-hint" id="${id}-h">${o.hint || ''}</div><div class="pn-err" id="${id}-e"></div></div>`;
  };
  const onBox = (ch, text) => `<div class="pn-f pn-wide"><label class="pn-check"><input type="checkbox" name="enabled" id="pn-${ch}-enabled"> ${text}</label></div>`;
  const FORM = {
    email: () => field('email', 'provider', 'Send email with', { wide: true, options: [['off', 'Off'], ['graph', 'Microsoft Graph'], ['smtp', 'SMTP server']] }) +
      `<div class="pn-wide pn-hint" style="margin:0" data-only="graph">The app must already be registered in Microsoft Entra and allowed to send mail as the sender address. Copy its details here.</div>` +
      field('email', 'tenant_id', 'Directory (tenant) ID', { only: 'graph' }) + field('email', 'client_id', 'Application (client) ID', { only: 'graph' }) +
      field('email', 'host', 'Mail server', { only: 'smtp', attrs: 'placeholder="smtp.example.invalid"' }) +
      field('email', 'tls', 'Encryption', { only: 'smtp', options: [['starttls', 'STARTTLS'], ['implicit', 'TLS from the start']] }) +
      field('email', 'port', 'Port', { only: 'smtp', attrs: 'inputmode="numeric"', hint: 'Usually 587 for STARTTLS or 465 for TLS from the start.' }) +
      field('email', 'sender', 'Sender address', { only: 'graph smtp', type: 'email', attrs: 'placeholder="alerts@example.invalid"' }) +
      field('email', 'username', 'Username', { only: 'smtp', opt: true, hint: "Leave blank if the server doesn't need a sign-in." }) +
      field('email', 'secret', 'Client secret', { only: 'graph smtp', secret: true }) +
      field('email', 'secret_expires', 'Secret expires', { only: 'graph', opt: true, type: 'date' }),
    pushover: () => onBox('pushover', 'Send alerts with Pushover') +
      field('pushover', 'token', 'Application API token', { secret: true }) + field('pushover', 'group', 'Delivery group key', { secret: true }) +
      `<div class="pn-wide pn-hint" style="margin:0">Create both at pushover.net. Everyone in the delivery group gets the alerts. To replace either one, enter both.</div>`,
    webhook: () => onBox('webhook', 'Send alerts to a webhook') +
      field('webhook', 'url', 'Webhook address', { wide: true, secret: true, hint: '' }),
  };
  const section = (ch, setup) => `<section class="pn-ch" data-ch="${ch}" aria-label="${NAME[ch]}">
    <div class="pn-head"><h4>${NAME[ch]}</h4><span class="pn-pill"></span><div class="pn-acts">${ch === 'email' ? '' : '<button type="button" data-a="test">Send test</button>'}<button type="button" data-a="edit" aria-expanded="false"></button></div></div>
    <div class="pn-line" data-p="what"></div><div class="pn-line pn-bad" data-p="error"></div><div class="pn-line" data-p="expiry"></div>
    ${ch !== 'email' ? '' : `<div data-p="who"></div><form class="pn-to" novalidate autocomplete="off" hidden><label for="pn-to">${setup ? 'Your email for alerts' : 'Send a test to'}</label>
      <input id="pn-to" type="email" autocomplete="email" autocapitalize="off" spellcheck="false" aria-describedby="pn-to-e">
      ${setup ? '<button>Save address</button><button type="button" data-a="test">Send test</button>' : '<button data-a="test">Send test</button>'}<div class="pn-err" id="pn-to-e"></div></form>`}
    <form class="pn-form" novalidate autocomplete="off" hidden><div class="pn-grid">${FORM[ch]()}</div>
      <div class="pn-msg pn-bad" data-p="formError" role="alert"></div>
      <div class="pn-btns"><button class="primary">Save ${LOWER[ch]} settings</button><button type="button" data-a="cancel">Cancel</button></div></form>
    <div class="pn-msg" data-p="msg" role="status"></div>${ch === 'email' && !setup ? '<div data-p="recipients"></div>' : ''}</section>`;

  const option = (v, title) => `<label class="pn-opt"><input type="radio" name="mode" value="${v}" id="pn-links-${v}"${v === 'off' ? '' : ` aria-describedby="pn-links-${v}-h"`}><span>${title}${v === 'off' ? '' : `<small id="pn-links-${v}-h"></small>`}</span></label>`;
  const LINKS = `<section class="pn-ch" data-ch="links" aria-labelledby="pn-links-t" hidden>
    <div class="pn-head"><h4 id="pn-links-t">Dashboard link <small>optional</small></h4><span class="pn-pill"></span><div class="pn-acts"><button type="button" data-a="edit" aria-expanded="false">Change</button></div></div>
    <div class="pn-url" data-p="url"></div><div class="pn-line" data-p="how"></div><div class="pn-line" data-p="access"></div>
    <form class="pn-form" novalidate autocomplete="off" hidden>
      <div class="pn-opts" role="radiogroup" aria-labelledby="pn-links-t">${option('auto', 'Automatic')}${option('custom', 'Custom address')}${option('off', 'No link')}</div>
      <div class="pn-f pn-custom"><label for="pn-links-url">Dashboard address</label>
        <div class="pn-with"><input type="url" id="pn-links-url" name="url" inputmode="url" placeholder="https://dashboard.example.invalid" aria-describedby="pn-links-url-e pn-links-url-h" autocapitalize="off" spellcheck="false" autocomplete="off"><button type="button" data-a="here">Use this address</button></div>
        <div class="pn-err" id="pn-links-url-e"></div><div class="pn-hint" id="pn-links-url-h" role="status"></div></div>
      <div class="pn-msg pn-bad" data-p="formError" role="alert"></div>
      <div class="pn-btns"><button class="primary">Save dashboard link</button><button type="button" data-a="cancel">Cancel</button></div></form>
    <div class="pn-msg" data-p="msg" role="status"></div></section>`;

  function mount(host, { setup = false, onChange = () => {} } = {}) {
    if (!document.getElementById('pnStyle')) { const s = document.createElement('style'); s.id = 'pnStyle'; s.textContent = css; document.head.append(s); }
    let data = null, busy = false;
    const snap = {};                               // each open form as it was filled in, to spot unsaved edits
    host.innerHTML = `<fieldset class="pn"><div data-p="load" role="status">Loading alert settings…</div><div data-p="body" hidden>
      <div class="pn-cover" role="status"></div><div class="pn-about"></div>${['email', 'pushover', 'webhook'].map(ch => section(ch, setup)).join('')}
      <div class="pn-about" style="margin:0 0 14px">“Accepted” means the service took the message. Check that a test really arrives.</div>${LINKS}</div></fieldset>`;
    const root = host.firstElementChild, q = (s, r = root) => r.querySelector(s);
    const sec = ch => q(`[data-ch=${ch}]`), form = ch => q('.pn-form', sec(ch)), inp = (ch, k) => form(ch).elements[k];
    const part = (ch, p) => q(`[data-p=${p}]`, sec(ch));
    const toForm = q('.pn-to'), to = q('#pn-to');
    host.addEventListener('input', e => e.stopPropagation());   // the setup page watches its own fields; these aren't among them

    const values = ch => JSON.stringify([...form(ch).elements].filter(e => e.name).map(e => e.type === 'checkbox' || e.type === 'radio' ? e.checked : e.value));
    const dirty = ch => !form(ch).hidden && values(ch) !== snap[ch];
    const isOn = ch => ch === 'email' ? data.email.provider !== 'off' : data[ch].enabled;
    function fail(input, text) { input.setAttribute('aria-invalid', 'true'); q(`#${input.id}-e`).textContent = text; }
    function unfail(input) { if (!input.id) return; input.removeAttribute('aria-invalid'); const e = q(`#${input.id}-e`); if (e) e.textContent = ''; }
    function say(ch, text, ok) { const m = part(ch, 'msg'); m.className = `pn-msg ${ok ? 'pn-ok' : 'pn-bad'}`; m.textContent = text; }
    function wipe(ch) {
      for (const k of SECRETS[ch]) { inp(ch, k).value = ''; reveal(inp(ch, k), false); }
    }
    function reveal(input, on) {
      const b = q(`[data-show="${input.id}"]`); input.type = on ? 'text' : 'password';
      b.textContent = on ? 'Hide' : 'Show'; b.setAttribute('aria-pressed', on);
    }

    // ---- what is saved
    function paint() {
      const e = data.email, live = [];
      const n = data.recipients, people = `${n} address${n === 1 ? '' : 'es'}`;
      if (e.provider !== 'off' && e.configured && n) live.push(['email', `email (${people})`, e]);
      for (const ch of ['pushover', 'webhook']) if (data[ch].enabled && data[ch].configured) live.push([ch, ch === 'webhook' ? 'webhook' : 'Pushover', data[ch]]);
      const cover = q('.pn-cover'), where = data.standalone ? 'on this Pi’s web page' : 'on this dashboard';
      const allBad = live.length && live.every(x => x[2].error);
      cover.classList.toggle('warn', !live.length || !!allBad);
      cover.innerHTML = !live.length ? `<b>Alerts only show ${where}</b>${e.provider !== 'off' && e.configured ? 'Email is on, but no address is set to get it.' : 'No outside channel is on.'} If nobody has the page open, nobody will know.`
        : allBad ? '<b>Alerts may not be reaching anyone</b>The last send failed on every channel that’s on.'
        : `<b>Alerts go out by ${live.map(x => x[1]).join(live.length > 2 ? ', ' : ' and ').replace(/, ([^,]*)$/, ' and $1')}</b>They also show ${where}.`;
      q('.pn-about').textContent = data.standalone
        ? 'This Pi sends its own alerts over its own internet connection. If the Pi or that connection is down, it can’t send anything, not even a warning about itself. Only something outside the Pi can watch for that.'
        : 'This dashboard sends the alerts itself. A Pi can’t report its own total outage, so the dashboard alerts when one goes silent. If the dashboard or its internet connection is down, nothing is sent.';
      for (const ch of ['email', 'pushover', 'webhook']) {
        const c = data[ch], on = isOn(ch), s = sec(ch), pill = q('.pn-pill', s);
        const [cls, text] = on && !c.configured ? ['bad', 'Not finished'] : !on ? ['', c.configured ? 'Off' : 'Not set up'] : c.error ? ['bad', 'Failing'] : ['on', 'On'];
        pill.className = `pn-pill ${cls}`; pill.textContent = text;
        const bits = [];
        if (ch === 'email' && on) bits.push(`${PROVIDER[c.provider]}${c.provider === 'smtp' && c.host ? ` at ${c.host}:${c.port}` : ''}`, c.sender && `from ${c.sender}`);
        else if (ch !== 'email' && c.configured) bits.push(ch === 'pushover' ? 'Token and group key saved' : 'Address saved');
        if (c.configured || c.last_ok) bits.push(c.last_ok ? `last accepted ${when(c.last_ok)}` : 'nothing accepted yet');
        part(ch, 'what').textContent = bits.filter(Boolean).join(' · ') || { email: 'Sends to each person’s own address.', pushover: 'Phone alerts that repeat until someone acknowledges.', webhook: 'Sends to another service, such as a chat channel.' }[ch];
        part(ch, 'error').textContent = c.error ? `Last error: ${c.error}` : '';
        q('[data-a=edit]', s).textContent = c.configured || on ? 'Change' : 'Set up';
        if (ch !== 'email') q('[data-a=test]', s).hidden = !(on && c.configured);   // the server only tests a channel that is on
      }
      const usable = e.provider !== 'off' && e.configured;
      toForm.hidden = !usable;
      if (document.activeElement !== to && (!to.value || to.value === to.dataset.was)) to.value = data.recipient || '';
      to.dataset.was = data.recipient || '';
      const who = part('email', 'who'); who.hidden = !usable; who.className = `pn-line${n ? '' : ' warn'}`;
      const hybrid = data.hybrid_recipients === true && !setup;   // the central dashboard's list, plus local admins who added themselves
      who.textContent = hybrid ? (n ? `${people} get${n === 1 ? 's' : ''} this Pi’s email alerts. See Fallback email addresses below.`
          : 'Nobody gets this Pi’s email alerts yet. Turn on a bell under Site Access in the central dashboard, or add yourself with Fallback email addresses below.')
        : n ? `${people} get${n === 1 ? 's' : ''} email alerts.${setup ? '' : ' Change who under Users and Site Access.'}`
        : setup ? (data.recipient ? 'Your address is saved, but email alerts are off for it. After setup, turn on its bell under Site Access in Admin.' : 'Nobody gets email alerts yet. Enter your address below and save it.')
        : 'Nobody gets email alerts yet. Add an email under Users, then turn on that person’s bell under Site Access.';
      const exp = part('email', 'expiry'), days = e.provider === 'graph' && e.secret_expires ? Math.ceil((Date.parse(e.secret_expires + 'T00:00:00') - Date.now()) / 864e5) : null;
      exp.hidden = days == null || isNaN(days);
      exp.className = `pn-line${days <= 30 ? ' warn' : ''}`;
      exp.textContent = days < 0 ? `The client secret expired on ${e.secret_expires}. Make a new one in Entra and enter it here.` : `Client secret expires ${e.secret_expires}${days <= 30 ? ` (${days}\u00a0day${days === 1 ? '' : 's'} left). Make a new one in Entra and enter it here.` : ''}`;
      paintLinks();
    }

    function paintLinks() {
      const l = data.links, s = sec('links'); s.hidden = !l;
      if (!l) { form('links').hidden = true; return; }   // an older server has no link setting
      const pill = q('.pn-pill', s), url = l.mode === 'off' ? '' : l.url || '';
      pill.className = `pn-pill${url ? ' on' : ''}`; pill.textContent = url ? 'On' : l.mode === 'off' ? 'Off' : 'No link';
      part('links', 'url').textContent = url;
      part('links', 'how').textContent = url ? (l.mode === 'custom' ? 'Custom address, added to email and Pushover alerts.' : 'Set automatically and added to email and Pushover alerts.')
        : `${l.mode === 'off' ? '' : 'No address was found for this dashboard. '}Alerts are still sent, just without a link.`;
      access(); if (!form('links').hidden) hints('links');
    }
    function access() {                          // who can open the link matters once there is one, or while choosing one
      const l = data.links, a = part('links', 'access');
      a.hidden = form('links').hidden && (l.mode === 'off' || !l.url);
      a.textContent = 'The link only opens on devices that can already reach the address. A local address works only on your local network. Everyone who gets an alert sees it. This setting doesn’t turn on remote access.';
    }

    // ---- editing
    function secretKept() {                      // can a blank email secret keep the saved one?
      const c = data.email, p = inp('email', 'provider').value;
      return !!c.has_secret && (c.provider === p || c.provider === 'off') && !!BOUND[p]?.every(k => {
        const a = String(c[k] ?? ''), b = inp('email', k).value.trim();
        return k === 'username' ? a === b : a.toLowerCase() === b.toLowerCase();
      });
    }
    function hints(ch) {
      const mask = (input, kept) => { input.placeholder = kept ? '•••••••••••• saved' : ''; };
      const hint = (k, t) => { q(`#pn-${ch}-${k}-h`).textContent = t; };
      if (ch === 'links') {
        const l = data.links;
        q('.pn-custom', form(ch)).hidden = inp(ch, 'mode').value !== 'custom';
        hint('auto', l.automatic ? `Currently ${l.automatic}` : 'No address found right now. Alerts have no link until there is one.');
        hint('custom', 'Enter the address people use to open this dashboard.');
        hint('url', 'Starts with https://. Add a port if it needs one, such as :8443. Nothing goes after that.');
      } else if (ch === 'email') {
        const p = inp(ch, 'provider').value, kept = secretKept(), smtp = p === 'smtp', user = inp(ch, 'username').value.trim();
        form(ch).querySelectorAll('[data-only]').forEach(x => { x.hidden = !x.dataset.only.split(' ').includes(p); });
        q('label[for=pn-email-secret]').textContent = smtp ? 'Password' : 'Client secret value';
        mask(inp(ch, 'secret'), kept);
        // Who gets the warning: the same role has another name on a Pi, where setup always runs. An older server doesn't say which it is
        hint('secret_expires', `Shown in Entra. ${setup || data.standalone === true ? 'Pi admins (this Pi only)' : data.standalone === false ? 'Global admins of this central dashboard' : 'Dashboard admins'} are warned 30\u00a0days before.`);
        hint('secret', kept ? 'Leave blank to keep the saved one.' : data.email.has_secret && data.email.provider === p ? (smtp ? 'Enter it again, because the server or username changed.' : 'Enter it again, because the tenant or client ID changed.')
          : smtp ? (user ? '' : 'Only needed with a username.') : 'The secret’s Value from Entra, not its ID.');
      } else {
        const kept = data[ch].configured, on = inp(ch, 'enabled').checked;
        form(ch).querySelectorAll('.pn-grid > :not(:first-child)').forEach(x => { x.hidden = !on; });   // turning a channel off keeps its saved keys and takes no new ones
        SECRETS[ch].forEach(k => mask(inp(ch, k), kept));
        if (ch === 'webhook') hint('url', `Starts with https://. Anyone who has this address can post to it, so it stays hidden.${kept ? ' Leave blank to keep the saved one.' : ''}`);
        else SECRETS[ch].forEach(k => hint(k, kept ? 'Leave both blank to keep the saved ones.' : ''));
      }
    }
    function open(ch) {
      const c = data[ch], f = form(ch);
      wipe(ch); [...f.elements].forEach(unfail); part(ch, 'formError').textContent = ''; part(ch, 'msg').textContent = '';
      if (ch === 'links') {
        inp(ch, 'mode').value = ['custom', 'off'].includes(c.mode) ? c.mode : 'auto';
        inp(ch, 'url').value = c.mode === 'custom' ? c.url || '' : '';
      } else if (ch === 'email') {
        for (const k of ['tenant_id', 'client_id', 'sender', 'secret_expires', 'host', 'username']) inp(ch, k).value = c[k] ?? '';
        inp(ch, 'provider').value = c.provider; inp(ch, 'tls').value = c.tls || 'starttls';
        inp(ch, 'port').value = c.port || (c.tls === 'implicit' ? 465 : 587);
      } else inp(ch, 'enabled').checked = c.enabled || !c.configured;   // opening an unused channel means turning it on
      hints(ch); f.hidden = false; snap[ch] = values(ch);
      q('[data-a=edit]', sec(ch)).setAttribute('aria-expanded', 'true');
      if (ch === 'links') access();
      (q('input[type=radio]:checked', f) || f.elements[0]).focus();
    }
    function close(ch) {
      wipe(ch); form(ch).hidden = true; if (ch === 'links') access();
      const b = q('[data-a=edit]', sec(ch)); b.setAttribute('aria-expanded', 'false'); b.focus();
    }

    function collect(ch) {
      const f = form(ch), v = k => inp(ch, k).value.trim(), bad = (k, t) => fail(inp(ch, k), t);
      [...f.elements].forEach(unfail);
      if (ch === 'links') {
        const mode = inp(ch, 'mode').value, typed = v('url'), url = mode === 'custom' ? origin(typed) : '';
        if (mode === 'custom' && !url) {
          bad('url', !typed ? 'Enter the address, or choose another option.' : !/^https:\/\//i.test(typed) ? 'The address must start with https://.'
            : 'Enter only the server name and port, such as https://dashboard.example.invalid:8443.');
          inp(ch, 'url').focus(); return null;
        }
        return { action: 'links', mode, url };
      }
      const b = { action: 'save', channel: ch };
      if (ch === 'email') {
        b.provider = v('provider');
        if (b.provider === 'off') return b;
        b.sender = v('sender'); if (!EMAIL.test(b.sender)) bad('sender', 'Enter an email address.');
        b.secret = inp(ch, 'secret').value;
        if (b.provider === 'graph') {
          for (const k of ['tenant_id', 'client_id']) { b[k] = v(k); if (!GUID.test(b[k])) bad(k, 'Enter the ID as shown in Entra: 32 letters and numbers in five groups.'); }
          if (inp(ch, 'secret_expires').validity.badInput) bad('secret_expires', 'Enter a full date, or clear it.');
          b.secret_expires = v('secret_expires'); b.secret = b.secret.trim();
          if (!b.secret && !secretKept()) bad('secret', 'Enter the client secret value.');
        } else {
          b.host = v('host'); b.tls = v('tls'); b.username = v('username'); b.port = Number(v('port'));
          if (!/^[A-Za-z0-9]([A-Za-z0-9.-]*[A-Za-z0-9])?$/.test(b.host) && !/^[0-9a-f]*:[0-9a-f.]*:[0-9a-f:.]*$/i.test(b.host)) bad('host', 'Enter only the server name, such as smtp.example.invalid.');
          if (!/^\d+$/.test(v('port')) || b.port < 1 || b.port > 65535) bad('port', 'Enter a number from 1 to 65535.');
          if (b.username && !b.secret && !secretKept()) bad('secret', 'Enter the password for this username.');
          if (!b.username && b.secret) bad('username', 'Enter the username, or clear the password.');
        }
      } else if (ch === 'pushover') {
        b.enabled = inp(ch, 'enabled').checked; b.token = b.enabled ? v('token') : ''; b.group = b.enabled ? v('group') : '';
        const need = b.token || b.group || (b.enabled && !data.pushover.configured);
        for (const [k, t] of [['token', 'application API token'], ['group', 'delivery group key']])
          if (need && !KEY.test(b[k])) bad(k, b[k] ? 'This should be 30 letters and numbers.' : `Enter the ${t}${data.pushover.configured ? ' too' : ''}.`);
      } else {
        b.enabled = inp(ch, 'enabled').checked; b.url = b.enabled ? v('url') : '';
        if (b.url ? !/^https:\/\/[^\s\/?#@\\]+\/[^\s#\\]*$/.test(b.url) : b.enabled && !data.webhook.configured) bad('url', b.url ? 'Enter the full address, starting with https:// and including the part after the server name.' : 'Enter the webhook address.');
      }
      const first = q('[aria-invalid]', f); if (first) { first.focus(); return null; }
      return b;
    }

    // ---- talking to the server
    async function call(body) {
      const r = await fetch(URL_, body ? { method: 'POST', credentials: 'same-origin', headers: { 'Content-Type': 'application/json', 'X-PNUT': '1' }, body: JSON.stringify(body) } : { credentials: 'same-origin' });
      if (r.status === 401) { location.assign('/login'); throw Error('Sign in again.'); }
      const d = await r.json().catch(() => ({}));
      if (!r.ok || !d.email) throw Object.assign(Error(d.error || `The request failed (${r.status}).`), { answered: true });
      return d;
    }
    async function send(body) {                  // returns '' or the error text; one request at a time
      busy = true; root.disabled = true;
      try { data = await call(body); return ''; }
      catch (x) {
        if (x.answered) try { data = await call(); } catch (y) { /* keep showing what was known */ }
        return x.answered ? x.message : 'No answer, so it isn’t clear whether this went through. Reload the page to check.';
      } finally { busy = false; root.disabled = false; paint(); onChange(data); }
    }
    async function reload() {
      if (busy) return;
      const l = q('[data-p=load]');
      try { data = await call(); }
      catch (x) {
        if (data) return;                         // keep the last known settings on screen
        l.className = 'pn-bad'; l.innerHTML = `${esc(x.answered ? x.message : 'The alert settings didn’t load.')} <button type="button" data-a="retry">Try again</button>`; return;
      }
      l.hidden = true; q('[data-p=body]').hidden = false; paint(); onChange(data);
    }
    async function save(ch) {
      if (busy) return;
      const err = part(ch, 'formError'); err.textContent = '';
      const body = collect(ch); if (!body) return;
      const typed = SECRETS[ch].some(k => body[k]), error = await send(body);
      wipe(ch);
      if (error) { hints(ch); err.textContent = error + (typed ? ' The hidden fields were cleared, so enter them again.' : ''); return; }
      close(ch);
      if (ch === 'links') return say(ch, data.links?.url && data.links.mode !== 'off' ? 'Saved. New email and Pushover alerts include this link.' : 'Saved. New alerts have no link.', true);
      say(ch, isOn(ch) ? 'Saved. Send a test to check it.' : 'Saved. This channel is off.', true);
    }
    function address() {
      const a = to.value.trim(); unfail(to);
      if (!EMAIL.test(a)) { fail(to, 'Enter an email address.'); to.focus(); return ''; }
      return a;
    }
    function useHere() {                         // only fills the field in; saving stays a separate step
      const i = inp('links', 'url'), here = origin(window.location.origin); unfail(i); hints('links');
      if (here) { i.value = here; q('#pn-links-url-h').textContent = 'Filled in with the address this page is open at. Not saved yet.'; }
      else fail(i, 'This page isn’t open over https://, so its address can’t be used.');
      i.focus();
    }
    async function test(ch) {
      if (busy) return;
      if (dirty(ch)) return say(ch, 'Save or cancel your changes first. A test uses the saved settings.', false);
      const body = { action: 'test', channel: ch };
      if (ch === 'email' && !(body.to = address())) return;
      say(ch, 'Sending…', true);
      const error = await send(body);
      say(ch, error ? error : ch === 'email' ? `Test accepted. Check that it arrives at ${body.to}.` : 'Test accepted. Check that it arrives.', !error);
      q('[data-a=test]', sec(ch)).focus();
    }
    async function saveAddress() {
      if (busy) return;
      const email = address(); if (!email) return;
      const error = await send({ action: 'recipient', email });
      say('email', error || 'Address saved.', !error);
    }

    root.addEventListener('click', e => {
      const b = e.target.closest('button'); if (!b) return;
      const ch = b.closest('[data-ch]')?.dataset.ch, a = b.dataset.a;
      if (b.dataset.show) { const i = q(`#${b.dataset.show}`); reveal(i, i.type === 'password'); }
      else if (a === 'retry') reload();
      else if (a === 'edit') form(ch).hidden ? open(ch) : close(ch);
      else if (a === 'cancel') close(ch);
      else if (a === 'here') useHere();
      else if (a === 'test' && b.type === 'button') test(ch);
    });
    root.addEventListener('submit', e => {
      e.preventDefault();
      if (e.target === toForm) setup ? saveAddress() : test('email'); else save(e.target.closest('[data-ch]').dataset.ch);
    });
    root.addEventListener('input', e => {
      const i = e.target; unfail(i);
      const f = i.closest('.pn-form'); if (!f) return;
      if (i.name === 'provider') { [...f.elements].forEach(unfail); wipe('email'); }   // a secret typed for one provider never goes to the other
      if (i.name === 'mode') unfail(inp('links', 'url'));
      if (i.name === 'tls') { const p = inp('email', 'port'), swap = { 465: '587', 587: '465', '': i.value === 'implicit' ? '465' : '587' }; if (p.value in swap && p.value !== (i.value === 'implicit' ? '465' : '587')) p.value = swap[p.value]; }
      hints(f.closest('[data-ch]').dataset.ch);
    });
    const clear = () => Object.keys(SECRETS).forEach(wipe);
    addEventListener('pagehide', clear);
    reload();
    return {
      reload, clear, recipients: part('email', 'recipients'), get data() { return data; },
      get pending() {
        if (busy) return 'Alert settings are still being saved or tested. Wait for that to finish.';
        const ch = data && Object.keys(SECRETS).find(dirty);
        if (ch) return `Your ${LOWER[ch]} settings aren’t saved. Save or cancel them first.`;
        const typed = to.value.trim(), saved = data?.recipient || '';   // in Admin this field is only a test address
        return setup && data && !toForm.hidden && typed && typed.toLowerCase() !== saved.toLowerCase()
          ? `Your email for alerts isn’t saved, so alerts won’t go to ${typed}. Save the address, or ${saved ? `change it back to ${saved}` : 'clear it'} to continue without saving it.` : '';
      },
    };
  }
  return { mount };
})();
