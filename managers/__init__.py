# -*- coding: utf-8 -*-
"""
Gestores auxiliares para GRK PowerSloth (importación lazy para arranque rápido).
"""

from importlib import import_module
from typing import Any

_LAZY_EXPORTS = {
    "LocalizationManager": ("managers.localization_manager", "LocalizationManager"),
    "ThemeManager": ("managers.theme_manager", "ThemeManager"),
    "UpdateManager": ("managers.update_manager", "UpdateManager"),
}

__all__ = list(_LAZY_EXPORTS.keys())


def __getattr__(name: str) -> Any:
    target = _LAZY_EXPORTS.get(name)
    if target is None:
        raise AttributeError(f"module {__name__!r} has no attribute {name!r}")
    module_name, attr_name = target
    module = import_module(module_name)
    value = getattr(module, attr_name)
    globals()[name] = value
    return value
