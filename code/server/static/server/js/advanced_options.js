/* Full server INI editor: filtering + rich editor for ServerWelcomeMessage. */
(function () {
  'use strict';
  var root = document.getElementById('adv-options');
  if (!root) return;
  var input = document.getElementById('adv-filter');
  var count = document.getElementById('adv-count');
  var rows = Array.prototype.slice.call(root.querySelectorAll('.adv-row'));
  var total = rows.length;

  function apply() {
    var query = (input.value || '').trim().toLowerCase();
    var visible = 0;
    rows.forEach(function (row) {
      var show = !query || (row.dataset.search || '').indexOf(query) !== -1;
      row.hidden = !show;
      if (show) visible++;
    });
    if (count) count.textContent = visible + ' / ' + total;
  }
  if (input) {
    input.addEventListener('input', apply);
    apply();
  }

  // ---------------------------------------------------------------------
  // ServerWelcomeMessage rich editor
  // Stored format: plain text + <LINE> + <RGB:r,g,b> (components 0..1).
  // ---------------------------------------------------------------------
  function pzRgbToCss(value) {
    var parts = String(value || '').split(',').map(function (part) {
      return parseFloat(part);
    });
    if (parts.length < 3 || parts.some(function (n) { return isNaN(n); })) {
      return 'rgb(255,255,255)';
    }
    var scale = parts.some(function (n) { return n > 1; }) ? 1 : 255;
    return 'rgb(' + parts.slice(0, 3).map(function (n) {
      return Math.max(0, Math.min(255, Math.round(n * scale)));
    }).join(',') + ')';
  }

  function parsePz(value) {
    var wrap = document.createElement('div');
    var parent = wrap;
    var text = String(value || '').replace(/\\n/g, '<LINE>').replace(/\n/g, '<LINE>');
    var parts = text.split(/(<LINE>|<SPACE>|<RGB:\s*[^>]+>)/gi);
    parts.forEach(function (part) {
      if (!part) return;
      if (/^<LINE>$/i.test(part)) {
        parent.appendChild(document.createElement('br'));
        return;
      }
      if (/^<SPACE>$/i.test(part)) {
        parent.appendChild(document.createTextNode(' '));
        return;
      }
      var rgb = part.match(/^<RGB:\s*([^>]+)>$/i);
      if (rgb) {
        var span = document.createElement('span');
        span.style.color = pzRgbToCss(rgb[1]);
        wrap.appendChild(span);
        parent = span;
        return;
      }
      parent.appendChild(document.createTextNode(part));
    });
    return wrap;
  }

  function cssToPz(value) {
    var text = String(value || '').trim();
    var match = text.match(/^rgba?\(\s*(\d+)\s*,\s*(\d+)\s*,\s*(\d+)/i);
    if (!match) {
      match = text.match(/^#([0-9a-f]{6})$/i);
      if (match) {
        var hex = match[1];
        match = [null,
          parseInt(hex.slice(0, 2), 16),
          parseInt(hex.slice(2, 4), 16),
          parseInt(hex.slice(4, 6), 16)];
      }
    }
    if (!match) return '1,1,1';
    function component(part) {
      var n = Math.round((parseInt(part, 10) / 255) * 1000) / 1000;
      return String(n).replace(/0+$/, '').replace(/\.$/, '') || '0';
    }
    return [component(match[1]), component(match[2]), component(match[3])].join(',');
  }

  function explicitColor(node) {
    if (!node || node.nodeType !== 1) return null;
    if (node.style && node.style.color) return node.style.color;
    if (node.tagName === 'FONT' && node.getAttribute('color')) {
      return node.getAttribute('color');
    }
    return null;
  }

  // Default Project Zomboid system/server chat colour (0,128,255).
  var SYSTEM_COLOR = '0,0.502,1';

  function serializePz(surface) {
    var out = '';
    var current = null;

    function protectTrailingSpaces() {
      var match = out.match(/ +$/);
      if (!match) return;
      out = out.slice(0, -match[0].length) + '<SPACE>'.repeat(match[0].length);
    }

    function emitColor(color) {
      if (color === current) return;
      // PZ trims whitespace immediately before a rich-text tag. Encode those
      // spaces explicitly as <SPACE> so "Hello <RGB:...>World" keeps its gap.
      protectTrailingSpaces();
      if (color) out += '<RGB:' + cssToPz(color) + '>';
      else if (current) out += '<RGB:' + SYSTEM_COLOR + '>';
      current = color;
    }

    function walk(node, inherited) {
      if (node.nodeType === 3) {
        var text = node.nodeValue.replace(/\u00a0/g, ' ');
        if (!text) return;
        emitColor(inherited);
        // PZ also trims spaces immediately after a rich-text tag. Encode
        // leading spaces as <SPACE> so "…<RGB> now" keeps the gap too.
        if (/<RGB:[^>]+>$/.test(out)) {
          var leading = text.match(/^ +/);
          if (leading) {
            text = '<SPACE>'.repeat(leading[0].length) + text.slice(leading[0].length);
          }
        }
        out += text.replace(/\n/g, '<LINE>');
        return;
      }
      if (node.nodeType !== 1) return;
      if (node.tagName === 'BR') {
        out += '<LINE>';
        return;
      }
      var color = explicitColor(node) || inherited;
      var block = /^(DIV|P|LI|UL|OL|H[1-6]|BLOCKQUOTE)$/i.test(node.tagName);
      if (block && out && !/<LINE>$/.test(out)) out += '<LINE>';
      Array.prototype.forEach.call(node.childNodes, function (child) {
        walk(child, color);
      });
      if (block && out && !/<LINE>$/.test(out)) out += '<LINE>';
    }

    Array.prototype.forEach.call(surface.childNodes, function (node) {
      walk(node, null);
    });
    out = out.replace(/^(?:<LINE>)+/, '').replace(/(?:<LINE>)+$/, '');
    out = out.replace(new RegExp('<RGB:' + SYSTEM_COLOR.replace(/\./g, '\\.') + '>$'), '');
    return out;
  }

  function initRichEditor(wrapper) {
    var source = wrapper.querySelector('[data-rich-source]');
    var surface = wrapper.querySelector('[data-rich-surface]');
    if (!source || !surface) return;
    var parsed = parsePz(source.value);
    while (parsed.firstChild) surface.appendChild(parsed.firstChild);
    source.hidden = true;
    var savedRange = null;

    function saveSelection() {
      var selection = window.getSelection();
      if (selection && selection.rangeCount && surface.contains(selection.anchorNode)) {
        savedRange = selection.getRangeAt(0).cloneRange();
      }
    }

    function restoreSelection() {
      surface.focus();
      if (!savedRange) return;
      var selection = window.getSelection();
      selection.removeAllRanges();
      selection.addRange(savedRange);
    }

    function sync() {
      source.value = serializePz(surface);
      source.dispatchEvent(new Event('input', { bubbles: true }));
    }

    function insertLineBreak() {
      if (!document.execCommand('insertLineBreak')) {
        document.execCommand('insertHTML', false, '<br>');
      }
    }

    surface.addEventListener('input', sync);
    surface.addEventListener('keyup', saveSelection);
    surface.addEventListener('mouseup', saveSelection);
    surface.addEventListener('keydown', function (event) {
      if (event.key === 'Enter') {
        event.preventDefault();
        insertLineBreak();
        sync();
      }
    });
    surface.addEventListener('paste', function (event) {
      event.preventDefault();
      var text = (event.clipboardData || window.clipboardData).getData('text/plain');
      document.execCommand('insertText', false, text);
      sync();
    });

    var form = source.closest('form');
    if (form) {
      form.addEventListener('submit', function () {
        source.value = serializePz(surface);
      });
    }

    Array.prototype.forEach.call(wrapper.querySelectorAll('[data-color]'), function (button) {
      button.addEventListener('mousedown', function (event) { event.preventDefault(); });
      button.addEventListener('click', function () {
        restoreSelection();
        document.execCommand('foreColor', false, button.dataset.color);
        sync();
      });
    });

    var custom = wrapper.querySelector('[data-rich-custom]');
    if (custom) {
      custom.addEventListener('mousedown', function (event) {
        event.stopPropagation();
        saveSelection();
      });
      custom.addEventListener('input', function () {
        restoreSelection();
        document.execCommand('foreColor', false, custom.value);
        sync();
      });
    }

    var lineButton = wrapper.querySelector('[data-rich-line]');
    if (lineButton) {
      lineButton.addEventListener('mousedown', function (event) { event.preventDefault(); });
      lineButton.addEventListener('click', function () {
        restoreSelection();
        insertLineBreak();
        sync();
      });
    }

    var clearButton = wrapper.querySelector('[data-rich-clear]');
    if (clearButton) {
      clearButton.addEventListener('mousedown', function (event) { event.preventDefault(); });
      clearButton.addEventListener('click', function () {
        restoreSelection();
        document.execCommand('removeFormat');
        sync();
      });
    }
  }

  Array.prototype.forEach.call(root.querySelectorAll('[data-rich-editor]'), initRichEditor);
})();
