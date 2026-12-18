import os
import subprocess
from datetime import datetime

try:
    import psutil
except Exception:
    psutil = None


def _fmt_mb(value_bytes):
    return f"{value_bytes / (1024 * 1024):.1f}MB"


def _get_cpu_ram_stats():
    if psutil is None:
        return "cpu=N/A ram=N/A proc_mem=N/A"

    process = psutil.Process(os.getpid())
    process_mem = process.memory_info().rss
    cpu_percent = psutil.cpu_percent(interval=None)
    vm = psutil.virtual_memory()
    return (
        f"cpu={cpu_percent:.1f}% "
        f"ram={vm.percent:.1f}%({_fmt_mb(vm.used)}/{_fmt_mb(vm.total)}) "
        f"proc_mem={_fmt_mb(process_mem)}"
    )


def _get_gpu_stats():
    # Keep this light: one nvidia-smi query only when invoked.
    try:
        cmd = [
            "nvidia-smi",
            "--query-gpu=memory.used,memory.total,utilization.gpu",
            "--format=csv,noheader,nounits",
        ]
        result = subprocess.run(
            cmd,
            check=True,
            capture_output=True,
            text=True,
            timeout=2,
        )
        first_line = result.stdout.strip().splitlines()[0]
        used, total, util = [x.strip() for x in first_line.split(",")]
        return f"gpu={util}% vram={used}MB/{total}MB"
    except Exception:
        return "gpu=N/A vram=N/A"


def log_system_stats(scope: str, stage: str):
    """
    Print basic process/system stats with a consistent prefix.
    scope examples: RGB, Depth, DepthZip
    stage examples: start, end, error
    """
    ts = datetime.now().isoformat(timespec="seconds")
    cpu_ram = _get_cpu_ram_stats()
    gpu = _get_gpu_stats()
    print(f"[System Stats][{scope}][{stage}] {ts} {cpu_ram} {gpu}")
