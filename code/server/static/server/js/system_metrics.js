/* System-performance card (home page).
 *
 * Vanilla JS + inline SVG sparklines; no external assets. Reads JSON from
 * server:system-metrics + server:system-metrics-history. All dynamic text is
 * set via textContent (never innerHTML) — safe against injection.
 */
(function () {
  'use strict';

  var SVG_NS = 'http://www.w3.org/2000/svg';
  var HISTORY_MINUTES = 60;
  var CURRENT_POLL_MS = 5000;    // refresh live numbers
  var HISTORY_POLL_MS = 30000;   // refresh last-hour graphs

  function root() { return document.getElementById('system-metrics'); }
  function el(id) { return document.getElementById(id); }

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

  // Draw one series (or two for `seriesB`) into `svg`. Values are numbers.
  function drawSpark(svg, values, opts) {
    opts = opts || {};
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

    lists.forEach(function (list, li) {
      var pts = (list || []).filter(function (v) { return v !== null && !isNaN(v); });
      if (!pts.length) return;
      var n = pts.length;
      var line = pts.map(function (v, i) { return x(i, n).toFixed(2) + ',' + y(v).toFixed(2); });
      var d = 'M' + line.join(' L');
      var cls = li === 0 ? (opts.clsA || 'spark-line') : (opts.clsB || 'spark-line spark-line-b');

      // area fill (only for single-series)
      if (!opts.second) {
        svg.appendChild(svgNode('path', {
          d: d + ' L' + x(n - 1, n).toFixed(2) + ',' + (H - pad) + ' L' + x(0, n).toFixed(2) + ',' + (H - pad) + ' Z',
          'class': 'spark-area', fill: opts.fill || 'currentColor', 'fill-opacity': '0.12', stroke: 'none'
        }));
      }
      svg.appendChild(svgNode('path', { d: d, 'class': cls, fill: 'none' }));

      // last point dot
      var last = pts[n - 1];
      svg.appendChild(svgNode('circle', {
        cx: x(n - 1, n).toFixed(2), cy: y(last).toFixed(2), r: '1.4', 'class': cls + ' spark-dot', fill: 'currentColor', stroke: 'none'
      }));
    });
  }

  function series(values, key) {
    return (values || []).map(function (s) { return s[key]; });
  }

  // ---------- rendering ----------
  var T = {};  // translations from data-i18n-*

  function setText(id, text) { var n = el(id); if (n) n.textContent = text; }

  function renderCurrent(d) {
    if (!d) return;
    var cpu = d.cpu || {}, mem = d.memory || {}, disk = d.disk || {}, net = d.network || {};

    // scope badge
    var scope = el('metrics-scope'), scopeLabel = el('metrics-scope-label');
    if (scopeLabel) scopeLabel.textContent = d.container ? T.container : T.native;
    if (scope) {
      scope.classList.toggle('ok', !!d.container);
      scope.title = d.container ? T.container : T.native;
    }

    // CPU
    setText('metric-cpu-value', fmtPct(cpu.percent));
    var cores = cpu.effective || cpu.count;
    var cpuSub = cores ? (fmtPct(cores) + ' ' + T.cores) : '';
    if (cpu.load_average && cpu.load_average.length === 3) {
      cpuSub += (cpuSub ? ' · ' : '') + 'load ' + cpu.load_average.map(function (v) { return (Math.round(v * 100) / 100); }).join(' / ');
    }
    setText('metric-cpu-sub', cpuSub);

    // RAM
    setText('metric-mem-value', fmtPct(mem.percent));
    setText('metric-mem-sub',
      fmtBytes(mem.used_bytes) + ' ' + T.used + ' ' + T.of + ' ' + fmtBytes(mem.total_bytes) +
      (mem.available_bytes !== undefined ? ' · ' + fmtBytes(mem.available_bytes) + ' ' + T.free : ''));

    // Disk
    setText('metric-disk-value', fmtPct(disk.percent));
    setText('metric-disk-sub',
      fmtBytes(disk.used_bytes) + ' ' + T.used + ' ' + T.of + ' ' + fmtBytes(disk.total_bytes) +
      ' · ' + fmtBytes(disk.free_bytes) + ' ' + T.free + (disk.path ? ' · ' + disk.path : ''));

    // Network
    setText('metric-net-rx', fmtRate(net.rx_bytes_per_sec));
    setText('metric-net-tx', fmtRate(net.tx_bytes_per_sec));
    setText('metric-net-sub', T.received + ' ' + fmtBytes(net.rx_total_bytes) + ' · ' + T.sent + ' ' + fmtBytes(net.tx_total_bytes));
  }

  function renderHistory(seriesList) {
    var cpu = root();
    if (!cpu) return;
    var has = seriesList && seriesList.length > 1;
    var foot = el('metrics-foot');

    drawSpark(el('metric-cpu-spark'), series(seriesList, 'cpu'), { zeroBaseline: true, clsA: 'spark-line spark-cpu' });
    drawSpark(el('metric-mem-spark'), series(seriesList, 'mem'), { zeroBaseline: true, clsA: 'spark-line spark-mem' });
    drawSpark(el('metric-disk-spark'), series(seriesList, 'disk'), { zeroBaseline: true, clsA: 'spark-line spark-disk' });
    drawSpark(el('metric-net-spark'), series(seriesList, 'rx'),
      { second: series(seriesList, 'tx'), zeroBaseline: true, clsA: 'spark-line spark-rx', clsB: 'spark-line spark-tx' });

    if (foot) {
      foot.textContent = has
        ? (T.lastHour + ' · ' + seriesList.length + ' · ' + T.updated + ' ' + new Date().toLocaleTimeString())
        : T.noData;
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
    fetchJSON(r.dataset.currentUrl).then(renderCurrent).catch(function () { /* keep last values */ });
  }

  function refreshHistory() {
    var r = root(); if (!r) return;
    fetchJSON(r.dataset.historyUrl + '?minutes=' + HISTORY_MINUTES).then(function (d) {
      renderHistory((d && d.series) || []);
    }).catch(function () { /* keep last graphs */ });
  }

  // ---------- init ----------
  function init() {
    var r = root(); if (!r) return;

    // translations
    var ds = r.dataset;
    T = {
      container: ds.i18nContainer || 'container',
      native: ds.i18nNative || 'native',
      lastHour: ds.i18nLastHour || 'last hour',
      updated: ds.i18nUpdated || 'updated',
      collecting: ds.i18nCollecting || 'Collecting data…',
      noData: ds.i18nNoData || 'No samples yet.',
      error: ds.i18nError || 'Could not load metrics.',
      received: ds.i18nReceived || 'received',
      sent: ds.i18nSent || 'sent',
      free: ds.i18nFree || 'free',
      used: ds.i18nUsed || 'used',
      of: ds.i18nOf || 'of',
      cores: ds.i18nCores || 'cores'
    };

    setText('metrics-window', T.lastHour);
    setText('metrics-foot', T.collecting);

    refreshCurrent();
    refreshHistory();
    setInterval(refreshCurrent, CURRENT_POLL_MS);
    setInterval(refreshHistory, HISTORY_POLL_MS);
  }

  if (document.readyState === 'loading') {
    document.addEventListener('DOMContentLoaded', init);
  } else {
    init();
  }
})();
