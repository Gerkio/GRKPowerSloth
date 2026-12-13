# -*- coding: utf-8 -*-
"""
Presentadores (lógica de negocio) de GRK PowerSloth.
"""

from importlib import import_module
from typing import Any

__all__ = ["MainPresenter"]


def __getattr__(name: str) -> Any:
    if name == "MainPresenter":
        mod = import_module("presenters.main_presenter")
        value = getattr(mod, "MainPresenter")
        globals()[name] = value
        return value
    raise AttributeError(f"module {__name__!r} has no attribute {name!r}")
