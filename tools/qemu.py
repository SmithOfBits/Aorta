#!/usr/bin/env python3
"""Thin QEMU/OVMF runner for Aorta, including the Blood UEFI gate modes."""

import argparse
import json
import math
import os
import re
import select
import shutil
import subprocess
import sys
import tempfile
import time
from pathlib import Path

FULL_MARKERS = (
    "AORTA:BOOTLOADER_ENTRY", "AORTA:BLOOD_BOOTLOADER_OK", "AORTA:GOP_READY", "AORTA:KERNEL_FILE_OPENED",
    "AORTA:ELF_LOADED", "AORTA:MEMORY_MAP_READY", "AORTA:EXIT_BOOT_SERVICES_OK", "AORTA:KERNEL_ENTRY",
    "AORTA:BLOOD_KERNEL_OK", "AORTA:FRAMEBUFFER_OK", "AORTA:MEMORY_MAP_OK", "AORTA:BOOT_SUCCESS",
)
SMOKE_MARKERS = FULL_MARKERS[:2]
SMOKE_TIMEOUT = 35.0
LOADER_MAP_AFTER = FULL_MARKERS.index("AORTA:ELF_LOADED") + 1
KERNEL_MEM_AFTER = FULL_MARKERS.index("AORTA:BLOOD_KERNEL_OK") + 1
LOADER_MEMORY_RE = re.compile(
    r"^BOOT:MEMORY_MAP:bytes=(\d+):desc=(\d+):version=(\d+):entries=(\d+)$"
)
KERNEL_MEMORY_RE = re.compile(
    r"^AORTA-MEM:DESCRIPTORS=(\d+) CONVENTIONAL_PAGES=(\d+) CONVENTIONAL_REGIONS=(\d+)$"
)


class RunnerError(Exception):
    """Configuration or host-tooling error (exit status 2)."""


class QmpError(Exception):
    """QMP transport or command failure."""


def resolve(path, label):
    try:
        resolved = Path(path).expanduser().resolve(strict=True)
    except OSError as exc:
        raise RunnerError(f"{label} not accessible ({path}): {exc}") from exc
    if not resolved.is_file() or not os.access(resolved, os.R_OK) or resolved.stat().st_size == 0:
        raise RunnerError(f"{label} is not a readable non-empty file: {resolved}")
    return resolved


def terminate(proc):
    if proc.poll() is not None:
        return
    proc.terminate()
    try:
        proc.wait(timeout=2.0)
    except subprocess.TimeoutExpired:
        proc.kill()
        proc.wait()


def make_args(env, image, memory, mode, serial, debug_log, workdir, qmp_stdio=False):
    qemu = shutil.which("qemu-system-x86_64", path=env.get("PATH"))
    if not qemu:
        raise RunnerError("qemu-system-x86_64 not found in PATH (source tools/host-env.sh)")
    code_raw, vars_raw = env.get("OVMF_CODE"), env.get("OVMF_VARS")
    if not code_raw or not vars_raw:
        raise RunnerError("OVMF_CODE and OVMF_VARS must be set (source tools/host-env.sh)")
    code = resolve(code_raw, "OVMF_CODE")
    vars_src = resolve(vars_raw, "OVMF_VARS")
    vars_copy = Path(workdir) / "OVMF_VARS.fd"
    try:
        shutil.copyfile(vars_src, vars_copy)
        os.chmod(vars_copy, 0o600)
    except OSError as exc:
        raise RunnerError(f"cannot create disposable OVMF vars: {exc}") from exc
    args = [
        qemu, "-accel", "tcg", "-machine", "q35", "-cpu", "qemu64",
        "-m", f"{memory}M", "-vga", "std", "-no-reboot", "-net", "none",
    ]
    if mode != "run":
        args += ["-display", "none"]
    if env.get("QEMU_DATA"):
        args += ["-L", env["QEMU_DATA"]]
    def escape(value):
        return str(value).replace(",", ",,")
    args += [
        "-drive", f"if=pflash,format=raw,unit=0,readonly=on,file={escape(code)}",
        "-drive", f"if=pflash,format=raw,unit=1,file={escape(vars_copy)}",
        "-drive", f"if=virtio,format=raw,snapshot=on,file={escape(image)}",
    ]
    if mode == "debug":
        args += ["-S", "-gdb", "tcp:127.0.0.1:1234"]
    if qmp_stdio:
        args += ["-qmp", "stdio"]
    if debug_log:
        args += ["-d", "cpu_reset,guest_errors", "-D", str(debug_log)]
    return args + ["-serial", serial, "-monitor", "none"]


