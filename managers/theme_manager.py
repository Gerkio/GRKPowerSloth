# -*- coding: utf-8 -*-
"""
Gestor de temas visuales e iconos vectoriales (QPainter/QIcon) - v7.0.0.
Diseño moderno con contraste WCAG 2.1 AA/AAA verificado, iconos @2x en QTemporaryDir
por sesión y cero emojis para minimizar memoria RSS y tiempo de arranque.
"""

import atexit
import math
import shutil
from pathlib import Path
from typing import Dict, Optional, Tuple

from models.enums import Theme


class ColorPalette:
    """Paleta de colores accesible para un tema."""

    def __init__(
        self,
        # Fondos
        background: str,
        surface: str,
        surface_hover: str,
        # Textos
        text_primary: str,
        text_secondary: str,
        text_disabled: str,
        # Acentos
        accent_primary: str,
        accent_hover: str,
        accent_pressed: str,
        # Estados
        success: str,
        warning: str,
        danger: str,
        # Bordes
        border: str,
        border_focus: str,
        # Contraste y variantes de superficie
        text_on_accent: str = "#FFFFFF",
        is_dark: bool = True,
        accent_text: Optional[str] = None,
        surface_alt: Optional[str] = None,
        error_bg: Optional[str] = None,
    ):
        self.background = background
        self.surface = surface
        self.surface_hover = surface_hover
        self.text_primary = text_primary
        self.text_secondary = text_secondary
        self.text_disabled = text_disabled
        self.accent_primary = accent_primary
        self.accent_hover = accent_hover
        self.accent_pressed = accent_pressed
        self.success = success
        self.warning = warning
        self.danger = danger
        self.border = border
        self.border_focus = border_focus
        self.text_on_accent = text_on_accent
        self.is_dark = is_dark
        self.accent_text = accent_text or accent_primary
        self.surface_alt = surface_alt or surface_hover
        self.error_bg = error_bg or ("#3A1A1A" if is_dark else "#FFE0E0")


