#!/usr/bin/env python3
"""Aorta v0.2.0 QEMU/OVMF exception suite (Python 3 stdlib only)."""
import argparse
import math
import re
import struct
import sys
import time
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT / "tools"))
import qemu  # noqa: E402
import check as check_tool  # noqa: E402

PAGE = 4096
LOW_CANONICAL = 1 << 47
KERNEL_BASE = 0x02000000
TABLE_BLOCK_BYTES = 24576
GDT_BYTES = 40
TSS_OFFSET, TSS_BYTES, TSS_LIMIT = 48, 104, 103
INFO_OFFSET, GUARD_OFFSET, IDT_OFFSET, IDT_BYTES = 152, 160, 4096, 4096
IST_OFFSET, IST_BYTES = 8192, 16384
FRAME_BYTES = 192
KERNEL_VERSION_LINE = "KERNEL:VERSION:0.2.0"
RFLAGS_RF = 1 << 16
ERR_CODE_VECTORS = frozenset((8, 10, 11, 12, 13, 14, 17, 21, 29, 30))
BEFORE_ORDER = ("rax", "rbx", "rcx", "rdx", "rsi", "rdi", "rbp", "r8", "r9",
                "r10", "r11", "r12", "r13", "r14", "r15", "rsp", "rflags")
FRAME_GPR_MAP = ((1, 14), (2, 13), (3, 12), (4, 11), (5, 10), (6, 9), (7, 8),
                 (8, 7), (9, 6), (10, 5), (11, 4), (12, 3), (13, 2), (14, 1), (15, 0))
CASES = ("normal", "bp", "ud", "gp")
CASE_CFG = {
    "normal": {"special": ("KERNEL_ENTRY", "VERSION", "TABLES_OK", "BLOOD_KERNEL_OK")},
    "bp": {"vector": 3, "name": "#BP", "has_error": 0, "error": 0,
           "prefix": "AORTA-EXCEPTION:", "token": "BP", "site_len": 1, "site_bytes": b"\xcc",
           "special": ("KERNEL_ENTRY", "VERSION", "BP", "TABLES_OK", "BLOOD_KERNEL_OK")},
    "ud": {"vector": 6, "name": "#UD", "has_error": 0, "error": 0,
           "prefix": "AORTA:PANIC:", "token": "PANIC", "site_len": 2, "site_bytes": b"\x0f\x0b",
           "special": ("KERNEL_ENTRY", "VERSION", "PANIC")},
    "gp": {"vector": 13, "name": "#GP", "has_error": 1, "error": 0x28,
           "prefix": "AORTA:PANIC:", "token": "PANIC", "site_len": 2, "site_bytes": b"\x8e\xd8",
           "special": ("KERNEL_ENTRY", "VERSION", "PANIC")},
}
EXCEPTION_LINE_RE = re.compile(
    r"^(AORTA-EXCEPTION:|AORTA:PANIC:)VECTOR=(\d+) NAME=(#[A-Z0-9]+) "
    r"RIP=0x([0-9a-fA-F]{16}) CS=0x([0-9a-fA-F]{16}) RFLAGS=0x([0-9a-fA-F]{16})"
    r"( ERROR=0x([0-9a-fA-F]{16}))?$"
)
REG_FIELDS = ("hlt", "cpl", "rip", "rflags", "cr2", "cs", "ss", "ds", "es",
              "gdt_base", "gdt_limit", "idt_base", "idt_limit",
              "tr_selector", "tr_base", "tr_limit")


class TestError(Exception):
    pass


def require(condition, message):
    if not condition:
        raise TestError(message)


def load_elf(path):
    data = path.read_bytes()
    require(len(data) >= 64 and data[:8] == b"\x7fELF\x02\x01\x01\x00",
            f"{path}: not little-endian SysV ELF64")
    (etype, machine, version, entry, phoff, _shoff, _flags, ehsize, phentsize,
     phnum, _shentsize, _shnum, _shstrndx) = struct.unpack_from("<HHIQQQIHHHHHH", data, 16)
    require((etype, machine, version) == (2, 62, 1) and ehsize == 64
            and phentsize == 56 and phoff and phnum
            and phoff + phnum * phentsize <= len(data),
            f"{path}: not x86-64 ET_EXEC with intact ELF headers")
    phdrs = []
    for i in range(phnum):
        values = struct.unpack_from("<IIQQQQQQ", data, phoff + i * phentsize)
        seg = dict(zip(("type", "flags", "offset", "vaddr", "paddr",
                        "filesz", "memsz", "align"), values))
        if seg["type"] == 1:
            phdrs.append(seg)
    require(len(phdrs) == 3 and [p["flags"] for p in phdrs] == [5, 4, 6],
            f"{path}: expected RX, R, RW PT_LOAD segments")
    return {"data": data, "entry": entry, "phdrs": phdrs}


def nm_symbols(path):
    try:
        entries = check_tool.nm(path)
    except check_tool.GateError as exc:
        raise TestError(str(exc)) from exc
    symbols = {}
    for addr, kind, name in entries:
        if name in symbols and symbols[name] != (addr, kind):
            raise TestError(f"{path}: conflicting symbol {name}")
        symbols[name] = (addr, kind)
    return symbols


def need_symbol(symbols, name, *, text=False, data=False):
    entry = symbols.get(name)
    require(entry is not None and entry[0] is not None and entry[1] not in ("U", "w", "v"),
            f"missing defined ELF symbol {name}")
    addr, kind = entry
    if text:
        require(kind in ("T", "t"), f"{name} is not a text symbol (kind {kind})")
    if data:
        require(kind in ("D", "d", "B", "b", "R", "r"), f"{name} is not a data/bss symbol (kind {kind})")
    return addr


def file_offset(elf, addr, size):
    for seg in elf["phdrs"]:
        if seg["vaddr"] <= addr and addr + size <= seg["vaddr"] + seg["filesz"]:
            return seg["offset"] + (addr - seg["vaddr"])
    raise TestError(f"address {addr:#x}+{size} is not in file-backed PT_LOAD")


def segment_contains(seg, addr, size):
    return seg["vaddr"] <= addr and addr + size <= seg["vaddr"] + seg["memsz"]


