# Aorta Boot Protocol

Version 1 loader-to-kernel contract (`shared/protocol.blood`). `BootInfo` is a
`@repr(C)` 144-byte record of little-endian `u64` fields. "Firmware-independent"
means it carries no UEFI boot-service or protocol pointers; it holds raw
physical addresses and scalar metadata only.

v0.2.0 leaves this contract, the loader, and the loader's
`BOOT:VERSION:0.1.0` serial banner unchanged; kernel exception handling is
kernel-owned and documented in [EXCEPTIONS.md](EXCEPTIONS.md).

## BootInfo layout

Offsets are byte offsets from the BootInfo address passed to the kernel.

| Offset | Field | Meaning / constraint |
|---:|---|---|
| 0 | `magic` | `0x3130304154524F41` (`"AORTA001"` little-endian) |
| 8 | `version` | `1` |
| 16 | `size` | `144` bytes |
| 24 | `fb_base` | Nonzero linear framebuffer base, 4-byte aligned |
| 32 | `fb_size` | Bytes available; at least `4 * stride * height` |
| 40 | `width` | Pixels, `640..=16384` |
| 48 | `height` | Pixels, `480..=16384` |
| 56 | `stride` | Pixels per row, `width..=65536` (padding allowed) |
| 64 | `pixel_format` | `0` = RGB, `1` = BGR GOP formats; no other value |
| 72 | `map_base` | Nonzero memory-map base, 4096-byte aligned |
| 80 | `map_size` | Positive multiple of `desc_size`, at most 16 MiB |
| 88 | `desc_size` | `40..=4096` bytes, multiple of 8 |
| 96 | `desc_version` | `1` |
| 104 | `kernel_base` | Must equal `KERNEL_BASE` (`0x02000000`) |
| 112 | `kernel_size` | Nonzero page multiple, at most `KERNEL_LIMIT - KERNEL_BASE` (16 MiB) |
| 120 | `entry` | Address inside `[kernel_base, kernel_base + kernel_size)` |
| 128 | `stack_base` | Nonzero page-aligned (4096) stack base |
| 136 | `stack_size` | Must equal `STACK_SIZE` (65536 bytes) |

Defaults are header values (`magic`, `version`, `size`), `kernel_base =
KERNEL_BASE`, `stack_size = STACK_SIZE`, and zero for all other fields.

## Ranges, limits, and ownership

Validated half-open ranges are `[fb_base, fb_base + fb_size)`, `[map_base,
map_base + map_size)`, `[kernel_base, kernel_base + kernel_size)`, and
`[stack_base, stack_base + stack_size)`. The framebuffer, memory map, and
stack must lie within the low canonical physical identity window
`[0, 2^47)`; the kernel span lies in `[0x02000000, 0x03000000)`. No two ranges
may overlap. With `width <= 16384`, `height <= 16384`, and `stride <= 65536`,
`stride * 4 * height` is at most 4 GiB and cannot overflow `u64`; base-plus-size
checks prevent wrap-around in window and overlap comparisons.

BootInfo is written to its own dedicated 4096-byte `EfiLoaderData` page in the
low canonical window. `map_base`/`map_size`/`desc_size`/`desc_version` describe
the memory-map descriptor array; validation checks its layout, not descriptor
contents. BootInfo's page and the memory-map buffer are type-2 `EfiLoaderData`
allocations. Before handoff the loader owns BootInfo and every referenced
region; on entry ownership of BootInfo, framebuffer, memory-map buffer, kernel
image, and stack passes to the kernel. The kernel must not rely on firmware
services or loader-owned state.

## Entry state and calling convention

- The loader runs as UEFI x64 using the Microsoft x64 ABI; kernel entry uses
  the SysV AMD64 ABI.
- One argument is passed in `RDI`: the physical address of the dedicated
  BootInfo page. The kernel verifies the record address is non-null, page-aligned
  (4096), and within low canonical `[0, 2^47)` before its raw `Ptr` read; readable
  mapping of that trusted-loader page is a precondition. No other argument
  values are defined.
- Transfer uses `CALL`; at entry `RSP % 16 == 8` (return address at `[RSP]`).
- `DF` is clear and `IF` is clear; maskable interrupts are disabled at entry.
- The stack is a page-aligned 64 KiB region (`STACK_SIZE`) allocated by the
  loader; its range must be disjoint from the other three regions.
- No SSE use: the handoff and entry contract involve general-purpose integer
  state only. No SSE/AVX register or FP state is defined as input, and no
  SSE/AVX state may be assumed preserved.

## Kernel checks

After emitting `AORTA:KERNEL_ENTRY` and `KERNEL:VERSION:0.2.0`, the kernel
verifies `IF`/`DF` are clear, verifies the `BootInfo` record address is
non-null, page-aligned, and within the low canonical window (readable mapping
is trusted), and validates `BootInfo`/framebuffer. Only then does it check
that `RSP` lies inside the declared stack and the actual linked `.bss` bounds
are nonempty and zero. It then installs its kernel-owned exception
GDT/TSS/IDT and reserved `#DF` stack, rechecks `IF`/`DF`, and emits
`AORTA-CPU:TABLES_OK` before map validation (see
[EXCEPTIONS.md](EXCEPTIONS.md)). It walks `map_size / desc_size` entries
using the returned `desc_size` stride, rejecting arithmetic overflow in counts
and ranges. It counts type-7 conventional pages and regions, rejects type-7
ranges overlapping the kernel or stack, and requires each kernel allocation to
have single-descriptor entire-range coverage by type-1 (`EfiLoaderCode`) and
each stack allocation to have single-descriptor entire-range coverage by
type-2 (`EfiLoaderData`). BootInfo and the memory map are type-2 allocations.
No claim is made for other platforms or firmware.

## Inherited mappings and trust

Page mappings are inherited from the loader/firmware environment. This handoff
adds no new page tables and changes no paging state or permissions; the
kernel's exception GDT/TSS/IDT and reserved `#DF` stack live in kernel BSS
covered by the existing kernel mapping. The kernel installs exception gates
only for ring 0 exception handling; it does not enable maskable interrupts
(`IF` stays clear) or add IRQ handling. Exception delivery, diagnostics, and
halt are not guaranteed if inherited mappings or exception tables are
unusable, and a fatal fault can escalate to a triple fault. It makes no W^X
promise: nothing asserts that executable pages are read-only or writable pages
non-executable. UEFI firmware and boot services are trusted; validation
rejects malformed shapes, bounds, and overflow but does not authenticate
firmware or guarantee against an arbitrary executable file that satisfies the
ELF contract.
`shared/protocol.blood` is pure arithmetic validation with no service, FFI, or
hardware dependencies; its host tests live in `shared/protocol_tests.blood`.
