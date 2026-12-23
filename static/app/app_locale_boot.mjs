const params = new URLSearchParams(window.location.search);
const locale = params.get("locale");

window.__PDFJS_LOCALE_BOOT__ = locale || "";

if (locale) {
  try {
    Object.defineProperty(navigator, "language", { configurable: true, get: () => locale });
    Object.defineProperty(navigator, "languages", { configurable: true, get: () => [locale] });
  } catch (error) {
    console.error("locale boot failed", error);
  }
}