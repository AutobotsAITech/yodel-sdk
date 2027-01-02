"""Allow direct module runs to use the SDK from this checkout."""

import sys
from pathlib import Path

_sdk_path = str(Path(__file__).resolve().parents[2] / "python")
if _sdk_path not in sys.path:
    sys.path.insert(0, _sdk_path)
