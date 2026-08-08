#!/usr/bin/env python3
"""GNOME desktop hardware monitor and its graphical control panel."""

from __future__ import annotations

import argparse
import fcntl
import json
import os
from pathlib import Path
import re
import shlex
import signal
import shutil
import subprocess
import sys
import threading
import time
from typing import Any
from urllib.error import HTTPError, URLError
from urllib.parse import urlparse
from urllib.request import Request, urlopen

import gi

gi.require_version("Gtk", "3.0")
gi.require_version("Gdk", "3.0")
from gi.repository import Gdk, Gio, GLib, Gtk  # noqa: E402

try:
    gi.require_version("Secret", "1")
    from gi.repository import Secret  # type: ignore[attr-defined]  # noqa: E402
except (ImportError, ValueError):
    Secret = None  # type: ignore[assignment,misc]


REFRESH_SECONDS = 3
REMOTE_REFRESH_SECONDS = 8
WINDOW_WIDTH = 430
APP_ID = "io.github.AwesomePeiweiPan.Monitor"
APP_ICON = APP_ID
SERVICE_NAME = "desktop-hardware-monitor.service"
APP_DIR = Path(__file__).resolve().parent
SETTINGS_FILE = Path.home() / ".config/desktop-hardware-monitor/settings.json"
DEFAULT_SETTINGS = {
    "opacity": 0.80,
    "fan_mode": "auto",
    "remote_enabled": True,
    "remote_name": "AutoDL 开发机",
    "remote_host": "autodl-4090",
    "remote_user": "",
    "remote_port": 0,
    "remote_identity_file": "",
    "remote_instance_uuid": "",
    "remote_api_type": "auto",
}
SECRET_SCHEMA_NAME = f"{APP_ID}.RemoteCredentials"
SSH_PASSWORD_SECRET = "remote-ssh-password"
AUTODL_TOKEN_SECRET = "autodl-api-token"
STYLE_CLASSES = (
    "temp-normal",
    "temp-warm",
    "temp-hot",
    "temp-critical",
    "network-direct",
    "network-proxy",
    "usage-normal",
    "usage-warm",
    "usage-hot",
    "usage-critical",
    "muted",
)


def read_text(path: Path) -> str | None:
    try:
        return path.read_text(encoding="utf-8").strip()
    except (OSError, UnicodeError):
        return None


def load_settings() -> dict[str, Any]:
    settings = dict(DEFAULT_SETTINGS)
    try:
        stored = json.loads(SETTINGS_FILE.read_text(encoding="utf-8"))
        if isinstance(stored, dict):
            settings.update(stored)
    except (OSError, UnicodeError, ValueError, TypeError):
        pass
    try:
        settings["opacity"] = min(0.95, max(0.25, float(settings["opacity"])))
    except (KeyError, TypeError, ValueError):
        settings["opacity"] = DEFAULT_SETTINGS["opacity"]
    try:
        port = int(settings.get("remote_port", 0))
        settings["remote_port"] = port if 1 <= port <= 65535 else 0
    except (TypeError, ValueError):
        settings["remote_port"] = 0
    if settings.get("remote_api_type") not in {"auto", "standard", "pro"}:
        settings["remote_api_type"] = "auto"
    return settings


def save_settings(settings: dict[str, Any]) -> None:
    merged = load_settings()
    merged.update(settings)
    SETTINGS_FILE.parent.mkdir(parents=True, exist_ok=True)
    temporary = SETTINGS_FILE.with_suffix(".tmp")
    temporary.write_text(
        json.dumps(merged, ensure_ascii=False, indent=2) + "\n",
        encoding="utf-8",
    )
    temporary.chmod(0o600)
    temporary.replace(SETTINGS_FILE)


def _secret_schema() -> Any | None:
    if Secret is None:
        return None
    return Secret.Schema.new(
        SECRET_SCHEMA_NAME,
        Secret.SchemaFlags.NONE,
        {"credential": Secret.SchemaAttributeType.STRING},
    )


def load_secret(name: str) -> str:
    schema = _secret_schema()
    if schema is None:
        return ""
    try:
        return Secret.password_lookup_sync(
            schema, {"credential": name}, None
        ) or ""
    except GLib.Error:
        return ""


def store_secret(name: str, value: str, label: str) -> bool:
    schema = _secret_schema()
    if schema is None:
        return False
    try:
        return bool(
            Secret.password_store_sync(
                schema,
                {"credential": name},
                Secret.COLLECTION_DEFAULT,
                label,
                value,
                None,
            )
        )
    except GLib.Error:
        return False


def clear_secret(name: str) -> bool:
    schema = _secret_schema()
    if schema is None:
        return False
    try:
        return bool(
            Secret.password_clear_sync(
                schema, {"credential": name}, None
            )
        )
    except GLib.Error:
        return False


def read_millidegrees(path: Path) -> float | None:
    value = read_text(path)
    if value is None:
        return None
    try:
        return int(value) / 1000.0
    except ValueError:
        return None


def read_gpu_metrics() -> dict[str, Any]:
    metrics: dict[str, Any] = {
        "name": "NVIDIA GPU",
        "temperature": None,
        "utilization": None,
        "memory_utilization": None,
        "memory_total": None,
        "memory_used": None,
        "power": None,
        "graphics_clock": None,
        "memory_clock": None,
    }
    try:
        result = subprocess.run(
            [
                "nvidia-smi",
                "--query-gpu=name,temperature.gpu,utilization.gpu,utilization.memory,"
                "memory.total,memory.used,power.draw,clocks.current.graphics,"
                "clocks.current.memory",
                "--format=csv,noheader,nounits",
            ],
            check=False,
            capture_output=True,
            text=True,
            timeout=2,
        )
    except (FileNotFoundError, OSError, subprocess.TimeoutExpired):
        return metrics

    first_line = result.stdout.strip().splitlines()
    if not first_line:
        return metrics
    fields = [field.strip() for field in first_line[0].split(",")]
    if len(fields) != 9:
        return metrics

    metrics["name"] = fields[0]
    for key, value in zip(
        (
            "temperature",
            "utilization",
            "memory_utilization",
            "memory_total",
            "memory_used",
            "power",
            "graphics_clock",
            "memory_clock",
        ),
        fields[1:],
    ):
        try:
            metrics[key] = float(value)
        except ValueError:
            metrics[key] = None
    return metrics


def read_fan_mode() -> str:
    configured = load_settings().get("fan_mode", "auto")
    paths = Path("/sys/devices/platform/hp-wmi/hwmon").glob(
        "hwmon*/pwm1_enable"
    )
    for path in paths:
        value = read_text(path)
        if configured == "smart":
            return "智能·全速" if value == "0" else "智能·自动"
        return {
            "0": "全速",
            "1": "手动",
            "2": "自动",
        }.get(value or "", f"模式 {value}" if value else "未知")
    return "不可用"


def default_network_interface() -> str | None:
    try:
        lines = Path("/proc/net/route").read_text(encoding="ascii").splitlines()
    except (OSError, UnicodeError):
        lines = []
    for line in lines[1:]:
        fields = line.split()
        if len(fields) >= 4 and fields[1] == "00000000":
            try:
                flags = int(fields[3], 16)
            except ValueError:
                continue
            if flags & 0x1:
                return fields[0]

    for interface in Path("/sys/class/net").glob("*"):
        if interface.name == "lo":
            continue
        if read_text(interface / "operstate") == "up":
            return interface.name
    return None


def configured_proxy_port() -> int | None:
    for variable in ("ALL_PROXY", "HTTPS_PROXY", "HTTP_PROXY"):
        value = os.environ.get(variable) or os.environ.get(variable.lower())
        if not value:
            continue
        try:
            parsed = urlparse(value)
            if parsed.port:
                return parsed.port
        except ValueError:
            continue

    try:
        result = subprocess.run(
            [
                "gsettings",
                "get",
                "org.gnome.system.proxy.http",
                "port",
            ],
            check=False,
            capture_output=True,
            text=True,
            timeout=1,
        )
        port = int(result.stdout.strip())
        return port if port > 0 else None
    except (FileNotFoundError, OSError, subprocess.TimeoutExpired, ValueError):
        return None


def detect_proxy_process(port: int | None) -> tuple[int | None, str]:
    if port is None:
        return None, "未配置代理"
    try:
        result = subprocess.run(
            ["ss", "-ltnpH"],
            check=False,
            capture_output=True,
            text=True,
            timeout=1,
        )
    except (FileNotFoundError, OSError, subprocess.TimeoutExpired):
        return None, "代理检测不可用"

    process_pattern = re.compile(r'users:\(\("([^"]+)",pid=(\d+)')
    endpoint_pattern = re.compile(rf"(?:\]|:){port}\s")
    for line in result.stdout.splitlines():
        if not endpoint_pattern.search(line + " "):
            continue
        match = process_pattern.search(line)
        if match:
            return int(match.group(2)), match.group(1)
    return None, f"本地代理 :{port}"


def read_proxy_socket_counters(pid: int | None) -> dict[str, tuple[int, int]]:
    if pid is None:
        return {}
    try:
        result = subprocess.run(
            ["ss", "-tinpH", "state", "established"],
            check=False,
            capture_output=True,
            text=True,
            timeout=2,
        )
    except (FileNotFoundError, OSError, subprocess.TimeoutExpired):
        return {}

    marker = f"pid={pid},"
    lines = result.stdout.splitlines()
    counters: dict[str, tuple[int, int]] = {}
    index = 0
    while index < len(lines):
        header = lines[index]
        details = lines[index + 1] if index + 1 < len(lines) else ""
        index += 2
        if marker not in header:
            continue
        fields = header.split()
        if len(fields) < 4:
            continue
        local_endpoint, remote_endpoint = fields[2], fields[3]
        if local_endpoint.startswith("127.") or local_endpoint.startswith("[::1]"):
            continue
        sent_match = re.search(r"\bbytes_sent:(\d+)", details)
        received_match = re.search(r"\bbytes_received:(\d+)", details)
        sent = int(sent_match.group(1)) if sent_match else 0
        received = int(received_match.group(1)) if received_match else 0
        counters[f"{local_endpoint}>{remote_endpoint}"] = (received, sent)
    return counters


