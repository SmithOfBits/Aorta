# Aorta Exception Handling (v0.2.0)

The v0.2.0 design adds kernel-owned x86-64 ring 0 exception handling to the
fixed-address Blood kernel; aside from that, the loader, `BootInfo` v1
(144 bytes), ELF boot contract, and loader's `BOOT:VERSION:0.1.0` banner are
unchanged. Verification status and limits are tracked in
[PROJECT-STATUS.md](../PROJECT-STATUS.md); the handoff contract is
[BOOT-PROTOCOL.md](BOOT-PROTOCOL.md).

## Scope, entry order, and invariants

- The loader still reserves, zeroes, and loads the page-rounded kernel span
  within `[0x02000000, 0x03000000)`; exception tables and the reserved stack
  are linked into kernel BSS, so the existing kernel allocation covers and
  zeroes them.
- Firmware services remain unavailable after `ExitBootServices`. No new page
  tables, paging-mode/CR3 changes, page permissions, or W^X policy are added.
  Mappings are inherited from firmware/loader and remain firmware/loader-owned;
  kernel code, exception tables, handlers, and the reserved stack rely on the
  existing mapping of the kernel image. Exception handling cannot establish
  mappings; absent mappings or permissions remain fatal faults.
- No IRQ handling is added: maskable interrupts stay disabled (`IF` clear),
  there is no interrupt-controller setup, no external IRQ enables or dispatch,
  and no user mode (`DPL3`), scheduler, filesystem, or heap.
- Entry order: the kernel emits `AORTA:KERNEL_ENTRY` and
  `KERNEL:VERSION:0.2.0`, checks `IF`/`DF` clear, verifies the `BootInfo`
  address and validates `BootInfo`/framebuffer, then checks the stack range
  and linked `.bss` zero. Only after those checks does it install the
  exception GDT/TSS/IDT and reserved `#DF` stack, recheck `IF`/`DF`, and emit
  `AORTA-CPU:TABLES_OK` before memory-map validation. Entry-check failures
  keep the existing panic paths; the normal path continues map validation,
  framebuffer/status rendering, and the idle halt loop with maskable
  interrupts disabled (`IF` clear).

## GDT, TSS, IDT, and double-fault stack

All tables are kernel-owned, aligned, permanent BSS in the linked kernel image
and are initialized once after the entry checks:

- **GDT (40 bytes):** offset 0 null; offset 8 ring 0 64-bit code segment
  (`CS=8`); offset 16 ring 0 flat data segment (`DS/ES/SS=16`); offset 24
  16-byte TSS descriptor (`TR=24`).
- **TSS (104 bytes):** `IST1` at offset 36 points to the top of a 16 KiB,
  4096-byte-aligned reserved double-fault stack in kernel BSS. The I/O map base
  at offset 102 is 104 (no I/O bitmap). Only vector 8 (`#DF`) uses `IST1`; the
  reserved stack is permanent and is not the normal kernel stack.
- **IDT (256 × 16 = 4096 bytes):** every entry is a present `DPL0` 64-bit
  interrupt gate (`0x8e`, kernel `CS=8`) pointing to a distinct `aorta_isr_N`
  stub. `IST=1` is used only for vector 8 (`#DF`); all other vectors use
  `IST=0`.

`exceptions.o` (assembled from `arch/x86_64/exceptions.asm`) supplies the
table/stub/load symbols, including the three kernel externs
`aorta_tables_base`, `aorta_stub_table`, and `aorta_load_tables`. The kernel
Blood code loads the tables through `aorta_load_tables` after the entry
checks. Before `aorta_load_tables` successfully executes `lidt`, the new IDT
and handler coverage are not active; faults in that early transition window
are unavoidably outside the new handler's coverage.

