#!/usr/bin/env python3
"""Aorta gate: EFI bootloader and fixed physical ELF64 kernel."""
import re, struct, subprocess, sys
from pathlib import Path
PAGE, KERNEL_BASE, KERNEL_MAX_END = 0x1000, 0x02000000, 0x03000000
BOOT_OBJECTS = ["boot.obj", "io.obj", "handoff.obj"]
KERNEL_OBJECTS = ["kernel.o", "io.o", "screen.o", "kernel-extras.o", "exceptions.o"]
FORBIDDEN_DIRS = (("ImportTable", "import"), ("TLSTable", "TLS"), ("DelayImportDescriptor", "delay-import"))
SYSCALL_RE = re.compile(r"\b(?:syscallq?|sysenter|sysexit|sysretq?|swapgs|rdfsbase|rdgsbase|wrfsbase|wrgsbase)\b")
SIMD_RE = re.compile(r"\b(?:xmm|ymm|zmm)\d+\b|\bmm[0-7]\b|\bst\(\d\)|\bk[0-7]\b|\btmm[0-7]\b")
TLS_RE = re.compile(r"\b(?:fs|gs)\b")
FP_STATE = {"wait", "emms", "ldmxcsr", "stmxcsr", "vldmxcsr", "vstmxcsr", "xgetbv", "xsetbv", "vzeroupper", "vzeroall"}
PREFIXES = {"lock", "rep", "repe", "repz", "repne", "repnz", "bnd", "notrack", "data16", "addr32"}
PROBE_SYMBOL_RE = re.compile(r"^(?:__wrap_|__real_|__probe_|probe_|aorta_probe_)")
class GateError(Exception):
    pass
def run(*cmd):
    try:
        proc = subprocess.run(cmd, text=True, capture_output=True)
    except OSError as exc:
        raise GateError(f"cannot run {cmd[0]}: {exc}")
    if proc.returncode:
        lines = proc.stderr.strip().splitlines()
        raise GateError(f"{Path(cmd[0]).name} failed ({proc.returncode}): {lines[0] if lines else 'no stderr'}")
    return proc.stdout
def problem(issues, source, message):
    issues.append(f"{source}: {message}")
def number_field(text, name):
    match = re.search(rf"^\s*{name}:\s+(0x[0-9A-Fa-f]+|[0-9]+)(?:\s|$)", text, re.M)
    if not match:
        return None
    token = match.group(1)
    return int(token, 16) if token.startswith("0x") else int(token, 10)
def nm(path):
    entries = []
    for line in run("llvm-nm", str(path)).splitlines():
        parts = line.split()
        if len(parts) >= 2 and len(parts[-2]) == 1:
            address = int(parts[-3], 16) if len(parts) >= 3 and re.fullmatch(r"[0-9A-Fa-f]+", parts[-3]) else None
            entries.append((address, parts[-2], parts[-1]))
    return entries
def map_values(text, name):
    pattern = re.compile(r"^\s*[0-9A-Fa-f]{4}:[0-9A-Fa-f]{8}\s+" + re.escape(name) + r"\s+([0-9A-Fa-f]{16})\s")
    return [int(match.group(1), 16) for line in text.splitlines() if (match := pattern.match(line))]