class NetworkMonitor:
    def __init__(self) -> None:
        self.interface: str | None = None
        self.proxy_port: int | None = None
        self.proxy_pid: int | None = None
        self.proxy_name = "正在检测代理"
        self._previous_interface: tuple[int, int] | None = None
        self._previous_proxy: dict[str, tuple[int, int]] = {}
        self._previous_time: float | None = None
        self._last_detection = 0.0

    def _detect(self, now: float) -> None:
        if self.interface is None:
            self.interface = default_network_interface()
        if now - self._last_detection < 15 and self.proxy_pid is not None:
            return
        self.proxy_port = configured_proxy_port()
        new_pid, new_name = detect_proxy_process(self.proxy_port)
        if new_pid != self.proxy_pid:
            self._previous_proxy = {}
        self.proxy_pid = new_pid
        self.proxy_name = new_name
        self._last_detection = now

    def _interface_counters(self) -> tuple[int, int] | None:
        if self.interface is None:
            return None
        base = Path("/sys/class/net") / self.interface / "statistics"
        try:
            return (
                int((base / "rx_bytes").read_text(encoding="ascii")),
                int((base / "tx_bytes").read_text(encoding="ascii")),
            )
        except (OSError, UnicodeError, ValueError):
            self.interface = None
            return None

    def sample(self) -> dict[str, Any]:
        now = time.monotonic()
        self._detect(now)
        interface_counters = self._interface_counters()
        proxy_counters = read_proxy_socket_counters(self.proxy_pid)

        result: dict[str, Any] = {
            "direct_rx": 0.0,
            "direct_tx": 0.0,
            "proxy_rx": 0.0,
            "proxy_tx": 0.0,
            "interface": self.interface or "无网络",
            "proxy_name": self.proxy_name,
            "proxy_active": self.proxy_pid is not None,
        }

        if (
            self._previous_time is not None
            and interface_counters is not None
            and self._previous_interface is not None
        ):
            elapsed = max(0.1, now - self._previous_time)
            total_rx = max(0, interface_counters[0] - self._previous_interface[0]) / elapsed
            total_tx = max(0, interface_counters[1] - self._previous_interface[1]) / elapsed

            proxy_rx_bytes = 0
            proxy_tx_bytes = 0
            for key, current in proxy_counters.items():
                previous = self._previous_proxy.get(key)
                if previous is None:
                    continue
                proxy_rx_bytes += max(0, current[0] - previous[0])
                proxy_tx_bytes += max(0, current[1] - previous[1])

            proxy_rx = min(total_rx, proxy_rx_bytes / elapsed)
            proxy_tx = min(total_tx, proxy_tx_bytes / elapsed)
            result.update(
                {
                    "direct_rx": max(0.0, total_rx - proxy_rx),
                    "direct_tx": max(0.0, total_tx - proxy_tx),
                    "proxy_rx": proxy_rx,
                    "proxy_tx": proxy_tx,
                }
            )

        self._previous_time = now
        self._previous_interface = interface_counters
        self._previous_proxy = proxy_counters
        return result


def read_memory_metrics() -> dict[str, int]:
    values: dict[str, int] = {}
    try:
        lines = Path("/proc/meminfo").read_text(encoding="ascii").splitlines()
    except (OSError, UnicodeError):
        lines = []
    for line in lines:
        name, separator, raw_value = line.partition(":")
        if not separator:
            continue
        fields = raw_value.split()
        try:
            values[name] = int(fields[0]) * 1024
        except (IndexError, ValueError):
            continue

    total = values.get("MemTotal", 0)
    available = values.get("MemAvailable", values.get("MemFree", 0))
    swap_total = values.get("SwapTotal", 0)
    swap_free = values.get("SwapFree", 0)
    cached = max(
        0,
        values.get("Cached", 0)
        + values.get("SReclaimable", 0)
        - values.get("Shmem", 0),
    )
    return {
        "memory_total": total,
        "memory_used": max(0, total - available),
        "memory_available": available,
        "memory_cached": cached,
        "swap_total": swap_total,
        "swap_used": max(0, swap_total - swap_free),
    }


def read_wifi_metrics(interface: str | None) -> dict[str, float | None]:
    result: dict[str, float | None] = {
        "wifi_quality": None,
        "wifi_signal": None,
    }
    if not interface:
        return result
    try:
        lines = Path("/proc/net/wireless").read_text(encoding="ascii").splitlines()
    except (OSError, UnicodeError):
        return result
    for line in lines[2:]:
        fields = line.split()
        if not fields or fields[0].rstrip(":") != interface or len(fields) < 4:
            continue
        try:
            quality = float(fields[2].rstrip("."))
            signal_level = float(fields[3].rstrip("."))
        except ValueError:
            return result
        result["wifi_quality"] = min(100.0, max(0.0, quality / 70.0 * 100.0))
        result["wifi_signal"] = signal_level
        return result
    return result


class PerformanceMonitor:
    def __init__(self) -> None:
        self._previous_cpu: tuple[int, int, int] | None = None
        self._previous_disk: tuple[int, int, int] | None = None
        self._previous_time: float | None = None
        self.disk_device, self.disk_model = self._detect_root_disk()

    @staticmethod
    def _detect_root_disk() -> tuple[str | None, str]:
        try:
            device = os.stat("/").st_dev
            sysfs_path = (
                Path("/sys/dev/block")
                / f"{os.major(device)}:{os.minor(device)}"
            ).resolve()
            parts = sysfs_path.parts
            block_index = parts.index("block")
            disk_device = parts[block_index + 1]
            model = read_text(Path("/sys/block") / disk_device / "device/model")
            return disk_device, (model or disk_device).strip()
        except (OSError, ValueError, IndexError):
            return None, "系统盘"

    @staticmethod
    def _cpu_counters() -> tuple[int, int, int] | None:
        try:
            first_line = Path("/proc/stat").read_text(encoding="ascii").splitlines()[0]
            fields = [int(value) for value in first_line.split()[1:]]
        except (OSError, UnicodeError, ValueError, IndexError):
            return None
        if len(fields) < 8:
            return None
        total = sum(fields[:8])
        idle = fields[3] + fields[4]
        return total, idle, fields[4]

    @staticmethod
    def _cpu_frequency() -> tuple[float | None, float | None]:
        frequencies: list[int] = []
        for path in Path("/sys/devices/system/cpu").glob(
            "cpu[0-9]*/cpufreq/scaling_cur_freq"
        ):
            value = read_text(path)
            try:
                frequencies.append(int(value or ""))
            except ValueError:
                continue
        if not frequencies:
            return None, None
        return sum(frequencies) / len(frequencies) / 1_000_000, max(frequencies) / 1_000_000

    def _disk_counters(self) -> tuple[int, int, int] | None:
        if self.disk_device is None:
            return None
        value = read_text(Path("/sys/block") / self.disk_device / "stat")
        if value is None:
            return None
        try:
            fields = [int(field) for field in value.split()]
            return fields[2] * 512, fields[6] * 512, fields[9]
        except (ValueError, IndexError):
            return None

    def sample(self) -> dict[str, Any]:
        now = time.monotonic()
        cpu_counters = self._cpu_counters()
        disk_counters = self._disk_counters()
        cpu_frequency, cpu_peak_frequency = self._cpu_frequency()
        result: dict[str, Any] = {
            "cpu_usage": None,
            "cpu_iowait": None,
            "cpu_frequency": cpu_frequency,
            "cpu_peak_frequency": cpu_peak_frequency,
            "load_1m": None,
            "load_5m": None,
            "logical_cpus": os.cpu_count() or 1,
            "disk_device": self.disk_device or "系统盘",
            "disk_model": self.disk_model,
            "disk_read": 0.0,
            "disk_write": 0.0,
            "disk_busy": None,
        }
        result.update(read_memory_metrics())

        try:
            load_fields = Path("/proc/loadavg").read_text(encoding="ascii").split()
            result["load_1m"] = float(load_fields[0])
            result["load_5m"] = float(load_fields[1])
        except (OSError, UnicodeError, ValueError, IndexError):
            pass

        try:
            usage = shutil.disk_usage("/")
            result.update(
                {
                    "disk_total": usage.total,
                    "disk_used": usage.used,
                    "disk_free": usage.free,
                }
            )
        except OSError:
            result.update({"disk_total": 0, "disk_used": 0, "disk_free": 0})

        if self._previous_time is not None:
            elapsed = max(0.1, now - self._previous_time)
            if cpu_counters is not None and self._previous_cpu is not None:
                total_delta = cpu_counters[0] - self._previous_cpu[0]
                idle_delta = cpu_counters[1] - self._previous_cpu[1]
                iowait_delta = cpu_counters[2] - self._previous_cpu[2]
                if total_delta > 0:
                    result["cpu_usage"] = min(
                        100.0,
                        max(0.0, (total_delta - idle_delta) / total_delta * 100.0),
                    )
                    result["cpu_iowait"] = min(
                        100.0, max(0.0, iowait_delta / total_delta * 100.0)
                    )
            if disk_counters is not None and self._previous_disk is not None:
                result["disk_read"] = max(
                    0.0, (disk_counters[0] - self._previous_disk[0]) / elapsed
                )
                result["disk_write"] = max(
                    0.0, (disk_counters[1] - self._previous_disk[1]) / elapsed
                )
                result["disk_busy"] = min(
                    100.0,
                    max(0.0, (disk_counters[2] - self._previous_disk[2]) / elapsed / 10.0),
                )

        self._previous_cpu = cpu_counters
        self._previous_disk = disk_counters
        self._previous_time = now
        return result


def read_snapshot(
    network_monitor: NetworkMonitor | None = None,
    performance_monitor: PerformanceMonitor | None = None,
) -> dict[str, Any]:
    result: dict[str, Any] = {
        "cpu": None,
        "cpu_cores": [],
        "gpu": None,
        "gpu_metrics": read_gpu_metrics(),
        "ssd": None,
        "chipset": None,
        "wifi": None,
        "fan": read_fan_mode(),
    }

    for hwmon in Path("/sys/class/hwmon").glob("hwmon*"):
        chip = read_text(hwmon / "name") or ""
        for input_path in hwmon.glob("temp*_input"):
            stem = input_path.name.removesuffix("_input")
            label = read_text(hwmon / f"{stem}_label") or stem
            temperature = read_millidegrees(input_path)
            if temperature is None:
                continue

            if chip == "coretemp":
                if label == "Package id 0":
                    result["cpu"] = temperature
                elif label.startswith("Core "):
                    result["cpu_cores"].append(temperature)
            elif chip == "nvme" and label == "Composite":
                result["ssd"] = temperature
            elif chip == "pch_cannonlake" and result["chipset"] is None:
                result["chipset"] = temperature
            elif chip.startswith("iwlwifi") and result["wifi"] is None:
                result["wifi"] = temperature

    result["gpu"] = result["gpu_metrics"]["temperature"]
    if performance_monitor is not None:
        result.update(performance_monitor.sample())
    if network_monitor is not None:
        result.update(network_monitor.sample())
        result.update(read_wifi_metrics(result.get("interface")))
    return result