def validate_layout(elf, symbols):
    rw = elf["phdrs"][2]
    gdt = need_symbol(symbols, "aorta_gdt", data=True)
    tss = need_symbol(symbols, "aorta_tss", data=True)
    idt = need_symbol(symbols, "aorta_idt", data=True)
    ist_bottom = need_symbol(symbols, "aorta_ist_bottom", data=True)
    ist_top = need_symbol(symbols, "aorta_ist_top", data=True)
    bss_start = need_symbol(symbols, "aorta_bss_start")
    bss_end = need_symbol(symbols, "aorta_bss_end")
    hlt_loop = need_symbol(symbols, "aorta_halt.hlt_loop", text=True)
    require(gdt % PAGE == 0, f"aorta_gdt {gdt:#x} is not page aligned")
    require(tss == gdt + TSS_OFFSET, "aorta_tss != aorta_gdt + 48")
    require(idt == gdt + IDT_OFFSET, "aorta_idt != aorta_gdt + 4096")
    require(ist_bottom == gdt + IST_OFFSET, "aorta_ist_bottom != aorta_gdt + 8192")
    require(ist_top == ist_bottom + IST_BYTES, "aorta_ist_top != aorta_ist_bottom + 16384")
    require(idt % PAGE == 0 and ist_bottom % PAGE == 0 and ist_top % PAGE == 0,
            "IDT/IST bounds are not page aligned")
    require(bss_start < bss_end, "aorta_bss_start/end bounds invalid")
    require(segment_contains(rw, bss_start, bss_end - bss_start),
            "BSS is not inside the RW PT_LOAD")
    require(bss_start <= gdt and gdt + TABLE_BLOCK_BYTES <= bss_end,
            "exception table block is not inside kernel BSS")
    require(segment_contains(rw, gdt, TABLE_BLOCK_BYTES),
            "exception table block is not inside the RW PT_LOAD")
    ranges = (("GDT", gdt, GDT_BYTES), ("TSS", tss, TSS_BYTES),
              ("BootInfo ptr", gdt + INFO_OFFSET, 8), ("IDT", idt, IDT_BYTES),
              ("IST stack", ist_bottom, IST_BYTES))
    for index, (name_a, start_a, size_a) in enumerate(ranges):
        require(bss_start <= start_a and start_a + size_a <= bss_end, f"{name_a} range outside BSS")
        require(gdt <= start_a and start_a + size_a <= gdt + TABLE_BLOCK_BYTES,
                f"{name_a} range outside table block")
        for name_b, start_b, size_b in ranges[index + 1:]:
            require(start_a + size_a <= start_b or start_b + size_b <= start_a,
                    f"{name_a} overlaps {name_b}")
    return {"gdt": gdt, "tss": tss, "idt": idt, "ist_bottom": ist_bottom,
            "ist_top": ist_top, "hlt_loop": hlt_loop}


def validate_stubs(elf, symbols):
    """Require every ISR stub's exact prefix bytes and direct jmp to common."""
    rx = elf["phdrs"][0]
    data = elf["data"]
    common = need_symbol(symbols, "aorta_isr_common", text=True)
    for vector in range(256):
        addr = need_symbol(symbols, f"aorta_isr_{vector}", text=True)
        require(rx["vaddr"] <= addr < rx["vaddr"] + rx["filesz"],
                f"aorta_isr_{vector} is not in file-backed RX")
        start = rx["offset"] + (addr - rx["vaddr"])
        prefix = b"\x6a\x01" if vector in ERR_CODE_VECTORS else b"\x6a\x00\x6a\x00"
        prefix += (bytes((0x6a, vector)) if vector < 128
                   else b"\x68" + struct.pack("<I", vector))
        jump_len = 5 if start + len(prefix) < len(data) and data[start + len(prefix)] == 0xe9 else 2
        needed = len(prefix) + jump_len
        require((addr - rx["vaddr"]) + needed <= rx["filesz"] and start + needed <= len(data),
                f"aorta_isr_{vector}: truncated stub beyond RX/file bounds")
        require(data[start:start + len(prefix)] == prefix,
                f"aorta_isr_{vector}: prefix {data[start:start + len(prefix)].hex()} != {prefix.hex()}")
        pos = start + len(prefix)
        if data[pos] == 0xe9:
            rel, length = struct.unpack_from("<i", data, pos + 1)[0], 5
        elif data[pos] == 0xeb:
            rel, length = struct.unpack_from("<b", data, pos + 1)[0], 2
        else:
            raise TestError(f"aorta_isr_{vector}: expected direct jmp e9/eb")
        target = addr + len(prefix) + length + rel
        require(target == common,
                f"aorta_isr_{vector}: jmp {target:#x} != aorta_isr_common {common:#x}")


def validate_probe_static(elf, symbols, case):
    if case == "normal":
        for name in symbols:
            require(not check_tool.PROBE_SYMBOL_RE.match(name),
                    f"normal kernel image contains test probe symbol {name}")
        return None
    rx, rw = elf["phdrs"][0], elf["phdrs"][2]
    cfg = CASE_CFG[case]
    site = need_symbol(symbols, "probe_site", text=True)
    resume = need_symbol(symbols, "probe_resume", text=True)
    require(rx["vaddr"] <= site < rx["vaddr"] + rx["filesz"],
            "probe_site is not in file-backed RX")
    offset = file_offset(elf, site, cfg["site_len"])
    bytes_here = elf["data"][offset:offset + cfg["site_len"]]
    require(bytes_here == cfg["site_bytes"],
            f"{case}: probe_site bytes {bytes_here.hex()} != {cfg['site_bytes'].hex()}")
    require(resume == site + cfg["site_len"],
            f"{case}: probe_resume != probe_site + {cfg['site_len']}")
    sizes = {"probe_returns": 8, "probe_calls": 8, "probe_handler_rsp": 8,
             "probe_handler_flags": 8, "probe_frame": FRAME_BYTES,
             "probe_before": 17 * 8, "probe_after": 17 * 8}
    required = ["probe_returns", "probe_calls", "probe_handler_rsp",
                "probe_handler_flags", "probe_frame", "probe_before"]
    if case == "bp":
        required.append("probe_after")
    for name in required:
        addr = need_symbol(symbols, name, data=True)
        require(segment_contains(rw, addr, sizes[name]), f"{name} is not in RW PT_LOAD")


