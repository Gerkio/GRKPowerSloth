# -*- coding: utf-8 -*-
"""
Pruebas de modelos de dominio y persistencia atómica/resiliente (v7.0.0).
100% aisladas en directorios temporales; verifica explícitamente que
`%USERPROFILE%\\.grk_powersloth` jamás es modificado.
"""

from __future__ import annotations

import json
import os
import tempfile
import unittest
from datetime import datetime, timezone, timedelta
from pathlib import Path
from unittest.mock import patch

from tests._helpers import isolated_data_dir, snapshot_real_user_data_dir

from models.enums import Language, MonitoringMode, PowerAction, ScheduleMode, Theme
from models.history_entry import HistoryEntry
from models.process_item import ProcessItem
from models.scheduled_event import RecurrenceType, ScheduledEvent
from models.version import APP_NAME, APP_RELEASE_DATE, APP_VERSION
from services.settings_manager import (
    AppSettings,
    SettingsManager,
    atomic_write_json,
    get_data_dir,
    get_logs_dir,
    is_portable_mode,
    quarantine_corrupt_file,
)


class TestModelsAndEnums(unittest.TestCase):
    """Verifica slots, IntEnum.safe_from_value, desacoplamiento y contratos de modelos."""

    def test_entities_use_slots(self):
        item = ProcessItem(1234, "notepad.exe", "Notepad (1234)", create_time=1700000000.5)
        self.assertTrue(hasattr(item, "__slots__"))
        self.assertEqual(item.pid, 1234)
        self.assertEqual(item.create_time, 1700000000.5)

        entry = HistoryEntry(action_type=PowerAction.SHUTDOWN.value, trigger_mode="countdown")
        self.assertTrue(hasattr(entry, "__slots__"))

        event = ScheduledEvent(name="Auto Shutdown")
        self.assertTrue(hasattr(event, "__slots__"))

        settings = AppSettings()
        self.assertTrue(hasattr(settings, "__slots__"))

    def test_int_enum_safe_from_value_rejects_bool_and_invalid(self):
        # bool es subclase de int en Python; debe ser rechazado explícitamente
        self.assertEqual(Theme.safe_from_value(True, Theme.DARK), Theme.DARK)
        self.assertEqual(Theme.safe_from_value(False, Theme.NORDIC), Theme.NORDIC)
        self.assertEqual(PowerAction.safe_from_value(True, PowerAction.SHUTDOWN), PowerAction.SHUTDOWN)
        self.assertEqual(Language.safe_from_value("invalid", Language.SPANISH), Language.SPANISH)
        self.assertEqual(ScheduleMode.safe_from_value(99, ScheduleMode.COUNTDOWN), ScheduleMode.COUNTDOWN)
        self.assertEqual(Theme.safe_from_value(None, Theme.LIGHT), Theme.LIGHT)

        # Valores válidos (int, string numérico y enum)
        self.assertEqual(Theme.safe_from_value(Theme.NORDIC), Theme.NORDIC)
        self.assertEqual(Theme.safe_from_value(2), Theme.NORDIC)
        self.assertEqual(Theme.safe_from_value("3"), Theme.DRACULA)
        self.assertEqual(PowerAction.safe_from_value(5), PowerAction.LOCK)

    def test_power_action_keys_and_icons(self):
        expected_keys = {
            PowerAction.SHUTDOWN: ("action_shutdown", "shutdown"),
            PowerAction.RESTART: ("action_restart", "restart"),
            PowerAction.SLEEP: ("action_sleep", "sleep"),
            PowerAction.RESTART_UEFI: ("action_restart_uefi", "uefi"),
            PowerAction.HIBERNATE: ("action_hibernate", "hibernate"),
            PowerAction.LOCK: ("action_lock", "lock"),
        }
        for action, (i18n_key, icon_name) in expected_keys.items():
            self.assertEqual(action.i18n_key(), i18n_key)
            self.assertEqual(action.icon_name(), icon_name)

    def test_history_entry_aware_timestamps_and_naive_legacy_compatibility(self):
        entry = HistoryEntry(action_type=-1, trigger_mode="system", reason="history_reason_app_start")
        parsed = datetime.fromisoformat(entry.timestamp)
        self.assertIsNotNone(parsed.tzinfo, "Los timestamps nuevos deben ser timezone-aware")
        self.assertEqual(entry.get_action_key(), "action_system")
        self.assertEqual(entry.get_trigger_key(), "trigger_system")

        # Lectura de entrada legacy v6.x con timestamp naive y campos corruptos
        legacy = HistoryEntry.from_dict({
            "timestamp": "2026-05-07T14:30:45",
            "action_type": PowerAction.LOCK.value,
            "trigger_mode": "countdown",
            "completed": True,
            "unknown_legacy": 123,
        })
        self.assertEqual(legacy.get_formatted_timestamp(), "2026-05-07 14:30:45")
        self.assertEqual(legacy.get_action_key(), "action_lock")
        self.assertEqual(legacy.get_action_name(lambda k: f"[{k}]"), "[action_lock]")
        self.assertEqual(legacy.get_trigger_name(lambda k: f"[{k}]"), "[mode_countdown]")

        # Resiliencia frente a tipos inválidos
        corrupt = HistoryEntry.from_dict({"action_type": 999, "completed": "yes"})
        self.assertEqual(corrupt.get_action_key(), "unknown")
        self.assertIsInstance(corrupt.completed, bool)

    def test_scheduled_event_deterministic_next_run_and_most_recent_due(self):
        # 1. ONCE futuro y vencido
        ev_once = ScheduledEvent(
            name="Una vez",
            event_time="15:30",
            recurrence=RecurrenceType.ONCE,
            specific_date="2026-06-10",
            enabled=True,
        )
        before = datetime(2026, 6, 10, 15, 29, 0)
        at_exact = datetime(2026, 6, 10, 15, 30, 0)
        after = datetime(2026, 6, 10, 15, 31, 0)
        self.assertEqual(ev_once.get_next_run(before), datetime(2026, 6, 10, 15, 30, 0))
        self.assertIsNone(ev_once.get_most_recent_due(before))
        self.assertEqual(ev_once.get_most_recent_due(at_exact), datetime(2026, 6, 10, 15, 30, 0))
        self.assertEqual(ev_once.get_most_recent_due(after), datetime(2026, 6, 10, 15, 30, 0))
        self.assertIsNone(ev_once.get_next_run(after))

        # 2. DAILY cruce de medianoche / hora exacta
        ev_daily = ScheduledEvent(name="Diario", event_time="23:59", recurrence=RecurrenceType.DAILY, enabled=True)
        now_pre = datetime(2026, 6, 10, 23, 58, 30)
        now_post = datetime(2026, 6, 10, 23, 59, 10)
        self.assertEqual(ev_daily.get_next_run(now_pre), datetime(2026, 6, 10, 23, 59, 0))
        self.assertEqual(ev_daily.get_next_run(now_post), datetime(2026, 6, 11, 23, 59, 0))
        self.assertEqual(ev_daily.get_most_recent_due(now_pre), datetime(2026, 6, 9, 23, 59, 0))
        self.assertEqual(ev_daily.get_most_recent_due(now_post), datetime(2026, 6, 10, 23, 59, 0))

        # 3. WEEKLY (2026-06-10 es Miércoles = weekday 2)
        ev_weekly = ScheduledEvent(
            name="Semanal",
            event_time="08:00",
            recurrence=RecurrenceType.WEEKLY,
            days_of_week=[0, 4],  # Lun y Vie
            enabled=True,
        )
        wed = datetime(2026, 6, 10, 12, 0, 0)
        self.assertEqual(ev_weekly.get_next_run(wed), datetime(2026, 6, 12, 8, 0, 0))
        self.assertEqual(ev_weekly.get_most_recent_due(wed), datetime(2026, 6, 8, 8, 0, 0))

        # WEEKLY sin días -> None
        ev_empty_wk = ScheduledEvent(recurrence=RecurrenceType.WEEKLY, days_of_week=[], enabled=True)
        self.assertIsNone(ev_empty_wk.get_next_run(wed))
        self.assertIsNone(ev_empty_wk.get_most_recent_due(wed))

        # 4. MONTHLY día 31 en febrero NO bisiesto (2026 -> 28) y bisiesto (2028 -> 29) y dic -> ene
        ev_monthly = ScheduledEvent(
            name="Fin de mes",
            event_time="10:00",
            recurrence=RecurrenceType.MONTHLY,
            day_of_month=31,
            enabled=True,
        )
        jan31_after = datetime(2026, 1, 31, 12, 0, 0)
        self.assertEqual(ev_monthly.get_next_run(jan31_after), datetime(2026, 2, 28, 10, 0, 0))

        jan31_leap = datetime(2028, 1, 31, 12, 0, 0)
        self.assertEqual(ev_monthly.get_next_run(jan31_leap), datetime(2028, 2, 29, 10, 0, 0))

        dec31_after = datetime(2026, 12, 31, 12, 0, 0)
        self.assertEqual(ev_monthly.get_next_run(dec31_after), datetime(2027, 1, 31, 10, 0, 0))
        self.assertEqual(ev_monthly.get_most_recent_due(dec31_after), datetime(2026, 12, 31, 10, 0, 0))

        feb_mid = datetime(2026, 2, 15, 9, 0, 0)
        self.assertEqual(ev_monthly.get_most_recent_due(feb_mid), datetime(2026, 1, 31, 10, 0, 0))

    def test_scheduled_event_from_dict_sanitizes_invalid_fields(self):
        ev = ScheduledEvent.from_dict({
            "name": "Bad",
            "action_type": 999,
            "event_time": "25:99",
            "recurrence": "every_century",
            "days_of_week": [-1, 0, 2, 7, "bad", True],
            "day_of_month": 0,
        })
        self.assertEqual(ev.action_type, PowerAction.SHUTDOWN.value)
        self.assertEqual(ev.event_time, "02:00")
        self.assertEqual(ev.recurrence, RecurrenceType.ONCE)
        self.assertEqual(ev.days_of_week, [0, 2])
        self.assertEqual(ev.day_of_month, 1)


