"""The system check: is this computer healthy enough to run Vulcan right now?

Say "system check" (typed or spoken) or press Run system check in the HUD's System Monitor.
It looks at CPU, RAM, the workspace disk, temperatures, the drives' health (SMART / NVMe
figures where they can be read, and drive or hardware errors in the system log of the last
24 hours) and Ollama. Everything here only reads: no file is written, no setting changed, no
model called. Commands that need admin rights (smartctl on most systems) are tried as the
user, and when they're refused the check says so instead of asking for more rights.

Linux (the ThinkPad) and Windows both work; each check reports "unknown" with a reason when
the computer doesn't offer what it needs. Every outside command has a short timeout, so a
whole check takes a few seconds at most.
"""

import json
import os
import re
import shutil
import subprocess
import sys
import time
import urllib.error
import urllib.request
from collections.abc import Callable
from dataclasses import asdict, dataclass, field
from pathlib import Path
from typing import Any

try:  # A dependency of Vulcan, but the check still runs (with less in it) without it.
    import psutil
except ImportError:  # pragma: no cover - depends on the environment
    psutil = None

OK, WARN, BAD, UNKNOWN = "ok", "warn", "bad", "unknown"
_RANK = {OK: 0, UNKNOWN: 1, WARN: 2, BAD: 3}

COMMAND_TIMEOUT_S = 8.0
OLLAMA_TIMEOUT_S = 2.0
# How far back the system log is searched for drive and hardware errors.
LOG_HOURS = 24
# At most this many log lines are shown per check.
MAX_LOG_LINES = 5

# Kernel log lines that point at a failing drive, its connection or the hardware (Linux).
LINUX_ERROR_PATTERNS = re.compile(
    r"nvme\S*.*(timeout|reset|abort|error|controller is down|failed|disabl)"
    r"|I/O error|blk_update_request|critical medium error|EXT4-fs error|BTRFS error"
    r"|XFS.*(corrupt|error)|ata\d+.*(error|failed|exception|hard resetting)"
    r"|Hardware Error|mce: |\bAER\b.*(error|Uncorrect)|PCIe Bus Error",
    re.IGNORECASE,
)
# Windows System log sources for the same (disk 7/51/153, stornvme 11/129, Ntfs 55/98,
# WHEA hardware errors, Kernel-Power 41: restarted without shutting down cleanly).
WINDOWS_PROVIDERS = "disk|stornvme|storahci|nvme|Ntfs|WHEA|Kernel-Power|volmgr|iaStor"


@dataclass
class Check:
    id: str
    name: str
    status: str
    summary: str
    details: list[str] = field(default_factory=list)


def _run(args: list[str], timeout: float = COMMAND_TIMEOUT_S) -> subprocess.CompletedProcess[str]:
    """Runs a read-only command without a console window. Raises OSError when it's missing
    and subprocess.TimeoutExpired when it hangs."""
    return subprocess.run(
        args,
        capture_output=True,
        text=True,
        timeout=timeout,
        creationflags=getattr(subprocess, "CREATE_NO_WINDOW", 0),
        encoding="utf-8",
        errors="replace",
    )


def _powershell(script: str) -> Any:
    """Runs a PowerShell script that prints JSON and returns it parsed (None on no output)."""
    result = _run(["powershell", "-NoProfile", "-NonInteractive", "-Command", script])
    out = result.stdout.strip()
    if not out:
        return None
    return json.loads(out)


def _gb(n: float) -> str:
    return f"{n / 1024**3:.1f} GB"


# --- CPU, RAM, disk, temperatures ---


