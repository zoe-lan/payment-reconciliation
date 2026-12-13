"""Bridge between the rule engine (engine/recon) and the web application.

The engine's result workbook is the contract: the web app reads the same file a person opens in Excel,
so every figure on screen is the figure in the file.
"""

import sys

from app.config import ENGINE_DIR

# The engine is its own folder (kept identical to v0.5); make its package importable
if str(ENGINE_DIR) not in sys.path:
    sys.path.append(str(ENGINE_DIR))

from recon import statuses as engine_statuses  # noqa: E402

__all__ = ["engine_statuses"]
