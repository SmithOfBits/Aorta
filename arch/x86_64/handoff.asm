; Aorta x86_64 UEFI-to-kernel transition helpers.
; Assemble for the boot image: nasm -f win64 arch/x86_64/handoff.asm -o handoff.obj
;
; aorta_disable: entered with the MS x64 ABI; masks interrupts and clears DF.
; aorta_enter(entry, info, stack_top): MS x64 arguments RCX=entry, RDX=info,
; R8=stack_top. Switches to the kernel stack and System V first argument RDI=info,
; then calls the fixed-address kernel entry and halts if it ever returns.

default rel

section .text

global aorta_disable
global aorta_enter

; void aorta_disable(void)
aorta_disable:
    cli
    cld
    ret

; void aorta_enter(uint64_t entry, BootInfo *info, uint64_t stack_top)
aorta_enter:
    cli
    cld
    mov rax, rcx
    mov rdi, rdx
    mov rsp, r8
    and rsp, -16
    call rax
.halt:
    cli
    hlt
    jmp .halt
