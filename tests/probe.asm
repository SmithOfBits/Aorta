; Aorta test-only exception probe.
; Assemble individually: nasm -f elf64 -DPROBE_BP tests/probe.asm -o probe.o
;                       nasm -f elf64 -DPROBE_UD tests/probe.asm -o probe.o
;                       nasm -f elf64 -DPROBE_GP tests/probe.asm -o probe.o
; Link only into exception probe images with:
;   --wrap=aorta_load_tables --wrap=exception_dispatch
; Never link this object into normal production kernel images.

default rel

%ifdef PROBE_BP
%define HAVE_PROBE_BP 1
%else
%define HAVE_PROBE_BP 0
%endif
%ifdef PROBE_UD
%define HAVE_PROBE_UD 1
%else
%define HAVE_PROBE_UD 0
%endif
%ifdef PROBE_GP
%define HAVE_PROBE_GP 1
%else
%define HAVE_PROBE_GP 0
%endif

%if (HAVE_PROBE_BP + HAVE_PROBE_UD + HAVE_PROBE_GP) != 1
%error "tests/probe.asm requires exactly one of -DPROBE_BP, -DPROBE_UD, -DPROBE_GP"
%endif

; 17-qword probe state layout: rax,rbx,rcx,rdx,rsi,rdi,rbp,r8..r15,rsp,rflags.
%define STATE_RAX       0
%define STATE_RBX       8
%define STATE_RCX       16
%define STATE_RDX       24
%define STATE_RSI       32
%define STATE_RDI       40
%define STATE_RBP       48
%define STATE_R8        56
%define STATE_R9        64
%define STATE_R10       72
%define STATE_R11       80
%define STATE_R12       88
%define STATE_R13       96
%define STATE_R14       104
%define STATE_R15       112
%define STATE_RSP       120
%define STATE_RFLAGS    128
%define STATE_BYTES     136

%if STATE_RFLAGS + 8 != STATE_BYTES
%error "probe state layout mismatch"
%endif

; Normalized exception frame layout (24 qwords, 192 bytes).
%define FRAME_BYTES     192

; Distinct GPR patterns. For #GP the probe loads DS with AX=0x28 (invalid
; selector beyond the 40-byte GDT), so RAX keeps low 16 bits 0x0028.
%if HAVE_PROBE_GP
%define PATTERN_RAX     0x1111111111110028
%else
%define PATTERN_RAX     0x1111111111111111
%endif
%define PATTERN_RBX     0x2222222222222222
%define PATTERN_RCX     0x3333333333333333
%define PATTERN_RDX     0x4444444444444444
%define PATTERN_RSI     0x5555555555555555
%define PATTERN_RDI     0x6666666666666666
%define PATTERN_RBP     0x7777777777777777
%define PATTERN_R8      0x8888888888888888
%define PATTERN_R9      0x9999999999999999
%define PATTERN_R10     0xAAAAAAAAAAAAAAAA
%define PATTERN_R11     0xBBBBBBBBBBBBBBBB
%define PATTERN_R12     0xCCCCCCCCCCCCCCCC
%define PATTERN_R13     0xDDDDDDDDDDDDDDDD
%define PATTERN_R14     0xEEEEEEEEEEEEEEEE
%define PATTERN_R15     0xF0F0F0F0F0F0F0F0

; Store flag snapshot and all 16 GPRs (including RSP) to an argument label
; without clobbering any actual register or flag.
%macro CAPTURE_PROBE_STATE 1
    pushfq
    pop qword [rel %1 + STATE_RFLAGS]
    mov [rel %1 + STATE_RAX], rax
    mov [rel %1 + STATE_RBX], rbx
    mov [rel %1 + STATE_RCX], rcx
    mov [rel %1 + STATE_RDX], rdx
    mov [rel %1 + STATE_RSI], rsi
    mov [rel %1 + STATE_RDI], rdi
    mov [rel %1 + STATE_RBP], rbp
    mov [rel %1 + STATE_R8], r8
    mov [rel %1 + STATE_R9], r9
    mov [rel %1 + STATE_R10], r10
    mov [rel %1 + STATE_R11], r11
    mov [rel %1 + STATE_R12], r12
    mov [rel %1 + STATE_R13], r13
    mov [rel %1 + STATE_R14], r14
    mov [rel %1 + STATE_R15], r15
    mov [rel %1 + STATE_RSP], rsp