def check_cpu() -> Check:
    if psutil is None:
        return Check("cpu", "CPU", UNKNOWN, "psutil isn't installed (pip install -e .)")
    pct = psutil.cpu_percent(interval=0.5)
    cores = psutil.cpu_count() or 1
    details = [f"{cores} logical cores"]
    if hasattr(os, "getloadavg"):
        one, five, _ = os.getloadavg()
        details.append(f"load {one:.1f} (1 min), {five:.1f} (5 min)")
    status = BAD if pct >= 97 else WARN if pct >= 85 else OK
    note = " (replies will be slow)" if status != OK else ""
    return Check("cpu", "CPU", status, f"{pct:.0f}% busy{note}", details)


def check_ram() -> Check:
    if psutil is None:
        return Check("ram", "RAM", UNKNOWN, "psutil isn't installed (pip install -e .)")
    mem = psutil.virtual_memory()
    details = [f"{_gb(mem.total - mem.available)} used of {_gb(mem.total)}"]
    try:
        details.append(f"Vulcan itself: {_gb(psutil.Process().memory_info().rss)}")
        swap = psutil.swap_memory()
        if swap.total:
            details.append(f"swap {swap.percent:.0f}% used")
    except Exception:
        pass
    available_gb = mem.available / 1024**3
    status = BAD if available_gb < 0.5 else WARN if available_gb < 1.5 or mem.percent >= 90 else OK
    return Check(
        "ram", "RAM", status, f"{_gb(mem.available)} free ({mem.percent:.0f}% used)", details
    )


def check_disk(workspace: str) -> Check:
    path = workspace if os.path.isdir(workspace) else os.getcwd()
    try:
        usage = shutil.disk_usage(path)
    except OSError as e:
        return Check("disk", "Disk space", UNKNOWN, f"can't read it: {e}")
    free_pct = usage.free / usage.total * 100 if usage.total else 0
    free_gb = usage.free / 1024**3
    status = BAD if free_gb < 1 or free_pct < 2 else WARN if free_gb < 5 or free_pct < 10 else OK
    return Check(
        "disk",
        "Disk space",
        status,
        f"{_gb(usage.free)} free ({free_pct:.0f}%)",
        [f"the drive with Vulcan's workspace ({path}), {_gb(usage.total)} in all"],
    )


def check_temperatures() -> Check:
    reader = getattr(psutil, "sensors_temperatures", None) if psutil is not None else None
    if reader is None:
        reason = "Windows doesn't report them without extra tools" if os.name == "nt" else ""
        return Check("temps", "Temperatures", UNKNOWN, reason or "not reported on this system")
    try:
        sensors = reader()
    except Exception as e:
        return Check("temps", "Temperatures", UNKNOWN, f"can't read them: {e}")
    if not sensors:
        return Check("temps", "Temperatures", UNKNOWN, "no sensors reported")
    status, details, hottest = OK, [], None
    for chip, entries in sensors.items():
        if not entries:
            continue
        top = max(entries, key=lambda t: t.current or 0)
        label = f"{chip}{f' {top.label}' if top.label else ''}"
        high = top.high if top.high and top.high > 0 else None
        critical = top.critical if top.critical and top.critical > 0 else None
        if critical and top.current >= critical:
            level = BAD
        elif (high and top.current >= high) or (not high and top.current >= 90):
            level = WARN
        else:
            level = OK
        if _RANK[level] > _RANK[status]:
            status = level
        details.append(f"{label}: {top.current:.0f}°C" + (f" (high {high:.0f}°C)" if high else ""))
        if hottest is None or top.current > hottest[1]:
            hottest = (label, top.current)
    if hottest is None:
        return Check("temps", "Temperatures", UNKNOWN, "no readings")
    summary = f"hottest {hottest[1]:.0f}°C ({hottest[0]})"
    return Check("temps", "Temperatures", status, summary, details)


# --- drive health ---


def _smart_devices() -> list[str]:
    result = _run(["smartctl", "--scan", "-j"])
    data = json.loads(result.stdout or "{}")
    return [d["name"] for d in data.get("devices", []) if d.get("name")]


