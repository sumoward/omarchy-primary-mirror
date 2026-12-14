"""Static validation tests for Omarchy Quattro marketplace standards and Qt 6.12 safety."""

from __future__ import annotations

import ast
import json
from pathlib import Path
import re
import unittest

REPO_ROOT = Path(__file__).resolve().parent.parent


class ManifestAndQmlValidationTests(unittest.TestCase):
    def test_manifest_schema(self) -> None:
        manifest_path = REPO_ROOT / "manifest.json"
        self.assertTrue(manifest_path.exists(), "manifest.json must exist")
        data = json.loads(manifest_path.read_text(encoding="utf-8"))

        self.assertEqual(data.get("schemaVersion"), 1)
        self.assertEqual(data.get("id"), "sumoward.primary-mirror")
        self.assertRegex(data["id"], r"^sumoward\.[a-z0-9-]+$")
        self.assertTrue(data.get("name"))
        self.assertEqual(data.get("version"), "1.0.0")
        self.assertEqual(data.get("author"), "sumoward")
        self.assertTrue(data.get("description"))
        self.assertIn("bar-widget", data.get("kinds", []))

        entry_points = data.get("entryPoints", {})
        bar_widget_file = entry_points.get("barWidget")
        self.assertEqual(bar_widget_file, "PrimaryMirror.qml")
        self.assertTrue((REPO_ROOT / bar_widget_file).exists())

        bw = data.get("barWidget", {})
        for key in ("displayName", "category", "allowMultiple", "defaultSection"):
            self.assertIn(key, bw)

    def test_qml_qt612_qualified_commons_and_no_unqualified_color(self) -> None:
        qml_path = REPO_ROOT / "PrimaryMirror.qml"
        content = qml_path.read_text(encoding="utf-8")

        self.assertIn("import qs.Commons as Commons", content)
        self.assertIn("Commons.Color.", content)
        self.assertIn("Commons.Style.", content)

        # Ensure no unqualified Color. anywhere (Qt 6.12 shadowing hazard)
        unqualified = re.findall(r"(?<![A-Za-z0-9_.])Color\.", content)
        self.assertEqual(
            unqualified,
            [],
            f"Found unqualified Color. references in PrimaryMirror.qml: {unqualified}",
        )

        # Basic brace balance check
        self.assertEqual(content.count("{"), content.count("}"))

        # No shell invocation inside QML
        self.assertNotIn("sh -c", content)
        self.assertNotIn("/bin/sh", content)

    def test_python_security_baseline(self) -> None:
        script = (REPO_ROOT / "omarchy-primary-mirror").read_text(encoding="utf-8")
        tree = ast.parse(script)

        for node in ast.walk(tree):
            if isinstance(node, ast.Call):
                for kw in node.keywords:
                    if kw.arg == "shell":
                        self.assertFalse(
                            isinstance(kw.value, ast.Constant) and kw.value.value is True,
                            "shell=True is forbidden",
                        )
                if isinstance(node.func, ast.Name):
                    self.assertNotIn(node.func.id, {"eval", "exec"})
                if isinstance(node.func, ast.Attribute):
                    self.assertNotEqual(node.func.attr, "system")

    def test_deliverables_present(self) -> None:
        license_text = (REPO_ROOT / "LICENSE").read_text(encoding="utf-8")
        self.assertIn("MIT License", license_text)
        self.assertIn("2026", license_text)
        self.assertIn("Brian Ward", license_text)

        readme = (REPO_ROOT / "README.md").read_text(encoding="utf-8")
        self.assertIn("![Preview](preview.png)", readme)
        self.assertIn("omarchy plugin add https://github.com/sumoward/omarchy-primary-mirror", readme)
        self.assertIn("omarchy plugin remove sumoward.primary-mirror", readme)

        preview = REPO_ROOT / "preview.png"
        self.assertTrue(preview.exists())
        raw = preview.read_bytes()
        self.assertTrue(raw.startswith(b"\x89PNG\r\n\x1a\n"), "preview.png must be a valid PNG")
        self.assertLess(len(raw), 2 * 1024 * 1024, "preview.png must be < 2 MB")


if __name__ == "__main__":
    unittest.main()
