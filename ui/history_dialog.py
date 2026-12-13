# -*- coding: utf-8 -*-
"""
Diálogo de historial de eventos ejecutados.
Incluye búsqueda en vivo, filtro de errores, columna Detalles y exportación CSV/JSON.
"""

from typing import Callable, List, Optional

from PyQt6.QtCore import QSize, Qt, pyqtSignal
from PyQt6.QtGui import QFont
from PyQt6.QtWidgets import (
    QComboBox,
    QDialog,
    QFileDialog,
    QHBoxLayout,
    QHeaderView,
    QLabel,
    QLineEdit,
    QMessageBox,
    QPushButton,
    QTableWidget,
    QTableWidgetItem,
    QVBoxLayout,
)

from managers.localization_manager import LocalizationManager
from managers.theme_manager import ColorPalette, ThemeManager
from models.history_entry import HistoryEntry


class HistoryDialog(QDialog):
    """
    Diálogo que muestra, filtra y exporta el historial de eventos.
    """

    clear_requested = pyqtSignal()
    export_csv_requested = pyqtSignal(str)
    export_json_requested = pyqtSignal(str)

    def __init__(
        self,
        entries: List[HistoryEntry],
        parent=None,
        on_clear_callback: Optional[Callable[[], None]] = None,
        on_export_csv: Optional[Callable[[str], None]] = None,
        on_export_json: Optional[Callable[[str], None]] = None,
        palette: Optional[ColorPalette] = None,
    ):
        super().__init__(parent)
        self.setAttribute(Qt.WidgetAttribute.WA_DeleteOnClose)

        self._entries: List[HistoryEntry] = list(entries)
        self._on_clear = on_clear_callback
        self._on_export_csv = on_export_csv
        self._on_export_json = on_export_json
        self._palette = palette or ThemeManager.DARK_THEME

        self._setup_ui()
        self._populate_table()

    def _setup_ui(self):
        """Configura la interfaz del diálogo."""
        self.setWindowTitle(LocalizationManager.get("history_dialog_title"))
        self.setMinimumSize(760, 480)
        self.setModal(True)

        if self.parent() and hasattr(self.parent(), "get_app_icon"):
            app_icon = self.parent().get_app_icon()
            if app_icon and not app_icon.isNull():
                self.setWindowIcon(app_icon)

        layout = QVBoxLayout(self)
        layout.setSpacing(12)
        layout.setContentsMargins(18, 16, 18, 16)

        # Título y descripción
        title_label = QLabel(LocalizationManager.get("history_title"))
        title_label.setFont(QFont("Segoe UI", 14, QFont.Weight.Bold))
        layout.addWidget(title_label)

        desc_label = QLabel(LocalizationManager.get("history_description"))
        desc_label.setObjectName("dialogDescription")
        desc_label.setWordWrap(True)
        layout.addWidget(desc_label)

        # Barra compacta de búsqueda, filtro y exportación
        toolbar = QHBoxLayout()
        toolbar.setSpacing(8)

        self.txt_search = QLineEdit()
        self.txt_search.setPlaceholderText(LocalizationManager.get("history_search_placeholder"))
        self.txt_search.setClearButtonEnabled(True)
        self.txt_search.textChanged.connect(self._populate_table)
        toolbar.addWidget(self.txt_search, 1)

        self.cmb_filter = QComboBox()
        self.cmb_filter.addItem(LocalizationManager.get("history_filter_all"), "all")
        self.cmb_filter.addItem(LocalizationManager.get("history_filter_errors"), "errors")
        self.cmb_filter.currentIndexChanged.connect(self._populate_table)
        toolbar.addWidget(self.cmb_filter)

        export_icon = ThemeManager.get_vector_icon("export", self._palette.text_primary, 14)

        self.btn_export_csv = QPushButton(LocalizationManager.get("btn_export_csv"))
        self.btn_export_csv.setIcon(export_icon)
        self.btn_export_csv.setIconSize(QSize(14, 14))
        self.btn_export_csv.clicked.connect(self._on_export_csv_clicked)
        toolbar.addWidget(self.btn_export_csv)

        self.btn_export_json = QPushButton(LocalizationManager.get("btn_export_json"))
        self.btn_export_json.setIcon(export_icon)
        self.btn_export_json.setIconSize(QSize(14, 14))
        self.btn_export_json.clicked.connect(self._on_export_json_clicked)
        toolbar.addWidget(self.btn_export_json)

        layout.addLayout(toolbar)

        # Tabla (6 columnas incluyendo Detalles/Motivo)
        self.table = QTableWidget()
        self.table.setColumnCount(6)
        self.table.setHorizontalHeaderLabels([
            LocalizationManager.get("history_col_datetime"),
            LocalizationManager.get("history_col_action"),
            LocalizationManager.get("history_col_mode"),
            LocalizationManager.get("history_col_process"),
            LocalizationManager.get("history_col_reason"),
            LocalizationManager.get("history_col_status"),
        ])

        header = self.table.horizontalHeader()
        header.setSectionResizeMode(0, QHeaderView.ResizeMode.ResizeToContents)
        header.setSectionResizeMode(1, QHeaderView.ResizeMode.ResizeToContents)
        header.setSectionResizeMode(2, QHeaderView.ResizeMode.ResizeToContents)
        header.setSectionResizeMode(3, QHeaderView.ResizeMode.Stretch)
        header.setSectionResizeMode(4, QHeaderView.ResizeMode.Stretch)
        header.setSectionResizeMode(5, QHeaderView.ResizeMode.ResizeToContents)

        self.table.verticalHeader().setVisible(False)
        self.table.setSelectionBehavior(QTableWidget.SelectionBehavior.SelectRows)
        self.table.setAlternatingRowColors(True)
        self.table.setEditTriggers(QTableWidget.EditTrigger.NoEditTriggers)
        layout.addWidget(self.table, 1)

        # Pie: contador + botones
        footer_layout = QHBoxLayout()
        footer_layout.setSpacing(10)

        self.count_label = QLabel()
        self.count_label.setObjectName("dialogDescription")
        footer_layout.addWidget(self.count_label)
        footer_layout.addStretch()

        if self._on_clear is not None:
            self.btn_clear = QPushButton(LocalizationManager.get("history_btn_clear"))
            self.btn_clear.setIcon(
                ThemeManager.get_vector_icon("delete", self._palette.text_primary, 14)
            )
            self.btn_clear.setIconSize(QSize(14, 14))
            self.btn_clear.clicked.connect(self._on_clear_clicked)
            footer_layout.addWidget(self.btn_clear)

        btn_close = QPushButton(LocalizationManager.get("dialog_btn_close"))
        btn_close.setDefault(True)
        btn_close.clicked.connect(self.accept)
        footer_layout.addWidget(btn_close)

        layout.addLayout(footer_layout)

    @staticmethod
    def _resolve_reason(reason: str) -> str:
        """Traduce `reason` si corresponde a una clave i18n; si no, lo muestra tal cual."""
        if not reason:
            return "-"
        translated = LocalizationManager.get(reason)
        return translated

    def _filtered_entries(self) -> List[HistoryEntry]:
        query = self.txt_search.text().strip().lower()
        only_errors = self.cmb_filter.currentData() == "errors"

        result: List[HistoryEntry] = []
        for entry in self._entries:
            if only_errors and entry.completed:
                continue
            if query:
                action_text = LocalizationManager.get(entry.get_action_key())
                trigger_text = LocalizationManager.get(entry.get_trigger_key())
                reason_text = self._resolve_reason(entry.reason)
                haystack = " ".join([
                    entry.get_formatted_timestamp(),
                    action_text,
                    trigger_text,
                    entry.monitored_process or "",
                    reason_text,
                    entry.error_message or "",
                ]).lower()
                if query not in haystack:
                    continue
            result.append(entry)
        return result

    def _populate_table(self):
        """Llena la tabla con las entradas filtradas del historial."""
        entries = self._filtered_entries()
        self.table.setRowCount(len(entries))

        ok_icon = ThemeManager.get_vector_icon("check", self._palette.success, 14)
        err_icon = ThemeManager.get_vector_icon("error", self._palette.danger, 14)

        for row, entry in enumerate(entries):
            self.table.setItem(row, 0, QTableWidgetItem(entry.get_formatted_timestamp()))
            self.table.setItem(row, 1, QTableWidgetItem(LocalizationManager.get(entry.get_action_key())))
            self.table.setItem(row, 2, QTableWidgetItem(LocalizationManager.get(entry.get_trigger_key())))
            self.table.setItem(row, 3, QTableWidgetItem(entry.monitored_process or "-"))
            self.table.setItem(row, 4, QTableWidgetItem(self._resolve_reason(entry.reason)))

            if entry.completed:
                status_item = QTableWidgetItem(ok_icon, LocalizationManager.get("history_status_completed"))
            else:
                err_text = entry.error_message or LocalizationManager.get("err_title")
                status_item = QTableWidgetItem(
                    err_icon,
                    LocalizationManager.get("history_status_error").format(err_text),
                )
            self.table.setItem(row, 5, status_item)

        self.count_label.setText(LocalizationManager.get("history_total_count").format(len(entries)))

    def _on_export_csv_clicked(self):
        path, _ = QFileDialog.getSaveFileName(
            self,
            LocalizationManager.get("btn_export_csv"),
            "powersloth_history.csv",
            "CSV (*.csv)",
        )
        if not path:
            return
        self.export_csv_requested.emit(path)
        if self._on_export_csv is not None:
            try:
                self._on_export_csv(path)
                QMessageBox.information(
                    self,
                    LocalizationManager.get("history_title"),
                    LocalizationManager.get("export_success").format(path),
                )
            except Exception as exc:
                QMessageBox.critical(self, LocalizationManager.get("err_title"), str(exc))

    def _on_export_json_clicked(self):
        path, _ = QFileDialog.getSaveFileName(
            self,
            LocalizationManager.get("btn_export_json"),
            "powersloth_history.json",
            "JSON (*.json)",
        )
        if not path:
            return
        self.export_json_requested.emit(path)
        if self._on_export_json is not None:
            try:
                self._on_export_json(path)
                QMessageBox.information(
                    self,
                    LocalizationManager.get("history_title"),
                    LocalizationManager.get("export_success").format(path),
                )
            except Exception as exc:
                QMessageBox.critical(self, LocalizationManager.get("err_title"), str(exc))

    def _on_clear_clicked(self):
        """Handler para limpiar el historial."""
        reply = QMessageBox.question(
            self,
            LocalizationManager.get("history_confirm_clear_title"),
            LocalizationManager.get("history_confirm_clear_msg"),
            QMessageBox.StandardButton.Yes | QMessageBox.StandardButton.No,
        )

        if reply == QMessageBox.StandardButton.Yes:
            self.clear_requested.emit()
            if self._on_clear is not None:
                self._on_clear()
            self._entries = []
            self._populate_table()
            QMessageBox.information(
                self,
                LocalizationManager.get("history_title"),
                LocalizationManager.get("history_cleared_msg"),
            )
