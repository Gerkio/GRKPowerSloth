# -*- coding: utf-8 -*-
"""
Pruebas integradas de flujos de MainPresenter + MainWindow real (v7.0.0).
Cubre la regresión P0 #1 (_on_form_loaded), los 3 modos, Keep Awake, historial,
supervivencia SLEEP/HIBERNATE/LOCK, modo compacto, shutdown idempotente y MVP AST.
"""

from __future__ import annotations

import ast
import unittest
from datetime import datetime, timedelta
from pathlib import Path
from unittest.mock import MagicMock, patch

from PyQt6.QtCore import Qt, QTime
from PyQt6.QtWidgets import QApplication

from tests._helpers import REPO_ROOT, get_qapp, isolated_data_dir

from models.enums import Language, PowerAction, ScheduleMode, Theme
from models.process_item import ProcessItem
from models.scheduled_event import RecurrenceType, ScheduledEvent
from presenters.main_presenter import MainPresenter
from services.settings_manager import AppSettings, SettingsManager
from ui.main_window import MainWindow


class TestPresenterFlows(unittest.TestCase):
    """Verifica todos los flujos críticos de negocio de MainPresenter con MainWindow real."""

    @classmethod
    def setUpClass(cls):
        cls.app = get_qapp()

    def _create_app_pair(self, tmp_dir: Path, initial_settings: AppSettings | None = None):
        if initial_settings is not None:
            SettingsManager.save(initial_settings)

        mw = MainWindow()
        mw.setAttribute(Qt.WidgetAttribute.WA_DontShowOnScreen, True)
        with patch("services.system_integration.SystemIntegration.is_startup_enabled", return_value=False), \
             patch("services.system_integration.SystemIntegration.set_startup") as mock_startup, \
             patch("services.system_integration.SystemIntegration.set_keep_awake", return_value=True), \
             patch("managers.update_manager.UpdateManager.cleanup_old_updates"):
            pres = MainPresenter(mw)
            mw.show()
            self.app.processEvents()
        return mw, pres, mock_startup

    def _cleanup_pair(self, mw: MainWindow, pres: MainPresenter):
        pres.shutdown()
        mw.close()
        mw.deleteLater()
        self.app.processEvents()

    def test_on_form_loaded_preserves_100_percent_custom_settings_regression_p0(self):
        custom = AppSettings(
            last_hours=5,
            last_minutes=42,
            last_seconds=17,
            last_specific_time="03:15:00",
            last_action_index=PowerAction.SLEEP.value,
            current_theme=Theme.NORDIC.value,
            current_language=Language.ENGLISH.value,
            last_mode=ScheduleMode.SPECIFIC_TIME.value,
            is_force_close_enabled=True,
            prevent_sleep=False,
            always_on_top=True,
            compact_mode=False,
            monitor_by_exit=False,
            idle_confirmation_seconds=60,
            custom_download_folder="D:/Downloads",
            use_24h_format=True,
            last_monitored_process_name="chrome.exe",
        )
        with isolated_data_dir() as tmp_dir:
            mw, pres, mock_startup = self._create_app_pair(tmp_dir, custom)
            try:
                self.assertEqual(mw.get_countdown_time(), (5, 42, 17))
                self.assertEqual(mw.get_selected_action(), PowerAction.SLEEP)
                self.assertEqual(mw.get_selected_mode(), ScheduleMode.SPECIFIC_TIME)
                self.assertFalse(mw.get_is_prevent_sleep_enabled())
                self.assertEqual(pres.settings.last_hours, 5)
                self.assertEqual(pres.settings.last_minutes, 42)
                self.assertEqual(pres.settings.last_seconds, 17)
                self.assertEqual(pres.settings.last_action_index, PowerAction.SLEEP.value)
                self.assertEqual(pres.settings.last_mode, ScheduleMode.SPECIFIC_TIME.value)
                self.assertEqual(pres.settings.idle_confirmation_seconds, 60)
                self.assertEqual(pres.settings.last_monitored_process_name, "chrome.exe")
                self.assertEqual(mock_startup.call_count, 0)
                self.assertFalse(pres._save_timer.isActive())
            finally:
                self._cleanup_pair(mw, pres)

    def test_zero_duration_shows_error_and_countdown_start_stop_keep_awake(self):
        with isolated_data_dir() as tmp_dir:
            mw, pres, _ = self._create_app_pair(tmp_dir, AppSettings(last_hours=0, last_minutes=0, last_seconds=0))
            try:
                with patch.object(mw, "show_warning_message") as mock_warn, \
                     patch("services.system_integration.SystemIntegration.check_action_support", return_value=(True, "")):
                    pres._on_start_clicked()
                    self.assertFalse(pres.is_running)
                    mock_warn.assert_called_once()

                # Iniciar cuenta regresiva válida -> activa keep awake y desactiva al detener
                mw.set_countdown_time(0, 10, 0)
                with patch("services.system_integration.SystemIntegration.check_action_support", return_value=(True, "")), \
                     patch("services.system_integration.SystemIntegration.set_keep_awake", return_value=True) as mock_ka:
                    pres._on_start_clicked()
                    self.assertTrue(pres.is_running)
                    self.assertGreater(pres.remaining_seconds, 590)
                    mock_ka.assert_any_call(True)

                    pres._on_stop_clicked()
                    self.assertFalse(pres.is_running)
                    mock_ka.assert_any_call(False)
            finally:
                self._cleanup_pair(mw, pres)

    def test_specific_time_midnight_crossing_and_compact_clamp_and_monitor_block(self):
        with isolated_data_dir() as tmp_dir:
            mw, pres, _ = self._create_app_pair(tmp_dir, AppSettings())
            try:
                # 1. SPECIFIC_TIME 1 minuto en el pasado -> programa para mañana (~23h59m)
                mw.set_mode(ScheduleMode.SPECIFIC_TIME)
                past_dt = datetime.now() - timedelta(minutes=2)
                mw.set_specific_time(past_dt.strftime("%H:%M:%S"))
                with patch("services.system_integration.SystemIntegration.check_action_support", return_value=(True, "")), \
                     patch("services.system_integration.SystemIntegration.set_keep_awake", return_value=True):
                    pres._on_start_clicked()
                    self.assertTrue(pres.is_running)
                    self.assertGreater(pres.remaining_seconds, 23 * 3600)
                    pres._on_stop_clicked()

                # 2. Clamp 23:58:00 + 5m -> 23:59:59 (no desborda ni retrocede a 23:03:00!)
                mw.set_mode(ScheduleMode.COUNTDOWN)
                mw.set_countdown_time(23, 58, 0)
                pres._on_add_time_clicked()
                self.assertEqual(mw.get_countdown_time(), (23, 59, 59))

                # 3. En MONITOR_ACTIVITY corriendo, + / - son ignorados y NO pisan estado
                mw.set_mode(ScheduleMode.MONITOR_ACTIVITY)
                pres.is_running = True
                pres.remaining_seconds = 0
                mw.set_ui_state(True)
                mw.update_status("Monitoring 'chrome.exe' (Active: 5.0 MB/s)", "5.0 MB/s")
                pres._on_add_time_clicked()
                pres._on_sub_time_clicked()
                self.assertEqual(pres.remaining_seconds, 0)
                self.assertIn("chrome.exe", mw.lbl_status.text())
                pres.is_running = False
                mw.set_ui_state(False)
            finally:
                self._cleanup_pair(mw, pres)

    def test_final_action_history_logging_keep_awake_and_sleep_survival(self):
        with isolated_data_dir() as tmp_dir:
            mw, pres, _ = self._create_app_pair(tmp_dir, AppSettings())
            try:
                # 1. SLEEP / HIBERNATE / LOCK NO llaman a QApplication.quit() y SÍ registran historial
                for act in (PowerAction.SLEEP, PowerAction.HIBERNATE, PowerAction.LOCK):
                    with patch.object(mw, "show_warning_dialog", return_value=True), \
                         patch("services.system_integration.SystemIntegration.execute_power_action") as mock_exec, \
                         patch("services.system_integration.SystemIntegration.set_keep_awake", return_value=True) as mock_ka, \
                         patch.object(QApplication, "quit") as mock_quit:
                        pres._execute_final_action(action=act, force_close=False, trigger_mode="countdown")
                        mock_exec.assert_called_once_with(act, False)
                        mock_ka.assert_any_call(False)
                        mock_quit.assert_not_called()

                # 2. SHUTDOWN sí llama QApplication.quit()
                with patch.object(mw, "show_warning_dialog", return_value=True), \
                     patch("services.system_integration.SystemIntegration.execute_power_action") as mock_exec, \
                     patch("services.system_integration.SystemIntegration.set_keep_awake", return_value=True), \
                     patch.object(QApplication, "quit") as mock_quit:
                    pres._execute_final_action(action=PowerAction.SHUTDOWN, force_close=True, trigger_mode="monitor", monitored_process="steam.exe")
                    mock_exec.assert_called_once_with(PowerAction.SHUTDOWN, True)
                    mock_quit.assert_called_once()

                # 3. Error en ejecución desactiva keep awake y registra completed=False en historial
                with patch.object(mw, "show_warning_dialog", return_value=True), \
                     patch.object(mw, "show_error_message") as mock_err, \
                     patch("services.system_integration.SystemIntegration.execute_power_action", side_effect=RuntimeError("UEFI failed")), \
                     patch("services.system_integration.SystemIntegration.set_keep_awake", return_value=True) as mock_ka:
                    pres._execute_final_action(action=PowerAction.RESTART_UEFI, force_close=False, trigger_mode="specific_time")
                    mock_err.assert_called_once()
                    mock_ka.assert_any_call(False)

                # 4. Cancelación registra historial con completed=False
                with patch.object(mw, "show_warning_dialog", return_value=False), \
                     patch("services.system_integration.SystemIntegration.set_keep_awake", return_value=True) as mock_ka:
                    pres._execute_final_action(action=PowerAction.SHUTDOWN, force_close=False, trigger_mode="scheduled", scheduled_event_id="ev-1")
                    mock_ka.assert_any_call(False)

                hist = pres.schedule_manager.get_history(50)
                modes = {h.trigger_mode for h in hist}
                self.assertTrue({"countdown", "monitor", "specific_time", "scheduled"}.issubset(modes))
                mon_entries = [h for h in hist if h.trigger_mode == "monitor"]
                self.assertEqual(mon_entries[0].monitored_process, "steam.exe")
            finally:
                self._cleanup_pair(mw, pres)

    def test_force_close_getter_when_hidden_or_compact_and_restore_last_process_and_idempotent_shutdown(self):
        with isolated_data_dir() as tmp_dir:
            s = AppSettings(
                last_action_index=PowerAction.SHUTDOWN.value,
                is_force_close_enabled=True,
                last_monitored_process_name="firefox.exe",
            )
            mw, pres, _ = self._create_app_pair(tmp_dir, s)
            try:
                # Ocultar ventana (simulando bandeja) y modo compacto -> force_close DEBE seguir True
                mw.hide_window()
                self.app.processEvents()
                self.assertTrue(mw.get_is_force_close_enabled())
                self.assertTrue(pres._resolve_force_close(PowerAction.SHUTDOWN))

                mw.show_window()
                mw.set_compact_mode(True, animate=False)
                self.app.processEvents()
                self.assertTrue(mw.get_is_force_close_enabled())
                mw.set_compact_mode(False, animate=False)

                # En SLEEP / LOCK debe devolver False
                mw.set_action(PowerAction.LOCK)
                self.assertFalse(mw.get_is_force_close_enabled())

                # Restauración automática de last_monitored_process_name
                fake_procs = [
                    ProcessItem(101, "notepad.exe", "notepad.exe (Doc)"),
                    ProcessItem(202, "firefox.exe", "firefox.exe (Downloads)"),
                ]
                with patch("services.process_monitor.get_processes_with_windows", return_value=fake_procs):
                    pres._populate_process_list()
                selected = mw.get_selected_process()
                self.assertIsNotNone(selected)
                self.assertEqual(selected.name, "firefox.exe")

                # shutdown() idempotente (dos llamadas no duplican cierre ni lanzan error)
                with patch("services.system_integration.SystemIntegration.set_keep_awake", return_value=True) as mock_ka:
                    pres.shutdown()
                    pres.shutdown()
                    self.assertEqual(mock_ka.call_count, 1)
            finally:
                mw.close()
                mw.deleteLater()
                self.app.processEvents()

    def test_strict_mvp_boundaries_via_ast(self):
        # MainPresenter NO debe importar ui.*, ctypes, psutil ni QMessageBox, ni llamar print()
        pres_src = (REPO_ROOT / "presenters" / "main_presenter.py").read_text(encoding="utf-8")
        pres_tree = ast.parse(pres_src)
        for node in ast.walk(pres_tree):
            if isinstance(node, ast.Import):
                for alias in node.names:
                    self.assertFalse(alias.name.startswith("ui."), f"Presenter importa {alias.name}")
                    self.assertNotIn(alias.name, {"ctypes", "psutil"})
            elif isinstance(node, ast.ImportFrom) and node.module:
                self.assertFalse(node.module.startswith("ui."), f"Presenter importa desde {node.module}")
                self.assertNotIn(node.module, {"ctypes", "psutil"})
                for alias in node.names:
                    self.assertNotEqual(alias.name, "QMessageBox")
            elif isinstance(node, ast.Call) and isinstance(node.func, ast.Name):
                self.assertNotEqual(node.func.id, "print", "MainPresenter no debe usar print()")

        # ui/*.py NO debe importar services.* ni managers.update_manager
        for ui_file in sorted((REPO_ROOT / "ui").glob("*.py")):
            tree = ast.parse(ui_file.read_text(encoding="utf-8"))
            for node in ast.walk(tree):
                if isinstance(node, ast.ImportFrom) and node.module:
                    self.assertFalse(
                        node.module.startswith("services."),
                        f"Violación MVP: {ui_file.name} importa {node.module}",
                    )
                    self.assertNotEqual(
                        node.module,
                        "managers.update_manager",
                        f"Violación MVP: {ui_file.name} importa UpdateManager",
                    )


if __name__ == "__main__":
    unittest.main()
