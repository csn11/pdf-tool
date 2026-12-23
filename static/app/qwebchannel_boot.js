(function () {
  if (typeof qt === "undefined" || !qt.webChannelTransport || !window.QWebChannel) {
    return;
  }
  new window.QWebChannel(qt.webChannelTransport, function (channel) {
    window.__bridge = channel.objects.bridge || null;
    if (typeof window.__bridgeReady === "function") {
      window.__bridgeReady(window.__bridge);
    }
    if (typeof window.__flushPendingPrintRequests === "function") {
      window.__flushPendingPrintRequests();
    }
  });
})();