from __future__ import annotations

import asyncio
import re
import subprocess
import time
from pathlib import Path
from typing import Any

from app.config import WindowsTarget, load_settings

CACHE_TTL_SEC = 3.0
PING_TIMEOUT_SEC = 2.0
SSH_TIMEOUT_SEC = 4.0
CONNECT_TIMEOUT_SEC = 3

_RTT_RE = re.compile(r"time[=<]([\d.]+)\s*ms", re.IGNORECASE)
_KV_RE = re.compile(r"^(LOGONUI|EXPLORER|USER|HOST)=(.*)$")

_PS_PROBE = (
    "Write-Output ('LOGONUI=' + [int][bool](Get-Process -Name LogonUI -ErrorAction SilentlyContinue)); "
    "Write-Output ('EXPLORER=' + [int][bool](Get-Process -Name explorer -ErrorAction SilentlyContinue)); "
    "Write-Output ('USER=' + $env:USERNAME); "
    "Write-Output ('HOST=' + $env:COMPUTERNAME)"
)

_lock = asyncio.Lock()
_cache: dict[str, Any] | None = None
_cache_at = 0.0


def _empty(host: str, *, online: bool = False, detail: str = "") -> dict[str, Any]:
    return {
        "host": host,
        "online": online,
        "state": "offline" if not online else "unknown",
        "hostname": None,
        "user": None,
        "rtt_ms": None,
        "ssh_ok": False,
        "detail": detail,
        "ts": time.time(),
    }


def _ping(host: str) -> tuple[bool, float | None]:
    try:
        proc = subprocess.run(
            ["ping", "-c", "1", "-W", "1", host],
            capture_output=True,
            timeout=PING_TIMEOUT_SEC,
            check=False,
            text=True,
        )
    except (FileNotFoundError, subprocess.TimeoutExpired, OSError):
        return False, None
    if proc.returncode != 0:
        return False, None
    match = _RTT_RE.search(proc.stdout or "")
    rtt = None
    if match:
        try:
            rtt = round(float(match.group(1)), 2)
        except ValueError:
            rtt = None
    return True, rtt


def _parse_probe(stdout: str) -> dict[str, Any]:
    found: dict[str, str] = {}
    for raw in (stdout or "").splitlines():
        line = raw.strip()
        match = _KV_RE.match(line)
        if not match:
            continue
        found[match.group(1)] = match.group(2).strip()
    logonui = found.get("LOGONUI")
    explorer = found.get("EXPLORER")
    state = "unknown"
    if logonui == "1":
        state = "locked"
    elif explorer == "1":
        state = "in_use"
    elif logonui == "0" and explorer == "0":
        state = "locked"
    return {
        "state": state,
        "user": found.get("USER") or None,
        "hostname": found.get("HOST") or None,
        "parsed": bool(found),
    }


def _ssh_probe(target: WindowsTarget) -> dict[str, Any] | None:
    identity = Path(target.identity_file).expanduser()
    cmd = [
        "ssh",
        "-o",
        "BatchMode=yes",
        "-o",
        f"ConnectTimeout={CONNECT_TIMEOUT_SEC}",
        "-o",
        "StrictHostKeyChecking=accept-new",
        "-o",
        "IdentitiesOnly=yes",
    ]
    if identity.is_file():
        cmd.extend(["-i", str(identity)])
    cmd.extend([f"{target.user}@{target.host}", _PS_PROBE])
    try:
        proc = subprocess.run(
            cmd,
            capture_output=True,
            timeout=SSH_TIMEOUT_SEC,
            check=False,
        )
    except (FileNotFoundError, subprocess.TimeoutExpired, OSError):
        return None
    stdout = (proc.stdout or b"").decode("utf-8", errors="replace")
    if proc.returncode != 0 and "LOGONUI=" not in stdout:
        return None
    parsed = _parse_probe(stdout)
    if not parsed["parsed"]:
        return None
    return parsed


def collect_windows_status(target: WindowsTarget | None = None) -> dict[str, Any]:
    cfg = target or load_settings().windows
    host = cfg.host
    online, rtt = _ping(host)
    if not online:
        payload = _empty(host, online=False, detail="ping 失败")
        payload["rtt_ms"] = rtt
        return payload

    probe = _ssh_probe(cfg)
    if probe is None:
        payload = _empty(host, online=True, detail="SSH 不可用")
        payload["rtt_ms"] = rtt
        return payload

    return {
        "host": host,
        "online": True,
        "state": probe["state"],
        "hostname": probe["hostname"],
        "user": probe["user"],
        "rtt_ms": rtt,
        "ssh_ok": True,
        "detail": "",
        "ts": time.time(),
    }


async def get_windows_status() -> dict[str, Any]:
    global _cache, _cache_at
    async with _lock:
        now = time.monotonic()
        if _cache is not None and (now - _cache_at) < CACHE_TTL_SEC:
            return _cache
        snapshot = await asyncio.to_thread(collect_windows_status)
        _cache = snapshot
        _cache_at = time.monotonic()
        return snapshot
