# Aorta

Aorta is an original Blood UEFI x64 system in this repository: `BOOTX64.EFI` loads and validates a separate fixed-address ELF64 kernel, `aorta.elf`, then hands off a versioned `BootInfo` record. The v0.2.0 design adds kernel-owned ring 0 exception handling; see [docs/EXCEPTIONS.md](docs/EXCEPTIONS.md). Verification status, confirmed milestones, and known host limitations are recorded in [PROJECT-STATUS.md](PROJECT-STATUS.md).

![Aorta boot screen](docs/boot.png)

## Quick start

```sh
make setup          # pinned Blood + missing user-local host tools (no sudo)
make doctor         # toolchain, OVMF, and QEMU_DATA checks
make check          # artifact gate + Blood check/lint
make smoke          # full QEMU test gate (tools/qemu.py test)
make test           # host tests + dev/release artifact and QEMU gates
make test-exceptions # exception verification (QEMU runs; both modes, or MODE=dev/release)
make run-headless   # boot without a window; press Ctrl+C to stop
```

## Build overview

Aorta builds two separate freestanding Blood guests:

- `BOOTX64.EFI`: UEFI PE32+ loader (COFF, Microsoft x64 ABI). It opens `\aorta.elf` through firmware protocols, validates and copies it to fixed address `0x02000000`, reads GOP and the memory map, calls `ExitBootServices`, and passes a versioned `BootInfo` record in `RDI`.
- `aorta.elf`: static ELF64 kernel (SysV AMD64 ABI) loaded into the 16 MiB window `0x02000000..0x03000000`. It validates the handoff, installs its exception GDT/TSS/IDT after entry checks, validates the memory map, renders status, handles exceptions, and halts in an idle loop.

`tools/image.sh` packs the artifacts into a deterministic 64 MiB FAT32 ESP image at `build/<mode>/aorta.img`. See [docs/ARCHITECTURE.md](docs/ARCHITECTURE.md), [docs/BOOT-PROTOCOL.md](docs/BOOT-PROTOCOL.md), [docs/EXCEPTIONS.md](docs/EXCEPTIONS.md), [docs/TOOLCHAIN.md](docs/TOOLCHAIN.md), and [docs/BLOOD-LIMITATIONS.md](docs/BLOOD-LIMITATIONS.md).

Original design rules: target x86-64 UEFI only. Do not import external repositories, older Aorta projects, third-party guest OSes or software, or physical-disk workflows. Firmware owns platform initialization. Aorta adds no page tables, scheduler, filesystem, or W^X policy and makes no page-protection claim. The kernel owns a minimal ring 0 exception GDT/TSS/IDT and handlers; maskable interrupts remain disabled (`IF` clear) and no IRQ handling is added. Guests are freestanding: no libc, TLS, hosted runtime, red zone, or SIMD.

## Setup (Ubuntu 26.04 x86_64)

Host prerequisites: `bash`, `git`, `curl`, `tar`, `ca-certificates`, `make`, `python3`, `nasm`, `dosfstools` (`mkfs.fat`), `clang-21`, `llvm-21` (`opt`, `llc`, `llvm-link`, `llvm-extract`, `llvm-nm`, `llvm-readobj`, `llvm-objdump`), and `gdb` (required by `make doctor`; also used for debugging).

`make setup` runs `tools/setup-blood.sh` and `tools/setup-host.sh`. It installs pinned Blood 0.0.19, its source, and missing host tools under `${AORTA_HOME:-$HOME/.local/share/aorta}` without sudo. That cache contains `toolchain/` (Blood), `blood/` (pinned source), and `host/` (user-local host tools and QEMU data). `setup-host.sh` uses system tools first and can install missing QEMU (TCG plus GTK/SDL GUI), OVMF 4M, mtools, and `lld-21` locally with `apt-get download` and `dpkg-deb -x`. `clang-21` and `llvm-21` are host prerequisites; setup does not bootstrap them. Both setup scripts need network access when their artifacts are absent.

Optional system-wide prerequisites (exact command, not required if the tools are already present and `make doctor` passes):

```sh
sudo apt-get update
sudo apt-get install -y ca-certificates curl git tar make python3 nasm dosfstools gdb \
  clang-21 llvm-21 lld-21 mtools qemu-system-x86 qemu-system-gui ovmf
```

`make doctor` checks versions, OVMF paths, and `QEMU_DATA`. For direct `tools/qemu.py`, `tests/qemu.py`, or codegen commands, first run `source tools/host-env.sh`; Makefile recipes do this explicitly. `AORTA_HOME` selects another user-local cache. `/build/`, `.blood/`, and Python caches stay out of source control.

## Make targets

Variables: `MODE=dev` or `MODE=release` (default `release` for build targets; if omitted, `test-exceptions` runs both profiles, while `MODE=dev`/`MODE=release` selects one); `MEMORY=256` MiB; `TIMEOUT=35` seconds.

| Target | Purpose |
| --- | --- |
| `setup`, `doctor` | Install/validate Blood and host tools; check toolchain, OVMF, and `QEMU_DATA`. |
| `bootloader`, `kernel`, `image` (default) | Build `BOOTX64.EFI`, `aorta.elf`, and `build/<mode>/aorta.img`. |
| `exception-images` | Build test-only exception probe images under `build/<mode>/exceptions/{bp,ud,gp}/`. |
| `host`, `check`, `check-artifacts` | Blood check/lint/release host tests; project checks; ELF/PE artifact gate. |
| `smoke`, `test-qemu`, `test` | Full QEMU test gate on `aorta.img`; 12-case ELF suite; full host plus dev/release gates. |
| `test-exceptions` | Exception verification target (artifact check, probe images, QEMU runs); runs both profiles when `MODE` is omitted, or one with `MODE=dev`/`MODE=release`; logs under `build/<mode>/exceptions/{normal,bp,ud,gp}/`. |
| `run`, `run-headless`, `debug`, `clean` | Launch modes (windowed `run`, headless `run-headless`, paused GDB `debug`); remove `build/`. |

