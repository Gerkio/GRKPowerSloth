# -*- coding: utf-8 -*-
"""
Modelo para eventos programados (calendario de apagados/reinicios).
"""

import calendar
from dataclasses import dataclass, field
from datetime import date, datetime, timedelta
from enum import Enum
from typing import Any, Callable, List, Optional, Tuple
import uuid

from models.enums import PowerAction


class RecurrenceType(Enum):
    """Tipo de recurrencia del evento."""
    ONCE = "once"           # Una sola vez
    DAILY = "daily"         # Todos los días
    WEEKLY = "weekly"       # Días específicos de la semana
    MONTHLY = "monthly"     # Día específico del mes


_RECURRENCE_I18N_KEYS = {
    RecurrenceType.ONCE: "recurrence_once_fmt",
    RecurrenceType.DAILY: "recurrence_daily",
    RecurrenceType.WEEKLY: "recurrence_weekly_fmt",
    RecurrenceType.MONTHLY: "recurrence_monthly_fmt",
}


def _now_iso() -> str:
    return datetime.now().astimezone().isoformat()


def _parse_hhmm(value: Any) -> Optional[Tuple[int, int]]:
    """Valida una hora 'HH:MM' y devuelve (hora, minuto) o None si es inválida."""
    if not isinstance(value, str):
        return None
    parts = value.strip().split(":")
    if len(parts) < 2:
        return None
    try:
        hour = int(parts[0])
        minute = int(parts[1])
    except (ValueError, TypeError):
        return None
    if 0 <= hour <= 23 and 0 <= minute <= 59:
        return hour, minute
    return None


def _parse_ymd(value: Any) -> Optional[date]:
    """Valida una fecha 'YYYY-MM-DD' y devuelve un objeto date o None."""
    if not isinstance(value, str) or not value.strip():
        return None
    try:
        return datetime.strptime(value.strip(), "%Y-%m-%d").date()
    except ValueError:
        return None


def _sanitize_day_of_month(value: Any, default: int = 1) -> int:
    if isinstance(value, bool):
        return default
    try:
        day = int(value)
    except (ValueError, TypeError):
        return default
    return max(1, min(day, 31))


def _sanitize_days_of_week(value: Any) -> List[int]:
    if not isinstance(value, (list, tuple, set)):
        return []
    valid = set()
    for item in value:
        if isinstance(item, bool):
            continue
        try:
            d = int(item)
        except (ValueError, TypeError):
            continue
        if 0 <= d <= 6:
            valid.add(d)
    return sorted(valid)


def _default_translate(key: str) -> str:
    """Fallback opcional para compatibilidad con llamadores sin traductor inyectado."""
    try:
        from managers.localization_manager import LocalizationManager
        return LocalizationManager.get(key)
    except Exception:
        return key


