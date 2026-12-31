"""Compatibility import. Use persona_runtime.memory.memory_specialist_admin in new code."""
from importlib import import_module
import sys

if __name__ == "__main__":
    from runpy import run_module

    run_module("persona_runtime.memory.memory_specialist_admin", run_name="__main__", alter_sys=True)
else:
    sys.modules[__name__] = import_module("persona_runtime.memory.memory_specialist_admin")
