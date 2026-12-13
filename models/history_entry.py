# -*- coding: utf-8 -*-
"""
Modelo para el historial de eventos ejecutados.
"""

from dataclasses import dataclass, field
from datetime import datetime
from typing import Any, Callable, Optional
import uuid

from models.enums import PowerAction


_TRIGGER_I18N_KEYS = {
    "countdown": "mode_countdown",
    "specific_time": "mode_specific_time",
    "monitor": "mode_monitor_activity",
    "scheduled": "trigger_scheduled",
    "system": "trigger_system",
}


def _now_iso() -> str:
    """Devuelve timestamp ISO-8601 con desplazamiento de zona horaria local."""
    return datetime.now().astimezone().isoformat()


def _safe_int(value: Any, default: int = 0) -> int:
    if isinstance(value, bool):
        return default
    try:
        return int(value)
    except (ValueError, TypeError):
        return default


def _safe_str(value: Any, default: str = "") -> str:
    if value is None:
        return default
    return str(value)


def _safe_opt_str(value: Any) -> Optional[str]:
    if value is None:
        return None
    text = str(value)
    return text if text != "" else None


def _default_translate(key: str) -> str:
    """Fallback opcional para compatibilidad con llamadores que no inyectan traductor."""
    try:
        from managers.localization_manager import LocalizationManager
        return LocalizationManager.get(key)
    except Exception:
        return key


@dataclass(slots=True)
class HistoryEntry:
    """
    Representa una entrada en el historial de apagados/reinicios.
    """
    id: str = field(default_factory=lambda: str(uuid.uuid4()))

    # Fecha y hora del evento (ISO-8601 aware; compatible con timestamps naive heredados)
    timestamp: str = field(default_factory=_now_iso)

    # Tipo de acción (-1=sistema, 0=shutdown, 1=restart, 2=sleep, 3=restart_uefi, 4=hibernate, 5=lock)
    action_type: int = 0

    # Modo que disparó la acción (countdown, specific_time, monitor, scheduled, system)
    trigger_mode: str = "countdown"

    # Motivo o descripción
    reason: str = ""

    # Proceso monitorizado (si aplica)
    monitored_process: Optional[str] = None

    # ID del evento programado (si fue disparado por el calendario)
    scheduled_event_id: Optional[str] = None

    # ¿Se completó exitosamente?
    completed: bool = True

    # Mensaje de error (si hubo)
    error_message: Optional[str] = None

    def to_dict(self) -> dict:
        """Convierte la entrada a diccionario para serialización."""
        return {
            "id": self.id,
            "timestamp": self.timestamp,
            "action_type": self.action_type,
            "trigger_mode": self.trigger_mode,
            "reason": self.reason,
            "monitored_process": self.monitored_process,
            "scheduled_event_id": self.scheduled_event_id,
            "completed": self.completed,
            "error_message": self.error_message,
        }

    @classmethod
    def from_dict(cls, data: Any) -> "HistoryEntry":
        """Crea una entrada desde un diccionario con coerción segura."""
        if not isinstance(data, dict):
            return cls()

        raw_completed = data.get("completed", True)
        completed = raw_completed if isinstance(raw_completed, bool) else bool(raw_completed)

        return cls(
            id=_safe_str(data.get("id"), str(uuid.uuid4())) or str(uuid.uuid4()),
            timestamp=_safe_str(data.get("timestamp"), _now_iso()) or _now_iso(),
            action_type=_safe_int(data.get("action_type", 0), 0),
            trigger_mode=_safe_str(data.get("trigger_mode"), "countdown") or "countdown",
            reason=_safe_str(data.get("reason"), ""),
            monitored_process=_safe_opt_str(data.get("monitored_process")),
            scheduled_event_id=_safe_opt_str(data.get("scheduled_event_id")),
            completed=completed,
            error_message=_safe_opt_str(data.get("error_message")),
        )

    def get_action_key(self) -> str:
        """Obtiene la clave de localización de la acción (sin acoplar a UI/LocalizationManager)."""
        if self.action_type == -1:
            return "action_system"
        if not isinstance(self.action_type, bool):
            try:
                return PowerAction(int(self.action_type)).i18n_key()
            except (ValueError, TypeError):
                pass
        return "unknown"

    def get_trigger_key(self) -> str:
        """Obtiene la clave de localización del modo de disparo."""
        return _TRIGGER_I18N_KEYS.get(self.trigger_mode, self.trigger_mode)

    def get_action_name(self, translator: Optional[Callable[[str], str]] = None) -> str:
        """Obtiene el nombre localizado de la acción usando un traductor inyectado o fallback."""
        fn = translator or _default_translate
        return fn(self.get_action_key())

    def get_trigger_name(self, translator: Optional[Callable[[str], str]] = None) -> str:
        """Obtiene el nombre localizado del modo de disparo."""
        key = _TRIGGER_I18N_KEYS.get(self.trigger_mode)
        if key is None:
            return self.trigger_mode
        fn = translator or _default_translate
        return fn(key)

    def get_formatted_timestamp(self) -> str:
        """Obtiene la fecha/hora formateada en hora local (soporta ISO aware y naive legacy)."""
        try:
            dt = datetime.fromisoformat(self.timestamp)
            if dt.tzinfo is not None:
                dt = dt.astimezone()
            return dt.strftime("%Y-%m-%d %H:%M:%S")
        except (ValueError, TypeError):
            return self.timestamp