def smart_summary(data: dict[str, Any]) -> tuple[str, list[str]]:
    """Reads one drive's `smartctl -j -a` output: (status, details)."""
    name = data.get("model_name") or data.get("device", {}).get("name", "drive")
    details: list[str] = []
    status = OK
    passed = data.get("smart_status", {}).get("passed")
    if passed is False:
        status = BAD
        details.append(f"{name}: SMART says the drive is FAILING")
    nvme = data.get("nvme_smart_health_information_log")
    if nvme:
        warning = nvme.get("critical_warning", 0)
        media = nvme.get("media_errors", 0)
        log_entries = nvme.get("num_err_log_entries", 0)
        used = nvme.get("percentage_used", 0)
        spare = nvme.get("available_spare")
        spare_min = nvme.get("available_spare_threshold")
        if warning:
            status = BAD
            details.append(f"{name}: NVMe critical warning flag {warning}")
        if media:
            status = BAD
            details.append(f"{name}: {media} media (data) errors")
        if spare is not None and spare_min is not None and spare <= spare_min:
            status = BAD
            details.append(f"{name}: spare blocks at {spare}% (limit {spare_min}%)")
        if used >= 90 and status == OK:
            status = WARN
        parts = [
            f"{used}% worn",
            f"{nvme.get('temperature', '?')}°C",
            f"{log_entries} error log entries",
            f"{nvme.get('unsafe_shutdowns', 0)} unsafe shutdowns",
        ]
        details.append(f"{name}: " + ", ".join(parts))
    else:
        attributes = {
            a.get("id"): a.get("raw", {}).get("value", 0)
            for a in data.get("ata_smart_attributes", {}).get("table", [])
        }
        bad_sectors = sum(attributes.get(i, 0) or 0 for i in (5, 197, 198))
        if bad_sectors:
            status = max(status, WARN, key=_RANK.__getitem__)
            details.append(f"{name}: {bad_sectors} reallocated or pending sectors")
        elif passed is not None:
            details.append(f"{name}: SMART passed")
    return status, details


def _smartctl_check() -> tuple[str, list[str]] | None:
    """SMART figures through smartctl, or None when it isn't installed. Usually needs admin
    rights (root on Linux); then it says so."""
    if shutil.which("smartctl") is None:
        return None
    try:
        devices = _smart_devices()
    except (OSError, subprocess.TimeoutExpired, ValueError) as e:
        return UNKNOWN, [f"smartctl couldn't list the drives: {e}"]
    status, details = OK, []
    if not devices:
        return UNKNOWN, ["smartctl found no drives it may open (it usually needs admin rights)"]
    for device in devices:
        try:
            result = _run(["smartctl", "-j", "-a", device])
            data = json.loads(result.stdout or "{}")
        except (OSError, subprocess.TimeoutExpired, ValueError) as e:
            details.append(f"{device}: {e}")
            continue
        # Bit 1 of the exit status: the device couldn't be opened (usually no admin rights).
        if result.returncode & 2:
            return UNKNOWN, [
                "smartctl needs admin rights to read the drives"
                + (" (run Vulcan's check with sudo, or see MANUAL.md)" if os.name != "nt" else "")
            ]
        drive_status, drive_details = smart_summary(data)
        details += drive_details
        if _RANK[drive_status] > _RANK[status]:
            status = drive_status
    return status, details


def _read(path: Path) -> str:
    try:
        return path.read_text(encoding="utf-8", errors="replace").strip()
    except OSError:
        return ""


def aer_total(text: str) -> int:
    """The TOTAL_ERR_* count in a /sys/.../aer_dev_* file (0 when missing)."""
    for line in text.splitlines():
        if line.startswith("TOTAL_ERR"):
            try:
                return int(line.split()[-1])
            except ValueError:
                return 0
    return 0


