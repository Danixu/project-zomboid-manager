/* System-performance card (home page).
 *
 * Vanilla JS + inline SVG sparklines; no external assets. Reads JSON from
 * server:system-metrics + server:system-metrics-history. All dynamic text is
 * set via textContent (never innerHTML) — safe against injection.
 */
(function () {
  'use strict';

  var SVG_NS = 'http://www.w3.org/2000/svg';
  var HISTORY_POINTS = 180;
  var CURRENT_POLL_MS = 5000;
  var HISTORY_POLL_MS = 30000;

  function root() { return document.getElementById('system-metrics'); }
  function el(id) { return document.getElementById(id); }

  var busyCount = 0;
  function setBusy(delta) {
    var r = root();
    if (!r) return;
    busyCount = Math.max(0, busyCount + delta);
    r.setAttribute('aria-busy', busyCount ? 'true' : 'false');
  }

  // ---------- formatting ----------
  function fmtPct(v) { return (Math.round((v || 0) * 10) / 10).toString(); }

  function fmtBytes(n) {
    if (n === null || n === undefined || isNaN(n)) return '—';
    var units = ['B', 'KiB', 'MiB', 'GiB', 'TiB', 'PiB'];
    var i = 0;
    n = Math.abs(n);
    while (n >= 1024 && i < units.length - 1) { n /= 1024; i++; }
    var digits = n >= 100 ? 0 : (n >= 10 ? 1 : 2);
    return n.toFixed(digits) + ' ' + units[i];
  }

  function fmtRate(n) { return fmtBytes(n) + '/s'; }

  // ---------- sparkline ----------
  function svgNode(tag, attrs) {
    var node = document.createElementNS(SVG_NS, tag);
    for (var k in attrs) { if (Object.prototype.hasOwnProperty.call(attrs, k)) node.setAttribute(k, attrs[k]); }
    return node;
  }

  function drawSpark(svg, values, opts) {
    opts = opts || {};
    if (!svg) return;
    var W = 100, H = 32, pad = 2;
    while (svg.firstChild) svg.removeChild(svg.firstChild);

    var lists = [values];
    if (opts.second) lists.push(opts.second);

    var min = Infinity, max = -Infinity, count = 0;
    lists.forEach(function (list) {
      (list || []).forEach(function (v) {
        if (v === null || isNaN(v)) return;
        if (v < min) min = v; if (v > max) max = v; count++;
      });
    });
    if (!count) return;
    if (opts.zeroBaseline && min > 0) min = 0;
    if (max === min) { max = min + 1; min = min - 1; }
    var range = max - min;

    function x(i, n) { return n <= 1 ? W / 2 : pad + (i / (n - 1)) * (W - 2 * pad); }
    function y(v) { return H - pad - ((v - min) / range) * (H - 2 * pad); }

    if (!opts.second) {
      var gradId = 'spark-grad-' + (opts.id || 'x');
      var defs = svgNode('defs');
      var grad = svgNode('linearGradient', { id: gradId, x1: '0', y1: '0', x2: '0', y2: '1' });
      grad.appendChild(svgNode('stop', { offset: '0%', 'stop-color': 'currentColor', 'stop-opacity': '0.28' }));
      grad.appendChild(svgNode('stop', { offset: '100%', 'stop-color': 'currentColor', 'stop-opacity': '0' }));
      defs.appendChild(grad);
      svg.appendChild(defs);
    }

    svg.appendChild(svgNode('line', {
      x1: '0', x2: W, y1: H - pad, y2: H - pad, 'class': 'spark-baseline'
    }));

    lists.forEach(function (list, li) {
      var pts = (list || []).filter(function (v) { return v !== null && !isNaN(v); });
      if (!pts.length) return;
      var n = pts.length;
      var line = pts.map(function (v, i) { return x(i, n).toFixed(2) + ',' + y(v).toFixed(2); });
      var d = 'M' + line.join(' L');
      var cls = li === 0 ? (opts.clsA || 'spark-line') : (opts.clsB || 'spark-line spark-line-b');

      if (!opts.second) {
        svg.appendChild(svgNode('path', {
          d: d + ' L' + x(n - 1, n).toFixed(2) + ',' + (H - pad) + ' L' + x(0, n).toFixed(2) + ',' + (H - pad) + ' Z',
          'class': 'spark-area', fill: 'url(#' + 'spark-grad-' + (opts.id || 'x') + ')', stroke: 'none'
        }));
      }
      svg.appendChild(svgNode('path', { d: d, 'class': cls, fill: 'none' }));

      var last = pts[n - 1];
      svg.appendChild(svgNode('circle', {
        cx: x(n - 1, n).toFixed(2), cy: y(last).toFixed(2), r: '1.4', 'class': cls + ' spark-dot', fill: 'currentColor', stroke: 'none'
      }));
    });
  }

  function series(values, key) {
    return (values || []).map(function (s) { return s[key]; });
  }

  // ---------- hover tooltip ----------
  var tipEl = null;
  function ensureTip() {
    if (!tipEl) {
      tipEl = document.createElement('div');
      tipEl.className = 'spark-tip';
      tipEl.hidden = true;
      document.body.appendChild(tipEl);
    }
    return tipEl;
  }
  function hideTip() {
    if (tipEl) tipEl.hidden = true;
  }
  function clearGuide(svg) {
    var guides = svg.querySelectorAll('.spark-guide');
    Array.prototype.forEach.call(guides, function (g) { g.parentNode.removeChild(g); });
  }
  function showTip(text, x, y) {
    var tip = ensureTip();
    tip.textContent = text;
    tip.style.left = (x + 12) + 'px';
    tip.style.top = (y - 8) + 'px';
    tip.hidden = false;
  }
  function attachHover(svg, metric) {
    if (!svg) return;
    svg.addEventListener('mousemove', function (event) {
      var data = svg._series || [];
      if (!data.length) return;
      var rect = svg.getBoundingClientRect();
      var frac = (event.clientX - rect.left) / rect.width;
      var index = Math.round(frac * (data.length - 1));
      index = Math.max(0, Math.min(data.length - 1, index));
      var point = data[index];
      if (!point) return;

      clearGuide(svg);
      var x = 2 + (data.length <= 1 ? 48 : (index / (data.length - 1)) * 96);
      svg.appendChild(svgNode('line', {
        x1: x, x2: x, y1: 2, y2: 30, 'class': 'spark-guide'
      }));

      var time = '';
      try { time = new Date((point.t || 0) * 1000).toLocaleTimeString(); } catch (e) { /* ignore */ }
      var text = metric === 'net'
        ? time + ' · ↓ ' + fmtRate(point.rx) + ' · ↑ ' + fmtRate(point.tx)
        : time + ' · ' + T[metric] + ' ' + fmtPct(point[metric]) + '%';
      showTip(text, event.clientX, event.clientY);
    });
    svg.addEventListener('mouseleave', function () {
      clearGuide(svg);
      hideTip();
    });
  }

  // ---------- rendering ----------
  var T = {};

  function setText(id, text) { var n = el(id); if (n) n.textContent = text; }

  function setLevel(id, value, warn, critical) {
    var n = el(id);
    if (!n) return;
    n.classList.toggle('is-warn', value >= warn && value < critical);
    n.classList.toggle('is-critical', value >= critical);
  }

  function rangeLabel(minutes) {
    if (minutes === 15) return T.min15;
    if (minutes === 60) return T.hour1;
    if (minutes === 360) return T.hours6;
    if (minutes === 1440) return T.hours24;
    return minutes + 'm';
  }

  function renderCurrent(d) {
    if (!d) return;
    var cpu = d.cpu || {}, mem = d.memory || {}, disk = d.disk || {}, net = d.network || {};

    var scope = el('metrics-scope'), scopeLabel = el('metrics-scope-label');
    if (scopeLabel) scopeLabel.textContent = d.container ? T.container : T.native;
    if (scope) {
      scope.classList.toggle('ok', !!d.container);
      scope.title = d.container ? T.container : T.native;
    }

    setText('metric-cpu-value', fmtPct(cpu.percent));
    var cores = cpu.effective || cpu.count;
    var cpuSub = cores ? (fmtPct(cores) + ' ' + T.cores) : '';
    if (cpu.load_average && cpu.load_average.length === 3) {
      cpuSub += (cpuSub ? ' · ' : '') + T.load + ' ' + cpu.load_average.map(function (v) { return (Math.round(v * 100) / 100); }).join(' / ');
    }
    setText('metric-cpu-sub', cpuSub);
    setLevel('metric-cpu-value', cpu.percent, 80, 95);

    setText('metric-mem-value', fmtPct(mem.percent));
    setText('metric-mem-sub',
      fmtBytes(mem.used_bytes) + ' ' + T.used + ' ' + T.of + ' ' + fmtBytes(mem.total_bytes) +
      (mem.available_bytes !== undefined ? ' · ' + fmtBytes(mem.available_bytes) + ' ' + T.free : ''));
    setLevel('metric-mem-value', mem.percent, 80, 95);

    setText('metric-disk-value', fmtPct(disk.percent));
    setText('metric-disk-sub',
      fmtBytes(disk.used_bytes) + ' ' + T.used + ' ' + T.of + ' ' + fmtBytes(disk.total_bytes) +
      ' · ' + fmtBytes(disk.free_bytes) + ' ' + T.free + (disk.path ? ' · ' + disk.path : ''));
    setLevel('metric-disk-value', disk.percent, 85, 95);

    setText('metric-net-rx', fmtRate(net.rx_bytes_per_sec));
    setText('metric-net-tx', fmtRate(net.tx_bytes_per_sec));
    setText('metric-net-sub', T.received + ' ' + fmtBytes(net.rx_total_bytes) + ' · ' + T.sent + ' ' + fmtBytes(net.tx_total_bytes));
  }

  function renderRangeStats(stats) {
    stats = stats || {};
    function pctRange(key) {
      var s = stats[key];
      if (!s) return '';
      return T.min + ' ' + fmtPct(s.min) + '% · ' + T.avg + ' ' + fmtPct(s.avg) + '% · ' + T.max + ' ' + fmtPct(s.max) + '%';
    }
    setText('metric-cpu-range', pctRange('cpu'));
    setText('metric-mem-range', pctRange('mem'));
    setText('metric-disk-range', pctRange('disk'));
    var rx = stats.rx, tx = stats.tx;
    setText('metric-net-range', (rx || tx)
      ? T.avg + ' ↓ ' + fmtRate(rx && rx.avg) + ' · ↑ ' + fmtRate(tx && tx.avg)
      : '');
  }

  function renderHistory(data) {
    var r = root();
    if (!r) return;
    var seriesList = (data && data.series) || [];
    var stats = (data && data.stats) || {};
    var foot = el('metrics-foot');

    var cpuSpark = el('metric-cpu-spark');
    var memSpark = el('metric-mem-spark');
    var diskSpark = el('metric-disk-spark');
    var netSpark = el('metric-net-spark');
    [cpuSpark, memSpark, diskSpark, netSpark].forEach(function (svg) {
      if (svg) svg._series = seriesList;
    });

    drawSpark(cpuSpark, series(seriesList, 'cpu'), { zeroBaseline: true, clsA: 'spark-line spark-cpu', id: 'cpu' });
    drawSpark(memSpark, series(seriesList, 'mem'), { zeroBaseline: true, clsA: 'spark-line spark-mem', id: 'mem' });
    drawSpark(diskSpark, series(seriesList, 'disk'), { zeroBaseline: true, clsA: 'spark-line spark-disk', id: 'disk' });
    drawSpark(netSpark, series(seriesList, 'rx'),
      { second: series(seriesList, 'tx'), zeroBaseline: true, clsA: 'spark-line spark-rx', clsB: 'spark-line spark-tx' });

    renderRangeStats(seriesList.length ? stats : {});

    if (foot) {
      if (!seriesList.length) {
        foot.textContent = T.noData;
      } else {
        var minutes = (data && data.minutes) || 60;
        var samples = (data && data.samples) || seriesList.length;
        foot.textContent = rangeLabel(minutes) + ' · ' + samples + ' ' + T.samples +
          ' · ' + T.updated + ' ' + new Date().toLocaleTimeString();
      }
    }
  }

  // ---------- fetching ----------
  function fetchJSON(url) {
    return fetch(url, { credentials: 'same-origin', headers: { 'X-Requested-With': 'XMLHttpRequest' } })
      .then(function (res) { if (!res.ok) throw new Error('http ' + res.status); return res.json(); });
  }

  function refreshCurrent() {
    var r = root(); if (!r) return;
    if (document.hidden) return;
    setBusy(1);
    fetchJSON(r.dataset.currentUrl).then(renderCurrent).catch(function () { /* keep last values */ })
      .finally(function () { setBusy(-1); });
  }

  function refreshHistory() {
    var r = root(); if (!r) return;
    var range = el('metrics-range');
    var minutes = range ? (parseInt(range.value, 10) || 60) : 60;
    setBusy(1);
    fetchJSON(r.dataset.historyUrl + '?minutes=' + minutes + '&points=' + HISTORY_POINTS)
      .then(renderHistory)
      .catch(function () { /* keep last graphs */ })
      .finally(function () { setBusy(-1); });
  }

  // ---------- init ----------
  function init() {
    var r = root(); if (!r) return;

    var ds = r.dataset;
    T = {
      container: ds.i18nContainer || 'container',
      native: ds.i18nNative || 'native',
      range: ds.i18nRange || 'Range',
      min15: ds.i18n15min || '15 min',
      hour1: ds.i18n1hour || '1 hour',
      hours6: ds.i18n6hours || '6 hours',
      hours24: ds.i18n24hours || '24 hours',
      min: ds.i18nMin || 'min',
      avg: ds.i18nAvg || 'avg',
      max: ds.i18nMax || 'max',
      samples: ds.i18nSamples || 'samples',
      updated: ds.i18nUpdated || 'updated',
      collecting: ds.i18nCollecting || 'Collecting data…',
      noData: ds.i18nNoData || 'No samples yet.',
      error: ds.i18nError || 'Could not load metrics.',
      received: ds.i18nReceived || 'received',
      sent: ds.i18nSent || 'sent',
      free: ds.i18nFree || 'free',
      used: ds.i18nUsed || 'used',
      of: ds.i18nOf || 'of',
      cores: ds.i18nCores || 'cores',
      load: ds.i18nLoad || 'load',
      cpu: ds.i18nCpu || 'CPU',
      mem: ds.i18nMem || 'RAM',
      disk: ds.i18nDisk || 'Disk',
      net: ds.i18nNet || 'Network'
    };

    var prefs = window.pzPrefs || { get: function (_k, d) { return d; }, set: function () {} };
    var range = el('metrics-range');
    var stream = null;
    function connectStream() {
      if (!window.EventSource || !r.dataset.streamUrl) return false;
      if (stream) stream.close();
      var url = r.dataset.streamUrl;
      if (range) {
        url += '?minutes=' + encodeURIComponent(range.value || '60') + '&points=180';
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
      var savedRange = prefs.get('metrics.range', '');
      var hasRange = Array.prototype.some.call(
        range.options,
        function (option) { return option.value === savedRange; }
      );
      if (hasRange) range.value = savedRange;
      range.addEventListener('change', function () {
        prefs.set('metrics.range', range.value);
        if (!connectStream()) refreshHistory();
      });
    }
    attachHover(el('metric-cpu-spark'), 'cpu');
    attachHover(el('metric-mem-spark'), 'mem');
    attachHover(el('metric-disk-spark'), 'disk');
    attachHover(el('metric-net-spark'), 'net');

    setText('metrics-foot', T.collecting);
    if (!connectStream()) {
      refreshCurrent();
      refreshHistory();
      setInterval(refreshCurrent, CURRENT_POLL_MS);
      setInterval(refreshHistory, HISTORY_POLL_MS);
    }
  }

  if (document.readyState === 'loading') {
    document.addEventListener('DOMContentLoaded', init);
  } else {
    init();
  }
})();
