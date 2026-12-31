"""Compatibility import. Use persona_runtime.channels.qq.qq_native_reply in new code."""
from importlib import import_module
import sys

sys.modules[__name__] = import_module("persona_runtime.channels.qq.qq_native_reply")
