; Aorta x86_64 exception table storage, ISR stubs, and table loader.
; Assemble: nasm -f elf64 arch/x86_64/exceptions.asm -o exceptions.o
;
; Blood constructs the GDT/TSS/IDT descriptors in the reserved BSS block and
; uses aorta_load_tables() to install them. Stubs normalize every exception to
; one fixed 24-qword frame and call the SysV Blood dispatcher.

default rel

; Normalized 24-qword frame stored by the stubs, lowest address first:
;   CR2 | R15 R14 R13 R12 R11 R10 R9 R8 RBP RDI RSI RDX RCX RBX RAX |
;   vector | has_error | error | RIP | CS | RFLAGS | RSP | SS
; Layout is shared with kernel/cpu.blood, tests/exceptions.py, and
; docs/EXCEPTIONS.md.
%define EXC_QWORD_BYTES 8
%define EXC_CR2_BYTES EXC_QWORD_BYTES
%define EXC_VECTOR_QWORDS 3             ; vector, has_error, error
%define EXC_VECTOR_RECORD_BYTES (EXC_VECTOR_QWORDS * EXC_QWORD_BYTES)

section .bss align=4096

global aorta_gdt
global aorta_tss
global aorta_idt
global aorta_ist_bottom
global aorta_ist_top

; Page-aligned kernel-owned CPU table block (base == aorta_gdt).
aorta_gdt:                      ; base + 0: 40-byte GDT (null, code, data, TSS)
    resb 40
    resb 8                      ; base + 40: alignment gap before TSS
aorta_tss:                      ; base + 48: 104-byte TSS
    resb 104
    resb 8                      ; base + 152: validated BootInfo pointer slot
    resb 8                      ; base + 160: panic/nested-fault guard slot
alignb 4096                     ; base + 4096
aorta_idt:                      ; 256 x 16-byte interrupt gates
    resb 4096
aorta_ist_bottom:               ; base + 8192: 16 KiB #DF IST stack
    resb 16384
aorta_ist_top:                  ; base + 24576: top of IST1

%if (aorta_tss - aorta_gdt) != 48
%error "aorta_tss must start at base + 48"
%endif
%if (aorta_idt - aorta_gdt) != 4096
%error "aorta_idt must start at base + 4096"
%endif
%if (aorta_ist_bottom - aorta_idt) != 4096
%error "aorta_ist_bottom must follow the 4096-byte IDT"
%endif
%if (aorta_ist_top - aorta_ist_bottom) != 16384
%error "aorta_ist stack must be 16384 bytes"
%endif
%if (aorta_ist_top - aorta_gdt) != 24576
%error "exception table block must total 24576 bytes"
%endif

section .rodata align=8

; Static 10-byte pseudo-descriptors consumed by lgdt/lidt.
align 8
aorta_gdtr:
    dw 39
    dq aorta_gdt
%if ($ - aorta_gdtr) != 10
%error "GDTR pseudo-descriptor must be 10 bytes"
%endif
aorta_idtr:
    dw 4095
    dq aorta_idt
%if ($ - aorta_idtr) != 10
%error "IDTR pseudo-descriptor must be 10 bytes"
%endif

; 256-entry stub address table used by Blood to build the IDT.
align 8
aorta_isr_table:
%assign table_vec 0
%rep 256
    dq aorta_isr_%[table_vec]
%assign table_vec table_vec+1
%endrep
%if ($ - aorta_isr_table) != 2048
%error "ISR stub table must contain 256 qwords"
%endif

section .text

global aorta_tables_base
global aorta_stub_table
global aorta_load_tables

extern aorta_halt
extern exception_dispatch

; uint64_t aorta_tables_base(void)
aorta_tables_base:
    lea rax, [rel aorta_gdt]
    ret

; uint64_t aorta_stub_table(void)
aorta_stub_table:
    lea rax, [rel aorta_isr_table]
    ret