The `aorta_gdt`-relative table block also stores the validated `BootInfo`
pointer at offset 152 and a nested-fault guard at offset 160 (`0` when idle
or after a resumed `#BP`, `1` while fatal handling is active). Stopped-guest
checks read these slots along with the live tables: the guard is expected to
be `0` for `normal`/`bp` and `1` for fatal `ud`/`gp`.

## Normalized exception frame

Stubs normalize every exception to a 24-qword (192-byte) frame passed as
`frame: u64` to the SysV adapter `exception_dispatch(frame: u64) -> u64`.
The Blood root is annotated `@export("aorta_exception_dispatch")` to mark it
as a root, but the generated hosted `@export` wrapper is removed; the SysV
adapter calls the internal Blood `fastcc` body directly, the same adapter
pattern as `kernel_main`. Frame offsets in bytes:

| Offset | Field |
|---:|---|
| 0 | `CR2` (read on every exception) |
| 8 | `R15` |
| 16 | `R14` |
| 24 | `R13` |
| 32 | `R12` |
| 40 | `R11` |
| 48 | `R10` |
| 56 | `R9` |
| 64 | `R8` |
| 72 | `RBP` |
| 80 | `RDI` |
| 88 | `RSI` |
| 96 | `RDX` |
| 104 | `RCX` |
| 112 | `RBX` |
| 120 | `RAX` |
| 128 | `vector` |
| 136 | `has_error` (`0` or `1`) |
| 144 | hardware error code, or dummy zero when `has_error == 0` |
| 152 | `RIP` |
| 160 | `CS` |
| 168 | `RFLAGS` |
| 176 | `RSP` |
| 184 | `SS` |

No SIMD/XMM state is saved; the frame is general-purpose integer state only.

### CPU frame alignment and normalization

In 64-bit mode, an interrupt/exception gate to a 64-bit handler pushes five
hardware qwords unconditionally, even at the same CPL: old `SS`, old `RSP`,
`RFLAGS`, `CS`, and `RIP` (Intel SDM §7.14.2; AMD APM Vol. 2 Ch. 8). An
error-code vector also pushes its 8-byte error code; other vectors do not.
`IRETQ` pops `SS:RSP` unconditionally along with `RIP`, `CS`, and `RFLAGS`.
There are no synthetic `RSP`/`SS` fields.

If the gate specifies `IST1` (only vector 8, `#DF`), the CPU selects that new
stack from the TSS before aligning `RSP` and pushing the hardware frame; the
stubs do not choose a stack. The CPU 16-byte-aligns `RSP` before pushing the
frame. Each distinct `aorta_isr_N` stub normalizes the frame to exactly 24
qwords (192 bytes): 5 hardware qwords (`SS`, `RSP`, `RFLAGS`, `CS`, `RIP`) +
1 error qword (real hardware error, or a dummy zero inserted by the stub when
the vector has none) + `has_error` + `vector` + 15 saved GPRs + `CR2` = 24
qwords.

The stub executes `cld` before entering Blood code so `DF` is clear as SysV
requires (the interrupted `RFLAGS`, including its original `DF`, remains in
the saved frame), aligns the stack to 16 bytes before `call
exception_dispatch`, and therefore enters the SysV adapter with `RSP % 16 ==
8` (16-byte aligned before the call). It never fabricates `RSP` or `SS`;
those are the hardware-pushed values.

### Error-code vectors

The vectors that push a hardware error code are:

- Vectors 8 (`#DF`), 10 (`#TS`), 11 (`#NP`), 12 (`#SS`), 13 (`#GP`),
  14 (`#PF`), 17 (`#AC`), and 21 (`#CP`), per Intel SDM Vol. 3A order
  253668-087 Table 7-1 and §§7.14.2–5:
  <https://cdrdv2-public.intel.com/850978/253668-087-sdm-vol-3a.pdf>.
- Vectors 29 (`#VC`) and 30 (`#SX`), per AMD APM Vol. 2 order 24593
  rev. 3.46 §§8.2.22–23, 15.28, and 15.35.5:
  <https://docs.amd.com/api/khub/documents/LNBl5evreogi0r25VIFF2g/content>.

