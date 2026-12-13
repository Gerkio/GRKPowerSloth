# -*- coding: utf-8 -*-
"""
Servicio para gestionar eventos programados (calendario) y el historial de ejecuciones.

Características v7.0.0:
- Persistencia atómica con fsync, respaldo `.bak` y cuarentena ante JSON corrupto
  vía `services.settings_manager` (`get_data_dir`, `atomic_write_json`, `quarantine_corrupt_file`).
- Evaluación post-vencimiento con reloj único inyectable (`event.get_most_recent_due(now)`):
  nunca dispara antes de la hora y nunca pierde eventos por jitter del timer.
- Timer de 15s que se detiene por completo cuando hay 0 eventos habilitados (0 wakeups en reposo).
- Precedencia determinista ante colisiones simultáneas (SHUTDOWN > RESTART_UEFI > RESTART > HIBERNATE > SLEEP > LOCK).
- Manejo explícito de retorno de suspensión/hibernación (`handle_system_resume`).
- Búsqueda, filtrado, límite configurable y exportación CSV/JSON del historial.
"""

from __future__ import annotations

import copy
import csv
from datetime import datetime, timedelta
import json
import logging
from pathlib import Path
from typing import Any, List, Optional, Tuple

from PyQt6.QtCore import QObject, QTimer, pyqtSignal

from models.enums import PowerAction
from models.history_entry import HistoryEntry
from models.scheduled_event import RecurrenceType, ScheduledEvent
from services.settings_manager import (
    atomic_write_json,
    get_data_dir,
    quarantine_corrupt_file,
)

logger = logging.getLogger(__name__)

# Precedencia de acciones simultáneas: mayor valor = mayor severidad
_ACTION_PRECEDENCE = {
    PowerAction.SHUTDOWN.value: 60,
    PowerAction.RESTART_UEFI.value: 50,
    PowerAction.RESTART.value: 40,
    PowerAction.HIBERNATE.value: 30,
    PowerAction.SLEEP.value: 20,
    PowerAction.LOCK.value: 10,
}


def _now_aware() -> datetime:
    """Devuelve datetime local con tzinfo (offset real del sistema)."""
    return datetime.now().astimezone()


def _parse_dt_aligned(iso_str: Optional[str], reference: datetime) -> Optional[datetime]:
    """Parsea un ISO-8601 y lo alinea a naive/aware según `reference` para comparaciones seguras."""
    if not iso_str or not isinstance(iso_str, str):
        return None
    try:
        parsed = datetime.fromisoformat(iso_str)
    except (ValueError, TypeError):
        return None

    if reference.tzinfo is not None:
        if parsed.tzinfo is None:
            return parsed.replace(tzinfo=reference.tzinfo)
        return parsed.astimezone(reference.tzinfo)
    if parsed.tzinfo is not None:
        return parsed.astimezone().replace(tzinfo=None)
    return parsed


def _history_sort_key(entry: HistoryEntry) -> Tuple[int, float, str]:
    """Clave cronológica segura ante mezcla de timestamps ISO aware y naive (DST-safe)."""
    try:
        dt = datetime.fromisoformat(entry.timestamp)
        if dt.tzinfo is None:
            dt = dt.astimezone()
        return (1, dt.timestamp(), entry.id)
    except (ValueError, TypeError, OSError):
        return (0, 0.0, entry.timestamp or "")