REMOTE_METRICS_SCRIPT = r'''import json
import os
from pathlib import Path
import shutil
import socket
import subprocess
import time

def text(path):
    try:
        return Path(path).read_text(encoding="ascii").strip()
    except (OSError, UnicodeError):
        return ""

def number(value):
    try:
        return float(value)
    except (TypeError, ValueError):
        return None

def meminfo():
    values = {}
    for line in text("/proc/meminfo").splitlines():
        name, sep, raw = line.partition(":")
        if not sep:
            continue
        try:
            values[name] = int(raw.split()[0]) * 1024
        except (IndexError, ValueError):
            pass
    return values

def disk(path):
    try:
        usage = shutil.disk_usage(path)
        return {"total": usage.total, "used": usage.used, "free": usage.free}
    except OSError:
        return None

info = {
    "hostname": socket.gethostname(),
    "sampled_at": time.time(),
    "logical_cpus": os.cpu_count() or 1,
    "cpu_usage_usec": None,
    "cpu_quota": None,
    "load_1m": None,
    "memory_total": None,
    "memory_used": None,
    "disk_root": disk("/"),
    "disk_data": disk("/root/autodl-tmp") if Path("/root/autodl-tmp").exists() else None,
    "uptime": None,
    "gpu": None,
}

try:
    info["load_1m"] = float(text("/proc/loadavg").split()[0])
except (IndexError, ValueError):
    pass

cpu_stat = text("/sys/fs/cgroup/cpu.stat")
for line in cpu_stat.splitlines():
    fields = line.split()
    if len(fields) == 2 and fields[0] == "usage_usec":
        info["cpu_usage_usec"] = number(fields[1])
cpu_max = text("/sys/fs/cgroup/cpu.max").split()
if len(cpu_max) == 2 and cpu_max[0] != "max":
    quota = number(cpu_max[0])
    period = number(cpu_max[1])
    if quota is not None and period:
        info["cpu_quota"] = quota / period
if info["cpu_usage_usec"] is None:
    usage_ns = number(text("/sys/fs/cgroup/cpuacct/cpuacct.usage"))
    if usage_ns is not None:
        info["cpu_usage_usec"] = usage_ns / 1000.0
if info["cpu_quota"] is None:
    quota = number(text("/sys/fs/cgroup/cpu/cpu.cfs_quota_us"))
    period = number(text("/sys/fs/cgroup/cpu/cpu.cfs_period_us"))
    if quota is not None and period and quota > 0:
        info["cpu_quota"] = quota / period
if info["cpu_quota"] is None:
    info["cpu_quota"] = float(info["logical_cpus"])

memory = meminfo()
limit = text("/sys/fs/cgroup/memory.max")
current = text("/sys/fs/cgroup/memory.current")
if not limit:
    limit = text("/sys/fs/cgroup/memory/memory.limit_in_bytes")
    current = text("/sys/fs/cgroup/memory/memory.usage_in_bytes")
try:
    parsed_limit = int(limit)
    if parsed_limit < (1 << 60):
        info["memory_total"] = parsed_limit
except ValueError:
    pass
try:
    info["memory_used"] = int(current)
except ValueError:
    pass
if info["memory_total"] is None:
    info["memory_total"] = memory.get("MemTotal")
    available = memory.get("MemAvailable", memory.get("MemFree", 0))
    info["memory_used"] = max(0, (info["memory_total"] or 0) - available)

try:
    uptime = subprocess.run(
        ["ps", "-o", "etimes=", "-p", "1"],
        check=False,
        capture_output=True,
        text=True,
        timeout=1,
    ).stdout.strip()
    info["uptime"] = int(uptime) if uptime else None
except (OSError, ValueError, subprocess.TimeoutExpired):
    pass

try:
    output = subprocess.run(
        [
            "nvidia-smi",
            "--query-gpu=name,temperature.gpu,utilization.gpu,memory.total,memory.used,power.draw",
            "--format=csv,noheader,nounits",
        ],
        check=False,
        capture_output=True,
        text=True,
        timeout=2,
    ).stdout.strip().splitlines()
    if output:
        fields = [field.strip() for field in output[0].split(",")]
        if len(fields) == 6:
            info["gpu"] = {
                "name": fields[0],
                "temperature": number(fields[1]),
                "utilization": number(fields[2]),
                "memory_total": number(fields[3]),
                "memory_used": number(fields[4]),
                "power": number(fields[5]),
            }
except (FileNotFoundError, OSError, subprocess.TimeoutExpired):
    pass

print(json.dumps(info, ensure_ascii=False, separators=(",", ":")))
'''


def build_ssh_invocation(
    settings: dict[str, Any], remote_command: str
) -> tuple[list[str], dict[str, str]]:
    host = str(settings.get("remote_host", "")).strip()
    if not host or host.startswith("-") or any(char.isspace() for char in host):
        raise ValueError("SSH 主机或别名无效")

    arguments = [
        "ssh",
        "-o",
        "ConnectTimeout=4",
        "-o",
        "ConnectionAttempts=1",
        "-o",
        "ServerAliveInterval=4",
        "-o",
        "ServerAliveCountMax=1",
        "-o",
        "StrictHostKeyChecking=accept-new",
    ]
    password = load_secret(SSH_PASSWORD_SECRET)
    environment = dict(os.environ)
    if password:
        arguments.extend(
            [
                "-o",
                "BatchMode=no",
                "-o",
                "PreferredAuthentications=publickey,password,keyboard-interactive",
                "-o",
                "NumberOfPasswordPrompts=1",
            ]
        )
        environment.update(
            {
                "SSH_ASKPASS": str(APP_DIR / "monitor.py"),
                "SSH_ASKPASS_REQUIRE": "force",
                "MONITOR_ASKPASS_SECRET": SSH_PASSWORD_SECRET,
                "DISPLAY": environment.get("DISPLAY", ":0"),
            }
        )
    else:
        arguments.extend(["-o", "BatchMode=yes"])

    user = str(settings.get("remote_user", "")).strip()
    if user:
        if user.startswith("-") or any(char.isspace() for char in user):
            raise ValueError("SSH 用户名无效")
        arguments.extend(["-l", user])
    port = int(settings.get("remote_port", 0) or 0)
    if port:
        arguments.extend(["-p", str(port)])
    identity_file = str(settings.get("remote_identity_file", "")).strip()
    if identity_file:
        arguments.extend(["-i", str(Path(identity_file).expanduser())])
    arguments.extend([host, remote_command])
    return arguments, environment


def run_remote_command(
    settings: dict[str, Any], remote_command: str, timeout: float = 7
) -> subprocess.CompletedProcess[str]:
    arguments, environment = build_ssh_invocation(settings, remote_command)
    return subprocess.run(
        arguments,
        check=False,
        stdin=subprocess.DEVNULL,
        capture_output=True,
        text=True,
        timeout=timeout,
        env=environment,
        start_new_session=True,
    )


def remote_error_message(stderr: str) -> tuple[str, str]:
    lowered = stderr.lower()
    if "permission denied" in lowered or "authentication" in lowered:
        return "auth_error", "认证失败，请检查 SSH 账号、密码或私钥"
    if "host key verification failed" in lowered:
        return "auth_error", "主机密钥校验失败"
    if any(
        marker in lowered
        for marker in (
            "connection refused",
            "connection timed out",
            "no route to host",
            "could not resolve hostname",
            "connection closed",
        )
    ):
        return "offline", "已关机或网络不可达"
    return "error", "SSH 状态读取失败"


class RemoteMachineMonitor:
    def __init__(self) -> None:
        self._previous_cpu_usage: float | None = None
        self._previous_time: float | None = None
        self._previous_target = ""

    def sample(self, settings: dict[str, Any] | None = None) -> dict[str, Any]:
        current_settings = settings or load_settings()
        if not current_settings.get("remote_enabled", True):
            return {"state": "disabled", "message": "远程监控已关闭"}

        target = "|".join(
            str(current_settings.get(key, ""))
            for key in ("remote_host", "remote_user", "remote_port")
        )
        if target != self._previous_target:
            self._previous_cpu_usage = None
            self._previous_time = None
            self._previous_target = target

        command = (
            "monitor_python=$(command -v python3 || command -v python || "
            "printf /root/miniconda3/bin/python); "
            f"exec \"$monitor_python\" -c {shlex.quote(REMOTE_METRICS_SCRIPT)}"
        )
        try:
            result = run_remote_command(current_settings, command)
        except ValueError as exc:
            return {"state": "error", "message": str(exc)}
        except subprocess.TimeoutExpired:
            return {"state": "offline", "message": "连接超时，已关机或网络不可达"}
        except (FileNotFoundError, OSError):
            return {"state": "error", "message": "本机 SSH 客户端不可用"}

        if result.returncode != 0:
            state, message = remote_error_message(result.stderr)
            self._previous_cpu_usage = None
            self._previous_time = None
            return {"state": state, "message": message}
        try:
            payload = json.loads(result.stdout.strip().splitlines()[-1])
            if not isinstance(payload, dict):
                raise ValueError
        except (IndexError, TypeError, ValueError, json.JSONDecodeError):
            return {"state": "error", "message": "开发机返回了无法识别的数据"}

        now = time.monotonic()
        cpu_usage = None
        raw_usage = payload.get("cpu_usage_usec")
        quota = payload.get("cpu_quota")
        if (
            self._previous_cpu_usage is not None
            and self._previous_time is not None
            and isinstance(raw_usage, (int, float))
            and isinstance(quota, (int, float))
            and quota > 0
        ):
            elapsed = max(0.1, now - self._previous_time)
            cpu_usage = min(
                100.0,
                max(
                    0.0,
                    (raw_usage - self._previous_cpu_usage)
                    / 1_000_000
                    / elapsed
                    / quota
                    * 100.0,
                ),
            )
        self._previous_cpu_usage = (
            float(raw_usage) if isinstance(raw_usage, (int, float)) else None
        )
        self._previous_time = now
        payload.update({"state": "online", "message": "在线", "cpu_usage": cpu_usage})
        return payload


