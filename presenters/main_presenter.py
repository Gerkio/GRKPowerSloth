# -*- coding: utf-8 -*-
"""
Presentador principal (lógica de negocio).
Equivalente a MainFormPresenter.cs.

Patrón MVP estricto:
- Coordina la Vista (MainWindow) con los Servicios y Managers.
- Sin acceso a widgets internos de la Vista ni llamadas Win32 directas.
- Sin imports eager de `psutil`/`ProcessMonitorService` para arranque mínimo.
"""

from datetime import datetime, timedelta
import logging
import math
from pathlib import Path
import platform
import sys
import time
from typing import Any, Optional

from PyQt6.QtCore import QObject, QTimer, Qt
from PyQt6.QtWidgets import QApplication

from managers.localization_manager import LocalizationManager
from managers.theme_manager import ThemeManager
from managers.update_manager import UpdateManager
from models.enums import Language, PowerAction, ScheduleMode, Theme
from models.process_item import ProcessItem
from models.version import APP_NAME, APP_RELEASE_DATE, APP_VERSION
from services.schedule_manager import ScheduleManager
from services.settings_manager import (
    AppSettings,
    SettingsManager,
    get_data_dir,
    get_logs_dir,
    is_portable_mode,
)
from services.system_integration import (
    SystemIntegration,
    TaskbarProgressHelper,
    TaskbarProgressState,
)

logger = logging.getLogger(__name__)

_MAX_COUNTDOWN_SECONDS = 23 * 3600 + 59 * 60 + 59  # 86399s (23:59:59)
_SURVIVING_ACTIONS = (PowerAction.SLEEP, PowerAction.HIBERNATE, PowerAction.LOCK)


