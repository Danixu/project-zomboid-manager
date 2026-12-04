/* Full server INI editor: client-side filter over option rows. */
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
})();
