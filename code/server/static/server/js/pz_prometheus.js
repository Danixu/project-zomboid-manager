/* JVM / Prometheus card for the PZ Status page. */
(function () {
  'use strict';
  var root = document.getElementById('pz-prometheus');
  if (!root) return;
  var ds = root.dataset;
  var streamUrl = ds.streamUrl;
  var T = {
    disabled: ds.i18nDisabled || 'Prometheus is disabled.',
    unreachable: ds.i18nUnreachable || 'Prometheus endpoint is not reachable.',
    empty: ds.i18nEmpty || 'The Prometheus endpoint returned no metrics.',
    max: ds.i18nMax || 'max',
    samples: ds.i18nSamples || 'samples',
    settings: ds.i18nSettings || 'Application settings',
    zombies: ds.i18nZombies || 'zombies',
    daemon: ds.i18nDaemon || 'daemon',
    disabledBadge: ds.i18nDisabledBadge || 'Disabled',
    emptyBadge: ds.i18nEmptyBadge || 'Empty',
    offlineBadge: ds.i18nOfflineBadge || 'Offline',
    prometheus: ds.i18nPrometheus || 'Prometheus'
  };
  var badge = document.getElementById('prom-badge');
  var badgeLabel = document.getElementById('prom-badge-label');
  var note = document.getElementById('prom-note');
  var grid = document.getElementById('prom-grid');
  var samplesEl = document.getElementById('prom-samples');
  var updatedEl = document.getElementById('prom-updated');

  function setText(id, text) { var n = document.getElementById(id); if (n) n.textContent = text; }
  function fmt(n, digits) {
    if (n === null || n === undefined || isNaN(n)) return '—';
    return Number(n).toLocaleString(undefined, { maximumFractionDigits: digits === undefined ? 1 : digits });
  }
  function mb(bytes) {
    if (bytes === null || bytes === undefined || isNaN(bytes)) return '—';
    return fmt(bytes / 1024 / 1024, 0);
  }
  function setBadge(kind, label) {
    if (badge) badge.className = 'badge ' + kind;
    if (badgeLabel) badgeLabel.textContent = label;
  }
  function showNote(message, withLink) {
    if (!note) return;
    note.hidden = false;
    note.textContent = message + ' ';
    if (withLink && ds.canConfig === '1') {
      var link = document.createElement('a');
      link.href = ds.settingsUrl;
      link.textContent = T.settings;
      note.appendChild(link);
    }
  }

  function render(payload) {
    if (!payload || !payload.ok) {
      if (grid) grid.hidden = true;
      if (samplesEl) samplesEl.textContent = '';
      if (updatedEl) updatedEl.textContent = '';
      if (payload && payload.error === 'disabled') {
        setBadge('warn', T.disabledBadge);
        showNote(T.disabled, true);
      } else if (payload && payload.error === 'empty') {
        setBadge('warn', T.emptyBadge);
        showNote(T.empty, false);
      } else {
        setBadge('danger', T.offlineBadge);
        showNote(T.unreachable, true);
      }
      return;
    }
    var m = payload.metrics || {};
    if (note) note.hidden = true;
    if (grid) grid.hidden = false;
    setBadge('ok', T.prometheus);
    if (updatedEl) updatedEl.textContent = new Date().toLocaleTimeString();

    setText('prom-heap', mb(m.heap_used_bytes));
    setText('prom-heap-sub', (m.heap_max_bytes ? T.max + ' ' + mb(m.heap_max_bytes) + ' MB' : ''));
    setText('prom-gc', fmt(m.gc_count, 0));
    setText('prom-gc-sub', '');
    setText('prom-gc-time', fmt(m.gc_seconds, 2));
    setText('prom-gc-time-sub', '');
    setText('prom-threads', fmt(m.threads, 0));
    setText('prom-threads-sub', m.daemon_threads !== null && m.daemon_threads !== undefined ? fmt(m.daemon_threads, 0) + ' ' + T.daemon : '');
    setText('prom-classes', fmt(m.classes_loaded, 0));
    setText('prom-classes-sub', '');
    setText('prom-cpu', fmt(m.process_cpu_seconds, 1));
    setText('prom-cpu-sub', '');
    setText('prom-rss', mb(m.process_rss_bytes));
    setText('prom-rss-sub', '');
    setText('prom-fds', fmt(m.open_fds, 0));
    setText('prom-fds-sub', m.max_fds ? T.max + ' ' + fmt(m.max_fds, 0) : '');
    if (samplesEl) {
      var version = (payload.pz_info && payload.pz_info.version) ? ' · v' + payload.pz_info.version : '';
      samplesEl.textContent = (payload.samples || 0) + ' ' + T.samples + version;
    }
  }

  function refresh() {
    if (document.hidden) return;
    fetch(ds.url, {
      credentials: 'same-origin',
      headers: { 'X-Requested-With': 'XMLHttpRequest' }
    }).then(function (res) {
      if (!res.ok) throw new Error('http ' + res.status);
      return res.json();
    }).then(render).catch(function () {
      render({ ok: false, error: 'unreachable' });
    });
  }

  if (window.EventSource && streamUrl) {
    var stream = new EventSource(streamUrl);
    stream.addEventListener('prometheus', function (event) {
      try { render(JSON.parse(event.data)); } catch (e) { /* ignore */ }
    });
  } else {
    refresh();
    window.setInterval(refresh, 10000);
  }
})();