def shutdown_remote_machine(settings: dict[str, Any]) -> tuple[bool, str]:
    try:
        result = run_remote_command(settings, "/usr/bin/shutdown", timeout=10)
    except ValueError as exc:
        return False, str(exc)
    except subprocess.TimeoutExpired:
        return False, "关机命令响应超时，请稍后检查实例状态"
    except (FileNotFoundError, OSError):
        return False, "无法启动本机 SSH 客户端"
    if result.returncode == 0:
        return True, "关机命令已发送，正在等待实例停止"
    if result.returncode == 255 and any(
        marker in result.stderr.lower()
        for marker in ("closed by remote host", "connection to ")
    ):
        return True, "关机命令已发送，SSH 连接已由开发机关闭"
    _state, message = remote_error_message(result.stderr)
    return False, message


def power_on_autodl_instance(settings: dict[str, Any]) -> tuple[bool, str]:
    instance_uuid = str(settings.get("remote_instance_uuid", "")).strip()
    token = load_secret(AUTODL_TOKEN_SECRET)
    if not instance_uuid:
        return False, "请先在设置中填写 AutoDL 实例 UUID"
    if not token:
        return False, "请先在设置中保存 AutoDL Authorization Token"

    api_type = str(settings.get("remote_api_type", "auto"))
    if api_type == "auto":
        api_type = "pro" if instance_uuid.startswith("pro-") else "standard"
    if api_type == "pro":
        endpoint = "https://api.autodl.com/api/v1/dev/instance/pro/power_on"
    else:
        endpoint = "https://www.autodl.com/api/v1/instance/power_on"

    body = json.dumps(
        {"instance_uuid": instance_uuid, "payload": "gpu"}
    ).encode("utf-8")
    request = Request(
        endpoint,
        data=body,
        method="POST",
        headers={
            "Authorization": token,
            "Content-Type": "application/json;charset=UTF-8",
            "Accept": "application/json",
        },
    )
    try:
        with urlopen(request, timeout=12) as response:
            response_body = response.read().decode("utf-8", errors="replace")
        payload = json.loads(response_body)
    except HTTPError as exc:
        return False, f"AutoDL API 拒绝请求（HTTP {exc.code}）"
    except URLError:
        return False, "无法连接 AutoDL API"
    except (OSError, ValueError, json.JSONDecodeError):
        return False, "AutoDL API 返回了无法识别的数据"
    if not isinstance(payload, dict):
        return False, "AutoDL API 返回了无法识别的数据"
    if payload.get("code") == "Success":
        return True, "开机请求已提交；启动 GPU 通常需要一点时间"
    message = str(payload.get("msg") or payload.get("code") or "未知错误")
    return False, f"AutoDL 开机失败：{message}"


def temperature_class(value: float | None) -> str:
    if value is None:
        return "muted"
    if value < 60:
        return "temp-normal"
    if value < 75:
        return "temp-warm"
    if value < 88:
        return "temp-hot"
    return "temp-critical"


def usage_class(
    value: float | None,
    warm: float = 70.0,
    hot: float = 85.0,
    critical: float = 95.0,
) -> str:
    if value is None:
        return "muted"
    if value < warm:
        return "usage-normal"
    if value < hot:
        return "usage-warm"
    if value < critical:
        return "usage-hot"
    return "usage-critical"


def format_temperature(value: float | None) -> str:
    return "—" if value is None else f"{value:.0f}°C"


def format_capacity(value: float | int) -> str:
    size = max(0.0, float(value))
    if size < 1024**2:
        return f"{size / 1024:.0f} KB"
    if size < 1024**3:
        return f"{size / 1024**2:.0f} MB"
    return f"{size / 1024**3:.1f} GB"


def format_percent(value: float | None) -> str:
    return "—" if value is None else f"{value:.0f}%"


def format_speed(bytes_per_second: float) -> str:
    value = max(0.0, bytes_per_second)
    if value < 1024:
        return f"{value:.0f} B/s"
    if value < 1024**2:
        return f"{value / 1024:.1f} KB/s"
    if value < 1024**3:
        return f"{value / 1024**2:.1f} MB/s"
    return f"{value / 1024**3:.2f} GB/s"


def format_network_rate(rx: float, tx: float) -> str:
    return f"↓ {format_speed(rx)}   ↑ {format_speed(tx)}"


def format_duration(seconds: float | int | None) -> str:
    if seconds is None:
        return "—"
    total = max(0, int(seconds))
    days, remainder = divmod(total, 86400)
    hours, remainder = divmod(remainder, 3600)
    minutes = remainder // 60
    if days:
        return f"{days}天 {hours}小时"
    if hours:
        return f"{hours}小时 {minutes}分"
    return f"{minutes}分钟"


def set_label_class(label: Gtk.Label, css_class: str) -> None:
    context = label.get_style_context()
    for class_name in STYLE_CLASSES:
        context.remove_class(class_name)
    context.add_class(css_class)


