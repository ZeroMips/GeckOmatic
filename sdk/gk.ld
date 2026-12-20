/* GeckOS program built with llvm-mos (tools/gkcc.py). The result is an ELF that tools/elf2o65.py turns into an o65 file, which lib6502 loads and relocates.
 *
 * Link-time addresses are only a frame of reference for the relocation tables: text (code and read-only data) starts at 0x1000, data and bss follow,
 * the zero page starts at 0x00 (the 32 imaginary registers of llvm-mos first). The loader moves every segment, so nothing may depend on these addresses.
 * The entry is the first byte of the text: crt0 (`.init.000`) is linked first. Initialized zero-page data is not possible in o65 (the zero segment has no contents).
 */
__rc0 = 0x00;
INCLUDE imag-regs.ld
LIB6502 = 0;                       /* import: the library's jump table; calls are `jsr LIB6502+offset`, the loader fills in the real address (an undefined reference in o65) */
OSA2KERNEL = 0;                    /* import: the kernel's jump table (`jsr OSA2KERNEL+offset`), also bound by the loader */
STACK_SIZE = DEFINED(__gk_stack_size) ? __gk_stack_size : 1024;      /* soft stack of the C program, in the bss */

MEMORY {
    zp  : ORIGIN = __rc31 + 1, LENGTH = 0x100 - (__rc31 + 1)
    ram (rwx) : ORIGIN = 0x1000, LENGTH = 0xC000
}

SECTIONS {
    .zp.data : { INCLUDE zp-data-sections.ld } >zp
    .zp.bss (NOLOAD) : { INCLUDE zp-bss-sections.ld } >zp
    INCLUDE zp-bss-symbols.ld
    .zp.noinit (NOLOAD) : { INCLUDE zp-noinit-sections.ld } >zp

    .text : { INCLUDE text-sections.ld } >ram
    .rodata : { INCLUDE rodata-sections.ld } >ram
    .data : { INCLUDE data-sections.ld } >ram
    .bss (NOLOAD) : { __bss_start = .; INCLUDE bss-sections.ld } >ram
    INCLUDE bss-symbols.ld
    .noinit (NOLOAD) : { INCLUDE noinit-sections.ld } >ram
    .stack (NOLOAD) : { . = ALIGN(2); __stack_bottom = .; . += STACK_SIZE; __stack = .; } >ram
}

ASSERT(SIZEOF(.zp.data) == 0, "initialized zero-page data (.zp.data) cannot be in an o65 file: put the variable in .zp.bss and set it at run time")
