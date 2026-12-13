# GRK PowerSloth

**El programador de apagado definitivo para Windows.**  
Automatiza el apagado, reinicio, suspensión, hibernación, reinicio a UEFI o bloqueo de tu PC basándose en tiempo, horario o actividad de procesos y descargas.

## Novedades en v7.0.0

Actualización mayor centrada en **rendimiento, fiabilidad nativa de Windows, accesibilidad WCAG 2.1 y cero dependencias innecesarias**.

*   **Ultra-ligero (solo 2 dependencias: `PyQt6` + `psutil`):** Eliminadas `pywin32` y `requests` migrando Win32/COM a `ctypes` puro y OTA a `urllib.request`, con carga diferida (`lazy`) de módulos y cero emojis en la interfaz (iconos vectoriales `QPainter`/`QIcon`).
*   **Autostart elevado real y CLI nativo:** Inicio con Windows mediante Task Scheduler COM (`ITaskService`, `HighestAvailable`, soporte batería y `--minimized`), instancia única nativa Win32 que trae la ventana existente al frente y comando `--abort-shutdown` (`shutdown.exe /a`).
*   **Acciones de energía verificadas + Bloquear PC (`LOCK`):** Pre-chequeo de soporte de hibernación/suspensión/UEFI antes de iniciar, privilegio `SeShutdownPrivilege` gestionado explícitamente, progreso nativo en la barra de tareas (`ITaskbarList3`), bandeja permanente y supervivencia de la app tras suspender, hibernar o bloquear.
*   **Monitor de descargas off-thread:** Sondeo de I/O, red por NIC física filtrada, librerías Steam (`libraryfolders.vdf` + `appmanifest_*.acf`) y descargas parciales en `QThread` dedicado sin bloquear la interfaz, con pausa/reanudación, timeout configurable y carpeta de descargas personalizada.
*   **Productividad, Historial y Diagnóstico:** Presets rápidos (`15m`/`30m`/`1h`/`2h`), atajos de teclado (`Ctrl+Enter`, `Esc`, `Ctrl+M`), formato `12h`/`24h`, historial filtrable y exportable (CSV/JSON), modo portable (`portable.flag`), logs rotativos y botón *Copiar diagnóstico* en *Acerca de*.
*   **OTA endurecido con SHA-256:** Verificación de dominio HTTPS GitHub, cabecera PE, digest SHA-256, caché `ETag` y reemplazo seguro con rollback automático.

> Para el detalle completo de cambios, ver [`CHANGELOG.md`](CHANGELOG.md).

## Características Principales

*   **Modos de Disparo Flexibles:**
    *   **Cuenta Regresiva:** presets rápidos y ajuste dinámico con reloj monotónico sin deriva.
    *   **Hora Fija:** resistente a suspensiones del equipo con indicador de día siguiente y formato 12h/24h.
    *   **Monitor de Actividad:** al cerrar un proceso o al terminar una descarga (navegadores, Steam, Epic, Battle.net, GOG, Xbox, EA, qBittorrent/IDM).
    *   **Calendario de Eventos:** programación única, diaria, semanal o mensual con detección de conflictos y reconciliación tras suspensión.
*   **Acciones de Energía:** Apagar, Reiniciar, Suspender, Reiniciar a BIOS/UEFI, Hibernar y Bloquear equipo.
*   **6 Temas WCAG 2.1:** Dark, Light, Nordic Night, Dracula, Blood Moon y Alto Contraste (AAA).
*   **Multi-idioma (4 idiomas):** Español, Inglés, Portugués y Francés.
*   **CLI y Portabilidad:** soporta `--minimized`, `--abort-shutdown` y modo portable creando un archivo vacío `portable.flag` junto al ejecutable.

## Descarga e Instalación

1.  Ve a la sección de **[Releases](https://github.com/Gerkio/GRKPowerSloth/releases)**.
2.  Descarga el archivo `GRK_PowerSloth.exe`.
3.  Ejecútalo directamente: es portable y no requiere instalación.

## Tecnologías y Requisitos

*   **Lenguaje:** Python 3.12+ (Windows 10/11 x64)
*   **Dependencias runtime:** `PyQt6>=6.6.0`, `psutil>=5.9.0`
*   **Sistema:** Win32 / COM nativo (`ctypes`) y biblioteca estándar de Python (`urllib.request`, `hashlib`, `logging`)

---
*Desarrollado por **Gerkio***