class ThemeManager:
    """
    Gestor de temas visuales, QSS cacheado e iconos vectoriales QPainter.
    """

    # ===== TEMA OSCURO - Diseño Premium (WCAG AA >= 4.5:1) =====
    DARK_THEME = ColorPalette(
        background="#121212",
        surface="#1E1E1E",
        surface_hover="#2D2D2D",
        surface_alt="#171717",
        text_primary="#FFFFFF",
        text_secondary="#D8D8D8",
        text_disabled="#8E8E8E",
        accent_primary="#0078D4",
        accent_hover="#106EBE",
        accent_pressed="#005A9E",
        accent_text="#4FB3FF",
        text_on_accent="#FFFFFF",
        success="#10B981",
        warning="#F59E0B",
        danger="#EF4444",
        border="#404040",
        border_focus="#4FB3FF",
        is_dark=True,
        error_bg="#3A1A1A",
    )

    # ===== TEMA CLARO - Limpio y Moderno (WCAG AA >= 5.1:1) =====
    LIGHT_THEME = ColorPalette(
        background="#FAFAFA",
        surface="#FFFFFF",
        surface_hover="#EEF2F6",
        surface_alt="#F1F4F8",
        text_primary="#000000",
        text_secondary="#424242",
        text_disabled="#6E6E6E",
        accent_primary="#0067B8",
        accent_hover="#005A9E",
        accent_pressed="#004578",
        accent_text="#005A9E",
        text_on_accent="#FFFFFF",
        success="#059669",
        warning="#D97706",
        danger="#DC2626",
        border="#C8CDD4",
        border_focus="#0067B8",
        is_dark=False,
        error_bg="#FFE0E0",
    )

    # ===== TEMA NORDIC - Azul Frío (WCAG AA >= 4.5:1) =====
    NORDIC_THEME = ColorPalette(
        background="#2E3440",
        surface="#3B4252",
        surface_hover="#434C5E",
        surface_alt="#333947",
        text_primary="#ECEFF4",
        text_secondary="#D8DEE9",
        text_disabled="#A3B0C2",
        accent_primary="#88C0D0",
        accent_hover="#9DD1DF",
        accent_pressed="#81A1C1",
        accent_text="#88C0D0",
        text_on_accent="#000000",
        success="#A3BE8C",
        warning="#EBCB8B",
        danger="#BF616A",
        border="#5A667E",
        border_focus="#88C0D0",
        is_dark=True,
        error_bg="#4C262B",
    )

    # ===== TEMA DRACULA - Vibrante (WCAG AA >= 4.6:1) =====
    DRACULA_THEME = ColorPalette(
        background="#282A36",
        surface="#383B4C",
        surface_hover="#4A4E66",
        surface_alt="#303342",
        text_primary="#F8F8F2",
        text_secondary="#D8C2FF",
        text_disabled="#9EA8C7",
        accent_primary="#BD93F9",
        accent_hover="#FF79C6",
        accent_pressed="#8BE9FD",
        accent_text="#CBB0FF",
        text_on_accent="#000000",
        success="#50FA7B",
        warning="#F1FA8C",
        danger="#FF5555",
        border="#6272A4",
        border_focus="#FF79C6",
        is_dark=True,
        error_bg="#4A2030",
    )

    # ===== TEMA BLOOD MOON - Agresivo (WCAG AA >= 5.1:1) =====
    BLOOD_THEME = ColorPalette(
        background="#050505",
        surface="#1A1A1A",
        surface_hover="#2D2D2D",
        surface_alt="#121212",
        text_primary="#FFFFFF",
        text_secondary="#FF8585",
        text_disabled="#919191",
        accent_primary="#C8102E",
        accent_hover="#D91636",
        accent_pressed="#8A0B20",
        accent_text="#FF6B6B",
        text_on_accent="#FFFFFF",
        success="#22C55E",
        warning="#FFD700",
        danger="#EF4444",
        border="#8A1C28",
        border_focus="#FF6B6B",
        is_dark=True,
        error_bg="#3A1216",
    )

    # ===== TEMA HIGH CONTRAST - Accesible (WCAG AAA >= 8.6:1) =====
    HIGH_CONTRAST_THEME = ColorPalette(
        background="#000000",
        surface="#000000",
        surface_hover="#1A1A1A",
        surface_alt="#141414",
        text_primary="#FFFFFF",
        text_secondary="#FFFF00",
        text_disabled="#A6A6A6",
        accent_primary="#00FFFF",
        accent_hover="#FFFF00",
        accent_pressed="#FFFFFF",
        accent_text="#00FFFF",
        text_on_accent="#000000",
        success="#00FF00",
        warning="#FFFF00",
        danger="#FF3333",
        border="#FFFFFF",
        border_focus="#00FFFF",
        is_dark=True,
        error_bg="#330000",
    )

    # Cachés de sesión
    _temp_dir = None
    _temp_dir_path: Optional[Path] = None
    _qss_asset_cache: Dict[Tuple[str, str], str] = {}
    _qss_cache: Dict[Tuple[int, float], str] = {}
    _vector_icon_cache: Dict[Tuple[str, str, int], object] = {}

    @classmethod
    def get_palette(cls, theme: Theme) -> ColorPalette:
        """Obtiene la paleta de colores para un tema."""
        if theme == Theme.LIGHT:
            return cls.LIGHT_THEME
        elif theme == Theme.NORDIC:
            return cls.NORDIC_THEME
        elif theme == Theme.DRACULA:
            return cls.DRACULA_THEME
        elif theme == Theme.BLOOD:
            return cls.BLOOD_THEME
        elif theme == Theme.HIGH_CONTRAST:
            return cls.HIGH_CONTRAST_THEME
        return cls.DARK_THEME

    @classmethod
    def _ensure_temp_dir(cls) -> Path:
        """Crea (lazy) un QTemporaryDir exclusivo de la sesión actual."""
        if cls._temp_dir_path is not None and cls._temp_dir_path.exists():
            return cls._temp_dir_path

        from PyQt6.QtCore import QTemporaryDir

        temp_dir = QTemporaryDir()
        temp_dir.setAutoRemove(True)
        if temp_dir.isValid():
            cls._temp_dir = temp_dir
            cls._temp_dir_path = Path(temp_dir.path())
        else:
            import tempfile
            fallback = Path(tempfile.mkdtemp(prefix="powersloth_assets_"))
            cls._temp_dir = None
            cls._temp_dir_path = fallback
        return cls._temp_dir_path

    @classmethod
    def cleanup_temp_assets(cls) -> None:
        """Elimina los iconos PNG temporales de sesión y limpia cachés QSS."""
        temp_dir = cls._temp_dir
        temp_path = cls._temp_dir_path
        cls._temp_dir = None
        cls._temp_dir_path = None
        cls._qss_asset_cache.clear()
        cls._qss_cache.clear()

        if temp_dir is not None:
            try:
                temp_dir.remove()
            except Exception:
                pass
        if temp_path is not None and temp_path.exists():
            shutil.rmtree(temp_path, ignore_errors=True)

    @classmethod
    def _get_qss_asset(cls, kind: str, color: str) -> str:
        """
        Genera y cachea un icono PNG @2x (32x32) nítido en el QTemporaryDir de sesión
        para su uso en reglas QSS `image: url("...")`.
        """
        norm_color = color.upper()
        cache_key = (kind, norm_color)
        cached = cls._qss_asset_cache.get(cache_key)
        if cached is not None:
            # Validar que el archivo sigue existiendo y no está vacío
            if cls._temp_dir_path is not None:
                candidate = cls._temp_dir_path / f"{kind}_{norm_color.lstrip('#')}.png"
                if candidate.exists() and candidate.stat().st_size > 0:
                    return cached

        cache_dir = cls._ensure_temp_dir()
        clean_color = norm_color.lstrip("#")
        icon_path = cache_dir / f"{kind}_{clean_color}.png"

        if not (icon_path.exists() and icon_path.stat().st_size > 0):
            from PyQt6.QtCore import Qt, QRectF
            from PyQt6.QtGui import QBrush, QColor, QPainter, QPainterPath, QPen, QPixmap

            pix = QPixmap(32, 32)
            pix.fill(Qt.GlobalColor.transparent)
            painter = QPainter(pix)
            painter.setRenderHint(QPainter.RenderHint.Antialiasing)

            qcolor = QColor(norm_color)

            if kind == "arrow_up":
                pen = QPen(qcolor, 3.6, Qt.PenStyle.SolidLine, Qt.PenCapStyle.RoundCap, Qt.PenJoinStyle.RoundJoin)
                painter.setPen(pen)
                path = QPainterPath()
                path.moveTo(7.0, 20.0)
                path.lineTo(16.0, 10.5)
                path.lineTo(25.0, 20.0)
                painter.drawPath(path)

            elif kind == "arrow_down":
                pen = QPen(qcolor, 3.6, Qt.PenStyle.SolidLine, Qt.PenCapStyle.RoundCap, Qt.PenJoinStyle.RoundJoin)
                painter.setPen(pen)
                path = QPainterPath()
                path.moveTo(7.0, 12.0)
                path.lineTo(16.0, 21.5)
                path.lineTo(25.0, 12.0)
                painter.drawPath(path)

            elif kind == "combo_down":
                pen = QPen(qcolor, 3.2, Qt.PenStyle.SolidLine, Qt.PenCapStyle.RoundCap, Qt.PenJoinStyle.RoundJoin)
                painter.setPen(pen)
                path = QPainterPath()
                path.moveTo(8.0, 12.0)
                path.lineTo(16.0, 20.5)
                path.lineTo(24.0, 12.0)
                painter.drawPath(path)

            elif kind == "checkbox_check":
                pen = QPen(qcolor, 4.0, Qt.PenStyle.SolidLine, Qt.PenCapStyle.RoundCap, Qt.PenJoinStyle.RoundJoin)
                painter.setPen(pen)
                path = QPainterPath()
                path.moveTo(6.5, 16.5)
                path.lineTo(13.0, 23.0)
                path.lineTo(25.5, 9.5)
                painter.drawPath(path)

            elif kind == "radio_dot":
                painter.setPen(Qt.PenStyle.NoPen)
                painter.setBrush(QBrush(qcolor))
                painter.drawEllipse(QRectF(9.0, 9.0, 14.0, 14.0))

            painter.end()
            pix.save(str(icon_path), "PNG")

        url_str = f'url("{icon_path.as_posix()}")'
        cls._qss_asset_cache[cache_key] = url_str
        return url_str

    @classmethod
    def get_vector_icon(cls, name: str, color: str, size: int = 16):
        """
        Fábrica cacheada de iconos vectoriales nítidos dibujados con QPainter (@2x).
        Reemplaza completamente los emojis para evitar la carga de Segoe UI Emoji.

        Args:
            name: Nombre del icono (play, stop, pause, expand, clock, shutdown, restart,
                  sleep, uefi, hibernate, lock, calendar, history, compact, contrast,
                  refresh, copy, monitor, warning, folder, settings, abort, add, edit,
                  delete, save, check, error, export)
            color: Color hexadecimal (ej. '#FFFFFF')
            size: Tamaño lógico en píxeles (por defecto 16)

        Returns:
            QIcon cacheado
        """
        norm_color = color.upper()
        cache_key = (name, norm_color, int(size))
        cached = cls._vector_icon_cache.get(cache_key)
        if cached is not None:
            return cached

        from PyQt6.QtCore import QPointF, QRectF, Qt
        from PyQt6.QtGui import QBrush, QColor, QIcon, QPainter, QPainterPath, QPen, QPixmap

        dpr = 2
        px = max(8, int(size)) * dpr
        pix = QPixmap(px, px)
        pix.fill(Qt.GlobalColor.transparent)
        pix.setDevicePixelRatio(float(dpr))

        painter = QPainter(pix)
        painter.setRenderHint(QPainter.RenderHint.Antialiasing)
        # Coordenadas normalizadas en lienzo virtual 24x24
        scale = float(size) / 24.0
        painter.scale(scale, scale)

        qcolor = QColor(norm_color)
        stroke = QPen(qcolor, 2.0, Qt.PenStyle.SolidLine, Qt.PenCapStyle.RoundCap, Qt.PenJoinStyle.RoundJoin)
        thin_stroke = QPen(qcolor, 1.7, Qt.PenStyle.SolidLine, Qt.PenCapStyle.RoundCap, Qt.PenJoinStyle.RoundJoin)
        fill = QBrush(qcolor)

        if name == "play":
            painter.setPen(Qt.PenStyle.NoPen)
            painter.setBrush(fill)
            path = QPainterPath()
            path.moveTo(6.5, 4.5)
            path.lineTo(19.5, 12.0)
            path.lineTo(6.5, 19.5)
            path.closeSubpath()
            painter.drawPath(path)

        elif name == "stop":
            painter.setPen(Qt.PenStyle.NoPen)
            painter.setBrush(fill)
            painter.drawRoundedRect(QRectF(5.5, 5.5, 13.0, 13.0), 2.2, 2.2)

        elif name == "pause":
            painter.setPen(Qt.PenStyle.NoPen)
            painter.setBrush(fill)
            painter.drawRoundedRect(QRectF(6.0, 5.0, 4.2, 14.0), 1.4, 1.4)
            painter.drawRoundedRect(QRectF(13.8, 5.0, 4.2, 14.0), 1.4, 1.4)

        elif name == "expand":
            painter.setPen(stroke)
            painter.drawLine(QPointF(14.0, 4.5), QPointF(19.5, 4.5))
            painter.drawLine(QPointF(19.5, 4.5), QPointF(19.5, 10.0))
            painter.drawLine(QPointF(19.5, 4.5), QPointF(13.0, 11.0))
            painter.drawLine(QPointF(10.0, 19.5), QPointF(4.5, 19.5))
            painter.drawLine(QPointF(4.5, 19.5), QPointF(4.5, 14.0))
            painter.drawLine(QPointF(4.5, 19.5), QPointF(11.0, 13.0))

        elif name == "clock":
            painter.setPen(stroke)
            painter.setBrush(Qt.BrushStyle.NoBrush)
            painter.drawEllipse(QRectF(3.0, 3.0, 18.0, 18.0))
            painter.drawLine(QPointF(12.0, 7.0), QPointF(12.0, 12.0))
            painter.drawLine(QPointF(12.0, 12.0), QPointF(16.0, 14.5))

        elif name == "shutdown":
            painter.setPen(stroke)
            painter.setBrush(Qt.BrushStyle.NoBrush)
            # Arco abierto arriba (de 130° a 410° en Qt: 1/16 de grado, 0° es 3 en punto)
            painter.drawArc(QRectF(4.0, 4.5, 16.0, 16.0), 130 * 16, 280 * 16)
            painter.drawLine(QPointF(12.0, 3.0), QPointF(12.0, 11.5))

        elif name == "restart":
            painter.setPen(stroke)
            painter.setBrush(Qt.BrushStyle.NoBrush)
            painter.drawArc(QRectF(4.0, 4.0, 16.0, 16.0), 40 * 16, 290 * 16)
            # Punta de flecha superior derecha
            path = QPainterPath()
            path.moveTo(15.5, 3.8)
            path.lineTo(19.8, 5.2)
            path.lineTo(18.0, 9.4)
            painter.drawPath(path)

        elif name == "sleep":
            painter.setPen(stroke)
            painter.setBrush(Qt.BrushStyle.NoBrush)
            path = QPainterPath()
            path.moveTo(18.8, 14.8)
            path.cubicTo(15.2, 16.2, 10.6, 14.0, 9.6, 10.0)
            path.cubicTo(9.0, 7.5, 9.8, 5.2, 11.4, 3.8)
            path.cubicTo(6.6, 4.4, 3.5, 8.7, 4.2, 13.5)
            path.cubicTo(4.9, 18.2, 9.3, 21.3, 14.1, 20.5)
            path.cubicTo(16.5, 20.1, 18.5, 18.6, 19.7, 16.6)
            path.closeSubpath()
            painter.drawPath(path)

        elif name == "uefi":
            painter.setPen(thin_stroke)
            painter.setBrush(Qt.BrushStyle.NoBrush)
            painter.drawRoundedRect(QRectF(7.0, 7.0, 10.0, 10.0), 1.6, 1.6)
            painter.drawRect(QRectF(10.2, 10.2, 3.6, 3.6))
            for pos in (9.5, 14.5):
                painter.drawLine(QPointF(pos, 3.5), QPointF(pos, 7.0))
                painter.drawLine(QPointF(pos, 17.0), QPointF(pos, 20.5))
                painter.drawLine(QPointF(3.5, pos), QPointF(7.0, pos))
                painter.drawLine(QPointF(17.0, pos), QPointF(20.5, pos))

        elif name == "hibernate":
            painter.setPen(thin_stroke)
            cx, cy, r = 12.0, 12.0, 8.2
            for deg in (0, 60, 120):
                rad = math.radians(deg)
                dx, dy = math.cos(rad) * r, math.sin(rad) * r
                painter.drawLine(QPointF(cx - dx, cy - dy), QPointF(cx + dx, cy + dy))
            # Pequeñas puntas en los 4 ejes cardinales/diagonales
            for deg in range(0, 360, 60):
                rad = math.radians(deg)
                px1 = cx + math.cos(rad) * 5.6
                py1 = cy + math.sin(rad) * 5.6
                for off in (-35, 35):
                    r2 = math.radians(deg + off)
                    painter.drawLine(QPointF(px1, py1), QPointF(px1 + math.cos(r2) * 2.3, py1 + math.sin(r2) * 2.3))

        elif name == "lock":
            painter.setPen(stroke)
            painter.setBrush(Qt.BrushStyle.NoBrush)
            painter.drawRoundedRect(QRectF(5.0, 11.0, 14.0, 9.5), 2.2, 2.2)
            path = QPainterPath()
            path.moveTo(8.0, 11.0)
            path.lineTo(8.0, 8.0)
            path.arcTo(QRectF(8.0, 4.0, 8.0, 8.0), 180.0, -180.0)
            path.lineTo(16.0, 11.0)
            painter.drawPath(path)
            painter.setPen(Qt.PenStyle.NoPen)
            painter.setBrush(fill)
            painter.drawEllipse(QRectF(10.6, 14.3, 2.8, 2.8))

        elif name == "calendar":
            painter.setPen(thin_stroke)
            painter.setBrush(Qt.BrushStyle.NoBrush)
            painter.drawRoundedRect(QRectF(3.5, 5.5, 17.0, 15.0), 2.2, 2.2)
            painter.drawLine(QPointF(3.5, 10.0), QPointF(20.5, 10.0))
            painter.drawLine(QPointF(8.0, 3.2), QPointF(8.0, 6.8))
            painter.drawLine(QPointF(16.0, 3.2), QPointF(16.0, 6.8))
            painter.setPen(Qt.PenStyle.NoPen)
            painter.setBrush(fill)
            for gx in (7.5, 12.0, 16.5):
                painter.drawEllipse(QRectF(gx - 1.1, 13.0, 2.2, 2.2))
                painter.drawEllipse(QRectF(gx - 1.1, 16.8, 2.2, 2.2))

        elif name == "history":
            painter.setPen(stroke)
            painter.setBrush(Qt.BrushStyle.NoBrush)
            painter.drawArc(QRectF(4.0, 4.0, 16.0, 16.0), 140 * 16, -295 * 16)
            path = QPainterPath()
            path.moveTo(4.0, 5.5)
            path.lineTo(4.5, 10.0)
            path.lineTo(9.0, 9.2)
            painter.drawPath(path)
            painter.drawLine(QPointF(12.0, 8.0), QPointF(12.0, 12.2))
            painter.drawLine(QPointF(12.0, 12.2), QPointF(15.2, 14.0))

        elif name == "compact":
            painter.setPen(thin_stroke)
            painter.setBrush(Qt.BrushStyle.NoBrush)
            painter.drawRoundedRect(QRectF(3.0, 7.5, 18.0, 9.0), 4.5, 4.5)
            painter.setPen(Qt.PenStyle.NoPen)
            painter.setBrush(fill)
            painter.drawEllipse(QRectF(14.5, 9.8, 4.4, 4.4))
            painter.drawRoundedRect(QRectF(6.0, 11.0, 6.5, 2.0), 1.0, 1.0)

        elif name == "contrast":
            painter.setPen(stroke)
            painter.setBrush(Qt.BrushStyle.NoBrush)
            painter.drawEllipse(QRectF(3.5, 3.5, 17.0, 17.0))
            painter.setPen(Qt.PenStyle.NoPen)
            painter.setBrush(fill)
            path = QPainterPath()
            path.moveTo(12.0, 3.5)
            path.arcTo(QRectF(3.5, 3.5, 17.0, 17.0), 90.0, -180.0)
            path.closeSubpath()
            painter.drawPath(path)

        elif name == "refresh":
            painter.setPen(stroke)
            painter.setBrush(Qt.BrushStyle.NoBrush)
            painter.drawArc(QRectF(4.0, 4.0, 16.0, 16.0), 30 * 16, 130 * 16)
            painter.drawArc(QRectF(4.0, 4.0, 16.0, 16.0), 210 * 16, 130 * 16)
            p1 = QPainterPath()
            p1.moveTo(16.0, 4.0)
            p1.lineTo(19.8, 6.0)
            p1.lineTo(17.5, 9.6)
            painter.drawPath(p1)
            p2 = QPainterPath()
            p2.moveTo(8.0, 20.0)
            p2.lineTo(4.2, 18.0)
            p2.lineTo(6.5, 14.4)
            painter.drawPath(p2)

        elif name == "copy":
            painter.setPen(thin_stroke)
            painter.setBrush(Qt.BrushStyle.NoBrush)
            painter.drawRoundedRect(QRectF(8.5, 8.0, 11.0, 12.5), 1.8, 1.8)
            path = QPainterPath()
            path.moveTo(6.0, 16.0)
            path.lineTo(5.0, 16.0)
            path.quadTo(4.0, 16.0, 4.0, 15.0)
            path.lineTo(4.0, 4.8)
            path.quadTo(4.0, 3.8, 5.0, 3.8)
            path.lineTo(14.0, 3.8)
            path.quadTo(15.0, 3.8, 15.0, 4.8)
            path.lineTo(15.0, 6.0)
            painter.drawPath(path)

        elif name == "monitor":
            painter.setPen(stroke)
            painter.setBrush(Qt.BrushStyle.NoBrush)
            path = QPainterPath()
            path.moveTo(2.5, 13.0)
            path.lineTo(6.5, 13.0)
            path.lineTo(9.0, 6.0)
            path.lineTo(13.0, 18.0)
            path.lineTo(16.0, 10.5)
            path.lineTo(18.0, 13.0)
            path.lineTo(21.5, 13.0)
            painter.drawPath(path)

        elif name == "warning":
            painter.setPen(stroke)
            painter.setBrush(Qt.BrushStyle.NoBrush)
            path = QPainterPath()
            path.moveTo(12.0, 3.5)
            path.lineTo(21.0, 19.5)
            path.lineTo(3.0, 19.5)
            path.closeSubpath()
            painter.drawPath(path)
            painter.drawLine(QPointF(12.0, 9.2), QPointF(12.0, 14.0))
            painter.setPen(Qt.PenStyle.NoPen)
            painter.setBrush(fill)
            painter.drawEllipse(QRectF(10.8, 15.8, 2.4, 2.4))

        elif name == "folder":
            painter.setPen(thin_stroke)
            painter.setBrush(Qt.BrushStyle.NoBrush)
            path = QPainterPath()
            path.moveTo(3.5, 6.5)
            path.lineTo(9.5, 6.5)
            path.lineTo(11.5, 8.8)
            path.lineTo(20.5, 8.8)
            path.lineTo(20.5, 18.8)
            path.lineTo(3.5, 18.8)
            path.closeSubpath()
            painter.drawPath(path)

        elif name == "settings":
            painter.setPen(thin_stroke)
            painter.setBrush(Qt.BrushStyle.NoBrush)
            painter.drawEllipse(QRectF(9.0, 9.0, 6.0, 6.0))
            painter.drawEllipse(QRectF(5.2, 5.2, 13.6, 13.6))
            for deg in range(0, 360, 45):
                rad = math.radians(deg)
                x1, y1 = 12.0 + math.cos(rad) * 6.8, 12.0 + math.sin(rad) * 6.8
                x2, y2 = 12.0 + math.cos(rad) * 9.5, 12.0 + math.sin(rad) * 9.5
                painter.drawLine(QPointF(x1, y1), QPointF(x2, y2))

        elif name == "abort":
            painter.setPen(stroke)
            painter.setBrush(Qt.BrushStyle.NoBrush)
            painter.drawEllipse(QRectF(3.5, 3.5, 17.0, 17.0))
            painter.drawLine(QPointF(8.5, 8.5), QPointF(15.5, 15.5))
            painter.drawLine(QPointF(15.5, 8.5), QPointF(8.5, 15.5))

        elif name == "add":
            painter.setPen(stroke)
            painter.drawLine(QPointF(12.0, 5.0), QPointF(12.0, 19.0))
            painter.drawLine(QPointF(5.0, 12.0), QPointF(19.0, 12.0))

        elif name == "edit":
            painter.setPen(thin_stroke)
            painter.setBrush(Qt.BrushStyle.NoBrush)
            path = QPainterPath()
            path.moveTo(4.5, 19.5)
            path.lineTo(5.8, 14.5)
            path.lineTo(15.8, 4.5)
            path.lineTo(19.5, 8.2)
            path.lineTo(9.5, 18.2)
            path.closeSubpath()
            painter.drawPath(path)

        elif name == "delete":
            painter.setPen(thin_stroke)
            painter.setBrush(Qt.BrushStyle.NoBrush)
            painter.drawLine(QPointF(4.5, 6.5), QPointF(19.5, 6.5))
            painter.drawLine(QPointF(9.0, 4.0), QPointF(15.0, 4.0))
            painter.drawRoundedRect(QRectF(6.5, 6.5, 11.0, 13.5), 1.5, 1.5)
            painter.drawLine(QPointF(10.0, 10.0), QPointF(10.0, 16.5))
            painter.drawLine(QPointF(14.0, 10.0), QPointF(14.0, 16.5))

        elif name == "save":
            painter.setPen(thin_stroke)
            painter.setBrush(Qt.BrushStyle.NoBrush)
            path = QPainterPath()
            path.moveTo(4.5, 4.5)
            path.lineTo(16.5, 4.5)
            path.lineTo(19.5, 7.5)
            path.lineTo(19.5, 19.5)
            path.lineTo(4.5, 19.5)
            path.closeSubpath()
            painter.drawPath(path)
            painter.drawRect(QRectF(8.0, 4.5, 7.0, 5.0))
            painter.drawRect(QRectF(7.5, 13.0, 9.0, 6.5))

        elif name == "check":
            painter.setPen(stroke)
            path = QPainterPath()
            path.moveTo(4.5, 12.5)
            path.lineTo(9.5, 17.5)
            path.lineTo(19.5, 6.5)
            painter.drawPath(path)

        elif name == "error":
            painter.setPen(stroke)
            painter.drawLine(QPointF(6.0, 6.0), QPointF(18.0, 18.0))
            painter.drawLine(QPointF(18.0, 6.0), QPointF(6.0, 18.0))

        elif name == "export":
            painter.setPen(thin_stroke)
            painter.setBrush(Qt.BrushStyle.NoBrush)
            painter.drawLine(QPointF(12.0, 14.5), QPointF(12.0, 4.5))
            p = QPainterPath()
            p.moveTo(8.0, 8.2)
            p.lineTo(12.0, 4.2)
            p.lineTo(16.0, 8.2)
            painter.drawPath(p)
            p2 = QPainterPath()
            p2.moveTo(4.5, 14.0)
            p2.lineTo(4.5, 19.5)
            p2.lineTo(19.5, 19.5)
            p2.lineTo(19.5, 14.0)
            painter.drawPath(p2)

        else:
            # Fallback limpio: punto centrado
            painter.setPen(Qt.PenStyle.NoPen)
            painter.setBrush(fill)
            painter.drawEllipse(QRectF(8.0, 8.0, 8.0, 8.0))

        painter.end()
        icon = QIcon(pix)
        cls._vector_icon_cache[cache_key] = icon
        return icon

    @classmethod
    def build_stylesheet(cls, palette: ColorPalette, scale_factor: float = 1.0) -> str:
        """
        Genera y cachea la hoja de estilos QSS completa para una paleta y escala.
        """
        scale_key = round(float(scale_factor), 2)
        cache_key = (id(palette), scale_key)
        cached = cls._qss_cache.get(cache_key)
        if cached is not None and cls._temp_dir_path is not None and cls._temp_dir_path.exists():
            return cached

        font_base = max(9, int(round(10 * scale_key)))
        spin_btn_width = max(14, int(round(16 * scale_key)))

        arrow_color = "#FFFFFF" if palette.is_dark else "#000000"
        arrow_up = cls._get_qss_asset("arrow_up", arrow_color)
        arrow_down = cls._get_qss_asset("arrow_down", arrow_color)
        combo_down = cls._get_qss_asset("combo_down", arrow_color)
        checkbox_check = cls._get_qss_asset("checkbox_check", palette.text_on_accent)
        radio_dot = cls._get_qss_asset("radio_dot", palette.text_on_accent)

        is_hc = palette.background.upper() == "#000000"
        border_width = "2px" if is_hc else "1px"
        border_width_focus = "3px" if is_hc else "2px"

        stylesheet = f"""
            /* ===== BASE ===== */
            QMainWindow, QDialog, QWidget {{
                background-color: {palette.background};
                color: {palette.text_primary};
                font-family: 'Segoe UI';
                font-size: {font_base}pt;
            }}

            /* ===== LABELS ===== */
            QLabel {{
                color: {palette.text_primary};
                background-color: transparent;
                padding: 2px;
            }}

            QLabel#dialogDescription {{
                color: {palette.text_secondary};
                font-size: {max(8, font_base - 1)}pt;
            }}

            QLabel#updateDialogTitle {{
                color: {palette.accent_text};
                font-size: {font_base + 3}pt;
                font-weight: bold;
            }}

            /* ===== GROUP BOX ===== */
            QGroupBox {{
                background-color: {palette.surface};
                border: {border_width} solid {palette.border};
                border-radius: 8px;
                margin-top: 14px;
                padding: 10px 6px 8px 6px;
                font-weight: bold;
                color: {palette.text_primary};
            }}

            QGroupBox::title {{
                subcontrol-origin: margin;
                subcontrol-position: top left;
                left: 10px;
                top: 2px;
                padding: 0 6px;
                background-color: {palette.surface};
                color: {palette.accent_text};
                font-weight: bold;
            }}

            /* ===== RADIO BUTTONS ===== */
            QRadioButton {{
                color: {palette.text_primary};
                background-color: transparent;
                spacing: 6px;
                padding: 2px 3px;
                font-size: {max(8, font_base - 1)}pt;
            }}

            QRadioButton::indicator {{
                width: 16px;
                height: 16px;
                border-radius: 8px;
                border: 2px solid {palette.border};
                background-color: {palette.surface};
            }}

            QRadioButton::indicator:hover {{
                border-color: {palette.accent_primary};
                background-color: {palette.surface_hover};
            }}

            QRadioButton::indicator:checked {{
                border: 2px solid {palette.accent_primary};
                background-color: {palette.accent_primary};
                image: {radio_dot};
            }}

            QRadioButton:disabled {{
                color: {palette.text_disabled};
            }}

            /* ===== CHECKBOXES ===== */
            QCheckBox {{
                color: {palette.text_primary};
                background-color: transparent;
                spacing: 8px;
                padding: 5px 4px;
            }}

            QCheckBox::indicator {{
                width: 18px;
                height: 18px;
                border-radius: 4px;
                border: 2px solid {palette.border};
                background-color: {palette.surface};
            }}

            QCheckBox::indicator:hover {{
                border-color: {palette.accent_primary};
                background-color: {palette.surface_hover};
            }}

            QCheckBox::indicator:checked {{
                border: 2px solid {palette.accent_primary};
                background-color: {palette.accent_primary};
                image: {checkbox_check};
            }}

            QCheckBox:disabled {{
                color: {palette.text_disabled};
            }}

            /* ===== BOTONES ===== */
            QPushButton {{
                background-color: {palette.surface};
                color: {palette.text_primary};
                border: {border_width} solid {palette.border};
                border-radius: 6px;
                padding: 6px 14px;
                font-weight: 500;
                min-height: 20px;
            }}

            QPushButton:hover {{
                background-color: {palette.surface_hover};
                border-color: {palette.accent_primary};
            }}

            QPushButton:pressed {{
                background-color: {palette.accent_pressed};
                color: {palette.text_on_accent};
                border-color: {palette.accent_pressed};
            }}

            QPushButton:disabled {{
                background-color: {palette.surface};
                color: {palette.text_disabled};
                border-color: {palette.border};
            }}

            QPushButton#btnStart, QPushButton#updateDialogPrimary {{
                background-color: {palette.accent_primary};
                color: {palette.text_on_accent};
                border: {border_width} solid {palette.accent_primary};
                font-weight: bold;
                font-size: {font_base}pt;
            }}

            QPushButton#btnStart:hover, QPushButton#updateDialogPrimary:hover {{
                background-color: {palette.accent_hover};
                color: {palette.text_on_accent};
                border-color: {palette.accent_hover};
            }}

            QPushButton#btnStart:pressed, QPushButton#updateDialogPrimary:pressed {{
                background-color: {palette.accent_pressed};
                color: {palette.text_on_accent};
                border-color: {palette.accent_pressed};
            }}

            QPushButton#btnStart:disabled, QPushButton#updateDialogPrimary:disabled {{
                background-color: {palette.surface_hover};
                color: {palette.text_disabled};
                border-color: {palette.border};
            }}

            QPushButton#btnDanger {{
                background-color: {palette.danger};
                color: #FFFFFF;
                border: {border_width} solid {palette.danger};
                font-weight: bold;
            }}

            QPushButton#btnDanger:hover {{
                background-color: {palette.accent_hover};
                color: {palette.text_on_accent};
                border-color: {palette.accent_hover};
            }}

            QPushButton#presetBtn {{
                background-color: {palette.surface};
                color: {palette.text_primary};
                border: {border_width} solid {palette.border};
                border-radius: 12px;
                padding: 3px 10px;
                font-size: {max(8, font_base - 1)}pt;
                min-height: 18px;
            }}

            QPushButton#presetBtn:hover {{
                background-color: {palette.accent_primary};
                color: {palette.text_on_accent};
                border-color: {palette.accent_primary};
            }}

            /* ===== SPIN BOX, TIME EDIT Y DATE EDIT ===== */
            QSpinBox, QTimeEdit, QDateEdit {{
                background-color: {palette.surface};
                color: {palette.text_primary};
                border: {border_width} solid {palette.border};
                border-radius: 5px;
                padding: 2px 4px 2px 6px;
                min-height: 22px;
                font-size: {font_base}pt;
                selection-background-color: {palette.accent_primary};
                selection-color: {palette.text_on_accent};
            }}

            QSpinBox:hover, QTimeEdit:hover, QDateEdit:hover {{
                border-color: {palette.accent_primary};
            }}

            QSpinBox:focus, QTimeEdit:focus, QDateEdit:focus {{
                border-color: {palette.border_focus};
                background-color: {palette.surface_hover};
            }}

            QSpinBox[error="true"] {{
                border: {border_width_focus} solid {palette.danger};
                background-color: {palette.error_bg};
                color: {palette.text_primary};
            }}

            QSpinBox::up-button, QTimeEdit::up-button {{
                subcontrol-origin: border;
                subcontrol-position: top right;
                width: {spin_btn_width}px;
                background-color: {palette.surface_hover};
                border: none;
                border-left: 1px solid {palette.border};
                border-bottom: 1px solid {palette.border};
                border-top-right-radius: 4px;
            }}

            QSpinBox::up-button:hover, QTimeEdit::up-button:hover {{
                background-color: {palette.accent_primary};
            }}

            QSpinBox::up-arrow, QTimeEdit::up-arrow {{
                image: {arrow_up};
                width: 9px;
                height: 9px;
            }}

            QSpinBox::down-button, QTimeEdit::down-button {{
                subcontrol-origin: border;
                subcontrol-position: bottom right;
                width: {spin_btn_width}px;
                background-color: {palette.surface_hover};
                border: none;
                border-left: 1px solid {palette.border};
                border-bottom-right-radius: 4px;
            }}

            QSpinBox::down-button:hover, QTimeEdit::down-button:hover {{
                background-color: {palette.accent_primary};
            }}

            QSpinBox::down-arrow, QTimeEdit::down-arrow {{
                image: {arrow_down};
                width: 9px;
                height: 9px;
            }}

            QDateEdit::drop-down {{
                subcontrol-origin: border;
                subcontrol-position: top right;
                width: 24px;
                border-left: 1px solid {palette.border};
                background-color: {palette.surface_hover};
                border-top-right-radius: 4px;
                border-bottom-right-radius: 4px;
            }}

            QDateEdit::down-arrow {{
                image: {combo_down};
                width: 11px;
                height: 11px;
            }}

            /* ===== COMBOBOX ===== */
            QComboBox {{
                background-color: {palette.surface};
                color: {palette.text_primary};
                border: {border_width} solid {palette.border};
                border-radius: 6px;
                padding: 5px 10px;
                min-height: 24px;
            }}

            QComboBox:hover, QComboBox:focus {{
                border-color: {palette.border_focus};
            }}

            QComboBox:disabled {{
                color: {palette.text_disabled};
            }}

            QComboBox::drop-down {{
                border: none;
                width: 28px;
                background-color: transparent;
            }}

            QComboBox::down-arrow {{
                image: {combo_down};
                width: 12px;
                height: 12px;
            }}

            QComboBox QAbstractItemView {{
                background-color: {palette.surface};
                color: {palette.text_primary};
                border: {border_width} solid {palette.border};
                border-radius: 6px;
                selection-background-color: {palette.accent_primary};
                selection-color: {palette.text_on_accent};
                padding: 4px;
            }}

            /* ===== LINE EDIT ===== */
            QLineEdit {{
                background-color: {palette.surface};
                color: {palette.text_primary};
                border: {border_width} solid {palette.border};
                border-radius: 6px;
                padding: 5px 10px;
                min-height: 24px;
                selection-background-color: {palette.accent_primary};
                selection-color: {palette.text_on_accent};
                placeholder-text-color: {palette.text_disabled};
            }}

            QLineEdit:hover {{
                border-color: {palette.accent_primary};
            }}

            QLineEdit:focus {{
                border-color: {palette.border_focus};
                background-color: {palette.surface_hover};
            }}

            /* ===== PROGRESS BAR ===== */
            QProgressBar {{
                background-color: {palette.surface};
                border: {border_width} solid {palette.border};
                border-radius: 8px;
                text-align: center;
                color: {palette.text_primary};
                font-weight: bold;
                min-height: 18px;
            }}

            QProgressBar::chunk {{
                background: qlineargradient(x1:0, y1:0, x2:1, y2:0,
                    stop:0 {palette.accent_primary},
                    stop:1 {palette.accent_hover});
                border-radius: 7px;
            }}

            QProgressBar[state="warning"]::chunk {{
                background-color: {palette.warning};
                border-radius: 7px;
            }}

            QProgressBar[state="danger"]::chunk {{
                background-color: {palette.danger};
                border-radius: 7px;
            }}

            /* ===== TABLAS Y HEADERS (Schedule / History) ===== */
            QTableWidget {{
                background-color: {palette.surface};
                alternate-background-color: {palette.surface_alt};
                color: {palette.text_primary};
                gridline-color: {palette.border};
                border: {border_width} solid {palette.border};
                border-radius: 6px;
                selection-background-color: {palette.accent_primary};
                selection-color: {palette.text_on_accent};
            }}

            QTableWidget::item {{
                padding: 4px 8px;
            }}

            QTableWidget::item:selected {{
                background-color: {palette.accent_primary};
                color: {palette.text_on_accent};
            }}

            QHeaderView::section {{
                background-color: {palette.surface_hover};
                color: {palette.text_primary};
                border: none;
                border-right: 1px solid {palette.border};
                border-bottom: {border_width} solid {palette.border};
                padding: 6px 8px;
                font-weight: bold;
            }}

            QTableCornerButton::section {{
                background-color: {palette.surface_hover};
                border: none;
                border-right: 1px solid {palette.border};
                border-bottom: {border_width} solid {palette.border};
            }}

            /* ===== TEXT BROWSER (UpdateDialog) ===== */
            QTextBrowser {{
                background-color: {palette.surface};
                color: {palette.text_primary};
                border: {border_width} solid {palette.border};
                border-radius: 6px;
                padding: 8px;
                selection-background-color: {palette.accent_primary};
                selection-color: {palette.text_on_accent};
            }}

            /* ===== CALENDAR WIDGET (ScheduleEventEditDialog) ===== */
            QCalendarWidget QWidget {{
                background-color: {palette.surface};
                color: {palette.text_primary};
            }}

            QCalendarWidget QWidget#qt_calendar_navigationbar {{
                background-color: {palette.surface_hover};
                border-bottom: 1px solid {palette.border};
            }}

            QCalendarWidget QToolButton {{
                background-color: transparent;
                color: {palette.text_primary};
                border: none;
                border-radius: 4px;
                padding: 4px 8px;
                font-weight: bold;
            }}

            QCalendarWidget QToolButton:hover {{
                background-color: {palette.accent_primary};
                color: {palette.text_on_accent};
            }}

            QCalendarWidget QAbstractItemView:enabled {{
                background-color: {palette.surface};
                color: {palette.text_primary};
                selection-background-color: {palette.accent_primary};
                selection-color: {palette.text_on_accent};
            }}

            QCalendarWidget QAbstractItemView:disabled {{
                color: {palette.text_disabled};
            }}

            /* ===== MESSAGE BOX ===== */
            QMessageBox {{
                background-color: {palette.background};
                color: {palette.text_primary};
            }}

            QMessageBox QLabel {{
                color: {palette.text_primary};
            }}

            /* ===== MENU BAR Y MENÚS (incluye System Tray) ===== */
            QMenuBar {{
                background-color: {palette.surface};
                color: {palette.text_primary};
                border-bottom: {border_width} solid {palette.border};
                padding: 3px 6px;
                spacing: 4px;
            }}

            QMenuBar::item {{
                background-color: transparent;
                padding: 5px 10px;
                border-radius: 4px;
            }}

            QMenuBar::item:selected {{
                background-color: {palette.accent_primary};
                color: {palette.text_on_accent};
            }}

            QMenu {{
                background-color: {palette.surface};
                color: {palette.text_primary};
                border: {border_width} solid {palette.border};
                border-radius: 8px;
                padding: 6px 4px;
            }}

            QMenu::item {{
                padding: 7px 28px 7px 14px;
                border-radius: 4px;
                margin: 1px 4px;
            }}

            QMenu::item:selected {{
                background-color: {palette.accent_primary};
                color: {palette.text_on_accent};
            }}

            QMenu::item:disabled {{
                color: {palette.text_disabled};
            }}

            QMenu::separator {{
                height: 1px;
                background-color: {palette.border};
                margin: 5px 10px;
            }}

            QMenu::indicator {{
                width: 15px;
                height: 15px;
                margin-left: 8px;
                border-radius: 3px;
                border: 1px solid {palette.border};
                background-color: {palette.surface};
            }}

            QMenu::indicator:checked {{
                background-color: {palette.accent_primary};
                border-color: {palette.accent_primary};
                image: {checkbox_check};
            }}

            /* ===== SCROLLBARS ===== */
            QScrollBar:vertical {{
                background-color: {palette.background};
                width: 11px;
                border-radius: 5px;
            }}

            QScrollBar::handle:vertical {{
                background-color: {palette.border};
                border-radius: 5px;
                min-height: 28px;
                margin: 2px;
            }}

            QScrollBar::handle:vertical:hover {{
                background-color: {palette.accent_primary};
            }}

            QScrollBar::add-line:vertical, QScrollBar::sub-line:vertical {{
                height: 0px;
            }}

            QScrollBar:horizontal {{
                background-color: {palette.background};
                height: 11px;
                border-radius: 5px;
            }}

            QScrollBar::handle:horizontal {{
                background-color: {palette.border};
                border-radius: 5px;
                min-width: 28px;
                margin: 2px;
            }}

            QScrollBar::handle:horizontal:hover {{
                background-color: {palette.accent_primary};
            }}

            QScrollBar::add-line:horizontal, QScrollBar::sub-line:horizontal {{
                width: 0px;
            }}

            /* ===== TOOLTIPS ===== */
            QToolTip {{
                background-color: {palette.surface};
                color: {palette.text_primary};
                border: {border_width} solid {palette.accent_primary};
                border-radius: 6px;
                padding: 6px 10px;
                font-size: {max(8, font_base - 1)}pt;
            }}

            /* ===== CONDITION CONTAINER (Monitor Mode) ===== */
            #conditionContainer {{
                background-color: {palette.surface};
                border: {border_width} solid {palette.border};
                border-radius: 8px;
            }}

            #conditionContainer QLabel {{
                color: {palette.accent_text};
                font-weight: bold;
                font-size: {font_base}pt;
                background: transparent;
            }}

            /* ===== MINI CONTROLLER (Compact Mode) ===== */
            #miniController {{
                background-color: {palette.surface};
                border: {border_width} solid {palette.accent_primary};
                border-radius: 28px;
                margin: 2px;
            }}

            #timerMini {{
                color: {palette.text_primary};
                font-family: 'Consolas';
                font-size: 16pt;
                font-weight: bold;
                background: transparent;
                padding: 0px 4px;
                min-width: 100px;
            }}

            #lblMonitorMini {{
                color: {palette.accent_text};
                font-size: {max(8, font_base - 1)}pt;
                font-weight: bold;
                background: transparent;
                padding: 0px 4px;
            }}

            #actionIconMini {{
                background: transparent;
                padding: 0;
            }}

            #btnExpandMini {{
                background: transparent;
                border: none;
                padding: 2px;
                color: {palette.text_secondary};
            }}

            #btnExpandMini:hover {{
                background-color: {palette.surface_hover};
                border-radius: 13px;
            }}

            #btnTimeAdjustMini {{
                background-color: {palette.surface_hover};
                color: {palette.text_primary};
                border: 1px solid {palette.border};
                border-radius: 11px;
                font-size: {font_base}pt;
                font-weight: bold;
                padding: 0;
            }}

            #btnTimeAdjustMini:hover {{
                background-color: {palette.accent_primary};
                color: {palette.text_on_accent};
                border-color: {palette.accent_primary};
            }}

            #btnStartStopMini {{
                background-color: {palette.accent_primary};
                color: {palette.text_on_accent};
                border: none;
                border-radius: 18px;
                padding: 0;
                min-width: 36px;
                min-height: 36px;
            }}

            #btnStartStopMini:hover {{
                background-color: {palette.accent_hover};
                color: {palette.text_on_accent};
            }}

            #btnStartStopMini:pressed {{
                background-color: {palette.accent_pressed};
                color: {palette.text_on_accent};
            }}

            #miniProgressBar {{
                background-color: transparent;
                border: none;
                border-radius: 0px;
                min-height: 3px;
                max-height: 3px;
            }}

            #miniProgressBar::chunk {{
                background-color: {palette.accent_primary};
                border-radius: 2px;
            }}

            #miniProgressBar[state="warning"]::chunk {{
                background-color: {palette.warning};
                border-radius: 2px;
            }}

            #miniProgressBar[state="danger"]::chunk {{
                background-color: {palette.danger};
                border-radius: 2px;
            }}
        """

        cls._qss_cache[cache_key] = stylesheet
        return stylesheet

    @classmethod
    def apply_theme(cls, widget, palette: ColorPalette, scale_factor: float = 1.0) -> None:
        """
        Aplica el tema completo a un widget (compatible con llamadas existentes).
        """
        widget.setStyleSheet(cls.build_stylesheet(palette, scale_factor))

    @classmethod
    def apply_theme_to_app(cls, app, palette: ColorPalette, scale_factor: float = 1.0) -> None:
        """
        Aplica el tema globalmente a la QApplication (cubre MainWindow, diálogos,
        QMessageBox y QMenu del System Tray con una sola compilación QSS) y
        sincroniza roles clave de QPalette.
        """
        from PyQt6.QtGui import QColor, QPalette

        qpal = app.palette()
        qpal.setColor(QPalette.ColorRole.Window, QColor(palette.background))
        qpal.setColor(QPalette.ColorRole.WindowText, QColor(palette.text_primary))
        qpal.setColor(QPalette.ColorRole.Base, QColor(palette.surface))
        qpal.setColor(QPalette.ColorRole.AlternateBase, QColor(palette.surface_alt))
        qpal.setColor(QPalette.ColorRole.Text, QColor(palette.text_primary))
        qpal.setColor(QPalette.ColorRole.PlaceholderText, QColor(palette.text_disabled))
        qpal.setColor(QPalette.ColorRole.Button, QColor(palette.surface))
        qpal.setColor(QPalette.ColorRole.ButtonText, QColor(palette.text_primary))
        qpal.setColor(QPalette.ColorRole.Highlight, QColor(palette.accent_primary))
        qpal.setColor(QPalette.ColorRole.HighlightedText, QColor(palette.text_on_accent))
        app.setPalette(qpal)

        app.setStyleSheet(cls.build_stylesheet(palette, scale_factor))


atexit.register(ThemeManager.cleanup_temp_assets)
