# -*- coding: utf-8 -*-
"""
Gate visual, QSS, accesibilidad WCAG 2.1, memoria de diálogos e i18n al 100% (v7.0.0).
Ejecutado sobre Windows QPA nativo (sin mostrar ventanas en pantalla mediante WA_DontShowOnScreen).
"""

from __future__ import annotations

import ast
import re
import unittest
from pathlib import Path
from unittest.mock import patch

from PyQt6.QtCore import QEvent, Qt, QtMsgType, qInstallMessageHandler
from PyQt6.QtGui import QColor, QImage, QKeyEvent, QPainter
from PyQt6.QtWidgets import QDialog, QLabel

from tests._helpers import REPO_ROOT, get_qapp

from managers.localization_manager import LocalizationManager
from managers.theme_manager import ColorPalette, ThemeManager
from models.enums import Language, PowerAction, ScheduleMode, Theme
from models.history_entry import HistoryEntry
from models.scheduled_event import RecurrenceType, ScheduledEvent
from ui.about_dialog import AboutDialog
from ui.history_dialog import HistoryDialog
from ui.main_window import MainWindow
from ui.schedule_dialog import ScheduleDialog, ScheduleEventEditDialog
from ui.update_dialog import UpdateDialog
from ui.warning_dialog import WarningDialog


def _relative_luminance(hex_color: str) -> float:
    c = QColor(hex_color)
    channels = []
    for v in (c.redF(), c.greenF(), c.blueF()):
        channels.append(v / 12.92 if v <= 0.03928 else ((v + 0.055) / 1.055) ** 2.4)
    return 0.2126 * channels[0] + 0.7152 * channels[1] + 0.0722 * channels[2]


def _contrast_ratio(c1: str, c2: str) -> float:
    l1, l2 = _relative_luminance(c1), _relative_luminance(c2)
    return (max(l1, l2) + 0.05) / (min(l1, l2) + 0.05)


def _render_widget(widget, bg_hex: str = "#121212") -> QImage:
    img = QImage(widget.size(), QImage.Format.Format_ARGB32)
    img.fill(QColor(bg_hex))
    painter = QPainter(img)
    widget.render(painter)
    painter.end()
    return img