class TemperatureWidget(Gtk.Window):
    def __init__(self) -> None:
        super().__init__(title="桌面硬件监控")
        self._refreshing = False
        self._remote_refreshing = False
        self._remote_state = "unknown"
        self._value_labels: dict[str, Gtk.Label] = {}
        self._network_monitor = NetworkMonitor()
        self._performance_monitor = PerformanceMonitor()
        self._remote_monitor = RemoteMachineMonitor()
        self._opacity = float(load_settings()["opacity"])
        self._css_provider = Gtk.CssProvider()

        self.set_name("temperature-window")
        self.set_default_size(WINDOW_WIDTH, -1)
        self.set_resizable(False)
        self.set_decorated(False)
        self.set_skip_taskbar_hint(True)
        self.set_skip_pager_hint(True)
        self.set_accept_focus(False)
        self.set_keep_below(True)
        self.stick()
        self.set_type_hint(Gdk.WindowTypeHint.UTILITY)

        screen = self.get_screen()
        visual = screen.get_rgba_visual()
        if visual is not None and screen.is_composited():
            self.set_visual(visual)

        self._install_css()
        self._build_ui()
        self.connect("delete-event", lambda *_args: Gtk.main_quit())

        GLib.idle_add(self._position_window)
        GLib.timeout_add_seconds(REFRESH_SECONDS, self._request_refresh)
        GLib.timeout_add_seconds(
            REMOTE_REFRESH_SECONDS, self._request_remote_refresh
        )
        self._request_refresh()
        self._request_remote_refresh()

    def _install_css(self) -> None:
        css = f"""
            #temperature-window {{ background-color: transparent; }}
            #temperature-card {{
                background-color: rgba(15, 23, 42, {self._opacity:.2f});
                border: 1px solid rgba(148, 163, 184, 0.24);
                border-radius: 16px;
            }}
            .title {{ color: #f8fafc; font-size: 17px; font-weight: 700; }}
            .subtitle {{ color: #94a3b8; font-size: 11px; }}
            .section-title {{ color: #e2e8f0; font-size: 12px; font-weight: 700; }}
            .row-name {{ color: #cbd5e1; font-size: 12px; }}
            .row-value {{ font-size: 12px; font-weight: 700; }}
            .temp-normal {{ color: #5eead4; }}
            .temp-warm {{ color: #facc15; }}
            .temp-hot {{ color: #fb923c; }}
            .temp-critical {{ color: #fb7185; }}
            .network-direct {{ color: #7dd3fc; }}
            .network-proxy {{ color: #c4b5fd; }}
            .usage-normal {{ color: #a7f3d0; }}
            .usage-warm {{ color: #fde047; }}
            .usage-hot {{ color: #fb923c; }}
            .usage-critical {{ color: #fb7185; }}
            .muted {{ color: #94a3b8; }}
            .divider {{ background-color: rgba(148, 163, 184, 0.18); }}
            .footer {{ color: #64748b; font-size: 10px; }}
        """.encode("utf-8")
        self._css_provider.load_from_data(css)
        Gtk.StyleContext.add_provider_for_screen(
            self.get_screen(),
            self._css_provider,
            Gtk.STYLE_PROVIDER_PRIORITY_APPLICATION,
        )

    def _build_ui(self) -> None:
        card = Gtk.EventBox()
        card.set_name("temperature-card")
        card.add_events(Gdk.EventMask.BUTTON_PRESS_MASK)
        card.connect("button-press-event", self._on_button_press)
        self.add(card)

        content = Gtk.Box(orientation=Gtk.Orientation.VERTICAL, spacing=5)
        content.set_margin_top(16)
        content.set_margin_bottom(13)
        content.set_margin_start(18)
        content.set_margin_end(18)
        card.add(content)

        header = Gtk.Box(orientation=Gtk.Orientation.HORIZONTAL, spacing=8)
        title = Gtk.Label(label="硬件监控")
        title.set_xalign(0)
        title.get_style_context().add_class("title")
        header.pack_start(title, True, True, 0)

        self._status_dot = Gtk.Label(label="●")
        self._status_dot.get_style_context().add_class("temp-normal")
        header.pack_end(self._status_dot, False, False, 0)
        content.pack_start(header, False, False, 0)

        subtitle = Gtk.Label(label="Linux · 每 3 秒刷新")
        subtitle.set_xalign(0)
        subtitle.get_style_context().add_class("subtitle")
        content.pack_start(subtitle, False, False, 0)

        for section_name, rows in (
            (
                "CPU 处理器",
                (
                    ("cpu_temp", "温度"),
                    ("cpu_usage", "使用率"),
                    ("cpu_frequency", "频率 / 负载"),
                ),
            ),
            (
                "GPU 显卡",
                (
                    ("gpu_temp", "温度"),
                    ("gpu_usage", "核心"),
                    ("gpu_memory", "显存"),
                    ("gpu_power", "功耗 / 显存频率"),
                ),
            ),
            (
                "内存",
                (
                    ("memory", "物理内存"),
                    ("memory_available", "可用 / 缓存"),
                    ("swap", "交换空间"),
                ),
            ),
            (
                "存储",
                (
                    ("disk_capacity", "系统盘容量"),
                    ("disk_io", "实时读写"),
                    ("disk_status", "忙碌 / NVMe"),
                ),
            ),
            (
                "主板与散热",
                (
                    ("chipset", "芯片组温度"),
                    ("fan", "风扇模式"),
                ),
            ),
            (
                "网络",
                (
                    ("direct", "直连"),
                    ("proxy", "代理"),
                    ("wifi", "Wi-Fi 状态"),
                ),
            ),
        ):
            self._add_hardware_section(content, section_name, rows)

        self._add_remote_section(content)

        self._network_hint = Gtk.Label(label="正在识别代理核心")
        self._network_hint.set_xalign(0)
        self._network_hint.set_ellipsize(3)
        self._network_hint.get_style_context().add_class("footer")
        content.pack_start(self._network_hint, False, False, 0)

        self._updated_label = Gtk.Label(label="正在读取传感器")
        self._updated_label.set_xalign(1)
        self._updated_label.get_style_context().add_class("footer")
        content.pack_end(self._updated_label, False, False, 2)

    @staticmethod
    def _add_separator(content: Gtk.Box) -> None:
        separator = Gtk.Separator(orientation=Gtk.Orientation.HORIZONTAL)
        separator.get_style_context().add_class("divider")
        content.pack_start(separator, False, False, 4)

    def _add_hardware_section(
        self,
        content: Gtk.Box,
        title: str,
        rows: tuple[tuple[str, str], ...],
    ) -> None:
        self._add_separator(content)
        section_title = Gtk.Label(label=title)
        section_title.set_xalign(0)
        section_title.get_style_context().add_class("section-title")
        content.pack_start(section_title, False, False, 0)
        for key, display_name in rows:
            self._add_value_row(content, key, display_name)

    def _add_remote_section(self, content: Gtk.Box) -> None:
        self._add_separator(content)
        header = Gtk.Box(orientation=Gtk.Orientation.HORIZONTAL, spacing=7)
        self._remote_title = Gtk.Label(label="AutoDL 开发机")
        self._remote_title.set_xalign(0)
        self._remote_title.get_style_context().add_class("section-title")
        header.pack_start(self._remote_title, True, True, 0)
        content.pack_start(header, False, False, 0)

        for key, display_name in (
            ("remote_state", "连接状态"),
            ("remote_gpu", "GPU"),
            ("remote_compute", "CPU / 内存"),
            ("remote_storage", "存储"),
        ):
            self._add_value_row(content, key, display_name)

        self._remote_hint = Gtk.Label(label="正在连接开发机")
        self._remote_hint.set_xalign(0)
        self._remote_hint.set_line_wrap(True)
        self._remote_hint.get_style_context().add_class("footer")
        content.pack_start(self._remote_hint, False, False, 0)

    def _add_value_row(self, content: Gtk.Box, key: str, display_name: str) -> None:
        row = Gtk.Box(orientation=Gtk.Orientation.HORIZONTAL, spacing=12)
        name = Gtk.Label(label=display_name)
        name.set_xalign(0)
        name.set_size_request(96, 22)
        name.get_style_context().add_class("row-name")
        row.pack_start(name, False, False, 0)

        value = Gtk.Label(label="读取中…")
        value.set_xalign(1)
        value.get_style_context().add_class("row-value")
        value.get_style_context().add_class("muted")
        row.pack_end(value, True, True, 0)
        self._value_labels[key] = value
        content.pack_start(row, False, False, 0)

    def _position_window(self) -> bool:
        display = self.get_display()
        monitor = display.get_primary_monitor() or display.get_monitor(0)
        workarea = monitor.get_workarea()
        self.move(
            workarea.x + workarea.width - WINDOW_WIDTH - 28,
            workarea.y + 42,
        )
        return False

    def _request_refresh(self) -> bool:
        if self._refreshing:
            return True
        self._refreshing = True
        threading.Thread(target=self._read_in_background, daemon=True).start()
        return True

    def _read_in_background(self) -> None:
        try:
            snapshot = read_snapshot(
                self._network_monitor,
                self._performance_monitor,
            )
        except Exception as exc:  # Keep the widget alive if a sensor misbehaves.
            snapshot = {"error": str(exc)}
        GLib.idle_add(self._apply_snapshot, snapshot)

    def _request_remote_refresh(self) -> bool:
        if self._remote_refreshing:
            return True
        self._remote_refreshing = True
        threading.Thread(
            target=self._read_remote_in_background, daemon=True
        ).start()
        return True

    def _read_remote_in_background(self) -> None:
        try:
            snapshot = self._remote_monitor.sample()
        except Exception as exc:  # Keep local monitoring alive on remote failures.
            snapshot = {"state": "error", "message": str(exc)}
        GLib.idle_add(self._apply_remote_snapshot, snapshot)

    def _set_value(self, key: str, text: str, css_class: str = "muted") -> None:
        label = self._value_labels[key]
        set_label_class(label, css_class)
        label.set_text(text)

    def _reload_opacity(self) -> None:
        opacity = float(load_settings()["opacity"])
        if abs(opacity - self._opacity) < 0.005:
            return
        self._opacity = opacity
        self._install_css()

    def _apply_remote_snapshot(self, snapshot: dict[str, Any]) -> bool:
        self._remote_refreshing = False
        set_label_class(self._remote_hint, "muted")
        settings = load_settings()
        name = str(settings.get("remote_name") or "开发机")
        self._remote_title.set_text(name)
        state = str(snapshot.get("state", "error"))
        self._remote_state = state

        if state != "online":
            state_text = {
                "disabled": "未启用",
                "offline": "离线 / 不可达",
                "auth_error": "SSH 认证失败",
                "error": "连接异常",
            }.get(state, "正在连接")
            state_class = "muted" if state in {"disabled", "offline"} else "temp-hot"
            self._set_value("remote_state", state_text, state_class)
            for key in ("remote_gpu", "remote_compute", "remote_storage"):
                self._set_value(key, "—", "muted")
            self._remote_hint.set_text(str(snapshot.get("message", "等待重试")))
            return False

        hostname = str(snapshot.get("hostname") or settings.get("remote_host") or name)
        uptime = format_duration(snapshot.get("uptime"))
        self._set_value(
            "remote_state", f"在线 · {hostname} · {uptime}", "temp-normal"
        )

        gpu = snapshot.get("gpu")
        if isinstance(gpu, dict):
            gpu_usage = gpu.get("utilization")
            gpu_text = (
                f"{format_temperature(gpu.get('temperature'))}"
                f"  ·  {format_percent(gpu_usage)}"
            )
            memory_total = gpu.get("memory_total")
            memory_used = gpu.get("memory_used")
            if isinstance(memory_total, (int, float)) and isinstance(
                memory_used, (int, float)
            ):
                gpu_text += (
                    f"  ·  {memory_used / 1024:.1f}/{memory_total / 1024:.1f} GB"
                )
            if isinstance(gpu.get("power"), (int, float)):
                gpu_text += f"  ·  {gpu['power']:.0f} W"
            self._set_value("remote_gpu", gpu_text, usage_class(gpu_usage))
        else:
            self._set_value("remote_gpu", "未检测到 NVIDIA GPU", "muted")

        cpu_usage = snapshot.get("cpu_usage")
        cpu_quota = snapshot.get("cpu_quota")
        memory_total = snapshot.get("memory_total")
        memory_used = snapshot.get("memory_used")
        memory_percent = (
            memory_used / memory_total * 100.0
            if isinstance(memory_used, (int, float))
            and isinstance(memory_total, (int, float))
            and memory_total
            else None
        )
        compute_text = f"CPU {format_percent(cpu_usage)}"
        if isinstance(cpu_quota, (int, float)):
            compute_text += f" · {cpu_quota:g} 核"
        if isinstance(memory_used, (int, float)) and isinstance(
            memory_total, (int, float)
        ):
            compute_text += (
                f" · 内存 {format_capacity(memory_used)}/"
                f"{format_capacity(memory_total)}"
            )
        self._set_value(
            "remote_compute",
            compute_text,
            usage_class(max(value for value in (cpu_usage, memory_percent) if value is not None))
            if cpu_usage is not None or memory_percent is not None
            else "muted",
        )

        disk_parts: list[str] = []
        for label, key in (("系统", "disk_root"), ("数据", "disk_data")):
            disk = snapshot.get(key)
            if not isinstance(disk, dict) or not disk.get("total"):
                continue
            percent = disk["used"] / disk["total"] * 100.0
            disk_parts.append(
                f"{label} {format_capacity(disk['used'])}/{format_capacity(disk['total'])}"
                f" ({percent:.0f}%)"
            )
        self._set_value(
            "remote_storage",
            " · ".join(disk_parts) if disk_parts else "—",
            "network-direct" if disk_parts else "muted",
        )
        self._remote_hint.set_text(
            "远程数据每 8 秒刷新 · 电源控制位于硬件监控设置"
        )
        return False

    def _apply_snapshot(self, snapshot: dict[str, Any]) -> bool:
        self._refreshing = False
        self._reload_opacity()
        if "error" in snapshot:
            self._updated_label.set_text("传感器读取失败，稍后重试")
            return False

        cpu_temperature = snapshot["cpu"]
        cores = snapshot["cpu_cores"]
        cpu_text = format_temperature(cpu_temperature)
        if cores:
            cpu_text += f"  ·  核心 {min(cores):.0f}–{max(cores):.0f}°C"
        self._set_value("cpu_temp", cpu_text, temperature_class(cpu_temperature))

        cpu_usage = snapshot.get("cpu_usage")
        cpu_iowait = snapshot.get("cpu_iowait")
        cpu_usage_text = format_percent(cpu_usage)
        if cpu_iowait is not None:
            cpu_usage_text += f"  ·  I/O 等待 {cpu_iowait:.1f}%"
        self._set_value("cpu_usage", cpu_usage_text, usage_class(cpu_usage))

        frequency = snapshot.get("cpu_frequency")
        peak_frequency = snapshot.get("cpu_peak_frequency")
        load_1m = snapshot.get("load_1m")
        logical_cpus = snapshot.get("logical_cpus", 1)
        if frequency is None:
            frequency_text = "频率 —"
        else:
            frequency_text = f"{frequency:.2f} GHz"
            if peak_frequency is not None and peak_frequency - frequency > 0.15:
                frequency_text += f"  ·  峰值 {peak_frequency:.2f}"
        if load_1m is not None:
            frequency_text += f"  ·  负载 {load_1m:.1f}/{logical_cpus}"
        load_percent = (
            min(100.0, load_1m / logical_cpus * 100.0)
            if load_1m is not None
            else None
        )
        self._set_value(
            "cpu_frequency", frequency_text, usage_class(load_percent)
        )

        gpu = snapshot["gpu_metrics"]
        gpu_temperature = gpu["temperature"]
        self._set_value(
            "gpu_temp",
            format_temperature(gpu_temperature),
            temperature_class(gpu_temperature),
        )
        gpu_usage = gpu["utilization"]
        gpu_usage_text = format_percent(gpu_usage)
        if gpu["graphics_clock"] is not None:
            gpu_usage_text += f"  ·  {gpu['graphics_clock']:.0f} MHz"
        self._set_value("gpu_usage", gpu_usage_text, usage_class(gpu_usage))

        gpu_memory_total = gpu["memory_total"]
        gpu_memory_used = gpu["memory_used"]
        if gpu_memory_total and gpu_memory_used is not None:
            gpu_memory_percent = gpu_memory_used / gpu_memory_total * 100.0
            gpu_memory_text = (
                f"{gpu_memory_used:.0f} MB / {gpu_memory_total / 1024:.1f} GB"
                f"  ·  {gpu_memory_percent:.0f}%"
            )
        else:
            gpu_memory_percent = None
            gpu_memory_text = "—"
        if gpu["memory_utilization"] is not None:
            gpu_memory_text += f"  ·  带宽 {gpu['memory_utilization']:.0f}%"
        self._set_value(
            "gpu_memory", gpu_memory_text, usage_class(gpu_memory_percent)
        )

        gpu_power_text = (
            f"{gpu['power']:.1f} W" if gpu["power"] is not None else "—"
        )
        if gpu["memory_clock"] is not None:
            gpu_power_text += f"  ·  {gpu['memory_clock']:.0f} MHz"
        self._set_value("gpu_power", gpu_power_text, "muted")

        memory_total = snapshot.get("memory_total", 0)
        memory_used = snapshot.get("memory_used", 0)
        memory_percent = memory_used / memory_total * 100.0 if memory_total else None
        memory_text = (
            f"{format_capacity(memory_used)} / {format_capacity(memory_total)}"
            f"  ·  {format_percent(memory_percent)}"
        )
        self._set_value("memory", memory_text, usage_class(memory_percent))
        self._set_value(
            "memory_available",
            f"{format_capacity(snapshot.get('memory_available', 0))}"
            f"  /  {format_capacity(snapshot.get('memory_cached', 0))}",
            "muted",
        )

        swap_total = snapshot.get("swap_total", 0)
        swap_used = snapshot.get("swap_used", 0)
        swap_percent = swap_used / swap_total * 100.0 if swap_total else 0.0
        swap_text = (
            f"{format_capacity(swap_used)} / {format_capacity(swap_total)}"
            f"  ·  {swap_percent:.0f}%"
            if swap_total
            else "未启用"
        )
        self._set_value("swap", swap_text, usage_class(swap_percent))

        disk_total = snapshot.get("disk_total", 0)
        disk_used = snapshot.get("disk_used", 0)
        disk_percent = disk_used / disk_total * 100.0 if disk_total else None
        disk_capacity_text = (
            f"{format_capacity(disk_used)} / {format_capacity(disk_total)}"
            f"  ·  {format_percent(disk_percent)}"
        )
        self._set_value(
            "disk_capacity", disk_capacity_text, usage_class(disk_percent)
        )
        self._set_value(
            "disk_io",
            f"读 {format_speed(snapshot.get('disk_read', 0.0))}"
            f"  ·  写 {format_speed(snapshot.get('disk_write', 0.0))}",
            "network-direct",
        )
        disk_busy = snapshot.get("disk_busy")
        disk_status_text = f"{format_percent(disk_busy)}"
        if snapshot.get("ssd") is not None:
            disk_status_text += f"  ·  NVMe {format_temperature(snapshot['ssd'])}"
        self._set_value("disk_status", disk_status_text, usage_class(disk_busy))

        chipset = snapshot["chipset"]
        self._set_value(
            "chipset", format_temperature(chipset), temperature_class(chipset)
        )

        fan = snapshot["fan"]
        self._set_value(
            "fan", fan, "temp-normal" if "全速" in fan else "muted"
        )
        self._set_value(
            "direct",
            format_network_rate(snapshot["direct_rx"], snapshot["direct_tx"]),
            "network-direct",
        )
        self._set_value(
            "proxy",
            format_network_rate(snapshot["proxy_rx"], snapshot["proxy_tx"]),
            "network-proxy" if snapshot["proxy_active"] else "muted",
        )
        wifi_temperature = snapshot.get("wifi")
        wifi_signal = snapshot.get("wifi_signal")
        wifi_quality = snapshot.get("wifi_quality")
        wifi_parts: list[str] = []
        if wifi_signal is not None:
            wifi_parts.append(f"{wifi_signal:.0f} dBm")
        if wifi_quality is not None:
            wifi_parts.append(f"信号 {wifi_quality:.0f}%")
        if wifi_temperature is not None:
            wifi_parts.append(format_temperature(wifi_temperature))
        self._set_value(
            "wifi",
            "  ·  ".join(wifi_parts) if wifi_parts else "—",
            temperature_class(wifi_temperature),
        )
        proxy_name = snapshot["proxy_name"]
        interface = snapshot["interface"]
        self._network_hint.set_text(f"网卡 {interface} · 代理核心 {proxy_name}")

        temperatures = [
            snapshot[key]
            for key in ("cpu", "gpu", "ssd", "chipset", "wifi")
            if snapshot[key] is not None
        ]
        hottest = max(temperatures) if temperatures else None
        set_label_class(self._status_dot, temperature_class(hottest))

        now = GLib.DateTime.new_now_local()
        self._updated_label.set_text(f"更新于 {now.format('%H:%M:%S')}")
        return False

    def _on_button_press(
        self, _widget: Gtk.Widget, event: Gdk.EventButton
    ) -> bool:
        if event.button == 1:
            self.begin_move_drag(
                event.button, int(event.x_root), int(event.y_root), event.time
            )
            return True
        if event.button == 3:
            menu = Gtk.Menu()
            settings_item = Gtk.MenuItem(label="打开控制面板")
            settings_item.connect("activate", lambda *_args: launch_control_panel())
            menu.append(settings_item)
            refresh_item = Gtk.MenuItem(label="立即刷新")
            refresh_item.connect(
                "activate",
                lambda *_args: (
                    self._request_refresh(),
                    self._request_remote_refresh(),
                ),
            )
            menu.append(refresh_item)
            close_item = Gtk.MenuItem(label="关闭小组件")
            close_item.connect("activate", lambda *_args: Gtk.main_quit())
            menu.append(close_item)
            menu.show_all()
            menu.popup_at_pointer(event)
            return True
        return False


