# Blood 0.0.19 limitations and Aorta workarounds

Observed constraints with the pinned Blood `0.0.19` toolchain. The compiler and source tree are never patched; workarounds live in `tools/codegen.py` using stock LLVM tools. Pipeline flags and link commands are in [TOOLCHAIN.md](TOOLCHAIN.md).

## Hosted native runtime

- Only `wasm32-unknown-unknown` is treated as freestanding (`TargetProfile.is_freestanding` in `compiler/codegen/target_profile.blood`). Native Linux/Windows targets assume a hosted runtime, process startup (`@main`), libc/UCRT imports, TLS, and `setjmp`/`longjmp` trap handling.
- Aorta therefore emits raw library-mode IR with `--emit-ir --cdylib`, excludes the hosted `rt.ll` shard, and links only the guest shards with generated adapter/trap stubs. It does not use `blood build` linking.

## `@export` wrappers and `@export` roots

- Observed: native `@export` entry wrappers are `ccc` functions around internal `fastcc` bodies. Wrappers for trap-capable/frame-using roots (e.g., `efi_main`, serial helpers) include an export frame, `setjmp`/`longjmp` trap firewall, arena restore, and TLS globals (`__blood_export_jmp`, `__blood_rt_tls`, `__blood_trap_code`). Provably pure-leaf trap-free wrappers can omit the `setjmp` boundary, but still call `__blood_trap_guard_reset`, which uses TLS.
- Raw hosted IR names the `@export` entry/root wrappers with their `aorta_...` C names (`aorta_efi_main`, `aorta_kernel_main`, `aorta_exception_dispatch`); these are hosted `ccc` wrappers around internal `fastcc` bodies. Aorta's codegen removes/drops those hosted wrappers and emits minimal `ccc` adapters with the reduced/object names: `efi_main` for boot, and `kernel_main` and `exception_dispatch` for kernel. The raw `aorta_...` wrapper names do not survive into reduced IR, objects, or ELF symbols. On boot, `@export("aorta_efi_main")` is kept in source only so Blood treats `efi_main` as a root for `provide`; the generated wrapper is stripped. The kernel similarly annotates `kernel_main` and `exception_dispatch` with `@export("aorta_kernel_main")` and `@export("aorta_exception_dispatch")`, reduced to adapters of the `kernel_main` and `exception_dispatch` names.
- Observed `provide` behavior: `provide { ... }` inside `efi_main` was rejected by `service_wiring` when `efi_main` had neither `@export` nor `needs`; adding `@export("aorta_efi_main")` made it a root and accepted the block. A helper can instead declare `needs { PortIo }` and be called inside the root's `provide { PortIo }` block. Shared serial helpers use `needs { PortIo }`; `PortIo` is supplied by the boot/kernel roots. A kernel root using `provide` needs `@export("aorta_kernel_main")` or `@export("aorta_exception_dispatch")` as appropriate, or use `needs { ... }`.
- `@export` C names must be admitted by `ffi.symbols`; `"aorta_*"` covers `aorta_efi_main`, `aorta_kernel_main`, and `aorta_exception_dispatch`. Blood reserves `main`, `environ`, `memory`, and `__blood_*`.

## `--emit-ir` quirks

- The working form is the hidden `--emit-ir --cdylib TARGET -o DIR`; boot targets `aorta.efi_main` while kernel targets package `aorta` to emit both exported bodies together. `--emit ir` cannot combine with `--cdylib`, and `-o` is mandatory.
- `--emit-ir` always emits Release-coded IR (`-O3` in `MANIFEST.txt` cflags) regardless of `--dev`/`--opt`; Blood's default native CPU is `x86-64-v3` (AVX2). Codegen sets `BLOOD_CPU=generic` and runs its own dev/release `opt` pipelines instead of trusting those cflags.
- Raw export contains a hosted `rt.ll`; it must be excluded and replaced with minimal trap stubs. Native C sources (`native-src:`) are rejected by codegen.

## CPU, stack, red zone, and relocations

