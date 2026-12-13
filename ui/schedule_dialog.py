# -*- coding: utf-8 -*-
"""
Diálogo para gestionar eventos programados (calendario de apagados/reinicios).
Usa copia profunda (cancelar nunca muta el modelo), validación semanal completa,
detección de conflictos en +/-5 min, iconos vectoriales y soporte de las 6 acciones.
"""

import copy
from typing import Callable, List, Optional

from PyQt6.QtCore import QDate, QSize, Qt, QTime
from PyQt6.QtGui import QFont
from PyQt6.QtWidgets import (
    QCheckBox,
    QComboBox,
    QDateEdit,
    QDialog,
    QGroupBox,
    QHBoxLayout,
    QHeaderView,
    QLabel,
    QLineEdit,
    QMessageBox,
    QPushButton,
    QSpinBox,
    QTableWidget,
    QTableWidgetItem,
    QTimeEdit,
    QVBoxLayout,
    QWidget,
)

from managers.localization_manager import LocalizationManager
from managers.theme_manager import ColorPalette, ThemeManager
from models.enums import PowerAction
from models.scheduled_event import RecurrenceType, ScheduledEvent


_FORCE_CLOSE_ACTIONS = {
    PowerAction.SHUTDOWN.value,
    PowerAction.RESTART.value,
    PowerAction.RESTART_UEFI.value,
}


def _format_event_time_display(hhmm: str, use_24h: bool) -> str:
    """Formatea 'HH:MM' según preferencia 24h o 12h."""
    try:
        parts = hhmm.split(":")
        t = QTime(int(parts[0]), int(parts[1]))
        if t.isValid():
            return t.toString("HH:mm" if use_24h else "hh:mm AP")
    except (ValueError, IndexError, AttributeError):
        pass
    return hhmm


def _local_find_conflicts(
    candidate: ScheduledEvent,
    existing: List[ScheduledEvent],
    margin_minutes: int = 5,
) -> List[ScheduledEvent]:
    """Detecta colisiones locales dentro de +/- `margin_minutes` contra la lista en edición."""
    if not candidate.enabled:
        return []
    cand_next = candidate.get_next_run()
    if cand_next is None:
        return []

    conflicts: List[ScheduledEvent] = []
    margin_sec = margin_minutes * 60
    for ev in existing:
        if ev.id == candidate.id or not ev.enabled:
            continue
        ev_next = ev.get_next_run()
        if ev_next is None:
            continue
        if abs((cand_next - ev_next).total_seconds()) <= margin_sec:
            conflicts.append(ev)
    return conflicts


