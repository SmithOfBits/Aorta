#!/usr/bin/env python3
"""Freestanding Aorta codegen: boot COFF (efi_main) and kernel ELF (kernel_main,
exception_dispatch). Usage: python3 tools/codegen.py {boot|kernel} OUT_DIR [dev|release]
Needs Blood 0.0.19 (tag 2d107f137191b2c89b36998034017627a48fbf34) and LLVM 21
on PATH via tools/host-env.sh. Saves OUT_DIR/{boot.obj,kernel.o}, OUT_DIR/raw/
<guest>/ and OUT_DIR/reduced/<guest>.ll. No @export wrapper, TLS, hosted import,
red zone or SIMD may remain; known typed cold noreturn traps call aorta_halt.
"""
from __future__ import annotations
import os
import re
import shutil
import subprocess
import sys
import tempfile
from pathlib import Path
ROOT = Path(__file__).resolve().parent.parent
BLOOD_VERSION, LLVM_MAJOR = "0.0.19", 21
GUESTS = {
    "boot": ("x86_64-pc-windows-msvc", "aorta.efi_main", "boot.obj",
             (("efi_main", ("image", "table")),), "pic", b"\x64\x86"),
    "kernel": ("x86_64-unknown-linux-gnu", "aorta", "kernel.o",
               (("kernel_main", ("info",)), ("exception_dispatch", ("frame",))), "static", b"\x7fELF"),
}
PIPELINES = {"dev": ("default<O1>,correlated-propagation,instcombine", "1"), "release": ("default<O2>", "2")}
ALLOWED_EXTERNS = {
    "boot": {"aorta_halt", "aorta_in8", "aorta_out8", "aorta_disable", "aorta_enter"},
    "kernel": {"aorta_halt", "aorta_in8", "aorta_out8", "aorta_video_load_u32",
               "aorta_video_fill_u32", "aorta_video_store_u32", "aorta_cpu_flags",
               "aorta_stack_pointer", "aorta_bss_start_addr", "aorta_bss_end_addr",
               "aorta_tables_base", "aorta_stub_table", "aorta_load_tables"},
}
DECL_PREFIX = {"hidden", "external", "internal", "private", "weak", "common", "linkonce", "linkonce_odr",
               "weak_odr", "available_externally", "dso_local", "dso_preemptable", "dllimport", "dllexport", "ccc"}
PTR_TRAPS = ("arena_out_of_memory", "assertion_failed", "bounds_check", "buffer_copy_budget_exceeded",
             "division_by_zero", "ensures_violation", "heap_budget_exceeded", "integer_overflow",
             "requires_violation", "shift_out_of_bounds", "utf8_boundary", "step_budget_exceeded",
             "callback_off_thread", "host_memory_limit", "host_depth_limit", "host_step_limit",
             "empty_read", "use_after_free", "double_free", "change_under_view", "deadlock")
ALLOWED_TRAPS = {f"__blood_trap_{n}": "ptr" for n in PTR_TRAPS}
ALLOWED_TRAPS.update({"__blood_rt_trap": "i8, i64", "__blood_trap_overflow_among": "ptr, i32",
                      "__blood_trap_bounds": "ptr, i64, i64"})
DEF_RE = re.compile(r'^define\s+([^@\n]*?)@("(?:[^"]+)"|[^\s(]+)\s*\(([^)]*)\)([^\n]*)$', re.M)
DECL_RE = re.compile(r'^declare\s+([^@\n]*?)@("(?:[^"]+)"|[^\s(]+)\s*\(([^)]*)\)([^\n]*)$', re.M)
ATTR_RE = re.compile(r'^attributes\s+#(\d+)\s*=\s*\{(.*)\}\s*$', re.M)
BLAME_CALL_RE = re.compile(
    r'^call void @__blood_blame\(ptr nonnull @\.blame_(caller|callee), '
    r'ptr nonnull [^\s,()]+, i32 [^\s,()]+\)$'
)
BLAME_TRAP_RE = re.compile(
    r'^call void @__blood_trap_(requires|ensures)_violation\(ptr [^\s,()]+\)(?: #[0-9]+)?$'
)


