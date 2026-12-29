/*
 * Desktop glue for the application-owned viewer entry (static/index.html).
 *
 * static/index.html keeps the official viewer document byte-for-byte except
 * for the resource paths, so viewer.mjs still bootstraps the app itself
 * (webViewerLoad is self-executing). This module must therefore NOT import
 * viewer.mjs, or the whole application would be initialized twice.
 *
 * It only listens for the public lifecycle and publishes window.DesktopPdf,
 * which is the single surface main.py drives:
 *
 *   save / addStamp / toggleEditorMode / undo / redo / print / findNext / closeSearch
 *
 * Resource urls are re-pointed from the official defaults (../web/... relative
 * to pdfjs/web/) to site-root absolute paths, so they stay correct no matter
 * where this module lives. static/pdfjs/ is never touched.
 */

const RESOURCE_OPTIONS = {
  workerSrc: "/pdfjs/build/pdf.worker.mjs",
  cMapUrl: "/pdfjs/web/cmaps/",
  standardFontDataUrl: "/pdfjs/web/standard_fonts/",
  wasmUrl: "/pdfjs/web/wasm/",
  iccUrl: "/pdfjs/web/iccs/",
  imageResourcesPath: "/pdfjs/web/images/",
};

const EDITOR_MODE = {
  NONE: 0,
  FREETEXT: 1,
  HIGHLIGHT: 9,
  STAMP: 13,
  INK: 15,
};

let uiManager = null;
let announced = false;

function app() {
  return window.PDFViewerApplication ?? null;
}

const pendingPosts = [];

function flushPendingPosts() {
  if (typeof window.__bridgeReady !== "function") {
    return;
  }
  while (pendingPosts.length > 0) {
    const payload = pendingPosts.shift();
    try {
      window.__bridge.handleIpc(payload);
    } catch (error) {
      console.error("bridge flush failed", error);
    }
  }
}

function post(message) {
  try {
    const payload = JSON.stringify(message);
    if (window.__bridge && typeof window.__bridge.handleIpc === "function") {
      window.__bridge.handleIpc(payload);
      return;
    }
    if (window.ipc && typeof window.ipc.postMessage === "function") {
      window.ipc.postMessage(payload);
      return;
    }
    pendingPosts.push(payload);
  } catch (error) {
    console.error("ipc post failed", error);
  }
}

window.__bridgeReady = function (bridge) {
  window.__bridge = bridge;
  flushPendingPosts();
};

if (window.__bridge) {
  flushPendingPosts();
}

function applyResourceOptions() {
  const options = window.PDFViewerApplicationOptions;
  if (!options) {
    return;
  }
  try {
    for (const [name, value] of Object.entries(RESOURCE_OPTIONS)) {
      options.set(name, value);
    }
  } catch (error) {
    console.error("failed to apply viewer options", error);
  }
}

function bytesToBase64(bytes) {
  const chunk = 0x8000;
  let binary = "";
  for (let offset = 0; offset < bytes.length; offset += chunk) {
    binary += String.fromCharCode.apply(
      null,
      bytes.subarray(offset, offset + chunk)
    );
  }
  return btoa(binary);
}

async function save(requestId, intent = "save-result") {
  const current = app();
  if (!current || !current.pdfDocument) {
    post({ type: "save-failed", requestId, reason: "no-document" });
    return false;
  }
  try {
    const data = await current.pdfDocument.saveDocument(
      current.externalServices.printToPDF
    );
    post({
      type: intent,
      requestId,
      base64: bytesToBase64(data),
    });
    return true;
  } catch (error) {
    const reason = error instanceof Error ? error.message : String(error);
    console.error("save failed", error);
    post({ type: "save-failed", requestId, reason });
    return false;
  }
}

function saveAs(requestId) {
  return save(requestId, "save-as-result");
}

function toggleEditorMode(mode) {
  const eventBus = app()?.eventBus;
  if (!eventBus) {
    return false;
  }
  const current = app()?.pdfViewer?.annotationEditorMode ?? EDITOR_MODE.NONE;
  const next = current === mode ? EDITOR_MODE.NONE : mode;
  eventBus.dispatch("switchannotationeditormode", {
    source: window,
    mode: next,
  });
  return true;
}

function addStamp(encoded) {
  if (typeof encoded !== "string" || !encoded) {
    return false;
  }
  const picker = document.getElementById("editorStampAddImage");
  if (!picker) {
    return false;
  }
  try {
    const binary = atob(encoded);
    const bytes = new Uint8Array(binary.length);
    for (let index = 0; index < binary.length; index += 1) {
      bytes[index] = binary.charCodeAt(index);
    }
    const file = new File([bytes], "stamp-image", { type: "image/png" });
    const transfer = new DataTransfer();
    transfer.items.add(file);
    picker.files = transfer.files;
    picker.dispatchEvent(new Event("change", { bubbles: true }));
    return true;
  } catch (error) {
    console.error("add stamp failed", error);
    return false;
  }
}

function undo() {
  if (uiManager && typeof uiManager.undo === "function") {
    uiManager.undo();
    return true;
  }
  return false;
}

function redo() {
  if (uiManager && typeof uiManager.redo === "function") {
    uiManager.redo();
    return true;
  }
  return false;
}

function print() {
  const current = app();
  if (!current || typeof current.print !== "function") {
    return false;
  }
  current.print();
  return true;
}

function findNext(query, forward = true, again = false) {
  const eventBus = app()?.eventBus;
  if (!eventBus) {
    return false;
  }
  eventBus.dispatch("find", {
    source: window,
    type: again ? "again" : "",
    query: query ?? "",
    caseSensitive: false,
    entireWord: false,
    highlightAll: true,
    findPrevious: !forward,
    matchDiacritics: false,
  });
  return true;
}

