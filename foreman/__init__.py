"""Foreman: verified, escalating coding-agent runs in isolated git worktrees."""

from pathlib import Path

__version__ = "0.1.0"

# Directory that contains the ``foreman`` package; used for the ``{foreman}``
# placeholder and as PYTHONPATH for the guard hook.
PACKAGE_ROOT = Path(__file__).resolve().parent.parent