class TestSettingsPersistenceAndIsolation(unittest.TestCase):
    """Verifica guardado atómico, backups, cuarentena, migración v6->v7 y modo portable."""

    def test_settings_atomic_save_backup_and_no_real_home_pollution(self):
        real_before = snapshot_real_user_data_dir()
        with isolated_data_dir() as tmp_dir:
            s1 = AppSettings(last_hours=2, last_minutes=15, current_theme=Theme.NORDIC.value)
            self.assertTrue(SettingsManager.save(s1))

            settings_path = SettingsManager.get_settings_path()
            self.assertEqual(settings_path.parent, tmp_dir)
            self.assertTrue(settings_path.exists())
            # Sin archivos .tmp residuales
            self.assertEqual(list(tmp_dir.glob("*.tmp")), [])

            # Segunda escritura debe crear .bak con el contenido previo
            s2 = AppSettings(last_hours=4, last_minutes=45, current_theme=Theme.DRACULA.value)
            self.assertTrue(SettingsManager.save(s2))
            bak_path = settings_path.with_suffix(".json.bak")
            self.assertTrue(bak_path.exists())
            bak_data = json.loads(bak_path.read_text(encoding="utf-8"))
            self.assertEqual(bak_data["last_hours"], 2)

            loaded = SettingsManager.load()
            self.assertEqual(loaded.last_hours, 4)
            self.assertEqual(loaded.last_minutes, 45)
            self.assertEqual(loaded.schema_version, 2)

        self.assertEqual(real_before, snapshot_real_user_data_dir())

    def test_settings_quarantine_and_recovery_from_backup(self):
        with isolated_data_dir() as tmp_dir:
            good = AppSettings(last_hours=3, last_minutes=20, idle_confirmation_seconds=90)
            SettingsManager.save(good)
            # Guardar otra vez para garantizar .bak válido
            SettingsManager.save(good)

            settings_path = SettingsManager.get_settings_path()
            settings_path.write_text("{corrupt json !!!", encoding="utf-8")

            recovered = SettingsManager.load()
            self.assertEqual(recovered.last_hours, 3)
            self.assertEqual(recovered.last_minutes, 20)
            self.assertEqual(recovered.idle_confirmation_seconds, 90)
            corrupt_files = list(tmp_dir.glob("settings.json.corrupt.*.bak"))
            self.assertEqual(len(corrupt_files), 1)

    def test_settings_v6_legacy_watchdog_ignored_and_values_coerced(self):
        legacy_payload = {
            "last_hours": 999,             # clamp a 23
            "last_minutes": -5,            # clamp a 0
            "last_seconds": "bad",         # default 0
            "last_specific_time": "99:99:99",  # default 12:00:00
            "current_theme": 999,          # default DARK
            "current_language": True,      # rechaza bool -> default SPANISH
            "last_mode": "unknown",        # default COUNTDOWN
            "watchdog_enabled": True,      # campo eliminado v6.x -> ignorado sin error
            "idle_confirmation_seconds": 9999,  # clamp a 600
            "unknown_future_v8": "hello",
        }
        s = AppSettings.from_dict(legacy_payload)
        self.assertEqual(s.schema_version, 2)
        self.assertEqual(s.last_hours, 23)
        self.assertEqual(s.last_minutes, 0)
        self.assertEqual(s.last_seconds, 0)
        self.assertEqual(s.last_specific_time, "12:00:00")
        self.assertEqual(s.current_theme, Theme.DARK.value)
        self.assertEqual(s.current_language, Language.SPANISH.value)
        self.assertEqual(s.last_mode, ScheduleMode.COUNTDOWN.value)
        self.assertEqual(s.idle_confirmation_seconds, 600)
        self.assertFalse(hasattr(s, "watchdog_enabled"))

    def test_atomic_write_json_calls_fsync_and_retries_permission_error(self):
        with tempfile.TemporaryDirectory(prefix="powersloth_atomic_") as tmp:
            target = Path(tmp) / "nested" / "data.json"
            real_replace = os.replace
            attempts = {"n": 0}

            def flaky_replace(src, dst):
                attempts["n"] += 1
                if attempts["n"] < 2:
                    raise PermissionError("Simulated AV lock")
                return real_replace(src, dst)

            with patch("services.settings_manager.os.fsync") as mock_fsync, \
                 patch("services.settings_manager.os.replace", side_effect=flaky_replace), \
                 patch("services.settings_manager.time.sleep"):
                atomic_write_json(target, {"ok": True})

            self.assertGreaterEqual(mock_fsync.call_count, 1)
            self.assertEqual(attempts["n"], 2)
            self.assertEqual(json.loads(target.read_text(encoding="utf-8")), {"ok": True})

    def test_portable_flag_redirects_data_and_logs_dir(self):
        with tempfile.TemporaryDirectory(prefix="powersloth_portable_") as tmp:
            fake_base = Path(tmp)
            with patch("services.settings_manager._get_app_base_dir", return_value=fake_base):
                self.assertFalse(is_portable_mode())
                (fake_base / "portable.flag").write_text("", encoding="utf-8")
                self.assertTrue(is_portable_mode())
                self.assertEqual(get_data_dir(), fake_base / "data")
                self.assertEqual(get_logs_dir(), fake_base / "data" / "logs")

    def test_quarantine_corrupt_file_missing_returns_none(self):
        with tempfile.TemporaryDirectory(prefix="powersloth_q_") as tmp:
            missing = Path(tmp) / "nope.json"
            self.assertIsNone(quarantine_corrupt_file(missing))


if __name__ == "__main__":
    unittest.main()
