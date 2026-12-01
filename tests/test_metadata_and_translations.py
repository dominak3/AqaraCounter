"""Validate manifest.json, hacs.json, icons.json, translations, and Python syntax."""

from __future__ import annotations

import ast
import json
from pathlib import Path
import re
import unittest

ROOT = Path(__file__).resolve().parents[1]
COMPONENT = ROOT / "custom_components" / "aqara_fp2_counter"

PLACEHOLDER_RE = re.compile(r"\{[a-zA-Z0-9_]+\}")


def _flatten(obj: dict, prefix: str = "") -> dict[str, str]:
    out: dict[str, str] = {}
    for key, val in obj.items():
        path = f"{prefix}.{key}" if prefix else key
        if isinstance(val, dict):
            out.update(_flatten(val, path))
        else:
            out[path] = str(val)
    return out


class TestMetadataAndTranslations(unittest.TestCase):
    def test_all_python_files_parse_cleanly(self) -> None:
        py_files = sorted(COMPONENT.rglob("*.py"))
        self.assertGreaterEqual(len(py_files), 10)
        for path in py_files:
            source = path.read_text(encoding="utf-8")
            ast.parse(source, filename=str(path))

    def test_manifest_is_hassfest_compliant(self) -> None:
        manifest = json.loads((COMPONENT / "manifest.json").read_text(encoding="utf-8"))
        keys = list(manifest.keys())
        self.assertEqual(keys[:2], ["domain", "name"])
        self.assertEqual(keys[2:], sorted(keys[2:]), "manifest keys must be sorted after domain/name")
        self.assertEqual(manifest["domain"], "aqara_fp2_counter")
        self.assertTrue(manifest["config_flow"])
        self.assertEqual(manifest["iot_class"], "cloud_push")

    def test_hacs_and_icons_json_valid(self) -> None:
        hacs = json.loads((ROOT / "hacs.json").read_text(encoding="utf-8"))
        self.assertIn("name", hacs)
        icons = json.loads((COMPONENT / "icons.json").read_text(encoding="utf-8"))
        self.assertIn("people_count", icons["entity"]["sensor"])
        self.assertIn("live_tracking", icons["entity"]["switch"])

    def test_strings_en_and_cs_translations_match(self) -> None:
        strings = _flatten(
            json.loads((COMPONENT / "strings.json").read_text(encoding="utf-8"))
        )
        en = _flatten(
            json.loads(
                (COMPONENT / "translations" / "en.json").read_text(encoding="utf-8")
            )
        )
        cs = _flatten(
            json.loads(
                (COMPONENT / "translations" / "cs.json").read_text(encoding="utf-8")
            )
        )
        self.assertEqual(set(strings.keys()), set(en.keys()))
        self.assertEqual(set(strings.keys()), set(cs.keys()))
        for key, base_val in strings.items():
            self.assertTrue(base_val.strip(), f"Empty string for {key}")
            self.assertTrue(cs[key].strip(), f"Empty Czech translation for {key}")
            self.assertEqual(
                set(PLACEHOLDER_RE.findall(base_val)),
                set(PLACEHOLDER_RE.findall(cs[key])),
                f"Placeholder mismatch in cs.json for {key}",
            )


if __name__ == "__main__":
    unittest.main()
