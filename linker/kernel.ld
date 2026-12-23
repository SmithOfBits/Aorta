ENTRY(kernel_main)

PHDRS
{
    text PT_LOAD FLAGS(5);
    rodata PT_LOAD FLAGS(4);
    data PT_LOAD FLAGS(6);
}

SECTIONS
{
    . = 0x02000000;

    .text : ALIGN(4096) {
        KEEP(*(.text.entry))
        *(.text .text.*)
        . = ALIGN(4096);
    } :text

    .rodata : ALIGN(4096) {
        *(.rodata .rodata.*)
        . = ALIGN(4096);
    } :rodata

    .data : ALIGN(4096) {
        KEEP(*(.data .data.*))
        . = ALIGN(4096);
    } :data

    .bss (NOLOAD) : ALIGN(4096) {
        aorta_bss_start = .;
        KEEP(*(.bss .bss.*))
        *(COMMON)
        . = ALIGN(4096);
        aorta_bss_end = .;
    } :data

    /DISCARD/ : {
        *(.eh_frame .eh_frame.*)
        *(.note .note.*)
        *(.comment)
        *(.llvm_addrsig)
        *(.rela .rela.*)
        *(.rel.dyn .rel.plt)
    }

    ASSERT(. <= 0x03000000, "Aorta kernel exceeds 0x03000000")
}
