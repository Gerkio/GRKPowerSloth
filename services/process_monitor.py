# -*- coding: utf-8 -*-
"""
Servicio para monitorizar procesos y descargas en Windows (sin pywin32).

Arquitectura desacoplada:
1. Enumeración de ventanas en Win32 ctypes puro (sin pywin32), filtrando ventanas
   UWP cloaked (DWMWA_CLOAKED), excluyendo el propio PID y priorizando la ventana
   top-level no-toolwindow de mayor área por PID.
2. `DownloadCompletionDetector`: motor puro determinista y testeable sin Qt ni OS,
   con reloj inyectable, mediana móvil real (sin trampa de decaimiento exponencial)
   y fusión de señales sin `other_bytes`.
3. `_MonitorWorker(QThread)`: muestreo completamente off-thread (0 ms en hilo UI)
   en una sola pasada de procesos, caché por `(pid, create_time)`, mapa cliente→servicio,
   NICs filtradas, detección explícita de `AccessDenied` y candados de descarga acotados
   (0 `rglob("*")`, soporte Steam `libraryfolders.vdf` + `appmanifest_*.acf`).
4. `ProcessMonitorService(QObject)`: adaptador Qt con pausar/reanudar, timeout de 24h
   con señal explícita y ciclo de vida seguro de `QThread`.
"""

from __future__ import annotations

from collections import deque
import ctypes
from ctypes import wintypes
from dataclasses import dataclass
import logging
import os
from pathlib import Path
import re
import sys
import threading
import time
from typing import Callable, Dict, Iterable, List, Optional, Set, Tuple

import psutil
from PyQt6.QtCore import QObject, QThread, QTimer, pyqtSignal

from managers.localization_manager import LocalizationManager
from models.enums import MonitoringMode
from models.process_item import ProcessItem

logger = logging.getLogger(__name__)


# ===== CONSTANTES Y MAPAS =====

CLIENT_SERVICE_MAP: Dict[str, Tuple[str, ...]] = {
    "battle.net.exe": ("agent.exe",),
    "galaxyclient.exe": ("galaxycommunication.exe",),
    "xboxpcapp.exe": ("gamingservices.exe", "gamingservicesnet.exe"),
    "eadesktop.exe": ("eabackgroundservice.exe", "ealocalhostsvc.exe"),
    "epicgameslauncher.exe": ("epicwebhelper.exe",),
    "steam.exe": ("steamservice.exe", "steamwebhelper.exe"),
    "steamwebhelper.exe": ("steam.exe", "steamservice.exe"),
}

_RESIDENT_BROWSER_EXES: frozenset[str] = frozenset({
    "msedge.exe",
    "chrome.exe",
    "brave.exe",
    "opera.exe",
    "vivaldi.exe",
    "firefox.exe",
    "zen.exe",
    "arc.exe",
})

_DOWNLOAD_APP_KEYWORDS: Tuple[str, ...] = (
    "chrome",
    "msedge",
    "edge",
    "firefox",
    "opera",
    "brave",
    "vivaldi",
    "zen",
    "qbittorrent",
    "utorrent",
    "torrent",
    "deluge",
    "transmission",
    "idm",
    "idman",
    "jdownloader",
    "javaw",
    "fdm",
    "aria2",
    "motrix",
    "downloader",
    "steam",
    "epicgameslauncher",
    "galaxyclient",
)

_PARTIAL_DOWNLOAD_EXTENSIONS: Tuple[str, ...] = (
    ".crdownload",
    ".part",
    ".opdownload",
    ".!ut",
    ".!qb",
    ".bc!",
    ".download",
    ".fdmdownload",
    ".aria2",
    ".incomplete",
    ".tmp",
)

_IGNORED_NIC_KEYWORDS: Tuple[str, ...] = (
    "loopback",
    "isatap",
    "teredo",
    "vethernet",
    "hyper-v",
    "wsl",
    "vmware",
    "virtualbox",
    "vbox",
    "docker",
    "tailscale",
    "zerotier",
    "wintun",
    "wireguard",
    "nordlynx",
    "tap-windows",
    "openvpn",
    "npcap",
    "bluetooth",
)

# Flags activos de Steam appmanifest_*.acf (StateFlags):
# 4 = FullyInstalled; 512 = UpdatePaused (excluido); bits activos de descarga/staging/validación:
_STEAM_ACTIVE_STATE_MASK = (
    256      # UpdateRunning
    | 1024   # UpdateStarted
    | 131072   # Validating
    | 262144   # AddingFiles
    | 524288   # Preallocating
    | 1048576  # Downloading
    | 2097152  # Staging
    | 4194304  # Committing
)
_STEAM_PAUSED_FLAG = 512
_STEAM_STATE_FLAGS_RE = re.compile(r'"StateFlags"\s+"(\d+)"')
_STEAM_VDF_PATH_RE = re.compile(r'"path"\s+"([^"]+)"', re.IGNORECASE)

_PARTIAL_FILE_MAX_AGE_SECONDS = 45.0
_DOWNLOADS_SCAN_MAX_ENTRIES = 2000
_STEAM_SCAN_MAX_ENTRIES = 200


def _median(values: Iterable[float]) -> float:
    """Calcula la mediana sin importar `statistics`/`decimal` (ahorra peso en PyInstaller)."""
    ordered = sorted(values)
    n = len(ordered)
    if n == 0:
        return 0.0
    mid = n // 2
    return ordered[mid] if (n % 2 == 1) else (ordered[mid - 1] + ordered[mid]) * 0.5


def _format_speed(bytes_per_sec: float) -> str:
    """Convierte bytes/segundo a cadena legible."""
    if bytes_per_sec < 1024:
        return f"{bytes_per_sec:.0f} B/s"
    if bytes_per_sec < 1024 * 1024:
        return f"{bytes_per_sec / 1024:.1f} KB/s"
    return f"{bytes_per_sec / (1024 * 1024):.1f} MB/s"


# ===== WIN32 CTYPES PURO (CERO PYWIN32) =====

_GWL_EXSTYLE = -20
_GW_OWNER = 4
_WS_EX_TOOLWINDOW = 0x00000080
_WS_EX_APPWINDOW = 0x00040000
_DWMWA_CLOAKED = 14


def _get_win32_apis():
    """Configura firmas ctypes de user32/dwmapi bajo demanda en Windows."""
    if sys.platform != "win32":
        return None, None
    user32 = ctypes.WinDLL("user32", use_last_error=True)
    user32.IsWindowVisible.argtypes = [wintypes.HWND]
    user32.IsWindowVisible.restype = wintypes.BOOL
    user32.IsIconic.argtypes = [wintypes.HWND]
    user32.IsIconic.restype = wintypes.BOOL
    user32.GetWindowTextLengthW.argtypes = [wintypes.HWND]
    user32.GetWindowTextLengthW.restype = ctypes.c_int
    user32.GetWindowTextW.argtypes = [wintypes.HWND, wintypes.LPWSTR, ctypes.c_int]
    user32.GetWindowTextW.restype = ctypes.c_int
    user32.GetWindowRect.argtypes = [wintypes.HWND, ctypes.POINTER(wintypes.RECT)]
    user32.GetWindowRect.restype = wintypes.BOOL
    user32.GetWindowThreadProcessId.argtypes = [wintypes.HWND, ctypes.POINTER(wintypes.DWORD)]
    user32.GetWindowThreadProcessId.restype = wintypes.DWORD
    user32.GetWindowLongW.argtypes = [wintypes.HWND, ctypes.c_int]
    user32.GetWindowLongW.restype = wintypes.LONG
    user32.GetWindow.argtypes = [wintypes.HWND, wintypes.UINT]
    user32.GetWindow.restype = wintypes.HWND

    dwmapi = None
    try:
        dwmapi = ctypes.WinDLL("dwmapi", use_last_error=True)
        dwmapi.DwmGetWindowAttribute.argtypes = [
            wintypes.HWND,
            wintypes.DWORD,
            ctypes.c_void_p,
            wintypes.DWORD,
        ]
        dwmapi.DwmGetWindowAttribute.restype = ctypes.c_long
    except OSError:
        dwmapi = None
    return user32, dwmapi