def linux_nvme_drives(root: Path = Path("/sys/class/nvme")) -> tuple[str, list[str]]:
    """NVMe drives as the kernel sees them: model, firmware, state and PCIe error counts.
    Readable without root."""
    if not root.is_dir():
        return UNKNOWN, []
    status, details = OK, []
    for ctrl in sorted(root.iterdir()):
        model = _read(ctrl / "model") or ctrl.name
        firmware = _read(ctrl / "firmware_rev")
        state = _read(ctrl / "state") or "?"
        line = f"{model} (firmware {firmware or '?'}): {state}"
        if state not in ("live", "?"):
            status = BAD
        errors = {
            kind: aer_total(_read(ctrl / "device" / f"aer_dev_{kind}"))
            for kind in ("correctable", "nonfatal", "fatal")
        }
        if errors["fatal"] or errors["nonfatal"]:
            status = BAD
        elif errors["correctable"] and status == OK:
            status = WARN
        if any(errors.values()):
            line += (
                f", PCIe errors since boot: {errors['correctable']} corrected, "
                f"{errors['nonfatal'] + errors['fatal']} uncorrected"
            )
        details.append(line)
    return status, details


def linux_log_errors() -> tuple[str, list[str], int]:
    """Drive and hardware errors in the kernel log of the last LOG_HOURS hours (journalctl;
    on Ubuntu the first user may read it). (status, lines, count)."""
    result = _run(
        [
            "journalctl",
            "-k",
            "-p",
            "warning",
            "--since",
            f"-{LOG_HOURS}h",
            "--no-pager",
            "-o",
            "short",
        ]
    )
    # Without access, journalctl says so on stderr and shows nothing (or only the user's own
    # messages), which mustn't pass for "no errors".
    hint = result.stderr.lower()
    if "no journal files" in hint or "not seeing messages" in hint:
        raise OSError("no access to the kernel log (add your user to the adm group)")
    if result.returncode != 0 and not result.stdout:
        raise OSError(result.stderr.strip() or "journalctl failed")
    hits = [ln for ln in result.stdout.splitlines() if LINUX_ERROR_PATTERNS.search(ln)]
    status = OK if not hits else BAD if len(hits) >= 5 else WARN
    return status, hits[-MAX_LOG_LINES:], len(hits)


def windows_disks() -> tuple[str, list[str]]:
    """Windows' own view of each disk (Get-PhysicalDisk, no admin needed) and, when allowed,
    its reliability counters."""
    script = (
        "Get-PhysicalDisk | ForEach-Object { $r = $null; "
        "try { $r = $_ | Get-StorageReliabilityCounter -ErrorAction Stop } catch {}; "
        "[pscustomobject]@{ Name = $_.FriendlyName; Health = [string]$_.HealthStatus; "
        "Status = [string]($_.OperationalStatus -join ','); Media = [string]$_.MediaType; "
        "Temp = $r.Temperature; Wear = $r.Wear; ReadErr = $r.ReadErrorsUncorrected; "
        "WriteErr = $r.WriteErrorsUncorrected } } | ConvertTo-Json -Compress"
    )
    data = _powershell(script)
    disks = data if isinstance(data, list) else [data] if data else []
    status, details = OK, []
    for d in disks:
        health = d.get("Health") or "?"
        line = f"{d.get('Name')}: {health}, {d.get('Status') or '?'}"
        if health not in ("Healthy", "0"):
            status = BAD if health in ("Unhealthy", "2") else WARN
        extra = [
            f"{d['Temp']}°C" if d.get("Temp") else "",
            f"{d['Wear']}% worn" if d.get("Wear") is not None else "",
        ]
        errors = (d.get("ReadErr") or 0) + (d.get("WriteErr") or 0)
        if errors:
            status = BAD
            extra.append(f"{errors} uncorrected read/write errors")
        line += "".join(f", {x}" for x in extra if x)
        details.append(line)
    return status, details


