"""Recolección de información del sistema.

psutil abstrae la mayoría de las diferencias entre sistemas operativos, pero
algunos datos se obtienen de forma distinta en cada uno. Esas diferencias
están marcadas con comentarios "[Windows]" / "[Linux]":

- Nombre del procesador: registro de Windows vs /proc/cpuinfo en Linux.
- Versión del SO: platform.win32_ver() vs /etc/os-release.
- Disco principal: la unidad del sistema (C:\\) vs la raíz (/).
- Identificador de la máquina: MachineGuid del registro vs /etc/machine-id.
"""
from __future__ import annotations

import getpass
import hashlib
import os
import platform
import socket
import subprocess
import time
import uuid
from pathlib import Path

import psutil

from . import AGENT_VERSION

SYSTEM = platform.system()  # "Windows", "Linux", "Darwin"
IS_WINDOWS = SYSTEM == "Windows"
IS_LINUX = SYSTEM == "Linux"

# Sistemas de archivos virtuales de Linux que no son discos reales
_PSEUDO_FS = {"squashfs", "tmpfs", "devtmpfs", "overlay", "proc", "sysfs", "devfs", "autofs"}


# ---------------------------------------------------------------------------
# Identificación del sistema operativo (Módulo 1)
# ---------------------------------------------------------------------------
def os_info() -> dict:
    info = {
        "family": SYSTEM,
        "release": platform.release(),
        "version": platform.version(),
        "arch": platform.machine(),
        "bits": platform.architecture()[0],
        "python": platform.python_version(),
        "path_separator": os.sep,
        "line_ending": "CRLF" if os.linesep == "\r\n" else "LF",
    }
    if IS_WINDOWS:
        # [Windows] win32_ver() -> (release, version, csd, ptype)
        release, version, csd, _ = platform.win32_ver()
        try:
            build = int(version.split(".")[-1])
        except ValueError:
            build = 0
        if release == "10" and build >= 22000:  # Windows 11 sigue reportando "10" en versiones viejas de Python
            release = "11"
        edition = platform.win32_edition() or ""
        info.update(pretty_name=f"Windows {release} {edition}".strip(), build=version,
                    edition=edition, service_pack=csd or None, kernel=f"NT {version}",
                    source="platform.win32_ver() + registro de Windows")
    elif IS_LINUX:
        # [Linux] /etc/os-release define la distribución; uname el kernel
        try:
            osr = platform.freedesktop_os_release()
        except OSError:
            osr = {}
        info.update(pretty_name=osr.get("PRETTY_NAME") or f"Linux {platform.release()}",
                    distro_id=osr.get("ID"), distro_version=osr.get("VERSION_ID"),
                    kernel=platform.release(), source="/etc/os-release + uname")
    elif SYSTEM == "Darwin":
        info.update(pretty_name=f"macOS {platform.mac_ver()[0]}", kernel=platform.release(), source="mac_ver()")
    else:
        info["pretty_name"] = f"{SYSTEM} {platform.release()}"
    return info


def cpu_model() -> str:
    if IS_WINDOWS:
        # [Windows] El nombre comercial del CPU está en el registro
        try:
            import winreg
            key = winreg.OpenKey(winreg.HKEY_LOCAL_MACHINE, r"HARDWARE\DESCRIPTION\System\CentralProcessor\0")
            return str(winreg.QueryValueEx(key, "ProcessorNameString")[0]).strip()
        except OSError:
            pass
    elif IS_LINUX:
        # [Linux] El kernel lo expone en el pseudo-archivo /proc/cpuinfo
        try:
            for line in Path("/proc/cpuinfo").read_text(errors="ignore").splitlines():
                key, _, value = line.partition(":")
                if key.strip() in ("model name", "Hardware", "Model"):
                    return value.strip()
        except OSError:
            pass
    elif SYSTEM == "Darwin":
        try:
            return subprocess.check_output(["sysctl", "-n", "machdep.cpu.brand_string"], text=True).strip()
        except Exception:
            pass
    return platform.processor() or "Desconocido"


