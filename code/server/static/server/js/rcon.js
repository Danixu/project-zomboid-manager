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
    badResponse: wrap.dataset.i18nBadResponse || 'Bad response'
  };

  var history = [];       // submitted commands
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
    // record history (skip consecutive dupes)
    if (history[history.length - 1] !== cmd.trim()) history.push(cmd.trim());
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
