// Shared by the Account and Admin pages: session table and small helpers.
window.PNUT_S = (() => {
  const esc = s => String(s ?? '').replace(/[&<>"]/g, c => ({ '&': '&amp;', '<': '&lt;', '>': '&gt;', '"': '&quot;' }[c]));
  const post = (u, b) => fetch(u, { method: 'POST', headers: { 'Content-Type': 'application/json', 'X-PNUT': '1' }, body: JSON.stringify(b || {}) });
  function device(ua) {
    ua = ua || '';
    const b = /Edg\//.test(ua) ? 'Edge' : /OPR\//.test(ua) ? 'Opera' : /Firefox\//.test(ua) ? 'Firefox' : /Chrome\//.test(ua) ? 'Chrome'
      : /Safari\//.test(ua) ? 'Safari' : ua ? ua.split(/[ /]/)[0] : 'Unknown browser';
    const o = /iPhone/.test(ua) ? 'iPhone' : /iPad/.test(ua) ? 'iPad' : /Android/.test(ua) ? 'Android' : /Windows/.test(ua) ? 'Windows'
      : /Mac OS X/.test(ua) ? 'macOS' : /CrOS/.test(ua) ? 'ChromeOS' : /Linux/.test(ua) ? 'Linux' : '';
    return o ? `${b} on ${o}` : b;
  }
  function ago(t) {
    const s = Date.now() / 1000 - t;
    return s < 90 ? 'just now' : s < 5400 ? `${Math.round(s / 60)}\u00a0min ago` : s < 129600 ? `${Math.round(s / 3600)}\u00a0h ago` : `${Math.round(s / 86400)}\u00a0days ago`;
  }
  const when = t => new Date(t * 1000).toLocaleString([], { month: 'short', day: 'numeric', hour: '2-digit', minute: '2-digit' });
  // list: [{id, created, seen, ip, ua, current}]; endLabel per row; returns HTML
  function table(list, opts = {}) {
    if (!list.length) return '<tr><td class="muted">No active sessions.</td></tr>';
    return '<tr><th>Device</th><th>From</th><th>Signed in</th><th>Last active</th><th></th></tr>' + list.map(x =>
      `<tr data-sid="${x.id}"><td title="${esc(x.ua)}"><b>${esc(device(x.ua))}</b></td><td class="muted">${esc(x.ip || '')}${x.net ? `<br><small>${esc(x.net)}</small>` : ''}</td>` +
      `<td class="muted">${esc(when(x.created))}</td><td class="muted">${esc(ago(x.seen))}</td>` +
      `<td>${x.current && !opts.admin ? '<span class="pill">This session</span>' : `<button data-end="${x.id}">Sign out</button>`}${x.current && opts.admin ? ' <span class="muted">(yours, this one)</span>' : ''}</td></tr>`).join('');
  }
  return { esc, post, device, ago, when, table };
})();
