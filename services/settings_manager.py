# -*- coding: utf-8 -*-
"""
Gestor de configuración persistente y utilidades atómicas de archivos JSON.
Equivalente a AppSettings.cs.
"""

from dataclasses import asdict, dataclass
import json
import logging
import os
from pathlib import Path
import shutil
import sys
import time
from typing import Any, Optional

from models.enums import Language, PowerAction, ScheduleMode, Theme

logger = logging.getLogger(__name__)

_PORTABLE_FLAG_NAME = "portable.flag"
_CURRENT_SCHEMA_VERSION = 2


def _get_app_base_dir() -> Path:
    """Devuelve el directorio base de la aplicación (carpeta del EXE o raíz del repo)."""
    if getattr(sys, "frozen", False):
        return Path(sys.executable).resolve().parent
    return Path(__file__).resolve().parent.parent


def is_portable_mode() -> bool:
    """True si existe portable.flag junto al ejecutable o en la raíz del proyecto."""
    return (_get_app_base_dir() / _PORTABLE_FLAG_NAME).exists()


def get_data_dir() -> Path:
    """Devuelve el directorio de datos persistentes (portable ./data o ~/.grk_powersloth)."""
    if is_portable_mode():
        return _get_app_base_dir() / "data"
    return Path.home() / ".grk_powersloth"


def get_logs_dir() -> Path:
    """Devuelve el directorio donde se almacenan los logs rotativos."""
    return get_data_dir() / "logs"


def atomic_write_json(path: Path, data: Any, backup: bool = True) -> None:
    """Escribe un JSON de forma atómica con fsync, respaldo .bak y reintentos en Windows.

    Args:
        path: Ruta destino del archivo JSON.
        data: Estructura serializable a JSON.
        backup: Si True y el archivo destino existe, guarda una copia previa `.bak`.

    Raises:
        OSError: Si la escritura o el reemplazo fallan tras los reintentos.
    """
    path = Path(path)
    path.parent.mkdir(parents=True, exist_ok=True)

    if backup and path.exists():
        bak_path = path.with_suffix(path.suffix + ".bak")
        try:
            shutil.copy2(path, bak_path)
        except OSError as exc:
            logger.debug("No se pudo actualizar backup %s: %s", bak_path, exc)

    tmp_path = path.with_name(f".{path.name}.{os.getpid()}.tmp")
    try:
        with open(tmp_path, "w", encoding="utf-8") as fh:
            json.dump(data, fh, indent=2, ensure_ascii=False)
            fh.flush()
            os.fsync(fh.fileno())

        last_err: Optional[OSError] = None
        for attempt in range(3):
            try:
                os.replace(tmp_path, path)
                return
            except PermissionError as exc:
                # Windows Defender o el indexador pueden retener un handle brevemente.
                last_err = exc
                if attempt < 2:
                    time.sleep(0.05)
        if last_err is not None:
            raise last_err
    except Exception:
        try:
            tmp_path.unlink(missing_ok=True)
        except OSError:
            pass
        raise


def quarantine_corrupt_file(path: Path) -> Optional[Path]:
    """Renombra un archivo corrupto a `*.corrupt.<timestamp>.bak` para diagnóstico."""
    path = Path(path)
    if not path.exists():
        return None
    stamp = time.strftime("%Y%m%d_%H%M%S")
    target = path.with_name(f"{path.name}.corrupt.{stamp}.bak")
    if target.exists():
        target = path.with_name(f"{path.name}.corrupt.{stamp}.{os.getpid()}.bak")
    try:
        os.replace(path, target)
        return target
    except OSError as exc:
        logger.warning("No se pudo poner en cuarentena %s: %s", path, exc)
        return None


def _coerce_int(value: Any, default: int, min_val: int, max_val: int) -> int:
    if isinstance(value, bool):
        return default
    try:
        parsed = int(value)
    except (ValueError, TypeError):
        return default
    return max(min_val, min(parsed, max_val))


def _coerce_bool(value: Any, default: bool) -> bool:
    if isinstance(value, bool):
        return value
    if isinstance(value, int) and value in (0, 1):
        return bool(value)
    return default


