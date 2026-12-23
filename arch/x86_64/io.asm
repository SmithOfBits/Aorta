; Aorta x86_64 port I/O and halt primitives for the M1 bridge.
; Assemble: nasm -f win64 arch/x86_64/io.asm -o io_win64.obj
;           nasm -f elf64 arch/x86_64/io.asm -o io_elf64.o

default rel

%ifidn __OUTPUT_FORMAT__, win64
%define AORTA_PORT_ARG_W cx
%define AORTA_VALUE_ARG_B dl
%else
%define AORTA_PORT_ARG_W di
%define AORTA_VALUE_ARG_B sil
%endif

section .text

global aorta_in8
global aorta_out8
global aorta_halt

; uint8_t aorta_in8(uint16_t port)
aorta_in8:
    mov dx, AORTA_PORT_ARG_W
    xor eax, eax
    in al, dx
    ret

; void aorta_out8(uint16_t port, uint8_t value)
aorta_out8:
    mov al, AORTA_VALUE_ARG_B
    mov dx, AORTA_PORT_ARG_W
    out dx, al
    ret

; void aorta_halt(void)
aorta_halt:
    cli
    cld
.hlt_loop:
    hlt
    jmp .hlt_loop

%ifidn __OUTPUT_FORMAT__, win64
section .rdata rdata align=8
aorta_halt_anchor:
    dq aorta_halt
%endif
