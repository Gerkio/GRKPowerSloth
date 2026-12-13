# -*- mode: python ; coding: utf-8 -*-
"""
GRK PowerSloth - PyInstaller Spec (v7.0.0)
Optimizado para mínimo tamaño, extracción _MEI rápida, PerMonitorV2 DPI y metadatos Windows.
"""

import ast
from pathlib import Path
from PyInstaller.utils.win32.versioninfo import (
    VSVersionInfo,
    FixedFileInfo,
    StringFileInfo,
    StringTable,
    StringStruct,
    VarFileInfo,
    VarStruct,
)


def _load_app_metadata():
    """Lee APP_NAME y APP_VERSION desde models/version.py sin importar módulos de la app."""
    spec_dir = Path(SPECPATH) if "SPECPATH" in globals() else Path.cwd()
    version_file = spec_dir / "models" / "version.py"
    meta = {"APP_NAME": "GRK PowerSloth", "APP_VERSION": "7.0.0"}
    if version_file.exists():
        tree = ast.parse(version_file.read_text(encoding="utf-8"))
        for node in tree.body:
            if isinstance(node, ast.Assign) and len(node.targets) == 1:
                target = node.targets[0]
                if isinstance(target, ast.Name) and target.id in meta:
                    try:
                        meta[target.id] = ast.literal_eval(node.value)
                    except Exception:
                        pass
    parts = [int(p) for p in str(meta["APP_VERSION"]).split(".")[:3] if p.isdigit()]
    while len(parts) < 4:
        parts.append(0)
    return meta["APP_NAME"], str(meta["APP_VERSION"]), tuple(parts[:4])


APP_NAME, APP_VERSION, VER_TUPLE = _load_app_metadata()
VER_STR_4 = ".".join(str(x) for x in VER_TUPLE)

# Metadatos nativos de Windows (Propiedades -> Detalles del .exe)
VERSION_INFO = VSVersionInfo(
    ffi=FixedFileInfo(
        filevers=VER_TUPLE,
        prodvers=VER_TUPLE,
        mask=0x3F,
        flags=0x0,
        OS=0x40004,       # VOS_NT_WINDOWS32
        fileType=0x1,     # VFT_APP
        subtype=0x0,
        date=(0, 0),
    ),
    kids=[
        StringFileInfo([
            StringTable(
                "040904B0",
                [
                    StringStruct("CompanyName", "Gerkio"),
                    StringStruct("FileDescription", f"{APP_NAME} - Shutdown & Process Activity Scheduler"),
                    StringStruct("FileVersion", VER_STR_4),
                    StringStruct("InternalName", "GRK_PowerSloth"),
                    StringStruct("LegalCopyright", "Copyright (c) 2025-2026 Gerkio"),
                    StringStruct("OriginalFilename", "GRK_PowerSloth.exe"),
                    StringStruct("ProductName", APP_NAME),
                    StringStruct("ProductVersion", APP_VERSION),
                ],
            )
        ]),
        VarFileInfo([VarStruct("Translation", [0x0409, 1200])]),
    ],
)

# Manifiesto Windows: PerMonitorV2 DPI + longPathAware + compatibilidad Win10/11.
# PyInstaller inyecta automáticamente requireAdministrator al recibir uac_admin=True.
MANIFEST_XML = """<?xml version="1.0" encoding="UTF-8" standalone="yes"?>
<assembly xmlns="urn:schemas-microsoft-com:asm.v1" manifestVersion="1.0">
  <trustInfo xmlns="urn:schemas-microsoft-com:asm.v3">
    <security>
      <requestedPrivileges>
        <requestedExecutionLevel level="requireAdministrator" uiAccess="false"/>
      </requestedPrivileges>
    </security>
  </trustInfo>
  <compatibility xmlns="urn:schemas-microsoft-com:compatibility.v1">
    <application>
      <supportedOS Id="{8e0f7a12-bfb3-4fe8-b9a5-48fd50a15a9a}"/>
      <supportedOS Id="{1f676c76-80e1-4239-95bb-83d0f6d0da78}"/>
    </application>
  </compatibility>
  <application xmlns="urn:schemas-microsoft-com:asm.v3">
    <windowsSettings>
      <dpiAware xmlns="http://schemas.microsoft.com/SMI/2005/WindowsSettings">true/pm</dpiAware>
      <dpiAwareness xmlns="http://schemas.microsoft.com/SMI/2016/WindowsSettings">PerMonitorV2</dpiAwareness>
      <longPathAware xmlns="http://schemas.microsoft.com/SMI/2016/WindowsSettings">true</longPathAware>
    </windowsSettings>
  </application>
  <dependency>
    <dependentAssembly>
      <assemblyIdentity type="win32" name="Microsoft.Windows.Common-Controls" version="6.0.0.0" processorArchitecture="*" publicKeyToken="6595b64144ccf1df" language="*"/>
    </dependentAssembly>
  </dependency>
</assembly>
"""

