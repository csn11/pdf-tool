from __future__ import annotations

from collections.abc import Callable

ToolbarCallback = Callable[[], None]
ToolbarCallbackMap = dict[str, ToolbarCallback]
MenuCallback = Callable[[], object]
MenuState = str
