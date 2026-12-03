/* Server settings: when "Self-managed mods" is enabled, lock the manual
 * Workshop Items / Mods ID fields so it is obvious at a glance that the app
 * will not write them to the server INI.
 *
 * The fields stay submitted (readOnly, not disabled) so the saved profile
 * keeps its values if the checkbox is turned off again later.
 */
(function () {
  function init() {
    var form = document.getElementById('server-config-form');
    if (!form) return;
    var toggle = form.querySelector('input[name="SELF_MANAGED_MODS"]');
    if (!toggle) return;

    var fields = [
      form.querySelector('input[name="WORKSHOP_IDS"]'),
      form.querySelector('input[name="MOD_IDS"]')
    ].filter(Boolean);

    function apply() {
      var locked = !!toggle.checked;
      fields.forEach(function (input) {
        input.readOnly = locked;
        input.classList.toggle('cfg-locked', locked);
        input.setAttribute('aria-disabled', locked ? 'true' : 'false');
        var hint = input.parentNode.querySelector('.cfg-locked-hint');
        if (hint) hint.hidden = !locked;
      });
    }

    toggle.addEventListener('change', apply);
    // settings_reset.js restores the rendered values on pageshow; re-apply
    // afterwards so the lock state always matches the visible checkbox.
    window.addEventListener('pageshow', function () {
      apply();
      window.setTimeout(apply, 0);
    });
    apply();
  }

  if (document.readyState === 'loading') {
    document.addEventListener('DOMContentLoaded', init);
  } else {
    init();
  }
})();
