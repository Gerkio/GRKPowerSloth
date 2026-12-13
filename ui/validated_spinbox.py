# -*- coding: utf-8 -*-
"""
Widget SpinBox personalizado con validación visual no intrusiva.
Permite escribir valores fuera de rango y muestra feedback visual localizado.
"""

from PyQt6.QtCore import QPoint
from PyQt6.QtGui import QValidator
from PyQt6.QtWidgets import QSpinBox, QToolTip

from managers.localization_manager import LocalizationManager


class ValidatedSpinBox(QSpinBox):
    """
    SpinBox personalizado que permite entrada libre y valida visualmente.

    Características:
    - Permite escribir dígitos ASCII fuera de rango temporalmente
    - Muestra borde de error mediante propiedad dinámica QSS `[error="true"]`
    - Muestra tooltip temporal localizado con el límite permitido
    - Corrige automáticamente el valor al perder el foco
    """

    def __init__(self, parent=None):
        super().__init__(parent)
        self._is_error_state = False
        self.lineEdit().textEdited.connect(self._on_text_edited)

    def _on_text_edited(self, text: str):
        """Handler cuando el usuario edita el texto manualmente."""
        try:
            value = int(text) if text else 0

            if value > self.maximum():
                msg = LocalizationManager.get("spin_max_tooltip").format(self.maximum())
                self._show_error(msg)
            elif value < self.minimum():
                msg = LocalizationManager.get("spin_min_tooltip").format(self.minimum())
                self._show_error(msg)
            else:
                self._clear_error()
        except ValueError:
            pass

    def _show_error(self, message: str):
        """Muestra el estado de error con borde resaltado y tooltip localizado."""
        if not self._is_error_state:
            self._is_error_state = True
            self._apply_error_style()

        global_pos = self.mapToGlobal(QPoint(0, self.height() + 5))
        QToolTip.showText(global_pos, message, self, self.rect(), 2000)

    def _apply_error_style(self):
        """Aplica el estilo visual de error usando propiedades dinámicas de Qt."""
        self.setProperty("error", True)
        self.style().unpolish(self)
        self.style().polish(self)

    def _clear_error(self):
        """Limpia el estado de error y oculta el tooltip si estaba activo."""
        if self._is_error_state:
            self._is_error_state = False
            self.setProperty("error", False)
            self.style().unpolish(self)
            self.style().polish(self)
            QToolTip.hideText()

    def focusOutEvent(self, event):
        """Override: corregir valor al perder el foco."""
        text = self.lineEdit().text()
        try:
            value = int(text) if text else 0

            if value > self.maximum():
                self.setValue(self.maximum())
            elif value < self.minimum():
                self.setValue(self.minimum())
            else:
                self.setValue(value)

            self._clear_error()
        except ValueError:
            self.setValue(self.minimum())
            self._clear_error()

        super().focusOutEvent(event)

    def validate(self, text: str, pos: int):
        """
        Override: validación permisiva que acepta solo dígitos ASCII (0-9)
        para permitir escribir temporalmente valores fuera de rango.
        """
        if not text:
            return (QValidator.State.Intermediate, text, pos)

        if text.isascii() and text.isdigit():
            return (QValidator.State.Acceptable, text, pos)

        return (QValidator.State.Invalid, text, pos)