class CodegenError(Exception):
    pass


def sym(token: str) -> str:
    return token[1:-1] if token.startswith('"') else token


def strip_blame_calls(text: str, shard: str, traps: dict[str, str]) -> tuple[str, int]:
    """Drop only raw diagnostic calls immediately guarding a matched trap block."""
    lines = text.splitlines()
    out, removed = [], 0
    for i, line in enumerate(lines):
        if '@__blood_blame' not in line:
            out.append(line)
            continue
        stripped = line.strip()
        if stripped.startswith(('declare ', 'define ')):
            out.append(line)
            continue
        call = BLAME_CALL_RE.match(stripped)
        trap = BLAME_TRAP_RE.match(lines[i + 1].strip()) if i + 1 < len(lines) else None
        if call is None or trap is None or i + 2 >= len(lines) or lines[i + 2].strip() != 'unreachable':
            raise CodegenError(f'{shard}:{i+1}: unsupported __blood_blame usage: {stripped}')
        party, kind = call.group(1), trap.group(1)
        if {'caller': 'requires', 'callee': 'ensures'}[party] != kind:
            raise CodegenError(f'{shard}:{i+1}: __blood_blame {party} does not match {kind} trap')
        trap_sym = f'__blood_trap_{kind}_violation'
        if trap_sym not in traps:
            raise CodegenError(f'{shard}:{i+1}: unvalidated trap {trap_sym} after __blood_blame')
        removed += 1  # keep the trap call and unreachable; drop only the diagnostic call
    return '\n'.join(out) + ('\n' if text.endswith('\n') else ''), removed


def validate_halt_decl(text: str, where: str) -> None:
    """Require an external void() ccc aorta_halt declaration before opt."""
    if any(sym(m.group(2)) == 'aorta_halt' for m in DEF_RE.finditer(text)):
        raise CodegenError(f'{where}: aorta_halt must be external, not defined')
    decls = [m for m in DECL_RE.finditer(text) if sym(m.group(2)) == 'aorta_halt']
    if len(decls) != 1:
        raise CodegenError(f'{where}: expected one aorta_halt declaration, found {len(decls)}')
    words = decls[0].group(1).split()
    params = ' '.join(decls[0].group(3).split())
    if not words or words[-1] != 'void' or any(w not in DECL_PREFIX for w in words[:-1]) or params:
        raise CodegenError(f'{where}: aorta_halt must be declared void(): {" ".join(words)} ({params})')


def check_tools() -> None:
    text = subprocess.run(["blood", "--version"], check=True, text=True, capture_output=True).stdout
    if f"blood {BLOOD_VERSION}" not in text:
        raise CodegenError(f"expected Blood {BLOOD_VERSION}; got {text.strip()!r}")
    for tool in ("opt", "llc", "llvm-link", "llvm-extract", "llvm-nm"):
        text = subprocess.run([tool, "--version"], check=True, text=True, capture_output=True).stdout
        if f"LLVM version {LLVM_MAJOR}." not in text:
            raise CodegenError(f"expected LLVM {LLVM_MAJOR} for {tool}")


