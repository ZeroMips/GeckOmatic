; Calls into lib6502 for C (llvm-mos calling convention: integer arguments in A, then X (a 16-bit integer takes both: low, high), POINTERS in the zero page pairs rc2/rc3, rc4/rc5 ...
; (the first pointer in rc2/rc3), further integers in rc6...; results in A (8 bit) or A/X (16 bit)). The library's jump table is the import `LIB6502` (an undefined reference in the o65 file, filled in by the loader), offsets as in
; include/lib6502.i65: fopen 0, fclose 3, fgetc 6, fputc 9, fread 12, fwrite 15, term 84, yield 93.
; The C-visible results are `int`: >= 0 is the value, < 0 is the (sign extended) GeckOS error code E_* (include/kdefs.i65).

        .include "imag.inc"

        .text

; int gk_putc(char fd, char c)            blocking, returns c or an error
        .global gk_putc
gk_putc:
        sta     __rc2
        txa
        ldx     __rc2
        sec
        jsr     LIB6502+9
        bcs     err
        ldx     #0
        rts

; int gk_getc(char fd)                    blocking, returns the byte or an error (E_EOF at the end)
        .global gk_getc
gk_getc:
        tax
        sec
        jsr     LIB6502+6
        bcs     err
        ldx     #0
        rts

; int gk_getc_nb(char fd)                 does not block: the byte, or an error (E_EOF at the end; another negative code if nothing is there yet)
        .global gk_getc_nb
gk_getc_nb:
        tax
        clc
        jsr     LIB6502+6
        bcs     err
        ldx     #0
        rts

; int gk_open(const char *name, char mode)    returns the file number or an error (name in rc2/rc3, mode in A)
        .global gk_open
gk_open:
        tax
        lda     __rc2
        ldy     __rc3
        jsr     LIB6502+0
        bcs     err
        txa
        ldx     #0
        rts

; int gk_close(char fd)
        .global gk_close
gk_close:
        tax
        jsr     LIB6502+3
        bcs     err
        lda     #0
        tax
        rts

; int __gk_fread(char fd, struct gk_iov *iov)     blocking; the iov (buffer, length) is advanced by what was read
        .global __gk_fread
__gk_fread:
        tax
        lda     __rc2
        ldy     __rc3
        sec
        jsr     LIB6502+12
        bcs     err
        lda     #0
        tax
        rts

; int __gk_fwrite(char fd, struct gk_iov *iov)
        .global __gk_fwrite
__gk_fwrite:
        tax
        lda     __rc2
        ldy     __rc3
        sec
        jsr     LIB6502+15
        bcs     err
        lda     #0
        tax
        rts

; int gk_fcmd(char op, const char *names)   file operations (lib6502 fcmd, offset 30): op GK_FC_*, names "name",0 (rename: "name",0,"new bare name",0); 0 or an error
        .global gk_fcmd
gk_fcmd:
        tax
        lda     __rc2
        ldy     __rc3
        jsr     LIB6502+30
        bcs     err
        lda     #0
        tax
        rts

; void gk_exit(char code)                 ends the task (never returns)
        .global gk_exit
gk_exit:
        jsr     LIB6502+84
0:      jmp     0b

; void gk_yield(void)
        .global gk_yield
gk_yield:
        jsr     LIB6502+93
        rts

err:    ldx     #$ff                    ; A = error code (negative), X = $ff: the int is negative
        rts

; void gk_trace(char c)   debugging: writes c straight to the console UART ($E800, status $E804) behind the operating system's back, for progress letters before printf works
        .global gk_trace
gk_trace:
0:      ldx     $e804
        bne     0b
        sta     $e800
        rts

; Frames of the display. A program that has opened a:display gets SIG_USR1 from the device at every vertical blank
; (os/arch/litex/devices/disp_xosera.a65). lib6502's signal dispatcher (rxsig) calls the handler installed with `signal` (lib6502 +$6f)
; with jsr, in the task: it only counts (a C function would overwrite the program's imaginary registers).

; Own section: the linker drops it from programs that do not use it (they keep LIB6502 as their only import; gk_pause adds OSA2KERNEL).
        .section .text.gk_frames,"ax",@progbits

; int __gk_frame_sig(void)                installs the counting handler for SIG_USR1, the count starts at 0; 0 or an error (gk_frame_start in libgk.c)
        .global __gk_frame_sig
__gk_frame_sig:
        lda     #0
        sta     __gk_frames
        sta     __gk_frames+1
        ldx     #1                      ; SIG_USR1
        lda     #mos16lo(frame_sig)
        ldy     #mos16hi(frame_sig)
        jsr     LIB6502+$6f
        bcs     0f
        lda     #0
        tax
        rts
0:      ldx     #$ff
        rts

frame_sig:
        inc     __gk_frames
        bne     0f
        inc     __gk_frames+1
0:      rts

; unsigned gk_frames(void)                the frames counted so far (read again if the handler counted in between)
        .global gk_frames
gk_frames:
0:      ldx     __gk_frames+1
        lda     __gk_frames
        cpx     __gk_frames+1
        bne     0b
        rts

; char gk_getpid(void)                   the program's task (kernel GETPID: X = task)
        .global gk_getpid
gk_getpid:
        jsr     OSA2KERNEL+$5a
        txa
        ldx     #0
        rts

; void gk_pause(void)                     sleeps until a signal arrives (kernel JOBCMD JC_PAUSE: the task is paused, the scheduler skips it)
        .global gk_pause
gk_pause:
        lda     #5                      ; JC_PAUSE
        jsr     OSA2KERNEL+$6c
        rts

        .section .bss.__gk_frames,"aw",@nobits
__gk_frames:
        .zero   2

        .text
