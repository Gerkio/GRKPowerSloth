# -*- coding: utf-8 -*-
"""
Gate de coherencia de release, metadatos, empaquetado y referencias documentales (v7.0.0).
"""

from __future__ import annotations

import ast
import re
import unittest
from pathlib import Path

from tests._helpers import REPO_ROOT

from models.version import APP_NAME, APP_RELEASE_DATE, APP_VERSION


class TestReleaseMetadataAndSpec(unittest.TestCase):
    """Verifica sincronía de versión 7.0.0, dependencias, spec, QSS objectNames y docs."""

    def test_version_synchronization_across_repo(self):
        self.assertEqual(APP_NAME, "GRK PowerSloth")
        self.assertEqual(APP_VERSION, "7.0.0")
        self.assertRegex(APP_RELEASE_DATE, r"^\d{4}-\d{2}-\d{2}$")

        # main.py importa APP_VERSION desde models.version (fuente única de verdad)
        main_src = (REPO_ROOT / "main.py").read_text(encoding="utf-8")
        self.assertIn("APP_VERSION", main_src)
        self.assertNotIn('"6.3.0"', main_src)

        # managers/update_manager.py usa APP_VERSION
        from managers.update_manager import CURRENT_VERSION
        self.assertEqual(CURRENT_VERSION, APP_VERSION)

        # CHANGELOG.md primera entrada de versión
        changelog = (REPO_ROOT / "CHANGELOG.md").read_text(encoding="utf-8")
        m_cl = re.search(r"^## \[(\d+\.\d+\.\d+)\]", changelog, re.MULTILINE)
        self.assertIsNotNone(m_cl)
        self.assertEqual(m_cl.group(1), APP_VERSION)

        # README.md menciona v7.0.0
        readme = (REPO_ROOT / "README.md").read_text(encoding="utf-8")
        self.assertIn(f"v{APP_VERSION}", readme)

        # GRK_PowerSloth.spec lee APP_VERSION desde models/version.py
        spec = (REPO_ROOT / "GRK_PowerSloth.spec").read_text(encoding="utf-8")
        self.assertIn("models/version.py", spec.replace("\\", "/"))
        self.assertIn("upx=False", spec)
        self.assertIn("uac_admin=True", spec)
        self.assertIn("PerMonitorV2", spec)
        # No debe incluir carpetas .py en datas
        self.assertNotIn("('managers', 'managers')", spec)
        self.assertNotIn('("managers", "managers")', spec)
        self.assertNotIn("('ui', 'ui')", spec)
        self.assertNotIn('("ui", "ui")', spec)
        self.assertTrue(
            "('app_icon.ico', '.')" in spec or '("app_icon.ico", ".")' in spec,
            "GRK_PowerSloth.spec debe incluir app_icon.ico en datas",
        )

    def test_watchdog_completely_removed(self):
        self.assertFalse((REPO_ROOT / "services" / "watchdog.py").exists())
        prod_files = [
            p for p in REPO_ROOT.rglob("*.py")
            if not any(part in {".venv", ".git", "__pycache__", "build", "dist", "tests"} for part in p.parts)
        ]
        for pf in prod_files:
            src = pf.read_text(encoding="utf-8")
            # Permitir comentario/migración en settings_manager sobre watchdog_enabled legacy
            rel = str(pf.relative_to(REPO_ROOT)).replace("\\", "/")
            if rel == "services/settings_manager.py":
                continue
            self.assertNotRegex(
                src,
                r"\bwatchdog\b",
                f"Referencia residual a watchdog encontrada en {rel}",
            )

    def test_requirements_minimal_runtime_dependencies(self):
        req_lines = [
            line.strip()
            for line in (REPO_ROOT / "requirements.txt").read_text(encoding="utf-8").splitlines()
            if line.strip() and not line.strip().startswith("#")
        ]
        pkg_names = sorted(re.split(r"[<>=!~]", line)[0].strip().lower() for line in req_lines)
        self.assertEqual(pkg_names, ["psutil", "pyqt6"])

    def test_no_orphan_object_names_in_ui_without_qss_rule(self):
        qss_src = (REPO_ROOT / "managers" / "theme_manager.py").read_text(encoding="utf-8")
        orphans = []
        for ui_file in sorted((REPO_ROOT / "ui").glob("*.py")):
            src = ui_file.read_text(encoding="utf-8")
            for idx, line in enumerate(src.splitlines(), 1):
                m = re.search(r'setObjectName\(["\']([^"\']+)["\']\)', line)
                if m:
                    obj_name = m.group(1)
                    if f"#{obj_name}" not in qss_src:
                        orphans.append(f"{ui_file.name}:{idx} -> #{obj_name}")
        self.assertEqual(orphans, [], f"objectNames sin regla QSS en ThemeManager: {orphans}")

    def test_agent_doc_no_stale_references(self):
        doc_path = REPO_ROOT / ".claude" / "agents" / "powersloth-dev.md"
        self.assertTrue(doc_path.exists())
        doc = doc_path.read_text(encoding="utf-8")
        self.assertNotIn("notification_manager.py", doc)
        self.assertNotIn("upx=True", doc)
        # watchdog.py solo puede aparecer como prohibición explícita ("No reintroducir"), no como módulo activo
        self.assertNotIn("[watchdog.py]", doc)


if __name__ == "__main__":
    unittest.main()
