# -*- coding: utf-8 -*-
"""
GRK PowerSloth - Punto de entrada de la aplicación.

Equivalente a Program.cs.
Uso:
    GRK_PowerSloth.exe [--minimized] [--abort-shutdown]
    python main.py [--minimized] [--abort-shutdown]

NOTA: Esta aplicación requiere privilegios de administrador en Windows.
      Si no se ejecuta elevada, se relanza automáticamente vía UAC.
"""

import atexit
import ctypes
from ctypes import POINTER, wintypes
from dataclasses import dataclass
import faulthandler
import logging
from logging.handlers import RotatingFileHandler
import os
from pathlib import Path
import subprocess
import sys
import threading
from typing import Optional, Sequence, Tuple

from models.version import APP_NAME, APP_VERSION
from services.settings_manager import get_logs_dir
from services.system_integration import SingleInstanceGuard, SystemIntegration

logger = logging.getLogger("powersloth")
_CRASH_LOG_HANDLE = None

# Mensajes pre-Qt para denegación UAC localizados según GetUserDefaultUILanguage().
_UAC_FALLBACK_MESSAGES = {
    "es": (
        "GRK PowerSloth - Permisos requeridos",
        "Esta aplicación requiere privilegios de administrador para funcionar.\n\n"
        "Por favor, ejecute la aplicación como administrador.",
    ),
    "en": (
        "GRK PowerSloth - Administrator Privileges Required",
        "This application requires administrator privileges to run.\n\n"
        "Please run the application as administrator.",
    ),
    "pt": (
        "GRK PowerSloth - Privilégios necessários",
        "Este aplicativo requer privilégios de administrador para funcionar.\n\n"
        "Por favor, execute o aplicativo como administrador.",
    ),
    "fr": (
        "GRK PowerSloth - Privilèges requis",
        "Cette application nécessite des privilèges d'administrateur pour fonctionner.\n\n"
        "Veuillez exécuter l'application en tant qu'administrateur.",
    ),
}


@dataclass(frozen=True, slots=True)
class CliOptions:
    minimized: bool = False
    abort_shutdown: bool = False


def parse_cli_args(argv: Optional[Sequence[str]] = None) -> CliOptions:
    """Parser CLI ligero (sin dependencias ni argparse) ejecutado antes de importar PyQt6."""
    args = list(sys.argv[1:] if argv is None else argv)
    normalized = {a.strip().lower() for a in args}
    return CliOptions(
        minimized="--minimized" in normalized,
        abort_shutdown="--abort-shutdown" in normalized,
    )


def _get_os_uac_messages() -> Tuple[str, str]:
    """Obtiene título y cuerpo del aviso UAC acorde al idioma del sistema Windows."""
    lang_code = "en"
    try:
        lang_id = int(ctypes.windll.kernel32.GetUserDefaultUILanguage())
        primary = lang_id & 0x3FF
        if primary == 0x0A:
            lang_code = "es"
        elif primary == 0x16:
            lang_code = "pt"
        elif primary == 0x0C:
            lang_code = "fr"
    except Exception:
        pass
    return _UAC_FALLBACK_MESSAGES[lang_code]


def setup_logging() -> Path:
    """Configura log rotativo UTF-8 (2×512 KB), faulthandler y threading.excepthook."""
    global _CRASH_LOG_HANDLE
    logs_dir = get_logs_dir()
    logs_dir.mkdir(parents=True, exist_ok=True)
    log_path = logs_dir / "powersloth.log"

    root_logger = logging.getLogger()
    root_logger.setLevel(logging.INFO)

    if not any(isinstance(h, RotatingFileHandler) for h in root_logger.handlers):
        try:
            handler = RotatingFileHandler(
                log_path,
                maxBytes=512 * 1024,
                backupCount=2,
                encoding="utf-8",
                errors="replace",
            )
            handler.setFormatter(
                logging.Formatter(
                    "%(asctime)s [%(levelname)s] %(name)s: %(message)s",
                    datefmt="%Y-%m-%d %H:%M:%S",
                )
            )
            root_logger.addHandler(handler)
        except OSError:
            pass

    if _CRASH_LOG_HANDLE is None:
        try:
            crash_path = logs_dir / "crash.log"
            _CRASH_LOG_HANDLE = open(crash_path, "a", encoding="utf-8", errors="replace")
            faulthandler.enable(file=_CRASH_LOG_HANDLE, all_threads=True)
            atexit.register(_close_crash_log)
        except OSError:
            pass

    threading.excepthook = _thread_exception_handler
    return log_path


