"""Compatibility import. Use persona_runtime.channels.qq.qq_recall_notice in new code."""
from importlib import import_module
import sys

sys.modules[__name__] = import_module("persona_runtime.channels.qq.qq_recall_notice")