Those vectors record `has_error=1` and the hardware error code at offset 144.
All other vectors record `has_error=0` and a dummy zero at offset 144.

## Dispatch, breakpoint resume, and fatal path

- **Breakpoint:** the dispatcher returns `1` only for `#BP` (vector 3) when
  `has_error == 0` and the saved `RFLAGS` has `IF` clear (the expected kernel
  state). The stub then executes `iretq`, which pops saved `RIP` (the
  instruction after `INT3`), `CS`, `RFLAGS`, `RSP`, and `SS` unconditionally.
  Any other vector, or `#BP` with `IF` set, is fatal.
- **Saved `RF` and trap semantics:** `#UD` and `#GP` are fault-class
  exceptions, and the CPU sets `RFLAGS.RF` (bit 16, `0x10000`) in their saved
  frame. `#BP` is a trap: the CPU does not set `RF`, so its saved `RFLAGS`
  matches the interrupted input, and its `IRETQ` return restores the captured
  pre-`#BP` register and flag state.
- **Fatal reporting (best effort):** serial diagnostics are emitted first
  through bounded COM1 output (fixed-size formatting, bounded polling, no
  allocation or firmware services). The serial fatal line carries
  vector/name, saved `RIP`/`CS`/`RFLAGS`, an `ERROR` field for error-code
  vectors, and `CR2` only for `#PF` (`CR2` is stored at frame offset 0 on
  every exception). A separate framebuffer panic panel is attempted only
  after serial and only when safe: `BootInfo`/framebuffer are revalidated and
  the panel geometry must fit; for example, `#PF` with `CR2` inside the
  framebuffer range is skipped, and `#DF` requires saved `CS=8`/`SS=16`. The
  panel draws its own optional `ERROR` and `#PF` `CR2` lines; it is not a
  substitute for serial output.
- **Fatal termination:** when the handler runs with valid tables and mappings,
  a fatal path ends in the halt loop (`cli; cld; hlt`) with maskable
  interrupts disabled (`IF` clear); a nested-fault guard halts without
  recursing. Broken mappings, tables, frame memory, or output devices can
  prevent delivery, reporting, or halt, and a fatal fault can escalate to a
  triple fault/reset; no stronger guarantee is claimed.

`#DF` selects the reserved `IST1` stack before CPU alignment and frame push,
avoiding reliance on the normal kernel stack; this does not guarantee `#DF`
delivery, diagnostics, or halt if mappings (including IDT/TSS/IST-stack/
handler mappings) are broken. The exception tables and stack are permanent
kernel BSS, not loader or firmware memory, and exception handling adds no
mappings or protection claims.

## Verification and reproduction