class ScheduleEventEditDialog(QDialog):
    """Diálogo para crear o editar un evento programado."""

    def __init__(
        self,
        parent=None,
        event: Optional[ScheduledEvent] = None,
        use_24h: bool = True,
        conflict_checker: Optional[Callable[[ScheduledEvent], List[ScheduledEvent]]] = None,
        palette: Optional[ColorPalette] = None,
    ):
        super().__init__(parent)
        self._event = copy.deepcopy(event) if event is not None else ScheduledEvent()
        self._is_new = event is None
        self._use_24h = use_24h
        self._conflict_checker = conflict_checker
        self._palette = palette or ThemeManager.DARK_THEME

        self._setup_ui()
        self._load_event_data()

    def _setup_ui(self):
        title_key = "schedule_edit_title_new" if self._is_new else "schedule_edit_title_edit"
        self.setWindowTitle(LocalizationManager.get(title_key))
        self.setMinimumWidth(460)
        self.setModal(True)

        if self.parent() and hasattr(self.parent(), "get_app_icon"):
            app_icon = self.parent().get_app_icon()
            if app_icon and not app_icon.isNull():
                self.setWindowIcon(app_icon)

        layout = QVBoxLayout(self)
        layout.setSpacing(14)
        layout.setContentsMargins(20, 18, 20, 18)

        # Nombre del evento
        name_layout = QHBoxLayout()
        name_layout.setSpacing(8)
        name_layout.addWidget(QLabel(LocalizationManager.get("schedule_field_name")))
        self.txt_name = QLineEdit()
        self.txt_name.setPlaceholderText(LocalizationManager.get("schedule_placeholder_name"))
        name_layout.addWidget(self.txt_name, 1)
        layout.addLayout(name_layout)

        # Acción (6 acciones completas incluyendo Bloquear)
        action_layout = QHBoxLayout()
        action_layout.setSpacing(8)
        action_layout.addWidget(QLabel(LocalizationManager.get("schedule_field_action")))
        self.cmb_action = QComboBox()
        for action in PowerAction:
            icon = ThemeManager.get_vector_icon(action.icon_name(), self._palette.text_primary, 14)
            self.cmb_action.addItem(icon, LocalizationManager.get(action.i18n_key()), action.value)
        self.cmb_action.currentIndexChanged.connect(self._on_action_changed)
        action_layout.addWidget(self.cmb_action, 1)
        layout.addLayout(action_layout)

        # Hora (respeta formato 24h/12h)
        time_layout = QHBoxLayout()
        time_layout.setSpacing(8)
        time_layout.addWidget(QLabel(LocalizationManager.get("schedule_field_time")))
        self.time_edit = QTimeEdit()
        self.time_edit.setDisplayFormat("HH:mm" if self._use_24h else "hh:mm AP")
        self.time_edit.setMinimumWidth(110)
        time_layout.addWidget(self.time_edit)
        time_layout.addStretch()
        layout.addLayout(time_layout)

        # Recurrencia
        recurrence_group = QGroupBox(LocalizationManager.get("schedule_group_recurrence"))
        recurrence_layout = QVBoxLayout(recurrence_group)
        recurrence_layout.setSpacing(10)

        self.cmb_recurrence = QComboBox()
        self.cmb_recurrence.addItems([
            LocalizationManager.get("recurrence_once"),
            LocalizationManager.get("recurrence_daily"),
            LocalizationManager.get("recurrence_weekly"),
            LocalizationManager.get("recurrence_monthly"),
        ])
        self.cmb_recurrence.currentIndexChanged.connect(self._on_recurrence_changed)
        recurrence_layout.addWidget(self.cmb_recurrence)

        # Panel de fecha específica (Una sola vez)
        self.date_widget = QWidget()
        date_layout = QHBoxLayout(self.date_widget)
        date_layout.setContentsMargins(0, 6, 0, 0)
        date_layout.addWidget(QLabel(LocalizationManager.get("schedule_field_date")))
        self.date_edit = QDateEdit()
        self.date_edit.setCalendarPopup(True)
        self.date_edit.setDate(QDate.currentDate())
        date_layout.addWidget(self.date_edit)
        date_layout.addStretch()
        recurrence_layout.addWidget(self.date_widget)

        # Panel de días de la semana en 2 filas (sin desborde horizontal en los 4 idiomas)
        self.days_widget = QWidget()
        days_outer = QVBoxLayout(self.days_widget)
        days_outer.setContentsMargins(0, 6, 0, 0)
        days_outer.setSpacing(4)
        row1 = QHBoxLayout()
        row2 = QHBoxLayout()
        self.day_checks: List[QCheckBox] = []
        for i in range(7):
            chk = QCheckBox(LocalizationManager.get(f"day_short_{i}"))
            self.day_checks.append(chk)
            if i < 4:
                row1.addWidget(chk)
            else:
                row2.addWidget(chk)
        row1.addStretch()
        row2.addStretch()
        days_outer.addLayout(row1)
        days_outer.addLayout(row2)
        recurrence_layout.addWidget(self.days_widget)

        # Panel de día del mes (Mensual)
        self.monthly_widget = QWidget()
        monthly_layout = QHBoxLayout(self.monthly_widget)
        monthly_layout.setContentsMargins(0, 6, 0, 0)
        monthly_layout.addWidget(QLabel(LocalizationManager.get("schedule_field_day_of_month")))
        self.spin_day = QSpinBox()
        self.spin_day.setRange(1, 31)
        monthly_layout.addWidget(self.spin_day)
        monthly_layout.addStretch()
        recurrence_layout.addWidget(self.monthly_widget)

        layout.addWidget(recurrence_group)

        # Forzar cierre (solo visible para Shutdown/Restart/UEFI)
        self.chk_force = QCheckBox(LocalizationManager.get("schedule_chk_force"))
        layout.addWidget(self.chk_force)

        # Botones
        btn_layout = QHBoxLayout()
        btn_layout.setSpacing(10)
        btn_layout.addStretch()

        btn_cancel = QPushButton(LocalizationManager.get("dialog_btn_cancel"))
        btn_cancel.clicked.connect(self.reject)
        btn_layout.addWidget(btn_cancel)

        btn_save = QPushButton(LocalizationManager.get("dialog_btn_save"))
        btn_save.setObjectName("btnStart")
        btn_save.setIcon(ThemeManager.get_vector_icon("save", self._palette.text_on_accent, 14))
        btn_save.setIconSize(QSize(14, 14))
        btn_save.setDefault(True)
        btn_save.clicked.connect(self._on_save)
        btn_layout.addWidget(btn_save)

        layout.addLayout(btn_layout)

        self._on_recurrence_changed(0)
        self._on_action_changed(0)

    def _on_action_changed(self, _index: int):
        action_val = self.cmb_action.currentData()
        supports_force = action_val in _FORCE_CLOSE_ACTIONS
        self.chk_force.setVisible(supports_force)
        if not supports_force:
            self.chk_force.setChecked(False)
        self.adjustSize()

    def _on_recurrence_changed(self, index: int):
        """Actualiza la visibilidad de los paneles según la recurrencia."""
        self.date_widget.setVisible(index == 0)
        self.days_widget.setVisible(index == 2)
        self.monthly_widget.setVisible(index == 3)
        self.adjustSize()

    def _load_event_data(self):
        """Carga los datos del evento en los controles de forma segura."""
        self.txt_name.setText(self._event.name)

        action_idx = self.cmb_action.findData(self._event.action_type)
        self.cmb_action.setCurrentIndex(action_idx if action_idx >= 0 else 0)

        try:
            parts = str(self._event.event_time).split(":")
            hour, minute = int(parts[0]), int(parts[1])
            if 0 <= hour <= 23 and 0 <= minute <= 59:
                self.time_edit.setTime(QTime(hour, minute))
            else:
                self.time_edit.setTime(QTime(2, 0))
        except (ValueError, IndexError, TypeError):
            self.time_edit.setTime(QTime(2, 0))

        recurrence_index = {
            RecurrenceType.ONCE: 0,
            RecurrenceType.DAILY: 1,
            RecurrenceType.WEEKLY: 2,
            RecurrenceType.MONTHLY: 3,
        }.get(self._event.recurrence, 0)
        self.cmb_recurrence.setCurrentIndex(recurrence_index)

        if self._event.specific_date:
            parsed_date = QDate.fromString(self._event.specific_date, "yyyy-MM-dd")
            if parsed_date.isValid():
                self.date_edit.setDate(parsed_date)

        for day in self._event.days_of_week:
            if 0 <= day < len(self.day_checks):
                self.day_checks[day].setChecked(True)

        self.spin_day.setValue(max(1, min(31, int(self._event.day_of_month))))
        self.chk_force.setChecked(bool(self._event.force_close))
        self._on_action_changed(self.cmb_action.currentIndex())

    def _on_save(self):
        """Valida, comprueba conflictos y guarda el evento."""
        name = self.txt_name.text().strip()
        if not name:
            QMessageBox.warning(
                self,
                LocalizationManager.get("err_title"),
                LocalizationManager.get("schedule_error_name_empty"),
            )
            return

        recurrence_map = [
            RecurrenceType.ONCE,
            RecurrenceType.DAILY,
            RecurrenceType.WEEKLY,
            RecurrenceType.MONTHLY,
        ]
        recurrence = recurrence_map[self.cmb_recurrence.currentIndex()]
        days_of_week = [i for i, chk in enumerate(self.day_checks) if chk.isChecked()]

        if recurrence == RecurrenceType.WEEKLY and not days_of_week:
            QMessageBox.warning(
                self,
                LocalizationManager.get("err_title"),
                LocalizationManager.get("schedule_error_no_days"),
            )
            return

        candidate = copy.deepcopy(self._event)
        candidate.name = name
        action_data = self.cmb_action.currentData()
        candidate.action_type = int(action_data) if action_data is not None else PowerAction.SHUTDOWN.value
        candidate.event_time = self.time_edit.time().toString("HH:mm")
        candidate.recurrence = recurrence
        candidate.specific_date = self.date_edit.date().toString("yyyy-MM-dd")
        candidate.days_of_week = days_of_week
        candidate.day_of_month = self.spin_day.value()
        candidate.force_close = self.chk_force.isChecked() and (candidate.action_type in _FORCE_CLOSE_ACTIONS)

        if self._conflict_checker is not None:
            conflicts = self._conflict_checker(candidate)
            if conflicts:
                first = conflicts[0]
                msg = LocalizationManager.get("schedule_conflict_warning").format(
                    first.name,
                    _format_event_time_display(first.event_time, self._use_24h),
                )
                reply = QMessageBox.question(
                    self,
                    LocalizationManager.get("schedule_dialog_title"),
                    msg,
                    QMessageBox.StandardButton.Yes | QMessageBox.StandardButton.No,
                )
                if reply != QMessageBox.StandardButton.Yes:
                    return

        self._event = candidate
        self.accept()

    def get_event(self) -> ScheduledEvent:
        """Retorna una copia del evento editado."""
        return copy.deepcopy(self._event)