def check_pe(path, issues):
    data = path.read_bytes()
    name = path.name
    text = run("llvm-readobj", "--file-headers", "--sections", "--coff-basereloc", "--coff-imports", "--coff-tls-directory", str(path))
    if "Format: COFF-x86-64" not in text or "ImageOptionalHeader" not in text:
        raise GateError(f"{name}: not a PE32+ x86-64 image")
    if (
        "Machine: IMAGE_FILE_MACHINE_AMD64 (0x8664)" not in text or "Magic: 0x20B" not in text
        or "Subsystem: IMAGE_SUBSYSTEM_EFI_APPLICATION (0xA)" not in text or "IMAGE_FILE_RELOCS_STRIPPED" in text
    ):
        problem(issues, name, "not AMD64 PE32+ EFI Application, or relocations stripped")
    keys = ("AddressOfEntryPoint", "ImageBase", "SectionAlignment", "FileAlignment", "SizeOfImage", "SizeOfHeaders")
    values = [number_field(text, key) for key in keys]
    if None in values:
        raise GateError(f"{name}: missing required PE header fields: {', '.join(k for k, v in zip(keys, values) if v is None)}")
    entry, base, salign, falign, image_size, headers_size = values
    if salign == 0 or falign == 0 or salign & (salign - 1) or falign & (falign - 1):
        raise GateError(f"{name}: SectionAlignment/FileAlignment must be positive powers of two")
    sections = []
    for block in re.findall(r"Section \{\n(.*?)\n  \}", text, re.S):
        name_match = re.search(r"^\s*Name:\s*(\S+)", block, re.M)
        chars_match = re.search(r"Characteristics \[\s*\(0x([0-9A-Fa-f]+)\)", block)
        if not name_match or not chars_match:
            continue
        section = {"name": name_match.group(1), "va": number_field(block, "VirtualAddress") or 0,
                   "virt": number_field(block, "VirtualSize") or number_field(block, "RawDataSize") or 0,
                   "ptr": number_field(block, "PointerToRawData") or 0, "raw": number_field(block, "RawDataSize") or 0,
                   "ch": int(chars_match.group(1), 16)}
        sections.append(section)
        if not section["va"] or not section["virt"] or section["va"] % salign or section["va"] + section["virt"] > image_size:
            problem(issues, name, f"section {section['name']} virtual bounds invalid")
        raw_bad = section["ptr"] < headers_size or section["ptr"] % falign or section["raw"] % falign or section["ptr"] + section["raw"] > len(data)
        if section["raw"] and raw_bad:
            problem(issues, name, f"section {section['name']} raw bounds invalid")
        if (section["ch"] & 0xA0000000) == 0xA0000000:
            problem(issues, name, f"section {section['name']} is writable and executable")
    entry_section = next((s for s in sections if s["va"] <= entry < s["va"] + s["virt"]), None)
    if not entry or not entry_section or entry_section["name"] != ".text" or not entry_section["ch"] & 0x20000000:
        problem(issues, name, f"entry {entry:#x} is not in executable .text")
    for field, label in FORBIDDEN_DIRS:
        if number_field(text, field + "RVA") or number_field(text, field + "Size"):
            problem(issues, name, f"{label} directory is non-empty")
    targets = []
    if not number_field(text, "BaseRelocationTableRVA") or not number_field(text, "BaseRelocationTableSize"):
        problem(issues, name, "missing DIR64 base-relocation directory")
    for kind, address in re.findall(r"Entry \{\n\s+Type: (\w+)\n\s+Address: 0x([0-9A-Fa-f]+)\n\s+\}", text):
        target = int(address, 16)
        section = next((s for s in sections if s["va"] <= target < s["va"] + s["virt"]), None)
        if kind == "ABSOLUTE":
            continue
        if kind == "DIR64":
            if section and target + 8 <= section["va"] + section["virt"] and not section["ch"] & 0x02000000:
                targets.append(target)
            else:
                problem(issues, name, f"DIR64 target {target:#x} outside loaded section")
        elif kind == "HIGHLOW" and section and section["name"] == ".text":
            problem(issues, name, f"HIGHLOW (ADDR32) text relocation at RVA {target:#x} (non-PIC)")
        else:
            problem(issues, name, f"unsupported base relocation {kind} at RVA {target:#x}")
    if not targets:
        problem(issues, name, "no DIR64 base-relocation entries")
    return {"entry": entry, "base": base, "sections": sections, "targets": targets}