def validate_elf_artifacts(path, case):
    elf = load_elf(path)
    symbols = nm_symbols(path)
    layout = validate_layout(elf, symbols)
    validate_probe_static(elf, symbols, case)
    validate_stubs(elf, symbols)
    return {"elf": elf, "symbols": symbols, "layout": layout}


def scan_special(lines, case):
    cfg = CASE_CFG[case]
    tokens, filtered, parsed_exc = [], [], None
    for line in lines:
        if line == "AORTA-CPU:TABLES_OK":
            tokens.append("TABLES_OK")
            filtered.append("")
            continue
        if "AORTA-CPU:" in line:
            return "fail", f"malformed/unexpected CPU table line: {line[:160]!r}", None
        if line == KERNEL_VERSION_LINE:
            tokens.append("VERSION")
            filtered.append("")
            continue
        if line.startswith("KERNEL:VERSION:"):
            return "fail", f"unexpected kernel version line: {line[:160]!r}", None
        if line == "AORTA:KERNEL_ENTRY":
            tokens.append("KERNEL_ENTRY")
            filtered.append(line)
            continue
        if line == "AORTA:BLOOD_KERNEL_OK":
            tokens.append("BLOOD_KERNEL_OK")
            filtered.append(line)
            continue
        if "AORTA-EXCEPTION:" in line or "AORTA:PANIC:" in line:
            if case == "normal":
                return "fail", "unexpected exception/panic line in normal run", None
            match = EXCEPTION_LINE_RE.match(line)
            if match is None:
                return "fail", f"malformed exception/panic line: {line[:200]!r}", None
            prefix, vector, name, rip, cs, flags, _err, error = match.groups()
            parsed = {"prefix": prefix, "vector": int(vector), "name": name,
                      "rip": int(rip, 16), "cs": int(cs, 16), "rflags": int(flags, 16),
                      "error": int(error, 16) if error is not None else None}
            want_error = cfg["error"] if cfg["has_error"] else None
            if (prefix != cfg["prefix"] or parsed["vector"] != cfg["vector"]
                    or parsed["name"] != cfg["name"] or parsed["error"] != want_error):
                return "fail", f"{case}: wrong/malformed exception line: {line[:200]!r}", None
            tokens.append(cfg["token"])
            parsed_exc = parsed
            filtered.append("")
            continue
        if line.startswith("AORTA-") and not line.startswith("AORTA-MEM:"):
            return "fail", f"unexpected AORTA- line: {line[:160]!r}", None
        filtered.append(line)
    expected = list(cfg["special"])
    if tokens == expected:
        return "complete", None, (filtered, parsed_exc)
    if expected[:len(tokens)] == tokens:
        return "waiting", "missing special lines: " + ", ".join(expected[len(tokens):]), (filtered, parsed_exc)
    return "fail", f"wrong special line order/content: got {tokens}, expected {expected}", None


def validate_serial(data, case, final=False):
    text = data.decode("utf-8", "replace")
    parts = text.split("\n")
    tail = parts.pop()
    lines = [raw[:-1] if raw.endswith("\r") else raw for raw in parts]
    if tail and any(token in tail for token in
                    ("AORTA-EXCEPTION", "AORTA-", "AORTA:PANIC", "AORTA:", "AORTA-CPU",
                     "AORTA-MEM", "BOOT:MEMORY_MAP", "KERNEL:")):
        return ("fail" if final else "waiting"), f"incomplete line: {tail[:160]!r}"
    special_state, special_info, extra = scan_special(lines, case)
    if special_state == "fail":
        return "fail", special_info
    filtered, parsed_exc = extra
    expected = (qemu.FULL_MARKERS if case in ("normal", "bp")
                else qemu.FULL_MARKERS[:qemu.FULL_MARKERS.index("AORTA:KERNEL_ENTRY") + 1])
    marker_state, marker_info = qemu.check_serial(
        ("\n".join(filtered + [tail])).encode("utf-8"), expected, final=final, strict_full=True)
    if marker_state == "fail":
        return "fail", marker_info
    if marker_state != "complete":
        if final:
            return "fail", f"final serial check failed: {marker_info}"
        return marker_state, marker_info
    if special_state != "complete":
        if final:
            return "fail", f"final serial check failed: {special_info}"
        return "waiting", special_info
    return "complete", {"exception": parsed_exc}


def parse_registers(dump):
    def value(name):
        match = re.search(rf"(?:^|\s|,){name}\s*=\s*([0-9A-Fa-f]+)\b", dump)
        if not match:
            raise TestError(f"register dump missing {name}")
        return int(match.group(1), 16)

    def segment(name):
        match = re.search(rf"^\s*{name}\s*=\s*([0-9A-Fa-f]{{4}})\b", dump, re.M)
        if not match:
            raise TestError(f"register dump missing {name}")
        return int(match.group(1), 16)

    gdt = re.search(r"^GDT=\s*([0-9A-Fa-f]{16})\s+([0-9A-Fa-f]{8})\b", dump, re.M)
    idt = re.search(r"^IDT=\s*([0-9A-Fa-f]{16})\s+([0-9A-Fa-f]{8})\b", dump, re.M)
    tr = re.search(r"^\s*TR\s*=\s*([0-9A-Fa-f]{4})\s+([0-9A-Fa-f]{16})\s+([0-9A-Fa-f]{8})", dump, re.M)
    cpl = re.search(r"\bCPL=(\d+)\b", dump)
    if not gdt or not idt or not tr or not cpl:
        raise TestError("register dump missing GDT/IDT/TR/CPL lines")
    return {
        "dump": dump, "hlt": bool(re.search(r"\bHLT=1\b", dump)), "cpl": int(cpl.group(1)),
        "rip": value("RIP"), "rflags": value("RFL"), "cr2": value("CR2"),
        "cs": segment("CS"), "ss": segment("SS"), "ds": segment("DS"), "es": segment("ES"),
        "gdt_base": int(gdt.group(1), 16), "gdt_limit": int(gdt.group(2), 16),
        "idt_base": int(idt.group(1), 16), "idt_limit": int(idt.group(2), 16),
        "tr_selector": int(tr.group(1), 16), "tr_base": int(tr.group(2), 16),
        "tr_limit": int(tr.group(3), 16),
    }


