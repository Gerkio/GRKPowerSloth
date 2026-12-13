# -*- coding: utf-8 -*-
"""
Gestor de actualizaciones OTA para GRK PowerSloth (100% stdlib, cero `requests`).

Características v7.0.0:
- Red basada exclusivamente en `urllib.request` + `ssl` + `hashlib` + `json`.
- `APP_VERSION` centralizada desde `models.version`.
- Headers `User-Agent` / `Accept` y caché `ETag`/`If-None-Match` (HTTP 304 sin cuota).
- Comparación SemVer real (`parse_semver`): `6.4.0 > 6.4.0-beta.1` y `(6, 10, 0) > (6, 3, 0)`.
- Errores HTTP/integridad tipados como claves i18n traducidas exclusivamente en el hilo UI.
- Seguridad OTA: allowlist HTTPS de dominios GitHub validada en URL inicial y redirecciones,
  verificación de permisos/espacio, tamaño exacto, cabecera PE (`MZ` + `PE\\0\\0`) y SHA-256.
- Ciclo de vida seguro de `QThread` (sin sombrear `QThread.finished`, cierre inmediato del
  socket en cancelación, `_retiring_workers` + `deleteLater()` y `shutdown()`).
- `apply_update()` sin `shell=True`, con `chcp 65001`, `DisableDelayedExpansion`, bucle de
  20 reintentos con `ping`, `move /Y` y rollback automático sin `sys.exit(0)` abrupto.
"""

from __future__ import annotations

import hashlib
import json
import logging
import os
from pathlib import Path
import re
import shutil
import ssl
import struct
import subprocess
import sys
import threading
from typing import Callable, Dict, Optional, Set, Tuple
import urllib.error
import urllib.parse
import urllib.request

from PyQt6.QtCore import QObject, QThread, pyqtSignal

from managers.localization_manager import LocalizationManager
from models.version import APP_VERSION

logger = logging.getLogger(__name__)

# Constantes del Repositorio
GITHUB_USER = "Gerkio"
GITHUB_REPO = "GRKPowerSloth"
CURRENT_VERSION = APP_VERSION  # Alias compatible; fuente única en models/version.py

TRUSTED_UPDATE_HOSTS: frozenset[str] = frozenset({
    "github.com",
    "objects.githubusercontent.com",
    "release-assets.githubusercontent.com",
    "github-releases.githubusercontent.com",
})

_MIN_EXECUTABLE_SIZE_BYTES = 1024 * 1024  # 1 MB
_DOWNLOAD_CHUNK_SIZE = 65536              # 64 KB
_CHECK_TIMEOUT_SECONDS = 12
_DOWNLOAD_TIMEOUT_SECONDS = 30
_SHA256_RE = re.compile(r"^[0-9a-fA-F]{64}$")
_SEMVER_RE = re.compile(r"^[vV]?(\d+)(?:\.(\d+))?(?:\.(\d+))?(?:-([0-9A-Za-z.-]+))?(?:\+.*)?$")
_PRE_TOKEN_RE = re.compile(r"\d+|[A-Za-z]+")


# ===== UTILIDADES PURAS DE VERSIONADO, SEGURIDAD E INTEGRIDAD =====

SemVerKey = Tuple[int, int, int, int, Tuple[Tuple[int, object], ...]]


def parse_semver(version_str: Optional[str]) -> SemVerKey:
    """Parsea una cadena SemVer en una tupla comparable de ordenación real.

    Garantías:
    - `parse_semver("6.10.0") > parse_semver("6.3.0")`
    - `parse_semver("6.4.0") > parse_semver("6.4.0-beta.1")`
    - `parse_semver("6.4.0-rc.1") > parse_semver("6.4.0-beta.10")`
    - `parse_semver("6.3") == parse_semver("6.3.0")`
    - Tolerante a `None`, vacío, `V7.0.0`, sufijos `+build`.
    """
    if not version_str or not isinstance(version_str, str):
        return (0, 0, 0, 0, ())

    cleaned = version_str.strip()
    if not cleaned:
        return (0, 0, 0, 0, ())

    match = _SEMVER_RE.match(cleaned)
    if match:
        major = int(match.group(1))
        minor = int(match.group(2) or 0)
        patch = int(match.group(3) or 0)
        prerelease = match.group(4)
        if not prerelease:
            return (major, minor, patch, 1, ())

        pre_parts: list[Tuple[int, object]] = []
        for segment in prerelease.split("."):
            if not segment:
                continue
            if segment.isdigit():
                pre_parts.append((0, int(segment)))
            else:
                for token in _PRE_TOKEN_RE.findall(segment):
                    if token.isdigit():
                        pre_parts.append((0, int(token)))
                    else:
                        pre_parts.append((1, token.lower()))
        return (major, minor, patch, 0, tuple(pre_parts))

    # Fallback para etiquetas no estándar (extrae primeros 3 grupos numéricos)
    nums = [int(n) for n in re.findall(r"\d+", cleaned)[:3]]
    if not nums:
        return (0, 0, 0, 0, ())
    while len(nums) < 3:
        nums.append(0)
    is_stable = 0 if "-" in cleaned else 1
    return (nums[0], nums[1], nums[2], is_stable, ())