class TestI18nParityAndCleanliness(unittest.TestCase):
    """Verifica paridad 4/4, 0 claves muertas, 0 faltantes, 0 placeholders rotos y 0 emojis."""

    def test_four_language_parity_and_placeholders(self):
        dicts = {
            "EN": LocalizationManager._ENGLISH,
            "ES": LocalizationManager._SPANISH,
            "PT": LocalizationManager._PORTUGUESE,
            "FR": LocalizationManager._FRENCH,
        }
        all_keys = set().union(*(d.keys() for d in dicts.values()))
        self.assertGreater(len(all_keys), 180)

        for lang_name, d in dicts.items():
            missing = sorted(all_keys - set(d.keys()))
            self.assertEqual(missing, [], f"Faltan claves en {lang_name}: {missing}")
            for k, v in d.items():
                self.assertTrue(isinstance(v, str) and len(v) > 0, f"Valor vacío para {k} en {lang_name}")

        ph_re = re.compile(r"\{[0-9a-zA-Z_]*\}")
        for k in sorted(all_keys):
            ph_sets = {tuple(sorted(ph_re.findall(d[k]))) for d in dicts.values()}
            self.assertEqual(len(ph_sets), 1, f"Placeholders desalineados en '{k}': {ph_sets}")

    def test_zero_missing_and_zero_dead_i18n_keys_in_prod(self):
        all_keys = set(LocalizationManager._ENGLISH.keys())
        prod_files = [
            p for p in REPO_ROOT.rglob("*.py")
            if not any(part in {".venv", ".git", "__pycache__", "build", "dist", "tests"} for part in p.parts)
            and str(p.relative_to(REPO_ROOT)).replace("\\", "/") != "managers/localization_manager.py"
        ]

        static_called = set()
        referenced_anywhere = set()
        for pf in prod_files:
            src = pf.read_text(encoding="utf-8")
            tree = ast.parse(src, filename=str(pf))
            for node in ast.walk(tree):
                if isinstance(node, ast.Call) and isinstance(node.func, ast.Attribute) and node.func.attr == "get":
                    if isinstance(node.func.value, ast.Name) and node.func.value.id == "LocalizationManager":
                        if node.args and isinstance(node.args[0], ast.Constant) and isinstance(node.args[0].value, str):
                            static_called.add(node.args[0].value)
            for k in all_keys:
                if f'"{k}"' in src or f"'{k}'" in src:
                    referenced_anywhere.add(k)

        # Claves dinámicas conocidas (f"day_short_{i}", PowerAction.i18n_key())
        for k in all_keys:
            if k.startswith("day_short_") or k.startswith("action_"):
                referenced_anywhere.add(k)

        missing = sorted(static_called - all_keys)
        self.assertEqual(missing, [], f"Claves usadas en código que NO existen: {missing}")

        dead = sorted(all_keys - static_called - referenced_anywhere)
        self.assertEqual(dead, [], f"Claves muertas en LocalizationManager sin uso en prod: {dead}")

    def test_zero_emojis_in_ui_and_localization(self):
        # Prohibir glifos de bloques emoji / símbolos dingbats (>= U+2600 y flechas U+2190..U+21FF)
        # que disparan el fallback de 343 fuentes Windows (+45 MB RAM).
        emoji_re = re.compile(r"[\u2190-\u21FF\u2300-\u27BF\U0001F000-\U0001FAFF]")
        targets = list((REPO_ROOT / "ui").glob("*.py")) + [REPO_ROOT / "managers" / "localization_manager.py"]
        offenders = []
        for path in targets:
            src = path.read_text(encoding="utf-8")
            tree = ast.parse(src, filename=str(path))
            for node in ast.walk(tree):
                if isinstance(node, ast.Constant) and isinstance(node.value, str):
                    # Ignorar docstrings de módulo/clase/función
                    m = emoji_re.search(node.value)
                    if m and not node.value.strip().startswith(("Gestor", "Diálogo", "Ventana", "Widget", "Utilidades")):
                        offenders.append(f"{path.name}:{node.lineno} -> {m.group(0)!r} en {node.value[:40]!r}")
        self.assertEqual(offenders, [], f"Emojis detectados en strings de UI/i18n: {offenders}")


