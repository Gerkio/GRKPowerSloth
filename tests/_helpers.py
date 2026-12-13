# -*- coding: utf-8 -*-
"""
Utilidades compartidas de aislamiento y entorno Qt para la suite de pruebas.
Garantiza 0 contaminación de `%USERPROFILE%\\.grk_powersloth`.
"""

from __future__ import annotations

import os
import sys
import tempfile
from contextlib import contextmanager
from pathlib import Path
from typing import Dict, Iterator, Tuple
from unittest.mock import patch

REPO_ROOT = Path(__file__).resolve().parent.parent
if str(REPO_ROOT) not in sys.path:
    sys.path.insert(0, str(REPO_ROOT))


def snapshot_real_user_data_dir() -> Dict[str, Tuple[int, int]]:
    """Toma una instantánea (size, mtime_ns) de ~/.grk_powersloth sin modificarlo."""
    real_dir = Path.home() / ".grk_powersloth"
    if not real_dir.exists():
        return {}
    snap: Dict[str, Tuple[int, int]] = {}
    for item in real_dir.rglob("*"):
        if item.is_file():
            try:
                st = item.stat()
                snap[str(item.relative_to(real_dir))] = (st.st_size, st.st_mtime_ns)
            except OSError:
                pass
    return snap


@contextmanager
def isolated_data_dir() -> Iterator[Path]:
    """Aísla SettingsManager y ScheduleManager en un directorio temporal limpio."""
    before = snapshot_real_user_data_dir()
    with tempfile.TemporaryDirectory(prefix="powersloth_qa_") as tmp:
        tmp_path = Path(tmp)
        with patch("services.settings_manager.get_data_dir", return_value=tmp_path), \
             patch("services.schedule_manager.get_data_dir", return_value=tmp_path):
            yield tmp_path
    after = snapshot_real_user_data_dir()
    if before != after:
        raise AssertionError(
            f"Contaminación detectada en ~/.grk_powersloth!\nAntes: {before}\nDespués: {after}"
        )


def get_qapp():
    """Devuelve la instancia única de QApplication para tests de UI/Qt."""
    from PyQt6.QtWidgets import QApplication
    from models.version import APP_NAME, APP_VERSION

    app = QApplication.instance()
    if app is None:
        app = QApplication([])
        app.setApplicationName(APP_NAME)
        app.setApplicationVersion(APP_VERSION)
        app.setOrganizationName("Gerkio")
    return app
