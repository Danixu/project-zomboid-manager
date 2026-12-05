/* Live map: player/vehicle markers over a cached PZ world map preview.
 *
 * Features: persisted view/filters, minimap, culling, vehicle clustering,
 * trails, follow mode, popups, search, distance tool, CSV export, fullscreen,
 * keyboard shortcuts and marker accessibility.
 */
(function () {
  'use strict';

  var POLL_MS = 5000;
  var MAX_VEHICLE_MARKERS = 800;
  var MAX_ZOOM = 12;
  var CELL_SIZE = 300;
  var TRAIL_LIMIT = 24;
  var CLUSTER_ZOOM = 1.8;
  var LABEL_ZOOM = 1.6;

  function el(id) { return document.getElementById(id); }
  function setText(id, text) { var n = el(id); if (n) n.textContent = text; }
  function clamp(value, minimum, maximum) {
    return Math.max(minimum, Math.min(maximum, value));
  }

  var root = el('pz-map');
  if (!root) return;
  var ds = root.dataset;
  var canManageUsers = ds.canManageUsers === '1';
  var T = {
    offline: ds.i18nOffline || 'Server stopped.',
    live: ds.i18nLive || 'Live',
    updated: ds.i18nUpdated || 'updated',
    noPlayers: ds.i18nNoPlayers || 'No players in the world.',
    noVehicles: ds.i18nNoVehicles || 'No vehicles found.',
    vehiclesLimited: ds.i18nVehiclesLimited || 'Showing up to {count} vehicles',
    noMap: ds.i18nNoMap || 'Map preview not available.',
    online: ds.i18nOnline || 'Online',
    lastKnown: ds.i18nLastKnown || 'Last known',
    unknown: ds.i18nUnknown || 'Unknown',
    dead: ds.i18nDead || 'Dead',
    cell: ds.i18nCell || 'Cell',
    copySteam: ds.i18nCopySteam || 'Copy SteamID',
    profile: ds.i18nProfile || 'Profile',
    follow: ds.i18nFollow || 'Follow',
    unfollow: ds.i18nUnfollow || 'Unfollow',
    fullscreen: ds.i18nFullscreen || 'Fullscreen',
    exitFullscreen: ds.i18nExitFullscreen || 'Exit fullscreen',
    units: ds.i18nUnits || 'units',
    cells: ds.i18nCells || 'cells',
    inMeta: ds.i18nInMeta || 'In meta',
    vehicles: ds.i18nVehicles || 'Vehicles',
    measureStart: ds.i18nMeasureStart || 'Click two points on the map to measure.',
    measureSecond: ds.i18nMeasureSecond || 'Now click the second point.'
  };

  var prefs = window.pzPrefs || {
    get: function (_key, fallback) { return fallback; },
    set: function () {}
  };

  var canvas = el('pz-map-canvas');
  var image = el('pz-map-image');
  var grid = el('pz-map-grid');
  var tileLayer = el('pz-map-tile-layer');
  var markers = el('pz-map-markers');
  var trailsSvg = el('pz-map-trails');
  var measureSvg = el('pz-map-measure-layer');
  var measureLabel = el('pz-map-measure-label');
  var viewport = el('pz-map-viewport');
  var minimap = el('pz-map-minimap');
  var minimapImg = el('pz-map-minimap-img');
  var minimapRect = el('pz-map-minimap-rect');
  var popup = el('pz-map-popup');
  var popupBody = el('pz-map-popup-body');
  var popupClose = el('pz-map-popup-close');
  var badge = el('pz-map-badge');
  var badgeLabel = el('pz-map-badge-label');
  var showPlayers = el('pz-map-show-players');
  var showVehicles = el('pz-map-show-vehicles');
  var onlineOnly = el('pz-map-online-only');
  var hideDead = el('pz-map-hide-dead');
  var inMetaOnly = el('pz-map-in-meta-only');
  var showLabels = el('pz-map-show-labels');
  var vehicleLabels = el('pz-map-vehicle-labels');
  var searchInput = el('pz-map-search');
  var zoomLabel = el('pz-map-zoom-label');
  var noteEl = el('pz-map-note');
  var followNote = el('pz-map-follow-note');
  var cursorEl = el('pz-map-cursor');
  var measureHint = el('pz-map-measure-hint');
  var emptyEl = el('pz-map-empty');
  var bodyEl = el('pz-map-players-body');

  var state = {
    data: null,
    zoom: 1,
    maxZoom: MAX_ZOOM,
    imageLoaded: false,
    imageError: false,
    imageKey: null,
    imageUrl: '',
    imageVersion: '',
    imageWidth: null,
    showPlayers: true,
    showVehicles: true,
    onlineOnly: false,
    hideDead: false,
    inMetaOnly: false,
    labels: false,
    vehicleLabels: false,
    search: '',
    follow: '',
    measure: false,
    measurePoints: [],
    restored: false,
    savedScroll: { x: 0, y: 0 },
    markerElements: [],
    tiles: null,
    tileKey: '',
    trails: {},
    dragMoved: false,
    saveTimer: null,
    cullFrame: null
  };

  function bounds() { return (state.data && state.data.bounds) || {}; }

  function worldFromPercent(left, top) {
    var b = bounds();
    var width = Math.max(1, (b.max_x || 0) - (b.min_x || 0) + 1);
    var height = Math.max(1, (b.max_y || 0) - (b.min_y || 0) + 1);
    var cellX = (b.min_x || 0) + (left / 100) * width;
    var cellY = (b.min_y || 0) + (top / 100) * height;
    return { x: cellX * CELL_SIZE, y: cellY * CELL_SIZE, cellX: cellX, cellY: cellY };
  }

  function percentFromEvent(event) {
    var rect = canvas.getBoundingClientRect();
    return {
      left: clamp(((event.clientX - rect.left) / rect.width) * 100, 0, 100),
      top: clamp(((event.clientY - rect.top) / rect.height) * 100, 0, 100)
    };
  }

  function setBadge(kind, label) {
    if (badge) badge.className = 'badge ' + kind;
    if (badgeLabel) badgeLabel.textContent = label;
  }

  function previewWidthForZoom() {
    if (state.zoom >= 4) return 2200;
    if (state.zoom >= 2) return 1600;
    return 768;
  }

  function updateImageSource(force) {
    if (!image || !state.imageUrl) return;
    var width = previewWidthForZoom();
    if (!force && state.imageWidth === width) return;
    state.imageWidth = width;
    var src = state.imageUrl + '?v=' + encodeURIComponent(state.imageVersion || '') +
      '&w=' + width;
    if (image.getAttribute('src') !== src) {
      state.imageLoaded = false;
      image.src = src;
    }
    if (minimapImg) {
      minimapImg.src = state.imageUrl + '?v=' +
        encodeURIComponent(state.imageVersion || '') + '&w=768';
    }
  }

  function applyZoom() {
    if (!canvas) return;
    canvas.style.width = (state.zoom * 100) + '%';
    if (zoomLabel) zoomLabel.textContent = Math.round(state.zoom * 100) + '%';
    if (canvas) {
      canvas.classList.toggle('show-labels', state.labels || state.zoom >= LABEL_ZOOM);
      canvas.classList.toggle('show-vehicle-labels', state.vehicleLabels);
    }
    updateImageSource(false);
    renderTiles();
    updateMinimap();
  }

  function setZoom(value, clientX, clientY) {
    var next = clamp(value, 1, state.maxZoom);
    if (Math.abs(next - state.zoom) < 0.001) return;
    var vpRect = viewport.getBoundingClientRect();
    var px = clientX === undefined ? vpRect.width / 2 : clientX - vpRect.left;
    var py = clientY === undefined ? vpRect.height / 2 : clientY - vpRect.top;
    var width = canvas.offsetWidth || 1;
    var height = canvas.offsetHeight || 1;
    var worldX = (viewport.scrollLeft + px) / width;
    var worldY = (viewport.scrollTop + py) / height;
    state.zoom = next;
    applyZoom();
    viewport.scrollLeft = worldX * canvas.offsetWidth - px;
    viewport.scrollTop = worldY * canvas.offsetHeight - py;
    if (state.data) renderMarkers(state.data);
    updateMinimap();
    scheduleCull();
    saveState();
  }

  function setImage(data) {
    if (!image) return;
    if (!data.map_available) {
      state.imageLoaded = false;
      image.hidden = true;
      if (grid) grid.hidden = false;
      if (minimap) minimap.hidden = true;
      if (noteEl) noteEl.textContent = T.noMap;
      return;
    }
    var key = String(data.image_mtime || '') + '|' + data.map_name;
    if (state.imageError && state.imageKey === key) {
      image.hidden = true;
      if (grid) grid.hidden = false;
      if (minimap) minimap.hidden = true;
      if (noteEl) noteEl.textContent = T.noMap;
      return;
    }
    if (state.imageKey !== key) {
      state.imageKey = key;
      state.imageUrl = data.image_url;
      state.imageVersion = data.image_mtime || '';
      state.imageLoaded = false;
      state.imageError = false;
      state.imageWidth = null;
      updateImageSource(true);
    }
    image.hidden = false;
    if (grid) grid.hidden = true;
    if (minimap) minimap.hidden = false;
    if (noteEl) noteEl.textContent = '';
  }

  if (image) {
    image.addEventListener('load', function () {
      state.imageLoaded = true;
      state.imageError = false;
      if (grid) grid.hidden = true;
      if (minimap) minimap.hidden = false;
      if (noteEl) noteEl.textContent = '';
      updateMinimap();
    });
    image.addEventListener('error', function () {
      state.imageLoaded = false;
      state.imageError = true;
      image.hidden = true;
      if (grid) grid.hidden = false;
      if (minimap) minimap.hidden = true;
      if (noteEl) noteEl.textContent = T.noMap;
    });
  }

  function updateMinimap() {
    if (!minimap || minimap.hidden || !minimapRect) return;
    var width = canvas.offsetWidth || 1;
    var height = canvas.offsetHeight || 1;
    var vw = viewport.clientWidth;
    var vh = viewport.clientHeight;
    var left = clamp((viewport.scrollLeft / width) * 100, 0, 100);
    var top = clamp((viewport.scrollTop / height) * 100, 0, 100);
    minimapRect.style.left = left + '%';
    minimapRect.style.top = top + '%';
    minimapRect.style.width = Math.min(100, (vw / width) * 100) + '%';
    minimapRect.style.height = Math.min(100, (vh / height) * 100) + '%';
  }

  function updateCursor(event) {
    if (!cursorEl || !state.data) return;
    var p = percentFromEvent(event);
    var world = worldFromPercent(p.left, p.top);
    cursorEl.textContent = 'X ' + Math.round(world.x) + ' · Y ' + Math.round(world.y) +
      ' · ' + T.cell + ' ' + Math.round(world.cellX) + ',' + Math.round(world.cellY);
  }

  function drawTrails() {
    if (!trailsSvg) return;
    while (trailsSvg.firstChild) trailsSvg.removeChild(trailsSvg.firstChild);
    if (!state.showPlayers) return;
    Object.keys(state.trails).forEach(function (key) {
      var points = state.trails[key];
      if (!points || points.length < 2) return;
      var line = document.createElementNS('http://www.w3.org/2000/svg', 'polyline');
      line.setAttribute('points', points.map(function (p) {
        return p.left.toFixed(2) + ',' + p.top.toFixed(2);
      }).join(' '));
      line.setAttribute('class', 'pz-map-trail');
      trailsSvg.appendChild(line);
    });
  }

  function updateTrails(players) {
    var seen = {};
    (players || []).forEach(function (player) {
      var key = player.username || player.steamid || player.name;
      if (!key || !player.position) return;
      seen[key] = true;
      var trail = state.trails[key] || [];
      var last = trail[trail.length - 1];
      if (!last || Math.abs(last.left - player.position.left) > 0.08 ||
          Math.abs(last.top - player.position.top) > 0.08) {
        trail.push({ left: player.position.left, top: player.position.top });
        if (trail.length > TRAIL_LIMIT) trail = trail.slice(-TRAIL_LIMIT);
        state.trails[key] = trail;
      }
    });
    Object.keys(state.trails).forEach(function (key) {
      if (!seen[key]) delete state.trails[key];
    });
    drawTrails();
  }

  function matchesSearch(object) {
    var q = state.search;
    if (!q) return true;
    var text = [object.username, object.name, object.steamid, object.id].join(' ').toLowerCase();
    return text.indexOf(q) !== -1;
  }

  function filteredPlayers(data) {
    return (data.players || []).filter(function (player) {
      if (state.onlineOnly && player.online !== true) return false;
      if (state.hideDead && player.is_dead) return false;
      return matchesSearch(player);
    });
  }

  function filteredVehicles(data) {
    return (data.vehicles || []).filter(function (vehicle) {
      if (state.inMetaOnly && !vehicle.in_meta) return false;
      return matchesSearch(vehicle);
    });
  }

  function makeMarker(kind, item, label, position) {
    var marker = document.createElement('span');
    marker.className = 'pz-marker pz-marker-' + kind;
    marker.style.left = (position.left || 0) + '%';
    marker.style.top = (position.top || 0) + '%';
    marker.tabIndex = 0;
    marker.setAttribute('role', 'button');
    marker.setAttribute('aria-label', label);
    marker._left = position.left;
    marker._top = position.top;
    if (!position.inside) marker.classList.add('is-outside');
    if (item.is_dead) marker.classList.add('is-dead');
    if (item.online === false) marker.classList.add('is-offline');
    if (item.in_meta) marker.classList.add('is-in-meta');
    if (item.z !== undefined && item.z !== null) {
      marker.classList.add('pz-z-' + clamp(Math.round(item.z || 0), 0, 4));
      marker.dataset.z = String(Math.round(item.z || 0));
    }
    var dot = document.createElement('i');
    dot.className = 'pz-marker-dot';
    marker.appendChild(dot);
    if (label) {
      var text = document.createElement('span');
      text.className = 'pz-marker-label';
      text.textContent = label;
      marker.appendChild(text);
    }
    marker.title = label;
    marker.addEventListener('click', function (event) {
      event.stopPropagation();
      showPopup(item, kind, marker);
    });
    marker.addEventListener('keydown', function (event) {
      if (event.key === 'Enter' || event.key === ' ') {
        event.preventDefault();
        showPopup(item, kind, marker);
      }
    });
    return marker;
  }

  function setTiles(data) {
    state.tiles = data.tiles || null;
    if (state.tiles && state.tiles.max_zoom) {
      var configured = Number(state.tiles.max_zoom);
      if (configured >= 1) {
        state.maxZoom = configured;
        if (state.zoom > state.maxZoom) state.zoom = state.maxZoom;
      }
    }
    state.tileKey = '';
    renderTiles();
  }

  function renderTiles() {
    if (!tileLayer) return;
    var tiles = state.tiles;
    var manifest = tiles && tiles.manifest;
    if (!tiles || tiles.status !== 'ready' || !manifest || !manifest.levels) {
      tileLayer.hidden = true;
      while (tileLayer.firstChild) tileLayer.removeChild(tileLayer.firstChild);
      state.tileKey = '';
      return;
    }
    tileLayer.hidden = false;
    var width = canvas.offsetWidth || 1;
    var height = canvas.offsetHeight || 1;
    var levels = manifest.levels || [];
    var level = levels[levels.length - 1];
    for (var i = 0; i < levels.length; i++) {
      if (levels[i].width >= width) {
        level = levels[i];
        break;
      }
    }
    if (!level) return;
    var cols = level.cols;
    var rows = level.rows;
    var left = (viewport.scrollLeft / width) * cols;
    var top = (viewport.scrollTop / height) * rows;
    var right = ((viewport.scrollLeft + viewport.clientWidth) / width) * cols;
    var bottom = ((viewport.scrollTop + viewport.clientHeight) / height) * rows;
    var x0 = Math.max(0, Math.floor(left) - 1);
    var y0 = Math.max(0, Math.floor(top) - 1);
    var x1 = Math.min(cols - 1, Math.ceil(right) + 1);
    var y1 = Math.min(rows - 1, Math.ceil(bottom) + 1);
    var key = level.z + ':' + x0 + ':' + y0 + ':' + x1 + ':' + y1;
    if (key === state.tileKey) return;
    state.tileKey = key;
    while (tileLayer.firstChild) tileLayer.removeChild(tileLayer.firstChild);
    var base = (tiles.base_url || '') +
      encodeURIComponent(tiles.key || '') + '/' +
      encodeURIComponent(tiles.version || '');
    for (var y = y0; y <= y1; y++) {
      for (var x = x0; x <= x1; x++) {
        var tile = document.createElement('img');
        tile.className = 'pz-map-tile';
        tile.alt = '';
        tile.loading = 'eager';
        tile.draggable = false;
        tile.style.left = (x / cols * 100) + '%';
        tile.style.top = (y / rows * 100) + '%';
        tile.style.width = (100 / cols) + '%';
        tile.style.height = (100 / rows) + '%';
        tile.src = base + '/' + level.z + '/' + x + '/' + y + '.webp';
        tile.addEventListener('error', function () { this.hidden = true; });
        tileLayer.appendChild(tile);
      }
    }
  }

  function renderMarkers(data) {
    if (!markers) return;
    while (markers.firstChild) markers.removeChild(markers.firstChild);
    state.markerElements = [];

    if (state.showPlayers) {
      filteredPlayers(data).forEach(function (player) {
        var label = player.username || player.name || '';
        var marker = makeMarker('player', player, label, player.position || { left: 0, top: 0 });
        markers.appendChild(marker);
        state.markerElements.push(marker);
      });
    }

    if (state.showVehicles) {
      var vehicles = filteredVehicles(data);
      if (state.zoom < CLUSTER_ZOOM) {
        var clusters = {};
        vehicles.forEach(function (vehicle) {
          if (!vehicle.position) return;
          var key = vehicle.position.cell_x + ',' + vehicle.position.cell_y;
          var group = clusters[key] || { cells: [0, 0], count: 0, left: 0, top: 0 };
          group.count++;
          group.left += vehicle.position.left;
          group.top += vehicle.position.top;
          clusters[key] = group;
        });
        Object.keys(clusters).forEach(function (key) {
          var group = clusters[key];
          var position = {
            left: group.left / group.count,
            top: group.top / group.count,
            inside: true
          };
          var marker = makeMarker(
            'vehicle', { id: group.count }, group.count + ' ' + T.vehicles, position
          );
          marker.classList.add('is-cluster');
          marker.dataset.cell = key;
          var clusterDot = marker.querySelector('.pz-marker-dot');
          if (clusterDot) clusterDot.dataset.count = String(group.count);
          marker.addEventListener('click', function (event) {
            event.stopPropagation();
            var parts = key.split(',');
            setZoom(2.4);
            var left = ((parseFloat(parts[0]) - (bounds().min_x || 0)) /
              Math.max(1, (bounds().max_x || 0) - (bounds().min_x || 0) + 1)) * 100;
            var top = ((parseFloat(parts[1]) - (bounds().min_y || 0)) /
              Math.max(1, (bounds().max_y || 0) - (bounds().min_y || 0) + 1)) * 100;
            centerOnPercent(left, top);
          });
          markers.appendChild(marker);
          state.markerElements.push(marker);
        });
      } else {
        vehicles.slice(0, MAX_VEHICLE_MARKERS).forEach(function (vehicle) {
          var marker = makeMarker('vehicle', vehicle, '#' + vehicle.id,
            vehicle.position || { left: 0, top: 0 });
          markers.appendChild(marker);
          state.markerElements.push(marker);
        });
      }
    }
    updateCulling();
  }

  function scheduleCull() {
    if (state.cullFrame) return;
    state.cullFrame = window.requestAnimationFrame(function () {
      state.cullFrame = null;
      updateCulling();
    });
  }

  function updateCulling() {
    if (!viewport || !canvas) return;
    var vw = viewport.clientWidth;
    var vh = viewport.clientHeight;
    var width = canvas.offsetWidth || 1;
    var height = canvas.offsetHeight || 1;
    var left = (viewport.scrollLeft / width) * 100;
    var top = (viewport.scrollTop / height) * 100;
    var right = left + (vw / width) * 100;
    var bottom = top + (vh / height) * 100;
    var margin = 3;
    state.markerElements.forEach(function (marker) {
      var visible = marker._left >= left - margin && marker._left <= right + margin &&
        marker._top >= top - margin && marker._top <= bottom + margin;
      marker.hidden = !visible;
    });
  }

  function centerOnPercent(left, top) {
    if (!viewport || !canvas) return;
    viewport.scrollLeft = (left / 100) * canvas.offsetWidth - viewport.clientWidth / 2;
    viewport.scrollTop = (top / 100) * canvas.offsetHeight - viewport.clientHeight / 2;
    updateMinimap();
    scheduleCull();
    saveState();
  }

  function followPlayer() {
    if (!state.follow || !state.data) {
      if (followNote) followNote.textContent = '';
      return;
    }
    var player = (state.data.players || []).filter(function (row) {
      return (row.username || row.name) === state.follow;
    })[0];
    if (!player || !player.position) {
      if (followNote) followNote.textContent = '';
      return;
    }
    if (followNote) followNote.textContent = '▶ ' + state.follow;
    centerOnPercent(player.position.left, player.position.top);
  }

  function closePopup() {
    if (popup) popup.hidden = true;
    state.popupItem = null;
  }

  function showPopup(item, kind, anchor) {
    if (!popup || !popupBody) return;
    state.popupItem = item;
    popupBody.textContent = '';
    var title = document.createElement('strong');
    title.textContent = kind === 'vehicle'
      ? ('#' + item.id + (item.in_meta ? ' · ' + T.inMeta : ''))
      : (item.username || item.name || '—');
    popupBody.appendChild(title);
    var details = document.createElement('div');
    details.className = 'pz-map-popup-meta';
    if (kind === 'player') {
      details.textContent = (item.is_dead ? T.dead : (item.online === true ? T.online :
        (item.online === false ? T.lastKnown : T.unknown))) +
        ' · X ' + Math.round(item.x) + ' · Y ' + Math.round(item.y) +
        ' · Z ' + Math.round(item.z || 0) +
        (item.position ? ' · ' + T.cell + ' ' + item.position.cell_x + ',' + item.position.cell_y : '') +
        (item.steamid ? ' · ' + item.steamid : '');
    } else {
      details.textContent = 'X ' + Math.round(item.x) + ' · Y ' + Math.round(item.y) +
        (item.position ? ' · ' + T.cell + ' ' + item.position.cell_x + ',' + item.position.cell_y : '');
    }
    popupBody.appendChild(details);

    var actions = document.createElement('div');
    actions.className = 'pz-map-popup-actions';
    if (kind === 'player' && item.steamid) {
      var copy = document.createElement('button');
      copy.type = 'button';
      copy.className = 'btn btn-ghost btn-sm';
      copy.textContent = T.copySteam;
      copy.addEventListener('click', function () {
        if (navigator.clipboard) navigator.clipboard.writeText(item.steamid);
      });
      actions.appendChild(copy);
    }
    if (kind === 'player' && canManageUsers && item.username && ds.profileUrl) {
      var link = document.createElement('a');
      link.className = 'btn btn-ghost btn-sm';
      link.href = ds.profileUrl.replace('__USER__', encodeURIComponent(item.username));
      link.textContent = T.profile;
      actions.appendChild(link);
    }
    if (kind === 'player' && item.username) {
      var follow = document.createElement('button');
      follow.type = 'button';
      follow.className = 'btn btn-ghost btn-sm';
      follow.textContent = state.follow === item.username ? T.unfollow : T.follow;
      follow.addEventListener('click', function () {
        state.follow = state.follow === item.username ? '' : item.username;
        saveState();
        followPlayer();
        closePopup();
      });
      actions.appendChild(follow);
    }
    popupBody.appendChild(actions);
    popup.hidden = false;
    var rect = anchor.getBoundingClientRect();
    var width = 320;
    var left = clamp(rect.left, 8, window.innerWidth - width - 8);
    var top = clamp(rect.bottom + 6, 8, window.innerHeight - 180);
    popup.style.left = left + 'px';
    popup.style.top = top + 'px';
  }

  function renderPlayers(data) {
    if (!bodyEl) return;
    while (bodyEl.firstChild) bodyEl.removeChild(bodyEl.firstChild);
    var players = filteredPlayers(data);
    if (!players.length) {
      var tr = document.createElement('tr');
      var td = document.createElement('td');
      td.colSpan = 5;
      td.className = 'muted';
      td.textContent = T.noPlayers;
      tr.appendChild(td);
      bodyEl.appendChild(tr);
      return;
    }
    players.forEach(function (player) {
      var tr = document.createElement('tr');
      var nameTd = document.createElement('td');
      var name = player.username || player.name || '—';
      if (canManageUsers && player.username && ds.profileUrl) {
        var link = document.createElement('a');
        link.href = ds.profileUrl.replace('__USER__', encodeURIComponent(player.username));
        link.textContent = name;
        nameTd.appendChild(link);
      } else {
        nameTd.textContent = name;
      }
      tr.appendChild(nameTd);

      var statusTd = document.createElement('td');
      var badgeEl = document.createElement('span');
      if (player.is_dead) {
        badgeEl.className = 'badge danger';
        badgeEl.textContent = T.dead;
      } else if (player.online === true) {
        badgeEl.className = 'badge ok';
        badgeEl.textContent = T.online;
      } else if (player.online === false) {
        badgeEl.className = 'badge warn';
        badgeEl.textContent = T.lastKnown;
      } else {
        badgeEl.className = 'badge warn';
        badgeEl.textContent = T.unknown;
      }
      statusTd.appendChild(badgeEl);
      tr.appendChild(statusTd);

      var coordsTd = document.createElement('td');
      coordsTd.className = 'muted small';
      coordsTd.textContent = Math.round(player.x) + ', ' + Math.round(player.y) + ', ' + Math.round(player.z || 0);
      tr.appendChild(coordsTd);

      var cellTd = document.createElement('td');
      cellTd.className = 'muted small';
      cellTd.textContent = player.position ? (player.position.cell_x + ', ' + player.position.cell_y) : '—';
      tr.appendChild(cellTd);

      var steamTd = document.createElement('td');
      steamTd.className = 'muted small';
      steamTd.textContent = player.steamid || '—';
      tr.appendChild(steamTd);
      bodyEl.appendChild(tr);
    });
  }

  function updateCounters(data) {
    var players = filteredPlayers(data);
    var vehicles = filteredVehicles(data);
    setText('pz-map-player-count', players.length);
    setText('pz-map-vehicle-count', vehicles.length);
    if (emptyEl) {
      emptyEl.hidden = players.length > 0;
      emptyEl.textContent = T.noPlayers;
    }
    if (noteEl) {
      if (!data.map_available) noteEl.textContent = T.noMap;
      else if (data.vehicles_truncated) noteEl.textContent = T.vehiclesLimited.replace('{count}', MAX_VEHICLE_MARKERS);
      else noteEl.textContent = '';
    }
  }

  function render(data) {
    state.data = data;
    setText('pz-map-name', data.map_name || '—');
    setText('pz-map-updated', T.updated + ' ' + new Date().toLocaleTimeString());
    setBadge(data.running ? 'ok' : 'danger', data.running ? T.live : T.offline);
    updateTrails(filteredPlayers(data));
    setImage(data);
    setTiles(data);
    if (canvas) {
      var b = data.bounds || {};
      var width = Math.max(1, (b.max_x - b.min_x + 1) || 66);
      var height = Math.max(1, (b.max_y - b.min_y + 1) || 53);
      if (data.image_size && data.image_size[0] > 0) {
        canvas.style.aspectRatio = data.image_size[0] + ' / ' + data.image_size[1];
      } else {
        canvas.style.aspectRatio = width + ' / ' + height;
      }
    }
    updateCounters(data);
    renderMarkers(data);
    renderPlayers(data);
    applyZoom();
    if (state.follow) followPlayer();
    if (!state.restored) {
      state.restored = true;
      restoreScroll();
    }
  }

  function filteredCount() {
    return state.data ? filteredPlayers(state.data).length : 0;
  }

  function exportCsv() {
    if (!state.data) return;
    var rows = [['Player', 'Status', 'X', 'Y', 'Z', 'CellX', 'CellY', 'SteamID']];
    filteredPlayers(state.data).forEach(function (player) {
      rows.push([
        player.username || player.name || '',
        player.is_dead ? 'dead' : (player.online === true ? 'online' : 'last_known'),
        Math.round(player.x), Math.round(player.y), Math.round(player.z || 0),
        player.position ? player.position.cell_x : '',
        player.position ? player.position.cell_y : '',
        player.steamid || ''
      ]);
    });
    var csv = rows.map(function (row) {
      return row.map(function (value) {
        return '"' + String(value).replace(/"/g, '""') + '"';
      }).join(',');
    }).join('\n');
    var blob = new Blob([csv], { type: 'text/csv;charset=utf-8' });
    var link = document.createElement('a');
    link.href = URL.createObjectURL(blob);
    link.download = 'pz-map-players.csv';
    document.body.appendChild(link);
    link.click();
    link.remove();
    window.setTimeout(function () { URL.revokeObjectURL(link.href); }, 1000);
  }

  function exportPng() {
    if (!state.data || !image || !image.naturalWidth) return;
    var width = image.naturalWidth;
    var height = image.naturalHeight;
    var capture = document.createElement('canvas');
    capture.width = width;
    capture.height = height;
    var context = capture.getContext('2d');
    context.drawImage(image, 0, 0, width, height);
    filteredPlayers(state.data).forEach(function (player) {
      if (!player.position) return;
      var x = (player.position.left / 100) * width;
      var y = (player.position.top / 100) * height;
      context.beginPath();
      context.arc(x, y, 5, 0, Math.PI * 2);
      context.fillStyle = player.is_dead ? '#8a8f88' : (player.online === true ? '#8fb537' : '#c79a3a');
      context.fill();
      if (state.labels) {
        context.fillStyle = '#ffffff';
        context.font = '12px sans-serif';
        context.fillText(player.username || player.name || '', x + 8, y + 4);
      }
    });
    filteredVehicles(state.data).forEach(function (vehicle) {
      if (!vehicle.position) return;
      var x = (vehicle.position.left / 100) * width;
      var y = (vehicle.position.top / 100) * height;
      context.fillStyle = vehicle.in_meta ? '#6b8fb5' : '#c79a3a';
      context.fillRect(x - 3, y - 3, 6, 6);
    });
    capture.toBlob(function (blob) {
      if (!blob) return;
      var link = document.createElement('a');
      link.href = URL.createObjectURL(blob);
      link.download = 'pz-map.png';
      document.body.appendChild(link);
      link.click();
      link.remove();
      window.setTimeout(function () { URL.revokeObjectURL(link.href); }, 1000);
    });
  }

  function measurePoint(left, top) {
    var point = document.createElementNS('http://www.w3.org/2000/svg', 'circle');
    point.setAttribute('cx', left);
    point.setAttribute('cy', top);
    point.setAttribute('r', '0.8');
    point.setAttribute('class', 'pz-map-measure-point');
    measureSvg.appendChild(point);
  }

  function drawMeasure() {
    if (!measureSvg) return;
    while (measureSvg.firstChild) measureSvg.removeChild(measureSvg.firstChild);
    if (measureLabel) measureLabel.hidden = true;
    var points = state.measurePoints;
    if (state.measure && measureHint) {
      measureHint.textContent = points.length ? T.measureSecond : T.measureStart;
    } else if (measureHint) {
      measureHint.textContent = '';
    }
    if (!points.length) return;
    measurePoint(points[0].left, points[0].top);
    if (points.length === 1) return;
    var line = document.createElementNS('http://www.w3.org/2000/svg', 'line');
    line.setAttribute('x1', points[0].left);
    line.setAttribute('y1', points[0].top);
    line.setAttribute('x2', points[1].left);
    line.setAttribute('y2', points[1].top);
    line.setAttribute('class', 'pz-map-measure-line');
    measureSvg.appendChild(line);
    measurePoint(points[1].left, points[1].top);
    var a = worldFromPercent(points[0].left, points[0].top);
    var b = worldFromPercent(points[1].left, points[1].top);
    var distance = Math.hypot(a.x - b.x, a.y - b.y);
    if (measureLabel) {
      measureLabel.hidden = false;
      measureLabel.textContent = Math.round(distance) + ' ' + T.units + ' · ' +
        (distance / CELL_SIZE).toFixed(1) + ' ' + T.cells;
      measureLabel.style.left = ((points[0].left + points[1].left) / 2) + '%';
      measureLabel.style.top = ((points[0].top + points[1].top) / 2) + '%';
    }
    if (measureHint) measureHint.textContent = T.measureStart;
  }

  function toggleMeasure() {
    state.measure = !state.measure;
    state.measurePoints = [];
    state.dragMoved = false;
    viewport.classList.toggle('is-measuring', state.measure);
    drawMeasure();
    var button = el('pz-map-measure');
    if (button) {
      button.classList.toggle('is-active', state.measure);
      button.setAttribute('aria-pressed', state.measure ? 'true' : 'false');
    }
  }

  function parseHash() {
    var result = {};
    var hash = (window.location.hash || '').replace(/^#/, '');
    hash.split('&').forEach(function (part) {
      var pair = part.split('=');
      if (pair[0]) result[decodeURIComponent(pair[0])] = decodeURIComponent(pair[1] || '');
    });
    return result;
  }

  function boolValue(value, fallback) {
    if (value === undefined || value === null || value === '') return fallback;
    return value === true || value === '1' || value === 'true';
  }

  function loadState() {
    var saved = prefs.get('map.state', {});
    var hash = parseHash();
    var merged = Object.assign({}, saved, hash);
    state.zoom = clamp(parseFloat(merged.zoom) || 1, 1, state.maxZoom);
    state.showPlayers = boolValue(merged.players, true);
    state.showVehicles = boolValue(merged.vehicles, true);
    state.onlineOnly = boolValue(merged.online, false);
    state.hideDead = boolValue(merged.dead, false);
    state.inMetaOnly = boolValue(merged.meta, false);
    state.labels = boolValue(merged.labels, false);
    state.vehicleLabels = boolValue(merged.vlabels, false);
    state.search = String(merged.search || '').toLowerCase();
    state.follow = String(merged.follow || '');
    state.savedScroll = {
      x: clamp(parseFloat(merged.x) || 0, 0, 1),
      y: clamp(parseFloat(merged.y) || 0, 0, 1)
    };
    if (showPlayers) showPlayers.checked = state.showPlayers;
    if (showVehicles) showVehicles.checked = state.showVehicles;
    if (onlineOnly) onlineOnly.checked = state.onlineOnly;
    if (hideDead) hideDead.checked = state.hideDead;
    if (inMetaOnly) inMetaOnly.checked = state.inMetaOnly;
    if (showLabels) showLabels.checked = state.labels;
    if (vehicleLabels) vehicleLabels.checked = state.vehicleLabels;
    if (searchInput) searchInput.value = state.search;
    applyZoom();
  }

  function saveState() {
    var settings = {
      zoom: state.zoom,
      x: viewport ? (viewport.scrollLeft / Math.max(1, canvas.offsetWidth)) : 0,
      y: viewport ? (viewport.scrollTop / Math.max(1, canvas.offsetHeight)) : 0,
      players: state.showPlayers,
      vehicles: state.showVehicles,
      online: state.onlineOnly,
      dead: state.hideDead,
      meta: state.inMetaOnly,
      labels: state.labels,
      vlabels: state.vehicleLabels,
      search: state.search,
      follow: state.follow
    };
    prefs.set('map.state', settings);
    if (state.saveTimer) window.clearTimeout(state.saveTimer);
    state.saveTimer = window.setTimeout(function () {
      var hash = [
        'z=' + settings.zoom.toFixed(2),
        'x=' + settings.x.toFixed(4),
        'y=' + settings.y.toFixed(4),
        'players=' + (settings.players ? '1' : '0'),
        'vehicles=' + (settings.vehicles ? '1' : '0'),
        'online=' + (settings.online ? '1' : '0'),
        'dead=' + (settings.dead ? '1' : '0'),
        'meta=' + (settings.meta ? '1' : '0'),
        'labels=' + (settings.labels ? '1' : '0'),
        'vlabels=' + (settings.vlabels ? '1' : '0')
      ];
      if (settings.follow) hash.push('follow=' + encodeURIComponent(settings.follow));
      if (settings.search) hash.push('search=' + encodeURIComponent(settings.search));
      try {
        window.history.replaceState(null, '', '#' + hash.join('&'));
      } catch (e) { /* ignore */ }
    }, 250);
  }

  function restoreScroll() {
    if (!viewport || !canvas) return;
    viewport.scrollLeft = state.savedScroll.x * canvas.offsetWidth;
    viewport.scrollTop = state.savedScroll.y * canvas.offsetHeight;
    updateMinimap();
    scheduleCull();
  }

  function applyFilterInputs() {
    state.showPlayers = showPlayers ? showPlayers.checked : state.showPlayers;
    state.showVehicles = showVehicles ? showVehicles.checked : state.showVehicles;
    state.onlineOnly = onlineOnly ? onlineOnly.checked : state.onlineOnly;
    state.hideDead = hideDead ? hideDead.checked : state.hideDead;
    state.inMetaOnly = inMetaOnly ? inMetaOnly.checked : state.inMetaOnly;
    state.labels = showLabels ? showLabels.checked : state.labels;
    state.vehicleLabels = vehicleLabels ? vehicleLabels.checked : state.vehicleLabels;
    state.search = searchInput ? searchInput.value.trim().toLowerCase() : state.search;
    document.querySelectorAll('.pz-map-legend-item').forEach(function (item) {
      item.classList.toggle('is-active', {
        players: state.showPlayers,
        dead: !state.hideDead,
        vehicles: state.showVehicles,
        in_meta: state.inMetaOnly
      }[item.dataset.legend]);
    });
    if (state.data) {
      updateCounters(state.data);
      renderMarkers(state.data);
      renderPlayers(state.data);
    }
    applyZoom();
    saveState();
  }

  function fetchData() {
    if (document.hidden) return;
    fetch(ds.dataUrl, {
      credentials: 'same-origin',
      headers: { 'X-Requested-With': 'XMLHttpRequest' }
    }).then(function (res) {
      if (!res.ok) throw new Error('http ' + res.status);
      return res.json();
    }).then(render).catch(function () {
      setBadge('danger', T.offline);
    });
  }

  function removeMeasure() {
    state.measure = false;
    state.measurePoints = [];
    state.dragMoved = false;
    if (viewport) viewport.classList.remove('is-measuring');
    drawMeasure();
    var button = el('pz-map-measure');
    if (button) {
      button.classList.remove('is-active');
      button.setAttribute('aria-pressed', 'false');
    }
  }

  function toggleFullscreen() {
    if (!document.fullscreenElement) {
      if (root.requestFullscreen) root.requestFullscreen();
    } else if (document.exitFullscreen) {
      document.exitFullscreen();
    }
  }

  loadState();

  document.querySelectorAll('.pz-map-legend-item').forEach(function (item) {
    item.addEventListener('click', function () {
      var kind = item.dataset.legend;
      if (kind === 'players') showPlayers.checked = !showPlayers.checked;
      else if (kind === 'vehicles') showVehicles.checked = !showVehicles.checked;
      else if (kind === 'dead') hideDead.checked = !hideDead.checked;
      else if (kind === 'in_meta') inMetaOnly.checked = !inMetaOnly.checked;
      applyFilterInputs();
    });
  });

  [showPlayers, showVehicles, onlineOnly, hideDead, inMetaOnly, showLabels, vehicleLabels].forEach(function (input) {
    if (input) input.addEventListener('change', applyFilterInputs);
  });
  if (searchInput) searchInput.addEventListener('input', applyFilterInputs);

  if (el('pz-map-zoom-in')) el('pz-map-zoom-in').addEventListener('click', function () { setZoom(state.zoom * 1.2); });
  if (el('pz-map-zoom-out')) el('pz-map-zoom-out').addEventListener('click', function () { setZoom(state.zoom / 1.2); });
  if (el('pz-map-fit')) el('pz-map-fit').addEventListener('click', function () {
    setZoom(1);
    viewport.scrollLeft = 0;
    viewport.scrollTop = 0;
    saveState();
  });
  if (el('pz-map-measure')) el('pz-map-measure').addEventListener('click', toggleMeasure);
  if (el('pz-map-export-csv')) el('pz-map-export-csv').addEventListener('click', exportCsv);
  if (el('pz-map-export-png')) el('pz-map-export-png').addEventListener('click', exportPng);
  if (el('pz-map-fullscreen')) el('pz-map-fullscreen').addEventListener('click', toggleFullscreen);
  if (popupClose) popupClose.addEventListener('click', closePopup);
  if (followNote) followNote.addEventListener('click', function () {
    state.follow = '';
    saveState();
    followPlayer();
  });
  if (minimap) minimap.addEventListener('click', function (event) {
    var rect = minimap.getBoundingClientRect();
    var x = (event.clientX - rect.left) / rect.width;
    var y = (event.clientY - rect.top) / rect.height;
    viewport.scrollLeft = x * canvas.offsetWidth - viewport.clientWidth / 2;
    viewport.scrollTop = y * canvas.offsetHeight - viewport.clientHeight / 2;
    updateMinimap();
    scheduleCull();
    saveState();
  });
  document.addEventListener('fullscreenchange', function () {
    var button = el('pz-map-fullscreen');
    if (button) button.textContent = document.fullscreenElement ? T.exitFullscreen : T.fullscreen;
  });
  document.addEventListener('click', function (event) {
    if (popup && !popup.hidden && !popup.contains(event.target) &&
        !markers.contains(event.target)) closePopup();
  });

  if (viewport) {
    viewport.addEventListener('wheel', function (event) {
      if (!event.deltaY) return;
      event.preventDefault();
      setZoom(state.zoom * (event.deltaY < 0 ? 1.15 : 1 / 1.15), event.clientX, event.clientY);
    }, { passive: false });
    viewport.addEventListener('dblclick', function (event) {
      var p = percentFromEvent(event);
      setZoom(state.zoom * 1.5);
      centerOnPercent(p.left, p.top);
    });
    viewport.addEventListener('mousemove', updateCursor);
    viewport.addEventListener('mouseleave', function () { if (cursorEl) cursorEl.textContent = '—'; });
    viewport.addEventListener('scroll', function () {
      renderTiles();
      updateMinimap();
      scheduleCull();
      saveState();
    });
    viewport.addEventListener('click', function (event) {
      if (!state.measure || state.dragMoved) return;
      var p = percentFromEvent(event);
      if (state.measurePoints.length >= 2) state.measurePoints = [];
      state.measurePoints.push(p);
      drawMeasure();
    });

    var drag = null;
    viewport.addEventListener('mousedown', function (event) {
      if (event.button !== 0) return;
      if (state.measure) {
        state.dragMoved = false;
        return;
      }
      drag = { x: event.clientX, y: event.clientY, left: viewport.scrollLeft, top: viewport.scrollTop };
      state.dragMoved = false;
      viewport.classList.add('is-dragging');
      event.preventDefault();
    });
    window.addEventListener('mousemove', function (event) {
      if (!drag) return;
      var dx = event.clientX - drag.x;
      var dy = event.clientY - drag.y;
      if (Math.abs(dx) + Math.abs(dy) > 3) state.dragMoved = true;
      viewport.scrollLeft = drag.left - dx;
      viewport.scrollTop = drag.top - dy;
    });
    window.addEventListener('mouseup', function () {
      if (!drag) return;
      drag = null;
      viewport.classList.remove('is-dragging');
    });
  }

  document.addEventListener('keydown', function (event) {
    var tag = (document.activeElement && document.activeElement.tagName) || '';
    if (/^(INPUT|TEXTAREA|SELECT)$/.test(tag) || event.ctrlKey || event.metaKey || event.altKey) return;
    if (event.key === '+' || event.key === '=') { event.preventDefault(); setZoom(state.zoom * 1.2); }
    else if (event.key === '-') { event.preventDefault(); setZoom(state.zoom / 1.2); }
    else if (event.key === 'f' || event.key === 'F') { event.preventDefault(); toggleFullscreen(); }
    else if (event.key === 'Escape') { closePopup(); removeMeasure(); }
    else if (event.key.startsWith('Arrow')) {
      event.preventDefault();
      var step = 80;
      if (event.key === 'ArrowLeft') viewport.scrollLeft -= step;
      if (event.key === 'ArrowRight') viewport.scrollLeft += step;
      if (event.key === 'ArrowUp') viewport.scrollTop -= step;
      if (event.key === 'ArrowDown') viewport.scrollTop += step;
      updateMinimap(); scheduleCull(); saveState();
    }
  });

  if (image && image.complete && image.naturalWidth) {
    state.imageLoaded = true;
    if (grid) grid.hidden = true;
  }
  applyFilterInputs();
  if (window.EventSource && ds.streamUrl) {
    var stream = new EventSource(ds.streamUrl);
    stream.addEventListener('map', function (event) {
      try { render(JSON.parse(event.data)); } catch (e) { /* ignore */ }
    });
  } else {
    fetchData();
    window.setInterval(fetchData, POLL_MS);
  }
})();
