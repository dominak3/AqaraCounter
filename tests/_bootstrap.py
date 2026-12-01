"""Register bare namespace packages so tests run without Home Assistant."""

from __future__ import annotations

from pathlib import Path
import sys
import types

_ROOT = Path(__file__).resolve().parent.parent
_PACKAGE = "custom_components.aqara_fp2_counter"
_PACKAGE_DIR = _ROOT / "custom_components" / "aqara_fp2_counter"

if str(_ROOT) not in sys.path:
    sys.path.insert(0, str(_ROOT))

for _name, _path in (
    ("custom_components", _PACKAGE_DIR.parent),
    (_PACKAGE, _PACKAGE_DIR),
):
    if _name not in sys.modules:
        _pkg = types.ModuleType(_name)
        _pkg.__path__ = [str(_path)]  # type: ignore[attr-defined]
        sys.modules[_name] = _pkg
