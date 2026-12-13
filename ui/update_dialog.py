# -*- coding: utf-8 -*-
"""
Diálogo de actualización OTA (MVP puro, desacoplado de UpdateManager).
Muestra novedades en Markdown seguro y el progreso de descarga.
"""

import re
from typing import Optional

from PyQt6.QtCore import QSize, Qt, QUrl, pyqtSignal
from PyQt6.QtWidgets import (
    QDialog,
    QHBoxLayout,
    QLabel,
    QMessageBox,
    QProgressBar,
    QPushButton,
    QTextBrowser,
    QVBoxLayout,
)

from managers.localization_manager import LocalizationManager
from managers.theme_manager import ColorPalette, ThemeManager


_HTML_TAG_RE = re.compile(r"</?[a-zA-Z][^>]*>")


class _SafeChangelogBrowser(QTextBrowser):
    """QTextBrowser que bloquea la carga automática de recursos remotos (imágenes/CSS)."""

    def loadResource(self, resource_type: int, url: QUrl):
        if url.scheme().lower() in ("http", "https", "ftp", "file"):
            return None
        return super().loadResource(resource_type, url)


def _sanitize_markdown_notes(raw_notes: str) -> str:
    """Escapa etiquetas HTML crudas preservando el formato Markdown legítimo."""
    if not raw_notes or not raw_notes.strip():
        return LocalizationManager.get("update_no_notes")
    return _HTML_TAG_RE.sub(
        lambda m: m.group(0).replace("<", "&lt;").replace(">", "&gt;"),
        raw_notes,
    )


class UpdateDialog(QDialog):
    """
    Vista pura del diálogo de actualización OTA.
    Comunica todas las acciones mediante señales al Presentador.
    """

    install_requested = pyqtSignal()
    cancel_requested = pyqtSignal()
    restart_requested = pyqtSignal()

    def __init__(
        self,
        version: str,
        changelog: str,
        parent=None,
        palette: Optional[ColorPalette] = None,
    ):
        super().__init__(parent)
        self.setAttribute(Qt.WidgetAttribute.WA_DeleteOnClose)

        self._version = version
        self._changelog = changelog or ""
        self._palette = palette or ThemeManager.DARK_THEME
        self._is_downloading = False

        self._setup_ui()

    def _setup_ui(self):
        self.setWindowTitle(LocalizationManager.get("update_dialog_title"))
        self.setMinimumSize(420, 340)
        self.setModal(True)

        if self.parent() and hasattr(self.parent(), "get_app_icon"):
            app_icon = self.parent().get_app_icon()
            if app_icon and not app_icon.isNull():
                self.setWindowIcon(app_icon)

        layout = QVBoxLayout(self)
        layout.setSpacing(12)
        layout.setContentsMargins(18, 16, 18, 16)

        # Cabecera
        lbl_title = QLabel(LocalizationManager.get("update_new_version").format(self._version))
        lbl_title.setObjectName("updateDialogTitle")
        lbl_title.setWordWrap(True)
        layout.addWidget(lbl_title)

        # Changelog en Markdown sanitizado (sin inyección HTML ni carga de imágenes remotas)
        self.txt_changelog = _SafeChangelogBrowser()
        self.txt_changelog.setOpenExternalLinks(True)
        header = LocalizationManager.get("update_changelog_header")
        safe_notes = _sanitize_markdown_notes(self._changelog)
        self.txt_changelog.setMarkdown(f"### {header}\n\n{safe_notes}")
        layout.addWidget(self.txt_changelog, 1)

        # Estado y progreso
        self.lbl_status = QLabel(LocalizationManager.get("update_question"))
        self.lbl_status.setWordWrap(True)
        layout.addWidget(self.lbl_status)

        self.progress_bar = QProgressBar()
        self.progress_bar.setRange(0, 100)
        self.progress_bar.setValue(0)
        self.progress_bar.setVisible(False)
        layout.addWidget(self.progress_bar)

        # Botones (Cancelar permanece habilitado durante la descarga)
        btn_layout = QHBoxLayout()
        btn_layout.setSpacing(10)
        btn_layout.addStretch()

        self.btn_cancel = QPushButton(LocalizationManager.get("dialog_btn_cancel"))
        self.btn_cancel.clicked.connect(self.reject)
        btn_layout.addWidget(self.btn_cancel)

        self.btn_update = QPushButton(LocalizationManager.get("update_btn_install"))
        self.btn_update.setObjectName("updateDialogPrimary")
        self.btn_update.setIcon(
            ThemeManager.get_vector_icon("refresh", self._palette.text_on_accent, 14)
        )
        self.btn_update.setIconSize(QSize(14, 14))
        self.btn_update.setDefault(True)
        self.btn_update.clicked.connect(self._on_install_clicked)
        btn_layout.addWidget(self.btn_update)

        layout.addLayout(btn_layout)

    def _on_install_clicked(self):
        """Solicita al Presentador iniciar la descarga manteniendo Cancelar activo."""
        self._is_downloading = True
        self.btn_update.setEnabled(False)
        self.btn_cancel.setEnabled(True)
        self.progress_bar.setValue(0)
        self.progress_bar.setVisible(True)
        self.lbl_status.setText(LocalizationManager.get("update_status_downloading"))
        self.install_requested.emit()

    # ===== SLOTS PÚBLICOS PARA EL PRESENTADOR =====

    def set_download_progress(self, percent: int):
        """Actualiza el porcentaje de la barra de progreso."""
        self.progress_bar.setValue(max(0, min(100, int(percent))))

    def on_download_finished(self, success: bool, message: str):
        """Notifica al usuario el resultado de la descarga."""
        self._is_downloading = False

        if message == "cancelled":
            return

        if success:
            self.lbl_status.setText(LocalizationManager.get("update_status_completed"))
            self.progress_bar.setValue(100)

            reply = QMessageBox.question(
                self,
                LocalizationManager.get("update_dlg_restart_title"),
                LocalizationManager.get("update_dlg_restart_msg"),
                QMessageBox.StandardButton.Yes | QMessageBox.StandardButton.No,
            )

            if reply == QMessageBox.StandardButton.Yes:
                self.restart_requested.emit()
            self.accept()
        else:
            self.lbl_status.setText(LocalizationManager.get("update_status_error"))
            QMessageBox.critical(
                self,
                LocalizationManager.get("update_dlg_error_title"),
                LocalizationManager.get("update_dlg_error_msg").format(message),
            )
            self.btn_update.setEnabled(True)
            self.btn_cancel.setEnabled(True)

    def _emit_cancel_if_downloading(self):
        if self._is_downloading:
            self._is_downloading = False
            self.cancel_requested.emit()

    def reject(self):
        """Cubre botón Cancelar y tecla Escape durante la descarga."""
        self._emit_cancel_if_downloading()
        super().reject()

    def done(self, result: int):
        """Asegura cancelación limpia ante cualquier cierre del diálogo."""
        if result == int(QDialog.DialogCode.Rejected):
            self._emit_cancel_if_downloading()
        super().done(result)

    def closeEvent(self, event):
        """Asegura cancelación limpia al cerrar con el botón X."""
        self._emit_cancel_if_downloading()
        super().closeEvent(event)
