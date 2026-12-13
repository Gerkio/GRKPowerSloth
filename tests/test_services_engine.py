# -*- coding: utf-8 -*-
"""
Pruebas de motores de servicios: ProcessMonitorService / DownloadCompletionDetector,
ScheduleManager, SystemIntegration y UpdateManager (v7.0.0).
100% aisladas y deterministas (mocks de OS/HTTP/disco en temp dirs).
"""

from __future__ import annotations

import csv
import hashlib
import io
import json
import os
import struct
import subprocess
import tempfile
import time
import unittest
import urllib.error
from datetime import datetime, timedelta
from pathlib import Path
from unittest.mock import MagicMock, patch

from tests._helpers import REPO_ROOT, get_qapp, isolated_data_dir

from models.enums import MonitoringMode, PowerAction
from models.history_entry import HistoryEntry
from models.scheduled_event import RecurrenceType, ScheduledEvent
from services.process_monitor import (
    DownloadCompletionDetector,
    ProcessMonitorService,
    _MonitorSnapshot,
    _MonitorWorker,
    _parse_steam_library_folders,
    get_processes_with_windows,
)
from services.schedule_manager import ScheduleManager
from services.system_integration import (
    SingleInstanceGuard,
    SystemIntegration,
    TaskbarProgressHelper,
)
from managers.update_manager import (
    CheckWorker,
    DownloadWorker,
    UpdateManager,
    is_newer_version,
    is_trusted_update_url,
    is_valid_pe_executable,
    parse_semver,
)


def _make_fake_pe(path: Path, size: int = 1024 * 1024 + 64) -> str:
    """Genera un archivo sintético con cabecera DOS MZ + PE\\0\\0 válida y retorna su SHA-256."""
    buf = bytearray(size)
    buf[0:2] = b"MZ"
    pe_offset = 0x80
    struct.pack_into("<I", buf, 0x3C, pe_offset)
    buf[pe_offset : pe_offset + 4] = b"PE\x00\x00"
    path.write_bytes(buf)
    return hashlib.sha256(buf).hexdigest()


