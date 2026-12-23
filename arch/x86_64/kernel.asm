; Aorta x86_64 SysV kernel helpers for the M1 fixed-address ELF64 guest.
; Assemble: nasm -f elf64 arch/x86_64/kernel.asm -o kernel_asm.o

default rel

section .data
align 8
global aorta_data_marker
aorta_data_marker:
    dq 0x1122334455667788

section .bss
align 16
aorta_bss_probe:
    resb 64

section .text

global aorta_cpu_flags
global aorta_stack_pointer
global aorta_bss_start_addr
global aorta_bss_end_addr

extern aorta_bss_start
extern aorta_bss_end

; uint64_t aorta_cpu_flags(void)
aorta_cpu_flags:
    pushfq
    pop rax
    ret

; uint64_t aorta_stack_pointer(void)
aorta_stack_pointer:
    mov rax, rsp
    ret

; uint64_t aorta_bss_start_addr(void)
aorta_bss_start_addr:
    lea rax, [rel aorta_bss_start]
    ret

; uint64_t aorta_bss_end_addr(void)
aorta_bss_end_addr:
    lea rax, [rel aorta_bss_end]
    ret