def is_newer_version(latest: Optional[str], current: Optional[str]) -> bool:
    """True si `latest` es estrictamente mayor que `current` según SemVer."""
    return parse_semver(latest) > parse_semver(current)


def is_trusted_update_url(url: Optional[str]) -> bool:
    """Valida que la URL use HTTPS y pertenezca a la allowlist oficial de GitHub."""
    if not url or not isinstance(url, str):
        return False
    try:
        parsed = urllib.parse.urlparse(url.strip())
    except ValueError:
        return False
    if parsed.scheme.lower() != "https":
        return False
    if parsed.username is not None or parsed.password is not None:
        return False
    host = (parsed.hostname or "").lower()
    return host in TRUSTED_UPDATE_HOSTS


def is_valid_pe_executable(path: Path, min_size: int = _MIN_EXECUTABLE_SIZE_BYTES) -> bool:
    """Verifica tamaño mínimo y cabecera Windows PE válida (`MZ` + `PE\\0\\0`)."""
    try:
        file_path = Path(path)
        if not file_path.is_file():
            return False
        file_size = file_path.stat().st_size
        if file_size < max(64, int(min_size)):
            return False
        with open(file_path, "rb") as fh:
            dos_header = fh.read(64)
            if len(dos_header) < 64 or dos_header[:2] != b"MZ":
                return False
            e_lfanew = struct.unpack_from("<I", dos_header, 0x3C)[0]
            if e_lfanew < 64 or (e_lfanew + 4) > file_size:
                return False
            fh.seek(e_lfanew)
            pe_sig = fh.read(4)
            return pe_sig == b"PE\x00\x00"
    except OSError:
        return False


def _normalize_sha256(raw: Optional[str]) -> Optional[str]:
    if not raw or not isinstance(raw, str):
        return None
    text = raw.strip()
    if text.lower().startswith("sha256:"):
        text = text[7:].strip()
    if _SHA256_RE.match(text):
        return text.lower()
    return None


def _parse_sha256_text(text: str, asset_name: str) -> Optional[str]:
    """Extrae un digest SHA-256 para `asset_name` desde un archivo `.sha256` o `SHA256SUMS`."""
    if not text:
        return None
    target_lower = asset_name.lower()
    lines = [line.strip() for line in text.splitlines() if line.strip()]
    single_candidate: Optional[str] = None

    for line in lines:
        parts = line.split()
        if not parts:
            continue
        candidate = _normalize_sha256(parts[0])
        if not candidate:
            continue
        if len(parts) == 1 and len(lines) == 1:
            return candidate
        if len(parts) >= 2:
            listed_name = parts[-1].lstrip("*").strip().lower()
            listed_base = Path(listed_name).name.lower()
            if listed_name == target_lower or listed_base == target_lower:
                return candidate
        if single_candidate is None:
            single_candidate = candidate

    if len(lines) == 1 and single_candidate is not None:
        return single_candidate
    return None


def _compute_file_sha256(path: Path) -> Optional[str]:
    try:
        hasher = hashlib.sha256()
        with open(path, "rb") as fh:
            while True:
                chunk = fh.read(_DOWNLOAD_CHUNK_SIZE)
                if not chunk:
                    break
                hasher.update(chunk)
        return hasher.hexdigest().lower()
    except OSError:
        return None


