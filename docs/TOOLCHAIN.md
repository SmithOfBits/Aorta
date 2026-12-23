# Aorta toolchain

Current verified milestone status and remaining limits are recorded in [PROJECT-STATUS.md](../PROJECT-STATUS.md); the v0.2.0 kernel exception contract is in [EXCEPTIONS.md](EXCEPTIONS.md).

## Pin and setup

`tools/setup-blood.sh` validates or installs the pinned upstream Blood release under `${AORTA_HOME:-$HOME/.local/share/aorta}`; no compiler patches are used.

| Item | Value |
| --- | --- |
| Blood version / tag | `0.0.19` / `v0.0.19` |
| Tag commit | `2d107f137191b2c89b36998034017627a48fbf34` |
| Compiler version string | `blood 0.0.19 (#5e13f0cd, store vintage #c0ae8ad1)` |
| Compiler binary SHA-256 | `64eca06fd298496edcc7b99600f6f7dbee20939b64cfa46b2c255155e76c573d` |
| Release archive SHA-256 | `1ed9c1a22f26a5de04901a0cd2ac4e5dc86fc74dc1151231d30cc01f88a1b9c8` |
| Source origin | `https://github.com/anomalyco/blood` |

Setup/host commands (the setup scripts take no arguments):

```sh
make setup          # tools/setup-blood.sh + tools/setup-host.sh
make doctor         # validate Blood pin, LLVM 21 tools, NASM, QEMU/OVMF/LLD
source tools/host-env.sh
```

`tools/host-env.sh` puts `$AORTA_HOME/toolchain` and verified host tools on `PATH`/`LD_LIBRARY_PATH`. `tools/codegen.py` expects Blood `0.0.19` and LLVM 21 `opt`, `llc`, `llvm-link`, `llvm-extract`, `llvm-nm` on `PATH`.

## Packages and roots

- Root `package.blood`: package `aorta`, `ffi: Ffi { symbols: ["@indirect", "aorta_*"] }`; all Blood files use `namespace aorta`.
- `shared/*.blood`: common serial/protocol code. Root owners provide `PortIo`; shared serial helpers require `needs { PortIo }` and carry no per-function `@export`.
- `boot/*.blood`: UEFI boot code; root `boot/main.blood` defines `@export("aorta_efi_main") pub fn efi_main(image: u64, table: u64) -> u64`, providing `PortIo`, `std.Unsafe`, `Efi`, and `Handoff`.
- `kernel/*.blood`: kernel code; kernel roots are `pub fn kernel_main(info: u64) -> u64` (using `@export("aorta_kernel_main")` when it holds `provide` blocks), exported to ELF as `kernel_main`, and `pub fn exception_dispatch(frame: u64) -> u64` with `@export("aorta_exception_dispatch")`, exported as the SysV adapter `exception_dispatch`. The kernel object's added extern symbols are `aorta_tables_base`, `aorta_stub_table`, and `aorta_load_tables` from `exceptions.o`.
- `arch/x86_64/*.asm`: hardware primitives assembled separately (`io.asm`, `handoff.asm`, `screen.asm`, `kernel.asm`, `exceptions.asm`). `exceptions.o` supplies the kernel exception table storage, ISR stubs/stub table, and table loader; Blood populates the tables and `exceptions.o` reaches the kernel object's `exception_dispatch` adapter.
- `tests/probe.asm`: test-only exception probe assembled and linked only into exception probe images; never part of normal kernel images or Blood codegen.

`tools/codegen.py` stages an isolated temp package per guest: `package.blood`, `shared/**/*.blood`, and only `boot/**/*.blood` or `kernel/**/*.blood`, skipping `*_tests.blood` and preserving subdirectories. Blood runs with that staged package as cwd, so boot and kernel never see each other's `@export`s or unfinished sources. A temporary `--db` keeps `.blood` out of the repository.

## Codegen pipeline

```sh
python3 tools/codegen.py boot build/release release
python3 tools/codegen.py boot build/dev dev
python3 tools/codegen.py kernel build/release release
```

Outputs: `OUT_DIR/{boot.obj,kernel.o}`, raw Blood IR under `OUT_DIR/raw/<guest>/`, reduced IR at `OUT_DIR/reduced/<guest>.ll`.

