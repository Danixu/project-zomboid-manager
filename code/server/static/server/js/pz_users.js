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
  var allowedEl = document.getElementById('pzu-allowed');
  var rolesHead = document.getElementById('pzu-role-matrix-head');
  var rolesBody = document.getElementById('pzu-role-matrix-body');
  var defaultsEl = document.getElementById('pzu-default-roles');
  var addBtn = document.getElementById('pzu-add');
  var addSteamBtn = document.getElementById('pzu-add-steamid');
  var banSteamBtn = document.getElementById('pzu-ban-steamid');
  var banIpBtn = document.getElementById('pzu-ban-ip');
  var refreshBtn = document.getElementById('pzu-refresh');
  var filterInput = document.getElementById('pzu-filter');
  var noMatchesEl = document.getElementById('pzu-no-matches');
  var dialog = document.getElementById('pzu-dialog');
  var dialogForm = document.getElementById('pzu-dialog-form');
  var dialogTitle = document.getElementById('pzu-dialog-title');
  var dialogMessage = document.getElementById('pzu-dialog-message');
  var dialogFields = document.getElementById('pzu-dialog-fields');
  var dialogConfirm = document.getElementById('pzu-dialog-confirm');
  var dialogCancel = document.getElementById('pzu-dialog-cancel');
  var dialogAction = null;
  var retryTimer = null;
  var locked = true;
  var roles = [];          // [{name,...}]
  var roleColors = {};     // lower(name) -> hex color
  var accessLevels = [];   // names
  var steam = {};          // steamid -> public Steam data
  var bannedNames = [];    // usernames banned (role=banned or in bannedip)
  var bannedSteam = [];    // banned SteamIDs
  var ds = root.dataset;
  var T = {
    stopped: ds.i18nStopped || 'Stopped', locked: ds.i18nLocked || 'Locked', rconReady: ds.i18nRconReady || 'RCON ready',
    rconWaiting: ds.i18nRconWaiting || 'Waiting for RCON…',
    rconWaitingLock: ds.i18nRconWaitingLock || 'RCON is not ready yet. This page will unlock automatically when the server finishes starting.',
    rconAuth: ds.i18nRconAuth || 'RCON authentication failed. Check the RCON password.',
    consoleUnavailable: ds.i18nConsoleUnavailable || 'RCON is disabled and the PZ console is unavailable.',
    consoleReady: ds.i18nConsoleReady || 'Console ready',
    noTransport: ds.i18nNoTransport || 'No RCON or console transport available.',
    sentConsole: ds.i18nSentConsole || 'Sent via console (no RCON confirmation).',
    actionDone: ds.i18nActionDone || 'Action completed.',
    refreshed: ds.i18nRefreshed || 'Users refreshed.',
    refreshFailed: ds.i18nRefreshFailed || 'Could not refresh users.',
    notRunning: ds.i18nNotRunning || 'Project Zomboid server is not running.',
    unknownActive: ds.i18nUnknownActive || 'Cannot determine which profile the server is using.',
    lockedGeneric: ds.i18nLockedGeneric || 'User management is locked.',
    lockProfile: ds.i18nLockProfile || 'Locked: you changed Server name to “{selected}” but the running server still uses “{active}”. Restart the server so it uses the new profile; it unlocks when they match.',
    noBans: ds.i18nNoBans || 'No bans.',
    kickReason: ds.i18nKickReason || 'Kick reason (optional)', banReason: ds.i18nBanReason || 'Ban reason (optional)',
    newPassword: ds.i18nNewPassword || 'New password', newUsername: ds.i18nNewUsername || 'New username',
    role: ds.i18nRole || 'Role', kick: ds.i18nKick || 'Kick', ban: ds.i18nBan || 'Ban', unban: ds.i18nUnban || 'Unban', passwordBtn: ds.i18nPasswordBtn || 'Password', del: ds.i18nDelete || 'Delete',
    banConfirm: ds.i18nBanConfirm || 'Ban this user?', deleteConfirm: ds.i18nDeleteConfirm || 'Remove this user from whitelist?', error: ds.i18nError || 'Error',
    noUsers: ds.i18nNoUsers || 'No users yet.', noMatches: ds.i18nNoMatches || 'No users match the filter.',
    selected: ds.i18nSelected || 'Selected', inUse: ds.i18nInUse || 'In use', database: ds.i18nDatabase || 'Database',
    confirm: ds.i18nConfirm || 'Confirm', save: ds.i18nSave || 'Save', password: ds.i18nPassword || 'Password',
    addUserTitle: ds.i18nAddUserTitle || 'Add user', addUserMessage: ds.i18nAddUserMessage || 'Create a new Project Zomboid whitelist user.',
    setPasswordTitle: ds.i18nSetPasswordTitle || 'Set password', setPasswordMessage: ds.i18nSetPasswordMessage || 'Set a new password for this user.',
    kickTitle: ds.i18nKickTitle || 'Kick user', kickMessage: ds.i18nKickMessage || 'Kick this user from the server? The reason is optional.',
    banTitle: ds.i18nBanTitle || 'Ban user', banMessage: ds.i18nBanMessage || 'Ban this user? The reason is optional.',
    removeTitle: ds.i18nRemoveTitle || 'Remove user', removeMessage: ds.i18nRemoveMessage || 'Remove this user from the whitelist? This cannot be undone.',
    bannedUsers: ds.i18nBannedUsers || 'Banned users', steamBans: ds.i18nSteamBans || 'Banned SteamIDs', ipBans: ds.i18nIpBans || 'Banned IPs',
    reason: ds.i18nReason || 'Reason', type: ds.i18nType || 'Type',
    usernameLbl: ds.i18nUsername || 'Username', steamLbl: ds.i18nSteamid || 'SteamID', ipLbl: ds.i18nIp || 'IP',
    vacBan: ds.i18nVacBan || 'VAC ban', gameBans: ds.i18nGameBans || 'Game bans: {count}',
    allowedSteamids: ds.i18nAllowedSteamids || 'Allowed SteamIDs', addSteamid: ds.i18nAddSteamid || 'Add SteamID',
    steamidTitle: ds.i18nSteamidTitle || 'Add allowed SteamID', steamidMessage: ds.i18nSteamidMessage || 'Allow this SteamID even if the user is not in the whitelist.',
    steamidPlaceholder: ds.i18nSteamidPlaceholder || 'SteamID64 (17 digits)',
    removeSteamidConfirm: ds.i18nRemoveSteamidConfirm || 'Remove this SteamID from the allowed list?',
    noAllowedSteamids: ds.i18nNoAllowedSteamids || 'No allowed SteamIDs.',
    banSteamid: ds.i18nBanSteamid || 'Ban SteamID', banIp: ds.i18nBanIp || 'Ban IP',
    banSteamidTitle: ds.i18nBanSteamidTitle || 'Ban by SteamID', banSteamidMessage: ds.i18nBanSteamidMessage || 'Ban this SteamID64 on the server.',
    banIpTitle: ds.i18nBanIpTitle || 'Ban by IP', banIpMessage: ds.i18nBanIpMessage || 'Ban this IP address on the server.',
    ipPlaceholder: ds.i18nIpPlaceholder || 'IP address', unbanTitle: ds.i18nUnbanTitle || 'Unban',
    unbanMessage: ds.i18nUnbanMessage || 'Remove this ban?', actions: ds.i18nActions || 'Actions',
    capability: ds.i18nCapability || 'Capability', defaultRoles: ds.i18nDefaultRoles || 'Default roles',
    noRoles: ds.i18nNoRoles || 'No roles or capabilities available.',
    roleDataUnavailable: ds.i18nRoleDataUnavailable || 'Start the server to load the role matrix.'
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
  function setMsg(id, text, kind) {
    var box = document.getElementById(id);
    if (!box) return;
    var item = box.querySelector('li');
    if (item) { item.textContent = text || ''; item.className = kind || 'error'; }
    box.hidden = !text;
  }
  function notify(text, type) {
    if (!text) return;
    if (window.pzToast) { window.pzToast(text, type); return; }
    if (type === 'error') setMsg('pzu-error', text, 'error');
    else setMsg('pzu-notice', text, 'success');
  }

  // ---------- action dialog ----------
  function makeDialogField(field) {
    var label = document.createElement('label');
    label.className = 'cfg-field';
    label.appendChild(document.createTextNode(field.label));
    var input;
    if (field.kind === 'textarea') {
      input = document.createElement('textarea');
      input.rows = 3;
    } else {
      input = document.createElement('input');
      input.type = field.kind || 'text';
    }
    input.name = field.name;
    input.value = field.value || '';
    if (field.placeholder) input.placeholder = field.placeholder;
    if (field.required) input.required = true;
    if (field.autocomplete) input.autocomplete = field.autocomplete;
    label.appendChild(input);
    return label;
  }

  function openDialog(options) {
    if (!dialog || !dialogForm) return;
    dialogTitle.textContent = options.title || '';
    dialogMessage.textContent = options.message || '';
    dialogMessage.hidden = !options.message;
    dialogFields.textContent = '';
    (options.fields || []).forEach(function (field) {
      dialogFields.appendChild(makeDialogField(field));
    });
    dialogConfirm.textContent = options.confirmLabel || T.confirm;
    dialogConfirm.className = 'btn ' + (options.danger ? 'btn-danger' : 'btn-primary');
    dialogAction = options.onConfirm || null;
    dialog.showModal();
    var first = dialogFields.querySelector('input, textarea');
    if (first) first.focus(); else dialogConfirm.focus();
  }

  function closeDialog() {
    if (dialog && dialog.open) dialog.close();
    dialogAction = null;
  }

  if (dialogForm) {
    dialogForm.addEventListener('submit', function (event) {
      event.preventDefault();
      var values = {};
      Array.prototype.forEach.call(dialogFields.querySelectorAll('input, textarea'), function (input) {
        values[input.name] = input.value;
      });
      var action = dialogAction;
      if (dialog && dialog.open) dialog.close();
      dialogAction = null;
      if (action) action(values);
    });
  }
  if (dialogCancel) dialogCancel.addEventListener('click', closeDialog);
  if (dialog) {
    dialog.addEventListener('close', function () { dialogAction = null; });
    dialog.addEventListener('click', function (event) {
      if (event.target === dialog) closeDialog();
    });
  }

  // ---------- lock UI ----------
  function renderLock(lock, transport) {
    locked = !!(lock && lock.locked);
    addBtn.disabled = locked;
    [addSteamBtn, banSteamBtn, banIpBtn].forEach(function (btn) { if (btn) btn.disabled = locked; });
    if (locked) {
      lockEl.hidden = false;
      var reason = lock.reason || '';
      var msg = '';
      if (reason === 'pz-not-running') msg = T.notRunning;
      else if (reason === 'unknown-active-profile') msg = T.unknownActive;
      else if (reason === 'rcon-not-ready') msg = T.rconWaitingLock;
      else if (reason === 'rcon-auth') msg = T.rconAuth;
      else if (reason === 'console-unavailable') msg = T.consoleUnavailable;
      else if (reason === 'profile-not-in-use') {
        msg = T.lockProfile.replace('{selected}', lock.selected || '').replace('{active}', lock.active || '?');
      } else msg = T.lockedGeneric;
      lockEl.textContent = msg;
    } else {
      lockEl.hidden = true; lockEl.textContent = '';
    }
    // status badge
    if (!lock.running) { statusLabel.textContent = T.stopped; setStatus('danger'); }
    else if (locked && lock.reason === 'rcon-not-ready') { statusLabel.textContent = T.rconWaiting; setStatus('warn'); }
    else if (locked) { statusLabel.textContent = T.locked; setStatus('warn'); }
    else if (transport === 'rcon') { statusLabel.textContent = T.rconReady; setStatus('ok'); }
    else if (transport === 'console') { statusLabel.textContent = T.consoleReady; setStatus('ok'); }
    else { statusLabel.textContent = T.noTransport; setStatus('warn'); }

    var meta = [];
    if (lock.selected) meta.push(T.selected + ': ' + lock.selected);
    if (lock.active) meta.push(T.inUse + ': ' + lock.active);
    if (lock.db) meta.push(T.database + ': ' + lock.db);
    metaEl.textContent = meta.join(' · ');
  }
  function setStatus(cls) { statusEl.className = 'badge ' + cls; }

  function scheduleRetry(lock) {
    if (retryTimer) { clearTimeout(retryTimer); retryTimer = null; }
    if (lock && (lock.reason === 'rcon-not-ready' || lock.reason === 'pz-not-running')) {
      retryTimer = setTimeout(refresh, 4000);
    }
  }

  // ---------- render users ----------
  function renderUsers(users) {
    clear(body);
    users = users || [];
    setText('pzu-count', users.length);
    setText('pzu-admin-count', users.filter(function (u) {
      return (u.role_name || '').toLowerCase() === 'admin';
    }).length);

    if (!users.length) {
      var tr = document.createElement('tr'); var td = document.createElement('td');
      td.colSpan = 5; td.className = 'muted'; td.textContent = T.noUsers;
      tr.appendChild(td); body.appendChild(tr);
      if (noMatchesEl) noMatchesEl.hidden = true;
      return;
    }

    users.forEach(function (u) {
      var tr = document.createElement('tr');
      tr.dataset.search = [
        u.username || '', u.role_name || '', u.steamid || '', u.lastConnection || ''
      ].join(' ').toLowerCase();

      var sp = steam[String(u.steamid || '')] || {};
      var nameTd = document.createElement('td');
      var userWrap = document.createElement('div'); userWrap.className = 'pzu-user';
      if (sp.avatar_url) {
        var avatarImg = document.createElement('img');
        avatarImg.className = 'pzu-avatar pzu-avatar-img';
        avatarImg.src = sp.avatar_url;
        avatarImg.alt = '';
        avatarImg.referrerPolicy = 'no-referrer';
        userWrap.appendChild(avatarImg);
      } else {
        var avatar = document.createElement('span'); avatar.className = 'pzu-avatar';
        avatar.textContent = (u.username || '?').charAt(0).toUpperCase();
        userWrap.appendChild(avatar);
      }
      var nameWrap = document.createElement('span'); nameWrap.className = 'pzu-name-wrap';
      var nameSpan;
      if (u.username && ds.profileUrl) {
        nameSpan = document.createElement('a');
        nameSpan.href = ds.profileUrl.replace('__USER__', encodeURIComponent(u.username));
        nameSpan.className = 'pzu-username pzu-profile-link';
      } else {
        nameSpan = document.createElement('span');
        nameSpan.className = 'pzu-username';
      }
      nameSpan.textContent = u.username || '—';
      nameWrap.appendChild(nameSpan);
      if (sp.persona_name && sp.persona_name !== u.username) {
        var steamName = document.createElement('span'); steamName.className = 'pzu-steam-name';
        steamName.textContent = sp.persona_name;
        nameWrap.appendChild(steamName);
      }
      userWrap.appendChild(nameWrap);
      nameTd.appendChild(userWrap); tr.appendChild(nameTd);

      // role selector (unified `.combo` style)
      var roleTd = document.createElement('td');
      var combo = document.createElement('span'); combo.className = 'combo pz-role';
      var sel = document.createElement('select');
      sel.dataset.user = u.username || '';
      sel.setAttribute('aria-label', T.role || 'Role');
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
      combo.appendChild(sel);
      var roleWrap = document.createElement('span'); roleWrap.className = 'pzu-role-wrap';
      var roleColor = roleColors[(u.role_name || '').toLowerCase()] || '';
      if (roleColor) {
        var roleDot = document.createElement('span'); roleDot.className = 'pzu-role-dot';
        roleDot.style.background = roleColor; roleWrap.appendChild(roleDot);
      }
      roleWrap.appendChild(combo); roleTd.appendChild(roleWrap); tr.appendChild(roleTd);

      var steamTd = document.createElement('td');
      var steamId = document.createElement('div'); steamId.className = 'pzu-steam-id';
      steamId.textContent = u.steamid || '—';
      steamTd.appendChild(steamId);
      if (sp.persona_name || sp.state_label) {
        var steamState = document.createElement('div'); steamState.className = 'pzu-steam-meta';
        steamState.textContent = sp.state_label || '';
        steamTd.appendChild(steamState);
      }
      if (sp.vac_banned || sp.game_bans) {
        var steamBadges = document.createElement('div'); steamBadges.className = 'pzu-steam-badges';
        if (sp.vac_banned) {
          var vac = document.createElement('span'); vac.className = 'badge danger'; vac.textContent = T.vacBan;
          steamBadges.appendChild(vac);
        }
        if (sp.game_bans) {
          var gameBan = document.createElement('span'); gameBan.className = 'badge warn';
          gameBan.textContent = T.gameBans.replace('{count}', sp.game_bans);
          steamBadges.appendChild(gameBan);
        }
        steamTd.appendChild(steamBadges);
      }
      tr.appendChild(steamTd);
      tr.appendChild(cell(u.lastConnection));

      var actions = document.createElement('td'); actions.className = 'row-actions';
      // icon buttons with tooltip (title + aria-label)
      actions.appendChild(mkIcon(T.passwordBtn, 'key', function () {
        openDialog({
          title: T.setPasswordTitle + (u.username ? ' — ' + u.username : ''),
          message: T.setPasswordMessage,
          fields: [{ name: 'password', label: T.newPassword, kind: 'password', required: true, autocomplete: 'new-password' }],
          confirmLabel: T.save,
          onConfirm: function (values) { doAction('setpassword', { username: u.username, password: values.password }); }
        });
      }));
      actions.appendChild(mkIcon(T.kick, 'logout', function () {
        openDialog({
          title: T.kickTitle + (u.username ? ' — ' + u.username : ''),
          message: T.kickMessage,
          fields: [{ name: 'reason', label: T.reason, kind: 'text' }],
          confirmLabel: T.kick,
          onConfirm: function (values) { doAction('kickuser', { username: u.username, reason: values.reason }); }
        });
      }));
      // single toggle: Ban <-> Unban depending on current state
      if (isBanned(u)) {
        actions.appendChild(mkIcon(T.unban, 'unban', function () { doAction('unbanuser', { username: u.username }); }));
      } else {
        actions.appendChild(mkIcon(T.ban, 'ban', function () {
          openDialog({
            title: T.banTitle + (u.username ? ' — ' + u.username : ''),
            message: T.banMessage,
            fields: [{ name: 'reason', label: T.reason, kind: 'text' }],
            confirmLabel: T.ban,
            danger: true,
            onConfirm: function (values) { doAction('banuser', { username: u.username, reason: values.reason }); }
          });
        }, 'btn-danger'));
      }
      actions.appendChild(mkIcon(T.del, 'trash', function () {
        openDialog({
          title: T.removeTitle + (u.username ? ' — ' + u.username : ''),
          message: T.removeMessage,
          fields: [],
          confirmLabel: T.del,
          danger: true,
          onConfirm: function () { doAction('removeuserfromwhitelist', { username: u.username }); }
        });
      }, 'btn-danger'));
      // disable actions when locked
      Array.prototype.forEach.call(actions.querySelectorAll('button'), function (b) { b.disabled = locked; });
      tr.appendChild(actions);
      body.appendChild(tr);
    });
    applyFilter();
  }

  function applyFilter() {
    if (!filterInput) return;
    var query = (filterInput.value || '').trim().toLowerCase();
    var rows = body.querySelectorAll('tr');
    var visible = 0;
    Array.prototype.forEach.call(rows, function (row) {
      if (row.querySelector('td[colspan]')) return;
      var haystack = row.dataset.search || row.textContent.toLowerCase();
      var show = !query || haystack.indexOf(query) !== -1;
      row.hidden = !show;
      if (show) visible++;
    });
    if (noMatchesEl) noMatchesEl.hidden = !(query && visible === 0 && rows.length > 0);
  }

  function isBanned(u) {
    if ((u.role_name || '').toLowerCase() === 'banned') return true;
    var sid = (u.steamid || '').trim();
    if (sid && bannedSteam.indexOf(sid) !== -1) return true;
    if (u.username && bannedNames.indexOf(u.username) !== -1) return true;
    return false;
  }

  // ---- icon buttons (Lucide-style inline SVG, no innerHTML; tooltip + aria-label) ----
  var SVGNS = 'http://www.w3.org/2000/svg';
  var ICONS = {
    key: [
      { t: 'circle', a: { cx: '7.5', cy: '15.5', r: '5.5' } },
      { t: 'path', a: { d: 'm21 2-9.6 9.6' } },
      { t: 'path', a: { d: 'm15.5 7.5 3 3L22 7l-3-3' } }
    ],
    logout: [
      { t: 'path', a: { d: 'M9 21H5a2 2 0 0 1-2-2V5a2 2 0 0 1 2-2h4' } },
      { t: 'polyline', a: { points: '16 17 21 12 16 7' } },
      { t: 'line', a: { x1: '21', x2: '9', y1: '12', y2: '12' } }
    ],
    ban: [
      { t: 'circle', a: { cx: '12', cy: '12', r: '10' } },
      { t: 'path', a: { d: 'm4.9 4.9 14.2 14.2' } }
    ],
    unban: [
      { t: 'circle', a: { cx: '12', cy: '12', r: '10' } },
      { t: 'path', a: { d: 'm9 12 2 2 4-4' } }
    ],
    trash: [
      { t: 'path', a: { d: 'M3 6h18' } },
      { t: 'path', a: { d: 'M19 6v14c0 1-1 2-2 2H7c-1 0-2-1-2-2V6' } },
      { t: 'path', a: { d: 'M8 6V4c0-1 1-2 2-2h4c1 0 2 1 2 2v2' } },
      { t: 'line', a: { x1: '10', x2: '10', y1: '11', y2: '17' } },
      { t: 'line', a: { x1: '14', x2: '14', y1: '11', y2: '17' } }
    ]
  };
  function setAttrs(el, attrs) { Object.keys(attrs).forEach(function (k) { el.setAttribute(k, attrs[k]); }); }
  function svgIcon(name) {
    var svg = document.createElementNS(SVGNS, 'svg');
    setAttrs(svg, { xmlns: SVGNS, width: '16', height: '16', viewBox: '0 0 24 24', fill: 'none', stroke: 'currentColor', 'stroke-width': '2', 'stroke-linecap': 'round', 'stroke-linejoin': 'round', 'aria-hidden': 'true' });
    (ICONS[name] || []).forEach(function (p) { var el = document.createElementNS(SVGNS, p.t); setAttrs(el, p.a); svg.appendChild(el); });
    return svg;
  }
  function mkIcon(label, icon, fn, cls) {
    var b = document.createElement('button'); b.type = 'button';
    b.className = 'btn btn-sm btn-icon ' + (cls || 'btn-ghost');
    b.title = label; b.setAttribute('aria-label', label);   // tooltip + screen reader
    b.appendChild(svgIcon(icon));
    b.addEventListener('click', fn); return b;
  }

  function renderBans(bans) {
    clear(bansEl);
    if (!bans) { bansEl.textContent = '—'; bannedNames = []; bannedSteam = []; setText('pzu-bans-count', 0); setText('pzu-banned-count', 0); return; }
    var bannedUsernames = bans.banned_usernames || [];
    var bannedid = bans.bannedid || [];
    var bannedip = bans.bannedip || [];
    var entries = bans.entries || [];
    // expose for the per-row ban toggle
    bannedSteam = bannedid.map(function (b) { return (b.steamid || '').trim(); }).filter(Boolean);
    bannedNames = bannedUsernames.concat(bannedip.map(function (b) { return (b.username || '').trim(); })).filter(Boolean);
    // derive table rows: prefer backend `entries`, else legacy keys
    if (!entries.length) {
      bannedUsernames.forEach(function (name) { entries.push({ kind: 'user', username: name, steamid: '', ip: '', reason: '' }); });
      bannedid.forEach(function (b) { entries.push({ kind: 'steamid', username: '', steamid: b.steamid || '', ip: '', reason: b.reason || '' }); });
      bannedip.forEach(function (b) { entries.push({ kind: 'ip', username: b.username || '', steamid: '', ip: b.ip || '', reason: b.reason || '' }); });
    }
    setText('pzu-bans-count', entries.length);
    setText('pzu-banned-count', entries.length);
    if (!entries.length) { bansEl.textContent = T.noBans; return; }

    var kindLabel = { user: T.usernameLbl, steamid: T.steamLbl, ip: T.ipLbl };
    var table = document.createElement('table'); table.className = 'table pzu-bans-table';
    var thead = document.createElement('thead'); var htr = document.createElement('tr');
    [T.usernameLbl, T.reason, T.type, T.steamLbl, T.ipLbl, T.actions].forEach(function (h) { var th = document.createElement('th'); th.textContent = h; htr.appendChild(th); });
    thead.appendChild(htr); table.appendChild(thead);
    var tbody = document.createElement('tbody');
    entries.forEach(function (e) {
      var tr = document.createElement('tr');
      tr.appendChild(cell(e.username));
      tr.appendChild(cell(e.reason));
      tr.appendChild(cell(kindLabel[e.kind] || e.kind));
      tr.appendChild(cell(e.steamid));
      tr.appendChild(cell(e.ip));
      var actions = document.createElement('td'); actions.className = 'row-actions';
      var subject = e.username || e.steamid || e.ip || '';
      var unban = mkIcon(T.unban, 'unban', function () {
        openDialog({
          title: T.unbanTitle + (subject ? ' — ' + subject : ''),
          message: T.unbanMessage,
          fields: [],
          confirmLabel: T.unban,
          onConfirm: function () {
            if (e.kind === 'user') doAction('unbanuser', { username: e.username });
            else if (e.kind === 'steamid') doAction('unbanid', { steamid: e.steamid });
            else if (e.kind === 'ip') doAction('unbanip', { ip: e.ip });
          }
        });
      });
      unban.disabled = locked || !subject;
      actions.appendChild(unban);
      tr.appendChild(actions);
      tbody.appendChild(tr);
    });
    table.appendChild(tbody); bansEl.appendChild(table);
  }

  function renderAllowed(list) {
    if (!allowedEl) return;
    clear(allowedEl);
    list = list || [];
    setText('pzu-allowed-count', list.length);
    if (!list.length) { allowedEl.textContent = T.noAllowedSteamids; return; }
    var table = document.createElement('table'); table.className = 'table pzu-allowed-table';
    var thead = document.createElement('thead'); var htr = document.createElement('tr');
    [T.steamLbl, T.usernameLbl, T.actions].forEach(function (h) { var th = document.createElement('th'); th.textContent = h; htr.appendChild(th); });
    thead.appendChild(htr); table.appendChild(thead);
    var tbody = document.createElement('tbody');
    list.forEach(function (entry) {
      var sid = (entry.steamid || '').trim();
      var tr = document.createElement('tr');
      tr.appendChild(cell(sid));
      tr.appendChild(cell(entry.username));
      var actions = document.createElement('td'); actions.className = 'row-actions';
      var remove = mkIcon(T.del || 'Remove', 'trash', function () {
        openDialog({
          title: T.removeTitle,
          message: T.removeSteamidConfirm,
          fields: [],
          confirmLabel: T.del,
          danger: true,
          onConfirm: function () { doAction('removesteamid', { steamid: sid }); }
        });
      }, 'btn-danger');
      remove.disabled = locked;
      actions.appendChild(remove);
      tr.appendChild(actions);
      tbody.appendChild(tr);
    });
    table.appendChild(tbody); allowedEl.appendChild(table);
  }

  function dot(color, cls) {
    var span = document.createElement('span');
    span.className = cls || 'pzu-role-dot';
    if (color) span.style.background = color;
    return span;
  }

  function renderRoleMatrix(data) {
    if (!rolesHead || !rolesBody || !defaultsEl) return;
    clear(rolesHead); clear(rolesBody); clear(defaultsEl);
    if (!data || !data.roles || !data.roles.length) {
      var tr = document.createElement('tr');
      var td = document.createElement('td'); td.className = 'muted'; td.textContent = T.roleDataUnavailable;
      tr.appendChild(td); rolesBody.appendChild(tr);
      setText('pzu-roles-count', 0);
      return;
    }
    var caps = data.capabilities || [];
    setText('pzu-roles-count', caps.length);
    if (data.defaults && data.defaults.length) {
      var title = document.createElement('div'); title.className = 'pzu-default-roles-title'; title.textContent = T.defaultRoles;
      var list = document.createElement('div'); list.className = 'pzu-default-role-list';
      data.defaults.forEach(function (d) {
        var chip = document.createElement('span'); chip.className = 'pzu-default-role';
        chip.appendChild(dot(d.color));
        chip.appendChild(document.createTextNode(d.name + ' → ' + d.role_name));
        list.appendChild(chip);
      });
      defaultsEl.appendChild(title); defaultsEl.appendChild(list);
    }
    var htr = document.createElement('tr');
    var capTh = document.createElement('th'); capTh.textContent = T.capability; htr.appendChild(capTh);
    data.roles.forEach(function (role) {
      var th = document.createElement('th'); th.className = 'pzu-role-head';
      th.style.borderBottomColor = role.color || '';
      th.appendChild(dot(role.color));
      th.appendChild(document.createTextNode(role.name));
      htr.appendChild(th);
    });
    rolesHead.appendChild(htr);
    if (!caps.length) {
      var empty = document.createElement('tr');
      var emptyTd = document.createElement('td'); emptyTd.className = 'muted'; emptyTd.colSpan = data.roles.length + 1;
      emptyTd.textContent = T.noRoles; empty.appendChild(emptyTd); rolesBody.appendChild(empty);
      return;
    }
    caps.forEach(function (cap) {
      var tr = document.createElement('tr');
      var nameTd = document.createElement('td'); nameTd.textContent = cap.name; nameTd.className = 'pzu-cap-name';
      tr.appendChild(nameTd);
      data.roles.forEach(function (role) {
        var td = document.createElement('td'); td.className = 'pzu-cap-cell';
        if ((cap.roles || []).indexOf(role.id) !== -1) {
          td.textContent = '✓';
          if (role.color) td.style.color = role.color;
          td.title = role.name;
        } else {
          td.textContent = '·'; td.className += ' muted';
        }
        tr.appendChild(td);
      });
      rolesBody.appendChild(tr);
    });
  }

  // ---------- actions ----------
  var actionBusy = false;
  function doAction(action, fields, button) {
    if (locked || actionBusy) return;
    actionBusy = true;
    if (button && window.pzLoading) window.pzLoading.set(button, true);
    var bodyParams = new URLSearchParams(); bodyParams.set('action', action);
    Object.keys(fields || {}).forEach(function (k) { if (fields[k] !== null && fields[k] !== undefined) bodyParams.set(k, fields[k]); });
    bodyParams.set('csrfmiddlewaretoken', csrfToken());
    fetch(actionUrl, { method: 'POST', credentials: 'same-origin', headers: { 'X-Requested-With': 'XMLHttpRequest', 'X-CSRFToken': csrfToken() }, body: bodyParams })
      .then(function (res) { return res.json().catch(function () { return { ok: false, error: T.error }; }).then(function (d) { d._status = res.status; return d; }); })
      .then(function (d) {
        if (d.lock) { renderLock(d.lock, d.transport); scheduleRetry(d.lock); }
        if (!d.ok) {
          setMsg('pzu-error', '', 'error'); setMsg('pzu-notice', '', 'success');
          notify(d.error || T.error, 'error');
        } else {
          setMsg('pzu-error', '', 'error');
          setMsg('pzu-notice', '', 'success');
          notify(d.transport === 'console' ? T.sentConsole : T.actionDone,
                 d.transport === 'console' ? 'warning' : 'success');
          if (d.bans) renderBans(d.bans);
          if (d.allowed_steamids) renderAllowed(d.allowed_steamids);
          if (d.users) renderUsers(d.users); else refresh();
        }
      })
      .catch(function (e) { notify(String(e), 'error'); })
      .finally(function () {
        actionBusy = false;
        if (button && window.pzLoading) window.pzLoading.set(button, false);
      });
  }

  // ---------- load ----------
  function refresh(notifyUser) {
    fetch(dataUrl, { credentials: 'same-origin', headers: { 'X-Requested-With': 'XMLHttpRequest' } })
      .then(function (res) { if (!res.ok) throw new Error('http ' + res.status); return res.json(); })
      .then(function (d) {
        renderLock(d.lock || {}, d.transport);
        scheduleRetry(d.lock || {});
        steam = d.steam || {};
        roles = d.roles || []; accessLevels = d.access_levels || [];
        roleColors = {};
        roles.forEach(function (role) { if (role && role.name) roleColors[role.name.toLowerCase()] = role.color || ''; });
        setMsg('pzu-error', d.error || '', 'error');
        renderBans(d.bans);     // compute banned sets first
        renderAllowed(d.allowed_steamids || []);
        renderRoleMatrix(d.role_matrix);
        renderUsers(d.users || []);
        if (notifyUser) {
          if (d.error) notify(d.error, 'error');
          else notify(T.refreshed, 'success');
        }
      })
      .catch(function (e) {
        setMsg('pzu-error', String(e), 'error');
        if (notifyUser) notify(T.refreshFailed, 'error');
      });
  }

  function init() {
    if (addBtn) addBtn.addEventListener('click', function () {
      openDialog({
        title: T.addUserTitle,
        message: T.addUserMessage,
        fields: [
          { name: 'username', label: T.usernameLbl, kind: 'text', required: true, autocomplete: 'off' },
          { name: 'password', label: T.password, kind: 'password', required: true, autocomplete: 'new-password' }
        ],
        confirmLabel: T.addUserTitle,
        onConfirm: function (values) { doAction('adduser', { username: values.username.trim(), password: values.password }); }
      });
    });
    if (refreshBtn) refreshBtn.addEventListener('click', function () { refresh(true); });
    if (filterInput) filterInput.addEventListener('input', applyFilter);
    if (addSteamBtn) addSteamBtn.addEventListener('click', function () {
      openDialog({
        title: T.steamidTitle,
        message: T.steamidMessage,
        fields: [{ name: 'steamid', label: T.steamLbl, kind: 'text', required: true, placeholder: T.steamidPlaceholder, autocomplete: 'off' }],
        confirmLabel: T.addSteamid,
        onConfirm: function (values) { doAction('addsteamid', { steamid: values.steamid.trim() }); }
      });
    });
    if (banSteamBtn) banSteamBtn.addEventListener('click', function () {
      openDialog({
        title: T.banSteamidTitle,
        message: T.banSteamidMessage,
        fields: [
          { name: 'steamid', label: T.steamLbl, kind: 'text', required: true, placeholder: T.steamidPlaceholder, autocomplete: 'off' }
        ],
        confirmLabel: T.ban,
        danger: true,
        onConfirm: function (values) { doAction('banid', { steamid: values.steamid.trim() }); }
      });
    });
    if (banIpBtn) banIpBtn.addEventListener('click', function () {
      openDialog({
        title: T.banIpTitle,
        message: T.banIpMessage,
        fields: [
          { name: 'ip', label: T.ipLbl, kind: 'text', required: true, placeholder: T.ipPlaceholder, autocomplete: 'off' }
        ],
        confirmLabel: T.ban,
        danger: true,
        onConfirm: function (values) { doAction('banip', { ip: values.ip.trim() }); }
      });
    });
    refresh();
  }

  if (document.readyState === 'loading') document.addEventListener('DOMContentLoaded', init);
  else init();
})();
