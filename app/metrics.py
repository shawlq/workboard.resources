from __future__ import annotations

import asyncio
import os
import re
import subprocess
import time
import xml.etree.ElementTree as ET
from pathlib import Path
from typing import Any

CACHE_TTL_SEC = 1.0
FIRST_SAMPLE_GAP_SEC = 0.2
NVIDIA_SMI_TIMEOUT_SEC = 3.0
CPU_TOP_N = 5
CPU_TOP_MIN_PCT = 1.0
INTERPRETERS = {
    "python",
    "python3",
    "python3.10",
    "python3.11",
    "python3.12",
    "python3.13",
    "uvicorn",
    "node",
    "nodejs",
}

_CLK_TCK = os.sysconf(os.sysconf_names["SC_CLK_TCK"]) if "SC_CLK_TCK" in os.sysconf_names else 100
_PAGE_SIZE = os.sysconf("SC_PAGE_SIZE") if hasattr(os, "sysconf") else 4096

_lock = asyncio.Lock()
_cache: dict[str, Any] | None = None
_cache_at = 0.0
_prev_cpu: tuple[int, int] | None = None  # idle, total
_prev_procs: dict[int, int] | None = None  # pid -> utime+stime


def _read_text(path: Path) -> str | None:
    try:
        data = path.read_bytes()
    except (OSError, TypeError, ValueError):
        return None
    if not data:
        return ""
    try:
        return data.decode("utf-8", errors="replace")
    except Exception:
        return None


def _parse_cpu_times() -> tuple[int, int] | None:
    text = _read_text(Path("/proc/stat"))
    if not text:
        return None
    for line in text.splitlines():
        if line.startswith("cpu "):
            parts = line.split()
            nums = [int(x) for x in parts[1:]]
            if len(nums) < 4:
                return None
            idle = nums[3] + (nums[4] if len(nums) > 4 else 0)
            total = sum(nums)
            return idle, total
    return None


def _cpu_util(prev: tuple[int, int] | None, cur: tuple[int, int] | None) -> float | None:
    if prev is None or cur is None:
        return None
    idle_d = cur[0] - prev[0]
    total_d = cur[1] - prev[1]
    if total_d <= 0:
        return 0.0
    used = 1.0 - (idle_d / total_d)
    return round(max(0.0, min(100.0, used * 100.0)), 1)


def _parse_pid_stat(pid: int) -> tuple[int, int] | None:
    text = _read_text(Path(f"/proc/{pid}/stat"))
    if not text:
        return None
    rparen = text.rfind(")")
    if rparen < 0:
        return None
    rest = text[rparen + 2 :].split()
    # rest[0] is field 3 (state); utime=14, stime=15, rss=24
    if len(rest) < 22:
        return None
    try:
        ticks = int(rest[11]) + int(rest[12])
        rss_pages = int(rest[21])
    except ValueError:
        return None
    return ticks, rss_pages * _PAGE_SIZE


def _proc_cmdline(pid: int) -> list[str]:
    raw = _read_text(Path(f"/proc/{pid}/cmdline"))
    if not raw:
        return []
    return [p for p in raw.split("\0") if p]


def _proc_comm(pid: int) -> str:
    text = _read_text(Path(f"/proc/{pid}/comm"))
    return (text or "").strip()


def _looks_like_path(token: str) -> bool:
    if not token or " " in token or ":" in token:
        return False
    return token.startswith("/") or token.startswith(".") or "/" in token


def _short_name(token: str) -> str:
    if _looks_like_path(token):
        return Path(token).name or token
    return token


def _arg_port(args: list[str]) -> str:
    for i, tok in enumerate(args):
        if tok == "--port" and i + 1 < len(args) and args[i + 1].isdigit():
            return args[i + 1]
        if tok.startswith("--port=") and tok.split("=", 1)[1].isdigit():
            return tok.split("=", 1)[1]
    return ""


def _clip_name(name: str, limit: int = 48) -> str:
    name = " ".join((name or "").split())
    if len(name) <= limit:
        return name
    return name[: limit - 1] + "…"