def build(guest: str, out_arg: str, profile: str) -> int:
    target, qualified, obj_name, entries, reloc, magic = GUESTS[guest]
    entry_names = [name for name, _ in entries]
    pipeline, llc_opt = PIPELINES[profile]
    if not (ROOT / "package.blood").is_file():
        raise CodegenError(f"package.blood not found under {ROOT}")
    check_tools()
    out_dir = Path(out_arg)
    out_dir = (out_dir if out_dir.is_absolute() else Path.cwd() / out_dir).resolve()
    out_dir.mkdir(parents=True, exist_ok=True)
    raw_dir, reduced_path = out_dir / "raw" / guest, out_dir / "reduced" / f"{guest}.ll"
    reduced_path.parent.mkdir(parents=True, exist_ok=True)
    if raw_dir.is_symlink() or raw_dir.is_file():
        raw_dir.unlink()
    elif raw_dir.is_dir():
        shutil.rmtree(raw_dir)
    with tempfile.TemporaryDirectory(prefix=f".codegen-{guest}-", dir=out_dir) as td:
        tmp = Path(td)
        pkg = tmp / "pkg"; pkg.mkdir()
        shutil.copy2(ROOT / "package.blood", pkg / "package.blood")
        for part in ("shared", guest):
            srcdir = ROOT / part
            srcs = [p for p in sorted(srcdir.rglob("*.blood")) if not p.name.endswith("_tests.blood")] if srcdir.is_dir() else []
            if part == guest and not srcs:
                raise CodegenError(f"no {guest}/*.blood sources under {ROOT}")
            for src in srcs:
                dst = pkg / src.relative_to(ROOT); dst.parent.mkdir(parents=True, exist_ok=True); shutil.copy2(src, dst)
        env = {**os.environ, "BLOOD_CPU": "generic"}
        proc = subprocess.run(
            ["blood", "--db", str(tmp / "db"), "build", "--emit-ir", "--cdylib",
             qualified, "--target", target, "-o", str(raw_dir)],
            cwd=pkg, env=env, text=True, capture_output=True)
        if proc.returncode != 0:
            detail = "\n".join(x for x in (proc.stderr.strip(), proc.stdout.strip()) if x)
            raise CodegenError(f"blood --emit-ir failed (exit {proc.returncode}):\n{detail}")
        manifest = (raw_dir / "MANIFEST.txt").read_text(encoding="utf-8", errors="replace")
        flags = re.search(r"^cflags: (.*)$", manifest, re.M)
        if f"target: {target}" not in manifest or "native-src:" in manifest or \
                (flags and ("-march=" in flags.group(1) or "x86-64-v3" in flags.group(1))):
            raise CodegenError("raw MANIFEST is not a generic x86-64 IR export for this target")
        shards = [p for p in sorted(raw_dir.glob("*.ll")) if not p.name.endswith("-rt.ll")]
        if not shards:
            raise CodegenError(f"no non-runtime LLVM shards in {raw_dir}")
        bodies = {name: [] for name in entry_names}
        for shard in shards:
            for m in DEF_RE.finditer(shard.read_text(encoding="utf-8", errors="replace")):
                prefix, name = m.group(1), sym(m.group(2))
                if not (name.startswith("blood$") and "fastcc" in prefix):
                    continue
                for entry in entry_names:
                    if f".{entry}$" in name:
                        bodies[entry].append((name, m.group(3), prefix))
        entry_specs = []
        for entry, param_names in entries:
            matches = bodies[entry]
            if len(matches) != 1:
                raise CodegenError(f"expected one fastcc body for {entry}; found {len(matches)}")
            body_sym, raw_params, body_prefix = matches[0]
            params = [p.strip() for p in raw_params.split(",") if p.strip()]
            if not re.search(r"\bi64\s*$", body_prefix) or len(params) != len(param_names) or \
                    any(p.split()[0] != "i64" for p in params):
                raise CodegenError(f"entry body {body_sym} must be i64({', '.join('i64' for _ in param_names)})")
            entry_specs.append((entry, param_names, body_sym))
        # Validate known typed cold noreturn trap declarations before staging.
        trap_stubs = {}
        for shard in shards:
            for m in DECL_RE.finditer(shard.read_text(encoding="utf-8", errors="replace")):
                name = sym(m.group(2))
                if name not in ALLOWED_TRAPS:
                    continue
                words = m.group(1).split()
                void_ccc = bool(words) and words[-1] == "void" and all(w in DECL_PREFIX for w in words[:-1])
                params_text, rest = " ".join(m.group(3).split()), m.group(4).split()
                if not void_ccc or params_text != ALLOWED_TRAPS[name] or "cold" not in rest or "noreturn" not in rest:
                    raise CodegenError(f"unexpected declaration for trap helper {name}: {' '.join(words)} ({params_text})")
                trap_stubs[name] = params_text
        # Stage copies with exact raw __blood_blame diagnostics suppressed and @export wrappers dropped.
        staged, count = {}, 0
        for shard in shards:
            raw_text = shard.read_text(encoding="utf-8", errors="replace")
            cleaned, removed = strip_blame_calls(raw_text, shard.name, trap_stubs)
            wrappers = [sym(m.group(2)) for m in DEF_RE.finditer(raw_text)
                        if not sym(m.group(2)).startswith("blood$")
                        and (sym(m.group(2)) in entry_names or "dllexport" in m.group(1))]
            if not removed and not wrappers:
                continue
            cur = shard
            if removed:
                count += 1
                cur = tmp / f"stage-{count}.ll"
                cur.write_text(cleaned, encoding="utf-8")
            for name in wrappers:
                count += 1
                nxt = tmp / f"stage-{count}.ll"
                subprocess.run(["llvm-extract", "--delete", f"--func={name}", "-S", str(cur), "-o", str(nxt)],
                               check=True, text=True, capture_output=True)
                cur = nxt
            staged[shard] = cur
        trap_lines = [f'target triple = "{target}"', "", "declare void @aorta_halt()", ""]
        for name in sorted(trap_stubs):
            plist = ", ".join(f"{t.strip()} %a{i}" for i, t in enumerate(trap_stubs[name].split(",")))
            trap_lines += [f"define hidden void @{name}({plist}) cold noreturn nounwind {{",
                           "entry:", "  call void @aorta_halt()", "  unreachable", "}", ""]
        adapter, traps, linked = tmp / "adapter.ll", tmp / "traps.ll", tmp / "linked.ll"
        adapter_lines = [f'target triple = "{target}"', ""]
        for entry, param_names, body_sym in entry_specs:
            tlist = ", ".join("i64" for _ in param_names)
            plist = ", ".join(f"i64 %{n}" for n in param_names)
            adapter_lines += [
                f'declare fastcc i64 @"{body_sym}"({tlist})', "",
                f"define i64 @{entry}({plist}) {{", "entry:",
                f'  %r = call fastcc i64 @"{body_sym}"({plist})',
                "  ret i64 %r", "}", "",
            ]
        adapter.write_text("\n".join(adapter_lines), encoding="utf-8")
        traps.write_text("\n".join(trap_lines), encoding="utf-8")
        inputs = [str(staged.get(p, p)) for p in shards] + [str(adapter), str(traps)]
        subprocess.run(["llvm-link", "-S", *inputs, "-o", str(linked)], check=True, text=True, capture_output=True)
        validate_halt_decl(linked.read_text(encoding="utf-8", errors="replace"), "linked IR")
        opt_ll = tmp / "reduced.ll"
        subprocess.run([
            "opt", f"-passes=forceattrs,internalize,globaldce,{pipeline},globaldce",
            "-force-attribute=noredzone", "-force-attribute=aorta_halt:noreturn",
            f"-internalize-public-api-list={','.join(entry_names)}", "-vectorize-loops=false",
            "-vectorize-slp=false", "-S", "-o", str(opt_ll), str(linked),
        ], check=True, text=True, capture_output=True)
        os.replace(opt_ll, reduced_path)
        ir = reduced_path.read_text(encoding="utf-8", errors="replace")
        if "thread_local" in ir or "threadlocal.address" in ir:
            raise CodegenError("reduced IR still uses TLS/thread-local storage")
        if "dllexport" in ir:
            raise CodegenError("reduced IR still contains a dllexport wrapper")
        if "x86-64-v3" in ir or any(c != "x86-64" for c in re.findall(r'"target-cpu"="([^"]*)"', ir)):
            raise CodegenError("reduced IR is not generic x86-64")
        groups = {m.group(1): m.group(2) for m in ATTR_RE.finditer(ir)}
        halt_decl = next((m for m in DECL_RE.finditer(ir) if sym(m.group(2)) == "aorta_halt"), None)
        if halt_decl is not None:
            halt_attrs = " ".join(groups.get(n, "") for n in re.findall(r"#(\d+)", halt_decl.group(4)))
            if "noreturn" not in halt_attrs and "noreturn" not in halt_decl.group(0):
                raise CodegenError("aorta_halt declaration is missing noreturn after forceattrs")
        defines = []
        for m in DEF_RE.finditer(ir):
            name = sym(m.group(2))
            defines.append(name)
            attrs = " ".join(groups.get(n, "") for n in re.findall(r"#(\d+)", m.group(4)))
            if "noredzone" not in attrs and "noredzone" not in m.group(0):
                raise CodegenError(f"function {name} is missing noredzone after forceattrs")
        for entry in entry_names:
            if entry not in defines:
                raise CodegenError(f"adapter symbol @{entry} missing from reduced IR")
        obj_tmp = tmp / obj_name
        subprocess.run([
            "llc", f"-mtriple={target}", "-mcpu=x86-64", "-mattr=-sse,-sse2,-mmx",
            f"-O{llc_opt}", f"-relocation-model={reloc}", "-filetype=obj",
            "-o", str(obj_tmp), str(reduced_path),
        ], check=True, text=True, capture_output=True)
        data = obj_tmp.read_bytes()
        if not data.startswith(magic):
            raise CodegenError(f"llc produced unexpected object header {data[:4].hex()}")
        nm = subprocess.run(["llvm-nm", "-u", str(obj_tmp)], check=True, text=True, capture_output=True).stdout
        undef = {p[1] for line in nm.splitlines() if len(p := line.split()) >= 2 and p[0] == "U"}
        extra = sorted(undef - ALLOWED_EXTERNS[guest])
        if extra:
            raise CodegenError(f"disallowed undefined object symbol(s): {', '.join(extra)}")
        os.replace(obj_tmp, out_dir / obj_name)
    print(f"codegen: {guest} -> {out_dir / obj_name} ({profile}, {pipeline})")
    print(f"  raw: {raw_dir}\n  reduced: {reduced_path}")
    if undef:
        print(f"  externs: {', '.join(sorted(undef))}")
    return 0