_WIN32_APIS_LOCK = threading.Lock()
_WIN32_APIS_CACHE: Optional[Tuple[object, object]] = None


def _win32_apis():
    global _WIN32_APIS_CACHE
    if _WIN32_APIS_CACHE is None:
        with _WIN32_APIS_LOCK:
            if _WIN32_APIS_CACHE is None:
                _WIN32_APIS_CACHE = _get_win32_apis()
    return _WIN32_APIS_CACHE


def _is_window_cloaked(dwmapi, hwnd) -> bool:
    if dwmapi is None:
        return False
    cloaked = wintypes.DWORD(0)
    try:
        hr = dwmapi.DwmGetWindowAttribute(
            hwnd,
            _DWMWA_CLOAKED,
            ctypes.byref(cloaked),
            ctypes.sizeof(cloaked),
        )
        return hr == 0 and cloaked.value != 0
    except Exception:
        return False


def _has_visible_window_for_pids(target_pids: Set[int]) -> bool:
    """Devuelve True si alguno de los PIDs conserva al menos una ventana visible no-cloaked."""
    if not target_pids or sys.platform != "win32":
        return False
    user32, dwmapi = _win32_apis()
    if user32 is None:
        return False

    found = False
    enum_proc_type = ctypes.WINFUNCTYPE(wintypes.BOOL, wintypes.HWND, wintypes.LPARAM)

    def _callback(hwnd, _lparam):
        nonlocal found
        try:
            if not user32.IsWindowVisible(hwnd):
                return True
            pid_val = wintypes.DWORD(0)
            user32.GetWindowThreadProcessId(hwnd, ctypes.byref(pid_val))
            if pid_val.value not in target_pids:
                return True
            if _is_window_cloaked(dwmapi, hwnd):
                return True
            ex_style = user32.GetWindowLongW(hwnd, _GWL_EXSTYLE)
            is_tool = bool(ex_style & _WS_EX_TOOLWINDOW) and not bool(ex_style & _WS_EX_APPWINDOW)
            if is_tool:
                return True
            if user32.GetWindowTextLengthW(hwnd) <= 0:
                return True
            if not user32.IsIconic(hwnd):
                rect = wintypes.RECT()
                if not user32.GetWindowRect(hwnd, ctypes.byref(rect)):
                    return True
                if (rect.right - rect.left) <= 0 or (rect.bottom - rect.top) <= 0:
                    return True
            found = True
            return False  # Detener enumeración en el primer hallazgo
        except Exception:
            return True

    user32.EnumWindows(enum_proc_type(_callback), 0)
    return found


# ===== DETECTOR DETERMINISTA (PURO, SIN QT NI OS) =====

@dataclass(frozen=True, slots=True)
class DetectorEvaluation:
    """Resultado inmutable de una evaluación de descarga."""
    effective_rate: float
    adaptive_threshold: float
    is_sample_idle: bool
    consecutive_idle_seconds: float
    idle_confirmation_seconds: float
    completed: bool
    restarted_verification: bool


class DownloadCompletionDetector:
    """
    Motor puro y determinista de detección de fin de descarga.
    100% testeable con reloj inyectable sin Qt ni syscalls del SO.
    """

    CHECK_INTERVAL_SECONDS = 2.0
    HISTORY_WINDOW_SIZE = 15
    DEFAULT_IDLE_CONFIRMATION_SECONDS = 40.0
    IDLE_FLOOR_BYTES_PER_SEC = 35 * 1024       # 35 KB/s piso
    ACTIVE_CEILING_BYTES_PER_SEC = 150 * 1024  # 150 KB/s techo
    DISK_ACTIVE_THRESHOLD_BYTES = 250 * 1024   # 250 KB/s disco

    def __init__(
        self,
        idle_confirmation_seconds: float = DEFAULT_IDLE_CONFIRMATION_SECONDS,
        check_interval_seconds: float = CHECK_INTERVAL_SECONDS,
        history_window_size: int = HISTORY_WINDOW_SIZE,
        clock: Optional[Callable[[], float]] = None,
    ):
        self._clock: Callable[[], float] = clock or time.monotonic
        self.check_interval_seconds = max(0.5, float(check_interval_seconds))
        self.idle_confirmation_seconds = max(10.0, min(float(idle_confirmation_seconds), 600.0))
        self.network_history: deque[float] = deque(maxlen=max(3, int(history_window_size)))
        self.consecutive_idle_seconds: float = 0.0
        self._last_eval_time: Optional[float] = None

    def set_idle_confirmation_seconds(self, seconds: float) -> None:
        self.idle_confirmation_seconds = max(10.0, min(float(seconds), 600.0))

    def reset(self, now: Optional[float] = None) -> None:
        self.network_history.clear()
        self.consecutive_idle_seconds = 0.0
        self._last_eval_time = now

    def evaluate(
        self,
        delta_read_bytes: int,
        delta_write_bytes: int,
        delta_net_recv_bytes: int,
        has_active_partial_file: bool = False,
        now: Optional[float] = None,
        interval_sec: Optional[float] = None,
    ) -> DetectorEvaluation:
        """Evalúa una muestra de I/O real (sin other_bytes) y tráfico NIC filtrado."""
        if interval_sec is None:
            ts = self._clock() if now is None else float(now)
            if self._last_eval_time is None:
                raw_interval = self.check_interval_seconds
            else:
                raw_interval = max(0.5, ts - self._last_eval_time)
            self._last_eval_time = ts
        else:
            raw_interval = max(0.5, float(interval_sec))
            if now is not None:
                self._last_eval_time = float(now)

        read_b = max(0, int(delta_read_bytes))
        write_b = max(0, int(delta_write_bytes))
        net_b = max(0, int(delta_net_recv_bytes))

        rate_write = write_b / raw_interval
        rate_disk_io = (write_b + read_b) / raw_interval
        rate_net = net_b / raw_interval

        # Fusión de señales SIN other_bytes (evita falsos negativos por GPU/IPC)
        if rate_disk_io > self.DISK_ACTIVE_THRESHOLD_BYTES:
            effective_rate = rate_disk_io
        elif rate_write > 512.0:
            effective_rate = max(rate_write, min(rate_net, rate_write * 2.0))
        else:
            effective_rate = min(rate_net, rate_disk_io)

        self.network_history.append(effective_rate)

        # Mediana móvil real sobre network_history (inmune a picos y sin trampa de decaimiento)
        rolling_median = _median(self.network_history)
        adaptive_threshold = max(
            self.IDLE_FLOOR_BYTES_PER_SEC,
            min(rolling_median * 0.10, self.ACTIVE_CEILING_BYTES_PER_SEC),
        )

        is_sample_idle = (effective_rate < adaptive_threshold) and (not has_active_partial_file)

        # Acotar cada incremento para evitar disparos instantáneos tras pausas/retrasos
        max_step = self.check_interval_seconds * 2.0
        idle_increment = min(raw_interval, max_step)

        restarted_verification = False
        if is_sample_idle:
            self.consecutive_idle_seconds += idle_increment
        else:
            if self.consecutive_idle_seconds > 0.0:
                restarted_verification = True
            self.consecutive_idle_seconds = 0.0

        completed = self.consecutive_idle_seconds >= self.idle_confirmation_seconds

        return DetectorEvaluation(
            effective_rate=effective_rate,
            adaptive_threshold=adaptive_threshold,
            is_sample_idle=is_sample_idle,
            consecutive_idle_seconds=self.consecutive_idle_seconds,
            idle_confirmation_seconds=self.idle_confirmation_seconds,
            completed=completed,
            restarted_verification=restarted_verification,
        )