def check_registers(regs, layout):
    issues = []
    if not regs["hlt"]:
        issues.append("stopped CPU HLT flag is not 1")
    if regs["cpl"] != 0:
        issues.append(f"stopped CPU CPL {regs['cpl']} != 0")
    if not qemu.registers_halted(regs["dump"]):
        issues.append("stopped CPU not in controlled halt (HLT=1, IF/DF clear)")
    if regs["rip"] != layout["hlt_loop"] + 1:
        issues.append(f"stopped RIP {regs['rip']:#x} != aorta_halt.hlt_loop+1 {layout['hlt_loop'] + 1:#x}")
    if regs["gdt_base"] != layout["gdt"] or regs["gdt_limit"] != 39:
        issues.append(f"GDTR {regs['gdt_base']:#x}/{regs['gdt_limit']} != aorta_gdt/39")
    if regs["idt_base"] != layout["idt"] or regs["idt_limit"] != 4095:
        issues.append(f"IDTR {regs['idt_base']:#x}/{regs['idt_limit']} != aorta_idt/4095")
    if (regs["tr_selector"], regs["tr_base"], regs["tr_limit"]) != (0x18, layout["tss"], TSS_LIMIT):
        issues.append("TR selector/base/limit != 0x18/aorta_tss/103")
    if regs["cs"] != 0x8:
        issues.append(f"CS selector {regs['cs']:#x} != 0x8")
    if regs["ss"] != 0x10 or regs["ds"] != 0x10 or regs["es"] != 0x10:
        issues.append(f"SS/DS/ES selectors {regs['ss']:#x}/{regs['ds']:#x}/{regs['es']:#x} != 0x10")
    return issues


def u16(data, off):
    return int.from_bytes(data[off:off + 2], "little")


def u32(data, off):
    return int.from_bytes(data[off:off + 4], "little")


def u64(data, off):
    return int.from_bytes(data[off:off + 8], "little")


def check_tables(tables, layout):
    issues = []
    if len(tables) < TABLE_BLOCK_BYTES:
        return [f"tables dump short: {len(tables)} bytes"], None
    if u64(tables, 0) != 0:
        issues.append(f"GDT null descriptor is {u64(tables, 0):#018x}")
    if u64(tables, 8) != 0x00AF9B000000FFFF:
        issues.append(f"GDT code descriptor {u64(tables, 8):#018x} != 0x00af9b000000ffff")
    if u64(tables, 16) != 0x00CF93000000FFFF:
        issues.append(f"GDT data descriptor {u64(tables, 16):#018x} != 0x00cf93000000ffff")
    desc = tables[24:40]
    limit = u16(desc, 0) | ((desc[6] & 0x0F) << 16)
    base = (desc[2] | (desc[3] << 8) | (desc[4] << 16) | (desc[7] << 24)
            | (int.from_bytes(desc[8:12], "little") << 32))
    access = desc[5]
    if limit != TSS_LIMIT or base != layout["tss"]:
        issues.append(f"GDT TSS limit/base {limit}/{base:#x} != 103/{layout['tss']:#x}")
    if (access & 0x80) == 0 or ((access >> 5) & 3) != 0 or (access & 0x10) != 0:
        issues.append(f"GDT TSS access byte {access:#04x} not present DPL0 system descriptor")
    if (access & 0x0F) != 0x0B:
        issues.append(f"GDT TSS type {access & 0x0F:#x} is not busy 64-bit TSS")
    if (desc[6] >> 4) != 0 or int.from_bytes(desc[12:16], "little") != 0:
        issues.append("GDT TSS descriptor reserved/granularity fields nonzero")
    tss = tables[TSS_OFFSET:TSS_OFFSET + TSS_BYTES]
    if u64(tss, 36) != layout["ist_top"]:
        issues.append(f"TSS IST1 {u64(tss, 36):#x} != aorta_ist_top {layout['ist_top']:#x}")
    if u16(tss, 102) != 104:
        issues.append(f"TSS I/O map base {u16(tss, 102)} != 104")
    return issues, u64(tables, INFO_OFFSET)


def check_idt(tables, symbols):
    issues = []
    for vector in range(256):
        offset = IDT_OFFSET + vector * 16
        entry = tables[offset:offset + 16]
        if len(entry) < 16:
            issues.append("IDT dump truncated")
            break
        target = u16(entry, 0) | (u16(entry, 6) << 16) | (u32(entry, 8) << 32)
        expected = symbols[f"aorta_isr_{vector}"][0]
        want_ist = 1 if vector == 8 else 0
        if (u16(entry, 2), entry[4], entry[5], u32(entry, 12)) != (8, want_ist, 0x8E, 0):
            issues.append(f"IDT[{vector}] selector/IST/type/reserved invalid")
        if target != expected:
            issues.append(f"IDT[{vector}] target {target:#x} != aorta_isr_{vector} {expected:#x}")
        if len(issues) > 16:
            issues.append("IDT issues truncated")
            break
    return issues


