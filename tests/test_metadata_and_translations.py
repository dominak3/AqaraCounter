"""Validate manifest.json, hacs.json, icons.json, translations, and Python syntax."""

from __future__ import annotations

import ast
import json
from pathlib import Path
import re
import struct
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

    def test_brand_png_icons_match_ha_dimensions(self) -> None:
        brand = COMPONENT / "brand"
        expected = {
            "icon.png": (256, 256),
            "icon@2x.png": (512, 512),
            "dark_icon.png": (256, 256),
            "dark_icon@2x.png": (512, 512),
        }
        for filename, dims in expected.items():
            raw = (brand / filename).read_bytes()
            self.assertEqual(raw[:8], b"\x89PNG\r\n\x1a\n", f"{filename} is not PNG")
            width, height = struct.unpack(">II", raw[16:24])
            self.assertEqual((width, height), dims, f"{filename} dimensions mismatch")

    def test_all_ha_event_and_timer_callbacks_run_on_event_loop(self) -> None:
        """Every sync callback passed to HA listeners/timers must be @callback-decorated."""
        watched_calls = {
            "async_listen": 1,
            "async_listen_once": 1,
            "async_track_state_change_event": 2,
            "async_call_later": 2,
            "async_track_time_change": 1,
            "async_track_time_interval": 1,
            "async_dispatcher_connect": 2,
        }
        callback_decorators = {"callback", "hass_callback"}

        for path in sorted(COMPONENT.rglob("*.py")):
            tree = ast.parse(path.read_text(encoding="utf-8"), filename=str(path))
            func_nodes: dict[str, ast.FunctionDef | ast.AsyncFunctionDef] = {}
            for node in ast.walk(tree):
                if isinstance(node, (ast.FunctionDef, ast.AsyncFunctionDef)):
                    func_nodes[node.name] = node

            for node in ast.walk(tree):
                if not isinstance(node, ast.Call):
                    continue
                func_name = (
                    node.func.attr
                    if isinstance(node.func, ast.Attribute)
                    else node.func.id
                    if isinstance(node.func, ast.Name)
                    else None
                )
                if func_name not in watched_calls:
                    continue
                arg_idx = watched_calls[func_name]
                if len(node.args) <= arg_idx:
                    continue
                target = node.args[arg_idx]
                cb_name = (
                    target.attr
                    if isinstance(target, ast.Attribute)
                    else target.id
                    if isinstance(target, ast.Name)
                    else None
                )
                self.assertIsNotNone(
                    cb_name, f"{path.name}: unexpected callback expr in {func_name}()"
                )
                cb_node = func_nodes.get(cb_name)
                self.assertIsNotNone(
                    cb_node, f"{path.name}: could not resolve callback {cb_name} in {func_name}()"
                )
                if isinstance(cb_node, ast.AsyncFunctionDef):
                    continue
                dec_names = {
                    (d.attr if isinstance(d, ast.Attribute) else d.id)
                    for d in cb_node.decorator_list
                    if isinstance(d, (ast.Name, ast.Attribute))
                }
                self.assertTrue(
                    dec_names & callback_decorators,
                    f"{path.name}: callback '{cb_name}' passed to {func_name}() must have @callback",
                )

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
