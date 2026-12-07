"""Host diagnostics shown in the UI's System Status panel."""

import os
import platform
import shutil
from typing import Any


def get_system_diagnostics() -> dict[str, Any]:
    """Returns basic facts about the host: OS, CPU count and free disk space."""
    try:
        disk_free_gb = round(shutil.disk_usage(os.getcwd()).free / 1024**3, 1)
    except OSError:
        disk_free_gb = 0
    return {
        "os": f"{platform.system()} {platform.release()}",
        "cpu_count": os.cpu_count() or 1,
        "disk_free_gb": disk_free_gb,
    }