def check_objects(build_dir, kind, names, entry_obj, entry_symbol, linker_symbols, issues):
    defined, undefined, anchors = set(), set(), set()
    for name in names:
        path = build_dir / name
        if kind == "coff":
            text = run("llvm-readobj", "--file-header", "--relocations", "--expand-relocs", str(path))
            valid = "Format: COFF-x86-64" in text and "IMAGE_FILE_MACHINE_AMD64 (0x8664)" in text and "OptionalHeaderSize: 0" in text
            for match in re.finditer(r"Section \(\d+\) ([^{\s]+) \{(.*?)\n  \}", text, re.S):
                if match.group(1).startswith(".text") and "IMAGE_REL_AMD64_ADDR32 (" in match.group(2):
                    problem(issues, name, "HIGHLOW (ADDR32) text relocation (non-PIC)")
        else:
            text = run("llvm-readobj", "--file-header", str(path))
            valid = "Format: elf64-x86-64" in text and "Type: Relocatable (0x1)" in text and "Machine: EM_X86_64 (0x3E)" in text
        if not valid:
            problem(issues, name, f"not an x86-64 {kind} object")
        symbols = nm(path)
        if kind == "elf":
            for _, _, symbol in symbols:
                if PROBE_SYMBOL_RE.match(symbol):
                    problem(issues, name, f"test probe symbol present in normal kernel object: {symbol}")
        if name == entry_obj and not any(kind == "T" and symbol == entry_symbol for _, kind, symbol in symbols):
            problem(issues, name, f"no defined external .text symbol {entry_symbol}")
        for _, symbol_kind, symbol in symbols:
            if kind == "coff" and "anchor" in symbol.lower() and symbol_kind not in ("U", "w", "v", "T", "t"):
                anchors.add(symbol)
            if symbol_kind.isupper() and symbol_kind != "U":
                defined.add(symbol)
            if symbol_kind in ("U", "w", "v"):
                undefined.add(symbol)
    for symbol in sorted(undefined - defined - linker_symbols):
        issues.append(f"unresolved {kind} object symbol: {symbol}")
    return sorted(anchors)
def check_map(path, pe, anchors, issues):
    text = path.read_text(errors="replace")
    name = path.name
    if pe["base"] + pe["entry"] not in map_values(text, "efi_main"):
        problem(issues, name, "efi_main is not at the PE entry point")
    entry = re.search(r"entry point at\s+([0-9A-Fa-f]+):([0-9A-Fa-f]+)", text)
    index = int(entry.group(1), 16) if entry else 0
    if not entry or index < 1 or index > len(pe["sections"]) or pe["sections"][index - 1]["va"] + int(entry.group(2), 16) != pe["entry"]:
        problem(issues, name, "entry point disagrees with PE AddressOfEntryPoint")
    for anchor in anchors:
        entries = map_values(text, anchor)
        if not entries:
            problem(issues, name, f"anchor {anchor} missing from map")
        for value in entries:
            if value - pe["base"] not in pe["targets"]:
                problem(issues, name, f"anchor {anchor} at {value:#x} lacks a DIR64 relocation")
def check_disasm(path, issues, require_hlt):
    text = run("llvm-objdump", "-d", "--no-show-raw-insn", "--x86-asm-syntax=intel", str(path))
    seen, count, hlt = set(), 0, 0
    for line in text.splitlines():
        match = re.match(r"^\s*[0-9A-Fa-f]+:\s+(.*?)\s*$", line)
        if not match:
            continue
        instruction = re.sub(r"<[^>]*>", "", match.group(1).split("#", 1)[0]).strip()
        if not instruction:
            continue
        count += 1
        lower = instruction.lower()
        tokens = lower.replace(",", " ").split()
        mnemonic = next((token for token in tokens if token not in PREFIXES), "")
        if mnemonic == "hlt":
            hlt += 1
        reason = None
        fp_instruction = mnemonic.startswith("f") and mnemonic != "fence"
        fp_instruction = fp_instruction or mnemonic in FP_STATE or mnemonic.startswith(("xsave", "xrstor"))
        if mnemonic == "sti":
            reason = "sti instruction (interrupts must remain disabled)"
        elif SYSCALL_RE.search(lower) or (mnemonic == "int" and (len(tokens) < 2 or tokens[1] not in ("3", "0x3"))):
            reason = "syscall/interrupt instruction"
        elif SIMD_RE.search(lower) or fp_instruction:
            reason = "SIMD/FP instruction"
        elif TLS_RE.search(lower):
            reason = "FS/GS/TLS register reference"
        if reason and reason not in seen:
            issues.append(f"{path.name}: forbidden {reason}: {line.strip()}")
            seen.add(reason)
    if not count or (require_hlt and not hlt):
        issues.append(f"{path.name}: missing disassembly or hlt/halt instruction")