# ===== UTILIDADES DE RUTAS DE DESCARGA Y STEAM =====

def _resolve_windows_downloads_dir() -> Path:
    """Resuelve la carpeta real de Descargas de Windows (User Shell Folders) con fallback."""
    fallback = Path.home() / "Downloads"
    if sys.platform != "win32":
        return fallback
    try:
        import winreg
        key_path = r"Software\Microsoft\Windows\CurrentVersion\Explorer\User Shell Folders"
        with winreg.OpenKey(winreg.HKEY_CURRENT_USER, key_path) as key:
            for value_name in ("{374DE290-123F-4565-9164-39C4925E467B}", "{7D83EE9B-2244-4E70-B1F5-5393042AF1E4}"):
                try:
                    raw_val, _ = winreg.QueryValueEx(key, value_name)
                    if isinstance(raw_val, str) and raw_val.strip():
                        expanded = Path(os.path.expandvars(raw_val.strip()))
                        if expanded.exists():
                            return expanded
                except FileNotFoundError:
                    continue
    except OSError:
        pass
    return fallback


def _resolve_steam_install_path() -> Optional[Path]:
    """Resuelve SteamPath desde el registro de Windows."""
    if sys.platform != "win32":
        return None
    try:
        import winreg
        candidates = (
            (winreg.HKEY_CURRENT_USER, r"Software\Valve\Steam", "SteamPath"),
            (winreg.HKEY_LOCAL_MACHINE, r"SOFTWARE\WOW6432Node\Valve\Steam", "InstallPath"),
            (winreg.HKEY_LOCAL_MACHINE, r"SOFTWARE\Valve\Steam", "InstallPath"),
        )
        for root, subkey, val_name in candidates:
            try:
                with winreg.OpenKey(root, subkey) as key:
                    raw, _ = winreg.QueryValueEx(key, val_name)
                    if isinstance(raw, str) and raw.strip():
                        p = Path(raw.strip())
                        if p.exists():
                            return p
            except OSError:
                continue
    except Exception:
        pass
    return None


def _parse_steam_library_folders(vdf_path: Path) -> List[Path]:
    """Extrae las rutas de bibliotecas Steam desde libraryfolders.vdf."""
    libraries: List[Path] = []
    seen: Set[str] = set()
    try:
        text = vdf_path.read_text(encoding="utf-8", errors="ignore")
        for match in _STEAM_VDF_PATH_RE.finditer(text):
            raw = match.group(1).replace("\\\\", "\\").strip()
            if not raw:
                continue
            p = Path(raw)
            norm = os.path.normcase(str(p))
            if norm not in seen and p.exists():
                seen.add(norm)
                libraries.append(p)
    except OSError:
        pass
    return libraries


def _is_ignored_nic(name: str) -> bool:
    lower = name.lower()
    return any(keyword in lower for keyword in _IGNORED_NIC_KEYWORDS)


def _sample_filtered_nic_recv() -> Optional[Dict[str, int]]:
    """Lee contadores de recepción por NIC física filtrando loopback y adaptadores virtuales."""
    try:
        pernic = psutil.net_io_counters(pernic=True)
    except Exception:
        return None
    if not pernic:
        return None

    filtered: Dict[str, int] = {}
    non_loopback: Dict[str, int] = {}
    for nic_name, counters in pernic.items():
        if counters is None:
            continue
        recv = int(getattr(counters, "bytes_recv", 0))
        if "loopback" not in nic_name.lower():
            non_loopback[nic_name] = recv
        if not _is_ignored_nic(nic_name):
            filtered[nic_name] = recv

    if filtered:
        return filtered
    return non_loopback if non_loopback else None


# ===== SNAPSHOT Y WORKER OFF-THREAD =====

@dataclass(frozen=True, slots=True)
class _MonitorSnapshot:
    """Instantánea inmutable emitida por `_MonitorWorker` al hilo principal."""
    session_id: int
    mode: MonitoringMode
    timestamp_mono: float
    family_alive: bool
    visible_window_alive: bool
    delta_read_bytes: int
    delta_write_bytes: int
    delta_net_recv_bytes: int
    has_active_partial_file: bool
    access_denied: bool
    error: Optional[str] = None


