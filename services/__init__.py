# -*- coding: utf-8 -*-
"""
Servicios de negocio para GRK PowerSloth (importación lazy para arranque rápido).
"""

from importlib import import_module
from typing import Any

_LAZY_EXPORTS = {
    "SettingsManager": ("services.settings_manager", "SettingsManager"),
    "AppSettings": ("services.settings_manager", "AppSettings"),
    "atomic_write_json": ("services.settings_manager", "atomic_write_json"),
    "quarantine_corrupt_file": ("services.settings_manager", "quarantine_corrupt_file"),
    "get_data_dir": ("services.settings_manager", "get_data_dir"),
    "get_logs_dir": ("services.settings_manager", "get_logs_dir"),
    "is_portable_mode": ("services.settings_manager", "is_portable_mode"),
    "SystemIntegration": ("services.system_integration", "SystemIntegration"),
    "TaskbarProgressHelper": ("services.system_integration", "TaskbarProgressHelper"),
    "TaskbarProgressState": ("services.system_integration", "TaskbarProgressState"),
    "SingleInstanceGuard": ("services.system_integration", "SingleInstanceGuard"),
    "ProcessMonitorService": ("services.process_monitor", "ProcessMonitorService"),
    "ScheduleManager": ("services.schedule_manager", "ScheduleManager"),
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
