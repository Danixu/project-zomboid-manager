/* Small, safe localStorage preference helper. */
(function () {
  'use strict';
  var PREFIX = 'pzm.';

  function get(key, fallback) {
    try {
      var value = window.localStorage.getItem(PREFIX + key);
      return value === null ? fallback : JSON.parse(value);
    } catch (e) {
      return fallback;
    }
  }

  function set(key, value) {
    try {
      window.localStorage.setItem(PREFIX + key, JSON.stringify(value));
    } catch (e) { /* private mode / storage disabled */ }
  }

  window.pzPrefs = { get: get, set: set };
})();