def raw_machine_id() -> str:
    if IS_WINDOWS:
        # [Windows] GUID único de la instalación
        try:
            import winreg
            key = winreg.OpenKey(winreg.HKEY_LOCAL_MACHINE, r"SOFTWARE\Microsoft\Cryptography",
                                 0, winreg.KEY_READ | winreg.KEY_WOW64_64KEY)
            return str(winreg.QueryValueEx(key, "MachineGuid")[0])
        except OSError:
            pass
    elif IS_LINUX:
        # [Linux] Identificador generado por systemd al instalar
        for p in ("/etc/machine-id", "/var/lib/dbus/machine-id"):
            try:
                value = Path(p).read_text().strip()
                if value:
                    return value
            except OSError:
                pass
    return f"{uuid.getnode():012x}"  # respaldo: dirección MAC


def machine_id(home: Path) -> str:
    """Hash del ID de la máquina + carpeta del agente (no expone el ID real)."""
    return hashlib.sha256(f"{raw_machine_id()}|{home.resolve()}".encode()).hexdigest()


def main_disk_path() -> str:
    if IS_WINDOWS:
        return os.environ.get("SystemDrive", "C:") + "\\"  # [Windows] unidad del sistema
    return "/"  # [Linux] raíz del árbol de directorios


def disks() -> list[dict]:
    result, seen = [], set()
    for part in psutil.disk_partitions(all=False):
        if part.fstype in _PSEUDO_FS or part.mountpoint.startswith(("/snap", "/var/lib/docker")):
            continue
        if IS_WINDOWS and ("cdrom" in part.opts or not part.fstype):
            continue  # lectores de CD/DVD vacíos
        if part.device in seen:
            continue
        try:
            u = psutil.disk_usage(part.mountpoint)
        except (PermissionError, OSError):
            continue
        seen.add(part.device)
        result.append({"device": part.device, "mountpoint": part.mountpoint, "fstype": part.fstype,
                       "total": u.total, "used": u.used, "free": u.free, "percent": u.percent})
    return result


def network() -> list[dict]:
    stats = psutil.net_if_stats()
    result = []
    for name, addrs in psutil.net_if_addrs().items():
        st = stats.get(name)
        iface = {"name": name, "is_up": bool(st and st.isup), "speed_mbps": st.speed if st else None,
                 "mtu": st.mtu if st else None, "ipv4": [], "ipv6": [], "mac": None}
        for a in addrs:
            if a.family == socket.AF_INET:
                iface["ipv4"].append({"address": a.address, "netmask": a.netmask})
            elif a.family == socket.AF_INET6:
                iface["ipv6"].append(a.address.split("%")[0])
            elif a.family == psutil.AF_LINK:
                iface["mac"] = a.address.replace("-", ":").lower()
        result.append(iface)
    return result


def system_info(home: Path) -> dict:
    freq = psutil.cpu_freq()
    vm, sw = psutil.virtual_memory(), psutil.swap_memory()
    return {
        "hostname": socket.gethostname(),
        "user": getpass.getuser(),
        "agent_version": AGENT_VERSION,
        "os": os_info(),
        "cpu": {"model": cpu_model(), "physical_cores": psutil.cpu_count(logical=False),
                "logical_cores": psutil.cpu_count(logical=True),
                "max_mhz": round(freq.max or freq.current) if freq else None},
        "ram": {"total": vm.total},
        "swap": {"total": sw.total},
        "disks": disks(),
        "network": network(),
        "boot_time": psutil.boot_time(),
        "folders": {"shared": str(home / "compartido"), "received": str(home / "recibidos")},
    }


