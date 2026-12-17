# Copyright 2026 Naotsun. Licensed under the MIT License.

"""Shared pytest bootstrap: makes the plugin scripts importable by the tests."""

from __future__ import annotations

import sys
from pathlib import Path

_SCRIPTS_DIR = Path(__file__).resolve().parent.parent / "src" / "uaip" / "scripts"

if str(_SCRIPTS_DIR) not in sys.path:
    sys.path.insert(0, str(_SCRIPTS_DIR))