def check_serial(data, expected, final=False, strict_full=False):
    """Validate ordered markers plus mandatory memory telemetry for full success."""
    parts = data.decode("utf-8", "replace").split("\n")
    tail = parts.pop()
    seen = []
    loader_entries = None
    kernel_mem_seen = False
    for raw in parts:
        line = raw[:-1] if raw.endswith("\r") else raw
        if "AORTA:PANIC:" in line:
            return "fail", f"panic output: {line[:160]!r}"
        if strict_full and line.startswith("BOOT:MEMORY_MAP"):
            match = LOADER_MEMORY_RE.match(line)
            if match is None:
                return "fail", f"malformed loader memory map telemetry: {line[:160]!r}"
            if loader_entries is not None:
                return "fail", "duplicate loader memory map telemetry"
            if len(seen) != LOADER_MAP_AFTER:
                return "fail", "misordered loader memory map telemetry"
            total_bytes, desc, version, entries = (int(value) for value in match.groups())
            if total_bytes != desc * entries:
                return "fail", "loader memory map bytes != desc * entries"
            if version != 1:
                return "fail", f"loader memory map version {version} != 1"
            if desc < 40 or desc > 4096 or desc % 8 != 0:
                return "fail", f"loader memory map stride {desc} invalid"
            if total_bytes > 16 * 1024 * 1024:
                return "fail", "loader memory map bytes exceed 16 MiB"
            if entries <= 0:
                return "fail", "loader memory map entries must be positive"
            loader_entries = entries
            continue
        if strict_full and line.startswith("AORTA-MEM:"):
            match = KERNEL_MEMORY_RE.match(line)
            if match is None:
                return "fail", f"malformed kernel memory telemetry: {line[:160]!r}"
            if kernel_mem_seen:
                return "fail", "duplicate kernel memory telemetry"
            if len(seen) != KERNEL_MEM_AFTER:
                return "fail", "misordered kernel memory telemetry"
            descriptors, pages, regions = (int(value) for value in match.groups())
            if descriptors != loader_entries:
                return "fail", "kernel descriptor count does not match loader entries"
            if pages <= 0:
                return "fail", "kernel conventional pages must be positive"
            if regions <= 0 or regions > descriptors:
                return "fail", "kernel conventional regions out of range"
            kernel_mem_seen = True
            continue
        if not line.startswith("AORTA:"):
            continue
        if len(seen) < len(expected) and line == expected[len(seen)]:
            if strict_full and line == "AORTA:MEMORY_MAP_READY" and loader_entries is None:
                return "fail", "AORTA:MEMORY_MAP_READY without valid loader memory map telemetry"
            if strict_full and line == "AORTA:FRAMEBUFFER_OK" and not kernel_mem_seen:
                return "fail", "AORTA:FRAMEBUFFER_OK without valid kernel memory telemetry"
            seen.append(line)
        elif len(seen) < len(expected):
            return "fail", f"unexpected marker {line!r}; expected {expected[len(seen)]!r}"
        else:
            return "fail", f"unexpected marker after completion: {line!r}"
    if tail and (
        "AORTA:" in tail
        or (strict_full and (tail.startswith("BOOT:MEMORY_MAP") or tail.startswith("AORTA-MEM")))
    ):
        limit = 160 if final else 80
        state = "fail" if final else "waiting"
        if "AORTA:" in tail:
            kind = "AORTA"
        elif tail.startswith("BOOT:MEMORY_MAP"):
            kind = "loader memory map"
        else:
            kind = "kernel memory"
        return state, f"incomplete {kind} line: {tail[:limit]!r}"
    if len(seen) == len(expected):
        return "complete", seen
    missing = ", ".join(expected[len(seen):])
    suffix = " (incomplete trailing line)" if tail else ""
    return "waiting", f"missing ordered markers: {missing}{suffix}"


def fatal_event(events):
    for event in events:
        name = event.get("event")
        if name in ("RESET", "GUEST_PANICKED"):
            return f"guest {'panic' if name == 'GUEST_PANICKED' else 'reset'} event"
        if name == "SHUTDOWN":
            data = event.get("data") or {}
            host_quit = data.get("guest") is False and data.get("reason") == "host-qmp-quit"
            if not host_quit:
                return f"guest shutdown/return event ({data.get('reason')})"
    return None