def _build_default_headers(etag: Optional[str] = None, for_api: bool = True) -> Dict[str, str]:
    headers = {
        "User-Agent": f"GRKPowerSloth/{APP_VERSION}",
    }
    if for_api:
        headers["Accept"] = "application/vnd.github+json"
        if etag:
            headers["If-None-Match"] = etag
    return headers


class _UnsafeRedirectError(ValueError):
    """Excepción interna cuando una redirección apunta fuera de la allowlist HTTPS."""


class _TrustedHttpsRedirectHandler(urllib.request.HTTPRedirectHandler):
    """Valida cada salto de redirección contra la allowlist HTTPS de GitHub."""

    def __init__(self, extra_hosts: Optional[frozenset[str]] = None):
        super().__init__()
        self._extra_hosts = extra_hosts or frozenset()

    def _is_allowed(self, url: str) -> bool:
        if is_trusted_update_url(url):
            return True
        if not self._extra_hosts:
            return False
        try:
            parsed = urllib.parse.urlparse(url.strip())
        except ValueError:
            return False
        return (
            parsed.scheme.lower() == "https"
            and parsed.username is None
            and parsed.password is None
            and (parsed.hostname or "").lower() in self._extra_hosts
        )

    def redirect_request(self, req, fp, code, msg, headers, newurl):
        resolved = urllib.parse.urljoin(req.full_url, newurl)
        if not self._is_allowed(resolved):
            raise _UnsafeRedirectError(resolved)
        return super().redirect_request(req, fp, code, msg, headers, resolved)


def _build_trusted_opener(allow_api_host: bool = False) -> urllib.request.OpenerDirector:
    ctx = ssl.create_default_context()
    extra = frozenset({"api.github.com"}) if allow_api_host else None
    return urllib.request.build_opener(
        _TrustedHttpsRedirectHandler(extra_hosts=extra),
        urllib.request.HTTPSHandler(context=ctx),
    )


def _translate_i18n(key: str, args: Tuple[object, ...]) -> str:
    """Traduce una clave i18n en el hilo UI de forma segura."""
    template = LocalizationManager.get(key)
    if args:
        try:
            return template.format(*args)
        except Exception:
            return f"{template} {' '.join(str(a) for a in args)}"
    return template


# ===== WORKERS QTHREAD =====