def systemctl_user(*arguments: str) -> subprocess.CompletedProcess[str]:
    return subprocess.run(
        ["systemctl", "--user", *arguments],
        check=False,
        capture_output=True,
        text=True,
        timeout=5,
    )


def service_is_active() -> bool:
    try:
        return systemctl_user("is-active", "--quiet", SERVICE_NAME).returncode == 0
    except (FileNotFoundError, OSError, subprocess.TimeoutExpired):
        return False


def service_is_enabled() -> bool:
    try:
        return systemctl_user("is-enabled", "--quiet", SERVICE_NAME).returncode == 0
    except (FileNotFoundError, OSError, subprocess.TimeoutExpired):
        return False


class SettingsWindow(Gtk.ApplicationWindow):
    def __init__(self, application: Gtk.Application) -> None:
        super().__init__(application=application, title="硬件监控设置")
        self.set_default_size(600, 690)
        self.set_resizable(True)
        self.set_position(Gtk.WindowPosition.CENTER)
        self.set_icon_name(APP_ICON)
        self._syncing = True
        self._settings_remote_refreshing = False
        self._settings_remote_action_in_progress = False
        self._settings_remote_state = "unknown"
        self._settings_remote_monitor = RemoteMachineMonitor()

        outer = Gtk.Box(orientation=Gtk.Orientation.VERTICAL, spacing=14)
        outer.set_margin_top(20)
        outer.set_margin_bottom(16)
        outer.set_margin_start(22)
        outer.set_margin_end(22)
        self.add(outer)

        header = Gtk.Box(orientation=Gtk.Orientation.HORIZONTAL, spacing=16)
        icon = Gtk.Image.new_from_icon_name(APP_ICON, Gtk.IconSize.DIALOG)
        header.pack_start(icon, False, False, 0)
        heading = Gtk.Box(orientation=Gtk.Orientation.VERTICAL, spacing=3)
        title = Gtk.Label(label="桌面硬件监控")
        title.set_xalign(0)
        title.set_markup("<span size='x-large' weight='bold'>桌面硬件监控</span>")
        heading.pack_start(title, False, False, 0)
        description = Gtk.Label(label="本机与远程开发机状态、连接和电源控制")
        description.set_xalign(0)
        heading.pack_start(description, False, False, 0)
        header.pack_start(heading, True, True, 0)
        outer.pack_start(header, False, False, 0)

        notebook = Gtk.Notebook()
        notebook.set_scrollable(True)
        notebook.append_page(self._build_local_settings_page(), Gtk.Label(label="本机"))
        notebook.append_page(
            self._build_remote_settings_page(), Gtk.Label(label="开发机")
        )
        outer.pack_start(notebook, True, True, 0)

        self._status_label = Gtk.Label()
        self._status_label.set_xalign(0)
        self._status_label.set_line_wrap(True)
        self._status_label.get_style_context().add_class("dim-label")
        outer.pack_end(self._status_label, False, False, 0)

        self._syncing = False
        self._sync_service_switches()
        GLib.timeout_add_seconds(2, self._sync_service_switches)
        GLib.timeout_add_seconds(
            REMOTE_REFRESH_SECONDS, self._request_settings_remote_refresh
        )
        self._request_settings_remote_refresh()

    @staticmethod
    def _page_box() -> Gtk.Box:
        page = Gtk.Box(orientation=Gtk.Orientation.VERTICAL, spacing=18)
        page.set_margin_top(20)
        page.set_margin_bottom(20)
        page.set_margin_start(16)
        page.set_margin_end(16)
        return page

    def _build_local_settings_page(self) -> Gtk.Widget:
        page = self._page_box()
        self._running_switch = self._add_switch_row(
            page,
            "显示桌面小组件",
            "立即开启或关闭右上角的监控面板",
            self._on_running_state_set,
        )
        self._autostart_switch = self._add_switch_row(
            page,
            "登录后自动启动",
            "每次进入桌面时自动显示小组件",
            self._on_autostart_state_set,
        )

        fan_box = Gtk.Box(orientation=Gtk.Orientation.VERTICAL, spacing=7)
        fan_header = Gtk.Box(orientation=Gtk.Orientation.HORIZONTAL, spacing=12)
        fan_name = Gtk.Label(label="风扇模式")
        fan_name.set_xalign(0)
        fan_header.pack_start(fan_name, True, True, 0)
        self._fan_combo = Gtk.ComboBoxText()
        self._fan_combo.append("auto", "自动 / 低温停转")
        self._fan_combo.append("smart", "智能增强 65–75°C")
        self._fan_combo.append("full", "全速")
        self._fan_combo.set_active_id(str(load_settings().get("fan_mode", "auto")))
        self._fan_combo.connect("changed", self._on_fan_mode_changed)
        fan_header.pack_end(self._fan_combo, False, False, 0)
        fan_box.pack_start(fan_header, False, False, 0)
        fan_note = Gtk.Label(
            label="自动模式保留固件温控与过热保护；不提供不安全的强制停转。"
        )
        fan_note.set_xalign(0)
        fan_note.set_line_wrap(True)
        fan_note.get_style_context().add_class("dim-label")
        fan_box.pack_start(fan_note, False, False, 0)
        page.pack_start(fan_box, False, False, 0)

        opacity_box = Gtk.Box(orientation=Gtk.Orientation.VERTICAL, spacing=8)
        opacity_header = Gtk.Box(orientation=Gtk.Orientation.HORIZONTAL, spacing=8)
        opacity_name = Gtk.Label(label="背景透明度")
        opacity_name.set_xalign(0)
        opacity_header.pack_start(opacity_name, True, True, 0)
        self._opacity_value = Gtk.Label()
        opacity_header.pack_end(self._opacity_value, False, False, 0)
        opacity_box.pack_start(opacity_header, False, False, 0)
        self._opacity_scale = Gtk.Scale.new_with_range(
            Gtk.Orientation.HORIZONTAL, 25, 95, 1
        )
        self._opacity_scale.set_draw_value(False)
        self._opacity_scale.set_value(float(load_settings()["opacity"]) * 100)
        self._opacity_scale.connect("value-changed", self._on_opacity_changed)
        opacity_box.pack_start(self._opacity_scale, False, False, 0)
        page.pack_start(opacity_box, False, False, 0)
        self._update_opacity_label()

        note = Gtk.Label(
            label=(
                "网速说明：代理速度按本机代理进程的外连统计；直连速度为物理网卡总流量减去代理流量。"
            )
        )
        note.set_xalign(0)
        note.set_line_wrap(True)
        note.get_style_context().add_class("dim-label")
        page.pack_start(note, False, False, 0)
        return page

    def _build_remote_settings_page(self) -> Gtk.Widget:
        settings = load_settings()
        scrolled = Gtk.ScrolledWindow()
        scrolled.set_policy(Gtk.PolicyType.NEVER, Gtk.PolicyType.AUTOMATIC)
        page = self._page_box()
        scrolled.add(page)

        self._remote_enabled_switch = self._add_switch_row(
            page,
            "显示并监控开发机",
            "通过 SSH 每 8 秒读取一次远程硬件状态",
            self._on_remote_enabled_state_set,
        )
        self._remote_enabled_switch.set_active(
            bool(settings.get("remote_enabled", True))
        )

        power_frame = Gtk.Frame(label="开发机电源控制")
        power_box = Gtk.Box(orientation=Gtk.Orientation.VERTICAL, spacing=10)
        power_box.set_margin_top(12)
        power_box.set_margin_bottom(12)
        power_box.set_margin_start(14)
        power_box.set_margin_end(14)
        power_frame.add(power_box)

        power_header = Gtk.Box(orientation=Gtk.Orientation.HORIZONTAL, spacing=12)
        self._settings_remote_state_label = Gtk.Label(label="正在检查 SSH 状态…")
        self._settings_remote_state_label.set_xalign(0)
        self._settings_remote_state_label.set_line_wrap(True)
        power_header.pack_start(
            self._settings_remote_state_label, True, True, 0
        )
        self._settings_power_on = Gtk.Button(label="开机")
        self._settings_power_on.set_sensitive(False)
        self._settings_power_on.get_style_context().add_class("suggested-action")
        self._settings_power_on.connect("clicked", self._on_settings_power_on)
        power_header.pack_end(self._settings_power_on, False, False, 0)
        self._settings_power_off = Gtk.Button(label="关机")
        self._settings_power_off.set_sensitive(False)
        self._settings_power_off.get_style_context().add_class("destructive-action")
        self._settings_power_off.connect("clicked", self._on_settings_power_off)
        power_header.pack_end(self._settings_power_off, False, False, 0)
        power_box.pack_start(power_header, False, False, 0)

        power_note = Gtk.Label(
            label="开机会开始计费，关机会终止远程任务；执行前均会再次确认。"
        )
        power_note.set_xalign(0)
        power_note.set_line_wrap(True)
        power_note.get_style_context().add_class("dim-label")
        power_box.pack_start(power_note, False, False, 0)
        page.pack_start(power_frame, False, False, 0)

        grid = Gtk.Grid(column_spacing=12, row_spacing=10)
        grid.set_hexpand(True)
        self._remote_entries: dict[str, Gtk.Entry] = {}
        fields = (
            ("remote_name", "显示名称", "例如：AutoDL 开发机", False),
            ("remote_host", "SSH 主机/别名", "例如：autodl-4090", False),
            ("remote_user", "SSH 用户名", "留空则使用 ~/.ssh/config", False),
            ("remote_port", "SSH 端口", "留空则使用 ~/.ssh/config", False),
            ("remote_identity_file", "私钥路径", "留空则使用 ~/.ssh/config", False),
            ("ssh_password", "SSH 密码", "留空则保留密钥环中的密码", True),
            ("remote_instance_uuid", "AutoDL 实例 UUID", "开机 API 所需", False),
            ("autodl_token", "Authorization Token", "留空则保留密钥环中的 Token", True),
        )
        for row, (key, label_text, placeholder, secret) in enumerate(fields):
            label = Gtk.Label(label=label_text)
            label.set_xalign(0)
            grid.attach(label, 0, row, 1, 1)
            entry = Gtk.Entry()
            entry.set_hexpand(True)
            entry.set_placeholder_text(placeholder)
            entry.set_visibility(not secret)
            if not secret:
                value = settings.get(key, "")
                entry.set_text(str(value or ""))
            self._remote_entries[key] = entry
            grid.attach(entry, 1, row, 1, 1)
        page.pack_start(grid, False, False, 0)

        api_row = Gtk.Box(orientation=Gtk.Orientation.HORIZONTAL, spacing=12)
        api_label = Gtk.Label(label="AutoDL API 类型")
        api_label.set_xalign(0)
        api_row.pack_start(api_label, True, True, 0)
        self._remote_api_combo = Gtk.ComboBoxText()
        self._remote_api_combo.append("auto", "自动识别")
        self._remote_api_combo.append("standard", "普通容器实例")
        self._remote_api_combo.append("pro", "容器实例 Pro")
        self._remote_api_combo.set_active_id(str(settings.get("remote_api_type", "auto")))
        api_row.pack_end(self._remote_api_combo, False, False, 0)
        page.pack_start(api_row, False, False, 0)

        self._credential_state = Gtk.Label()
        self._credential_state.set_xalign(0)
        self._credential_state.get_style_context().add_class("dim-label")
        page.pack_start(self._credential_state, False, False, 0)
        self._update_credential_state()

        note = Gtk.Label(
            label=(
                "用户名、端口和私钥留空时会沿用 ~/.ssh/config。密码和 Token 只保存在 GNOME 系统密钥环。"
                "关机通过 SSH 执行 /usr/bin/shutdown；开机必须配置实例 UUID 与 AutoDL Token。"
            )
        )
        note.set_xalign(0)
        note.set_line_wrap(True)
        note.get_style_context().add_class("dim-label")
        page.pack_start(note, False, False, 0)

        buttons = Gtk.Box(orientation=Gtk.Orientation.HORIZONTAL, spacing=10)
        clear_button = Gtk.Button(label="清除已存密码与 Token")
        clear_button.connect("clicked", self._on_clear_remote_credentials)
        buttons.pack_start(clear_button, False, False, 0)
        save_button = Gtk.Button(label="保存并测试 SSH")
        save_button.get_style_context().add_class("suggested-action")
        save_button.connect("clicked", self._on_save_remote_settings)
        buttons.pack_end(save_button, False, False, 0)
        page.pack_start(buttons, False, False, 0)
        return scrolled

    def _add_switch_row(
        self,
        parent: Gtk.Box,
        title: str,
        description: str,
        callback: Any,
    ) -> Gtk.Switch:
        row = Gtk.Box(orientation=Gtk.Orientation.HORIZONTAL, spacing=16)
        text_box = Gtk.Box(orientation=Gtk.Orientation.VERTICAL, spacing=2)
        title_label = Gtk.Label(label=title)
        title_label.set_xalign(0)
        description_label = Gtk.Label(label=description)
        description_label.set_xalign(0)
        description_label.get_style_context().add_class("dim-label")
        text_box.pack_start(title_label, False, False, 0)
        text_box.pack_start(description_label, False, False, 0)
        row.pack_start(text_box, True, True, 0)
        switch = Gtk.Switch()
        switch.set_valign(Gtk.Align.CENTER)
        switch.connect("state-set", callback)
        row.pack_end(switch, False, False, 0)
        parent.pack_start(row, False, False, 0)
        return switch

    def _on_running_state_set(self, _switch: Gtk.Switch, state: bool) -> bool:
        if not self._syncing:
            self._run_service_action("start" if state else "stop")
        return False

    def _on_autostart_state_set(self, _switch: Gtk.Switch, state: bool) -> bool:
        if not self._syncing:
            self._run_service_action("enable" if state else "disable")
        return False

    def _on_remote_enabled_state_set(
        self, _switch: Gtk.Switch, state: bool
    ) -> bool:
        if not self._syncing:
            save_settings({"remote_enabled": state})
            self._status_label.set_text("开发机监控设置已更新")
            self._request_settings_remote_refresh()
        return False

    def _request_settings_remote_refresh(self) -> bool:
        if self._settings_remote_refreshing:
            return True
        self._settings_remote_refreshing = True

        def worker() -> None:
            try:
                snapshot = self._settings_remote_monitor.sample()
            except Exception as exc:
                snapshot = {"state": "error", "message": str(exc)}
            GLib.idle_add(self._apply_settings_remote_snapshot, snapshot)

        threading.Thread(target=worker, daemon=True).start()
        return True

    def _apply_settings_remote_snapshot(
        self, snapshot: dict[str, Any]
    ) -> bool:
        self._settings_remote_refreshing = False
        state = str(snapshot.get("state", "error"))
        self._settings_remote_state = state
        settings = load_settings()
        configured_for_power_on = bool(
            str(settings.get("remote_instance_uuid", "")).strip()
            and load_secret(AUTODL_TOKEN_SECRET)
        )

        if state == "online":
            hostname = str(
                snapshot.get("hostname")
                or settings.get("remote_host")
                or "开发机"
            )
            state_text = f"在线 · {hostname}"
        else:
            state_text = {
                "disabled": "远程监控未启用",
                "offline": "离线 / 不可达",
                "auth_error": "SSH 认证失败",
                "error": "连接异常",
            }.get(state, "正在检查状态")
            message = str(snapshot.get("message", ""))
            if message and message not in state_text:
                state_text += f" · {message}"
        self._settings_remote_state_label.set_text(state_text)

        if not self._settings_remote_action_in_progress:
            self._settings_power_off.set_sensitive(state == "online")
            self._settings_power_on.set_sensitive(
                state == "offline" and configured_for_power_on
            )
        self._settings_power_on.set_tooltip_text(
            "通过 AutoDL API 启动 GPU 实例"
            if configured_for_power_on
            else "请先保存 AutoDL 实例 UUID 和 Authorization Token"
        )
        self._settings_power_off.set_tooltip_text(
            "通过 SSH 发送 AutoDL 平台关机命令"
        )
        return False

    def _confirm_settings_remote_action(self, action: str) -> bool:
        powering_on = action == "power_on"
        dialog = Gtk.MessageDialog(
            transient_for=self,
            modal=True,
            message_type=(
                Gtk.MessageType.QUESTION
                if powering_on
                else Gtk.MessageType.WARNING
            ),
            buttons=Gtk.ButtonsType.CANCEL,
            text="确认启动开发机？" if powering_on else "确认关闭开发机？",
        )
        dialog.format_secondary_text(
            "AutoDL GPU 实例启动后会开始计费。"
            if powering_on
            else "关机会终止开发机上的所有运行任务；平台完成关机后，按量 GPU 实例才停止计费。"
        )
        dialog.add_button("开机" if powering_on else "关机", Gtk.ResponseType.OK)
        response = dialog.run()
        dialog.destroy()
        return response == Gtk.ResponseType.OK

    def _on_settings_power_on(self, _button: Gtk.Button) -> None:
        if self._confirm_settings_remote_action("power_on"):
            self._start_settings_remote_action("power_on")

    def _on_settings_power_off(self, _button: Gtk.Button) -> None:
        if self._confirm_settings_remote_action("power_off"):
            self._start_settings_remote_action("power_off")

    def _start_settings_remote_action(self, action: str) -> None:
        if self._settings_remote_action_in_progress:
            return
        self._settings_remote_action_in_progress = True
        self._settings_power_on.set_sensitive(False)
        self._settings_power_off.set_sensitive(False)
        self._settings_remote_state_label.set_text(
            "正在提交开机请求…" if action == "power_on" else "正在发送关机命令…"
        )

        def worker() -> None:
            settings = load_settings()
            if action == "power_on":
                success, message = power_on_autodl_instance(settings)
            else:
                success, message = shutdown_remote_machine(settings)
            GLib.idle_add(
                self._finish_settings_remote_action, success, message
            )

        threading.Thread(target=worker, daemon=True).start()

    def _finish_settings_remote_action(
        self, _success: bool, message: str
    ) -> bool:
        self._settings_remote_action_in_progress = False
        self._settings_remote_state_label.set_text(message)
        GLib.timeout_add_seconds(
            3, lambda: (self._request_settings_remote_refresh(), False)[1]
        )
        return False

    def _on_save_remote_settings(self, _button: Gtk.Button) -> None:
        values = {
            key: entry.get_text().strip()
            for key, entry in self._remote_entries.items()
        }
        host = values["remote_host"]
        if not host or host.startswith("-") or any(char.isspace() for char in host):
            self._status_label.set_text("SSH 主机/别名不能为空，且不能包含空格")
            return
        port_text = values["remote_port"]
        try:
            port = int(port_text) if port_text else 0
        except ValueError:
            self._status_label.set_text("SSH 端口必须是数字")
            return
        if port and not 1 <= port <= 65535:
            self._status_label.set_text("SSH 端口必须在 1–65535 之间")
            return

        save_settings(
            {
                "remote_enabled": self._remote_enabled_switch.get_active(),
                "remote_name": values["remote_name"] or "开发机",
                "remote_host": host,
                "remote_user": values["remote_user"],
                "remote_port": port,
                "remote_identity_file": values["remote_identity_file"],
                "remote_instance_uuid": values["remote_instance_uuid"],
                "remote_api_type": self._remote_api_combo.get_active_id() or "auto",
            }
        )

        secret_errors: list[str] = []
        if values["ssh_password"]:
            if not store_secret(
                SSH_PASSWORD_SECRET,
                values["ssh_password"],
                "桌面硬件监控：开发机 SSH 密码",
            ):
                secret_errors.append("SSH 密码")
            self._remote_entries["ssh_password"].set_text("")
        if values["autodl_token"]:
            if not store_secret(
                AUTODL_TOKEN_SECRET,
                values["autodl_token"],
                "桌面硬件监控：AutoDL Authorization Token",
            ):
                secret_errors.append("AutoDL Token")
            self._remote_entries["autodl_token"].set_text("")
        self._update_credential_state()
        if secret_errors:
            self._status_label.set_text(
                f"连接设置已保存，但系统密钥环未能保存：{'、'.join(secret_errors)}"
            )
            return

        self._status_label.set_text("设置已保存，正在测试 SSH…")

        def worker() -> None:
            snapshot = RemoteMachineMonitor().sample(load_settings())
            state = snapshot.get("state")
            if state == "online":
                message = f"SSH 连接成功：{snapshot.get('hostname', host)}"
            else:
                message = f"SSH 测试失败：{snapshot.get('message', '未知错误')}"
            GLib.idle_add(
                self._finish_remote_connection_test, snapshot, message
            )

        threading.Thread(target=worker, daemon=True).start()

    def _finish_remote_connection_test(
        self, snapshot: dict[str, Any], message: str
    ) -> bool:
        self._apply_settings_remote_snapshot(snapshot)
        self._status_label.set_text(message)
        return False

    def _on_clear_remote_credentials(self, _button: Gtk.Button) -> None:
        clear_secret(SSH_PASSWORD_SECRET)
        clear_secret(AUTODL_TOKEN_SECRET)
        self._remote_entries["ssh_password"].set_text("")
        self._remote_entries["autodl_token"].set_text("")
        self._update_credential_state()
        self._status_label.set_text("密钥环中的 SSH 密码和 AutoDL Token 已清除")
        self._request_settings_remote_refresh()

    def _update_credential_state(self) -> None:
        password_state = "已保存" if load_secret(SSH_PASSWORD_SECRET) else "未保存"
        token_state = "已保存" if load_secret(AUTODL_TOKEN_SECRET) else "未保存"
        self._credential_state.set_text(
            f"密钥环状态：SSH 密码 {password_state} · AutoDL Token {token_state}"
        )

    def _run_service_action(self, action: str) -> None:
        def worker() -> None:
            try:
                result = systemctl_user(action, SERVICE_NAME)
                message = "设置已应用" if result.returncode == 0 else "操作失败"
            except (FileNotFoundError, OSError, subprocess.TimeoutExpired):
                message = "无法连接用户服务管理器"
            GLib.idle_add(self._finish_service_action, message)

        threading.Thread(target=worker, daemon=True).start()

    def _finish_service_action(self, message: str) -> bool:
        self._status_label.set_text(message)
        self._sync_service_switches()
        return False

    def _sync_service_switches(self) -> bool:
        self._syncing = True
        self._running_switch.set_active(service_is_active())
        self._autostart_switch.set_active(service_is_enabled())
        self._syncing = False
        return True

    def _on_opacity_changed(self, scale: Gtk.Scale) -> None:
        opacity = scale.get_value() / 100.0
        save_settings({"opacity": opacity})
        self._update_opacity_label()
        self._status_label.set_text("透明度将在 3 秒内更新")

    def _update_opacity_label(self) -> None:
        self._opacity_value.set_text(f"{self._opacity_scale.get_value():.0f}%")

    def _on_fan_mode_changed(self, combo: Gtk.ComboBoxText) -> None:
        mode = combo.get_active_id()
        if mode not in {"auto", "smart", "full"}:
            return
        save_settings({"fan_mode": mode})
        self._status_label.set_text("风扇模式将在 3 秒内生效")