class ScheduleDialog(QDialog):
    """
    Diálogo principal para gestionar eventos programados.
    Opera sobre una copia profunda para que Cancelar jamás modifique el modelo activo.
    """

    def __init__(
        self,
        events: List[ScheduledEvent],
        parent=None,
        conflict_checker: Optional[Callable[[ScheduledEvent], List[ScheduledEvent]]] = None,
        use_24h: bool = True,
        palette: Optional[ColorPalette] = None,
    ):
        super().__init__(parent)
        self._events: List[ScheduledEvent] = copy.deepcopy(events)
        self._conflict_checker = conflict_checker
        self._use_24h = use_24h
        self._palette = palette or ThemeManager.DARK_THEME

        self._setup_ui()
        self._populate_table()

    def _setup_ui(self):
        title_text = LocalizationManager.get("schedule_dialog_title")
        self.setWindowTitle(title_text)
        self.setMinimumSize(760, 480)
        self.setModal(True)

        if self.parent() and hasattr(self.parent(), "get_app_icon"):
            app_icon = self.parent().get_app_icon()
            if app_icon and not app_icon.isNull():
                self.setWindowIcon(app_icon)

        layout = QVBoxLayout(self)
        layout.setSpacing(14)
        layout.setContentsMargins(18, 16, 18, 16)

        # Título
        title_label = QLabel(title_text)
        title_label.setFont(QFont("Segoe UI", 14, QFont.Weight.Bold))
        layout.addWidget(title_label)

        # Barra de herramientas con iconos vectoriales
        toolbar = QHBoxLayout()
        toolbar.setSpacing(8)
        icon_color = self._palette.text_primary

        btn_add = QPushButton(LocalizationManager.get("schedule_btn_add"))
        btn_add.setIcon(ThemeManager.get_vector_icon("add", icon_color, 14))
        btn_add.setIconSize(QSize(14, 14))
        btn_add.clicked.connect(self._on_add_event)
        toolbar.addWidget(btn_add)

        self.btn_edit = QPushButton(LocalizationManager.get("schedule_btn_edit"))
        self.btn_edit.setIcon(ThemeManager.get_vector_icon("edit", icon_color, 14))
        self.btn_edit.setIconSize(QSize(14, 14))
        self.btn_edit.clicked.connect(self._on_edit_event)
        self.btn_edit.setEnabled(False)
        toolbar.addWidget(self.btn_edit)

        self.btn_delete = QPushButton(LocalizationManager.get("schedule_btn_delete"))
        self.btn_delete.setIcon(ThemeManager.get_vector_icon("delete", icon_color, 14))
        self.btn_delete.setIconSize(QSize(14, 14))
        self.btn_delete.clicked.connect(self._on_delete_event)
        self.btn_delete.setEnabled(False)
        toolbar.addWidget(self.btn_delete)

        toolbar.addStretch()

        self.btn_toggle = QPushButton(LocalizationManager.get("schedule_btn_disable"))
        self.btn_toggle.setIcon(ThemeManager.get_vector_icon("pause", icon_color, 14))
        self.btn_toggle.setIconSize(QSize(14, 14))
        self.btn_toggle.clicked.connect(self._on_toggle_event)
        self.btn_toggle.setEnabled(False)
        toolbar.addWidget(self.btn_toggle)

        layout.addLayout(toolbar)

        # Tabla
        self.table = QTableWidget()
        self.table.setColumnCount(6)
        self.table.setHorizontalHeaderLabels([
            LocalizationManager.get("schedule_col_status"),
            LocalizationManager.get("schedule_col_name"),
            LocalizationManager.get("schedule_col_action"),
            LocalizationManager.get("schedule_col_time"),
            LocalizationManager.get("schedule_col_recurrence"),
            LocalizationManager.get("schedule_col_next_run"),
        ])

        header = self.table.horizontalHeader()
        header.setSectionResizeMode(QHeaderView.ResizeMode.Stretch)
        header.setSectionResizeMode(0, QHeaderView.ResizeMode.ResizeToContents)
        header.setSectionResizeMode(3, QHeaderView.ResizeMode.ResizeToContents)

        self.table.verticalHeader().setVisible(False)
        self.table.setSelectionBehavior(QTableWidget.SelectionBehavior.SelectRows)
        self.table.setAlternatingRowColors(True)
        self.table.setEditTriggers(QTableWidget.EditTrigger.NoEditTriggers)
        self.table.selectionModel().selectionChanged.connect(self._on_selection_changed)
        self.table.doubleClicked.connect(self._on_edit_event)
        layout.addWidget(self.table, 1)

        # Botones inferiores
        btn_layout = QHBoxLayout()
        btn_layout.setSpacing(10)
        btn_layout.addStretch()

        btn_cancel = QPushButton(LocalizationManager.get("dialog_btn_cancel"))
        btn_cancel.clicked.connect(self.reject)
        btn_layout.addWidget(btn_cancel)

        btn_save = QPushButton(LocalizationManager.get("schedule_dialog_save_changes"))
        btn_save.setObjectName("btnStart")
        btn_save.setIcon(ThemeManager.get_vector_icon("save", self._palette.text_on_accent, 14))
        btn_save.setIconSize(QSize(14, 14))
        btn_save.setDefault(True)
        btn_save.clicked.connect(self.accept)
        btn_layout.addWidget(btn_save)

        layout.addLayout(btn_layout)

    def _check_conflicts(self, candidate: ScheduledEvent) -> List[ScheduledEvent]:
        local_conflicts = _local_find_conflicts(candidate, self._events)
        if local_conflicts:
            return local_conflicts
        if self._conflict_checker is not None:
            # Filtrar eventos ya eliminados o editados en esta sesión
            active_ids = {e.id for e in self._events}
            return [
                c for c in self._conflict_checker(candidate)
                if c.id != candidate.id and c.id in active_ids
            ]
        return []

    def _populate_table(self):
        """Llena la tabla con los eventos usando iconos vectoriales."""
        self.table.setRowCount(len(self._events))
        on_icon = ThemeManager.get_vector_icon("check", self._palette.success, 14)
        off_icon = ThemeManager.get_vector_icon("error", self._palette.text_disabled, 14)

        next_fmt = "%Y-%m-%d %H:%M" if self._use_24h else "%Y-%m-%d %I:%M %p"

        for row, event in enumerate(self._events):
            if event.enabled:
                status_item = QTableWidgetItem(on_icon, LocalizationManager.get("schedule_status_active"))
            else:
                status_item = QTableWidgetItem(off_icon, LocalizationManager.get("schedule_status_disabled"))
            self.table.setItem(row, 0, status_item)

            self.table.setItem(row, 1, QTableWidgetItem(event.name))
            self.table.setItem(row, 2, QTableWidgetItem(LocalizationManager.get(event.get_action_key())))
            self.table.setItem(row, 3, QTableWidgetItem(_format_event_time_display(event.event_time, self._use_24h)))
            self.table.setItem(
                row,
                4,
                QTableWidgetItem(event.get_recurrence_description(LocalizationManager.get)),
            )

            next_run = event.get_next_run()
            next_text = next_run.strftime(next_fmt) if next_run else "-"
            self.table.setItem(row, 5, QTableWidgetItem(next_text))

        self._on_selection_changed()

    def _on_selection_changed(self):
        """Actualiza estado y verbo de acción de los botones según la selección."""
        has_selection = len(self.table.selectedItems()) > 0
        self.btn_edit.setEnabled(has_selection)
        self.btn_delete.setEnabled(has_selection)
        self.btn_toggle.setEnabled(has_selection)

        if has_selection:
            row = self.table.currentRow()
            if 0 <= row < len(self._events):
                event = self._events[row]
                if event.enabled:
                    self.btn_toggle.setText(LocalizationManager.get("schedule_btn_disable"))
                    self.btn_toggle.setIcon(
                        ThemeManager.get_vector_icon("pause", self._palette.text_primary, 14)
                    )
                else:
                    self.btn_toggle.setText(LocalizationManager.get("schedule_btn_enable"))
                    self.btn_toggle.setIcon(
                        ThemeManager.get_vector_icon("play", self._palette.text_primary, 14)
                    )

    def _on_add_event(self):
        """Añade un nuevo evento limpiando siempre el subdiálogo."""
        dialog = ScheduleEventEditDialog(
            parent=self,
            event=None,
            use_24h=self._use_24h,
            conflict_checker=self._check_conflicts,
            palette=self._palette,
        )
        try:
            if dialog.exec() == int(QDialog.DialogCode.Accepted):
                self._events.append(dialog.get_event())
                self._populate_table()
        finally:
            dialog.deleteLater()

    def _on_edit_event(self):
        """Edita el evento seleccionado limpiando siempre el subdiálogo."""
        row = self.table.currentRow()
        if 0 <= row < len(self._events):
            dialog = ScheduleEventEditDialog(
                parent=self,
                event=self._events[row],
                use_24h=self._use_24h,
                conflict_checker=self._check_conflicts,
                palette=self._palette,
            )
            try:
                if dialog.exec() == int(QDialog.DialogCode.Accepted):
                    self._events[row] = dialog.get_event()
                    self._populate_table()
                    self.table.selectRow(row)
            finally:
                dialog.deleteLater()

    def _on_delete_event(self):
        """Elimina el evento seleccionado tras confirmación."""
        row = self.table.currentRow()
        if 0 <= row < len(self._events):
            event = self._events[row]
            confirm_msg = f"{LocalizationManager.get('schedule_confirm_delete_msg')}\n\n({event.name})"
            reply = QMessageBox.question(
                self,
                LocalizationManager.get("schedule_confirm_delete_title"),
                confirm_msg,
                QMessageBox.StandardButton.Yes | QMessageBox.StandardButton.No,
            )
            if reply == QMessageBox.StandardButton.Yes:
                del self._events[row]
                self._populate_table()

    def _on_toggle_event(self):
        """Habilita o deshabilita el evento seleccionado."""
        row = self.table.currentRow()
        if 0 <= row < len(self._events):
            self._events[row].enabled = not self._events[row].enabled
            self._populate_table()
            self.table.selectRow(row)

    def get_events(self) -> List[ScheduledEvent]:
        """Retorna una copia profunda de la lista editada de eventos."""
        return copy.deepcopy(self._events)