def _coerce_opt_bool(value: Any) -> Optional[bool]:
    if value is None:
        return None
    if isinstance(value, bool):
        return value
    return None


def _coerce_time_str(value: Any, default: str = "12:00:00") -> str:
    if not isinstance(value, str):
        return default
    parts = value.strip().split(":")
    if len(parts) not in (2, 3):
        return default
    try:
        h = int(parts[0])
        m = int(parts[1])
        s = int(parts[2]) if len(parts) == 3 else 0
    except (ValueError, TypeError):
        return default
    if 0 <= h <= 23 and 0 <= m <= 59 and 0 <= s <= 59:
        return f"{h:02d}:{m:02d}:{s:02d}"
    return default


def _coerce_opt_str(value: Any) -> Optional[str]:
    if value is None:
        return None
    text = str(value).strip()
    return text if text else None


def _migrate_settings_dict(raw: dict) -> dict:
    """Migra diccionarios de versiones anteriores (v6.x / esquema 1) al esquema actual."""
    migrated = dict(raw)
    # Claves obsoletas eliminadas en v7.0.0 se descartan silenciosamente.
    migrated.pop("watchdog_enabled", None)
    migrated["schema_version"] = _CURRENT_SCHEMA_VERSION
    return migrated


@dataclass(slots=True)
class AppSettings:
    """
    Configuración de la aplicación persistida en JSON.
    """
    schema_version: int = _CURRENT_SCHEMA_VERSION

    # Configuración de countdown
    last_hours: int = 0
    last_minutes: int = 30
    last_seconds: int = 0

    # Configuración de hora específica (guardado como string HH:MM:SS)
    last_specific_time: str = "12:00:00"

    # Acción seleccionada (ver PowerAction)
    last_action_index: int = PowerAction.SHUTDOWN.value

    # Tema e idioma
    current_theme: int = Theme.DARK.value
    current_language: int = Language.SPANISH.value

    # Modo de operación
    last_mode: int = ScheduleMode.COUNTDOWN.value

    # Flags
    is_force_close_enabled: bool = False
    prevent_sleep: bool = True
    start_with_windows: bool = False
    always_on_top: bool = False
    compact_mode: bool = False  # Vista minimalista
    monitor_by_exit: bool = True

    # Último proceso monitoreado
    last_monitored_process_name: Optional[str] = None

    # Ajustes avanzados v7.0.0
    idle_confirmation_seconds: int = 40
    custom_download_folder: str = ""
    use_24h_format: Optional[bool] = None

    def to_dict(self) -> dict:
        """Convierte la configuración a diccionario."""
        return asdict(self)

    @classmethod
    def from_dict(cls, data: Any) -> "AppSettings":
        """Crea una instancia desde un diccionario con migración, coerción y validación estricta.

        Ignora claves desconocidas o retiradas (ej. `watchdog_enabled` de v6.x)
        para garantizar compatibilidad entre versiones.
        """
        if not isinstance(data, dict):
            return cls()

        src = _migrate_settings_dict(data)
        raw_folder = src.get("custom_download_folder", "")
        custom_folder = str(raw_folder).strip() if isinstance(raw_folder, str) else ""

        return cls(
            schema_version=_CURRENT_SCHEMA_VERSION,
            last_hours=_coerce_int(src.get("last_hours", 0), 0, 0, 23),
            last_minutes=_coerce_int(src.get("last_minutes", 30), 30, 0, 59),
            last_seconds=_coerce_int(src.get("last_seconds", 0), 0, 0, 59),
            last_specific_time=_coerce_time_str(src.get("last_specific_time", "12:00:00")),
            last_action_index=PowerAction.safe_from_value(
                src.get("last_action_index", PowerAction.SHUTDOWN.value),
                PowerAction.SHUTDOWN,
            ).value,
            current_theme=Theme.safe_from_value(
                src.get("current_theme", Theme.DARK.value),
                Theme.DARK,
            ).value,
            current_language=Language.safe_from_value(
                src.get("current_language", Language.SPANISH.value),
                Language.SPANISH,
            ).value,
            last_mode=ScheduleMode.safe_from_value(
                src.get("last_mode", ScheduleMode.COUNTDOWN.value),
                ScheduleMode.COUNTDOWN,
            ).value,
            is_force_close_enabled=_coerce_bool(src.get("is_force_close_enabled", False), False),
            prevent_sleep=_coerce_bool(src.get("prevent_sleep", True), True),
            start_with_windows=_coerce_bool(src.get("start_with_windows", False), False),
            always_on_top=_coerce_bool(src.get("always_on_top", False), False),
            compact_mode=_coerce_bool(src.get("compact_mode", False), False),
            monitor_by_exit=_coerce_bool(src.get("monitor_by_exit", True), True),
            last_monitored_process_name=_coerce_opt_str(src.get("last_monitored_process_name")),
            idle_confirmation_seconds=_coerce_int(
                src.get("idle_confirmation_seconds", 40), 40, 10, 600
            ),
            custom_download_folder=custom_folder,
            use_24h_format=_coerce_opt_bool(src.get("use_24h_format", None)),
        )