def _display_name(pid: int, fallback: str = "") -> str:
    args = _proc_cmdline(pid)
    comm = _proc_comm(pid)
    if not args:
        return _clip_name(comm or fallback or str(pid))

    # Chromium 等进程会把整段命令行改写成 argv[0]，其中含空格。
    raw0 = args[0]
    if " " in raw0:
        raw0 = raw0.split()[0]
        args = [raw0, *args[0].split()[1:], *args[1:]]

    first = _short_name(raw0)
    base = first.lower()
    port = _arg_port(args)
    port_suffix = f" :{port}" if port else ""

    if base in INTERPRETERS or base.startswith("python"):
        # Prefer -m module or the script / app path.
        i = 1
        while i < len(args):
            tok = args[i]
            if tok == "-m" and i + 1 < len(args):
                return _clip_name(f"{first} -m {args[i + 1]}{port_suffix}")
            if tok == "-c":
                return _clip_name(f"{first} -c{port_suffix}")
            if tok.startswith("-"):
                i += 1
                continue
            script = _short_name(tok)
            extra = ""
            # uvicorn app.main:app → keep module if present later
            for later in args[i + 1 : i + 3]:
                if later.startswith("-"):
                    break
                if ":" in later or later.endswith(".py"):
                    extra = f" {_short_name(later)}"
                    break
            label = f"{first} {script}{extra}{port_suffix}".strip()
            return _clip_name(label or comm or first)
        return _clip_name((comm or first) + port_suffix)

    # sshd: user@pts/N — Path basename would collapse to the pts number.
    if first.lower().startswith("sshd") or (comm or "").lower() == "sshd":
        return "sshd"

    return _clip_name(first or comm or fallback or str(pid))


def _iter_pids() -> list[int]:
    pids: list[int] = []
    try:
        for entry in Path("/proc").iterdir():
            if entry.name.isdigit():
                pids.append(int(entry.name))
    except OSError:
        return []
    return pids


def _sample_proc_ticks() -> dict[int, int]:
    out: dict[int, int] = {}
    for pid in _iter_pids():
        parsed = _parse_pid_stat(pid)
        if parsed is None:
            continue
        out[pid] = parsed[0]
    return out


def _cpu_processes(
    prev_cpu: tuple[int, int] | None,
    cur_cpu: tuple[int, int] | None,
    prev_procs: dict[int, int] | None,
    cur_procs: dict[int, int],
    cores: int,
) -> list[dict[str, Any]]:
    if prev_cpu is None or cur_cpu is None or prev_procs is None:
        return []
    total_d = cur_cpu[1] - prev_cpu[1]
    if total_d <= 0:
        return []
    ranked: list[tuple[float, int, int]] = []
    for pid, ticks in cur_procs.items():
        old = prev_procs.get(pid)
        if old is None:
            continue
        delta = ticks - old
        if delta < 0:
            continue
        # Percent of one core, matching top/ps (may exceed 100).
        cpu = (delta / total_d) * cores * 100.0
        if cpu < CPU_TOP_MIN_PCT:
            continue
        parsed = _parse_pid_stat(pid)
        rss = parsed[1] if parsed else 0
        ranked.append((cpu, pid, rss))
    ranked.sort(key=lambda x: (-x[0], x[1]))
    rows: list[dict[str, Any]] = []
    for cpu, pid, rss in ranked[:CPU_TOP_N]:
        rows.append(
            {
                "pid": pid,
                "name": _display_name(pid),
                "cpu": round(cpu, 1),
                "rss_bytes": rss,
            }
        )
    return rows


def _meminfo() -> dict[str, int]:
    info: dict[str, int] = {}
    text = _read_text(Path("/proc/meminfo")) or ""
    for line in text.splitlines():
        if ":" not in line:
            continue
        key, rest = line.split(":", 1)
        parts = rest.split()
        if not parts:
            continue
        try:
            kb = int(parts[0])
        except ValueError:
            continue
        info[key] = kb * 1024
    return info