class DownloadWorker(QThread):
    """Worker thread para descargar y verificar la actualización sin congelar la UI."""

    progress = pyqtSignal(int)
    # Renombrada explícitamente para NO sombrear QThread.finished
    download_finished = pyqtSignal(bool, str)

    def __init__(
        self,
        download_url: str,
        target_path: Path,
        expected_sha256: Optional[str] = None,
        min_size_bytes: int = _MIN_EXECUTABLE_SIZE_BYTES,
        parent: Optional[QObject] = None,
    ):
        super().__init__(parent)
        self.download_url = download_url
        self.target_path = Path(target_path)
        self.expected_sha256 = _normalize_sha256(expected_sha256)
        self.min_size_bytes = max(64, int(min_size_bytes))

        self.computed_sha256: Optional[str] = None
        self.error_i18n: Optional[Tuple[str, Tuple[object, ...]]] = None

        self._lock = threading.Lock()
        self._active_response = None
        self._cancelled = False

    def cancel(self) -> None:
        """Solicita cancelación inmediata cerrando la respuesta/socket en curso."""
        self._cancelled = True
        self.requestInterruption()
        with self._lock:
            resp = self._active_response
            self._active_response = None
        if resp is not None:
            try:
                resp.close()
            except Exception:
                pass

    def _cleanup_partial(self) -> None:
        try:
            self.target_path.unlink(missing_ok=True)
        except OSError:
            pass

    def _emit_error(self, i18n_key: str, *args: object) -> None:
        self.error_i18n = (i18n_key, tuple(args))
        self.download_finished.emit(False, i18n_key)

    def _check_write_permission(self) -> bool:
        """Comprueba permisos de escritura antes de iniciar la descarga."""
        probe = self.target_path.with_name(f".powersloth_write_{os.getpid()}.tmp")
        try:
            self.target_path.parent.mkdir(parents=True, exist_ok=True)
            with open(probe, "wb") as fh:
                fh.write(b"ok")
            probe.unlink(missing_ok=True)
            return True
        except OSError:
            try:
                probe.unlink(missing_ok=True)
            except OSError:
                pass
            return False

    def run(self) -> None:
        try:
            if not is_trusted_update_url(self.download_url):
                self._emit_error("update_err_unsafe_url")
                return

            if not self._check_write_permission():
                self._emit_error("update_err_permissions")
                return

            opener = _build_trusted_opener()
            req = urllib.request.Request(
                self.download_url,
                headers=_build_default_headers(for_api=False),
            )
            response = opener.open(req, timeout=_DOWNLOAD_TIMEOUT_SECONDS)
            with self._lock:
                if self._cancelled or self.isInterruptionRequested():
                    try:
                        response.close()
                    except Exception:
                        pass
                    self.download_finished.emit(False, "cancelled")
                    return
                self._active_response = response

            try:
                final_url = response.geturl()
                if not is_trusted_update_url(final_url):
                    self._emit_error("update_err_unsafe_url")
                    return

                raw_length = response.headers.get("Content-Length", "0")
                try:
                    total_size = max(0, int(raw_length))
                except (ValueError, TypeError):
                    total_size = 0

                # Validar espacio en disco con margen del 20% cuando Content-Length es conocido
                if total_size > 0:
                    free = shutil.disk_usage(self.target_path.parent).free
                    required = int(total_size * 1.2)
                    if free < required:
                        self._emit_error("update_err_permissions")
                        return

                downloaded = 0
                last_percent = -1
                hasher = hashlib.sha256()

                with open(self.target_path, "wb") as fh:
                    while True:
                        if self._cancelled or self.isInterruptionRequested():
                            fh.close()
                            self._cleanup_partial()
                            self.download_finished.emit(False, "cancelled")
                            return

                        chunk = response.read(_DOWNLOAD_CHUNK_SIZE)
                        if not chunk:
                            break

                        fh.write(chunk)
                        hasher.update(chunk)
                        downloaded += len(chunk)

                        if total_size > 0:
                            percent = min(100, int((downloaded * 100) / total_size))
                            if percent != last_percent:
                                last_percent = percent
                                self.progress.emit(percent)
                    fh.flush()
                    os.fsync(fh.fileno())
            finally:
                with self._lock:
                    if self._active_response is response:
                        self._active_response = None
                try:
                    response.close()
                except Exception:
                    pass

            if self._cancelled or self.isInterruptionRequested():
                self._cleanup_partial()
                self.download_finished.emit(False, "cancelled")
                return

            # Verificación de integridad: tamaño exacto + cabecera PE + SHA-256
            if total_size > 0 and downloaded != total_size:
                logger.warning("Descarga truncada: %d/%d bytes", downloaded, total_size)
                self._cleanup_partial()
                self._emit_error("update_err_integrity")
                return

            if not is_valid_pe_executable(self.target_path, min_size=self.min_size_bytes):
                logger.warning("Archivo descargado no es un ejecutable PE válido: %s", self.target_path)
                self._cleanup_partial()
                self._emit_error("update_err_integrity")
                return

            digest = hasher.hexdigest().lower()
            self.computed_sha256 = digest
            if self.expected_sha256 and digest != self.expected_sha256:
                logger.warning(
                    "SHA-256 no coincide: esperado=%s obtenido=%s",
                    self.expected_sha256,
                    digest,
                )
                self._cleanup_partial()
                self._emit_error("update_err_integrity")
                return

            if last_percent < 100:
                self.progress.emit(100)
            self.download_finished.emit(True, str(self.target_path))

        except _UnsafeRedirectError:
            self._cleanup_partial()
            self._emit_error("update_err_unsafe_url")
        except PermissionError:
            self._cleanup_partial()
            self._emit_error("update_err_permissions")
        except urllib.error.HTTPError as exc:
            self._cleanup_partial()
            if self._cancelled or self.isInterruptionRequested():
                self.download_finished.emit(False, "cancelled")
            elif exc.code in (403, 429):
                self._emit_error("update_err_rate_limit")
            else:
                self._emit_error("update_err_http", str(exc.code))
        except Exception as exc:
            self._cleanup_partial()
            if self._cancelled or self.isInterruptionRequested():
                self.download_finished.emit(False, "cancelled")
            else:
                logger.warning("Error durante la descarga OTA: %s", exc)
                self._emit_error("update_check_error", str(exc))