def _close_crash_log() -> None:
    global _CRASH_LOG_HANDLE
    if _CRASH_LOG_HANDLE is not None:
        try:
            faulthandler.disable()
        except Exception:
            pass
        try:
            _CRASH_LOG_HANDLE.close()
        except Exception:
            pass
        _CRASH_LOG_HANDLE = None


def _thread_exception_handler(args: threading.ExceptHookArgs) -> None:
    if issubclass(args.exc_type, SystemExit):
        return
    logger.critical(
        "Excepción no controlada en hilo %s",
        getattr(args.thread, "name", "unknown"),
        exc_info=(args.exc_type, args.exc_value, args.exc_traceback),
    )


# ===== ELEVACIÓN DE PRIVILEGIOS (ANTES DE IMPORTAR PyQt6) =====

def is_admin() -> bool:
    """Detecta si el proceso actual corre con privilegios de administrador."""
    try:
        return bool(ctypes.windll.shell32.IsUserAnAdmin())
    except Exception:
        return False


def run_as_admin() -> bool:
    """Relanza el script o ejecutable con elevación UAC limpiando variables `_MEIPASS`."""
    if getattr(sys, "frozen", False):
        exe_path = Path(sys.executable).resolve()
        target_exe = str(exe_path)
        params = subprocess.list2cmdline(sys.argv[1:])
        working_dir = str(exe_path.parent)
        os.environ.pop("_MEIPASS", None)
        os.environ.pop("_MEIPASS2", None)
        try:
            ctypes.windll.kernel32.SetEnvironmentVariableW("_MEIPASS", None)
            ctypes.windll.kernel32.SetEnvironmentVariableW("_MEIPASS2", None)
        except Exception:
            pass
    else:
        script_path = Path(__file__).resolve()
        venv_pythonw = script_path.parent / ".venv" / "Scripts" / "pythonw.exe"
        venv_python = script_path.parent / ".venv" / "Scripts" / "python.exe"
        if venv_pythonw.exists():
            target_exe = str(venv_pythonw)
        elif venv_python.exists():
            target_exe = str(venv_python)
        else:
            current_py = Path(sys.executable).resolve()
            pythonw = current_py.with_name("pythonw.exe")
            target_exe = str(pythonw if pythonw.exists() else current_py)
        params = subprocess.list2cmdline([str(script_path), *sys.argv[1:]])
        working_dir = str(script_path.parent)

    result = ctypes.windll.shell32.ShellExecuteW(
        None,
        "runas",
        target_exe,
        params,
        working_dir,
        1,  # SW_SHOWNORMAL
    )
    return int(result) > 32


def ensure_admin() -> None:
    """Asegura privilegios de administrador antes de cargar PyQt6."""
    if is_admin():
        return
    if run_as_admin():
        sys.exit(0)
    title, body = _get_os_uac_messages()
    ctypes.windll.user32.MessageBoxW(0, body, title, 0x10)  # MB_ICONERROR
    sys.exit(1)


def _hide_own_console_if_standalone() -> None:
    """Oculta la consola en modo dev únicamente si pertenece en exclusiva a este proceso."""
    if getattr(sys, "frozen", False):
        return
    try:
        kernel32 = ctypes.WinDLL("kernel32", use_last_error=True)
        user32 = ctypes.WinDLL("user32", use_last_error=True)

        kernel32.GetConsoleWindow.argtypes = []
        kernel32.GetConsoleWindow.restype = wintypes.HWND
        kernel32.GetConsoleProcessList.argtypes = [POINTER(wintypes.DWORD), wintypes.DWORD]
        kernel32.GetConsoleProcessList.restype = wintypes.DWORD
        user32.ShowWindow.argtypes = [wintypes.HWND, ctypes.c_int]
        user32.ShowWindow.restype = wintypes.BOOL

        hwnd = kernel32.GetConsoleWindow()
        if not hwnd:
            return
        pids = (wintypes.DWORD * 4)()
        proc_count = kernel32.GetConsoleProcessList(pids, 4)
        # Solo ocultar si ningún terminal interactivo padre (PowerShell/WT/VSCode) comparte consola.
        if proc_count == 1:
            user32.ShowWindow(hwnd, 0)  # SW_HIDE
    except Exception:
        pass