def require_no_fatal(events):
    bad = fatal_event(events)
    if bad:
        raise QmpError(bad)


def poll_failure(state, info, events, deadline, timeout, now, returncode, eof):
    """Return a failure reason for one serial/QMP poll tick, or None to continue.

    The hard deadline is checked before ``state == "complete"`` so a slow run that
    reaches its markers at or after the deadline is still rejected.
    """
    if state == "fail":
        return info
    bad = fatal_event(events)
    if bad:
        return bad
    if now >= deadline:
        detail = "markers arrived at deadline" if state == "complete" else info
        return f"timeout after {timeout:g}s: {detail}"
    if returncode is not None:
        if state == "complete":
            return "QEMU exited before controlled halt (return/reset)"
        return f"QEMU exited before markers (code {returncode}): {info}"
    if eof:
        return "QMP connection closed before markers"
    return None


def registers_halted(dump):
    flags = re.search(r"\b[RE]FL=([0-9A-Fa-f]+)\b", dump)
    if "IF=1" in dump or "DF=1" in dump or not flags:
        return False
    halted = bool(re.search(r"\bHLT=1\b", dump))
    # Controlled halt requires HLT=1 and both IF (bit 9) and DF (bit 10) clear.
    return halted and not (int(flags.group(1), 16) & 0x600)


class Qmp:
    """Minimal line-delimited JSON QMP client over stdio."""

    def __init__(self, proc, log_path):
        self.proc, self.fd = proc, proc.stdout.fileno()
        self.buf, self.inbox, self.events, self.eof = b"", [], [], False
        self.log = open(log_path, "w", encoding="utf-8")

    def _parse(self):
        while b"\n" in self.buf:
            raw, self.buf = self.buf.split(b"\n", 1)
            if not raw.strip():
                continue
            try:
                message = json.loads(raw.decode("utf-8"))
            except (UnicodeDecodeError, json.JSONDecodeError) as exc:
                raise QmpError(f"malformed QMP message: {exc}") from exc
            print("<< " + json.dumps(message, sort_keys=True, separators=(",", ":")), file=self.log, flush=True)
            if "event" in message:
                self.events.append(message)
            else:
                self.inbox.append(message)

    def pump(self, timeout=0.0):
        self._parse()
        while select.select([self.fd], [], [], timeout)[0]:
            chunk = os.read(self.fd, 65536)
            if not chunk:
                self.eof = True
                return
            self.buf += chunk
            self._parse()
            timeout = 0.0

    def _recv(self, deadline):
        while True:
            self._parse()
            if self.inbox:
                return self.inbox.pop(0)
            if self.eof:
                raise QmpError(f"QMP connection closed (QEMU exit code {self.proc.poll()})")
            left = deadline - time.monotonic()
            if left <= 0:
                raise QmpError("QMP timeout")
            self.pump(left)

    def command(self, execute, arguments=None, timeout=5.0):
        msg = {"execute": execute}
        if arguments:
            msg["arguments"] = arguments
        print(">> " + json.dumps(msg, sort_keys=True, separators=(",", ":")), file=self.log, flush=True)
        try:
            self.proc.stdin.write((json.dumps(msg) + "\n").encode())
            self.proc.stdin.flush()
        except OSError as exc:
            raise QmpError(f"QMP write failed: {exc}") from exc
        reply = self._recv(time.monotonic() + timeout)
        if "error" in reply:
            raise QmpError(f"{execute}: {reply['error']}")
        if "return" not in reply:
            raise QmpError(f"unexpected QMP reply: {reply!r}")
        return reply["return"]

    def handshake(self, deadline):
        greeting = self._recv(deadline)
        if "QMP" not in greeting:
            raise QmpError(f"unexpected QMP greeting: {greeting!r}")
        self.command("qmp_capabilities")


