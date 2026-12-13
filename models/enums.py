# -*- coding: utf-8 -*-
"""
Enumeraciones para GRK PowerSloth.
Equivalente a los enums definidos en AppSettings.cs y otros archivos C#.
"""

from enum import Enum, IntEnum, auto
from typing import Any, Optional, TypeVar

_E = TypeVar("_E", bound="_SafeIntEnum")


class _SafeIntEnum(IntEnum):
    """Base IntEnum con conversión tolerante a valores corruptos o de versiones futuras."""

    @classmethod
    def safe_from_value(cls: type[_E], value: Any, default: Optional[_E] = None) -> _E:
        """Convierte un valor arbitrario al miembro del enum, usando fallback seguro."""
        fallback = default if default is not None else next(iter(cls))
        if isinstance(value, cls):
            return value
        # En Python bool hereda de int; rechazar booleanos evita coerciones silenciosas (True -> 1).
        if isinstance(value, bool):
            return fallback
        try:
            return cls(int(value))
        except (ValueError, TypeError):
            return fallback


class Theme(_SafeIntEnum):
    """Temas visuales disponibles."""
    LIGHT = 0
    DARK = 1
    NORDIC = 2
    DRACULA = 3
    BLOOD = 4
    HIGH_CONTRAST = 5  # Modo accesible


class Language(_SafeIntEnum):
    """Idiomas soportados."""
    ENGLISH = 0
    SPANISH = 1
    PORTUGUESE = 2
    FRENCH = 3


class ScheduleMode(_SafeIntEnum):
    """Modos de programación de la acción."""
    COUNTDOWN = 0           # Cuenta regresiva
    SPECIFIC_TIME = 1       # Hora específica
    MONITOR_ACTIVITY = 2    # Monitoreo de actividad


_POWER_ACTION_I18N_KEYS = {
    0: "action_shutdown",
    1: "action_restart",
    2: "action_sleep",
    3: "action_restart_uefi",
    4: "action_hibernate",
    5: "action_lock",
}

_POWER_ACTION_ICON_NAMES = {
    0: "shutdown",
    1: "restart",
    2: "sleep",
    3: "uefi",
    4: "hibernate",
    5: "lock",
}


class PowerAction(_SafeIntEnum):
    """Acciones del sistema disponibles."""
    SHUTDOWN = 0        # Apagar
    RESTART = 1         # Reiniciar
    SLEEP = 2           # Suspender
    RESTART_UEFI = 3    # Reiniciar a BIOS/UEFI
    HIBERNATE = 4       # Hibernar
    LOCK = 5            # Bloquear equipo

    def i18n_key(self) -> str:
        """Clave de localización asociada a la acción."""
        return _POWER_ACTION_I18N_KEYS[self.value]

    def icon_name(self) -> str:
        """Nombre del icono vectorial asociado en ThemeManager."""
        return _POWER_ACTION_ICON_NAMES[self.value]


class MonitoringMode(Enum):
    """Modos de monitoreo de procesos."""
    ON_EXIT = auto()            # Cuando el proceso se cierra
    ON_NETWORK_IDLE = auto()    # Cuando cesa la actividad de red