`smoke`, `test-qemu`, and `test-exceptions` use a hard timeout, 35 seconds by default. `run`, `run-headless`, and `debug` have no default timeout; pass `--timeout` to `tools/qemu.py` directly if a deadline is needed. `run` uses the QEMU default GTK display; `run-headless` and `debug` use `-display none`. Use `run-headless` on hosts without GTK/SDL runtime libraries; press Ctrl+C to stop it. Direct runner usage: `python3 tools/qemu.py {run,headless,debug,smoke,test} IMAGE [--memory MIB] [--timeout SECS] [--log-dir DIR]`.

`make smoke` invokes `tools/qemu.py test` on the full `aorta.img`. Standalone `python3 tools/qemu.py smoke IMAGE` is only for the historical standalone Milestone-1 bootloader image and checks just the first two serial markers.

## GDB debugging

`make debug MODE=dev MEMORY=256` launches QEMU headless (`-display none`), paused at reset (`-S`), with GDB on `tcp:127.0.0.1:1234`. In another terminal:

```sh
gdb -q -nx build/dev/aorta.elf
(gdb) target remote 127.0.0.1:1234
(gdb) hbreak kernel_main
(gdb) continue
```

Use a hardware breakpoint (`hbreak kernel_main`). Do not patch OVMF or the guest image, and run only one `debug` QEMU at a time because port 1234 is fixed.

## Machine, firmware, and guest limits

- QEMU runner: TCG only, `q35`, `qemu64`, `vga std`, `-no-reboot`, `-net none` (no networking, no physical disks). The ESP is a virtio raw file with `snapshot=on`.
- Firmware: OVMF 4M pair (`OVMF_CODE_4M.fd` read-only, disposable per-run copy of `OVMF_VARS_4M.fd`), non-Secure-Boot. No legacy BIOS/CSM, Secure Boot validation, or KVM acceleration is used.
- Guest contract: fixed kernel window `0x02000000..0x03000000`, direct linear 32-bit RGB/BGR GOP framebuffer (formats 0/1), three ascending page-aligned `PT_LOAD` segments, and firmware services unavailable after handoff. Exception tables and the reserved 16 KiB `#DF` stack live in kernel BSS inside this window. Page mappings are inherited from firmware/loader; Aorta adds no page tables or permission changes and makes no W^X claim, enables no maskable interrupts (`IF` stays clear), and adds no IRQ handling. `BootInfo` v1, loader behavior, and the `BOOT:VERSION:0.1.0` banner are unchanged. See [docs/BOOT-PROTOCOL.md](docs/BOOT-PROTOCOL.md) and [docs/EXCEPTIONS.md](docs/EXCEPTIONS.md).

## QEMU tests and logs

`make test-qemu` runs `tests/qemu.py` (or after sourcing the env helper: `python3 tests/qemu.py build/release --timeout 35`). It runs 12 cases: positives `positive-128m` and `positive-512m`, plus ten 256 MiB malformed-kernel negatives matching `MISSING` (absent file), `EMPTY` (zero bytes), `MAGIC` (bad EI_MAG), `FORMAT` (wrong EI_CLASS), `ARCH` (wrong `e_machine`), `TRUNCATED` (short header), `SEGMENT_SIZE` (`p_filesz > p_memsz`), `ENTRY` (invalid `e_entry`), `SEGMENT_RANGE` (`p_memsz` outside the 16 MiB kernel window), and `HEADERS` (`e_phoff` overflow).

Each case builds a fresh temporary image via `tools/image.sh`, removes the image afterward, and preserves harness logs under `build/<mode>/tests/<case>/` (`serial.log`, `qemu-stderr.log`, `qemu-debug.log`, `qmp.log`, `registers.log`, and screen dumps when captured). `make smoke` logs under `build/<mode>/smoke/`. `tests/qemu.py` expects `build/<mode>/{BOOTX64.EFI,aorta.elf}` and fails early if either is missing.

Exception coverage is QEMU-only via `make test-exceptions` (both profiles when `MODE` is omitted, or one profile with `MODE=dev`/`MODE=release`). It checks the normal image plus isolated probe cases under `build/<mode>/exceptions/{normal,bp,ud,gp}/`: one `INT3` (including a `DF=1` entry check), `UD2`, and an invalid `0x28` selector load via `mov ds, ax`. Test-only `tests/probe.asm` is linked with `--wrap=aorta_load_tables --wrap=exception_dispatch`; automation validates QMP CPU state and serial output without a debugger. Manual reproduction commands are in [docs/EXCEPTIONS.md](docs/EXCEPTIONS.md#verification-and-reproduction).

## Troubleshooting

- Guest failures: inspect `serial.log` for ordered `AORTA:*` markers and `AORTA:ERROR:<NAME>` codes, plus `qemu-debug.log`, `registers.log`, and `qemu-stderr.log` in the run's log directory. Raise `TIMEOUT` or `--timeout` if a slow TCG run times out.
- Object/codegen or ELF/PE layout failures: run `make check-artifacts MODE=release` (or `MODE=dev`) and read its `FAIL:`/`WARN:` lines. `make doctor` checks host tools and firmware paths.



*QEMU/QMP release boot screendump.*
