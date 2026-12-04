from __future__ import annotations

import os
import platform
import shutil
import sqlite3
import time
from datetime import datetime
from pathlib import Path
from typing import Any, Dict

from app.config import APP_VERSION, DB_PATH

try:
    import psutil  # type: ignore
except ImportError:
    psutil = None

APP_START_TIME = time.time()


def _format_duration(seconds: float) -> str:
    total = int(max(0, seconds))
    days, rem = divmod(total, 86400)
    hours, rem = divmod(rem, 3600)
    minutes, secs = divmod(rem, 60)
    parts = []
    if days:
        parts.append(f"{days}天")
    if hours or days:
        parts.append(f"{hours}小时")
    parts.append(f"{minutes}分钟")
    if not days and not hours:
        parts.append(f"{secs}秒")
    return " ".join(parts)


def _format_bytes(size: int) -> str:
    val = float(size)
    for unit in ("B", "KB", "MB", "GB", "TB"):
        if val < 1024 or unit == "TB":
            return f"{val:.1f} {unit}" if unit != "B" else f"{int(val)} B"
        val /= 1024
    return f"{size} B"


def _read_linux_meminfo() -> Dict[str, Any]:
    try:
        info: Dict[str, int] = {}
        with open("/proc/meminfo", "r", encoding="utf-8") as f:
            for line in f:
                parts = line.split(":")
                if len(parts) == 2:
                    key = parts[0].strip()
                    val = int(parts[1].strip().split()[0]) * 1024
                    info[key] = val
        total = info.get("MemTotal", 0)
        avail = info.get("MemAvailable", info.get("MemFree", 0))
        used = max(0, total - avail)
        pct = round(used / total * 100, 1) if total else 0.0
        return {"total": total, "used": used, "percent": pct}
    except OSError:
        return {"total": 0, "used": 0, "percent": 0.0}


def collect_server_metrics(conn: sqlite3.Connection, db_path: Path | None = None) -> Dict[str, Any]:
    target_db = db_path or DB_PATH
    now = time.time()

    if psutil is not None:
        cpu_percent = round(psutil.cpu_percent(interval=0.15), 1)
        cpu_count = psutil.cpu_count(logical=True) or os.cpu_count() or 1
        vm = psutil.virtual_memory()
        mem_total = vm.total
        mem_used = vm.used
        mem_percent = round(vm.percent, 1)
        try:
            proc_mem = psutil.Process(os.getpid()).memory_info().rss
        except Exception:
            proc_mem = 0
        try:
            boot_uptime = _format_duration(now - psutil.boot_time())
        except Exception:
            boot_uptime = "未知"
        try:
            load_avg = os.getloadavg()
            load_str = f"{load_avg[0]:.2f} / {load_avg[1]:.2f} / {load_avg[2]:.2f}"
        except (AttributeError, OSError):
            load_str = "Windows 宿主机不适用"
    else:
        cpu_percent = 0.0
        cpu_count = os.cpu_count() or 1
        mem = _read_linux_meminfo()
        mem_total = mem["total"]
        mem_used = mem["used"]
        mem_percent = mem["percent"]
        proc_mem = 0
        boot_uptime = "未安装 psutil"
        try:
            load_avg = os.getloadavg()
            load_str = f"{load_avg[0]:.2f} / {load_avg[1]:.2f} / {load_avg[2]:.2f}"
        except (AttributeError, OSError):
            load_str = "未安装 psutil"

    disk_target = str(target_db.parent if target_db.parent.exists() else Path.cwd())
    disk = shutil.disk_usage(disk_target)
    disk_percent = round(disk.used / disk.total * 100, 1) if disk.total else 0.0

    db_size = target_db.stat().st_size if target_db.exists() else 0
    wal_path = Path(f"{target_db}-wal")
    if wal_path.exists():
        db_size += wal_path.stat().st_size

    user_count = conn.execute("SELECT COUNT(*) FROM users WHERE is_admin = 0").fetchone()[0]
    active_user_count = conn.execute(
        "SELECT COUNT(*) FROM users WHERE is_admin = 0 AND is_active = 1"
    ).fetchone()[0]
    record_count = conn.execute("SELECT COUNT(*) FROM leave_records WHERE status = 'active'").fetchone()[0]
    session_count = conn.execute(
        "SELECT COUNT(*) FROM user_sessions WHERE expires_at > datetime('now', 'localtime')"
    ).fetchone()[0]

    return {
        "cpu_percent": cpu_percent,
        "cpu_count": cpu_count,
        "load_avg": load_str,
        "mem_percent": mem_percent,
        "mem_used_text": _format_bytes(mem_used),
        "mem_total_text": _format_bytes(mem_total),
        "proc_mem_text": _format_bytes(proc_mem) if proc_mem else "未知",
        "disk_percent": disk_percent,
        "disk_used_text": _format_bytes(disk.used),
        "disk_total_text": _format_bytes(disk.total),
        "db_size_text": _format_bytes(db_size),
        "app_uptime": _format_duration(now - APP_START_TIME),
        "boot_uptime": boot_uptime,
        "os_info": f"{platform.system()} {platform.release()} ({platform.machine()})",
        "python_version": platform.python_version(),
        "app_version": APP_VERSION,
        "server_time": datetime.now().strftime("%Y-%m-%d %H:%M:%S"),
        "user_count": user_count,
        "active_user_count": active_user_count,
        "record_count": record_count,
        "session_count": session_count,
    }
