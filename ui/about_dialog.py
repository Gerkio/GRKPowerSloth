# -*- coding: utf-8 -*-
"""
Diálogo Acerca de (AboutDialog).
Muestra versión unificada, créditos y botón para copiar diagnóstico al portapapeles.
"""

import os
import sys
from pathlib import Path
from typing import Callable, Optional

from PyQt6.QtCore import QSize, Qt, QTimer, pyqtSignal
from PyQt6.QtGui import QFont, QIcon
from PyQt6.QtWidgets import (
    QApplication,
    QDialog,
    QHBoxLayout,
    QLabel,
    QPushButton,
    QVBoxLayout,
)

from managers.localization_manager import LocalizationManager
from managers.theme_manager import ColorPalette, ThemeManager
from models.version import APP_NAME, APP_VERSION


class AboutDialog(QDialog):
    """
    Diálogo que muestra información de la aplicación y herramientas de diagnóstico.
    """

    copy_diagnostics_requested = pyqtSignal()

    def __init__(
        self,
        parent=None,
        palette: Optional[ColorPalette] = None,
        diagnostics_provider: Optional[Callable[[], str]] = None,
    ):
        super().__init__(parent)
        self.setAttribute(Qt.WidgetAttribute.WA_DeleteOnClose)

        self._palette = palette or ThemeManager.DARK_THEME
        self._diagnostics_provider = diagnostics_provider
        self._feedback_timer = QTimer(self)
        self._feedback_timer.setSingleShot(True)
        self._feedback_timer.timeout.connect(self._clear_feedback)

        self._setup_ui()

    def _resolve_fallback_icon(self) -> Optional[QIcon]:
        base = Path(getattr(sys, "_MEIPASS", Path(__file__).resolve().parent.parent))
        icon_path = base / "app_icon.ico"
        if icon_path.exists():
            return QIcon(str(icon_path))
        return None

    def _setup_ui(self):
        """Configura la interfaz del diálogo con tamaño dinámico HiDPI."""
        self.setWindowTitle(LocalizationManager.get("about_title"))
        self.setMinimumWidth(380)
        self.setModal(True)

        main_layout = QVBoxLayout(self)
        main_layout.setSpacing(14)
        main_layout.setContentsMargins(20, 18, 20, 18)

        # Encabezado con icono y título
        header_layout = QHBoxLayout()
        header_layout.setSpacing(14)

        app_icon = None
        if self.parent() and hasattr(self.parent(), "get_app_icon"):
            app_icon = self.parent().get_app_icon()
        if not app_icon or app_icon.isNull():
            app_icon = self._resolve_fallback_icon()

        if app_icon and not app_icon.isNull():
            self.setWindowIcon(app_icon)
            lbl_icon = QLabel()
            lbl_icon.setPixmap(app_icon.pixmap(QSize(64, 64)))
            lbl_icon.setFixedSize(70, 70)
            lbl_icon.setAlignment(Qt.AlignmentFlag.AlignCenter)
            header_layout.addWidget(lbl_icon)

        title_layout = QVBoxLayout()
        title_layout.setSpacing(4)

        lbl_title = QLabel(APP_NAME)
        lbl_title.setFont(QFont("Segoe UI", 17, QFont.Weight.Bold))

        version_text = LocalizationManager.get("about_version").format(APP_VERSION)
        lbl_version = QLabel(version_text)
        lbl_version.setObjectName("dialogDescription")

        title_layout.addWidget(lbl_title)
        title_layout.addWidget(lbl_version)
        title_layout.addStretch()

        header_layout.addLayout(title_layout, 1)
        main_layout.addLayout(header_layout)

        # Información de desarrollo
        info_layout = QVBoxLayout()
        info_layout.setSpacing(6)

        lbl_dev = QLabel(LocalizationManager.get("about_dev"))
        lbl_tech = QLabel(LocalizationManager.get("about_tech"))
        lbl_date = QLabel(LocalizationManager.get("about_date"))

        for lbl in (lbl_dev, lbl_tech, lbl_date):
            lbl.setWordWrap(True)
            info_layout.addWidget(lbl)

        main_layout.addLayout(info_layout)

        # Feedback discreto al copiar diagnóstico
        self.lbl_feedback = QLabel("")
        self.lbl_feedback.setObjectName("dialogDescription")
        self.lbl_feedback.setVisible(False)
        main_layout.addWidget(self.lbl_feedback)

        # Barra inferior de botones
        btn_layout = QHBoxLayout()
        btn_layout.setSpacing(10)

        self.btn_copy_diagnostics = QPushButton(LocalizationManager.get("btn_copy_diagnostics"))
        self.btn_copy_diagnostics.setIcon(
            ThemeManager.get_vector_icon("copy", self._palette.text_primary, 14)
        )
        self.btn_copy_diagnostics.setIconSize(QSize(14, 14))
        self.btn_copy_diagnostics.clicked.connect(self._on_copy_diagnostics_clicked)
        btn_layout.addWidget(self.btn_copy_diagnostics)

        btn_layout.addStretch()

        self.btn_ok = QPushButton(LocalizationManager.get("btn_ok"))
        self.btn_ok.setMinimumWidth(90)
        self.btn_ok.setDefault(True)
        self.btn_ok.clicked.connect(self.accept)
        btn_layout.addWidget(self.btn_ok)

        main_layout.addLayout(btn_layout)
        self.adjustSize()

    def _on_copy_diagnostics_clicked(self):
        """Copia el resumen de diagnóstico al portapapeles y emite señal."""
        self.copy_diagnostics_requested.emit()
        if self._diagnostics_provider is not None:
            try:
                text = self._diagnostics_provider()
            except Exception as exc:
                text = f"{APP_NAME} v{APP_VERSION} ({os.name}) - diagnostics error: {exc}"
            clipboard = QApplication.clipboard()
            if clipboard is not None:
                clipboard.setText(text)
            self.show_diagnostics_copied()

    def show_diagnostics_copied(self):
        """Muestra confirmación breve de diagnóstico copiado."""
        self.lbl_feedback.setText(LocalizationManager.get("diagnostics_copied"))
        self.lbl_feedback.setVisible(True)
        self._feedback_timer.start(2500)

    def _clear_feedback(self):
        self.lbl_feedback.setVisible(False)
        self.lbl_feedback.setText("")
