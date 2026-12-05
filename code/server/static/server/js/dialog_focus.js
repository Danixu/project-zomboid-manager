/* Return focus to the opener after a native <dialog> closes. */
(function () {
  'use strict';
  if (!window.HTMLDialogElement || !HTMLDialogElement.prototype.showModal) return;
  var nativeShowModal = HTMLDialogElement.prototype.showModal;
  if (nativeShowModal.pzFocusPatched) return;

  var patched = function () {
    this.pzReturnFocus = document.activeElement;
    return nativeShowModal.apply(this, arguments);
  };
  patched.pzFocusPatched = true;
  HTMLDialogElement.prototype.showModal = patched;

  // The close event does not bubble, so listen in the capture phase.
  document.addEventListener('close', function (event) {
    var dialog = event.target;
    if (!dialog || dialog.tagName !== 'DIALOG') return;
    // If another modal is opening, do not steal its focus.
    if (document.querySelector('dialog[open]')) return;
    var target = dialog.pzReturnFocus;
    dialog.pzReturnFocus = null;
    if (target && document.contains(target) && typeof target.focus === 'function') {
      try { target.focus(); } catch (e) { /* ignore */ }
    }
  }, true);
})();