def _memory_block() -> dict[str, Any]:
    info = _meminfo()
    total = int(info.get("MemTotal") or 0)
    available = int(info.get("MemAvailable") or 0)
    used = max(0, total - available) if total else 0
    util = round((used / total) * 100.0, 1) if total else 0.0
    swap_total = int(info.get("SwapTotal") or 0)
    swap_free = int(info.get("SwapFree") or 0)
    return {
        "total_bytes": total,
        "used_bytes": used,
        "available_bytes": available,
        "util": util,
        "swap_total_bytes": swap_total,
        "swap_used_bytes": max(0, swap_total - swap_free),
    }


def _load1() -> float | None:
    text = _read_text(Path("/proc/loadavg"))
    if not text:
        return None
    try:
        return float(text.split()[0])
    except (ValueError, IndexError):
        return None


def _read_int(path: Path) -> int | None:
    raw = _read_text(path)
    if raw is None:
        return None
    try:
        return int(raw.strip())
    except ValueError:
        return None


def _acpi_temp_c() -> float | None:
    temps: list[float] = []
    thermal = Path("/sys/class/thermal")
    try:
        zones = list(thermal.glob("thermal_zone*"))
    except OSError:
        return None
    for zone in zones:
        ztype = (_read_text(zone / "type") or "").strip().lower()
        if ztype and ztype != "acpitz":
            continue
        milli = _read_int(zone / "temp")
        if milli is None or milli <= 0:
            continue
        temps.append(milli / 1000.0)
    if not temps:
        return None
    return round(max(temps), 1)


def _nvme_temp_c() -> float | None:
    hwmon = Path("/sys/class/hwmon")
    try:
        chips = list(hwmon.glob("hwmon*"))
    except OSError:
        return None
    for chip in chips:
        name = (_read_text(chip / "name") or "").strip().lower()
        if name != "nvme":
            continue
        composite: float | None = None
        fallback: float | None = None
        for inp in sorted(chip.glob("temp*_input")):
            milli = _read_int(inp)
            if milli is None or milli <= 0:
                continue
            temp_c = milli / 1000.0
            label = (_read_text(chip / inp.name.replace("_input", "_label")) or "").strip().lower()
            if fallback is None:
                fallback = temp_c
            if label == "composite":
                composite = temp_c
                break
        chosen = composite if composite is not None else fallback
        if chosen is not None:
            return round(chosen, 1)
    return None


def _cpu_freq_block() -> dict[str, Any]:
    freqs_khz: list[int] = []
    throttled = False
    reasons: list[str] = []
    cpu_root = Path("/sys/devices/system/cpu")
    try:
        cpu_dirs = sorted(
            (p for p in cpu_root.glob("cpu[0-9]*") if p.is_dir()),
            key=lambda p: int(p.name[3:]),
        )
    except OSError:
        cpu_dirs = []

    for cpu_dir in cpu_dirs:
        freq_dir = cpu_dir / "cpufreq"
        if not freq_dir.is_dir():
            continue
        cur = _read_int(freq_dir / "scaling_cur_freq")
        if cur is None or cur <= 0:
            cur = _read_int(freq_dir / "cpuinfo_avg_freq")
        if cur is not None and cur > 0:
            freqs_khz.append(cur)

        limited = _read_int(freq_dir / "perf_limited")
        if limited is not None and limited != 0:
            throttled = True
            if "perf_limited" not in reasons:
                reasons.append("perf_limited")

        hw_max = _read_int(freq_dir / "cpuinfo_max_freq")
        cap = _read_int(freq_dir / "scaling_max_freq")
        if cap is None:
            cap = _read_int(freq_dir / "max_perf")
        if hw_max and cap and cap < int(hw_max * 0.98):
            throttled = True
            if "freq_cap" not in reasons:
                reasons.append("freq_cap")

    if not freqs_khz:
        return {
            "freq_mhz": None,
            "freq_min_mhz": None,
            "freq_max_mhz": None,
            "throttled": None,
            "throttle_reasons": [],
        }

    avg_mhz = int(round(sum(freqs_khz) / len(freqs_khz) / 1000.0))
    return {
        "freq_mhz": avg_mhz,
        "freq_min_mhz": int(round(min(freqs_khz) / 1000.0)),
        "freq_max_mhz": int(round(max(freqs_khz) / 1000.0)),
        "throttled": throttled,
        "throttle_reasons": reasons,
    }


