; Aorta x86_64 framebuffer pixel primitives (System V AMD64 ABI).
; Assemble: nasm -f elf64 arch/x86_64/screen.asm -o screen.o
;
; All rendering layout, colors, bounds and clipping live in kernel/screen.blood.
; These routines only perform volatile 32-bit framebuffer stores, span fills and
; readback so the compiler cannot elide or reorder accesses to MMIO memory.

default rel

section .text

global aorta_video_store_u32
global aorta_video_fill_u32
global aorta_video_load_u32

; void aorta_video_store_u32(uint32_t *addr, uint32_t value)
aorta_video_store_u32:
    mov [rdi], esi
    ret

; void aorta_video_fill_u32(uint32_t *addr, uint64_t count, uint32_t value)
aorta_video_fill_u32:
    cld
    mov rcx, rsi
    mov eax, edx
    rep stosd
    ret

; uint32_t aorta_video_load_u32(const uint32_t *addr)
aorta_video_load_u32:
    mov eax, [rdi]
    ret