def check_bootinfo(fields, ptr, elf, layout):
    issues = []
    if len(fields) != 18:
        return [f"BootInfo dump has {len(fields)} qwords, expected 18"]
    (magic, version, size, fb_base, fb_size, width, height, stride, pixel_format,
     map_base, map_size, desc_size, desc_version, kernel_base, kernel_size,
     entry, stack_base, stack_size) = fields
    if magic != 0x3130304154524F41 or version != 1 or size != 144:
        issues.append("BootInfo header magic/version/size invalid")
    if not (fb_base and fb_base % 4 == 0 and width in range(640, 16385)
            and height in range(480, 16385) and width <= stride <= 65536
            and pixel_format in (0, 1) and fb_size >= 4 * stride * height
            and fb_base + fb_size <= LOW_CANONICAL):
        issues.append("BootInfo framebuffer geometry/format/range invalid")
    if not (map_base and map_base % PAGE == 0 and map_size > 0
            and map_size <= 16 * 1024 * 1024 and 40 <= desc_size <= 4096
            and desc_size % 8 == 0 and map_size % desc_size == 0 and desc_version == 1
            and map_base + map_size <= LOW_CANONICAL):
        issues.append("BootInfo memory-map range/layout invalid")
    expected_span_end = max((seg["vaddr"] + seg["memsz"] + PAGE - 1) & ~(PAGE - 1)
                            for seg in elf["phdrs"])
    if (kernel_base != KERNEL_BASE or kernel_size == 0 or kernel_size % PAGE != 0
            or kernel_base + kernel_size != expected_span_end or entry != elf["entry"]
            or not (kernel_base <= entry < kernel_base + kernel_size)):
        issues.append("BootInfo kernel range/entry does not match ELF")
    if not (stack_base and stack_base % PAGE == 0 and stack_size == 65536
            and stack_base + stack_size <= LOW_CANONICAL):
        issues.append("BootInfo stack base/size invalid")
    ranges = (("framebuffer", fb_base, fb_base + fb_size),
              ("memory map", map_base, map_base + map_size),
              ("kernel", kernel_base, kernel_base + kernel_size),
              ("stack", stack_base, stack_base + stack_size),
              ("BootInfo page", ptr, ptr + PAGE))
    for index, (name_a, start_a, end_a) in enumerate(ranges):
        if not (0 < start_a < end_a <= LOW_CANONICAL):
            issues.append(f"BootInfo {name_a} range not in low canonical window")
        if name_a == "kernel" and not (start_a <= layout["gdt"] and layout["ist_top"] <= end_a):
            issues.append("exception tables outside BootInfo kernel allocation")
        for name_b, start_b, end_b in ranges[index + 1:]:
            if start_a < end_b and start_b < end_a:
                issues.append(f"BootInfo {name_a} overlaps {name_b}")
    return issues


def validate_probe_data(case, data):
    issues = []
    cfg = CASE_CFG[case]
    frame = data.get("frame")
    if not isinstance(frame, list) or len(frame) != 24:
        return ["probe_frame is not a 24-qword copy"]
    if data.get("calls") != 1:
        issues.append(f"probe_calls {data.get('calls')!r} != 1")
    want_returns = 1 if case == "bp" else 0
    if data.get("returns") != want_returns:
        issues.append(f"probe_returns {data.get('returns')!r} != {want_returns}")
    expected_handler_rsp = (frame[22] & ~15) - FRAME_BYTES - 8
    if data.get("handler_rsp") != expected_handler_rsp:
        issues.append(f"probe_handler_rsp {data.get('handler_rsp')!r} != {expected_handler_rsp:#x}")
    handler_flags = data.get("handler_flags")
    if handler_flags is None or (handler_flags & 0x2) == 0 or (handler_flags & 0x600) != 0:
        issues.append(f"probe_handler_flags {handler_flags!r} must have bit1 set and DF/IF clear")
    expected_rip = data.get("resume" if case == "bp" else "site")
    if frame[16] != cfg["vector"]:
        issues.append(f"frame vector {frame[16]} != {cfg['vector']}")
    if frame[17] != cfg["has_error"] or frame[18] != cfg["error"]:
        issues.append(f"frame has_error/error {frame[17]}/{frame[18]:#x} != {cfg['has_error']}/{cfg['error']:#x}")
    if frame[19] != expected_rip:
        issues.append(f"frame RIP {frame[19]:#x} != expected {expected_rip:#x}")
    if frame[20] != 0x8 or frame[23] != 0x10:
        issues.append(f"frame CS/SS {frame[20]:#x}/{frame[23]:#x} != 0x8/0x10")
    if frame[0] != data.get("cr2"):
        issues.append(f"frame CR2 {frame[0]:#x} != QMP CR2 {data.get('cr2')!r}")
    stack_base, stack_size = data.get("stack_base"), data.get("stack_size")
    if stack_base is not None and stack_size is not None:
        if not (stack_base < frame[22] <= stack_base + stack_size):
            issues.append(f"frame RSP {frame[22]:#x} outside declared stack")
    before = data.get("before")
    if not isinstance(before, list) or len(before) != 17:
        issues.append(f"{case} probe_before is not a 17-qword snapshot")
        before = None
    if before is not None:
        if case == "bp":
            gprs = before[:15]
            if any(value == 0 for value in gprs) or len(set(gprs)) != 15:
                issues.append("BP probe_before GPR patterns are not distinct nonzero values")
        for frame_index, before_index in FRAME_GPR_MAP:
            if frame[frame_index] != before[before_index]:
                issues.append(f"frame {BEFORE_ORDER[before_index]} != probe_before")
        want_flags = before[16] if case == "bp" else (before[16] | RFLAGS_RF)
        if frame[21] != want_flags:
            issues.append(f"frame RFLAGS {frame[21]:#x} != expected {want_flags:#x}")
        if frame[22] != before[15]:
            issues.append(f"frame RSP {frame[22]:#x} != probe_before rsp {before[15]:#x}")
        if stack_base is not None and stack_size is not None:
            if not (stack_base < before[15] <= stack_base + stack_size):
                issues.append(f"probe_before rsp {before[15]:#x} outside declared stack")
    if case in ("ud", "gp") and (frame[21] & RFLAGS_RF) == 0:
        issues.append(f"{case.upper()} fault frame RFLAGS lacks RF=1")
    if frame[21] & 0x200:
        issues.append(f"frame RFLAGS {frame[21]:#x} has IF set")
    if case == "bp":
        after = data.get("after")
        if not isinstance(after, list) or len(after) != 17:
            issues.append("BP probe_after is not a 17-qword snapshot")
        elif before is not None:
            if (before[16] & 0x401) != 0x401:
                issues.append(f"BP probe_before flags {before[16]:#x} lack DF/CF=1")
            if after != before:
                for index, (a, b) in enumerate(zip(before, after)):
                    if a != b:
                        issues.append(f"BP probe_after[{BEFORE_ORDER[index]}] {b:#x} != before {a:#x}")
                        break
    elif case == "gp" and (frame[15] & 0xFFFF) != 0x28:
        issues.append(f"GP frame RAX low 16 bits {frame[15] & 0xFFFF:#x} != 0x28")
    serial = data.get("serial")
    if not isinstance(serial, dict):
        issues.append("missing parsed exception line")
    else:
        if serial.get("vector") != cfg["vector"] or serial.get("name") != cfg["name"]:
            issues.append("serial vector/name disagrees with case")
        if (serial.get("rip"), serial.get("cs"), serial.get("rflags")) != (frame[19], frame[20], frame[21]):
            issues.append("serial RIP/CS/RFLAGS disagree with saved frame")
        if serial.get("error") != (frame[18] if cfg["has_error"] else None):
            issues.append("serial ERROR disagrees with saved frame")
    return issues