def wait_halted(qmp, deadline, need_kernel):
    """Wait for a real controlled halt, not merely a marker or a QMP shutdown."""
    dump = ""
    while True:
        remaining = deadline - time.monotonic()
        if remaining <= 0:
            return dump, "deadline reached before controlled halt (HLT=1, IF=0)"
        try:
            dump = qmp.command("human-monitor-command", {"command-line": "info registers"}, timeout=remaining)
        except QmpError as exc:
            if time.monotonic() >= deadline:
                return dump, "deadline reached before controlled halt (HLT=1, IF=0)"
            return dump, str(exc)
        bad = fatal_event(qmp.events)
        if bad:
            return dump, bad
        if time.monotonic() >= deadline:
            return dump, "deadline reached before controlled halt (HLT=1, IF=0)"
        if registers_halted(dump):
            if need_kernel:
                match = re.search(r"\b(?:RIP|EIP)=([0-9A-Fa-f]+)\b", dump)
                if not match or not (0x02000000 <= int(match.group(1), 16) < 0x03000000):
                    return dump, "halted outside kernel range [0x02000000,0x03000000)"
            return dump, None
        remaining = deadline - time.monotonic()
        if remaining <= 0:
            return dump, "guest did not enter controlled halt (HLT=1, IF=0) after markers"
        time.sleep(min(0.05, remaining))


def screendump(qmp, log_dir):
    png, ppm = log_dir / "screendump.png", log_dir / "screendump.ppm"
    try:
        qmp.command("screendump", {"filename": str(png), "format": "png"})
        if png.is_file() and png.stat().st_size > 0:
            return png
    except QmpError:
        pass
    png.unlink(missing_ok=True)
    qmp.command("screendump", {"filename": str(ppm)})
    if not ppm.is_file() or ppm.stat().st_size == 0:
        raise QmpError("screendump produced no image")
    return ppm


def gate(mode, image_raw, memory, timeout, log_dir_raw, expect_error=None, *,
         serial_validator=None, after_stop=None):
    """Run one guest under QEMU with the common deadline/QMP/screendump gate.

    Optional hooks let specialized suites reuse the gate without changing the
    default smoke/test behavior: ``serial_validator(data, final=False)`` replaces
    the fixed marker check and ``after_stop(qmp, log_dir, dump)`` runs while
    vCPUs are stopped.
    """
    env, image = os.environ, resolve(image_raw, "image")
    log_dir = Path(log_dir_raw).expanduser().resolve()
    serial, stderr = log_dir / "serial.log", log_dir / "qemu-stderr.log"
    debug, qmplog, reglog = log_dir / "qemu-debug.log", log_dir / "qmp.log", log_dir / "registers.log"
    try:
        log_dir.mkdir(parents=True, exist_ok=True)
        for path in (serial, stderr, debug, qmplog, reglog):
            path.write_bytes(b"")
        for name in ("screendump.png", "screendump.ppm"):
            (log_dir / name).unlink(missing_ok=True)
    except OSError as exc:
        raise RunnerError(f"cannot prepare log directory {log_dir}: {exc}") from exc
    expected = SMOKE_MARKERS if mode == "smoke" else FULL_MARKERS
    if expect_error is not None:
        expected = FULL_MARKERS[:3 if expect_error == "MISSING" else 4] + (f"AORTA:ERROR:{expect_error}",)
    full_success = mode == "test" and expect_error is None

    def validate_serial(data, final=False):
        if serial_validator is not None:
            return serial_validator(data, final=final)
        return check_serial(data, expected, final=final, strict_full=full_success)

    deadline = time.monotonic() + timeout
    proc = qmp = shot = None
    passed, reason, dump = False, None, ""
    try:
        with tempfile.TemporaryDirectory(prefix="aorta-qemu-") as workdir:
            args = make_args(env, image, memory, mode, f"file:{serial}", debug, workdir, qmp_stdio=True)
            try:
                with open(stderr, "wb") as errfile:
                    proc = subprocess.Popen(args, env=env, stdin=subprocess.PIPE,
                                            stdout=subprocess.PIPE, stderr=errfile, bufsize=0)
            except OSError as exc:
                raise RunnerError(f"failed to start QEMU: {exc}") from exc
            qmp = Qmp(proc, qmplog)
            qmp.handshake(time.monotonic() + min(5.0, max(0.1, deadline - time.monotonic())))
            while True:
                state, info = validate_serial(serial.read_bytes())
                reason = poll_failure(state, info, qmp.events, deadline, timeout,
                                      time.monotonic(), proc.poll(), qmp.eof)
                if reason or state == "complete":
                    break
                qmp.pump(max(0.0, min(0.05, deadline - time.monotonic())))
            if reason is None:
                halt_deadline = min(deadline, time.monotonic() + 3.0)
                dump, halt_error = wait_halted(qmp, halt_deadline, full_success)
                reason = halt_error or fatal_event(qmp.events)
            if reason is None:
                # Controlled halt is verified. Stop vCPUs, capture the screen, reject
                # any fatal QMP event before quit, then ask QEMU to exit. The host's
                # own host-qmp-quit SHUTDOWN event is allowed; guest shutdown/reset is not.
                require_no_fatal(qmp.events)
                qmp.command("stop")
                require_no_fatal(qmp.events)
                shot = screendump(qmp, log_dir)
                require_no_fatal(qmp.events)
                if after_stop is not None:
                    after_stop(qmp, log_dir, dump)
                    require_no_fatal(qmp.events)
                qmp.command("quit")
                code = proc.wait(timeout=5.0)
                state, info = validate_serial(serial.read_bytes(), final=True)
                if code != 0:
                    raise QmpError(f"QEMU exited with status {code}")
                if state != "complete":
                    raise QmpError(f"final serial check failed: {info}")
                require_no_fatal(qmp.events)
                passed = True
    except RunnerError:
        raise
    except QmpError as exc:
        reason = reason or str(exc)
    except subprocess.TimeoutExpired:
        reason = reason or "QEMU did not exit after QMP quit"
    except Exception as exc:
        reason = reason or f"internal error: {type(exc).__name__}: {exc}"
    finally:
        if qmp is not None:
            qmp.log.close()
        if proc is not None:
            if proc.poll() is None:
                terminate(proc)
            proc.wait()
            proc.stdin.close()
            proc.stdout.close()
        if dump:
            reglog.write_text(dump, encoding="utf-8")
    if not passed:
        reason = reason or "gate did not complete"
        print(f"{mode}: FAIL: {reason}; logs={log_dir}", file=sys.stderr)
        return 1
    print(f"{mode}: PASS; screendump={shot}; logs={log_dir}")
    return 0