- Raw IR has `"target-cpu"="x86-64"` only with `BLOOD_CPU=generic`, and no `noredzone` attribute. Codegen forces `noredzone` via `opt` `forceattrs`, disables vectorization, and passes `-mattr=-sse,-sse2,-mmx` to `llc` for GPR-only code.
- Function attributes include `"frame-pointer"="non-leaf"` (leaf functions may omit RBP). Windows gets `uwtable`/`.pdata`/`.xdata`; Linux is nounwind without tables. Stack probing is 4096-byte inline-asm on Linux and `stack-probe-size=4096` on Windows; a large Windows frame could reference `__chkstk`, which is not supplied and is rejected by the object allowlist.
- Static COFF relocation model on Win64 emitted 32-bit absolute `IMAGE_REL_AMD64_ADDR32` (HIGHLOW) references for strings/constants, unsuitable above 4 GiB. Boot uses `-relocation-model=pic` (`REL32`); kernel uses `static` for its fixed-address ELF.

## Traps and diagnostic helpers

- Checked arithmetic/contracts/bounds lower to `__blood_trap_*` calls into the hosted runtime (diagnostics, `_setjmp`/`longjmp`, `_exit`). Codegen redirects only known typed trap declarations that are `void`, C calling convention, `cold noreturn`, and have the exact expected parameter list; stubs call `aorta_halt` (asm `cli; cld; hlt` loop) rather than a bare `ud2`, which can triple-fault after ExitBootServices.
- `__blood_blame` is a non-noreturn diagnostic helper (void, three args) that formats through `snprintf` to stderr and returns; it is not a trap target and is never stubbed. Raw IR emits it immediately before `__blood_trap_requires_violation` or `__blood_trap_ensures_violation` with `unreachable` for std.ffi.Ptr preconditions. Codegen suppresses only that exact diagnostic call when immediately followed in the same block by the matching validated cold noreturn requires/ensures trap call and `unreachable` (caller→requires, callee→ensures), preserving raw evidence, branch conditions, and the trap call, which later maps to `aorta_halt`. Any other `__blood_blame` usage is rejected; no blanket stub is generated.
- Raw IR declares `aorta_halt` as `void()` without `noreturn`, although the assembly loops forever (`cli; cld; hlt`). Codegen validates the external `void()` declaration and forces `aorta_halt:noreturn` before optimization; this makes post-halt paths unreachable, so dev O1 no longer keeps post-halt cleanup (and its hosted allocator/TLS reachability) alive, while keeping calls and globals intact.
- Any other reachable Blood runtime helper remains undefined and fails the object's `llvm-nm -u` allowlist rather than being silently dropped.

## FFI and manifest boundaries

- `extern service` and `@indirect` require `ffi: Ffi { symbols: ["@indirect", "aorta_*"] }`. `@indirect` requires first parameter `fp: u64`; `@ptr` passes one pointer for a slice instead of `(ptr, len)`.
- `std.ffi.Ptr.from_raw`/`read`/`write` and raw pointer arithmetic require `std.Unsafe`, available only to a local FFI package.

## Host TLS workaround

- With the pinned prebuilt archive, native host linking in dev mode (`blood test --dev --engine native ...`) fails with a TLS mismatch; `--release` host builds/tests pass (`make host` runs `blood test --release --engine native`). Guest codegen does not link the host runtime and works in both profiles.

## Codegen scope

- No native C, C++/exception runtime, dynamic imports, TLS, stack-probe helper, or arbitrary runtime helpers. Boot emits a COFF object (`boot.obj`) for `lld-link`; kernel emits an ELF64 relocatable object (`kernel.o`) for `ld.lld`.
- Kernel hardware asm symbols are allowlisted only after confirmation: the kernel allowlist contains `aorta_halt`, `aorta_in8`, `aorta_out8`, `aorta_video_{load,fill,store}_u32`, `aorta_cpu_flags`, `aorta_stack_pointer`, `aorta_bss_start_addr`, `aorta_bss_end_addr`, and — from `exceptions.o` — `aorta_tables_base`, `aorta_stub_table`, and `aorta_load_tables`. The kernel additionally handles the `@export("aorta_exception_dispatch")` root with the SysV `exception_dispatch` adapter like `kernel_main`. Extend it only with `aorta_*` globals confirmed in kernel hardware asm; test-only `tests/probe.asm` is assembled/linked only for exception images and is outside normal codegen/artifacts.
