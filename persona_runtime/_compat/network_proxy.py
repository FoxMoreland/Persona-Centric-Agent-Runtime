"""Compatibility import. Use persona_runtime.providers.network_proxy in new code."""
from importlib import import_module
import sys

sys.modules[__name__] = import_module("persona_runtime.providers.network_proxy")