; uint64_t aorta_load_tables(void)
; Loads the Blood-built GDT/TSS/IDT, verifies the loaded bases/limits, CS/DS/ES/SS,
; TR, and IF clear, and returns 1 on success or 0 on failure.
aorta_load_tables:
    sub rsp, 16                     ; scratch for sgdt/sidt readback

    lgdt [rel aorta_gdtr]
    push qword 8                    ; CS = 8
    lea rax, [rel .reload_cs]
    push rax
    retfq
.reload_cs:
    mov ax, 16
    mov ds, ax                      ; DS/ES/SS = 16; leave FS/GS untouched
    mov es, ax
    mov ss, ax
    mov ax, 24
    ltr ax                          ; TR = 24
    lidt [rel aorta_idtr]

    ; Verify GDTR limit/base.
    sgdt [rsp]
    cmp word [rsp], 39
    jne .fail
    lea rax, [rel aorta_gdt]
    cmp qword [rsp + 2], rax
    jne .fail

    ; Verify IDTR limit/base.
    sidt [rsp]
    cmp word [rsp], 4095
    jne .fail
    lea rax, [rel aorta_idt]
    cmp qword [rsp + 2], rax
    jne .fail

    ; Verify segment selectors including TR.
    mov ax, cs
    cmp ax, 8
    jne .fail
    mov ax, ds
    cmp ax, 16
    jne .fail
    mov ax, es
    cmp ax, 16
    jne .fail
    mov ax, ss
    cmp ax, 16
    jne .fail
    str ax
    cmp ax, 24
    jne .fail

    ; Verify maskable interrupts remain disabled (no sti anywhere).
    pushfq
    pop rax
    test rax, 0x200
    jnz .fail

    add rsp, 16
    mov eax, 1
    ret
.fail:
    add rsp, 16
    xor eax, eax
    ret

; All 256 ISR entry stubs are distinct text symbols. Vectors that push a
; hardware error code (Intel SDM Vol. 3A Table 7-1; AMD APM Vol. 2 #VC/#SX):
; 8, 10, 11, 12, 13, 14, 17, 21, 29, 30. Other vectors get a dummy zero error.
%assign isr_vec 0
%rep 256
global aorta_isr_%[isr_vec]
aorta_isr_%[isr_vec]:
%if isr_vec = 8 || isr_vec = 10 || isr_vec = 11 || isr_vec = 12 || isr_vec = 13 || isr_vec = 14 || isr_vec = 17 || isr_vec = 21 || isr_vec = 29 || isr_vec = 30
    push qword 1                    ; has_error = 1 (hardware error code below)
%else
    push qword 0                    ; dummy error code
    push qword 0                    ; has_error = 0
%endif
    push qword isr_vec              ; imm8 (0..127) or imm32 (128..255), positive
    jmp aorta_isr_common
%assign isr_vec isr_vec+1
%endrep

; Common normalization path. On entry RSP points at the vector qword; the
; error qword (real or dummy) is immediately above has_error and vector.
aorta_isr_common:
    push rax
    push rbx
    push rcx
    push rdx
    push rsi
    push rdi
    push rbp
    push r8
    push r9
    push r10
    push r11
    push r12
    push r13
    push r14
    push r15
    mov rax, cr2                    ; capture CR2 before any Blood code runs
    push rax                        ; frame offset 0: CR2
    cld                             ; SysV requires DF clear for dispatch
    mov rbp, rsp                    ; preserve frame address (callee-saved)
    mov rdi, rsp                    ; SysV arg0 = normalized frame pointer
    and rsp, -16                    ; RSP % 16 == 0 before the call
    call exception_dispatch
    cmp rax, 1
    je .resume
    jmp aorta_halt
.resume:
    mov rsp, rbp
    add rsp, EXC_CR2_BYTES          ; skip CR2
    pop r15
    pop r14
    pop r13
    pop r12
    pop r11
    pop r10
    pop r9
    pop r8
    pop rbp
    pop rdi
    pop rsi
    pop rdx
    pop rcx
    pop rbx
    pop rax
    add rsp, EXC_VECTOR_RECORD_BYTES ; skip vector, has_error, error
    iretq                           ; return via the normalized frame