# ===== MANEJADOR GLOBAL DE EXCEPCIONES THREAD-SAFE =====

def global_exception_handler(exctype, value, tb) -> None:
    """Captura excepciones no controladas, escribe traceback al log y notifica con seguridad."""
    if issubclass(exctype, KeyboardInterrupt):
        if sys.stderr is not None:
            sys.__excepthook__(exctype, value, tb)
        return

    logger.critical("Excepción no controlada fatal", exc_info=(exctype, value, tb))

    try:
        from managers.localization_manager import LocalizationManager

        title = LocalizationManager.get("error_critical_title")
        if title == "error_critical_title":
            title = "Critical Error"
        base_msg = LocalizationManager.get("error_unexpected")
        if base_msg == "error_unexpected":
            base_msg = "An unexpected error has occurred:\n\n{0}\n\nThe application must close."
        error_msg = base_msg.format(value)
    except Exception:
        title = f"{APP_NAME} Error"
        error_msg = f"An unexpected error has occurred:\n\n{value}\n\nThe application must close."

    shown = False
    try:
        from PyQt6.QtCore import QThread
        from PyQt6.QtWidgets import QApplication, QMessageBox

        app = QApplication.instance()
        if app is not None and QThread.currentThread() == app.thread():
            QMessageBox.critical(None, title, error_msg)
            shown = True
    except Exception:
        pass

    if not shown:
        try:
            ctypes.windll.user32.MessageBoxW(0, error_msg, title, 0x10)
        except Exception:
            pass

    if sys.stderr is not None:
        sys.__excepthook__(exctype, value, tb)
    sys.exit(1)


def main(argv: Optional[Sequence[str]] = None) -> int:
    """Punto de entrada principal de GRK PowerSloth."""
    cli = parse_cli_args(argv)
    setup_logging()

    # Comando rápido CLI: abortar apagado pendiente sin cargar PyQt6 ni esperar singleton.
    if cli.abort_shutdown:
        aborted = SystemIntegration.abort_shutdown()
        logger.info("CLI --abort-shutdown ejecutado (aborted=%s).", aborted)
        sys.exit(0 if aborted else 1)

    ensure_admin()

    # Instancia única Win32 antes de cargar PyQt6 (la 2ª instancia despierta la 1ª y sale en ~15ms).
    guard = SingleInstanceGuard()
    if not guard.acquire():
        logger.info("Instancia previa detectada; enviando señal de despertar y saliendo.")
        guard.notify_existing_instance()
        sys.exit(0)

    _hide_own_console_if_standalone()
    sys.excepthook = global_exception_handler

    # ===== AHORA IMPORTAR PyQt6 Y ARRANCAR LA UI =====
    from PyQt6.QtCore import Qt
    from PyQt6.QtWidgets import QApplication

    QApplication.setHighDpiScaleFactorRoundingPolicy(
        Qt.HighDpiScaleFactorRoundingPolicy.PassThrough
    )

    app = QApplication(sys.argv)
    app.setApplicationName(APP_NAME)
    app.setApplicationVersion(APP_VERSION)
    app.setOrganizationName("Gerkio")
    # Necesario para sobrevivir oculta en bandeja al cerrar diálogos secundarios o con --minimized.
    app.setQuitOnLastWindowClosed(False)

    from managers.theme_manager import ThemeManager
    from presenters.main_presenter import MainPresenter
    from ui.main_window import MainWindow

    view = MainWindow()
    view.set_wake_message_id(guard.wake_message_id)

    presenter = MainPresenter(view)

    app.aboutToQuit.connect(presenter.shutdown)
    app.commitDataRequest.connect(lambda _sm: presenter.flush_on_session_end())

    logger.info(
        "%s v%s iniciado (minimized=%s, frozen=%s).",
        APP_NAME,
        APP_VERSION,
        cli.minimized,
        getattr(sys, "frozen", False),
    )

    try:
        if cli.minimized:
            # Reservar HWND nativo manteniendo la ventana oculta para recibir wake-up y WM_POWERBROADCAST.
            int(view.winId())
            presenter.initialize_minimized()
        else:
            view.show()

        exit_code = app.exec()
    finally:
        presenter.shutdown()
        ThemeManager.cleanup_temp_assets()
        guard.release()

    sys.exit(exit_code)


if __name__ == "__main__":
    main()