def hmp_command(qmp, command):
    return qmp.command("human-monitor-command", {"command-line": command}, timeout=5.0)


def read_guest(qmp, addr, size, path, log, name, xp_qwords=None):
    path = Path(path)
    path.unlink(missing_ok=True)
    quoted = str(path).replace("\\", "\\\\").replace('"', '\\"')
    cmd = f'pmemsave 0x{addr:x} 0x{size:x} "{quoted}"'
    out = hmp_command(qmp, cmd)
    log.write(f"> {cmd}\n{out}\n")
    if not path.is_file() or path.stat().st_size != size:
        raise qemu.QmpError(f"pmemsave {name} at {addr:#x} size {size} failed")
    data = path.read_bytes()
    qwords = xp_qwords if xp_qwords is not None else min(16, (size + 7) // 8)
    if qwords:
        xp_cmd = f"xp /{qwords}gx 0x{addr:x}"
        log.write(f"> {xp_cmd}\n{hmp_command(qmp, xp_cmd)}\n")
    return data


def read_qwords(qmp, addr, count, log_dir, log, name, xp_qwords=None):
    raw = read_guest(qmp, addr, count * 8, log_dir / f"mem-{name}.bin",
                     log, name, xp_qwords if xp_qwords is not None else count)
    return [u64(raw, i * 8) for i in range(count)]


def make_after_stop(case, info):
    symbols, layout, elf = info["symbols"], info["layout"], info["elf"]

    def after_stop(qmp, log_dir, halt_dump):
        with (log_dir / "inspect.log").open("w", encoding="utf-8") as log:
            try:
                stop_dump = hmp_command(qmp, "info registers")
                log.write("== HMP info registers after stop ==\n" + stop_dump)
                if not stop_dump.endswith("\n"):
                    log.write("\n")
                regs = parse_registers(stop_dump)
                issues = check_registers(regs, layout)
                if halt_dump:
                    halt_regs = parse_registers(halt_dump)
                    if any(halt_regs[key] != regs[key] for key in REG_FIELDS):
                        issues.append("stopped register state differs from pre-stop halt state")
                else:
                    issues.append("missing pre-stop halted register dump")
                state, serial_info = validate_serial((log_dir / "serial.log").read_bytes(), case)
                if state != "complete":
                    raise qemu.QmpError(f"serial not complete while stopped: {state}: {serial_info}")
                tables = read_guest(qmp, layout["gdt"], TABLE_BLOCK_BYTES,
                                    log_dir / "mem-tables.bin", log, "tables", xp_qwords=8)
                table_issues, boot_ptr = check_tables(tables, layout)
                issues.extend(table_issues)
                if len(tables) >= GUARD_OFFSET + 8:
                    want_guard = 1 if case in ("ud", "gp") else 0
                    guard = u64(tables, GUARD_OFFSET)
                    if guard != want_guard:
                        issues.append(f"tables guard {guard} != {want_guard}")
                boot_fields = None
                if boot_ptr is None or boot_ptr == 0 or boot_ptr % PAGE != 0 \
                        or not (0 < boot_ptr < LOW_CANONICAL):
                    issues.append(f"table BootInfo pointer {boot_ptr!r} invalid")
                else:
                    boot_fields = read_qwords(qmp, boot_ptr, 18, log_dir, log, "bootinfo", 18)
                    issues.extend(check_bootinfo(boot_fields, boot_ptr, elf, layout))
                issues.extend(check_idt(tables, symbols))
                if case != "normal":
                    cfg = CASE_CFG[case]
                    site_raw = read_guest(qmp, symbols["probe_site"][0], cfg["site_len"],
                                          log_dir / "mem-probe-site.bin", log, "probe_site", 1)
                    if site_raw != cfg["site_bytes"]:
                        issues.append("guest probe_site bytes mismatch")
                    scalars = {}
                    for name in ("probe_returns", "probe_calls", "probe_handler_rsp",
                                 "probe_handler_flags"):
                        scalars[name] = read_qwords(qmp, symbols[name][0], 1, log_dir, log, name)[0]
                    data = {
                        "site": symbols["probe_site"][0], "resume": symbols["probe_resume"][0],
                        "returns": scalars["probe_returns"], "calls": scalars["probe_calls"],
                        "handler_rsp": scalars["probe_handler_rsp"],
                        "handler_flags": scalars["probe_handler_flags"],
                        "frame": read_qwords(qmp, symbols["probe_frame"][0], 24, log_dir, log, "probe_frame"),
                        "before": read_qwords(qmp, symbols["probe_before"][0], 17, log_dir, log, "probe_before"),
                        "serial": serial_info["exception"], "cr2": regs["cr2"],
                    }
                    if case == "bp":
                        data["after"] = read_qwords(qmp, symbols["probe_after"][0], 17, log_dir, log, "probe_after")
                    if boot_fields is not None:
                        data["stack_base"], data["stack_size"] = boot_fields[16], boot_fields[17]
                    issues.extend(validate_probe_data(case, data))
                for issue in issues:
                    log.write(f"FAIL: {issue}\n")
                if issues:
                    summary = "; ".join(issues[:8]) + (f" (+{len(issues) - 8} more)" if len(issues) > 8 else "")
                    raise qemu.QmpError(summary)
                log.write(f"PASS: {case} registers, tables, IDs, memory and probes verified\n")
            except (qemu.QmpError, TestError) as exc:
                log.write(f"FAIL: {exc}\n")
                log.flush()
                if isinstance(exc, TestError):
                    raise qemu.QmpError(str(exc)) from exc
                raise
            finally:
                log.flush()

    return after_stop


def encode_lines(lines):
    return ("\r\n".join(lines) + "\r\n").encode()


def synthetic_serial(case):
    m = list(qemu.FULL_MARKERS)
    site = KERNEL_BASE + 0x1000
    cfg = CASE_CFG[case]
    lines = (m[:5] + ["BOOT:MEMORY_MAP:bytes=96:desc=48:version=1:entries=2"]
             + m[5:8] + [KERNEL_VERSION_LINE])
    if case == "normal":
        lines.append("AORTA-CPU:TABLES_OK")
    elif case == "bp":
        lines += [f"AORTA-EXCEPTION:VECTOR=3 NAME=#BP RIP=0x{site + 1:016x} "
                  f"CS=0x{8:016x} RFLAGS=0x{0x403:016x}", "AORTA-CPU:TABLES_OK"]
    elif case == "ud":
        lines.append(f"AORTA:PANIC:VECTOR=6 NAME=#UD RIP=0x{site:016x} "
                     f"CS=0x{8:016x} RFLAGS=0x{0x10403:016x}")
    else:
        lines.append(f"AORTA:PANIC:VECTOR=13 NAME=#GP RIP=0x{site:016x} "
                     f"CS=0x{8:016x} RFLAGS=0x{0x10403:016x} ERROR=0x{0x28:016x}")
    if case in ("normal", "bp"):
        lines += [m[8], "AORTA-MEM:DESCRIPTORS=2 CONVENTIONAL_PAGES=10 CONVENTIONAL_REGIONS=1",
                  m[9], m[10], m[11]]
    return encode_lines(lines)


def synthetic_probe_data(case):
    site = KERNEL_BASE + 0x1000
    resume = site + (1 if case == "bp" else 2)
    stack_base, stack_size = 0x00100000, 65536
    rsp = stack_base + stack_size - 0x100
    cr2 = 0x12345678
    flags = 0x403
    cfg = CASE_CFG[case]
    patterns = [0x1111111111111111 * (i + 1) for i in range(15)]
    if case == "gp":
        patterns[0] = 0x1111111111110028
    before = patterns + [rsp, flags]
    saved_flags = flags if case == "bp" else (flags | RFLAGS_RF)
    frame = ([cr2] + [0] * 15
             + [cfg["vector"], cfg["has_error"], cfg["error"],
                resume if case == "bp" else site, 8, saved_flags, rsp, 0x10])
    for frame_index, before_index in FRAME_GPR_MAP:
        frame[frame_index] = before[before_index]
    return {
        "site": site, "resume": resume, "returns": 1 if case == "bp" else 0, "calls": 1,
        "handler_rsp": (rsp & ~15) - FRAME_BYTES - 8, "handler_flags": 0x2,
        "frame": frame, "before": before, "after": list(before) if case == "bp" else None,
        "serial": {"vector": cfg["vector"], "name": cfg["name"], "rip": frame[19],
                   "cs": frame[20], "rflags": frame[21],
                   "error": cfg["error"] if cfg["has_error"] else None},
        "cr2": cr2, "stack_base": stack_base, "stack_size": stack_size,
    }


def run_negative_self_tests():
    def serial_must_fail(data, case, label):
        require(validate_serial(data, case, final=True)[0] == "fail", f"{label} accepted")

    valid = {case: synthetic_serial(case) for case in CASES}
    for case in CASES:
        state, info = validate_serial(valid[case], case, final=True)
        require(state == "complete", f"valid {case} serial rejected: {info}")
    # 1. Wrong vector/name, RF semantics, and probe snapshot mutations.
    for case, old, new in (("bp", b"VECTOR=3 NAME=#BP", b"VECTOR=4 NAME=#UD"),
                           ("ud", b"VECTOR=6 NAME=#UD", b"VECTOR=6 NAME=#GP"),
                           ("gp", b"VECTOR=13 NAME=#GP", b"VECTOR=14 NAME=#PF")):
        mutated = valid[case].replace(old, new)
        require(mutated != valid[case], "wrong-vector mutation did not apply")
        serial_must_fail(mutated, case, f"wrong-vector mutation for {case}")
    for case in ("bp", "ud", "gp"):
        data = synthetic_probe_data(case)
        require(not validate_probe_data(case, data), f"valid {case} probe data rejected")
        data["frame"][16] = 4
        require(validate_probe_data(case, data), f"wrong frame vector accepted for {case}")
    for case in ("ud", "gp"):
        data = synthetic_probe_data(case)
        data["frame"][21] &= ~RFLAGS_RF
        data["serial"]["rflags"] = data["frame"][21]
        require(validate_probe_data(case, data), f"missing fault RF=1 accepted for {case}")
    data = synthetic_probe_data("bp")
    data["after"][0] ^= 1
    require(validate_probe_data("bp", data), "corrupted BP probe_after RAX accepted")
    data = synthetic_probe_data("bp")
    data["before"] = [0] * 17
    data["after"] = [0] * 17
    require(validate_probe_data("bp", data), "all-zero BP probe snapshot accepted")
    data = synthetic_probe_data("bp")
    data["handler_flags"] = 0
    require(validate_probe_data("bp", data), "uninitialized handler_flags accepted")
    results = [("wrong-vector", "wrong vector/name, RF semantics and probe mutations rejected")]
    # 2. Missing, duplicate, wrong-order and extra-after-fatal markers/telemetry/version.
    markers = list(qemu.FULL_MARKERS)
    missing = valid["normal"].replace((markers[11] + "\r\n").encode(), b"")
    serial_must_fail(missing, "normal", "missing marker")
    serial_must_fail(valid["bp"].replace(b"AORTA-CPU:TABLES_OK\r\n", b""), "bp", "missing TABLES_OK")
    serial_must_fail(valid["normal"].replace(
        b"BOOT:MEMORY_MAP:bytes=96:desc=48:version=1:entries=2\r\n", b""), "normal", "missing telemetry")
    duplicate = valid["normal"].replace((markers[4] + "\r\n").encode(),
                                        (markers[4] + "\r\n" + markers[4] + "\r\n").encode())
    serial_must_fail(duplicate, "normal", "duplicate marker")
    serial_must_fail(valid["normal"].replace((KERNEL_VERSION_LINE + "\r\n").encode(), b""),
                     "normal", "missing version")
    serial_must_fail(valid["normal"].replace(KERNEL_VERSION_LINE.encode(), b"KERNEL:VERSION:0.1.0"),
                     "normal", "wrong version")
    lines = valid["bp"].decode().split("\r\n")
    i_exc = next(i for i, line in enumerate(lines) if line.startswith("AORTA-EXCEPTION:"))
    i_tab = lines.index("AORTA-CPU:TABLES_OK")
    lines[i_exc], lines[i_tab] = lines[i_tab], lines[i_exc]
    serial_must_fail(("\r\n".join(lines)).encode(), "bp", "wrong BP special order")
    serial_must_fail(valid["ud"] + (markers[8] + "\r\n").encode(), "ud", "extra success after fatal")
    serial_must_fail(valid["gp"] + (markers[11] + "\r\n").encode(), "gp", "extra BOOT_SUCCESS after fatal")
    results.append(("missing-markers", "missing/duplicate/order/telemetry/version markers rejected"))
    # 3. RESET/GUEST_PANICKED/SHUTDOWN QMP events rejected by actual gate poll logic.
    deadline = time.monotonic() + 30.0
    reason = qemu.poll_failure("complete", {}, [{"event": "RESET"}], deadline, 35.0,
                               deadline - 10.0, None, False)
    require(reason == "guest reset event", f"RESET not rejected: {reason!r}")
    try:
        qemu.require_no_fatal([{"event": "RESET"}])
        raise AssertionError("require_no_fatal accepted RESET")
    except qemu.QmpError as exc:
        require(str(exc) == "guest reset event", f"require_no_fatal RESET: {exc}")
    reason = qemu.poll_failure("complete", {}, [{"event": "GUEST_PANICKED"}], deadline, 35.0,
                               deadline - 10.0, None, False)
    require(reason == "guest panic event", f"GUEST_PANICKED not rejected: {reason!r}")
    shutdown = {"event": "SHUTDOWN", "data": {"guest": True, "reason": "guest-shutdown"}}
    reason = qemu.poll_failure("complete", {}, [shutdown], deadline, 35.0,
                               deadline - 10.0, None, False)
    require(reason and reason.startswith("guest shutdown/return event"), f"SHUTDOWN not rejected: {reason!r}")
    results.append(("reset-event", "RESET/GUEST_PANICKED/SHUTDOWN QMP events rejected"))
    # 4. Expired deadline/timeout and premature exit rejected even after markers.
    reason = qemu.poll_failure("complete", {}, [], deadline, 35.0, deadline, None, False)
    require(reason and reason.startswith("timeout after 35s:"), f"late complete markers accepted: {reason!r}")
    reason = qemu.poll_failure("waiting", "missing markers", [], deadline, 35.0, deadline, None, False)
    require(reason and "missing markers" in reason, f"waiting deadline not timeout: {reason!r}")
    reason = qemu.poll_failure("complete", {}, [], deadline, 35.0, deadline - 1.0, 1, False)
    require(reason == "QEMU exited before controlled halt (return/reset)",
            f"premature exit accepted: {reason!r}")
    results.append(("expired-deadline", "expired deadline and premature exit rejected"))
    for name, detail in results:
        print(f"selftest: PASS {name} ({detail})")
    print(f"tests/exceptions.py: selftest PASS [{len(results)} negative groups]")
    return results


def check_artifacts(build, case):
    if case == "normal":
        elf_path, img_path = build / "aorta.elf", build / "aorta.img"
        log_dir = build / "exceptions" / "normal"
    else:
        case_dir = build / "exceptions" / case
        elf_path, img_path, log_dir = case_dir / "aorta.elf", case_dir / "aorta.img", case_dir
    for path in (elf_path, img_path):
        if not path.is_file() or path.stat().st_size == 0:
            raise TestError(f"missing build output: {path}")
    return elf_path, img_path, log_dir


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("build_dir", type=Path, nargs="?")
    parser.add_argument("--timeout", type=float, default=35.0)
    parser.add_argument("--self-test", action="store_true")
    args = parser.parse_args()
    if not math.isfinite(args.timeout) or args.timeout <= 0:
        sys.exit("tests/exceptions.py: --timeout must be a positive number")
    try:
        run_negative_self_tests()
    except (TestError, qemu.RunnerError, qemu.QmpError) as exc:
        print(f"tests/exceptions.py: selftest FAIL: {exc}", file=sys.stderr)
        return 1
    if args.self_test:
        return 0
    if args.build_dir is None:
        print("tests/exceptions.py: error: build_dir is required (or use --self-test)", file=sys.stderr)
        return 2
    build = args.build_dir if args.build_dir.is_absolute() else ROOT / args.build_dir
    if not build.is_dir():
        print(f"tests/exceptions.py: build directory not found: {build}", file=sys.stderr)
        return 2
    failed, cases = 0, []
    for case in CASES:
        try:
            elf_path, img_path, log_dir = check_artifacts(build, case)
            info = validate_elf_artifacts(elf_path, case)
            cases.append((case, img_path, log_dir, info))
        except TestError as exc:
            print(f"FAIL {case}: static validation: {exc}")
            failed += 1
    for case, img_path, log_dir, info in cases:
        log_dir.mkdir(parents=True, exist_ok=True)
        (log_dir / "inspect.log").unlink(missing_ok=True)
        for old in log_dir.glob("mem-*.bin"):
            old.unlink(missing_ok=True)
        validator = lambda data, final=False, c=case: validate_serial(data, c, final=final)
        rc = qemu.gate("test", str(img_path), 256, args.timeout, str(log_dir),
                       serial_validator=validator, after_stop=make_after_stop(case, info))
        if rc:
            failed += 1
            print(f"FAIL {case} logs={log_dir}")
            continue
        print(f"PASS {case} logs={log_dir}")
    print(f"tests/exceptions.py: {'PASS' if not failed else f'FAIL ({failed} case(s))'} [{len(CASES)} cases]")
    return 1 if failed else 0


if __name__ == "__main__":
    sys.exit(main())
