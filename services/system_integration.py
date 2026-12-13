# -*- coding: utf-8 -*-
"""
Integración nativa con Windows (Win32 / COM puro vía ctypes, sin pywin32 ni comtypes).

Responsabilidades:
- Ejecución verificada de acciones de energía (`shutdown.exe`, `SetSuspendState`, `LockWorkStation`).
- Pre-chequeo de capacidades de hardware/OS (`IsPwrHibernateAllowed`, `IsPwrSuspendAllowed`, `GetFirmwareType`).
- Prevención de suspensión (`SetThreadExecutionState`).
- Progreso nativo en la barra de tareas (`ITaskbarList3`).
- Inicio automático elevado con Windows vía COM `ITaskService` (`Schedule.Service`) y limpieza de clave Run legacy.
- Guardia de instancia única con despertar de ventana existente (`CreateMutexW` + `RegisterWindowMessageW`).
"""

import ctypes
from ctypes import (
    POINTER,
    Structure,
    WINFUNCTYPE,
    byref,
    c_long,
    c_short,
    c_ubyte,
    c_uint,
    c_uint64,
    c_ulong,
    c_ushort,
    c_void_p,
    wintypes,
)
from enum import IntEnum
import logging
import os
from pathlib import Path
import subprocess
import sys
from typing import Optional, Tuple
import winreg
import xml.etree.ElementTree as ET
from xml.sax.saxutils import escape as xml_escape

from models.enums import PowerAction

logger = logging.getLogger(__name__)


# ===== CONSTANTES Y ESTRUCTURAS WIN32 / COM =====

_COINIT_APARTMENTTHREADED = 0x2
_CLSCTX_INPROC_SERVER = 0x1
_S_OK = 0x0
_S_FALSE = 0x1
_RPC_E_CHANGED_MODE = 0x80010106
_HRESULT_FILE_NOT_FOUND = 0x80070002

_CLSID_TASK_SCHEDULER = "{0F87369F-A4E5-4CFC-BD3E-73E6154572DD}"
_IID_ITASK_SERVICE = "{2FABA4C7-4DA9-4013-9697-20CC3FD40F85}"
_TASK_CREATE_OR_UPDATE = 0x6
_TASK_LOGON_INTERACTIVE_TOKEN = 3

_CLSID_TASKBAR_LIST = "{56FDF344-FD6D-11d0-958A-006097C9A090}"
_IID_ITASKBAR_LIST3 = "{EA1AFB91-9E28-4B86-90E9-9E9F8A5EEFAF}"

_TOKEN_ADJUST_PRIVILEGES = 0x0020
_TOKEN_QUERY = 0x0008
_SE_PRIVILEGE_ENABLED = 0x00000002
_ERROR_NOT_ALL_ASSIGNED = 1300
_ERROR_ALREADY_EXISTS = 183

_ES_CONTINUOUS = 0x80000000
_ES_SYSTEM_REQUIRED = 0x00000001
_ES_DISPLAY_REQUIRED = 0x00000002

_HWND_BROADCAST = 0xFFFF
_ASFW_ANY = 0xFFFFFFFF

_FIRMWARE_TYPE_UEFI = 2


class _GUID(Structure):
    _fields_ = [
        ("Data1", c_ulong),
        ("Data2", c_ushort),
        ("Data3", c_ushort),
        ("Data4", c_ubyte * 8),
    ]


class _VARIANT(Structure):
    # Estructura VARIANT de 24 bytes en Windows x64 (VT_EMPTY = 0).
    _fields_ = [
        ("vt", c_ushort),
        ("wReserved1", c_ushort),
        ("wReserved2", c_ushort),
        ("wReserved3", c_ushort),
        ("val1", c_uint64),
        ("val2", c_uint64),
    ]


class _LUID(Structure):
    _fields_ = [
        ("LowPart", wintypes.DWORD),
        ("HighPart", wintypes.LONG),
    ]


class _LUID_AND_ATTRIBUTES(Structure):
    _fields_ = [
        ("Luid", _LUID),
        ("Attributes", wintypes.DWORD),
    ]


class _TOKEN_PRIVILEGES(Structure):
    _fields_ = [
        ("PrivilegeCount", wintypes.DWORD),
        ("Privileges", _LUID_AND_ATTRIBUTES * 1),
    ]