1. `BLOOD_CPU=generic blood --db <tmp>/db build --emit-ir --cdylib <target> --target <triple> -o <raw>`. Boot uses `--cdylib aorta.efi_main` (unchanged); kernel uses the package target `--cdylib aorta` so both exported root bodies (`aorta_kernel_main` and `aorta_exception_dispatch`) are emitted together from the isolated staged kernel sources. Targets: `x86_64-pc-windows-msvc` for boot, `x86_64-unknown-linux-gnu` for kernel; generic x86-64 (`target-cpu=x86-64`, no AVX2/v3).
2. Link all raw `.ll` shards except `*-rt.ll` with `llvm-link`; strip `@export` wrappers with `llvm-extract --delete` (all `dllexport` wrappers on COFF; root/entry-colliding wrappers on ELF; unreferenced ELF wrappers fall to `internalize,globaldce`).
3. Add minimal `ccc` adapters calling the internal `fastcc` bodies directly: `efi_main`/`kernel_main` (`i64(i64,i64)` boot, `i64(i64)` kernel), plus the kernel SysV `exception_dispatch(frame: u64) -> u64` adapter to the `@export("aorta_exception_dispatch")` root, following the same pattern as `kernel_main`.
4. Before linking, suppress exact raw `__blood_blame` diagnostic calls only when immediately followed in the same block by the corresponding validated `requires`/`ensures` trap call and `unreachable` (caller→requires, callee→ensures). Raw shards stay unchanged under `raw/`; the trap call, branch conditions, and control flow remain. Any other `__blood_blame` use fails the build.
5. Replace only known typed trap helpers whose raw declaration is `void`, C calling convention (`ccc`), `cold noreturn`, with the exact expected parameter list; stub bodies are `call void @aorta_halt(); unreachable`. No wildcard stubs, no `__blood_blame` stub, no bare `ud2`.
6. Validate the linked `aorta_halt` declaration is an external `void()` C-call declaration, then `opt -passes=forceattrs,internalize,globaldce,<pipeline>,globaldce -force-attribute=noredzone -force-attribute=aorta_halt:noreturn -internalize-public-api-list=<entry adapters> -vectorize-loops=false -vectorize-slp=false` (boot `efi_main`; kernel `kernel_main` and `exception_dispatch`)
   - dev: `default<O1>,correlated-propagation,instcombine`; release: `default<O2>`.
   - `aorta_halt` is semantically noreturn (`cli; cld; hlt` loop); attributing it before optimization removes post-halt paths (and their hosted allocator/TLS reachability) without dropping calls or globals.
   - Reduced IR is saved and checked: no `thread_local`/`llvm.threadlocal.address`, no `dllexport`, only `target-cpu="x86-64"`, every defined function carries `noredzone` after `forceattrs`, and any remaining `aorta_halt` declaration carries `noreturn`.
7. `llc -mtriple=<triple> -mcpu=x86-64 -mattr=-sse,-sse2,-mmx -O1|2 -relocation-model=pic|static -filetype=obj` (`pic` for boot to avoid COFF `ADDR32` HIGHLOW text relocations above 4 GiB; `static` for kernel). Object magic is checked (`0x8664` COFF, `\x7fELF`).
8. `llvm-nm -u` must report only allowed externs:
   - boot: `aorta_halt`, `aorta_in8`, `aorta_out8`, `aorta_disable`, `aorta_enter`.
   - kernel: `aorta_halt`, `aorta_in8`, `aorta_out8`, `aorta_video_load_u32`, `aorta_video_fill_u32`, `aorta_video_store_u32`, `aorta_cpu_flags`, `aorta_stack_pointer`, `aorta_bss_start_addr`, `aorta_bss_end_addr`, plus `aorta_tables_base`, `aorta_stub_table`, `aorta_load_tables` (from `exceptions.o`; extend only for confirmed symbols).
   Any other import (libc, TLS, `__chkstk`, runtime helper, lowered `memcpy`) fails.

## ABI, link flags, and traps

- **Boot object (`boot.obj`, COFF x86-64):** `efi_main(image, table)` uses Win64 MS x64 ABI: arguments in `RCX, RDX`, return `u64` in `RAX`, 32-byte shadow space, 16-byte stack alignment, no red zone, PIC `REL32` plus COFF unwind `ADDR32NB`.
- **Kernel object (`kernel.o`, ELF64 x86-64):** `kernel_main(info)` and `exception_dispatch(frame)` use SysV AMD64 ABI: argument in `RDI`, return `u64` in `RAX`, static relocation model, no red zone, no XMM/YMM/ZMM. `exception_dispatch` is the normalized-frame adapter to the Blood `aorta_exception_dispatch` root.
- **PE link (Makefile `bootloader`):**
  `lld-link /entry:efi_main /subsystem:efi_application /machine:x64 /nodefaultlib /timestamp:0 /map:build/<mode>/BOOTX64.map /out:build/<mode>/BOOTX64.EFI /dynamicbase build/<mode>/boot.obj build/<mode>/io.obj build/<mode>/handoff.obj`
  (objs assembled with `nasm -f win64 arch/x86_64/{io,handoff}.asm`).
- **ELF link (Makefile `kernel`):**
  `ld.lld -nostdlib -static -z max-page-size=4096 --no-undefined --build-id=none -T linker/kernel.ld build/<mode>/kernel.o build/<mode>/io.o build/<mode>/screen.o build/<mode>/kernel-extras.o build/<mode>/exceptions.o -o build/<mode>/aorta.elf`
  (objs assembled with `nasm -f elf64 arch/x86_64/{io,screen,kernel,exceptions}.asm`; `kernel-extras.o` is `kernel.asm`, `exceptions.o` is `exceptions.asm`). The three `PT_LOAD` segments and fixed kernel window are unchanged; exception tables and the reserved `#DF` stack are in the RW/BSS segment.
- **Exception probe images (test-only):** link `tests/probe.asm` into a separate image with `--wrap=aorta_load_tables --wrap=exception_dispatch`; the probe is excluded from normal kernel images and artifacts.
- **Artifact gate:** `tools/check.py` requires `exception_dispatch` in file-backed RX, rejects `sti`, and rejects test-probe symbols in normal kernel objects and `aorta.elf`; probe symbols are confined to test images.
- **Traps:** checked Blood operations call typed `__blood_trap_*` helpers; in freestanding objects they call `aorta_halt` (`cli; cld; hlt` loop). This remains fail-closed without relying on `ud2` alone after ExitBootServices.

## Host TLS workaround

With the pinned prebuilt archive, native host linking in dev mode fails with a TLS mismatch; use `--release` for host builds/tests:

```sh
source tools/host-env.sh
blood check
blood lint
blood test --dev --engine native <path>      # pinned prebuilt: host dev link fails (TLS mismatch)
blood test --release --engine native <path>  # workaround
make host                                    # blood check + lint + test --release --engine native
```

Guest codegen does not link the host runtime and works in both `dev` and `release`.
