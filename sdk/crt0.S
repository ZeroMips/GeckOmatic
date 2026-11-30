; Start of a GeckOS C program (preprocessed: -DGK_DEBUG prints progress letters straight to the console UART, see gk_trace). lib6502 starts the program at the first byte of the text segment with A/Y = the argument block (program name, 0, arguments, 0, ..., 0).
; The soft stack pointer of llvm-mos is rc0/rc1; the bss is not cleared by the loader.

        .include "imag.inc"

        .section .init.000,"ax",@progbits
        .global _start
#ifdef GK_DEBUG
        .macro TRACE c
        pha
        lda     #\c
        jsr     gk_trace
        pla
        .endm
#else
        .macro TRACE c
        .endm
#endif
_start:
        TRACE 'S'
        sta     __rc6                   ; the argument pointer, kept in zero page: the bss (where __gk_argp is) is cleared below
        sty     __rc7
        lda     #<__stack               ; soft stack: its top, grows down
        sta     __rc0
        lda     #>__stack
        sta     __rc1
        ; clear the bss (from __bss_start, __bss_size bytes: both are known at link time; the start is relocated by the loader)
        lda     #<__bss_start
        sta     __rc2
        lda     #>__bss_start
        sta     __rc3
        lda     #<__bss_size
        sta     __rc4
        lda     #>__bss_size
        sta     __rc5
clr:    lda     __rc4
        ora     __rc5
        beq     1f
        ldy     #0
        tya
        sta     (__rc2),y
        inc     __rc2
        bne     2f
        inc     __rc3
2:      lda     __rc4
        bne     3f
        dec     __rc5
3:      dec     __rc4
        jmp     clr
1:
        lda     __rc6
        sta     __gk_argp
        sta     __rc2                   ; the argument of __gk_crt: a pointer goes in rc2/rc3 (llvm-mos passes pointers in zero page, integers in A/X)
        lda     __rc7
        sta     __gk_argp+1
        sta     __rc3
        TRACE 'C'
        jsr     __gk_crt                ; C: parses the arguments, calls main, exits
        rts

        .section .bss.__gk_argp,"aw",@nobits
        .global __gk_argp
__gk_argp:
        .space  2