class MainPresenter(QObject):
    """
    Presentador principal que contiene toda la lógica de negocio de GRK PowerSloth.
    """

    # ===== CONSTANTES =====
    WARNING_SECONDS = 10 * 60   # 10 minutos - estado de advertencia
    DANGER_SECONDS = 2 * 60     # 2 minutos - estado crítico
    TIMER_INTERVAL_MS = 1000    # 1 segundo

    def __init__(self, view, parent: Optional[QObject] = None):
        """
        Inicializa el presentador con una vista (MainWindow).
        """
        super().__init__(parent)

        self.view = view
        self.settings: AppSettings = SettingsManager.load()

        # ProcessMonitorService se importa e instancia bajo demanda (ahorra RAM/arranque en Countdown).
        self._process_monitor: Optional[Any] = None

        # Timers jerárquicos ligados al ciclo de vida del Presenter
        self.countdown_timer = QTimer(self)
        self.countdown_timer.timeout.connect(self._on_countdown_tick)

        self._save_timer = QTimer(self)
        self._save_timer.setSingleShot(True)
        self._save_timer.setInterval(400)
        self._save_timer.timeout.connect(self._flush_settings)

        # Estado de ejecución y temporización precisa
        self.total_seconds: int = 0
        self.remaining_seconds: int = 0
        self.is_running: bool = False
        self._active_mode: Optional[ScheduleMode] = None
        self._target_monotonic: Optional[float] = None
        self._target_wallclock: Optional[datetime] = None
        self._minute_warning_sent: bool = False

        # Guards de ciclo de vida y reentrancia
        self._is_loading: bool = False
        self._initialized: bool = False
        self._shutting_down: bool = False
        self._settings_dirty: bool = False
        self._executing_action: bool = False

        # Cachés visuales para evitar trabajo redundante cada tick
        self._last_progress_state: Optional[str] = None
        self._last_title_str: Optional[str] = None
        self._applied_theme: Optional[int] = None
        self._last_taskbar_state: Optional[int] = None

        # Progreso nativo en barra de tareas (ITaskbarList3, tolerante a fallos)
        self._taskbar = TaskbarProgressHelper()

        # OTA Updates (sin bloquear arranque; limpieza diferida)
        self.update_manager = UpdateManager(self)
        self.update_manager.update_available.connect(self._on_update_available)
        self.update_manager.check_failed.connect(self._on_update_check_failed)
        QTimer.singleShot(0, UpdateManager.cleanup_old_updates)

        # Calendario e Historial
        self.schedule_manager = ScheduleManager(self)
        self.schedule_manager.event_triggered.connect(self._on_scheduled_event_triggered)
        self.schedule_manager.start_monitoring()

        # Conectar señales de la vista
        self._connect_view_signals()

        # Registrar inicio de sesión de la app en el historial (localizado tras aplicar idioma)
        LocalizationManager.set_language(
            Language.safe_from_value(self.settings.current_language, Language.SPANISH)
        )
        self.schedule_manager.log_action(
            -1,
            "system",
            LocalizationManager.get("history_reason_app_start"),
            completed=True,
        )

    # ===== LAZY PROCESS MONITOR =====

    @property
    def process_monitor(self):
        """Acceso lazy al servicio de monitoreo de procesos (evita importar psutil en frío)."""
        return self._ensure_process_monitor()

    def _ensure_process_monitor(self):
        if self._process_monitor is None:
            from services.process_monitor import ProcessMonitorService

            monitor = ProcessMonitorService(
                parent=self,
                idle_confirmation_seconds=self.settings.idle_confirmation_seconds,
                custom_download_folder=self.settings.custom_download_folder,
            )
            monitor.monitoring_success.connect(self._on_monitoring_success)
            monitor.monitoring_status.connect(self._on_monitoring_status_updated)
            monitor.monitoring_log.connect(self._on_monitoring_log)
            monitor.monitoring_error.connect(self._on_monitoring_error)
            monitor.monitoring_timeout.connect(self._on_monitoring_timeout)
            monitor.monitoring_paused_changed.connect(self._on_monitoring_paused_changed)
            self._process_monitor = monitor
        return self._process_monitor

    # ===== CONEXIÓN DE SEÑALES =====

    def _connect_view_signals(self) -> None:
        """Conecta todas las señales expuestas por MainWindow."""
        # Ciclo de vida y eventos del SO
        self.view.form_loaded.connect(self._on_form_loaded)
        self.view.form_closing.connect(self._on_form_closing)
        self.view.window_state_changed.connect(self._on_window_state_changed)
        self.view.system_resumed.connect(self._on_system_resumed)

        # Acciones principales
        self.view.start_clicked.connect(self._on_start_clicked)
        self.view.stop_clicked.connect(self._on_stop_clicked)
        self.view.pause_monitor_clicked.connect(self._on_pause_monitor_clicked)
        self.view.abort_shutdown_clicked.connect(self._on_abort_shutdown_clicked)
        self.view.preset_selected.connect(self._on_preset_selected)

        # Cambios de configuración
        self.view.mode_changed.connect(self._on_mode_changed)
        self.view.action_changed.connect(self._on_action_changed)
        self.view.force_close_changed.connect(self._on_force_close_changed)
        self.view.prevent_sleep_changed.connect(self._on_prevent_sleep_changed)
        self.view.specific_time_changed.connect(lambda _t: self._on_time_changed())

        self.view.start_with_windows_changed.connect(self._on_start_with_windows_changed)
        self.view.always_on_top_changed.connect(self._on_always_on_top_changed)
        self.view.time_format_changed.connect(self._on_time_format_changed)
        self.view.idle_timeout_changed.connect(self._on_idle_timeout_changed)
        self.view.custom_download_folder_changed.connect(self._on_custom_download_folder_changed)
        self.view.theme_changed.connect(self._on_theme_changed)
        self.view.language_changed.connect(self._on_language_changed)

        # Monitor de procesos
        self.view.refresh_processes_clicked.connect(
            lambda: self._populate_process_list(force_refresh=True)
        )
        self.view.monitor_mode_changed.connect(lambda _v: self._update_and_save_settings())

        # Bandeja del sistema
        self.view.tray_icon_clicked.connect(self._on_tray_restore)
        self.view.tray_icon_double_clicked.connect(self._on_tray_restore)
        self.view.show_from_tray_clicked.connect(self._on_tray_restore)
        self.view.tray_add_15m_clicked.connect(self._on_tray_add_15m_clicked)
        self.view.exit_from_tray_clicked.connect(self._on_exit_from_tray_clicked)

        # Diálogos y OTA
        self.view.check_updates_clicked.connect(self._on_check_updates_clicked)
        self.view.about_clicked.connect(self._on_about_clicked)
        self.view.schedule_clicked.connect(self._on_schedule_clicked)
        self.view.history_clicked.connect(self._on_history_clicked)
        self.view.compact_mode_changed.connect(self._on_compact_mode_changed)

        # Modo Compacto (+/- 5 min)
        self.view.add_time_clicked.connect(self._on_add_time_clicked)
        self.view.sub_time_clicked.connect(self._on_sub_time_clicked)

    # ===== HANDLERS DEL CICLO DE VIDA =====

    def initialize_minimized(self) -> None:
        """Inicializa estado, tema, idioma y bandeja sin mostrar la ventana (`--minimized`)."""
        self._on_form_loaded()
        self.view.hide_window()
        self.view.show_tray_icon()

    def _on_form_loaded(self) -> None:
        """Carga estado persistido en la Vista con guard `_is_loading` (idempotente)."""
        if self._initialized:
            return
        self._initialized = True
        self._is_loading = True
        try:
            lang = Language.safe_from_value(self.settings.current_language, Language.SPANISH)
            theme = Theme.safe_from_value(self.settings.current_theme, Theme.DARK)
            action = PowerAction.safe_from_value(
                self.settings.last_action_index, PowerAction.SHUTDOWN
            )
            mode = ScheduleMode.safe_from_value(
                self.settings.last_mode, ScheduleMode.COUNTDOWN
            )

            LocalizationManager.set_language(lang)
            self._apply_theme_and_language()

            self.view.set_theme_checked(theme)
            self.view.set_language_checked(lang)
            self.view.set_time_format_24h(self.settings.use_24h_format)
            self.view.set_idle_timeout_checked(self.settings.idle_confirmation_seconds)

            self.view.set_countdown_time(
                self.settings.last_hours,
                self.settings.last_minutes,
                self.settings.last_seconds,
            )
            self.view.set_specific_time(self.settings.last_specific_time)
            self.view.set_action(action)
            self.view.set_force_close(self.settings.is_force_close_enabled)
            self.view.set_prevent_sleep(self.settings.prevent_sleep)
            self.view.set_start_with_windows(SystemIntegration.is_startup_enabled())
            self.view.set_always_on_top(self.settings.always_on_top)
            self.view.set_mode(mode)
            self.view.set_monitor_by_exit(self.settings.monitor_by_exit)

            if self.settings.compact_mode:
                self.view.set_compact_mode(True, animate=False)

            # Bandeja permanente mientras la aplicación está en ejecución (D5)
            self.view.show_tray_icon()

            self._update_ui_state(False, save_settings=False)
            self._update_end_time_preview()
            self.view.refresh_status_from_inputs()

            if mode == ScheduleMode.MONITOR_ACTIVITY:
                QTimer.singleShot(0, self._populate_process_list)
        finally:
            self._is_loading = False

    def _on_form_closing(self) -> None:
        """Handler cuando el usuario cierra la ventana principal con X / Archivo -> Salir."""
        self.shutdown()
        app = QApplication.instance()
        if app is not None:
            app.quit()

    def _on_exit_from_tray_clicked(self) -> None:
        """Sale limpiamente desde el menú contextual de la bandeja."""
        self.shutdown()
        app = QApplication.instance()
        if app is not None:
            app.quit()

    def flush_on_session_end(self) -> None:
        """Persiste settings pendientes de inmediato ante WM_ENDSESSION (`commitDataRequest`)."""
        try:
            if not self.is_running and not self._is_loading:
                self._capture_view_settings()
            self._flush_settings(force=False)
        except Exception as exc:
            logger.error("Error en flush_on_session_end: %s", exc)

    def shutdown(self) -> None:
        """Limpieza determinista e idempotente al cerrar la aplicación."""
        if self._shutting_down:
            return
        self._shutting_down = True

        try:
            if not self.is_running and self._initialized:
                self._capture_view_settings()
            self._flush_settings(force=False)
        except Exception as exc:
            logger.error("Error guardando settings durante shutdown: %s", exc)

        self._deactivate_keep_awake()
        self.countdown_timer.stop()
        self._save_timer.stop()

        self._set_taskbar_state(TaskbarProgressState.NOPROGRESS)
        self._taskbar.release()

        if self._process_monitor is not None:
            try:
                self._process_monitor.shutdown()
            except Exception as exc:
                logger.warning("Error cerrando ProcessMonitorService: %s", exc)

        try:
            self.schedule_manager.log_action(
                -1,
                "system",
                LocalizationManager.get("history_reason_app_close"),
                completed=True,
            )
        except Exception as exc:
            logger.warning("Error registrando cierre en historial: %s", exc)

        try:
            self.schedule_manager.shutdown()
        except Exception as exc:
            logger.warning("Error cerrando ScheduleManager: %s", exc)

        try:
            self.update_manager.shutdown()
        except Exception as exc:
            logger.warning("Error cerrando UpdateManager: %s", exc)

        try:
            self.view.hide_tray_icon()
        except Exception:
            pass

    def _on_window_state_changed(self, state) -> None:
        """Minimiza a la bandeja manteniendo el icono permanente visible."""
        if bool(state & Qt.WindowState.WindowMinimized):
            self.view.hide_window()
            self.view.show_tray_icon()
            self.view.show_notification(
                APP_NAME,
                LocalizationManager.get("status_minimized"),
            )

    def _on_tray_restore(self) -> None:
        """Restaura la ventana desde la bandeja (sin ocultar el icono permanente)."""
        self.view.show_window()
        self.view.bring_to_front()

    def _on_system_resumed(self) -> None:
        """Reconcilia eventos programados tras volver de suspensión/hibernación."""
        logger.info("Reanudación del sistema detectada (WM_POWERBROADCAST).")
        try:
            missed = self.schedule_manager.handle_system_resume()
            if missed:
                logger.info("Se registraron %d evento(s) perdidos en suspensión.", len(missed))
        except Exception as exc:
            logger.error("Error procesando reanudación del sistema: %s", exc)

        # Si hay una cuenta atrás por Hora Fija activa, recalcular inmediatamente.
        if self.is_running and self._active_mode == ScheduleMode.SPECIFIC_TIME:
            self._on_countdown_tick()

    # ===== HANDLERS DE ACCIONES PRINCIPALES =====

    def _check_hardware_support_for_action(
        self, action: PowerAction, *, blocking_warning: bool
    ) -> bool:
        supported, reason_key = SystemIntegration.check_action_support(action)
        if supported or not reason_key:
            return True
        msg = LocalizationManager.get(reason_key)
        if blocking_warning:
            self.view.show_warning_message(LocalizationManager.get("err_title"), msg)
        else:
            self.view.update_status(msg)
        return False

    def _on_start_clicked(self) -> None:
        """Inicia la cuenta regresiva, hora fija o monitoreo tras pre-chequeo de hardware."""
        action = self.view.get_selected_action()
        if not self._check_hardware_support_for_action(action, blocking_warning=True):
            return

        mode = self.view.get_selected_mode()
        if mode in (ScheduleMode.COUNTDOWN, ScheduleMode.SPECIFIC_TIME):
            self._start_countdown_mode(mode)
        elif mode == ScheduleMode.MONITOR_ACTIVITY:
            self._start_monitoring_mode()

    def _start_countdown_mode(self, mode: ScheduleMode) -> None:
        """Inicia modo Cuenta Regresiva (monotónico) u Hora Fija (wall-clock)."""
        if mode == ScheduleMode.COUNTDOWN:
            total = int(self.view.get_countdown_total_seconds())
            if total <= 0:
                self.view.show_warning_message(
                    LocalizationManager.get("err_title"),
                    LocalizationManager.get("err_duration_zero"),
                )
                return
            self._target_monotonic = time.monotonic() + total
            self._target_wallclock = None
            self.remaining_seconds = total
        else:
            now = datetime.now()
            target_time = self.view.get_specific_time()
            target_datetime = now.replace(
                hour=target_time.hour(),
                minute=target_time.minute(),
                second=target_time.second(),
                microsecond=0,
            )
            if target_datetime <= now:
                target_datetime += timedelta(days=1)
            total = max(1, int(math.ceil((target_datetime - now).total_seconds())))
            self._target_wallclock = target_datetime
            self._target_monotonic = None
            self.remaining_seconds = total

        self.total_seconds = self.remaining_seconds
        self._active_mode = mode
        self._minute_warning_sent = False
        self._last_progress_state = None
        self._last_title_str = None
        self._last_taskbar_state = None

        self._update_ui_state(True)
        self._activate_keep_awake()
        self._update_countdown_display()
        self.countdown_timer.start(self.TIMER_INTERVAL_MS)

        self.view.show_notification(
            LocalizationManager.get("notification_timer_started"),
            LocalizationManager.get("notification_timer_started_body"),
        )

    def _start_monitoring_mode(self) -> None:
        """Inicia el monitoreo de procesos (lazy-load de ProcessMonitorService)."""
        selected_process = self.view.get_selected_process()
        if not selected_process:
            self.view.show_error_message(
                LocalizationManager.get("err_title"),
                LocalizationManager.get("warn_select_process"),
            )
            return

        if isinstance(selected_process, ProcessItem):
            pid = selected_process.pid
            proc_name = selected_process.name
            create_time = selected_process.create_time
            display_name = selected_process.display_name
        else:
            pid = int(selected_process["pid"])
            proc_name = str(selected_process.get("name", ""))
            create_time = float(selected_process.get("create_time", 0.0))
            display_name = str(selected_process.get("display_name", proc_name))

        monitor = self._ensure_process_monitor()
        try:
            if self.view.get_is_monitor_by_exit():
                monitor.start_monitoring_for_exit(
                    pid,
                    process_name=proc_name,
                    create_time=create_time,
                    display_name=display_name,
                )
            else:
                monitor.start_monitoring_for_network_idle(
                    pid,
                    process_name=proc_name,
                    create_time=create_time,
                    display_name=display_name,
                )

            self._active_mode = ScheduleMode.MONITOR_ACTIVITY
            self._target_monotonic = None
            self._target_wallclock = None
            self._activate_keep_awake()
            self._update_ui_state(True)
            self.view.set_monitor_paused(False)
            self._set_taskbar_state(TaskbarProgressState.INDETERMINATE)

            status_text = LocalizationManager.get("status_monitoring").format(display_name)
            self.view.update_status(status_text, display_name)
            self.view.update_tray_status(status_text)

            self.view.show_notification(
                LocalizationManager.get("notification_timer_started"),
                status_text,
            )
        except ValueError:
            self._deactivate_keep_awake()
            self.view.show_error_message(
                LocalizationManager.get("err_title"),
                LocalizationManager.get("error_process_not_found"),
            )
            self._update_ui_state(False)
        except PermissionError:
            self._deactivate_keep_awake()
            self.view.show_error_message(
                LocalizationManager.get("err_title"),
                LocalizationManager.get("error_admin_required_for_monitor"),
            )
            self._update_ui_state(False)
        except Exception as exc:
            logger.error("Error iniciando monitoreo de procesos: %s", exc, exc_info=True)
            self._deactivate_keep_awake()
            self.view.show_error_message(LocalizationManager.get("err_title"), str(exc))
            self._update_ui_state(False)

    def _on_stop_clicked(self) -> None:
        """Detiene cualquier cuenta atrás o monitoreo activo y restaura estado."""
        self.countdown_timer.stop()
        if self._process_monitor is not None:
            self._process_monitor.stop_monitoring()
        self._deactivate_keep_awake()
        self._reset_timing_state()
        self._update_ui_state(False)
        stopped_text = LocalizationManager.get("status_stopped")
        self.view.update_status(stopped_text)
        self.view.update_tray_status(LocalizationManager.get("tray_idle"))

    def _on_pause_monitor_clicked(self) -> None:
        """Alterna pausa/reanudación en el monitor de procesos."""
        if not self.is_running or self._active_mode != ScheduleMode.MONITOR_ACTIVITY:
            return
        if self._process_monitor is None:
            return

        if self._process_monitor.is_paused:
            if self._process_monitor.resume_monitoring():
                self._activate_keep_awake()
                self.view.set_monitor_paused(False)
                self._set_taskbar_state(TaskbarProgressState.INDETERMINATE)
        else:
            if self._process_monitor.pause_monitoring():
                self._deactivate_keep_awake()
                self.view.set_monitor_paused(True)
                self._set_taskbar_state(TaskbarProgressState.PAUSED)

    def _on_abort_shutdown_clicked(self) -> None:
        """Cancela un apagado/reinicio pendiente del sistema (`shutdown.exe /a`)."""
        title = LocalizationManager.get("menu_abort_shutdown").replace("&", "")
        if SystemIntegration.abort_shutdown():
            self.view.show_info_message(title, LocalizationManager.get("abort_shutdown_success"))
        else:
            self.view.show_info_message(title, LocalizationManager.get("abort_shutdown_none"))

    def _on_preset_selected(self, seconds: int) -> None:
        """Aplica un preset rápido de duración (15m / 30m / 1h / 2h)."""
        if self.is_running:
            return
        clamped = max(0, min(int(seconds), _MAX_COUNTDOWN_SECONDS))
        self._update_spinboxes_from_seconds(clamped)
        self._update_end_time_preview()
        self.view.refresh_status_from_inputs()
        self._update_and_save_settings()

    # ===== HANDLERS DEL TIMER Y MONITOR =====

    def _reset_timing_state(self) -> None:
        self.total_seconds = 0
        self.remaining_seconds = 0
        self._active_mode = None
        self._target_monotonic = None
        self._target_wallclock = None
        self._minute_warning_sent = False
        self._last_progress_state = None
        self._last_title_str = None
        self._last_taskbar_state = None

    def _on_countdown_tick(self) -> None:
        """Calcula el tiempo restante desde reloj monotónico o wall-clock sin deriva."""
        if self._active_mode == ScheduleMode.SPECIFIC_TIME and self._target_wallclock is not None:
            delta = (self._target_wallclock - datetime.now()).total_seconds()
            self.remaining_seconds = max(0, int(math.ceil(delta)))
        elif self._target_monotonic is not None:
            delta = self._target_monotonic - time.monotonic()
            self.remaining_seconds = max(0, int(math.ceil(delta)))
        else:
            self.remaining_seconds = max(0, self.remaining_seconds - 1)

        if self.remaining_seconds <= 0:
            self.remaining_seconds = 0
            trigger_mode = (
                "specific_time"
                if self._active_mode == ScheduleMode.SPECIFIC_TIME
                else "countdown"
            )
            self.countdown_timer.stop()
            self._update_countdown_display()
            self._deactivate_keep_awake()
            self._execute_final_action(
                action=self.view.get_selected_action(),
                force_close=self._resolve_force_close(),
                trigger_mode=trigger_mode,
            )
            return

        if (
            self.remaining_seconds <= 60
            and not self._minute_warning_sent
            and self.total_seconds > 60
        ):
            self._minute_warning_sent = True
            self.view.show_notification(
                LocalizationManager.get("notification_minute_warning"),
                LocalizationManager.get("notification_minute_warning_body"),
            )

        self._update_countdown_display()

    def _on_monitoring_status_updated(self, status_text: str, mini_text: str) -> None:
        self.view.update_status(status_text, mini_text)
        self.view.update_tray_status(status_text)

    def _on_monitoring_log(self, message: str) -> None:
        logger.info("[Monitor] %s", message)

    def _on_monitoring_paused_changed(self, paused: bool) -> None:
        self.view.set_monitor_paused(paused)
        if paused:
            self._set_taskbar_state(TaskbarProgressState.PAUSED)
        elif self.is_running:
            self._set_taskbar_state(TaskbarProgressState.INDETERMINATE)

    def _on_monitoring_error(self, error_msg: str) -> None:
        logger.warning("[Monitor] Error: %s", error_msg)
        self._deactivate_keep_awake()
        self._reset_timing_state()
        self._update_ui_state(False)
        self.view.show_error_message(LocalizationManager.get("err_title"), error_msg)

    def _on_monitoring_timeout(self, message: str) -> None:
        logger.warning("[Monitor] Timeout 24h alcanzado: %s", message)
        self._deactivate_keep_awake()
        self._reset_timing_state()
        self._update_ui_state(False)
        timeout_text = message or LocalizationManager.get("status_monitoring_timeout")
        self.view.update_status(timeout_text)
        self.view.show_notification(APP_NAME, timeout_text)

    def _on_monitoring_success(self) -> None:
        """Handler cuando el monitor detecta cierre de app o fin de descarga."""
        monitored_name = None
        if self._process_monitor is not None:
            monitored_name = self._process_monitor.last_completed_process_name
        self._deactivate_keep_awake()
        self._execute_final_action(
            action=self.view.get_selected_action(),
            force_close=self._resolve_force_close(),
            trigger_mode="monitor",
            monitored_process=monitored_name,
        )

    # ===== MÉTODOS DE ACTUALIZACIÓN DE UI =====

    def _populate_process_list(self, force_refresh: bool = False) -> None:
        """Pobla la lista de procesos visibles y restaura el último proceso monitoreado."""
        try:
            from services.process_monitor import get_processes_with_windows

            processes = get_processes_with_windows(force_refresh=force_refresh)
            self.view.set_process_list(processes)
            if self.settings.last_monitored_process_name:
                self.view.select_process_by_name(self.settings.last_monitored_process_name)
        except Exception as exc:
            logger.error("Error cargando lista de procesos: %s", exc, exc_info=True)
            self.view.show_error_message(
                LocalizationManager.get("err_title"),
                str(exc),
            )

    def _format_hms(self, total_seconds: int) -> str:
        safe = max(0, int(total_seconds))
        hours = safe // 3600
        minutes = (safe % 3600) // 60
        seconds = safe % 60
        return f"{hours:02d}:{minutes:02d}:{seconds:02d}"

    def _update_countdown_display(self) -> None:
        """Actualiza etiqueta, barra, título, tray tooltip y barra de tareas."""
        self._update_status_label()
        self._update_progress_bar_state()
        self._update_window_title()

    def _update_status_label(self) -> None:
        action = self.view.get_selected_action()
        action_text = LocalizationManager.get(action.i18n_key())
        time_str = self._format_hms(self.remaining_seconds)

        status = LocalizationManager.get("status_countdown").format(action_text, time_str)
        self.view.update_status(status, time_str)
        self.view.update_tray_status(f"{action_text}: {time_str}")

        if self.total_seconds > 0:
            progress = max(0, min(self.total_seconds - self.remaining_seconds, self.total_seconds))
            self.view.update_progress_bar(progress, self.total_seconds)
            self._set_taskbar_value(progress, self.total_seconds)

    def _update_window_title(self) -> None:
        time_str = self._format_hms(self.remaining_seconds)
        if time_str != self._last_title_str:
            self._last_title_str = time_str
            self.view.update_window_title(f"[{time_str}] {APP_NAME}")

    def _update_progress_bar_state(self) -> None:
        """Actualiza el estado visual de la barra de progreso y de Windows Taskbar."""
        if self.remaining_seconds < self.DANGER_SECONDS:
            state = "danger"
            tb_state = TaskbarProgressState.ERROR
        elif self.remaining_seconds < self.WARNING_SECONDS:
            state = "warning"
            tb_state = TaskbarProgressState.PAUSED
        else:
            state = "normal"
            tb_state = TaskbarProgressState.NORMAL

        if state != self._last_progress_state:
            self._last_progress_state = state
            self.view.set_progress_state(state)

        self._set_taskbar_state(tb_state)

    def _update_end_time_preview(self) -> None:
        """Actualiza la vista previa de hora de ejecución respetando formato 12h/24h y +1 día."""
        mode = self.view.get_selected_mode()
        if mode not in (ScheduleMode.COUNTDOWN, ScheduleMode.SPECIFIC_TIME):
            self.view.set_end_time("", False)
            return

        now = datetime.now()
        use_24h = bool(self.view.get_use_24h_format())
        tomorrow_suffix = LocalizationManager.get("status_tomorrow_suffix")

        if mode == ScheduleMode.COUNTDOWN:
            total_seconds = self.view.get_countdown_total_seconds()
            if total_seconds > 0:
                end_time = now + timedelta(seconds=total_seconds)
                time_fmt = end_time.strftime("%H:%M" if use_24h else "%I:%M %p")
                if end_time.date() > now.date():
                    time_fmt += tomorrow_suffix
                text = LocalizationManager.get("status_will_run_at").format(time_fmt)
                self.view.set_end_time(text, True)
            else:
                self.view.set_end_time("", False)
        else:
            target_time = self.view.get_specific_time()
            target_dt = now.replace(
                hour=target_time.hour(),
                minute=target_time.minute(),
                second=target_time.second(),
                microsecond=0,
            )
            is_tomorrow = target_dt <= now
            time_fmt = target_time.toString("HH:mm:ss" if use_24h else "hh:mm:ss AP")
            if is_tomorrow:
                time_fmt += tomorrow_suffix
            text = LocalizationManager.get("status_will_run_at").format(time_fmt)
            self.view.set_end_time(text, True)

    def _update_ui_state(self, is_running: bool, *, save_settings: bool = True) -> None:
        self.is_running = is_running
        self.view.set_ui_state(is_running)

        if not is_running:
            self._last_progress_state = None
            self._last_title_str = None
            self.view.set_monitor_paused(False)
            self.view.update_status(LocalizationManager.get("status_default"))
            self.view.update_window_title(LocalizationManager.get("main_title"))
            self.view.update_tray_status(LocalizationManager.get("tray_idle"))
            self.view.set_progress_state("normal")
            self.view.update_progress_bar(0, 1)
            self._set_taskbar_state(TaskbarProgressState.NOPROGRESS)
            if save_settings:
                self._update_and_save_settings()

    # ===== TASKBAR PROGRESS HELPER =====

    def _get_view_hwnd(self) -> int:
        try:
            win_id = self.view.winId()
            return int(win_id) if win_id else 0
        except Exception:
            return 0

    def _set_taskbar_state(self, state: int) -> None:
        if state == self._last_taskbar_state:
            return
        hwnd = self._get_view_hwnd()
        if hwnd and self._taskbar.set_state(hwnd, state):
            self._last_taskbar_state = state
        elif state == TaskbarProgressState.NOPROGRESS:
            self._last_taskbar_state = state

    def _set_taskbar_value(self, completed: int, total: int) -> None:
        hwnd = self._get_view_hwnd()
        if hwnd:
            self._taskbar.set_value(hwnd, completed, total)

    # ===== EJECUCIÓN DE ACCIONES =====

    def _execute_final_action(
        self,
        action: Optional[PowerAction] = None,
        force_close: Optional[bool] = None,
        trigger_mode: str = "countdown",
        monitored_process: Optional[str] = None,
        scheduled_event_id: Optional[str] = None,
        reason: str = "",
    ) -> None:
        """Ejecuta la acción de energía con guard reentrante, keep-awake limpio e historial real."""
        if self._executing_action:
            logger.warning("Ejecución de acción ya en curso; ignorando disparo reentrante.")
            return

        self._executing_action = True
        try:
            # Detener temporizadores/monitor y liberar keep-awake ANTES de cualquier diálogo/acción.
            self.countdown_timer.stop()
            if self._process_monitor is not None and self._process_monitor.is_monitoring:
                self._process_monitor.stop_monitoring()
            self._deactivate_keep_awake()
            self._set_taskbar_state(TaskbarProgressState.NOPROGRESS)

            resolved_action = (
                action if action is not None else self.view.get_selected_action()
            )
            resolved_force = (
                force_close
                if force_close is not None
                else self._resolve_force_close(resolved_action)
            )
            action_text = LocalizationManager.get(resolved_action.i18n_key())

            self.view.update_window_title(LocalizationManager.get("main_title"))
            self.view.bring_to_front()

            # LOCK es no destructivo; las demás acciones muestran WarningDialog de confirmación.
            confirmed = (
                True
                if resolved_action == PowerAction.LOCK
                else bool(self.view.show_warning_dialog(action_text))
            )

            if not confirmed:
                self.schedule_manager.log_action(
                    int(resolved_action),
                    trigger_mode,
                    reason or LocalizationManager.get("history_reason_cancelled"),
                    monitored_process=monitored_process,
                    scheduled_event_id=scheduled_event_id,
                    completed=False,
                )
                self._on_stop_clicked()
                return

            self.view.update_status(LocalizationManager.get("status_executing"))

            try:
                SystemIntegration.execute_power_action(resolved_action, resolved_force)
                self.schedule_manager.log_action(
                    int(resolved_action),
                    trigger_mode,
                    reason or LocalizationManager.get("history_reason_completed"),
                    monitored_process=monitored_process,
                    scheduled_event_id=scheduled_event_id,
                    completed=True,
                )

                # D5: Sobrevivir tras SLEEP/HIBERNATE/LOCK para mantener vivo ScheduleManager.
                if resolved_action in _SURVIVING_ACTIONS:
                    self._reset_timing_state()
                    self._update_ui_state(False)
                else:
                    self.shutdown()
                    app = QApplication.instance()
                    if app is not None:
                        app.quit()
            except Exception as exc:
                logger.error(
                    "Error ejecutando acción %s: %s",
                    resolved_action.name,
                    exc,
                    exc_info=True,
                )
                self._deactivate_keep_awake()
                self.schedule_manager.log_action(
                    int(resolved_action),
                    trigger_mode,
                    reason,
                    monitored_process=monitored_process,
                    scheduled_event_id=scheduled_event_id,
                    completed=False,
                    error_message=str(exc),
                )
                self.view.show_error_message(LocalizationManager.get("err_title"), str(exc))
                self._reset_timing_state()
                self._update_ui_state(False)
        finally:
            self._executing_action = False

    # ===== KEEP AWAKE (DELEGADO A SYSTEMINTEGRATION) =====

    def _activate_keep_awake(self) -> None:
        if self.view.get_is_prevent_sleep_enabled():
            SystemIntegration.set_keep_awake(True)

    def _deactivate_keep_awake(self) -> None:
        SystemIntegration.set_keep_awake(False)

    # ===== HANDLERS DE CONFIGURACIÓN =====

    def _on_time_changed(self) -> None:
        if self._is_loading:
            return
        self._update_end_time_preview()
        self._update_and_save_settings()

    def _on_mode_changed(self, mode: ScheduleMode) -> None:
        if self._is_loading:
            return
        if mode == ScheduleMode.MONITOR_ACTIVITY:
            QTimer.singleShot(0, self._populate_process_list)
        self._update_end_time_preview()
        self._update_and_save_settings()

    def _resolve_force_close(self, action: Optional[PowerAction] = None) -> bool:
        """Devuelve el estado efectivo de force_close incluso en modo compacto u oculto en tray."""
        target = action if action is not None else self.view.get_selected_action()
        if target not in (PowerAction.SHUTDOWN, PowerAction.RESTART, PowerAction.RESTART_UEFI):
            return False
        return bool(self.settings.is_force_close_enabled or self.view.get_is_force_close_enabled())

    def _on_force_close_changed(self, enabled: bool) -> None:
        if self._is_loading:
            return
        self.settings.is_force_close_enabled = bool(enabled)
        self._schedule_save()

    def _on_action_changed(self, action: PowerAction) -> None:
        if self._is_loading:
            return
        self._update_and_save_settings()
        self._check_hardware_support_for_action(action, blocking_warning=False)

    def _on_prevent_sleep_changed(self, enabled: bool) -> None:
        if self._is_loading:
            return
        self._update_and_save_settings()
        if self.is_running:
            SystemIntegration.set_keep_awake(bool(enabled))

    def _on_start_with_windows_changed(self, enabled: bool) -> None:
        if self._is_loading:
            return
        try:
            SystemIntegration.set_startup(enabled)
            self.settings.start_with_windows = enabled
            self._schedule_save()
        except Exception as exc:
            logger.error("Error configurando inicio con Windows: %s", exc, exc_info=True)
            self.view.show_error_message(LocalizationManager.get("err_title"), str(exc))
            self.view.set_start_with_windows(not enabled)

    def _on_always_on_top_changed(self, enabled: bool) -> None:
        if self._is_loading:
            return
        self.settings.always_on_top = bool(enabled)
        self._schedule_save()

    def _on_time_format_changed(self, use_24h: bool) -> None:
        if self._is_loading:
            return
        self.settings.use_24h_format = bool(use_24h)
        self.view.set_time_format_24h(self.settings.use_24h_format)
        self._update_end_time_preview()
        self._schedule_save()

    def _on_idle_timeout_changed(self, seconds: int) -> None:
        if self._is_loading:
            return
        clamped = max(10, min(int(seconds), 600))
        self.settings.idle_confirmation_seconds = clamped
        self.view.set_idle_timeout_checked(clamped)
        if self._process_monitor is not None:
            self._process_monitor.set_idle_confirmation_seconds(clamped)
        self._schedule_save()

    def _on_custom_download_folder_changed(self, folder: str) -> None:
        if self._is_loading:
            return
        clean_folder = (folder or "").strip()
        self.settings.custom_download_folder = clean_folder
        if self._process_monitor is not None:
            self._process_monitor.set_custom_download_folder(clean_folder)
        self._schedule_save()

    def _on_theme_changed(self, theme: Theme) -> None:
        if self._is_loading:
            return
        self.settings.current_theme = int(theme)
        self._last_progress_state = None
        self._apply_theme_and_language()
        if self.is_running and self._active_mode in (
            ScheduleMode.COUNTDOWN,
            ScheduleMode.SPECIFIC_TIME,
        ):
            self._update_progress_bar_state()
        self._schedule_save()

    def _on_language_changed(self, language: Language) -> None:
        if self._is_loading:
            return
        self.settings.current_language = int(language)
        LocalizationManager.set_language(language)
        self._apply_theme_and_language()
        if self.is_running:
            self._last_title_str = None
            if self._active_mode in (ScheduleMode.COUNTDOWN, ScheduleMode.SPECIFIC_TIME):
                self._update_countdown_display()
        else:
            self._update_end_time_preview()
            self.view.update_tray_status(LocalizationManager.get("tray_idle"))
        self._schedule_save()

    def _apply_theme_and_language(self) -> None:
        """Aplica el tema (solo si cambió) y refresca traducciones de la vista."""
        theme_enum = Theme.safe_from_value(self.settings.current_theme, Theme.DARK)
        if theme_enum.value != self._applied_theme:
            palette = ThemeManager.get_palette(theme_enum)
            self.view.apply_theme(palette)
            self._applied_theme = theme_enum.value

        actions = [LocalizationManager.get(act.i18n_key()) for act in PowerAction]
        current_action = self.view.get_selected_action()
        self.view.set_available_actions(actions)
        self.view.set_action(current_action)

        self.view.reapply_localization()
        if not self.is_running:
            self.view.update_window_title(LocalizationManager.get("main_title"))

    def _capture_view_settings(self) -> None:
        """Sincroniza en `self.settings` los valores visibles actuales de la vista."""
        hours, minutes, seconds = self.view.get_countdown_time()
        self.settings.last_hours = int(hours)
        self.settings.last_minutes = int(minutes)
        self.settings.last_seconds = int(seconds)

        specific_time = self.view.get_specific_time()
        self.settings.last_specific_time = specific_time.toString("HH:mm:ss")

        self.settings.last_action_index = int(self.view.get_selected_action())
        self.settings.prevent_sleep = bool(self.view.get_is_prevent_sleep_enabled())
        self.settings.last_mode = int(self.view.get_selected_mode())
        self.settings.monitor_by_exit = bool(self.view.get_is_monitor_by_exit())

        selected_process = self.view.get_selected_process()
        if isinstance(selected_process, ProcessItem):
            self.settings.last_monitored_process_name = selected_process.name
        elif isinstance(selected_process, dict) and selected_process.get("name"):
            self.settings.last_monitored_process_name = str(selected_process["name"])

    def _update_and_save_settings(self) -> None:
        if self._is_loading or self.is_running:
            return
        self._capture_view_settings()
        self._schedule_save()

    def _schedule_save(self) -> None:
        self._settings_dirty = True
        self._save_timer.start()

    def _flush_settings(self, force: bool = False) -> None:
        self._save_timer.stop()
        if not force and not self._settings_dirty:
            return
        if SettingsManager.save(self.settings):
            self._settings_dirty = False

    # ===== OTA UPDATES =====

    def _on_check_updates_clicked(self) -> None:
        self.update_manager.check_for_updates(manual_check=True)

    def _on_update_available(self, version: str, url: str, changelog: str) -> None:
        dialog = self.view.create_update_dialog(version, changelog)

        def _start_download():
            self.update_manager.download_update(
                url,
                on_progress=dialog.set_download_progress,
                on_finished=dialog.on_download_finished,
            )

        def _apply_and_restart():
            if self.update_manager.apply_update():
                dialog.accept()
                self.shutdown()
                app = QApplication.instance()
                if app is not None:
                    app.quit()

        dialog.install_requested.connect(_start_download)
        dialog.cancel_requested.connect(self.update_manager.cancel_download)
        dialog.restart_requested.connect(_apply_and_restart)
        try:
            dialog.exec()
        finally:
            try:
                dialog.install_requested.disconnect()
                dialog.cancel_requested.disconnect()
                dialog.restart_requested.disconnect()
            except (TypeError, RuntimeError):
                pass
            dialog.deleteLater()

    def _on_update_check_failed(self, error_msg: str) -> None:
        self.view.show_info_message(
            LocalizationManager.get("menu_check_updates").replace("&", ""),
            error_msg,
        )

    # ===== DIÁLOGOS SECUNDARIOS Y DIAGNÓSTICO =====

    def _build_diagnostics_text(self) -> str:
        """Construye un reporte de diagnóstico limpio para copiar desde Acerca de."""
        dpi_scale = 1.0
        app = QApplication.instance()
        if app is not None and app.primaryScreen() is not None:
            dpi_scale = app.primaryScreen().devicePixelRatio()

        theme_name = Theme.safe_from_value(self.settings.current_theme, Theme.DARK).name
        lang_name = Language.safe_from_value(self.settings.current_language, Language.SPANISH).name

        lines = [
            f"=== {APP_NAME} Diagnostics ===",
            f"Version: {APP_VERSION} ({APP_RELEASE_DATE})",
            f"Python: {sys.version.split()[0]} (frozen={getattr(sys, 'frozen', False)})",
            f"OS: {platform.platform()}",
            f"DPI Scale: {dpi_scale:.2f}x",
            f"Theme / Language: {theme_name} / {lang_name}",
            f"Portable Mode: {is_portable_mode()}",
            f"Data Dir: {get_data_dir()}",
            f"Scheduled Events: {len(self.schedule_manager.get_events())}",
        ]

        log_file = get_logs_dir() / "powersloth.log"
        lines.append("")
        lines.append(f"--- Last 25 lines of {log_file.name} ---")
        if log_file.exists():
            try:
                content = log_file.read_text(encoding="utf-8", errors="replace").splitlines()
                lines.extend(content[-25:] if content else ["(empty)"])
            except OSError as exc:
                lines.append(f"(error reading log: {exc})")
        else:
            lines.append("(log file not found)")

        return "\n".join(lines)

    def _on_about_clicked(self) -> None:
        self.view.show_about_dialog(diagnostics_provider=self._build_diagnostics_text)

    def _on_schedule_clicked(self) -> None:
        updated = self.view.show_schedule_dialog(
            self.schedule_manager.get_events(),
            conflict_checker=self.schedule_manager.find_conflicts,
        )
        if updated is not None:
            self.schedule_manager.replace_events(updated)

    def _on_history_clicked(self) -> None:
        self.view.show_history_dialog(
            self.schedule_manager.get_history(500),
            on_clear=self.schedule_manager.clear_history,
            on_export_csv=lambda p: self.schedule_manager.export_history_csv(Path(p)),
            on_export_json=lambda p: self.schedule_manager.export_history_json(Path(p)),
        )

    def _on_compact_mode_changed(self, enabled: bool) -> None:
        if self._is_loading:
            return
        self.view.set_compact_mode(bool(enabled))
        self.settings.compact_mode = bool(enabled)
        self._schedule_save()

    # ===== AJUSTES DINÁMICOS DE TIEMPO (+5m / -5m / +15m) =====

    def _adjust_time_delta(self, delta_seconds: int) -> None:
        """Aplica un ajuste de tiempo respetando el modo activo y los límites válidos."""
        active_or_selected = (
            self._active_mode
            if (self.is_running and self._active_mode is not None)
            else self.view.get_selected_mode()
        )

        # Ignorar ajustes de tiempo en modo Monitor de Actividad.
        if active_or_selected == ScheduleMode.MONITOR_ACTIVITY:
            return

        if self.is_running:
            if delta_seconds < 0 and self.remaining_seconds <= abs(delta_seconds):
                return

            new_remaining = max(1, min(self.remaining_seconds + delta_seconds, _MAX_COUNTDOWN_SECONDS))
            actual_delta = new_remaining - self.remaining_seconds
            if actual_delta == 0:
                return

            self.remaining_seconds = new_remaining
            if actual_delta > 0:
                self.total_seconds = max(self.remaining_seconds, self.total_seconds + actual_delta)
            else:
                self.total_seconds = max(self.remaining_seconds, self.total_seconds + actual_delta)

            if self._target_monotonic is not None:
                self._target_monotonic += actual_delta
            if self._target_wallclock is not None:
                self._target_wallclock += timedelta(seconds=actual_delta)

            if self.remaining_seconds > 60:
                self._minute_warning_sent = False

            self._update_countdown_display()
            return

        if active_or_selected == ScheduleMode.COUNTDOWN:
            h, m, s = self.view.get_countdown_time()
            current_total = h * 3600 + m * 60 + s
            new_total = max(0, min(current_total + delta_seconds, _MAX_COUNTDOWN_SECONDS))
            self._update_spinboxes_from_seconds(new_total)
            self._update_end_time_preview()
            self.view.refresh_status_from_inputs()
            self._update_and_save_settings()
        elif active_or_selected == ScheduleMode.SPECIFIC_TIME:
            current_qtime = self.view.get_specific_time()
            shifted = current_qtime.addSecs(delta_seconds)
            self.view.set_specific_time(shifted.toString("HH:mm:ss"))
            self._update_end_time_preview()
            self.view.refresh_status_from_inputs()
            self._update_and_save_settings()

    def _on_add_time_clicked(self) -> None:
        self._adjust_time_delta(5 * 60)

    def _on_sub_time_clicked(self) -> None:
        self._adjust_time_delta(-5 * 60)

    def _on_tray_add_15m_clicked(self) -> None:
        self._adjust_time_delta(15 * 60)

    def _update_spinboxes_from_seconds(self, total_seconds: int) -> None:
        clamped = max(0, min(int(total_seconds), _MAX_COUNTDOWN_SECONDS))
        hours = clamped // 3600
        minutes = (clamped % 3600) // 60
        seconds = clamped % 60
        self.view.set_countdown_time(hours, minutes, seconds)

    # ===== EVENTOS PROGRAMADOS =====

    def _on_scheduled_event_triggered(self, event) -> None:
        """Ejecuta un evento del calendario sin mutar la configuración de la vista."""
        action = PowerAction.safe_from_value(event.action_type, PowerAction.SHUTDOWN)
        action_name = event.get_action_name(LocalizationManager.get)
        title = LocalizationManager.get("trigger_scheduled")
        display_name = event.name or action_name
        msg = f"{display_name} ({action_name})"

        logger.info("Evento programado disparado: id=%s, nombre=%s, acción=%s", event.id, display_name, action.name)
        self.view.show_notification(title, msg)

        self._execute_final_action(
            action=action,
            force_close=bool(event.force_close),
            trigger_mode="scheduled",
            scheduled_event_id=event.id,
            reason=display_name,
        )
