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
    ok: ds.i18nOk || 'OK',
    tag: ds.i18nTag || 'Tag',
    internalId: ds.i18nInternalId || 'Internal ID',
    category: ds.i18nCategory || 'Category',
    time: ds.i18nTime || 'Time',
    result: ds.i18nResult || 'Result',
    ingredients: ds.i18nIngredients || 'Ingredients',
    skill: ds.i18nSkill || 'Skill',
    xp: ds.i18nXp || 'XP',
    requiresLearning: ds.i18nRequiresLearning || 'Requires learning',
    noResult: ds.i18nNoResult || 'No direct result'
  };

  var state = { kind: 'items', q: '', tag: '', offset: 0, total: 0, rows: 0, loading: false };
  var prefs = window.pzPrefs || { get: function (_k, d) { return d; }, set: function () {} };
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
  var tagFilter = document.getElementById('content-tag-filter');
  var tagFilterLabel = document.getElementById('content-tag-filter-label');
  var tagClear = document.getElementById('content-tag-clear');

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
      emptyRow(itemsBody, 5, T.noItems);
      return;
    }
    rows.forEach(function (row) {
      var tr = document.createElement('tr');
      tr.appendChild(cell(row.display_name || row.fulltype, 'pz-content-name'));
      tr.appendChild(cell(row.fulltype, 'pz-content-sub'));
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

  function tagBadge(tag) {
    var span = document.createElement('span');
    span.className = 'badge';
    span.textContent = tag;
    return span;
  }

  function formatTime(seconds) {
    var value = Number(seconds || 0);
    if (!value) return '—';
    if (value >= 3600) {
      var h = Math.floor(value / 3600);
      var m = Math.floor((value % 3600) / 60);
      return h + 'h' + (m ? ' ' + m + 'm' : '');
    }
    if (value >= 60) {
      var mins = Math.floor(value / 60);
      var secs = value % 60;
      return mins + 'm' + (secs ? ' ' + secs + 's' : '');
    }
    return value + 's';
  }
  function itemsText(items) {
    return (items || []).map(function (item) {
      return item.quantity + '× ' + item.display;
    }).join(' · ');
  }
  function shortItems(items, maxItems) {
    var list = items || [];
    if (!list.length) return '—';
    var limit = maxItems || 2;
    var text = itemsText(list.slice(0, limit));
    if (list.length > limit) text += ' +' + (list.length - limit);
    return text;
  }
  function detailLine(label, value) {
    if (!value) return null;
    var line = document.createElement('div');
    line.className = 'pz-recipe-detail-line';
    var strong = document.createElement('strong');
    strong.textContent = label + ': ';
    line.appendChild(strong);
    var span = document.createElement('span');
    span.textContent = value;
    line.appendChild(span);
    return line;
  }
  function renderRecipes(rows, reset) {
    if (reset) { clear(recipesBody); state.rows = 0; }
    if (reset && !rows.length) {
      emptyRow(recipesBody, 5, T.noRecipes);
      return;
    }
    rows.forEach(function (row) {
      var tr = document.createElement('tr');
      var nameTd = document.createElement('td');
      var toggle = document.createElement('button');
      toggle.type = 'button';
      toggle.className = 'pz-recipe-toggle';
      var name = document.createElement('span');
      name.className = 'pz-recipe-name';
      name.textContent = row.display_name || row.name || '—';
      var internal = document.createElement('span');
      internal.className = 'pz-recipe-internal';
      internal.textContent = row.name || '';
      toggle.appendChild(name);
      toggle.appendChild(internal);
      nameTd.appendChild(toggle);
      tr.appendChild(nameTd);

      tr.appendChild(cell(row.category_display || row.category || '—'));
      tr.appendChild(cell(formatTime(row.time_seconds), 'pz-recipe-time'));
      tr.appendChild(cell(shortItems(row.outputs), 'pz-recipe-result'));

      var tagsTd = document.createElement('td');
      var wrap = document.createElement('span');
      wrap.className = 'pz-recipe-tags';
      (row.tags || []).forEach(function (tag) { wrap.appendChild(tagBadge(tag)); });
      if (!wrap.children.length) wrap.textContent = '—';
      tagsTd.appendChild(wrap);
      tr.appendChild(tagsTd);

      var detailRow = document.createElement('tr');
      detailRow.className = 'pz-recipe-detail-row';
      detailRow.hidden = true;
      var detailTd = document.createElement('td');
      detailTd.colSpan = 5;
      var body = document.createElement('div');
      body.className = 'pz-recipe-details-body';
      var inputs = detailLine(T.ingredients, itemsText(row.inputs));
      var outputs = detailLine(T.result, itemsText(row.outputs) || T.noResult);
      var skill = '';
      if (row.skill_display) skill = row.skill_display + (row.level ? ' ' + row.level : '');
      if (row.xp_awards && row.xp_awards.length) {
        var xp = row.xp_awards.map(function (award) { return award.skill_display + ' +' + award.amount; }).join(', ');
        skill += (skill ? ' · ' : '') + T.xp + ': ' + xp;
      }
      if (row.need_learn) skill += (skill ? ' · ' : '') + T.requiresLearning;
      var skillLine = detailLine(T.skill, skill);
      var metaLine = detailLine(T.internalId, row.name + (row.category_display ? ' · ' + T.category + ': ' + row.category_display : ''));
      [inputs, outputs, skillLine, metaLine].forEach(function (line) { if (line) body.appendChild(line); });
      detailTd.appendChild(body);
      detailRow.appendChild(detailTd);

      toggle.addEventListener('click', function () {
        detailRow.hidden = !detailRow.hidden;
        toggle.classList.toggle('is-open', !detailRow.hidden);
      });

      recipesBody.appendChild(tr);
      recipesBody.appendChild(detailRow);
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
      var btn = document.createElement('button');
      btn.type = 'button';
      btn.className = 'badge pz-tag-btn';
      btn.textContent = tag;
      btn.title = T.tag + ': ' + tag;
      btn.addEventListener('click', function () { selectTag(tag); });
      tagList.appendChild(btn);
    });
  }

  function updateTagFilter() {
    if (!tagFilter) return;
    tagFilter.hidden = !state.tag;
    if (tagFilterLabel && state.tag) tagFilterLabel.textContent = T.tag + ': ' + state.tag;
  }

  function updateCount() {
    if (!countEl) return;
    countEl.textContent = state.rows + ' ' + T.of + ' ' + state.total;
    if (moreBtn) moreBtn.hidden = state.offset + state.rows >= state.total || state.loading;
  }

  function updateTables() {
    if (itemsTable) itemsTable.hidden = state.kind !== 'items';
    if (recipesTable) recipesTable.hidden = state.kind !== 'recipes';
    tabs.forEach(function (tab) {
      if (!tab) return;
      tab.classList.toggle('is-active', tab.dataset.kind === state.kind);
    });
  }

  function setTab(kind) {
    state.kind = kind;
    prefs.set('content.tab', state.kind);
    state.tag = '';
    state.offset = 0;
    state.q = (search && search.value || '').trim();
    updateTables();
    updateTagFilter();
    fetchData(true);
  }

  function selectTag(tag) {
    state.kind = 'recipes';
    prefs.set('content.tab', 'recipes');
    state.tag = tag;
    state.offset = 0;
    state.q = '';
    if (search) search.value = '';
    updateTables();
    updateTagFilter();
    fetchData(true);
  }

  async function fetchData(reset) {
    if (state.loading) return;
    state.loading = true;
    if (moreBtn) moreBtn.disabled = true;
    try {
      var url = ds.dataUrl + '?kind=' + encodeURIComponent(state.kind) +
        '&q=' + encodeURIComponent(state.q) +
        '&tag=' + encodeURIComponent(state.tag) +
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
      else emptyRow(recipesBody, 5, T.noRecipes);
    } finally {
      state.loading = false;
      if (moreBtn) moreBtn.disabled = false;
      updateCount();
    }
  }

  if (tabs[0]) tabs[0].addEventListener('click', function () { setTab('items'); });
  if (tabs[1]) tabs[1].addEventListener('click', function () { setTab('recipes'); });
  if (tagClear) {
    tagClear.addEventListener('click', function () {
      state.tag = '';
      state.offset = 0;
      updateTagFilter();
      fetchData(true);
    });
  }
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

  var savedKind = prefs.get('content.tab', '');
  if (savedKind === 'items' || savedKind === 'recipes') {
    state.kind = savedKind;
    updateTables();
  }
  fetchData(true);
})();
