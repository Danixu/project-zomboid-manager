/* Close every EventSource as soon as the page is left.
 *
 * Browsers normally do this themselves, but with HTTP/1.1 and rapid
 * navigation the old SSE sockets can still occupy the per-origin connection
 * pool while the next page is loading. Closing them explicitly frees the slots
 * immediately.
 */
(function () {
  'use strict';
  var Native = window.EventSource;
  if (!Native) return;

  var instances = new Set();

  function TrackedEventSource(url, options) {
    var source = new Native(url, options);
    instances.add(source);
    return source;
  }
  TrackedEventSource.prototype = Native.prototype;
  ['CONNECTING', 'OPEN', 'CLOSED'].forEach(function (key) {
    if (Native[key] !== undefined) TrackedEventSource[key] = Native[key];
  });
  window.EventSource = TrackedEventSource;

  function closeAll() {
    instances.forEach(function (source) {
      try { source.close(); } catch (e) { /* ignore */ }
    });
    instances.clear();
  }

  window.addEventListener('pagehide', closeAll);
  window.addEventListener('beforeunload', closeAll);
})();
