/* Live map: player/vehicle markers over a cached PZ world map preview. */
(function () {
  'use strict';

  var POLL_MS = 5000;
  var MAX_VEHICLE_MARKERS = 800;

  function el(id) { return document.getElementById(id); }
  function setText(id, text) { var n = el(id); if (n) n.textContent = text; }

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
    cell: ds.i18nCell || 'Cell'
  };

  var canvas = el('pz-map-canvas');
  var image = el('pz-map-image');
  var grid = el('pz-map-grid');
  var markers = el('pz-map-markers');
  var viewport = el('pz-map-viewport');
  var badge = el('pz-map-badge');
  var badgeLabel = el('pz-map-badge-label');
  var showPlayers = el('pz-map-show-players');
  var showVehicles = el('pz-map-show-vehicles');
  var zoomLabel = el('pz-map-zoom-label');
  var noteEl = el('pz-map-note');
  var emptyEl = el('pz-map-empty');
  var bodyEl = el('pz-map-players-body');

  var state = {
    data: null,
    zoom: 1,
    imageLoaded: false,
    imageError: false,
    imageKey: null
  };

  function setBadge(kind, label) {
    if (badge) badge.className = 'badge ' + kind;
    if (badgeLabel) badgeLabel.textContent = label;
  }

  function applyZoom() {
    if (!canvas) return;
    canvas.style.width = (state.zoom * 100) + '%';
    if (zoomLabel) zoomLabel.textContent = Math.round(state.zoom * 100) + '%';
  }

  function setImage(data) {
    if (!image) return;
    if (!data.map_available) {
      state.imageLoaded = false;
      image.hidden = true;
      if (grid) grid.hidden = false;
      if (noteEl) noteEl.textContent = T.noMap;
      return;
    }
    var key = String(data.image_mtime || '') + '|' + data.map_name;
    if (state.imageError && state.imageKey === key) {
      image.hidden = true;
      if (grid) grid.hidden = false;
      if (noteEl) noteEl.textContent = T.noMap;
      return;
    }
    if (state.imageKey !== key) {
      state.imageKey = key;
      state.imageLoaded = false;
      state.imageError = false;
      var src = data.image_url + '?v=' + encodeURIComponent(data.image_mtime || '');
      if (image.getAttribute('src') !== src) image.src = src;
    }
    image.hidden = false;
    if (grid) grid.hidden = true;
    if (noteEl) noteEl.textContent = '';
  }

  if (image) {
    image.addEventListener('load', function () {
      state.imageLoaded = true;
      state.imageError = false;
      if (grid) grid.hidden = true;
      if (noteEl) noteEl.textContent = '';
    });
    image.addEventListener('error', function () {
      state.imageLoaded = false;
      state.imageError = true;
      image.hidden = true;
      if (grid) grid.hidden = false;
      if (noteEl) noteEl.textContent = T.noMap;
    });
  }

  function makeMarker(kind, item, label) {
    var marker = document.createElement('span');
    marker.className = 'pz-marker pz-marker-' + kind;
    marker.style.left = (item.position ? item.position.left : 50) + '%';
    marker.style.top = (item.position ? item.position.top : 50) + '%';
    if (!item.position || !item.position.inside) marker.classList.add('is-outside');
    var dot = document.createElement('i');
    dot.className = 'pz-marker-dot';
    marker.appendChild(dot);
    if (label) {
      var text = document.createElement('span');
      text.className = 'pz-marker-label';
      text.textContent = label;
      marker.appendChild(text);
    }
    marker.title = label || '';
    return marker;
  }

  function renderMarkers(data) {
    if (!markers) return;
    while (markers.firstChild) markers.removeChild(markers.firstChild);

    if (showPlayers && showPlayers.checked) {
      (data.players || []).forEach(function (player) {
        var marker = makeMarker('player', player, player.username || player.name || '');
        if (player.is_dead) marker.classList.add('is-dead');
        if (player.online === false) marker.classList.add('is-offline');
        if (player.steamid) marker.dataset.steamid = player.steamid;
        markers.appendChild(marker);
      });
    }
    if (showVehicles && showVehicles.checked) {
      (data.vehicles || []).slice(0, MAX_VEHICLE_MARKERS).forEach(function (vehicle) {
        markers.appendChild(makeMarker('vehicle', vehicle, '#' + vehicle.id));
      });
    }
  }

  function renderPlayers(data) {
    if (!bodyEl) return;
    while (bodyEl.firstChild) bodyEl.removeChild(bodyEl.firstChild);
    var players = data.players || [];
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

  function render(data) {
    state.data = data;
    setText('pz-map-name', data.map_name || '—');
    setText('pz-map-player-count', data.player_count || 0);
    setText('pz-map-vehicle-count', data.vehicle_count || 0);
    setText('pz-map-updated', T.updated + ' ' + new Date().toLocaleTimeString());
    setBadge(data.running ? 'ok' : 'danger', data.running ? T.live : T.offline);
    if (emptyEl) {
      emptyEl.hidden = !!(data.players && data.players.length);
      emptyEl.textContent = T.noPlayers;
    }
    setImage(data);
    if (canvas) {
      var bounds = data.bounds || {};
      var width = Math.max(1, (bounds.max_x - bounds.min_x + 1) || 66);
      var height = Math.max(1, (bounds.max_y - bounds.min_y + 1) || 53);
      if (data.image_size && data.image_size[0] > 0) {
        canvas.style.aspectRatio = data.image_size[0] + ' / ' + data.image_size[1];
      } else {
        canvas.style.aspectRatio = width + ' / ' + height;
      }
    }
    if (noteEl) {
      if (!data.map_available) noteEl.textContent = T.noMap;
      else if (data.vehicles_truncated) noteEl.textContent = T.vehiclesLimited.replace('{count}', MAX_VEHICLE_MARKERS);
      else noteEl.textContent = '';
    }
    renderMarkers(data);
    renderPlayers(data);
    applyZoom();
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

  function setZoom(value) {
    state.zoom = Math.max(1, Math.min(6, value));
    applyZoom();
  }

  if (el('pz-map-zoom-in')) el('pz-map-zoom-in').addEventListener('click', function () {
    var centerX = viewport ? (viewport.scrollLeft + viewport.clientWidth / 2) : 0;
    var centerY = viewport ? (viewport.scrollTop + viewport.clientHeight / 2) : 0;
    var old = state.zoom;
    setZoom(state.zoom + 0.5);
    if (viewport && state.zoom !== old) {
      var ratio = state.zoom / old;
      viewport.scrollLeft = centerX * ratio - viewport.clientWidth / 2;
      viewport.scrollTop = centerY * ratio - viewport.clientHeight / 2;
    }
  });
  if (el('pz-map-zoom-out')) el('pz-map-zoom-out').addEventListener('click', function () {
    setZoom(state.zoom - 0.5);
  });
  if (el('pz-map-fit')) el('pz-map-fit').addEventListener('click', function () {
    setZoom(1);
    if (viewport) { viewport.scrollLeft = 0; viewport.scrollTop = 0; }
  });
  if (viewport) {
    viewport.addEventListener('wheel', function (event) {
      if (!event.deltaY) return;
      event.preventDefault();
      var rect = viewport.getBoundingClientRect();
      var pointerX = event.clientX - rect.left;
      var pointerY = event.clientY - rect.top;
      var worldX = viewport.scrollLeft + pointerX;
      var worldY = viewport.scrollTop + pointerY;
      var oldZoom = state.zoom;
      setZoom(state.zoom * (event.deltaY < 0 ? 1.15 : 1 / 1.15));
      if (state.zoom !== oldZoom) {
        var ratio = state.zoom / oldZoom;
        viewport.scrollLeft = worldX * ratio - pointerX;
        viewport.scrollTop = worldY * ratio - pointerY;
      }
    }, { passive: false });

    var drag = null;
    viewport.addEventListener('mousedown', function (event) {
      if (event.button !== 0) return;
      drag = {
        x: event.clientX,
        y: event.clientY,
        left: viewport.scrollLeft,
        top: viewport.scrollTop
      };
      viewport.classList.add('is-dragging');
      event.preventDefault();
    });
    window.addEventListener('mousemove', function (event) {
      if (!drag) return;
      viewport.scrollLeft = drag.left - (event.clientX - drag.x);
      viewport.scrollTop = drag.top - (event.clientY - drag.y);
    });
    window.addEventListener('mouseup', function () {
      if (!drag) return;
      drag = null;
      viewport.classList.remove('is-dragging');
    });
  }

  if (showPlayers) showPlayers.addEventListener('change', function () {
    if (state.data) renderMarkers(state.data);
  });
  if (showVehicles) showVehicles.addEventListener('change', function () {
    if (state.data) renderMarkers(state.data);
  });

  if (image && image.complete && image.naturalWidth) {
    state.imageLoaded = true;
    if (grid) grid.hidden = true;
  }
  applyZoom();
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
