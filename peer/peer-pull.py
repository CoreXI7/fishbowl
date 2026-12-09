#!/usr/bin/env python3
"""Pull monitor lines from a peer over ssh and save them for the dashboard."""

import argparse
import json
import os
import re
import selectors
import signal
import subprocess
import sys
import tempfile
import time

MAX_LINE = 262144
SSH_RE = re.compile(r"^[A-Za-z0-9._-]{1,64}$")
STOP = False


def _size_arg(text):
    if not (1 <= len(text) <= 40):
        raise argparse.ArgumentTypeError("must be 1-40 characters")
    return text


def _ssh_arg(text):
    if text.startswith("-") or not SSH_RE.match(text):
        raise argparse.ArgumentTypeError("bad ssh host")
    return text


def _handle_signal(signum, frame):
    global STOP
    STOP = True


def default_probe():
    here = os.path.dirname(os.path.abspath(__file__))
    parent = os.path.dirname(here)
    return [os.path.join(parent, "app", "hostinfo.py"),
            os.path.join(here, "peer-probe.py")]


def read_probe(paths):
    parts = []
    for path in paths:
        with open(path, "rb") as fh:
            parts.append(fh.read())
    return b"\n".join(parts)


def is_open(path):
    """True while the open marker was touched in the last 20 seconds."""
    try:
        st = os.stat(path)
    except OSError:
        return False
    age = time.time() - st.st_mtime
    return 0 <= age < 20


def depth(v, n=1):
    """How deeply lists/objects nest (a probe line is at most 4 deep; deeper = not ours)."""
    if n > 8:
        return n
    kids = v.values() if isinstance(v, dict) else v if isinstance(v, list) else ()
    return max((depth(k, n + 1) for k in kids), default=n)


def write_out(out_path, obj):
    """Write json to out_path using a temp file and an atomic replace."""
    folder = os.path.dirname(os.path.abspath(out_path))
    tmp = None
    try:
        data = json.dumps(obj).encode("utf-8")
        fd, tmp = tempfile.mkstemp(dir=folder, prefix=".peer-")
        os.fchmod(fd, 0o644)
        with os.fdopen(fd, "wb") as fh:
            fh.write(data)
        os.replace(tmp, out_path)
        tmp = None
    except Exception:
        if tmp is not None:
            try:
                os.unlink(tmp)
            except OSError:
                pass


def pause(seconds):
    """Sleep in small steps so a signal is noticed quickly."""
    end = time.time() + seconds
    while not STOP:
        left = end - time.time()
        if left <= 0:
            break
        time.sleep(min(left, 0.2))


def stop_proc(proc):
    """Terminate a process, then kill it if it will not stop."""
    try:
        proc.terminate()
    except OSError:
        pass
    try:
        proc.wait(timeout=3)
        return
    except subprocess.TimeoutExpired:
        pass
    except OSError:
        return
    try:
        proc.kill()
    except OSError:
        pass
    try:
        proc.wait()
    except OSError:
        pass


def run_once(ssh_bin, host, open_path, out_path, name, local_name, probe):
    """Run one ssh session and write each complete json line it prints."""
    argv = [ssh_bin, "-o", "BatchMode=yes", "-o", "ConnectTimeout=5",
            "-o", "ServerAliveInterval=5", "-o", "ServerAliveCountMax=2",
            host, "python3", "-I", "-"]
    try:
        proc = subprocess.Popen(argv, stdin=subprocess.PIPE,
                                stdout=subprocess.PIPE,
                                stderr=subprocess.DEVNULL)
    except OSError:
        return 0

    count = 0
    try:
        try:
            proc.stdin.write(probe)
            proc.stdin.close()
        except (BrokenPipeError, OSError):
            pass

        sel = selectors.DefaultSelector()
        fd = proc.stdout.fileno()
        sel.register(fd, selectors.EVENT_READ)
        buf = b""
        done = False
        try:
            while not STOP and not done:
                if not is_open(open_path):
                    break
                if not sel.select(1.0):
                    continue
                try:
                    chunk = os.read(fd, 65536)
                except OSError:
                    break
                if not chunk:
                    break
                buf += chunk
                while b"\n" in buf:
                    line, buf = buf.split(b"\n", 1)
                    if len(line) > MAX_LINE:
                        done = True
                        break
                    if not line.strip():
                        continue
                    try:
                        obj = json.loads(line)
                    except (ValueError, UnicodeDecodeError, RecursionError):
                        continue
                    if not isinstance(obj, dict) or depth(obj) > 8:
                        continue
                    write_out(out_path, {
                        "name": name,
                        "local_name": local_name,
                        "at": time.time(),
                        "data": obj,
                    })
                    count += 1
                if not done and len(buf) > MAX_LINE:
                    done = True
        finally:
            sel.close()
            try:
                proc.stdout.close()
            except OSError:
                pass
    finally:
        stop_proc(proc)
    return count


def build_parser():
    parser = argparse.ArgumentParser(
        description="Pull monitor json lines from a peer over ssh.")
    parser.add_argument("--name", required=True, type=_size_arg)
    parser.add_argument("--local-name", required=True, type=_size_arg)
    parser.add_argument("--ssh", required=True, type=_ssh_arg)
    parser.add_argument("--ssh-bin", default="ssh")
    parser.add_argument("--open", required=True)
    parser.add_argument("--out", required=True)
    parser.add_argument("--probe")
    return parser


def main():
    args = build_parser().parse_args()

    if args.probe:
        probe_paths = [args.probe]
    else:
        probe_paths = default_probe()
    try:
        probe = read_probe(probe_paths)
    except OSError:
        sys.stderr.write("peer-pull: cannot read probe files\n")
        return 2

    signal.signal(signal.SIGTERM, _handle_signal)
    signal.signal(signal.SIGINT, _handle_signal)

    sys.stderr.write("peer-pull: started\n")
    try:
        while not STOP:
            if not is_open(args.open):
                pause(2)
                continue
            n = run_once(args.ssh_bin, args.ssh, args.open, args.out,
                         args.name, args.local_name, probe)
            if STOP:
                break
            if n == 0:
                sys.stderr.write(
                    "peer-pull: ssh ended (0 lines), retry in 15 s\n")
                pause(15)
            else:
                pause(1)
    except KeyboardInterrupt:
        pass
    return 0


if __name__ == "__main__":
    sys.exit(main())