class _MonitorWorker(QThread):
    """Hilo dedicado de muestreo del SO (0 ms de bloqueo en el hilo de UI)."""

    sample_ready = pyqtSignal(object)  # _MonitorSnapshot

    def __init__(
        self,
        session_id: int,
        mode: MonitoringMode,
        monitored_pid: int,
        monitored_name: str,
        monitored_create_time: float,
        interval_sec: float = 2.0,
        custom_download_folder: str = "",
        parent: Optional[QObject] = None,
    ):
        super().__init__(parent)
        self._session_id = session_id
        self._mode = mode
        self._monitored_pid = monitored_pid
        self._monitored_name = monitored_name
        self._monitored_name_lower = monitored_name.lower()
        self._monitored_create_time = monitored_create_time
        self._interval_sec = max(0.5, float(interval_sec))

        self._stop_event = threading.Event()
        self._state_lock = threading.Lock()
        self._paused = False
        self._custom_download_folder = custom_download_folder.strip()

        # Cachés locales del worker (solo tocadas por este hilo)
        self._proc_cache: Dict[Tuple[int, float], psutil.Process] = {}
        self._last_proc_io: Dict[Tuple[int, float], Tuple[int, int]] = {}
        self._last_nic_recv: Optional[Dict[str, int]] = None
        self._default_downloads_dir: Optional[Path] = None
        self._steam_root: Optional[Path] = None
        self._steam_vdf_cache: Tuple[Optional[Path], float, List[Path]] = (None, -1.0, [])
        self._steam_acf_cache: Dict[str, Tuple[float, int]] = {}
        self._needs_baseline_resync = True

    def set_paused(self, paused: bool) -> None:
        with self._state_lock:
            was_paused = self._paused
            self._paused = bool(paused)
            if was_paused and not self._paused:
                # Re-sincronizar contadores al reanudar para descartar bytes acumulados en pausa
                self._needs_baseline_resync = True

    def set_custom_download_folder(self, folder: str) -> None:
        with self._state_lock:
            self._custom_download_folder = (folder or "").strip()

    def request_stop(self) -> None:
        self._stop_event.set()
        self.requestInterruption()

    def run(self) -> None:
        try:
            self._default_downloads_dir = _resolve_windows_downloads_dir()
            if "steam" in self._monitored_name_lower:
                self._steam_root = _resolve_steam_install_path()

            # Inicializar línea base para ON_NETWORK_IDLE
            if self._mode == MonitoringMode.ON_NETWORK_IDLE:
                self._init_baselines()

            while not self._stop_event.is_set() and not self.isInterruptionRequested():
                if self._stop_event.wait(self._interval_sec):
                    break
                if self.isInterruptionRequested():
                    break

                with self._state_lock:
                    paused = self._paused
                    needs_resync = self._needs_baseline_resync
                    custom_folder = self._custom_download_folder
                    if needs_resync and not paused:
                        self._needs_baseline_resync = False

                if paused:
                    continue

                if needs_resync and self._mode == MonitoringMode.ON_NETWORK_IDLE:
                    self._init_baselines()
                    continue

                snapshot = self._collect_snapshot(custom_folder)
                if not self._stop_event.is_set() and not self.isInterruptionRequested():
                    self.sample_ready.emit(snapshot)
        except Exception as exc:
            logger.exception("Error fatal en _MonitorWorker: %s", exc)
            if not self._stop_event.is_set():
                self.sample_ready.emit(
                    _MonitorSnapshot(
                        session_id=self._session_id,
                        mode=self._mode,
                        timestamp_mono=time.monotonic(),
                        family_alive=True,
                        visible_window_alive=True,
                        delta_read_bytes=0,
                        delta_write_bytes=0,
                        delta_net_recv_bytes=0,
                        has_active_partial_file=False,
                        access_denied=False,
                        error=str(exc),
                    )
                )

    def _init_baselines(self) -> None:
        family = self._collect_process_family()
        self._last_proc_io.clear()
        for key, proc in family.items():
            try:
                io = proc.io_counters()
                self._last_proc_io[key] = (int(io.read_bytes), int(io.write_bytes))
            except (psutil.NoSuchProcess, psutil.AccessDenied, OSError):
                continue
        self._last_nic_recv = _sample_filtered_nic_recv()

    def _collect_process_family(self) -> Dict[Tuple[int, float], psutil.Process]:
        """Obtiene la familia de procesos en UNA SOLA pasada (sin proc.status() ni create_time global)."""
        target_names: Set[str] = set()
        if self._monitored_name_lower:
            target_names.add(self._monitored_name_lower)
            for svc in CLIENT_SERVICE_MAP.get(self._monitored_name_lower, ()):
                target_names.add(svc)

        by_pid: Dict[int, Tuple[int, str, psutil.Process]] = {}
        children_map: Dict[int, List[int]] = {}

        for proc in psutil.process_iter(["pid", "ppid", "name"]):
            try:
                info = proc.info
                pid = info["pid"]
                if pid is None:
                    continue
                ppid = info.get("ppid") or 0
                name = (info.get("name") or "").lower()
                by_pid[pid] = (ppid, name, proc)
                children_map.setdefault(ppid, []).append(pid)
            except (psutil.NoSuchProcess, psutil.AccessDenied, OSError):
                continue

        matched_pids: Set[int] = set()

        # 1. Validar proceso raíz por (pid, create_time) para impedir reciclaje de PID
        root_entry = by_pid.get(self._monitored_pid)
        if root_entry is not None:
            _ppid, rname, rproc = root_entry
            try:
                rctime = float(rproc.create_time())
            except (psutil.NoSuchProcess, psutil.AccessDenied, OSError):
                rctime = 0.0

            is_same_instance = False
            if self._monitored_create_time > 0.0 and rctime > 0.0:
                is_same_instance = abs(rctime - self._monitored_create_time) < 1.0
            elif self._monitored_name_lower:
                is_same_instance = (rname == self._monitored_name_lower)
            else:
                is_same_instance = True

            if is_same_instance:
                # BFS sobre hijos recursivos desde el mismo snapshot (cero syscalls extra)
                queue = deque([self._monitored_pid])
                while queue:
                    curr = queue.popleft()
                    if curr in matched_pids:
                        continue
                    matched_pids.add(curr)
                    for child_pid in children_map.get(curr, ()):
                        if child_pid not in matched_pids:
                            queue.append(child_pid)

        # 2. Hermanos con el mismo ejecutable + servicios mapeados (cliente -> servicio)
        if target_names:
            for pid, (_ppid, name, _proc) in by_pid.items():
                if name in target_names:
                    matched_pids.add(pid)

        # 3. Reutilizar objetos psutil.Process en caché indexada por (pid, create_time)
        #    Consultando create_time SOLO para los pocos PIDs coincidentes (~1-15 en vez de ~250)
        family: Dict[Tuple[int, float], psutil.Process] = {}
        for pid in matched_pids:
            entry = by_pid.get(pid)
            if entry is None:
                continue
            _ppid, _name, proc = entry
            try:
                ctime = float(proc.create_time())
            except (psutil.NoSuchProcess, psutil.AccessDenied, OSError):
                ctime = 0.0
            key = (pid, ctime)
            cached = self._proc_cache.get(key)
            if cached is None:
                self._proc_cache[key] = proc
                cached = proc
            family[key] = cached

        # Podar entradas obsoletas de la caché
        if len(self._proc_cache) > len(family) + 32:
            stale = [k for k in self._proc_cache if k not in family]
            for k in stale:
                self._proc_cache.pop(k, None)

        return family

    def _collect_snapshot(self, custom_download_folder: str) -> _MonitorSnapshot:
        ts_mono = time.monotonic()
        try:
            family = self._collect_process_family()
            family_alive = bool(family)

            if self._mode == MonitoringMode.ON_EXIT:
                visible_alive = family_alive
                if family_alive and self._monitored_name_lower in _RESIDENT_BROWSER_EXES:
                    family_pids = {pid for pid, _ctime in family.keys()}
                    visible_alive = _has_visible_window_for_pids(family_pids)
                return _MonitorSnapshot(
                    session_id=self._session_id,
                    mode=self._mode,
                    timestamp_mono=ts_mono,
                    family_alive=family_alive,
                    visible_window_alive=visible_alive,
                    delta_read_bytes=0,
                    delta_write_bytes=0,
                    delta_net_recv_bytes=0,
                    has_active_partial_file=False,
                    access_denied=False,
                )

            # Modo ON_NETWORK_IDLE
            if not family_alive:
                self._last_proc_io.clear()
                return _MonitorSnapshot(
                    session_id=self._session_id,
                    mode=self._mode,
                    timestamp_mono=ts_mono,
                    family_alive=False,
                    visible_window_alive=False,
                    delta_read_bytes=0,
                    delta_write_bytes=0,
                    delta_net_recv_bytes=0,
                    has_active_partial_file=False,
                    access_denied=False,
                )

            # 1. Delta de I/O real (SOLO read_bytes y write_bytes, SIN other_bytes)
            current_io: Dict[Tuple[int, float], Tuple[int, int]] = {}
            delta_read = 0
            delta_write = 0
            io_ok_count = 0
            access_denied_count = 0

            for key, proc in family.items():
                try:
                    io = proc.io_counters()
                    read_b = int(io.read_bytes)
                    write_b = int(io.write_bytes)
                    current_io[key] = (read_b, write_b)
                    io_ok_count += 1
                    prev = self._last_proc_io.get(key)
                    if prev is not None:
                        delta_read += max(0, read_b - prev[0])
                        delta_write += max(0, write_b - prev[1])
                except psutil.AccessDenied:
                    access_denied_count += 1
                except (psutil.NoSuchProcess, OSError):
                    continue

            self._last_proc_io = current_io
            all_access_denied = (io_ok_count == 0 and access_denied_count > 0)

            # 2. Delta de red por NIC física filtrada (descartando cambios de conjunto/resets)
            delta_net = 0
            curr_nic = _sample_filtered_nic_recv()
            if curr_nic is None:
                self._last_nic_recv = None
            elif self._last_nic_recv is None:
                self._last_nic_recv = curr_nic
            elif set(curr_nic.keys()) != set(self._last_nic_recv.keys()):
                # Cambió el conjunto de interfaces (VPN/Wi-Fi); descartar delta de este tick
                self._last_nic_recv = curr_nic
            else:
                for nic_name, recv_now in curr_nic.items():
                    recv_prev = self._last_nic_recv.get(nic_name, recv_now)
                    if recv_now >= recv_prev:
                        delta_net += (recv_now - recv_prev)
                self._last_nic_recv = curr_nic

            # 3. Candado acotado de archivos de descarga parciales
            has_partial = False
            if not all_access_denied:
                has_partial = self._has_active_partial_download(custom_download_folder, family)

            return _MonitorSnapshot(
                session_id=self._session_id,
                mode=self._mode,
                timestamp_mono=ts_mono,
                family_alive=True,
                visible_window_alive=True,
                delta_read_bytes=delta_read,
                delta_write_bytes=delta_write,
                delta_net_recv_bytes=delta_net,
                has_active_partial_file=has_partial,
                access_denied=all_access_denied,
            )
        except Exception as exc:
            logger.exception("Error recolectando snapshot de proceso: %s", exc)
            return _MonitorSnapshot(
                session_id=self._session_id,
                mode=self._mode,
                timestamp_mono=ts_mono,
                family_alive=True,
                visible_window_alive=True,
                delta_read_bytes=0,
                delta_write_bytes=0,
                delta_net_recv_bytes=0,
                has_active_partial_file=False,
                access_denied=False,
                error=str(exc),
            )

    def _has_active_partial_download(
        self,
        custom_download_folder: str,
        family: Dict[Tuple[int, float], psutil.Process],
    ) -> bool:
        """Comprueba candados de descarga recientes con coste acotado (0 rglob)."""
        now_wall = time.time()
        target_name = self._monitored_name_lower

        # 1. Steam multi-disco (libraryfolders.vdf + appmanifest_*.acf + scandir acotado)
        if "steam" in target_name:
            if self._check_steam_downloads(now_wall, family):
                return True

        # 2. Navegadores, clientes torrent y gestores de descargas
        if any(kw in target_name for kw in _DOWNLOAD_APP_KEYWORDS):
            dirs_to_scan: List[Path] = []
            seen_dirs: Set[str] = set()

            if custom_download_folder:
                custom_p = Path(custom_download_folder)
                if custom_p.exists() and custom_p.is_dir():
                    norm = os.path.normcase(str(custom_p))
                    seen_dirs.add(norm)
                    dirs_to_scan.append(custom_p)

            if self._default_downloads_dir and self._default_downloads_dir.exists():
                norm = os.path.normcase(str(self._default_downloads_dir))
                if norm not in seen_dirs:
                    seen_dirs.add(norm)
                    dirs_to_scan.append(self._default_downloads_dir)

            for folder in dirs_to_scan:
                if self._scan_folder_for_partials(folder, now_wall):
                    return True

        return False

    def _scan_folder_for_partials(self, folder: Path, now_wall: float) -> bool:
        """Escanea una carpeta con os.scandir filtrando extensión ANTES de stat()."""
        scanned = 0
        try:
            with os.scandir(folder) as it:
                for entry in it:
                    scanned += 1
                    if scanned > _DOWNLOADS_SCAN_MAX_ENTRIES:
                        break
                    name_lower = entry.name.lower()
                    if not name_lower.endswith(_PARTIAL_DOWNLOAD_EXTENSIONS):
                        continue
                    try:
                        if not entry.is_file(follow_symlinks=False):
                            continue
                        st = entry.stat(follow_symlinks=False)
                        age = now_wall - st.st_mtime
                        if 0.0 <= age < _PARTIAL_FILE_MAX_AGE_SECONDS:
                            if name_lower.endswith(".tmp") and st.st_size <= 0:
                                continue
                            return True
                    except OSError:
                        continue
        except OSError:
            pass
        return False

    def _get_steam_libraries(self, family: Dict[Tuple[int, float], psutil.Process]) -> List[Path]:
        """Resuelve y cachea (por mtime de libraryfolders.vdf) todas las bibliotecas Steam."""
        if self._steam_root is None:
            self._steam_root = _resolve_steam_install_path()
        if self._steam_root is None:
            # Fallback: intentar resolver desde steam.exe en la familia
            for proc in family.values():
                try:
                    exe_path = Path(proc.exe())
                    if exe_path.name.lower() == "steam.exe":
                        self._steam_root = exe_path.parent
                        break
                except (psutil.NoSuchProcess, psutil.AccessDenied, OSError):
                    continue

        if self._steam_root is None:
            return []

        vdf_path = self._steam_root / "steamapps" / "libraryfolders.vdf"
        cached_path, cached_mtime, cached_libs = self._steam_vdf_cache

        libs: List[Path] = []
        if vdf_path.exists():
            try:
                vdf_mtime = vdf_path.stat().st_mtime
            except OSError:
                vdf_mtime = -1.0
            if cached_path == vdf_path and cached_mtime == vdf_mtime:
                libs = cached_libs
            else:
                libs = _parse_steam_library_folders(vdf_path)
                self._steam_vdf_cache = (vdf_path, vdf_mtime, libs)

        # Garantizar que la ruta raíz de Steam siempre está incluida
        result: List[Path] = []
        seen: Set[str] = set()
        for candidate in (self._steam_root, *libs):
            norm = os.path.normcase(str(candidate))
            if norm not in seen and candidate.exists():
                seen.add(norm)
                result.append(candidate)
        return result

    def _check_steam_downloads(
        self,
        now_wall: float,
        family: Dict[Tuple[int, float], psutil.Process],
    ) -> bool:
        """Inspecciona appmanifest_*.acf (StateFlags) + os.scandir acotado (0 rglob)."""
        libraries = self._get_steam_libraries(family)
        entries_budget = _STEAM_SCAN_MAX_ENTRIES

        for lib in libraries:
            steamapps = lib / "steamapps"
            if not steamapps.exists():
                continue

            # 1. Comprobar appmanifest_*.acf (muy rápido y exacto)
            try:
                with os.scandir(steamapps) as it:
                    for entry in it:
                        name_lower = entry.name.lower()
                        if not (name_lower.startswith("appmanifest_") and name_lower.endswith(".acf")):
                            continue
                        try:
                            st = entry.stat(follow_symlinks=False)
                            cached_acf = self._steam_acf_cache.get(entry.path)
                            if cached_acf is not None and cached_acf[0] == st.st_mtime:
                                flags = cached_acf[1]
                            else:
                                text = Path(entry.path).read_text(encoding="utf-8", errors="ignore")
                                m = _STEAM_STATE_FLAGS_RE.search(text)
                                flags = int(m.group(1)) if m else 4
                                self._steam_acf_cache[entry.path] = (st.st_mtime, flags)

                            if (
                                flags != 4
                                and (flags & _STEAM_ACTIVE_STATE_MASK)
                                and not (flags & _STEAM_PAUSED_FLAG)
                            ):
                                return True
                            age = now_wall - st.st_mtime
                            if flags != 4 and not (flags & _STEAM_PAUSED_FLAG) and 0.0 <= age < _PARTIAL_FILE_MAX_AGE_SECONDS:
                                return True
                        except (OSError, ValueError):
                            continue
            except OSError:
                pass

            # 2. os.scandir acotado (profundidad <= 2, presupuesto total máx. 200 entradas)
            downloading_dir = steamapps / "downloading"
            if downloading_dir.exists() and entries_budget > 0:
                found, entries_budget = self._bounded_scan_recent(
                    downloading_dir,
                    now_wall,
                    max_depth=2,
                    budget=entries_budget,
                )
                if found:
                    return True

        return False

    def _bounded_scan_recent(
        self,
        directory: Path,
        now_wall: float,
        max_depth: int,
        budget: int,
    ) -> Tuple[bool, int]:
        """Recorre un directorio con profundidad y presupuesto acotados (jamás rglob)."""
        if budget <= 0 or max_depth < 0:
            return False, budget
        subdirs: List[Path] = []
        try:
            with os.scandir(directory) as it:
                for entry in it:
                    budget -= 1
                    if budget < 0:
                        return False, 0
                    try:
                        if entry.is_file(follow_symlinks=False):
                            age = now_wall - entry.stat(follow_symlinks=False).st_mtime
                            if 0.0 <= age < _PARTIAL_FILE_MAX_AGE_SECONDS:
                                return True, budget
                        elif max_depth > 0 and entry.is_dir(follow_symlinks=False):
                            subdirs.append(Path(entry.path))
                    except OSError:
                        continue
        except OSError:
            return False, budget

        for sub in subdirs:
            if budget <= 0:
                break
            found, budget = self._bounded_scan_recent(sub, now_wall, max_depth - 1, budget)
            if found:
                return True, budget
        return False, budget


