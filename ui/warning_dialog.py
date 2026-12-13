# -*- coding: utf-8 -*-
"""
Diálogo de advertencia final antes de ejecutar la acción de energía.
Cuenta atrás monotónica siempre visible al frente con foco seguro en Cancelar.
"""

import math
import time
from typing import Optional

from PyQt6.QtCore import QSize, Qt, QTimer
from PyQt6.QtGui import QFont
from PyQt6.QtWidgets import (
    QDialog,
    QHBoxLayout,
    QLabel,
    QProgressBar,
    QPushButton,
    QVBoxLayout,
)

from managers.localization_manager import LocalizationManager
from managers.theme_manager import ColorPalette, ThemeManager


class WarningDialog(QDialog):
    """
    Diálogo de cuenta regresiva final antes de ejecutar la acción.
    Da al usuario `timeout_seconds` segundos (por defecto 30) para cancelar.
    """

    def __init__(
        self,
        action_name: str,
        parent=None,
        palette: Optional[ColorPalette] = None,
        timeout_seconds: int = 30,
    ):
        super().__init__(parent)
        self.setAttribute(Qt.WidgetAttribute.WA_DeleteOnClose)

        self.action_name = action_name
        self._palette = palette or ThemeManager.DARK_THEME
        self._timeout_seconds = max(1, int(timeout_seconds))
        self.seconds_left = self._timeout_seconds
        self._deadline: Optional[float] = None
        self._progress_resolution = 10  # 10 pasos por segundo para barra suave

        # Timer hijo de self para limpieza garantizada
        self.countdown_timer = QTimer(self)
        self.countdown_timer.setInterval(200)
        self.countdown_timer.timeout.connect(self._on_countdown_tick)

        self._setup_ui()

    def _setup_ui(self):
        """Configura la interfaz del diálogo."""
        self.setWindowTitle(LocalizationManager.get("warning_title"))
        self.setMinimumWidth(380)
        self.setModal(True)

        # Siempre encima y sin botón X para evitar cierres accidentales ambiguos
        self.setWindowFlags(
            Qt.WindowType.Dialog
            | Qt.WindowType.CustomizeWindowHint
            | Qt.WindowType.WindowTitleHint
            | Qt.WindowType.WindowStaysOnTopHint
        )

        if self.parent() and hasattr(self.parent(), "get_app_icon"):
            app_icon = self.parent().get_app_icon()
            if app_icon and not app_icon.isNull():
                self.setWindowIcon(app_icon)

        main_layout = QVBoxLayout(self)
        main_layout.setSpacing(14)
        main_layout.setContentsMargins(20, 18, 20, 18)

        # Cabecera con icono vectorial de advertencia + mensaje
        header_layout = QHBoxLayout()
        header_layout.setSpacing(14)

        lbl_icon = QLabel()
        warn_icon = ThemeManager.get_vector_icon("warning", self._palette.danger, 40)
        lbl_icon.setPixmap(warn_icon.pixmap(QSize(40, 40)))
        lbl_icon.setFixedSize(44, 44)
        lbl_icon.setAlignment(Qt.AlignmentFlag.AlignCenter)
        header_layout.addWidget(lbl_icon)

        self.lbl_message = QLabel()
        self.lbl_message.setAlignment(Qt.AlignmentFlag.AlignLeft | Qt.AlignmentFlag.AlignVCenter)
        self.lbl_message.setFont(QFont("Segoe UI", 11, QFont.Weight.Bold))
        self.lbl_message.setWordWrap(True)
        self._update_message()
        header_layout.addWidget(self.lbl_message, 1)

        main_layout.addLayout(header_layout)

        # Barra de progreso de urgencia
        self.progress_bar = QProgressBar()
        self.progress_bar.setProperty("state", "danger")
        self.progress_bar.setTextVisible(False)
        self.progress_bar.setRange(0, self._timeout_seconds * self._progress_resolution)
        self.progress_bar.setValue(self._timeout_seconds * self._progress_resolution)
        self.progress_bar.setFixedHeight(10)
        self.progress_bar.style().unpolish(self.progress_bar)
        self.progress_bar.style().polish(self.progress_bar)
        main_layout.addWidget(self.progress_bar)

        # Botón Cancelar con foco inicial (seguridad: Enter/Espacio cancelan)
        self.btn_cancel = QPushButton(LocalizationManager.get("warning_cancel"))
        self.btn_cancel.setObjectName("btnDanger")
        self.btn_cancel.setMinimumSize(160, 38)
        self.btn_cancel.setFont(QFont("Segoe UI", 10, QFont.Weight.Bold))
        self.btn_cancel.setDefault(True)
        self.btn_cancel.setAutoDefault(True)
        self.btn_cancel.clicked.connect(self._on_cancel_clicked)

        btn_layout = QHBoxLayout()
        btn_layout.addStretch()
        btn_layout.addWidget(self.btn_cancel)
        btn_layout.addStretch()
        main_layout.addLayout(btn_layout)

        self.adjustSize()

    def showEvent(self, event):
        """Inicia la cuenta atrás monotónica y fuerza foco al frente al mostrarse."""
        super().showEvent(event)
        if self._deadline is None:
            self._deadline = time.monotonic() + self._timeout_seconds
            self.countdown_timer.start()
        self.raise_()
        self.activateWindow()
        self.btn_cancel.setFocus()

    def _update_message(self):
        """Actualiza el mensaje con los segundos restantes."""
        message = LocalizationManager.get("warning_text").format(
            self.action_name.upper(),
            self.seconds_left,
        )
        self.lbl_message.setText(message)

    def _on_countdown_tick(self):
        """Actualiza la cuenta regresiva usando reloj monotónico sin deriva."""
        if self._deadline is None:
            return

        remaining = self._deadline - time.monotonic()
        if remaining <= 0.0:
            self.seconds_left = 0
            self.progress_bar.setValue(0)
            self.countdown_timer.stop()
            self.accept()
            return

        new_secs = max(1, int(math.ceil(remaining)))
        if new_secs != self.seconds_left:
            self.seconds_left = new_secs
            self._update_message()

        self.progress_bar.setValue(max(0, int(round(remaining * self._progress_resolution))))

    def _on_cancel_clicked(self):
        """Callback cuando el usuario cancela la acción."""
        self.countdown_timer.stop()
        self.reject()

    def done(self, result: int):
        """Detiene siempre el timer al cerrar (cubre Esc, reject, accept y close)."""
        self.countdown_timer.stop()
        super().done(result)

    def closeEvent(self, event):
        """Limpia el timer al cerrar la ventana."""
        self.countdown_timer.stop()
        super().closeEvent(event)
