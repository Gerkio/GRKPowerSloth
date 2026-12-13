# -*- coding: utf-8 -*-
"""
Interfaz de usuario para GRK PowerSloth (carga diferida por __getattr__).
Evita importar diálogos secundarios en el arranque en frío.
"""

import importlib
from typing import Any

_LAZY_EXPORTS = {
    "MainWindow": ("ui.main_window", "MainWindow"),
    "AboutDialog": ("ui.about_dialog", "AboutDialog"),
    "WarningDialog": ("ui.warning_dialog", "WarningDialog"),
    "UpdateDialog": ("ui.update_dialog", "UpdateDialog"),
    "HistoryDialog": ("ui.history_dialog", "HistoryDialog"),
    "ScheduleDialog": ("ui.schedule_dialog", "ScheduleDialog"),
    "ScheduleEventEditDialog": ("ui.schedule_dialog", "ScheduleEventEditDialog"),
    "DisplayHelper": ("ui.display_helper", "DisplayHelper"),
    "ValidatedSpinBox": ("ui.validated_spinbox", "ValidatedSpinBox"),
}

__all__ = list(_LAZY_EXPORTS.keys())


def __getattr__(name: str) -> Any:
    target = _LAZY_EXPORTS.get(name)
    if target is None:
        raise AttributeError(f"module {__name__!r} has no attribute {name!r}")
    module_name, attr_name = target
    module = importlib.import_module(module_name)
    return getattr(module, attr_name)
