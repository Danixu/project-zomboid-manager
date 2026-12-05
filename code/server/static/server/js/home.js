/* Home dashboard: live counters for server status, players, users and mods. */
(function () {
  var root = document.getElementById('home-dashboard');
  if (!root) return;

  var ds = root.dataset;
  var statsUrl = ds.statsUrl;
  var streamUrl = ds.streamUrl;
  var busy = false;
  var T = {
    running: ds.i18nRunning || 'Running',
    stopped: ds.i18nStopped || 'Stopped',
    starting: ds.i18nStarting || 'Starting',
    stopping: ds.i18nStopping || 'Stopping',
    offline: ds.i18nOffline || 'Server stopped.',
    pending: ds.i18nPending || 'Updating…',
    noPlayers: ds.i18nNoPlayers || 'No players connected.',
    rconDisabled: ds.i18nRconDisabled || 'RCON is disabled.',
    rconError: ds.i18nRconError || 'RCON error.',
    authError: ds.i18nAuthError || 'RCON authentication failed.'
  };

  function el(id) { return document.getElementById(id); }
  function setText(id, value) {
    var node = el(id);
    if (node) node.textContent = value === null || value === undefined || value === '' ? '—' : String(value);
  }

  function fmtBytes(value) {
    var n = Number(value) || 0;
    if (n <= 0) return '0 B';
    var units = ['B', 'KB', 'MB', 'GB'];
    var i = 0;
    while (n >= 1024 && i < units.length - 1) { n /= 1024; i++; }
    return (i === 0 ? n : n.toFixed(1)) + ' ' + units[i];
  }

  function fmtDate(seconds) {
    var s = Number(seconds) || 0;
    if (!s) return '—';
    try { return new Date(s * 1000).toLocaleString(); } catch (e) { return '—'; }
  }

  function updateStatus(data) {
    var status = data.status || 'stopped';
    var badge = el('home-status-badge');
    var label = el('home-status-label');
    if (badge) {
      badge.className = 'badge ' + (
        status === 'running' ? 'ok' :
        status === 'starting' || status === 'stopping' ? 'warn' : 'danger'
      );
    }
    if (label) {
      label.textContent = T[status] || T.stopped;
    }
    setText('home-server-name', data.server_name);
    setText('home-version', data.version);
    setText('home-uptime', data.uptime);
  }

  function updatePlayers(players) {
    players = players || {};
    var count = players.count;
    setText('home-players-count', count);
    var note = el('home-players-note');
    if (note) {
      if (players.error === 'offline') note.textContent = T.offline;
      else if (players.error === 'starting') note.textContent = T.starting;
      else if (players.error === 'stopping') note.textContent = T.stopping;
      else if (players.error === 'disabled') note.textContent = T.rconDisabled;
      else if (players.error === 'auth') note.textContent = T.authError;
      else if (players.error === 'rcon') note.textContent = T.rconError;
      else if (players.error === 'pending') note.textContent = T.pending;
      else if (count === 0) note.textContent = T.noPlayers;
      else note.textContent = '';
    }
    var list = el('home-players-list');
    if (!list) return;
    list.textContent = '';
    (players.names || []).slice(0, 8).forEach(function (name) {
      var li = document.createElement('li');
      li.textContent = name;
      list.appendChild(li);
    });
    if ((players.names || []).length > 8) {
      var more = document.createElement('li');
      more.className = 'muted';
      more.textContent = '+' + (players.names.length - 8);
      list.appendChild(more);
    }
  }

  function updateLog(log) {
    log = log || {};
    setText('home-log-size', log.size_text || fmtBytes(log.size));
    setText('home-log-updated', fmtDate(log.mtime));
  }

  function applyDashboard(data) {
    if (!data) return;
    updateStatus(data);
    updatePlayers(data.players);
    updateLog(data.log);
    setText('home-users-count', data.users);
    setText('home-bans-count', data.bans);
    setText('home-workshop-count', data.workshop);
    setText('home-mods-count', data.mods);
    setText('home-maps-count', data.maps);
  }

  function refresh() {
    if (busy || document.hidden) return;
    busy = true;
    fetch(statsUrl, {
      credentials: 'same-origin',
      headers: { 'X-Requested-With': 'XMLHttpRequest' }
    })
      .then(function (res) {
        if (!res.ok) throw new Error('http ' + res.status);
        return res.json();
      })
      .then(applyDashboard)
      .catch(function () { /* keep the server-rendered values */ })
      .finally(function () { busy = false; });
  }

  if (window.EventSource && streamUrl) {
    var dashboardStream = new EventSource(streamUrl);
    dashboardStream.addEventListener('dashboard', function (event) {
      try { applyDashboard(JSON.parse(event.data)); } catch (e) { /* ignore */ }
    });
  } else {
    refresh();
    window.setInterval(refresh, 5000);
  }
  document.addEventListener('visibilitychange', function () {
    if (!document.hidden && !window.EventSource) refresh();
  });
})();