def interactive(mode, image_raw, memory, timeout):
    env, image = os.environ, resolve(image_raw, "image")
    with tempfile.TemporaryDirectory(prefix="aorta-qemu-") as workdir:
        args = make_args(env, image, memory, mode, "stdio", None, workdir)
        try:
            proc = subprocess.Popen(args, env=env)
        except OSError as exc:
            raise RunnerError(f"failed to start QEMU: {exc}") from exc
        try:
            proc.wait(timeout=timeout)
        except subprocess.TimeoutExpired:
            print(f"qemu.py: timeout after {timeout:g}s; terminating QEMU", file=sys.stderr)
            return 124
        except KeyboardInterrupt:
            return 130
        finally:
            if proc.poll() is None:
                terminate(proc)
            proc.wait()
        return 128 - proc.returncode if proc.returncode < 0 else proc.returncode


def main():
    parser = argparse.ArgumentParser(description="Run an Aorta EFI image under QEMU/OVMF (TCG).")
    parser.add_argument("mode", choices=("run", "headless", "debug", "smoke", "test"))
    parser.add_argument("image")
    parser.add_argument("--memory", type=int, default=256, metavar="MIB")
    parser.add_argument("--timeout", type=float, default=None, metavar="SECONDS",
                        help="hard deadline (smoke/test default: 35; other modes: no timeout)")
    parser.add_argument("--log-dir", default="build/smoke", metavar="DIR")
    parser.add_argument("--expect-error", metavar="NAME", help="test negative: expect AORTA:ERROR:NAME")
    args = parser.parse_args()
    try:
        if args.memory <= 0:
            raise RunnerError("--memory must be a positive integer")
        if args.timeout is not None and (not math.isfinite(args.timeout) or args.timeout <= 0):
            raise RunnerError("--timeout must be a positive number")
        if args.expect_error is not None and (
                args.mode != "test" or not args.expect_error or "\n" in args.expect_error):
            raise RunnerError("--expect-error requires mode test and a non-empty NAME")
        if args.mode in ("smoke", "test"):
            timeout = SMOKE_TIMEOUT if args.timeout is None else args.timeout
            return gate(args.mode, args.image, args.memory, timeout, args.log_dir, args.expect_error)
        return interactive(args.mode, args.image, args.memory, args.timeout)
    except RunnerError as exc:
        print(f"qemu.py: error: {exc}", file=sys.stderr)
        return 2


if __name__ == "__main__":
    sys.exit(main())
