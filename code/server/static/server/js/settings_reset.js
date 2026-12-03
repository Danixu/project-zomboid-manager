/* Settings pages: never keep unsaved edits when the user leaves the page.
 *
 * Pressing "Save settings" is the only way to persist changes. When the user
 * navigates to another page and comes back (browser back/forward cache or a
 * restored form state), the form is reset to the values rendered by the
 * server, i.e. the saved configuration.
 */
(function () {
  function resetForms() {
    var forms = document.querySelectorAll('form');
    for (var i = 0; i < forms.length; i++) {
      try { forms[i].reset(); } catch (e) { /* ignore */ }
    }
  }

  // `pageshow` fires for normal loads AND when the page is restored from the
  // back/forward cache (where the browser keeps the user's edits). Running the
  // reset again in the next task also covers browsers that restore form state
  // just after the event.
  window.addEventListener('pageshow', function () {
    resetForms();
    window.setTimeout(resetForms, 0);
  });
})();
