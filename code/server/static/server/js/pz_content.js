/* Content browser: paginated item registry and recipe list. */
(function () {
  'use strict';
  var root = document.getElementById('pz-content');
  if (!root) return;
  var ds = root.dataset;
  var T = {
    items: ds.i18nItems || 'Items',
    recipes: ds.i18nRecipes || 'Recipes',
    tags: ds.i18nTags || 'Tags',
    noItems: ds.i18nNoItems || 'No items found.',
    noRecipes: ds.i18nNoRecipes || 'No recipes found.',
    loadMore: ds.i18nLoadMore || 'Load more',
    of: ds.i18nOf || 'of',
    removed: ds.i18nRemoved || 'Removed',
    obsolete: ds.i18nObsolete || 'Obsolete',
    ok: ds.i18nOk || 'OK'
  };

  var state = { kind: 'items', q: '', offset: 0, total: 0, rows: 0, loading: false };
  var itemsTable = document.getElementById('content-items-table');
  var recipesTable = document.getElementById('content-recipes-table');
  var itemsBody = document.getElementById('content-items-body');
  var recipesBody = document.getElementById('content-recipes-body');
  var search = document.getElementById('content-search');
  var countEl = document.getElementById('content-count');
  var moreBtn = document.getElementById('content-more');
  var tabs = [document.getElementById('content-tab-items'), document.getElementById('content-tab-recipes')];
  var tagsEl = document.getElementById('content-tags');
  var tagList = document.getElementById('content-tag-list');

  function clear(node) { while (node && node.firstChild) node.removeChild(node.firstChild); }
  function cell(text, className) {
    var td = document.createElement('td');
    if (className) td.className = className;
    td.textContent = (text === null || text === undefined || text === '') ? '—' : String(text);
    return td;
  }
  function emptyRow(body, colspan, text) {
    clear(body);
    var tr = document.createElement('tr');
    var td = document.createElement('td');
    td.colSpan = colspan;
    td.className = 'muted';
    td.textContent = text;
    tr.appendChild(td);
    body.appendChild(tr);
  }

  function renderItems(rows, reset) {
    if (reset) { clear(itemsBody); state.rows = 0; }
    if (reset && !rows.length) {
      emptyRow(itemsBody, 4, T.noItems);
      return;
    }
    rows.forEach(function (row) {
      var tr = document.createElement('tr');
      tr.appendChild(cell(row.fulltype, 'pz-content-name'));
      tr.appendChild(cell(row.mod_id));
      tr.appendChild(cell(row.registry_id));
      var status = document.createElement('td');
      if (row.removed) {
        var b = document.createElement('span'); b.className = 'badge danger'; b.textContent = T.removed; status.appendChild(b);
      } else if (row.obsolete) {
        var o = document.createElement('span'); o.className = 'badge warn'; o.textContent = T.obsolete; status.appendChild(o);
      } else {
        var k = document.createElement('span'); k.className = 'badge ok'; k.textContent = T.ok; status.appendChild(k);
      }
      tr.appendChild(status);
      itemsBody.appendChild(tr);
      state.rows++;
    });
  }

  function renderRecipes(rows, reset) {
    if (reset) { clear(recipesBody); state.rows = 0; }
    if (reset && !rows.length) {
      emptyRow(recipesBody, 1, T.noRecipes);
      return;
    }
    rows.forEach(function (row) {
      var tr = document.createElement('tr');
      tr.appendChild(cell(row.name, 'pz-content-name'));
      recipesBody.appendChild(tr);
      state.rows++;
    });
  }

  function renderTags(tags) {
    if (!tagsEl || !tagList) return;
    clear(tagList);
    if (!tags || !tags.length) {
      tagsEl.hidden = true;
      return;
    }
    tagsEl.hidden = false;
    tags.forEach(function (tag) {
      var span = document.createElement('span');
      span.className = 'badge';
      span.textContent = tag;
      tagList.appendChild(span);
    });
  }

  function updateCount() {
    if (!countEl) return;
    countEl.textContent = state.rows + ' ' + T.of + ' ' + state.total;
    if (moreBtn) moreBtn.hidden = state.offset + state.rows >= state.total || state.loading;
  }

  function setTab(kind) {
    state.kind = kind;
    state.offset = 0;
    state.q = (search && search.value || '').trim();
    tabs.forEach(function (tab) {
      if (!tab) return;
      tab.classList.toggle('is-active', tab.dataset.kind === kind);
    });
    if (itemsTable) itemsTable.hidden = kind !== 'items';
    if (recipesTable) recipesTable.hidden = kind !== 'recipes';
    fetchData(true);
  }

  async function fetchData(reset) {
    if (state.loading) return;
    state.loading = true;
    if (moreBtn) moreBtn.disabled = true;
    try {
      var url = ds.dataUrl + '?kind=' + encodeURIComponent(state.kind) +
        '&q=' + encodeURIComponent(state.q) +
        '&offset=' + encodeURIComponent(state.offset) +
        '&limit=100';
      var response = await fetch(url, {
        credentials: 'same-origin',
        headers: { 'X-Requested-With': 'XMLHttpRequest' }
      });
      if (!response.ok) throw new Error('http ' + response.status);
      var data = await response.json();
      state.total = data.total || 0;
      if (state.kind === 'items') renderItems(data.rows || [], reset);
      else renderRecipes(data.rows || [], reset);
      if (reset) renderTags(data.tags || []);
      updateCount();
    } catch (e) {
      if (state.kind === 'items') emptyRow(itemsBody, 4, T.noItems);
      else emptyRow(recipesBody, 1, T.noRecipes);
    } finally {
      state.loading = false;
      if (moreBtn) moreBtn.disabled = false;
      updateCount();
    }
  }

  if (tabs[0]) tabs[0].addEventListener('click', function () { setTab('items'); });
  if (tabs[1]) tabs[1].addEventListener('click', function () { setTab('recipes'); });
  if (search) {
    var timer = null;
    search.addEventListener('input', function () {
      window.clearTimeout(timer);
      timer = window.setTimeout(function () {
        state.q = search.value.trim();
        state.offset = 0;
        fetchData(true);
      }, 200);
    });
  }
  if (moreBtn) {
    moreBtn.addEventListener('click', function () {
      state.offset += state.rows;
      fetchData(false);
    });
  }

  fetchData(true);
})();
