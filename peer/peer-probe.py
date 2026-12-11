"""Peer-side probe: prints one JSON line of CPU, GPU and top-process data every 2 s.

This file is appended after hostinfo.py and run with python3 -I -, so it uses
hostinfo's cpu_usage, hwmon, cpu_topology, cpu_mhz and cpu_model directly.
"""
import json
import os
import re
import stat
import subprocess
import sys
import time


def cpu_split(prev):
    """Return (user, system, iowait) as % of the total jiffies since the previous call."""
    try:
        with open("/proc/stat") as f:
            for line in f:
                if line.startswith("cpu "):
                    parts = line.split()
                    break
            else:
                return None, None, None
        vals = [int(x) for x in parts[1:9]]
        while len(vals) < 8:
            vals.append(0)
        user = vals[0] + vals[1]
        system = vals[2] + vals[5] + vals[6]
        iowait = vals[4]
        total = sum(vals)
    except (OSError, ValueError, IndexError):
        return None, None, None
    old = prev.get("all")
    prev["all"] = (user, system, iowait, total)
    if old is None:
        return None, None, None
    delta = total - old[3]
    if delta <= 0:
        return 0.0, 0.0, 0.0
    return (100.0 * (user - old[0]) / delta,
            100.0 * (system - old[1]) / delta,
            100.0 * (iowait - old[2]) / delta)


def psi():
    """Return CPU pressure 'some avg10' from /proc/pressure/cpu, or None."""
    try:
        with open("/proc/pressure/cpu") as f:
            for line in f:
                if line.startswith("some "):
                    for token in line.split()[1:]:
                        if token.startswith("avg10="):
                            return float(token[6:])
    except (OSError, ValueError):
        pass
    return None


def meminfo():
    """Return (MemTotal, MemAvailable) in bytes, or (None, None)."""
    total = avail = None
    try:
        with open("/proc/meminfo") as f:
            for line in f:
                parts = line.split()
                if len(parts) < 2:
                    continue
                if parts[0] == "MemTotal:":
                    total = int(parts[1]) * 1024
                elif parts[0] == "MemAvailable:":
                    avail = int(parts[1]) * 1024
    except (OSError, ValueError):
        return None, None
    return total, avail


def top_procs(prev, elapsed, nthreads):
    """Return the 6 busiest process groups as % of the whole machine since the previous call."""
    if nthreads is None or nthreads <= 0:
        return []
    try:
        hz = os.sysconf("SC_CLK_TCK")
    except (OSError, ValueError):
        return []
    found = {}
    now_ticks = {}
    try:
        entries = os.listdir("/proc")
    except OSError:
        return []
    for entry in entries:
        if not entry.isdigit():
            continue
        try:
            with open("/proc/" + entry + "/stat") as f:
                line = f.read()
        except OSError:
            continue
        left = line.find("(")
        right = line.rfind(")")
        if left < 0 or right < left:
            continue
        comm = line[left + 1:right]
        rest = line[right + 1:].split()
        if len(rest) < 13:
            continue
        try:
            ticks = int(rest[11]) + int(rest[12])
        except ValueError:
            continue
        pid = int(entry)
        now_ticks[pid] = ticks
        old = prev.get(pid)
        if old is None:
            old = prev.get(entry)
        if old is None:
            continue
        delta = ticks - old
        if delta > 0:
            found[comm] = found.get(comm, 0) + delta
    prev.clear()
    prev.update(now_ticks)
    if elapsed <= 0:
        return []
    rows = []
    for comm, ticks in found.items():
        pct = ticks / (elapsed * hz * nthreads) * 100.0
        cpu = round(pct, 2)
        if cpu > 0:
            rows.append({"name": comm[:60], "kind": "process", "cpu": cpu})
    rows.sort(key=lambda row: -row["cpu"])
    return rows[:6]


Q = ("name,utilization.gpu,utilization.memory,utilization.encoder,utilization.decoder,"
     "encoder.stats.sessionCount,memory.used,memory.total,temperature.gpu,fan.speed,"
     "power.draw,enforced.power.limit,clocks.gr,clocks.max.gr,clocks.mem,clocks.max.mem,"
     "pstate,clocks_throttle_reasons.active")


def gpu():
    """Return the first GPU's stats from nvidia-smi, or None when unavailable."""
    try:
        out = subprocess.run(
            ["nvidia-smi", "--query-gpu=" + Q, "--format=csv,noheader,nounits"],
            capture_output=True, text=True, timeout=4)
    except (OSError, subprocess.SubprocessError):
        return None
    if getattr(out, "returncode", 0) != 0:
        return None
    lines = (out.stdout or "").strip().splitlines()
    if not lines:
        return None
    v = [x.strip() for x in lines[0].split(",")]
    if len(v) != 18 or not v[0]:
        return None

    def num(s):
        if re.fullmatch(r"[0-9]{1,7}(\.[0-9]{1,4})?", s):
            return float(s)
        return None

    ps = re.fullmatch(r"P([0-9]{1,2})", v[16])
    bits = int(v[17], 16) if re.fullmatch(r"0x[0-9a-fA-F]{1,16}", v[17]) else None
    keys = ("util", "mem_util", "enc", "dec", "sessions", "mem_used", "mem_total",
            "temp", "fan", "power", "power_limit", "clk_gr", "clk_gr_max",
            "clk_mem", "clk_mem_max")
    d = {key: num(value) for key, value in zip(keys, v[1:16])}
    d.update(name=v[0][:80], pstate=int(ps.group(1)) if ps else None,
             throttle_bits=bits)
    return d


