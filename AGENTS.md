# AGENTS.md

Aorta is the original Blood UEFI x64 system in this repository. Read [PROJECT-STATUS.md](PROJECT-STATUS.md) for verified status and known limitations, plus [docs/ARCHITECTURE.md](docs/ARCHITECTURE.md), [docs/BOOT-PROTOCOL.md](docs/BOOT-PROTOCOL.md), [docs/EXCEPTIONS.md](docs/EXCEPTIONS.md), [docs/TOOLCHAIN.md](docs/TOOLCHAIN.md), and [docs/BLOOD-LIMITATIONS.md](docs/BLOOD-LIMITATIONS.md) for design contracts.

## Project rules

- Do not import external repositories, older Aorta projects, third-party guest OSes or software, or physical-disk workflows.
- Target x86-64 UEFI only. Keep two freestanding Blood guests: boot is COFF with the Microsoft x64 ABI, kernel is static ELF64 with the SysV AMD64 ABI. No libc, TLS, hosted runtime, red zone, or SIMD.
- Firmware owns platform initialization. Aorta adds no page tables, scheduler, filesystem, or W^X policy and makes no page-protection claim. The kernel owns a minimal ring 0 exception GDT/TSS/IDT with distinct stubs and a reserved `#DF` IST stack; maskable interrupts remain disabled (`IF` clear) and no IRQ handling is added.
- Do not claim verification without evidence. Record confirmed milestones and limits in `PROJECT-STATUS.md` only when verified; link it instead of duplicating mutable status.
- Preserve `tools/codegen.py` allowlists and `tools/check.py` gates. No wildcard trap stubs or hidden runtime imports.
- Do not commit unless asked. Never edit `opencode.jsonc`. Keep `/build/`, `.blood/`, and `$AORTA_HOME` caches out of the repository.
- Keep `docs/boot.png` for the worker-captured screenshot after a passing run. Do not fabricate it.

## Environment and workflow

- Ubuntu 26.04 x86_64. `make setup` installs pinned Blood and missing host tools under `${AORTA_HOME:-$HOME/.local/share/aorta}` without sudo. Host prerequisites and the optional `sudo apt-get` command are in [README.md](README.md).
- `source tools/host-env.sh` before direct `tools/qemu.py`, `tests/qemu.py`, or codegen commands. Makefile recipes source it explicitly.
- `make doctor` checks host toolchain versions, OVMF paths, and `QEMU_DATA`.
- Build with `make image MODE=release` (or `MODE=dev`) to produce `build/<mode>/{BOOTX64.EFI,aorta.elf,aorta.img}`. `make exception-images MODE=release` builds test-only probe images under `build/<mode>/exceptions/{bp,ud,gp}/`. `make clean` removes `build/`.
- Run `make host`, `make check-artifacts`, `make smoke`, and `make test-qemu` for the relevant change; run `make test-exceptions` (both profiles, or `MODE=dev`/`MODE=release`) for exception changes. Do not treat `make test` as passed until both dev and release gates actually pass.
- QEMU is fixed to TCG, `q35`, `qemu64`, `vga std`, `-no-reboot`, and `-net none`. Images come only from `tools/image.sh`. OVMF code is read-only and vars are a fresh disposable copy per run. Logs stay under `build/<mode>/` (`smoke/`, `tests/<case>/`, `exceptions/{normal,bp,ud,gp}/`).
- `make run` opens a GTK window; prefer `make run-headless` for automation. For `make debug MODE=dev`, connect GDB with `target remote 127.0.0.1:1234` and `hbreak kernel_main` (debug is paused and headless). Do not patch guest ROM or firmware.
