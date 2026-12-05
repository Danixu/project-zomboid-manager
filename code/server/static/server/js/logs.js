/* Server log viewer: fixed card, internal scroll, live tail, filters,
 * follow mode, copy and load-more. */
(function () {
  var root = document.getElementById('logs-page');
  var pre = document.getElementById('logs');
  if (!root || !pre) return;

  var ds = root.dataset;
  var T = {
    live: ds.i18nLive || 'Live',
    paused: ds.i18nPaused || 'Paused',
    offline: ds.i18nOffline || 'Offline',
    pause: ds.i18nPause || 'Pause',
    resume: ds.i18nResume || 'Resume',
    copy: ds.i18nCopy || 'Copy',
    copied: ds.i18nCopied || 'Copied',
    noOutput: ds.i18nNoOutput || 'No log output yet.',
    noMatches: ds.i18nNoMatches || 'No log output matches the filter.',
    refreshed: ds.i18nRefreshed || 'Logs refreshed.',
    refreshFailed: ds.i18nRefreshFailed || 'Could not refresh logs.'
  };

  var feedUrl = ds.feedUrl;
  var streamUrl = ds.streamUrl || '';
  var downloadUrl = ds.downloadUrl || '';
  var sourceSelect = document.getElementById('logs-source');
  var logPathEl = document.getElementById('log-path');
  var downloadLink = document.getElementById('logs-download');
  var countEl = document.getElementById('logs-count');
  var liveEl = document.getElementById('logs-live');
  var liveLabel = document.getElementById('logs-live-label');
  var emptyEl = document.getElementById('logs-empty');
  var jumpBtn = document.getElementById('logs-jump');
  var pauseBtn = document.getElementById('logs-pause');
  var copyBtn = document.getElementById('logs-copy');
  var refreshBtn = document.getElementById('logs-refresh');
  var moreBtn = document.getElementById('logs-more');
  var searchInput = document.getElementById('logs-search');
  var levelSelect = document.getElementById('logs-level');
  var wrapCheckbox = document.getElementById('logs-wrap');
  var followCheckbox = document.getElementById('logs-follow');

  var initialText = pre.textContent.replace(/\n$/, '');
  var state = {
    source: ds.source || 'console',
    lines: initialText ? initialText.split('\n') : [],
    total: Number(ds.total) || 0,
    linesTarget: Number(ds.lines) || 300,
    maxLines: Number(ds.maxLines) || 10000,
    step: Number(ds.step) || 50,
    nextLines: Number(ds.lines) || 300,
    hasMore: ds.hasMore === '1',
    live: true,
    connected: true,
    follow: true,
    filter: '',
    level: '',
    cursor: ''
  };

  var prefs = window.pzPrefs || {
    get: function (_key, fallback) { return fallback; },
    set: function () {}
  };
  var savedFilter = prefs.get('logs.filter', '');
  var savedLevel = prefs.get('logs.level', '');
  var savedWrap = prefs.get('logs.wrap', true);
  var savedFollow = prefs.get('logs.follow', true);
  state.filter = String(savedFilter || '');
  state.level = String(savedLevel || '');
  state.follow = savedFollow !== false;
  if (searchInput) searchInput.value = state.filter;
  if (levelSelect) levelSelect.value = state.level;
  if (wrapCheckbox) wrapCheckbox.checked = savedWrap !== false;
  if (followCheckbox) followCheckbox.checked = state.follow;
  pre.classList.toggle('nowrap', savedWrap === false);
  if (sourceSelect && !new URLSearchParams(window.location.search).has('source')) {
    var savedSource = prefs.get('logs.source', '');
    var hasSavedSource = Array.prototype.some.call(
      sourceSelect.options,
      function (option) { return option.value === savedSource; }
    );
    if (hasSavedSource) {
      sourceSelect.value = savedSource;
      state.source = savedSource;
      if (downloadLink && downloadUrl) {
        downloadLink.href = downloadUrl + '?source=' + encodeURIComponent(state.source);
      }
    }
  }

  var LEVEL_PATTERNS = {
    error: /(error|exception|fatal|failed|failure|stacktrace)/i,
    warn: /(warn|warning)/i,
    info: /(info|log\s*:)/i,
    debug: /(debug|trace)/i
  };

  function isAtBottom() {
    return (pre.scrollHeight - pre.scrollTop - pre.clientHeight) < 16;
  }

  function filterLines(lines) {
    var query = state.filter.toLowerCase();
    var levelPattern = state.level ? LEVEL_PATTERNS[state.level] : null;
    return (lines || []).filter(function (line) {
      if (query && line.toLowerCase().indexOf(query) === -1) return false;
      if (levelPattern && !levelPattern.test(line)) return false;
      return true;
    });
  }

  function updateCount(visible) {
    if (countEl) countEl.textContent = visible + ' / ' + state.total;
  }

  function updateJump() {
    if (jumpBtn) jumpBtn.hidden = isAtBottom();
  }

  function render(reset) {
    var oldTop = pre.scrollTop;
    var oldHeight = pre.scrollHeight;
    var visible = filterLines(state.lines);
    pre.textContent = visible.join('\n');
    updateCount(visible.length);
    if (emptyEl) {
      emptyEl.hidden = visible.length !== 0;
      emptyEl.textContent = state.total ? T.noMatches : T.noOutput;
    }
    if (moreBtn) moreBtn.hidden = !state.hasMore;

    if (state.follow) {
      pre.scrollTop = pre.scrollHeight;
    } else if (reset) {
      pre.scrollTop = 0;
    } else {
      pre.scrollTop = oldTop + (pre.scrollHeight - oldHeight);
    }
    updateJump();
  }

  function setLiveBadge() {
    if (liveEl) {
      liveEl.className = 'badge ' + (!state.live ? 'warn' : (state.connected ? 'ok' : 'danger'));
    }
    if (liveLabel) {
      liveLabel.textContent = !state.live ? T.paused : (state.connected ? T.live : T.offline);
    }
    if (pauseBtn) pauseBtn.textContent = state.live ? T.pause : T.resume;
  }

  function notify(text, type) {
    if (text && window.pzToast) window.pzToast(text, type);
  }

  var stream = null;
  var pollTimer = null;
  function closeStream() {
    if (stream) {
      stream.close();
      stream = null;
    }
  }

  function connectStream() {
    if (!window.EventSource || !streamUrl) {
      loadFeed('tail');
      if (!pollTimer) pollTimer = window.setInterval(function () { loadFeed(); }, 1000);
      return;
    }
    closeStream();
    var url = streamUrl + '?source=' + encodeURIComponent(state.source) +
      '&lines=' + encodeURIComponent(state.linesTarget);
    stream = new EventSource(url);
    stream.addEventListener('init', function (event) {
      var data = JSON.parse(event.data);
      state.lines = data.lines || [];
      state.total = Number(data.total) || state.lines.length;
      state.hasMore = state.total > state.linesTarget;
      if (data.cursor) state.cursor = data.cursor;
      if (data.log_path && logPathEl) logPathEl.textContent = data.log_path || '—';
      state.connected = true;
      render(false);
      setLiveBadge();
    });
    stream.addEventListener('append', function (event) {
      var data = JSON.parse(event.data);
      var lines = data.lines || [];
      if (!lines.length) return;
      state.lines = state.lines.concat(lines);
      if (state.lines.length > state.maxLines) {
        state.lines = state.lines.slice(-state.maxLines);
      }
      state.total += lines.length;
      if (data.log_path && logPathEl) logPathEl.textContent = data.log_path || '—';
      state.connected = true;
      render(false);
      setLiveBadge();
    });
    stream.onopen = function () { state.connected = true; setLiveBadge(); };
    stream.onerror = function () { state.connected = false; setLiveBadge(); };
  }

  async function loadFeed(mode, notifyUser) {
    if (mode !== 'tail' && (!state.live || document.hidden)) return;
    var useCursor = mode !== 'tail' && !!state.cursor;
    try {
      var url = feedUrl + '?lines=' + encodeURIComponent(state.linesTarget) +
        '&source=' + encodeURIComponent(state.source);
      if (useCursor) url += '&cursor=' + encodeURIComponent(state.cursor);
      var res = await fetch(url, {
        credentials: 'same-origin',
        headers: { 'X-Requested-With': 'XMLHttpRequest' }
      });
      if (!res.ok) throw new Error('http ' + res.status);
      var data = await res.json();
      var lines = data.lines || [];
      state.connected = true;
      if (data.cursor) state.cursor = data.cursor;
      if (logPathEl && data.log_path !== undefined) logPathEl.textContent = data.log_path || '—';
      if (data.reset || !useCursor) {
        state.lines = lines;
        state.total = Number(data.total) || 0;
        state.hasMore = !!data.has_more;
        if (data.next_lines) state.nextLines = Number(data.next_lines) || state.nextLines;
        render(false);
      } else if (lines.length) {
        state.lines = state.lines.concat(lines);
        if (state.lines.length > state.maxLines) {
          state.lines = state.lines.slice(-state.maxLines);
        }
        state.total += lines.length;
        state.hasMore = state.total > state.linesTarget;
        render(false);
      }
      setLiveBadge();
      if (notifyUser) notify(T.refreshed, 'success');
    } catch (e) {
      state.connected = false;
      setLiveBadge();
      if (notifyUser) notify(T.refreshFailed, 'error');
    }
  }

  pauseBtn.addEventListener('click', function () {
    state.live = !state.live;
    setLiveBadge();
    if (state.live) connectStream();
    else closeStream();
  });

  refreshBtn.addEventListener('click', function () {
    loadFeed('tail', true);
  });

  copyBtn.addEventListener('click', function () {
    var text = filterLines(state.lines).join('\n');
    var done = function () {
      copyBtn.textContent = T.copied;
      window.setTimeout(function () { copyBtn.textContent = T.copy; }, 1500);
    };
    var fallback = function () {
      var ta = document.createElement('textarea');
      ta.value = text;
      document.body.appendChild(ta);
      ta.select();
      try { document.execCommand('copy'); } catch (e) { /* ignore */ }
      ta.remove();
    };
    if (navigator.clipboard && navigator.clipboard.writeText) {
      navigator.clipboard.writeText(text).then(done).catch(function () {
        fallback();
        done();
      });
    } else {
      fallback();
      done();
    }
  });

  moreBtn.addEventListener('click', function () {
    moreBtn.disabled = true;
    state.linesTarget = Math.min(
      state.maxLines,
      Math.max(state.linesTarget + state.step, state.nextLines)
    );
    loadFeed('tail').finally(function () { moreBtn.disabled = false; });
  });

  if (sourceSelect) {
    sourceSelect.addEventListener('change', function () {
      state.source = sourceSelect.value;
      prefs.set('logs.source', state.source);
      state.lines = [];
      state.total = 0;
      state.hasMore = false;
      state.linesTarget = Number(ds.lines) || 300;
      state.nextLines = state.linesTarget;
      state.cursor = '';
      pre.textContent = '';
      if (downloadLink && downloadUrl) {
        downloadLink.href = downloadUrl + '?source=' + encodeURIComponent(state.source);
      }
      try {
        var url = new URL(window.location.href);
        url.searchParams.set('source', state.source);
        window.history.replaceState({}, '', url.toString());
      } catch (e) { /* ignore */ }
      if (state.live) connectStream();
      else loadFeed('tail');
    });
  }

  var searchTimer = null;
  searchInput.addEventListener('input', function () {
    window.clearTimeout(searchTimer);
    searchTimer = window.setTimeout(function () {
      state.filter = searchInput.value.trim();
      prefs.set('logs.filter', state.filter);
      render(true);
    }, 150);
  });

  levelSelect.addEventListener('change', function () {
    state.level = levelSelect.value;
    prefs.set('logs.level', state.level);
    render(true);
  });

  wrapCheckbox.addEventListener('change', function () {
    pre.classList.toggle('nowrap', !wrapCheckbox.checked);
    prefs.set('logs.wrap', wrapCheckbox.checked);
  });

  followCheckbox.addEventListener('change', function () {
    state.follow = followCheckbox.checked;
    prefs.set('logs.follow', state.follow);
    if (state.follow) {
      pre.scrollTop = pre.scrollHeight;
      updateJump();
    }
  });

  jumpBtn.addEventListener('click', function () {
    state.follow = true;
    if (followCheckbox) followCheckbox.checked = true;
    prefs.set('logs.follow', true);
    pre.scrollTop = pre.scrollHeight;
    updateJump();
  });

  pre.addEventListener('scroll', function () {
    var bottom = isAtBottom();
    if (bottom) {
      if (!state.follow) {
        state.follow = true;
        if (followCheckbox) followCheckbox.checked = true;
        prefs.set('logs.follow', true);
      }
    } else if (state.follow) {
      state.follow = false;
      if (followCheckbox) followCheckbox.checked = false;
      prefs.set('logs.follow', false);
    }
    updateJump();
  });

  document.addEventListener('visibilitychange', function () {
    if (!document.hidden && state.live) connectStream();
  });

  document.addEventListener('keydown', function (event) {
    if (event.key !== '/' || event.ctrlKey || event.metaKey || event.altKey) return;
    var tag = (document.activeElement && document.activeElement.tagName) || '';
    if (/^(INPUT|TEXTAREA|SELECT)$/.test(tag)) return;
    event.preventDefault();
    searchInput.focus();
  });

  render(false);
  setLiveBadge();
  connectStream();
})();
