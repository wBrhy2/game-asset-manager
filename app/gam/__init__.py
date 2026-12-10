"""GAM - Game Asset Manager. See docs/PLAN.md."""

from pathlib import Path
from runpy import run_path

_ANCHOR = Path(__file__).resolve().parents[2] / "__version__.py"
__version__ = run_path(str(_ANCHOR))["__version__"]
