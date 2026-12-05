/* Steam Workshop search page: search, show metadata/Mod IDs, download with
 * SteamCMD and append the IDs to the selected profile. */
(function () {
  var root = document.getElementById('workshop');
  if (!root) return;

  var ds = root.dataset;
  var T = {
    searching: ds.i18nSearching || 'Searching…',
    noResults: ds.i18nNoResults || 'No Workshop items found.',
    error: ds.i18nError || 'Error',
    add: ds.i18nAdd || 'Add to server',
    added: ds.i18nAdded || 'Added',
    alreadyAdded: ds.i18nAlreadyAdded || 'Already added',
    remove: ds.i18nRemove || 'Remove from server',
    removeConfirm: ds.i18nRemoveConfirm || 'Remove this item and its Mod IDs from the server?',
    removedOk: ds.i18nRemovedOk || 'Removed from the selected profile.',
    download: ds.i18nDownload || 'Download & inspect',
    downloading: ds.i18nDownloading || 'Downloading… this can take a while',
    downloadedOk: ds.i18nDownloadedOk || 'Downloaded and inspected.',
    downloadWarning: ds.i18nDownloadWarning || 'This downloads the full item. Continue?',
    descSource: ds.i18nDescSource || 'Detected from description; verify before adding.',
    localSource: ds.i18nLocalSource || 'Read from mod.info.',
    noIds: ds.i18nNoIds || 'No mod IDs detected.',
    modIds: ds.i18nModIds || 'Mod IDs',
    size: ds.i18nSize || 'Size',
    subs: ds.i18nSubs || 'Subscriptions',
    updated: ds.i18nUpdated || 'Updated',
    open: ds.i18nOpen || 'Open in Steam',
    addedOk: ds.i18nAddedOk || 'Added to the selected profile.',
    invalid: ds.i18nInvalid || 'Unexpected response from the server.'
  };
  var selfManaged = ds.selfManaged === '1';
  var searchUrl = ds.searchUrl;
  var downloadUrl = ds.downloadUrl;
  var addUrl = ds.addUrl;
  var removeUrl = ds.removeUrl;
  var currentWorkshopIds = new Set(
    (ds.workshopIds || '').split(';').map(function (x) { return x.trim(); }).filter(Boolean)
  );

  var form = document.getElementById('ws-search-form');
  var input = document.getElementById('ws-query');
  var button = document.getElementById('ws-search-btn');
  var statusEl = document.getElementById('ws-status');
  var errorEl = document.getElementById('ws-error');
  var errorText = errorEl ? errorEl.querySelector('li') : null;
  var resultsEl = document.getElementById('ws-results');
  var currentWorkshop = document.getElementById('ws-current-workshop');
  var currentMods = document.getElementById('ws-current-mods');

  function csrfToken() {
    var el = root.querySelector('input[name="csrfmiddlewaretoken"]');
    if (el && el.value) return el.value;
    var m = document.cookie.match(/(?:^|;\s*)csrftoken=([^;]+)/);
    return m ? decodeURIComponent(m[1]) : '';
  }

  function setStatus(text) {
    if (statusEl) statusEl.textContent = text || '';
  }

  function showError(text) {
    if (!text) {
      if (errorEl) errorEl.hidden = true;
      return;
    }
    if (window.pzToast) {
      window.pzToast(String(text), 'error');
      return;
    }
    if (!errorEl || !errorText) return;
    errorText.textContent = String(text);
    errorEl.hidden = false;
  }

  function fmtBytes(value) {
    var n = Number(value) || 0;
    if (!n) return '—';
    var units = ['B', 'KB', 'MB', 'GB'];
    var i = 0;
    while (n >= 1024 && i < units.length - 1) { n /= 1024; i++; }
    return (i === 0 ? n : n.toFixed(1)) + ' ' + units[i];
  }

  function fmtDate(seconds) {
    var s = Number(seconds) || 0;
    if (!s) return '—';
    try { return new Date(s * 1000).toLocaleDateString(); } catch (e) { return '—'; }
  }

  function el(tag, className, text) {
    var node = document.createElement(tag);
    if (className) node.className = className;
    if (text !== undefined && text !== null) node.textContent = String(text);
    return node;
  }

  function modIdsText(mods) {
    return (mods || []).map(function (m) { return m.id; }).join(';');
  }

  function makeBadge(mod) {
    var badge = el('span', 'workshop-modid', mod.id);
    if (mod.name) badge.title = mod.name;
    return badge;
  }

  function updateCardMods(card, mods, source) {
    var box = card.querySelector('.workshop-modids');
    if (box) {
      box.textContent = '';
      if (mods && mods.length) {
        box.appendChild(el('span', 'muted small', T.modIds + ':'));
        mods.forEach(function (m) { box.appendChild(makeBadge(m)); });
      } else {
        box.appendChild(el('span', 'muted small', T.noIds));
      }
    }
    var note = card.querySelector('.workshop-source');
    if (note) {
      if (source === 'local') { note.textContent = T.localSource; note.hidden = false; }
      else if (source === 'description') { note.textContent = T.descSource; note.hidden = false; }
      else { note.textContent = ''; note.hidden = true; }
    }
    card.dataset.source = source || 'none';
    var actionBtn = card.querySelector('.ws-action');
    if (actionBtn) actionBtn.dataset.modIds = modIdsText(mods);
    refreshCard(card);
  }

  function refreshCard(card) {
    var id = card.dataset.id;
    var source = card.dataset.source || 'none';
    var added = currentWorkshopIds.has(id);
    card.dataset.added = added ? '1' : '0';

    var badge = card.querySelector('.workshop-added-badge');
    if (badge) badge.hidden = !added;

    var actionBtn = card.querySelector('.ws-action');
    if (actionBtn) {
      actionBtn.textContent = added ? T.remove : T.add;
      actionBtn.className = 'btn ws-action ' + (added ? 'btn-danger' : 'btn-primary');
      actionBtn.disabled = selfManaged;
      actionBtn.dataset.added = added ? '1' : '0';
    }

    var downloadBtn = card.querySelector('.ws-download');
    if (downloadBtn) {
      downloadBtn.hidden = added || source === 'local' || card.dataset.downloaded === '1';
    }
  }

  function updateCurrent(data) {
    if (currentWorkshop) {
      currentWorkshop.textContent = (data.workshop_ids || []).join('; ') || '—';
    }
    if (currentMods) {
      currentMods.textContent = (data.mod_ids || []).join('; ') || '—';
    }
  }

  function postForm(url, fields) {
    var body = new URLSearchParams();
    Object.keys(fields).forEach(function (k) { body.append(k, fields[k]); });
    return fetch(url, {
      method: 'POST',
      credentials: 'same-origin',
      headers: {
        'Content-Type': 'application/x-www-form-urlencoded;charset=UTF-8',
        'X-CSRFToken': csrfToken(),
        'X-Requested-With': 'XMLHttpRequest'
      },
      body: body.toString()
    }).then(function (res) {
      return res.json().catch(function () { throw new Error(T.invalid); })
        .then(function (data) {
          if (!res.ok || !data.ok) throw new Error(data.error || T.error);
          return data;
        });
    });
  }

  function renderCard(item) {
    var card = el('article', 'workshop-card');
    card.dataset.id = item.id;
    card.dataset.source = item.mod_ids_source || 'none';

    var thumb;
    if (item.preview_url) {
      thumb = document.createElement('img');
      thumb.className = 'workshop-thumb';
      thumb.loading = 'lazy';
      thumb.alt = '';
      thumb.src = item.preview_url;
      thumb.addEventListener('error', function () { thumb.hidden = true; });
    } else {
      thumb = el('div', 'workshop-thumb workshop-thumb-empty');
    }
    card.appendChild(thumb);

    var body = el('div', 'workshop-body');
    var title = el('h3');
    var link = document.createElement('a');
    link.href = 'https://steamcommunity.com/sharedfiles/filedetails/?id=' + encodeURIComponent(item.id);
    link.target = '_blank';
    link.rel = 'noopener noreferrer';
    link.textContent = item.title || item.id;
    title.appendChild(link);
    var addedBadge = el('span', 'badge ok workshop-added-badge', T.alreadyAdded);
    addedBadge.hidden = true;
    title.appendChild(addedBadge);
    body.appendChild(title);

    var meta = el('div', 'workshop-meta');
    meta.appendChild(el('span', '', T.size + ': ' + fmtBytes(item.file_size)));
    meta.appendChild(el('span', '', T.subs + ': ' + (Number(item.subscriptions) || 0).toLocaleString()));
    meta.appendChild(el('span', '', T.updated + ': ' + fmtDate(item.time_updated)));
    body.appendChild(meta);

    if (item.description_short) {
      body.appendChild(el('p', 'workshop-desc', item.description_short));
    }
    if (item.tags && item.tags.length) {
      body.appendChild(el('div', 'workshop-meta', item.tags.join(' · ')));
    }

    var modBox = el('div', 'workshop-modids');
    if (item.mod_ids && item.mod_ids.length) {
      modBox.appendChild(el('span', 'muted small', T.modIds + ':'));
      item.mod_ids.forEach(function (m) { modBox.appendChild(makeBadge(m)); });
    } else {
      modBox.appendChild(el('span', 'muted small', T.noIds));
    }
    body.appendChild(modBox);

    var note = el('div', 'muted small workshop-source');
    note.textContent = item.mod_ids_source === 'local' ? T.localSource
      : (item.mod_ids_source === 'description' ? T.descSource : '');
    note.hidden = !note.textContent;
    body.appendChild(note);

    var actions = el('div', 'workshop-actions');
    var actionBtn = el('button', 'btn btn-primary ws-action', T.add);
    actionBtn.type = 'button';
    actionBtn.dataset.id = item.id;
    actionBtn.dataset.modIds = modIdsText(item.mod_ids);
    actionBtn.disabled = selfManaged;
    actionBtn.addEventListener('click', function () {
      if (actionBtn.dataset.added === '1') removeItem(card, actionBtn);
      else addItem(card, actionBtn);
    });
    actions.appendChild(actionBtn);

    var downloadBtn = el('button', 'btn btn-ghost ws-download', T.download);
    downloadBtn.type = 'button';
    downloadBtn.addEventListener('click', function () { downloadItem(card, downloadBtn); });
    actions.appendChild(downloadBtn);

    var open = document.createElement('a');
    open.className = 'btn btn-ghost';
    open.href = link.href;
    open.target = '_blank';
    open.rel = 'noopener noreferrer';
    open.textContent = T.open;
    actions.appendChild(open);

    body.appendChild(actions);
    card.appendChild(body);
    refreshCard(card);
    return card;
  }

  function render(results) {
    resultsEl.textContent = '';
    if (!results || !results.length) {
      setStatus(T.noResults);
      return;
    }
    setStatus('');
    results.forEach(function (item) { resultsEl.appendChild(renderCard(item)); });
  }

  function addItem(card, btn) {
    showError('');
    btn.disabled = true;
    postForm(addUrl, { id: card.dataset.id, mod_ids: btn.dataset.modIds || '' })
      .then(function (data) {
        currentWorkshopIds.add(card.dataset.id);
        updateCurrent(data);
        refreshCard(card);
        setStatus(T.addedOk);
      })
      .catch(function (err) {
        btn.disabled = false;
        showError(err.message || T.error);
      });
  }

  function removeItem(card, btn) {
    if (!window.confirm(T.removeConfirm)) return;
    showError('');
    btn.disabled = true;
    postForm(removeUrl, { id: card.dataset.id, mod_ids: btn.dataset.modIds || '' })
      .then(function (data) {
        currentWorkshopIds.delete(card.dataset.id);
        updateCurrent(data);
        refreshCard(card);
        setStatus(T.removedOk);
      })
      .catch(function (err) {
        btn.disabled = false;
        showError(err.message || T.error);
      });
  }

  function downloadItem(card, btn) {
    if (!window.confirm(T.downloadWarning)) return;
    showError('');
    var id = card.dataset.id;
    var original = btn.textContent;
    btn.disabled = true;
    btn.textContent = T.downloading;
    postForm(downloadUrl, { id: id })
      .then(function (data) {
        card.dataset.downloaded = '1';
        updateCardMods(card, data.mod_ids || [], data.source || 'none');
        setStatus(T.downloadedOk);
        btn.textContent = original;
      })
      .catch(function (err) {
        btn.disabled = false;
        btn.textContent = original;
        showError(err.message || T.error);
      });
  }

  if (form) {
    form.addEventListener('submit', function (event) {
      event.preventDefault();
      var query = (input && input.value || '').trim();
      if (!query) return;
      showError('');
      setStatus(T.searching);
      resultsEl.textContent = '';
      button.disabled = true;
      fetch(searchUrl + '?q=' + encodeURIComponent(query), {
        credentials: 'same-origin',
        headers: { 'X-Requested-With': 'XMLHttpRequest' }
      })
        .then(function (res) {
          return res.json().catch(function () { throw new Error(T.invalid); })
            .then(function (data) {
              if (!res.ok || !data.ok) throw new Error(data.error || T.error);
              return data;
            });
        })
        .then(function (data) { render(data.results || []); })
        .catch(function (err) { setStatus(''); showError(err.message || T.error); })
        .finally(function () { button.disabled = false; });
    });
  }
})();
