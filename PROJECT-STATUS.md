# Aorta — Project Status

Aorta is a two-guest Blood UEFI x64 system: a Microsoft x64 COFF loader (`BOOTX64.EFI`) and a separate fixed-address SysV ELF64 kernel (`aorta.elf`) joined by a versioned BootInfo handoff. Contracts and limits: [README](README.md), [architecture](docs/ARCHITECTURE.md), [boot protocol](docs/BOOT-PROTOCOL.md), [exceptions](docs/EXCEPTIONS.md), [toolchain](docs/TOOLCHAIN.md), [Blood limitations](docs/BLOOD-LIMITATIONS.md).

## Verified v0.2.0 kernel work

- **Baseline preservation:** The baseline tag is `v0.1.0`; `BootInfo` v1 (144 bytes) and the loader serial banner `BOOT:VERSION:0.1.0` are unchanged. `BOOTX64.EFI` SHA-256 matches the pristine baseline in both dev and release modes.
- **Environment/toolchain:** Ubuntu 26.04 x86_64; pinned upstream Blood v0.0.19 (pin and compiler/archive checks in [TOOLCHAIN](docs/TOOLCHAIN.md)); LLVM/LLD 21, NASM 3.01, QEMU 10.2.1, OVMF; `make doctor` passes.
- **Build/test gates:** `make check` and 256 MiB `make smoke` pass for `MODE=dev` and `MODE=release`. `make test` passes 31/31 host tests (release native), artifact gates, and the existing 12/12 QEMU cases per profile (128/512 MiB positives plus ten 256 MiB negatives; see [README](README.md#qemu-tests-and-logs)).
- **Exception suite:** `make test-exceptions` passes 4/4 cases (`normal`, `bp`, `ud`, `gp`) per mode at 256 MiB, plus four negative self-test groups (`python3 tests/exceptions.py --self-test`). QEMU64 TCG/OVMF, no debugger. Design and captures: [EXCEPTIONS](docs/EXCEPTIONS.md), [serial transcripts](docs/exception-serial.txt), [normal screenshot](docs/boot.png), [panic screenshot](docs/panic.png).
- **Clean verification:** A clean `git archive` of the implementation and test commits using the existing pinned cache passed `make clean`, `make doctor`, both profiles' `make check` and 256 MiB `make smoke`, `make test`, and `make test-exceptions` with identical counts. All 18 dev/release artifacts (9 per mode: EFI, normal ELF/image, and three probe ELF/image pairs) match workspace SHA-256; the release boot and `#GP` screendumps are byte-identical to [docs/boot.png](docs/boot.png) and [docs/panic.png](docs/panic.png).
- **Kernel exception state (QMP, dev and release):** Stopped-guest checks in both profiles confirm GDTR/IDTR/TR, all 256 live IDT gates and targets, `#DF`-only IST1 with its dedicated 16 KiB stack, stored `BootInfo` pointer and guard slots, and controlled halt `IF=0`, `DF=0`, `HLT=1`. `#BP` saves the exact RIP and completes one resume with all 15 GPRs, RSP, and flags restored, including DF/CF; fatal `#UD` and `#GP(0x28)` have zero returns and omit `AORTA:BOOT_SUCCESS`. Release example: probe site `0x02004d80`, resume `0x02004d81`.
- **TCG trace check:** Separate QEMU `-d int,cpu_reset,guest_errors` trace runs of all four cases per mode confirm zero kernel exceptions in `normal` boot, exactly one vector 3/6/13 at the respective ELF `probe_site`, `#GP` error `0x28`, and no later fault or reset. This was an independent one-off check in addition to the automated suite.
- **Negative checks:** Synthetic RESET/GUEST_PANICKED/SHUTDOWN events, wrong expected vector, withheld table marker, QMP `system_reset` after success while stopped (`-no-reboot` converted to `SHUTDOWN host-qmp-system-reset`), and a 0.1 s deadline are all rejected; the latter four used ad hoc disposable release VMs.

## Constraints and workarounds

- **IR/build constraints:** Freestanding generic x86-64 guests with no SIMD, TLS, red zone, or hosted runtime imports; codegen and artifact gates preserve the extern and trap allowlists (see [TOOLCHAIN](docs/TOOLCHAIN.md#codegen-pipeline) and [BLOOD-LIMITATIONS](docs/BLOOD-LIMITATIONS.md)).
- **Advisories:** `blood lint` emits the existing nonblocking `large_copy_struct` advisory for the 144-byte `BootInfo`; native host Blood tests use `--release --engine native` because upstream dev-mode host linking hits a TLS mismatch (see [BLOOD-LIMITATIONS](docs/BLOOD-LIMITATIONS.md#host-tls-workaround)).
- **Limits:** Trusted firmware; verified under QEMU/OVMF TCG only, not physical hardware. Fixed kernel window, 64 KiB stack, and a variable memory-map buffer dynamically placed by `AllocatePages`; RGB/BGR only; no W^X promise or own page tables. Exception handling adds no IRQ handling (`IF` stays clear), relies on inherited mappings, has an unavoidable early window before successful `lidt`, and its fatal reporting/halt is best effort under broken mappings. No real `#PF` or `#DF` injection is verified; for those, coverage is limited to table descriptors, frame fields, and CR2 storage. See [README limits](README.md#machine-firmware-and-guest-limits) and [architecture boundaries](docs/ARCHITECTURE.md#ownership-validation-and-boundaries).
- **Future work:** Keep the pinned Blood/LLVM toolchains and add an automated bounded ExitBootServices regression.

## Notes

- Baseline tag: `v0.1.0` (no new tag or published release is implied for the v0.2.0 kernel work).
- `/build/`, `.blood/` stores, local caches, and Python bytecode are ignored; `opencode.jsonc` remains ignored local configuration.
