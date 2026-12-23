(function () {
  function defineGetOrInsertComputed(proto) {
    if (!proto || typeof proto.getOrInsertComputed === "function") {
      return;
    }
    Object.defineProperty(proto, "getOrInsertComputed", {
      configurable: true,
      writable: true,
      value: function (key, callback) {
        if (this.has(key)) {
          return this.get(key);
        }
        var value = callback(key);
        this.set(key, value);
        return value;
      },
    });
  }

  defineGetOrInsertComputed(Map.prototype);
  defineGetOrInsertComputed(WeakMap.prototype);

  // Math.sumPrecise is a staged ECMAScript proposal that the embedded
  // Chromium does not implement yet. PDF.js relies on it while saving
  // documents; without it saveDocument throws and saving silently fails.
  if (typeof Math.sumPrecise !== "function") {
    Object.defineProperty(Math, "sumPrecise", {
      configurable: true,
      writable: true,
      value: function (values) {
        var total = 0;
        for (var value of values) {
          total += Number(value);
        }
        return total;
      },
    });
  }

  // Chromium print is not wired up by Qt WebEngine and crashes the process
  // when invoked, so PDF.js printing is delegated to Python through the
  // QWebChannel bridge. PDF.js captures this function as the "native" print
  // entry point during module load, so it must be replaced before viewer.mjs
  // runs.
  var pendingPrintRequests = [];

  function sendPrintRequest() {
    var payload = JSON.stringify({ type: "print" });
    if (
      window.__bridge &&
      typeof window.__bridge.handleIpc === "function"
    ) {
      try {
        window.__bridge.handleIpc(payload);
        return;
      } catch (error) {
        console.error("print bridge failed", error);
      }
    }
    pendingPrintRequests.push(payload);
  }

  window.__flushPendingPrintRequests = function () {
    while (pendingPrintRequests.length > 0) {
      var payload = pendingPrintRequests.shift();
      try {
        window.__bridge.handleIpc(payload);
      } catch (error) {
        console.error("print bridge flush failed", error);
      }
    }
  };

  window.print = function () {
    sendPrintRequest();
  };
})();