def windows_log_errors() -> tuple[str, list[str], int]:
    """Drive, file system and hardware errors in the System event log of the last LOG_HOURS
    hours. (status, lines, count)."""
    script = (
        (
            "$since = (Get-Date).AddHours(-HOURS); "
            "$e = Get-WinEvent -FilterHashtable @{LogName='System'; Level=1,2,3; StartTime=$since} "
            "-MaxEvents 3000 -ErrorAction SilentlyContinue | "
            "Where-Object { $_.ProviderName -match 'PROVIDERS' }; "
            "@($e | ForEach-Object { [pscustomobject]@{ Time = $_.TimeCreated.ToString('ddd HH:mm'); "
            'Source = $_.ProviderName; Id = $_.Id; Text = (($_.Message -split "`n")[0]).Trim() } }) '
            "| ConvertTo-Json -Compress"
        )
        .replace("HOURS", str(LOG_HOURS))
        .replace("PROVIDERS", WINDOWS_PROVIDERS)
    )
    data = _powershell(script)
    events = data if isinstance(data, list) else [data] if data else []
    lines = [f"{e.get('Time')} {e.get('Source')} {e.get('Id')}: {e.get('Text')}" for e in events]
    status = OK if not events else BAD if len(events) >= 5 else WARN
    # Get-WinEvent lists the newest first.
    return status, lines[:MAX_LOG_LINES], len(events)


def check_drives() -> Check:
    """Drive health from every source this computer offers."""
    status, details, sources = UNKNOWN, [], []

    def merge(part_status: str, part_details: list[str], source: str) -> None:
        nonlocal status
        details.extend(part_details)
        if part_status == UNKNOWN:
            return
        sources.append(source)
        if status == UNKNOWN or _RANK[part_status] > _RANK[status]:
            status = part_status

    try:
        if os.name == "nt":
            merge(*windows_disks(), "Windows disk health")
        else:
            merge(*linux_nvme_drives(), "NVMe")
    except (OSError, subprocess.TimeoutExpired, ValueError) as e:
        details.append(f"couldn't read the drives: {e}")
    smart = _smartctl_check()
    if smart is not None:
        merge(*smart, "SMART")
    elif os.name != "nt":
        details.append("for SMART figures: sudo apt install smartmontools")
    if status == UNKNOWN:
        return Check("drives", "Drive health", UNKNOWN, "nothing readable here", details)
    summary = {OK: "no problems reported", WARN: "worth a look", BAD: "PROBLEM reported"}[status]
    return Check("drives", "Drive health", status, f"{summary} ({', '.join(sources)})", details)


def check_drive_log() -> Check:
    name = f"Drive errors (last {LOG_HOURS} h)"
    try:
        status, lines, count = windows_log_errors() if os.name == "nt" else linux_log_errors()
    except (OSError, subprocess.TimeoutExpired, ValueError) as e:
        return Check("drive_log", name, UNKNOWN, f"can't read the system log: {e}")
    if not count:
        return Check("drive_log", name, OK, "none in the system log")
    noun = "entry" if count == 1 else "entries"
    summary = f"{count} drive or hardware {noun} in the system log"
    return Check("drive_log", name, status, summary, lines)


# --- Ollama ---


def _get_json(url: str) -> Any:
    with urllib.request.urlopen(url, timeout=OLLAMA_TIMEOUT_S) as r:  # noqa: S310 (local)
        return json.loads(r.read().decode("utf-8"))


def check_ollama(ollama_url: str, model: str) -> Check:
    base = ollama_url.rstrip("/")
    try:
        version = _get_json(f"{base}/api/version").get("version", "?")
    except (OSError, urllib.error.URLError, ValueError) as e:
        return Check(
            "ollama", "Ollama", BAD, f"not answering at {base}", [str(e), "Start it: ollama serve"]
        )
    details = [f"version {version}"]
    status = OK
    try:
        installed = {m.get("name") for m in _get_json(f"{base}/api/tags").get("models", [])}
        if model and model not in installed and f"{model}:latest" not in installed:
            status = WARN
            details.append(f"the model {model} isn't downloaded: ollama pull {model}")
        loaded = _get_json(f"{base}/api/ps").get("models", [])
        if loaded:
            for m in loaded:
                details.append(f"loaded: {m.get('name')} ({_gb(m.get('size', 0))} in memory)")
        else:
            details.append("no model loaded (the next reply loads it, a few seconds)")
    except (OSError, urllib.error.URLError, ValueError) as e:
        details.append(f"couldn't list models: {e}")
    return Check("ollama", "Ollama", status, f"running, version {version}", details)