# ===== SERVICIO QT PRINCIPAL =====

class ProcessMonitorService(QObject):
    """
    Servicio para monitorizar procesos (ON_EXIT y ON_NETWORK_IDLE)
    con muestreo off-thread, detección robusta y ciclo de vida seguro.
    """

    # Señales públicas
    monitoring_success = pyqtSignal()
    monitoring_error = pyqtSignal(str)
    monitoring_log = pyqtSignal(str)
    monitoring_status = pyqtSignal(str, str)       # (status_detallado, status_mini)
    monitoring_timeout = pyqtSignal(str)           # timeout de seguridad 24h
    monitoring_paused_changed = pyqtSignal(bool)

    # Constantes públicas
    CHECK_INTERVAL_MS = 2000
    HISTORY_WINDOW_SIZE = DownloadCompletionDetector.HISTORY_WINDOW_SIZE
    IDLE_CONFIRMATION_SECONDS = int(DownloadCompletionDetector.DEFAULT_IDLE_CONFIRMATION_SECONDS)
    IDLE_FLOOR_BYTES_PER_SEC = DownloadCompletionDetector.IDLE_FLOOR_BYTES_PER_SEC
    ACTIVE_CEILING_BYTES_PER_SEC = DownloadCompletionDetector.ACTIVE_CEILING_BYTES_PER_SEC
    DISK_ACTIVE_THRESHOLD_BYTES = DownloadCompletionDetector.DISK_ACTIVE_THRESHOLD_BYTES
    MAX_MONITORING_DURATION_HOURS = 24

    def __init__(
        self,
        parent: Optional[QObject] = None,
        idle_confirmation_seconds: int = 40,
        custom_download_folder: str = "",
    ):
        super().__init__(parent)

        self.monitored_pid: Optional[int] = None
        self.monitored_create_time: float = 0.0
        self.monitored_name: Optional[str] = None
        self._monitored_display_name: str = ""
        self.last_completed_process_name: Optional[str] = None
        self.monitoring_mode: Optional[MonitoringMode] = None
        self.monitoring_start_time: Optional[float] = None

        self._paused: bool = False
        self._paused_since: Optional[float] = None
        self._paused_total_seconds: float = 0.0

        self._idle_confirmation_seconds: int = max(10, min(int(idle_confirmation_seconds), 600))
        self._custom_download_folder: str = (custom_download_folder or "").strip()

        self._detector = DownloadCompletionDetector(
            idle_confirmation_seconds=self._idle_confirmation_seconds,
            check_interval_seconds=self.CHECK_INTERVAL_MS / 1000.0,
            history_window_size=self.HISTORY_WINDOW_SIZE,
        )

        self.consecutive_exit_checks: int = 0
        self._consecutive_dead_ticks: int = 0

        self._session_id: int = 0
        self._worker: Optional[_MonitorWorker] = None
        self._retiring_workers: Set[_MonitorWorker] = set()

        # Timer liviano en hilo UI (parent=self) únicamente para verificar timeout de 24h
        self.health_check_timer = QTimer(self)
        self.health_check_timer.setInterval(self.CHECK_INTERVAL_MS)
        self.health_check_timer.timeout.connect(self._on_health_check)

    # ===== PROPIEDADES =====

    @property
    def is_monitoring(self) -> bool:
        return self.monitoring_mode is not None

    @property
    def is_paused(self) -> bool:
        return self._paused

    @property
    def monitored_display_name(self) -> str:
        return self._monitored_display_name or self.monitored_name or ""

    @property
    def idle_confirmation_seconds(self) -> int:
        return self._idle_confirmation_seconds

    @property
    def custom_download_folder(self) -> str:
        return self._custom_download_folder

    @property
    def consecutive_idle_seconds(self) -> float:
        return self._detector.consecutive_idle_seconds

    # ===== CONFIGURACIÓN EN CALIENTE =====

    def set_idle_confirmation_seconds(self, seconds: int) -> None:
        clamped = max(10, min(int(seconds), 600))
        self._idle_confirmation_seconds = clamped
        self._detector.set_idle_confirmation_seconds(clamped)

    def set_custom_download_folder(self, folder: str) -> None:
        self._custom_download_folder = (folder or "").strip()
        if self._worker is not None and self._worker.isRunning():
            self._worker.set_custom_download_folder(self._custom_download_folder)

    # ===== MÉTODOS PÚBLICOS =====

    def start_monitoring_for_exit(
        self,
        pid: int,
        process_name: str = "",
        create_time: float = 0.0,
        display_name: str = "",
    ) -> None:
        """Inicia monitoreo por cierre de aplicación (ON_EXIT)."""
        self._start_monitoring(
            mode=MonitoringMode.ON_EXIT,
            pid=pid,
            process_name=process_name,
            create_time=create_time,
            display_name=display_name,
        )

    def start_monitoring_for_network_idle(
        self,
        pid: int,
        process_name: str = "",
        create_time: float = 0.0,
        display_name: str = "",
    ) -> None:
        """Inicia monitoreo para detectar fin de descarga (ON_NETWORK_IDLE)."""
        self._start_monitoring(
            mode=MonitoringMode.ON_NETWORK_IDLE,
            pid=pid,
            process_name=process_name,
            create_time=create_time,
            display_name=display_name,
        )

    def _start_monitoring(
        self,
        mode: MonitoringMode,
        pid: int,
        process_name: str,
        create_time: float,
        display_name: str,
    ) -> None:
        try:
            self.stop_monitoring()

            if not psutil.pid_exists(pid):
                raise ValueError(f"El proceso con ID {pid} no existe o ya ha terminado.")

            resolved_name = (process_name or "").strip()
            resolved_ctime = float(create_time or 0.0)
            try:
                proc = psutil.Process(pid)
                if not resolved_name:
                    resolved_name = proc.name()
                if resolved_ctime <= 0.0:
                    resolved_ctime = float(proc.create_time())
            except (psutil.NoSuchProcess, psutil.AccessDenied, OSError):
                if not resolved_name:
                    resolved_name = f"PID {pid}"

            self.monitored_pid = pid
            self.monitored_create_time = resolved_ctime
            self.monitored_name = resolved_name
            self._monitored_display_name = (display_name or "").strip() or resolved_name
            self.monitoring_mode = mode
            self.monitoring_start_time = time.monotonic()
            self._paused = False
            self._paused_since = None
            self._paused_total_seconds = 0.0
            self.consecutive_exit_checks = 0
            self._consecutive_dead_ticks = 0

            self._detector.set_idle_confirmation_seconds(self._idle_confirmation_seconds)
            self._detector.reset(now=self.monitoring_start_time)

            self._session_id += 1
            worker = _MonitorWorker(
                session_id=self._session_id,
                mode=mode,
                monitored_pid=pid,
                monitored_name=resolved_name,
                monitored_create_time=resolved_ctime,
                interval_sec=self.CHECK_INTERVAL_MS / 1000.0,
                custom_download_folder=self._custom_download_folder,
            )
            worker.sample_ready.connect(self._on_sample_ready)
            worker.finished.connect(lambda w=worker: self._on_worker_finished(w))
            self._worker = worker
            worker.start()

            # Restaurar siempre el intervalo correcto de health_check_timer
            interval_ms = self.CHECK_INTERVAL_MS if mode == MonitoringMode.ON_EXIT else 10000
            self.health_check_timer.setInterval(interval_ms)
            self.health_check_timer.start(interval_ms)

            self._log(f"Monitoreo {mode.name} iniciado para: {resolved_name} (PID {pid})")

            if mode == MonitoringMode.ON_EXIT:
                status_text = LocalizationManager.get("status_monitoring").format(resolved_name)
                self.monitoring_status.emit(status_text, "RUN")
            else:
                status_text = LocalizationManager.get("status_monitoring").format(resolved_name)
                self.monitoring_status.emit(status_text, "...")

        except Exception as exc:
            self._log_error(f"Error al iniciar monitoreo: {exc}")
            raise

    def pause_monitoring(self) -> bool:
        """Pausa el monitoreo conservando proceso objetivo y configuración."""
        if not self.is_monitoring or self._paused:
            return False
        self._paused = True
        self._paused_since = time.monotonic()
        if self._worker is not None:
            self._worker.set_paused(True)

        app_name = self.monitored_name or "App"
        status_text = LocalizationManager.get("status_monitoring_paused").format(app_name)
        self.monitoring_status.emit(status_text, "PAUSE")
        self.monitoring_paused_changed.emit(True)
        self._log(f"Monitoreo en pausa para: {app_name}")
        return True

    def resume_monitoring(self) -> bool:
        """Reanuda un monitoreo previamente pausado resincronizando contadores."""
        if not self.is_monitoring or not self._paused:
            return False
        now_mono = time.monotonic()
        if self._paused_since is not None:
            self._paused_total_seconds += max(0.0, now_mono - self._paused_since)
            self._paused_since = None
        self._paused = False
        self._detector.reset(now=now_mono)
        self.consecutive_exit_checks = 0
        self._consecutive_dead_ticks = 0

        if self._worker is not None:
            self._worker.set_paused(False)

        app_name = self.monitored_name or "App"
        status_text = LocalizationManager.get("status_monitoring").format(app_name)
        mini = "RUN" if self.monitoring_mode == MonitoringMode.ON_EXIT else "..."
        self.monitoring_status.emit(status_text, mini)
        self.monitoring_paused_changed.emit(False)
        self._log(f"Monitoreo reanudado para: {app_name}")
        return True

    def stop_monitoring(self) -> None:
        """Detiene el monitoreo de forma segura y restaura todo el estado."""
        self._session_id += 1
        was_paused = self._paused
        self._paused = False
        self._paused_since = None
        self._paused_total_seconds = 0.0

        self.consecutive_exit_checks = 0
        self._consecutive_dead_ticks = 0
        self._detector.reset()

        self.health_check_timer.stop()
        self.health_check_timer.setInterval(self.CHECK_INTERVAL_MS)

        worker = self._worker
        self._worker = None
        if worker is not None:
            self._retire_worker(worker, wait_ms=500)

        self.monitored_pid = None
        self.monitored_create_time = 0.0
        self.monitored_name = None
        self._monitored_display_name = ""
        self.monitoring_mode = None
        self.monitoring_start_time = None

        if was_paused:
            self.monitoring_paused_changed.emit(False)

    def shutdown(self) -> None:
        """Limpieza definitiva de hilos antes de cerrar la aplicación."""
        self.stop_monitoring()
        for worker in list(self._retiring_workers):
            if worker.isRunning():
                worker.request_stop()
                worker.wait(2000)
            if not worker.isRunning():
                self._retiring_workers.discard(worker)
                worker.deleteLater()

    # ===== GESTIÓN DE WORKER Y SNAPSHOTS =====

    def _retire_worker(self, worker: _MonitorWorker, wait_ms: int = 500) -> None:
        try:
            worker.sample_ready.disconnect(self._on_sample_ready)
        except (TypeError, RuntimeError):
            pass
        worker.request_stop()
        self._retiring_workers.add(worker)
        if worker.isRunning() and wait_ms > 0:
            worker.wait(wait_ms)
        if not worker.isRunning():
            self._retiring_workers.discard(worker)
            worker.deleteLater()

    def _on_worker_finished(self, worker: _MonitorWorker) -> None:
        if self._worker is worker:
            self._worker = None
        self._retiring_workers.discard(worker)
        worker.deleteLater()

    def _on_sample_ready(self, snapshot: _MonitorSnapshot) -> None:
        """Procesa un snapshot inmutable recibido del worker en el hilo de UI."""
        if snapshot.session_id != self._session_id or not self.is_monitoring or self._paused:
            return

        if snapshot.error:
            self._log_error(f"Error en tick de monitoreo: {snapshot.error}")
            return

        app_name = self.monitored_name or "App"

        # Modo ON_EXIT
        if snapshot.mode == MonitoringMode.ON_EXIT:
            is_alive = snapshot.family_alive and snapshot.visible_window_alive
            if not is_alive:
                self.consecutive_exit_checks += 1
                self._log(f"Comprobacion de cierre: proceso no detectado ({self.consecutive_exit_checks}/2)")
                if self.consecutive_exit_checks >= 2:
                    self._log(f"Proceso '{app_name}' cerrado.")
                    self._trigger_success()
            else:
                self.consecutive_exit_checks = 0
                status_text = LocalizationManager.get("status_monitoring").format(app_name)
                self.monitoring_status.emit(status_text, "RUN")
            return

        # Modo ON_NETWORK_IDLE
        if not snapshot.family_alive:
            self._consecutive_dead_ticks += 1
            if self._consecutive_dead_ticks >= 2:
                self._log("Todos los procesos de la aplicacion monitoreada han terminado.")
                self._trigger_success()
            return
        self._consecutive_dead_ticks = 0

        # Protección explícita contra AccessDenied (jamás asumir 0 B/s y apagar)
        if snapshot.access_denied:
            msg = LocalizationManager.get("err_monitor_access_denied").format(app_name)
            self._log_error(msg)
            self.stop_monitoring()
            self.monitoring_error.emit(msg)
            return

        eval_res = self._detector.evaluate(
            delta_read_bytes=snapshot.delta_read_bytes,
            delta_write_bytes=snapshot.delta_write_bytes,
            delta_net_recv_bytes=snapshot.delta_net_recv_bytes,
            has_active_partial_file=snapshot.has_active_partial_file,
            now=snapshot.timestamp_mono,
        )

        if eval_res.restarted_verification:
            self._log(
                f"Actividad detectada: {_format_speed(eval_res.effective_rate)} "
                f"(umbral: {_format_speed(eval_res.adaptive_threshold)}). Reiniciando verificacion."
            )

        confirm_total = int(eval_res.idle_confirmation_seconds)
        if eval_res.consecutive_idle_seconds > 0:
            elapsed_int = int(min(eval_res.consecutive_idle_seconds, eval_res.idle_confirmation_seconds))
            status_text = LocalizationManager.get("status_monitoring_verifying").format(
                app_name, elapsed_int, confirm_total
            )
            mini_text = f"{elapsed_int}s/{confirm_total}s"
        else:
            speed_str = _format_speed(eval_res.effective_rate)
            status_text = LocalizationManager.get("status_monitoring_active").format(
                app_name, speed_str
            )
            mini_text = speed_str

        self.monitoring_status.emit(status_text, mini_text)

        if eval_res.completed:
            self._log(
                f"Descarga y escritura completadas ({eval_res.consecutive_idle_seconds:.0f}s de inactividad sostenida)."
            )
            self._trigger_success()

    def _on_health_check(self) -> None:
        """Verifica el límite de seguridad de 24h con reloj monotónico."""
        if not self.is_monitoring or self.monitoring_start_time is None or self._paused:
            return
        elapsed_seconds = (time.monotonic() - self.monitoring_start_time) - self._paused_total_seconds
        if elapsed_seconds > (self.MAX_MONITORING_DURATION_HOURS * 3600):
            msg = LocalizationManager.get("status_monitoring_timeout")
            self._log(msg)
            self.stop_monitoring()
            self.monitoring_status.emit(msg, "MAX")
            self.monitoring_timeout.emit(msg)

    # ===== MÉTODOS PRIVADOS =====

    def _trigger_success(self) -> None:
        """Captura metadatos, detiene el monitoreo y emite la señal de éxito."""
        self.last_completed_process_name = self.monitored_name
        self.stop_monitoring()
        self.monitoring_success.emit()

    def _log(self, message: str) -> None:
        """Registra un mensaje de log UTF-8 seguro (sin print() ni emojis)."""
        timestamp = time.strftime("%H:%M:%S")
        log_message = f"[{timestamp}] {message}"
        logger.info("%s", log_message)
        try:
            self.monitoring_log.emit(log_message)
        except RuntimeError:
            pass

    def _log_error(self, message: str) -> None:
        """Registra un error en logger UTF-8."""
        timestamp = time.strftime("%H:%M:%S")
        error_message = f"[ERROR {timestamp}] {message}"
        logger.warning("%s", error_message)
        try:
            self.monitoring_log.emit(error_message)
        except RuntimeError:
            pass


