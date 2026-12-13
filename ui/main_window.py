# -*- coding: utf-8 -*-
"""
Ventana principal de la aplicación (patrón MVP estricto).
Contiene controles de UI, iconos vectoriales QPainter (cero emojis),
atajos de teclado, bandeja inteligente permanente y hooks Win32 nativos.
"""

from ctypes import wintypes
import os
import re
import sys
from typing import Callable, Dict, List, Optional

from PyQt6.QtCore import (
    QEasingCurve,
    QLocale,
    QPropertyAnimation,
    QSignalBlocker,
    QSize,
    Qt,
    QTime,
    pyqtSignal,
)
from PyQt6.QtGui import QAction, QActionGroup, QFont, QIcon, QKeySequence, QShortcut
from PyQt6.QtWidgets import (
    QApplication,
    QButtonGroup,
    QCheckBox,
    QComboBox,
    QDialog,
    QFileDialog,
    QGridLayout,
    QGroupBox,
    QHBoxLayout,
    QLabel,
    QMainWindow,
    QMenu,
    QMessageBox,
    QProgressBar,
    QPushButton,
    QRadioButton,
    QStyle,
    QSystemTrayIcon,
    QTimeEdit,
    QVBoxLayout,
    QWidget,
)

from managers.localization_manager import LocalizationManager
from managers.theme_manager import ColorPalette, ThemeManager
from models.enums import Language, PowerAction, ScheduleMode, Theme
from models.history_entry import HistoryEntry
from models.process_item import ProcessItem
from models.scheduled_event import ScheduledEvent
from models.version import APP_NAME
from ui.display_helper import DisplayHelper
from ui.validated_spinbox import ValidatedSpinBox


_TIME_RE = re.compile(r"(\d{2}:\d{2}:\d{2})")
_FORCE_CLOSE_ACTIONS = {
    PowerAction.SHUTDOWN,
    PowerAction.RESTART,
    PowerAction.RESTART_UEFI,
}
_IDLE_TIMEOUT_OPTIONS = (30, 40, 60, 120)
_PRESET_OPTIONS = (
    ("15m", 15 * 60),
    ("30m", 30 * 60),
    ("1h", 60 * 60),
    ("2h", 120 * 60),
)

# Constantes Win32 para nativeEvent
_WM_POWERBROADCAST = 0x0218
_PBT_APMRESUMESUSPEND = 0x0007
_PBT_APMRESUMEAUTOMATIC = 0x0012