def _ole32():
    dll = ctypes.WinDLL("ole32")
    dll.CoInitializeEx.argtypes = [c_void_p, c_ulong]
    dll.CoInitializeEx.restype = c_long
    dll.CoUninitialize.argtypes = []
    dll.CoUninitialize.restype = None
    dll.CLSIDFromString.argtypes = [wintypes.LPCWSTR, POINTER(_GUID)]
    dll.CLSIDFromString.restype = c_long
    dll.CoCreateInstance.argtypes = [
        POINTER(_GUID),
        c_void_p,
        c_ulong,
        POINTER(_GUID),
        POINTER(c_void_p),
    ]
    dll.CoCreateInstance.restype = c_long
    return dll


def _oleaut32():
    dll = ctypes.WinDLL("oleaut32")
    dll.SysAllocString.argtypes = [wintypes.LPCWSTR]
    dll.SysAllocString.restype = c_void_p
    dll.SysFreeString.argtypes = [c_void_p]
    dll.SysFreeString.restype = None
    return dll


def _parse_guid(guid_str: str) -> _GUID:
    g = _GUID()
    hr = _ole32().CLSIDFromString(guid_str, byref(g))
    if hr != _S_OK:
        raise OSError(f"CLSIDFromString failed for {guid_str}: 0x{hr & 0xFFFFFFFF:08X}")
    return g


def _vtable(com_ptr: c_void_p):
    return ctypes.cast(ctypes.cast(com_ptr, POINTER(c_void_p))[0], POINTER(c_void_p))


def _com_release(com_ptr: Optional[c_void_p]) -> None:
    if com_ptr and com_ptr.value:
        try:
            vtbl = _vtable(com_ptr)
            WINFUNCTYPE(c_ulong, c_void_p)(vtbl[2])(com_ptr)
        except Exception:
            pass
        com_ptr.value = None


class _ComApartment:
    """Context manager seguro para inicializar STA COM sin romper el apartamento de Qt."""

    def __init__(self):
        self._should_uninit = False

    def __enter__(self):
        hr = _ole32().CoInitializeEx(None, _COINIT_APARTMENTTHREADED) & 0xFFFFFFFF
        # Solo desinicializar si nuestra llamada inicializó el apartamento.
        self._should_uninit = hr in (_S_OK, _S_FALSE)
        if hr not in (_S_OK, _S_FALSE, _RPC_E_CHANGED_MODE):
            raise OSError(f"CoInitializeEx failed: 0x{hr:08X}")
        return self

    def __exit__(self, exc_type, exc_val, exc_tb):
        if self._should_uninit:
            _ole32().CoUninitialize()
        return False


# ===== PROGRESO EN BARRA DE TAREAS (ITaskbarList3) =====

class TaskbarProgressState(IntEnum):
    """Estados TBPF_* de ITaskbarList3."""
    NOPROGRESS = 0x0
    INDETERMINATE = 0x1
    NORMAL = 0x2
    ERROR = 0x4
    PAUSED = 0x8


class TaskbarProgressHelper:
    """Wrapper COM puro (ctypes vtable) para ITaskbarList3, tolerante a fallos."""

    NOPROGRESS = TaskbarProgressState.NOPROGRESS
    INDETERMINATE = TaskbarProgressState.INDETERMINATE
    NORMAL = TaskbarProgressState.NORMAL
    ERROR = TaskbarProgressState.ERROR
    PAUSED = TaskbarProgressState.PAUSED

    def __init__(self) -> None:
        self._ptr: Optional[c_void_p] = None
        self._owns_com = False
        self._set_value_fn = None
        self._set_state_fn = None
        self._init_com()

    def _init_com(self) -> None:
        try:
            ole32 = _ole32()
            hr_init = ole32.CoInitializeEx(None, _COINIT_APARTMENTTHREADED) & 0xFFFFFFFF
            if hr_init in (_S_OK, _S_FALSE):
                self._owns_com = True
            elif hr_init != _RPC_E_CHANGED_MODE:
                return

            ptr = c_void_p()
            clsid = _parse_guid(_CLSID_TASKBAR_LIST)
            iid = _parse_guid(_IID_ITASKBAR_LIST3)
            hr = ole32.CoCreateInstance(
                byref(clsid), None, _CLSCTX_INPROC_SERVER, byref(iid), byref(ptr)
            )
            if hr != _S_OK or not ptr.value:
                return

            vtbl = _vtable(ptr)
            hr_tb = WINFUNCTYPE(c_long, c_void_p)(vtbl[3])(ptr)  # ITaskbarList::HrInit
            if hr_tb != _S_OK:
                _com_release(ptr)
                return

            self._ptr = ptr
            # ITaskbarList3::SetProgressValue (slot 9) y SetProgressState (slot 10)
            self._set_value_fn = WINFUNCTYPE(
                c_long, c_void_p, wintypes.HWND, c_uint64, c_uint64
            )(vtbl[9])
            self._set_state_fn = WINFUNCTYPE(
                c_long, c_void_p, wintypes.HWND, c_uint
            )(vtbl[10])
        except Exception as exc:
            logger.debug("ITaskbarList3 no disponible: %s", exc)
            self.release()

    @property
    def is_available(self) -> bool:
        return self._ptr is not None and bool(self._ptr.value)

    def set_state(self, hwnd: int, state: int) -> bool:
        """Actualiza el estado visual (normal/error/pausado/sin progreso) en la barra de tareas."""
        if not self.is_available or not hwnd or self._set_state_fn is None:
            return False
        try:
            hr = self._set_state_fn(self._ptr, wintypes.HWND(int(hwnd)), c_uint(int(state)))
            return hr == _S_OK
        except Exception:
            return False

    def set_value(self, hwnd: int, completed: int, total: int) -> bool:
        """Actualiza la barra de progreso numérica en el botón de la barra de tareas."""
        if not self.is_available or not hwnd or self._set_value_fn is None:
            return False
        try:
            safe_total = max(1, int(total))
            safe_completed = max(0, min(int(completed), safe_total))
            hr = self._set_value_fn(
                self._ptr,
                wintypes.HWND(int(hwnd)),
                c_uint64(safe_completed),
                c_uint64(safe_total),
            )
            return hr == _S_OK
        except Exception:
            return False

    def release(self) -> None:
        """Libera la interfaz COM."""
        if self._ptr is not None:
            _com_release(self._ptr)
            self._ptr = None
        self._set_value_fn = None
        self._set_state_fn = None
        if self._owns_com:
            self._owns_com = False
            try:
                _ole32().CoUninitialize()
            except Exception:
                pass

    def __del__(self) -> None:
        self.release()