# ===== FUNCIONES AUXILIARES DE ENUMERACIÓN DE VENTANAS =====

_PROCESS_LIST_TTL_SECONDS = 2.0
_process_list_cache: Optional[List[ProcessItem]] = None
_process_list_cache_time: float = 0.0
_process_list_lock = threading.Lock()


def get_processes_with_windows(force_refresh: bool = False) -> List[ProcessItem]:
    """Obtiene procesos con ventanas visibles usando Win32 ctypes puro (con caché TTL monotónica)."""
    global _process_list_cache, _process_list_cache_time

    now = time.monotonic()
    with _process_list_lock:
        if (
            not force_refresh
            and _process_list_cache is not None
            and (now - _process_list_cache_time) < _PROCESS_LIST_TTL_SECONDS
        ):
            return [
                ProcessItem(p.pid, p.name, p.display_name, p.create_time)
                for p in _process_list_cache
            ]

    result = _enumerate_processes_with_windows()
    with _process_list_lock:
        _process_list_cache = result
        _process_list_cache_time = time.monotonic()
        return [
            ProcessItem(p.pid, p.name, p.display_name, p.create_time)
            for p in result
        ]


def _enumerate_processes_with_windows() -> List[ProcessItem]:
    """Enumera ventanas visibles en Win32 ctypes puro + 1 sola pasada de psutil.process_iter."""
    if sys.platform != "win32":
        return []

    user32, dwmapi = _win32_apis()
    if user32 is None:
        return []

    excluded_pids = {0, 4, os.getpid()}
    # pid -> ((is_not_tool, is_unowned, area), window_title)
    best_windows: Dict[int, Tuple[Tuple[int, int, int], str]] = {}

    enum_proc_type = ctypes.WINFUNCTYPE(wintypes.BOOL, wintypes.HWND, wintypes.LPARAM)

    def _enum_callback(hwnd, _lparam):
        try:
            if not user32.IsWindowVisible(hwnd):
                return True

            length = user32.GetWindowTextLengthW(hwnd)
            if length <= 0:
                return True

            if _is_window_cloaked(dwmapi, hwnd):
                return True

            rect = wintypes.RECT()
            if not user32.GetWindowRect(hwnd, ctypes.byref(rect)):
                return True
            width = rect.right - rect.left
            height = rect.bottom - rect.top
            if width <= 0 or height <= 0:
                return True

            pid_dword = wintypes.DWORD(0)
            user32.GetWindowThreadProcessId(hwnd, ctypes.byref(pid_dword))
            pid = int(pid_dword.value)
            if pid in excluded_pids:
                return True

            buf = ctypes.create_unicode_buffer(length + 1)
            user32.GetWindowTextW(hwnd, buf, length + 1)
            title = buf.value.strip()
            if not title:
                return True

            ex_style = user32.GetWindowLongW(hwnd, _GWL_EXSTYLE)
            is_tool = bool(ex_style & _WS_EX_TOOLWINDOW) and not bool(ex_style & _WS_EX_APPWINDOW)
            has_owner = bool(user32.GetWindow(hwnd, _GW_OWNER))
            area = width * height
            priority = (0 if is_tool else 1, 0 if has_owner else 1, area)

            prev = best_windows.get(pid)
            if prev is None or priority > prev[0]:
                best_windows[pid] = (priority, title)
        except Exception:
            pass
        return True

    user32.EnumWindows(enum_proc_type(_enum_callback), 0)

    if not best_windows:
        return []

    # 1 sola pasada de psutil.process_iter(['pid', 'name']) + create_time SOLO para PIDs con ventana
    proc_meta: Dict[int, Tuple[str, float]] = {}
    target_pids = set(best_windows.keys())
    for proc in psutil.process_iter(["pid", "name"]):
        try:
            info = proc.info
            pid = info["pid"]
            if pid in target_pids:
                name = info.get("name") or f"PID {pid}"
                try:
                    ctime = float(proc.create_time())
                except (psutil.NoSuchProcess, psutil.AccessDenied, OSError):
                    ctime = 0.0
                proc_meta[pid] = (name, ctime)
        except (psutil.NoSuchProcess, psutil.AccessDenied, OSError):
            continue

    items: List[ProcessItem] = []
    for pid, (_prio, title) in best_windows.items():
        meta = proc_meta.get(pid)
        if meta is None:
            continue
        proc_name, ctime = meta
        items.append(
            ProcessItem(
                pid=pid,
                name=proc_name,
                display_name=f"{proc_name} ({title})",
                create_time=ctime,
            )
        )

    items.sort(key=lambda item: item.display_name.lower())
    return items