class CheckWorker(QThread):
    """Worker thread para consultar GitHub Releases API sin congelar la UI."""

    update_found = pyqtSignal(str, str, str, str)  # version, url, changelog, expected_sha256
    check_message = pyqtSignal(str, tuple)         # i18n_key, args_tuple (traducido en UI)
    etag_received = pyqtSignal(str)

    def __init__(
        self,
        api_url: str,
        current_version: str,
        manual_check: bool,
        etag: Optional[str] = None,
        parent: Optional[QObject] = None,
    ):
        super().__init__(parent)
        self.api_url = api_url
        self.current_version = current_version
        self.manual_check = manual_check
        self.etag = etag

        self._lock = threading.Lock()
        self._active_response = None
        self._cancelled = False

    def cancel(self) -> None:
        self._cancelled = True
        self.requestInterruption()
        with self._lock:
            resp = self._active_response
            self._active_response = None
        if resp is not None:
            try:
                resp.close()
            except Exception:
                pass

    def _fetch_companion_sha256(self, opener, assets: list, target_asset_name: str) -> str:
        """Busca un asset `.sha256` o `sha256sums` acompañante si la API no trajo `digest`."""
        sha_asset_url: Optional[str] = None
        target_lower = target_asset_name.lower()

        for asset in assets:
            if not isinstance(asset, dict):
                continue
            name = str(asset.get("name") or "")
            name_lower = name.lower()
            url = str(asset.get("browser_download_url") or "")
            if not is_trusted_update_url(url):
                continue
            if name_lower == f"{target_lower}.sha256" or name_lower.endswith(".sha256") or "sha256" in name_lower:
                sha_asset_url = url
                if name_lower == f"{target_lower}.sha256":
                    break

        if not sha_asset_url:
            return ""

        try:
            req = urllib.request.Request(sha_asset_url, headers=_build_default_headers(for_api=False))
            with opener.open(req, timeout=10) as resp:
                if not is_trusted_update_url(resp.geturl()):
                    return ""
                raw_bytes = resp.read(65536)
            parsed = _parse_sha256_text(raw_bytes.decode("utf-8", errors="ignore"), target_asset_name)
            return parsed or ""
        except Exception as exc:
            logger.debug("No se pudo leer asset SHA-256 opcional: %s", exc)
            return ""

    def run(self) -> None:
        try:
            logger.info("Buscando actualizaciones en GitHub...")
            opener = _build_trusted_opener(allow_api_host=True)
            req = urllib.request.Request(
                self.api_url,
                headers=_build_default_headers(etag=self.etag, for_api=True),
            )
            response = opener.open(req, timeout=_CHECK_TIMEOUT_SECONDS)
            with self._lock:
                if self._cancelled or self.isInterruptionRequested():
                    try:
                        response.close()
                    except Exception:
                        pass
                    return
                self._active_response = response

            try:
                new_etag = response.headers.get("ETag")
                if new_etag:
                    self.etag_received.emit(new_etag)
                raw_body = response.read(512 * 1024)
            finally:
                with self._lock:
                    if self._active_response is response:
                        self._active_response = None
                try:
                    response.close()
                except Exception:
                    pass

            if self._cancelled or self.isInterruptionRequested():
                return

            data = json.loads(raw_body.decode("utf-8"))
            if not isinstance(data, dict):
                if self.manual_check:
                    self.check_message.emit("update_check_error", ("Invalid JSON payload",))
                return

            raw_tag = str(data.get("tag_name") or "").strip()
            latest_version = raw_tag.lstrip("vV") if raw_tag else ""

            if latest_version and is_newer_version(latest_version, self.current_version):
                assets = data.get("assets") or []
                if not isinstance(assets, list):
                    assets = []

                selected_asset: Optional[dict] = None
                for asset in assets:
                    if not isinstance(asset, dict):
                        continue
                    asset_name = str(asset.get("name") or "")
                    if not asset_name.lower().endswith(".exe"):
                        continue
                    if selected_asset is None:
                        selected_asset = asset
                    if "powersloth" in asset_name.lower():
                        selected_asset = asset
                        break

                if selected_asset is not None:
                    download_url = str(selected_asset.get("browser_download_url") or "").strip()
                    if not is_trusted_update_url(download_url):
                        if self.manual_check:
                            self.check_message.emit("update_err_unsafe_url", ())
                        return

                    expected_sha256 = _normalize_sha256(selected_asset.get("digest")) or ""
                    if not expected_sha256:
                        expected_sha256 = self._fetch_companion_sha256(
                            opener,
                            assets,
                            str(selected_asset.get("name") or ""),
                        )

                    changelog = str(data.get("body") or "").strip()
                    self.update_found.emit(latest_version, download_url, changelog, expected_sha256)
                    return

            if self.manual_check:
                self.check_message.emit("update_already_latest", ())

        except urllib.error.HTTPError as exc:
            if self._cancelled or self.isInterruptionRequested():
                return
            if exc.code == 304:
                if self.manual_check:
                    self.check_message.emit("update_already_latest", ())
                return
            logger.warning("GitHub API devolvió HTTP %s", exc.code)
            if self.manual_check:
                if exc.code in (403, 429):
                    self.check_message.emit("update_err_rate_limit", ())
                else:
                    self.check_message.emit("update_err_http", (str(exc.code),))
        except Exception as exc:
            if self._cancelled or self.isInterruptionRequested():
                return
            logger.error("Error buscando actualizaciones: %s", exc)
            if self.manual_check:
                self.check_message.emit("update_check_error", (str(exc),))