def check_kernel(path, issues):
    data = path.read_bytes()
    name = path.name
    if len(data) < 64 or data[:8] != b"\x7fELF\x02\x01\x01\x00":
        raise GateError(f"{name}: not SysV ELF64 little-endian version 1")
    fields = struct.unpack_from("<HHIQQQIHHHHHH", data, 16)
    etype, machine, version, entry, phoff, shoff, _, ehsize, phentsize, phnum, shentsize, shnum, _ = fields
    if (etype, machine, version) != (2, 62, 1) or ehsize != 64 or phentsize != 56 or shentsize != 64:
        raise GateError(f"{name}: not x86-64 ET_EXEC with expected ELF header sizes")
    if phnum != 3 or not shnum or phoff < 64 or phoff % 8 or phoff + phnum * 56 > PAGE:
        raise GateError(f"{name}: expected three program headers in first page and intact section headers")
    if phoff + phnum * 56 > len(data) or shoff + shnum * 64 > len(data):
        raise GateError(f"{name}: truncated ELF tables")
    segment_keys = ("type", "flags", "offset", "vaddr", "paddr", "filesz", "memsz", "align")
    segments = [dict(zip(segment_keys, struct.unpack_from("<IIQQQQQQ", data, phoff + i * 56))) for i in range(3)]
    if segments[0]["offset"] != PAGE:
        problem(issues, name, "PT_LOAD[0] p_offset must be 0x1000")
    if any(s["type"] != 1 for s in segments):
        problem(issues, name, "program headers must be three PT_LOADs")
    if [s["flags"] for s in segments] != [5, 4, 6]:
        problem(issues, name, "PT_LOAD flags must be RX, R, RW in order")
    expected_va, previous_file_end = KERNEL_BASE, phoff + phnum * 56
    for index, s in enumerate(segments):
        label = f"PT_LOAD[{index}]"
        if not s["filesz"] or not s["memsz"] or s["filesz"] > s["memsz"]:
            problem(issues, name, f"{label}: invalid/nonempty segment sizes")
        if s["align"] != PAGE or s["vaddr"] % PAGE or s["offset"] % PAGE or s["paddr"] != s["vaddr"]:
            problem(issues, name, f"{label}: p_align {s['align']:#x}, VA/PA alignment or identity invalid")
        if s["offset"] < previous_file_end or s["offset"] + s["filesz"] > len(data):
            problem(issues, name, f"{label}: file span must follow PHDR table, ascending and non-overlapping")
        previous_file_end = s["offset"] + s["filesz"]
        page_end = (s["vaddr"] + s["memsz"] + PAGE - 1) & ~(PAGE - 1)
        if s["vaddr"] != expected_va:
            problem(issues, name, f"{label}: virtual span is not contiguous/page-rounded")
        if s["vaddr"] < KERNEL_BASE or page_end > KERNEL_MAX_END:
            problem(issues, name, f"{label}: virtual span outside [0x02000000, 0x03000000]")
        expected_va = page_end
    if segments[2]["memsz"] <= segments[2]["filesz"]:
        problem(issues, name, "RW PT_LOAD lacks BSS (p_memsz > p_filesz required)")
    for index in range(shnum):
        values = struct.unpack_from("<IIQQQQIIQQ", data, shoff + index * 64)
        section_type, flags, offset, size = values[1], values[2], values[4], values[5]
        if section_type in (4, 6, 9, 11) or flags & 0x400 or (flags & 5) == 5 or (section_type != 8 and offset + size > len(data)):
            problem(issues, name, f"section {index} invalid type/flags/bounds")
    symbols = nm(path)
    issues.extend(f"{name}: undefined kernel symbol {symbol}" for _, kind, symbol in symbols if kind in ("U", "w", "v"))
    for _, _, symbol in symbols:
        if PROBE_SYMBOL_RE.match(symbol):
            problem(issues, name, f"test probe symbol present: {symbol}")
    rx = segments[0]
    entries = [address for address, kind, symbol in symbols if symbol == "kernel_main" and kind in ("T", "W") and address is not None]
    if not entries:
        problem(issues, name, "kernel_main global text symbol missing")
    else:
        kernel_main = entries[0]
        if entry != kernel_main or not rx["vaddr"] <= kernel_main < rx["vaddr"] + rx["filesz"]:
            problem(issues, name, f"kernel_main {kernel_main:#x} must equal e_entry {entry:#x} in file-backed RX")
    exception_entries = [address for address, kind, symbol in symbols if symbol == "exception_dispatch" and kind in ("T", "W") and address is not None]
    if not exception_entries:
        problem(issues, name, "exception_dispatch global text symbol missing")
    elif not rx["vaddr"] <= exception_entries[0] < rx["vaddr"] + rx["filesz"]:
        problem(issues, name, f"exception_dispatch {exception_entries[0]:#x} must be in file-backed RX")
