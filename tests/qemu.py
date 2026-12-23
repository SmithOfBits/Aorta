#!/usr/bin/env python3
"""Aorta QEMU positive/malformed-ELF test suite (Python 3 stdlib only)."""
import argparse
import struct
import subprocess
import sys
import tempfile
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
# ELF64 little-endian header and program-header field offsets.
E_MACHINE, E_ENTRY, E_PHOFF, E_PHENTSIZE, E_PHNUM = 0x12, 0x18, 0x20, 0x36, 0x38
P_TYPE, P_FILESZ, P_MEMSZ = 0x00, 0x20, 0x28
NEGATIVES = [
    ("missing", "MISSING"), ("empty", "EMPTY"), ("magic", "MAGIC"), ("format", "FORMAT"),
    ("arch", "ARCH"), ("truncated", "TRUNCATED"), ("segment-size", "SEGMENT_SIZE"), ("entry", "ENTRY"),
    ("segment-range", "SEGMENT_RANGE"), ("headers", "HEADERS")]

def u(fmt, data, off):
    return struct.unpack_from(fmt, data, off)[0]

def first_load(data):
    phoff, entsize, phnum = u("<Q", data, E_PHOFF), u("<H", data, E_PHENTSIZE), u("<H", data, E_PHNUM)
    if entsize < 56:
        raise ValueError("ELF phentsize is smaller than 56")
    for off in range(phoff, phoff + phnum * entsize, entsize):
        if off + 56 > len(data):
            raise ValueError("program header table is truncated")
        if u("<I", data, off + P_TYPE) == 1:
            return off
    raise ValueError("ELF has no PT_LOAD program header")

def fixture(name, raw):
    b = bytearray(raw)
    if name == "empty":
        return b""
    if name == "magic":
        b[:4] = b"NOPE"
    elif name == "format":
        b[4] = 1  # EI_CLASS=ELFCLASS32, not ELF64
    elif name == "arch":
        struct.pack_into("<H", b, E_MACHINE, 183)  # AArch64, not x86-64
    elif name == "truncated":
        return bytes(b[:32])
    elif name == "segment-size":
        off = first_load(b)
        struct.pack_into("<Q", b, off + P_FILESZ, u("<Q", b, off + P_MEMSZ) + 1)
    elif name == "entry":
        struct.pack_into("<Q", b, E_ENTRY, 0)
    elif name == "segment-range":
        struct.pack_into("<Q", b, first_load(b) + P_MEMSZ, 16 * 1024 * 1024 + 1)
    elif name == "headers":
        struct.pack_into("<Q", b, E_PHOFF, 0xFFFFFFFFFFFFFFF8)
    else:
        raise ValueError(f"unknown fixture: {name}")
    return bytes(b)
def main():
    ap = argparse.ArgumentParser(description=__doc__)
    ap.add_argument("build_dir", type=Path)
    ap.add_argument("--timeout", type=float, default=35.0)
    args = ap.parse_args()
    build = args.build_dir if args.build_dir.is_absolute() else ROOT / args.build_dir
    boot, elf = build / "BOOTX64.EFI", build / "aorta.elf"
    for path in (boot, elf):
        if not path.is_file() or path.stat().st_size == 0:
            sys.exit(f"tests/qemu.py: missing build output: {path}")
    raw = elf.read_bytes()
    if (len(raw) < 64 or raw[:4] != b"\x7fELF" or raw[4] != 2 or raw[5] != 1
            or u("<H", raw, E_MACHINE) != 62):
        sys.exit(f"tests/qemu.py: not ELF64 little-endian x86-64: {elf}")
    first_load(raw)
    tests = build / "tests"
    tests.mkdir(parents=True, exist_ok=True)
    cases = [("positive-128m", 128, None, "raw"), ("positive-512m", 512, None, "raw")]
    cases += [(name, 256, expect, name) for name, expect in NEGATIVES]
    failed = 0
    with tempfile.TemporaryDirectory(prefix="aorta-qemu-tests-") as tmp:
        tmp = Path(tmp)
        for name, memory, expect, kind in cases:
            img, fx = tmp / f"{name}.img", tmp / f"{name}.elf"
            img_cmd = ["bash", str(ROOT / "tools/image.sh"), str(img), str(boot)]
            if kind != "missing":
                fx.write_bytes(raw if kind == "raw" else fixture(kind, raw))
                img_cmd.append(str(fx))
            log_dir = tests / name
            cmd = [sys.executable, str(ROOT / "tools/qemu.py"), "test", str(img),
                   "--memory", str(memory), "--timeout", f"{args.timeout:g}", "--log-dir", str(log_dir)]
            if expect:
                cmd += ["--expect-error", expect]
            irc = subprocess.run(img_cmd, cwd=ROOT, stdout=subprocess.DEVNULL).returncode
            rc = 1 if irc else subprocess.run(cmd, cwd=ROOT).returncode
            img.unlink(missing_ok=True)
            print(f"{'PASS' if rc == 0 else 'FAIL'} {name} memory={memory}MiB logs={log_dir}")
            failed += rc != 0
    print(f"tests/qemu.py: {'PASS' if not failed else f'FAIL ({failed} case(s))'} [{len(cases)} cases]")
    return 1 if failed else 0

if __name__ == "__main__":
    sys.exit(main())