Exception verification is QEMU/OVMF TCG only, with no physical-disk or
firmware mutation, no third-party guest software, and no debugger. Automated
checks use QMP to stop the vCPUs and capture actual CPU state (including
halted guest registers via HMP `info registers` and controlled halt state
with `IF`/`DF` clear), guest memory via HMP `pmemsave`/`xp`, and serial
output; no GDB breakpoint or manual register edit is used. The test-only
dispatch wrapper records a full copy of all 24 normalized frame qwords from
the incoming frame pointer into `probe_frame` before tail-jumping to the real
dispatcher; the harness reads the 17-qword `probe_before` snapshot on every
probe case (`bp`, `ud`, `gp`) and `probe_after` only for `#BP`. It validates
ELF symbols/layout and that all `aorta_isr_N` stubs are distinct file-backed
RX targets, and reads live IDT/TSS entries plus guest GDTR/IDTR/TR and
segment registers. The suite checks the saved `RF` distinction: `#UD`/`#GP`
frames have saved `RFLAGS == input | RF` (`RF=1`), while `#BP` frames match
input `RFLAGS` and post-`IRETQ` `probe_after` equals `probe_before` (including
the probe's `DF=1`/`CF=1` input state). `KERNEL:VERSION:0.2.0` appears just
after `AORTA:KERNEL_ENTRY`; `AORTA-CPU:TABLES_OK` appears only after the entry
checks and table installation/post-install CPU recheck. Fatal probe faults
are triggered just inside the `aorta_load_tables` wrapper before it returns,
so they occur before `AORTA-CPU:TABLES_OK` (and before `AORTA:BLOOD_KERNEL_OK`).

- `make test-exceptions` builds/checks artifacts and runs the QEMU exception
  suite for both `dev` and `release`; `make test-exceptions MODE=dev` or
  `MODE=release` selects one profile. It covers:
  - `normal`: the normal kernel image with exception tables installed;
  - `bp`: test-only probe executes one `INT3` (including a `DF=1` entry
    check), `#BP` returns via saved `RIP`, and the kernel continues to idle;
  - `ud`: `UD2` raises `#UD`; bounded serial fatal diagnostics and halt;
  - `gp`: loading the invalid `0x28` selector via `mov ds, ax` raises `#GP`;
    selector `0x28` is the first selector past the 40-byte GDT limit `0x27`,
    explaining the `#GP` error code `0x28`; bounded serial fatal diagnostics
    and halt.
  Logs stay isolated per case under
  `build/<mode>/exceptions/{normal,bp,ud,gp}/`.
- The test-only `tests/probe.asm` object is linked only into probe images with
  `--wrap=aorta_load_tables --wrap=exception_dispatch`; it is never part of
  the normal `aorta.elf` or `aorta.img`. Ordinary LLD alignment padding can
  disassemble as `int3` (`0xCC`); no test probe is linked or executed in
  normal boot.
- Host-side negative self-tests: `python3 tests/exceptions.py --self-test`
  runs synthetic mutations through the real acceptance logic and rejects
  wrong vector/name, wrong frame vector, missing `RF=1` for `#UD`/`#GP`,
  corrupted/all-zero `#BP` snapshots, uninitialized `handler_flags`,
  missing/duplicate/out-of-order markers, telemetry or kernel version,
  success markers after fatal cases, fatal QMP events, expired
  deadlines/timeouts, and premature QEMU exit.
- `make exception-images MODE=release` writes test images at
  `build/release/exceptions/{bp,ud,gp}/aorta.img` and depends on the normal
  `build/release/aorta.img` (built by `make image MODE=release`).

For manual observation, build the images, source the environment helper, and
run individual images headlessly (one QEMU at a time):

```sh
make exception-images MODE=release
source tools/host-env.sh
python3 tools/qemu.py headless build/release/exceptions/bp/aorta.img
python3 tools/qemu.py headless build/release/exceptions/ud/aorta.img
python3 tools/qemu.py headless build/release/exceptions/gp/aorta.img
python3 tools/qemu.py headless build/release/aorta.img
```

Headless mode has no default timeout; press Ctrl+C to stop it, or pass
`--timeout SECS` to `tools/qemu.py`. The exception suite does not replace
`make host`, `make check-artifacts`, `make test-qemu`, or the dev/release
`make test` gates.

### Captured release examples (256 MiB QEMU)

Release captures from the 256 MiB QEMU/OVMF TCG run:

- [Normal boot screenshot](boot.png) (`docs/boot.png`, byte-exact copy of the
  release `normal` screendump).
- [Fatal `#GP` panic screenshot](panic.png) (`docs/panic.png`, byte-exact copy
  of the release `gp` screendump). The GOP panic panel is bounded to the top of
  the framebuffer, so firmware/boot graphics (such as the firmware logo) below
  it may remain visible.
- [Release exception serial transcripts](exception-serial.txt)
  (`docs/exception-serial.txt`): exact `bp`, `ud`, and `gp` serial lines from
  `AORTA:KERNEL_ENTRY` through end, with simple case labels and only CRLF-to-LF
  newline normalization.
