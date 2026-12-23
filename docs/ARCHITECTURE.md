# Aorta Architecture

Aorta is a small Blood UEFI x64 bootloader that validates and loads a fixed-address Blood ELF64 kernel at `0x02000000`, hands off a versioned `BootInfo` record, and leaves a minimal idle kernel. The wire contract is [BOOT-PROTOCOL.md](BOOT-PROTOCOL.md); the v0.2.0 kernel exception design is [EXCEPTIONS.md](EXCEPTIONS.md); the target is x86-64 UEFI only.

## Selected design

- One root Blood package (`namespace aorta`), built freestanding without libc, TLS, or a hosted runtime.
- Boot and kernel are separate Blood guests with separate ABIs; they are built, linked, and loaded independently.
- Firmware owns platform initialization and boot services. Aorta owns the handoff, validation, status display, minimal exception handling, and a stable idle kernel.
- The kernel owns a minimal ring 0 exception GDT/TSS/IDT with distinct stubs and a reserved `#DF` IST stack; maskable interrupts remain disabled (`IF` clear) and no IRQ handling is added.
- No new page tables, scheduler, filesystem, W^X policy, or page-protection claim are part of this design. The loader, `BootInfo` v1, and loader banner `BOOT:VERSION:0.1.0` are unchanged.

## Component responsibilities

- `shared/serial.blood`: COM1 UART output and CPU halt primitives; `shared/protocol.blood`: `BootInfo` and pure validation; `shared/protocol_tests.blood`: host-only validator tests.
- `boot/`: UEFI entry, firmware protocol access, GOP discovery, file loading, ELF validation/copy, memory-map acquisition, `ExitBootServices` retry loop, and handoff.
- `kernel/`: kernel entry validation, exception-table setup and exception dispatch policy, memory-map accounting, framebuffer status rendering, and the idle halt loop.
- `arch/x86_64/`: port I/O, halt, Microsoft-to-SysV transition, volatile 32-bit framebuffer access, RFLAGS/RSP and linked `.bss` bounds, and exception GDT/TSS/IDT tables, ISR stubs, and table loader (`exceptions.asm`).
- `tests/probe.asm`: test-only exception probe linked only into exception probe images.
- Toolchain and pinned-workaround details: [TOOLCHAIN.md](TOOLCHAIN.md), [EXCEPTIONS.md](EXCEPTIONS.md), and [BLOOD-LIMITATIONS.md](BLOOD-LIMITATIONS.md).

## Build pairs

- **Boot guest:** Blood -> COFF x86-64 object using the Microsoft x64 ABI (`efi_main`, PIC); linked with win64 assembly objects by `lld-link` into `BOOTX64.EFI`.
- **Kernel guest:** Blood -> ELF64 object using the SysV AMD64 ABI (`kernel_main` and `exception_dispatch`, static relocation); linked with elf64 assembly objects (including `exceptions.o`) and `linker/kernel.ld` into `aorta.elf`.
- `tools/codegen.py` compiles each guest from an isolated staged package and replaces hosted runtime pieces with minimal trap stubs; the kernel also exposes the SysV `exception_dispatch(frame: u64) -> u64` adapter. See [TOOLCHAIN.md](TOOLCHAIN.md).

## Firmware interfaces and boot flow

- **EFI console and UART:** EFI `ConOut.OutputString` is used for a fixed UTF-16 startup banner/protocol check. COM1 UART is the ordered ASCII diagnostic channel before and after `ExitBootServices`; post-exit output uses direct port I/O only.
- **GOP active direct 32-bit:** The loader locates GOP, reads the active `Mode`/`ModeInfo` and `FrameBufferBase`/`FrameBufferSize`, and requires a direct linear 32-bit RGB/BGR framebuffer (formats `0`/`1`) with validated stride and bounds. It does not change the display mode and uses direct 32-bit pixel access, not GOP `Blt`.
- **File reads via OpenProtocol:** `OpenProtocol` (`GET_PROTOCOL`) on the image handle obtains `LoadedImage`; its device handle yields `SimpleFileSystem`; `OpenVolume` and `Open` open `\aorta.elf`. Firmware sizes the file via `SetPosition(EOF)` and `GetPosition`, rewinds to 0, rejects zero or more than 16 MiB, reads the exact measured byte count into allocated `EfiLoaderData` pages (validating each chunk), and closes both file and root handles.
- **ELF loading contract:** Before allocation, validation requires a little-endian x86-64 `ET_EXEC` ELF64 with three ascending, contiguous, page-rounded `PT_LOAD` segments at `KERNEL_BASE`: RX text, R rodata, and RW data/BSS. Segment `vaddr == paddr`, addresses/file offsets are page aligned, align is 4096, file ranges are ordered/disjoint, and `entry` lies in text. The page-rounded span must fit within the 16 MiB region ending at `KERNEL_LIMIT`. One `AllocateAddress`/`EfiLoaderCode` allocation reserves the whole fixed-base image; the loader checks the returned base, zeroes the span, and copies file bytes. RX/R/RW are ELF validation labels, not enforced page protections; no protection or W^X claim is made.
- **Final map and transition:** The loader probes and grows a page-aligned memory-map buffer with slack, validates descriptor size/version and map size, writes `BootInfo` to its dedicated page, then calls `ExitBootServices` with the map key. Only `EFI_INVALID_PARAMETER` retries, up to 8 attempts, reacquiring the map each time; no serial or non-memory firmware service runs between a successful `GetMemoryMap` and `ExitBootServices`. After success, assembly clears `IF` and `DF`, the loader emits its final UART lines via direct port I/O, and `CALL`s the kernel with `RDI` pointing at `BootInfo` and `RSP % 16 == 8`.

