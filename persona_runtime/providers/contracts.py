"""Shared response, client and failure contracts for all completion providers."""

from typing import Protocol

from persona_runtime.foundation.models import RuntimeErrorBase


class ModelError(RuntimeErrorBase):
    def __init__(self, code, *, usage=None, diagnostics=None):
        super().__init__(code)
        self.usage = usage
        self.diagnostics = diagnostics


class ModelCompletion(tuple):
    """Two-value unpacking stays compatible with existing clients and tasks."""

    def __new__(cls, text, usage, diagnostics, *, native=None):
        result = super().__new__(cls, (text, usage))
        result.diagnostics = diagnostics
        result.native = native
        return result


class ModelClient(Protocol):
    async def complete(
        self, model: dict, messages: list[dict]
    ) -> tuple[str, dict | None]: ...