# ===== GUARDIA DE INSTANCIA ÚNICA (WIN32 MUTEX + WAKEUP) =====

class SingleInstanceGuard:
    """Garantiza instancia única vía Mutex Win32 y despierta la ventana existente sin QtNetwork."""

    MUTEX_NAME = r"Local\GRKPowerSloth_SingleInstance_v1"
    WAKE_MESSAGE_NAME = "GRKPowerSloth_WakeUp_v1"

    def __init__(
        self,
        mutex_name: str = MUTEX_NAME,
        wake_message_name: str = WAKE_MESSAGE_NAME,
    ) -> None:
        self.mutex_name = mutex_name
        self.wake_message_name = wake_message_name
        self._handle: Optional[int] = None
        self._wake_msg_id: Optional[int] = None

        self._kernel32 = ctypes.WinDLL("kernel32", use_last_error=True)
        self._kernel32.CreateMutexW.argtypes = [c_void_p, wintypes.BOOL, wintypes.LPCWSTR]
        self._kernel32.CreateMutexW.restype = wintypes.HANDLE
        self._kernel32.CloseHandle.argtypes = [wintypes.HANDLE]
        self._kernel32.CloseHandle.restype = wintypes.BOOL

        self._user32 = ctypes.WinDLL("user32", use_last_error=True)
        self._user32.RegisterWindowMessageW.argtypes = [wintypes.LPCWSTR]
        self._user32.RegisterWindowMessageW.restype = wintypes.UINT
        self._user32.AllowSetForegroundWindow.argtypes = [wintypes.DWORD]
        self._user32.AllowSetForegroundWindow.restype = wintypes.BOOL
        self._user32.PostMessageW.argtypes = [
            wintypes.HWND,
            wintypes.UINT,
            wintypes.WPARAM,
            wintypes.LPARAM,
        ]
        self._user32.PostMessageW.restype = wintypes.BOOL

    @property
    def wake_message_id(self) -> int:
        """Identificador Win32 único del mensaje de despertar registrado en el sistema."""
        if self._wake_msg_id is None:
            self._wake_msg_id = int(self._user32.RegisterWindowMessageW(self.wake_message_name))
        return self._wake_msg_id

    @property
    def is_primary(self) -> bool:
        return self._handle is not None

    def acquire(self) -> bool:
        """Intenta adquirir el mutex de instancia única. Devuelve False si ya existe otra instancia."""
        if self._handle is not None:
            return True
        ctypes.set_last_error(0)
        handle = self._kernel32.CreateMutexW(None, False, self.mutex_name)
        err = ctypes.get_last_error()
        if not handle:
            logger.error("CreateMutexW falló (WinError %d)", err)
            return False
        if err == _ERROR_ALREADY_EXISTS:
            self._kernel32.CloseHandle(handle)
            return False
        self._handle = int(handle)
        return True

    def notify_existing_instance(self) -> bool:
        """Envía señal Win32 a la instancia activa para que se restaure y pase al frente."""
        msg_id = self.wake_message_id
        if not msg_id:
            return False
        self._user32.AllowSetForegroundWindow(_ASFW_ANY)
        return bool(self._user32.PostMessageW(_HWND_BROADCAST, msg_id, 0, 0))

    def release(self) -> None:
        """Libera el handle del mutex si fue adquirido."""
        if self._handle is not None:
            try:
                self._kernel32.CloseHandle(wintypes.HANDLE(self._handle))
            except Exception:
                pass
            self._handle = None

    def __enter__(self) -> "SingleInstanceGuard":
        return self

    def __exit__(self, exc_type, exc_val, exc_tb) -> bool:
        self.release()
        return False

    def __del__(self) -> None:
        self.release()


