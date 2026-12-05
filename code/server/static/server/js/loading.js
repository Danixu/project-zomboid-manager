/* Shared loading state for form submits and AJAX buttons. */
(function () {
  'use strict';

  function set(button, loading) {
    if (!button) return;
    if (loading) {
      if (!button.dataset.loadingWasDisabled) {
        button.dataset.loadingWasDisabled = button.disabled ? '1' : '0';
      }
      button.classList.add('is-loading');
      button.setAttribute('aria-busy', 'true');
      if (button.form) button.form.setAttribute('aria-busy', 'true');
      button.disabled = true;
    } else {
      button.classList.remove('is-loading');
      button.removeAttribute('aria-busy');
      if (button.form) button.form.removeAttribute('aria-busy');
      if (button.dataset.loadingWasDisabled !== '1') button.disabled = false;
      delete button.dataset.loadingWasDisabled;
    }
  }

  window.pzLoading = { set: set };

  // Normal POST forms: show the spinner until the browser navigates away.
  // Forms with data-managed-loading handle their own AJAX lifecycle.
  document.addEventListener('submit', function (event) {
    var form = event.target;
    if (!form || form.tagName !== 'FORM') return;
    if (form.hasAttribute('data-managed-loading') || form.hasAttribute('data-no-loading')) return;
    var button = event.submitter || form.querySelector(
      'button[type="submit"], button:not([type]), input[type="submit"]'
    );
    if (!button) return;
    set(button, true);
    // A confirm handler may cancel the submit after this listener runs.
    window.setTimeout(function () {
      if (event.defaultPrevented) set(button, false);
    }, 0);
  }, false);
})();