@dataclass(slots=True)
class ScheduledEvent:
    """
    Representa un evento programado de apagado/reinicio.
    """
    id: str = field(default_factory=lambda: str(uuid.uuid4()))

    # Nombre descriptivo del evento
    name: str = ""

    # Tipo de acción (ver PowerAction: 0..5)
    action_type: int = 0

    # Hora del evento (HH:MM)
    event_time: str = "02:00"

    # Tipo de recurrencia
    recurrence: RecurrenceType = RecurrenceType.ONCE

    # Para ONCE: fecha específica (YYYY-MM-DD)
    specific_date: Optional[str] = None

    # Para WEEKLY: días de la semana habilitados (0=Lunes, 6=Domingo)
    days_of_week: List[int] = field(default_factory=list)

    # Para MONTHLY: día del mes (1-31)
    day_of_month: int = 1

    # ¿Evento activo?
    enabled: bool = True

    # ¿Forzar cierre de aplicaciones?
    force_close: bool = False

    # Fecha de creación (ISO-8601 aware)
    created_at: str = field(default_factory=_now_iso)

    # Última ejecución (ISO-8601)
    last_run: Optional[str] = None

    def to_dict(self) -> dict:
        """Convierte el evento a diccionario para serialización."""
        return {
            "id": self.id,
            "name": self.name,
            "action_type": self.action_type,
            "event_time": self.event_time,
            "recurrence": self.recurrence.value,
            "specific_date": self.specific_date,
            "days_of_week": list(self.days_of_week),
            "day_of_month": self.day_of_month,
            "enabled": self.enabled,
            "force_close": self.force_close,
            "created_at": self.created_at,
            "last_run": self.last_run,
        }

    @classmethod
    def from_dict(cls, data: Any) -> "ScheduledEvent":
        """Crea un evento desde un diccionario validando rangos y enums estrictamente."""
        if not isinstance(data, dict):
            return cls()

        parsed_time = _parse_hhmm(data.get("event_time", "02:00"))
        event_time = f"{parsed_time[0]:02d}:{parsed_time[1]:02d}" if parsed_time else "02:00"

        raw_recurrence = data.get("recurrence", RecurrenceType.ONCE.value)
        try:
            recurrence = (
                raw_recurrence
                if isinstance(raw_recurrence, RecurrenceType)
                else RecurrenceType(str(raw_recurrence))
            )
        except ValueError:
            recurrence = RecurrenceType.ONCE

        parsed_date = _parse_ymd(data.get("specific_date"))
        specific_date = parsed_date.strftime("%Y-%m-%d") if parsed_date else None

        action_type = PowerAction.safe_from_value(
            data.get("action_type", PowerAction.SHUTDOWN.value),
            PowerAction.SHUTDOWN,
        ).value

        raw_id = data.get("id")
        event_id = str(raw_id) if raw_id else str(uuid.uuid4())

        raw_name = data.get("name", "")
        name = "" if raw_name is None else str(raw_name)

        raw_created = data.get("created_at")
        created_at = str(raw_created) if raw_created else _now_iso()

        raw_last_run = data.get("last_run")
        last_run = str(raw_last_run) if raw_last_run else None

        return cls(
            id=event_id,
            name=name,
            action_type=action_type,
            event_time=event_time,
            recurrence=recurrence,
            specific_date=specific_date,
            days_of_week=_sanitize_days_of_week(data.get("days_of_week", [])),
            day_of_month=_sanitize_day_of_month(data.get("day_of_month", 1), 1),
            enabled=bool(data.get("enabled", True)),
            force_close=bool(data.get("force_close", False)),
            created_at=created_at,
            last_run=last_run,
        )

    def _build_dt(self, target_date: date, hour: int, minute: int, ref: datetime) -> datetime:
        """Construye un datetime preservando la zona horaria (naive o aware) de ref."""
        return datetime(
            target_date.year,
            target_date.month,
            target_date.day,
            hour,
            minute,
            0,
            0,
            tzinfo=ref.tzinfo,
        )

    def get_next_run(self, now: Optional[datetime] = None) -> Optional[datetime]:
        """Calcula la próxima ejecución estrictamente posterior a `now`."""
        if not self.enabled:
            return None

        parsed_time = _parse_hhmm(self.event_time)
        if parsed_time is None:
            return None
        event_hour, event_minute = parsed_time

        ref = now if now is not None else datetime.now()

        if self.recurrence == RecurrenceType.ONCE:
            target_date = _parse_ymd(self.specific_date)
            if target_date is None:
                return None
            target = self._build_dt(target_date, event_hour, event_minute, ref)
            return target if target > ref else None

        if self.recurrence == RecurrenceType.DAILY:
            target = self._build_dt(ref.date(), event_hour, event_minute, ref)
            if target <= ref:
                target = self._build_dt(ref.date() + timedelta(days=1), event_hour, event_minute, ref)
            return target

        if self.recurrence == RecurrenceType.WEEKLY:
            valid_days = set(_sanitize_days_of_week(self.days_of_week))
            if not valid_days:
                return None
            for days_ahead in range(8):
                check_date = ref.date() + timedelta(days=days_ahead)
                if check_date.weekday() in valid_days:
                    target = self._build_dt(check_date, event_hour, event_minute, ref)
                    if target > ref:
                        return target
            return None

        if self.recurrence == RecurrenceType.MONTHLY:
            dom = _sanitize_day_of_month(self.day_of_month, 1)
            last_day_now = calendar.monthrange(ref.year, ref.month)[1]
            day = max(1, min(dom, last_day_now))
            target = self._build_dt(date(ref.year, ref.month, day), event_hour, event_minute, ref)
            if target <= ref:
                if ref.month == 12:
                    year, month = ref.year + 1, 1
                else:
                    year, month = ref.year, ref.month + 1
                last_day_next = calendar.monthrange(year, month)[1]
                day = max(1, min(dom, last_day_next))
                target = self._build_dt(date(year, month, day), event_hour, event_minute, ref)
            return target

        return None

    def get_most_recent_due(self, now: Optional[datetime] = None) -> Optional[datetime]:
        """Calcula la ocurrencia programada más reciente que sea <= `now`.

        Útil para detectar con precisión eventos recién vencidos o perdidos
        mientras el equipo estuvo suspendido/apagado.
        """
        if not self.enabled:
            return None

        parsed_time = _parse_hhmm(self.event_time)
        if parsed_time is None:
            return None
        event_hour, event_minute = parsed_time

        ref = now if now is not None else datetime.now()

        if self.recurrence == RecurrenceType.ONCE:
            target_date = _parse_ymd(self.specific_date)
            if target_date is None:
                return None
            target = self._build_dt(target_date, event_hour, event_minute, ref)
            return target if target <= ref else None

        if self.recurrence == RecurrenceType.DAILY:
            candidate = self._build_dt(ref.date(), event_hour, event_minute, ref)
            if candidate <= ref:
                return candidate
            return self._build_dt(ref.date() - timedelta(days=1), event_hour, event_minute, ref)

        if self.recurrence == RecurrenceType.WEEKLY:
            valid_days = set(_sanitize_days_of_week(self.days_of_week))
            if not valid_days:
                return None
            for days_back in range(8):
                check_date = ref.date() - timedelta(days=days_back)
                if check_date.weekday() in valid_days:
                    candidate = self._build_dt(check_date, event_hour, event_minute, ref)
                    if candidate <= ref:
                        return candidate
            return None

        if self.recurrence == RecurrenceType.MONTHLY:
            dom = _sanitize_day_of_month(self.day_of_month, 1)
            last_day_now = calendar.monthrange(ref.year, ref.month)[1]
            day = max(1, min(dom, last_day_now))
            candidate = self._build_dt(date(ref.year, ref.month, day), event_hour, event_minute, ref)
            if candidate <= ref:
                return candidate
            if ref.month == 1:
                year, month = ref.year - 1, 12
            else:
                year, month = ref.year, ref.month - 1
            last_day_prev = calendar.monthrange(year, month)[1]
            day = max(1, min(dom, last_day_prev))
            return self._build_dt(date(year, month, day), event_hour, event_minute, ref)

        return None

    def get_action_key(self) -> str:
        """Obtiene la clave de localización de la acción."""
        if not isinstance(self.action_type, bool):
            try:
                return PowerAction(int(self.action_type)).i18n_key()
            except (ValueError, TypeError):
                pass
        return "unknown"

    def get_recurrence_key(self) -> str:
        """Obtiene la clave de localización de la recurrencia."""
        return _RECURRENCE_I18N_KEYS.get(self.recurrence, "unknown")

    def get_action_name(self, translator: Optional[Callable[[str], str]] = None) -> str:
        """Obtiene el nombre de la acción localizado usando traductor inyectado o fallback."""
        fn = translator or _default_translate
        return fn(self.get_action_key())

    def get_recurrence_description(self, translator: Optional[Callable[[str], str]] = None) -> str:
        """Obtiene una descripción legible y localizada de la recurrencia."""
        fn = translator or _default_translate
        if self.recurrence == RecurrenceType.ONCE:
            date_str = self.specific_date or fn("recurrence_no_date")
            return fn("recurrence_once_fmt").format(date_str)
        if self.recurrence == RecurrenceType.DAILY:
            return fn("recurrence_daily")
        if self.recurrence == RecurrenceType.WEEKLY:
            day_names = [fn(f"day_short_{d}") for d in range(7)]
            days = [day_names[d] for d in _sanitize_days_of_week(self.days_of_week)]
            return fn("recurrence_weekly_fmt").format(", ".join(days))
        if self.recurrence == RecurrenceType.MONTHLY:
            return fn("recurrence_monthly_fmt").format(self.day_of_month)
        return fn("unknown")