def main(argv: list[str]) -> int:
    if len(argv) < 3 or len(argv) > 4:
        print("usage: codegen.py {boot|kernel} OUT_DIR [dev|release]", file=sys.stderr)
        return 2
    guest, out_arg, profile = argv[1], argv[2], argv[3] if len(argv) == 4 else "release"
    if guest not in GUESTS or profile not in PIPELINES:
        print("codegen.py: guest must be boot|kernel and profile dev|release", file=sys.stderr)
        return 2
    try:
        return build(guest, out_arg, profile)
    except CodegenError as exc:
        print(f"codegen.py: {exc}", file=sys.stderr)
        return 1
    except subprocess.CalledProcessError as exc:
        detail = "\n".join(x for x in ((exc.stderr or "").strip(), (exc.stdout or "").strip()) if x)
        print(f"codegen.py: {(exc.cmd or ['tool'])[0]} failed (exit {exc.returncode})", file=sys.stderr)
        if detail:
            print(detail, file=sys.stderr)
        if "service_wiring" in detail:
            print("codegen.py: hint: add @export(\"aorta_efi_main\"), @export(\"aorta_kernel_main\") "
                  "or @export(\"aorta_exception_dispatch\") to a provide-using root, or use `needs { ... }`.",
                  file=sys.stderr)
        return 1
    except FileNotFoundError as exc:
        print(f"codegen.py: {exc}; source tools/host-env.sh or run via make", file=sys.stderr)
        return 1


if __name__ == "__main__":
    raise SystemExit(main(sys.argv))