# ===== GESTOR PRINCIPAL =====

class UpdateManager(QObject):
    """
    Gestiona la comprobación, descarga verificada y aplicación segura de actualizaciones OTA.
    """

    update_available = pyqtSignal(str, str, str)   # version, url, changelog
    check_failed = pyqtSignal(str)                 # mensaje localizado (al día o error)
    check_error_typed = pyqtSignal(str, tuple)     # (i18n_key, args_tuple)
    download_progress = pyqtSignal(int)            # 0..100
    download_finished = pyqtSignal(bool, str)      # (success, path_or_localized_error)

    def __init__(self, parent: Optional[QObject] = None):
        super().__init__(parent)
        self.api_url = f"https://api.github.com/repos/{GITHUB_USER}/{GITHUB_REPO}/releases/latest"
        self._download_worker: Optional[DownloadWorker] = None
        self._check_worker: Optional[CheckWorker] = None
        self._retiring_workers: Set[QThread] = set()
        self._last_etag: Optional[str] = None
        self._expected_sha256_by_url: Dict[str, str] = {}
        self._last_downloaded_sha256: Optional[str] = None
        self._active_on_progress: Optional[Callable[[int], None]] = None
        self._active_on_finished: Optional[Callable[[bool, str], None]] = None

    @staticmethod
    def _resolve_exe_path() -> Path:
        if getattr(sys, "frozen", False):
            return Path(sys.executable).resolve()
        return Path(sys.argv[0]).resolve().parent / "GRK_PowerSloth.exe"

    def _retire_worker(self, worker: QThread) -> None:
        self._retiring_workers.add(worker)
        if not worker.isRunning():
            self._retiring_workers.discard(worker)
            worker.deleteLater()

    def _on_worker_thread_finished(self, worker: QThread) -> None:
        if self._check_worker is worker:
            self._check_worker = None
        if self._download_worker is worker:
            self._download_worker = None
        self._retiring_workers.discard(worker)
        worker.deleteLater()

    # ===== COMPROBACIÓN =====

    def check_for_updates(self, manual_check: bool = False) -> None:
        """Consulta GitHub Releases en segundo plano con soporte ETag."""
        if self._check_worker is not None and self._check_worker.isRunning():
            return

        worker = CheckWorker(
            self.api_url,
            APP_VERSION,
            manual_check,
            etag=self._last_etag,
        )
        worker.etag_received.connect(self._on_etag_received)
        worker.update_found.connect(self._on_update_found)
        worker.check_message.connect(self._on_check_message)
        worker.finished.connect(lambda w=worker: self._on_worker_thread_finished(w))
        self._check_worker = worker
        worker.start()

    def _on_etag_received(self, etag: str) -> None:
        self._last_etag = etag

    def _on_update_found(self, version: str, url: str, changelog: str, expected_sha256: str) -> None:
        if expected_sha256:
            self._expected_sha256_by_url[url] = expected_sha256
        resolved_changelog = changelog if changelog else LocalizationManager.get("update_no_notes")
        self.update_available.emit(version, url, resolved_changelog)

    def _on_check_message(self, i18n_key: str, args: tuple) -> None:
        self.check_error_typed.emit(i18n_key, args)
        self.check_failed.emit(_translate_i18n(i18n_key, args))

    # ===== DESCARGA =====

    def download_update(
        self,
        url: str,
        on_progress: Optional[Callable[[int], None]] = None,
        on_finished: Optional[Callable[[bool, str], None]] = None,
        expected_sha256: Optional[str] = None,
    ) -> bool:
        """Inicia la descarga verificada del nuevo ejecutable en `GRK_PowerSloth.new`."""
        if self._download_worker is not None and self._download_worker.isRunning():
            logger.warning("Ya existe una descarga OTA en curso; ignorando segunda solicitud.")
            return False

        if not is_trusted_update_url(url):
            msg = _translate_i18n("update_err_unsafe_url", ())
            if on_finished is not None:
                on_finished(False, msg)
            self.download_finished.emit(False, msg)
            return False

        current_exe = self._resolve_exe_path()
        target_path = current_exe.with_name("GRK_PowerSloth.new")
        sha256 = _normalize_sha256(expected_sha256) or self._expected_sha256_by_url.get(url)

        self._active_on_progress = on_progress
        self._active_on_finished = on_finished
        self._last_downloaded_sha256 = None

        worker = DownloadWorker(url, target_path, expected_sha256=sha256)
        worker.progress.connect(self._on_download_progress)
        worker.download_finished.connect(
            lambda ok, payload, w=worker: self._on_download_finished(w, ok, payload)
        )
        worker.finished.connect(lambda w=worker: self._on_worker_thread_finished(w))
        self._download_worker = worker
        worker.start()
        return True

    def _on_download_progress(self, percent: int) -> None:
        cb = self._active_on_progress
        if cb is not None:
            cb(percent)
        self.download_progress.emit(percent)

    def _on_download_finished(self, worker: DownloadWorker, success: bool, payload: str) -> None:
        if worker is not self._download_worker:
            return

        if success:
            self._last_downloaded_sha256 = worker.computed_sha256
            message = payload
        elif payload == "cancelled":
            message = "cancelled"
        elif worker.error_i18n is not None:
            key, args = worker.error_i18n
            message = _translate_i18n(key, args)
        else:
            message = payload

        cb = self._active_on_finished
        self._active_on_progress = None
        self._active_on_finished = None

        if cb is not None:
            cb(success, message)
        self.download_finished.emit(success, message)

    def cancel_download(self) -> None:
        """Cancela la descarga activa de forma no bloqueante y retira el QThread con seguridad."""
        worker = self._download_worker
        if worker is None:
            return

        self._download_worker = None
        self._active_on_progress = None
        self._active_on_finished = None

        try:
            worker.progress.disconnect()
        except (TypeError, RuntimeError):
            pass
        try:
            worker.download_finished.disconnect()
        except (TypeError, RuntimeError):
            pass

        worker.cancel()
        self._retire_worker(worker)

    def shutdown(self) -> None:
        """Detiene limpiamente todos los workers OTA antes de salir de la aplicación."""
        if self._check_worker is not None:
            cw = self._check_worker
            self._check_worker = None
            cw.cancel()
            self._retire_worker(cw)

        if self._download_worker is not None:
            self.cancel_download()

        for worker in list(self._retiring_workers):
            if worker.isRunning():
                if hasattr(worker, "cancel"):
                    worker.cancel()
                worker.wait(1500)
            if not worker.isRunning():
                self._retiring_workers.discard(worker)
                worker.deleteLater()

    # ===== APLICACIÓN BLINDADA =====

    def apply_update(self) -> bool:
        """Verifica integridad final, genera `update_runner.bat` seguro y lo lanza sin `shell=True`.

        Devuelve `True` si el script fue lanzado y el llamador debe solicitar
        el cierre limpio (`QApplication.quit()`), en lugar de llamar a `sys.exit(0)`.
        """
        exe_path = self._resolve_exe_path()
        dir_path = exe_path.parent
        new_file = dir_path / "GRK_PowerSloth.new"
        old_file = dir_path / "GRK_PowerSloth.old"

        if not new_file.exists():
            logger.warning("apply_update abortado: no existe %s", new_file)
            return False

        if not is_valid_pe_executable(new_file):
            logger.error("apply_update abortado: %s no supera validación PE.", new_file)
            try:
                new_file.unlink(missing_ok=True)
            except OSError:
                pass
            return False

        if self._last_downloaded_sha256:
            actual = _compute_file_sha256(new_file)
            if actual != self._last_downloaded_sha256:
                logger.error("apply_update abortado: SHA-256 alterado en disco.")
                return False

        def _esc_bat(path_obj: Path) -> str:
            return str(path_obj).replace("%", "%%")

        esc_exe = _esc_bat(exe_path)
        esc_old = _esc_bat(old_file)
        esc_new = _esc_bat(new_file)

        # Script blindado: UTF-8 (chcp 65001), sin delayed expansion (protege '!'),
        # hasta 20 reintentos con ping (funciona en --noconsole sin stdin),
        # move /Y (sin prompt interactivo) y rollback relanzando el .exe original.
        bat_script = (
            "@echo off\r\n"
            "chcp 65001 > NUL\r\n"
            "setlocal DisableDelayedExpansion\r\n"
            'cd /d "%~dp0"\r\n'
            f'set "EXE_PATH={esc_exe}"\r\n'
            f'set "OLD_PATH={esc_old}"\r\n'
            f'set "NEW_PATH={esc_new}"\r\n'
            "set /a RETRIES=0\r\n"
            "\r\n"
            ":wait_loop\r\n"
            'del /f /q "%OLD_PATH%" > NUL 2>&1\r\n'
            'move /Y "%EXE_PATH%" "%OLD_PATH%" > NUL 2>&1\r\n'
            "if not errorlevel 1 goto :swap_new\r\n"
            "set /a RETRIES+=1\r\n"
            "if %RETRIES% GEQ 20 goto :abort_relaunch\r\n"
            "ping -n 2 127.0.0.1 > NUL\r\n"
            "goto :wait_loop\r\n"
            "\r\n"
            ":swap_new\r\n"
            'move /Y "%NEW_PATH%" "%EXE_PATH%" > NUL 2>&1\r\n'
            "if errorlevel 1 goto :rollback\r\n"
            'set "_MEIPASS="\r\n'
            'set "_MEIPASS2="\r\n'
            'start "" "%EXE_PATH%"\r\n'
            'del /f /q "%~f0" > NUL 2>&1\r\n'
            "exit /b 0\r\n"
            "\r\n"
            ":rollback\r\n"
            'move /Y "%OLD_PATH%" "%EXE_PATH%" > NUL 2>&1\r\n'
            ":abort_relaunch\r\n"
            'set "_MEIPASS="\r\n'
            'set "_MEIPASS2="\r\n'
            'if exist "%EXE_PATH%" start "" "%EXE_PATH%"\r\n'
            'del /f /q "%~f0" > NUL 2>&1\r\n'
            "exit /b 1\r\n"
        )

        bat_path = dir_path / "update_runner.bat"
        try:
            with open(bat_path, "w", encoding="utf-8", newline="") as fh:
                fh.write(bat_script)
                fh.flush()
                os.fsync(fh.fileno())
        except OSError as exc:
            logger.error("No se pudo escribir %s: %s", bat_path, exc)
            return False

        clean_env = os.environ.copy()
        clean_env.pop("_MEIPASS", None)
        clean_env.pop("_MEIPASS2", None)

        creationflags = 0
        if sys.platform == "win32":
            creationflags = (
                getattr(subprocess, "CREATE_NO_WINDOW", 0x08000000)
                | getattr(subprocess, "DETACHED_PROCESS", 0x00000008)
            )

        try:
            # Ejecutar con cwd=dir_path y nombre ASCII simple: inmune a espacios, &, !, ^, % y tildes
            subprocess.Popen(
                ["cmd.exe", "/d", "/c", bat_path.name],
                cwd=str(dir_path),
                env=clean_env,
                creationflags=creationflags,
                close_fds=True,
            )
            return True
        except OSError as exc:
            logger.error("No se pudo lanzar %s: %s", bat_path, exc)
            return False

    @staticmethod
    def cleanup_old_updates() -> None:
        """Borra archivos residuales de actualizaciones previas únicamente en builds congelados."""
        if not getattr(sys, "frozen", False):
            return
        exe_path = Path(sys.executable).resolve()
        for residual in ("GRK_PowerSloth.old", "GRK_PowerSloth.new", "update_runner.bat"):
            target = exe_path.with_name(residual)
            try:
                if target.exists():
                    target.unlink()
            except OSError as exc:
                logger.debug("No se pudo limpiar residual OTA %s: %s", target, exc)