class SettingsManager:
    """
    Gestor estático para cargar y guardar la configuración persistente.
    """

    # Opcionales para override en pruebas; None resuelve dinámicamente según modo portable.
    _SETTINGS_DIR: Optional[Path] = None
    _SETTINGS_FILE: Optional[Path] = None

    @classmethod
    def get_data_dir(cls) -> Path:
        """Obtiene el directorio activo de datos (portable o perfil de usuario)."""
        if cls._SETTINGS_DIR is not None:
            return cls._SETTINGS_DIR
        return get_data_dir()

    @classmethod
    def get_logs_dir(cls) -> Path:
        """Obtiene el directorio activo de logs."""
        return cls.get_data_dir() / "logs"

    @classmethod
    def get_settings_path(cls) -> Path:
        """Obtiene la ruta del archivo de configuración."""
        if cls._SETTINGS_FILE is not None:
            return cls._SETTINGS_FILE
        return cls.get_data_dir() / "settings.json"

    @classmethod
    def _ensure_settings_dir(cls) -> None:
        """Asegura que el directorio de configuración exista."""
        cls.get_settings_path().parent.mkdir(parents=True, exist_ok=True)

    @classmethod
    def _load_json_dict(cls, path: Path) -> Optional[dict]:
        with open(path, "r", encoding="utf-8") as fh:
            data = json.load(fh)
        if not isinstance(data, dict):
            raise ValueError(f"Expected JSON object in {path}, got {type(data).__name__}")
        return data

    @classmethod
    def load(cls) -> AppSettings:
        """Carga la configuración desde disco, con cuarentena y fallback a `.bak` ante corrupción."""
        cls._ensure_settings_dir()
        settings_path = cls.get_settings_path()

        if not settings_path.exists():
            return AppSettings()

        try:
            data = cls._load_json_dict(settings_path)
            return AppSettings.from_dict(data)
        except Exception as exc:
            logger.warning("Error cargando %s (%s); poniendo en cuarentena.", settings_path, exc)
            quarantine_corrupt_file(settings_path)

            bak_path = settings_path.with_suffix(settings_path.suffix + ".bak")
            if bak_path.exists():
                try:
                    data = cls._load_json_dict(bak_path)
                    logger.info("Configuración recuperada desde respaldo %s.", bak_path)
                    return AppSettings.from_dict(data)
                except Exception as bak_exc:
                    logger.warning("Respaldo %s también inválido: %s", bak_path, bak_exc)

            return AppSettings()

    @classmethod
    def save(cls, settings: AppSettings) -> bool:
        """Guarda la configuración de forma atómica con fsync y backup."""
        settings_path = cls.get_settings_path()
        try:
            atomic_write_json(settings_path, settings.to_dict(), backup=True)
            return True
        except Exception as exc:
            logger.error("Error guardando configuración en %s: %s", settings_path, exc)
            return False