class TestUiMatrixQssWcagAndDialogs(unittest.TestCase):
    """Verifica matriz 6x4, píxeles QSS, WCAG 2.1, hot-swap idioma, diálogos y 0 fugas QDialog."""

    @classmethod
    def setUpClass(cls):
        cls.app = get_qapp()

    def test_wcag_contrast_all_six_themes(self):
        for theme in Theme:
            pal: ColorPalette = ThemeManager.get_palette(theme)
            min_ratio = 7.0 if theme == Theme.HIGH_CONTRAST else 4.5

            # Texto sobre acento primario y hover (botones primarios / selección de menú)
            c_prim = _contrast_ratio(pal.text_on_accent, pal.accent_primary)
            c_hov = _contrast_ratio(pal.text_on_accent, pal.accent_hover)
            self.assertGreaterEqual(
                c_prim, min_ratio,
                f"[{theme.name}] text_on_accent ({pal.text_on_accent}) sobre accent_primary ({pal.accent_primary}) = {c_prim:.2f}:1 < {min_ratio}:1",
            )
            self.assertGreaterEqual(
                c_hov, min_ratio,
                f"[{theme.name}] text_on_accent ({pal.text_on_accent}) sobre accent_hover ({pal.accent_hover}) = {c_hov:.2f}:1 < {min_ratio}:1",
            )

            # accent_text sobre surface (títulos GroupBox / conditionContainer)
            c_acc_txt = _contrast_ratio(pal.accent_text, pal.surface)
            self.assertGreaterEqual(
                c_acc_txt, min_ratio,
                f"[{theme.name}] accent_text ({pal.accent_text}) sobre surface ({pal.surface}) = {c_acc_txt:.2f}:1 < {min_ratio}:1",
            )

            # Texto primario sobre error_bg (ValidatedSpinBox error state)
            c_err = _contrast_ratio(pal.text_primary, pal.error_bg)
            self.assertGreaterEqual(
                c_err, 4.5,
                f"[{theme.name}] text_primary ({pal.text_primary}) sobre error_bg ({pal.error_bg}) = {c_err:.2f}:1 < 4.5:1",
            )

    def test_matrix_6_themes_x_4_languages_zero_warnings_zero_clipping(self):
        qt_warnings = []

        def handler(mode, context, message):
            if mode in (QtMsgType.QtWarningMsg, QtMsgType.QtCriticalMsg, QtMsgType.QtFatalMsg):
                qt_warnings.append(message)

        prev_handler = qInstallMessageHandler(handler)
        try:
            for theme in Theme:
                palette = ThemeManager.get_palette(theme)
                for lang in Language:
                    LocalizationManager.set_language(lang)
                    mw = MainWindow()
                    mw.setAttribute(Qt.WidgetAttribute.WA_DontShowOnScreen, True)
                    mw.apply_theme(palette)
                    mw.show()
                    self.app.processEvents()

                    mw.set_mode(ScheduleMode.COUNTDOWN)
                    self.app.processEvents()
                    for rbtn in (mw.radio_countdown, mw.radio_specific_time, mw.radio_monitor):
                        self.assertLessEqual(
                            rbtn.sizeHint().width(),
                            rbtn.width() + 2,
                            f"Clipping [{theme.name}/{lang.name}] en {rbtn.text()!r}: hint={rbtn.sizeHint().width()} > w={rbtn.width()}",
                        )

                    mw.set_mode(ScheduleMode.MONITOR_ACTIVITY)
                    self.app.processEvents()
                    for rbtn in (mw.radio_on_exit, mw.radio_on_network_idle):
                        self.assertLessEqual(
                            rbtn.sizeHint().width(),
                            rbtn.width() + 2,
                            f"Clipping [{theme.name}/{lang.name}] en {rbtn.text()!r}: hint={rbtn.sizeHint().width()} > w={rbtn.width()}",
                        )

                    mw.close()
                    mw.deleteLater()
                    self.app.processEvents()
        finally:
            qInstallMessageHandler(prev_handler)

        self.assertEqual(qt_warnings, [], f"Warnings de Qt detectados en matriz 6x4: {qt_warnings}")

    def test_qss_pixel_rendering_icons_and_light_theme_spinbox_error(self):
        LocalizationManager.set_language(Language.ENGLISH)
        mw = MainWindow()
        mw.setAttribute(Qt.WidgetAttribute.WA_DontShowOnScreen, True)
        mw.apply_theme(ThemeManager.DARK_THEME)
        mw.show()
        self.app.processEvents()
        try:
            # 1. QCheckBox marcado: debe tener píxeles blancos del checkmark (no cuadro azul plano)
            img_chk = _render_widget(mw.chk_prevent_sleep)
            white_chk = sum(
                1 for x in range(min(28, img_chk.width())) for y in range(img_chk.height())
                if img_chk.pixelColor(x, y).red() > 210
                and img_chk.pixelColor(x, y).green() > 210
                and img_chk.pixelColor(x, y).blue() > 210
            )
            self.assertGreater(white_chk, 5, "QCheckBox::indicator:checked no dibujó el checkmark")

            # 2. QRadioButton marcado: debe tener píxeles blancos del punto central
            img_rb = _render_widget(mw.radio_countdown)
            white_rb = sum(
                1 for x in range(min(24, img_rb.width())) for y in range(img_rb.height())
                if img_rb.pixelColor(x, y).red() > 210
                and img_rb.pixelColor(x, y).green() > 210
                and img_rb.pixelColor(x, y).blue() > 210
            )
            self.assertGreater(white_rb, 5, "QRadioButton::indicator:checked no dibujó el punto central")

            # 3. QComboBox flecha desplegable visible en los 30px derechos
            img_cmb = _render_widget(mw.cmb_action, bg_hex="#1e1e1e")
            arrow_cmb = sum(
                1 for x in range(max(0, img_cmb.width() - 30), img_cmb.width())
                for y in range(4, max(5, img_cmb.height() - 4))
                if img_cmb.pixelColor(x, y).lightness() > 120
            )
            self.assertGreater(arrow_cmb, 5, "QComboBox::down-arrow no dibujó flecha desplegable")

            # 4. QSpinBox flechas PNG visibles en los 16px derechos
            img_sp = _render_widget(mw.spin_hours, bg_hex="#1e1e1e")
            arrow_sp = sum(
                1 for x in range(max(0, img_sp.width() - 16), img_sp.width())
                for y in range(img_sp.height())
                if img_sp.pixelColor(x, y).lightness() > 140
            )
            self.assertGreater(arrow_sp, 5, "QSpinBox up/down arrows no dibujaron flechas")

            # 5. ValidatedSpinBox[error="true"] en LIGHT_THEME debe usar fondo claro (#ffe0e0), NO marrón oscuro (#3a1a1a)
            mw.apply_theme(ThemeManager.LIGHT_THEME)
            mw.spin_hours._show_error("Max: 23")
            self.app.processEvents()
            img_err = _render_widget(mw.spin_hours, bg_hex="#fafafa")
            sample = img_err.pixelColor(6, img_err.height() // 2)
            self.assertGreater(sample.red(), 200, f"Fondo error en LIGHT debe ser claro (#ffe0e0), recibido {sample.name()}")
            self.assertNotEqual(sample.name().lower(), "#3a1a1a")
        finally:
            mw.close()
            mw.deleteLater()
            self.app.processEvents()

    def test_language_hot_swap_updates_all_controls_and_preserves_active_status(self):
        LocalizationManager.set_language(Language.SPANISH)
        mw = MainWindow()
        mw.setAttribute(Qt.WidgetAttribute.WA_DontShowOnScreen, True)
        mw.show()
        self.app.processEvents()
        try:
            # Simular estado activo para confirmar que reapply_localization NO pisa lbl_status
            mw.set_ui_state(True)
            active_msg = "ACTIVE_COUNTDOWN_SENTINEL"
            mw.update_status(active_msg, "00:10:00")

            for lang in (Language.ENGLISH, Language.PORTUGUESE, Language.FRENCH, Language.SPANISH):
                LocalizationManager.set_language(lang)
                mw.reapply_localization()
                self.assertEqual(mw.lbl_status.text(), active_msg)

            # En inglés, cero etiquetas o acciones de tray congeladas en español
            LocalizationManager.set_language(Language.ENGLISH)
            mw.reapply_localization()
            label_texts = {lbl.text() for lbl in mw.findChildren(QLabel)}
            for forbidden_es in ("Horas", "Minutos", "Segundos", "Proceso a monitorear:", "Disparar:", "Acción"):
                self.assertNotIn(forbidden_es, label_texts, f"Etiqueta congelada en español: {forbidden_es}")

            tray_texts = [a.text() for a in mw.tray_icon.contextMenu().actions()]
            self.assertNotIn("Mostrar", tray_texts)
            self.assertNotIn("Salir", tray_texts)
            self.assertNotIn("Refrescar", mw.btn_refresh_processes.toolTip())
            self.assertNotIn("Fuerza", mw.chk_force_close.toolTip())
            self.assertNotIn("Evita", mw.chk_prevent_sleep.toolTip())
        finally:
            mw.close()
            mw.deleteLater()
            self.app.processEvents()

    def test_dialogs_lifecycle_escape_sanitization_deepcopy_and_zero_leaks(self):
        LocalizationManager.set_language(Language.ENGLISH)
        mw = MainWindow()
        mw.setAttribute(Qt.WidgetAttribute.WA_DontShowOnScreen, True)
        mw.apply_theme(ThemeManager.DARK_THEME)
        mw.show()
        self.app.processEvents()
        try:
            # 1. WarningDialog: WindowStaysOnTopHint + Esc detiene timer + foco en Cancelar
            wd = WarningDialog("Shutdown", mw, palette=ThemeManager.DARK_THEME, timeout_seconds=30)
            wd.setAttribute(Qt.WidgetAttribute.WA_DontShowOnScreen, True)
            wd.show()
            self.app.processEvents()
            self.assertTrue(bool(wd.windowFlags() & Qt.WindowType.WindowStaysOnTopHint))
            self.assertIsNotNone(wd.countdown_timer.parent())
            self.assertTrue(wd.btn_cancel.isDefault() or wd.focusWidget() == wd.btn_cancel)
            self.app.sendEvent(wd, QKeyEvent(QEvent.Type.KeyPress, Qt.Key.Key_Escape, Qt.KeyboardModifier.NoModifier))
            self.app.processEvents()
            # WA_DeleteOnClose + QTimer(self): o bien el timer fue detenido o ya destruido junto al diálogo
            try:
                self.assertFalse(wd.countdown_timer.isActive(), "Esc en WarningDialog debe detener el countdown_timer")
            except RuntimeError:
                pass  # C++ QTimer destruido limpiamente por WA_DeleteOnClose

            # 2. UpdateDialog: Esc emite cancel_requested y sanitiza HTML (<QSpinBox> preservado como texto)
            ud = UpdateDialog("7.1.0", "Fix <QSpinBox> & <script>alert(1)</script> tags", parent=mw)
            ud.setAttribute(Qt.WidgetAttribute.WA_DontShowOnScreen, True)
            cancelled = []
            ud.cancel_requested.connect(lambda: cancelled.append(True))
            ud.show()
            self.app.processEvents()
            rendered = ud.txt_changelog.toPlainText()
            self.assertIn("<QSpinBox>", rendered)
            ud.btn_update.click()  # entra en estado descargando
            self.app.sendEvent(ud, QKeyEvent(QEvent.Type.KeyPress, Qt.Key.Key_Escape, Qt.KeyboardModifier.NoModifier))
            self.app.processEvents()
            self.assertEqual(cancelled, [True], "Esc durante descarga en UpdateDialog debe emitir cancel_requested")

            # 3. ScheduleDialog: Cancelar NO muta originales; WEEKLY sin días rechazado; show_schedule_dialog limpia en finally
            ev_orig = ScheduledEvent(name="Orig", enabled=True, event_time="02:00")
            sd = ScheduleDialog([ev_orig], parent=mw)
            try:
                sd.setAttribute(Qt.WidgetAttribute.WA_DontShowOnScreen, True)
                sd.show()
                self.app.processEvents()
                sd.table.selectRow(0)
                sd._on_toggle_event()
                sd.reject()
                self.app.processEvents()
                self.assertTrue(ev_orig.enabled, "Cancelar ScheduleDialog no debe mutar el objeto original")
            finally:
                sd.deleteLater()

            ev_empty_wk = ScheduledEvent(name="NoDays", recurrence=RecurrenceType.WEEKLY, days_of_week=[])
            sed = ScheduleEventEditDialog(parent=mw, event=ev_empty_wk)
            try:
                sed.setAttribute(Qt.WidgetAttribute.WA_DontShowOnScreen, True)
                sed.show()
                self.app.processEvents()
                from PyQt6.QtWidgets import QMessageBox
                with patch.object(QMessageBox, "warning") as mock_warn:
                    sed._on_save()
                    mock_warn.assert_called_once()
                self.assertEqual(sed.result(), 0, "WEEKLY sin días debe ser rechazado")
                sed.reject()
            finally:
                sed.deleteLater()

            # Verificar contrato de limpieza real de MainWindow.show_schedule_dialog()
            with patch.object(ScheduleDialog, "exec", return_value=int(QDialog.DialogCode.Rejected)):
                res_sched = mw.show_schedule_dialog([ev_orig])
                self.assertIsNone(res_sched)

            # 4. Abrir y cerrar los otros diálogos (About, History) + verificar 0 QDialog retenidos
            ad = AboutDialog(parent=mw, diagnostics_provider=lambda: "DIAG")
            ad.setAttribute(Qt.WidgetAttribute.WA_DontShowOnScreen, True)
            ad.show()
            ad.close()

            he = HistoryEntry(action_type=0, trigger_mode="countdown", reason="ok")
            hd = HistoryDialog([he], parent=mw)
            hd.setAttribute(Qt.WidgetAttribute.WA_DontShowOnScreen, True)
            hd.show()
            hd.close()

            # Procesar DeferredDelete de WA_DeleteOnClose
            for _ in range(5):
                self.app.sendPostedEvents(None, QEvent.Type.DeferredDelete)
                self.app.processEvents()

            remaining = mw.findChildren(QDialog)
            self.assertEqual(
                len(remaining), 0,
                f"Fuga de memoria: {len(remaining)} QDialog retenidos tras cerrar: {[type(d).__name__ for d in remaining]}",
            )
        finally:
            mw.close()
            mw.deleteLater()
            self.app.processEvents()


if __name__ == "__main__":
    unittest.main()
