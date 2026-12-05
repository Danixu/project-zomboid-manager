/* RCON console page. Vanilla JS; textContent only (no innerHTML). */
(function () {
  'use strict';

  var wrap = document.getElementById('rcon-console');
  if (!wrap) return;

  var output = document.getElementById('rcon-output');
  var form = document.getElementById('rcon-form');
  var input = document.getElementById('rcon-command');
  var sendBtn = document.getElementById('rcon-send');
  var clearBtn = document.getElementById('rcon-clear');
  var execUrl = wrap.dataset.execUrl;
  var statusUrl = wrap.dataset.statusUrl;
  var streamUrl = wrap.dataset.streamUrl;

  var T = {
    running: wrap.dataset.i18nRunning || 'Running',
    stopped: wrap.dataset.i18nStopped || 'Stopped',
    starting: wrap.dataset.i18nStarting || 'Starting',
    stopping: wrap.dataset.i18nStopping || 'Stopping',
    connected: wrap.dataset.i18nConnected || 'RCON connected',
    disconnected: wrap.dataset.i18nDisconnected || 'RCON not connected',
    rconDisabled: wrap.dataset.i18nRconDisabled || 'RCON disabled: no password set',
    error: wrap.dataset.i18nError || 'Error',
    cleared: wrap.dataset.i18nCleared || 'Console cleared.',
    noOutput: wrap.dataset.i18nNoOutput || 'No output',
    unknownError: wrap.dataset.i18nUnknownError || 'Unknown error',
    badResponse: wrap.dataset.i18nBadResponse || 'Bad response',
    favorites: wrap.dataset.i18nFavorites || 'Favorites',
    noFavorites: wrap.dataset.i18nNoFavorites || 'No favorites yet.',
    noHistory: wrap.dataset.i18nNoHistory || 'No history yet.',
    favoriteAdded: wrap.dataset.i18nFavoriteAdded || 'Command added to favorites.',
    alreadyFavorite: wrap.dataset.i18nAlreadyFavorite || 'Already in favorites.',
    removeFavorite: wrap.dataset.i18nRemoveFavorite || 'Remove favorite',
    saveFavorite: wrap.dataset.i18nSaveFavorite || 'Save the current command as favorite'
  };

  var prefs = window.pzPrefs || {
    get: function (_key, fallback) { return fallback; },
    set: function () {}
  };
  var history = prefs.get('rcon.history', []);
  if (!Array.isArray(history)) history = [];
  history = history.filter(function (item) { return typeof item === 'string' && item.trim(); }).slice(-100);
  var favorites = prefs.get('rcon.favorites', []);
  if (!Array.isArray(favorites)) favorites = [];
  favorites = favorites.filter(function (item) { return typeof item === 'string' && item.trim(); });
  var historyIndex = -1;  // -1 = not navigating
  var historyDraft = '';

  function csrfToken() {
    var el = form.querySelector('input[name="csrfmiddlewaretoken"]');
    return el ? el.value : '';
  }

  function atBottom() {
    return (output.scrollHeight - output.scrollTop - output.clientHeight) < 24;
  }

  function appendLine(text, cls) {
    var stick = atBottom();
    var line = document.createElement('span');
    line.className = 'rcon-line' + (cls ? ' ' + cls : '');
    line.textContent = text;   // safe: never innerHTML
    output.appendChild(line);
    if (stick) output.scrollTop = output.scrollHeight;
  }

  function appendBlock(text, cls) {
    // preserve multi-line server output as-is inside one block
    var stick = atBottom();
    var block = document.createElement('span');
    block.className = 'rcon-block' + (cls ? ' ' + cls : '');
    block.textContent = text;
    output.appendChild(block);
    if (stick) output.scrollTop = output.scrollHeight;
  }

  function now() {
    var d = new Date();
    return d.toLocaleTimeString();
  }

  // ---------- history / favorites ----------
  function notify(text, type) {
    if (window.pzToast) window.pzToast(text, type || 'info');
  }

  function renderQuick() {
    var favList = document.getElementById('rcon-favorites-list');
    var histList = document.getElementById('rcon-history-list');
    var favCount = document.getElementById('rcon-favorites-count');
    var histCount = document.getElementById('rcon-history-count');
    if (favCount) favCount.textContent = String(favorites.length);
    if (histCount) histCount.textContent = String(history.length);

    function empty(node, text) {
      var span = document.createElement('span');
      span.className = 'muted small';
      span.textContent = text;
      node.appendChild(span);
    }

    function chip(command, remove) {
      var wrap = document.createElement('span');
      wrap.className = 'rcon-chip';
      var load = document.createElement('button');
      load.type = 'button';
      load.className = 'rcon-chip-cmd';
      load.textContent = command;
      load.title = command;
      load.addEventListener('click', function () {
        input.value = command;
        input.focus();
      });
      wrap.appendChild(load);
      if (remove) {
        var rm = document.createElement('button');
        rm.type = 'button';
        rm.className = 'rcon-chip-remove';
        rm.textContent = '×';
        rm.title = T.removeFavorite;
        rm.setAttribute('aria-label', T.removeFavorite);
        rm.addEventListener('click', function () {
          favorites = favorites.filter(function (item) { return item !== command; });
          prefs.set('rcon.favorites', favorites);
          renderQuick();
        });
        wrap.appendChild(rm);
      } else {
        var star = document.createElement('button');
        star.type = 'button';
        star.className = 'rcon-chip-remove';
        star.textContent = favorites.indexOf(command) === -1 ? '☆' : '★';
        star.title = favorites.indexOf(command) === -1 ? T.saveFavorite : T.alreadyFavorite;
        star.setAttribute('aria-label', star.title);
        star.addEventListener('click', function () { addFavorite(command); });
        wrap.appendChild(star);
      }
      return wrap;
    }

    if (favList) {
      favList.textContent = '';
      if (!favorites.length) empty(favList, T.noFavorites);
      else favorites.forEach(function (command) { favList.appendChild(chip(command, true)); });
    }
    if (histList) {
      histList.textContent = '';
      var recent = history.slice(-40).reverse();
      if (!recent.length) empty(histList, T.noHistory);
      else recent.forEach(function (command) { histList.appendChild(chip(command, false)); });
    }
  }

  function addFavorite(command) {
    command = (command || '').trim();
    if (!command) return;
    if (favorites.indexOf(command) !== -1) {
      notify(T.alreadyFavorite, 'info');
      return;
    }
    favorites.push(command);
    prefs.set('rcon.favorites', favorites);
    renderQuick();
    notify(T.favoriteAdded, 'success');
  }

  function remember(command) {
    command = (command || '').trim();
    if (!command) return;
    if (history[history.length - 1] !== command) history.push(command);
    history = history.slice(-100);
    prefs.set('rcon.history', history);
    renderQuick();
  }

  // ---------- command execution ----------
  function send(command) {
    command = (command || '').trim();
    if (!command) return;

    appendLine('pz> ' + command + '   [' + now() + ']', 'rcon-cmd');
    if (sendBtn) sendBtn.disabled = true;

    var body = new URLSearchParams();
    body.set('command', command);
    body.set('csrfmiddlewaretoken', csrfToken());

    fetch(execUrl, {
      method: 'POST',
      credentials: 'same-origin',
      headers: { 'X-Requested-With': 'XMLHttpRequest', 'X-CSRFToken': csrfToken() },
      body: body
    })
      .then(function (res) { return res.json().catch(function () { return { ok: false, error: T.badResponse }; }); })
      .then(function (d) {
        if (d && d.ok) {
          if (d.output && d.output.length) appendBlock(d.output, 'rcon-response');
          else appendLine(T.noOutput, 'rcon-muted');
        } else {
          appendLine(T.error + ': ' + ((d && d.error) || T.unknownError), 'rcon-error');
        }
      })
      .catch(function (e) { appendLine(T.error + ': ' + e, 'rcon-error'); })
      .finally(function () {
        if (sendBtn) sendBtn.disabled = false;
        refreshStatus();
      });
  }

  form.addEventListener('submit', function (ev) {
    ev.preventDefault();
    var cmd = input.value;
    if (!cmd.trim()) return;
    remember(cmd);
    historyIndex = -1; historyDraft = '';
    input.value = '';
    send(cmd);
  });

  // up/down history navigation
  input.addEventListener('keydown', function (ev) {
    if (ev.key === 'ArrowUp') {
      if (!history.length) return;
      ev.preventDefault();
      if (historyIndex === -1) { historyDraft = input.value; historyIndex = history.length - 1; }
      else if (historyIndex > 0) historyIndex--;
      input.value = history[historyIndex];
    } else if (ev.key === 'ArrowDown') {
      if (historyIndex === -1) return;
      ev.preventDefault();
      if (historyIndex < history.length - 1) { historyIndex++; input.value = history[historyIndex]; }
      else { historyIndex = -1; input.value = historyDraft; }
    }
  });

  if (clearBtn) clearBtn.addEventListener('click', function () {
    output.textContent = '';
    appendLine(T.cleared, 'rcon-muted');
  });

  var favoriteCurrent = document.getElementById('rcon-favorite-current');
  if (favoriteCurrent) favoriteCurrent.addEventListener('click', function () {
    addFavorite(input.value || history[history.length - 1] || '');
  });
  renderQuick();

  // ---------- status ----------
  function setBadge(badgeId, labelId, ok, warn, label) {
    var badge = document.getElementById(badgeId), labelEl = document.getElementById(labelId);
    if (labelEl) labelEl.textContent = label;
    if (badge) {
      badge.classList.toggle('ok', !!ok);
      badge.classList.toggle('warn', !!warn && !ok);
      badge.classList.toggle('danger', !ok && !warn);
    }
  }

  function applyStatus(d) {
    if (!d) return;
    // PZ process
    if (d.pz_stopping) setBadge('rcon-pz-status', 'rcon-pz-status-label', false, true, T.stopping);
    else if (d.pz_starting) setBadge('rcon-pz-status', 'rcon-pz-status-label', false, true, T.starting);
    else if (d.pz_running) setBadge('rcon-pz-status', 'rcon-pz-status-label', true, false, T.running);
    else setBadge('rcon-pz-status', 'rcon-pz-status-label', false, false, T.stopped);

    // RCON login
    if (!d.rcon_enabled) setBadge('rcon-status', 'rcon-status-label', false, true, T.rconDisabled);
    else if (d.connected) setBadge('rcon-status', 'rcon-status-label', true, false, T.connected);
    else setBadge('rcon-status', 'rcon-status-label', false, false, T.disconnected);

    var ep = document.getElementById('rcon-endpoint');
    if (ep && d.endpoint) ep.textContent = d.endpoint;
  }

  function refreshStatus() {
    if (document.hidden) return;
    fetch(statusUrl, { credentials: 'same-origin', headers: { 'X-Requested-With': 'XMLHttpRequest' } })
      .then(function (res) { if (!res.ok) throw new Error('http ' + res.status); return res.json(); })
      .then(applyStatus)
      .catch(function () { /* keep last */ });
  }

  if (window.EventSource && streamUrl) {
    var statusStream = new EventSource(streamUrl);
    statusStream.addEventListener('rcon', function (event) {
      try { applyStatus(JSON.parse(event.data)); } catch (e) { /* ignore */ }
    });
  } else {
    refreshStatus();
    setInterval(refreshStatus, 5000);
  }
})();