# --- the whole check ---


def run_system_check(workspace: str, ollama_url: str, model: str) -> dict[str, Any]:
    """Runs every check (a few seconds). Each one that fails unexpectedly reports unknown
    instead of stopping the rest."""
    start = time.perf_counter()
    steps: list[tuple[str, str, Callable[[], Check]]] = [
        ("cpu", "CPU", check_cpu),
        ("ram", "RAM", check_ram),
        ("disk", "Disk space", lambda: check_disk(workspace)),
        ("temps", "Temperatures", check_temperatures),
        ("drives", "Drive health", check_drives),
        ("drive_log", f"Drive errors (last {LOG_HOURS} h)", check_drive_log),
        ("ollama", "Ollama", lambda: check_ollama(ollama_url, model)),
    ]
    checks: list[Check] = []
    for check_id, name, step in steps:
        try:
            checks.append(step())
        except Exception as e:  # One broken check mustn't hide the others.
            checks.append(Check(check_id, name, UNKNOWN, f"the check failed: {e}"))
    overall = max((c.status for c in checks), key=_RANK.__getitem__, default=UNKNOWN)
    return {
        "ran_at": time.time(),
        "took_ms": round((time.perf_counter() - start) * 1000),
        "platform": sys.platform,
        "overall": overall,
        "checks": [asdict(c) for c in checks],
    }


_MARK = {OK: "OK", WARN: "Warning", BAD: "PROBLEM", UNKNOWN: "Unknown"}


def describe(report: dict[str, Any]) -> str:
    """The check as a chat reply: one headline, then one line per check, problems first."""
    checks = report["checks"]
    problems = [c for c in checks if c["status"] in (WARN, BAD)]
    if not problems:
        headline = "System check: everything looks fine."
    else:
        names = ", ".join(c["name"] for c in problems)
        headline = f"System check: {len(problems)} thing{'s' if len(problems) > 1 else ''} to look at ({names})."
    ordered = sorted(checks, key=lambda c: -_RANK[c["status"]])
    lines = [headline, ""]
    for c in ordered:
        lines.append(f"- {_MARK[c['status']]}: {c['name']}, {c['summary']}")
        if c["status"] in (WARN, BAD):
            lines += [f"    {d}" for d in c["details"][:MAX_LOG_LINES]]
    lines.append("")
    lines.append(f"Took {report['took_ms'] / 1000:.1f} s. Details: System Monitor > System check.")
    return "\n".join(lines)


_FILLER = re.compile(
    r"^(hey |ok |okay )?(vulcan[,!.]? )?(please |can you |could you |would you )?"
    r"(run |do |start |give me |perform )?(a |an |the |my )?",
)
PHRASES = {
    "system check",
    "health check",
    "system health",
    "system health check",
    "check my system",
    "check the system",
    "check system health",
    "check my computer",
    "check the computer",
    "check my pc",
    "check my laptop",
    "computer health",
    "computer check",
    "full system check",
}


def is_system_check(text: str) -> bool:
    """True for a request to run the system check ("system check", "Vulcan, run a system
    check please", "check my computer")."""
    cleaned = re.sub(r"[^a-z' ]+", " ", text.lower()).strip()
    cleaned = re.sub(r"\s+", " ", cleaned)
    cleaned = re.sub(r" (please|now|for me)$", "", cleaned)
    cleaned = _FILLER.sub("", cleaned).strip()
    return cleaned in PHRASES