def _flag_active(text: str | None) -> bool | None:
    if text is None:
        return None
    s = text.strip().lower()
    if not s or s in {"n/a", "[n/a]"}:
        return None
    if s in {"active", "yes", "true", "1"}:
        return True
    if s in {"not active", "no", "false", "0"}:
        return False
    return None


_NUM_RE = re.compile(r"[-+]?\d+(?:\.\d+)?")


def _num(text: str | None) -> float | None:
    if text is None:
        return None
    s = text.strip()
    if not s or s.upper() in {"N/A", "[N/A]", "NOT SUPPORTED", "[NOT SUPPORTED]"}:
        return None
    m = _NUM_RE.search(s.replace(",", ""))
    if not m:
        return None
    try:
        return float(m.group(0))
    except ValueError:
        return None


def _parse_bytes_mib(text: str | None) -> int:
    n = _num(text)
    if n is None:
        return 0
    unit = (text or "").lower()
    if "gib" in unit or "gb" in unit:
        return int(n * 1024 * 1024 * 1024)
    if "kib" in unit or "kb" in unit:
        return int(n * 1024)
    # nvidia-smi process memory is typically MiB
    return int(n * 1024 * 1024)


def _run_nvidia_smi_xml() -> ET.Element | None:
    try:
        proc = subprocess.run(
            ["nvidia-smi", "-q", "-x"],
            capture_output=True,
            timeout=NVIDIA_SMI_TIMEOUT_SEC,
            check=False,
        )
    except (FileNotFoundError, subprocess.TimeoutExpired, OSError):
        return None
    if proc.returncode != 0 or not proc.stdout:
        return None
    try:
        return ET.fromstring(proc.stdout)
    except ET.ParseError:
        return None


def _gpu_snapshot() -> tuple[dict[str, Any] | None, list[dict[str, Any]]]:
    root = _run_nvidia_smi_xml()
    if root is None:
        return None, []

    gpus = root.findall("gpu")
    if not gpus:
        return None, []

    gpu_el = gpus[0]
    util_el = gpu_el.find("utilization")
    temp_el = gpu_el.find("temperature")
    power_el = gpu_el.find("gpu_power_readings")
    clocks_el = gpu_el.find("clocks")
    max_clocks_el = gpu_el.find("max_clocks")
    reasons_el = gpu_el.find("clocks_event_reasons")

    temp_c = _num(temp_el.findtext("gpu_temp") if temp_el is not None else None)
    hw_thermal = _flag_active(
        reasons_el.findtext("clocks_event_reason_hw_thermal_slowdown")
        if reasons_el is not None
        else None
    )
    sw_thermal = _flag_active(
        reasons_el.findtext("clocks_event_reason_sw_thermal_slowdown")
        if reasons_el is not None
        else None
    )
    thermal_throttle: bool | None
    if hw_thermal is None and sw_thermal is None:
        thermal_throttle = None
    else:
        thermal_throttle = bool(hw_thermal) or bool(sw_thermal)

    gpu = {
        "name": (gpu_el.findtext("product_name") or "GPU").strip(),
        "util": _num(util_el.findtext("gpu_util") if util_el is not None else None),
        "temp_c": temp_c,
        "power_w": _num(
            (power_el.findtext("instant_power_draw") if power_el is not None else None)
            or (power_el.findtext("average_power_draw") if power_el is not None else None)
        ),
        "clock_mhz": _num(
            (clocks_el.findtext("sm_clock") if clocks_el is not None else None)
            or (clocks_el.findtext("graphics_clock") if clocks_el is not None else None)
        ),
        "clock_max_mhz": _num(
            (max_clocks_el.findtext("sm_clock") if max_clocks_el is not None else None)
            or (max_clocks_el.findtext("graphics_clock") if max_clocks_el is not None else None)
        ),
        "thermal_throttle": thermal_throttle,
        "hw_thermal_slowdown": hw_thermal,
        "sw_thermal_slowdown": sw_thermal,
    }
    if gpu["util"] is not None:
        gpu["util"] = round(float(gpu["util"]), 1)
    if gpu["temp_c"] is not None:
        gpu["temp_c"] = round(float(gpu["temp_c"]), 1)
    if gpu["power_w"] is not None:
        gpu["power_w"] = round(float(gpu["power_w"]), 2)
    if gpu["clock_mhz"] is not None:
        gpu["clock_mhz"] = int(round(float(gpu["clock_mhz"])))
    if gpu["clock_max_mhz"] is not None:
        gpu["clock_max_mhz"] = int(round(float(gpu["clock_max_mhz"])))

    processes: list[dict[str, Any]] = []
    seen: set[int] = set()
    for g in gpus:
        procs_el = g.find("processes")
        if procs_el is None:
            continue
        for p in procs_el.findall("process_info"):
            pid_s = p.findtext("pid")
            try:
                pid = int(pid_s) if pid_s else 0
            except ValueError:
                continue
            if pid <= 0 or pid in seen:
                continue
            seen.add(pid)
            smi_name = (p.findtext("process_name") or "").strip()
            processes.append(
                {
                    "pid": pid,
                    "name": _display_name(pid, fallback=_short_name(smi_name) if smi_name else ""),
                    "type": (p.findtext("type") or "").strip() or "?",
                    "gpu_mem_bytes": _parse_bytes_mib(p.findtext("used_memory")),
                }
            )
    processes.sort(key=lambda r: (-int(r["gpu_mem_bytes"]), int(r["pid"])))
    return gpu, processes


