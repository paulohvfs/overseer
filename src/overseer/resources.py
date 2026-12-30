"""What a computer of the user has, and how much of it is free now: the processor, the memory and the storage of the home directory,
where the folders of the checks are.

The system says it itself, to a short script that runs in the shell the checks run in. Linux tells it in files, also inside of
Windows, and Git for Windows has the same ones. A container is asked for its own share, because the files are about the whole computer.
"""

from __future__ import annotations

import contextlib
import os
import pathlib
import re
import shutil
import subprocess
from typing import Any, Dict, List, Optional, Tuple

from .elsewhere import ASK_SECONDS, Unreachable, computer_named, tell_shell

ASK = r"""export LC_ALL=C PATH="$PATH:/usr/sbin:/sbin"
exec 2>/dev/null
own=/sys/fs/cgroup
say() { echo "overseer-$*"; }
now() { say cpu $(head -n 1 /proc/stat); say clock $(cat /proc/uptime); say spent $(head -n 1 $own/cpu.stat); }
say cores $(getconf _NPROCESSORS_ONLN || nproc)
say disk $(df -Pk "$HOME" | tail -n 1)
if [ -r /proc/stat ]; then
  now
  say memory $(sed -n 's/^\(Mem[A-Za-z]*\): *\([0-9]*\).*/\1=\2/p' /proc/meminfo)
  say share $(cat $own/cpu.max)
  say most $(cat $own/memory.max) $(cat $own/memory.current) $(sed -n 's/^inactive_file //p' $own/memory.stat)
  sleep 1
  now
else
  say pages $(sysctl -n hw.memsize hw.pagesize) $(vm_stat | sed -n 's/^Pages free: *\([0-9]*\).*/\1/p;s/^Pages inactive: *\([0-9]*\).*/\1/p;s/^Pages speculative: *\([0-9]*\).*/\1/p')
  say idle $(top -l 2 -n 0 -s 1 | sed -n 's/^CPU usage.* \([0-9.]*\)% idle.*/\1/p' | tail -n 1)
fi
"""


def _numbers(text: str) -> List[float]:
    return [float(one) for one in re.findall(r"(?<![\w.])\d+(?:\.\d+)?(?![\w.])", text)]


def _busy(said: Dict[str, List[str]], cores: float) -> Optional[float]:
    """The part of the cores that was in use for a second, in percent."""
    if said.get("idle"):
        found = _numbers(said["idle"][0])
        return 100 - found[0] if found else None
    looks = [_numbers(line)[:8] for line in said.get("cpu", [])]
    if len(looks) != 2 or min(map(len, looks)) < 4:
        return None
    spent, clock = [_numbers(line) for line in said.get("spent", [])], [_numbers(line) for line in said.get("clock", [])]
    if _share(said) and len(spent) == 2 and all(spent) and len(clock) == 2 and all(clock) and clock[1][0] > clock[0][0]:
        return (spent[1][0] - spent[0][0]) / 1e4 / (clock[1][0] - clock[0][0]) / cores
    all_of = sum(looks[1]) - sum(looks[0])
    idle = sum(looks[1][3:5]) - sum(looks[0][3:5])  # with the wait for the disk
    return 100 * (1 - idle / all_of) if all_of > 0 else None


def _share(said: Dict[str, List[str]]) -> Optional[float]:
    """How many cores a container may use."""
    found = _numbers(said.get("share", [""])[0])
    return found[0] / found[1] if len(found) == 2 and found[1] else None  # without a limit the first word is `max`


def _memory(said: Dict[str, List[str]]) -> Optional[Tuple[float, float]]:
    """What is free and all of it, in bytes. What only keeps a file at hand counts as free."""
    pages = _numbers(said.get("pages", [""])[0])
    if len(pages) >= 4:
        return sum(pages[2:]) * pages[1], pages[0]
    found = {name: float(size) * 1024 for name, size in re.findall(r"(\w+)=(\d+)", said.get("memory", [""])[0])}
    free, every = found.get("MemAvailable", found.get("MemFree")), found.get("MemTotal")
    if free is None or not every:
        return None
    most = _numbers(said.get("most", [""])[0])
    if len(most) == 3 and most[0] < every:
        return min(free, max(0.0, most[0] - most[1] + most[2])), most[0]
    return free, every


def read(text: str) -> Dict[str, Any]:
    """What can be read of it: `cores`, `busy` in percent, and for `memory` and `disk` what is free and all of it, in bytes."""
    said: Dict[str, List[str]] = {}
    for name, line in re.findall(r"^overseer-(\w+) *(.*)$", text, re.MULTILINE):
        said.setdefault(name, []).append(line)
    found: Dict[str, Any] = {}
    cores = _share(said) or next(iter(_numbers(said.get("cores", [""])[0])), 0)
    if cores:
        busy = _busy(said, cores)
        found.update({"cores": round(cores, 1)}, **({} if busy is None else {"busy": round(min(100.0, max(0.0, busy)))}))
    memory, disk = _memory(said), re.search(r"(\d+) +\d+ +(\d+) +\d+%", said.get("disk", [""])[0])
    if memory:
        found["memory"] = [round(one) for one in memory]
    if disk:
        found["disk"] = [int(disk[2]) * 1024, int(disk[1]) * 1024]
    return found


def _here() -> Dict[str, Any]:
    known: Dict[str, Any] = {"cores": os.cpu_count() or 0}
    with contextlib.suppress(OSError):
        disk = shutil.disk_usage(pathlib.Path.home())
        known["disk"] = [disk.free, disk.total]
    shell = shutil.which("sh")
    if shell:
        with contextlib.suppress(OSError, subprocess.SubprocessError):
            done = subprocess.run([shell, "-s"], input=ASK.encode(), stdout=subprocess.PIPE, stderr=subprocess.DEVNULL, timeout=ASK_SECONDS, check=False)
            known.update(read(done.stdout.decode("utf-8", errors="replace")))
    return known


def resources(name: str) -> Dict[str, Any]:
    """Of the computer with this name, or without one of this computer. Raises Unreachable."""
    if not name:
        return _here()
    one = computer_named(name)
    if not one:
        raise ValueError(f"there is no computer with the name {name}")
    found = read(tell_shell(one, ASK))
    if not found:
        raise Unreachable("it does not say what it has")
    return found