# ===== INTEGRACIÓN PRINCIPAL CON WINDOWS =====

class SystemIntegration:
    """
    Gestor estático para la integración con Windows:
    autostart vía Task Scheduler COM, acciones de energía verificadas y keep-awake.
    """

    _TASK_NAME = "GRKPowerSloth_Autostart"
    _LEGACY_RUN_APP_NAME = "GRKPowerSloth"
    _RUN_KEY_PATH = r"SOFTWARE\Microsoft\Windows\CurrentVersion\Run"

    # ---- Helpers internos de rutas y XML ----

    @classmethod
    def _shutdown_exe_path(cls) -> str:
        system_root = os.environ.get("SystemRoot", r"C:\Windows")
        return str(Path(system_root) / "System32" / "shutdown.exe")

    @classmethod
    def _get_startup_exec_parts(cls) -> Tuple[str, str, str]:
        """Devuelve `(command, arguments, working_dir)` para el autostart silencioso."""
        if getattr(sys, "frozen", False):
            exe_path = Path(sys.executable).resolve()
            return str(exe_path), "--minimized", str(exe_path.parent)

        # En modo desarrollo preferir pythonw.exe para evitar parpadeo de consola al iniciar sesión.
        current_py = Path(sys.executable).resolve()
        pythonw = current_py.with_name("pythonw.exe")
        interpreter = pythonw if pythonw.exists() else current_py
        script_path = Path(__file__).resolve().parent.parent / "main.py"
        if not script_path.exists():
            script_path = Path(sys.argv[0]).resolve()
        return str(interpreter), f'"{script_path}" --minimized', str(script_path.parent)

    @classmethod
    def _build_autostart_xml(cls, command: str, arguments: str, working_dir: str) -> str:
        """Construye la definición XML de Task Scheduler 1.2 (LOGON + HighestAvailable)."""
        cmd_xml = xml_escape(command)
        args_xml = xml_escape(arguments)
        cwd_xml = xml_escape(working_dir)
        return (
            '<?xml version="1.0" encoding="UTF-16"?>\n'
            '<Task version="1.2" xmlns="http://schemas.microsoft.com/windows/2004/02/mit/task">\n'
            "  <RegistrationInfo>\n"
            "    <Description>GRK PowerSloth automatic startup (minimized to tray)</Description>\n"
            "  </RegistrationInfo>\n"
            "  <Triggers>\n"
            "    <LogonTrigger>\n"
            "      <Enabled>true</Enabled>\n"
            "    </LogonTrigger>\n"
            "  </Triggers>\n"
            "  <Principals>\n"
            '    <Principal id="Author">\n'
            "      <LogonType>InteractiveToken</LogonType>\n"
            "      <RunLevel>HighestAvailable</RunLevel>\n"
            "    </Principal>\n"
            "  </Principals>\n"
            "  <Settings>\n"
            "    <MultipleInstancesPolicy>IgnoreNew</MultipleInstancesPolicy>\n"
            "    <DisallowStartIfOnBatteries>false</DisallowStartIfOnBatteries>\n"
            "    <StopIfGoingOnBatteries>false</StopIfGoingOnBatteries>\n"
            "    <AllowHardTerminate>true</AllowHardTerminate>\n"
            "    <StartWhenAvailable>false</StartWhenAvailable>\n"
            "    <RunOnlyIfNetworkAvailable>false</RunOnlyIfNetworkAvailable>\n"
            "    <AllowStartOnDemand>true</AllowStartOnDemand>\n"
            "    <Enabled>true</Enabled>\n"
            "    <Hidden>false</Hidden>\n"
            "    <ExecutionTimeLimit>PT0S</ExecutionTimeLimit>\n"
            "    <Priority>7</Priority>\n"
            "  </Settings>\n"
            '  <Actions Context="Author">\n'
            "    <Exec>\n"
            f"      <Command>{cmd_xml}</Command>\n"
            f"      <Arguments>{args_xml}</Arguments>\n"
            f"      <WorkingDirectory>{cwd_xml}</WorkingDirectory>\n"
            "    </Exec>\n"
            "  </Actions>\n"
            "</Task>"
        )

    @classmethod
    def _connect_task_root_folder(cls) -> Tuple[c_void_p, c_void_p]:
        """Conecta con ITaskService y devuelve `(task_service_ptr, root_folder_ptr)`."""
        ole32 = _ole32()
        oleaut32 = _oleaut32()
        clsid = _parse_guid(_CLSID_TASK_SCHEDULER)
        iid = _parse_guid(_IID_ITASK_SERVICE)

        ts = c_void_p()
        hr = ole32.CoCreateInstance(
            byref(clsid), None, _CLSCTX_INPROC_SERVER, byref(iid), byref(ts)
        )
        if hr != _S_OK or not ts.value:
            raise OSError(f"CoCreateInstance(ITaskService) failed: 0x{hr & 0xFFFFFFFF:08X}")

        vtbl = _vtable(ts)
        connect_fn = WINFUNCTYPE(
            c_long, c_void_p, _VARIANT, _VARIANT, _VARIANT, _VARIANT
        )(vtbl[10])
        hr_conn = connect_fn(ts, _VARIANT(), _VARIANT(), _VARIANT(), _VARIANT())
        if hr_conn != _S_OK:
            _com_release(ts)
            raise OSError(f"ITaskService::Connect failed: 0x{hr_conn & 0xFFFFFFFF:08X}")

        get_folder_fn = WINFUNCTYPE(c_long, c_void_p, c_void_p, POINTER(c_void_p))(vtbl[7])
        bstr_root = oleaut32.SysAllocString("\\")
        folder = c_void_p()
        try:
            hr_folder = get_folder_fn(ts, bstr_root, byref(folder))
        finally:
            oleaut32.SysFreeString(bstr_root)

        if hr_folder != _S_OK or not folder.value:
            _com_release(ts)
            raise OSError(f"ITaskService::GetFolder(\\) failed: 0x{hr_folder & 0xFFFFFFFF:08X}")

        return ts, folder

    @classmethod
    def _cleanup_legacy_run_key(cls) -> None:
        """Elimina cualquier entrada heredada en HKCU\\...\\Run para evitar conflictos con UAC."""
        try:
            with winreg.OpenKey(
                winreg.HKEY_CURRENT_USER,
                cls._RUN_KEY_PATH,
                0,
                winreg.KEY_SET_VALUE,
            ) as key:
                try:
                    winreg.DeleteValue(key, cls._LEGACY_RUN_APP_NAME)
                except FileNotFoundError:
                    pass
        except OSError as exc:
            logger.debug("No se pudo limpiar clave Run legacy: %s", exc)

    # ---- Autostart (Task Scheduler COM) ----

    @classmethod
    def set_startup(cls, enabled: bool) -> None:
        """Configura el inicio automático con Windows vía Task Scheduler (COM ITaskService).

        Limpia automáticamente cualquier entrada heredada en HKCU\\...\\Run.
        """
        cls._cleanup_legacy_run_key()

        oleaut32 = _oleaut32()
        with _ComApartment():
            ts: Optional[c_void_p] = None
            folder: Optional[c_void_p] = None
            reg_task = c_void_p()
            try:
                ts, folder = cls._connect_task_root_folder()
                fvtbl = _vtable(folder)

                if enabled:
                    cmd, args, cwd = cls._get_startup_exec_parts()
                    xml_str = cls._build_autostart_xml(cmd, args, cwd)
                    register_fn = WINFUNCTYPE(
                        c_long,
                        c_void_p,
                        c_void_p,
                        c_void_p,
                        c_long,
                        _VARIANT,
                        _VARIANT,
                        c_long,
                        _VARIANT,
                        POINTER(c_void_p),
                    )(fvtbl[16])

                    b_name = oleaut32.SysAllocString(cls._TASK_NAME)
                    b_xml = oleaut32.SysAllocString(xml_str)
                    try:
                        hr = register_fn(
                            folder,
                            b_name,
                            b_xml,
                            _TASK_CREATE_OR_UPDATE,
                            _VARIANT(),
                            _VARIANT(),
                            _TASK_LOGON_INTERACTIVE_TOKEN,
                            _VARIANT(),
                            byref(reg_task),
                        )
                    finally:
                        oleaut32.SysFreeString(b_name)
                        oleaut32.SysFreeString(b_xml)

                    if hr != _S_OK:
                        raise RuntimeError(
                            f"Task Scheduler RegisterTask failed (HRESULT 0x{hr & 0xFFFFFFFF:08X})"
                        )
                else:
                    delete_fn = WINFUNCTYPE(c_long, c_void_p, c_void_p, c_long)(fvtbl[15])
                    b_name = oleaut32.SysAllocString(cls._TASK_NAME)
                    try:
                        hr = delete_fn(folder, b_name, 0) & 0xFFFFFFFF
                    finally:
                        oleaut32.SysFreeString(b_name)

                    if hr not in (_S_OK, _HRESULT_FILE_NOT_FOUND):
                        raise RuntimeError(
                            f"Task Scheduler DeleteTask failed (HRESULT 0x{hr:08X})"
                        )
            except RuntimeError:
                raise
            except Exception as exc:
                raise RuntimeError(f"Task Scheduler error: {exc}") from exc
            finally:
                _com_release(reg_task)
                _com_release(folder)
                _com_release(ts)

    @classmethod
    def _matches_current_executable(cls, cmd_raw: str, args_raw: str) -> bool:
        """Verifica que la tarea registrada apunte al ejecutable (y script en dev) actuales."""
        cmd_clean = cmd_raw.strip().strip('"')
        if not cmd_clean:
            return False
        registered_path = Path(cmd_clean)
        if not registered_path.exists():
            return False

        expected_cmd, _, _ = cls._get_startup_exec_parts()
        norm_reg = os.path.normcase(str(registered_path.resolve()))
        norm_cur = os.path.normcase(str(Path(sys.executable).resolve()))
        norm_exp = os.path.normcase(str(Path(expected_cmd).resolve()))

        if getattr(sys, "frozen", False):
            return norm_reg == norm_cur

        # En desarrollo aceptamos tanto python.exe como pythonw.exe del mismo entorno.
        if norm_reg not in (norm_cur, norm_exp):
            return False

        script_path = Path(__file__).resolve().parent.parent / "main.py"
        if not script_path.exists():
            return False
        norm_script = os.path.normcase(str(script_path.resolve()))
        return norm_script in os.path.normcase(args_raw)

    @classmethod
    def is_startup_enabled(cls) -> bool:
        """Comprueba si existe la tarea habilitada en Task Scheduler y apunta al EXE actual."""
        oleaut32 = _oleaut32()
        try:
            with _ComApartment():
                ts: Optional[c_void_p] = None
                folder: Optional[c_void_p] = None
                task = c_void_p()
                b_xml = c_void_p()
                try:
                    ts, folder = cls._connect_task_root_folder()
                    fvtbl = _vtable(folder)
                    get_task_fn = WINFUNCTYPE(
                        c_long, c_void_p, c_void_p, POINTER(c_void_p)
                    )(fvtbl[13])
                    b_name = oleaut32.SysAllocString(cls._TASK_NAME)
                    try:
                        hr = get_task_fn(folder, b_name, byref(task))
                    finally:
                        oleaut32.SysFreeString(b_name)

                    if hr != _S_OK or not task.value:
                        return False

                    tvtbl = _vtable(task)
                    enabled_flag = c_short(0)
                    hr_en = WINFUNCTYPE(c_long, c_void_p, POINTER(c_short))(tvtbl[10])(
                        task, byref(enabled_flag)
                    )
                    if hr_en != _S_OK or enabled_flag.value == 0:
                        return False

                    hr_xml = WINFUNCTYPE(c_long, c_void_p, POINTER(c_void_p))(tvtbl[20])(
                        task, byref(b_xml)
                    )
                    if hr_xml != _S_OK or not b_xml.value:
                        return False

                    xml_text = ctypes.wstring_at(b_xml.value)
                    root = ET.fromstring(xml_text)
                    ns = {"t": "http://schemas.microsoft.com/windows/2004/02/mit/task"}
                    cmd_el = root.find(".//t:Exec/t:Command", ns)
                    if cmd_el is None:
                        cmd_el = root.find(".//Exec/Command")
                    args_el = root.find(".//t:Exec/t:Arguments", ns)
                    if args_el is None:
                        args_el = root.find(".//Exec/Arguments")

                    cmd_text = (cmd_el.text or "") if cmd_el is not None else ""
                    args_text = (args_el.text or "") if args_el is not None else ""
                    return cls._matches_current_executable(cmd_text, args_text)
                finally:
                    if b_xml.value:
                        oleaut32.SysFreeString(b_xml)
                    _com_release(task)
                    _com_release(folder)
                    _com_release(ts)
        except Exception as exc:
            logger.debug("Error consultando tarea de autostart: %s", exc)
            return False

    # ---- Privilegios y Keep-Awake ----

    @classmethod
    def _enable_shutdown_privilege(cls) -> bool:
        """Habilita `SeShutdownPrivilege` en el token del proceso actual."""
        kernel32 = ctypes.WinDLL("kernel32", use_last_error=True)
        advapi32 = ctypes.WinDLL("advapi32", use_last_error=True)

        kernel32.GetCurrentProcess.argtypes = []
        kernel32.GetCurrentProcess.restype = wintypes.HANDLE
        kernel32.CloseHandle.argtypes = [wintypes.HANDLE]
        kernel32.CloseHandle.restype = wintypes.BOOL

        advapi32.OpenProcessToken.argtypes = [
            wintypes.HANDLE,
            wintypes.DWORD,
            POINTER(wintypes.HANDLE),
        ]
        advapi32.OpenProcessToken.restype = wintypes.BOOL
        advapi32.LookupPrivilegeValueW.argtypes = [
            wintypes.LPCWSTR,
            wintypes.LPCWSTR,
            POINTER(_LUID),
        ]
        advapi32.LookupPrivilegeValueW.restype = wintypes.BOOL
        advapi32.AdjustTokenPrivileges.argtypes = [
            wintypes.HANDLE,
            wintypes.BOOL,
            POINTER(_TOKEN_PRIVILEGES),
            wintypes.DWORD,
            c_void_p,
            c_void_p,
        ]
        advapi32.AdjustTokenPrivileges.restype = wintypes.BOOL

        token = wintypes.HANDLE()
        if not advapi32.OpenProcessToken(
            kernel32.GetCurrentProcess(),
            _TOKEN_ADJUST_PRIVILEGES | _TOKEN_QUERY,
            byref(token),
        ):
            logger.warning("OpenProcessToken falló (WinError %d)", ctypes.get_last_error())
            return False

        try:
            luid = _LUID()
            if not advapi32.LookupPrivilegeValueW(None, "SeShutdownPrivilege", byref(luid)):
                logger.warning("LookupPrivilegeValueW falló (WinError %d)", ctypes.get_last_error())
                return False

            tp = _TOKEN_PRIVILEGES()
            tp.PrivilegeCount = 1
            tp.Privileges[0].Luid = luid
            tp.Privileges[0].Attributes = _SE_PRIVILEGE_ENABLED

            ctypes.set_last_error(0)
            ok = advapi32.AdjustTokenPrivileges(token, False, byref(tp), 0, None, None)
            err = ctypes.get_last_error()
            if not ok or err == _ERROR_NOT_ALL_ASSIGNED:
                logger.warning("AdjustTokenPrivileges(SeShutdownPrivilege) falló (WinError %d)", err)
                return False
            return True
        finally:
            kernel32.CloseHandle(token)

    @classmethod
    def set_keep_awake(cls, enabled: bool) -> bool:
        """Activa o desactiva la prevención de suspensión y apagado de pantalla."""
        kernel32 = ctypes.WinDLL("kernel32", use_last_error=True)
        kernel32.SetThreadExecutionState.argtypes = [wintypes.DWORD]
        kernel32.SetThreadExecutionState.restype = wintypes.DWORD
        flags = (
            (_ES_CONTINUOUS | _ES_SYSTEM_REQUIRED | _ES_DISPLAY_REQUIRED)
            if enabled
            else _ES_CONTINUOUS
        )
        prev = kernel32.SetThreadExecutionState(wintypes.DWORD(flags))
        return prev != 0

    # ---- Pre-chequeo y ejecución de acciones de energía ----

    @classmethod
    def check_action_support(cls, action: PowerAction) -> Tuple[bool, str]:
        """Comprueba si el hardware/SO soporta la acción solicitada.

        Returns:
            Tupla `(soportado, clave_i18n_motivo)`. Si está soportado, devuelve `(True, "")`.
        """
        if action == PowerAction.HIBERNATE:
            try:
                powrprof = ctypes.WinDLL("powrprof", use_last_error=True)
                powrprof.IsPwrHibernateAllowed.argtypes = []
                powrprof.IsPwrHibernateAllowed.restype = c_ubyte
                if powrprof.IsPwrHibernateAllowed() == 0:
                    return False, "err_hibernate_unsupported"
            except Exception as exc:
                logger.debug("IsPwrHibernateAllowed error: %s", exc)
            return True, ""

        if action == PowerAction.SLEEP:
            try:
                powrprof = ctypes.WinDLL("powrprof", use_last_error=True)
                powrprof.IsPwrSuspendAllowed.argtypes = []
                powrprof.IsPwrSuspendAllowed.restype = c_ubyte
                if powrprof.IsPwrSuspendAllowed() == 0:
                    return False, "err_sleep_unsupported"
            except Exception as exc:
                logger.debug("IsPwrSuspendAllowed error: %s", exc)
            return True, ""

        if action == PowerAction.RESTART_UEFI:
            try:
                kernel32 = ctypes.WinDLL("kernel32", use_last_error=True)
                kernel32.GetFirmwareType.argtypes = [POINTER(c_uint)]
                kernel32.GetFirmwareType.restype = wintypes.BOOL
                fw_type = c_uint(0)
                if kernel32.GetFirmwareType(byref(fw_type)) and fw_type.value != _FIRMWARE_TYPE_UEFI:
                    return False, "err_uefi_unsupported"
            except Exception as exc:
                logger.debug("GetFirmwareType error: %s", exc)
            return True, ""

        return True, ""

    @classmethod
    def _run_shutdown_exe(cls, args: list[str], timeout: int = 15) -> subprocess.CompletedProcess:
        cmd = [cls._shutdown_exe_path(), *args]
        return subprocess.run(
            cmd,
            shell=False,
            capture_output=True,
            text=True,
            encoding="mbcs",
            errors="replace",
            timeout=timeout,
            creationflags=subprocess.CREATE_NO_WINDOW,
        )

    @classmethod
    def _suspend_system(cls, hibernate: bool) -> None:
        cls._enable_shutdown_privilege()
        powrprof = ctypes.WinDLL("powrprof", use_last_error=True)
        powrprof.SetSuspendState.argtypes = [c_ubyte, c_ubyte, c_ubyte]
        powrprof.SetSuspendState.restype = c_ubyte

        ctypes.set_last_error(0)
        ok = powrprof.SetSuspendState(c_ubyte(1 if hibernate else 0), c_ubyte(0), c_ubyte(0))
        if ok == 0:
            err = ctypes.get_last_error()
            kind = "Hibernate" if hibernate else "Sleep"
            raise RuntimeError(f"SetSuspendState({kind}) failed (WinError {err})")

    @classmethod
    def lock_workstation(cls) -> None:
        """Bloquea la sesión de Windows inmediatamente."""
        user32 = ctypes.WinDLL("user32", use_last_error=True)
        user32.LockWorkStation.argtypes = []
        user32.LockWorkStation.restype = wintypes.BOOL
        ctypes.set_last_error(0)
        if not user32.LockWorkStation():
            err = ctypes.get_last_error()
            raise RuntimeError(f"LockWorkStation failed (WinError {err})")

    @classmethod
    def abort_shutdown(cls) -> bool:
        """Intenta cancelar un apagado o reinicio de Windows pendiente (`shutdown.exe /a`)."""
        try:
            res = cls._run_shutdown_exe(["/a"], timeout=10)
            return res.returncode == 0
        except Exception as exc:
            logger.warning("abort_shutdown falló: %s", exc)
            return False

    @classmethod
    def execute_power_action(cls, action: PowerAction, force_close: bool = False) -> None:
        """Ejecuta la acción del sistema verificando códigos de salida y errores Win32."""
        action = PowerAction(int(action)) if not isinstance(action, PowerAction) else action
        force_args = ["/f"] if force_close else []

        if action == PowerAction.SHUTDOWN:
            res = cls._run_shutdown_exe(["/s", *force_args, "/t", "0"])
            if res.returncode != 0:
                detail = (res.stderr or res.stdout or "").strip()
                raise RuntimeError(f"shutdown /s failed (code {res.returncode}): {detail}")
        elif action == PowerAction.RESTART:
            res = cls._run_shutdown_exe(["/r", *force_args, "/t", "0"])
            if res.returncode != 0:
                detail = (res.stderr or res.stdout or "").strip()
                raise RuntimeError(f"shutdown /r failed (code {res.returncode}): {detail}")
        elif action == PowerAction.RESTART_UEFI:
            res = cls._run_shutdown_exe(["/r", "/fw", *force_args, "/t", "0"])
            if res.returncode != 0:
                detail = (res.stderr or res.stdout or "").strip()
                raise RuntimeError(f"shutdown /r /fw failed (code {res.returncode}): {detail}")
        elif action == PowerAction.HIBERNATE:
            cls._suspend_system(hibernate=True)
        elif action == PowerAction.SLEEP:
            cls._suspend_system(hibernate=False)
        elif action == PowerAction.LOCK:
            cls.lock_workstation()
        else:
            raise ValueError(f"Unsupported power action: {action}")
