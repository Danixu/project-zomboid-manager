/* PZ user management. Vanilla JS; textContent only (no innerHTML). */
(function () {
  'use strict';

  var root = document.getElementById('pz-users');
  if (!root) return;
  var dataUrl = root.dataset.dataUrl;
  var actionUrl = root.dataset.actionUrl;
  var body = document.getElementById('pzu-body');
  var lockEl = document.getElementById('pzu-lock');
  var statusEl = document.getElementById('pzu-status');
  var statusLabel = document.getElementById('pzu-status-label');
  var errorEl = document.getElementById('pzu-error');
  var metaEl = document.getElementById('pzu-meta');
  var bansEl = document.getElementById('pzu-bans');
  var addBtn = document.getElementById('pzu-add');
  var refreshBtn = document.getElementById('pzu-refresh');
  var locked = true;
  var roles = [];          // [{name,...}]
  var accessLevels = [];   // names
  var ds = root.dataset;
  var T = {
    stopped: ds.i18nStopped || 'Stopped', locked: ds.i18nLocked || 'Locked', rconReady: ds.i18nRconReady || 'RCON ready',
    notRunning: ds.i18nNotRunning || 'Project Zomboid server is not running.',
    unknownActive: ds.i18nUnknownActive || 'Cannot determine which profile the server is using.',
    lockedGeneric: ds.i18nLockedGeneric || 'User management is locked.',
    lockProfile: ds.i18nLockProfile || 'Locked: you changed Server name to “%(selected)s” but the running server still uses “%(active)s”. Restart the server so it uses the new profile; it unlocks when they match.',
    noBans: ds.i18nNoBans || 'No bans.',
    kickReason: ds.i18nKickReason || 'Kick reason (optional)', banReason: ds.i18nBanReason || 'Ban reason (optional)',
    newPassword: ds.i18nNewPassword || 'New password', newUsername: ds.i18nNewUsername || 'New username',
    kick: ds.i18nKick || 'Kick', ban: ds.i18nBan || 'Ban', unban: ds.i18nUnban || 'Unban', remove: ds.i18nRemove || 'Remove', passwordBtn: ds.i18nPasswordBtn || 'Password',
    banConfirm: ds.i18nBanConfirm || 'Ban this user?', removeConfirm: ds.i18nRemoveConfirm || 'Remove this user from whitelist?', error: ds.i18nError || 'Error'
  };

  function csrfToken() {
    // 1) hidden field in our form (read lazily; DOM may not be ready at init)
    var el = document.querySelector('#pzu-csrf input[name="csrfmiddlewaretoken"]');
    if (el && el.value) return el.value;
    // 2) Django's csrftoken cookie
    var m = document.cookie.match(/(?:^|;\s*)csrftoken=([^;]+)/);
    return m ? decodeURIComponent(m[1]) : '';
  }
  function clear(node) { while (node.firstChild) node.removeChild(node.firstChild); }
  function cell(text, cls) { var td = document.createElement('td'); if (cls) td.className = cls; td.textContent = (text === null || text === undefined || text === '') ? '—' : String(text); return td; }
  function setText(id, t) { var n = document.getElementById(id); if (n) n.textContent = t; }

  // ---------- lock UI ----------
  function renderLock(lock) {
    locked = !!(lock && lock.locked);
    addBtn.disabled = locked;
    if (locked) {
      lockEl.hidden = false;
      var reason = lock.reason || '';
      var msg = '';
      if (reason === 'pz-not-running') msg = T.notRunning;
      else if (reason === 'unknown-active-profile') msg = T.unknownActive;
      else if (reason === 'profile-not-in-use') {
        msg = T.lockProfile.replace('%(selected)s', lock.selected || '').replace('%(active)s', lock.active || '?');
      } else msg = T.lockedGeneric;
      lockEl.textContent = msg;
    } else {
      lockEl.hidden = true; lockEl.textContent = '';
    }
    // status badge
    if (!lock.running) { statusLabel.textContent = T.stopped; setStatus('danger'); }
    else if (locked) { statusLabel.textContent = T.locked; setStatus('warn'); }
    else { statusLabel.textContent = T.rconReady; setStatus('ok'); }

    var meta = [];
    if (lock.selected) meta.push('selected=' + lock.selected);
    if (lock.active) meta.push('in use=' + lock.active);
    if (lock.db) meta.push(lock.db);
    metaEl.textContent = meta.join(' · ');
  }
  function setStatus(cls) { statusEl.className = 'badge ' + cls; }

  // ---------- render users ----------
  function renderUsers(users) {
    clear(body);
    if (!users || !users.length) { var tr = document.createElement('tr'); var td = document.createElement('td'); td.colSpan = 6; td.className = 'muted'; td.textContent = '—'; tr.appendChild(td); body.appendChild(tr); return; }
    users.forEach(function (u) {
      var tr = document.createElement('tr');
      tr.appendChild(cell(u.username));
      // role selector
      var roleTd = document.createElement('td');
      var sel = document.createElement('select');
      sel.dataset.user = u.username || '';
      var names = roles.length ? roles.map(function (r) { return r.name; }) : accessLevels;
      // ensure current role present
      if (u.role_name && names.indexOf(u.role_name) === -1) names = [u.role_name].concat(names);
      names.forEach(function (n) {
        var opt = document.createElement('option'); opt.value = n; opt.textContent = n;
        if (n === u.role_name) opt.selected = true; sel.appendChild(opt);
      });
      sel.disabled = locked;
      sel.addEventListener('change', function () {
        doAction('setaccesslevel', { username: u.username, role: sel.value });
      });
      roleTd.appendChild(sel); tr.appendChild(roleTd);

      tr.appendChild(cell(u.steamid));
      tr.appendChild(cell(u.lastConnection));
      tr.appendChild(cell(u.has_password ? '••••' : '—'));

      var actions = document.createElement('td'); actions.className = 'row-actions';
      actions.appendChild(mkBtn(T.passwordBtn, function () { var p = prompt(T.newPassword + (u.username ? ' — ' + u.username : '')); if (p !== null && p !== '') doAction('setpassword', { username: u.username, password: p }); }));
      actions.appendChild(mkBtn(T.kick, function () { var r = prompt(T.kickReason) || ''; doAction('kickuser', { username: u.username, reason: r }); }));
      actions.appendChild(mkBtn(T.ban, function () { if (confirm(T.banConfirm + ' ' + u.username)) { var r = prompt(T.banReason) || ''; doAction('banuser', { username: u.username, reason: r }); } }, 'btn-danger'));
      actions.appendChild(mkBtn(T.unban, function () { doAction('unbanuser', { username: u.username }); }));
      actions.appendChild(mkBtn(T.remove, function () { if (confirm(T.removeConfirm + ' ' + u.username)) doAction('removeuserfromwhitelist', { username: u.username }); }, 'btn-danger'));
      // disable actions when locked
      Array.prototype.forEach.call(actions.querySelectorAll('button'), function (b) { b.disabled = locked; });
      tr.appendChild(actions);
      body.appendChild(tr);
    });
  }

  function mkBtn(label, fn, cls) { var b = document.createElement('button'); b.type = 'button'; b.className = 'btn btn-sm ' + (cls || 'btn-ghost'); b.textContent = label; b.addEventListener('click', fn); return b; }

  function renderBans(bans) {
    clear(bansEl);
    if (!bans) { bansEl.textContent = '—'; return; }
    var parts = [];
    (bans.bannedid || []).forEach(function (b) { parts.push('SteamID ' + (b.steamid || '') + (b.reason ? ' (' + b.reason + ')' : '')); });
    (bans.bannedip || []).forEach(function (b) { parts.push('IP ' + (b.ip || '') + (b.username ? ' [' + b.username + ']' : '') + (b.reason ? ' (' + b.reason + ')' : '')); });
    if (!parts.length) { bansEl.textContent = T.noBans; return; }
    parts.forEach(function (p) { var d = document.createElement('div'); d.textContent = p; bansEl.appendChild(d); });
  }

  // ---------- actions ----------
  function doAction(action, fields) {
    if (locked) return;
    var bodyParams = new URLSearchParams(); bodyParams.set('action', action);
    Object.keys(fields || {}).forEach(function (k) { if (fields[k] !== null && fields[k] !== undefined) bodyParams.set(k, fields[k]); });
    bodyParams.set('csrfmiddlewaretoken', csrfToken());
    fetch(actionUrl, { method: 'POST', credentials: 'same-origin', headers: { 'X-Requested-With': 'XMLHttpRequest', 'X-CSRFToken': csrfToken() }, body: bodyParams })
      .then(function (res) { return res.json().catch(function () { return { ok: false, error: 'bad response' }; }).then(function (d) { d._status = res.status; return d; }); })
      .then(function (d) {
        if (d.lock) renderLock(d.lock);
        if (!d.ok) { setText('pzu-error', d.error || T.error); }
        else { setText('pzu-error', ''); if (d.users) renderUsers(d.users); else refresh(); }
      })
      .catch(function (e) { setText('pzu-error', String(e)); });
  }

  // ---------- load ----------
  function refresh() {
    fetch(dataUrl, { credentials: 'same-origin', headers: { 'X-Requested-With': 'XMLHttpRequest' } })
      .then(function (res) { if (!res.ok) throw new Error('http ' + res.status); return res.json(); })
      .then(function (d) {
        renderLock(d.lock || {});
        roles = d.roles || []; accessLevels = d.access_levels || [];
        setText('pzu-error', d.error || '');
        renderUsers(d.users || []);
        renderBans(d.bans);
      })
      .catch(function (e) { setText('pzu-error', String(e)); });
  }

  function init() {
    if (addBtn) addBtn.addEventListener('click', function () {
      var name = prompt(T.newUsername); if (!name) return;
      var pwd = prompt(T.newPassword); if (pwd === null) return;
      doAction('adduser', { username: name.trim(), password: pwd });
    });
    if (refreshBtn) refreshBtn.addEventListener('click', refresh);
    refresh();
  }

  if (document.readyState === 'loading') document.addEventListener('DOMContentLoaded', init);
  else init();
})();