function closeSearch() {
  const eventBus = app()?.eventBus;
  if (!eventBus) {
    return false;
  }
  eventBus.dispatch("findbarclose", { source: window });
  return true;
}

function openPdf(url) {
  if (typeof url !== "string" || !url) {
    return false;
  }
  let attempts = 0;
  const attempt = () => {
    const current = app();
    if (current && typeof current.open === "function") {
      try {
        current.open({ url });
      } catch (error) {
        console.error("open pdf failed", error);
        post({ type: "open-failed", reason: String(error) });
      }
      return;
    }
    if (attempts >= 200) {
      post({ type: "open-failed", reason: "viewer-not-ready" });
      return;
    }
    attempts += 1;
    window.setTimeout(attempt, 20);
  };
  attempt();
  return true;
}

function announceReady(current) {
  if (announced || !current) {
    return;
  }
  announced = true;
  const eventBus = current.eventBus;
  eventBus.on("documentloaded", () => {
    post({ type: "doc-loaded", pageCount: current.pagesCount ?? 0 });
  });
  eventBus.on("pagechanging", event => {
    if (event.pageNumber) {
      post({ type: "page-changed", page: event.pageNumber });
    }
  });
  eventBus.on("passwordrequest", () => {
    post({ type: "password-request" });
  });
  eventBus.on("annotationeditoruimanager", ({ uiManager: manager }) => {
    uiManager = manager;
  });
  // The viewer's own download button renders the document to a blob URL and
  // clicks an <a download>. The embedded Chromium never surfaces that as a
  // downloadable request, so it appears to do nothing. Route the intent
  // through the bridge instead, which saves the document in place (overwrite
  // the current source file) in Python after user confirmation.
  eventBus.on("download", () => {
    post({ type: "save-request" });
  });
  // Application-owned "Save As" button, added to the main toolbar next to
  // Print/Download. Not part of the native viewer DOM, so bind it here once.
  const saveAsButton = document.getElementById("saveAsButton");
  if (saveAsButton && !saveAsButton.dataset.bound) {
    saveAsButton.dataset.bound = "1";
    const locale = window.__PDFJS_LOCALE_BOOT__ || navigator.language || "";
    const saveAsLabel = locale.toLowerCase().startsWith("zh") ? "另存为" : "Save As";
    saveAsButton.title = saveAsLabel;
    saveAsButton.setAttribute("aria-label", saveAsLabel);
    saveAsButton.addEventListener("click", () => {
      post({ type: "save-as-request" });
    });
  }
  // Application-owned "Add Watermark" button, placed right after the stamp
  // (add image) button. It opens the same watermark tab as the menu item.
  const watermarkButton = document.getElementById("watermarkButton");
  if (watermarkButton && !watermarkButton.dataset.bound) {
    watermarkButton.dataset.bound = "1";
    const locale = window.__PDFJS_LOCALE_BOOT__ || navigator.language || "";
    const watermarkLabel = locale.toLowerCase().startsWith("zh") ? "添加水印" : "Add Watermark";
    watermarkButton.title = watermarkLabel;
    watermarkButton.setAttribute("aria-label", watermarkLabel);
    watermarkButton.addEventListener("click", () => {
      post({ type: "watermark" });
    });
  }
  // Application-owned "OCR" button, placed right after the "Add Watermark"
  // button. It opens the same OCR tab as the menu item.
  const ocrButton = document.getElementById("ocrButton");
  if (ocrButton && !ocrButton.dataset.bound) {
    ocrButton.dataset.bound = "1";
    const locale = window.__PDFJS_LOCALE_BOOT__ || navigator.language || "";
    const ocrLabel = locale.toLowerCase().startsWith("zh") ? "OCR 文字识别" : "OCR Text Recognition";
    ocrButton.title = ocrLabel;
    ocrButton.setAttribute("aria-label", ocrLabel);
    ocrButton.addEventListener("click", () => {
      post({ type: "ocr" });
    });
  }
  // The native "Open File" button dispatches the viewer's "openfile" event,
  // which reloads the document inside the current tab. The desktop app
  // instead opens every document in its own tab. Intercept the click in the
  // capture phase (ahead of the viewer's own target-phase handler) so the
  // native in-place behaviour never runs, and route the intent to Python via
  // the same "open" message used by the File -> Open menu item.
  const openFileButton = document.getElementById("secondaryOpenFile");
  if (openFileButton && !openFileButton.dataset.bridgeBound) {
    openFileButton.dataset.bridgeBound = "1";
    openFileButton.addEventListener(
      "click",
      event => {
        event.preventDefault();
        event.stopImmediatePropagation();
        post({ type: "open" });
      },
      true
    );
  }
  current.save = function saveFromNativeButton() {
    return save(`native-save-${Date.now()}`);
  };
  current.print = function printFromNativeButton() {
    print();
  };
  post({ type: "toolbar-ready" });
}

function tryAnnounce() {
  const current = app();
  if (!current || !current.eventBus) {
    return false;
  }
  announceReady(current);
  return true;
}

function scheduleAnnounce() {
  if (announced) {
    return;
  }
  let attempts = 0;
  const tick = () => {
    if (tryAnnounce() || attempts >= 200) {
      return;
    }
    attempts += 1;
    window.setTimeout(tick, 20);
  };
  tick();
}

applyResourceOptions();

window.DesktopPdf = {
  openPdf,
  save,
  saveAs,
  addStamp,
  toggleEditorMode,
  undo,
  redo,
  print,
  findNext,
  closeSearch,
  modes: EDITOR_MODE,
};

window.addEventListener("webviewerloaded", scheduleAnnounce);
scheduleAnnounce();

window.addEventListener("error", event => {
  console.error("viewer runtime error", event.error);
});