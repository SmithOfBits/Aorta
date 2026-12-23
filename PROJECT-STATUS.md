# Aorta — Project Status

## Verified at 7a63d0d

Aorta is a two-guest Blood UEFI x64 system: a Microsoft x64 COFF loader (`BOOTX64.EFI`) and a separate fixed-address SysV ELF64 kernel (`aorta.elf`) joined by a versioned BootInfo handoff. Contracts and limits: [README](README.md), [architecture](docs/ARCHITECTURE.md), [boot protocol](docs/BOOT-PROTOCOL.md), [toolchain](docs/TOOLCHAIN.md), [Blood limitations](docs/BLOOD-LIMITATIONS.md).

### Verified
- **Environment/toolchain:** Ubuntu 26.04 x86_64; pinned upstream official Blood v0.0.19 (pin and compiler/archive checks in [TOOLCHAIN](docs/TOOLCHAIN.md)); LLVM/LLD 21, NASM 3.01, QEMU 10.2.1, OVMF/TCG.
- **Build/test gates:** `make setup`, `make doctor`, `make -B image` (both profiles), `make check`, and 256 MiB `make smoke` pass for dev and release. `make test` passes 24/24 host tests, artifact checks, and 12/12 QEMU cases per profile (128/512 MiB positive plus ten 256 MiB negatives; see [README](README.md#qemu-tests-and-logs)).
- **Clean-checkout verification:** `git archive 7a63d0d` using the existing pinned tool cache passed `make clean`, `setup`, `doctor`, default `make`, `check`, `smoke`, and full `test` (24/24 host; 12/12 QEMU per mode). Independent recheck confirmed all six dev/release `BOOTX64.EFI`/`aorta.elf`/`aorta.img` artifacts byte-identical to the reference builds, both clean smoke PNGs identical to [docs/boot.png](docs/boot.png), and re-ran clean `host`, both `check-artifacts`, and dev `smoke`.
- **Artifacts (bytes):** `BOOTX64.EFI` 14848 release / 17408 dev; `aorta.elf` 23336 and `aorta.img` 67108864 in both profiles.
- **Kernel entry/GDB:** release `hbreak *kernel_main` stops at `0x02001dc0` with page-aligned RDI pointing to the 144-byte BootInfo v1, RSP=`stack_top - 8`, IF/DF clear; all 4096 BSS bytes are zero and the `.data` marker is present. QMP stop: IF/DF clear, HLT=1, RIP `0x02001de2` release / `0x02001ee2` dev.
- **Debug/interactive:** `make debug MODE=dev` stopped at hardware breakpoint `kernel_main`; `make run-headless` reached `BOOT_SUCCESS`. Windowed GTK `make run` was not launched.
- **256 MiB release snapshot:** 1280x800 BGR, memory-map descriptor stride 48, 121 descriptors, 53197 conventional pages in 12 regions; [verified screenshot](docs/boot.png).
- **Fault probes (manual GDB register-only checks on disposable VMs; no guest/firmware binary changes):** forcing stale ExitBootServices keys on the first 7 calls fails as expected and the 8th succeeds; eight bad keys yield `ERROR:EBS` without kernel entry; an invalid high RDI BootInfo pointer yields `AORTA:PANIC:BOOTINFO`.
- **Prior standalone EFI proof:** `f75992f` (3584 bytes, dev and release) printed the console lines and COM1 before the loader existed.

### Constraints and workarounds
- **IR/build constraints:** freestanding generic x86-64 guests with no SIMD, TLS, red zone, or hosted runtime imports; codegen and artifact gates preserve the extern and trap allowlists (see [TOOLCHAIN](docs/TOOLCHAIN.md#codegen-pipeline) and [BLOOD-LIMITATIONS](docs/BLOOD-LIMITATIONS.md)).
- **Advisories:** `blood lint` emits one nonblocking `large_copy_struct` advisory for the 144-byte `BootInfo`; native host Blood tests use `--release --engine native` because upstream dev-mode host linking hits a TLS mismatch (see [BLOOD-LIMITATIONS](docs/BLOOD-LIMITATIONS.md#host-tls-workaround)).
- **Limits:** trusted firmware; verified only under QEMU/OVMF TCG, not physical hardware; fixed kernel window, 64 KiB stack, and a variable memory-map buffer dynamically placed by `AllocatePages`; RGB/BGR only; no W^X promise, own page tables, or IDT (see [README limits](README.md#machine-firmware-and-guest-limits) and [architecture boundaries](docs/ARCHITECTURE.md#ownership-validation-and-boundaries)).
- **Future work:** keep the pinned Blood/LLVM toolchains and add an automated bounded ExitBootServices regression.

### Notes
- Committed baseline: `7a63d0d` on `main`; no remote is configured.
- `/build/`, `.blood/` stores, local caches, and Python bytecode are ignored; `opencode.jsonc` remains ignored local configuration.