class MainWindow(QMainWindow):
    """
    Vista principal de la aplicación (patrón MVP).

    Responsabilidades:
    - Renderizar la interfaz de usuario sin lógica de negocio ni acceso a servicios
    - Capturar eventos del usuario y emitir señales al Presentador
    - Exponer getters/setters seguros con QSignalBlocker y helpers modales limpios
    """

    # ===== SIGNALS (Eventos para el Presenter) =====

    # Ciclo de vida y eventos OS
    form_loaded = pyqtSignal()
    form_closing = pyqtSignal()
    window_state_changed = pyqtSignal(object)   # Qt.WindowState
    system_resumed = pyqtSignal()               # WM_POWERBROADCAST resume

    # Acciones principales
    start_clicked = pyqtSignal()
    stop_clicked = pyqtSignal()
    pause_monitor_clicked = pyqtSignal()
    abort_shutdown_clicked = pyqtSignal()
    preset_selected = pyqtSignal(int)           # Duración en segundos

    # Cambios de configuración
    mode_changed = pyqtSignal(object)           # ScheduleMode
    action_changed = pyqtSignal(object)         # PowerAction
    force_close_changed = pyqtSignal(bool)
    prevent_sleep_changed = pyqtSignal(bool)
    start_with_windows_changed = pyqtSignal(bool)
    always_on_top_changed = pyqtSignal(bool)
    time_format_changed = pyqtSignal(bool)      # True = 24h, False = 12h
    idle_timeout_changed = pyqtSignal(int)      # Segundos confirmación inactividad
    custom_download_folder_changed = pyqtSignal(str)
    theme_changed = pyqtSignal(object)          # Theme
    language_changed = pyqtSignal(object)       # Language
    specific_time_changed = pyqtSignal(object)  # QTime o None

    # Acciones de Modo Compacto
    compact_mode_changed = pyqtSignal(bool)
    add_time_clicked = pyqtSignal()
    sub_time_clicked = pyqtSignal()

    # Monitor de procesos
    refresh_processes_clicked = pyqtSignal()
    monitor_mode_changed = pyqtSignal(bool)     # True = exit, False = network idle

    # System tray
    tray_icon_clicked = pyqtSignal()
    tray_icon_double_clicked = pyqtSignal()
    show_from_tray_clicked = pyqtSignal()
    tray_add_15m_clicked = pyqtSignal()
    exit_from_tray_clicked = pyqtSignal()

    # Diálogos y actualizaciones
    schedule_clicked = pyqtSignal()
    history_clicked = pyqtSignal()
    check_updates_clicked = pyqtSignal()
    about_clicked = pyqtSignal()

    @staticmethod
    def get_resource_path(relative_path: str) -> str:
        """Obtiene la ruta absoluta al recurso, funciona para dev y PyInstaller."""
        try:
            base_path = sys._MEIPASS
        except AttributeError:
            base_path = os.path.abspath(os.path.join(os.path.dirname(__file__), ".."))
        return os.path.join(base_path, relative_path)

    def __init__(self):
        super().__init__()
        self._loaded = False
        self._in_initial_load = False
        self._is_running = False
        self._is_monitor_paused = False
        self._is_compact = False
        self._current_palette: ColorPalette = ThemeManager.DARK_THEME
        self._use_24h_format: bool = self._detect_system_24h_format()
        self._wake_message_id: int = 0
        self._fade_anim: Optional[QPropertyAnimation] = None
        self._pending_compact_callback: Optional[Callable[[], None]] = None
        self._last_monitor_mini_text: str = ""

        self._theme_actions: Dict[Theme, QAction] = {}
        self._lang_actions: Dict[Language, QAction] = {}
        self._idle_timeout_actions: Dict[int, QAction] = {}
        self._preset_buttons: List[QPushButton] = []

        self._setup_ui()
        self._setup_menu()
        self._setup_tray_icon()
        self._setup_shortcuts()
        self._connect_signals()
        self._refresh_vector_icons()
        self._update_panel_visibility()
        self._sync_mini_mode_widgets()

    @staticmethod
    def _detect_system_24h_format() -> bool:
        """Detecta si el formato horario del sistema operativo es 24 horas."""
        fmt = QLocale.system().timeFormat(QLocale.FormatType.ShortFormat)
        return "AP" not in fmt.upper() and "A" not in fmt

    # ===== SETUP DE LA UI =====

    def _setup_ui(self):
        """Configura todos los widgets de la interfaz sin recorte en los 4 idiomas."""
        self.setWindowTitle(LocalizationManager.get("main_title"))
        self._scale_factor = DisplayHelper.get_scale_factor()

        # Ancho mínimo holgado (440px) que permite redimensionar suavemente sin recortes
        self.setMinimumWidth(DisplayHelper.scale_value(440))
        self._set_window_icon()

        central_widget = QWidget()
        self.setCentralWidget(central_widget)
        self._main_layout = QVBoxLayout(central_widget)
        self._main_layout.setContentsMargins(0, 0, 0, 0)
        self._main_layout.setSpacing(0)

        # --- CONTAINER ESTÁNDAR ---
        self.standard_container = QWidget()
        self._standard_layout = QVBoxLayout(self.standard_container)
        self._standard_layout.setSpacing(DisplayHelper.get_spacing(8))
        self._standard_layout.setContentsMargins(
            DisplayHelper.get_padding(12),
            DisplayHelper.get_padding(8),
            DisplayHelper.get_padding(12),
            DisplayHelper.get_padding(12),
        )
        self._main_layout.addWidget(self.standard_container)
        self._setup_standard_ui(self._standard_layout)

        # --- CONTAINER COMPACTO (Mini Controller) ---
        self.compact_container = QWidget()
        self.compact_container.setVisible(False)
        self._compact_layout = QVBoxLayout(self.compact_container)
        self._compact_layout.setContentsMargins(
            DisplayHelper.get_padding(6),
            DisplayHelper.get_padding(4),
            DisplayHelper.get_padding(6),
            DisplayHelper.get_padding(4),
        )
        self._compact_layout.setSpacing(3)
        self._main_layout.addWidget(self.compact_container)
        self._setup_compact_ui(self._compact_layout)

    def _setup_standard_ui(self, main_layout: QVBoxLayout):
        """Configura la interfaz estándar completa."""

        # ========== GRUPO: CONDICIÓN DE DISPARO ==========
        self.group_trigger = QGroupBox(LocalizationManager.get("trigger_condition_label"))
        trigger_layout = QHBoxLayout()
        trigger_layout.setContentsMargins(6, 4, 6, 4)
        trigger_layout.setSpacing(DisplayHelper.get_spacing(8))

        self.radio_countdown = QRadioButton(LocalizationManager.get("mode_countdown"))
        self.radio_countdown.setToolTip(LocalizationManager.get("tooltip_mode_countdown"))
        self.radio_specific_time = QRadioButton(LocalizationManager.get("mode_specific_time"))
        self.radio_specific_time.setToolTip(LocalizationManager.get("tooltip_mode_specific_time"))
        self.radio_monitor = QRadioButton(LocalizationManager.get("mode_monitor_activity"))
        self.radio_monitor.setToolTip(LocalizationManager.get("tooltip_mode_monitor"))
        self.radio_countdown.setChecked(True)

        self.mode_group = QButtonGroup(self)
        self.mode_group.addButton(self.radio_countdown, ScheduleMode.COUNTDOWN.value)
        self.mode_group.addButton(self.radio_specific_time, ScheduleMode.SPECIFIC_TIME.value)
        self.mode_group.addButton(self.radio_monitor, ScheduleMode.MONITOR_ACTIVITY.value)

        trigger_layout.addWidget(self.radio_countdown)
        trigger_layout.addWidget(self.radio_specific_time)
        trigger_layout.addWidget(self.radio_monitor)
        trigger_layout.addStretch()
        self.group_trigger.setLayout(trigger_layout)
        main_layout.addWidget(self.group_trigger)

        # ========== PANEL: COUNTDOWN + PRESETS RÁPIDOS ==========
        self.panel_countdown = QWidget()
        countdown_outer = QVBoxLayout(self.panel_countdown)
        countdown_outer.setContentsMargins(0, 0, 0, 0)
        countdown_outer.setSpacing(DisplayHelper.get_spacing(6))

        countdown_grid = QGridLayout()
        countdown_grid.setContentsMargins(0, 0, 0, 0)
        countdown_grid.setSpacing(DisplayHelper.get_spacing(6))

        self.lbl_hours = QLabel(LocalizationManager.get("hours"))
        self.lbl_minutes = QLabel(LocalizationManager.get("minutes"))
        self.lbl_seconds = QLabel(LocalizationManager.get("seconds"))

        spinbox_width = DisplayHelper.scale_value(62)

        self.spin_hours = ValidatedSpinBox()
        self.spin_hours.setRange(0, 23)
        self.spin_hours.setValue(0)
        self.spin_hours.setFixedWidth(spinbox_width)
        self.spin_hours.setAlignment(Qt.AlignmentFlag.AlignCenter)

        self.spin_minutes = ValidatedSpinBox()
        self.spin_minutes.setRange(0, 59)
        self.spin_minutes.setValue(30)
        self.spin_minutes.setFixedWidth(spinbox_width)
        self.spin_minutes.setAlignment(Qt.AlignmentFlag.AlignCenter)

        self.spin_seconds = ValidatedSpinBox()
        self.spin_seconds.setRange(0, 59)
        self.spin_seconds.setValue(0)
        self.spin_seconds.setFixedWidth(spinbox_width)
        self.spin_seconds.setAlignment(Qt.AlignmentFlag.AlignCenter)

        countdown_grid.addWidget(self.lbl_hours, 0, 0)
        countdown_grid.addWidget(self.spin_hours, 0, 1)
        countdown_grid.addWidget(self.lbl_minutes, 0, 2)
        countdown_grid.addWidget(self.spin_minutes, 0, 3)
        countdown_grid.addWidget(self.lbl_seconds, 0, 4)
        countdown_grid.addWidget(self.spin_seconds, 0, 5)
        countdown_grid.setColumnStretch(6, 1)
        countdown_outer.addLayout(countdown_grid)

        # Fila de presets rápidos (15m, 30m, 1h, 2h)
        presets_layout = QHBoxLayout()
        presets_layout.setContentsMargins(0, 0, 0, 0)
        presets_layout.setSpacing(DisplayHelper.get_spacing(6))
        self._preset_buttons = []
        for label, secs in _PRESET_OPTIONS:
            btn = QPushButton(label)
            btn.setObjectName("presetBtn")
            btn.setCursor(Qt.CursorShape.PointingHandCursor)
            btn.clicked.connect(lambda _checked=False, s=secs: self._on_preset_clicked(s))
            presets_layout.addWidget(btn)
            self._preset_buttons.append(btn)
        presets_layout.addStretch()
        countdown_outer.addLayout(presets_layout)

        main_layout.addWidget(self.panel_countdown)

        # ========== PANEL: HORA ESPECÍFICA ==========
        self.panel_specific_time = QWidget()
        specific_time_layout = QHBoxLayout(self.panel_specific_time)
        specific_time_layout.setContentsMargins(0, 0, 0, 0)
        specific_time_layout.setSpacing(DisplayHelper.get_spacing(8))

        self.lbl_time_icon = QLabel()
        self.lbl_time_icon.setFixedSize(22, 22)
        self.lbl_time_icon.setAlignment(Qt.AlignmentFlag.AlignCenter)

        self.time_picker = QTimeEdit()
        self.time_picker.setDisplayFormat("HH:mm:ss" if self._use_24h_format else "hh:mm:ss AP")
        self.time_picker.setTime(QTime(12, 0, 0))
        self.time_picker.setMinimumWidth(DisplayHelper.scale_value(170))

        specific_time_layout.addWidget(self.lbl_time_icon)
        specific_time_layout.addWidget(self.time_picker)
        specific_time_layout.addStretch()

        main_layout.addWidget(self.panel_specific_time)

        # ========== PANEL: MONITOR DE PROCESOS ==========
        self.panel_monitor = QWidget()
        monitor_layout = QVBoxLayout(self.panel_monitor)
        monitor_layout.setContentsMargins(0, 0, 0, 0)
        monitor_layout.setSpacing(DisplayHelper.get_spacing(6))

        process_layout = QHBoxLayout()
        process_layout.setSpacing(DisplayHelper.get_spacing(6))
        self.lbl_process = QLabel(LocalizationManager.get("process_label"))
        self.cmb_processes = QComboBox()
        self.cmb_processes.setMinimumWidth(DisplayHelper.scale_value(210))
        self.cmb_processes.setToolTip(LocalizationManager.get("tooltip_process"))

        self.btn_refresh_processes = QPushButton()
        self.btn_refresh_processes.setFixedSize(
            DisplayHelper.scale_value(34),
            DisplayHelper.scale_value(30),
        )
        self.btn_refresh_processes.setIconSize(QSize(15, 15))
        self.btn_refresh_processes.setToolTip(LocalizationManager.get("tooltip_refresh"))

        process_layout.addWidget(self.lbl_process)
        process_layout.addWidget(self.cmb_processes, 1)
        process_layout.addWidget(self.btn_refresh_processes)
        monitor_layout.addLayout(process_layout)

        # Condición de monitoreo (altura flexible sin recorte HiDPI)
        self.condition_container = QWidget()
        self.condition_container.setObjectName("conditionContainer")
        condition_layout = QVBoxLayout(self.condition_container)
        condition_layout.setContentsMargins(10, 6, 10, 6)
        condition_layout.setSpacing(4)

        self.lbl_condition = QLabel(LocalizationManager.get("monitoring_condition"))

        radio_layout = QHBoxLayout()
        radio_layout.setSpacing(DisplayHelper.get_spacing(12))

        self.radio_on_exit = QRadioButton(LocalizationManager.get("condition_on_exit"))
        self.radio_on_exit.setToolTip(LocalizationManager.get("tooltip_condition_exit"))
        self.radio_on_exit.setChecked(True)

        self.radio_on_network_idle = QRadioButton(LocalizationManager.get("condition_on_idle"))
        self.radio_on_network_idle.setToolTip(LocalizationManager.get("tooltip_condition_idle"))

        self.monitor_mode_group = QButtonGroup(self)
        self.monitor_mode_group.addButton(self.radio_on_exit, 0)
        self.monitor_mode_group.addButton(self.radio_on_network_idle, 1)

        radio_layout.addWidget(self.radio_on_exit)
        radio_layout.addWidget(self.radio_on_network_idle)
        radio_layout.addStretch()

        condition_layout.addWidget(self.lbl_condition)
        condition_layout.addLayout(radio_layout)

        monitor_layout.addWidget(self.condition_container)
        main_layout.addWidget(self.panel_monitor)

        # ========== ACCIÓN (6 acciones con iconos vectoriales) ==========
        action_layout = QHBoxLayout()
        action_layout.setSpacing(DisplayHelper.get_spacing(8))
        self.lbl_action = QLabel(LocalizationManager.get("action"))
        self.lbl_action.setFont(QFont("Segoe UI", 10, QFont.Weight.Bold))

        self.cmb_action = QComboBox()
        self.cmb_action.setMinimumWidth(DisplayHelper.scale_value(220))
        self.cmb_action.setToolTip(LocalizationManager.get("tooltip_action"))
        for action in PowerAction:
            self.cmb_action.addItem(LocalizationManager.get(action.i18n_key()), action.value)

        action_layout.addWidget(self.lbl_action)
        action_layout.addWidget(self.cmb_action, 1)
        main_layout.addLayout(action_layout)

        # ========== OPCIONES ==========
        options_layout = QHBoxLayout()
        options_layout.setSpacing(DisplayHelper.get_spacing(10))

        self.chk_force_close = QCheckBox(LocalizationManager.get("force_close_apps"))
        self.chk_force_close.setToolTip(LocalizationManager.get("tooltip_force_close"))

        self.chk_prevent_sleep = QCheckBox(LocalizationManager.get("prevent_sleep_screen_off"))
        self.chk_prevent_sleep.setChecked(True)
        self.chk_prevent_sleep.setToolTip(LocalizationManager.get("tooltip_prevent_sleep"))

        options_layout.addWidget(self.chk_force_close)
        options_layout.addWidget(self.chk_prevent_sleep)
        options_layout.addStretch()
        main_layout.addLayout(options_layout)

        # ========== BARRA DE PROGRESO ==========
        self.progress_bar = QProgressBar()
        self.progress_bar.setMinimum(0)
        self.progress_bar.setMaximum(100)
        self.progress_bar.setValue(0)
        self.progress_bar.setTextVisible(True)
        self.progress_bar.setProperty("state", "normal")
        self.progress_bar.setFixedHeight(DisplayHelper.scale_value(20))
        main_layout.addWidget(self.progress_bar)

        # ========== ETIQUETAS DE ESTADO ==========
        self.lbl_status = QLabel(LocalizationManager.get("status_default"))
        self.lbl_status.setAlignment(Qt.AlignmentFlag.AlignCenter)
        self.lbl_status.setWordWrap(True)
        self.lbl_status.setFont(QFont("Segoe UI", 10))
        main_layout.addWidget(self.lbl_status)

        self.lbl_end_time = QLabel("")
        self.lbl_end_time.setAlignment(Qt.AlignmentFlag.AlignCenter)
        self.lbl_end_time.setObjectName("dialogDescription")
        main_layout.addWidget(self.lbl_end_time)

        # ========== BOTONES DE ACCIÓN ==========
        buttons_layout = QHBoxLayout()
        buttons_layout.setSpacing(DisplayHelper.get_spacing(8))

        self.btn_start = QPushButton(LocalizationManager.get("start"))
        self.btn_start.setObjectName("btnStart")
        self.btn_start.setMinimumHeight(DisplayHelper.scale_value(36))
        self.btn_start.setIconSize(QSize(14, 14))
        self.btn_start.setFont(QFont("Segoe UI", 10, QFont.Weight.Bold))

        self.btn_pause_monitor = QPushButton(LocalizationManager.get("btn_pause"))
        self.btn_pause_monitor.setMinimumHeight(DisplayHelper.scale_value(36))
        self.btn_pause_monitor.setIconSize(QSize(14, 14))
        self.btn_pause_monitor.setVisible(False)

        self.btn_stop = QPushButton(LocalizationManager.get("stop"))
        self.btn_stop.setMinimumHeight(DisplayHelper.scale_value(36))
        self.btn_stop.setIconSize(QSize(14, 14))
        self.btn_stop.setEnabled(False)
        self.btn_stop.setFont(QFont("Segoe UI", 10))

        buttons_layout.addWidget(self.btn_start, 1)
        buttons_layout.addWidget(self.btn_pause_monitor)
        buttons_layout.addWidget(self.btn_stop, 1)
        main_layout.addLayout(buttons_layout)

    def _setup_compact_ui(self, main_layout: QVBoxLayout):
        """Configura la interfaz minimalista (Mini Controller) sin emojis."""
        mini_widget = QWidget()
        mini_widget.setObjectName("miniController")
        mini_layout = QHBoxLayout(mini_widget)
        mini_layout.setContentsMargins(10, 6, 10, 6)
        mini_layout.setSpacing(8)

        # 1. Botón Expandir (icono vectorial)
        self.btn_expand_mini = QPushButton()
        self.btn_expand_mini.setObjectName("btnExpandMini")
        self.btn_expand_mini.setFixedSize(DisplayHelper.scale_value(26), DisplayHelper.scale_value(26))
        self.btn_expand_mini.setIconSize(QSize(15, 15))
        self.btn_expand_mini.setCursor(Qt.CursorShape.PointingHandCursor)
        self.btn_expand_mini.setToolTip(LocalizationManager.get("tooltip_expand_mini"))

        # 2a. Contenedor Timer Mini (Countdown / Specific Time)
        self.mini_timer_container = QWidget()
        time_layout = QHBoxLayout(self.mini_timer_container)
        time_layout.setContentsMargins(0, 0, 0, 0)
        time_layout.setSpacing(4)

        self.btn_sub_time_mini = QPushButton("-")
        self.btn_sub_time_mini.setObjectName("btnTimeAdjustMini")
        self.btn_sub_time_mini.setFixedSize(DisplayHelper.scale_value(22), DisplayHelper.scale_value(22))
        self.btn_sub_time_mini.setToolTip(LocalizationManager.get("tooltip_sub_time"))

        self.lbl_timer_mini = QLabel("00:30:00")
        self.lbl_timer_mini.setObjectName("timerMini")
        self.lbl_timer_mini.setFont(QFont("Consolas", 16, QFont.Weight.Bold))
        self.lbl_timer_mini.setAlignment(Qt.AlignmentFlag.AlignCenter)

        self.btn_add_time_mini = QPushButton("+")
        self.btn_add_time_mini.setObjectName("btnTimeAdjustMini")
        self.btn_add_time_mini.setFixedSize(DisplayHelper.scale_value(22), DisplayHelper.scale_value(22))
        self.btn_add_time_mini.setToolTip(LocalizationManager.get("tooltip_add_time"))

        time_layout.addWidget(self.btn_sub_time_mini)
        time_layout.addWidget(self.lbl_timer_mini)
        time_layout.addWidget(self.btn_add_time_mini)

        # 2b. Contenedor Monitor Mini (visible solo en MONITOR_ACTIVITY)
        self.mini_monitor_container = QWidget()
        self.mini_monitor_container.setVisible(False)
        mon_mini_layout = QHBoxLayout(self.mini_monitor_container)
        mon_mini_layout.setContentsMargins(0, 0, 0, 0)
        mon_mini_layout.setSpacing(6)

        self.lbl_monitor_icon_mini = QLabel()
        self.lbl_monitor_icon_mini.setFixedSize(18, 18)
        self.lbl_monitor_icon_mini.setAlignment(Qt.AlignmentFlag.AlignCenter)

        self.lbl_monitor_mini = QLabel(LocalizationManager.get("tray_idle"))
        self.lbl_monitor_mini.setObjectName("lblMonitorMini")
        self.lbl_monitor_mini.setAlignment(Qt.AlignmentFlag.AlignLeft | Qt.AlignmentFlag.AlignVCenter)
        self.lbl_monitor_mini.setMaximumWidth(175)

        mon_mini_layout.addWidget(self.lbl_monitor_icon_mini)
        mon_mini_layout.addWidget(self.lbl_monitor_mini, 1)

        # 3. Icono vectorial de acción Mini
        self.lbl_action_mini = QLabel()
        self.lbl_action_mini.setObjectName("actionIconMini")
        self.lbl_action_mini.setFixedSize(22, 22)
        self.lbl_action_mini.setAlignment(Qt.AlignmentFlag.AlignCenter)

        # 4. Botón Start/Stop Mini (circular, icono vectorial)
        self.btn_start_stop_mini = QPushButton()
        self.btn_start_stop_mini.setObjectName("btnStartStopMini")
        self.btn_start_stop_mini.setFixedSize(DisplayHelper.scale_value(36), DisplayHelper.scale_value(36))
        self.btn_start_stop_mini.setIconSize(QSize(15, 15))
        self.btn_start_stop_mini.setCursor(Qt.CursorShape.PointingHandCursor)
        self.btn_start_stop_mini.setToolTip(LocalizationManager.get("start"))

        mini_layout.addWidget(self.btn_expand_mini)
        mini_layout.addStretch()
        mini_layout.addWidget(self.mini_timer_container)
        mini_layout.addWidget(self.mini_monitor_container)
        mini_layout.addStretch()
        mini_layout.addWidget(self.lbl_action_mini)
        mini_layout.addWidget(self.btn_start_stop_mini)

        main_layout.addWidget(mini_widget)

        # 5. Barra de progreso delgada al fondo
        self.mini_progress_bar = QProgressBar()
        self.mini_progress_bar.setObjectName("miniProgressBar")
        self.mini_progress_bar.setProperty("state", "normal")
        self.mini_progress_bar.setFixedHeight(3)
        self.mini_progress_bar.setTextVisible(False)
        self.mini_progress_bar.setRange(0, 100)
        self.mini_progress_bar.setValue(0)
        main_layout.addWidget(self.mini_progress_bar)

    def _setup_menu(self):
        """Configura la barra de menú sin emojis ni Watchdog."""
        menubar = self.menuBar()

        # ========== MENÚ FILE ==========
        self.menu_file = menubar.addMenu(LocalizationManager.get("menu_file"))

        self.action_start = QAction(LocalizationManager.get("menu_start"), self)
        self.action_start.setShortcut(QKeySequence("Ctrl+Return"))
        self.action_stop = QAction(LocalizationManager.get("menu_stop"), self)
        self.action_stop.setEnabled(False)
        self.action_abort_shutdown = QAction(LocalizationManager.get("menu_abort_shutdown"), self)

        self.action_schedule = QAction(LocalizationManager.get("menu_schedule"), self)
        self.action_schedule.setShortcut(QKeySequence("Ctrl+K"))
        self.action_history = QAction(LocalizationManager.get("menu_history"), self)
        self.action_history.setShortcut(QKeySequence("Ctrl+H"))
        self.action_compact_mode = QAction(LocalizationManager.get("menu_compact"), self)
        self.action_compact_mode.setShortcut(QKeySequence("Ctrl+M"))
        self.action_compact_mode.setCheckable(True)
        self.action_exit = QAction(LocalizationManager.get("menu_exit"), self)

        self.menu_file.addAction(self.action_start)
        self.menu_file.addAction(self.action_stop)
        self.menu_file.addAction(self.action_abort_shutdown)
        self.menu_file.addSeparator()
        self.menu_file.addAction(self.action_schedule)
        self.menu_file.addAction(self.action_history)
        self.menu_file.addSeparator()
        self.menu_file.addAction(self.action_compact_mode)
        self.menu_file.addSeparator()
        self.menu_file.addAction(self.action_exit)

        # ========== MENÚ SETTINGS ==========
        self.menu_settings = menubar.addMenu(LocalizationManager.get("menu_settings"))

        self.action_start_with_windows = QAction(LocalizationManager.get("menu_start_with_windows"), self)
        self.action_start_with_windows.setCheckable(True)

        self.action_always_on_top = QAction(LocalizationManager.get("menu_always_on_top"), self)
        self.action_always_on_top.setShortcut(QKeySequence("Ctrl+T"))
        self.action_always_on_top.setCheckable(True)

        self.action_time_format_24h = QAction(LocalizationManager.get("menu_time_format_24h"), self)
        self.action_time_format_24h.setCheckable(True)
        self.action_time_format_24h.setChecked(self._use_24h_format)

        self.menu_settings.addAction(self.action_start_with_windows)
        self.menu_settings.addAction(self.action_always_on_top)
        self.menu_settings.addAction(self.action_time_format_24h)
        self.menu_settings.addSeparator()

        # Submenú Monitor de Actividad
        self.menu_monitor_settings = self.menu_settings.addMenu(
            LocalizationManager.get("menu_monitor_settings")
        )
        self.menu_idle_timeout = self.menu_monitor_settings.addMenu(
            LocalizationManager.get("menu_idle_timeout")
        )
        self._idle_timeout_group = QActionGroup(self)
        self._idle_timeout_actions = {}
        for secs in _IDLE_TIMEOUT_OPTIONS:
            act = QAction(f"{secs}s", self)
            act.setCheckable(True)
            if secs == 40:
                act.setChecked(True)
            self._idle_timeout_group.addAction(act)
            self.menu_idle_timeout.addAction(act)
            self._idle_timeout_actions[secs] = act

        self.menu_monitor_settings.addSeparator()
        self.action_custom_download_folder = QAction(
            LocalizationManager.get("menu_custom_download_folder"), self
        )
        self.action_clear_download_folder = QAction(
            LocalizationManager.get("menu_clear_download_folder"), self
        )
        self.menu_monitor_settings.addAction(self.action_custom_download_folder)
        self.menu_monitor_settings.addAction(self.action_clear_download_folder)
        self.menu_settings.addSeparator()

        # Submenú Theme (mapa completo incluyendo HIGH_CONTRAST)
        self.menu_theme = self.menu_settings.addMenu(LocalizationManager.get("menu_theme"))
        self._theme_group = QActionGroup(self)

        self.action_theme_light = QAction(LocalizationManager.get("menu_light"), self)
        self.action_theme_dark = QAction(LocalizationManager.get("menu_dark"), self)
        self.action_theme_nordic = QAction(LocalizationManager.get("theme_nordic"), self)
        self.action_theme_dracula = QAction(LocalizationManager.get("theme_dracula"), self)
        self.action_theme_blood = QAction(LocalizationManager.get("theme_blood"), self)
        self.action_theme_high_contrast = QAction(LocalizationManager.get("menu_high_contrast"), self)

        self._theme_actions = {
            Theme.LIGHT: self.action_theme_light,
            Theme.DARK: self.action_theme_dark,
            Theme.NORDIC: self.action_theme_nordic,
            Theme.DRACULA: self.action_theme_dracula,
            Theme.BLOOD: self.action_theme_blood,
            Theme.HIGH_CONTRAST: self.action_theme_high_contrast,
        }
        for theme_enum, act in self._theme_actions.items():
            act.setCheckable(True)
            self._theme_group.addAction(act)
            self.menu_theme.addAction(act)
        self.action_theme_dark.setChecked(True)

        # Submenú Language
        self.menu_language = self.menu_settings.addMenu(LocalizationManager.get("menu_language"))
        self._lang_group = QActionGroup(self)

        self.action_lang_english = QAction(LocalizationManager.get("menu_english"), self)
        self.action_lang_spanish = QAction(LocalizationManager.get("menu_spanish"), self)
        self.action_lang_portuguese = QAction(LocalizationManager.get("menu_portuguese"), self)
        self.action_lang_french = QAction(LocalizationManager.get("menu_french"), self)

        self._lang_actions = {
            Language.ENGLISH: self.action_lang_english,
            Language.SPANISH: self.action_lang_spanish,
            Language.PORTUGUESE: self.action_lang_portuguese,
            Language.FRENCH: self.action_lang_french,
        }
        for lang_enum, act in self._lang_actions.items():
            act.setCheckable(True)
            self._lang_group.addAction(act)
            self.menu_language.addAction(act)
        self.action_lang_spanish.setChecked(True)

        # ========== MENÚ HELP ==========
        self.menu_help = menubar.addMenu(LocalizationManager.get("menu_help"))
        self.action_check_updates = QAction(LocalizationManager.get("menu_check_updates"), self)
        self.action_about = QAction(LocalizationManager.get("menu_about"), self)

        self.menu_help.addAction(self.action_check_updates)
        self.menu_help.addSeparator()
        self.menu_help.addAction(self.action_about)

    def _setup_tray_icon(self):
        """Configura el icono permanente de bandeja y su menú contextual inteligente."""
        self.tray_icon = QSystemTrayIcon(self)
        if hasattr(self, "app_icon"):
            self.tray_icon.setIcon(self.app_icon)

        # parent=self garantiza herencia QSS y ciclo de vida ligado a MainWindow
        self.tray_menu = QMenu(self)

        self.tray_action_status = QAction(LocalizationManager.get("tray_idle"), self)
        self.tray_action_status.setEnabled(False)

        self.tray_action_add_15m = QAction(LocalizationManager.get("tray_add_15m"), self)
        self.tray_action_add_15m.setEnabled(False)

        self.tray_action_stop = QAction(LocalizationManager.get("tray_stop"), self)
        self.tray_action_stop.setEnabled(False)

        self.tray_action_compact = QAction(LocalizationManager.get("tray_compact"), self)
        self.tray_action_compact.setCheckable(True)

        self.tray_action_show = QAction(LocalizationManager.get("tray_show"), self)
        self.tray_action_exit = QAction(LocalizationManager.get("tray_exit"), self)

        self.tray_menu.addAction(self.tray_action_status)
        self.tray_menu.addSeparator()
        self.tray_menu.addAction(self.tray_action_add_15m)
        self.tray_menu.addAction(self.tray_action_stop)
        self.tray_menu.addAction(self.tray_action_compact)
        self.tray_menu.addSeparator()
        self.tray_menu.addAction(self.tray_action_show)
        self.tray_menu.addAction(self.tray_action_exit)

        self.tray_icon.setContextMenu(self.tray_menu)
        self.tray_icon.setToolTip(f"{APP_NAME} - {LocalizationManager.get('tray_idle')}")
        self.tray_icon.activated.connect(self._on_tray_activated)
        if QSystemTrayIcon.isSystemTrayAvailable():
            self.tray_icon.setVisible(True)

    def _setup_shortcuts(self):
        """Configura atajos de teclado locales (activos incluso en modo compacto)."""
        self._sc_start_enter = QShortcut(QKeySequence("Ctrl+Enter"), self)
        self._sc_start_enter.activated.connect(self._on_shortcut_start)

        self._sc_start_return = QShortcut(QKeySequence("Ctrl+Return"), self)
        self._sc_start_return.activated.connect(self._on_shortcut_start)

        self._sc_stop_esc = QShortcut(QKeySequence(Qt.Key.Key_Escape), self)
        self._sc_stop_esc.activated.connect(self._on_shortcut_esc)

        self._sc_refresh = QShortcut(QKeySequence(Qt.Key.Key_F5), self)
        self._sc_refresh.activated.connect(self._on_shortcut_refresh)

        self._sc_compact = QShortcut(QKeySequence("Ctrl+M"), self)
        self._sc_compact.activated.connect(
            lambda: self.action_compact_mode.setChecked(not self.action_compact_mode.isChecked())
        )

        self._sc_ontop = QShortcut(QKeySequence("Ctrl+T"), self)
        self._sc_ontop.activated.connect(
            lambda: self.action_always_on_top.setChecked(not self.action_always_on_top.isChecked())
        )

        self._sc_history = QShortcut(QKeySequence("Ctrl+H"), self)
        self._sc_history.activated.connect(self.history_clicked.emit)

        self._sc_schedule = QShortcut(QKeySequence("Ctrl+K"), self)
        self._sc_schedule.activated.connect(self.schedule_clicked.emit)

    def _connect_signals(self):
        """Conecta los eventos internos de la UI a las señales del Presentador."""
        # Botones principales
        self.btn_start.clicked.connect(self.start_clicked.emit)
        self.btn_stop.clicked.connect(self.stop_clicked.emit)
        self.btn_pause_monitor.clicked.connect(self.pause_monitor_clicked.emit)

        # Menú File
        self.action_start.triggered.connect(self.start_clicked.emit)
        self.action_stop.triggered.connect(self.stop_clicked.emit)
        self.action_abort_shutdown.triggered.connect(self.abort_shutdown_clicked.emit)
        self.action_schedule.triggered.connect(self.schedule_clicked.emit)
        self.action_history.triggered.connect(self.history_clicked.emit)
        self.action_compact_mode.toggled.connect(self._on_compact_action_toggled)
        self.action_exit.triggered.connect(self.close)

        # Radio buttons de modo
        self.radio_countdown.toggled.connect(
            lambda checked: self._on_mode_toggled(ScheduleMode.COUNTDOWN) if checked else None
        )
        self.radio_specific_time.toggled.connect(
            lambda checked: self._on_mode_toggled(ScheduleMode.SPECIFIC_TIME) if checked else None
        )
        self.radio_monitor.toggled.connect(
            lambda checked: self._on_mode_toggled(ScheduleMode.MONITOR_ACTIVITY) if checked else None
        )

        # Cambios de tiempo
        self.spin_hours.valueChanged.connect(lambda _: self.specific_time_changed.emit(None))
        self.spin_minutes.valueChanged.connect(lambda _: self.specific_time_changed.emit(None))
        self.spin_seconds.valueChanged.connect(lambda _: self.specific_time_changed.emit(None))
        self.time_picker.timeChanged.connect(self.specific_time_changed.emit)

        # Acción y opciones
        self.cmb_action.currentIndexChanged.connect(self._on_action_changed)
        self.chk_force_close.toggled.connect(self.force_close_changed.emit)
        self.chk_prevent_sleep.toggled.connect(self.prevent_sleep_changed.emit)

        # Mini Controller
        self.btn_start_stop_mini.clicked.connect(self._on_mini_btn_clicked)
        self.btn_expand_mini.clicked.connect(lambda: self.action_compact_mode.setChecked(False))
        self.btn_add_time_mini.clicked.connect(self.add_time_clicked.emit)
        self.btn_sub_time_mini.clicked.connect(self.sub_time_clicked.emit)

        # Monitor de procesos
        self.btn_refresh_processes.clicked.connect(self.refresh_processes_clicked.emit)
        self.radio_on_exit.toggled.connect(
            lambda checked: self.monitor_mode_changed.emit(True) if checked else None
        )
        self.radio_on_network_idle.toggled.connect(
            lambda checked: self.monitor_mode_changed.emit(False) if checked else None
        )

        # Menú Settings
        self.action_start_with_windows.toggled.connect(self.start_with_windows_changed.emit)
        self.action_always_on_top.toggled.connect(self._on_always_on_top_toggled)
        self.action_time_format_24h.toggled.connect(self._on_time_format_toggled)

        for secs, act in self._idle_timeout_actions.items():
            act.triggered.connect(lambda _checked=False, s=secs: self.idle_timeout_changed.emit(s))

        self.action_custom_download_folder.triggered.connect(self._on_select_download_folder)
        self.action_clear_download_folder.triggered.connect(
            lambda: self.custom_download_folder_changed.emit("")
        )

        for theme_enum, act in self._theme_actions.items():
            act.triggered.connect(lambda _checked=False, t=theme_enum: self._on_theme_selected(t))

        for lang_enum, act in self._lang_actions.items():
            act.triggered.connect(lambda _checked=False, lg=lang_enum: self._on_language_selected(lg))

        # Menú Help (MVP puro: solo señales)
        self.action_check_updates.triggered.connect(self.check_updates_clicked.emit)
        self.action_about.triggered.connect(self.about_clicked.emit)

        # Menú del Tray
        self.tray_action_add_15m.triggered.connect(self.tray_add_15m_clicked.emit)
        self.tray_action_stop.triggered.connect(self.stop_clicked.emit)
        self.tray_action_compact.toggled.connect(self._on_tray_compact_toggled)
        self.tray_action_show.triggered.connect(self.show_from_tray_clicked.emit)
        self.tray_action_exit.triggered.connect(self.exit_from_tray_clicked.emit)

    # ===== ICONOS VECTORIALES DINÁMICOS =====

    def _refresh_vector_icons(self):
        """Actualiza todos los iconos vectoriales al color del tema activo."""
        pal = self._current_palette
        fg = pal.text_primary
        on_accent = pal.text_on_accent
        accent = pal.accent_text

        # Botones principales
        self.btn_start.setIcon(ThemeManager.get_vector_icon("play", on_accent, 14))
        self.btn_stop.setIcon(ThemeManager.get_vector_icon("stop", fg, 14))
        pause_icon_name = "play" if self._is_monitor_paused else "pause"
        self.btn_pause_monitor.setIcon(ThemeManager.get_vector_icon(pause_icon_name, fg, 14))
        self.btn_refresh_processes.setIcon(ThemeManager.get_vector_icon("refresh", fg, 15))

        # Panel hora específica
        self.lbl_time_icon.setPixmap(ThemeManager.get_vector_icon("clock", accent, 20).pixmap(QSize(20, 20)))

        # Acciones del combo
        for idx, action in enumerate(PowerAction):
            if idx < self.cmb_action.count():
                self.cmb_action.setItemIcon(idx, ThemeManager.get_vector_icon(action.icon_name(), fg, 14))

        # Mini Controller
        self.btn_expand_mini.setIcon(ThemeManager.get_vector_icon("expand", pal.text_secondary, 15))
        self.lbl_monitor_icon_mini.setPixmap(
            ThemeManager.get_vector_icon("monitor", accent, 16).pixmap(QSize(16, 16))
        )
        mini_btn_icon = "stop" if self._is_running else "play"
        self.btn_start_stop_mini.setIcon(ThemeManager.get_vector_icon(mini_btn_icon, on_accent, 15))
        self._sync_mini_action_icon()

        # Menús y Tray
        self.action_start.setIcon(ThemeManager.get_vector_icon("play", fg, 14))
        self.action_stop.setIcon(ThemeManager.get_vector_icon("stop", fg, 14))
        self.action_abort_shutdown.setIcon(ThemeManager.get_vector_icon("abort", fg, 14))
        self.action_schedule.setIcon(ThemeManager.get_vector_icon("calendar", fg, 14))
        self.action_history.setIcon(ThemeManager.get_vector_icon("history", fg, 14))
        self.action_compact_mode.setIcon(ThemeManager.get_vector_icon("compact", fg, 14))
        self.action_theme_high_contrast.setIcon(ThemeManager.get_vector_icon("contrast", fg, 14))
        self.menu_monitor_settings.setIcon(ThemeManager.get_vector_icon("monitor", fg, 14))
        self.action_custom_download_folder.setIcon(ThemeManager.get_vector_icon("folder", fg, 14))
        self.action_check_updates.setIcon(ThemeManager.get_vector_icon("refresh", fg, 14))

        self.tray_action_stop.setIcon(ThemeManager.get_vector_icon("stop", fg, 14))
        self.tray_action_compact.setIcon(ThemeManager.get_vector_icon("compact", fg, 14))

    def _sync_mini_action_icon(self):
        """Sincroniza el icono vectorial y tooltip de acción en el Mini Controller."""
        action = self.get_selected_action()
        icon = ThemeManager.get_vector_icon(action.icon_name(), self._current_palette.text_primary, 18)
        self.lbl_action_mini.setPixmap(icon.pixmap(QSize(18, 18)))
        self.lbl_action_mini.setToolTip(LocalizationManager.get(action.i18n_key()))

    def _sync_mini_mode_widgets(self):
        """Alterna controles del Mini Controller según el modo seleccionado."""
        mode = self.get_selected_mode()
        is_monitor = mode == ScheduleMode.MONITOR_ACTIVITY
        is_countdown = mode == ScheduleMode.COUNTDOWN

        self.mini_timer_container.setVisible(not is_monitor)
        self.mini_monitor_container.setVisible(is_monitor)
        self.btn_add_time_mini.setVisible(is_countdown)
        self.btn_sub_time_mini.setVisible(is_countdown)
        self.btn_add_time_mini.setEnabled(is_countdown)
        self.btn_sub_time_mini.setEnabled(is_countdown)

        if is_monitor and not self._is_running:
            proc = self.get_selected_process()
            if proc is not None:
                name = proc.name if isinstance(proc, ProcessItem) else proc.get("name", "")
                self._set_monitor_mini_text(name or LocalizationManager.get("tray_idle"), self.lbl_status.text())
            else:
                self._set_monitor_mini_text(LocalizationManager.get("tray_idle"), self.lbl_status.text())
        elif mode == ScheduleMode.SPECIFIC_TIME and not self._is_running:
            fmt = "HH:mm:ss" if self._use_24h_format else "hh:mm:ss AP"
            self.lbl_timer_mini.setText(self.time_picker.time().toString(fmt))

    def _set_monitor_mini_text(self, compact_text: str, full_tooltip: str = ""):
        """Muestra texto abreviado en el pill de Monitor con tooltip completo."""
        self._last_monitor_mini_text = compact_text
        metrics = self.lbl_monitor_mini.fontMetrics()
        elided = metrics.elidedText(compact_text, Qt.TextElideMode.ElideRight, 170)
        self.lbl_monitor_mini.setText(elided)
        self.lbl_monitor_mini.setToolTip(full_tooltip or compact_text)

    # ===== HANDLERS INTERNOS =====

    def _on_shortcut_start(self):
        if not self._is_running:
            self.start_clicked.emit()

    def _on_shortcut_esc(self):
        if self._is_running:
            self.stop_clicked.emit()

    def _on_shortcut_refresh(self):
        if not self._is_running and self.get_selected_mode() == ScheduleMode.MONITOR_ACTIVITY:
            self.refresh_processes_clicked.emit()

    def _on_preset_clicked(self, seconds: int):
        if self._is_running:
            return
        h = seconds // 3600
        m = (seconds % 3600) // 60
        s = seconds % 60
        self.set_countdown_time(h, m, s)
        self.preset_selected.emit(seconds)
        self.specific_time_changed.emit(None)

    def _on_mini_btn_clicked(self):
        if self._is_running:
            self.stop_clicked.emit()
        else:
            self.start_clicked.emit()

    def _on_action_changed(self, idx: int):
        action = PowerAction.safe_from_value(idx, PowerAction.SHUTDOWN)
        self._update_panel_visibility()
        self._sync_mini_action_icon()
        self.action_changed.emit(action)

    def _on_mode_toggled(self, mode: ScheduleMode):
        self._update_panel_visibility()
        self._sync_mini_mode_widgets()
        self.mode_changed.emit(mode)

    def _on_compact_action_toggled(self, checked: bool):
        with QSignalBlocker(self.tray_action_compact):
            self.tray_action_compact.setChecked(checked)
        self.compact_mode_changed.emit(checked)

    def _on_tray_compact_toggled(self, checked: bool):
        self.action_compact_mode.setChecked(checked)

    def _on_time_format_toggled(self, use_24h: bool):
        self._use_24h_format = bool(use_24h)
        self.time_picker.setDisplayFormat("HH:mm:ss" if self._use_24h_format else "hh:mm:ss AP")
        self._sync_mini_mode_widgets()
        self.time_format_changed.emit(self._use_24h_format)

    def _on_select_download_folder(self):
        folder = QFileDialog.getExistingDirectory(
            self,
            LocalizationManager.get("menu_custom_download_folder"),
        )
        if folder:
            self.custom_download_folder_changed.emit(folder)

    def _update_panel_visibility(self):
        """Actualiza paneles visibles según modo y acción seleccionada."""
        self.panel_countdown.setVisible(self.radio_countdown.isChecked())
        self.panel_specific_time.setVisible(self.radio_specific_time.isChecked())
        self.panel_monitor.setVisible(self.radio_monitor.isChecked())

        is_timer_mode = self.radio_countdown.isChecked() or self.radio_specific_time.isChecked()
        self.progress_bar.setVisible(is_timer_mode)
        self.lbl_end_time.setVisible(is_timer_mode)

        # Force close solo visible para SHUTDOWN, RESTART y RESTART_UEFI
        action = self.get_selected_action()
        supports_force = action in _FORCE_CLOSE_ACTIONS
        self.chk_force_close.setVisible(supports_force)

        if not self._is_compact:
            self.adjustSize()

    def _on_always_on_top_toggled(self, checked: bool):
        self.setWindowFlag(Qt.WindowType.WindowStaysOnTopHint, checked)
        if self.isVisible():
            self.show()
        self.always_on_top_changed.emit(checked)

    def _on_theme_selected(self, theme: Theme):
        self.set_theme_checked(theme)
        self.theme_changed.emit(theme)

    def _on_language_selected(self, language: Language):
        self.set_language_checked(language)
        self.language_changed.emit(language)

    def _on_tray_activated(self, reason):
        """Clic simple o doble clic en bandeja alterna visibilidad / trae al frente."""
        if reason == QSystemTrayIcon.ActivationReason.DoubleClick:
            self.tray_icon_double_clicked.emit()
            self.tray_icon_clicked.emit()
        elif reason == QSystemTrayIcon.ActivationReason.Trigger:
            self.tray_icon_clicked.emit()

    def _set_window_icon(self):
        icon_path = self.get_resource_path("app_icon.ico")
        if os.path.exists(icon_path):
            self.app_icon = QIcon(icon_path)
        else:
            self.app_icon = self.style().standardIcon(QStyle.StandardPixmap.SP_ComputerIcon)
        self.setWindowIcon(self.app_icon)
        if hasattr(self, "tray_icon"):
            self.tray_icon.setIcon(self.app_icon)

    def get_app_icon(self) -> QIcon:
        return getattr(self, "app_icon", QIcon())

    # ===== HOOKS NATIVOS WIN32 & CICLO DE VIDA =====

    def set_wake_message_id(self, msg_id: int) -> None:
        """Registra el ID de mensaje Win32 de instancia única para traer al frente."""
        self._wake_message_id = int(msg_id or 0)

    def nativeEvent(self, eventType, message):
        """Intercepta WM_POWERBROADCAST (reanudación tras suspensión) y wake_message_id."""
        if eventType in (b"windows_generic_MSG", b"windows_dispatcher_MSG"):
            try:
                addr = int(message)
                if addr:
                    msg = wintypes.MSG.from_address(addr)
                    if msg.message == _WM_POWERBROADCAST and msg.wParam in (
                        _PBT_APMRESUMESUSPEND,
                        _PBT_APMRESUMEAUTOMATIC,
                    ):
                        self.system_resumed.emit()
                    elif self._wake_message_id and msg.message == self._wake_message_id:
                        self.bring_to_front()
                        return True, 0
            except Exception:
                pass
        # Nota PyQt6/Win64: devolver (False, 0) directamente evita crash SIP en super().nativeEvent().
        return False, 0

    def showEvent(self, event):
        """Emite form_loaded en la primera aparición con entrada suave."""
        super().showEvent(event)
        if not self._loaded:
            self._loaded = True
            self._in_initial_load = True
            try:
                self.form_loaded.emit()
            finally:
                self._in_initial_load = False
            if self.isVisible():
                self.setWindowOpacity(0.0)
                self._fade_anim = QPropertyAnimation(self, b"windowOpacity", self)
                self._fade_anim.setDuration(260)
                self._fade_anim.setStartValue(0.0)
                self._fade_anim.setEndValue(1.0)
                self._fade_anim.setEasingCurve(QEasingCurve.Type.OutCubic)
                self._fade_anim.start()

    def closeEvent(self, event):
        """Oculta la bandeja y notifica al Presentador al cerrar."""
        self.hide_tray_icon()
        self.form_closing.emit()
        super().closeEvent(event)

    def changeEvent(self, event):
        if event.type() == event.Type.WindowStateChange:
            self.window_state_changed.emit(self.windowState())
        super().changeEvent(event)

    # ===== GETTERS (Para que el Presenter lea el estado de la UI) =====

    def get_selected_mode(self) -> ScheduleMode:
        if self.radio_countdown.isChecked():
            return ScheduleMode.COUNTDOWN
        if self.radio_specific_time.isChecked():
            return ScheduleMode.SPECIFIC_TIME
        return ScheduleMode.MONITOR_ACTIVITY

    def get_countdown_time(self) -> tuple:
        return (self.spin_hours.value(), self.spin_minutes.value(), self.spin_seconds.value())

    def get_countdown_total_seconds(self) -> int:
        h, m, s = self.get_countdown_time()
        return h * 3600 + m * 60 + s

    def get_specific_time(self) -> QTime:
        return self.time_picker.time()

    def get_selected_process(self) -> Optional[ProcessItem]:
        return self.cmb_processes.currentData()

    def get_is_monitor_by_exit(self) -> bool:
        return self.radio_on_exit.isChecked()

    def get_selected_action(self) -> PowerAction:
        data = self.cmb_action.currentData()
        if data is not None:
            return PowerAction.safe_from_value(data, PowerAction.SHUTDOWN)
        return PowerAction.safe_from_value(self.cmb_action.currentIndex(), PowerAction.SHUTDOWN)

    def get_is_force_close_enabled(self) -> bool:
        return (
            self.get_selected_action() in _FORCE_CLOSE_ACTIONS
            and self.chk_force_close.isChecked()
        )

    def get_is_prevent_sleep_enabled(self) -> bool:
        return self.chk_prevent_sleep.isChecked()

    def get_use_24h_format(self) -> bool:
        return self._use_24h_format

    # ===== SETTERS CON QSignalBlocker (Cero tormentas de señales) =====

    def set_countdown_time(self, hours: int, minutes: int, seconds: int):
        with QSignalBlocker(self.spin_hours), QSignalBlocker(self.spin_minutes), QSignalBlocker(self.spin_seconds):
            self.spin_hours.setValue(max(0, min(23, int(hours))))
            self.spin_minutes.setValue(max(0, min(59, int(minutes))))
            self.spin_seconds.setValue(max(0, min(59, int(seconds))))
        if not self._is_running and self.get_selected_mode() == ScheduleMode.COUNTDOWN:
            h, m, s = self.get_countdown_time()
            self.lbl_timer_mini.setText(f"{h:02d}:{m:02d}:{s:02d}")

    def set_specific_time(self, time_str: str):
        with QSignalBlocker(self.time_picker):
            try:
                parts = str(time_str).split(":")
                t = QTime(int(parts[0]), int(parts[1]), int(parts[2]) if len(parts) > 2 else 0)
                self.time_picker.setTime(t if t.isValid() else QTime(12, 0, 0))
            except Exception:
                self.time_picker.setTime(QTime(12, 0, 0))

    def set_process_list(self, processes: List[ProcessItem]):
        """Pobla el combo con instancias `ProcessItem` (o dicts por compatibilidad)."""
        previous = self.get_selected_process()
        prev_name = ""
        if isinstance(previous, ProcessItem):
            prev_name = previous.name
        elif isinstance(previous, dict):
            prev_name = previous.get("name", "")

        with QSignalBlocker(self.cmb_processes):
            self.cmb_processes.clear()
            for proc in processes:
                if isinstance(proc, ProcessItem):
                    self.cmb_processes.addItem(proc.display_name, proc)
                elif isinstance(proc, dict):
                    item = ProcessItem(
                        pid=int(proc.get("pid", 0)),
                        name=str(proc.get("name", "")),
                        display_name=str(proc.get("display_name", "")),
                        create_time=float(proc.get("create_time", 0.0)),
                    )
                    self.cmb_processes.addItem(item.display_name, item)

        if prev_name:
            self.select_process_by_name(prev_name)
        self._sync_mini_mode_widgets()

    def select_process_by_name(self, name: str) -> bool:
        """Selecciona en el combo el primer proceso cuyo nombre coincida (case-insensitive)."""
        target = (name or "").strip().lower()
        if not target:
            return False
        for i in range(self.cmb_processes.count()):
            data = self.cmb_processes.itemData(i)
            proc_name = data.name if isinstance(data, ProcessItem) else (
                data.get("name", "") if isinstance(data, dict) else ""
            )
            if proc_name.lower() == target:
                with QSignalBlocker(self.cmb_processes):
                    self.cmb_processes.setCurrentIndex(i)
                self._sync_mini_mode_widgets()
                return True
        return False

    def set_action(self, action: PowerAction):
        target = PowerAction.safe_from_value(action, PowerAction.SHUTDOWN)
        idx = self.cmb_action.findData(target.value)
        if idx < 0:
            idx = target.value if 0 <= target.value < self.cmb_action.count() else 0
        with QSignalBlocker(self.cmb_action):
            self.cmb_action.setCurrentIndex(idx)
        self._update_panel_visibility()
        self._sync_mini_action_icon()

    def set_available_actions(self, actions: List[str]):
        current_action = self.get_selected_action()
        fg = self._current_palette.text_primary
        with QSignalBlocker(self.cmb_action):
            self.cmb_action.clear()
            for idx, text in enumerate(actions):
                act_enum = PowerAction.safe_from_value(idx, PowerAction.SHUTDOWN)
                icon = ThemeManager.get_vector_icon(act_enum.icon_name(), fg, 14)
                self.cmb_action.addItem(icon, text, act_enum.value)
            new_idx = self.cmb_action.findData(current_action.value)
            if new_idx >= 0:
                self.cmb_action.setCurrentIndex(new_idx)
        self._sync_mini_action_icon()

    def set_force_close(self, value: bool):
        with QSignalBlocker(self.chk_force_close):
            self.chk_force_close.setChecked(bool(value))

    def set_prevent_sleep(self, value: bool):
        with QSignalBlocker(self.chk_prevent_sleep):
            self.chk_prevent_sleep.setChecked(bool(value))

    def set_start_with_windows(self, value: bool):
        with QSignalBlocker(self.action_start_with_windows):
            self.action_start_with_windows.setChecked(bool(value))

    def set_always_on_top(self, value: bool):
        with QSignalBlocker(self.action_always_on_top):
            self.action_always_on_top.setChecked(bool(value))
        self.setWindowFlag(Qt.WindowType.WindowStaysOnTopHint, bool(value))
        if self.isVisible():
            self.show()

    def set_mode(self, mode: ScheduleMode):
        target = ScheduleMode.safe_from_value(mode, ScheduleMode.COUNTDOWN)
        with (
            QSignalBlocker(self.radio_countdown),
            QSignalBlocker(self.radio_specific_time),
            QSignalBlocker(self.radio_monitor),
        ):
            self.radio_countdown.setChecked(target == ScheduleMode.COUNTDOWN)
            self.radio_specific_time.setChecked(target == ScheduleMode.SPECIFIC_TIME)
            self.radio_monitor.setChecked(target == ScheduleMode.MONITOR_ACTIVITY)
        self._update_panel_visibility()
        self._sync_mini_mode_widgets()

    def set_monitor_by_exit(self, value: bool):
        with QSignalBlocker(self.radio_on_exit), QSignalBlocker(self.radio_on_network_idle):
            self.radio_on_exit.setChecked(bool(value))
            self.radio_on_network_idle.setChecked(not bool(value))

    def set_theme_checked(self, theme: Theme):
        target = Theme.safe_from_value(theme, Theme.DARK)
        for theme_enum, act in self._theme_actions.items():
            with QSignalBlocker(act):
                act.setChecked(theme_enum == target)

    def set_language_checked(self, language: Language):
        target = Language.safe_from_value(language, Language.SPANISH)
        for lang_enum, act in self._lang_actions.items():
            with QSignalBlocker(act):
                act.setChecked(lang_enum == target)

    def set_time_format_24h(self, use_24h: Optional[bool]):
        resolved = self._detect_system_24h_format() if use_24h is None else bool(use_24h)
        self._use_24h_format = resolved
        with QSignalBlocker(self.action_time_format_24h):
            self.action_time_format_24h.setChecked(resolved)
        self.time_picker.setDisplayFormat("HH:mm:ss" if resolved else "hh:mm:ss AP")
        self._sync_mini_mode_widgets()

    def set_idle_timeout_checked(self, seconds: int):
        for secs, act in self._idle_timeout_actions.items():
            with QSignalBlocker(act):
                act.setChecked(secs == int(seconds))

    def set_monitor_paused(self, paused: bool):
        """Actualiza etiqueta e icono del botón Pausar/Reanudar monitoreo."""
        self._is_monitor_paused = bool(paused)
        key = "btn_resume" if self._is_monitor_paused else "btn_pause"
        icon_name = "play" if self._is_monitor_paused else "pause"
        self.btn_pause_monitor.setText(LocalizationManager.get(key))
        self.btn_pause_monitor.setIcon(
            ThemeManager.get_vector_icon(icon_name, self._current_palette.text_primary, 14)
        )

    # ===== ACTUALIZACIÓN DE ESTADO Y PROGRESO =====

    def refresh_status_from_inputs(self):
        self.update_status(self.lbl_status.text())

    def update_status(self, message: str, time_str: Optional[str] = None):
        """Actualiza el texto de estado, Mini Controller y estado del tray."""
        self.lbl_status.setText(message)
        mode = self.get_selected_mode()

        if mode == ScheduleMode.MONITOR_ACTIVITY:
            compact_text = time_str if time_str else message
            self._set_monitor_mini_text(compact_text, message)
            return

        if time_str is not None:
            self.lbl_timer_mini.setText(time_str)
            return

        time_match = _TIME_RE.search(message)
        if time_match:
            self.lbl_timer_mini.setText(time_match.group(1))
        elif not self._is_running:
            if mode == ScheduleMode.COUNTDOWN:
                h, m, s = self.get_countdown_time()
                self.lbl_timer_mini.setText(f"{h:02d}:{min(59, m):02d}:{min(59, s):02d}")
            else:
                fmt = "HH:mm:ss" if self._use_24h_format else "hh:mm:ss AP"
                self.lbl_timer_mini.setText(self.time_picker.time().toString(fmt))

    def update_tray_status(self, text: str):
        """Actualiza la cabecera de estado viva y el tooltip del System Tray."""
        display = text or LocalizationManager.get("tray_idle")
        self.tray_action_status.setText(display)
        self.tray_icon.setToolTip(f"{APP_NAME} - {display}")

    def update_progress_bar(self, value: int, maximum: int):
        self.progress_bar.setMaximum(maximum)
        self.progress_bar.setValue(value)
        self.mini_progress_bar.setMaximum(maximum)
        self.mini_progress_bar.setValue(value)

    def set_progress_state(self, state: str):
        """Actualiza la propiedad QSS `[state="normal"|"warning"|"danger"]` en ambas barras."""
        normalized = state if state in ("normal", "warning", "danger") else "normal"
        for bar in (self.progress_bar, self.mini_progress_bar):
            if bar.property("state") != normalized:
                bar.setProperty("state", normalized)
                bar.style().unpolish(bar)
                bar.style().polish(bar)

    def set_progress_bar_color(self, color: str):
        """Compatibilidad: mapea colores de paleta a estados QSS sin sobrescribir stylesheet."""
        c = (color or "").upper()
        if c == self._current_palette.danger.upper():
            self.set_progress_state("danger")
        elif c == self._current_palette.warning.upper():
            self.set_progress_state("warning")
        else:
            self.set_progress_state("normal")

    def update_window_title(self, title: str):
        self.setWindowTitle(title)

    def set_ui_state(self, is_running: bool):
        """Habilita/deshabilita controles según si hay una tarea activa."""
        self._is_running = bool(is_running)
        enabled = not self._is_running
        mode = self.get_selected_mode()

        self.radio_countdown.setEnabled(enabled)
        self.radio_specific_time.setEnabled(enabled)
        self.radio_monitor.setEnabled(enabled)

        self.spin_hours.setEnabled(enabled)
        self.spin_minutes.setEnabled(enabled)
        self.spin_seconds.setEnabled(enabled)
        for btn in self._preset_buttons:
            btn.setEnabled(enabled)

        self.time_picker.setEnabled(enabled)

        self.cmb_processes.setEnabled(enabled)
        self.btn_refresh_processes.setEnabled(enabled)
        self.radio_on_exit.setEnabled(enabled)
        self.radio_on_network_idle.setEnabled(enabled)

        self.cmb_action.setEnabled(enabled)
        self.chk_force_close.setEnabled(enabled)
        self.chk_prevent_sleep.setEnabled(enabled)

        self.btn_start.setEnabled(enabled)
        self.btn_stop.setEnabled(self._is_running)

        show_pause = self._is_running and mode == ScheduleMode.MONITOR_ACTIVITY
        self.btn_pause_monitor.setVisible(show_pause)
        if not show_pause:
            self.set_monitor_paused(False)

        # Mini Controller
        mini_icon = "stop" if self._is_running else "play"
        self.btn_start_stop_mini.setIcon(
            ThemeManager.get_vector_icon(mini_icon, self._current_palette.text_on_accent, 15)
        )
        self.btn_start_stop_mini.setToolTip(
            LocalizationManager.get("stop" if self._is_running else "start")
        )
        self.btn_expand_mini.setEnabled(True)
        self._sync_mini_mode_widgets()

        # Menús y Tray
        self.action_start.setEnabled(enabled)
        self.action_stop.setEnabled(self._is_running)
        self.tray_action_stop.setEnabled(self._is_running)
        self.tray_action_add_15m.setEnabled(
            self._is_running and mode == ScheduleMode.COUNTDOWN
        )
        if not self._is_running:
            self.update_tray_status(LocalizationManager.get("tray_idle"))

    def set_end_time(self, text: str, visible: bool):
        self.lbl_end_time.setText(text)
        self.lbl_end_time.setVisible(visible)

    # ===== DIÁLOGOS MODALES (MVP PURO + LIMPIEZA GARANTIZADA) =====

    def show_info_message(self, title: str, message: str):
        QMessageBox.information(self, title, message)

    def show_warning_message(self, title: str, message: str):
        QMessageBox.warning(self, title, message)

    def show_error_message(self, title: str, message: str):
        QMessageBox.critical(self, title, message)

    @staticmethod
    def _safe_delete(widget: Optional[QWidget]):
        """Solicita destrucción diferida sin fallar si WA_DeleteOnClose ya liberó el objeto."""
        if widget is None:
            return
        try:
            widget.deleteLater()
        except RuntimeError:
            pass

    def show_warning_dialog(self, action_name: str) -> bool:
        """Muestra el diálogo de advertencia final y garantiza limpieza de memoria."""
        from ui.warning_dialog import WarningDialog

        dialog = WarningDialog(action_name, self, palette=self._current_palette)
        try:
            return dialog.exec() == int(QDialog.DialogCode.Accepted)
        finally:
            self._safe_delete(dialog)

    def show_about_dialog(self, diagnostics_provider: Optional[Callable[[], str]] = None):
        """Muestra el diálogo Acerca de con proveedor de diagnóstico opcional."""
        from ui.about_dialog import AboutDialog

        dialog = AboutDialog(
            self,
            palette=self._current_palette,
            diagnostics_provider=diagnostics_provider,
        )
        try:
            dialog.exec()
        finally:
            self._safe_delete(dialog)

    def show_schedule_dialog(
        self,
        events: List[ScheduledEvent],
        conflict_checker: Optional[Callable[[ScheduledEvent], List[ScheduledEvent]]] = None,
    ) -> Optional[List[ScheduledEvent]]:
        """Muestra el calendario; retorna la lista editada si se guarda o None si se cancela."""
        from ui.schedule_dialog import ScheduleDialog

        dialog = ScheduleDialog(
            events=events,
            parent=self,
            conflict_checker=conflict_checker,
            use_24h=self._use_24h_format,
            palette=self._current_palette,
        )
        try:
            if dialog.exec() == int(QDialog.DialogCode.Accepted):
                return dialog.get_events()
            return None
        finally:
            self._safe_delete(dialog)

    def show_history_dialog(
        self,
        entries: List[HistoryEntry],
        on_clear: Optional[Callable[[], None]] = None,
        on_export_csv: Optional[Callable[[str], None]] = None,
        on_export_json: Optional[Callable[[str], None]] = None,
    ):
        """Muestra el historial filtrable/exportable y garantiza limpieza."""
        from ui.history_dialog import HistoryDialog

        dialog = HistoryDialog(
            entries=entries,
            parent=self,
            on_clear_callback=on_clear,
            on_export_csv=on_export_csv,
            on_export_json=on_export_json,
            palette=self._current_palette,
        )
        try:
            dialog.exec()
        finally:
            self._safe_delete(dialog)

    def create_update_dialog(self, version: str, changelog: str):
        """Crea y devuelve un UpdateDialog desacoplado (el llamador conecta señales y llama exec)."""
        from ui.update_dialog import UpdateDialog

        return UpdateDialog(
            version=version,
            changelog=changelog,
            parent=self,
            palette=self._current_palette,
        )

    # ===== TEMA Y LOCALIZACIÓN =====

    def apply_theme(self, palette: ColorPalette):
        """Aplica el tema globalmente (QApplication) y actualiza todos los iconos vectoriales."""
        self._current_palette = palette
        scale = getattr(self, "_scale_factor", 1.0)
        app = QApplication.instance()
        if app is not None:
            ThemeManager.apply_theme_to_app(app, palette, scale)
        else:
            ThemeManager.apply_theme(self, palette, scale)
        self._refresh_vector_icons()

    def reapply_localization(self):
        """Reaplica traducciones al 100% de controles, tooltips, menús y bandeja."""
        # Modo de disparo + tooltips
        self.group_trigger.setTitle(LocalizationManager.get("trigger_condition_label"))
        self.radio_countdown.setText(LocalizationManager.get("mode_countdown"))
        self.radio_countdown.setToolTip(LocalizationManager.get("tooltip_mode_countdown"))
        self.radio_specific_time.setText(LocalizationManager.get("mode_specific_time"))
        self.radio_specific_time.setToolTip(LocalizationManager.get("tooltip_mode_specific_time"))
        self.radio_monitor.setText(LocalizationManager.get("mode_monitor_activity"))
        self.radio_monitor.setToolTip(LocalizationManager.get("tooltip_mode_monitor"))

        # Countdown
        self.lbl_hours.setText(LocalizationManager.get("hours"))
        self.lbl_minutes.setText(LocalizationManager.get("minutes"))
        self.lbl_seconds.setText(LocalizationManager.get("seconds"))

        # Monitor
        self.lbl_process.setText(LocalizationManager.get("process_label"))
        self.cmb_processes.setToolTip(LocalizationManager.get("tooltip_process"))
        self.btn_refresh_processes.setToolTip(LocalizationManager.get("tooltip_refresh"))
        self.lbl_condition.setText(LocalizationManager.get("monitoring_condition"))
        self.radio_on_exit.setText(LocalizationManager.get("condition_on_exit"))
        self.radio_on_exit.setToolTip(LocalizationManager.get("tooltip_condition_exit"))
        self.radio_on_network_idle.setText(LocalizationManager.get("condition_on_idle"))
        self.radio_on_network_idle.setToolTip(LocalizationManager.get("tooltip_condition_idle"))

        # Acción y opciones
        self.lbl_action.setText(LocalizationManager.get("action"))
        self.cmb_action.setToolTip(LocalizationManager.get("tooltip_action"))
        self.set_available_actions([LocalizationManager.get(a.i18n_key()) for a in PowerAction])

        self.chk_force_close.setText(LocalizationManager.get("force_close_apps"))
        self.chk_force_close.setToolTip(LocalizationManager.get("tooltip_force_close"))
        self.chk_prevent_sleep.setText(LocalizationManager.get("prevent_sleep_screen_off"))
        self.chk_prevent_sleep.setToolTip(LocalizationManager.get("tooltip_prevent_sleep"))

        # Botones y Mini Controller
        self.btn_start.setText(LocalizationManager.get("start"))
        self.btn_stop.setText(LocalizationManager.get("stop"))
        self.btn_pause_monitor.setText(
            LocalizationManager.get("btn_resume" if self._is_monitor_paused else "btn_pause")
        )
        self.btn_expand_mini.setToolTip(LocalizationManager.get("tooltip_expand_mini"))
        self.btn_add_time_mini.setToolTip(LocalizationManager.get("tooltip_add_time"))
        self.btn_sub_time_mini.setToolTip(LocalizationManager.get("tooltip_sub_time"))
        self.btn_start_stop_mini.setToolTip(
            LocalizationManager.get("stop" if self._is_running else "start")
        )
        self._sync_mini_action_icon()

        # Títulos de menús y submenús
        self.menu_file.setTitle(LocalizationManager.get("menu_file"))
        self.menu_settings.setTitle(LocalizationManager.get("menu_settings"))
        self.menu_monitor_settings.setTitle(LocalizationManager.get("menu_monitor_settings"))
        self.menu_idle_timeout.setTitle(LocalizationManager.get("menu_idle_timeout"))
        self.menu_theme.setTitle(LocalizationManager.get("menu_theme"))
        self.menu_language.setTitle(LocalizationManager.get("menu_language"))
        self.menu_help.setTitle(LocalizationManager.get("menu_help"))

        # Acciones de menú
        self.action_start.setText(LocalizationManager.get("menu_start"))
        self.action_stop.setText(LocalizationManager.get("menu_stop"))
        self.action_abort_shutdown.setText(LocalizationManager.get("menu_abort_shutdown"))
        self.action_schedule.setText(LocalizationManager.get("menu_schedule"))
        self.action_history.setText(LocalizationManager.get("menu_history"))
        self.action_compact_mode.setText(LocalizationManager.get("menu_compact"))
        self.action_exit.setText(LocalizationManager.get("menu_exit"))

        self.action_start_with_windows.setText(LocalizationManager.get("menu_start_with_windows"))
        self.action_always_on_top.setText(LocalizationManager.get("menu_always_on_top"))
        self.action_time_format_24h.setText(LocalizationManager.get("menu_time_format_24h"))
        self.action_custom_download_folder.setText(
            LocalizationManager.get("menu_custom_download_folder")
        )
        self.action_clear_download_folder.setText(
            LocalizationManager.get("menu_clear_download_folder")
        )

        self.action_theme_light.setText(LocalizationManager.get("menu_light"))
        self.action_theme_dark.setText(LocalizationManager.get("menu_dark"))
        self.action_theme_nordic.setText(LocalizationManager.get("theme_nordic"))
        self.action_theme_dracula.setText(LocalizationManager.get("theme_dracula"))
        self.action_theme_blood.setText(LocalizationManager.get("theme_blood"))
        self.action_theme_high_contrast.setText(LocalizationManager.get("menu_high_contrast"))

        self.action_lang_english.setText(LocalizationManager.get("menu_english"))
        self.action_lang_spanish.setText(LocalizationManager.get("menu_spanish"))
        self.action_lang_portuguese.setText(LocalizationManager.get("menu_portuguese"))
        self.action_lang_french.setText(LocalizationManager.get("menu_french"))

        self.action_check_updates.setText(LocalizationManager.get("menu_check_updates"))
        self.action_about.setText(LocalizationManager.get("menu_about"))

        # Menú del System Tray
        self.tray_action_add_15m.setText(LocalizationManager.get("tray_add_15m"))
        self.tray_action_stop.setText(LocalizationManager.get("tray_stop"))
        self.tray_action_compact.setText(LocalizationManager.get("tray_compact"))
        self.tray_action_show.setText(LocalizationManager.get("tray_show"))
        self.tray_action_exit.setText(LocalizationManager.get("tray_exit"))

        # No pisar lbl_status ni tray_action_status si hay tarea en ejecución
        if not self._is_running:
            self.lbl_status.setText(LocalizationManager.get("status_default"))
            self.update_tray_status(LocalizationManager.get("tray_idle"))
            self._sync_mini_mode_widgets()

        if not self._is_compact:
            self.adjustSize()

    # ===== SYSTEM TRAY Y VISIBILIDAD =====

    def show_window(self):
        self.bring_to_front()

    def hide_window(self):
        self.hide()

    def show_notification(self, title: str, message: str, duration_sec: int = 5):
        if hasattr(self, "tray_icon") and self.tray_icon.isVisible():
            self.tray_icon.showMessage(
                title,
                message,
                QSystemTrayIcon.MessageIcon.Information,
                duration_sec * 1000,
            )
        else:
            self.update_status(message)

    def show_tray_icon(self):
        if QSystemTrayIcon.isSystemTrayAvailable():
            self.tray_icon.setVisible(True)

    def hide_tray_icon(self):
        if hasattr(self, "tray_icon"):
            self.tray_icon.setVisible(False)

    def bring_to_front(self):
        """Muestra la ventana (incluso si estaba oculta en bandeja) y la trae al frente."""
        self.show()
        self.setWindowState(
            (self.windowState() & ~Qt.WindowState.WindowMinimized)
            | Qt.WindowState.WindowActive
        )
        self.raise_()
        self.activateWindow()

    # ===== MODO COMPACTO Y ANIMACIONES =====

    def set_compact_mode(self, enabled: bool, animate: bool = True):
        """Activa o desactiva el modo compacto sin doble señal ni parpadeo de arranque."""
        target = bool(enabled)
        with QSignalBlocker(self.action_compact_mode), QSignalBlocker(self.tray_action_compact):
            self.action_compact_mode.setChecked(target)
            self.tray_action_compact.setChecked(target)

        if not animate or not self.isVisible() or self._in_initial_load:
            self._apply_compact_mode(target)
        else:
            self._animate_transition(lambda: self._apply_compact_mode(target))

    def _apply_compact_mode(self, enabled: bool):
        self._is_compact = bool(enabled)
        self.standard_container.setVisible(not self._is_compact)
        self.compact_container.setVisible(self._is_compact)

        if self._is_compact:
            self.menuBar().setVisible(False)
            self.setMinimumWidth(DisplayHelper.scale_value(348))
            self.setMaximumWidth(DisplayHelper.scale_value(360))
            self.setFixedHeight(DisplayHelper.scale_value(78))
            self._sync_mini_mode_widgets()
        else:
            self.setMinimumWidth(DisplayHelper.scale_value(440))
            self.setMaximumWidth(16777215)
            self.setMinimumHeight(0)
            self.setMaximumHeight(16777215)
            self.menuBar().setVisible(True)

        self.adjustSize()

    def _animate_transition(self, change_callback: Callable[[], None]):
        """Fade-out -> cambio -> fade-in tolerante a alternancia rápida (sin parpadeos)."""
        self._pending_compact_callback = change_callback

        if self._fade_anim is not None:
            try:
                self._fade_anim.finished.disconnect()
            except (TypeError, RuntimeError):
                pass
            self._fade_anim.stop()

        start_opacity = max(0.05, min(1.0, float(self.windowOpacity())))
        self._fade_anim = QPropertyAnimation(self, b"windowOpacity", self)
        self._fade_anim.setDuration(150)
        self._fade_anim.setStartValue(start_opacity)
        self._fade_anim.setEndValue(0.0)
        self._fade_anim.setEasingCurve(QEasingCurve.Type.OutQuad)

        def on_fade_out_finished():
            cb = self._pending_compact_callback
            self._pending_compact_callback = None
            if cb is not None:
                cb()

            fade_in = QPropertyAnimation(self, b"windowOpacity", self)
            fade_in.setDuration(150)
            fade_in.setStartValue(0.0)
            fade_in.setEndValue(1.0)
            fade_in.setEasingCurve(QEasingCurve.Type.InQuad)
            self._fade_anim = fade_in
            fade_in.start()

        self._fade_anim.finished.connect(on_fade_out_finished)
        self._fade_anim.start()