# ---------------------------------------------------------------------------
# Monitorización de recursos (Módulo 2)
# ---------------------------------------------------------------------------
class MetricsSampler:
    """Calcula métricas; las tasas de red se obtienen comparando dos lecturas."""

    def __init__(self) -> None:
        psutil.cpu_percent(interval=None)  # la primera lectura siempre es 0: la "cebamos"
        psutil.cpu_percent(interval=None, percpu=True)
        self._last_net = self._net_totals()
        self._last_t = time.monotonic()

    @staticmethod
    def _net_totals() -> tuple[int, int]:
        sent = recv = 0
        for name, c in psutil.net_io_counters(pernic=True).items():
            if name == "lo" or name.lower().startswith("loopback"):
                continue
            sent += c.bytes_sent
            recv += c.bytes_recv
        return sent, recv

    def sample(self) -> dict:
        now = time.monotonic()
        sent, recv = self._net_totals()
        dt = max(now - self._last_t, 1e-3)
        up = max(sent - self._last_net[0], 0) / dt
        down = max(recv - self._last_net[1], 0) / dt
        self._last_net, self._last_t = (sent, recv), now

        vm, sw = psutil.virtual_memory(), psutil.swap_memory()
        try:
            main = psutil.disk_usage(main_disk_path())
            main_pct = main.percent
        except OSError:
            main_pct = None
        data = {
            "cpu_percent": psutil.cpu_percent(interval=None),
            "cpu_per_core": psutil.cpu_percent(interval=None, percpu=True),
            "ram": {"total": vm.total, "used": vm.total - vm.available, "available": vm.available,
                    "percent": vm.percent},
            "swap": {"total": sw.total, "used": sw.used, "percent": sw.percent},
            "disk_main": main_disk_path(),
            "disk_main_percent": main_pct,
            "disks": disks(),
            "net": {"up_bps": round(up), "down_bps": round(down), "bytes_sent": sent, "bytes_recv": recv},
            "process_count": len(psutil.pids()),
            "uptime_seconds": int(time.time() - psutil.boot_time()),
        }
        if not IS_WINDOWS:
            data["load_avg"] = [round(x, 2) for x in os.getloadavg()]
        return data


# ---------------------------------------------------------------------------
# Procesos activos (Módulo 3)
# ---------------------------------------------------------------------------
def processes() -> dict:
    """Lista de procesos con CPU %, memoria y usuario.

    El % de CPU de un proceso requiere dos mediciones separadas en el tiempo,
    por eso se toma una primera lectura, se espera medio segundo y se lee de
    nuevo. Se divide entre el número de núcleos para que 100 % signifique
    "todo el equipo" (igual que el Administrador de tareas de Windows).

    En Windows, sin privilegios de administrador no se puede leer el usuario
    de los procesos del sistema: psutil lanza AccessDenied y aquí lo
    reportamos como null.
    """
    ncpu = psutil.cpu_count(logical=True) or 1
    procs = []
    for p in psutil.process_iter():
        try:
            p.cpu_percent(None)
            procs.append(p)
        except (psutil.NoSuchProcess, psutil.AccessDenied):
            pass
    time.sleep(0.5)
    result, denied = [], 0
    for p in procs:
        try:
            with p.oneshot():
                d = p.as_dict(attrs=["pid", "ppid", "name", "username", "status", "num_threads",
                                     "memory_info", "create_time"], ad_value=None)
                cpu = p.cpu_percent(None)
        except (psutil.NoSuchProcess, psutil.ZombieProcess):
            continue
        except psutil.AccessDenied:
            denied += 1
            continue
        mem = d.pop("memory_info")
        d["memory_rss"] = mem.rss if mem else None
        d["cpu_percent"] = round(cpu / ncpu, 1)
        if d["username"] is None:
            denied += 1
        result.append(d)
    result.sort(key=lambda x: (x["cpu_percent"] or 0, x["memory_rss"] or 0), reverse=True)
    return {"processes": result, "count": len(result), "access_denied": denied,
            "total_memory": psutil.virtual_memory().total, "os_family": SYSTEM}


# ---------------------------------------------------------------------------
# Carpeta compartida (Módulo 4)
# ---------------------------------------------------------------------------
def list_shared(shared_dir: Path) -> dict:
    files = []
    for entry in sorted(shared_dir.iterdir(), key=lambda e: e.name.lower()):
        if entry.is_file() and not entry.name.startswith("."):
            st = entry.stat()
            files.append({"name": entry.name, "size": st.st_size, "modified": st.st_mtime})
    return {"folder": str(shared_dir), "files": files}