%endmacro

section .bss align=8

global probe_before
global probe_after
global probe_returns
global probe_calls
global probe_handler_rsp
global probe_handler_flags
global probe_frame

align 8
probe_before:
    resq 17

align 8
probe_after:
    resq 17

probe_returns:
    resq 1

probe_calls:
    resq 1

probe_handler_rsp:
    resq 1

probe_handler_flags:
    resq 1

align 8
probe_frame:
    resq 24
%if ($ - probe_frame) != FRAME_BYTES
%error "probe_frame must be 24 qwords"
%endif

section .text

global probe_site
global probe_resume
global __wrap_aorta_load_tables
global __wrap_exception_dispatch

extern __real_aorta_load_tables
extern __real_exception_dispatch

; uint64_t __wrap_aorta_load_tables(void)
; Calls the real loader with SysV alignment, then (on success) executes one
; selected probe instruction and returns success.
__wrap_aorta_load_tables:
    sub rsp, 8                      ; entry RSP % 16 == 8 -> 0 before call
    call __real_aorta_load_tables
    add rsp, 8
    cmp rax, 1
    jne probe_load_fail

    ; Preserve SysV callee-saved registers while installing probe patterns.
    push rbx
    push rbp
    push r12
    push r13
    push r14
    push r15

    mov rax, PATTERN_RAX
    mov rbx, PATTERN_RBX
    mov rcx, PATTERN_RCX
    mov rdx, PATTERN_RDX
    mov rsi, PATTERN_RSI
    mov rdi, PATTERN_RDI
    mov rbp, PATTERN_RBP
    mov r8, PATTERN_R8
    mov r9, PATTERN_R9
    mov r10, PATTERN_R10
    mov r11, PATTERN_R11
    mov r12, PATTERN_R12
    mov r13, PATTERN_R13
    mov r14, PATTERN_R14
    mov r15, PATTERN_R15

    ; Deliberate interrupted-state flags: DF=1, CF=1; IF is observed unchanged.
    std
    stc
    CAPTURE_PROBE_STATE probe_before

%if HAVE_PROBE_BP
probe_site:
    int3
probe_resume:
%elif HAVE_PROBE_UD
probe_site:
    ud2
probe_resume:
%else
probe_site:
    mov ds, ax                      ; AX=0x0028 -> #GP beyond 40-byte GDT
probe_resume:
%endif

%if HAVE_PROBE_BP
    ; Capture post-#BP state directly before clearing DF or restoring anything.
    CAPTURE_PROBE_STATE probe_after
%endif

    inc qword [rel probe_returns]   ; count only this post-probe return path
    cld                             ; restore SysV DF=0 before returning
    pop r15
    pop r14
    pop r13
    pop r12
    pop rbp
    pop rbx
    mov eax, 1
    ret

probe_load_fail:
    ret

; uint64_t __wrap_exception_dispatch(uint64_t frame)
; Records dispatch entry state and a full copy of the normalized frame, then
; tail-jumps to the real Blood dispatcher with original RDI, stack, registers,
; and flags intact (no alignment masking and no cld).
__wrap_exception_dispatch:
    mov [rel probe_handler_rsp], rsp        ; exact RSP at function entry
    pushfq
    pop qword [rel probe_handler_flags]     ; exact entry RFLAGS, no GPR clobber

    push rax
    pushfq                                  ; preserve flags across probe_calls
    inc qword [rel probe_calls]
    popfq

    ; Copy all 24 frame qwords from original RDI to probe_frame.
%assign frame_off 0
%rep 24
    mov rax, [rdi + frame_off]
    mov [rel probe_frame + frame_off], rax
%assign frame_off frame_off+8
%endrep

    pop rax                                 ; restore original RAX
    jmp __real_exception_dispatch           ; tail-jump with original RDI/RSP
