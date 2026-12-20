from __future__ import annotations

import json
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any

ROOT = Path(__file__).resolve().parent.parent
CONFIG_PATH = ROOT / "config.json"


@dataclass
class WindowsTarget:
    host: str = "192.168.1.2"
    user: str = "atom"
    identity_file: Path = field(default_factory=lambda: Path("~/.ssh/id_ed25519").expanduser())


@dataclass
class Settings:
    host: str
    port: int
    windows: WindowsTarget = field(default_factory=WindowsTarget)


def _parse_windows(raw: dict[str, Any] | None) -> WindowsTarget:
    data = raw or {}
    identity = str(data.get("identity_file") or "~/.ssh/id_ed25519")
    return WindowsTarget(
        host=str(data.get("host") or "192.168.1.2"),
        user=str(data.get("user") or "atom"),
        identity_file=Path(identity).expanduser(),
    )


def load_raw() -> dict[str, Any]:
    return json.loads(CONFIG_PATH.read_text(encoding="utf-8"))


def load_settings() -> Settings:
    raw = load_raw()
    return Settings(
        host=str(raw.get("host", "0.0.0.0")),
        port=int(raw.get("port", 12007)),
        windows=_parse_windows(raw.get("windows") if isinstance(raw.get("windows"), dict) else None),
    )


settings = load_settings()