class ScheduleManager(QObject):
    """
    Gestor de eventos programados y del historial persistente.
    """

    # Señales públicas
    event_triggered = pyqtSignal(object)  # ScheduledEvent
    events_changed = pyqtSignal()         # Lista de eventos modificada
    history_changed = pyqtSignal()        # Historial modificado

    CHECK_INTERVAL_MS = 15000
    DEFAULT_GRACE_SECONDS = 120
    DEFAULT_MAX_HISTORY_ENTRIES = 500

    # Overrides opcionales para pruebas; None resuelve dinámicamente con get_data_dir()
    _SETTINGS_DIR: Optional[Path] = None
    _SCHEDULE_FILE: Optional[Path] = None
    _HISTORY_FILE: Optional[Path] = None

    def __init__(
        self,
        parent: Optional[QObject] = None,
        data_dir: Optional[Path] = None,
        max_history_entries: int = DEFAULT_MAX_HISTORY_ENTRIES,
        grace_seconds: int = DEFAULT_GRACE_SECONDS,
    ):
        super().__init__(parent)

        self._data_dir_override: Optional[Path] = Path(data_dir) if data_dir is not None else None
        self._max_history_entries: int = max(1, min(int(max_history_entries), 10000))
        self._grace_seconds: int = max(15, min(int(grace_seconds), 3600))

        self._events: List[ScheduledEvent] = []
        self._history: List[HistoryEntry] = []
        self._monitoring_active: bool = False

        # Timer de 15s (parent=self); solo se mantiene activo cuando existen eventos habilitados
        self._check_timer = QTimer(self)
        self._check_timer.setInterval(self.CHECK_INTERVAL_MS)
        self._check_timer.timeout.connect(self._check_scheduled_events)

        self._ensure_settings_dir()
        self._load_events()
        self._load_history()

    # ===== RUTAS Y PROPIEDADES =====

    def _get_data_dir(self) -> Path:
        if self._data_dir_override is not None:
            return self._data_dir_override
        if self._SETTINGS_DIR is not None:
            return Path(self._SETTINGS_DIR)
        return get_data_dir()

    def _get_schedule_file(self) -> Path:
        if self._data_dir_override is not None:
            return self._data_dir_override / "scheduled_events.json"
        if self._SCHEDULE_FILE is not None:
            return Path(self._SCHEDULE_FILE)
        return self._get_data_dir() / "scheduled_events.json"

    def _get_history_file(self) -> Path:
        if self._data_dir_override is not None:
            return self._data_dir_override / "history.json"
        if self._HISTORY_FILE is not None:
            return Path(self._HISTORY_FILE)
        return self._get_data_dir() / "history.json"

    def _ensure_settings_dir(self) -> None:
        self._get_data_dir().mkdir(parents=True, exist_ok=True)

    @property
    def max_history_entries(self) -> int:
        return self._max_history_entries

    @max_history_entries.setter
    def max_history_entries(self, value: int) -> None:
        self._max_history_entries = max(1, min(int(value), 10000))
        if len(self._history) > self._max_history_entries:
            self._clamp_history()
            self._save_history()

    @property
    def grace_seconds(self) -> int:
        return self._grace_seconds

    # ===== CONTROL DE MONITOREO =====

    def _has_enabled_events(self) -> bool:
        return any(e.enabled for e in self._events)

    def _sync_timer_state(self) -> None:
        """Mantiene 0 wakeups cuando no hay eventos habilitados."""
        should_run = self._monitoring_active and self._has_enabled_events()
        if should_run and not self._check_timer.isActive():
            self._check_timer.start(self.CHECK_INTERVAL_MS)
        elif not should_run and self._check_timer.isActive():
            self._check_timer.stop()

    def start_monitoring(self) -> None:
        """Inicia la evaluación de eventos programados."""
        self._monitoring_active = True
        self._sync_timer_state()
        if self._has_enabled_events():
            self.check_due_events()

    def stop_monitoring(self) -> None:
        """Detiene el monitoreo de eventos programados."""
        self._monitoring_active = False
        self._check_timer.stop()

    def shutdown(self) -> None:
        """Cierre limpio del gestor al salir de la aplicación."""
        self.stop_monitoring()

    # ===== EVALUACIÓN Y DISPARO =====

    def _check_scheduled_events(self) -> None:
        self.check_due_events()

    def check_due_events(self, now: Optional[datetime] = None) -> List[ScheduledEvent]:
        """Evalúa eventos vencidos en la ventana post-vencimiento [0, grace_seconds].

        - Nunca dispara antes de la hora programada.
        - Nunca pierde eventos por jitter del timer.
        - Ante colisión simultánea emite únicamente el de mayor severidad y registra los omitidos.
        """
        current = now if now is not None else _now_aware()
        due_candidates: List[Tuple[ScheduledEvent, datetime]] = []

        for event in self._events:
            if not event.enabled:
                continue
            try:
                due = event.get_most_recent_due(current)
            except Exception as exc:
                logger.warning("Error evaluando evento %s (%s): %s", event.id, event.name, exc)
                continue

            if due is None:
                continue

            elapsed = (current - due).total_seconds()
            if not (0.0 <= elapsed <= self._grace_seconds):
                continue

            # Verificar que esta ocurrencia (due) no haya sido ya ejecutada
            if event.last_run:
                last_run_dt = _parse_dt_aligned(event.last_run, current)
                if last_run_dt is not None:
                    if last_run_dt >= due:
                        continue
                    if abs((current - last_run_dt).total_seconds()) < self._grace_seconds:
                        continue

            due_candidates.append((event, due))

        if not due_candidates:
            return []

        # Resolver colisiones simultáneas por mayor severidad
        due_candidates.sort(
            key=lambda pair: (
                -_ACTION_PRECEDENCE.get(pair[0].action_type, 0),
                pair[1],
                pair[0].id,
            )
        )

        winner, _winner_due = due_candidates[0]
        skipped = [ev for ev, _due in due_candidates[1:]]

        winner.last_run = current.isoformat()
        if winner.recurrence == RecurrenceType.ONCE:
            winner.enabled = False

        skipped_logged = False
        for ev in skipped:
            ev.last_run = current.isoformat()
            if ev.recurrence == RecurrenceType.ONCE:
                ev.enabled = False
            self._history.append(
                HistoryEntry(
                    timestamp=current.isoformat(),
                    action_type=ev.action_type,
                    trigger_mode="scheduled",
                    reason=f"Omitted due to simultaneous higher-priority event: {winner.name or winner.id}",
                    scheduled_event_id=ev.id,
                    completed=False,
                    error_message=None,
                )
            )
            skipped_logged = True

        # Persistir antes de emitir (la señal puede iniciar un apagado/reinicio inmediato)
        self._save_events()
        if skipped_logged:
            self._clamp_history()
            self._save_history()
            self.history_changed.emit()

        self._sync_timer_state()
        self.events_changed.emit()
        self.event_triggered.emit(copy.deepcopy(winner))
        return [copy.deepcopy(winner)]

    def handle_system_resume(self, now: Optional[datetime] = None) -> List[ScheduledEvent]:
        """Procesa eventos vencidos fuera de la ventana de gracia tras suspensión/hibernación.

        Registra los eventos perdidos en el historial (`completed=False`,
        `reason="history_reason_missed_asleep"`) y desactiva `ONCE` vencidos
        sin disparar un apagado sorpresa al encender el equipo.
        """
        current = now if now is not None else _now_aware()
        missed: List[ScheduledEvent] = []

        for event in self._events:
            if not event.enabled:
                continue
            try:
                due = event.get_most_recent_due(current)
            except Exception as exc:
                logger.warning("Error revisando evento %s tras reanudación: %s", event.id, exc)
                continue

            if due is None:
                continue

            elapsed = (current - due).total_seconds()
            if elapsed <= self._grace_seconds:
                # Todavía dentro de ventana de gracia: lo evaluará check_due_events
                continue

            # Ignorar ocurrencias ya procesadas o anteriores a la creación del evento
            last_run_dt = _parse_dt_aligned(event.last_run, current) if event.last_run else None
            if last_run_dt is not None and last_run_dt >= due:
                continue

            created_dt = _parse_dt_aligned(event.created_at, current) if event.created_at else None
            if created_dt is not None and created_dt > due:
                continue

            # Marcar exactamente la ocurrencia perdida para no re-registrarla
            event.last_run = due.isoformat()
            if event.recurrence == RecurrenceType.ONCE:
                event.enabled = False

            self._history.append(
                HistoryEntry(
                    timestamp=current.isoformat(),
                    action_type=event.action_type,
                    trigger_mode="scheduled",
                    reason="history_reason_missed_asleep",
                    scheduled_event_id=event.id,
                    completed=False,
                    error_message=None,
                )
            )
            missed.append(copy.deepcopy(event))

        if missed:
            self._save_events()
            self._clamp_history()
            self._save_history()
            self._sync_timer_state()
            self.events_changed.emit()
            self.history_changed.emit()

        return missed

    # ===== CRUD DE EVENTOS Y DETECCIÓN DE CONFLICTOS =====

    def get_events(self) -> List[ScheduledEvent]:
        """Devuelve una copia profunda de los eventos programados."""
        return copy.deepcopy(self._events)

    def add_event(self, event: ScheduledEvent) -> None:
        """Agrega un nuevo evento programado."""
        self._events.append(copy.deepcopy(event))
        self._save_events()
        self._sync_timer_state()
        self.events_changed.emit()

    def update_event(self, event: ScheduledEvent) -> bool:
        """Actualiza un evento existente por ID."""
        for idx, existing in enumerate(self._events):
            if existing.id == event.id:
                self._events[idx] = copy.deepcopy(event)
                self._save_events()
                self._sync_timer_state()
                self.events_changed.emit()
                return True
        return False

    def remove_event(self, event_id: str) -> bool:
        """Elimina un evento por su ID."""
        before = len(self._events)
        self._events = [e for e in self._events if e.id != event_id]
        if len(self._events) == before:
            return False
        self._save_events()
        self._sync_timer_state()
        self.events_changed.emit()
        return True

    def toggle_event(self, event_id: str, enabled: bool) -> bool:
        """Habilita o deshabilita un evento por su ID."""
        for event in self._events:
            if event.id == event_id:
                event.enabled = bool(enabled)
                self._save_events()
                self._sync_timer_state()
                self.events_changed.emit()
                return True
        return False

    def replace_events(self, events: List[ScheduledEvent]) -> None:
        """Reemplaza la lista completa de eventos en una sola operación atómica."""
        self._events = [copy.deepcopy(e) for e in events]
        self._save_events()
        self._sync_timer_state()
        self.events_changed.emit()

    def find_conflicts(
        self,
        candidate: ScheduledEvent,
        margin_minutes: int = 5,
        now: Optional[datetime] = None,
    ) -> List[ScheduledEvent]:
        """Devuelve eventos activos existentes cuya ejecución se solapa dentro de ±margin_minutes."""
        if not candidate.enabled:
            return []

        ref = now if now is not None else _now_aware()
        margin_sec = max(0, int(margin_minutes)) * 60
        cand_next = candidate.get_next_run(ref)
        if cand_next is None:
            return []

        conflicts: List[ScheduledEvent] = []
        probe_offset = timedelta(seconds=margin_sec + 1)

        for other in self._events:
            if not other.enabled or other.id == candidate.id:
                continue
            other_next = other.get_next_run(ref)
            if other_next is None:
                continue

            overlaps = False
            if abs((cand_next - other_next).total_seconds()) <= margin_sec:
                overlaps = True
            else:
                other_near_cand = other.get_next_run(cand_next - probe_offset)
                if (
                    other_near_cand is not None
                    and abs((other_near_cand - cand_next).total_seconds()) <= margin_sec
                ):
                    overlaps = True
                else:
                    cand_near_other = candidate.get_next_run(other_next - probe_offset)
                    if (
                        cand_near_other is not None
                        and abs((cand_near_other - other_next).total_seconds()) <= margin_sec
                    ):
                        overlaps = True

            if overlaps:
                conflicts.append(copy.deepcopy(other))

        return conflicts

    # ===== PERSISTENCIA ROBUSTA DE EVENTOS =====

    def _load_json_list(self, path: Path) -> List[Any]:
        """Carga una lista JSON validando tipo, con cuarentena y recuperación desde `.bak`."""
        if not path.exists():
            return []

        def _read_list(target: Path) -> List[Any]:
            with open(target, "r", encoding="utf-8") as fh:
                data = json.load(fh)
            if not isinstance(data, list):
                raise ValueError(f"Se esperaba lista JSON en {target}, se obtuvo {type(data).__name__}")
            return data

        try:
            return _read_list(path)
        except Exception as exc:
            logger.warning("Archivo corrupto %s (%s); poniendo en cuarentena.", path, exc)
            quarantine_corrupt_file(path)

            bak_path = path.with_suffix(path.suffix + ".bak")
            if bak_path.exists():
                try:
                    recovered = _read_list(bak_path)
                    logger.info("Datos recuperados desde respaldo %s.", bak_path)
                    return recovered
                except Exception as bak_exc:
                    logger.warning("Respaldo %s también inválido: %s", bak_path, bak_exc)
            return []

    def _load_events(self) -> None:
        """Carga eventos aislando posibles registros individuales malformados."""
        raw_list = self._load_json_list(self._get_schedule_file())
        loaded: List[ScheduledEvent] = []
        for idx, item in enumerate(raw_list):
            if not isinstance(item, dict):
                logger.warning("Omitiendo evento #%d no-dict en scheduled_events.json.", idx)
                continue
            try:
                loaded.append(ScheduledEvent.from_dict(item))
            except Exception as exc:
                logger.warning("Omitiendo evento #%d corrupto: %s", idx, exc)
        self._events = loaded

    def _save_events(self) -> bool:
        """Guarda eventos atómicamente con fsync y backup."""
        try:
            atomic_write_json(
                self._get_schedule_file(),
                [e.to_dict() for e in self._events],
                backup=True,
            )
            return True
        except Exception as exc:
            logger.error("Error guardando eventos programados: %s", exc)
            return False

    # ===== HISTORIAL =====

    def _clamp_history(self) -> None:
        self._history.sort(key=_history_sort_key, reverse=True)
        if len(self._history) > self._max_history_entries:
            self._history = self._history[: self._max_history_entries]

    def get_history(self, limit: int = 100) -> List[HistoryEntry]:
        """Obtiene el historial más reciente primero."""
        sorted_history = sorted(self._history, key=_history_sort_key, reverse=True)
        if limit <= 0:
            return []
        return copy.deepcopy(sorted_history[:limit])

    def query_history(
        self,
        search: str = "",
        trigger_mode: Optional[str] = None,
        only_errors: bool = False,
        limit: int = 200,
    ) -> List[HistoryEntry]:
        """Filtra y busca en el historial ordenando de más reciente a más antiguo."""
        needle = (search or "").strip().lower()
        mode_filter = (trigger_mode or "").strip().lower()
        if mode_filter in ("", "all"):
            mode_filter = ""

        sorted_history = sorted(self._history, key=_history_sort_key, reverse=True)
        results: List[HistoryEntry] = []

        for entry in sorted_history:
            if only_errors and entry.completed and not entry.error_message:
                continue
            if mode_filter and entry.trigger_mode.lower() != mode_filter:
                continue
            if needle:
                haystack = " ".join(
                    part
                    for part in (
                        entry.monitored_process or "",
                        entry.reason or "",
                        entry.error_message or "",
                        entry.trigger_mode or "",
                        entry.get_action_key(),
                        entry.get_trigger_key(),
                        entry.get_formatted_timestamp(),
                    )
                    if part
                ).lower()
                if needle not in haystack:
                    continue
            results.append(copy.deepcopy(entry))
            if limit > 0 and len(results) >= limit:
                break

        return results

    def add_history_entry(self, entry: HistoryEntry) -> None:
        """Agrega una entrada al historial, aplica límite y guarda atómicamente."""
        self._history.append(copy.deepcopy(entry))
        self._clamp_history()
        self._save_history()
        self.history_changed.emit()

    def log_action(
        self,
        action_type: int,
        trigger_mode: str,
        reason: str = "",
        monitored_process: Optional[str] = None,
        scheduled_event_id: Optional[str] = None,
        completed: bool = True,
        error_message: Optional[str] = None,
    ) -> HistoryEntry:
        """Registra una acción en el historial (método de conveniencia)."""
        entry = HistoryEntry(
            action_type=action_type,
            trigger_mode=trigger_mode,
            reason=reason,
            monitored_process=monitored_process,
            scheduled_event_id=scheduled_event_id,
            completed=completed,
            error_message=error_message,
        )
        self.add_history_entry(entry)
        return entry

    def clear_history(self) -> None:
        """Limpia todo el historial."""
        self._history = []
        self._save_history()
        self.history_changed.emit()

    def export_history_csv(self, path: Path) -> None:
        """Exporta el historial ordenado a CSV UTF-8 (con BOM para compatibilidad Excel)."""
        target = Path(path)
        target.parent.mkdir(parents=True, exist_ok=True)
        sorted_history = sorted(self._history, key=_history_sort_key, reverse=True)
        with open(target, "w", encoding="utf-8-sig", newline="") as fh:
            writer = csv.writer(fh)
            writer.writerow([
                "timestamp",
                "action_type",
                "action_key",
                "trigger_mode",
                "monitored_process",
                "reason",
                "completed",
                "error_message",
                "scheduled_event_id",
            ])
            for entry in sorted_history:
                writer.writerow([
                    entry.get_formatted_timestamp(),
                    entry.action_type,
                    entry.get_action_key(),
                    entry.trigger_mode,
                    entry.monitored_process or "",
                    entry.reason or "",
                    "true" if entry.completed else "false",
                    entry.error_message or "",
                    entry.scheduled_event_id or "",
                ])

    def export_history_json(self, path: Path) -> None:
        """Exporta el historial ordenado a JSON mediante escritura atómica."""
        target = Path(path)
        sorted_history = sorted(self._history, key=_history_sort_key, reverse=True)
        atomic_write_json(target, [e.to_dict() for e in sorted_history], backup=False)

    def _load_history(self) -> None:
        """Carga historial aislando registros corruptos y aplicando max_history_entries."""
        raw_list = self._load_json_list(self._get_history_file())
        loaded: List[HistoryEntry] = []
        for idx, item in enumerate(raw_list):
            if not isinstance(item, dict):
                logger.warning("Omitiendo entrada de historial #%d no-dict.", idx)
                continue
            try:
                loaded.append(HistoryEntry.from_dict(item))
            except Exception as exc:
                logger.warning("Omitiendo entrada de historial #%d corrupta: %s", idx, exc)
        self._history = loaded
        self._clamp_history()

    def _save_history(self) -> bool:
        """Guarda el historial atómicamente con fsync y backup."""
        try:
            self._clamp_history()
            atomic_write_json(
                self._get_history_file(),
                [e.to_dict() for e in self._history],
                backup=True,
            )
            return True
        except Exception as exc:
            logger.error("Error guardando historial: %s", exc)
            return False
