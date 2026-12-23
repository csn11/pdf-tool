from __future__ import annotations

from types import ModuleType

from layout.lang import en_US, zh_CN

DEFAULT_LANGUAGE = "zh_CN"

_LANGUAGES: dict[str, ModuleType] = {
    "zh_CN": zh_CN,
    "en_US": en_US,
}

_current_code: str = DEFAULT_LANGUAGE


def available_languages() -> list[tuple[str, str]]:
    return [(code, module.LANGUAGE_NAME) for code, module in _LANGUAGES.items()]


def current_language() -> str:
    return _current_code


def pdfjs_locale(code: str | None = None) -> str:
    module = _LANGUAGES.get(code or _current_code, _LANGUAGES[DEFAULT_LANGUAGE])
    return getattr(module, "PDFJS_LOCALE", "en-US")


def set_language(code: str) -> bool:
    global _current_code
    if code not in _LANGUAGES:
        return False
    _current_code = code
    return True


def tr(key: str, **kwargs: object) -> str:
    module = _LANGUAGES.get(_current_code, _LANGUAGES[DEFAULT_LANGUAGE])
    template = module.MESSAGES.get(key)
    if template is None:
        fallback = _LANGUAGES[DEFAULT_LANGUAGE].MESSAGES.get(key)
        if fallback is None:
            return key
        template = fallback
    if not kwargs:
        return template
    try:
        return template.format(**kwargs)
    except (KeyError, IndexError):
        return template


def messages_for(code: str | None = None) -> dict[str, str]:
    module = _LANGUAGES.get(code or _current_code, _LANGUAGES[DEFAULT_LANGUAGE])
    return dict(module.MESSAGES)


__all__ = [
    "DEFAULT_LANGUAGE",
    "available_languages",
    "current_language",
    "messages_for",
    "pdfjs_locale",
    "set_language",
    "tr",
]
