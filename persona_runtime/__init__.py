"""Persona-centric companion runtime and Windows workbench."""
from pathlib import Path as _Path

__version__ = "0.7.0.dev1"

# Look up listed legacy names only after the real modules. No global import hook.
_legacy_path = str(_Path(__file__).with_name("_compat"))
if _legacy_path not in __path__:
    __path__.append(_legacy_path)
del _Path, _legacy_path