EXCLUDES = [
    "tkinter",
    "unittest",
    "test",
    "xmlrpc",
    "pydoc",
    "doctest",
    "pdb",
    "difflib",
    "ftplib",
    "imaplib",
    "poplib",
    "smtplib",
    "sqlite3",
    "venv",
    "ensurepip",
    "setuptools",
    "pkg_resources",
    "packaging",
    "distutils",
    "multiprocessing",
    "statistics",
    "decimal",
    "_pydecimal",
    "fractions",
    "bz2",
    "lzma",
    "tarfile",
    "requests",
    "urllib3",
    "certifi",
    "charset_normalizer",
    "idna",
    "win32gui",
    "win32process",
    "win32api",
    "win32evtlog",
    "win32evtlogutil",
    "pythoncom",
    "pywintypes",
    "win32timezone",
    "PyQt6.QtNetwork",
    "PyQt6.QtSql",
    "PyQt6.QtSvg",
    "PyQt6.QtOpenGL",
    "PyQt6.QtPdf",
    "PyQt6.QtQml",
    "PyQt6.QtQuick",
    "PyQt6.QtPrintSupport",
]

a = Analysis(
    ["main.py"],
    pathex=[],
    binaries=[],
    datas=[("app_icon.ico", ".")],
    hiddenimports=[],
    hookspath=[],
    hooksconfig={},
    runtime_hooks=[],
    excludes=EXCLUDES,
    noarchive=False,
    optimize=1,
)

# ===== PODA POST-ANALYSIS DE DLLs, PLUGINS Y TRADUCCIONES QT NO USADOS =====
# Preservados obligatoriamente: Qt6Core.dll, Qt6Gui.dll, Qt6Widgets.dll,
# qwindows.dll, qico.dll, qmodernwindowsstyle.dll, libcrypto-3.dll, libssl-3.dll.
_DROP_EXACT_NAMES = {
    "opengl32sw.dll",
    "qt6pdf.dll",
    "qpdf.dll",
    "qt6network.dll",
    "qt6svg.dll",
    "qsvg.dll",
    "qsvgicon.dll",
    "qwebp.dll",
    "qjpeg.dll",
    "qtiff.dll",
    "qicns.dll",
    "qgif.dll",
    "qtga.dll",
    "qwbmp.dll",
    "qoffscreen.dll",
    "qminimal.dll",
    "qdirect2d.dll",
    "qtuiotouchplugin.dll",
}

_DROP_PATH_SUBSTRINGS = (
    "pyqt6/qt6/translations/",
    "pyqt6/qt6/plugins/networkinformation/",
    "pyqt6/qt6/plugins/tls/",
)

# Detectar qué VCRUNTIME140*.dll existen ya en la raíz del bundle para deduplicar PyQt6\Qt6\bin\
_root_vcruntime = {
    dest.replace("\\", "/").lower()
    for dest, _src, _kind in a.binaries
    if "/" not in dest.replace("\\", "/")
    and dest.replace("\\", "/").lower().startswith("vcruntime140")
}


def _should_keep_entry(entry) -> bool:
    dest = entry[0].replace("\\", "/").lower()
    name = dest.rsplit("/", 1)[-1]
    if name in _DROP_EXACT_NAMES:
        return False
    if any(sub in dest for sub in _DROP_PATH_SUBSTRINGS):
        return False
    if dest.startswith("pyqt6/qt6/bin/vcruntime140") and name in _root_vcruntime:
        return False
    return True


a.binaries = [e for e in a.binaries if _should_keep_entry(e)]
a.datas = [e for e in a.datas if _should_keep_entry(e)]

pyz = PYZ(a.pure)

exe = EXE(
    pyz,
    a.scripts,
    a.binaries,
    a.datas,
    [],
    name="GRK_PowerSloth",
    debug=False,
    bootloader_ignore_signals=False,
    strip=False,
    upx=False,
    upx_exclude=[],
    runtime_tmpdir=None,
    console=False,
    disable_windowed_traceback=False,
    argv_emulation=False,
    target_arch=None,
    codesign_identity=None,
    entitlements_file=None,
    icon=["app_icon.ico"],
    version=VERSION_INFO,
    manifest=MANIFEST_XML,
    uac_admin=True,
)