## Ownership, validation, and boundaries

- **Memory ownership:** `BootInfo` occupies its own dedicated 4096-byte `EfiLoaderData` page in low canonical `[0, 2^47)`. The loader owns its allocations until entry: the temporary kernel-file buffer is freed after the copy; the kernel image, framebuffer, memory-map buffer, 64 KiB stack, and `BootInfo` page pass to the kernel. Firmware-owned memory, firmware memory-map data, and firmware page tables are never reclaimed, freed, or modified; the loader's map buffer is its own type-2 `EfiLoaderData` `AllocatePages` allocation.
- **Validation and idle kernel:** The loader validates file size, ELF structure, framebuffer geometry, memory-map descriptors, and final `BootInfo`. The kernel emits `KERNEL:VERSION:0.2.0`, checks `IF`/`DF` clear, verifies the `BootInfo` record address is non-null, page-aligned, and within the low canonical window (readable mapping is trusted), validates `BootInfo`/framebuffer, checks `RSP` lies in the declared stack and the actual linked `.bss` range is zero, then installs its kernel-owned exception GDT/TSS/IDT and reserved `#DF` stack, rechecks `IF`/`DF`, and emits `AORTA-CPU:TABLES_OK` before map validation. It walks the map using returned `desc_size`, rejects arithmetic overflow, counts type-7 conventional pages and regions, rejects type-7 conflicts, and requires single-descriptor entire-range coverage of the kernel by type-1 `EfiLoaderCode` and of the stack by type-2 `EfiLoaderData` (BootInfo and the map are type-2 allocations; no other platform behavior is claimed). It renders the status screen, then remains a stable idle halt loop with maskable interrupts disabled (`IF` clear) and no service, heap, or firmware dependencies.
- **Exception handling and inherited mappings:** After the entry checks and before map validation, the kernel installs its kernel-owned ring 0 exception GDT/TSS/IDT with distinct stubs and the reserved `#DF` IST stack; stubs normalize the hardware frame and dispatch through Blood. Only a `#BP` with `IF` clear resumes via saved `RIP`/`IRETQ`; fatal exceptions attempt bounded serial reporting first, then a framebuffer panel when safe, and halt with maskable interrupts disabled (`IF` clear). The design relies on mappings inherited from firmware/loader; it adds no page tables or permission changes, makes no W^X claim, and does not guarantee delivery, reporting, or halt under broken mappings. No IRQ handling is added. Details: [EXCEPTIONS.md](EXCEPTIONS.md).
- **Trusted firmware boundary:** UEFI firmware and boot-service protocols (`SystemTable`/`BootServices`, GOP, `LoadedImage`, `SimpleFileSystem`, allocation, memory map, `ExitBootServices`) are trusted. Aorta checks the shapes, offsets, sizes, and ranges it consumes and rejects malformed kernel files or handoff values, but cannot authenticate firmware, enforce firmware page permissions, or guarantee against an arbitrary executable file that satisfies the ELF contract. After `ExitBootServices`, only direct UART, assembly, and kernel code run; exception handling adds no firmware services or mappings.

## Primary references

- [UEFI Specification](https://uefi.org/specs/UEFI/2.11/)
- [ELF gABI](https://refspecs.linuxfoundation.org/elf/gabi4+/contents.html)
- [SysV AMD64 ABI](https://gitlab.com/x86-psABIs/x86-64-ABI)
- [Microsoft x64 calling convention](https://learn.microsoft.com/en-us/cpp/build/x64-calling-convention)
- [Intel SDM Vol. 3A (253668-087)](https://cdrdv2-public.intel.com/850978/253668-087-sdm-vol-3a.pdf)
- [AMD APM Vol. 2 (24593 rev. 3.46)](https://docs.amd.com/api/khub/documents/LNBl5evreogi0r25VIFF2g/content)
- [Aorta Boot Protocol](BOOT-PROTOCOL.md), [Exceptions](EXCEPTIONS.md), [Toolchain](TOOLCHAIN.md), [Blood limitations](BLOOD-LIMITATIONS.md)