class TestProcessMonitorAndDetector(unittest.TestCase):
    """Verifica DownloadCompletionDetector, ProcessMonitorService y heurísticas de descargas."""

    @classmethod
    def setUpClass(cls):
        cls.app = get_qapp()

    def test_detector_ignores_other_bytes_and_caps_clock_jump(self):
        # El detector NO recibe ni usa other_bytes; solo read/write + net
        clock_now = [100.0]
        det = DownloadCompletionDetector(
            idle_confirmation_seconds=40.0,
            check_interval_seconds=2.0,
            clock=lambda: clock_now[0],
        )

        # Tráfico activo (2 MB/s) -> reinicia inactividad
        clock_now[0] = 102.0
        ev_active = det.evaluate(
            delta_read_bytes=0,
            delta_write_bytes=4 * 1024 * 1024,
            delta_net_recv_bytes=4 * 1024 * 1024,
            has_active_partial_file=False,
        )
        self.assertFalse(ev_active.is_sample_idle)
        self.assertEqual(ev_active.consecutive_idle_seconds, 0.0)
        self.assertFalse(ev_active.completed)

        # Salto de reloj de +120s en un solo tick -> incremento acotado a check_interval * 2 = 4.0s
        clock_now[0] = 222.0
        ev_jump = det.evaluate(
            delta_read_bytes=0,
            delta_write_bytes=0,
            delta_net_recv_bytes=0,
            has_active_partial_file=False,
        )
        self.assertTrue(ev_jump.is_sample_idle)
        self.assertLessEqual(ev_jump.consecutive_idle_seconds, 4.0 + 1e-6)
        self.assertFalse(ev_jump.completed, "Un salto de reloj jamás debe completar en 1 tick")

    def test_detector_partial_file_blocks_idle_and_reaches_completion(self):
        t = [0.0]
        # Mínimo permitido por el detector es 10s
        det = DownloadCompletionDetector(idle_confirmation_seconds=10.0, check_interval_seconds=2.0, clock=lambda: t[0])

        # Con archivo parcial activo y 0 tráfico -> NO cuenta inactividad
        t[0] = 2.0
        ev_locked = det.evaluate(0, 0, 0, has_active_partial_file=True)
        self.assertFalse(ev_locked.is_sample_idle)
        self.assertEqual(ev_locked.consecutive_idle_seconds, 0.0)

        # Sin archivo parcial -> acumula 2s por tick hasta 10s (5 ticks)
        ev = None
        for step in (4.0, 6.0, 8.0, 10.0, 12.0):
            t[0] = step
            ev = det.evaluate(0, 0, 0, has_active_partial_file=False)
        self.assertIsNotNone(ev)
        self.assertTrue(ev.completed)

    def test_process_monitor_access_denied_emits_error_and_does_not_count_idle(self):
        pm = ProcessMonitorService()
        pm._session_id = 7
        pm.monitoring_mode = MonitoringMode.ON_NETWORK_IDLE
        pm.monitored_pid = 9999
        pm.monitored_name = "elevated.exe"
        pm.monitoring_start_time = time.monotonic()

        errors = []
        successes = []
        pm.monitoring_error.connect(errors.append)
        pm.monitoring_success.connect(lambda: successes.append(True))

        snap = _MonitorSnapshot(
            session_id=7,
            mode=MonitoringMode.ON_NETWORK_IDLE,
            timestamp_mono=time.monotonic(),
            family_alive=True,
            visible_window_alive=True,
            delta_read_bytes=0,
            delta_write_bytes=0,
            delta_net_recv_bytes=100 * 1024 * 1024,
            has_active_partial_file=False,
            access_denied=True,
        )
        pm._on_sample_ready(snap)
        self.assertEqual(len(errors), 1)
        self.assertEqual(successes, [])
        self.assertEqual(pm.consecutive_idle_seconds, 0.0)
        self.assertFalse(pm.is_monitoring)

    def test_process_monitor_interval_reset_pause_resume_and_timeout(self):
        pm = ProcessMonitorService()
        fake_worker = MagicMock()
        fake_worker.isRunning.return_value = False
        # Mockear _MonitorWorker para evitar hilos OS innecesarios en este test de máquina de estados
        with patch("services.process_monitor.psutil.pid_exists", return_value=True), \
             patch("services.process_monitor.psutil.Process") as mock_proc_cls, \
             patch("services.process_monitor._MonitorWorker", return_value=fake_worker):
            mock_p = MagicMock()
            mock_p.name.return_value = "chrome.exe"
            mock_p.create_time.return_value = 12345.0
            mock_proc_cls.return_value = mock_p

            pm.start_monitoring_for_network_idle(1234, "chrome.exe", create_time=12345.0)
            self.assertEqual(pm.health_check_timer.interval(), 10000)

            # Pausa y reanudación
            paused_events = []
            pm.monitoring_paused_changed.connect(paused_events.append)
            self.assertTrue(pm.pause_monitoring())
            self.assertTrue(pm.is_paused)
            self.assertTrue(pm.resume_monitoring())
            self.assertFalse(pm.is_paused)
            self.assertEqual(paused_events, [True, False])

            # Al cambiar a ON_EXIT, health_check_timer DEBE restaurarse a 2000 ms (regresión P1)
            pm.start_monitoring_for_exit(1234, "chrome.exe", create_time=12345.0)
            self.assertEqual(pm.health_check_timer.interval(), ProcessMonitorService.CHECK_INTERVAL_MS)

            # Timeout 24h debe emitir monitoring_timeout y detener monitoreo
            timeouts = []
            pm.monitoring_timeout.connect(timeouts.append)
            pm.monitoring_start_time = time.monotonic() - (25 * 3600)
            pm._on_health_check()
            self.assertEqual(len(timeouts), 1)
            self.assertFalse(pm.is_monitoring)

        pm.shutdown()

    def test_process_monitor_pid_recycling_detects_exit_by_create_time(self):
        worker = _MonitorWorker(
            session_id=1,
            mode=MonitoringMode.ON_EXIT,
            monitored_pid=4321,
            monitored_name="render_app.exe",
            monitored_create_time=1000.0,
        )
        # Proceso reciclado con MISMO PID pero distinto create_time y distinto nombre
        recycled = MagicMock()
        recycled.info = {"pid": 4321, "ppid": 1, "name": "svchost.exe", "create_time": 9999.0}
        with patch("services.process_monitor.psutil.process_iter", return_value=[recycled]):
            family = worker._collect_process_family()
        self.assertEqual(family, {}, "Un PID reciclado con otro create_time NO debe pertenecer a la familia")

    def test_partial_download_detection_qbittorrent_steam_vdf_acf_and_zero_rglob(self):
        # Gate estático: cero llamadas a rglob en services/process_monitor.py
        pm_src = (REPO_ROOT / "services" / "process_monitor.py").read_text(encoding="utf-8")
        self.assertNotIn(".rglob(", pm_src)

        with tempfile.TemporaryDirectory(prefix="powersloth_dl_") as tmp:
            tmp_path = Path(tmp)

            # 1. Extensiones .!qB / .crdownload / .part en carpeta custom
            for ext_name in ("movie.mkv.!qB", "iso.bin.crdownload", "archive.zip.part"):
                dl_dir = tmp_path / f"dir_{ext_name}"
                dl_dir.mkdir()
                (dl_dir / ext_name).write_bytes(b"partial")
                w = _MonitorWorker(
                    session_id=1,
                    mode=MonitoringMode.ON_NETWORK_IDLE,
                    monitored_pid=100,
                    monitored_name="qbittorrent.exe" if ext_name.endswith(".!qB") else "chrome.exe",
                    monitored_create_time=1.0,
                    custom_download_folder=str(dl_dir),
                )
                self.assertTrue(
                    w._has_active_partial_download(str(dl_dir), {}),
                    f"Debió detectar archivo parcial {ext_name}",
                )

            # 2. Steam libraryfolders.vdf + appmanifest_*.acf con StateFlags descarga activa (1026 = downloading)
            steam_root = tmp_path / "Steam"
            lib_d = tmp_path / "SteamLibD"
            (steam_root / "steamapps").mkdir(parents=True)
            (lib_d / "steamapps").mkdir(parents=True)
            vdf = steam_root / "steamapps" / "libraryfolders.vdf"
            escaped_lib = str(lib_d).replace("\\", "\\\\")
            vdf.write_text(f'"libraryfolders"\n{{\n  "1"\n  {{\n    "path" "{escaped_lib}"\n  }}\n}}\n', encoding="utf-8")
            parsed_libs = _parse_steam_library_folders(vdf)
            self.assertIn(lib_d, parsed_libs)

            acf = lib_d / "steamapps" / "appmanifest_730.acf"
            acf.write_text('"AppState"\n{\n  "StateFlags" "1026"\n}\n', encoding="utf-8")
            w_steam = _MonitorWorker(
                session_id=2,
                mode=MonitoringMode.ON_NETWORK_IDLE,
                monitored_pid=200,
                monitored_name="steam.exe",
                monitored_create_time=1.0,
            )
            w_steam._steam_root = steam_root
            self.assertTrue(w_steam._has_active_partial_download("", {}))

            # StateFlags = 4 (fully installed, sin descarga) -> False
            acf.write_text('"AppState"\n{\n  "StateFlags" "4"\n}\n', encoding="utf-8")
            w_steam._steam_acf_cache.clear()
            self.assertFalse(w_steam._has_active_partial_download("", {}))

    def test_get_processes_with_windows_excludes_self_and_returns_defensive_copy(self):
        procs = get_processes_with_windows(force_refresh=True)
        self.assertIsInstance(procs, list)
        pids = {p.pid for p in procs}
        self.assertNotIn(os.getpid(), pids)
        cached = get_processes_with_windows(force_refresh=False)
        self.assertIsNot(procs, cached)