def main(argv):
    args = [arg for arg in argv[1:] if arg != "--efi-only"]
    efi_only = "--efi-only" in argv[1:]
    if len(args) != 1 or any(arg.startswith("-") for arg in args):
        print("usage: python3 tools/check.py [--efi-only] <build/MODE>", file=sys.stderr)
        return 2
    build_dir = Path(args[0])
    if not build_dir.is_dir():
        print(f"check: build directory not found: {build_dir}", file=sys.stderr)
        return 2
    issues, warnings = [], []
    try:
        required = ["BOOTX64.EFI", "BOOTX64.map", "boot.obj", "io.obj"]
        if not efi_only:
            required += ["aorta.elf", "handoff.obj"] + KERNEL_OBJECTS
        missing = [name for name in required if not (build_dir / name).is_file()]
        if missing:
            raise GateError(f"missing required artifact(s): {', '.join(missing)}")
        efi_path = build_dir / "BOOTX64.EFI"
        pe = check_pe(efi_path, issues)
        boot_names = list(BOOT_OBJECTS)
        if efi_only and not (build_dir / "handoff.obj").is_file():
            boot_names = boot_names[:2]
            warnings.append("handoff.obj absent (allowed with --efi-only)")
        anchors = check_objects(build_dir, "coff", boot_names, "boot.obj", "efi_main", {"__ImageBase"}, issues)
        check_map(build_dir / "BOOTX64.map", pe, anchors, issues)
        check_disasm(efi_path, issues, require_hlt=True)
        if not efi_only:
            linker_symbols = {"aorta_bss_start", "aorta_bss_end"}
            check_objects(build_dir, "elf", KERNEL_OBJECTS, "kernel.o", "kernel_main", linker_symbols, issues)
            kernel_path = build_dir / "aorta.elf"
            check_kernel(kernel_path, issues)
            check_disasm(kernel_path, issues, require_hlt=True)
    except (GateError, OSError) as exc:
        issues.append(str(exc))
    for warning in warnings:
        print(f"WARN: {warning}")
    for issue in issues:
        print(f"FAIL: {issue}")
    print(f"check: {'FAIL' if issues else 'OK'} ({len(issues)} failure(s), {len(warnings)} warning(s))")
    return 1 if issues else 0
if __name__ == "__main__":
    sys.exit(main(sys.argv))
