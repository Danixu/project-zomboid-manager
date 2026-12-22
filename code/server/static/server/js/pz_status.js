/* PZ Status page: native RCON stats, history sparklines and runtime tools. */
(function () {
  'use strict';

  var SVG_NS = 'http://www.w3.org/2000/svg';
  var CURRENT_POLL_MS = 10000;
  var HISTORY_POLL_MS = 30000;

  function el(id) { return document.getElementById(id); }
  function setText(id, text) { var node = el(id); if (node) node.textContent = text; }

  var busyCount = 0;
  function setBusy(delta) {
    var root = el('pz-status');
    if (!root) return;
    busyCount = Math.max(0, busyCount + delta);
    root.setAttribute('aria-busy', busyCount ? 'true' : 'false');
  }
  function fmtNum(value) {
    if (value === null || value === undefined || isNaN(value)) return '—';
    return Number(value).toLocaleString();
  }
  function fmtBytes(n) {
    if (n === null || n === undefined || isNaN(n)) return '—';
    var units = ['B', 'KiB', 'MiB', 'GiB', 'TiB'];
    var i = 0; n = Math.abs(n);
    while (n >= 1024 && i < units.length - 1) { n /= 1024; i++; }
    var digits = n >= 100 ? 0 : (n >= 10 ? 1 : 2);
    return n.toFixed(digits) + ' ' + units[i];
  }
  function fmtRate(n) { return fmtBytes(n) + '/s'; }

  var T = {};
  function loadText() {
    var root = el('pz-status');
    var ds = root ? root.dataset : {};
    T = {
      offline: ds.i18nOffline || 'Server stopped.',
      starting: ds.i18nStarting || 'Server starting…',
      stopping: ds.i18nStopping || 'Server stopping…',
      disabled: ds.i18nDisabled || 'RCON is disabled.',
      auth: ds.i18nAuth || 'RCON authentication failed.',
      rcon: ds.i18nRcon || 'RCON error.',
      live: ds.i18nLive || 'Live',
      updated: ds.i18nUpdated || 'updated',
      noData: ds.i18nNoData || 'No samples yet.',
      samples: ds.i18nSamples || 'samples',
      error: ds.i18nError || 'Could not load PZ statistics.',
      checking: ds.i18nChecking || 'Checking mods…',
      failed: ds.i18nFailed || 'Could not check mods.',
      noOptions: ds.i18nNoOptions || 'No options match the filter.',
    compareDifferent: ds.i18nCompareDifferent || 'Different',
    compareMissing: ds.i18nCompareMissing || 'Only in INI',
    compareRuntimeOnly: ds.i18nCompareRuntimeOnly || 'Only in runtime',
    compareMatching: ds.i18nCompareMatching || 'matching',
    compareSummary: ds.i18nCompareSummary || 'Differences: {different} · Only in INI: {missing} · Only in runtime: {runtime} · Matching: {matching}',
    compareNoDifferences: ds.i18nCompareNoDifferences || 'No differences found.',
    compareEmptyIni: ds.i18nCompareEmptyIni || 'The saved server INI is empty or does not exist.',
    compareLoading: ds.i18nCompareLoading || 'Loading…',
    compareError: ds.i18nCompareError || 'Could not compare the configuration.',
    updateChecking: ds.i18nUpdateChecking || 'Checking for updates…',
    updateAvailable: ds.i18nUpdateAvailable || 'Update available: {installed} → {published}',
    updateCurrent: ds.i18nUpdateCurrent || 'Up to date ({build})',
    updateError: ds.i18nUpdateError || 'Could not check for updates',
    updateConfirm: ds.i18nUpdateConfirm || 'Update the PZ server now? It must be stopped. This can take several minutes.',
    updateStarted: ds.i18nUpdateStarted || 'Update started. This can take several minutes.',
    updateProgress: ds.i18nUpdateProgress || 'Updating…',
    updateDone: ds.i18nUpdateDone || 'Update finished. Restart Project Zomboid to use the new build.',
    updateFailed: ds.i18nUpdateFailed || 'Update failed',
    updateServerRunning: ds.i18nUpdateServerRunning || 'Stop the Project Zomboid server before updating.'
    };
  }

  // ---------- sparkline ----------
  function svgNode(tag, attrs) {
    var node = document.createElementNS(SVG_NS, tag);
    for (var key in attrs) {
      if (Object.prototype.hasOwnProperty.call(attrs, key)) node.setAttribute(key, attrs[key]);
    }
    return node;
  }

  function drawSpark(svg, values, id) {
    if (!svg) return;
    var W = 100, H = 32, pad = 2;
    while (svg.firstChild) svg.removeChild(svg.firstChild);
    var points = (values || []).filter(function (v) { return v !== null && !isNaN(v); });
    if (!points.length) return;
    var min = Math.min.apply(null, points);
    var max = Math.max.apply(null, points);
    if (max === min) { max = min + 1; min = min - 1; }
    var range = max - min;
    function x(i, n) { return n <= 1 ? W / 2 : pad + (i / (n - 1)) * (W - 2 * pad); }
    function y(v) { return H - pad - ((v - min) / range) * (H - 2 * pad); }

    var gradId = 'pz-spark-grad-' + id;
    var defs = svgNode('defs');
    var grad = svgNode('linearGradient', { id: gradId, x1: '0', y1: '0', x2: '0', y2: '1' });
    grad.appendChild(svgNode('stop', { offset: '0%', 'stop-color': 'currentColor', 'stop-opacity': '0.28' }));
    grad.appendChild(svgNode('stop', { offset: '100%', 'stop-color': 'currentColor', 'stop-opacity': '0' }));
    defs.appendChild(grad);
    svg.appendChild(defs);
    svg.appendChild(svgNode('line', { x1: '0', x2: W, y1: H - pad, y2: H - pad, 'class': 'spark-baseline' }));

    var n = points.length;
    var line = points.map(function (v, i) { return x(i, n).toFixed(2) + ',' + y(v).toFixed(2); });
    var d = 'M' + line.join(' L');
    svg.appendChild(svgNode('path', {
      d: d + ' L' + x(n - 1, n).toFixed(2) + ',' + (H - pad) +
        ' L' + x(0, n).toFixed(2) + ',' + (H - pad) + ' Z',
      'class': 'spark-area', fill: 'url(#' + gradId + ')', stroke: 'none'
    }));
    svg.appendChild(svgNode('path', { d: d, 'class': 'spark-line', fill: 'none' }));
    svg.appendChild(svgNode('circle', {
      cx: x(n - 1, n).toFixed(2), cy: y(points[n - 1]).toFixed(2),
      r: '1.4', 'class': 'spark-line spark-dot', fill: 'currentColor', stroke: 'none'
    }));
  }

  function series(rows, key) {
    return (rows || []).map(function (row) { return row[key]; });
  }

  // ---------- rendering ----------
  function setBadge(kind, label) {
    var badge = el('pz-live-badge');
    var text = el('pz-live-label');
    if (badge) badge.className = 'badge ' + kind;
    if (text) text.textContent = label;
  }

  function renderCurrent(payload) {
    var root = el('pz-status');
    if (!root) return;
    if (!payload || !payload.ok) {
      var code = (payload && payload.error) || 'rcon';
      var message = T[code] || T.rcon;
      var kind = (code === 'starting' || code === 'stopping' || code === 'disabled') ? 'warn' : 'danger';
      setBadge(kind, message);
      setText('pz-updated', '');
      return;
    }
    var s = payload.summary || {};
    setBadge('ok', T.live);
    setText('pz-updated', T.updated + ' ' + new Date().toLocaleTimeString());

    setText('pz-players-value', fmtNum(s.players));
    setText('pz-players-sub', '');
    setText('pz-zombies-value', fmtNum(s.zombies_total));
    setText('pz-zombies-sub', fmtNum(s.zombies_simulated) + ' ' + (root.dataset.i18nSimulated || 'simulated'));
    setText('pz-cells-value', fmtNum(s.loaded_cells));
    setText('pz-cells-sub', fmtNum(s.animals_instances) + ' ' + (root.dataset.i18nAnimals || 'animals'));
    setText('pz-fps-value', (Math.round((s.fps || 0) * 10) / 10).toString());
    setText('pz-fps-sub', (Math.round((s.update_period_ms || 0) * 100) / 100) + ' ms');
    setText('pz-mem-value', fmtNum(Math.round(s.memory_used_mb || 0)));
    setText('pz-mem-sub', (root.dataset.i18nOf || 'of') + ' ' + fmtNum(Math.round(s.memory_max_mb || 0)) + ' MB');
    setText('pz-net-rx', fmtRate(s.net_rx_bps));
    setText('pz-net-tx', fmtRate(s.net_tx_bps));
    setText('pz-net-sub', '↓ ' + fmtBytes(s.net_rx_bps) + '/s · ↑ ' + fmtBytes(s.net_tx_bps) + '/s');
    setText('pz-loss-value', (Math.round((s.packet_loss || 0) * 100) / 100).toString());
    setText('pz-loss-sub', '');
    setText('pz-zsim-value', fmtNum(s.zombies_simulated));
    setText('pz-zsim-sub', fmtNum(s.zombies_loaded) + ' ' + (root.dataset.i18nLoaded || 'loaded'));

    setText('pz-kills', fmtNum(s.kills_today));
    setText('pz-deaths', fmtNum(s.player_deaths_today));
    setText('pz-zombified', fmtNum(s.zombified_today));
    setText('pz-burned', fmtNum(s.burned_corpses_today));

    var worldgen = el('pz-worldgen');
    if (worldgen) worldgen.textContent = payload.worldgen || '—';
  }

  function renderHistory(payload) {
    var rows = (payload && payload.series) || [];
    drawSpark(el('pz-spark-players'), series(rows, 'players'), 'players');
    drawSpark(el('pz-spark-zombies'), series(rows, 'zombies'), 'zombies');
    drawSpark(el('pz-spark-fps'), series(rows, 'fps'), 'fps');
    drawSpark(el('pz-spark-mem'), series(rows, 'mem'), 'mem');
    var foot = el('pz-history-foot');
    var sampling = el('pz-sampling');
    if (sampling && payload) sampling.textContent = (payload.interval_seconds || '—') + ' s';
    if (foot) {
      if (!rows.length) {
        foot.textContent = T.noData;
      } else {
        foot.textContent = (payload.minutes || 60) + ' min · ' +
          (payload.samples || rows.length) + ' ' + (T.samples || 'samples') +
          ' · ' + new Date().toLocaleTimeString();
      }
    }
  }

  // ---------- fetch ----------
  function fetchJSON(url, options) {
    return fetch(url, Object.assign({
      credentials: 'same-origin',
      headers: { 'X-Requested-With': 'XMLHttpRequest' }
    }, options || {})).then(function (res) {
      if (!res.ok) throw new Error('http ' + res.status);
      return res.json();
    });
  }

  function refreshCurrent() {
    var root = el('pz-status');
    if (!root || document.hidden) return;
    setBusy(1);
    fetchJSON(root.dataset.dataUrl).then(renderCurrent).catch(function () {
      setBadge('danger', T.error);
    }).finally(function () { setBusy(-1); });
  }

  function refreshHistory() {
    var root = el('pz-status');
    if (!root) return;
    var range = el('pz-history-range');
    var minutes = range ? (parseInt(range.value, 10) || 60) : 60;
    setBusy(1);
    fetchJSON(root.dataset.historyUrl + '?minutes=' + minutes + '&points=180')
      .then(renderHistory)
      .catch(function () { /* keep last graph */ })
      .finally(function () { setBusy(-1); });
  }

  // ---------- options dialog ----------
  var optionsLoaded = false;
  var optionsData = [];
  var compareLoaded = false;

  function renderOptions() {
    var search = (el('pz-options-search') && el('pz-options-search').value || '').toLowerCase();
    var body = el('pz-options-body');
    if (!body) return;
    while (body.firstChild) body.removeChild(body.firstChild);
    var rows = optionsData.filter(function (item) {
      return !search || item.key.toLowerCase().indexOf(search) !== -1 ||
        item.value.toLowerCase().indexOf(search) !== -1;
    });
    if (!rows.length) {
      var empty = document.createElement('tr');
      var cell = document.createElement('td');
      cell.colSpan = 2;
      cell.className = 'muted';
      cell.textContent = T.noOptions;
      empty.appendChild(cell);
      body.appendChild(empty);
      return;
    }
    rows.forEach(function (item) {
      var tr = document.createElement('tr');
      var key = document.createElement('td');
      key.className = 'pz-option-key';
      key.textContent = item.key;
      var value = document.createElement('td');
      value.className = 'pz-option-value';
      value.textContent = item.value;
      tr.appendChild(key);
      tr.appendChild(value);
      body.appendChild(tr);
    });
  }

  function openOptions() {
    var dialog = el('pz-options-dialog');
    if (!dialog) return;
    if (typeof dialog.showModal === 'function') dialog.showModal();
    else dialog.setAttribute('open', 'open');
    if (optionsLoaded) return;
    var root = el('pz-status');
    fetchJSON(root.dataset.optionsUrl).then(function (payload) {
      if (payload.ok) {
        optionsLoaded = true;
        optionsData = payload.options || [];
        renderOptions();
      } else {
        optionsData = [];
        renderOptions();
        var note = el('pz-runtime-note');
        if (note) note.textContent = T[payload.error] || T.error;
      }
    }).catch(function () {
      var note = el('pz-runtime-note');
      if (note) note.textContent = T.error;
    });
  }

  function renderCompare(payload) {
    var summary = el('pz-compare-summary');
    var body = el('pz-compare-body');
    if (!body) return;
    while (body.firstChild) body.removeChild(body.firstChild);
    var counts = payload.counts || {};
    if (summary) {
      summary.textContent = T.compareSummary
        .replace('{different}', counts.different || 0)
        .replace('{missing}', counts.missing || 0)
        .replace('{runtime}', counts.runtime_only || 0)
        .replace('{matching}', counts.matching || 0);
    }
    var rows = payload.rows || [];
    if (!rows.length) {
      var empty = document.createElement('tr');
      var cell = document.createElement('td');
      cell.colSpan = 4; cell.className = 'muted'; cell.textContent = T.compareNoDifferences;
      empty.appendChild(cell); body.appendChild(empty);
      return;
    }
    var labels = {
      different: { text: T.compareDifferent, cls: 'warn' },
      missing: { text: T.compareMissing, cls: 'danger' },
      runtime_only: { text: T.compareRuntimeOnly, cls: 'ok' }
    };
    rows.forEach(function (row) {
      var tr = document.createElement('tr');
      var key = document.createElement('td'); key.className = 'pz-option-key'; key.textContent = row.key;
      var ini = document.createElement('td'); ini.className = 'pz-option-value'; ini.textContent = row.ini || '—';
      var runtime = document.createElement('td'); runtime.className = 'pz-option-value'; runtime.textContent = row.runtime || '—';
      var status = document.createElement('td');
      var label = labels[row.status] || { text: row.status, cls: '' };
      var badge = document.createElement('span'); badge.className = 'badge ' + label.cls; badge.textContent = label.text;
      status.appendChild(badge);
      tr.appendChild(key); tr.appendChild(ini); tr.appendChild(runtime); tr.appendChild(status);
      body.appendChild(tr);
    });
  }

  function openCompare() {
    var dialog = el('pz-compare-dialog');
    if (!dialog) return;
    if (typeof dialog.showModal === 'function') dialog.showModal();
    else dialog.setAttribute('open', 'open');
    if (compareLoaded) return;
    var root = el('pz-status');
    var summary = el('pz-compare-summary');
    var body = el('pz-compare-body');
    if (summary) summary.textContent = T.compareLoading;
    if (body) {
      while (body.firstChild) body.removeChild(body.firstChild);
      var tr = document.createElement('tr');
      var td = document.createElement('td'); td.colSpan = 4; td.className = 'muted'; td.textContent = T.compareLoading;
      tr.appendChild(td); body.appendChild(tr);
    }
    fetchJSON(root.dataset.compareUrl).then(function (payload) {
      if (payload.ok) {
        compareLoaded = true;
        renderCompare(payload);
      } else {
        if (summary) summary.textContent = payload.error === 'ini-empty' ? T.compareEmptyIni : (T[payload.error] || T.compareError);
      }
    }).catch(function () {
      if (summary) summary.textContent = T.compareError;
    });
  }

  function checkUpdate() {
    var root = el('pz-status');
    var button = el('pz-check-update');
    var applyBtn = el('pz-apply-update');
    var output = el('pz-update');
    if (!root || !output) return;
    output.classList.remove('is-warn');
    output.textContent = T.updateChecking || '…';
    if (button) button.disabled = true;
    fetchJSON(root.dataset.updateUrl).then(function (payload) {
      if (applyBtn) applyBtn.hidden = true;
      if (payload.checking) {
        output.textContent = T.updateChecking || '…';
        window.setTimeout(checkUpdate, 3000);
        return;
      }
      if (!payload.ok) {
        output.textContent = T.updateError || '—';
        return;
      }
      if (payload.update_available) {
        output.textContent = (T.updateAvailable
          .replace('{installed}', payload.installed || '—')
          .replace('{published}', payload.published || '—')) || '—';
        output.classList.add('is-warn');
        if (applyBtn) applyBtn.hidden = false;
      } else {
        output.textContent = (T.updateCurrent
          .replace('{build}', payload.published || payload.installed || '—')) || '—';
      }
    }).catch(function () {
      output.textContent = T.updateError || '—';
    }).finally(function () {
      if (!output.textContent) output.textContent = '—';
      if (button) button.disabled = false;
    });
  }

  function renderUpdateOutput(update) {
    var pre = el('pz-update-output');
    if (!pre) return;
    var text = (update && update.output) || '';
    pre.hidden = !text;
    pre.textContent = text;
  }

  function showUpdateFailure(update) {
    var applyBtn = el('pz-apply-update');
    if (applyBtn) applyBtn.hidden = false;
    var output = el('pz-update');
    if (output) {
      output.textContent = T.updateFailed +
        (update && update.error ? ' (' + update.error + ')' : '');
    }
  }

  function pollUpdateProgress() {
    var root = el('pz-status');
    var output = el('pz-update');
    if (!root) return;
    fetchJSON(root.dataset.updateProgressUrl).then(function (payload) {
      var update = (payload && payload.update) || {};
      renderUpdateOutput(update);
      if (update.running) {
        if (output) output.textContent = T.updateProgress;
        window.setTimeout(pollUpdateProgress, 5000);
        return;
      }
      if (update.ok) {
        if (output) output.textContent = T.updateDone;
        if (window.pzToast) window.pzToast(T.updateDone, 'success');
      } else {
        showUpdateFailure(update);
        if (window.pzToast) window.pzToast(T.updateFailed, 'error');
      }
    }).catch(function () {
      window.setTimeout(pollUpdateProgress, 5000);
    });
  }

  function restoreUpdate() {
    var root = el('pz-status');
    var output = el('pz-update');
    if (!root || !root.dataset.updateProgressUrl) {
      checkUpdate();
      return;
    }
    fetchJSON(root.dataset.updateProgressUrl).then(function (payload) {
      var update = (payload && payload.update) || {};
      renderUpdateOutput(update);
      if (update.running) {
        var applyBtn = el('pz-apply-update');
        if (applyBtn) applyBtn.hidden = true;
        if (output) output.textContent = T.updateProgress;
        pollUpdateProgress();
      } else if (update.finished_at && update.ok) {
        if (output) output.textContent = T.updateDone;
      } else if (update.finished_at) {
        showUpdateFailure(update);
      } else {
        checkUpdate();
      }
    }).catch(function () {
      checkUpdate();
    });
  }

  function applyUpdate() {
    var root = el('pz-status');
    var button = el('pz-apply-update');
    var output = el('pz-update');
    if (!root || !button) return;
    if (!window.confirm(T.updateConfirm)) return;
    var form = el('pz-csrf');
    var token = form ? form.querySelector('input[name="csrfmiddlewaretoken"]') : null;
    var csrf = token ? token.value : '';
    if (window.pzLoading) window.pzLoading.set(button, true);
    else button.disabled = true;
    if (output) output.textContent = T.updateStarted;
    fetch(root.dataset.installUpdateUrl, {
      method: 'POST',
      credentials: 'same-origin',
      headers: {
        'X-CSRFToken': csrf,
        'X-Requested-With': 'XMLHttpRequest'
      },
      body: new URLSearchParams({ csrfmiddlewaretoken: csrf })
    }).then(function (res) {
      return res.json().then(function (payload) { return { payload: payload, status: res.status }; });
    }).then(function (result) {
      var payload = result.payload || {};
      if (!payload.ok) {
        if (output) {
          output.textContent = payload.error === 'server-running'
            ? T.updateServerRunning : T.updateFailed;
        }
        return;
      }
      button.hidden = true;
      renderUpdateOutput(payload.update || {});
      if (output) output.textContent = T.updateProgress;
      pollUpdateProgress();
    }).catch(function () {
      if (output) output.textContent = T.updateFailed;
    }).finally(function () {
      if (window.pzLoading) window.pzLoading.set(button, false);
      else button.disabled = false;
    });
  }

  function checkMods() {
    var root = el('pz-status');
    var button = el('pz-check-mods');
    var note = el('pz-runtime-note');
    if (!root || !button) return;
    button.disabled = true;
    var old = button.textContent;
    button.textContent = T.checking;
    if (note) note.textContent = '';
    var form = el('pz-csrf');
    var token = form ? form.querySelector('input[name="csrfmiddlewaretoken"]') : null;
    fetchJSON(root.dataset.checkModsUrl, {
      method: 'POST',
      headers: {
        'X-CSRFToken': token ? token.value : '',
        'X-Requested-With': 'XMLHttpRequest'
      }
    }).then(function (payload) {
      if (note) note.textContent = payload.message || '';
    }).catch(function () {
      if (note) note.textContent = T.failed;
    }).finally(function () {
      button.disabled = false;
      button.textContent = old;
    });
  }

  function init() {
    var root = el('pz-status');
    if (!root) return;
    loadText();
    var prefs = window.pzPrefs || { get: function (_k, d) { return d; }, set: function () {} };
    var range = el('pz-history-range');
    var stream = null;
    function connectStream() {
      if (!window.EventSource || !root.dataset.streamUrl) return false;
      if (stream) stream.close();
      var url = root.dataset.streamUrl;
      if (range) {
        url += '?minutes=' + encodeURIComponent(range.value || '60');
      }
      stream = new EventSource(url);
      stream.addEventListener('current', function (event) {
        try { renderCurrent(JSON.parse(event.data)); } catch (e) { /* ignore */ }
      });
      stream.addEventListener('history', function (event) {
        try { renderHistory(JSON.parse(event.data)); } catch (e) { /* ignore */ }
      });
      return true;
    }
    if (range) {
      var savedRange = prefs.get('pz.status.range', '');
      var hasRange = Array.prototype.some.call(
        range.options,
        function (option) { return option.value === savedRange; }
      );
      if (hasRange) range.value = savedRange;
      range.addEventListener('change', function () {
        prefs.set('pz.status.range', range.value);
        if (!connectStream()) refreshHistory();
      });
    }
    var optionsBtn = el('pz-show-options');
    if (optionsBtn) optionsBtn.addEventListener('click', openOptions);
    var compareBtn = el('pz-compare-options');
    if (compareBtn) compareBtn.addEventListener('click', openCompare);
    var updateBtn = el('pz-check-update');
    if (updateBtn) updateBtn.addEventListener('click', checkUpdate);
    var applyUpdateBtn = el('pz-apply-update');
    if (applyUpdateBtn) applyUpdateBtn.addEventListener('click', applyUpdate);
    var checkBtn = el('pz-check-mods');
    if (checkBtn) checkBtn.addEventListener('click', checkMods);
    var search = el('pz-options-search');
    if (search) {
      search.addEventListener('input', renderOptions);
      search.addEventListener('keydown', function (event) {
        if (event.key === 'Enter') event.preventDefault();
      });
    }

    setText('pz-history-foot', '…');
    restoreUpdate();
    if (!connectStream()) {
      refreshCurrent();
      refreshHistory();
      window.setInterval(refreshCurrent, CURRENT_POLL_MS);
      window.setInterval(refreshHistory, HISTORY_POLL_MS);
    }
  }

  if (document.readyState === 'loading') {
    document.addEventListener('DOMContentLoaded', init);
  } else {
    init();
  }
})();