class TestScheduleManagerEngine(unittest.TestCase):
    """Verifica ScheduleManager aislado: cero wakeups en vacío, ventana post-due, precedencia, resume y export."""

    @classmethod
    def setUpClass(cls):
        cls.app = get_qapp()

    def test_zero_wakeups_when_no_enabled_events_and_post_due_window(self):
        with isolated_data_dir() as tmp_dir:
            sm = ScheduleManager(data_dir=tmp_dir, grace_seconds=120)
            sm.start_monitoring()
            self.assertFalse(sm._check_timer.isActive(), "Con 0 eventos habilitados el timer debe estar detenido")

            ev = ScheduledEvent(
                name="Nightly",
                action_type=PowerAction.SHUTDOWN.value,
                event_time="23:00",
                recurrence=RecurrenceType.ONCE,
                specific_date="2026-06-10",
                enabled=True,
            )
            events_changed_hits = []
            triggered = []
            sm.events_changed.connect(lambda: events_changed_hits.append(True))
            sm.event_triggered.connect(triggered.append)

            sm.add_event(ev)
            self.assertTrue(sm._check_timer.isActive(), "Con evento habilitado el timer debe arrancar")

            # 30s ANTES de las 23:00 -> JAMÁS dispara adelantado
            t_early = datetime(2026, 6, 10, 22, 59, 30).astimezone()
            self.assertEqual(sm.check_due_events(now=t_early), [])
            self.assertEqual(triggered, [])

            # 15s DESPUÉS de las 23:00 -> dispara y auto-deshabilita ONCE
            t_due = datetime(2026, 6, 10, 23, 0, 15).astimezone()
            fired = sm.check_due_events(now=t_due)
            self.assertEqual(len(fired), 1)
            self.assertEqual(len(triggered), 1)
            stored = sm.get_events()[0]
            self.assertFalse(stored.enabled, "Evento ONCE debe auto-deshabilitarse tras disparar")
            self.assertGreaterEqual(len(events_changed_hits), 2)
            self.assertFalse(sm._check_timer.isActive(), "Sin eventos activos tras ONCE, el timer debe volver a detenerse")
            sm.shutdown()

    def test_simultaneous_collision_precedence_and_find_conflicts(self):
        with isolated_data_dir() as tmp_dir:
            sm = ScheduleManager(data_dir=tmp_dir, grace_seconds=120)
            ev_sleep = ScheduledEvent(
                name="Sleep 23:00",
                action_type=PowerAction.SLEEP.value,
                event_time="23:00",
                recurrence=RecurrenceType.DAILY,
                enabled=True,
            )
            ev_shutdown = ScheduledEvent(
                name="Shutdown 23:00",
                action_type=PowerAction.SHUTDOWN.value,
                event_time="23:00",
                recurrence=RecurrenceType.DAILY,
                enabled=True,
            )
            sm.add_event(ev_sleep)
            # Conflicto dentro de ±5 min
            cand = ScheduledEvent(
                name="Near 23:03",
                action_type=PowerAction.RESTART.value,
                event_time="23:03",
                recurrence=RecurrenceType.DAILY,
                enabled=True,
            )
            ref = datetime(2026, 6, 10, 20, 0, 0).astimezone()
            self.assertEqual(len(sm.find_conflicts(cand, margin_minutes=5, now=ref)), 1)

            sm.add_event(ev_shutdown)
            winners = []
            sm.event_triggered.connect(winners.append)
            sm.check_due_events(now=datetime(2026, 6, 10, 23, 0, 10).astimezone())
            self.assertEqual(len(winners), 1)
            self.assertEqual(winners[0].action_type, PowerAction.SHUTDOWN.value)
            sm.shutdown()

    def test_handle_system_resume_logs_missed_without_surprise_shutdown(self):
        with isolated_data_dir() as tmp_dir:
            sm = ScheduleManager(data_dir=tmp_dir, grace_seconds=120)
            ev = ScheduledEvent(
                name="2AM Shutdown",
                action_type=PowerAction.SHUTDOWN.value,
                event_time="02:00",
                recurrence=RecurrenceType.ONCE,
                specific_date="2026-06-10",
                enabled=True,
                created_at=datetime(2026, 6, 9, 20, 0, 0).astimezone().isoformat(),
            )
            sm.add_event(ev)
            triggered = []
            sm.event_triggered.connect(triggered.append)

            # Despertar 6 horas tarde -> NO dispara apagado sorpresa, registra missed_asleep y deshabilita ONCE
            wake_time = datetime(2026, 6, 10, 8, 0, 0).astimezone()
            missed = sm.handle_system_resume(now=wake_time)
            self.assertEqual(len(missed), 1)
            self.assertEqual(triggered, [])
            self.assertFalse(sm.get_events()[0].enabled)
            hist = sm.query_history(only_errors=True)
            self.assertEqual(len(hist), 1)
            self.assertEqual(hist[0].reason, "history_reason_missed_asleep")
            self.assertFalse(hist[0].completed)
            sm.shutdown()

    def test_history_limit_query_and_csv_json_exports(self):
        with isolated_data_dir() as tmp_dir:
            sm = ScheduleManager(data_dir=tmp_dir, max_history_entries=5)
            for i in range(8):
                sm.log_action(
                    PowerAction.SHUTDOWN.value,
                    "monitor" if i % 2 == 0 else "countdown",
                    reason=f"reason_{i}",
                    monitored_process=f"app_{i}.exe" if i % 2 == 0 else None,
                    completed=(i != 7),
                    error_message="boom" if i == 7 else None,
                )
            self.assertEqual(len(sm.get_history(100)), 5)
            self.assertEqual(len(sm.query_history(only_errors=True)), 1)
            self.assertGreaterEqual(len(sm.query_history(search="app_")), 1)

            csv_path = tmp_dir / "hist.csv"
            json_path = tmp_dir / "hist.json"
            sm.export_history_csv(csv_path)
            sm.export_history_json(json_path)

            with open(csv_path, "r", encoding="utf-8-sig") as fh:
                rows = list(csv.reader(fh))
            self.assertEqual(len(rows), 6)  # header + 5 rows
            exported = json.loads(json_path.read_text(encoding="utf-8"))
            self.assertEqual(len(exported), 5)

            # Verificar límite también al recargar desde disco
            sm2 = ScheduleManager(data_dir=tmp_dir, max_history_entries=3)
            self.assertEqual(len(sm2.get_history(100)), 3)
            sm.shutdown()
            sm2.shutdown()