class ControlApplication(Gtk.Application):
    def __init__(self) -> None:
        super().__init__(application_id=APP_ID, flags=Gio.ApplicationFlags.FLAGS_NONE)
        self.window: SettingsWindow | None = None

    def do_activate(self) -> None:
        if self.window is None:
            self.window = SettingsWindow(self)
        self.window.show_all()
        self.window.present()


def launch_control_panel() -> None:
    try:
        subprocess.Popen(
            [sys.executable, str(APP_DIR / "monitor.py"), "--settings"],
            stdin=subprocess.DEVNULL,
            stdout=subprocess.DEVNULL,
            stderr=subprocess.DEVNULL,
            start_new_session=True,
        )
    except OSError:
        pass


def acquire_single_instance_lock() -> Any | None:
    runtime_dir = Path(os.environ.get("XDG_RUNTIME_DIR", f"/tmp/runtime-{os.getuid()}"))
    runtime_dir.mkdir(parents=True, exist_ok=True)
    lock_file = (runtime_dir / "desktop-hardware-monitor.lock").open("w")
    try:
        fcntl.flock(lock_file, fcntl.LOCK_EX | fcntl.LOCK_NB)
    except BlockingIOError:
        lock_file.close()
        return None
    return lock_file


def run_widget() -> int:
    instance_lock = acquire_single_instance_lock()
    if instance_lock is None:
        return 0
    signal.signal(signal.SIGTERM, lambda *_args: Gtk.main_quit())
    widget = TemperatureWidget()
    widget.show_all()
    Gtk.main()
    instance_lock.close()
    return 0


def main() -> int:
    askpass_secret = os.environ.get("MONITOR_ASKPASS_SECRET")
    if askpass_secret:
        sys.stdout.write(load_secret(askpass_secret))
        return 0

    parser = argparse.ArgumentParser(description="Desktop hardware monitor")
    mode = parser.add_mutually_exclusive_group()
    mode.add_argument("--widget", action="store_true", help="show desktop widget")
    mode.add_argument("--settings", action="store_true", help="open control panel")
    mode.add_argument(
        "--probe-remote",
        action="store_true",
        help="read configured remote machine metrics once",
    )
    arguments = parser.parse_args()
    if arguments.widget:
        return run_widget()
    if arguments.probe_remote:
        snapshot = RemoteMachineMonitor().sample()
        print(json.dumps(snapshot, ensure_ascii=False, indent=2))
        return 0 if snapshot.get("state") == "online" else 1
    application = ControlApplication()
    return application.run([sys.argv[0]])


if __name__ == "__main__":
    raise SystemExit(main())
