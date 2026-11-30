/* Boot firmware for the 6502 behind the LiteX bridge, built with llvm-mos (see Makefile).
 *
 * Physical memory at reset is the BRAM, identity mapped: $0000-$FFFF. The firmware lives in $0200-$7EFF (code, rodata, data, bss), the C soft stack
 * grows down from $8000 and the hardware stack is page 1. $8000-$FFFF is left for the GeckOS images the firmware loads later (ROM modules $8000,
 * library $C800, kernel $E200 with its vectors); only the vectors at $FFF8-$FFFF (reset/NMI/IRQ at $FFFA) belong to the firmware until the kernel replaces them.
 */

/* Imaginary (zero page) registers of llvm-mos. */
__rc0 = 0x00;
INCLUDE imag-regs.ld
ASSERT(__rc31 == 0x001f, "Inconsistent zero page map.")

MEMORY {
    zp : ORIGIN = __rc31 + 1, LENGTH = 0x100 - (__rc31 + 1)
    ram (rw) : ORIGIN = 0x0200, LENGTH = 0x7d00
    vec (r)  : ORIGIN = 0xFFF8, LENGTH = 8
}

REGION_ALIAS("c_readonly", ram)
REGION_ALIAS("c_writeable", ram)

SECTIONS {
    INCLUDE c.ld
    .vectors : { SHORT(0); SHORT(isr); SHORT(_start); SHORT(isr) } > vec    /* $FFF8 padding (the loader works in 32-bit words), NMI, RESET, IRQ */
}

/* Initial soft stack address (it grows down). */
__stack = 0x8000;