class TestSystemIntegration(unittest.TestCase):
    """Verifica contratos Win32 de SystemIntegration con mocks seguros (0 acciones reales de energía)."""

    def test_execute_power_action_uses_system32_no_window_and_raises_on_nonzero(self):
        ok_proc = MagicMock(returncode=0, stdout="", stderr="")
        with patch("services.system_integration.subprocess.run", return_value=ok_proc) as mock_run:
            SystemIntegration.execute_power_action(PowerAction.SHUTDOWN, force_close=True)
            args, kwargs = mock_run.call_args
            cmd = args[0]
            self.assertTrue(cmd[0].lower().endswith(r"\system32\shutdown.exe"))
            self.assertIn("/f", cmd)
            self.assertFalse(kwargs["shell"])
            self.assertEqual(kwargs["creationflags"], subprocess.CREATE_NO_WINDOW)

        fail_proc = MagicMock(returncode=1190, stdout="", stderr="Shutdown already scheduled")
        with patch("services.system_integration.subprocess.run", return_value=fail_proc):
            with self.assertRaises(RuntimeError):
                SystemIntegration.execute_power_action(PowerAction.RESTART_UEFI, force_close=False)

    def test_sleep_and_hibernate_enable_privilege_and_check_return(self):
        fake_powr = MagicMock()
        fake_powr.SetSuspendState.return_value = 1
        with patch.object(SystemIntegration, "_enable_shutdown_privilege", return_value=True) as mock_priv, \
             patch("services.system_integration.ctypes.WinDLL", return_value=fake_powr):
            SystemIntegration.execute_power_action(PowerAction.SLEEP)
            mock_priv.assert_called_once()
            self.assertEqual(fake_powr.SetSuspendState.call_count, 1)
            raw_args = [getattr(a, "value", a) for a in fake_powr.SetSuspendState.call_args.args]
            self.assertEqual(raw_args, [0, 0, 0])

        fake_powr.SetSuspendState.return_value = 0
        with patch.object(SystemIntegration, "_enable_shutdown_privilege", return_value=True), \
             patch("services.system_integration.ctypes.WinDLL", return_value=fake_powr), \
             patch("services.system_integration.ctypes.get_last_error", return_value=1314):
            with self.assertRaises(RuntimeError):
                SystemIntegration.execute_power_action(PowerAction.HIBERNATE)

    def test_lock_abort_keep_awake_check_support_and_single_instance(self):
        fake_user32 = MagicMock()
        fake_user32.LockWorkStation.return_value = 1
        with patch("services.system_integration.ctypes.WinDLL", return_value=fake_user32):
            SystemIntegration.lock_workstation()
            fake_user32.LockWorkStation.assert_called_once()

        with patch("services.system_integration.subprocess.run", return_value=MagicMock(returncode=0)):
            self.assertTrue(SystemIntegration.abort_shutdown())
        with patch("services.system_integration.subprocess.run", return_value=MagicMock(returncode=1116)):
            self.assertFalse(SystemIntegration.abort_shutdown())

        # Keep awake real (no destructivo: desactiva de inmediato)
        self.assertTrue(SystemIntegration.set_keep_awake(True))
        self.assertTrue(SystemIntegration.set_keep_awake(False))

        # Pre-chequeos reales (solo lectura Win32)
        for act in PowerAction:
            supported, key = SystemIntegration.check_action_support(act)
            self.assertIsInstance(supported, bool)
            self.assertIsInstance(key, str)

        # SingleInstanceGuard con mutex único de prueba
        uniq = f"Local\\GRKPowerSloth_QA_Test_{os.getpid()}_{time.time_ns()}"
        g1 = SingleInstanceGuard(mutex_name=uniq, wake_message_name=f"{uniq}_Wake")
        g2 = SingleInstanceGuard(mutex_name=uniq, wake_message_name=f"{uniq}_Wake")
        try:
            self.assertTrue(g1.acquire())
            self.assertTrue(g1.is_primary)
            self.assertGreater(g1.wake_message_id, 0)
            self.assertFalse(g2.acquire())
            self.assertFalse(g2.is_primary)
        finally:
            g2.release()
            g1.release()

        # TaskbarProgressHelper ciclo de vida no destructivo
        tb = TaskbarProgressHelper()
        self.assertIsInstance(tb.is_available, bool)
        tb.release()