def _vram_block(memory_total: int, gpu_processes: list[dict[str, Any]], gpu_ok: bool) -> dict[str, Any] | None:
    if not gpu_ok:
        return None
    used = sum(int(p.get("gpu_mem_bytes") or 0) for p in gpu_processes)
    total = memory_total
    util = round((used / total) * 100.0, 1) if total else 0.0
    return {
        "used_bytes": used,
        "total_bytes": total,
        "util": util,
        "arch": "uma",
    }


def collect_snapshot() -> dict[str, Any]:
    """Collect one resources snapshot. Blocking; call from a worker thread."""
    global _prev_cpu, _prev_procs

    cores = os.cpu_count() or 1
    cur_cpu = _parse_cpu_times()
    cur_procs = _sample_proc_ticks()

    if _prev_cpu is None or _prev_procs is None:
        time.sleep(FIRST_SAMPLE_GAP_SEC)
        prev_cpu, prev_procs = cur_cpu, cur_procs
        cur_cpu = _parse_cpu_times()
        cur_procs = _sample_proc_ticks()
    else:
        prev_cpu, prev_procs = _prev_cpu, _prev_procs

    cpu_util = _cpu_util(prev_cpu, cur_cpu)
    cpu_procs = _cpu_processes(prev_cpu, cur_cpu, prev_procs, cur_procs, cores)

    _prev_cpu = cur_cpu
    _prev_procs = cur_procs

    memory = _memory_block()
    gpu, gpu_processes = _gpu_snapshot()
    vram = _vram_block(int(memory["total_bytes"]), gpu_processes, gpu is not None)
    freq = _cpu_freq_block()
    acpi_max = _acpi_temp_c()
    nvme_temp = _nvme_temp_c()

    return {
        "ts": time.time(),
        "memory_arch": "uma",
        "cpu": {
            "util": cpu_util,
            "cores": cores,
            "load1": _load1(),
            "freq_mhz": freq["freq_mhz"],
            "freq_min_mhz": freq["freq_min_mhz"],
            "freq_max_mhz": freq["freq_max_mhz"],
            "throttled": freq["throttled"],
            "throttle_reasons": freq["throttle_reasons"],
        },
        "gpu": gpu,
        "memory": memory,
        "vram": vram,
        "temps": {
            "acpi_max_c": acpi_max,
            "nvme_c": nvme_temp,
        },
        "cpu_processes": cpu_procs,
        "gpu_processes": gpu_processes if gpu is not None else [],
    }


async def get_resources() -> dict[str, Any]:
    global _cache, _cache_at
    async with _lock:
        now = time.monotonic()
        if _cache is not None and (now - _cache_at) < CACHE_TTL_SEC:
            return _cache
        snapshot = await asyncio.to_thread(collect_snapshot)
        _cache = snapshot
        _cache_at = time.monotonic()
        return snapshot
