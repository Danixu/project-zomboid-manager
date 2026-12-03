/* Settings forms: show an "unsaved changes" badge and warn before leaving. */
(function () {
  var forms = document.querySelectorAll('form[data-dirty-form]');
  if (!forms.length) return;

  function snapshot(form) {
    var data = new FormData(form);
    var pairs = [];
    data.forEach(function (value, key) {
      pairs.push(key + '=' + value);
    });
    pairs.sort();
    return pairs.join('&');
  }

  var states = [];

  function init(form) {
    var badge = form.querySelector('[data-dirty-badge]');
    var state = {
      form: form,
      badge: badge,
      initial: snapshot(form),
      dirty: false
    };
    state.update = function () {
      state.dirty = snapshot(form) !== state.initial;
      if (badge) badge.hidden = !state.dirty;
      form.classList.toggle('is-dirty', state.dirty);
    };
    form.addEventListener('input', state.update);
    form.addEventListener('change', state.update);
    form.addEventListener('reset', function () {
      window.setTimeout(function () {
        state.initial = snapshot(form);
        state.update();
      }, 0);
    });
    form.addEventListener('submit', function () {
      // A real save is not an "unsaved changes" navigation.
      state.dirty = false;
      if (badge) badge.hidden = true;
      form.classList.remove('is-dirty');
    });
    state.update();
    states.push(state);
  }

  for (var i = 0; i < forms.length; i++) init(forms[i]);

  window.addEventListener('pageshow', function () {
    // settings_reset.js restores the rendered values on pageshow.
    window.setTimeout(function () {
      states.forEach(function (state) {
        state.initial = snapshot(state.form);
        state.update();
      });
    }, 0);
  });

  window.addEventListener('beforeunload', function (event) {
    if (!states.some(function (state) { return state.dirty; })) return;
    event.preventDefault();
    event.returnValue = '';
  });
})();