class TestUpdateManagerSecurityAndLifecycle(unittest.TestCase):
    """Verifica SemVer, allowlist HTTPS, validación PE, SHA-256, errores HTTP, ETag, cancelación y .bat."""

    @classmethod
    def setUpClass(cls):
        cls.app = get_qapp()

    def test_semver_comparison_and_url_allowlist(self):
        self.assertTrue(is_newer_version("6.10.0", "6.3.0"))
        self.assertTrue(is_newer_version("6.4.0", "6.4.0-beta.1"))
        self.assertFalse(is_newer_version("6.4.0-beta.1", "6.4.0"))
        self.assertTrue(is_newer_version("V7.0.0", "6.3.0"))
        self.assertFalse(is_newer_version("7.0.0", "7.0.0"))
        self.assertGreater(parse_semver("7.0.0"), parse_semver("7.0.0-rc.1"))

        # Allowlist HTTPS GitHub
        self.assertTrue(is_trusted_update_url("https://github.com/Gerkio/GRKPowerSloth/releases/download/v7.0.0/app.exe"))
        self.assertTrue(is_trusted_update_url("https://objects.githubusercontent.com/some/asset.exe"))
        self.assertFalse(is_trusted_update_url("http://github.com/Gerkio/GRKPowerSloth/app.exe"))
        self.assertFalse(is_trusted_update_url("https://evil.example.com/app.exe"))
        self.assertFalse(is_trusted_update_url("file:///C:/Windows/calc.exe"))

    def test_pe_validation_rejects_html_and_truncated_accepts_valid(self):
        with tempfile.TemporaryDirectory(prefix="powersloth_pe_") as tmp:
            p_html = Path(tmp) / "captive.exe"
            p_html.write_bytes(b"<html><body>Wi-Fi Login</body></html>" * 40000)
            self.assertFalse(is_valid_pe_executable(p_html))

            p_small = Path(tmp) / "tiny.exe"
            p_small.write_bytes(b"MZ" + b"\x00" * 200)
            self.assertFalse(is_valid_pe_executable(p_small))

            p_ok = Path(tmp) / "valid.exe"
            _make_fake_pe(p_ok)
            self.assertTrue(is_valid_pe_executable(p_ok))

    def test_check_worker_handles_null_body_etag_304_and_typed_http_errors(self):
        # 1. body: null + digest SHA-256
        payload = json.dumps({
            "tag_name": "V9.0.0",
            "body": None,
            "assets": [{
                "name": "GRK_PowerSloth.exe",
                "browser_download_url": "https://github.com/Gerkio/GRKPowerSloth/releases/download/v9.0.0/GRK_PowerSloth.exe",
                "digest": "sha256:" + ("a" * 64),
            }],
        }).encode("utf-8")

        fake_resp = MagicMock()
        fake_resp.status = 200
        fake_resp.headers = {"ETag": '"etag-v9"'}
        fake_resp.read.return_value = payload
        fake_resp.__enter__.return_value = fake_resp
        fake_resp.__exit__.return_value = False

        fake_opener = MagicMock()
        fake_opener.open.return_value = fake_resp

        w = CheckWorker("https://api.github.com/repos/Gerkio/GRKPowerSloth/releases/latest", "7.0.0", manual_check=True)
        found = []
        etags = []
        w.update_found.connect(lambda v, u, c, s: found.append((v, u, c, s)))
        w.etag_received.connect(etags.append)
        with patch("managers.update_manager._build_trusted_opener", return_value=fake_opener):
            w.run()
        self.assertEqual(len(found), 1)
        self.assertEqual(found[0][0], "9.0.0")
        self.assertEqual(found[0][3], "a" * 64)
        self.assertEqual(etags, ['"etag-v9"'])

        # 2. HTTP 304 Not Modified (ETag cache hit) -> update_already_latest
        err_304 = urllib.error.HTTPError(w.api_url, 304, "Not Modified", {}, None)
        fake_opener.open.side_effect = err_304
        w304 = CheckWorker(w.api_url, "7.0.0", manual_check=True, etag='"etag-v9"')
        msgs_304 = []
        w304.check_message.connect(lambda k, a: msgs_304.append((k, a)))
        with patch("managers.update_manager._build_trusted_opener", return_value=fake_opener):
            w304.run()
        self.assertEqual(msgs_304, [("update_already_latest", ())])

        # 3. HTTP 403 rate-limit -> update_err_rate_limit
        err_403 = urllib.error.HTTPError(w.api_url, 403, "Forbidden", {"X-RateLimit-Remaining": "0"}, None)
        fake_opener.open.side_effect = err_403
        w403 = CheckWorker(w.api_url, "7.0.0", manual_check=True)
        msgs_403 = []
        w403.check_message.connect(lambda k, a: msgs_403.append((k, a)))
        with patch("managers.update_manager._build_trusted_opener", return_value=fake_opener):
            w403.run()
        self.assertEqual(msgs_403[0][0], "update_err_rate_limit")

        # 4. HTTP 500 -> update_err_http (500,)
        err_500 = urllib.error.HTTPError(w.api_url, 500, "Server Error", {}, None)
        fake_opener.open.side_effect = err_500
        w500 = CheckWorker(w.api_url, "7.0.0", manual_check=True)
        msgs_500 = []
        w500.check_message.connect(lambda k, a: msgs_500.append((k, a)))
        with patch("managers.update_manager._build_trusted_opener", return_value=fake_opener):
            w500.run()
        self.assertEqual(msgs_500[0][0], "update_err_http")
        self.assertEqual(str(msgs_500[0][1][0]), "500")

    def test_download_worker_verifies_sha256_and_apply_update_bat_safe_path(self):
        with tempfile.TemporaryDirectory(prefix="powersloth_ota_") as tmp:
            # Ruta hostil con espacios, & y tildes
            hostile_dir = Path(tmp) / "Apps & José Test"
            hostile_dir.mkdir()
            src_pe = hostile_dir / "source_pe.bin"
            valid_sha = _make_fake_pe(src_pe)
            raw_bytes = src_pe.read_bytes()

            target_new = hostile_dir / "GRK_PowerSloth.new"

            # 1. Descarga con SHA-256 incorrecto -> rechazada y .new eliminado
            fake_resp_bad = MagicMock()
            fake_resp_bad.headers = {"Content-Length": str(len(raw_bytes))}
            fake_resp_bad.geturl.return_value = "https://objects.githubusercontent.com/a.exe"
            stream_bad = io.BytesIO(raw_bytes)
            fake_resp_bad.read.side_effect = stream_bad.read
            fake_opener = MagicMock()
            fake_opener.open.return_value = fake_resp_bad

            dw_bad = DownloadWorker(
                "https://github.com/Gerkio/GRKPowerSloth/releases/download/v8.0.0/app.exe",
                target_new,
                expected_sha256="0" * 64,
            )
            res_bad = []
            dw_bad.download_finished.connect(lambda ok, msg: res_bad.append((ok, msg)))
            with patch("managers.update_manager._build_trusted_opener", return_value=fake_opener):
                dw_bad.run()
            self.assertEqual(res_bad[0][0], False)
            self.assertFalse(target_new.exists())

            # 2. Descarga con SHA-256 válido -> éxito
            fake_resp_ok = MagicMock()
            fake_resp_ok.headers = {"Content-Length": str(len(raw_bytes))}
            fake_resp_ok.geturl.return_value = "https://objects.githubusercontent.com/a.exe"
            stream_ok = io.BytesIO(raw_bytes)
            fake_resp_ok.read.side_effect = stream_ok.read
            fake_opener.open.return_value = fake_resp_ok

            dw_ok = DownloadWorker(
                "https://github.com/Gerkio/GRKPowerSloth/releases/download/v8.0.0/app.exe",
                target_new,
                expected_sha256=valid_sha,
            )
            res_ok = []
            dw_ok.download_finished.connect(lambda ok, msg: res_ok.append((ok, msg)))
            with patch("managers.update_manager._build_trusted_opener", return_value=fake_opener):
                dw_ok.run()
            self.assertEqual(res_ok[0][0], True)
            self.assertTrue(target_new.exists())

            # 3. apply_update genera update_runner.bat endurecido y lanza cmd.exe sin shell=True
            um = UpdateManager()
            um._last_expected_sha256 = valid_sha
            fake_exe = hostile_dir / "GRK_PowerSloth.exe"
            fake_exe.write_bytes(b"old")
            with patch.object(um, "_resolve_exe_path", return_value=fake_exe), \
                 patch("managers.update_manager.subprocess.Popen") as mock_popen:
                ok_apply = um.apply_update()
                self.assertTrue(ok_apply)
                args, kwargs = mock_popen.call_args
                self.assertIsInstance(args[0], list)
                self.assertEqual(args[0][0].lower(), "cmd.exe")
                self.assertFalse(kwargs.get("shell", False))
                self.assertEqual(Path(kwargs["cwd"]), hostile_dir)

            bat_content = (hostile_dir / "update_runner.bat").read_text(encoding="utf-8")
            self.assertIn("chcp 65001", bat_content)
            self.assertIn("DisableDelayedExpansion", bat_content)
            self.assertIn("ping -n 2 127.0.0.1", bat_content)
            self.assertIn("move /Y", bat_content)
            self.assertNotIn("timeout /t", bat_content)

            # 4. cancel_download no crashea sin worker activo
            um.cancel_download()
            um.shutdown()


if __name__ == "__main__":
    unittest.main()
