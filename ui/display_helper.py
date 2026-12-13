# -*- coding: utf-8 -*-
"""
Utilidades de visualización para UI HiDPI en PyQt6.
Qt 6 con PassThrough DPI scaling escala automáticamente los píxeles lógicos
según la configuración de pantalla de Windows, evitando reducciones artificiales
que recortan texto en laptops 1080p al 125%/150% DPI.
"""

from typing import Tuple
from PyQt6.QtWidgets import QApplication


class DisplayHelper:
    """
    Utilidad ligera para consultar resolución lógica y calcular medidas consistentes.
    """

    SCALE_NORMAL = 1.0

    @classmethod
    def get_screen_size(cls) -> Tuple[int, int]:
        """Obtiene el tamaño lógico disponible de la pantalla principal."""
        app = QApplication.instance()
        if app:
            screen = app.primaryScreen()
            if screen:
                geometry = screen.availableGeometry()
                return (geometry.width(), geometry.height())
        return (1920, 1080)

    @classmethod
    def get_scale_factor(cls) -> float:
        """
        Retorna el factor de escala lógico (1.0).
        Qt 6 con HighDpiScaleFactorRoundingPolicy.PassThrough gestiona el
        escalado DPI nativo de Windows sin necesidad de multiplicar dimensiones.
        """
        return cls.SCALE_NORMAL

    @classmethod
    def scale_value(cls, value: int) -> int:
        """Escala un valor entero según el factor de escala lógico."""
        return int(round(value * cls.get_scale_factor()))

    @classmethod
    def get_spacing(cls, base_spacing: int = 10) -> int:
        """Calcula el espaciado entre controles."""
        return max(4, cls.scale_value(base_spacing))

    @classmethod
    def get_padding(cls, base_padding: int = 10) -> int:
        """Calcula el padding de márgenes."""
        return max(4, cls.scale_value(base_padding))