def _full_model():
    """Return the full CPU model name from /proc/cpuinfo, cut to 80 characters."""
    try:
        with open("/proc/cpuinfo") as f:
            for line in f:
                if line.startswith("model name"):
                    return line.split(":", 1)[1].strip()[:80]
    except (OSError, IndexError):
        pass
    return ""


def _short_model():
    """Return the short CPU model name, or an empty string."""
    try:
        return cpu_model()
    except Exception:
        return ""


# Optional: the CPU package energy counter is root-only on Linux, so the probe (a normal user over ssh) can't read it.
# A small root service on the peer may publish a once-a-second average here instead: {"time": <unix s>, "watts": <n>}.
POWER_FILE = "/run/cpu-power/watts.json"


def _power(path=POWER_FILE, now=None):
    """Package watts from POWER_FILE when it is a small regular file updated in the last 10 s, else None."""
    try:
        fd = os.open(path, os.O_RDONLY | os.O_NOFOLLOW | os.O_NONBLOCK)
    except OSError:
        return None
    try:
        st = os.fstat(fd)
        if not stat.S_ISREG(st.st_mode) or st.st_size > 4096:
            return None
        with os.fdopen(fd, "rb") as f:
            fd = None
            d = json.loads(f.read(4096))
    except (OSError, ValueError):
        return None
    finally:
        if fd is not None:
            os.close(fd)
    if not isinstance(d, dict):
        return None
    t, w = d.get("time"), d.get("watts")
    if isinstance(t, bool) or isinstance(w, bool) or not isinstance(t, (int, float)) or not isinstance(w, (int, float)):
        return None
    now = time.time() if now is None else now
    if not (0 <= now - t <= 10) or not (0 <= w <= 2000):
        return None
    return float(w)


def _load():
    """Return the 1/5/15 minute load averages, or None."""
    try:
        with open("/proc/loadavg") as f:
            return [float(x) for x in f.read().split()[:3]]
    except (OSError, ValueError):
        return None


def _line(split_prev, usage_prev, proc_prev, elapsed):
    """Build one probe line."""
    try:
        user, system, iowait = cpu_split(split_prev)
    except Exception:
        user = system = iowait = None

    try:
        uses = cpu_usage(usage_prev) or {}
    except Exception:
        uses = {}
    try:
        topos = cpu_topology() or []
    except Exception:
        topos = []
    try:
        mhz = cpu_mhz() or []
    except Exception:
        mhz = []
    pct = uses.get("cpu")                  # same meaning as the dashboard's own "CPU in use" (I/O wait counts as idle)
    nthreads = len([k for k in uses if re.fullmatch(r"cpu[0-9]+", k)]) or len(topos) or len(mhz) or os.cpu_count() or 1

    try:
        threads = []
        for i in range(nthreads):
            topo = topos[i] if i < len(topos) else {"group": 0, "core": i, "smt": False}
            threads.append({
                "use": uses.get("cpu" + str(i)),
                "mhz": mhz[i] if i < len(mhz) else None,
                "group": topo.get("group", 0),
                "core": topo.get("core", i),
                "smt": topo.get("smt", False),
            })
    except Exception:
        threads = None

    try:
        temps = [c for c in hwmon()["cells"] if str(c.get("label", "")).startswith("CPU")]
    except Exception:
        temps = None
    try:
        mt, ma = meminfo()
    except Exception:
        mt = ma = None
    try:
        top = top_procs(proc_prev, elapsed, nthreads)
    except Exception:
        top = None
    try:
        g = gpu()
    except Exception:
        g = None

    return {
        "cpu": {
            "model": _full_model(),
            "short": _short_model(),
            "pct": pct,
            "user": user,
            "system": system,
            "iowait": iowait,
            "threads": threads,
            "temps": temps,
            "power_w": _power(),
            "power_limit_w": None,
            "load": _load(),
            "nthreads": nthreads,
            "psi_some10": psi(),
            "mem_total": mt,
            "mem_avail": ma,
        },
        "gpu": g,
        "top": top,
    }


def main():
    """Print a JSON line every 2 s for 120 s, then exit."""
    start = time.monotonic()
    split_prev = {}
    usage_prev = {}
    proc_prev = {}
    nthreads = os.cpu_count() or 1
    try:
        cpu_split(split_prev)
    except Exception:
        pass
    try:
        cpu_usage(usage_prev)
    except Exception:
        pass
    try:
        top_procs(proc_prev, 0.0, nthreads)
    except Exception:
        pass

    last = time.monotonic()                # the first deltas cover this sleep
    time.sleep(2)
    while time.monotonic() - start < 120:
        now = time.monotonic()
        obj = _line(split_prev, usage_prev, proc_prev, now - last)
        last = now
        try:
            print(json.dumps(obj, separators=(",", ":")), flush=True)
        except BrokenPipeError:
            try:
                os.dup2(os.open(os.devnull, os.O_WRONLY), sys.stdout.fileno())
            except (OSError, ValueError):
                pass
            return
        time.sleep(2)


if __name__ == "__main__":
    main()
