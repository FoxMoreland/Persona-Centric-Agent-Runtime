"""Single source of truth for runtime storage locations."""

from dataclasses import dataclass
import os
from pathlib import Path

class _ConfiguredHome:
    """Compatibility for historical tools; never an implicit storage location."""
    def _path(self):return RuntimePaths.from_environment().home
    def __truediv__(self,part):return self._path()/part
    def __fspath__(self):return str(self._path())
    def __str__(self):return str(self._path())
    def __getattr__(self,name):return getattr(self._path(),name)

DEFAULT_HOME = _ConfiguredHome()


@dataclass(frozen=True)
class RuntimePaths:
    home: Path

    def __post_init__(self) -> None:
        if not self.home.is_absolute():
            raise ValueError("PERSONA_RUNTIME_HOME must be an absolute path")

    @classmethod
    def from_environment(cls,explicit=None) -> "RuntimePaths":
        from .installation import resolve_home
        return cls(resolve_home(explicit))

    def directories(self) -> dict[str, Path]:
        return {
            "home": self.home,
            "config": self.home / "config",
            "database": self.home / "data" / "database",
            "personas": self.home / "data" / "personas",
            "events": self.home / "data" / "events",
            "memory": self.home / "data" / "memory",
            "knowledge": self.home / "data" / "knowledge",
            "logs": self.home / "logs",
            "backups": self.home / "backups",
            "exports": self.home / "exports",
            "downloads": self.home / "downloads",
            "models": self.home / "models",
            "uv_cache": self.home / "cache" / "uv",
            "pip_cache": self.home / "cache" / "pip",
            "pycache": self.home / "cache" / "pycache",
            "temp": self.home / "tmp",
            "venv": self.home / ".venv",
            "runtime": self.home / "runtime",
            "components": self.home / "components",
        }

    def require_fresh_epoch(self) -> None:
        """Reject previous instance state before creating or touching runtime files."""
        from contextlib import closing
        import json
        import sqlite3
        from .models import RuntimeErrorBase
        from .storage import SCHEMA_VERSION

        if any((self.home / path).exists() for path in (
                "private/ordinary-reply/registration.json","private/ordinary-reply/retired.json",
                "runtime/en5-experience.json")):
            raise RuntimeErrorBase("pcar_legacy_private_assembly_incompatible")
        config = self.home / "config/workbench.json"
        if config.exists():
            value = json.loads(config.read_text(encoding="utf-8"))
            if value.get("version") != 4:
                raise RuntimeErrorBase("pcar_legacy_configuration_incompatible")
        database = self.home / "data/database/runtime.sqlite3"
        if database.exists():
            with closing(sqlite3.connect(database.as_uri() + "?mode=ro", uri=True)) as db:
                version = db.execute("PRAGMA user_version").fetchone()[0]
                has_objects = db.execute("SELECT 1 FROM sqlite_master LIMIT 1").fetchone()
            from .community import enabled as community_enabled
            if community_enabled() and version != SCHEMA_VERSION and (version != 0 or has_objects):
                raise RuntimeErrorBase('社区版新版需要全新数据目录。旧数据库不兼容，也不支持迁移。')
            if version == 37 and SCHEMA_VERSION == 38:
                raise RuntimeErrorBase('当前是 0.6.0 结构 37 实例，请先停写并使用 knowledge_filing_admin upgrade 升级。')
            if version in (39,40) and SCHEMA_VERSION == 41:
                raise RuntimeErrorBase('请先停写并使用 chat_record_admin upgrade 迁入独立聊天记录库。')
            if version == -40:
                raise RuntimeErrorBase('聊天记录库升级尚未结束，请使用 chat_record_admin upgrade 恢复进度并迁入独立聊天记录库。')
            if version != SCHEMA_VERSION and (version != 0 or has_objects):
                raise RuntimeErrorBase("pcar_legacy_database_incompatible")

    def initialize(self) -> None:
        self.require_fresh_epoch()
        # Never silently fall back to the system drive.
        if not Path(self.home.anchor).exists():
            raise OSError(f"Storage drive is unavailable: {self.home.anchor}")
        for name, directory in self.directories().items():
            if name != "venv":
                directory.mkdir(parents=True, exist_ok=True)
